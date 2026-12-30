"""Kalibreringen mot WSPR over tid: oppslag og bruk i modellen, likt i Python, JS og PHP."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from radiovaer import model
from tests.test_php_parity import NBLOCK, compare, make_cal, rows

FX = Path(__file__).parent / "fixtures"
MODEL_JS = Path(__file__).resolve().parents[2] / "frontend" / "model.js"


def test_cell_follows_solar_time_zone_and_kp():
    t = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    assert model.calibration_cell(0.0, 0.0, t, 2) == (4, 0, 0)  # soltid 12, ekvator
    assert model.calibration_cell(59.9, 10.75, t, 5)[1:] == (2, 1)  # Oslo er nordlig sone
    assert model.calibration_cell(40.0, -105.0, t, 1)[0] == 1  # soltid 5
    assert model.calibration_cell(0.0, 179.0, datetime(2026, 12, 8, 23, 0, tzinfo=timezone.utc), 1)[0] == 3


def test_no_calibration_changes_nothing():
    vc = model.voacap_at(59.91, 10.75, rows())
    t = datetime(2026, 10, 11, tzinfo=timezone.utc)
    a = model.forecast(59.91, 10.75, t, 24, 130, lambda _t: 2, voacap=vc)
    zero = {"snr": {p: {b: [[[0.0, 0.0]] * 3] * NBLOCK for b in v} for p, v in make_cal()["snr"].items()}}
    assert model.forecast(59.91, 10.75, t, 24, 130, lambda _t: 2, voacap=vc, calibration=zero) == a
    assert model.forecast(59.91, 10.75, t, 24, 130, lambda _t: 2, voacap=vc, calibration=None) == a


def test_offsets_move_ratings_the_right_way():
    vc = model.voacap_at(59.91, 10.75, rows())
    t = datetime(2026, 10, 11, 10, tzinfo=timezone.utc)

    def total(scale):
        cal = {"snr": {p: {b.name: [[[scale] * 2] * 3] * NBLOCK for b in model.VOACAP_BANDS}
                       for p in ("nvis", "eu", "dx")}}
        fc = model.forecast(59.91, 10.75, t, 24, 130, lambda _t: 2, voacap=vc, calibration=cal)
        return sum(b["rating"] for h in fc for pd in h["paths"].values() for b in pd["bands"].values())

    assert total(-12) < total(0) < total(12)


def test_trace_gives_raw_snr_without_calibration():
    vc = model.voacap_at(59.91, 10.75, rows())
    t = datetime(2026, 10, 11, 10, tzinfo=timezone.utc)
    a = model.forecast(59.91, 10.75, t, 1, 130, lambda _t: 2, voacap=vc, trace=True)
    b = model.forecast(59.91, 10.75, t, 1, 130, lambda _t: 2, voacap=vc, trace=True, calibration=make_cal())
    assert a[0]["paths"]["eu"]["snr"] == b[0]["paths"]["eu"]["snr"]
    assert set(a[0]["paths"]["eu"]["snr"]) == {x.name for x in model.VOACAP_BANDS} | {"160m"}
    assert "snr" not in model.forecast(59.91, 10.75, t, 1, 130, lambda _t: 2, voacap=vc)[0]["paths"]["eu"]


@pytest.mark.parametrize("lat,lon,kp,start", [
    (59.91, 10.75, 2, "2026-10-11T00:00:00Z"), (69.65, 18.96, 6, "2026-01-15T06:00:00Z"),
    (-33.87, 151.21, 4, "2026-12-21T12:00:00Z"), (40.0, -105.0, 1, "2026-06-20T03:30:00Z"),
])
@pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")
def test_php_matches_python(lat, lon, kp, start):
    compare({"lat": lat, "lon": lon, "start": start, "hours": 30, "sfi": 130, "kp": kp, "rows": rows(),
             "measured": ["nvis"], "corr": 0.9, "cal": make_cal(), "trace": True})
    compare({"lat": lat, "lon": lon, "start": start, "hours": 30, "sfi": 130, "kp": kp, "rows": rows(),
             "cal": make_cal(2.5), "step": 30, "events": {"xray": 3e-5, "protons": None}})


@pytest.mark.parametrize("lat,lon,kp", [(59.91, 10.75, 2), (69.65, 18.96, 6), (-33.87, 151.21, 4)])
def test_js_matches_python(lat, lon, kp):
    start = datetime(2026, 10, 11, 7, 30, tzinfo=timezone.utc)
    vc = model.voacap_at(lat, lon, rows())
    for cal in (make_cal(), make_cal(2.5)):
        py = model.forecast(lat, lon, start, 48, 130, lambda _t: kp, correction=0.9, voacap=vc, voacap_sfi=140,
                            step_minutes=30, calibration=cal, trace=True)
        script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const vc = m.voacapAt({lat}, {lon}, {json.dumps(rows())});
const out = m.forecast({lat}, {lon}, {int(start.timestamp() * 1000)}, 48, 130, () => {kp}, 0.9, vc, 140, null, [], 30,
  {json.dumps(cal)}, true);
process.stdout.write(JSON.stringify(out));
"""
        js = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
        for a, b in zip(py, js):
            for pid, pa in a["paths"].items():
                pb = b["paths"][pid]
                assert pa["bands"] == pb["bands"], (a["time"], pid)
                assert abs(pa["luf"] - pb["luf"]) < 0.011
                assert all(abs(pa["snr"][k] - pb["snr"][k]) < 0.11 for k in pa["snr"])
