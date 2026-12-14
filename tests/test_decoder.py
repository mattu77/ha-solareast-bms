"""Offline tests against registers captured from a real PowerCool-LFP-HV stack.

Run with:  python3 tests/test_decoder.py
"""
import importlib.util
import json
import pathlib
import sys
from datetime import datetime

ROOT = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "decoder", ROOT.parent / "custom_components" / "solareast_bms" / "decoder.py"
)
dec = importlib.util.module_from_spec(spec)
sys.modules["decoder"] = dec
spec.loader.exec_module(dec)
fx = json.loads((ROOT / "fixture.json").read_text())


def test_identity():
    text, serial = dec.decode_identity(fx["identity"])
    assert dec.is_solareast(text) and serial == "E000U0000000000001"
    assert not dec.is_solareast("something else")


def test_blocks():
    d = dec.decode_main(fx["main"])
    d.update(dec.decode_aux(fx["aux"]))
    assert 200 < d["pack_voltage"] < 300
    assert d["battery_state"] == "charging" and 15 < d["current"] < 25
    assert 3.0 < d["cell_min_voltage"] <= d["cell_avg_voltage"] <= d["cell_max_voltage"] < 3.7
    assert 0 < d["temp_min"] <= d["temp_avg"] <= d["temp_max"] < 40
    assert d["cycles"] == 183 and 4500 < d["charge_total"] < 4700 and d["discharge_total"] == 4624.8
    lim = dec.decode_limits(fx["limits"])
    assert lim["max_charge_current"] == 50.0 and lim["max_discharge_current"] == 50.0
    d.update(lim)
    cells = dec.decode_cells(fx["cells"])
    temps = dec.decode_temps(fx["temps"])
    assert len(cells) == 80 and len(temps) == 20
    return d


def test_validate():
    for name in ("main", "aux", "cells", "temps", "trip", "release", "limits"):
        assert dec.validate(name, fx[name]), name
        assert not dec.validate(name, [0] * len(fx[name])), name
    # an answer meant for another request must not pass as a different block
    assert not dec.validate("main", fx["aux"]) and not dec.validate("aux", fx["main"])
    assert not dec.validate("main", (fx["cells"] + [0] * 100)[:100])
    assert not dec.validate("trip", fx["main"][:73])
    # first answer after a BMS restart: lowest cell 0, average 2.226 V (seen 2026-12-14)
    partial = list(fx["main"])
    partial[45], partial[60], partial[30] = 0, 2226, 3340
    assert not dec.validate("main", partial)
    partial[45] = 3330
    assert not dec.validate("main", partial)  # average below the lowest cell
    # register 187 is the single-discharge counter, not a high word
    aux = list(fx["aux"]); aux[86], aux[87] = 0, 12
    d = dec.decode_aux(aux)
    assert d["single_charge"] == 0 and d["single_discharge"] == 1.2 and d["charge_total"] < 6000


def test_alarms():
    d = test_blocks()
    latched = {}
    assert set(dec.evaluate_alarms(d, fx["trip"], fx["release"], latched).values()) == {0}
    t, r = dec.alarm_thresholds(dec.ALARM_BY_KEY["pack_undervoltage"], "standing", fx["trip"], fx["release"])
    assert t == [240.0, 224.0, 208.0] and r == [250.0, 242.0, 226.0]
    t, _ = dec.alarm_thresholds(dec.ALARM_BY_KEY["cell_undertemperature"], "charging", fx["trip"], fx["release"])
    assert t == [5.0, 0.0, -18.0]
    # the situation seen on the night of capture: 239.5 V under load
    low = dict(d, pack_voltage=239.5, cell_min_voltage=2.99, current=-17.3, battery_state="discharging")
    lv = dec.evaluate_alarms(low, fx["trip"], fx["release"], latched)
    assert lv["pack_undervoltage"] == 1 and lv["cell_undervoltage"] == 1
    # hysteresis: 245 V is above the trip value but below the 250 V release value
    mid = dict(d, pack_voltage=245.0)
    assert dec.evaluate_alarms(mid, fx["trip"], fx["release"], latched)["pack_undervoltage"] == 1
    assert dec.evaluate_alarms(d, fx["trip"], fx["release"], latched)["pack_undervoltage"] == 0
    hot = dict(d, temp_max=56.0, temp_delta=13.0)
    lv = dec.evaluate_alarms(hot, fx["trip"], fx["release"], {})
    assert lv["cell_overtemperature"] == 2 and lv["temperature_difference"] == 2


