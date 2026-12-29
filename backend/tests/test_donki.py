"""CME-er på vei fra NASA DONKI (donki.py) og hvordan de hever Kp (model.kp_with_cme)."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from radiovaer import donki, model

NOW = datetime(2026, 12, 29, 8, 0, tzinfo=timezone.utc)
MODEL_JS = Path(__file__).resolve().parents[2] / "frontend" / "model.js"
PHP_RUNNER = Path(__file__).parent / "php" / "run_cme.php"


def _z(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%MZ")  # DONKI skriver tider uten sekunder


def sim(sid, done_h, cme="2026-12-28T02:00:00-CME-001", eta_h=20.0, kp=(5, 6, 7), gb=False, speed=900.0):
    """En WSA-ENLIL-kjøring i DONKIs format, med tider i timer fra NOW."""
    return {
        "simulationID": f"WSA-ENLIL/{sid}/-1", "modelCompletionTime": _z(NOW + timedelta(hours=done_h)),
        "au": 2.0,
        "cmeInputs": [{"cmeStartTime": _z(NOW - timedelta(hours=30)), "latitude": 5.0, "longitude": -10.0,
                       "speed": speed, "halfAngle": 35.0, "isMostAccurate": True, "ipsList": [], "CMEID": cme}],
        "estimatedShockArrivalTime": _z(NOW + timedelta(hours=eta_h)) if eta_h is not None else None,
        "estimatedDuration": 20.5, "rmin_re": 6.1,
        "kp_18": None, "kp_90": kp[0], "kp_135": kp[1], "kp_180": kp[2],
        "isEarthGB": gb, "isEarthMinorImpact": False, "impactList": [], "link": f"https://ccmc.gsfc.nasa.gov/DONKI/view/WSA-ENLIL/{sid}/-1",
    }


def test_latest_run_per_cme_wins():
    old = sim(1, -20, eta_h=30, kp=(4, 4, 5))
    new = sim(2, -5, eta_h=20)
    other = sim(3, -10, cme="2026-12-27T10:00:00-CME-001", eta_h=None)  # bommer på jorda
    out = donki.summarize([new, old, other], [], NOW)
    assert [a["simulation"] for a in out["arrivals"]] == ["WSA-ENLIL/2/-1"]
    a = out["arrivals"][0]
    assert a["eta"] == "2026-12-30T04:00:00Z" and a["observed"] is None
    assert a["kp"] == 6 and (a["kp_90"], a["kp_180"]) == (5, 7) and a["speed"] == 900


def test_newer_run_saying_miss_removes_arrival():
    out = donki.summarize([sim(1, -20, eta_h=10), sim(2, -2, eta_h=None)], [], NOW)
    assert out["arrivals"] == []


def test_observed_shock_by_link_or_time_and_old_arrivals_dropped():
    s = sim(1, -10, eta_h=-3)
    ips = [{"activityID": "2026-12-29T06:30:00-IPS-001", "location": "Earth", "eventTime": _z(NOW - timedelta(hours=1.5)),
            "linkedEvents": [{"activityID": "2026-12-28T02:00:00-CME-001"}]},
           {"activityID": "x", "location": "STEREO A", "eventTime": _z(NOW - timedelta(hours=2))}]
    a = donki.summarize([s], ips, NOW)["arrivals"][0]
    assert a["observed"] == "2026-12-29T06:30:00Z"
    # uten lenke: nærmeste sjokk innen 18 timer
    ips[0]["linkedEvents"] = []
    assert donki.summarize([s], ips, NOW)["arrivals"][0]["observed"] == "2026-12-29T06:30:00Z"
    # for gammel ankomst tas ikke med
    assert donki.summarize([sim(1, -60, eta_h=-40)], [], NOW)["arrivals"] == []


def test_missing_kp_falls_back_by_glancing():
    a = donki.summarize([sim(1, -5, kp=(None, None, None), gb=True)], [], NOW)["arrivals"][0]
    assert a["kp"] == donki.KP_GLANCING and a["glancing"] is True
    a = donki.summarize([sim(1, -5, kp=(None, None, 7))], [], NOW)["arrivals"][0]
    assert a["kp"] == 7


def test_fetch_uses_both_endpoints():
    def handler(req: httpx.Request):
        if req.url.path.endswith("WSAEnlilSimulations"):
            assert req.url.params["startDate"] == "2026-12-22"
            return httpx.Response(200, json=[sim(1, -5)])
        assert req.url.params["location"] == "Earth"
        return httpx.Response(200, content=b"")  # DONKI svarer tomt når det ikke er noe
    out = donki.fetch_cme(httpx.Client(transport=httpx.MockTransport(handler)), NOW)
    assert len(out["arrivals"]) == 1 and out["shocks"] == []


def _cme(eta_h=10.0, kp=7.0, observed_h=None):
    return {"arrivals": [{"eta": (NOW + timedelta(hours=eta_h)).strftime("%Y-%m-%dT%H:%M:%SZ"), "kp": kp,
                          "observed": (NOW + timedelta(hours=observed_h)).strftime("%Y-%m-%dT%H:%M:%SZ")
                          if observed_h is not None else None}]}


def test_kp_with_cme_ramps_holds_and_decays():
    kp = model.kp_with_cme(lambda _t: 2.0, _cme(), NOW)
    at = lambda h: kp(NOW + timedelta(hours=h))  # noqa: E731
    assert at(0) == 2.0 and at(10 - model.CME_ERR_H) == 2.0
    assert at(10 + (model.CME_RESPONSE_H - model.CME_ERR_H) / 2) == pytest.approx(4.5, abs=0.01)  # halvveis
    assert at(10 + model.CME_RESPONSE_H) == 7.0 and at(10 + model.CME_RESPONSE_H + model.CME_HOLD_H - 0.1) == 7.0
    end = 10 + model.CME_RESPONSE_H + model.CME_HOLD_H
    assert at(end + model.CME_TAU_H) == pytest.approx(2 + 5 / math.e, abs=0.01)


def test_kp_with_cme_never_lowers_and_drops_missed_cme():
    assert model.kp_with_cme(lambda _t: 8.0, _cme(), NOW)(NOW + timedelta(hours=12)) == 8.0
    base = lambda _t: 2.0  # noqa: E731
    assert model.kp_with_cme(base, None, NOW) is base
    assert model.kp_with_cme(base, {"arrivals": []}, NOW) is base
    # ventet for 13 timer siden, intet sjokk målt: bom
    missed = model.kp_with_cme(base, _cme(eta_h=-13), NOW)
    assert all(missed(NOW + timedelta(hours=h)) == 2.0 for h in range(-2, 12))
    # målt for 3 timer siden: stormen pågår
    seen = model.kp_with_cme(base, _cme(eta_h=-13, observed_h=-3), NOW)
    assert seen(NOW) == 7.0


def test_measured_kp_now_wins_over_cme():
    kp = model.kp_with_estimate(model.kp_with_cme(lambda _t: 2.0, _cme(eta_h=1), NOW),
                                {"time": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "kp": 2.3})
    assert kp(NOW) == 2.3 and kp(NOW + timedelta(hours=3)) == 7.0


def _times():
    return [NOW + timedelta(minutes=m) for m in range(-60, 48 * 60, 47)]


def test_js_matches_python():
    cme = {"arrivals": _cme()["arrivals"] + _cme(eta_h=-5, kp=5.33, observed_h=-2)["arrivals"]}
    times = _times()
    script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const f = m.kpWithCme(() => 2.67, {json.dumps(cme)}, {int(NOW.timestamp() * 1000)});
process.stdout.write(JSON.stringify({json.dumps([int(t.timestamp() * 1000) for t in times])}.map(f)));
"""
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    py = model.kp_with_cme(lambda _t: 2.67, cme, NOW)
    assert out == [py(t) for t in times]


@pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")
def test_php_matches_python():
    cme = {"arrivals": _cme()["arrivals"] + _cme(eta_h=-5, kp=5.33, observed_h=-2)["arrivals"]}
    times = _times()
    job = {"cme": cme, "now": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "kp": 2.67,
           "times": [t.strftime("%Y-%m-%dT%H:%M:%SZ") for t in times]}
    res = subprocess.run(["php", str(PHP_RUNNER)], input=json.dumps(job), capture_output=True, text=True, check=True)
    py = model.kp_with_cme(lambda _t: 2.67, cme, NOW)
    assert json.loads(res.stdout)["kp"] == [py(t) for t in times]
