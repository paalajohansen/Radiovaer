"""Spotter fra PSKReporter, RBN og DX-cluster: celler, sammenslåing og virkning i prognosen."""

import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from radiovaer import model, spots
from tests.test_wsprnow import NOW as WSPR_TIME, cells as wspr_cells

FX = Path(__file__).parent / "fixtures"
MODEL_JS = Path(__file__).resolve().parents[2] / "frontend" / "model.js"
OSLO = (59.91, 10.75)
NOW = datetime(2026, 12, 8, 20, 10, tzinfo=timezone.utc)


def xml() -> str:
    return (FX / "pskr_jo59.xml").read_text()


def rbn() -> dict:
    return json.loads((FX / "hamqth_rbn.json").read_text())


def dxc() -> dict:
    return json.loads((FX / "hamqth_spots.json").read_text())


def all_cells() -> dict:
    return {
        "pskr": spots.build_cells(spots.pskr_reports(xml()), "pskr"),
        "rbn": spots.build_cells(spots.rbn_reports(rbn()), "rbn"),
        "dxc": spots.build_cells(spots.dxc_reports(dxc(), NOW - timedelta(hours=1)), "dxc"),
    }


def all_links() -> dict:
    return {
        "pskr": spots.build_links(spots.pskr_reports(xml()), "pskr"),
        "rbn": spots.build_links(spots.rbn_reports(rbn()), "rbn"),
        "dxc": spots.build_links(spots.dxc_reports(dxc(), NOW - timedelta(hours=1)), "dxc"),
    }


def test_locator_and_band():
    assert spots.locator_latlon("JO59") == (59.5, 11.0)
    lat, lon = spots.locator_latlon("jo59jw")
    assert abs(lat - 59.9375) < 1e-6 and abs(lon - 10.7917) < 1e-3
    assert spots.locator_latlon("JO59bf12") == spots.locator_latlon("JO59bf")
    assert spots.locator_latlon("") is None and spots.locator_latlon("ZZ99") is None
    assert spots.band_of(14074.0) == "20m" and spots.band_of(144174.0) is None


def test_pskr_cells():
    reps = spots.pskr_reports(xml())
    # Uten lokator og utenfor HF-båndene tas ikke med.
    assert len(reps) == 9
    assert reps[0][-1] == -4 + spots.PSKR_DBHZ
    cells = spots.build_cells(reps, "pskr")
    home = [c for c in cells if c["band"] == "20m" and abs(c["lat"] - 59.9) < 1 and abs(c["lon"] - 10.5) < 2]
    assert home and all(c["src"] == "pskr" for c in cells)
    c = home[0]
    # LA9GX og LA1AB hørt i Europa, LA1AB hørte USA.
    assert c["eu"][0] == 2 and c["dx"][0] == 1 and c["act"] == 2
    assert spots.pskr_reports(xml(), since=1796760300) and len(spots.pskr_reports(xml(), since=1796760300)) < len(reps)


def test_rbn_and_dxc_cells():
    reps = spots.rbn_reports(rbn())
    # Ukjent posisjon (UNKNOWN1, NOWHERE) hoppes over.
    assert len(reps) == 7
    assert spots.rbn_reports(rbn(), min_age=200) and len(spots.rbn_reports(rbn(), min_age=200)) == 2
    c = all_cells()
    la7x = [x for x in c["rbn"] if x["band"] == "20m" and x["lat"] == 59.5 and x["lon"] == 11.0][0]
    assert la7x["dx"][0] == 2 and la7x["eu"][0] == 1 and la7x["dx"][1] == 9 + spots.RBN_DBHZ  # median av 9, 12 (LA7X) og 8 (LA6TPA→JA)
    d = c["dxc"]
    # VK2XX er eldre enn en time; PP5DKD har ingen posisjon.
    assert {x["band"] for x in d} == {"20m", "15m"}
    assert all(x["act"] == 0 and x.get("dx", [0, None])[1] is None for x in d)


def test_nowcast_with_sources():
    c = all_cells()
    cells = c["pskr"] + c["rbn"] + c["dxc"]
    wn = model.wspr_nowcast(*OSLO, cells)
    o = wn["dx"]["20m"]
    assert o["open"] and o["obs"] >= 1 and set(o["src"]) >= {"pskr", "rbn", "dxc"}
    # 15 m DX bare fra DX-cluster: åpent, men uten SNR.
    o15 = wn["dx"]["15m"]
    assert o15["open"] is False or o15["snr"] is None
    only_dxc = model.wspr_nowcast(*OSLO, c["dxc"] * 5)
    assert only_dxc["dx"]["15m"]["open"] and only_dxc["dx"]["15m"]["obs"] is None


def _hours(ratings):
    return [{"time": (NOW + timedelta(hours=i)).isoformat().replace("+00:00", "Z"),
             "paths": {"dx": {"bands": {"20m": {"rating": r, "es": False}}}}} for i, r in enumerate(ratings)]


def test_open_without_snr_lifts_closed_band():
    hs = model.apply_wspr(_hours([0, 0, 0, 0]), {"dx": {"20m": {"obs": None, "open": True}}}, NOW)
    assert [h["paths"]["dx"]["bands"]["20m"]["rating"] for h in hs] == [1, 1, 0, 0]
    hs = model.apply_wspr(_hours([2, 2]), {"dx": {"20m": {"obs": None, "open": True}}}, NOW)
    assert [h["paths"]["dx"]["bands"]["20m"]["rating"] for h in hs] == [2, 2]


