"""Myke grenser mellom avstandsklassene mot et mål: ingen sprang ved 400 og 2500 km.

Inne i overgangssonene (TARGET_BLEND_KM) regnes målet for begge klassene og blandes
(target_blend, blend_target), Es tones inn og ut rundt TARGET_ES_KM (target_es_fade), og
spottkravet går gradvis fra kort hold til Europa (target_spot_open_min). Samme svar i
Python, JS og PHP, og i forecast.php endrer prosentene seg lite fra 399 til 401 km.
"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from radiovaer import model
from tests.test_api_station import base, get  # noqa: F401  (fixture: PHP-serveren med testdata)

ROOT = Path(__file__).resolve().parents[2]
MODEL_JS = ROOT / "frontend" / "model.js"
MODEL_PHP = ROOT / "frontend" / "api" / "v1" / "lib" / "model.php"
OSLO = (59.91, 10.75)
START = datetime(2026, 6, 20, 12, tzinfo=timezone.utc)


def test_blend_weights_cover_the_boundaries():
    assert model.target_blend(299) == [{"class": "nvis", "w": 1.0}]
    assert model.target_blend(400) == [{"class": "nvis", "w": 0.5}, {"class": "eu", "w": 0.5}]
    assert model.target_blend(450) == [{"class": "nvis", "w": 0.25}, {"class": "eu", "w": 0.75}]
    assert model.target_blend(1000) == [{"class": "eu", "w": 1.0}]
    assert model.target_blend(2500) == [{"class": "eu", "w": 0.5}, {"class": "dx", "w": 0.5}]
    assert model.target_blend(3000) == [{"class": "dx", "w": 1.0}]
    # Den klassen target_class gir, er alltid med (den styrer resten av svaret).
    for km in range(250, 3100, 50):
        assert model.target_class(km) in [v["class"] for v in model.target_blend(km)]
    # Der ett hopp blir to (4000 km) og to blir tre (8000 km).
    assert model.target_blend(3600) == [{"class": "dx", "w": 1.0}]
    assert model.target_blend(4000) == [{"class": "dx", "w": 0.5, "hops": 1}, {"class": "dx", "w": 0.5, "hops": 2}]
    assert model.target_blend(4200)[1] == {"class": "dx", "w": 0.75, "hops": 2}
    assert model.target_blend(8000)[0]["hops"] == 2


def test_hop_variant_and_main():
    tlat, tlon = model.destination(*OSLO, 180.0, 4200)
    path = model.target_path(*OSLO, tlat, tlon)
    assert path["hops"] == 2
    blend = model.target_blend(path["km"])
    assert model.target_blend_main(blend, path) == 1
    one = model.target_as_class(path, "dx", 1)
    assert one["hops"] == 1 and len(one["hop_points"]) == 1 and len(one["points"]) == 1
    assert one["hop_km"] == path["km"] and one["m"] == 3.2
    # Midtpunktet for ett hopp ligger midtveis.
    mid = model.destination(*OSLO, 180.0, path["km"] / 2)
    assert one["hop_points"][0] == pytest.approx(mid, abs=0.01)
    assert model.target_as_class(path, "dx", 2) == {**path, "class": "dx"}


def test_es_fades_in_and_out_instead_of_switching():
    f = model.target_es_fade
    # Ingen nedre grense lenger: på kort avstand krever Es høyere foEs (es_climate med km).
    assert f(30) == 1 and f(399) == 1 and f(600) == 1 and f(2300) == 1
    assert f(2500) == pytest.approx(0.5) and f(2700) == 0
    assert model.target_spot_open_min(399) == model.WSPR_OPEN_MIN
    assert model.target_spot_open_min(500) == pytest.approx((model.WSPR_OPEN_MIN + model.TARGET_SPOT_OPEN_MIN) / 2)
    assert model.target_spot_open_min(700) == model.TARGET_SPOT_OPEN_MIN


def _variants(km: float):
    """[(timer, vekt)] for hver klasse mot et mål km km nord for Oslo, og hvilken som er hovedvarianten."""
    tlat, tlon = model.destination(*OSLO, 5.0, km)
    kp = lambda _t: 2  # noqa: E731
    fc = model.forecast(*OSLO, START, 6, 150, kp, step_minutes=60)
    path = model.target_path(*OSLO, tlat, tlon)
    blend = model.target_blend(path["km"])
    out = [(model.add_target(copy.deepcopy(fc), *OSLO, model.target_as_class(path, v["class"], v.get("hops")), 150, kp), v["w"])
           for v in blend]
    main = model.target_blend_main(blend, path)
    return out, main


def test_blend_mixes_numbers_and_rounds_ratings():
    (a, wa), (b, wb) = [({"paths": {"target": {"muf": 6.0, "luf": 2.0, "bands": bands}}}, w) for bands, w in (
        ({x.name: {"rating": 3, "es": False, "p": 80, "p_open": 90, "rel": 77} for x in model.BANDS}, 0.6),
        ({x.name: {"rating": 0, "es": x.mhz > 40, "p": 60, "p_open": 20, "rel": 1, **({"es_p": 50} if x.mhz > 40 else {})}
          for x in model.BANDS}, 0.4))]
    b["paths"]["target"]["muf"] = 4.0
    out = model.blend_target([([a], wa), ([b], wb)], 0)[0]["paths"]["target"]
    assert out["muf"] == pytest.approx(5.2)
    c = out["bands"]["40m"]
    # p blandes til 72, men kan ikke være større enn p_open for et åpent bånd.
    assert c == {"rating": 2, "es": False, "p": 62, "p_open": 62, "rel": 47}
    six = out["bands"]["6m"]
    assert six["es_p"] == 20 and not six["es"]   # Es bare i varianten med vekt 0,4


def _js_blend(km: float):
    tlat, tlon = model.destination(*OSLO, 5.0, km)
    script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const kpAt = () => 2, start = Date.parse({json.dumps(START.isoformat())});
const base = m.forecast({OSLO[0]}, {OSLO[1]}, start, 6, 150, kpAt, 1, null, null, null, [], 60, null, false, null);
const path = m.targetPath({OSLO[0]}, {OSLO[1]}, {tlat}, {tlon}), blend = m.targetBlend(path.km);
const runs = blend.map(v => [m.addTarget(JSON.parse(JSON.stringify(base)), {OSLO[0]}, {OSLO[1]}, m.targetAsClass(path, v["class"], v.hops), 150, kpAt, 1, null, null, null, null, null), v.w]);
const main = m.targetBlendMain(blend, path);
process.stdout.write(JSON.stringify(m.blendTarget(runs, main)));
"""
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)


