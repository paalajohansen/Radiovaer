"""Lesesiden for ringqso-rapportene (reports.php, lib/rqso_feed.php): siste rapporter med det modellen ventet."""

from __future__ import annotations

import json
import sqlite3
import time
import urllib.error
import urllib.request

import pytest

from .test_ringqso import BASE, clear, get, php, post, site  # noqa: F401  (site er en fixture)


def test_reports_without_locators_or_calls(site):  # noqa: F811
    clear(site)
    now = int(time.time())
    code, _ = post(site, {"reports": [
        {**BASE, "id": "a", "call": "LA1ABC", "to_call": "LA2XYZ", "time": now - 600},
        {**BASE, "id": "b", "report": "0", "time": now - 300},
        {**BASE, "id": "c", "to_loc": "JO59jx", "time": now - 200},  # under 50 km: ikke med
    ]})
    assert code == 201
    out = get(site, "reports.php")
    assert out["count"] == 2 and not out["truncated"]
    text = json.dumps(out)
    for secret in ("JO59", "JP31", "LA1ABC", "LA2XYZ", "rq:a", "\"lat\"", "\"to_loc\""):
        assert secret not in text
    newest, older = out["reports"]
    assert newest["time"] > older["time"]
    assert not newest["heard"] and newest["bound"] and newest["rating"] == 0
    assert older["heard"] and older["band"] == "80m" and older["path"] == "nvis" and older["km"] % 10 == 0
    # Ratingen for den som lyttet: 59+20 over S5 er 44 dB i SSB, «godt»; uhørt er «stengt».
    assert older["rating_own"] == 3 and newest["rating_own"] == 0
    # Timen er ikke gjort opp ennå: regnet ut nå, på samme skala som rapporten.
    exp = older["expected"]
    assert exp is not None and exp["from"] == "now" and isinstance(exp["snr_ref"], float)
    assert older["diff"] == pytest.approx(older["snr_ref"] - exp["snr_ref"], abs=0.11)
    assert 0 <= exp["rating"] <= 3 and (exp["rel"] is None or 0 <= exp["rel"] <= 100)
    b = out["bands"]["80m"]
    assert b["reports"] == 2 and b["heard"] == 1 and b["compared"] == 1
    assert out["levels"]["ssb"] == [37.0, 45.0, 53.0]


def test_uses_logged_hour_when_present(site):  # noqa: F811
    clear(site)
    now = int(time.time())
    post(site, {**BASE, "id": "e", "time": now - 120})
    hour = (now - 120) // 3600 * 3600
    with sqlite3.connect(site["db"]) as c:
        c.execute("""CREATE TABLE IF NOT EXISTS rqso_eval (ts INTEGER NOT NULL, band VARCHAR(4) NOT NULL, path VARCHAR(4) NOT NULL,
            loc VARCHAR(8) NOT NULL, mode VARCHAR(4), km REAL, n INTEGER NOT NULL, h INTEGER NOT NULL, rel REAL NULL, r_model INTEGER NULL,
            r_cal INTEGER NULL, r_meas INTEGER, snr_meas REAL NULL, snr_model REAL NULL, snr_off REAL NULL, muf REAL NULL,
            PRIMARY KEY (ts, band, path, loc))""")
        c.execute("DELETE FROM rqso_eval")
        # Ruten midt mellom endene, regnet som i PHP.
        sq = php('$a = M\\parse_target("JO59jw"); $b = M\\parse_target("JP31ab");'
                 ' echo json_encode(M\\square_of(($a[0] + $b[0]) / 2, ($a[1] + $b[1]) / 2));')
        c.execute("INSERT INTO rqso_eval (ts, band, path, loc, mode, km, n, h, rel, r_model, r_cal, r_meas, snr_meas, snr_model, snr_off, muf)"
                  " VALUES (?, '80m', 'nvis', ?, 'ssb', 300, 1, 1, 42, 2, 2, 3, 60, 40.0, 5.0, 6.0)", (hour, sq))
    r = get(site, "reports.php?hours=1")["reports"][0]
    assert r["expected"]["from"] == "hourly" and r["expected"]["snr_ref"] == 45.0 and r["expected"]["rel"] == 42
    assert r["expected"]["rating"] == 2  # 45 dB-Hz er «ok» i SSB, 3,6 MHz er under MUF 6


