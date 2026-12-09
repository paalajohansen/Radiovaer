"""Nordlys- og polkalottdempning langs banen, og OVATION-varselet."""

from __future__ import annotations

import json
import math
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import httpx

from radiovaer import model, ovation

MODEL_JS = Path(__file__).resolve().parents[2] / "frontend" / "model.js"
OSLO = (59.91, 10.75)
TROMSO = (69.65, 18.96)


def noaa_ovation(ring: tuple[float, float] = (64, 70), pct: int = 60, t: str = "2026-12-08T20:30:00Z") -> dict:
    """OVATION-fil i NOAAs format med en jevn ring (geografisk) mellom breddegradene i `ring`."""
    coords = [[lon, lat, pct if ring[0] <= abs(lat) <= ring[1] else 1]
              for lon in range(360) for lat in range(-90, 91)]
    return {"Observation Time": "2026-12-08T19:50:00Z", "Forecast Time": t,
            "Data Format": "[Longitude, Latitude, Aurora]", "coordinates": coords, "type": "MultiPoint"}


def test_parse_keeps_high_latitudes_and_merges_longitudes():
    ov = ovation.parse(noaa_ovation())
    assert ov["time"] == "2026-12-08T20:30:00Z" and ov["observed"] == "2026-12-08T19:50:00Z"
    assert len(ov["north"]) == 91 - ovation.LAT0 and len(ov["north"][0]) == 360 // ovation.LON_STEP
    assert model.ovation_at(ov, 67.2, 18.9) == 60 and model.ovation_at(ov, 60.0, 10.0) == 1
    assert model.ovation_at(ov, -66.0, -100.0) == 60 and model.ovation_at(ov, 30.0, 0.0) == 0
    assert ovation.summary(ov).endswith("60 % i nord")
    assert len(json.dumps(ov, separators=(",", ":"))) < 60_000


def test_fetch_ovation_uses_noaa_url():
    def handler(request):
        assert request.url.path.endswith("ovation_aurora_latest.json")
        return httpx.Response(200, json=noaa_ovation())
    ov = ovation.fetch_ovation(httpx.Client(transport=httpx.MockTransport(handler)))
    assert ov["lat0"] == ovation.LAT0


def test_mlt_follows_ut_plus_about_two_hours_in_scandinavia():
    for h in range(0, 24, 3):
        t = datetime(2026, 12, 8, h, tzinfo=timezone.utc)
        m = model.mlt(model.geomag_lon(*TROMSO), model.subsolar_mlon(t))
        assert abs(((m - h - 2.5) + 12) % 24 - 12) < 1.0, (h, m)


def test_oval_moves_south_and_strengthens_with_kp():
    # Rundt magnetisk midnatt: ved Kp 2 er det bare dempning langt nord; ved Kp 7 også sør for Oslo.
    assert model.oval_a30(57, 0, 2) < 0.01 and model.oval_a30(57, 0, 7) > 0.5
    assert model.oval_a30(64, 0, 5) > model.oval_a30(64, 0, 3) > model.oval_a30(64, 0, 1) == 0
    # Morgensiden demper mer enn kveldssiden.
    assert model.oval_a30(62, 6, 5) > 2 * model.oval_a30(62, 18, 5)


def test_storm_damps_northern_paths_from_oslo_but_not_southern():
    t = datetime(2026, 12, 8, 23, tzinfo=timezone.utc)  # rundt magnetisk midnatt i Norge
    fc = model.forecast(*OSLO, t, 1, 130, lambda _t: 5)[0]["paths"]
    ab = fc["dx"]["absorb"]
    assert ab["cause"] == ["aurora"]
    north, south = max(ab["k"][0], ab["k"][1], ab["k"][7]), ab["k"][4]
    assert north > 3 * south and north / 14.2 ** 2 > 3  # mer enn 3 dB på 20 m nordover
    assert "absorb" not in model.forecast(*OSLO, t, 1, 130, lambda _t: 1)[0]["paths"]["dx"]