def _php_blend(km: float):
    tlat, tlon = model.destination(*OSLO, 5.0, km)
    script = f"""
require {json.dumps(str(MODEL_PHP))};
use Radiovaer as M;
$kpAt = fn(float $t): float => 2.0;
$start = M\\parse_time({json.dumps(START.isoformat())});
$fc = M\\forecast({OSLO[0]}, {OSLO[1]}, $start, 6, 150.0, $kpAt, 1.0, null, null, null, [], 60, null, false, null);
$path = M\\target_path({OSLO[0]}, {OSLO[1]}, {tlat}, {tlon});
$blend = M\\target_blend((float)$path['km']);
$runs = array_map(fn($v) => [M\\add_target($fc, {OSLO[0]}, {OSLO[1]}, M\\target_as_class($path, $v['class'], $v['hops'] ?? null), 150.0, $kpAt), $v['w']], $blend);
$main = M\\target_blend_main($blend, $path);
echo json_encode(M\\blend_target($runs, $main), JSON_PRESERVE_ZERO_FRACTION);
"""
    return json.loads(subprocess.run(["php", "-r", script], capture_output=True, text=True, check=True).stdout)


@pytest.mark.parametrize("km", [350, 420, 2450, 3900, 4200])
@pytest.mark.parametrize("lang", ["js", "php"])
def test_blend_matches_python(km, lang):
    if shutil.which("node" if lang == "js" else "php") is None:
        pytest.skip(f"{lang} er ikke installert")
    runs, main = _variants(km)
    py = model.blend_target(runs, main)
    other = _js_blend(km) if lang == "js" else _php_blend(km)
    assert len(py) == len(other)
    for a, b in zip(py, other):
        ta, tb = a["paths"]["target"], b["paths"]["target"]
        assert ta["muf"] == pytest.approx(tb["muf"], abs=0.02)
        assert ta["luf"] == pytest.approx(tb["luf"], abs=0.02)
        assert ta["bands"] == tb["bands"], (km, a["time"])


