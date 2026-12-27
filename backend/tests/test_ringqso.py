"""Rapporter fra ringqso.no: skrive-API-et (report.php) og korreksjonen i øyeblikket (lib/ringqso.php)."""

from __future__ import annotations

import json
import os
import shutil
import socket
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FX = Path(__file__).parent / "fixtures"
TOKEN = "test-nokkel-0123456789abcdef"

pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    site = tmp_path_factory.mktemp("site")
    shutil.copytree(ROOT / "frontend" / "api", site / "api")
    data = site / "data"
    (data / "voacap").mkdir(parents=True)
    for lat in (55, 60):
        shutil.copy(FX / f"voacap_lat{lat}.json", data / "voacap" / f"lat{lat}.json")
    shutil.copytree(FX / "voacap_dir", data / "voacap" / "dir")
    (data / "voacap" / "meta.json").write_text(json.dumps({
        "lats": [55, 60], "lons": list(range(-180, 180, 10)), "ssn": 90, "generated_at": "x",
        "targets": {"file": "dir/{lat}_{lon}.json"}}))
    hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    (data / "indices.json").write_text(json.dumps({
        "sfi": 150.0, "kp_now": 2.33, "ssn": 120,
        "kp_series": [{"time": _iso(hour + timedelta(hours=3 * k)), "kp": 2} for k in range(4)],
        "xray": {"flux": 2e-6}, "protons": {"flux": 0.5}, "es": None}))
    (data / "ionosondes.json").write_text(json.dumps({"stations": []}))
    db = site / "rqso.sqlite"
    ini = site / "db.ini"
    ini.write_text(f'dsn = "sqlite:{db}"\n')
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "RADIOVAER_NO_LIVE_WSPR": "1", "RADIOVAER_NO_CALIB_RUN": "1",
           "RADIOVAER_DB_INI": str(ini), "RADIOVAER_REPORT_TOKEN": TOKEN}
    proc = subprocess.Popen(["php", "-S", f"127.0.0.1:{port}", "-t", str(site)], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}/api/v1/"
    for _ in range(50):
        try:
            urllib.request.urlopen(url + "angle.php?km=500&mhz=7.1", timeout=10)
            break
        except OSError:
            time.sleep(0.1)
    yield {"url": url, "db": db}
    proc.terminate()


def post(site, body, token=TOKEN, header="X-Radiovaer-Token"):
    req = urllib.request.Request(site["url"] + "report.php", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **({header: token} if token else {})})
    try:
        r = urllib.request.urlopen(req, timeout=30)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def get(site, q):
    return json.loads(urllib.request.urlopen(site["url"] + q, timeout=30).read())


def clear(site):
    with sqlite3.connect(site["db"]) as c:
        if c.execute("SELECT 1 FROM sqlite_master WHERE name = 'rqso_reports'").fetchone():
            c.execute("DELETE FROM rqso_reports")


