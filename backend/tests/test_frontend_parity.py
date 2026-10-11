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