def _rel(base, km, mode="ssb"):
    lat, lon = model.destination(*OSLO, 5.0, km)
    fc = get(base, f"forecast.php?lat={OSLO[0]}&lon={OSLO[1]}&steps=2&step=30&to={lat:.4f},{lon:.4f}&mode={mode}")
    return fc, [{b: c.get("rel") for b, c in h["paths"]["target"]["bands"].items()} for h in fc["hours"]]


@pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")
def test_reliability_has_no_jump_at_400_or_2500_km(base):  # noqa: F811
    for lo, hi in ((399, 401), (2499, 2501), (3999, 4001)):
        fa, a = _rel(base, lo)
        fb, b = _rel(base, hi)
        assert fa["target"]["class"] != fb["target"]["class"] or fa["target"]["hops"] != fb["target"]["hops"]
        assert fa["target"]["blend"] and fb["target"]["blend"]
        for ha, hb in zip(a, b):
            for band in ha:
                assert abs(ha[band] - hb[band]) <= 3, (lo, hi, band, ha[band], hb[band])


@pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")
def test_reliability_changes_gradually_across_the_zone(base):  # noqa: F811
    prev = None
    for km in range(280, 541, 20):
        fc, rel = _rel(base, km)
        assert (fc["target"]["blend"] is None) == (km <= 300 or km >= 500)
        if prev is not None:
            for ha, hb in zip(prev, rel):
                for band in ha:
                    assert abs(ha[band] - hb[band]) <= 15, (km, band, ha[band], hb[band])
        prev = rel


def test_europe_target_muf_is_not_below_a_short_hop():
    """2027-01-01: om natta ga et mål 500 km sør for Oslo MUF 2,8 MHz, mens kort hold på 400 km ga 3,2 MHz,
    og WSPR hørte 80 m på 400–650 km med 43–48 dB-Hz hver natt. Under 1300 km er MUF mot et mål i
    Europa-klassen minst det korte hoppet (short_hop fra nær-avstanden), tonet over til Europa-MUF-en."""
    night = datetime(2027, 1, 1, 21, tzinfo=timezone.utc)
    kp = lambda _t: 2  # noqa: E731
    fc = model.forecast(*OSLO, night, 2, 110, kp, step_minutes=30)
    gm_mid = lambda p: model.geomag_lat(*p["hop_points"][0])  # noqa: E731
    mufs = {}
    for km in (400, 500, 650, 900, 1250, 1300, 1400):
        tlat, tlon = model.destination(*OSLO, 180.0, km)
        path = model.target_path(*OSLO, tlat, tlon)
        eu = model.target_as_class(path, "eu", None)
        hours = model.add_target(copy.deepcopy(fc), *OSLO, eu, 110, kp)
        mufs[km] = hours[0]["paths"]["target"]["muf"]
        if km <= 500:
            sh = model.short_hop(fc[0]["paths"]["nvis"], path["km"], gm_mid(path))["muf"]
            assert mufs[km] >= sh - 0.01
    # Fra 1300 km er det Europa-MUF-en som før.
    assert model.target_short_floor(model.target_path(*OSLO, *model.destination(*OSLO, 180.0, 1400)),
                                    fc[0]["paths"]["nvis"]) is None
    assert model.short_floor_muf(3.0, None) == 3.0 and model.short_floor_muf(5.0, (4.0, 450.0)) == 5.0
    assert model.short_floor_muf(3.0, (4.0, 450.0)) == 4.0


def test_forecast_php_europe_target_keeps_the_short_hop_muf(base):  # noqa: F811
    """Samme gulv i forecast.php, der MUF mot målet kommer fra VOACAP-tabellen for 1300 km."""
    tlat, tlon = model.destination(*OSLO, 180.0, 500)
    fc = get(base, f"forecast.php?lat={OSLO[0]}&lon={OSLO[1]}&steps=24&step=60&to={tlat:.4f},{tlon:.4f}")
    path = model.target_path(*OSLO, tlat, tlon)
    assert fc["target"]["class"] == "eu"
    for h in fc["hours"]:
        sh = model.short_hop(h["paths"]["nvis"], path["km"], model.geomag_lat(*path["hop_points"][0]))["muf"]
        assert h["paths"]["target"]["muf"] >= sh - 0.02
