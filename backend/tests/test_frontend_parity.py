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
            for pid, pa in a["paths"].items():
                pb = b["paths"][pid]
                assert abs(pa["muf"] - pb["muf"]) < 0.011
                assert abs(pa["luf"] - pb["luf"]) < 0.011
                assert pa["bands"] == pb["bands"], (lat, lon, a["time"], pid)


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
    for lat, lon, kp, corr in ((59.91, 10.75, 1, 1.0), (58.0, 22.0, 7, 0.75), (55.0, 3.0, 4, 1.3), (68.0, 20.0, 7, 0.9)):
        vc = model.voacap_at(lat, lon, rows)
        py = model.forecast(lat, lon, start, 30, 130, lambda _t: kp, correction=corr, voacap=vc)
        script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const vc = m.voacapAt({lat}, {lon}, {json.dumps(rows)});
const fc = m.forecast({lat}, {lon}, {int(start.timestamp() * 1000)}, 30, 130, () => {kp}, {corr}, vc);
process.stdout.write(JSON.stringify(fc));
"""
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        js = json.loads(res.stdout)
        for a, b in zip(py, js):
            for pid in a["paths"]:
                pa, pb = a["paths"][pid], b["paths"][pid]
                assert abs(pa["muf"] - pb["muf"]) < 0.02 and abs(pa["luf"] - pb["luf"]) < 0.02
                assert pa["bands"] == pb["bands"], (lat, lon, a["time"], pid)
