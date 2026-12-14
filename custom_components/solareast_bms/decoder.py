"""Register decoding, alarm evaluation and SOC estimation.

Pure Python (no Home Assistant imports) so it can be tested on its own.

The register map was reverse-engineered from a PowerCool-LFP-HV stack and
cross-checked against the manufacturer's app. See README.md for which
registers are confirmed and which are educated guesses.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

# --- request blocks -------------------------------------------------------
# (function code, start address, count)
BLOCK_MAIN = (4, 0, 100)
BLOCK_AUX = (4, 100, 100)
BLOCK_CELLS = (4, 1000, 112)  # up to 7 packs x 16 cells
BLOCK_TEMPS = (4, 1512, 28)  # up to 7 packs x 4 sensors
BLOCK_TRIP = (3, 1400, 73)  # alarm thresholds
BLOCK_RELEASE = (3, 1600, 73)  # alarm release values
# Maximum charge / discharge current, 0.01 A. These are fixed configuration
# values, NOT the live limits the BMS sends to the inverter (verified: they
# stayed at 50 A while the live charge limit went 50 -> 20 -> 5 -> 0 A).
BLOCK_LIMITS = (3, 1138, 3)
# Identity string "GID_SOLAREASTESS@@@<serial>". Deliberately the only part of
# the low holding registers this integration reads: the neighbouring registers
# contain sensitive network configuration.
BLOCK_IDENTITY = (3, 218, 37)

CURRENT_OFFSET = 30000
STANDING_CURRENT = 0.5  # A; below this the battery is treated as idle


def _temp(raw: int) -> float | None:
    """Temperatures are stored as (degC * 10) + 1000; 0 means 'no sensor'."""
    return None if raw == 0 else round((raw - 1000) / 10, 1)


def validate(name: str, r: list[int]) -> bool:
    """Reject blocks that cannot be real (all zeros, impossible values).

    A second line of defence against answers that belong to another client's
    request and slipped past the transaction-id check.
    """
    if not any(r):
        return False
    if name == "main":
        return (
            500 <= r[8] <= 8000  # pack voltage 50-800 V
            and abs(r[9] - CURRENT_OFFSET) <= 5000  # +-500 A
            and r[11] <= 100
            # lowest <= average <= highest cell, all 1.5-4.5 V: right after the BMS
            # restarts it answers before its cell readings are in (lowest 0 V,
            # average 2.2 V), which read as a nearly empty battery
            and 1500 <= r[45] <= r[60] <= r[30] <= 4500
        )
    if name == "aux":
        return 500 <= r[89] <= 8000 and 500 <= r[90] <= 8000  # the two voltage readings
    if name == "cells":
        return all(v == 0 or 1000 <= v <= 5000 for v in r)
    if name == "temps":
        return all(v == 0 or 400 <= v <= 2500 for v in r)  # -60..150 C
    if name in ("trip", "release"):
        return 500 <= r[0] <= 9000 and 1500 <= r[6] <= 5000  # pack and cell over-voltage levels
    if name == "limits":
        return 0 < r[0] <= 50000 and 0 < r[1] <= 50000
    return True


def decode_identity(regs: list[int]) -> tuple[str, str | None]:
    """Return (identity text, serial) from BLOCK_IDENTITY."""
    text = "".join(chr(v) for v in regs if 32 <= v < 127)
    serial = text.split("@")[-1] if "@" in text else None
    return text, serial or None


def is_solareast(identity: str) -> bool:
    return "SOLAREAST" in identity.upper()


def decode_main(r: list[int]) -> dict[str, Any]:
    """Decode input registers 0-99."""
    current = round((r[9] - CURRENT_OFFSET) / 10, 1)
    voltage = r[8] / 10
    if current > STANDING_CURRENT:
        state = "charging"
    elif current < -STANDING_CURRENT:
        state = "discharging"
    else:
        state = "standing"
    d: dict[str, Any] = {
        "pack_voltage": voltage,
        "current": current,
        "power": round(voltage * current),
        "battery_state": state,
        "soc": r[11],
        "soh": r[12],
        "insulation_positive": r[20],
        "insulation_negative": r[21],
        "board_temperature": _temp(r[28]),
        "board_voltage": r[29] / 10,
        "cell_max_voltage": r[30] / 1000,
        "cell_max_number": r[35],
        "cell_max_pack": r[40],
        "cell_min_voltage": r[45] / 1000,
        "cell_min_number": r[50],
        "cell_min_pack": r[55],
        "cell_avg_voltage": r[60] / 1000,
        "cell_voltage_delta": r[30] - r[45],
        "temp_max": _temp(r[61]),
        "temp_max_sensor": r[66],
        "temp_max_pack": r[71],
        "temp_min": _temp(r[76]),
        "temp_min_sensor": r[81],
        "temp_min_pack": r[86],
        "temp_avg": _temp(r[91]),
        "pack_soc_max": r[92],
        "_soc_top": r[92:97],
        "_soc_top_idx_a": r[97:100],
        "raw_1": r[1],
        "raw_2": r[2],
        "raw_3": r[3],
        "raw_7": r[7],
    }
    for i in range(6):
        d[f"half_voltage_{i + 1}"] = r[14 + i] / 10
    for i in range(4):
        d[f"box_temperature_{i + 1}"] = r[24 + i] / 10
    if d["temp_max"] is not None and d["temp_min"] is not None:
        d["temp_delta"] = round(d["temp_max"] - d["temp_min"], 1)
    else:
        d["temp_delta"] = None
    return d


def decode_aux(r: list[int]) -> dict[str, Any]:
    """Decode input registers 100-199 (index = address - 100)."""
    d: dict[str, Any] = {
        "pack_soc_min": r[7],
        "_soc_top_idx_b": r[0:2],
        "_soc_low": r[7:12],
        "_soc_low_idx": r[12:17],
        "_soh_top": r[23:28],
        "_soh_top_idx": r[28:33],
        "_soh_low": r[38:43],
        "_soh_low_idx": r[43:48],
        "pack_soh_max": r[23],
        "pack_soh_min": r[38],
        "cycles": r[81],
        "charge_total": r[82] / 10,
        "discharge_total": r[84] / 10,
        # 186 counts the current charge and resets when a discharge starts;
        # 187 does the same for the current discharge.
        "single_charge": r[86] / 10,
        "single_discharge": r[87] / 10,
        "bus_voltage": r[90] / 10,
    }
    for a in range(156, 161):
        d[f"raw_{a}"] = r[a - 100]
    return d


def decode_limits(r: list[int]) -> dict[str, Any]:
    """Decode holding registers 1138-1140 (fixed maximums, not live limits)."""
    return {
        "max_charge_current": r[0] / 100,
        "max_discharge_current": r[1] / 100,
    }


def decode_cells(r: list[int]) -> dict[str, Any]:
    """Decode per-cell voltages (mV); absent cells read 0."""
    return {f"cell_{i + 1}": v / 1000 for i, v in enumerate(r) if v}


def decode_temps(r: list[int]) -> dict[str, Any]:
    """Decode per-sensor temperatures; absent sensors read 0."""
    return {f"temp_{i + 1}": _temp(v) for i, v in enumerate(r) if v}


# --- alarms ---------------------------------------------------------------
# The BMS's own alarm flag registers have not been identified. Alarms are
# therefore *computed* here by comparing live values with the thresholds the
# BMS itself stores (three classes each, with separate release values).

_mv = lambda v: v / 1000  # noqa: E731
_d10 = lambda v: v / 10  # noqa: E731
_raw = lambda v: float(v)  # noqa: E731
_cur = lambda v: (v - CURRENT_OFFSET) / 10  # noqa: E731
_tmp = lambda v: (v - 1000) / 10  # noqa: E731


@dataclass(frozen=True)
class AlarmDef:
    key: str
    name: str
    offset: int | dict[str, int]  # threshold index, or per battery state
    high: bool  # True: alarm when value >= threshold
    scale: Callable[[int], float]
    value: Callable[[dict[str, Any]], float | None]
    unit: str


def _hw_temps(d: dict[str, Any]) -> list[float]:
    vals = [d.get(f"box_temperature_{i}") for i in range(1, 5)]
    vals.append(d.get("board_temperature"))
    return [v for v in vals if v is not None]


# Cell temperature limits exist three times: charging, discharging and
# standing. Which set is which is not labelled; the strictest low limits
# (5/0/-18 C) are taken as "charging", the two identical others as
# discharging and standing.
_OT = {"discharging": 13, "charging": 19, "standing": 25}
_UT = {"discharging": 16, "charging": 22, "standing": 28}

ALARMS: tuple[AlarmDef, ...] = (
    AlarmDef("pack_overvoltage", "Pack over-voltage", 0, True, _d10, lambda d: d.get("pack_voltage"), "V"),
    AlarmDef("pack_undervoltage", "Pack under-voltage", 3, False, _d10, lambda d: d.get("pack_voltage"), "V"),
    AlarmDef("cell_overvoltage", "Cell over-voltage", 6, True, _mv, lambda d: d.get("cell_max_voltage"), "V"),
    AlarmDef("cell_undervoltage", "Cell under-voltage", 9, False, _mv, lambda d: d.get("cell_min_voltage"), "V"),
    AlarmDef("cell_overtemperature", "Cell over-temperature", _OT, True, _tmp, lambda d: d.get("temp_max"), "°C"),
    AlarmDef("cell_undertemperature", "Cell under-temperature", _UT, False, _tmp, lambda d: d.get("temp_min"), "°C"),
    AlarmDef("hardware_overtemperature", "Hardware over-temperature", 31, True, _tmp, lambda d: max(_hw_temps(d), default=None), "°C"),
    AlarmDef("hardware_undertemperature", "Hardware under-temperature", 46, False, _tmp, lambda d: min(_hw_temps(d), default=None), "°C"),
    AlarmDef("charge_overcurrent", "Charge over-current", 49, True, _cur, lambda d: d.get("current"), "A"),
    AlarmDef("discharge_overcurrent", "Discharge over-current", 52, False, _cur, lambda d: d.get("current"), "A"),
    AlarmDef("soc_low", "Low state of charge", 64, False, _raw, lambda d: d.get("soc"), "%"),
    AlarmDef("cell_voltage_difference", "Cell voltage difference", 67, True, _mv, lambda d: None if d.get("cell_voltage_delta") is None else d["cell_voltage_delta"] / 1000, "V"),
    AlarmDef("temperature_difference", "Temperature difference", 70, True, _d10, lambda d: d.get("temp_delta"), "°C"),
)
ALARM_BY_KEY = {a.key: a for a in ALARMS}
LEVELS = ("none", "class_1", "class_2", "class_3")


def alarm_thresholds(
    alarm: AlarmDef, state: str, trip: list[int], release: list[int]
) -> tuple[list[float], list[float]]:
    """Return ([trip class 1..3], [release class 1..3]) in engineering units."""
    off = alarm.offset if isinstance(alarm.offset, int) else alarm.offset.get(state, alarm.offset["standing"])
    t = [alarm.scale(trip[off + i]) for i in range(3)]
    rl = [alarm.scale(release[off + i]) for i in range(3)]
    return t, rl


def evaluate_alarms(
    data: dict[str, Any],
    trip: list[int],
    release: list[int],
    latched: dict[str, list[bool]],
) -> dict[str, int]:
    """Return {alarm key: class 0..3}; `latched` carries hysteresis state."""
    state = data.get("battery_state", "standing")
    out: dict[str, int] = {}
    for alarm in ALARMS:
        value = alarm.value(data)
        latch = latched.setdefault(alarm.key, [False, False, False])
        if value is None:
            out[alarm.key] = max((i + 1 for i in range(3) if latch[i]), default=0)
            continue
        t, rl = alarm_thresholds(alarm, state, trip, release)
        for i in range(3):
            if alarm.high:
                tripped = value >= t[i]
                # a release value that is not below the trip value is ignored
                cleared = value <= rl[i] if rl[i] < t[i] else not tripped
            else:
                tripped = value <= t[i]
                cleared = value >= rl[i] if rl[i] > t[i] else not tripped
            if tripped:
                latch[i] = True
            elif cleared:
                latch[i] = False
        out[alarm.key] = max((i + 1 for i in range(3) if latch[i]), default=0)
    return out


# --- SOC estimation -------------------------------------------------------
# Resting open-circuit voltage of an LFP cell (V) -> state of charge (%).
# The curve is very flat between ~20 % and ~90 %, so voltage alone only gives
# a wide band there; it is only precise near empty and near full.
OCV_TABLE: tuple[tuple[float, float], ...] = (
    (2.500, 0.0),
    (2.900, 1.0),
    (3.000, 3.0),
    (3.100, 6.0),
    (3.200, 10.0),
    (3.220, 14.0),
    (3.250, 20.0),
    (3.270, 30.0),
    (3.290, 40.0),
    (3.295, 50.0),
    (3.300, 60.0),
    (3.310, 70.0),
    (3.330, 80.0),
    (3.335, 90.0),
    (3.345, 95.0),
    (3.400, 100.0),
)
BAND_MV = 0.015  # uncertainty applied to the compensated cell voltage
EMPTY_ZONE_V = 3.20  # below this resting cell voltage the curve is steep enough to correct the estimate
FULL_CELL_V = 3.50  # highest cell at or above this while not discharging = full
NOMINAL_CELL_V = 3.2
CHARGE_EFFICIENCY = 0.96  # share of the charging energy that can be taken out again
COUNTER_WRAP_KWH = 6553.6  # the BMS energy totals are 16-bit, 0.1 kWh


def soc_from_ocv(volts: float) -> float:
    """Interpolate the OCV table."""
    if volts <= OCV_TABLE[0][0]:
        return 0.0
    for (v0, s0), (v1, s1) in zip(OCV_TABLE, OCV_TABLE[1:]):
        if volts <= v1:
            return s0 + (s1 - s0) * (volts - v0) / (v1 - v0)
    return 100.0


def _counter_delta(new: float, old: float) -> float:
    """kWh between two readings of a 16-bit BMS energy total (handles the wrap)."""
    d = new - old
    return d + COUNTER_WRAP_KWH if d < 0 else d


@dataclass
class SocEstimator:
    """SOC from the BMS's own energy totals, counted from the last full charge.

    The BMS's SOC counter drifts (it showed 91 % on a nearly empty stack), and
    LFP voltage is flat between ~20 % and ~90 %, so neither works on its own.
    Instead the estimate is anchored at a known point - a full charge (highest
    cell >= 3.50 V while not discharging) or a steep part of the voltage curve
    near empty - and moved by the accumulated charging / discharging energy the
    BMS reports, which does not drift and keeps counting while Home Assistant
    is down. The anchor is stored in the sensor's attributes, so restarts do
    not lose it.
    """

    capacity_ah: float
    cell_resistance_mohm: float
    cells: int = 80
    soc: float | None = None
    anchor_soc: float | None = None
    anchor_charge: float | None = None  # BMS charging total at the anchor, kWh
    anchor_discharge: float | None = None
    anchor_time: float | None = None
    anchor_reason: str | None = None
    charge_total: float | None = None
    discharge_total: float | None = None
    info: dict[str, Any] = field(default_factory=dict)

    @property
    def capacity_kwh(self) -> float:
        return self.capacity_ah * self.cells * NOMINAL_CELL_V / 1000

    @property
    def anchored(self) -> bool:
        return self.anchor_soc is not None and self.anchor_charge is not None

    def set_anchor(self, soc: float, now: float, reason: str,
                   charge: float | None = None, discharge: float | None = None) -> None:
        """Pin the estimate to `soc` at the given (default: latest) energy totals."""
        self.anchor_soc = min(100.0, max(0.0, soc))
        self.anchor_charge = self.charge_total if charge is None else charge
        self.anchor_discharge = self.discharge_total if discharge is None else discharge
        self.anchor_time = now
        self.anchor_reason = reason
        self._recompute()

    def restore(self, attrs: dict[str, Any]) -> bool:
        """Take the anchor from a previous state's attributes. True if one was there."""
        try:
            soc = float(attrs["anchor_soc"])
            charge = float(attrs["anchor_charge_total"])
            discharge = float(attrs["anchor_discharge_total"])
            when = float(attrs.get("anchor_timestamp") or 0)
        except (KeyError, TypeError, ValueError):
            return False
        self.set_anchor(soc, when, str(attrs.get("anchor_reason") or "restored"), charge, discharge)
        return True

    def update_energy(self, charge_total: float, discharge_total: float, now: float) -> float | None:
        """New readings of the BMS energy totals (kWh)."""
        if self.charge_total is not None and (
            _counter_delta(charge_total, self.charge_total) > 2 * self.capacity_kwh
            or _counter_delta(discharge_total, self.discharge_total) > 2 * self.capacity_kwh
        ):
            # implausible jump (BMS reset or a bad read): keep the SOC, restart counting
            self.charge_total, self.discharge_total = charge_total, discharge_total
            if self.soc is not None:
                self.set_anchor(self.soc, now, "counter jump")
            return self.soc
        self.charge_total, self.discharge_total = charge_total, discharge_total
        self._recompute()
        return self.soc

    def update(self, avg_cell_v: float, max_cell_v: float | None, current_a: float, now: float) -> float | None:
        """New main-block reading: re-anchor at full or near empty when possible."""
        if not avg_cell_v or avg_cell_v < 1.0:
            return self.soc
        # positive current = charging, which lifts the terminal voltage
        ocv = avg_cell_v - current_a * self.cell_resistance_mohm / 1000
        v_est = soc_from_ocv(ocv)
        low, high = soc_from_ocv(ocv - BAND_MV), soc_from_ocv(ocv + BAND_MV)
        if self.charge_total is not None:
            if max_cell_v is not None and max_cell_v >= FULL_CELL_V and current_a >= -1.0:
                self.set_anchor(100.0, now, f"full (highest cell {max_cell_v:.3f} V)")
            elif ocv <= EMPTY_ZONE_V and self.soc is not None and not low <= self.soc <= high:
                self.set_anchor(low if self.soc < low else high, now, f"near empty (cell {ocv:.3f} V)")
            elif not self.anchored:
                self.set_anchor(v_est, now, "voltage only (rough until the next full charge)")
        self.info = {
            "voltage_estimate": round(v_est, 1),
            "compensated_cell_voltage": round(ocv, 4),
        }
        self._recompute()
        return self.soc

    def _recompute(self) -> None:
        if not self.anchored or self.charge_total is None:
            return  # nothing to show until there is an anchor and a reading of the totals
        charged = _counter_delta(self.charge_total, self.anchor_charge)
        discharged = _counter_delta(self.discharge_total, self.anchor_discharge)
        soc = self.anchor_soc + (charged * CHARGE_EFFICIENCY - discharged) / self.capacity_kwh * 100
        if not 0.0 <= soc <= 100.0:
            # cannot be fuller than full or emptier than empty: re-anchor at the limit
            soc = min(100.0, max(0.0, soc))
            self.anchor_soc, self.anchor_charge, self.anchor_discharge = soc, self.charge_total, self.discharge_total
        self.soc = soc
        self.info.update(
            {
                "anchor_soc": round(self.anchor_soc, 2),
                "anchor_reason": self.anchor_reason,
                "anchor_timestamp": self.anchor_time,
                "anchor_charge_total": self.anchor_charge,
                "anchor_discharge_total": self.anchor_discharge,
                "charged_since_anchor_kwh": round(charged, 1),
                "discharged_since_anchor_kwh": round(discharged, 1),
                "capacity_kwh": round(self.capacity_kwh, 1),
            }
        )


