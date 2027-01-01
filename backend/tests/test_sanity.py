"""Rimelighetssjekken (api/v1/lib/sanity.php): tall i prognosen som ikke henger sammen."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from radiovaer import serverjobb

from .test_health import health, make_site

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "frontend" / "api" / "v1" / "lib" / "sanity.php"
FX = Path(__file__).parent / "fixtures"
pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="trenger php")

BANDS = ["6m", "10m", "12m", "15m", "17m", "20m", "30m", "40m", "60m", "80m", "160m"]

# En falsk prognose: $spec(lat, lon, km, mode, i) gir båndene som avviker fra «stengt, 1 %».
RUNNER = r"""
require "%(lib)s";
use Radiovaer as M;
$spec = function (float $lat, float $km, string $mode, int $i): array { %(spec)s };
$run = function (float $lat, float $lon, array $to, string $mode) use ($spec) {
    $km = round(M\distance_km($lat, $lon, $to[0], $to[1]));
    $hours = [];
    for ($i = 0; $i < 4; $i++) {
        $bands = [];
        foreach (M\BANDS as $b) $bands[$b['name']] = ['rating' => 0, 'es' => false, 'p' => 70, 'p_open' => 10, 'rel' => 1];
        foreach ($spec($lat, $km, $mode, $i) as $name => $c) $bands[$name] = $c + $bands[$name];
        $hours[] = ['time' => M\iso(1766700000 + 1800 * $i), 'paths' => ['target' => ['muf' => %(muf)s, 'bands' => $bands]]];
    }
    return ['target' => ['class' => $km <= 400 ? 'nvis' : ($km <= 2500 ? 'eu' : 'dx')], 'hours' => $hours];
};
echo json_encode(M\sanity_check($run, 1766700000, %(homes)s, %(kms)s, [0, 90], null), JSON_UNESCAPED_UNICODE);
"""


def check(spec: str, muf: float = 30.0, kms=(300, 380, 400, 420, 1000), homes=None) -> dict:
    homes = homes or [["A", 63.4, 10.4], ["B", 59.9, 10.75]]
    code = RUNNER % {"lib": LIB, "spec": spec, "muf": muf, "homes": json.dumps(homes).replace('"', "'"),
                     "kms": json.dumps(list(kms))}
    out = subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_clean_forecast_has_no_findings():
    d = check("return ['20m' => ['rating' => 2, 'p' => 60, 'p_open' => 90, 'rel' => 80]];")
    assert d["total"] == 0 and d["errors"] == 0 and d["findings"] == []
    assert d["checked"]["forecasts"] == 2 * 2 * 5 * 3 and d["complete"] is True


def test_high_chance_far_above_muf_from_spots():
    # Kveldens tilfelle: 6 m SSB med MUF 2,5 MHz, hevet av spotter til 81 %.
    d = check("return $mode === 'ssb' && $km === 420.0 && $i === 0 ? ['6m' => ['rating' => 1, 'wspr' => 1, 'p_open' => 80, 'p' => 50, 'rel' => 81]] : [];",
              muf=2.5)
    f = [x for x in d["findings"] if x["rule"] == "over_muf"]
    assert len(f) == 1
    f = f[0]
    assert f["severity"] == "error" and f["band"] == "6m" and f["basis"] == ["spotter"]
    assert f["cases"] == 4 and f["modes"] == ["ssb"] and set(f["places"]) == {"A", "B"}
    assert "MUF 2,5 MHz gir 81 %" in f["text"]
    q = f["example"]["query"]
    assert q.startswith("forecast.php?lat=") and "mode=ssb" in q and "&to=" in q


def test_jump_between_neighbour_targets_is_one_finding():
    d = check("return $km <= 400 ? ['60m' => ['rating' => 3, 'p' => 60, 'p_open' => 98, 'rel' => 98]] : [];")
    f = [x for x in d["findings"] if x["rule"] == "jump_km"]
    assert len(f) == 1  # 400 → 420 km, fra begge stedene, begge retningene og alle modusene
    f = f[0]
    assert f["km"] == 420 and f["band"] == "60m" and f["cases"] == 2 * 2 * 3 and f["severity"] == "error"
    assert "400 km gir 98 %, 420 km gir 1 %" in f["text"] and "fra nvis til eu" in f["text"]
    # 420 → 1000 km er ikke nabomål.
    assert all(x["km"] != 1000 for x in d["findings"])


def test_ft8_below_ssb_and_bad_percentages():
    d = check("return ['20m' => ['rating' => 2, 'p' => 95, 'p_open' => 80, 'rel' => $mode === 'ft8' ? 40 : 70]];")
    rules = {x["rule"]: x for x in d["findings"]}
    assert rules["mode"]["text"].startswith("FT8 får 40 %")
    assert rules["range"]["band"] == "20m"  # p 95 > p_open 80 for et åpent bånd
    # Ett funn per avstandsklasse (nær og Europa).
    assert d["by_rule"]["mode"] == 2 and d["by_rule"]["range"] == 2


def test_jump_in_time_and_rating_mismatch_are_warnings():
    d = check("return ['40m' => $i < 2 ? ['rating' => 2, 'p' => 60, 'p_open' => 95, 'rel' => 95] : ['rating' => 2, 'p' => 60, 'p_open' => 95, 'rel' => 5]];")
    rules = {x["rule"]: x for x in d["findings"]}
    assert rules["jump_time"]["severity"] == "warning" and rules["rating"]["severity"] == "warning"
    # Rapporter fra ringqso løfter bare halvtimen nå: det springet er med vilje.
    d = check("return ['40m' => $i === 0 ? ['rating' => 3, 'rqso' => 2, 'p' => 60, 'p_open' => 95, 'rel' => 95] : []];")
    assert d["by_rule"]["jump_time"] == 0


def test_real_forecast_runs_and_writes_history(tmp_path):
    """Hele kjeden med forecast_run på testdataene, med et lite rutenett."""
    data = tmp_path / "data"
    (data / "voacap").mkdir(parents=True)
    for lat in (55, 60):
        shutil.copy(FX / f"voacap_lat{lat}.json", data / "voacap" / f"lat{lat}.json")
    shutil.copytree(FX / "voacap_dir", data / "voacap" / "dir")
    (data / "voacap" / "meta.json").write_text(json.dumps({
        "lats": [55, 60], "lons": list(range(-180, 180, 10)), "ssn": 90, "generated_at": "2026-12-01T00:00:00Z",
        "targets": {"file": "dir/{lat}_{lon}.json"}}))
    (data / "indices.json").write_text(json.dumps({"sfi": 150.0, "kp_now": 2.33, "ssn": 120, "kp_series": [],
                                                   "xray": {"flux": 2e-6}, "protons": {"flux": 0.5}, "es": None}))
    (data / "ionosondes.json").write_text(json.dumps({"stations": []}))
    code = (f'require "{LIB}"; use Radiovaer as M; $now = time();'
            f'for ($k = 0; $k < 2; $k++) M\\sanity_write("{data}", M\\sanity_check(M\\sanity_forecast_runner("{data}", $now), $now,'
            f' [["Oslo", 59.91, 10.75]], [380, 400, 420], [0]));')
    env = {**os.environ, "RADIOVAER_NO_LIVE_WSPR": "1", "RADIOVAER_NO_RQSO": "1"}
    subprocess.run(["php", "-r", code], check=True, env=env)
    d = json.loads((data / "sanity.json").read_text())
    assert d["checked"]["forecasts"] == 9 and len(d["history"]) == 2
    assert set(d["by_rule"]) == {"over_muf", "jump_km", "mode", "jump_time", "rating", "range", "muf_split", "muf_low"}


def test_health_shows_findings_but_status_ignores_them(tmp_path):
    now = int(time.time())
    site = make_site(tmp_path, now)
    st = json.loads((site / "data" / "status.json").read_text())
    st["sources"]["spots"] = {"ok": True, "message": None}
    (site / "data" / "status.json").write_text(json.dumps(st))
    (site / "data" / "sanity.json").write_text(json.dumps({
        "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 300)), "seconds": 20.0, "complete": True,
        "checked": {"forecasts": 1776}, "total": 3, "errors": 1, "cases": 40, "by_rule": {"jump_km": 3},
        "findings": [{"rule": "jump_km"}], "history": []}))
    h = health(site, now)
    c = {x["id"]: x for x in h["checks"]}
    assert c["sanity"]["status"] == "error" and "3 avvik, 1 av dem klare feil" in c["sanity"]["message"]
    assert h["status"] == "ok" and h["sanity"]["total"] == 3


def test_serverjobb_runs_sanity_with_php(tmp_path, monkeypatch):
    site = tmp_path / "site"
    assert serverjobb.run_sanity(site) == (None, "fant ikke api/v1/lib/sanity.php")
    lib = site / "api" / "v1" / "lib"
    lib.mkdir(parents=True)
    (lib / "sanity.php").write_text("<?php echo \"Rimelighetssjekk: 3 prognoser\\n\";")
    assert serverjobb.run_sanity(site) == (True, "Rimelighetssjekk: 3 prognoser")
    monkeypatch.setenv("RADIOVAER_PHP", str(tmp_path / "finnes-ikke"))
    ok, msg = serverjobb.run_sanity(site)
    assert ok is None and "RADIOVAER_PHP" in msg


def test_jump_explained_by_ionosphere_is_not_a_finding():
    # Samme klasse og hopp, men LUF dobles mellom 400 og 420 km (grålinja): ikke et funn.
    code = RUNNER.replace("'muf' => %(muf)s,", "'muf' => %(muf)s, 'luf' => $km > 410 ? 4.0 : 2.0,")
    homes = [["A", 63.4, 10.4]]
    spec = "return $km <= 400 ? ['160m' => ['rating' => 3, 'p' => 60, 'p_open' => 98, 'rel' => 98]] : [];"
    script = code % {"lib": LIB, "spec": spec, "muf": 30.0, "homes": json.dumps(homes).replace('"', "'"),
                     "kms": json.dumps([600, 650])}
    # Begge målene i Europa-klassen uten blanding, så bare LUF forklarer spranget.
    script = script.replace("$km <= 400 ? ['160m'", "$km <= 600 ? ['160m'")
    out = json.loads(subprocess.run(["php", "-r", script.replace("$km > 410", "$km > 610")],
                                    capture_output=True, text=True, check=True).stdout)
    assert out["by_rule"]["jump_km"] == 0
    # Uten endring i LUF er det samme spranget et funn.
    out = json.loads(subprocess.run(["php", "-r", script.replace("$km > 410 ? 4.0 : 2.0", "2.0")],
                                    capture_output=True, text=True, check=True).stdout)
    assert out["by_rule"]["jump_km"] == 1


def test_classes_disagreeing_on_muf_in_blend_zone():
    code = f"""