def test_inside_the_oval_everything_is_damped_and_ratings_drop():
    t = datetime(2026, 10, 12, 8, tzinfo=timezone.utc)  # morgensiden i Tromsø
    calm = model.forecast(*TROMSO, t, 1, 130, lambda _t: 1)[0]["paths"]
    storm = model.forecast(*TROMSO, t, 1, 130, lambda _t: 5)[0]["paths"]
    assert min(storm["nvis"]["absorb"]["k"]) > 0
    assert storm["nvis"]["bands"]["60m"]["rating"] < calm["nvis"]["bands"]["60m"]["rating"]
    assert storm["eu"]["bands"]["80m"]["rating"] < calm["eu"]["bands"]["80m"]["rating"]
    assert storm["eu"]["luf"] > calm["eu"]["luf"] + 3


def test_ovation_overrides_kp_oval_now_and_fades_out():
    ov = ovation.parse(noaa_ovation(ring=(55, 62), pct=80, t="2026-12-08T23:00:00Z"))
    t = datetime(2026, 12, 8, 23, tzinfo=timezone.utc)
    # Kp sier rolig, men OVATION ser nordlyset over Sør-Norge: nær-avstanden i Oslo dempes nå,
    # og effekten klinger av mot Kp-modellen utover natta.
    fc = model.forecast(*OSLO, t, 12, 130, lambda _t: 1, events={"ovation": ov})
    k = [h["paths"]["nvis"].get("absorb", {"k": [0]})["k"][0] for h in fc]
    assert k[0] == round(2 * 900 * model.OVATION_DB * (80 - model.OVATION_MIN))
    assert k[0] > k[3] > k[8] and k[11] < 0.05 * k[0]
    # For gammelt varsel brukes ikke.
    old = ovation.parse(noaa_ovation(ring=(55, 62), pct=80, t="2026-12-08T18:00:00Z"))
    assert model.forecast(*OSLO, t, 1, 130, lambda _t: 1, events={"ovation": old}) == \
        model.forecast(*OSLO, t, 1, 130, lambda _t: 1)


def test_quiet_low_latitudes_skip_absorption():
    t = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    ov = ovation.parse(noaa_ovation())
    fc = model.forecast(1.35, 103.8, t, 2, 130, lambda _t: 3, events={"ovation": ov})
    assert all("absorb" not in pd for h in fc for pd in h["paths"].values())


def test_js_absorption_matches_python():
    ov = ovation.parse(noaa_ovation(ring=(58, 66), pct=50, t="2026-12-08T22:10:00Z"))
    start = datetime(2026, 12, 8, 22, tzinfo=timezone.utc)
    ev = {"xray": 2e-4, "protons": 300.0, "ovation": ov}
    cases = [(OSLO, 4), (TROMSO, 6), ((52.5, 13.4), 7), ((64.8, -147.7), 5)]
    py = [model.forecast(*pos, start, 16, 140, lambda _t, kp=kp: kp, events=ev, step_minutes=30) for pos, kp in cases]
    script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const ev = {json.dumps(ev)}, cases = {json.dumps([[list(p), kp] for p, kp in cases])};
process.stdout.write(JSON.stringify(cases.map(c => m.forecast(c[0][0], c[0][1], {int(start.timestamp() * 1000)}, 16, 140, () => c[1], 1, null, null, ev, [], 30))));
"""
    js = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    seen = 0
    for pf, jf in zip(py, js):
        for a, b in zip(pf, jf):
            for pid, pa in a["paths"].items():
                pb = b["paths"][pid]
                assert pa["bands"] == pb["bands"] and abs(pa["luf"] - pb["luf"]) < 0.011, (a["time"], pid)
                assert ("absorb" in pa) == ("absorb" in pb), (a["time"], pid)
                if "absorb" in pa:
                    seen += 1
                    assert pa["absorb"]["cause"] == pb["absorb"]["cause"]
                    assert all(abs(x - y) <= 1 for x, y in zip(pa["absorb"]["k"], pb["absorb"]["k"]))
    assert seen > 20
