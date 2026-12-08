"""Sjekker at modellen i nettleseren (frontend/model.js) regner likt som Python-modellen."""

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from radiovaer import model

MODEL_JS = Path(__file__).resolve().parents[2] / "frontend" / "model.js"

CASES = [
    # (lat, lon, start, sfi, kp)
    (59.91, 10.75, datetime(2026, 10, 11, 0, tzinfo=timezone.utc), 145, 2),
    (69.65, 18.96, datetime(2026, 1, 15, 6, tzinfo=timezone.utc), 180, 6),
    (60.39, 5.32, datetime(2026, 6, 20, 3, tzinfo=timezone.utc), 75, 1),
    (-33.87, 151.21, datetime(2026, 12, 21, 12, tzinfo=timezone.utc), 120, 4),
]


def js_forecast(lat, lon, start, sfi, kp, hours):
    script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const out = m.forecast({lat}, {lon}, {int(start.timestamp() * 1000)}, {hours}, {sfi}, () => {kp});
process.stdout.write(JSON.stringify(out));
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def test_js_model_matches_python():
    for lat, lon, start, sfi, kp in CASES:
        py = model.forecast(lat, lon, start, 24, sfi, lambda _t: kp)
        js = js_forecast(lat, lon, start, sfi, kp, 24)
        assert len(py) == len(js)
        for a, b in zip(py, js):
            assert a["time"] == b["time"]
            assert abs(a["fof2"] - b["fof2"]) < 0.011
            assert a["grayline"] == b["grayline"], a["time"]
            for pid, pa in a["paths"].items():
                pb = b["paths"][pid]
                assert abs(pa["muf"] - pb["muf"]) < 0.011
                assert abs(pa["luf"] - pb["luf"]) < 0.011
                assert pa["bands"] == pb["bands"], (lat, lon, a["time"], pid)
                assert pa.get("grayline") == pb.get("grayline"), (lat, lon, a["time"], pid)


def test_js_kp_series_matches_python_kp_at():
    script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const f = m.kpFromSeries([{{time: "2026-10-11T12:00:00Z", kp: 4}}, {{time: "2026-10-11T09:00:00Z", kp: 3}}], 2);
process.stdout.write(JSON.stringify([f(Date.parse("2026-10-11T08:00:00Z")), f(Date.parse("2026-10-11T10:00:00Z")), f(Date.parse("2026-10-11T13:00:00Z"))]));
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    assert json.loads(res.stdout) == [2, 3, 4]


def test_js_nowcast_and_corrected_forecast_match_python():
    from radiovaer.ionosondes import parse_stations

    now = datetime(2026, 10, 11, 5, 0, tzinfo=timezone.utc)
    raw = json.loads((Path(__file__).parent / "fixtures" / "kc2g_stations.json").read_text())
    stations = parse_stations(raw, now)
    for lat, lon in ((59.91, 10.75), (69.65, 18.96), (52.52, 13.4)):
        py = model.nowcast(lat, lon, now, stations, 145, lambda _t: 2)
        py_fc = model.forecast(lat, lon, now, 12, 145, lambda _t: 2, correction=py["factor"])
        script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const nc = m.nowcast({lat}, {lon}, {int(now.timestamp() * 1000)}, {json.dumps(stations)}, 145, () => 2);
const fc = m.forecast({lat}, {lon}, {int(now.timestamp() * 1000)}, 12, 145, () => 2, nc.factor);
process.stdout.write(JSON.stringify({{nc, fc}}));
"""
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        js = json.loads(res.stdout)
        assert abs(js["nc"]["factor"] - py["factor"]) < 0.0015
        assert [s["code"] for s in js["nc"]["stations"]] == [s["code"] for s in py["stations"]]
        for a, b in zip(py_fc, js["fc"]):
            for pid in a["paths"]:
                assert abs(a["paths"][pid]["muf"] - b["paths"][pid]["muf"]) < 0.02
                assert a["paths"][pid]["bands"] == b["paths"][pid]["bands"]


def test_js_voacap_forecast_matches_python():
    fx = Path(__file__).parent / "fixtures"
    rows = [json.loads((fx / f"voacap_lat{lat}.json").read_text()) for lat in (55, 60)]
    start = datetime(2026, 10, 11, 0, tzinfo=timezone.utc)
    for lat, lon, kp, corr, measured in ((59.91, 10.75, 1, 1.0, []), (58.0, 22.0, 7, 0.75, ["nvis"]),
                                         (55.0, 3.0, 4, 1.3, ["nvis", "eu"]), (68.0, 20.0, 7, 0.9, [])):
        vc = model.voacap_at(lat, lon, rows)
        py = model.forecast(lat, lon, start, 30, 130, lambda _t: kp, correction=corr, voacap=vc, measured=measured)
        script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const vc = m.voacapAt({lat}, {lon}, {json.dumps(rows)});
const fc = m.forecast({lat}, {lon}, {int(start.timestamp() * 1000)}, 30, 130, () => {kp}, {corr}, vc, null, null, {json.dumps(measured)});
process.stdout.write(JSON.stringify(fc));
"""
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        js = json.loads(res.stdout)
        for a, b in zip(py, js):
            for pid in a["paths"]:
                pa, pb = a["paths"][pid], b["paths"][pid]
                assert abs(pa["muf"] - pb["muf"]) < 0.02 and abs(pa["luf"] - pb["luf"]) < 0.02
                assert pa["bands"] == pb["bands"], (lat, lon, a["time"], pid)