def php(code):
    out = subprocess.run(["php", "-r", f'require "{ROOT}/frontend/api/v1/lib/forecast_run.php"; use Radiovaer as M; {code}'],
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


BASE = {"loc": "JO59jw", "to_loc": "JP31ab", "band": "80m", "mode": "ssb", "noise": "S5", "report": "59+20"}


def test_needs_token(site):
    assert post(site, BASE, token=None)[0] == 401
    assert post(site, BASE, token="feil-nokkel-0123456789")[0] == 401
    assert post(site, BASE, header="Authorization", token="Bearer " + TOKEN)[0] == 201
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(site["url"] + "report.php", timeout=10)
    assert e.value.code == 405


@pytest.mark.parametrize("bad", [{"loc": "XX99"}, {"to_loc": ""}, {"band": "11m"}, {"mhz": "27.5"}, {"report": "S12"},
                                 {"report": "kanskje"}, {"noise": "S5+10"}, {"time": "2020-01-01T00:00Z"},
                                 {"to_power": "0"}, {"antenna": "yagi3", "gain": "7"}])
def test_invalid_reports(site, bad):
    code, out = post(site, {**BASE, **bad})
    assert code == 400 and out["ok"] is False and out["error"]


def test_stores_and_derives(site):
    clear(site)
    code, out = post(site, {**BASE, "id": "42", "call": "la1abc", "to_call": "LA2XYZ", "to_power": 100, "to_antenna": "dipole"})
    assert code == 201 and out["stored"] == 1
    r = out["reports"][0]
    # S9+20 = −53 dBm, støy S5 = −97 dBm: SNR 44 dB i 2400 Hz.
    assert r["id"] == "rq:42" and r["band"] == "80m" and r["path"] == "nvis" and r["heard"] and not r["bound"]
    assert r["signal_dbm"] == -53.0 and r["noise_dbm"] == -97.0 and r["snr_db"] == pytest.approx(44.0, abs=0.1)
    # Samme id igjen erstatter raden.
    post(site, {**BASE, "id": "42", "report": "57"})
    with sqlite3.connect(site["db"]) as c:
        rows = c.execute("SELECT rid, report, call_rx, call_tx, r, sig_dbm FROM rqso_reports").fetchall()
    assert rows == [("rq:42", "57", None, None, 5, -85.0)]


def test_batch_and_unheard(site):
    clear(site)
    code, out = post(site, {"reports": [{**BASE, "report": "0"}, {**BASE, "heard": False, "report": ""},
                                        {**BASE, "report": "S9+20", "mhz": "3.7", "band": ""}]})
    assert code == 201 and out["stored"] == 3
    a, b, c = out["reports"]
    assert a["bound"] and not a["heard"] and a["snr_db"] is None
    assert a["snr_ref"] == b["snr_ref"]
    assert c["band"] == "80m" and c["snr_ref"] > a["snr_ref"] + 30


def test_parse_s():
    out = php('echo json_encode(array_map(fn($x) => M\\rqso_parse_s($x), ["S9+20", "59+20", "5/9", "579", "S7", "7", "9+10", "0", "uleselig", "31", "S9+70"]));')
    dbm = [o and o["dbm"] for o in out]
    assert dbm[:7] == [-53, -53, -73, -85, -85, -85, -63]
    assert out[7]["dbm"] is None and out[8]["r"] == 0
    assert out[9]["r"] == 3 and out[9]["dbm"] == -121
    assert out[10] is None


def test_reference_snr_formula():
    # Uten støygulv, 100 W og 2 dBi i begge ender: snr_ref = signal + 174 − Fa(boligstrøk).
    out = php('$t = 1765310400; [$r, $e] = M\\rqso_derive(["loc" => "JO59jw", "to_loc" => "JP31ab", "band" => "40m", "report" => "S9", "time" => $t], $t + 60);'
              ' echo json_encode([$r, M\\noise_fa(null, $r["lat"], $r["lon"], (float)$t, 7.1)]);')
    r, fa = out
    assert r["snr_ref"] == pytest.approx(-73 + 174 - fa, abs=0.1)
    # 1 kW og 7 dBi hos motstasjonen er 15 dB sterkere enn standarden, så standardstasjonen hadde vært 15 dB svakere.
    out2 = php('$t = 1765310400; [$r, $e] = M\\rqso_derive(["loc" => "JO59jw", "to_loc" => "JP31ab", "band" => "40m", "report" => "S9",'
               ' "time" => $t, "to_power" => 1000, "to_antenna" => "yagi3"], $t + 60); echo json_encode($r);')
    assert out2["snr_ref"] == pytest.approx(r["snr_ref"] - 15, abs=0.1)


def _nvis80(site, q=""):
    fc = get(site, "forecast.php?lat=59.91&lon=10.75&steps=6&step=30" + q)
    return fc, [h["paths"]["nvis"]["bands"]["80m"] for h in fc["hours"]]


def test_forecast_unheard_lowers_now_only_briefly(site):
    clear(site)
    _, before = _nvis80(site, "&mode=ssb")
    assert "reports" in get(site, "forecast.php?lat=59.91&lon=10.75&steps=1") and \
        get(site, "forecast.php?lat=59.91&lon=10.75&steps=1")["reports"] is None
    now = datetime.now(timezone.utc)
    for loc in ("JO59ix", "JO59kv"):
        assert post(site, {**BASE, "loc": loc, "report": "0", "noise": "S3", "time": _iso(now)})[0] == 201
    fc, after = _nvis80(site, "&mode=ssb")
    o = fc["reports"]["obs"]["nvis"]["80m"]
    assert o["bound"] and o["n"] == 2
    assert before[0]["rating"] > o["obs"] == 0
    assert after[0]["rating"] == 0 and after[0]["rqso"] < 0
    # Lenger fram (over en time) er prognosen urørt.
    assert after[3:] == before[3:]


def test_forecast_good_report_raises_only_current_step(site):
    clear(site)
    _, before = _nvis80(site, "&mode=ssb&power=5&antenna=indoor")
    now = datetime.now(timezone.utc)
    post(site, {**BASE, "report": "59+40", "noise": "S1", "time": _iso(now)})
    fc, after = _nvis80(site, "&mode=ssb&power=5&antenna=indoor")
    assert fc["reports"]["obs"]["nvis"]["80m"]["obs"] == 3
    assert before[0]["rating"] < 3
    assert after[0]["rating"] == 3 and after[0]["rqso"] == 3 - before[0]["rating"]
    for b, a in zip(before[1:], after[1:]):
        assert a["rating"] <= b["rating"] and "rqso" not in a


def test_old_reports_are_ignored(site):
    clear(site)
    _, before = _nvis80(site)
    old = datetime.now(timezone.utc) - timedelta(minutes=40)
    post(site, {**BASE, "report": "0", "time": _iso(old)})
    fc, after = _nvis80(site)
    assert fc["reports"] is None and after == before


def test_apply_rqso_decay():
    # Rapport som er 10 min gammel og ett trinn unna: vekt e^−1 ≈ 0,37 flytter ingenting; ny flytter ett trinn.
    code = ('$h = []; for ($i = 0; $i < 3; $i++) $h[] = ["time" => M\\iso(1765310400 + 1800 * $i), "paths" => ["nvis" => ["bands" => ["40m" => ["rating" => 2, "es" => false]]]]];'
            ' $o = fn($w, $obs, $b) => ["nvis" => ["40m" => ["w" => $w, "obs" => $obs, "bound" => $b]]];'
            ' $r = fn($x) => array_map(fn($s) => $s["paths"]["nvis"]["bands"]["40m"]["rating"], $x);'
            ' echo json_encode([$r(M\\apply_rqso($h, $o(0.37, 3, false), 1765310400 + 60)), $r(M\\apply_rqso($h, $o(1.0, 3, false), 1765310400 + 60)),'
            ' $r(M\\apply_rqso($h, $o(1.0, 0, true), 1765310400 + 1790)), $r(M\\apply_rqso($h, $o(1.0, 3, true), 1765310400 + 60))]);')
    keep, up, down, bound_up = php(code)
    assert keep == [2, 2, 2]
    assert up == [3, 2, 2]            # heve bare nå
    assert down == [0, 0, 2]          # senke også neste steg når det starter straks
    assert bound_up == [2, 2, 2]      # en øvre grense kan ikke heve


def test_status_shows_attempts_and_reports(site):
    clear(site)
    post(site, BASE, token=None)
    post(site, {**BASE, "band": "11m"})
    post(site, {**BASE, "token": TOKEN, "mode": "LSB", "band": "80 m"}, token=None)
    st = get(site, "report.php?status=1")
    assert st["token_configured"] and st["db_ok"]
    codes = [a["code"] for a in st["last_attempts"][:3]]
    assert codes == [201, 400, 401]
    assert st["last_attempts"][0]["key_from"] == "body" and st["last_attempts"][2]["key_from"] == "none"
    assert st["last_reports"][0]["mode"] == "ssb" and st["last_reports"][0]["used_now"]
    assert "loc" not in json.dumps(st["last_reports"]) and TOKEN not in json.dumps(st)


def test_local_time_without_zone():
    out = php('$t = 1796919900; [$a] = M\\rqso_derive(["loc" => "JO59jw", "to_loc" => "JP31ab", "band" => "80m", "report" => "57", "time" => "2026-12-10 17:25:00"], $t);'
              ' [$b] = M\\rqso_derive(["loc" => "JO59jw", "to_loc" => "JP31ab", "band" => "80m", "report" => "57", "time" => "2026-12-10T16:25:00Z"], $t);'
              ' [$c] = M\\rqso_derive(["loc" => "JO59jw", "to_loc" => "JP31ab", "mhz" => "3705", "report" => "57", "time" => $t * 1000], $t);'
              ' echo json_encode([$a["ts"], $b["ts"], $c["ts"], $c["band"]]);')
    assert out == [1796919900, 1796919900, 1796919900, "80m"]


def test_noise_floor_below_natural_is_clamped():
    # 57 med støygulv S4 på 80 m om kvelden: S4 er under den naturlige støyen, så S-meteret viser lavt.
    # Målt SNR (18 dB) skal da flyttes fra naturlig støy, ikke fra S4, og rapporten gir minst «godt».
    out = php('$t = 1796926050; [$r] = M\\rqso_derive(["loc" => "JO59jw", "to_loc" => "JP31ab", "noise" => "S4", "report" => "57", "band" => "80m", "time" => $t], $t + 10);'
              ' echo json_encode([$r, M\\snr_rate($r["snr_ref"])]);')
    r, rating = out
    assert r["fa_eff"] == r["fa_nat"] and r["snr_db"] == pytest.approx(17.9, abs=0.1)
    assert r["snr_ref"] == pytest.approx(17.9 + 33.8 + r["fa_nat"] - r["fa_ref"], abs=0.2)
    assert rating == 2


def test_rejected_payload_is_shown_masked(site):
    clear(site)
    code, _ = post(site, {**BASE, "call": "LA1ABC", "report": "kanskje", "token": "ikke-denne"}, token=TOKEN)
    assert code == 400
    st = get(site, "report.php?status=1")
    rej = st["rejected"][0]
    assert "report" in rej["error"]
    sent = rej["sent"]
    assert sent["report"] == "kanskje" and sent["band"] == "80m" and sent["noise"] == "S5"
    assert sent["loc"] == "AA99aa" and sent["to_loc"] == "AA99aa" and sent["call"] == "AA9AAA"
    assert TOKEN not in json.dumps(st) and "ikke-denne" not in json.dumps(st)
    # Godkjente kall lagrer ikke innholdet.
    post(site, BASE)
    with sqlite3.connect(site["db"]) as c:
        assert {r[0] for r in c.execute("SELECT body FROM rqso_attempts WHERE code = 201")} == {None}


def test_several_readings_of_one_qso_count_once():
    # ringqso kan sende flere avlesninger av samme QSO (pil opp/ned). I øyeblikket gjelder den nyeste,
    # og i timesgruppene til kalibreringen blir de én forbindelse (median av de hørte).
    rows = [
        {"ts": 100, "band": "80m", "loc": "JO59JW", "to_loc": "JP31AB", "call_rx": "LA1AA", "call_tx": "LA2BB", "mode": "ssb",
         "lat": 59.9, "lon": 10.8, "to_lat": 61.0, "to_lon": 6.0, "km": 290.0, "path": "nvis", "snr_ref": s, "bound": b}
        for s, b in [(40.0, 0), (50.0, 0), (60.0, 0), (20.0, 1)]
    ] + [
        {"ts": 90, "band": "80m", "loc": "JO59JW", "to_loc": "JO49AA", "call_rx": "LA1AA", "call_tx": "LA3CC", "mode": "ssb",
         "lat": 59.9, "lon": 10.8, "to_lat": 59.5, "to_lon": 8.0, "km": 160.0, "path": "nvis", "snr_ref": 30.0, "bound": 0},
    ]
    rows[1]["ts"] = 130  # den nyeste avlesningen av LA2BB
    newest, groups = php(f"$rows = json_decode('{json.dumps(rows)}', true);"
                         " echo json_encode([M\\rqso_newest_per_link($rows), M\\rqso_hour_groups($rows)], JSON_PRESERVE_ZERO_FRACTION);")
    assert len(newest) == 2
    assert {r["call_tx"]: r["snr_ref"] for r in newest} == {"LA2BB": 50.0, "LA3CC": 30.0}
    assert sum(g["n"] for g in groups) == 2 and sum(g["h"] for g in groups) == 2


def test_missing_noise_is_assumed_s4():
    # 59 på 160 m om kvelden uten støygulv ble «stengt» (signalet målt mot hele støyen i boligstrøk).
    # Nå regnes det som om støygulvet var S4, og rapporten blir minst «svakt».
    t = 1798311600   # 2026-12-26 19:00 UTC
    out = php(f'$t = {t}; $q = ["loc" => "JO59jw", "to_loc" => "JP53ec", "report" => "59", "band" => "160m", "time" => $t];'
              ' [$a] = M\\rqso_derive($q, $t); [$b] = M\\rqso_derive($q + ["noise" => "S4"], $t);'
              ' [$u] = M\\rqso_derive(["report" => "0"] + $q, $t);'
              ' echo json_encode([$a, $b, M\\snr_rate($a["snr_ref"]), $u]);')
    a, b, rating, u = out
    assert a["noise_assumed"] == 1 and a["noise"] is None and b["noise_assumed"] == 0 and b["noise"] == "S4"
    assert a["snr_ref"] == b["snr_ref"] and a["noise_dbm"] == -103.0
    assert rating >= 1
    # Uhørt uten støygulv: øvre grense mot støyen i boligstrøk som før, ingen antatt støy.
    assert u["bound"] == 1 and u["noise_assumed"] == 0 and u["noise_dbm"] is None


def test_old_reports_without_noise_are_rederived(tmp_path):
    db = tmp_path / "old.sqlite"
    t = 1798311600
    out = subprocess.run(["php", "-r", f'require "{ROOT}/frontend/api/v1/lib/forecast_run.php"; require_once "{ROOT}/frontend/api/v1/lib/ringqso.php"; use Radiovaer as M;'
        f' $db = new PDO("sqlite:{db}", null, null, [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]); $t = {t};'
        ' $q = ["loc" => "JO59jw", "to_loc" => "JP53ec", "report" => "59", "band" => "160m", "time" => $t];'
        ' [$new] = M\\rqso_derive($q, $t);'
        # Gammel rad slik den ble lagret før: uten støygulv og uten kolonnen noise_assumed.
        ' $old = $new; $old["noise_dbm"] = null; $old["snr_db"] = null; $old["snr_ref"] = 35.8; $old["rid"] = "rq:1"; unset($old["noise_assumed"]);'
        ' $cols = array_values(array_diff(M\\RQSO_COLS, ["noise_assumed"]));'
        ' M\\rqso_schema($db); $db->exec("ALTER TABLE rqso_reports DROP COLUMN noise_assumed");'
        ' $db->prepare("INSERT INTO rqso_reports (" . implode(",", $cols) . ") VALUES (" . implode(",", array_fill(0, count($cols), "?")) . ")")'
        '   ->execute(array_map(fn($c) => $old[$c] ?? null, $cols));'
        ' M\\rqso_schema($db); $first = $db->query("SELECT * FROM rqso_reports")->fetch(PDO::FETCH_ASSOC);'
        # Kolonnen finnes, men omregningen stoppet: neste kall gjør den ferdig.
        ' $db->exec("UPDATE rqso_reports SET noise_assumed = NULL, noise_dbm = NULL, snr_ref = 35.8");'
        ' M\\rqso_schema($db);'
        ' echo json_encode([$new, $first, $db->query("SELECT * FROM rqso_reports")->fetch(PDO::FETCH_ASSOC), M\\rqso_status($db, $t)["noise_s4"]]);'],
        capture_output=True, text=True, check=True)
    new, first, row, ns = json.loads(out.stdout)
    for r in (first, row):
        assert int(r["noise_assumed"]) == 1
        assert float(r["snr_ref"]) == pytest.approx(new["snr_ref"]) and float(r["noise_dbm"]) == -103.0
    assert ns == {"assumed": 1, "failed": 0, "pending": 0}
