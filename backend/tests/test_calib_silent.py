"""Stille bånd i kalibreringen: sendere som var aktive, men ikke ble hørt på en avstand (lib/calib.php)."""

from __future__ import annotations

import json
import random
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.test_calib import NOW, _site, cell, php

pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")

FLOOR_37 = -28.0 + 84 - 37.0  # 19 dB-Hz ved 100 W for en sender på 5 W (37 dBm)


def test_active_and_listen_queries():
    start = int(datetime(2026, 12, 8, 11, tzinfo=timezone.utc).timestamp())
    out = php({"mode": "silent", "start": start, "end": start + 3600, "active": {}, "listen": {}})
    q = out["active"]
    assert "countIf(distance BETWEEN 50 AND 400) AS n_nvis" in q and "countIf(distance BETWEEN 3000 AND 10000) AS n_dx" in q
    assert "HAVING n >= 6 AND (n_nvis = 0 OR n_eu = 0 OR n_dx = 0)" in q and "power BETWEEN 20 AND 50" in q
    assert "time >= '2026-12-08 11:00:00' AND time < '2026-12-08 12:00:00'" in q
    lq = out["listen"]
    assert "substring(rx_loc, 1, 4) AS loc" in lq and "uniqExact(rx_sign) AS rx" in lq and "power" not in lq
    assert out["groups"] == []


def test_silent_groups_need_activity_and_listeners():
    # JO59 (Oslo) hørt 10 ganger på 60 m, bare på Europa-avstand.
    active = {"data": [
        {"band": 5, "loc": "JO59", "lat": 59.5, "lon": 11.0, "n": "10", "tx": "2", "pwr": 37,
         "n_nvis": "0", "n_eu": "10", "n_dx": "0"},
        {"band": 5, "loc": "JO22", "lat": 52.5, "lon": 5.0, "n": "4", "tx": "1", "pwr": 37,  # for lite aktiv
         "n_nvis": "0", "n_eu": "4", "n_dx": "0"},
    ]}
    listen = {"data": [
        {"band": 5, "loc": "JP60", "lat": 60.5, "lon": 9.0, "rx": "2"},    # ~150 km
        {"band": 5, "loc": "JO58", "lat": 58.5, "lon": 13.0, "rx": "1"},   # ~150 km
        {"band": 5, "loc": "FN42", "lat": 42.5, "lon": -71.0, "rx": "1"},  # ~5600 km: bare én på DX
        {"band": 7, "loc": "JO60", "lat": 60.5, "lon": 11.0, "rx": "5"},   # annet bånd
    ]}
    g = php({"mode": "silent", "start": 0, "end": 3600, "active": active, "listen": listen})["groups"]
    assert len(g) == 1
    s = g[0]
    assert (s["band"], s["loc"], s["path"], s["n"], s["rx"], s["tx"], s["snr"], s["pwr"], s["silent"]) == \
        ("60m", "JO59", "nvis", 0, 3, 2, None, 37.0, True)
    assert 100 < s["km"] < 200
    # Bare sender-bånd som også er blant de hørte gruppene (de er kuttet til de mest aktive).
    heard = [{"band": "60m", "loc": "JO59", "path": "eu"}]
    assert php({"mode": "silent", "start": 0, "end": 3600, "active": active, "listen": listen, "heard": heard})["kept"] == g
    other = [{"band": "40m", "loc": "JO59", "path": "eu"}, {"band": "60m", "loc": "JO22", "path": "eu"}]
    assert php({"mode": "silent", "start": 0, "end": 3600, "active": active, "listen": listen, "heard": other})["kept"] == []


def test_silent_residual():
    # Modellen venter 20 dB over grensen og ble ikke hørt: avviket er stort og negativt.
    far = php({"mode": "resid", "model": FLOOR_37 + 20, "off": 0.0, "floor": FLOOR_37})
    near = php({"mode": "resid", "model": FLOOR_37 + 8, "off": 0.0, "floor": FLOOR_37})
    assert far < near < -10
    assert near == pytest.approx(-8 * 0.2420 / 0.1587, abs=0.1)  # −σ·φ(−1)/Φ(−1)
    # Dagens korreksjon er utgangspunktet.
    assert php({"mode": "resid", "model": FLOOR_37 + 12, "off": -4.0, "floor": FLOOR_37}) == pytest.approx(near - 4, abs=0.01)