def test_js_events_and_kp_estimate_match_python():
    fx = Path(__file__).parent / "fixtures"
    rows = [json.loads((fx / f"voacap_lat{lat}.json").read_text()) for lat in (55, 60)]
    start = datetime(2026, 10, 12, 9, tzinfo=timezone.utc)
    est = {"time": "2026-10-12T09:20:00Z", "kp": 6.33}
    ev = {"xray": 3e-5, "protons": 250.0}
    for lat, lon in ((59.91, 10.75), (69.65, 18.96), (52.5, 13.4)):
        kp_at = model.kp_with_estimate(lambda _t: 3, est)
        vc = model.voacap_at(lat, lon, rows)
        py = [
            model.forecast(lat, lon, start, 30, 150, kp_at, voacap=vc, voacap_sfi=140, events=ev),
            model.forecast(lat, lon, start, 30, 150, kp_at, events=ev),
        ]
        script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const kpAt = m.kpWithEstimate(() => 3, {json.dumps(est)});
const vc = m.voacapAt({lat}, {lon}, {json.dumps(rows)});
const ev = {json.dumps(ev)}, t0 = {int(start.timestamp() * 1000)};
process.stdout.write(JSON.stringify([
  m.forecast({lat}, {lon}, t0, 30, 150, kpAt, 1, vc, 140, ev),
  m.forecast({lat}, {lon}, t0, 30, 150, kpAt, 1, null, null, ev)]));
"""
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        for py_fc, js_fc in zip(py, json.loads(res.stdout)):
            for a, b in zip(py_fc, js_fc):
                assert a["kp"] == b["kp"]
                for pid in a["paths"]:
                    pa, pb = a["paths"][pid], b["paths"][pid]
                    assert abs(pa["muf"] - pb["muf"]) < 0.02 and abs(pa["luf"] - pb["luf"]) < 0.02, (lat, a["time"], pid)
                    assert pa["bands"] == pb["bands"], (lat, lon, a["time"], pid)


def test_js_path_nowcast_matches_python():
    from radiovaer.ionosondes import parse_stations

    now = datetime(2026, 10, 11, 5, 0, tzinfo=timezone.utc)
    stations = parse_stations(json.loads((Path(__file__).parent / "fixtures" / "kc2g_stations.json").read_text()), now)
    stations += [
        {"code": "X1", "name": "X1", "lat": 50.0, "lon": 4.6, "cs": 80, "time": "2026-10-11T04:45:00Z", "fof2": 5.1},
        {"code": "X2", "name": "X2", "lat": 37.9, "lon": 23.6, "cs": -1, "time": "2026-10-11T04:15:00", "fof2": 6.4},
    ]
    fx = Path(__file__).parent / "fixtures"
    rows = [json.loads((fx / f"voacap_lat{lat}.json").read_text()) for lat in (55, 60)]
    for lat, lon in ((59.91, 10.75), (69.65, 18.96), (52.52, 13.4)):
        py = model.nowcast_paths(lat, lon, now, stations, 145, lambda _t: 2)
        corr = {k: v["factor"] for k, v in py.items()}
        vc = model.voacap_at(lat, lon, rows)
        py_fc = model.forecast(lat, lon, now, 12, 145, lambda _t: 2, correction=corr, voacap=vc, voacap_sfi=140)
        script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const nc = m.nowcastPaths({lat}, {lon}, {int(now.timestamp() * 1000)}, {json.dumps(stations)}, 145, () => 2);
const corr = {{}}; Object.keys(nc).forEach(k => corr[k] = nc[k].factor);
const vc = m.voacapAt({lat}, {lon}, {json.dumps(rows)});
const fc = m.forecast({lat}, {lon}, {int(now.timestamp() * 1000)}, 12, 145, () => 2, corr, vc, 140);
process.stdout.write(JSON.stringify({{nc, fc}}));
"""
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        js = json.loads(res.stdout)
        for pid in py:
            assert abs(js["nc"][pid]["factor"] - py[pid]["factor"]) < 0.0015, (lat, pid)
            assert [s["code"] for s in js["nc"][pid]["stations"]] == [s["code"] for s in py[pid]["stations"]]
        for a, b in zip(py_fc, js["fc"]):
            assert abs(a["fof2"] - b["fof2"]) < 0.011
            for pid in a["paths"]:
                assert abs(a["paths"][pid]["muf"] - b["paths"][pid]["muf"]) < 0.02
                assert a["paths"][pid]["bands"] == b["paths"][pid]["bands"], (lat, a["time"], pid)


