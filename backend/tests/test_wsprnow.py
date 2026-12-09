"""Justering mot WSPR-spotter siste time: celler, observert rating og virkning i prognosen."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote

import httpx

from radiovaer import model, wsprnow

MODEL_JS = Path(__file__).resolve().parents[2] / "frontend" / "model.js"
NOW = datetime(2026, 12, 1, 18, 5, tzinfo=timezone.utc)
OSLO = (59.91, 10.75)

# Slik wspr.live svarer: én rad per bånd, celle og avstandsklasse.
RAW = {"data": [
    # Oslo-ruta (58–60°N, 8–12°Ø): 20 m hørt i Europa, men ikke på DX.
    {"band": 14, "cy": "29", "cx": "2", "lat": 59.5, "lon": 10.0, "path": "eu", "n": "40", "st": "6", "snr": "38"},
    {"band": 14, "cy": "29", "cx": "2", "lat": 59.7, "lon": 10.4, "path": "x", "n": "5", "st": "2", "snr": "30"},
    # 40 m nær: tre stasjoner med sterke signaler.
    {"band": 7, "cy": "29", "cx": "2", "lat": 59.6, "lon": 10.2, "path": "nvis", "n": "12", "st": "3", "snr": "50"},
    # 10 m: bare én stasjon, for lite til å si noe.
    {"band": 28, "cy": "29", "cx": "2", "lat": 59.6, "lon": 10.2, "path": "eu", "n": "3", "st": "1", "snr": "40"},
    # Langt unna (Tokyo) teller ikke.
    {"band": 14, "cy": "17", "cx": "34", "lat": 35.6, "lon": 139.7, "path": "dx", "n": "20", "st": "9", "snr": "40"},
    # Ukjent bånd hoppes over.
    {"band": 2, "cy": "29", "cx": "2", "lat": 59.6, "lon": 10.2, "path": "eu", "n": "3", "st": "3", "snr": "40"},
]}


def cells():
    return wsprnow.cells(RAW)


def test_cells_merge_paths_and_count_activity():
    cs = {(c["band"], round(c["lat"])): c for c in cells()}
    twenty = cs[("20m", 60)]
    assert twenty["act"] == 6 and twenty["eu"] == [6, 38.0] and "dx" not in twenty and "x" not in twenty
    assert 59.5 < twenty["lat"] < 59.7
    assert cs[("40m", 60)]["nvis"] == [3, 50.0]
    assert ("20m", 36) in cs and len(cs) == 4


def test_fetch_asks_for_last_hour_from_both_ends():
    seen = []

    def handler(request):
        seen.append(unquote(str(request.url)))
        return httpx.Response(200, json=RAW)

    out = wsprnow.fetch_wspr(httpx.Client(transport=httpx.MockTransport(handler)), now=NOW)
    q = seen[0]
    assert "time >= '2026-12-01 17:05:00' AND time < '2026-12-01 18:05:00'" in q
    assert "ARRAY JOIN" in q and "rx_sign" in q and "tx_sign" in q
    assert out["time"] == "2026-12-01T18:05:00Z" and len(out["cells"]) == 4


def test_nowcast_reads_open_quiet_and_unknown():
    wn = model.wspr_nowcast(*OSLO, cells())
    assert wn["eu"]["20m"]["obs"] == 2  # 38 dB-Hz → godt
    assert wn["dx"]["20m"]["obs"] == 0  # seks aktive, ingen hørt på DX
    assert wn["nvis"]["20m"]["obs"] is None  # stillhet på nær-avstand betyr ingenting
    assert wn["nvis"]["40m"]["obs"] == 3
    assert wn["eu"]["10m"]["obs"] is None  # én stasjon er for lite
    assert "40m" in wn["dx"] and wn["dx"]["40m"]["obs"] is None  # tre aktive er for lite til «stille»
    assert model.wspr_nowcast(-33.9, 151.2, cells()) == {}


def test_target_moves_at_most_one_step_up_and_caps_quiet_bands():
    assert model.wspr_target(0, 3) == 1
    assert model.wspr_target(3, 1) == 2
    assert model.wspr_target(2, 2) == 2
    assert model.wspr_target(3, 0) == 1
    assert model.wspr_target(0, 0) == 0


def _hours(ratings: list[int], start=datetime(2026, 12, 1, 18, tzinfo=timezone.utc)):
    return [{"time": (start + timedelta(hours=i)).isoformat().replace("+00:00", "Z"),
             "paths": {"dx": {"bands": {"20m": {"rating": r, "es": False}}}}} for i, r in enumerate(ratings)]


def test_apply_shifts_and_decays():
    obs = {"dx": {"20m": {"obs": 0}}}
    hs = model.apply_wspr(_hours([3, 3, 3, 3, 2]), obs, NOW)
    assert [h["paths"]["dx"]["bands"]["20m"]["rating"] for h in hs] == [1, 2, 2, 3, 2]
    assert hs[0]["paths"]["dx"]["bands"]["20m"]["wspr"] == -2 and "wspr" not in hs[3]["paths"]["dx"]["bands"]["20m"]
    up = model.apply_wspr(_hours([0, 0, 0]), {"dx": {"20m": {"obs": 3}}}, NOW)
    assert [h["paths"]["dx"]["bands"]["20m"]["rating"] for h in up] == [1, 1, 0]


def test_apply_ignores_stale_spots():
    hs = model.apply_wspr(_hours([3, 3]), {"dx": {"20m": {"obs": 0}}}, NOW - timedelta(hours=3))
    assert [h["paths"]["dx"]["bands"]["20m"]["rating"] for h in hs] == [3, 3]


def test_js_matches_python():
    start = datetime(2026, 12, 1, 18, tzinfo=timezone.utc)
    py_hours = model.forecast(*OSLO, start, 6, 150, lambda _t: 2)
    wn = model.wspr_nowcast(*OSLO, cells())
    script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const cells = {json.dumps(cells())};
const wn = m.wsprNowcast({OSLO[0]}, {OSLO[1]}, cells);
const hours = m.forecast({OSLO[0]}, {OSLO[1]}, {int(start.timestamp() * 1000)}, 6, 150, () => 2);
m.applyWspr(hours, wn, {int(NOW.timestamp() * 1000)});
process.stdout.write(JSON.stringify({{wn: wn, hours: hours}}));
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    js = json.loads(res.stdout)
    assert js["wn"] == json.loads(json.dumps(wn))
    model.apply_wspr(py_hours, wn, NOW)
    changed = 0
    for a, b in zip(py_hours, js["hours"]):
        for pid in a["paths"]:
            assert a["paths"][pid]["bands"] == b["paths"][pid]["bands"], (a["time"], pid)
            changed += sum("wspr" in x for x in a["paths"][pid]["bands"].values())
    assert changed > 0
