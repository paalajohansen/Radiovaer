"""Rapportene fra ringqso over tid (lib/ringqso.php): som kilde i kalibreringen og treffsikkerhet."""

from __future__ import annotations

import json
import shutil
from datetime import timedelta

import pytest

from tests.test_calib import NOW, _site, php

pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")


def _report(t, to_loc, report, band="60m", loc="JO59jw", **kw):
    return {"loc": loc, "to_loc": to_loc, "band": band, "mode": "ssb", "noise": "S3", "report": report,
            "time": int(t.timestamp()), **kw}


def test_hour_groups_median_and_bound():
    rows = [
        {"band": "60m", "path": "nvis", "lat": 59.9, "lon": 10.7, "to_lat": 60.4, "to_lon": 5.3, "km": 300.0,
         "snr_ref": s, "bound": b, "call_rx": "LB7PJ", "call_tx": c, "loc": "JO59", "to_loc": "JP20", "mode": "ssb"}
        for s, b, c in ((60.0, 0, "A"), (70.0, 0, "B"), (80.0, 0, "C"), (40.0, 1, "D"))
    ] + [
        {"band": "80m", "path": "nvis", "lat": 59.9, "lon": 10.7, "to_lat": 60.4, "to_lon": 5.3, "km": 300.0,
         "snr_ref": s, "bound": 1, "call_rx": "LB7PJ", "call_tx": "E", "loc": "JO59", "to_loc": "JP20", "mode": "ssb"}
        for s in (30.0, 25.0)
    ]
    out = {g["band"]: g for g in php({"mode": "rqso_groups", "rows": rows})}
    g = out["60m"]
    assert g["n"] == 4 and g["h"] == 3 and g["snr"] == 70.0 and g["snr_norm"] == 70.0 and not g["silent"]
    assert g["pwr"] is None and g["path"] == "nvis" and g["tx"] == 4 and g["rx"] == 1
    # Ingen hørt: stille gruppe med den strammeste øvre grensen.
    s = out["80m"]
    assert s["silent"] and s["snr"] is None and s["snr_norm"] == 25.0 and s["h"] == 0


def test_run_uses_reports_for_calibration_and_accuracy(tmp_path):
    data = _site(tmp_path)
    db = tmp_path / "calib.sqlite"
    hour = NOW.replace(minute=0) - timedelta(hours=1)
    # 60 m-ringen: sterke signaler fra Oslo til Bergen, Flekkefjord, Hamar og Drangedal.
    reps = [_report(hour + timedelta(minutes=m), loc_to, rep)
            for m, loc_to, rep in ((1, "JP20lj", "59+20"), (3, "JO38", "59+10"), (8, "JP70ss", "59+10"), (12, "JO48", "59+15"))]
    reps.append(_report(hour + timedelta(minutes=20), "JP20lj", "0", band="20m"))  # ikke hørt på 20 m
    job = {"mode": "run", "dsn": f"sqlite:{db}", "data": str(data), "now": int(NOW.timestamp()),
           "sources": {"wspr": {}}, "rqso": reps, "force": True}
    out = php(job)
    rows = [r for r in out["rows"] if r["src"] == "rqso"]
    assert rows and {r["band"] for r in rows} == {"60m", "20m"}
    r60 = [r for r in rows if r["band"] == "60m"]
    assert all(r["path"] == "nvis" and r["pwr"] is None and r["snr_norm"] is not None for r in r60)
    silent = next(r for r in rows if r["band"] == "20m")
    assert silent["silent"] == 1 and silent["r_meas"] == 0 and silent["snr_norm"] is not None
    # Kalibreringen bruker rapportene (med vekt), og flytter 60 m på kort hold opp, men i små steg.
    cal = json.loads((data / "calib" / "calibration.json").read_text())
    assert cal["groups_rqso"] >= 2 and cal["rqso_weight"] == 2.0
    s60 = cal["summary"]["nvis"]["60m"]
    assert s60["weight"] > 0 and s60["target"] > 0
    assert 0 < s60["mean"] <= cal["max_step_db"] + (cal["fast_step_db"] - cal["max_step_db"]) + 1e-9
    # Treffsikkerheten mot ringqso: sjansen modellen ga og hvor mange som ble hørt.
    ev = out["rqso_eval"]
    assert ev and sum(e["n"] for e in ev) == 5 and sum(e["h"] for e in ev) == 4
    assert all(e["rel"] is None or 1 <= e["rel"] <= 99 for e in ev)
    acc = json.loads((data / "calib" / "accuracy.json").read_text())["rqso"]
    assert acc["all"]["reports"] == 5 and acc["all"]["heard"] == 4 and acc["all"]["observed"] == 80.0
    assert acc["days"] and acc["days"][0]["day"] == "2026-12-08" and acc["paths"]["nvis"]["60m"]["reports"] == 4
    assert sum(b["n"] for b in acc["all"]["bins"]) == 5
    # Samme time igjen: ingenting nytt å logge.
    again = php({**job, "rqso": [], "force": False, "now": int(NOW.timestamp()) + 300})
    assert "rqso" not in json.dumps([r for r in again["rows"] if r["ts"] > int(hour.timestamp())])


def test_late_reports_relog_the_hour(tmp_path):
    data = _site(tmp_path)
    db = tmp_path / "calib.sqlite"
    hour = NOW.replace(minute=0) - timedelta(hours=1)
    first = [_report(hour + timedelta(minutes=5), "JP20lj", "59+20")]
    job = {"mode": "run", "dsn": f"sqlite:{db}", "data": str(data), "now": int(NOW.timestamp()),
           "sources": {"wspr": {}}, "rqso": first}
    out = php(job)
    assert sum(e["n"] for e in out["rqso_eval"]) == 1
    # Fem timer senere kommer en rapport for samme time (ringqso sendte den sent): timen logges på nytt.
    late = NOW + timedelta(hours=5)
    out = php({**job, "now": int(late.timestamp()),
               "rqso": [_report(hour + timedelta(minutes=9), "JO48", "59+10", received=int(late.timestamp()))]})
    ev = [e for e in out["rqso_eval"] if e["ts"] == int(hour.timestamp())]
    assert sum(e["n"] for e in ev) == 2