def test_merge_spots():
    a = {"time": "2026-12-08T20:00:00Z", "cells": [1]}
    b = {"time": "2026-12-08T20:05:00Z", "cells": [2, 3]}
    old = {"time": "2026-12-08T17:00:00Z", "cells": [9]}
    m = model.merge_spots([a, None, b, old])
    assert m == {"time": "2026-12-08T20:00:00Z", "cells": [1, 2, 3], "links": [], "link_srcs": []}
    a["links"], a["link_srcs"] = [{"n": 1}], ["rbn"]
    b["links"], b["link_srcs"] = [], ["wspr", "rbn"]
    m = model.merge_spots([a, b])
    assert m["links"] == [{"n": 1}] and m["link_srcs"] == ["rbn", "wspr"]
    assert model.merge_spots([None]) is None


def test_fetch_spots_static():
    def handler(req):
        if req.url.path.endswith("/rbn"):
            return httpx.Response(200, json=rbn())
        if req.url.path.endswith("/spots"):
            return httpx.Response(200, json=dxc())
        return httpx.Response(404)
    out = spots.fetch_spots(httpx.Client(transport=httpx.MockTransport(handler)), now=NOW)
    assert set(out["sources"]) == {"rbn", "dxc"} and out["time"] == "2026-12-08T20:10:00Z"
    assert out["cells"] and {c["src"] for c in out["cells"]} == {"rbn", "dxc"}
    assert "rbn" in spots.summary(out)

    def broken(req):
        return httpx.Response(500) if req.url.path.endswith("/rbn") else handler(req)
    out = spots.fetch_spots(httpx.Client(transport=httpx.MockTransport(broken)), now=NOW)
    assert set(out["sources"]) == {"dxc"}


@pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")
def test_php_matches_python():
    c = all_cells()
    wspr_set = {"time": WSPR_TIME.isoformat().replace("+00:00", "Z"), "cells": wspr_cells()}
    sets = [wspr_set, {"time": "2026-12-08T20:10:00Z", "cells": c["pskr"] + c["rbn"] + c["dxc"]}]
    job = {"xml": xml(), "rbn": rbn(), "dxc": dxc(), "since": "2026-12-08T19:10:00Z",
           "lat": OSLO[0], "lon": OSLO[1], "sets": sets}
    res = subprocess.run(["php", str(Path(__file__).parent / "php" / "run_spots.php")],
                         input=json.dumps(job), capture_output=True, text=True, check=True)
    php = json.loads(res.stdout)
    for k in ("pskr", "rbn", "dxc"):
        assert php[k] == c[k], k
    assert php["links"] == all_links(), "links"
    assert php["square"] == "JO59"
    assert php["url"] == spots.pskr_url("JO59")
    merged = model.merge_spots(sets)
    assert php["merged"] == merged
    assert php["wn"] == json.loads(json.dumps(model.wspr_nowcast(*OSLO, merged["cells"])))


@pytest.mark.skipif(shutil.which("node") is None, reason="node er ikke installert")
def test_js_matches_python():
    c = all_cells()
    sets = [{"time": "2026-12-08T20:00:00Z", "cells": wspr_cells()},
            {"time": "2026-12-08T20:10:00Z", "cells": c["pskr"] + c["rbn"] + c["dxc"]}]
    start = datetime(2026, 12, 8, 20, tzinfo=timezone.utc)
    script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const merged = m.mergeSpots({json.dumps(sets)});
const wn = m.wsprNowcast({OSLO[0]}, {OSLO[1]}, merged.cells);
const hours = m.forecast({OSLO[0]}, {OSLO[1]}, {int(start.timestamp() * 1000)}, 6, 150, () => 2);
m.applyWspr(hours, wn, Date.parse(merged.time));
process.stdout.write(JSON.stringify({{merged: merged, wn: wn, hours: hours}}));
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    js = json.loads(res.stdout)
    merged = model.merge_spots(sets)
    assert js["merged"] == merged
    wn = model.wspr_nowcast(*OSLO, merged["cells"])
    assert js["wn"] == json.loads(json.dumps(wn))
    py = model.apply_wspr(model.forecast(*OSLO, start, 6, 150, lambda _t: 2), wn,
                          datetime.fromisoformat(merged["time"].replace("Z", "+00:00")))
    for a, b in zip(py, js["hours"]):
        for pid in a["paths"]:
            assert a["paths"][pid]["bands"] == b["paths"][pid]["bands"], (a["time"], pid)


@pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")
def test_php_calib_groups():
    code = """<?php
require 'frontend/api/v1/lib/model.php'; require 'frontend/api/v1/lib/wspr.php'; require 'frontend/api/v1/lib/spots.php';
use Radiovaer as M;
$x = file_get_contents('backend/tests/fixtures/pskr_jo59.xml');
$r = json_decode(file_get_contents('backend/tests/fixtures/hamqth_rbn.json'), true);
echo json_encode(['pskr' => M\\spots_groups(M\\pskr_reports($x), 'JO59'), 'rbn' => M\\spots_groups(M\\rbn_reports($r)),
  'fns' => array_keys(M\\spots_calib_sources())]);
"""
    root = Path(__file__).resolve().parents[2]
    res = subprocess.run(["php"], input=code, capture_output=True, text=True, check=True, cwd=root)
    out = json.loads(res.stdout)
    assert out["fns"] == ["rbn", "dxc", "pskr"]
    assert {g["loc"] for g in out["pskr"]} == {"JO59"}
    g = [g for g in out["pskr"] if g["band"] == "40m"][0]
    assert g["path"] == "nvis" and g["tx"] == 2 and g["rx"] == 3 and g["pwr"] is None and g["snr"] == 35.0
    assert all(set(g) == {"band", "loc", "lat", "lon", "path", "n", "tx", "rx", "km", "snr", "pwr"} for g in out["rbn"])
