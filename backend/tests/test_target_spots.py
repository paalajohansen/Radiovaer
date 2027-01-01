"""Spotpar mellom stedet og målet: lenker, virkning på prognosen mot målet og samme svar i Python, JS og PHP."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from radiovaer import model, spots
from tests.test_spots import NOW, all_links, dxc, rbn, xml

MODEL_JS = Path(__file__).resolve().parents[2] / "frontend" / "model.js"
ROOT = Path(__file__).resolve().parents[2]
OSLO = (59.91, 10.75)
NEW_YORK = (40.71, -74.0)
TOKYO = (35.68, 139.69)
VERDAL = (63.79, 11.48)
T = NOW.isoformat().replace("+00:00", "Z")


def test_links_pair_both_ends_and_skip_short_paths():
    reps = spots.pskr_reports(xml())
    links = spots.build_links(reps, "pskr")
    # Under 400 km (LA9GX → LA3Q, LA5Y) blir ikke lenker.
    assert all(model.distance_km(*x["a"], *x["b"]) >= spots.LINK_MIN_KM for x in links)
    # K1ABC (FN42) og W2XYZ (FN31pr) hørt av LA1AB: to lenker USA–Oslo (to celler i USA).
    us = sorted((x for x in links if x["band"] == "20m" and x["a"][1] < -60), key=lambda x: x["a"])
    assert len(us) == 2 and all(x["n"] == 1 and x["src"] == "pskr" for x in us)
    assert [x["snr"] for x in us] == [-21 + spots.PSKR_DBHZ, -18 + spots.PSKR_DBHZ]
    assert all(abs(x["b"][0] - 59.94) < 0.01 for x in us)
    # Retningen spiller ingen rolle: samme par andre veien gir samme lenke.
    flipped = [(b, la2, lo2, k2, la1, lo1, k1, s) for b, la1, lo1, k1, la2, lo2, k2, s in reps]
    assert spots.build_links(flipped, "pskr") == links
    rl = all_links()["rbn"]
    la7x = [x for x in rl if x["band"] == "20m" and x["b"] == [59.5, 11.0] and x["a"][1] < -60]
    assert la7x and sum(x["n"] for x in la7x) == 2  # W3LPL og K3LR


def _spots(links, cells=(), link_srcs=("pskr", "rbn", "dxc")):
    return {"time": T, "cells": list(cells), "links": list(links), "link_srcs": list(link_srcs)}


def test_target_spots_find_pairs_toward_the_target_only():
    lk = all_links()
    sp = _spots(lk["pskr"] + lk["rbn"] + lk["dxc"])
    ny = model.target_spots(*OSLO, model.target_path(*OSLO, *NEW_YORK), sp)["target"]
    o = ny["20m"]
    assert o["open"] and o["obs"] >= 1 and set(o["src"]) >= {"pskr", "rbn"}
    # Mot Tokyo er det ingen par på 20 m fra Oslo-området i testdataene utenom LA6TPA→JA.
    tk = model.target_spots(*OSLO, model.target_path(*OSLO, *TOKYO), sp).get("target", {})
    assert "20m" not in tk or tk["20m"]["src"].keys() <= {"rbn", "dxc"}
    # Et par langt fra begge ender teller ikke.
    far = [{"src": "pskr", "band": "20m", "a": [48.0, 2.0], "b": [40.0, -100.0], "n": 5, "snr": 40.0}]
    assert model.target_spots(*OSLO, model.target_path(*OSLO, *NEW_YORK), _spots(far)) == {}


def test_radius_at_target_grows_with_path_length():
    assert model.target_spot_radius(1000) == 500
    assert model.target_spot_radius(6000) == pytest.approx(900)
    assert model.target_spot_radius(16000) == 1500
    path = model.target_path(*OSLO, *NEW_YORK)
    # Boston-området, ~300 km fra New York, teller godt; Chicago (~1150 km) ikke.
    near = [{"src": "wspr", "band": "15m", "a": [59.9, 10.7], "b": [42.4, -71.1], "n": 2, "snr": 32.0}]
    chi = [{"src": "wspr", "band": "15m", "a": [59.9, 10.7], "b": [41.9, -87.6], "n": 2, "snr": 32.0}]
    o = model.target_spots(*OSLO, path, _spots(near))["target"]["15m"]
    assert o["open"] and o["obs"] == 2 and o["st"] > 1.2
    assert model.target_spots(*OSLO, path, _spots(chi)) == {}


def test_silence_only_from_wspr_with_activity_at_both_ends():
    path = model.target_path(*OSLO, *NEW_YORK)
    cells = [{"band": "10m", "lat": 59.9, "lon": 10.8, "act": 6}, {"band": "10m", "lat": 40.8, "lon": -74.1, "act": 8}]
    quiet = model.target_spots(*OSLO, path, _spots([], cells, ["wspr"]))["target"]["10m"]
    assert quiet["obs"] == 0 and not quiet["open"]
    # Uten WSPR-par hentet (bare RBN/DX-cluster) sier stillheten ingenting.
    assert model.target_spots(*OSLO, path, _spots([], cells, ["rbn"])) == {}
    # Aktivitet bare i den ene enden er heller ikke nok.
    assert model.target_spots(*OSLO, path, _spots([], cells[:1], ["wspr"])) == {}
    rbn_cells = [dict(c, src="rbn") for c in cells]
    assert model.target_spots(*OSLO, path, _spots([], rbn_cells, ["wspr", "rbn"])) == {}


def test_near_target_uses_local_near_path_spots():
    path = model.target_path(*OSLO, 59.3, 18.0)  # Stockholm, ~400 km
    assert path["km"] >= 400 or path["class"] == "nvis"
    bergen = model.target_path(*OSLO, 60.39, 5.32)
    cells = [{"band": "40m", "lat": 59.9, "lon": 10.7, "act": 3, "nvis": [3, 40.0]}]
    t = model.target_spots(*OSLO, bergen, _spots([], cells))
    assert t["target"] == model.wspr_nowcast(*OSLO, cells)["nvis"]


def test_weak_or_single_spots_do_not_open_6m_below_es_distance():
    """Pål 2026-12-25: ringqso viste 81 % for 6 m SSB mot Verdal (420 km) med MUF 2,5 og uten Es."""
    path = model.target_path(*OSLO, *VERDAL)
    assert path["class"] != "nvis" and path["km"] < model.TARGET_ES_KM[0]
    ssb = model.station_profile("ssb", 100, 2)
    one = {"src": "pskr", "band": "6m", "a": [59.5, 10.5], "b": [63.5, 11.0], "n": 1, "snr": 50.0}
    # Ett par holder ikke under Es-avstanden (like mye som på kort hold kreves).
    o = model.target_spots(*OSLO, path, _spots([one]), ssb)["target"]["6m"]
    assert not o["open"] and o["obs"] is None
    # Flere par, men for svake for SSB: båndet lever, men ratingen løftes ikke.
    weak = {**one, "n": 3, "snr": 20.0}
    o = model.target_spots(*OSLO, path, _spots([weak]), ssb)["target"]["6m"]
    assert o["weak"] and not o["open"] and o["obs"] is None
    # Uten modus (krav 15 dB-Hz) holder de samme parene til «svakt».
    o = model.target_spots(*OSLO, path, _spots([weak]))["target"]["6m"]
    assert o["open"] and o["obs"] >= 1 and "weak" not in o
    # Over Es-avstanden holder fortsatt færre par (TARGET_SPOT_OPEN_MIN).
    roma = model.target_path(*OSLO, 41.9, 12.5)
    far = {**one, "b": [41.9, 12.5], "n": 2}
    assert model.target_spots(*OSLO, roma, _spots([far]))["target"]["6m"]["open"]


def test_apply_moves_target_path_and_decays():
    start = datetime(2026, 12, 8, 20, tzinfo=timezone.utc)
    hours = model.forecast(*OSLO, start, 6, 150, lambda _t: 2)
    path = model.target_path(*OSLO, *NEW_YORK)
    hours = model.add_target(hours, *OSLO, path, 150, lambda _t: 2)
    band = next(b.name for b in model.BANDS if hours[0]["paths"]["target"]["bands"][b.name]["rating"] == 0)
    links = [{"src": "pskr", "band": band, "a": [59.9, 10.7], "b": [40.7, -74.0], "n": 3, "snr": 50.0}]
    obs = model.target_spots(*OSLO, path, _spots(links))
    model.apply_wspr(hours, obs, start)
    r = [h["paths"]["target"]["bands"][band] for h in hours]
    assert r[0]["rating"] == 1 and r[0]["wspr"] == 1  # høyst ett trinn
    assert r[-1]["rating"] == 0


def _jobs():
    lk = all_links()
    links = lk["pskr"] + lk["rbn"] + lk["dxc"] + [
        {"src": "wspr", "band": "15m", "a": [59.9, 10.7], "b": [42.4, -71.1], "n": 2, "snr": 32.0},
        {"src": "wspr", "band": "17m", "a": [35.0, 139.0], "b": [60.2, 11.1], "n": 4, "snr": 20.0},
        {"src": "dxc", "band": "12m", "a": [41.0, -73.0], "b": [59.0, 10.0], "n": 3, "snr": None},
    ]
    cells = [{"band": "10m", "lat": 59.9, "lon": 10.8, "act": 6}, {"band": "10m", "lat": 40.8, "lon": -74.1, "act": 8},
             {"band": "10m", "lat": 35.6, "lon": 139.5, "act": 7},
             {"band": "40m", "lat": 59.9, "lon": 10.7, "act": 3, "nvis": [3, 40.0]}]
    sets = [{"time": T, "cells": cells, "links": links, "link_srcs": ["dxc", "pskr", "rbn", "wspr"]}]
    out = []
    for name, tgt in (("new_york", NEW_YORK), ("tokyo", TOKYO), ("bergen", (60.39, 5.32)), ("roma", (41.9, 12.5))):
        out.append({"name": name, "tlat": tgt[0], "tlon": tgt[1], "sets": sets})
    # Egen stasjon: QRP SSB og FT8 med beam mot New York.
    out.append({**out[0], "name": "new_york_ssb_qrp", "station": {"mode": "ssb", "power": 5, "gain": 0}})
    out.append({**out[0], "name": "new_york_ft8_beam", "station": {"mode": "ft8", "power": 100, "gain": 7}})
    # 6 m mot Verdal (420 km, under Es-avstanden): ett svakt FT8-par, i SSB og uten modus.
    six = [{"src": "pskr", "band": "6m", "a": [59.5, 10.5], "b": [63.5, 11.0], "n": 1, "snr": 20.0}]
    vsets = [{"time": T, "cells": [], "links": six, "link_srcs": ["pskr"]}]
    out.append({"name": "verdal_6m_ssb", "tlat": VERDAL[0], "tlon": VERDAL[1], "sets": vsets,
                "station": {"mode": "ssb", "power": 100, "gain": 2}})
    out.append({"name": "verdal_6m_strong", "tlat": VERDAL[0], "tlon": VERDAL[1],
                "sets": [{**vsets[0], "links": [{**six[0], "n": 3, "snr": 50.0}]}]})
    return out


def python(job):
    start = datetime(2026, 12, 8, 20, tzinfo=timezone.utc)
    kp = lambda _t: 2  # noqa: E731
    s = job.get("station")
    st = model.station_profile(s.get("mode"), s.get("power"), s.get("gain")) if s else None
    sp = model.merge_spots(job["sets"])
    path = model.target_path(*OSLO, job["tlat"], job["tlon"])
    hours = model.add_target(model.forecast(*OSLO, start, 8, 150, kp, step_minutes=30, station=st), *OSLO, path, 150, kp,
                             station=st)
    obs = model.target_spots(*OSLO, path, sp, st)
    model.apply_wspr(hours, obs, datetime.fromisoformat(sp["time"].replace("Z", "+00:00")))
    return {"obs": obs, "hours": hours}


def _compare(py, other, name):
    assert other["obs"] == json.loads(json.dumps(py["obs"])), name
    assert len(py["hours"]) == len(other["hours"])
    for a, b in zip(py["hours"], other["hours"]):
        assert a["paths"]["target"]["bands"] == b["paths"]["target"]["bands"], (name, a["time"])


@pytest.mark.skipif(shutil.which("node") is None, reason="node er ikke installert")
@pytest.mark.parametrize("job", _jobs(), ids=lambda j: j["name"])
def test_js_matches_python(job):
    script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const job = JSON.parse(require("fs").readFileSync(0, "utf8"));
const start = Date.parse("2026-12-08T20:00:00Z"), kp = () => 2;
const st = job.station ? m.stationProfile(job.station.mode, job.station.power, job.station.gain) : null;
const sp = m.mergeSpots(job.sets), path = m.targetPath({OSLO[0]}, {OSLO[1]}, job.tlat, job.tlon);
const hours = m.addTarget(m.forecast({OSLO[0]}, {OSLO[1]}, start, 8, 150, kp, 1, null, null, null, [], 30, null, false, st), {OSLO[0]}, {OSLO[1]}, path, 150, kp,
  1, null, null, null, null, st);
const obs = m.targetSpots({OSLO[0]}, {OSLO[1]}, path, sp, st);
m.applyWspr(hours, obs, Date.parse(sp.time));
process.stdout.write(JSON.stringify({{obs, hours}}));
"""
    res = subprocess.run(["node", "-e", script], input=json.dumps(job), capture_output=True, text=True, check=True)
    _compare(python(job), json.loads(res.stdout), job["name"])


@pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")
@pytest.mark.parametrize("job", _jobs(), ids=lambda j: j["name"])
def test_php_matches_python(job):
    res = subprocess.run(["php", str(Path(__file__).parent / "php" / "run_target_spots.php")],
                         input=json.dumps({**job, "lat": OSLO[0], "lon": OSLO[1]}), capture_output=True, text=True, check=True)
    _compare(python(job), json.loads(res.stdout), job["name"])


@pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")
def test_php_wspr_links_query_and_rows():
    code = """<?php
require 'frontend/api/v1/lib/model.php'; require 'frontend/api/v1/lib/wspr.php';
use Radiovaer as M;
$rows = ['data' => [
  ['band' => 14, 'cy1' => 29, 'cx1' => 2, 'cy2' => 20, 'cx2' => -19, 'lat1' => 59.9, 'lon1' => 10.7, 'lat2' => 40.7, 'lon2' => -74.0, 'n' => '3', 'snr' => 30],
  ['band' => 14, 'cy1' => 20, 'cx1' => -19, 'cy2' => 29, 'cx2' => 2, 'lat1' => 40.9, 'lon1' => -74.2, 'lat2' => 59.7, 'lon2' => 10.9, 'n' => '1', 'snr' => 22],
  ['band' => 99, 'cy1' => 0, 'cx1' => 0, 'cy2' => 0, 'cx2' => 0, 'lat1' => 0, 'lon1' => 0, 'lat2' => 0, 'lon2' => 0, 'n' => 1, 'snr' => 0],
]];
echo json_encode(['links' => M\\wspr_links($rows),
  'q' => M\\wspr_links_query(1796760000, 1796763600, 59.5, 11.0),
  'qw' => M\\wspr_links_query(1796760000, 1796763600, 64.5, 179.0)]);
"""
    res = subprocess.run(["php"], input=code, capture_output=True, text=True, check=True, cwd=ROOT)
    out = json.loads(res.stdout)
    assert out["links"] == [{"src": "wspr", "band": "20m", "a": [40.75, -74.05], "b": [59.85, 10.75], "n": 4, "snr": 28.0}]
    q = out["q"]
    assert "uniqExact(tx_sign, rx_sign)" in q and "distance >= 400" in q and "tx_lat BETWEEN 54.09 AND 64.91" in q
    assert "rx_lon BETWEEN" in q and q.endswith("FORMAT JSON")
    # Over datolinja: lengdegraden deles i to.
    assert "tx_lon >= " in out["qw"] and " OR tx_lon <= -" in out["qw"]