def test_soc():
    assert dec.soc_from_ocv(2.4) == 0 and dec.soc_from_ocv(3.5) == 100
    assert 5 < dec.soc_from_ocv(3.171) < 12  # resting voltage seen while the BMS claimed 91 %

    # real numbers: full charge on 2026-12-04 17:05, read again on 2026-12-07
    est = dec.SocEstimator(98.0, 2.5)
    assert round(est.capacity_kwh, 1) == 25.1
    est.update_energy(4622.7, 4667.6, 0)
    est.update(3.42, 3.572, 2.0, 1)
    assert est.soc == 100 and est.anchor_reason.startswith("full")
    est.update_energy(4626.7, 4687.3, 2)
    expected = 100 + (4.0 * dec.CHARGE_EFFICIENCY - 19.7) / est.capacity_kwh * 100
    assert abs(est.soc - expected) < 0.01 and 36 < est.soc < 38
    # resting on the flat part of the curve does not move it (the old estimator drifted here)
    est.update(3.315, 3.33, 0.0, 3)
    assert abs(est.soc - expected) < 0.01

    # the anchor survives a restart through the sensor attributes
    again = dec.SocEstimator(98.0, 2.5)
    assert again.restore(dict(est.info))
    again.update_energy(4626.7, 4690.3, 4)
    assert abs(again.soc - (expected - 3.0 / est.capacity_kwh * 100)) < 0.01
    assert not dec.SocEstimator(98.0, 2.5).restore({"soc": 55})

    # 16-bit totals wrap at 6553.6 kWh
    w = dec.SocEstimator(98.0, 2.5)
    w.update_energy(6553.0, 100.0, 0)
    w.set_anchor(50.0, 0, "test")
    w.update_energy(0.5, 100.0, 1)
    assert abs(w.soc - (50 + 1.1 * dec.CHARGE_EFFICIENCY / w.capacity_kwh * 100)) < 0.01

    # near empty the steep voltage curve overrides a counted SOC that is too high
    e = dec.SocEstimator(98.0, 2.5)
    e.update_energy(10.0, 10.0, 0)
    e.set_anchor(40.0, 0, "test")
    e.update(3.10, 3.12, 0.0, 1)
    assert e.soc < 10 and e.anchor_reason.startswith("near empty")
    # cannot go below empty or above full
    e.update_energy(10.0, 20.0, 2)
    assert e.soc == 0
    e.update_energy(60.0, 20.0, 3)
    assert e.soc == 100

    # unanchored with no history: start from the voltage curve
    v = dec.SocEstimator(98.0, 2.5)
    v.update(3.25, 3.26, 0.0, 0)
    assert v.soc is None  # needs the energy totals first
    v.update_energy(1.0, 1.0, 1)
    v.update(3.25, 3.26, 0.0, 2)
    assert v.soc == 20 and v.anchor_reason.startswith("voltage")

    # recorded charging session: the estimate follows the energy totals upwards
    s = dec.SocEstimator(98.0, 2.5)
    aux = dec.decode_aux(fx["aux"])
    charge, discharge = aux["charge_total"], aux["discharge_total"]
    s.update_energy(charge, discharge, 0)
    out = []
    for i, snap in enumerate(fx["series"]):
        d = dec.decode_main(snap["main"])
        ts = datetime.fromisoformat(snap["t"]).timestamp()
        charge += max(0.0, d["current"]) * d["pack_voltage"] / 1000 * 60 / 3600 * (i > 0)
        s.update_energy(round(charge, 1), discharge, ts)
        s.update(d["cell_avg_voltage"], d.get("cell_max_voltage"), d["current"], ts)
        out.append((snap["t"][11:16], d["soc"], round(s.soc, 1), s.info["voltage_estimate"], s.anchor_reason))
    for row in out[:: max(1, len(out) // 12)]:
        print("  %s  BMS %3d %%  estimated %5.1f %%  voltage-only %5.1f %%  [%s]" % row)
    assert all(0 <= r[2] <= 100 for r in out)
    assert out[-1][2] >= out[0][2]  # it was charging the whole time


def test_overview():
    d = test_blocks()
    d.update(dec.decode_cells(fx["cells"]))
    d.update(dec.decode_temps(fx["temps"]))
    for a in dec.ALARMS:
        d[f"alarm_{a.key}"] = "none"
    o = dec.build_overview(d, fx["trip"], fx["release"])
    assert len(o["packs"]) == 5 and all(len(p["cells"]) == 16 and len(p["temps"]) == 4 for p in o["packs"])
    assert [p["soc"] for p in o["packs"]] == [d["soc"]] * 5 and o["alarms"] == []
    # the fixture's cell block was captured ~80 minutes before its main block
    assert abs(sum(p["voltage"] for p in o["packs"]) - d["pack_voltage"]) < 8
    assert all(p["level"] == 0 for p in o["packs"])
    # one weak cell in pack 4 and an active stack-level alarm
    d["cell_60"] = 2.75
    d["alarm_cell_undervoltage"] = "class_2"
    o = dec.build_overview(d, fx["trip"], fx["release"])
    assert [p["level"] for p in o["packs"]] == [0, 0, 0, 3, 0]  # 2.75 V also trips the 300 mV difference limits
    assert o["packs"][3]["issues"][0]["key"] == "cell_undervoltage" and o["packs"][3]["issues"][0]["level"] == 2
    assert o["alarms"][0]["name"] == "Cell under-voltage" and o["alarms"][0]["level"] == 2
    # no thresholds yet: still builds, without pack alarm levels
    assert dec.build_overview(d, None, None)["alarms_known"] is False
    return o


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)

