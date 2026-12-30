"""Kalibreringen mot WSPR over tid på serveren (frontend/api/v1/lib/calib.php)."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from radiovaer import model, validate

RUNNER = Path(__file__).parent / "php" / "run_calib.php"
FX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 8, 12, 40, tzinfo=timezone.utc)

pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")


def php(job: dict) -> dict:
    res = subprocess.run(["php", str(RUNNER)], input=json.dumps(job), capture_output=True, text=True)
    assert res.returncode == 0, res.stderr + res.stdout
    return json.loads(res.stdout)


def obs(n, resid, model_snr=50.0, pwr=37.0, path="eu", band="20m", blk=4, zone=2, kpc=0, age_h=1):
    ts = int(NOW.timestamp()) - age_h * 3600
    return [{"ts": ts, "path": path, "band": band, "blk": blk, "zone": zone, "kpc": kpc, "pwr": pwr,
             "snr_model": model_snr, "snr_meas": model_snr + resid} for _ in range(n)]


def test_query_and_parse():
    start = int(datetime(2026, 12, 8, 11, tzinfo=timezone.utc).timestamp())
    raw = {"data": [
        {"band": 14, "loc": "JO59", "lat": 59.5, "lon": 10.9, "path": "eu", "n": "12", "tx": "1", "rx": "9",
         "snr": 41.0, "pwr": 37, "km": 1200.5},
        {"band": 14, "loc": "jo59", "lat": 59.5, "lon": 10.9, "path": "eu", "n": "5", "tx": "1", "rx": "3",
         "snr": 41.0, "pwr": 37, "km": 1200.5},  # ugyldig lokator
        {"band": 2, "loc": "JO59", "lat": 59.5, "lon": 10.9, "path": "eu", "n": "5", "tx": "1", "rx": "3",
         "snr": 41.0, "pwr": 37, "km": 1200.5},  # ukjent bånd
    ]}
    out = php({"mode": "query", "start": start, "end": start + 3600, "raw": raw})
    q = out["query"]
    assert "time >= '2026-12-08 11:00:00' AND time < '2026-12-08 12:00:00'" in q
    assert "quantileExact(0.5)(power) AS pwr" in q and "uniqExact(rx_sign) AS rx" in q
    # Avstandsklassene og båndene er de samme som i validate.py.
    for p, (lo, hi) in validate.PATH_KM.items():
        assert f"distance BETWEEN {lo} AND {hi}, '{p}'" in q
    assert out["groups"] == [{"band": "20m", "loc": "JO59", "lat": 59.5, "lon": 10.9, "path": "eu", "n": 12, "tx": 1,
                              "rx": 9, "snr": 41.0, "pwr": 37.0, "km": 1200.5}]


def cell(cal, path="eu", band="20m", blk=4, zone=2, kpc=0):
    return cal["snr"][path][band][blk][zone][kpc]


def test_compute_moves_at_most_max_step_per_day():
    # Lite data (5 grupper): høyst litt over 2 dB første døgn.
    few = php({"mode": "compute", "obs": obs(5, 12.0), "now": int(NOW.timestamp())})
    step = 2.0 + 6.0 * 5 / 25
    assert 0 < cell(few) <= step + 0.05
    # Mye data (300 grupper som sier −12): nesten 8 dB første døgn, så målet nås raskt.
    cal = php({"mode": "compute", "obs": obs(300, -12.0), "now": int(NOW.timestamp())})
    assert cell(cal) == pytest.approx(-(2.0 + 6.0 * 300 / 320), abs=0.06)
    assert cell(cal, band="40m") == 0.0 and cell(cal, path="dx") == 0.0
    # Andre blokker og soner for samme bånd og avstand arver nivået for båndet.
    assert cell(cal, blk=0, zone=0) == cell(cal)
    assert cal["groups"] == 300 and cal["summary"]["eu"]["20m"]["target"] < -11.5
    assert cal["fast_step_db"] == 8.0
    cal2 = php({"mode": "compute", "obs": obs(300, -12.0), "now": int(NOW.timestamp()), "prev": cal})
    assert -12.0 <= cell(cal2) <= -11.4


def test_compute_converges_and_shrinks_thin_cells():
    prev = php({"mode": "compute", "obs": obs(300, 6.0), "now": int(NOW.timestamp())})
    for _ in range(3):
        prev = php({"mode": "compute", "obs": obs(300, 6.0), "now": int(NOW.timestamp()), "prev": prev})
    assert 5.5 <= cell(prev) <= 6.0
    # Én enkelt gruppe flytter nesten ingenting.
    one = php({"mode": "compute", "obs": obs(1, -20.0, band="40m"), "now": int(NOW.timestamp())})
    assert -2.6 < cell(one, band="40m") < 0


def test_compute_ignores_weak_signals_and_old_data_counts_less():
    # Modellen venter 20 dB-Hz fra en 200 mW-sender (grense 33 dB-Hz): sensurert, brukes ikke.
    cal = php({"mode": "compute", "obs": obs(300, 15.0, model_snr=20.0, pwr=23.0), "now": int(NOW.timestamp())})
    assert cal["groups"] == 0 and cal["skipped_weak"] == 300 and cell(cal) == 0.0
    # Nye grupper sier −6, gamle (6 uker) sier +6: snittet heller mot de nye.
    mixed = obs(100, -6.0) + obs(100, 6.0, age_h=24 * 41)
    cal = php({"mode": "compute", "obs": mixed, "now": int(NOW.timestamp())})
    assert cal["summary"]["eu"]["20m"]["target"] < -4


def test_compute_limits_total_correction():
    prev = {"snr": {"eu": {"20m": [[[14.5, 0.0]] * 3] * 8}}}
    cal = php({"mode": "compute", "obs": obs(300, 25.0), "now": int(NOW.timestamp()), "prev": prev})
    assert cell(cal) == 15.0


def _site(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    (data / "voacap").mkdir(parents=True)
    for lat in (55, 60):
        shutil.copy(FX / f"voacap_lat{lat}.json", data / "voacap" / f"lat{lat}.json")
    (data / "voacap" / "meta.json").write_text(json.dumps({"lats": [55, 60], "ssn": 90, "generated_at": "x"}))
    indices = {"sfi": 150.0, "kp_now": 2.33, "ssn": 120, "kp_series": [], "xray": {"flux": 2e-6},
               "protons": {"flux": 0.5}}
    (data / "indices.json").write_text(json.dumps(indices))
    (data / "ionosondes.json").write_text(json.dumps({"stations": []}))
    return data


def test_run_logs_hours_writes_calibration_and_accuracy(tmp_path):
    data = _site(tmp_path)
    db = tmp_path / "calib.sqlite"
    last = NOW.replace(minute=0) - timedelta(hours=1)  # 11 UTC er siste hele time etter 15 min forsinkelse
    groups = [
        {"band": "20m", "loc": "JO59", "lat": 59.5, "lon": 10.9, "path": "eu", "n": 12, "tx": 1, "rx": 9,
         "snr": 41.0, "pwr": 37.0, "km": 1200.0},
        {"band": "40m", "loc": "JO59", "lat": 59.5, "lon": 10.9, "path": "nvis", "n": 4, "tx": 1, "rx": 3,
         "snr": 30.0, "pwr": 30.0, "km": 250.0},
        {"band": "160m", "loc": "JO22", "lat": 52.5, "lon": 4.9, "path": "eu", "n": 3, "tx": 1, "rx": 3,
         "snr": 20.0, "pwr": 37.0, "km": 700.0},
    ]
    hours = {str(int((last - timedelta(hours=k)).timestamp())): groups for k in range(3)}
    other = {str(int(last.timestamp())): [{**groups[0], "snr": 35.0, "pwr": None, "n": 30},
                                          {**groups[1], "snr": None, "pwr": None}]}  # uten SNR: logges ikke
    job = {"mode": "run", "dsn": f"sqlite:{db}", "data": str(data), "now": int(NOW.timestamp()),
           "sources": {"wspr": hours, "psk": other}}
    out = php(job)
    assert "logget 4 timer (10 grupper)" in out["msg"] and "ny kalibrering" in out["msg"]
    rows = out["rows"]
    assert len(rows) == 10 and {r["src"] for r in rows} == {"wspr", "psk"}
    # Modellens rating er den samme som Python-modellen gir for samme sted og time.
    t = last + timedelta(minutes=30)
    vc = model.voacap_at(59.5, 10.9, validate.voacap_rows_around(59.5, [json.loads((FX / f"voacap_lat{x}.json").read_text()) for x in (55, 60)]))
    fc = model.forecast(59.5, 10.9, t, 1, 150.0, lambda _t: 2.33, {"nvis": 1.0, "eu": 1.0, "dx": 1.0}, voacap=vc,
                        voacap_sfi=model.sfi_from_ssn(90), events={"xray": 2e-6, "protons": 0.5}, step_minutes=30,
                        trace=True)[0]
    r = next(r for r in rows if r["ts"] == int(last.timestamp()) and r["band"] == "20m" and r["src"] == "wspr")
    assert r["r_model"] == fc["paths"]["eu"]["bands"]["20m"]["rating"] == r["r_cal"]
    assert abs(r["snr_model"] - fc["paths"]["eu"]["snr"]["20m"]) < 0.11 and r["r_meas"] == 2
    # 160 m har SNR forlenget fra 80 og 60 m (voacap_path), så den kalibreres også.
    assert next(r for r in rows if r["band"] == "160m")["snr_model"] is not None
    assert next(r for r in rows if r["src"] == "psk")["pwr"] is None

    cal = json.loads((data / "calib" / "calibration.json").read_text())
    assert cal["groups"] == 6  # 20 m og 40 m fra WSPR i tre timer; 160 m og PSK uten effekt telles ikke
    # MUF-grensen på kort hold (calib_muf.php): 40 m hørt på 250 km i tre timer.
    assert set(cal["muf"]["bands"]) == set(model.NVIS_MUF_BANDS)
    assert cal["muf"]["summary"]["40m"]["groups_heard"] == 3 and cal["muf"]["summary"]["60m"]["groups_heard"] == 0
    acc = json.loads((data / "calib" / "accuracy.json").read_text())
    assert acc["days"][0]["day"] == "2026-12-08" and acc["days"][0]["groups"] == 10
    assert set(acc["last14"]["sources"]) == {"wspr", "psk"} and acc["hours"] == 4

    # Neste time: allerede logget, og kalibreringen er fersk, så ingenting nytt.
    again = php({**job, "now": int(NOW.timestamp()) + 600})
    assert "logget 0 timer" in again["msg"] and "ny kalibrering" not in again["msg"]
    # Den nye kalibreringen brukes når neste time logges (snr_off), og prognosen følger den.
    nxt = NOW + timedelta(hours=1)
    later = {"wspr": {str(int((nxt.replace(minute=0) - timedelta(hours=1)).timestamp())): groups[:1]}}
    out = php({**job, "now": int(nxt.timestamp()), "sources": later})
    newest = [r for r in out["rows"] if r["ts"] == int((nxt.replace(minute=0) - timedelta(hours=1)).timestamp())]
    t2 = nxt.replace(minute=30) - timedelta(hours=1)
    offs = model.calibration_offsets(cal, 59.5, 10.9, t2, 2.33)
    assert offs["eu"]["20m"] != 0
    assert len(newest) == 1 and newest[0]["snr_off"] == offs["eu"]["20m"]


def test_history_endpoint(tmp_path):
    """history.php mot en SQLite-database fylt av timesjobben."""
    import os
    import socket
    import time
    import urllib.error
    import urllib.request

    site = tmp_path / "site"
    shutil.copytree(Path(__file__).resolve().parents[2] / "frontend" / "api", site / "api")
    data = _site(site)
    db = tmp_path / "calib.sqlite"
    last = NOW.replace(minute=0) - timedelta(hours=1)
    g = {"band": "20m", "loc": "JO59", "lat": 59.5, "lon": 10.9, "path": "eu", "n": 12, "tx": 1, "rx": 9,
         "snr": 41.0, "pwr": 37.0, "km": 1200.0}
    hours = {str(int((last - timedelta(hours=k)).timestamp())): [g, {**g, "band": "40m", "loc": "JN58"}] for k in range(3)}
    php({"mode": "run", "dsn": f"sqlite:{db}", "data": str(data), "now": int(NOW.timestamp()), "sources": {"wspr": hours}})
    ini = tmp_path / "db.ini"
    ini.write_text(f'dsn = "sqlite:{db}"\n')

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(["php", "-S", f"127.0.0.1:{port}", "-t", str(site)],
                            env={**os.environ, "RADIOVAER_DB_INI": str(ini)},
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
        out = json.loads(get("?type=obs&from=2026-12-08&to=2026-12-09"))
        assert out["count"] == 6 and not out["truncated"]
        assert out["rows"][0]["time"] == "2026-12-08T09:00:00Z" and out["rows"][0]["r_meas"] == 2
        assert json.loads(get("?type=obs&from=2026-12-08&to=2026-12-09&loc=jo"))["count"] == 3
        assert json.loads(get("?type=obs&from=2026-12-08&to=2026-12-09&band=40m&path=eu"))["count"] == 3
        csv = get("?type=obs&from=2026-12-08&to=2026-12-09&format=csv").splitlines()
        assert csv[0].startswith("time,ts,src,band") and len(csv) == 7
        daily = json.loads(get("?type=daily&from=2026-12-01&to=2026-12-09"))
        assert [d["day"] for d in daily["rows"]] == ["2026-12-08"] and daily["rows"][0]["groups"] == 6
        assert len(json.loads(get("?type=hours&from=2026-12-08&to=2026-12-09"))["rows"]) == 3
        runs = json.loads(get("?type=calibration"))["rows"]
        assert len(runs) == 1
        cal = json.loads(get("?type=calibration&at=2026-12-08"))
        assert cal["snr"]["eu"]["20m"] and cal["groups"] == 6
        conf = json.loads(get("?type=confidence&from=2026-12-01&to=2026-12-09&path=eu&band=20m&src=wspr"))["rows"]
        assert sum(r["n"] for r in conf if r["lead_h"] == 0) == 3 and sum(r["n"] for r in conf if r["lead_h"] == 1) == 2
        assert {r["lead_h"] for r in json.loads(get("?type=confidence&from=2026-12-01&to=2026-12-09&lead=1"))["rows"]} == {1}
        for bad in ("?type=obs&from=2026-11-01&to=2026-12-09", "?type=obs&band=2m", "?type=obs&from=x",
                    "?type=nope", "?type=obs&loc=J'", "?type=confidence&lead=5", "?type=confidence&lead=x"):
            with pytest.raises(urllib.error.HTTPError) as e:
                get(bad)
            assert e.value.code == 400, bad
    finally:
        proc.terminate()


def test_maybe_run_once_per_hour_with_php_config(tmp_path, monkeypatch):
    """Jobben startet fra forecast.php: høyst én gang i timen, med oppsett fra en .php-fil."""
    data = _site(tmp_path)
    db = tmp_path / "calib.sqlite"
    cfg = tmp_path / "db.php"
    cfg.write_text(f"<?php\nreturn ['dsn' => 'sqlite:{db}'];\n")
    last = NOW.replace(minute=0) - timedelta(hours=1)
    g = {"band": "20m", "loc": "JO59", "lat": 59.5, "lon": 10.9, "path": "eu", "n": 12, "tx": 1, "rx": 9,
         "snr": 41.0, "pwr": 37.0, "km": 1200.0}
    job = {"mode": "maybe", "data": str(data), "now": int(NOW.timestamp()),
           "sources": {"wspr": {str(int(last.timestamp())): [g]}}}

    def run(env_ini, **kw):
        res = subprocess.run(["php", str(RUNNER)], input=json.dumps({**job, **kw}), capture_output=True, text=True,
                             env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(tmp_path / "nohome"),
                                  **({"RADIOVAER_DB_INI": env_ini} if env_ini else {})})
        assert res.returncode == 0, res.stderr + res.stdout
        return json.loads(res.stdout)

    assert run(None)["msg"] is None  # uten oppsett skjer ingenting
    out = run(str(cfg))
    assert "logget 1 timer (1 grupper)" in out["msg"]
    assert (data / "calib" / "accuracy.json").exists() and (data / "calib" / "calibration.json").exists()
    assert run(str(cfg), now=int(NOW.timestamp()) + 900)["msg"] is None  # samme time: ikke igjen
    nxt = run(str(cfg), now=int(NOW.timestamp()) + 3600)
    assert nxt["msg"] is not None and "logget 0 timer" in nxt["msg"]  # ny time (kilden har ikke mer)


# ---------- Stasjonsnivåer (lib/stations.php) ----------

TX = {"LA1AA": 8.0, "SM2BB": -6.0, "OH3CC": 0.0, "DL4DD": 12.0, "G5EE": -10.0}
RX = {"LA9RX": 4.0, "SM8RX": -8.0, "OZ7RX": 0.0, "PA6RX": 6.0}


def _learn_hours(n_hours, swing=4.0, start=None, noise_seed=1):
    """Grupper der hvert par hører hverandre med sender + mottaker + forholdene (±swing annenhver time)."""
    import random
    rnd = random.Random(noise_seed)
    start = start or int(NOW.timestamp()) - n_hours * 3600
    hours = []
    for h in range(n_hours):
        cond = swing if h % 2 else -swing
        pairs = [[tx, rx, round(40.0 + cond + ot + orx + rnd.gauss(0, 1.5), 1)]
                 for tx, ot in TX.items() for rx, orx in RX.items()]
        g = {"band": "20m", "loc": "JO59", "path": "eu", "snr_model": 40.0, "snr_off": 0.0, "pairs": pairs}
        hours.append([start + h * 3600, [g]])
    return hours


def test_stations_learn_levels_and_normalizes():
    out = php({"mode": "learn", "src": "pskr", "now": int(NOW.timestamp()), "hours": _learn_hours(120)})
    lv = out["levels"]
    # Hver kombinasjon sender + mottaker læres (delingen mellom dem er vilkårlig, summen ikke).
    for tx, ot in TX.items():
        for rx, orx in RX.items():
            s = lv["t"][tx]["20m"] + lv["r"][rx]["20m"]
            assert abs(s - (ot + orx)) < 1.5, (tx, rx, s)
    assert lv["t"]["LA1AA"]["w"] > 6
    # Den første timen er ingen stasjon kjent; til slutt er spottene normalisert, og det som står
    # igjen er forholdene den timen (±4 dB rundt modellen).
    first, last2 = out["hours"][0][0], out["hours"][-2:]
    assert first["snr_norm"] is None and first["n_norm"] == 0
    for (g,), cond in zip(last2, (-4.0, 4.0) if len(out["hours"]) % 2 == 0 else (4.0, -4.0)):
        assert g["n_norm"] == len(TX) * len(RX)
        assert abs(g["snr_norm"] - (40.0 + cond)) < 1.5, g["snr_norm"]


def test_stations_learn_skips_weak_and_other_sources():
    hours = _learn_hours(4)
    for _, (g,) in hours:
        g["snr_model"] = 15.0  # nær det FT8 kan høre (13 dB-Hz): sensurert
    out = php({"mode": "learn", "src": "pskr", "now": int(NOW.timestamp()), "hours": hours})
    assert out["levels"] == []
    out = php({"mode": "learn", "src": "dxc", "now": int(NOW.timestamp()), "hours": _learn_hours(4)})
    assert out["levels"] == [] and out["hours"][0][0]["snr_norm"] is None


def test_compute_uses_normalized_spots_with_half_weight():
    rows = obs(300, 6.0, pwr=None)
    for r in rows:
        r["snr_norm"] = r["snr_meas"]
    cal = php({"mode": "compute", "obs": rows, "now": int(NOW.timestamp())})
    assert cal["groups"] == 0 and cal["groups_spots"] == 300 and cal["spot_weight"] == 0.5
    assert 5.0 < cell(cal) <= 6.0 and cal["summary"]["eu"]["20m"]["weight"] < 160
    # Uten normalisert SNR brukes de ikke.
    plain = obs(300, 6.0, pwr=None)
    assert php({"mode": "compute", "obs": plain, "now": int(NOW.timestamp())})["groups_spots"] == 0


def test_run_learns_station_levels_and_writes_stations_json(tmp_path):
    data = _site(tmp_path)
    db = tmp_path / "calib.sqlite"
    last = NOW.replace(minute=0) - timedelta(hours=1)
    pairs = [[tx, rx, 40.0 + ot + orx] for tx, ot in TX.items() for rx, orx in RX.items()]
    g = {"band": "20m", "loc": "JO59", "lat": 59.5, "lon": 10.9, "path": "eu", "n": len(pairs), "tx": 5, "rx": 4,
         "snr": 40.0, "pwr": None, "km": 1200.0, "pairs": pairs}
    hours = {str(int((last - timedelta(hours=k)).timestamp())): [g] for k in range(6)}
    job = {"mode": "run", "dsn": f"sqlite:{db}", "data": str(data), "now": int(NOW.timestamp()),
           "sources": {"pskr": hours}}
    out = php(job)
    assert "logget 6 timer" in out["msg"] and "stasjonsnivåer" in out["msg"]
    assert {(s["src"], s["role"]) for s in out["stations"]} == {("pskr", "t"), ("pskr", "r")}
    assert len(out["stations"]) == len(TX) + len(RX)
    # Etter seks timer med 4–5 motstasjoner hver er alle kjent, og de siste timene er normalisert.
    st = json.loads((data / "calib" / "stations.json").read_text())
    assert st["stations"] == len(TX) + len(RX) and set(st["sources"]) == {"pskr", "rbn"}
    assert st["sources"]["pskr"]["t"]["DL4DD"]["*"] > st["sources"]["pskr"]["t"]["G5EE"]["*"]
    rows = out["rows"]
    assert rows[0]["snr_norm"] is None and rows[-1]["snr_norm"] is not None and rows[-1]["n_norm"] == len(pairs)
    acc = json.loads((data / "calib" / "accuracy.json").read_text())
    assert acc["stations"]["pskr"]["tx"] == len(TX) and acc["last14"]["sources"]["pskr"]["snr_groups"] >= 1
    # Eldre database uten de nye kolonnene får dem lagt til.
    import sqlite3
    old = tmp_path / "old.sqlite"
    con = sqlite3.connect(old)
    con.execute("CREATE TABLE calib_obs (ts INTEGER NOT NULL, src VARCHAR(8) NOT NULL, band VARCHAR(4) NOT NULL, "
                "path VARCHAR(4) NOT NULL, loc VARCHAR(4) NOT NULL, lat REAL, lon REAL, km REAL, n INTEGER, tx INTEGER, "
                "rx INTEGER, pwr REAL, snr_meas REAL, kp REAL, nc REAL, blk INTEGER, zone INTEGER, kpc INTEGER, "
                "snr_model REAL NULL, snr_off REAL, muf REAL, r_meas INTEGER, r_model INTEGER, r_cal INTEGER, "
                "PRIMARY KEY (ts, src, band, path, loc))")
    con.commit()
    con.close()
    out = php({**job, "dsn": f"sqlite:{old}"})
    assert "logget 6 timer" in out["msg"] and "snr_norm" in out["rows"][0]