def test_longer_pairs_say_little_about_a_shorter_target():
    """Rimelighetssjekken 28. des.: 20 m mot 550 km med MUF 10,5 MHz fikk 99 % og «Godt» fra spotpar som var
    rundt 1000 km lange (begge ender innenfor radiusene). MUF øker med avstanden, så slike par skal telle lite."""
    path = model.target_path(*OSLO, *model.destination(*OSLO, 180.0, 550.0))
    far_end = model.destination(*OSLO, 180.0, 1000.0)       # 450 km forbi målet, innenfor radiusen på 500 km
    near_end = model.destination(*OSLO, 180.0, 560.0)
    mk = lambda b: [{"src": "rbn", "band": "20m", "a": [OSLO[0] + 0.05 * k, OSLO[1]], "b": list(b), "n": 2, "snr": 30.0}
                    for k in range(3)]
    long_ = model.target_spots(*OSLO, path, _spots(mk(far_end), link_srcs=("rbn",)))["target"]["20m"]
    same = model.target_spots(*OSLO, path, _spots(mk(near_end), link_srcs=("rbn",)))["target"]["20m"]
    assert same["open"] and same["st"] > 4
    assert not long_["open"] and long_["st"] < 0.05 * same["st"]
    assert model.target_spot_len_w(550, 550) == 1.0 and model.target_spot_len_w(1000, 550) < 0.01
    assert model.target_spot_len_w(400, 550) == 1.0 and model.target_spot_len_w(150, 550) < 0.2


