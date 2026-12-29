"""Sjansen for QSO mot et mål med spotter (lib/reliability.php): spottene løfter MUF-leddet og SNR
gradvis, så sjansen ikke slår av og på mellom nabomål, fra én halvtime til neste eller mellom moduser.

Eksemplene er fra rimelighetssjekken på serveren 27. des. 2026: 20 m med MUF 5–10 MHz og spotter fra
noen av målene gav 1 % ved 700 km og 96 % ved 800 km, 97 % til 1 % på en halvtime, og FT8 32 % mot
SSB 97 %."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "frontend" / "api" / "v1" / "lib"
FX = Path(__file__).parent / "fixtures"
pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="trenger php")

NOW = 1766887200   # 02 UTC: MUF mot Europa er 4–7 MHz i testdataene, godt under 20 m
KMS = [500, 600, 650, 700, 800, 900, 1000, 1100, 1250, 1400]
MODES = ["ft8", "cw", "ssb"]


@pytest.fixture(scope="module")
def data(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp("rel_spots") / "data"
    (d / "voacap").mkdir(parents=True)
    for lat in (55, 60):
        shutil.copy(FX / f"voacap_lat{lat}.json", d / "voacap" / f"lat{lat}.json")
    shutil.copytree(FX / "voacap_dir", d / "voacap" / "dir")
    (d / "voacap" / "meta.json").write_text(json.dumps({
        "lats": [55, 60], "lons": list(range(-180, 180, 10)), "ssn": 90, "generated_at": "2026-12-01T00:00:00Z",
        "targets": {"file": "dir/{lat}_{lon}.json"}}))
    (d / "indices.json").write_text(json.dumps({"sfi": 150.0, "kp_now": 2.33, "ssn": 120, "kp_series": [],
                                                "xray": {"flux": 2e-6}, "protons": {"flux": 0.5}, "es": None}))
    (d / "ionosondes.json").write_text(json.dumps({"stations": []}))
    return d


RUN = r"""
require "%(lib)s/sanity.php"; use Radiovaer as M;
$now = %(now)d; $lat = 59.91; $lon = 10.75; $d = "%(data)s";
// Tre RBN-par fra Oslo til rundt 800 km østover på 20 m, 30 dB-Hz.
$b = M\destination($lat, $lon, 90.0, 800.0);
$links = [];
foreach ([0, 1, 2] as $k) $links[] = ['a' => [$lat + 0.1 * $k, $lon], 'b' => [$b[0], $b[1] + 0.2 * $k], 'band' => '20m', 'n' => 1, 'snr' => 30.0, 'src' => 'rbn'];
$t = M\iso((float)$now - 600);
file_put_contents("$d/spots.json", json_encode(['time' => $t, 'sources' => ['rbn' => ['time' => $t]], 'cells' => [], 'links' => $links]));
$run = M\sanity_forecast_runner($d, $now);
$out = [];
foreach (%(modes)s as $m) foreach (%(kms)s as $km) {
    $fc = $run($lat, $lon, M\destination($lat, $lon, 90.0, (float)$km), $m);
    $out[$m][$km] = array_map(fn($h) => [$h['paths']['target']['bands']['20m']['rel'], $h['paths']['target']['muf'],
        $h['paths']['target']['bands']['20m']['rel_basis']['spot_q'] ?? 0], $fc['hours']);
}
echo json_encode($out);
"""


@pytest.fixture(scope="module")
def rels(data) -> dict:
    code = RUN % {"lib": LIB, "now": NOW, "data": data, "modes": json.dumps(MODES), "kms": json.dumps(KMS)}
    env = {**os.environ, "RADIOVAER_NO_LIVE_WSPR": "1", "RADIOVAER_NO_RQSO": "1"}
    out = subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True, env=env)
    return {m: {int(k): v for k, v in d.items()} for m, d in json.loads(out.stdout).items()}


def test_spots_lift_far_above_muf_only_near_them(rels):
    ft8 = rels["ft8"]
    assert all(s[1] < 8 for s in ft8[800][:6])      # 20 m er langt over MUF de første timene
    assert ft8[800][0][0] >= 60 and ft8[800][0][2] > 0.5   # men spottene viser at den går nå
    assert ft8[1400][0][0] <= 5                       # langt fra spottene: MUF gjelder


def test_no_jump_between_neighbour_targets(rels):
    for m, by_km in rels.items():
        for a, b in zip(KMS, KMS[1:]):
            for i, (ra, rb) in enumerate(zip(by_km[a], by_km[b])):
                assert abs(ra[0] - rb[0]) < 50, f"{m} {a}→{b} km steg {i}: {ra[0]} → {rb[0]}"


def test_no_jump_from_half_hour_to_next(rels):
    for m, by_km in rels.items():
        for km, steps in by_km.items():
            for i in range(1, len(steps)):
                assert abs(steps[i][0] - steps[i - 1][0]) < 70, f"{m} {km} km steg {i}"
            if steps[0][2] > 0:
                assert steps[3][2] < steps[0][2]   # vekten på spottene avtar med tiden


def test_ft8_never_below_cw_or_ssb(rels):
    for km in KMS:
        for i, (f, c, s) in enumerate(zip(rels["ft8"][km], rels["cw"][km], rels["ssb"][km])):
            assert f[0] + 1 >= c[0] and c[0] + 1 >= s[0], f"{km} km steg {i}: FT8 {f[0]}, CW {c[0]}, SSB {s[0]}"


def php(code: str):
    out = subprocess.run(["php", "-r", f'require "{LIB}/reliability.php"; use Radiovaer as M; echo json_encode({code});'],
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_history_counts_for_the_mode():
    # «Stengt» på 40 m SSB med 99 % fra historikken: historikken er hvor ofte båndet gikk for WSPR,
    # så med SNR 25 dB-Hz (godt over kravet uten modus, langt under SSB) skal den telle lite for SSB.
    c = "['rating' => 0, 'es' => false, 'p_open' => 99]"
    ssb = php(f"M\\rel_parts({c}, 25.0, 0, 1.0, M\\MODE_LEVELS['ssb'])")
    ref = php(f"M\\rel_parts({c}, 25.0, 0, 1.0, M\\SNR_LEVELS)")
    assert ref[0] == pytest.approx(0.99, abs=1e-6) and ssb[0] < 0.15


def test_history_by_rating_has_no_step():
    # Historikken for ratingene rundt grensen veies etter SNR: 1 dB over og under grensen gir nesten det samme.
    c = "['rating' => %d, 'es' => false, 'p_open' => %d, 'p_open_r' => [32, 60, 95, 97]]"
    below = php(f"M\\rel_parts({c % (1, 60)}, 44.0, 1, 1.0, M\\SNR_LEVELS)")[0]
    above = php(f"M\\rel_parts({c % (2, 95)}, 46.0, 2, 1.0, M\\SNR_LEVELS)")[0]
    assert abs(above - below) < 0.05
    # Høyere rating gir aldri lavere historikk, selv om tabellen har et hakk.
    dip = php("M\\rel_parts(['rating' => 2, 'es' => false, 'p_open' => 50, 'p_open_r' => [90, 60, 50, 95]], 40.0, 2, 1.0, M\\SNR_LEVELS)")[0]
    assert dip >= 0.9 - 1e-6


def test_stored_full_recal_does_not_lift_over_muf(data, tmp_path):
    # Driftssiden 28. des. kl. 08: selvjusteringen hadde valgt "full", og etterjusteringen (lært av om båndet
    # gikk et sted i klassen) løftet 6 m med MUF 2,5 MHz fra 1 til 85 % og 20 m fra 6 til 92 %.
    d = tmp_path / "data"
    shutil.copytree(data, d)
    (d / "spots.json").unlink(missing_ok=True)
    lift = [[2, 80], [30, 90], [60, 96], [95, 99]]
    (d / "calib").mkdir()
    (d / "calib" / "calibration.json").write_text(json.dumps({
        "generated_at": "2026-12-28T00:20:00Z", "tune": {"params": {"recal": "full"}},
        "recal": {"version": 2, "maps": {"rel": {c: [lift, lift] for c in ("nvis", "eu", "dx")}}, "maps_band": {}}}))
    code = (f'require "{LIB}/sanity.php"; use Radiovaer as M; $now = 1766844000;'
            f'echo json_encode(M\\sanity_check(M\\sanity_forecast_runner("{d}", $now), $now, [["Oslo", 59.91, 10.75]],'
            f' [300, 500, 800, 1250, 1800], [0, 180]));')
    env = {**os.environ, "RADIOVAER_NO_LIVE_WSPR": "1", "RADIOVAER_NO_RQSO": "1"}
    s = json.loads(subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True, env=env).stdout)
    assert s["by_rule"]["over_muf"] == 0 and s["by_rule"]["rating"] == 0
    assert not [f for f in s["all"] if f.get("cause") == "recal"]


GW_RUN = r"""
require "%(lib)s/sanity.php"; use Radiovaer as M;
$now = %(now)d; $lat = 59.91; $lon = 10.75; $d = "%(data)s";
// 40 m-spotter på kort hold rundt Oslo: bakkebølgen alene forklarer dem.
$b = M\destination($lat, $lon, 0.0, 30.0);
$cells = [['lat' => 59.95, 'lon' => 10.8, 'band' => '40m', 'src' => 'rbn', 'act' => 8, 'nvis' => [8, 40.0]]];
$t = M\iso((float)$now - 600);
file_put_contents("$d/spots.json", json_encode(['time' => $t, 'sources' => ['rbn' => ['time' => $t]], 'cells' => $cells, 'links' => []]));
$fc = M\sanity_forecast_runner($d, $now)($lat, $lon, $b, 'ft8');
$c = $fc['hours'][0]['paths']['target']['bands']['40m'];
echo json_encode(['muf' => $fc['hours'][0]['paths']['target']['muf'], 'rel' => $c['rel'], 'basis' => $c['rel_basis']]);
"""


def test_groundwave_explains_short_spots_not_the_ionosphere(data):
    # Rimelighetssjekken 29. des. 2026: 40 m på 30 km fikk 99 % via ionosfæren med MUF 3,5 MHz, fordi
    # spotter på 30 km (bakkebølge) løftet MUF-leddet. Nå teller spottene bare for det bakkebølgen ikke forklarer.
    code = GW_RUN % {"lib": LIB, "now": NOW, "data": data}
    env = {**os.environ, "RADIOVAER_NO_LIVE_WSPR": "1", "RADIOVAER_NO_RQSO": "1"}
    out = json.loads(subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True, env=env).stdout)
    (data / "spots.json").unlink()
    b = out["basis"]
    assert out["muf"] < 7.1 / 1.3 and b["groundwave"] >= 90 and out["rel"] >= 90
    assert b.get("spot_q", 0) < 0.2 and b["sky"] < 30
