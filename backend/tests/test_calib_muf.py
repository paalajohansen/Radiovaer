"""Lært MUF-grense på kort hold (lib/calib_muf.php, nvis_muf_extra i model.py/js/php)."""

from __future__ import annotations

import json
import math
import random
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from radiovaer import model

ROOT = Path(__file__).resolve().parents[2]
RUNNER = Path(__file__).parent / "php" / "run_calib.php"
FX = Path(__file__).parent / "fixtures"
NOW = 1797000000
MHZ = {b.name: b.mhz for b in model.BANDS}

needs_php = pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")


def php(job: dict):
    res = subprocess.run(["php", str(RUNNER)], input=json.dumps(job), capture_output=True, text=True)
    assert res.returncode == 0, res.stderr + res.stdout
    return json.loads(res.stdout)


def phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def simulate(truth: dict, n: int, sigma: float = 0.5, lapse: float = 0.1, src: str = "wspr", seed: int = 1):
    """Grupper der båndet høres med P = 0,02 + (1 − λ − 0,02)·Φ((MUF + ekstra − f)/σ)."""
    rnd = random.Random(seed)
    rows = []
    for _ in range(n):
        band = rnd.choice(sorted(truth))
        blk = rnd.randrange(8)
        muf = rnd.uniform(2.5, 9.0)
        p = 0.02 + (1 - lapse - 0.02) * phi((muf + truth[band][blk] - MHZ[band]) / sigma)
        rows.append({"ts": NOW - rnd.randrange(30 * 86400), "src": src, "band": band, "blk": blk,
                     "muf": round(muf, 2), "silent": None if rnd.random() < p else 1})
    return rows


@needs_php
def test_learns_extra_per_time_of_day():
    # 60 m: lite over MUF om natten, mye på ettermiddag og kveld (som 10.12.2026).
    truth = {"60m": [0.2, 0.2, 0.4, 0.8, 1.0, 1.4, 1.6, 0.6], "40m": [1.5] * 8}
    out = php({"mode": "muf", "rows": simulate(truth, 3000), "now": NOW})
    s60 = out["summary"]["60m"]
    for blk, want in enumerate(truth["60m"]):
        assert s60["target_blocks"][blk] == pytest.approx(want, abs=0.35)
    assert s60["target"][1] == pytest.approx(0.5, abs=0.15)  # felles σ, ikke blandet med forskjellen mellom blokkene
    assert out["bands"]["60m"]["extra"][6] > out["bands"]["60m"]["extra"][1] + 0.8
    assert len(out["bands"]["60m"]["extra"]) == len(out["bands"]["60m"]["sigma"]) == 8
    # Uten data: de faste tallene.
    assert out["bands"]["30m"]["extra"] == [model.NVIS_MUF_EXTRA_DEFAULT[0]] * 8
    assert out["bands"]["160m"]["sigma"] == [model.NVIS_MUF_EXTRA["160m"][1]] * 8


@needs_php
def test_moves_slowly_with_little_data_and_counts_rqso():
    truth = {"60m": [2.5] * 8}
    few = php({"mode": "muf", "rows": simulate(truth, 12, src="rqso"), "now": NOW})
    s = few["summary"]["60m"]
    assert s["groups_rqso"] == 12 and s["groups_heard"] + s["groups_silent"] == 12
    # Lite data: forhåndet (0,6 MHz) holder igjen, og steget per døgn er lite.
    assert all(abs(e - model.NVIS_MUF_EXTRA["60m"][0]) <= s["step_mhz"] + 1e-9 for e in few["bands"]["60m"]["extra"])
    assert s["step_mhz"] < 0.5
    # Neste døgn starter fra forrige svar.
    nxt = php({"mode": "muf", "rows": simulate(truth, 12, src="rqso"), "now": NOW, "prev": few})
    assert nxt["bands"]["60m"]["extra"][0] >= few["bands"]["60m"]["extra"][0]


@needs_php
def test_silence_far_below_muf_is_not_blamed_on_muf():
    # Stille halvparten av tiden uansett MUF (dempning): grensen skal ikke bli lavere av det.
    truth = {"80m": [1.15] * 8}
    out = php({"mode": "muf", "rows": simulate(truth, 3000, lapse=0.5, seed=3), "now": NOW})
    assert out["summary"]["80m"]["lapse"] == pytest.approx(0.5, abs=0.08)
    assert out["summary"]["80m"]["target"][0] == pytest.approx(1.15, abs=0.35)


def _cal():
    return {"muf": {"bands": {"60m": {"extra": [0.0, 0.3, 0.6, 0.9, 1.2, 1.5, 1.8, 2.1],
                                      "sigma": [0.4] * 8}}}}


def test_nvis_muf_extra_interpolates_in_solar_time():
    cal = _cal()
    # Midt i blokk 4 (soltid 13:30 ved lon 0) er det blokkens verdi; mellom 4 og 5 snittet.
    t = datetime(2026, 12, 10, 13, 30, tzinfo=timezone.utc)
    assert model.nvis_muf_extra(cal, 0.0, t)["60m"] == pytest.approx((1.2, 0.4))
    assert model.nvis_muf_extra(cal, 0.0, t + timedelta(minutes=90))["60m"] == pytest.approx((1.35, 0.4))
    # Lon 15° øst er én time senere i soltid.
    assert model.nvis_muf_extra(cal, 15.0, t + timedelta(minutes=30))["60m"] == pytest.approx((1.35, 0.4))
    # Rundt midnatt: mellom siste og første blokk.
    assert model.nvis_muf_extra(cal, 0.0, datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc))["60m"] == pytest.approx((1.05, 0.4))
    # Bånd uten læring, og uten kalibrering: de faste tallene.
    assert model.nvis_muf_extra(cal, 0.0, t)["80m"] == model.NVIS_MUF_EXTRA["80m"]
    assert model.nvis_muf_extra(None, 0.0, t) == {b: model.nvis_extra(b) for b in model.NVIS_MUF_BANDS}