def test_spots_fade_out_toward_the_edge_of_the_target_radius():
    """2027-01-01: 160 m fra Trondheim mot øst ga 7 % på 900 km og 78 % på 1000 km, fordi en klynge spotter
    kom innenfor radiusen rundt målet (vekten stoppet brått på 0,2 ved kanten)."""
    r = 500.0
    assert model.target_spot_end_w(0, r) == 1.0
    assert model.target_spot_end_w(0.5 * r, r) == pytest.approx(0.5)
    assert model.target_spot_end_w(r, r) == 0.0 and model.target_spot_end_w(1.2 * r, r) == 0.0
    ws = [model.target_spot_end_w(d, r) for d in range(0, 501, 10)]
    assert all(b <= a for a, b in zip(ws, ws[1:]))
    assert max(a - b for a, b in zip(ws, ws[1:])) < 0.04
    # Et par der den andre enden er like innenfor radiusen teller nesten ikke (før: 0,2 av full vekt).
    home = (63.43, 10.39)
    tlat, tlon = model.destination(*home, 90, 900)
    path = model.target_path(*home, tlat, tlon)
    edge = model.destination(tlat, tlon, 0, 0.98 * model.target_spot_radius(path["km"]))
    pair = [{"src": "pskr", "band": "160m", "a": [63.4, 10.4], "b": list(edge), "n": 6, "snr": 30.0}]
    o = model.target_spots(*home, path, _spots(pair))["target"]["160m"]
    assert o["st"] < 0.05 and not o["open"]