# --- per-pack overview (used by the dashboard card) ------------------------
CELLS_PER_PACK = 16
TEMPS_PER_PACK = 4


def _pack_values(data: dict[str, Any], kind: str) -> dict[int, int]:
    """Per-pack SOC or SOH from the BMS's top-5 / bottom-5 lists."""
    out: dict[int, int] = {}
    if kind == "soc":
        pairs = [
            (data.get("_soc_top", []), list(data.get("_soc_top_idx_a", [])) + list(data.get("_soc_top_idx_b", []))),
            (data.get("_soc_low", []), data.get("_soc_low_idx", [])),
        ]
    else:
        pairs = [
            (data.get("_soh_top", []), data.get("_soh_top_idx", [])),
            (data.get("_soh_low", []), data.get("_soh_low_idx", [])),
        ]
    for values, indexes in pairs:
        for value, index in zip(values, indexes):
            if index:
                out[index] = value
    return out


def _level(value: float | None, alarm: AlarmDef, state: str, trip: list[int], release: list[int]) -> int:
    if value is None:
        return 0
    t, _ = alarm_thresholds(alarm, state, trip, release)
    hits = [i + 1 for i in range(3) if (value >= t[i] if alarm.high else value <= t[i])]
    return max(hits, default=0)


def build_overview(
    data: dict[str, Any], trip: list[int] | None, release: list[int] | None
) -> dict[str, Any]:
    """Everything the dashboard card needs, in one structure."""
    state = data.get("battery_state", "standing")
    cells = sorted((int(k[5:]), v) for k, v in data.items() if k.startswith("cell_") and k[5:].isdigit())
    temps = sorted((int(k[5:]), v) for k, v in data.items() if k.startswith("temp_") and k[5:].isdigit())
    soc, soh = _pack_values(data, "soc"), _pack_values(data, "soh")
    packs = []
    for p in range(len(cells) // CELLS_PER_PACK):
        pc = [v for _, v in cells[p * CELLS_PER_PACK : (p + 1) * CELLS_PER_PACK]]
        pt = [v for _, v in temps[p * TEMPS_PER_PACK : (p + 1) * TEMPS_PER_PACK] if v is not None]
        issues: list[dict[str, Any]] = []
        if trip is not None and release is not None:
            checks = (
                ("cell_overvoltage", max(pc)),
                ("cell_undervoltage", min(pc)),
                ("cell_overtemperature", max(pt, default=None)),
                ("cell_undertemperature", min(pt, default=None)),
                ("cell_voltage_difference", max(pc) - min(pc)),
                ("temperature_difference", (max(pt) - min(pt)) if pt else None),
            )
            for key, value in checks:
                level = _level(value, ALARM_BY_KEY[key], state, trip, release)
                if level:
                    issues.append({"key": key, "name": ALARM_BY_KEY[key].name, "level": level})
        packs.append(
            {
                "pack": p + 1,
                "first_cell": p * CELLS_PER_PACK + 1,
                "voltage": round(sum(pc), 2),
                "cell_min": min(pc),
                "cell_max": max(pc),
                "cells": pc,
                "temps": pt,
                "soc": soc.get(p + 1),
                "soh": soh.get(p + 1),
                "level": max((i["level"] for i in issues), default=0),
                "issues": issues,
            }
        )
    alarms = []
    for alarm in ALARMS:
        level_name = data.get(f"alarm_{alarm.key}")
        level = LEVELS.index(level_name) if level_name in LEVELS else 0
        if level:
            value = alarm.value(data)
            alarms.append(
                {
                    "key": alarm.key,
                    "name": alarm.name,
                    "level": level,
                    "value": None if value is None else round(value, 3),
                    "unit": alarm.unit,
                }
            )
    keys = (
        "soc", "soc_estimated", "soh", "pack_voltage", "current", "power", "battery_state",
        "cell_min_voltage", "cell_max_voltage", "cell_voltage_delta", "cell_min_number", "cell_max_number",
        "temp_min", "temp_max", "temp_avg", "cycles",
    )
    out = {k: data.get(k) for k in keys}
    out.update(packs=packs, alarms=alarms, alarms_known=trip is not None and release is not None)
    if trip is not None and release is not None:
        # per-cell limits so the card can colour each cell by its own state
        out["cell_limits"] = {
            "under": alarm_thresholds(ALARM_BY_KEY["cell_undervoltage"], state, trip, release)[0],
            "over": alarm_thresholds(ALARM_BY_KEY["cell_overvoltage"], state, trip, release)[0],
        }
    return out
