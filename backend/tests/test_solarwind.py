"""Tidlig stormvarsel: solvinden ved L1 (solarwind.py) og hvordan den hever Kp (model.kp_with_solarwind)."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from radiovaer import model, solarwind

NOW = datetime(2026, 12, 8, 21, 0, tzinfo=timezone.utc)
MODEL_JS = Path(__file__).resolve().parents[2] / "frontend" / "model.js"
PHP_RUNNER = Path(__file__).parent / "php" / "run_solarwind.php"


def _tag(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def rtsw(minutes: int = 90, storm_from: int = 40, last_age: int = 3):
    """Minuttdata i NOAAs format (json/rtsw), nyeste først som hos NOAA.

    SOLAR1 er aktiv: rolig solvind til `storm_from` minutter før siste måling, deretter
    en CME med 650 km/s og Bz −15 nT. ACE (ikke aktiv) måler noe helt annet, og
    skal ikke brukes."""
    wind, mag = [], []
    last = NOW - timedelta(minutes=last_age)
    for i in range(minutes):
        t = last - timedelta(minutes=i)
        storm = i < storm_from
        v, n, bt, by, bz = (650.0, 12.0, 18.0, 4.0, -15.0) if storm else (420.0, 4.0, 5.0, 2.0, 1.0)
        wind.append({"time_tag": _tag(t), "active": True, "source": "SOLAR1", "proton_speed": v,
                     "proton_temperature": 1e5, "proton_density": n if i != 5 else None})
        wind.append({"time_tag": _tag(t), "active": False, "source": "ACE", "proton_speed": 300.0,
                     "proton_density": 1.0})
        mag.append({"time_tag": _tag(t), "active": True, "source": "SOLAR1", "bt": bt,
                    "bx_gsm": 1.0, "by_gsm": by, "bz_gsm": bz})
        mag.append({"time_tag": _tag(t), "active": False, "source": "ACE", "bt": 3.0,
                    "bx_gsm": 1.0, "by_gsm": 0.0, "bz_gsm": 3.0})
    return wind, mag


def test_newell_coupling_and_kp_are_sensible():
    # Felt rett nordover kobler ikke, rett sørover kobler fullt.
    assert model.newell_coupling(500, 0, 10) == pytest.approx(0, abs=1e-9)
    full = model.newell_coupling(500, 0, -10)
    assert full == pytest.approx(500 ** (4 / 3) * 10 ** (2 / 3))
    assert model.newell_coupling(500, 10, 0) == pytest.approx(full * math.sin(math.pi / 4) ** (8 / 3))
    quiet = model.kp_from_solarwind(model.newell_coupling(400, 3, 0), math.sqrt(5) * 400 ** 2)
    storm = model.kp_from_solarwind(model.newell_coupling(700, 0, -20), math.sqrt(10) * 700 ** 2)
    assert 1 <= quiet <= 3
    assert storm == 9.0  # sterk CME: taket
    assert [model.storm_level(k) for k in (4.33, 4.67, 6.0, 9.0)] == [0, 1, 2, 5]


def test_summarize_uses_active_satellite_and_last_hour():
    wind, mag = rtsw()
    sw = solarwind.summarize(wind, mag, NOW)
    assert sw["source"] == "SOLAR1"
    assert sw["time"] == _tag(NOW - timedelta(minutes=3)) + "Z"
    assert sw["speed"] == 650.0 and sw["bz"] == -15.0 and sw["bt"] == 18.0 and sw["density"] == 12.0
    assert sw["samples"] == 60 and sw["south_min"] == 40 and sw["bz_min"] == -15.0
    assert sw["lead_min"] == round(1.5e6 / 650 / 60)  # 38 min
    assert sw["kp_pred"] >= 6 and sw["g"] >= 2


def test_summarize_falls_back_to_other_satellite_and_handles_old_or_missing_data():
    wind, mag = rtsw()
    inactive_only = [r for r in wind if r["source"] == "ACE"], [r for r in mag if r["source"] == "ACE"]
    sw = solarwind.summarize(*inactive_only, NOW)
    assert sw["source"] == "ACE" and sw["speed"] == 300.0
    assert solarwind.summarize(*rtsw(last_age=180), NOW) is None
    assert solarwind.summarize([], mag, NOW) is None
    # Gammelt format (products/solar-wind) med feltnavnene speed/density og uten «active».
    old = [{"time_tag": r["time_tag"], "speed": r["proton_speed"], "density": r["proton_density"]}
           for r in wind if r["source"] == "SOLAR1"]
    assert solarwind.summarize(old, [r for r in mag if r["source"] == "SOLAR1"], NOW)["speed"] == 650.0


def _sw(kp_pred=6.0, lead_min=40, age_min=2):
    return {"time": _tag(NOW - timedelta(minutes=age_min)) + "Z", "kp_pred": kp_pred, "lead_min": lead_min}


def test_kp_with_solarwind_rises_holds_and_decays():
    sw = _sw()
    kp = model.kp_with_solarwind(lambda _t: 2.0, sw, NOW)
    ts = NOW - timedelta(minutes=2)
    lead = 40 / 60 + model.SW_RESPONSE_H
    at = lambda h: kp(ts + timedelta(hours=h))  # noqa: E731
    assert at(-1) == 2.0 and at(0) == 2.0
    assert at(lead / 2) == pytest.approx(4.0, abs=0.01)  # halvveis opp
    assert at(lead) == 6.0 and at(lead + model.SW_HOLD_H - 0.01) == 6.0
    assert at(lead + model.SW_HOLD_H + model.SW_TAU_H) == pytest.approx(2 + 4 / math.e, abs=0.01)
    assert at(48) == pytest.approx(2.0, abs=0.01)


def test_kp_with_solarwind_never_lowers_and_ignores_stale_data():
    kp = model.kp_with_solarwind(lambda _t: 5.0, _sw(kp_pred=2.0), NOW)
    assert all(kp(NOW + timedelta(hours=h)) == 5.0 for h in range(6))
    base = lambda _t: 2.0  # noqa: E731
    assert model.kp_with_solarwind(base, _sw(age_min=150), NOW) is base
    assert model.kp_with_solarwind(base, None, NOW) is base
    assert model.kp_with_solarwind(base, {"time": "2026-12-08T20:58:00Z", "kp_pred": None, "lead_min": 40}, NOW) is base


def test_storm_on_the_way_lowers_muf_in_the_next_hours():
    """Tromsø: Kp 6 fra solvinden gir lavere foF2 de nærmeste timene enn rolig Kp 2."""
    calm = model.forecast(69.65, 18.96, NOW, 6, 150, lambda _t: 2.0, step_minutes=30)
    kp = model.kp_with_solarwind(lambda _t: 2.0, _sw(kp_pred=6.5), NOW)
    storm = model.forecast(69.65, 18.96, NOW, 6, 150, kp, step_minutes=30)
    assert storm[0]["kp"] == pytest.approx(2.0, abs=0.3)
    assert storm[3]["kp"] == 6.5
    assert storm[3]["fof2"] < calm[3]["fof2"]


def test_js_matches_python():
    sw = _sw(kp_pred=5.5)
    times = [NOW + timedelta(minutes=m) for m in range(-30, 600, 25)]
    script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const f = m.kpWithSolarwind(() => 2.5, {json.dumps(sw)}, {int(NOW.timestamp() * 1000)});
const ts = {json.dumps([int(t.timestamp() * 1000) for t in times])};
process.stdout.write(JSON.stringify({{kp: ts.map(f), c: m.newellCoupling(650, 4, -15), k: m.kpFromSolarwind(30000, 4e5), g: m.stormLevel(6.7)}}));
"""
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    py = model.kp_with_solarwind(lambda _t: 2.5, sw, NOW)
    assert out["kp"] == [py(t) for t in times]
    assert out["c"] == pytest.approx(model.newell_coupling(650, 4, -15))
    assert out["k"] == pytest.approx(model.kp_from_solarwind(30000, 4e5))
    assert out["g"] == model.storm_level(6.7) == 3


@pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")
def test_php_matches_python():
    wind, mag = rtsw()
    times = [NOW + timedelta(minutes=m) for m in range(-30, 600, 25)]
    job = {"wind": wind, "mag": mag, "now": _tag(NOW) + "Z", "kp": 2.0, "times": [_tag(t) + "Z" for t in times]}
    res = subprocess.run(["php", str(PHP_RUNNER)], input=json.dumps(job), capture_output=True, text=True, check=True)
    php = json.loads(res.stdout)
    py = solarwind.summarize(wind, mag, NOW)
    assert php["sw"] == py
    kp = model.kp_with_solarwind(lambda _t: 2.0, py, NOW)
    assert php["kp"] == [kp(t) for t in times]