def test_js_observed_es_matches_python():
    from radiovaer import es

    fx = Path(__file__).parent / "fixtures"
    rows = [json.loads((fx / f"voacap_lat{lat}.json").read_text()) for lat in (55, 60)]
    cells = es.cells(json.loads((fx / "wspr_es.json").read_text()))
    ev = {"xray": None, "protons": None, "es": cells}
    start = datetime(2026, 10, 12, 11, tzinfo=timezone.utc)
    for lat, lon in ((59.9, 10.7), (57.5, 15.0), (40.4, -3.7)):
        vc = model.voacap_at(lat, lon, rows) if lat > 50 else None
        py = model.forecast(lat, lon, start, 4, 90, lambda _t: 2, voacap=vc, voacap_sfi=110, events=ev)
        script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const vc = {json.dumps(vc)};
process.stdout.write(JSON.stringify(m.forecast({lat}, {lon}, {int(start.timestamp() * 1000)}, 4, 90, () => 2, 1,
  vc, vc ? 110 : null, {json.dumps(ev)})));
"""
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        for a, b in zip(py, json.loads(res.stdout)):
            for pid in a["paths"]:
                assert a["paths"][pid]["bands"] == b["paths"][pid]["bands"], (lat, a["time"], pid)
        assert any(h["paths"]["eu"]["bands"]["10m"]["rating"] >= 2 for h in py) or lat == 57.5


def test_js_half_hour_forecast_matches_python():
    """Halvtimesteg: VOACAP interpoleres mellom hele timer, likt i begge modellene."""
    fx = Path(__file__).parent / "fixtures"
    rows = [json.loads((fx / f"voacap_lat{lat}.json").read_text()) for lat in (55, 60)]
    start = datetime(2026, 10, 12, 9, 47, tzinfo=timezone.utc)
    ev = {"xray": 3e-5, "protons": 250.0}
    for lat, lon, corr, measured in ((59.91, 10.75, 0.8, ["nvis"]), (69.65, 18.96, 1.2, ["nvis", "eu"])):
        vc = model.voacap_at(lat, lon, rows)
        py = model.forecast(lat, lon, start, 96, 150, lambda _t: 3, correction=corr, voacap=vc,
                            voacap_sfi=140, events=ev, measured=measured, step_minutes=30)
        script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const vc = m.voacapAt({lat}, {lon}, {json.dumps(rows)});
const fc = m.forecast({lat}, {lon}, {int(start.timestamp() * 1000)}, 96, 150, () => 3, {corr}, vc, 140,
  {json.dumps(ev)}, {json.dumps(measured)}, 30);
process.stdout.write(JSON.stringify(fc));
"""
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        js = json.loads(res.stdout)
        assert len(py) == len(js) == 96
        assert py[0]["time"] == "2026-10-12T09:30:00Z" and py[1]["time"] == "2026-10-12T10:00:00Z"
        assert any(h["grayline"] for h in py)
        for a, b in zip(py, js):
            assert a["time"] == b["time"]
            assert a["grayline"] == b["grayline"], a["time"]
            for pid in a["paths"]:
                pa, pb = a["paths"][pid], b["paths"][pid]
                assert abs(pa["muf"] - pb["muf"]) < 0.02 and abs(pa["luf"] - pb["luf"]) < 0.02
                assert pa["bands"] == pb["bands"], (lat, lon, a["time"], pid)
                assert pa.get("grayline") == pb.get("grayline"), (lat, lon, a["time"], pid)


def test_half_hour_voacap_lies_between_hours():
    vp = {"muf": [10.0] * 23 + [20.0], "snr": [[0.0, 10.0]] * 23 + [[10.0, 30.0]]}
    half = model.voacap_hour(vp, datetime(2026, 1, 1, 23, 30, tzinfo=timezone.utc))
    assert half == {"muf": [15.0], "snr": [[5.0, 20.0]]}
    whole = model.voacap_hour(vp, datetime(2026, 1, 1, 23, 0, tzinfo=timezone.utc))
    assert whole == {"muf": [20.0], "snr": [[10.0, 30.0]]}
