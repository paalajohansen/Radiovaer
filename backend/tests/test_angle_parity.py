"""Sjekker vinkelkalkulatoren: frontend/angle.js og API-et frontend/api/v1/angle.php skal svare likt,
og svarene skal være fysisk rimelige."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ANGLE_JS = ROOT / "frontend" / "angle.js"
ANGLE_PHP = ROOT / "frontend" / "api" / "v1" / "angle.php"

NOW = 1764622800000  # 2025-12-01T21:00Z
LIVE = {"sfi": 150, "kp_now": 2, "kp_series": [{"time": "2025-12-01T18:00:00Z", "kp": 3.33, "observed": True}]}
STATIONS = [
    {"code": "JR055", "name": "Juliusruh", "lat": 54.6, "lon": 13.4, "time": "2025-12-01T20:45:00Z", "fof2": 3.4, "hmf2": 285.0, "cs": 90},
    {"code": "TR169", "name": "Tromsø", "lat": 69.6, "lon": 19.2, "time": "2025-12-01T20:30:00Z", "fof2": 2.6, "cs": 70},
    {"code": "OLD01", "name": "Gammel", "lat": 60.0, "lon": 11.0, "time": "2025-12-01T10:00:00Z", "fof2": 9.0, "cs": 90},
]
CASES = [
    # (km, mhz, lat, lon, az, timer fra NOW)
    (418, 1.853, 59.91, 10.75, None, 0),
    (418, 1.853, 59.91, 10.75, None, -9),
    (418, 7.1, 59.91, 10.75, 180, -9),
    (150, 3.65, 63.43, 10.39, None, -10),
    (2500, 14.2, 59.91, 10.75, 225, -8),
    (6500, 21.2, 59.91, 10.75, 270, -6),
    (1200, 3.65, 69.65, 18.96, 200, 2),
    (900, 10.12, -33.87, 151.21, 0, 0),
]


def opts(case):
    km, mhz, lat, lon, az, dh = case
    return {"km": km, "mhz": mhz, "lat": lat, "lon": lon, "az": az, "t": NOW + dh * 3600_000, "now": NOW,
            "live": LIVE, "stations": STATIONS}


def run_js(cases):
    script = f"""
const a = require({json.dumps(str(ANGLE_JS))});
const cases = {json.dumps([opts(c) for c in cases])};
process.stdout.write(JSON.stringify(cases.map(o => a.takeoff(o))));
"""
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)


def run_php(cases):
    script = f"""
require {json.dumps(str(ANGLE_PHP))};
$cases = json_decode({json.dumps(json.dumps([opts(c) for c in cases]))}, true);
echo json_encode(array_map('takeoff', $cases));
"""
    res = subprocess.run(["php", "-r", script], capture_output=True, text=True, check=True,
                         env={"RADIOVAER_ANGLE_TEST": "1", "PATH": "/usr/bin:/bin"})
    return json.loads(res.stdout)


def close(a, b, path=""):
    if isinstance(a, dict):
        assert set(a) == set(b), path
        for k in a:
            close(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        assert len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b)):
            close(x, y, f"{path}[{i}]")
    elif isinstance(a, (int, float)) and not isinstance(a, bool):
        assert abs(a - b) <= 0.011 + 1e-9, f"{path}: {a} != {b}"
    else:
        assert a == b, f"{path}: {a!r} != {b!r}"


@pytest.mark.skipif(shutil.which("php") is None, reason="php mangler")
def test_php_matches_js():
    js, php = run_js(CASES), run_php(CASES)
    for a, b in zip(js, php):
        close(a, b)


def test_418_km_160_m():
    night, day = run_js([CASES[0], CASES[1]])
    # Om natta går 1,85 MHz gjennom E-laget og reflekteres i F2.
    assert night["best"]["layer"] == "F2" and night["best"]["hops"] == 1
    assert 35 < night["best"]["elevation"] < 65
    # Juliusruh og Tromsø er ferske og nær nok; den gamle målingen teller ikke.
    assert set(night["ionosondes"]) == {"JR055", "TR169"} and night["hmf2_measured"]
    # Midt på dagen reflekterer E-laget 160 m på denne avstanden.
    assert day["best"]["layer"] == "E" and not day["hmf2_measured"]


def test_virtual_height_gives_higher_angle_than_real():
    for r in run_js(CASES):
        for m in r["modes"]:
            if m["status"] == "penetrates":
                assert "elevation" not in m
                continue
            assert m["virtual_height"] >= m["real_height"]
            assert m["elevation"] >= m["elevation_real_height"]
            assert m["elevation"] >= 3


def test_long_paths_need_more_hops_and_low_angles():
    r = run_js([CASES[5]])[0]
    f2 = [m for m in r["modes"] if m["layer"] == "F2"]
    assert f2[0]["hops"] >= 2 and f2[0]["elevation"] < 15


LOCATORS = ["JO59", "jo59jw", "JO59JW12", "JP99xx", "RR99xx", "AA00aa", "FN20xr", "QF56od"]


@pytest.mark.skipif(shutil.which("php") is None, reason="php mangler")
def test_locator_php_matches_js():
    pts = [(59.91, 10.75), (69.65, 18.96), (-33.87, 151.21), (40.71, -74.0)]
    js = json.loads(subprocess.run(["node", "-e", f"""
const a = require({json.dumps(str(ANGLE_JS))});
const L = {json.dumps(LOCATORS)}, P = {json.dumps(pts)};
process.stdout.write(JSON.stringify({{ ll: L.map(a.locatorToLatLon), loc: P.map(p => a.toLocator(p[0], p[1])),
  br: P.map(p => a.bearing(59.91, 10.75, p[0], p[1])) }}));
"""], capture_output=True, text=True, check=True).stdout)
    php = json.loads(subprocess.run(["php", "-r", f"""
require {json.dumps(str(ANGLE_PHP))};
$L = json_decode({json.dumps(json.dumps(LOCATORS))}, true); $P = json_decode({json.dumps(json.dumps(pts))}, true);
echo json_encode(['ll' => array_map('locator_to_latlon', $L), 'loc' => array_map(fn($p) => to_locator($p[0], $p[1]), $P),
  'br' => array_map(fn($p) => bearing(59.91, 10.75, $p[0], $p[1]), $P)]);
"""], capture_output=True, text=True, check=True, env={"RADIOVAER_ANGLE_TEST": "1", "PATH": "/usr/bin:/bin"}).stdout)
    close(js, php)
    assert js["loc"][0] == "JO59jv"
    lat, lon = js["ll"][1]
    assert abs(lat - 59.9375) < 1e-6 and abs(lon - 10.7917) < 1e-3
    assert js["ll"][2] is not None and js["ll"][4] is not None
    assert 285 < js["br"][3] < 300   # Oslo → New York går mot vest-nordvest


def test_invalid_locators_rejected():
    out = json.loads(subprocess.run(["node", "-e", f"""
const a = require({json.dumps(str(ANGLE_JS))});
process.stdout.write(JSON.stringify(["", "JO5", "SS00", "JO59yy", "JO59jw1", "59.9,10.7"].map(a.locatorToLatLon)));
"""], capture_output=True, text=True, check=True).stdout)
    assert out == [None] * 6
