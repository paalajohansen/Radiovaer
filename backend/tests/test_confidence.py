"""Hvor sikker prognosen er: apply_confidence i model.py, model.js og model.php, og
historikken på serveren (frontend/api/v1/lib/confidence.php)."""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from radiovaer import model
from tests.test_calib import NOW, _site

RUNNER = Path(__file__).parent / "php" / "run_confidence.php"
MODEL_JS = Path(__file__).resolve().parents[2] / "frontend" / "model.js"
START = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)

needs_php = pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")


def php(job: dict):
    res = subprocess.run(["php", str(RUNNER)], input=json.dumps(job), capture_output=True, text=True)
    assert res.returncode == 0, res.stderr + res.stdout
    return json.loads(res.stdout)


def js_apply(hours, cal, obs, obs_ms, target_class):
    script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const job = JSON.parse(require("fs").readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(m.applyConfidence(job.hours, job.cal, job.obs, job.obs_ms, job.tc)));
"""
    res = subprocess.run(["node", "-e", script], input=json.dumps({"hours": hours, "cal": cal, "obs": obs, "obs_ms": obs_ms,
                                                                   "tc": target_class}),
                         capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def hours(n=49, kp=2.0, target=False):
    fc = model.forecast(59.91, 10.75, START, n, 150, lambda _t: kp, step_minutes=30,
                        events={"es": [], "xray": None, "protons": None})
    if target:
        tp = model.target_path(59.91, 10.75, 40.7, -74.0)
        model.add_target(fc, 59.91, 10.75, tp, 150, lambda _t: kp)
    return fc


def test_prior_is_a_distribution_and_falls_with_lead_time_and_storms():
    for r in range(4):
        d = model.confidence_prior(0, 0, r)
        assert abs(sum(d) - 1) < 1e-9 and max(d) == d[r]
        assert model.confidence_prior(24, 0, r)[r] < d[r]
        assert model.confidence_prior(0, 1, r)[r] < d[r]
    # Naboene får mer enn ratingene lenger unna.
    d = model.confidence_prior(0, 0, 0)
    assert d[1] > d[2] > d[3]


def test_apply_confidence_adds_percentages_that_fall_with_lead_time():
    fc = model.apply_confidence(hours())
    b0 = fc[0]["paths"]["eu"]["bands"]["20m"]
    b24 = fc[48]["paths"]["eu"]["bands"]["20m"]
    assert 0 <= b0["p"] <= 100 and 0 <= b0["p_open"] <= 100
    exp0 = model.confidence_prior(0, 0, b0["rating"])
    assert b0["p"] == round(100 * exp0[b0["rating"]]) and b0["p_open"] == round(100 * (1 - exp0[0]))
    if b0["rating"] == b24["rating"]:
        assert b24["p"] < b0["p"]
    # Mellom ledetidene i tabellen interpoleres det lineært (2 t ligger midt mellom 1 og 3 t).
    r = fc[4]["paths"]["dx"]["bands"]["40m"]["rating"]
    a, b = model.confidence_prior(1, 0, r), model.confidence_prior(3, 0, r)
    assert fc[4]["paths"]["dx"]["bands"]["40m"]["p"] == int((a[r] + b[r]) / 2 * 100 + 0.5)


def test_history_table_is_used_when_present():
    leads = model.CONF_LEADS
    sure = [[[[0.0, 0.0, 0.0, 0.0] for _ in range(4)] for _ in range(2)] for _ in leads]
    for i in range(len(leads)):
        for k in range(2):
            for r in range(4):
                sure[i][k][r] = [0.9 if m == r else 0.1 / 3 for m in range(4)]
    # 80 m: under Es-båndene, så bare historikken teller.
    cal = {"conf": {"leads": list(leads), "p": {"eu": {"80m": sure}}}}
    fc = model.apply_confidence(hours(), cal)
    assert all(h["paths"]["eu"]["bands"]["80m"]["p"] == 90 for h in fc)
    assert fc[0]["paths"]["eu"]["bands"]["60m"]["p"] != 90  # andre bånd bruker startverdien


def test_spots_now_pull_confidence_towards_what_they_show():
    base = model.apply_confidence(hours())
    r = base[0]["paths"]["eu"]["bands"]["20m"]["rating"]
    obs = {"eu": {"20m": {"st": 8.0, "act": 8.0, "snr": 40.0, "obs": r, "open": True, "src": {"wspr": 8}}}}
    fc = model.apply_confidence(hours(), None, obs, START)
    assert fc[0]["paths"]["eu"]["bands"]["20m"]["p"] == 80  # full vekt: spottenes sikkerhet
    assert fc[0]["paths"]["eu"]["bands"]["20m"]["p"] > base[0]["paths"]["eu"]["bands"]["20m"]["p"]
    # Effekten klinger av: om 24 timer er det startverdien igjen.
    assert fc[48]["paths"]["eu"]["bands"]["20m"]["p"] == base[48]["paths"]["eu"]["bands"]["20m"]["p"]
    # Stille tross aktivitet: sannsynligheten for at båndet går, faller.
    quiet = {"dx": {"20m": {"st": 0.0, "act": 10.0, "snr": None, "obs": 0, "open": False, "src": {}}}}
    fq = model.apply_confidence(hours(), None, quiet, START)
    assert fq[0]["paths"]["dx"]["bands"]["20m"]["p_open"] < base[0]["paths"]["dx"]["bands"]["20m"]["p_open"]


def test_sporadic_e_open_chance_is_es_p():
    fc = hours()
    fc[0]["paths"]["eu"]["bands"]["10m"] = {"rating": 1, "es": True, "es_p": 40}
    fc[0]["paths"]["eu"]["bands"]["6m"] = {"rating": 0, "es": False, "es_p": 20}
    model.apply_confidence(fc)
    ten = fc[0]["paths"]["eu"]["bands"]["10m"]
    assert ten["p_open"] == 40 and ten["p"] == 28  # 70 % av åpningen på akkurat «svakt»
    six = fc[0]["paths"]["eu"]["bands"]["6m"]
    closed = model.confidence_dist(None, "eu", "6m", 0, fc[0]["kp"], 0)[0]
    assert six["p_open"] == model._pct(1 - closed * 0.8)  # Es kan åpne et stengt bånd


def test_target_uses_its_distance_class():
    fc = model.apply_confidence(hours(target=True), None, None, None, "dx")
    assert "p" in fc[0]["paths"]["target"]["bands"]["20m"]
    fc = model.apply_confidence(hours(target=True))
    assert "p" not in fc[0]["paths"]["target"]["bands"]["20m"]


def _cases():
    leads = model.CONF_LEADS
    table = [[[[round(0.1 + 0.2 * (m == r) + 0.01 * i, 3) for m in range(4)] for r in range(4)] for _ in range(2)]
             for i in range(len(leads))]
    cal = {"conf": {"leads": list(leads), "p": {"dx": {"20m": table, "40m": table}}}}
    obs = {"eu": {"20m": {"st": 3.0, "act": 5.0, "snr": 33.0, "obs": 2, "open": True, "src": {"wspr": 3}},
                  "15m": {"st": 2.5, "act": 4.0, "snr": None, "obs": None, "open": True, "src": {"dxc": 5}}},
           "dx": {"10m": {"st": 0.0, "act": 9.0, "snr": None, "obs": 0, "open": False, "src": {}}},
           "target": {"20m": {"st": 1.5, "act": 3.0, "snr": 28.0, "obs": 1, "open": True, "src": {"rbn": 2}}}}
    fc = hours(target=True, kp=4.3)
    fc[3]["paths"]["eu"]["bands"]["10m"] = {"rating": 2, "es": True}
    return [(fc, None, None, None, None), (fc, cal, obs, "2026-12-08T11:40:00Z", "dx")]


def test_js_matches_python():
    for fc, cal, obs, ot, tc in _cases():
        py = model.apply_confidence(copy.deepcopy(fc), cal, obs,
                                    datetime.fromisoformat(ot.replace("Z", "+00:00")) if ot else None, tc)
        js = js_apply(copy.deepcopy(fc), cal, obs,
                      int(datetime.fromisoformat(ot.replace("Z", "+00:00")).timestamp() * 1000) if ot else None, tc)
        assert js == json.loads(json.dumps(py))


@needs_php
def test_php_matches_python():
    for fc, cal, obs, ot, tc in _cases():
        py = model.apply_confidence(copy.deepcopy(fc), cal, obs,
                                    datetime.fromisoformat(ot.replace("Z", "+00:00")) if ot else None, tc)
        job = {"mode": "apply", "hours": copy.deepcopy(fc), "cal": cal, "obs": obs, "target_class": tc}
        if ot:
            job["obs_time"] = ot
        assert php(job) == json.loads(json.dumps(py))
    for lead, kpc, r in [(0, 0, 0), (7.5, 1, 2), (30, 0, 3)]:
        assert all(abs(a - b) < 1e-12 for a, b in zip(php({"mode": "prior", "lead": lead, "kpc": kpc, "rating": r}),
                                                       model.confidence_prior(lead, kpc, r)))


@needs_php
def test_server_logs_forecasts_and_learns_from_outcomes(tmp_path):
    data = _site(tmp_path)
    db = tmp_path / "calib.sqlite"
    last = NOW.replace(minute=0) - timedelta(hours=1)
    groups = [
        {"band": "20m", "loc": "JO59", "lat": 59.5, "lon": 10.9, "path": "eu", "n": 12, "tx": 1, "rx": 9,
         "snr": 41.0, "pwr": 37.0, "km": 1200.0},
        {"band": "40m", "loc": "JO59", "lat": 59.5, "lon": 10.9, "path": "nvis", "n": 4, "tx": 1, "rx": 3,
         "snr": 30.0, "pwr": 30.0, "km": 250.0},
    ]
    hrs = {str(int((last - timedelta(hours=k)).timestamp())): groups for k in range(6)}
    out = php({"mode": "run", "dsn": f"sqlite:{db}", "data": str(data),
               "runs": [{"now": int(NOW.timestamp()), "sources": {"wspr": hrs}}]})
    counts = out["counts"]
    by = {}
    for c in counts:
        key = (c["path"], c["band"], int(c["lead_h"]))
        by[key] = by.get(key, 0) + int(c["n"])
    # Ledetid 0: alle seks timene; 1 t: fem; 3 t: tre. 12 og 24 t er ikke gjort opp ennå.
    assert by[("eu", "20m", 0)] == 6 and by[("eu", "20m", 1)] == 5 and by[("eu", "20m", 3)] == 3
    assert ("eu", "20m", 12) not in by
    # Hørt i Europa men ikke på DX: DX teller som stengt (12 spotter er nok aktivitet).
    assert by[("dx", "20m", 0)] == 6 and all(int(c["r_meas"]) == 0 for c in counts if c["path"] == "dx")
    # Nær-avstanden sier stillhet ingenting om, og 40 m har for få spotter til at stillhet teller.
    assert ("nvis", "20m", 0) not in by and ("eu", "40m", 0) not in by
    assert by[("nvis", "40m", 0)] == 6
    # Prognosene som ikke er gjort opp ennå, venter (6, 12 og 24 timer fram).
    assert out["pred"] > 0

    cal = json.loads((data / "calib" / "calibration.json").read_text())
    conf = cal["conf"]
    assert conf["leads"] == list(model.CONF_LEADS) and conf["outcomes"] == sum(by.values())
    assert conf["n"]["eu"]["20m"][0] == 6
    # Tynne data: tabellen ligger mellom startverdien og det som er observert.
    r_meas = 2  # 41 dB-Hz
    for c in counts:
        if c["path"] == "eu" and c["band"] == "20m" and int(c["lead_h"]) == 0:
            rp, kpc = int(c["r_pred"]), int(c["kpc"])
    d = conf["p"]["eu"]["20m"][0][kpc][rp]
    prior = model.confidence_prior(0, kpc, rp)
    assert abs(sum(d) - 1) < 0.01 and d[r_meas] > prior[r_meas]
    # Bånd uten data får startverdien.
    assert all(abs(a - b) < 0.001 for a, b in zip(conf["p"]["eu"]["80m"][2][0][1], model.confidence_prior(3, 0, 1)))
    acc = json.loads((data / "calib" / "accuracy.json").read_text())
    assert {x["lead_h"] for x in acc["by_lead"]} == {0, 1, 3}
    # Modellen leser tabellen.
    fc = model.apply_confidence(hours(), cal)
    assert fc[0]["paths"]["eu"]["bands"]["20m"]["p"] is not None

    # Neste time: prognosene fra før gjøres opp (ingen dobbelttelling av timene som er gjort).
    nxt = NOW + timedelta(hours=1)
    h2 = {str(int((nxt.replace(minute=0) - timedelta(hours=1)).timestamp())): groups}
    out2 = php({"mode": "run", "dsn": f"sqlite:{db}", "data": str(data),
                "runs": [{"now": int(nxt.timestamp()), "sources": {"wspr": h2}}]})
    by2 = {}
    for c in out2["counts"]:
        key = (c["path"], c["band"], int(c["lead_h"]))
        by2[key] = by2.get(key, 0) + int(c["n"])
    assert by2[("eu", "20m", 0)] == 7 and by2[("eu", "20m", 1)] == 6 and by2[("eu", "20m", 6)] == 1
