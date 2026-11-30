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
    est = dec.SocEstimator(98.0, 2.5)
    out = []
    for snap in fx["series"]:
        d = dec.decode_main(snap["main"])
        ts = datetime.fromisoformat(snap["t"]).timestamp()
        est.update(d["cell_avg_voltage"], d["current"], ts)
        out.append((snap["t"][11:16], d["soc"], round(est.soc, 1), est.info["voltage_estimate"], est.info["method"]))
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