@pytest.mark.skipif(shutil.which("node") is None or shutil.which("php") is None, reason="node/php mangler")
def test_nvis_muf_extra_same_in_js_and_php():
    cal = _cal()
    for lon, t in ((10.75, datetime(2026, 12, 10, 15, 7, tzinfo=timezone.utc)),
                   (-70.0, datetime(2026, 12, 10, 3, 55, tzinfo=timezone.utc)),
                   (170.0, datetime(2026, 12, 10, 23, 59, tzinfo=timezone.utc))):
        py = model.nvis_muf_extra(cal, lon, t)
        ms = int(t.timestamp() * 1000)
        js = json.loads(subprocess.run(
            ["node", "-e", f"const m = require({json.dumps(str(ROOT / 'frontend' / 'model.js'))});"
                           f"console.log(JSON.stringify(m.nvisMufExtra({json.dumps(cal)}, {lon}, {ms})))"],
            capture_output=True, text=True, check=True).stdout)
        ph = php({"mode": "muf_extra", "cal": cal, "lon": lon, "t": int(t.timestamp())})
        for got in (js, ph):
            assert set(got) == set(py)
            for b in py:
                assert got[b] == pytest.approx(list(py[b]), abs=1e-9)


def test_learned_extra_lifts_cap_and_is_in_forecast():
    """Lærer serveren at 60 m går 2 MHz over MUF om ettermiddagen, blir 60 m ikke satt stengt ved MUF 4,6."""
    rows = [json.loads((FX / f"voacap_lat{lat}.json").read_text()) for lat in (55, 60)]
    vc = model.voacap_at(59.91, 10.75, rows)
    start = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
    kw = dict(correction={"nvis": 0.75}, voacap=vc, measured=["nvis"])
    fixed = model.forecast(59.91, 10.75, start, 1, 115, lambda _t: 2, **kw)[0]["paths"]["nvis"]
    learned_cal = {"muf": {"bands": {"60m": {"extra": [2.0] * 8, "sigma": [0.5] * 8}}}}
    learned = model.forecast(59.91, 10.75, start, 1, 115, lambda _t: 2, calibration=learned_cal, **kw)[0]["paths"]["nvis"]
    assert fixed["muf"] == learned["muf"] and fixed["muf"] + 2.0 > 5.36 > fixed["muf"] + model.NVIS_MUF_EXTRA["60m"][0]
    assert fixed["bands"]["60m"]["rating"] == 0 < learned["bands"]["60m"]["rating"]
    assert fixed["muf_extra"]["60m"] == list(model.NVIS_MUF_EXTRA["60m"])
    assert learned["muf_extra"]["60m"] == [2.0, 0.5]
    # Prognosen mot et mål på kort hold får det samme.
    assert set(learned["muf_extra"]) == set(model.NVIS_MUF_BANDS)


def test_short_hop_muf_follows_distance_and_keeps_limit():
    """Mål på kort hold: MUF for strekningen (sekantlov + X-bølgen), mens grensen MUF + ekstra
    som ratingen og prosenten regner med, ikke flyttes (Påls 60 m-test 2026-12-13: MUF 5,1, QSO 99 %)."""
    nv = {"muf": 5.1, "muf_extra": {"60m": [1.55, 0.6], "80m": [1.25, 0.4]}}
    prev = 0.0
    for km in (50, 150, 250, 290, 350):
        sh = model.short_hop(nv, km, 60.0)
        assert sh["muf"] > prev
        prev = sh["muf"]
        assert sh["muf_o"] < sh["muf"]
        e, s = sh["muf_extra"]["60m"]
        assert s == 0.6
        assert sh["muf"] + e == pytest.approx(5.1 + 1.55, abs=0.011)
        assert set(sh["muf_extra"]) == {b.name for b in model.BANDS}
    sh = model.short_hop(nv, 290, 60.0)
    assert 6.0 < sh["muf"] < 6.4   # over 60 m, som ionosondene i begge ender viste
    # Et langt hopp kan løfte MUF over den lærte grensen; ekstraen blir da 0, aldri negativ.
    assert model.short_hop(nv, 400, 60.0)["muf_extra"]["60m"][0] == 0.0
    assert 1.2 < model.gyro_mhz(60.0) < 1.5


@pytest.mark.skipif(shutil.which("node") is None or shutil.which("php") is None, reason="node/php mangler")
def test_short_hop_same_in_js_and_php():
    for nv, km, gm in (({"muf": 5.1, "muf_extra": {"60m": [1.55, 0.6]}}, 290.0, 60.4),
                       ({"muf": 3.37}, 120.0, 52.0), ({"muf": 7.9, "muf_extra": {}}, 399.0, 71.0)):
        py = model.short_hop(nv, km, gm)
        js = json.loads(subprocess.run(
            ["node", "-e", f"const m = require({json.dumps(str(ROOT / 'frontend' / 'model.js'))});"
                           f"console.log(JSON.stringify(m.shortHop({json.dumps(nv)}, {km}, {gm})))"],
            capture_output=True, text=True, check=True).stdout)
        ph = php({"mode": "short_hop", "pd": nv, "km": km, "gm": gm})
        for got in (js, ph):
            assert got["muf"] == pytest.approx(py["muf"], abs=0.011)
            assert got["muf_o"] == pytest.approx(py["muf_o"], abs=0.011)
            for b, x in py["muf_extra"].items():
                assert got["muf_extra"][b] == pytest.approx(x, abs=0.011)
