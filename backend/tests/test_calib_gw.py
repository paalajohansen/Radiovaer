"""Bakkebølgen lært av ringqso-rapporter på under 50 km (lib/calib_gw.php, groundwave_offset i model.py/js/php)."""

from __future__ import annotations

import json
import random
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from radiovaer import model

RUNNER = Path(__file__).parent / "php" / "run_calib.php"
NOW = 1797000000

needs_php = pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")


def php(job: dict):
    res = subprocess.run(["php", str(RUNNER)], input=json.dumps(job), capture_output=True, text=True)
    assert res.returncode == 0, res.stderr + res.stdout
    return json.loads(res.stdout)


def model_snr(r: dict) -> float:
    t = datetime.fromtimestamp(r["ts"], tz=timezone.utc)
    st = {"antenna": r.get("antenna"), "remote": {"antenna": r.get("to_antenna")}}
    pol = 2 * model.GW_HPOL_DB - model.groundwave_pol_db(st)
    return model.groundwave_snr(r["mhz"], r["km"], model.GW_GROUND_DEFAULT, r["lat"], r["lon"], t) + pol


def reports(true_off: float, n: int, seed: int = 1, unheard: float = 0.0, mhzs=(14.074, 18.1, 21.074)):
    rnd = random.Random(seed)
    rows = []
    for i in range(n):
        mhz = rnd.choice(mhzs)
        r = {"ts": NOW - rnd.randint(0, 5 * 86400), "mhz": mhz, "km": rnd.uniform(5, 49), "lat": 59.9, "lon": 10.7,
             "antenna": None, "to_antenna": None, "heard": 1, "bound": 0}
        r["snr_ref"] = model_snr(r) + true_off + rnd.gauss(0, model.GW_SIGMA_DB)
        if rnd.random() < unheard:
            r["heard"], r["bound"] = 0, 1
        rows.append(r)
    return rows


@needs_php
def test_model_matches_python():
    rows = reports(0.0, 6)
    rows[0]["antenna"] = "vertical"
    rows[1]["to_antenna"] = "endfed"
    got = php({"mode": "gw_model", "rows": rows})
    for r, g in zip(rows, got):
        assert g == pytest.approx(model_snr(r), abs=1e-6)


@needs_php
def test_learns_offset_from_reports():
    rows = reports(-12.0, 300)
    out = php({"mode": "gw", "rows": rows, "now": NOW})
    assert out["fit_db"] == pytest.approx(-12.0, abs=2.5)
    assert out["offset_db"] == pytest.approx(-6.0)           # høyst GW_STEP_DB per døgn
    out2 = php({"mode": "gw", "rows": rows, "now": NOW, "prev": out})
    assert out2["offset_db"] == pytest.approx(out["fit_db"], abs=0.01)
    assert out["n_points"] + out["n_bounds"] == 300 and out["n_points"] > 0


@needs_php
def test_low_bands_and_unheard_only_bound():
    # Hørte rapporter på 80/40 m kan være himmelbølge: de sier bare at bakkebølgen var høyst så sterk.
    rows = reports(0.0, 200, seed=3, mhzs=(3.573, 7.074))
    for r in rows:
        r["snr_ref"] = model_snr(r) + 30                      # himmelbølge langt over bakkebølgen
    out = php({"mode": "gw", "rows": rows, "now": NOW})
    assert out["n_points"] == 0 and out["n_bounds"] == 200
    assert abs(out["fit_db"]) <= 1                            # grenser høyt over modellen flytter ingenting
    # Uhørte rapporter langt under modellen trekker ned.
    low = reports(-20.0, 200, seed=4, unheard=1.0)
    for r in low:
        r["snr_ref"] = model_snr(r) - 20
    out = php({"mode": "gw", "rows": low, "now": NOW})
    assert out["n_points"] == 0 and out["fit_db"] < -10


@needs_php
def test_no_reports_keeps_previous():
    out = php({"mode": "gw", "rows": [], "now": NOW, "prev": {"offset_db": 4.0}})
    assert out["offset_db"] == 4.0 and out["n_points"] == 0


def test_offset_lifts_groundwave():
    t = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    pd = {"luf": 2.0, "muf": 3.0, "bands": {b.name: {"rating": 0, "snr": None} for b in model.BANDS}}
    a = model.apply_groundwave(json.loads(json.dumps(pd)), 30, "land", 59.9, 10.7, t, None)
    b = model.apply_groundwave(json.loads(json.dumps(pd)), 30, "land", 59.9, 10.7, t, None, {"gw": {"offset_db": 10}})
    assert b["groundwave"]["snr"]["20m"] == pytest.approx(a["groundwave"]["snr"]["20m"] + 10, abs=0.11)
    assert model.groundwave_offset({"gw": {"offset_db": 99}}) == 30
    assert model.groundwave_offset(None) == 0
