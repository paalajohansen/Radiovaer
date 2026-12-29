"""Sjekker at modellen i PHP (frontend/api/v1/lib/model.php) regner likt som Python-modellen."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from radiovaer import es, model
from radiovaer.ionosondes import parse_stations
from tests.test_wsprnow import NOW as WSPR_TIME, cells as wspr_cells

RUNNER = Path(__file__).parent / "php" / "run_forecast.php"
FX = Path(__file__).parent / "fixtures"

pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def run_php(job: dict) -> dict:
    res = subprocess.run(["php", str(RUNNER)], input=json.dumps(job), capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def python(job: dict) -> dict:
    start = datetime.fromisoformat(job["start"].replace("Z", "+00:00"))
    kp_at = model.kp_with_estimate(lambda _t: job["kp"], job.get("est"))
    out = {}
    corr = job.get("corr", 1.0)
    if "stations" in job:
        tec = model.tec_field(job.get("tec"), job["stations"])
        nc = model.nowcast_paths(job["lat"], job["lon"], start, job["stations"], job["sfi"], kp_at, tec)
        corr = nc if job.get("full") else {k: v["factor"] for k, v in nc.items()}
        out["nc"] = nc
    st = model.station_profile(job["station"].get("mode"), job["station"].get("power"), job["station"].get("gain"), job["station"].get("noise")) if "station" in job else None
    vc = model.voacap_at(job["lat"], job["lon"], job["rows"]) if "rows" in job else None
    fc = model.forecast(job["lat"], job["lon"], start, job["hours"], job["sfi"], kp_at, correction=corr,
                        voacap=vc, voacap_sfi=job.get("vsfi"), events=job.get("events"),
                        measured=job.get("measured", []), step_minutes=job.get("step", 60),
                        calibration=job.get("cal"), trace=job.get("trace", False), station=st)
    if "wspr" in job:
        wn = model.wspr_nowcast(job["lat"], job["lon"], job["wspr"], st)
        fc = model.apply_wspr(fc, wn, datetime.fromisoformat(job["wspr_time"].replace("Z", "+00:00")))
        out["wn"] = wn
    out["fc"] = fc
    return out


def compare(job: dict) -> None:
    py, php = python(job), run_php(job)
    if "nc" in py:
        for pid in py["nc"]:
            assert abs(php["nc"][pid]["factor"] - py["nc"][pid]["factor"]) < 0.0015, pid
            assert [s["code"] for s in php["nc"][pid]["stations"]] == [s["code"] for s in py["nc"][pid]["stations"]]
            tp, tq = py["nc"][pid].get("tec"), php["nc"][pid].get("tec")
            assert (tp is None) == (tq is None), pid
            if tp:
                assert tp["points"] == tq["points"] and abs(tp["factor"] - tq["factor"]) < 0.0015, pid
            pp, pq = py["nc"][pid]["profile"], php["nc"][pid]["profile"]
            assert (pp is None) == (pq is None), pid
            if pp:
                assert [x is None for x in pp] == [x is None for x in pq]
                assert all(abs(x - y) < 0.0015 for x, y in zip(pp, pq) if x is not None), pid
    if "wn" in py:
        assert php["wn"] == json.loads(json.dumps(py["wn"]))
    assert len(py["fc"]) == len(php["fc"])
    for a, b in zip(py["fc"], php["fc"]):
        assert a["time"] == b["time"] and a["kp"] == b["kp"]
        assert abs(a["fof2"] - b["fof2"]) < 0.011
        assert a["grayline"] == b["grayline"], a["time"]
        for pid, pa in a["paths"].items():
            pb = b["paths"][pid]
            assert abs(pa["muf"] - pb["muf"]) < 0.02 and abs(pa["luf"] - pb["luf"]) < 0.02, (a["time"], pid)
            assert pa["bands"] == pb["bands"], (job["lat"], job["lon"], a["time"], pid)
            assert ("absorb" in pa) == ("absorb" in pb), (a["time"], pid)
            if "absorb" in pa:
                assert pa["absorb"]["cause"] == pb["absorb"]["cause"], (a["time"], pid)
                assert all(abs(x - y) <= 1 for x, y in zip(pa["absorb"]["k"], pb["absorb"]["k"])), (a["time"], pid)
            assert pa.get("grayline") == pb.get("grayline"), (a["time"], pid)
            if "snr" in pa:
                assert pa["snr"].keys() == pb["snr"].keys()
                assert all(abs(pa["snr"][k] - pb["snr"][k]) < 0.11 for k in pa["snr"]), (a["time"], pid)


ROWS = None
NBLOCK = 24 // model.CALIB_BLOCK_H


def make_cal(scale: float = 1.0) -> dict:
    """En kalibrering med ulike tall i hver celle, så feil oppslag synes."""
    snr = {}
    for pi, pid in enumerate(("nvis", "eu", "dx")):
        snr[pid] = {}
        for bi, b in enumerate(model.VOACAP_BANDS):
            snr[pid][b.name] = [[[round(scale * (((pi * 7 + bi * 3 + blk * 5 + z * 2 + k) % 21) - 10), 1)
                                  for k in range(2)] for z in range(3)] for blk in range(NBLOCK)]
    # Lært MUF-grense på kort hold (calib_muf.php): ulik per blokk, så interpolasjonen i soltid prøves.
    muf = {b: {"extra": [round(scale * (0.1 + 0.37 * ((blk * 3 + i) % 8)), 2) for blk in range(NBLOCK)],
               "sigma": [round(0.3 + 0.07 * ((blk + i) % 5), 2) for blk in range(NBLOCK)]}
           for i, b in enumerate(("80m", "60m", "40m"))}
    return {"version": 1, "generated_at": "2026-12-08T03:30:00Z", "groups": 1234, "snr": snr,
            "muf": {"version": 1, "block_hours": model.CALIB_BLOCK_H, "bands": muf}}




def rows():
    global ROWS
    ROWS = ROWS or [json.loads((FX / f"voacap_lat{lat}.json").read_text()) for lat in (55, 60)]
    return ROWS


@pytest.mark.parametrize("lat,lon,start,sfi,kp", [
    (59.91, 10.75, "2026-10-11T00:00:00Z", 145, 2),
    (69.65, 18.96, "2026-01-15T06:00:00Z", 180, 6),
    (60.39, 5.32, "2026-06-20T03:00:00Z", 75, 1),
    (-33.87, 151.21, "2026-12-21T12:00:00Z", 120, 4),
])
def test_simple_model(lat, lon, start, sfi, kp):
    compare({"lat": lat, "lon": lon, "start": start, "hours": 48, "sfi": sfi, "kp": kp})


@pytest.mark.parametrize("lat,lon,kp,corr,measured", [
    (59.91, 10.75, 1, 1.0, []), (58.0, 22.0, 7, 0.75, ["nvis"]),
    (55.0, 3.0, 4, 1.3, ["nvis", "eu"]), (68.0, 20.0, 7, 0.9, []),
])
def test_voacap(lat, lon, kp, corr, measured):
    compare({"lat": lat, "lon": lon, "start": "2026-10-11T00:00:00Z", "hours": 30, "sfi": 130, "kp": kp,
             "corr": corr, "rows": rows(), "measured": measured})


@pytest.mark.parametrize("lat,lon", [(59.91, 10.75), (69.65, 18.96), (52.5, 13.4)])
def test_events_and_kp_estimate(lat, lon):
    base = {"lat": lat, "lon": lon, "start": "2026-10-12T09:00:00Z", "hours": 30, "sfi": 150, "kp": 3,
            "est": {"time": "2026-10-12T09:20:00Z", "kp": 6.33}, "events": {"xray": 3e-5, "protons": 250.0}}
    compare(base)
    compare({**base, "rows": rows(), "vsfi": 140})


@pytest.mark.parametrize("lat,lon", [(59.91, 10.75), (69.65, 18.96), (52.52, 13.4)])
def test_ionosonde_nowcast(lat, lon):
    now = datetime(2026, 10, 11, 5, 0, tzinfo=timezone.utc)
    stations = parse_stations(json.loads((FX / "kc2g_stations.json").read_text()), now)
    stations += [
        {"code": "X1", "name": "X1", "lat": 50.0, "lon": 4.6, "cs": 80, "time": "2026-10-11T04:45:00Z", "fof2": 5.1},
        {"code": "X2", "name": "X2", "lat": 37.9, "lon": 23.6, "cs": -1, "time": "2026-10-11T04:15:00", "fof2": 6.4},
    ]
    compare({"lat": lat, "lon": lon, "start": _iso(now), "hours": 12, "sfi": 145, "kp": 2,
             "stations": stations, "rows": rows(), "vsfi": 140, "measured": ["nvis"]})


def profiled_stations(now):
    """Ionosonder med MUF(3000) og døgnprofil (noen halvtimer mangler), én uten fersk måling."""
    st = parse_stations(json.loads((FX / "kc2g_stations.json").read_text()), now)
    st += [
        {"code": "X1", "name": "X1", "lat": 50.0, "lon": 4.6, "cs": 80, "time": "2026-10-11T04:45:00Z", "fof2": 5.1,
         "mufd": 17.0},
        {"code": "X3", "name": "X3", "lat": 61.0, "lon": 25.0, "cs": 90, "time": "2026-10-09T04:45:00Z", "fof2": 4.0},
    ]
    for i, s in enumerate(st):
        s["profile"] = {
            "f": [None if (k + i) % 7 == 0 else round(0.3 * math.sin(k / 7 + i), 3) for k in range(48)],
            "u": None if i == 1 else [None if (k + i) % 5 == 0 else round(0.2 * math.cos(k / 5 + i), 3) for k in range(48)],
        }
    return st


@pytest.mark.parametrize("lat,lon", [(59.91, 10.75), (69.65, 18.96), (52.52, 13.4)])
@pytest.mark.parametrize("step", [60, 30])
def test_ionosonde_profile_and_muf3000(lat, lon, step):
    now = datetime(2026, 10, 11, 5, 10, tzinfo=timezone.utc)
    compare({"lat": lat, "lon": lon, "start": _iso(now), "hours": 30, "sfi": 145, "kp": 2, "full": True,
             "stations": profiled_stations(now), "rows": rows(), "vsfi": 140, "measured": ["nvis"], "step": step})


SONDES = [{"code": "JR055", "lat": 54.6, "lon": 13.4, "foes": 7.5, "time": "2026-10-12T10:50:00Z"}, {"code": "EB040", "lat": 40.8, "lon": 0.5, "foes": 2.5, "time": "2026-10-12T10:45:00Z"}, {"code": "RO041", "lat": 41.9, "lon": 12.5, "foes": None, "time": "2026-10-12T10:45:00Z"}]


@pytest.mark.parametrize("lat,lon", [(59.9, 10.7), (57.5, 15.0), (40.4, -3.7)])
def test_observed_es(lat, lon):
    cells = es.cells(json.loads((FX / "wspr_es.json").read_text()))
    job = {"lat": lat, "lon": lon, "start": "2026-10-12T11:00:00Z", "hours": 4, "sfi": 90, "kp": 2,
           "events": {"xray": None, "protons": None, "es": cells, "es_sondes": SONDES}}
    if lat > 50:
        job.update(rows=rows(), vsfi=110)
    compare(job)


@pytest.mark.parametrize("start", ["2026-10-11T00:40:00Z", "2026-10-11T17:10:00Z"])
def test_half_hour_steps(start):
    compare({"lat": 58.0, "lon": 22.0, "start": start, "hours": 20, "sfi": 130, "kp": 4, "corr": 0.8,
             "rows": rows(), "measured": ["nvis"], "step": 30, "events": {"xray": 3e-5, "protons": None}})


@pytest.mark.parametrize("lat,lon,kp", [(59.91, 10.75, 4), (69.65, 18.96, 6), (64.8, -147.7, 5)])
def test_aurora_and_ovation(lat, lon, kp):
    from radiovaer import ovation
    from tests.test_aurora import noaa_ovation
    ov = ovation.parse(noaa_ovation(ring=(58, 66), pct=50, t="2026-12-08T22:10:00Z"))
    compare({"lat": lat, "lon": lon, "start": "2026-12-08T22:00:00Z", "hours": 16, "sfi": 140, "kp": kp, "step": 30,
             "rows": rows(), "vsfi": 130, "events": {"xray": 2e-4, "protons": 300.0, "ovation": ov}})


@pytest.mark.parametrize("lat,lon,kp,a30", [(64.61, 18.75, 1, 2.5), (63.83, 20.26, 6, 0.0), (59.91, 10.75, 4, 1.0)])
def test_riometer(lat, lon, kp, a30):
    from radiovaer import ovation
    from tests.test_aurora import noaa_ovation
    ov = ovation.parse(noaa_ovation(ring=(58, 66), pct=50, t="2026-12-08T22:10:00Z"))
    rio = {"name": "Lycksele", "lat": 64.61, "lon": 18.75, "mhz": 38.2, "time": "2026-12-08T21:50:00Z", "a30": a30}
    compare({"lat": lat, "lon": lon, "start": "2026-12-08T22:00:00Z", "hours": 10, "sfi": 140, "kp": kp, "step": 30,
             "rows": rows(), "vsfi": 130, "events": {"protons": 30.0, "ovation": ov, "riometer": rio}})


@pytest.mark.parametrize("lat,lon,start", [
    (59.91, 10.75, "2026-12-08T06:00:00Z"), (69.65, 18.96, "2026-03-08T03:00:00Z"), (-0.2, -78.5, "2026-06-01T09:00:00Z"),
])
def test_grayline(lat, lon, start):
    compare({"lat": lat, "lon": lon, "start": start, "hours": 30, "sfi": 140, "kp": 2, "step": 30})
    compare({"lat": lat, "lon": lon, "start": start, "hours": 30, "sfi": 140, "kp": 2, "step": 30,
             "rows": rows(), "vsfi": 140})


def test_wspr_correction():
    compare({"lat": 59.91, "lon": 10.75, "start": "2026-12-01T18:00:00Z", "hours": 8, "sfi": 150, "kp": 2,
             "rows": rows(), "vsfi": 140, "wspr": wspr_cells(), "wspr_time": _iso(WSPR_TIME)})


def test_wspr_query_and_cells_match_python():
    from datetime import timedelta

    from radiovaer import wsprnow
    from tests.test_wsprnow import RAW

    until = WSPR_TIME
    since = until - timedelta(minutes=wsprnow.WINDOW_MIN)
    job = {"since": int(since.timestamp()), "until": int(until.timestamp()), "raw": RAW}
    res = subprocess.run(["php", str(RUNNER.parent / "run_wspr.php")], input=json.dumps(job),
                         capture_output=True, text=True, check=True)
    php = json.loads(res.stdout)
    assert php["query"] == wsprnow.query(since, until)
    assert php["cells"] == wsprnow.cells(RAW)


@pytest.mark.parametrize("lat,lon", [(59.91, 10.75), (69.65, 18.96), (78.2, 15.6), (52.52, 13.4)])
def test_tec_nowcast(lat, lon):
    """TEC-kartet fra GNSS kalibrert mot ionosondene, med og uten ionosonder i nærheten."""
    from tests.test_tec import make_grid
    now = datetime(2026, 10, 11, 5, 10, tzinfo=timezone.utc)
    st = profiled_stations(now)
    compare({"lat": lat, "lon": lon, "start": _iso(now), "hours": 24, "sfi": 145, "kp": 2, "full": True,
             "stations": st, "tec": make_grid("2026-10-11T04:55:00Z"), "rows": rows(), "vsfi": 140,
             "measured": ["nvis"], "step": 30})
    # Uten Tromsø: nordområdene må klare seg med TEC-kartet.
    compare({"lat": lat, "lon": lon, "start": _iso(now), "hours": 6, "sfi": 145, "kp": 2, "full": True,
             "stations": [s for s in st if s["code"] != "TR169"], "tec": make_grid("2026-10-11T04:55:00Z")})


def test_forecast_endpoint_matches_python(tmp_path):
    """Hele forecast.php mot samme regnestykke i Python, med testdata i en kopi av nettstedet."""
    import os
    import socket
    import time
    import urllib.request
    from datetime import timedelta

    from radiovaer import validate

    site = tmp_path / "site"
    shutil.copytree(Path(__file__).resolve().parents[2] / "frontend" / "api", site / "api")
    data = site / "data"
    (data / "voacap").mkdir(parents=True)
    for lat in (55, 60):
        shutil.copy(FX / f"voacap_lat{lat}.json", data / "voacap" / f"lat{lat}.json")
    (data / "voacap" / "meta.json").write_text(json.dumps({"lats": [55, 60], "ssn": 90, "generated_at": "x"}))
    now = datetime.now(timezone.utc)
    hour = now.replace(minute=0, second=0, microsecond=0)
    indices = {"sfi": 150.0, "kp_now": 2.33, "ssn": 120,
               "kp_series": [{"time": _iso(hour + timedelta(hours=3 * k)), "kp": 2 + k} for k in range(4)],
               "kp_estimate": {"time": _iso(now), "kp": 3.0},
               "xray": {"flux": 2e-6}, "protons": {"flux": 0.5}, "es": None}
    (data / "indices.json").write_text(json.dumps(indices))
    stations = [{"code": "JR055", "name": "Juliusruh", "lat": 54.6, "lon": 13.4, "cs": 90,
                 "time": _iso(now - timedelta(minutes=20)), "fof2": 4.1, "mufd": 13.0,
                 "profile": {"f": [round(0.2 * math.sin(k / 8), 3) for k in range(48)], "u": None}}]
    (data / "ionosondes.json").write_text(json.dumps({"stations": stations}))
    from tests.test_tec import make_grid
    grid = make_grid(_iso(now - timedelta(minutes=25)))
    (data / "tec.json").write_text(json.dumps(grid))
    wspr = {"time": _iso(now - timedelta(minutes=10)), "window_min": 60, "cells": wspr_cells()}
    (data / "wspr.json").write_text(json.dumps(wspr))
    from tests.test_spots import all_cells
    sc = all_cells()
    spots_file = {"time": _iso(now - timedelta(minutes=20)),
                  "sources": {"rbn": {"time": _iso(now - timedelta(minutes=20)), "window_min": 15, "cells": len(sc["rbn"])},
                              "dxc": {"time": _iso(now - timedelta(minutes=20)), "window_min": 60, "cells": len(sc["dxc"])}},
                  "cells": sc["rbn"] + sc["dxc"]}
    from tests.test_spots import all_links
    sl = all_links()
    spots_file["links"] = sl["rbn"] + sl["dxc"]
    (data / "spots.json").write_text(json.dumps(spots_file))
    cal = make_cal()
    (data / "calib").mkdir()
    (data / "calib" / "calibration.json").write_text(json.dumps(cal))

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(["php", "-S", f"127.0.0.1:{port}", "-t", str(site)],
                            env={**os.environ, "RADIOVAER_NO_LIVE_WSPR": "1"},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        url = f"http://127.0.0.1:{port}/api/v1/forecast.php?lat=59.91&lon=10.75&steps=48&step=30"
        for _ in range(50):
            try:
                body = urllib.request.urlopen(url, timeout=10).read()
                break
            except OSError:
                time.sleep(0.1)
        php = json.loads(body)
        php_st = json.loads(urllib.request.urlopen(url + "&mode=ft8&power=10&gain=-3", timeout=10).read())
        for bad in ("mode=rtty", "power=0", "power=abc", "gain=30"):
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen(f"{url}&{bad}", timeout=10)
        php_to = json.loads(urllib.request.urlopen(url + "&to=40.71,-74.0", timeout=10).read())
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/forecast.php?lat=95&lon=0", timeout=10)
    finally:
        proc.terminate()

    lat, lon = 59.91, 10.75
    kp_at = validate.kp_function(indices)
    nc = model.nowcast_paths(lat, lon, now, stations, 150.0, kp_at, model.tec_field(grid, stations))
    rows_ = [json.loads((FX / f"voacap_lat{x}.json").read_text()) for x in (55, 60)]
    fc = model.forecast(lat, lon, now, 48, 150.0, kp_at, nc,
                        voacap=model.voacap_at(lat, lon, rows_), voacap_sfi=model.sfi_from_ssn(90),
                        events={"xray": 2e-6, "protons": 0.5}, measured=[p for p, c in nc.items() if c["stations"] or c["tec"]], step_minutes=30,
                        calibration=cal)
    merged = model.merge_spots([wspr, {"time": spots_file["time"], "cells": sc["rbn"]},
                                {"time": spots_file["time"], "cells": sc["dxc"]}])
    wn = model.wspr_nowcast(lat, lon, merged["cells"])
    mt = datetime.fromisoformat(merged["time"].replace("Z", "+00:00"))
    fc = model.apply_wspr(fc, wn, mt)
    fc = model.apply_confidence(fc, cal, wn, mt)
    assert php["confidence"] == {"generated_at": None, "outcomes": 0}
    assert php["wspr"]["source"] == "hourly" and php["voacap"] is True and php["ionosondes"]["source"] == "hourly"
    assert php["spots"]["time"] == merged["time"]
    assert {k: v["from"] for k, v in php["spots"]["sources"].items()} == {"wspr": "hourly", "rbn": "hourly", "dxc": "hourly"}
    assert php["spots"]["obs"] == json.loads(json.dumps(model.wspr_nowcast(lat, lon, merged["cells"])))
    # Mot New York: spotparene fra timesfilen (RBN, DX-cluster) flytter stien mot målet.
    tm = model.merge_spots([wspr, {"time": spots_file["time"], "cells": sc["rbn"], "links": sl["rbn"], "link_srcs": ["rbn"]},
                            {"time": spots_file["time"], "cells": sc["dxc"], "links": sl["dxc"], "link_srcs": ["dxc"]}])
    tobs = model.target_spots(lat, lon, model.target_path(lat, lon, 40.71, -74.0), tm)
    assert php_to["target"]["spots"]["obs"] == json.loads(json.dumps(tobs["target"]))
    assert php_to["target"]["spots"]["obs"]["20m"]["open"]
    assert php_to["spots"]["sources"]["rbn"]["links"] == len(sl["rbn"])
    assert abs(php["nowcast"]["nvis"]["factor"] - nc["nvis"]["factor"]) < 0.002
    assert php["tec"] == {"time": grid["time"], "source": "hourly", "calibration_stations": 1}
    assert all(abs(php["nowcast"][p]["tec"]["factor"] - nc[p]["tec"]["factor"]) < 0.002 for p in nc)
    assert len(php["hours"]) == 48 and php["step_minutes"] == 30
    assert php["calibration"] == {"generated_at": cal["generated_at"], "groups": cal["groups"]}
    for a, b in zip(fc, php["hours"]):
        assert a["time"] == b["time"] and a["kp"] == b["kp"]
        for pid in a["paths"]:
            assert a["paths"][pid]["bands"] == b["paths"][pid]["bands"], (a["time"], pid)

    # Med egen stasjon (mode, power, gain).
    st = model.station_profile("ft8", 10, -3)
    assert php["station"] is None and php_st["station"] == json.loads(json.dumps(st))
    fc = model.forecast(lat, lon, now, 48, 150.0, kp_at, nc,
                        voacap=model.voacap_at(lat, lon, rows_), voacap_sfi=model.sfi_from_ssn(90),
                        events={"xray": 2e-6, "protons": 0.5}, measured=[p for p, c in nc.items() if c["stations"]], step_minutes=30,
                        calibration=cal, station=st)
    wn = model.wspr_nowcast(lat, lon, merged["cells"], st)
    fc = model.apply_wspr(fc, wn, datetime.fromisoformat(merged["time"].replace("Z", "+00:00")))
    fc = model.apply_confidence(fc, cal, wn, datetime.fromisoformat(merged["time"].replace("Z", "+00:00")))
    assert php_st["spots"]["obs"] == json.loads(json.dumps(wn))
    for a, b in zip(fc, php_st["hours"]):
        for pid in a["paths"]:
            assert a["paths"][pid]["bands"] == b["paths"][pid]["bands"], (a["time"], pid)


def test_live_ionosondes_merge_with_hourly_profiles(tmp_path):
    """lib/ionosonde.php: ferske målinger fra KC2G (her lagt i cachen) erstatter timesjobbens,
    men døgnprofilen fra timesjobben beholdes."""
    import os

    lib = Path(__file__).resolve().parents[2] / "frontend" / "api" / "v1" / "lib"
    data = tmp_path / "data"
    data.mkdir()
    prof = {"f": [0.1] * 48, "u": None}
    (data / "ionosondes.json").write_text(json.dumps({"fetched_at": "x", "stations": [
        {"code": "JR055", "name": "Juliusruh", "lat": 54.6, "lon": 13.4, "cs": 90,
         "time": "2026-12-08T19:00:00Z", "fof2": 3.0, "profile": prof}]}))
    raw = json.loads((FX / "kc2g_stations.json").read_text())
    for r in raw:
        if r["station"]["code"] == "JR055":
            r["time"] = "2026-12-08T19:55:00"
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    script = f"""
require {json.dumps(str(lib / 'model.php'))};
require {json.dumps(str(lib / 'ionosonde.php'))};
$p = Radiovaer\\iono_parse(json_decode({json.dumps(json.dumps(raw))}, true));
$f = sys_get_temp_dir() . '/radiovaer-iono-' . md5({json.dumps(str(lib))}) . '.json';
file_put_contents($f, json_encode(['fetched' => time(), 'stations' => $p]));
echo json_encode(Radiovaer\\ionosonde_stations({json.dumps(str(data))}));
"""
    res = subprocess.run(["php", "-r", script], capture_output=True, text=True, check=True,
                         env={**os.environ, "TMPDIR": str(tmp), "RADIOVAER_NO_DIAS": "1"})
    stations, src, _t = json.loads(res.stdout)
    assert src == "cache"
    by = {s["code"]: s for s in stations}
    assert by["JR055"]["time"] == "2026-12-08T19:55:00Z" and by["JR055"]["profile"] == prof
    assert by["JR055"]["mufd"] is not None
    assert "TR169" in by and "profile" not in by["TR169"]