require "{LIB}";
use Radiovaer as M;
$bands = [];
foreach (M\\BANDS as $b) $bands[$b['name']] = ['rating' => 0, 'es' => false, 'p' => 70, 'p_open' => 30, 'rel' => 1];
$bands['40m'] = ['rating' => 2, 'es' => false, 'p' => 55, 'p_open' => 87, 'rel' => 39];
$h = [['time' => '2026-12-26T19:30:00Z', 'paths' => ['target' => ['muf' => 5.76, 'muf_variants' => [7.7, 3.8], 'bands' => $bands]]]];
echo json_encode(M\\sanity_single($h, 'nvis', [['class' => 'nvis', 'w' => 0.5], ['class' => 'eu', 'w' => 0.5]]), JSON_UNESCAPED_UNICODE);
"""
    f = json.loads(subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True).stdout)
    rules = [x["rule"] for x in f]
    # 40 m med 39 % er rimelig når kort hold har MUF 7,7 MHz; at klassene er uenige, er funnet.
    assert rules == ["muf_split"]
    assert "Kort hold gir MUF 7,7 MHz, Europa-avstanden 3,8 MHz" in f[0]["text"]


def test_spots_on_the_same_path_make_it_a_low_muf_warning():
    # 2026-12-29: 40 m på 1000 km med MUF 2,9 MHz og 99 %, fordi spotter mellom stedene viste at båndet
    # gikk. Da er det MUF i modellen som er for lav, ikke sjansen: en advarsel, ikke en feil.
    spec = ("return $km === 1000.0 ? ['40m' => ['rating' => 1, 'wspr' => 1, 'p_open' => 98, 'p' => 50, 'rel' => 99, "
            "'rel_basis' => ['spot_q' => %s]]] : [];")
    d = check(spec % "0.95", muf=2.9)
    f = [x for x in d["findings"] if x["band"] == "40m"]
    assert [x["rule"] for x in f] == ["muf_low"] and f[0]["severity"] == "warning"
    assert "MUF i modellen er trolig for lav" in f[0]["text"] and d["errors"] == 0
    weak = check(spec % "0.3", muf=2.9)
    assert [x["rule"] for x in weak["findings"] if x["band"] == "40m"] == ["over_muf"] and weak["errors"] == 1
    # 2027-01-01: 60 m på 650 km med 78 % og spot_q 0,78 var en feil, 80 % med 0,8 en advarsel. Spottene bærer sjansen.
    mid = check(spec.replace("'rel' => 99", "'rel' => 78") % "0.78", muf=2.9)
    assert [x["rule"] for x in mid["findings"] if x["band"] == "40m"] == ["muf_low"] and mid["errors"] == 0
    # Men ikke når spottene bare er en liten del av en høy sjanse.
    part = check(spec % "0.55", muf=2.9)
    assert [x["rule"] for x in part["findings"] if x["band"] == "40m"] == ["over_muf"]
