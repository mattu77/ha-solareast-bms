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
            and 1500 <= r[60] <= 4500  # average cell 1.5-4.5 V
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
MAX_GAP_S = 900  # do not integrate current across longer data gaps


def soc_from_ocv(volts: float) -> float:
    """Interpolate the OCV table."""
    if volts <= OCV_TABLE[0][0]:
        return 0.0
    for (v0, s0), (v1, s1) in zip(OCV_TABLE, OCV_TABLE[1:]):
        if volts <= v1:
            return s0 + (s1 - s0) * (volts - v0) / (v1 - v0)
    return 100.0


@dataclass
class SocEstimator:
    """Hybrid SOC estimate.

    The cell voltage (corrected for the voltage rise/sag caused by the
    current) gives a plausible SOC *band*; current integration moves the
    estimate inside that band. Near empty and near full the band is narrow,
    so the estimate re-anchors itself there.
    """

    capacity_ah: float
    cell_resistance_mohm: float
    soc: float | None = None
    last_ts: float | None = None
    info: dict[str, Any] = field(default_factory=dict)

    def update(self, avg_cell_v: float, current_a: float, now: float) -> float | None:
        if not avg_cell_v or avg_cell_v < 1.0:
            return self.soc
        # positive current = charging, which lifts the terminal voltage
        ocv = avg_cell_v - current_a * self.cell_resistance_mohm / 1000
        v_est = soc_from_ocv(ocv)
        low = soc_from_ocv(ocv - BAND_MV)
        high = soc_from_ocv(ocv + BAND_MV)
        method = "current integration"
        if self.soc is None:
            self.soc = v_est
            method = "voltage (initial)"
        elif self.last_ts is not None and 0 < now - self.last_ts <= MAX_GAP_S:
            self.soc += current_a * (now - self.last_ts) / 3600 / self.capacity_ah * 100
        if self.soc < low:
            self.soc, method = low, "voltage band (low limit)"
        elif self.soc > high:
            self.soc, method = high, "voltage band (high limit)"
        self.soc = min(100.0, max(0.0, self.soc))
        self.last_ts = now
        self.info = {
            "voltage_estimate": round(v_est, 1),
            "band_low": round(low, 1),
            "band_high": round(high, 1),
            "compensated_cell_voltage": round(ocv, 4),
            "method": method,
        }
        return self.soc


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
