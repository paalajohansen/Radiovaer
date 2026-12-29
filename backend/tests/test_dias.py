"""Ionosonder fra DIAS (dias.py): rensing, fletting med KC2G og historikk."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from radiovaer import dias
from radiovaer.ionosondes import parse_stations, update_history

NOW = datetime(2026, 12, 29, 7, 40, tzinfo=timezone.utc)


def sao(code: str, t: datetime, fof2, mufd=None, foes=9999.0) -> dict:
    return {"dataset": {"ursi_code": code, "timestamp": t.strftime("%Y-%m-%dT%H:%M:%S")},
            "scaled": {"foF2": fof2, "mufD": mufd if mufd is not None else 9999.0, "hF2": 250.0, "foEs": foes}}


def chilton() -> list:
    """Som Chilton morgenen 2026-12-29: 9 MHz mellom målinger på 2–3 MHz."""
    vals = [2.4, 9.15, 9999, 9999, 9.0, 3.15, 2.5, 2.05]
    t0 = NOW - timedelta(minutes=80)
    return [sao("RL052", t0 + timedelta(minutes=10 * i), v, v * 3 if v < 9990 else 9999) for i, v in enumerate(vals)]


def test_despike_drops_autoscaling_errors():
    rows = dias.clean_rows(chilton())["RL052"]
    vals = [r["fof2"] for r in rows]
    assert 9.15 not in vals and 9.0 not in vals and 9999 not in vals
    assert vals[-3:] == [3.15, 2.5, 2.05]
    assert rows[-1]["source"] == "dias" and rows[-1]["cs"] == dias.CS_CHECKED
    assert rows[-1]["station"]["latitude"] == 51.5


def test_despike_keeps_a_steady_sunrise():
    t0 = NOW - timedelta(minutes=60)
    ms = [sao("JR055", t0 + timedelta(minutes=5 * i), 1.85 * 1.04 ** i) for i in range(13)]
    assert len(dias.clean_rows(ms)["JR055"]) == 13


def test_merge_fills_only_missing_or_stale_kc2g_stations():
    kc = [{"station": {"code": "JR055", "name": "Juliusruh", "latitude": 54.6, "longitude": 13.4, "id": 7},
           "time": (NOW - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S"), "fof2": 4.5, "cs": 70},
          {"station": {"code": "DB049", "name": "Dourbes", "latitude": 50.1, "longitude": 4.6, "id": 8},
           "time": (NOW - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S"), "fof2": 3.0, "cs": 90}]
    d = dias.clean_rows(chilton() + [sao("JR055", NOW - timedelta(minutes=m), 9.0) for m in (2, 7, 12)]
                        + [sao("DB049", NOW - timedelta(minutes=m), 4.5) for m in (5, 10, 15)])
    merged = dias.merge(kc, d, NOW)
    st = {s["code"]: s for s in parse_stations(merged, NOW)}
    assert st["JR055"]["fof2"] == 4.5 and st["JR055"]["src"] == "kc2g"  # KC2G er fersk
    assert st["DB049"]["fof2"] == 4.5 and st["DB049"]["src"] == "dias"  # KC2G var 3 timer gammel
    assert st["RL052"]["fof2"] == 2.05 and st["RL052"]["src"] == "dias"  # bare hos DIAS


def test_fill_history_backfills_and_keeps_dias_only_stations():
    recent = dias.clean_rows(chilton())
    asked = []

    def fetch(code, start, end):
        asked.append((code, start, end))
        n = int((end - start) / timedelta(minutes=10))
        return [sao(code, start + timedelta(minutes=10 * i), 3.0) for i in range(n)]

    hist = update_history(None, [], NOW, None)
    h = dias.fill_history(hist, None, recent, [], NOW, fetch, 6)
    assert "RL052" in h["stations"] and len(h["stations"]["RL052"]["rows"]) > 100
    assert len(asked) == dias.HIST_MAX_FETCH and all(c in dias.STATIONS for c, _s, _e in asked)
    # Neste time: KC2G har ikke Chilton, men historikken føres videre.
    later = NOW + timedelta(hours=1)
    h2 = dias.fill_history(update_history(h, [], later, None), h, {}, [], later, None, 6)
    r1, r2 = h["stations"]["RL052"]["rows"], h2["stations"]["RL052"]["rows"]
    assert r2 == {k: v for k, v in r1.items() if k >= min(r2)} and len(r2) >= len(r1) - 3


def _php(script: str, tmp=None) -> str:
    import os
    import subprocess
    from pathlib import Path

    lib = Path(__file__).resolve().parents[2] / "frontend" / "api" / "v1" / "lib"
    head = f"require {json.dumps(str(lib / 'model.php'))}; require {json.dumps(str(lib / 'ionosonde.php'))};\n"
    env = {**os.environ, **({"TMPDIR": str(tmp)} if tmp else {})}
    env.pop("RADIOVAER_NO_LIVE_WSPR", None)
    return subprocess.run(["php", "-r", head + script.replace("@LIB@", json.dumps(str(lib)))],
                          capture_output=True, text=True, check=True, env=env).stdout


def test_php_dias_parse_matches_python():
    t0 = NOW - timedelta(minutes=90)
    entries = chilton() + [sao("JR055", t0 + timedelta(minutes=5 * i), 2.0 + 0.1 * i, 7.0 + 0.3 * i, 2.5)
                           for i in range(18)] + [sao("SO148", NOW, 5.0, 18.0)]
    php = json.loads(_php(f"echo json_encode(Radiovaer\\dias_parse(json_decode({json.dumps(json.dumps(entries))}, true)));"))
    py = {s["code"]: s for s in parse_stations(
        [rows[-1] for rows in dias.clean_rows(entries).values()], NOW + timedelta(minutes=1))}
    assert set(php) == set(py) == {"RL052", "JR055", "SO148"}
    for code, p in php.items():
        for k in ("time", "fof2", "mufd", "hf2", "cs", "src", "lat", "lon"):
            assert p[k] == py[code][k], (code, k)
    assert php["RL052"]["fof2"] == 2.05 and php["JR055"]["foes"] == 2.5 and php["SO148"]["cs"] == dias.CS_LONE


def test_php_ionosonde_stations_fills_from_dias(tmp_path):
    """KC2G (i cachen) har fersk Juliusruh og gammel Dourbes; DIAS fyller Dourbes og Chilton."""
    import time

    data = tmp_path / "data"
    data.mkdir()
    prof = {"f": [0.1] * 48, "u": None}
    now = int(time.time())
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))  # noqa: E731
    (data / "ionosondes.json").write_text(json.dumps({"fetched_at": "x", "stations": [
        {"code": "DB049", "name": "Dourbes", "lat": 50.1, "lon": 4.6, "cs": 90, "src": "kc2g",
         "time": iso(now - 4 * 3600), "fof2": 3.0, "profile": prof}]}))
    kc = {"JR055": {"code": "JR055", "name": "Juliusruh", "lat": 54.6, "lon": 13.4, "cs": 70, "src": "kc2g",
                    "time": iso(now - 600), "fof2": 4.5, "mufd": 15.0}}
    dd = {c: {"code": c, "name": c, "lat": 1.0, "lon": 2.0, "cs": 75, "src": "dias", "time": iso(now - 120),
              "fof2": 9.0, "mufd": None} for c in ("JR055", "DB049", "RL052")}
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    out = _php(f"""
$d = sys_get_temp_dir();
file_put_contents($d . '/radiovaer-iono-' . md5(@LIB@) . '.json', json_encode(['fetched' => time(), 'stations' => json_decode({json.dumps(json.dumps(kc))}, true)]));
file_put_contents($d . '/radiovaer-dias-' . md5(@LIB@) . '.json', json_encode(['fetched' => time(), 'stations' => json_decode({json.dumps(json.dumps(dd))}, true)]));
echo json_encode(Radiovaer\\ionosonde_stations({json.dumps(str(data))}));
""", tmp)
    stations, src, _t = json.loads(out)
    by = {s["code"]: s for s in stations}
    assert src == "cache"
    assert by["JR055"]["src"] == "kc2g" and by["JR055"]["fof2"] == 4.5
    assert by["DB049"]["src"] == "dias" and by["DB049"]["profile"] == prof
    assert by["RL052"]["src"] == "dias"


def test_real_chilton_night_is_cleaned_in_python_and_php():
    """Chilton 28.–29. desember 2026 fra DIAS: rundt hver tredje nattmåling er 9–15 MHz."""
    from pathlib import Path

    from radiovaer import model

    fx = Path(__file__).parent / "fixtures" / "dias_rl052.json"
    entries = json.loads(fx.read_text())
    plaus = lambda la, lo, t: model.iono(la, lo, t, 135.0, 2.0).fof2  # noqa: E731
    rows = dias.clean_rows(entries, plaus)["RL052"]
    raw = [e["scaled"]["foF2"] for e in entries if e["scaled"]["foF2"] < 9990]
    assert sum(v > 7 for v in raw) >= 20
    night = [r["fof2"] for r in rows if r["time"] >= "2026-12-28T18:00"]
    assert night and max(night) < 4.1
    assert len(rows) >= 70  # de gode målingene beholdes
    for cut in (30, 60, 119):  # siste gode måling, også når siste rå måling er en feiltolking
        py = dias.clean_rows(entries[:cut], plaus)["RL052"][-1]
        php = json.loads(_php(
            f"$e = json_decode(file_get_contents({json.dumps(str(fx))}), true); $e = array_slice($e, 0, {cut});"
            "echo json_encode(Radiovaer\\dias_parse($e, fn($la, $lo, $t) => Radiovaer\\iono($la, $lo, $t, 135.0, 2.0)['fof2']));"))
        assert php["RL052"]["time"] == py["time"] + "Z" and php["RL052"]["fof2"] == py["fof2"], cut
