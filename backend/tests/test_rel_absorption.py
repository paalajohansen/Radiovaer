"""Ekstra dempning (nordlys, PCA, flare) og sporadisk E i ratingen og i sjansen for QSO.

Rimelighetssjekken 29. des. kl. 13: 80 og 60 m på 30 km i Trondheim fikk «Stengt», men 99 % sjanse,
160 m fikk «Godt», men 1 %, og 12–30 m falt fra rundt 75 til 5 % mellom 2200 og 2500 km der Es-løftet
tar slutt.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from radiovaer import model

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "frontend" / "api" / "v1" / "lib"
JS = ROOT / "frontend" / "model.js"


def php(body: str):
    code = f'require "{LIB}/reliability.php"; use Radiovaer as M; echo json_encode({body});'
    return json.loads(subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True).stdout)


SC = {"levels": [10.0, 16.0, 22.0], "snr": {"80m": 52.0, "40m": 24.0}}


def test_absorption_uses_the_snr_margin():
    # 12 dB ekstra tap: 80 m med 30 dB å gå på over «Meget godt» beholder ratingen; 40 m like over grensen faller.
    assert model.absorption_rating(3, 12.0, SC, "80m") == 3
    assert model.absorption_rating(3, 12.0, SC, "40m") == 1
    # Uten SNR fra VOACAP (160 m): ett, to og tre trinn ved 3, 6 og 10 dB som før.
    assert [model.absorption_rating(3, x, SC, "160m") for x in (2.9, 3.0, 6.0, 10.0)] == [3, 2, 1, 0]
    assert model.absorption_rating(3, 12.0, None, "80m") == 0
    # Trinn lagt til etter VOACAP (gråsonen) beholdes, og over MUF (kappet til «Svakt») blir det ikke høyere.
    assert model.absorption_rating(3, 0.0, {"levels": SC["levels"], "snr": {"40m": 18.0}}, "40m") == 3
    assert model.absorption_rating(1, 4.0, SC, "80m") == 1


@pytest.mark.skipif(shutil.which("php") is None or shutil.which("node") is None, reason="trenger php og node")
def test_absorption_rating_parity():
    cases = [(3, 12.0, "80m"), (3, 12.0, "40m"), (2, 6.5, "160m"), (1, 4.0, "80m"), (3, 30.0, "80m"), (0, 1.0, "40m")]
    py = [model.absorption_rating(r, x, SC, b) for r, x, b in cases]
    sc = json.dumps(SC)
    p = php("array_map(fn($c) => M\\absorption_rating($c[0], $c[1], json_decode('" + sc + "', true), $c[2]), "
            + json.dumps([list(c) for c in cases]) + ")")
    js = subprocess.run(["node", "-e", f"""var M = require({json.dumps(str(JS))});
        console.log(JSON.stringify({json.dumps([list(c) for c in cases])}.map(function (c) {{
          return M.absorptionRating(c[0], c[1], {sc}, c[2]); }})));"""], capture_output=True, text=True, check=True)
    assert p == py
    assert json.loads(js.stdout) == py


def hours(bands: dict, trace: dict, muf=12.0, luf=2.3):
    fill = ("$b = []; foreach (M\\BANDS as $x) $b[$x['name']] = ['rating' => 0, 'es' => false, 'p_open' => 10];"
            f" $b = array_replace($b, json_decode('{json.dumps(bands)}', true));")
    return fill, (f"[['time' => '2026-12-29T12:00:00Z', 'paths' => ['target' => ['muf' => {muf}, 'luf' => {luf}, 'bands' => $b,"
                  f" 'trace' => json_decode('{json.dumps(trace)}', true)]]]]")


def rel(bands, trace, band, **kw):
    fill, h = hours(bands, trace, **kw)
    code = (f'require "{LIB}/reliability.php"; use Radiovaer as M; {fill}'
            f' $o = M\\apply_reliability({h}, null); echo json_encode($o[0]["paths"]["target"]["bands"]["{band}"]);')
    return json.loads(subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True).stdout)


@pytest.mark.skipif(shutil.which("php") is None, reason="trenger php")
def test_absorption_loss_counts_as_db_in_the_chance():
    # 80 m: VOACAP-SNR 25 dB-Hz, 18 dB tap tok tre trinn. Sjansen skal regnes med SNR 7 dB-Hz, ikke 25 − 3 trinn.
    tr = {"snr": {"80m": 25.0}, "r0": {"80m": 3}, "abs": {"80m": [18.0, 3]}}
    c = rel({"80m": {"rating": 0, "es": False, "p_open": 20}}, tr, "80m", muf=9.0)
    assert c["rel"] < 30
    # 160 m (uten SNR): 4 dB tok ett trinn (3 → 2), LUF 2,3 MHz er bare der tapet er 3 dB. Ikke 1 %.
    tr = {"luf0": 1.2, "abs": {"160m": [4.0, 1]}}
    c = rel({"160m": {"rating": 2, "es": False, "p_open": 90}}, tr, "160m", muf=9.0)
    assert c["rel"] > 60
    # Men 12 dB stenger 160 m: lav sjanse.
    tr = {"luf0": 1.2, "abs": {"160m": [12.0, 3]}}
    c = rel({"160m": {"rating": 0, "es": False, "p_open": 10}}, tr, "160m", muf=9.0)
    assert c["rel"] < 15


@pytest.mark.skipif(shutil.which("php") is None, reason="trenger php")
def test_es_lift_uses_es_chance():
    # 15 m over MUF, løftet ett trinn av Es (es_p 30 %), p_open dratt opp til 77 %: sjansen er Es-sjansen.
    tr = {"snr": {"15m": 5.0}, "r0": {"15m": 0}, "es": {"15m": 1}}
    c = rel({"15m": {"rating": 1, "es": True, "es_p": 30, "p_open": 77}}, tr, "15m", muf=12.0)
    assert 25 <= c["rel"] <= 40
    # Uten løftet (Es under grensen, es_p 15 %) blir det omtrent halvparten: ingen hopp fra 77 til 5 %.
    c2 = rel({"15m": {"rating": 0, "es": False, "es_p": 15, "p_open": 10}}, {"snr": {"15m": 5.0}, "r0": {"15m": 0}}, "15m", muf=12.0)
    assert c["rel"] - c2["rel"] < 25


def _vp(s80: float, s60: float):
    # SNR per VOACAP-bånd (i VOACAP_BANDS-rekkefølgen): 80 og 60 m som gitt, resten godt over kravet.
    snr = [{"80m": s80, "60m": s60}.get(b.name, 40.0) for b in model.VOACAP_BANDS]
    return {"muf": [20.0], "snr": [snr]}


SIMPLE = {"luf": 1.5, "bands": {b.name: {"rating": 3, "es": False} for b in model.BANDS}}


def test_160m_gets_snr_and_luf_has_no_step():
    # Live 30. des.: LUF hoppet fra 1,6 til 3,8 MHz (og 160 m fra 92 til 1 %) da 80 m krysset kravet på 15 dB-Hz.
    good = model.SNR_LEVELS[0]
    above = model.voacap_path(_vp(good + 0.2, good + 12), 0, 1.0, SIMPLE, trace=True)
    below = model.voacap_path(_vp(good - 0.2, good + 12), 0, 1.0, SIMPLE, trace=True)
    assert abs(above["luf"] - below["luf"]) < 0.1
    # 160 m får SNR forlenget i ln(f) fra 80 og 60 m: lavere enn 80 m om dagen, og ratingen følger den.
    assert above["snr"]["160m"] < above["snr"]["80m"] - 5
    assert above["bands"]["160m"]["rating"] == model.snr_rate(above["snr"]["160m"])
    # Om natta (60 m ikke bedre enn 80 m): som 80 m.
    night = model.voacap_path(_vp(35.0, 30.0), 0, 1.0, SIMPLE, trace=True)
    assert night["snr"]["160m"] == night["snr"]["80m"]


@pytest.mark.skipif(shutil.which("php") is None, reason="trenger php")
def test_160m_uses_daylight_luf_not_mode_luf():
    # Live 30. des. 20:00: LUF 3,2 MHz fordi 80 m var under SSB-kravet; 160 m med god SNR fikk likevel 0 % LUF-ledd.
    # LUF fra dagslyset (den enkle modellen) er det som teller; SNR-kravet er alt med i SNR-leddet.
    tr = {"snr": {"160m": 40.0}, "r0": {"160m": 3}, "luf_day": 1.2}
    c = rel({"160m": {"rating": 3, "es": False, "p_open": 90}}, tr, "160m", muf=4.0, luf=3.2)
    assert c["rel"] > 80
    tr["luf_day"] = 2.6   # i dagslys: under LUF
    c = rel({"160m": {"rating": 3, "es": False, "p_open": 90}}, tr, "160m", muf=4.0, luf=3.2)
    assert c["rel"] < 20 and c["rel_basis"]["main"] == "luf"
