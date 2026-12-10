"""Spottarkivet i databasen (frontend/api/v1/lib/spotstore.php) og bruken i kalibreringen og history.php."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.test_calib_dist import _site

RUNNER = Path(__file__).parent / "php" / "run_spotstore.php"
NOW = datetime(2026, 12, 8, 12, 40, tzinfo=timezone.utc)
LAST = int((NOW.replace(minute=0) - timedelta(hours=1)).timestamp())

needs_php = pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")


def php(job: dict) -> dict:
    res = subprocess.run(["php", str(RUNNER)], input=json.dumps(job), capture_output=True, text=True)
    assert res.returncode == 0, res.stderr + res.stdout
    return json.loads(res.stdout)


def pair(tx="JO59", rx="IO91", band="40m", n=10, snr=40.0, pwr=37.0, km=1150, ntx=1, nrx=2):
    return {"band": band, "tx": tx, "rx": rx, "n": n, "ntx": ntx, "nrx": nrx, "snr": snr, "pwr": pwr, "km": km}


@needs_php
def test_query_limits_to_region_and_pairs_per_band():
    raw = {"data": [
        {"band": 7, "txl": "JO59", "rxl": "io91", "n": "12", "ntx": "1", "nrx": "3", "snr": 41, "pwr": 37, "km": 1149.6},
        {"band": 99, "txl": "JO59", "rxl": "IO91", "n": "5", "ntx": "1", "nrx": "1", "snr": 1, "pwr": 37, "km": 1},  # ukjent bånd
        {"band": 7, "txl": "", "rxl": "IO91", "n": "5", "ntx": "1", "nrx": "1", "snr": 1, "pwr": 37, "km": 1},  # uten lokator
    ]}
    out = php({"mode": "query", "start": LAST, "end": LAST + 3600, "raw": raw, "km": [10, 50, 399, 450, 2600, 19000, 25000]})
    q = out["query"]
    assert "LIMIT 300 BY band" in q and "GROUP BY band, txl, rxl" in q
    assert "(tx_lat BETWEEN 34 AND 72 AND tx_lon BETWEEN -25 AND 45) OR (rx_lat" in q
    assert out["pairs"] == [pair(rx="IO91", n=12, snr=41.0, km=1150, nrx=3)]
    # Bøttene følger både avstandsklassene (50–400, 500–2500, 3000–10000) og bøttene i calib_dist.php.
    assert out["bins"] == [0, 1, 2, 3, 7, 11, -1]


@needs_php
def test_reports_become_locator_pairs_without_calls():
    reps = [["20m", 59.9, 10.7, "LA1AA", 51.5, -0.1, "G4XX", 30.0],
            ["20m", 59.8, 10.9, "LA2BB", 51.6, -0.2, "G4XX", 20.0],
            ["20m", 59.9, 10.7, "LA1AA", 51.5, -0.1, "G4XX", 10.0],
            ["40m", 59.9, 10.7, "LA1AA", 40.0, -74.0, "W2YY", None]]
    out = php({"mode": "reports", "reports": reps})
    by = {(p["band"], p["tx"], p["rx"]): p for p in out}
    p = by[("20m", "JO59", "IO91")]
    assert p["n"] == 3 and p["ntx"] == 2 and p["nrx"] == 1 and p["snr"] == 20.0 and p["pwr"] is None
    assert 1100 < p["km"] < 1200
    assert by[("40m", "JO59", "FN30")]["snr"] is None  # DX-cluster: ingen SNR
    assert "LA1AA" not in json.dumps(out)


@needs_php
def test_log_backfills_wspr_newest_first_and_stores_other_sources(tmp_path):
    dsn = f"sqlite:{tmp_path / 's.sqlite'}"
    now = int(NOW.timestamp())
    hrs = [LAST - k * 3600 for k in range(10)]
    wspr = {str(h): [pair(), pair(rx="JO69", km=110, snr=55.0, n=4)] for h in hrs[:8]}
    wspr[str(hrs[1])] = [pair(rx=f"I{chr(65 + i // 100)}{i % 100:02d}", n=1) for i in range(300)]  # nådde taket for 40m
    rbn = [["20m", 59.9, 10.7, "LA1AA", 51.5, -0.1, "G4XX", 30.0]]
    out = php({"mode": "log", "dsn": dsn, "runs": [
        {"now": now, "wspr": wspr, "buffered": {"rbn": {str(LAST): rbn}, "xyz": {str(LAST): rbn}}},
        {"now": now + 600, "wspr": wspr},   # ingenting nytt før 2 timer til er hentet
    ]})
    assert out["msgs"][0] == "spottarkiv 6 WSPR-timer (310 par), rbn 1 par"
    assert out["msgs"][1].startswith("spottarkiv 2 WSPR-timer (4 par)")  # timene 6–7; 8–9 mangler hos wspr.live
    hours = {(int(h["ts"]), h["src"]): h for h in out["hours"]}
    assert len([k for k in hours if k[1] == "wspr"]) == 8
    assert int(hours[(hrs[1], "wspr")]["capped"]) == 1 and int(hours[(hrs[0], "wspr")]["capped"]) == 0
    assert int(hours[(LAST, "rbn")]["spots"]) == 1 and all(k[1] != "xyz" for k in hours)
    # Langtidsarkivet: per 3 timer, sender og avstandsbøtte, summert over timene i blokken.
    block = LAST // 10800 * 10800
    longs = [r for r in out["long"] if int(r["ts"]) == block and r["src"] == "wspr" and r["tx"] == "JO59"]
    in_block = [h for h in hrs[:8] if block <= h < block + 10800]
    nvis = next(r for r in longs if int(r["bin"]) == 1)
    assert int(nvis["n"]) == 4 * len([h for h in in_block if h != hrs[1]]) and nvis["snr"] == 55.0
    st = out["status"]
    assert st["sources"]["wspr"]["pairs"]["rows"] == 310 + 4 and st["sources"]["rbn"]["last_24h"]["hours"] == 1
    assert st["size_mb"] is None  # SQLite


@needs_php
def test_put_replaces_wspr_hour_but_merges_other_sources(tmp_path):
    dsn = f"sqlite:{tmp_path / 's.sqlite'}"
    now = int(NOW.timestamp())
    r1 = [["20m", 59.9, 10.7, "LA1AA", 51.5, -0.1, "G4XX", 30.0]]
    r2 = [["20m", 59.9, 10.7, "LA1AA", 60.5, 5.1, "LA9ZZ", 30.0]]
    out = php({"mode": "log", "dsn": dsn, "runs": [
        {"now": now, "wspr": {str(LAST): [pair(), pair(rx="JO69", km=110)]}, "buffered": {"pskr": {str(LAST): r1}}},
        {"now": now, "buffered": {"pskr": {str(LAST): r2}}},
    ]})
    pskr = [p for p in out["pairs"] if p["src"] == "pskr"]
    assert sorted(p["rx"] for p in pskr) == ["IO91", "JP20"]


@needs_php
def test_calib_groups_from_store(tmp_path):
    dsn = f"sqlite:{tmp_path / 's.sqlite'}"
    pairs = [pair(rx="IO91", n=6, snr=40.0, nrx=3), pair(rx="IN78", n=4, snr=30.0, km=1600, nrx=2),
             pair(tx="FN42", rx="JO59", n=9, km=5800),                  # sender utenfor området: ikke med
             pair(tx="JO39", rx="JO69", n=5, km=200, nrx=4, snr=50.0),   # mottakere i JO69 lyttet på 40 m
             pair(tx="JO49", rx="IO91", n=3, pwr=10.0)]                  # QRP: ikke med (som calib_query)
    out = php({"mode": "groups", "dsn": dsn, "hour": LAST, "puts": [{"hour": LAST, "src": "wspr", "pairs": pairs}]})
    eu = next(g for g in out if g["loc"] == "JO59" and g["path"] == "eu" and not g.get("silent"))
    assert eu["n"] == 10 and eu["rx"] == 5 and eu["snr"] == 40.0 and eu["km"] == pytest.approx(1330.0)
    assert eu["lat"] == 59.5 and eu["lon"] == 11.0
    assert not any(g["loc"] in ("FN42", "JO49") for g in out)
    # JO59 var aktiv (10 spotter), men ingen i JO69 (ca. 110 km unna) hørte den: stille nvis-gruppe.
    silent = [g for g in out if g.get("silent")]
    assert [(g["loc"], g["path"], g["rx"]) for g in silent] == [("JO59", "nvis", 4)]
    # Nådde en time taket på antall par, kan par mangle: da ingen stille grupper.
    out = php({"mode": "groups", "dsn": dsn, "hour": LAST, "puts": [{"hour": LAST, "src": "wspr", "pairs": pairs, "capped": True}]})
    assert not any(g.get("silent") for g in out)
    assert php({"mode": "groups", "dsn": dsn, "hour": LAST - 3600, "puts": []}) is None


@needs_php
def test_calibration_falls_back_to_store_when_wspr_live_fails(tmp_path):
    data = _site(tmp_path)
    dsn = f"sqlite:{tmp_path / 'c.sqlite'}"
    store = {str(LAST): [pair(n=12, snr=45.0, nrx=4)]}
    out = php({"mode": "run", "dsn": dsn, "data": str(data), "now": int(NOW.timestamp()),
               "sources": {"wspr": {}, "wspr_store": store}})
    assert "spottarkiv 1 WSPR-timer (1 par)" in out["msg"]
    obs = [o for o in out["obs"] if o["src"] == "wspr"]
    assert [(int(o["ts"]), o["loc"], o["path"], int(o["n"])) for o in obs] == [(LAST, "JO59", "eu", 12)]
    assert obs[0]["snr_meas"] == 45.0 and obs[0]["snr_model"] is not None


@needs_php
def test_history_spots(tmp_path):
    import os
    import socket
    import time
    import urllib.error
    import urllib.request

    site = tmp_path / "site"
    shutil.copytree(Path(__file__).resolve().parents[2] / "frontend" / "api", site / "api")
    db = tmp_path / "c.sqlite"
    now = int(NOW.timestamp())
    php({"mode": "log", "dsn": f"sqlite:{db}", "runs": [{"now": now, "wspr": {
        str(LAST): [pair(), pair(rx="JO69", km=110), pair(tx="IO91", rx="JN58", band="20m", km=1000)]},
        "buffered": {"dxc": {str(LAST): [["20m", 59.9, 10.7, "LA1AA", 40.0, -74.0, "W2YY", None]]}}}]})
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
        rng = "&from=2026-12-08&to=2026-12-09"
        out = json.loads(get("?type=spots" + rng))
        assert out["count"] == 4 and out["rows"][0]["time"] == "2026-12-08T11:00:00Z" and "ts" not in out["rows"][0]
        assert json.loads(get("?type=spots&src=dxc" + rng))["rows"][0]["snr"] is None
        assert json.loads(get("?type=spots&path=nvis" + rng))["count"] == 1
        assert json.loads(get("?type=spots&loc=JN58" + rng))["count"] == 1        # treffer mottakeren
        assert json.loads(get("?type=spots&band=20m&src=wspr" + rng))["count"] == 1
        csv = get("?type=spots&format=csv" + rng)
        assert csv.splitlines()[0] == "time,src,band,tx,rx,n,ntx,nrx,snr,pwr,km"
        lo = json.loads(get("?type=spots_long&loc=JO59&src=wspr" + rng))
        assert lo["block_h"] == 3 and sorted(r["km_bin"] for r in lo["rows"]) == [[50, 200], [1000, 1500]]
        assert json.loads(get("?type=spots_long&bin=1" + rng))["count"] == 1
        st = json.loads(get("?type=store"))
        assert set(st["sources"]) == {"wspr", "dxc"} and st["keep_days"] == {"pairs": 45, "long": 800}
        for bad in ("?type=spots&from=2026-11-01&to=2026-12-01", "?type=spots_long&bin=99", "?type=spots&loc=X"):
            with pytest.raises(urllib.error.HTTPError) as e:
                get(bad)
            assert e.value.code == 400, bad
    finally:
        proc.terminate()