def test_filters_and_errors(site):  # noqa: F811
    assert get(site, "reports.php?band=20m")["count"] == 0
    for q in ("hours=0", "hours=500", "band=11m", "path=moon", "from=2026-12-02&to=2026-12-01", "from=2026-11-01&to=2026-12-01"):
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(site["url"] + "reports.php?" + q, timeout=10)
        assert e.value.code == 400


def test_own_rating_with_assumed_noise(site):  # noqa: F811
    # 59 uten støygulv på 160 m: S4 antas, 30 dB over støyen er «godt» for den som lyttet,
    # selv om standardstasjonen (støy i boligstrøk) bare får «svakt» eller «ok».
    clear(site)
    now = int(time.time())
    b = {k: v for k, v in BASE.items() if k != "noise"}
    assert post(site, {**b, "id": "s4", "band": "160m", "report": "59", "time": now - 60})[0] == 201
    r = get(site, "reports.php?hours=1")["reports"][0]
    assert r["noise_assumed"] and r["snr_db"] == pytest.approx(30.0, abs=0.1)
    assert r["rating_own"] == 3 and r["rating"] in (1, 2)


def test_chain_received_report_without_noise_from_strong_station(site):  # noqa: F811
    # Som på ringen.html 2026-12-27 (80 m, ca. 330 km): samme QSO begge veier. Den ene med støy S2, den
    # andre (motstasjonens rapport på en sterk stasjon, 1 kW) uten støygulv. Den uten støy skal vises
    # som «godt» for den som lyttet (59 over S4 = 30 dB), selv om standardstasjonen får lite.
    clear(site)
    now = int(time.time())
    b = {k: v for k, v in BASE.items() if k != "noise"}
    assert post(site, {"reports": [
        {**BASE, "id": "s2", "noise": "S2", "report": "59", "time": now - 120},
        {**b, "id": "s4", "loc": BASE["to_loc"], "to_loc": BASE["loc"], "report": "59", "to_power": 1000, "time": now - 120},
    ]})[0] == 201
    reps = {r["noise"] or "S4?": r for r in get(site, "reports.php?hours=1")["reports"]}
    s2, s4 = reps["S2"], reps["S4?"]
    assert s4["heard"] and s4["noise_assumed"] and s4["snr_db"] == pytest.approx(30.0, abs=0.1)
    assert s4["rating_own"] == 3 and s2["rating_own"] == 3
    # Standardstasjonen: 12 dB mindre SNR (S4 mot S2) og 10 dB for 1 kW.
    assert s2["snr_ref"] - s4["snr_ref"] == pytest.approx(22.0, abs=1.5)


def test_old_rows_are_rederived_when_first_call_is_reports_php(site):  # noqa: F811
    # Slik radene lå på serveren 2026-12-27: hørt 59 uten støygulv, lagret før S4, og merket −1 fordi
    # omregningen kjørte fra reports.php, der parse_target ikke var lastet. snr_db manglet, og siden viste «Stengt».
    clear(site)
    now = int(time.time())
    assert post(site, {**BASE, "id": "ny", "time": now - 60})[0] == 201   # lager tabellene
    row = php(f'$t = {now - 300}; [$r] = M\\rqso_derive(["loc" => "JO59jw", "to_loc" => "JO49ab", "report" => "59", "band" => "80m",'
              ' "to_power" => 1000, "time" => $t], $t); echo json_encode($r);')
    row.update({"rid": "rq:old", "noise_dbm": None, "snr_db": None, "snr_ref": 34.3, "noise_assumed": -1})
    cols = [c for c in row if c not in ("fa_nat", "fa_eff")]
    with sqlite3.connect(site["db"]) as c:
        c.execute(f"INSERT INTO rqso_reports ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", [row[k] for k in cols])
    # Første kall etter utleggingen er reports.php (ringen.html spør hvert 10. sekund).
    r = [x for x in get(site, "reports.php?hours=1")["reports"] if x["noise"] is None][0]
    assert r["noise_assumed"] and r["snr_db"] == pytest.approx(30.0, abs=0.1)
    assert r["rating_own"] == 3 and r["snr_ref"] != 34.3
    st = get(site, "report.php?status")["noise_s4"]
    assert st == {"assumed": 1, "failed": 0, "pending": 0}
