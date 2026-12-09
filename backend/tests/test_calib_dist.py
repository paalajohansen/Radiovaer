"""Kalibrering per strekning (frontend/api/v1/lib/calib_dist.php) og bruken i prognosen mot et mål."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from radiovaer import model

RUNNER = Path(__file__).parent / "php" / "run_calib_dist.php"
FX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 8, 12, 40, tzinfo=timezone.utc)
BINS = [[400, 1000, "eu"], [1000, 2500, "eu"], [2500, 5000, "dx"], [5000, 10000, "dx"], [10000, 20000, "dx"]]

needs_php = pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")


def php(job: dict) -> dict:
    res = subprocess.run(["php", str(RUNNER)], input=json.dumps(job), capture_output=True, text=True)
    assert res.returncode == 0, res.stderr + res.stdout
    return json.loads(res.stdout)


def class_snr(value: float, path="eu", band="20m") -> dict:
    return {path: {band: [[[value, value]] * 3 for _ in range(8)]}}


def obs(n, resid, dbin=1, band="20m", blk=4, zone=2, kpc=0, snr_km=50.0, pwr=37.0):
    ts = int(NOW.timestamp()) - 3600
    return [{"ts": ts, "dbin": dbin, "band": band, "blk": blk, "zone": zone, "kpc": kpc, "pwr": pwr,
             "snr_km": snr_km, "snr_meas": snr_km + resid} for _ in range(n)]


@needs_php
def test_query_groups_by_distance_bin():
    start = int(datetime(2026, 12, 8, 11, tzinfo=timezone.utc).timestamp())
    raw = {"data": [
        {"band": 14, "loc": "JO59", "lat": 59.5, "lon": 10.9, "dbin": "3", "n": "12", "tx": "1", "rx": "9",
         "snr": 30.0, "pwr": 37, "km": 7100.0},
        {"band": 14, "loc": "JO59", "lat": 59.5, "lon": 10.9, "dbin": "-1", "n": "5", "tx": "1", "rx": "3",
         "snr": 30.0, "pwr": 37, "km": 300.0},  # utenfor bøttene
    ]}
    out = php({"mode": "query", "start": start, "end": start + 3600, "raw": raw})
    q = out["query"]
    for i, (lo, hi, _) in enumerate(BINS):
        assert f"distance >= {lo} AND distance < {hi}, {i}" in q
    assert "LIMIT 120 BY dbin" in q
    assert "GROUP BY band, loc, dbin" in q and "distance >= 400 AND distance < 20000" in q
    assert out["groups"] == [{"band": "20m", "loc": "JO59", "lat": 59.5, "lon": 10.9, "dbin": 3, "path": "dx", "n": 12,
                              "tx": 1, "rx": 9, "snr": 30.0, "pwr": 37.0, "km": 7100.0}]


@needs_php
def test_compute_learns_the_difference_from_the_class_correction():
    now = int(NOW.timestamp())
    # Målt − modell for avstanden er −6 dB, klassen er alt korrigert −2 dB: bøtta skal ha −4 dB.
    cal = php({"mode": "compute", "obs": obs(300, -6.0), "snr": class_snr(-2.0), "now": now})
    assert cal["bins"] == BINS
    row = cal["delta"][1]["20m"]
    step = 2.0 + 6.0 * 300 / 320
    assert row[4] == pytest.approx(-min(4.0, step), abs=0.11)
    assert row[0] == pytest.approx(row[4], abs=0.15)  # andre soltidsblokker arver nivået for bøtta
    assert cal["delta"][0]["20m"] == [0.0] * 8 and cal["delta"][1]["40m"] == [0.0] * 8
    assert cal["summary"][1]["20m"]["target"] < -3.8 and cal["groups"] == 300
    # Lite data flytter lite, og neste døgn fortsetter fra forrige verdi.
    few = php({"mode": "compute", "obs": obs(3, -6.0), "snr": class_snr(-2.0), "now": now})
    assert -2.5 < few["delta"][1]["20m"][4] < -1.0
    again = php({"mode": "compute", "obs": obs(300, -6.0), "snr": class_snr(-2.0), "now": now, "prev": cal})
    assert again["delta"][1]["20m"][4] == pytest.approx(-4.0, abs=0.15)


@needs_php
def test_compute_skips_groups_near_the_wspr_floor():
    # Modellen venter et signal under det WSPR kan høre (−28 dB i 2500 Hz ved 37 dBm ≈ 19 dB-Hz + margin).
    cal = php({"mode": "compute", "obs": obs(50, 10.0, snr_km=20.0), "snr": class_snr(0.0), "now": int(NOW.timestamp())})
    assert cal["groups"] == 0 and cal["skipped_weak"] == 50 and cal["delta"][1]["20m"][4] == 0.0


def test_lookup_interpolates_between_bins_of_the_same_class():
    dist = {"bins": BINS, "delta": [{"20m": [2.0] * 8}, {"20m": [-4.0] * 8}, {"20m": [6.0] * 8}, {"20m": [0.0] * 8}, {}]}
    cal = {"snr": {**class_snr(-1.0), **class_snr(1.0, path="dx")}, "dist": dist}
    c0, c1 = math.sqrt(400 * 1000), math.sqrt(1000 * 2500)
    assert model.calibration_dist(cal, "eu", 500, "20m", 0) == 2.0
    assert model.calibration_dist(cal, "eu", 2400, "20m", 0) == -4.0  # ikke inn i dx-bøtta
    mid = math.exp((math.log(c0) + math.log(c1)) / 2)
    assert model.calibration_dist(cal, "eu", mid, "20m", 0) == pytest.approx(-1.0)
    assert model.calibration_dist(cal, "dx", 3000, "20m", 0) == 6.0
    assert model.calibration_dist(cal, "dx", 30000, "20m", 0) == 0.0  # siste bøtte uten data hoppes over
    assert model.calibration_dist(cal, "eu", 800, "40m", 0) == 0.0
    t = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    offs = model.calibration_target_offsets(cal, 59.9, 10.7, t, 2.0, "eu", 600)
    assert offs["20m"] == pytest.approx(-1.0 + 2.0)
    # Uten "dist" er det klassens korreksjon som før.
    assert model.calibration_target_offsets({"snr": cal["snr"]}, 59.9, 10.7, t, 2.0, "eu", 600) == {"20m": -1.0}


def _site(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    (data / "voacap" / "dir").mkdir(parents=True)
    for lat in (55, 60):
        shutil.copy(FX / f"voacap_lat{lat}.json", data / "voacap" / f"lat{lat}.json")
        for lon in (10, 20):
            shutil.copy(FX / "voacap_dir" / f"{lat}_{lon}.json", data / "voacap" / "dir" / f"{lat}_{lon}.json")
    from radiovaer import voacap
    meta = {"lats": [55, 60], "lons": voacap.LONS, "ssn": 90, "generated_at": "x",
            "paths": {pid: {"km": km} for pid, (km, _) in voacap.DIRECTIONS.items()},
            "targets": {"file": "dir/{lat}_{lon}.json", "sets": [{"km": km} for km, _ in voacap.TARGET_SETS]}}
    (data / "voacap" / "meta.json").write_text(json.dumps(meta))
    indices = {"sfi": 150.0, "kp_now": 2.33, "ssn": 120, "kp_series": [], "xray": {"flux": 2e-6}, "protons": {"flux": 0.5}}
    (data / "indices.json").write_text(json.dumps(indices))
    (data / "ionosondes.json").write_text(json.dumps({"stations": []}))
    return data


def _table(lat, lon, km, t):
    corners = [json.loads((FX / "voacap_dir" / f"{a}_{b}.json").read_text()) for a in (55, 60) for b in (10, 20)]
    s = [model.voacap_hour(model.voacap_target(lat, lon, corners, az, km), t)["snr"][0] for az in model.AZ8]
    names = [b.name for b in model.VOACAP_BANDS]
    return {n: sum(x[k] for x in s) / len(s) for k, n in enumerate(names)}


@needs_php
def test_run_logs_distance_groups_and_writes_dist(tmp_path):
    data = _site(tmp_path)
    last = NOW.replace(minute=0) - timedelta(hours=1)
    base = {"band": "20m", "loc": "JO59", "lat": 59.5, "lon": 10.9, "n": 12, "tx": 1, "rx": 9, "pwr": 37.0}
    groups = [{**base, "dbin": 0, "path": "eu", "snr": 50.0, "km": 700.0},
              {**base, "dbin": 1, "path": "eu", "snr": 45.0, "km": 1300.0},
              {**base, "dbin": 3, "path": "dx", "snr": 20.0, "km": 7000.0},
              {**base, "band": "160m", "dbin": 0, "path": "eu", "snr": 20.0, "km": 700.0}]  # ikke i VOACAP
    hours = {str(int((last - timedelta(hours=k)).timestamp())): groups for k in range(2)}
    job = {"mode": "run", "dsn": f"sqlite:{tmp_path / 'c.sqlite'}", "data": str(data), "now": int(NOW.timestamp()),
           "sources": {"wspr": {}, "wspr_dist": hours}}
    out = php(job)
    assert "2 timer per avstand" in out["msg"]
    rows = [r for r in out["rows"] if r["ts"] == int(last.timestamp())]
    assert len(rows) == 3
    by = {r["dbin"]: r for r in rows}
    # På klassens egen avstand (1300 km) er SNR for avstanden lik klassens.
    assert by[1]["snr_km"] == pytest.approx(by[1]["snr_model"], abs=0.06)
    # Ellers flyttes den med forskjellen i VOACAP-tabellene mellom avstandene.
    t = last + timedelta(minutes=30)
    for b, ref in ((0, 1300), (3, 6500)):
        d = _table(59.5, 10.9, by[b]["km"], t)["20m"] - _table(59.5, 10.9, ref, t)["20m"]
        assert by[b]["snr_km"] - by[b]["snr_model"] == pytest.approx(d, abs=0.11)
    cal = json.loads((data / "calib" / "calibration.json").read_text())
    assert cal["dist"]["bins"] == BINS and cal["dist"]["groups"] >= 4
    acc = json.loads((data / "calib" / "accuracy.json").read_text())
    assert [b["km"] for b in acc["by_distance"]] == [b[:2] for b in BINS]
    assert acc["by_distance"][1]["groups"] == 2
    again = php({**job, "now": int(NOW.timestamp()) + 600})
    assert "0 timer per avstand" in again["msg"]


@needs_php
def test_history_dist(tmp_path):
    import os
    import socket
    import time
    import urllib.error
    import urllib.request

    site = tmp_path / "site"
    shutil.copytree(Path(__file__).resolve().parents[2] / "frontend" / "api", site / "api")
    data = _site(site)
    db = tmp_path / "c.sqlite"
    last = NOW.replace(minute=0) - timedelta(hours=1)
    g = {"band": "20m", "loc": "JO59", "lat": 59.5, "lon": 10.9, "n": 12, "tx": 1, "rx": 9, "pwr": 37.0,
         "dbin": 3, "path": "dx", "snr": 20.0, "km": 7000.0}
    hours = {str(int((last - timedelta(hours=k)).timestamp())): [g, {**g, "dbin": 0, "path": "eu", "km": 700.0}] for k in range(2)}
    php({"mode": "run", "dsn": f"sqlite:{db}", "data": str(data), "now": int(NOW.timestamp()),
         "sources": {"wspr": {}, "wspr_dist": hours}})
    ini = tmp_path / "db.ini"
    ini.write_text(f'dsn = "sqlite:{db}"\n')
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(["php", "-S", f"127.0.0.1:{port}", "-t", str(site)], env={**os.environ, "RADIOVAER_DB_INI": str(ini)},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}/api/v1/history.php"

    def get(q):
        for _ in range(50):
            try:
                return urllib.request.urlopen(base + q, timeout=10).read().decode()
            except urllib.error.HTTPError:
                raise
            except OSError:
                time.sleep(0.1)
        raise AssertionError("ingen server")

    try:
        out = json.loads(get("?type=dist&from=2026-12-08&to=2026-12-09"))
        assert out["count"] == 4 and out["bins"] == BINS
        r = out["rows"][0]
        assert r["snr_km"] is not None and r["km_bin"] in ([400, 1000], [5000, 10000])
        assert json.loads(get("?type=dist&from=2026-12-08&to=2026-12-09&dbin=3"))["count"] == 2
        assert json.loads(get("?type=dist&from=2026-12-08&to=2026-12-09&path=eu"))["count"] == 2
        for bad in ("?type=dist&dbin=9", "?type=dist&dbin=x"):
            with pytest.raises(urllib.error.HTTPError) as e:
                get(bad)
            assert e.value.code == 400, bad
    finally:
        proc.terminate()