def _trials(n, truth, mu_lo=8.0, mu_hi=24.0, seed=3, band="60m", path="eu", with_silent=True, prev=0.0):
    """Sender og avstand med kjent utfall: signalet er modell + truth + N(0, 8). Under grensen = stille."""
    rnd = random.Random(seed)
    ts = int(NOW.timestamp()) - 3600
    out = []
    for _ in range(n):
        model = FLOOR_37 + rnd.uniform(mu_lo, mu_hi) - prev
        x = model + truth + rnd.gauss(0, 8)
        base = {"ts": ts, "path": path, "band": band, "blk": 4, "zone": 2, "kpc": 0, "pwr": 37.0, "snr_model": model}
        if x >= FLOOR_37:
            out.append({**base, "snr_meas": x})
        elif with_silent:
            out.append({**base, "snr_meas": None, "silent": 1})
    return out


def _converge(rows_fn, days=8):
    cal = None
    for d in range(days):
        cal = php({"mode": "compute", "obs": rows_fn(cal), "now": int(NOW.timestamp()), "prev": cal})
    return cal


def test_silent_groups_close_a_band_that_is_never_heard():
    # 60 m på Europa-avstand: åpent som modellen sier om dagen (blokk 4), helt stengt om kvelden (blokk 6,
    # 40 dB svakere enn modellen). Uten de stille gruppene finnes ingen data for kvelden, og den arver
    # dagnivået (bortsett fra de få som slapp gjennom). Med dem går kvelden til største korreksjon.
    def rows(with_silent, day):
        day_rows = _trials(400, 0.0, with_silent=with_silent, seed=day)
        night = _trials(200, -40.0, with_silent=with_silent, seed=100 + day)
        for r in night:
            r["blk"] = 6
        return day_rows + night

    heard = both = None
    for d in range(6):
        heard = php({"mode": "compute", "obs": rows(False, d), "now": int(NOW.timestamp()), "prev": heard})
        both = php({"mode": "compute", "obs": rows(True, d), "now": int(NOW.timestamp()), "prev": both})
    assert heard["groups_silent"] == 0 and both["groups_silent"] > 0
    assert cell(heard, band="60m", blk=6) > -10  # bare de få som slapp gjennom
    assert cell(both, band="60m", blk=6) == -15.0
    # Dagen er fortsatt riktig.
    assert abs(cell(both, band="60m")) < 1.5
    assert both["summary"]["eu"]["60m"]["silent"] > 0 and both["silent_sigma_db"] == 8.0


def test_silent_groups_do_not_bias_a_correct_model():
    cal = _converge(lambda cal: _trials(800, 0.0, seed=5), days=4)
    assert cal["groups_silent"] > 20
    assert abs(cell(cal, band="60m")) < 1.5


def test_silent_groups_ignored_where_model_expects_silence():
    rows = _trials(200, 0.0, mu_lo=-10.0, mu_hi=4.0, seed=7)
    cal = php({"mode": "compute", "obs": rows, "now": int(NOW.timestamp())})
    assert cal["groups_silent"] == 0 and cal["skipped_silent"] > 0 and cell(cal, band="60m") == 0.0


def test_run_logs_silent_groups(tmp_path):
    data = _site(tmp_path)
    db = tmp_path / "calib.sqlite"
    last = NOW.replace(minute=0) - timedelta(hours=1)
    heard = {"band": "20m", "loc": "JO59", "lat": 59.5, "lon": 10.9, "path": "eu", "n": 12, "tx": 1, "rx": 9,
             "snr": 41.0, "pwr": 37.0, "km": 1200.0}
    quiet = {"band": "20m", "loc": "JO59", "lat": 59.5, "lon": 10.9, "path": "dx", "n": 0, "tx": 1, "rx": 14,
             "snr": None, "pwr": 37.0, "km": 6000.0, "silent": True}
    hours = {str(int((last - timedelta(hours=k)).timestamp())): [heard, quiet] for k in range(3)}
    out = php({"mode": "run", "dsn": f"sqlite:{db}", "data": str(data), "now": int(NOW.timestamp()),
               "sources": {"wspr": hours}})
    assert "logget 3 timer (6 grupper)" in out["msg"] and "stille grupper" in out["msg"]
    q = [r for r in out["rows"] if r["path"] == "dx"]
    assert len(q) == 3 and all(r["silent"] == 1 and r["r_meas"] == 0 and r["snr_meas"] is None and r["n"] == 0 for r in q)
    assert all(r["silent"] is None for r in out["rows"] if r["path"] == "eu")
    acc = json.loads((data / "calib" / "accuracy.json").read_text())
    a = acc["last14"]["all"]
    assert a["groups"] == 6 and a["silent"] == 3 and a["snr_groups"] <= 3
    assert acc["last14"]["paths"]["dx"]["20m"]["silent"] == 3
    cal = json.loads((data / "calib" / "calibration.json").read_text())
    assert "groups_silent" in cal and acc["calibration"]["groups_silent"] == cal["groups_silent"]
