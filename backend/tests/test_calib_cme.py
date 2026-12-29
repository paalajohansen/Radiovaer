"""Læring av ENLIL-anslagene mot målt Kp (calib_cme.php) og bruken i timesjobben (donki.apply_calib)."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from radiovaer import donki, model

PHP_RUNNER = Path(__file__).parent / "php" / "run_calib_cme.php"
T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)


def _z(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def arrival(cme: str, eta: datetime, kp: float, observed: datetime | None = None) -> dict:
    return {"cmes": [cme], "eta": _z(eta), "observed": _z(observed) if observed else None, "kp": kp,
            "kp_90": kp - 1, "kp_135": kp, "kp_180": kp + 1, "glancing": False, "speed": 800,
            "simulation": "WSA-ENLIL/1/-1", "model_time": _z(eta - timedelta(days=2)), "start": _z(eta - timedelta(days=3))}


def snapshot(now: datetime, arrivals: list, kp_blocks: dict) -> list:
    series = [{"time": _z(t), "kp": k, "observed": True} for t, k in kp_blocks.items() if t <= now]
    return [int(now.timestamp()), {"cme": {"arrivals": arrivals}, "kp_series": series,
                                   "gfz": {"kp": [{"time": _z(t), "kp": k, "status": "pre"} for t, k in kp_blocks.items() if t <= now]}}]


def run(job: dict) -> dict:
    res = subprocess.run(["php", str(PHP_RUNNER)], input=json.dumps(job), capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


@pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")
def test_learns_hit_rate_and_kp_bias():
    # To CME-er: den ene traff 4 timer for sent og ga Kp 7 der ENLIL sa 5; den andre uteble.
    eta1, eta2 = T0 + timedelta(days=2), T0 + timedelta(days=10)
    hit = eta1 + timedelta(hours=4)
    kp = {T0 + timedelta(hours=3 * i): 2.0 for i in range(8 * 14)}
    for h in (6, 9, 12):
        kp[T0 + timedelta(days=2, hours=h)] = 7.0
    snaps = [snapshot(T0 + timedelta(days=1), [arrival("A", eta1, 5.0)], kp),
             snapshot(hit + timedelta(hours=2), [arrival("A", eta1, 5.0, hit)], kp),
             snapshot(T0 + timedelta(days=9), [arrival("B", eta2, 6.0)], kp),
             snapshot(T0 + timedelta(days=11), [arrival("B", eta2, 6.0)], kp)]
    out = run({"snapshots": snaps, "now": int((T0 + timedelta(days=13)).timestamp())})
    cal = out["cal"]
    assert cal["n"] == 2 and cal["n_hit"] == 1
    # (1 + 0.7·4) / (2 + 4) med vekt ≈ 1
    assert cal["p_hit"] == pytest.approx(3.8 / 6, abs=0.01)
    assert cal["kp_bias"] == pytest.approx(2.0 / 5, abs=0.02)  # (7 − 5) / (1 + 4), litt under med aldersvekten
    assert cal["timing_mean_h"] == 4.0
    ev = {e["cmes"][0]: e for e in cal["events"]}
    assert ev["A"]["kp_measured"] == 7.0 and ev["A"]["error_h"] == 4.0 and ev["A"]["lead_h"] == 24.0
    assert ev["B"]["observed"] is None and ev["B"]["kp_measured"] == 2.0


@pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")
def test_unsettled_arrivals_are_not_counted():
    eta = T0 + timedelta(days=2)
    out = run({"snapshots": [snapshot(T0, [arrival("A", eta, 5.0)], {})], "now": int((eta + timedelta(hours=10)).timestamp())})
    assert out["cal"]["n"] == 0 and out["cal"]["p_hit"] == 0.7 and out["cal"]["kp_bias"] == 0.0


def test_apply_calib_adjusts_kp_and_dampens_until_observed():
    now = T0
    cme = {"arrivals": [arrival("A", now + timedelta(hours=10), 6.0)]}
    out = donki.apply_calib(cme, {"p_hit": 0.5, "kp_bias": -1.0, "n": 3, "n_hit": 1, "generated_at": _z(now)})
    a = out["arrivals"][0]
    assert a["kp"] == 5.0 and a["kp_raw"] == 6.0 and a["p"] == 0.5
    assert out["calib"]["p_hit"] == 0.5
    # en gang til (timesjobben skriver indices.json flere ganger): ingen dobbel justering
    assert donki.apply_calib(out, {"p_hit": 0.5, "kp_bias": -1.0})["arrivals"][0]["kp"] == 5.0
    kp = model.kp_with_cme(lambda _t: 2.0, out, now)
    assert kp(now + timedelta(hours=12)) == 3.5  # 2 + 0.5·(5 − 2)
    a["observed"] = _z(now + timedelta(hours=11))
    assert model.kp_with_cme(lambda _t: 2.0, out, now)(now + timedelta(hours=13)) == 5.0
    assert donki.apply_calib(cme, None) is cme


@pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")
def test_retracted_prediction_is_not_counted():
    eta = T0 + timedelta(days=3)
    snaps = [snapshot(T0, [arrival("A", eta, 5.0)], {}), snapshot(T0 + timedelta(days=1), [], {})]
    assert run({"snapshots": snaps, "now": int((eta + timedelta(days=3)).timestamp())})["cal"]["n"] == 0
    # DONKI svarte ikke ("cme": null): anslaget beholdes
    down = [int((T0 + timedelta(days=1)).timestamp()), {"cme": None}]
    out = run({"snapshots": [snaps[0], down], "now": int((eta + timedelta(days=3)).timestamp())})
    assert out["cal"]["n"] == 1
