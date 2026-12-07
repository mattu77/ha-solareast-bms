"""Polling coordinator.

The BMS accepts about one request per 30 s, so each coordinator tick performs
exactly one request and the blocks are read in rotation. The main block
(voltage, current, SOC, extremes) is read every second tick.
"""
from __future__ import annotations

from datetime import timedelta
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN
from .decoder import (
    ALARMS,
    BLOCK_AUX,
    BLOCK_CELLS,
    BLOCK_LIMITS,
    BLOCK_MAIN,
    BLOCK_RELEASE,
    BLOCK_TEMPS,
    BLOCK_TRIP,
    LEVELS,
    SocEstimator,
    build_overview,
    decode_aux,
    decode_cells,
    decode_limits,
    decode_main,
    decode_temps,
    evaluate_alarms,
    validate,
)
from .modbus import ModbusError, ModbusNoAnswer, SolarEastClient

_LOGGER = logging.getLogger(__name__)

STARTUP = ["main", "aux", "limits", "trip", "release", "cells", "temps"]
ROTATION = ["main", "aux", "main", "cells", "main", "temps", "main", "limits"]
THRESHOLD_REFRESH_S = 6 * 3600
MAX_FAILURES = 6

BLOCKS = {
    "main": BLOCK_MAIN,
    "aux": BLOCK_AUX,
    "cells": BLOCK_CELLS,
    "temps": BLOCK_TEMPS,
    "trip": BLOCK_TRIP,
    "limits": BLOCK_LIMITS,
    "release": BLOCK_RELEASE,
}


class SolarEastCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Reads one register block per tick and keeps a merged data dict."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: SolarEastClient,
        interval: float,
        capacity_ah: float,
        cell_resistance: float,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(seconds=interval),
        )
        self.client = client
        self.estimator = SocEstimator(capacity_ah, cell_resistance)
        self.trip: list[int] | None = None
        self.release: list[int] | None = None
        self._latched: dict[str, list[bool]] = {}
        self._queue: list[str] = list(STARTUP)
        self._rotation_pos = 0
        self._thresholds_at = 0.0
        self._failures = 0
        self._values: dict[str, Any] = {}

    def _next_block(self) -> str:
        if self._queue:
            return self._queue.pop(0)
        if self.trip is not None and time.monotonic() - self._thresholds_at > THRESHOLD_REFRESH_S:
            self._thresholds_at = time.monotonic()
            self._queue = ["release"]
            return "trip"
        name = ROTATION[self._rotation_pos % len(ROTATION)]
        self._rotation_pos += 1
        return name

    async def _async_update_data(self) -> dict[str, Any]:
        name = self._next_block()
        function, address, count = BLOCKS[name]
        try:
            try:
                regs = await self.client.read(function, address, count)
            except ModbusNoAnswer:
                if self._values:
                    raise
                # Very first read right after the setup flow's own probe: the
                # BMS is still in its quiet period. The client waits out the
                # minimum interval before this second attempt.
                regs = await self.client.read(function, address, count)
            if not validate(name, regs):
                raise ModbusError(f"implausible {name} block discarded")
        except ModbusError as err:
            self._failures += 1
            if name != "main" and not self._values.get(f"_{name}_seen") and name not in self._queue:
                self._queue.append(name)  # one-off blocks are retried until read once
            if not self._values or self._failures >= MAX_FAILURES:
                raise UpdateFailed(f"BMS not answering ({err})") from err
            _LOGGER.debug("Read of %s failed (%s), keeping previous data", name, err)
            return dict(self._values)
        self._failures = 0
        self._values[f"_{name}_seen"] = True

        if name == "main":
            self._values.update(decode_main(regs))
            est = self.estimator.update(
                self._values["cell_avg_voltage"],
                self._values.get("cell_max_voltage"),
                self._values["current"],
                time.time(),
            )
            self._values["soc_estimated"] = None if est is None else round(est, 1)
            self._values["soc_voltage_estimate"] = self.estimator.info.get("voltage_estimate")
        elif name == "aux":
            self._values.update(decode_aux(regs))
            est = self.estimator.update_energy(
                self._values["charge_total"], self._values["discharge_total"], time.time()
            )
            self._values["soc_estimated"] = None if est is None else round(est, 1)
        elif name == "cells":
            self._values.update(decode_cells(regs))
            cells = sum(1 for k, v in self._values.items() if k.startswith("cell_") and k[5:].isdigit() and v)
            if cells:
                self.estimator.cells = cells
        elif name == "temps":
            self._values.update(decode_temps(regs))
        elif name == "limits":
            self._values.update(decode_limits(regs))
        elif name == "trip":
            self.trip = regs
            self._thresholds_at = time.monotonic()
        elif name == "release":
            self.release = regs

        if self.trip is not None and self.release is not None and "pack_voltage" in self._values:
            levels = evaluate_alarms(self._values, self.trip, self.release, self._latched)
            active = []
            for alarm in ALARMS:
                level = levels[alarm.key]
                self._values[f"alarm_{alarm.key}"] = LEVELS[level]
                if level:
                    active.append(f"{alarm.name} (class {level})")
            self._values["alarm_any"] = bool(active)
            self._values["active_alarms"] = ", ".join(active) if active else "None"
            self._values["active_alarm_list"] = active
        self._values["overview"] = build_overview(self._values, self.trip, self.release)
        return dict(self._values)
