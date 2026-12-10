"""Stemmer prosentene? Etterjusteringen (recal_pct i model.py, model.js og model.php) og
sjekken på serveren (frontend/api/v1/lib/verify.php)."""

from __future__ import annotations

import copy
import json
import subprocess
from datetime import datetime, timedelta

from radiovaer import model
from tests.test_calib import NOW, _site
from tests.test_confidence import MODEL_JS, _cases, hours, js_apply, needs_php, php

KNOTS = [[12.0, 8.0], [40.0, 30.0], [80.0, 55.0], [95.0, 70.0]]
CAL = {"recal": {"version": 2,
                 "maps": {"open": {"eu": [KNOTS, []], "nvis": [[], KNOTS]},
                          "exact": {"eu": [[[30.0, 40.0], [70.0, 45.0]], []]},
                          "rel": {"dx": [KNOTS, KNOTS]}},
                 "maps_band": {"open": {"nvis": {"80m": [[[10.0, 80.0], [90.0, 95.0]], []]}}}}}


def js_recal(cases):
    script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const job = JSON.parse(require("fs").readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(job.map(c => m.recalPct(job.cal || null, c[0], c[1], c[2], c[3], c[4]))));
"""
    res = subprocess.run(["node", "-e", script.replace("job.map", "job.cases.map")],
                         input=json.dumps({"cal": CAL, "cases": cases}), capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


CASES = [("open", "eu", 0, x) for x in (0, 5, 12, 26, 40, 60, 80, 90, 95, 100)] + [
    ("open", "eu", 6, 80), ("open", "nvis", 6, 80), ("open", "nvis", 1, 80), ("open", "dx", 0, 80),
    ("exact", "eu", 2, 50), ("rel", "dx", 12, 3), ("nope", "eu", 0, 33),
    ("open", "nvis", 0, 50, "80m"), ("open", "nvis", 6, 80, "80m"), ("open", "nvis", 6, 80, "20m")]


def test_recal_interpolates_and_leaves_unknown_alone():
    got = {c: model.recal_pct(CAL, *c) for c in CASES}
    assert got[("open", "eu", 0, 80)] == 55 and got[("open", "eu", 0, 60)] == 43  # 30 + 25·20/40 = 42,5
    assert got[("open", "eu", 0, 0)] == 1 and got[("open", "eu", 0, 100)] == 75  # flat forskyvning utenfor, 1–99
    assert got[("open", "eu", 6, 80)] == 80 and got[("open", "nvis", 1, 80)] == 80  # ingen tabell for gruppen
    assert got[("open", "nvis", 6, 80)] == 55 and got[("open", "dx", 0, 80)] == 80
    assert got[("nope", "eu", 0, 33)] == 33 and model.recal_pct(None, "open", "eu", 0, 33) == 33
    # Per bånd først: 80 m på kort hold har sin egen tabell; uten tabell for gruppen eller båndet gjelder avstanden.
    assert got[("open", "nvis", 0, 50, "80m")] == 88 and got[("open", "nvis", 6, 80, "80m")] == 55  # tom gruppe: avstanden
    assert got[("open", "nvis", 6, 80, "20m")] == 55
    # Versjon 1 (alle bånd slått sammen) brukes ikke.
    old = copy.deepcopy(CAL)
    del old["recal"]["version"]
    assert model.recal_pct(old, "open", "eu", 0, 80) == 80
    assert js_recal(CASES) == [got[c] for c in CASES]


@needs_php
def test_recal_php_matches_python():
    for c in CASES:
        job = {"mode": "recal", "cal": CAL, "kind": c[0], "cls": c[1], "ahead": c[2], "x": c[3], "band": c[4] if len(c) > 4 else None}
        assert php(job) == model.recal_pct(CAL, *c)


def test_apply_confidence_uses_recal_and_stays_consistent():
    base = model.apply_confidence(hours())
    fc = model.apply_confidence(hours(), CAL)
    moved = 0
    for h0, h in zip(base, fc):
        for pid, pd in h["paths"].items():
            for b, c in pd["bands"].items():
                c0 = h0["paths"][pid]["bands"][b]
                if c["rating"] == 0:
                    assert c["p"] + c["p_open"] == 100 or c["p_open"] == c0["p_open"]
                else:
                    assert c["p"] <= c["p_open"]
                moved += c["p_open"] != c0["p_open"]
                if pid == "dx":
                    assert c == c0  # ingen tabell for DX
    assert moved > 0


def _with_recal(cases):
    out = []
    for fc, cal, obs, ot, tc in cases:
        cal = copy.deepcopy(cal) or {}
        cal["recal"] = CAL["recal"]
        out.append((fc, cal, obs, ot, tc))
    return out


def test_js_matches_python_with_recal():
    for fc, cal, obs, ot, tc in _with_recal(_cases()):
        t = datetime.fromisoformat(ot.replace("Z", "+00:00")) if ot else None
        py = model.apply_confidence(copy.deepcopy(fc), cal, obs, t, tc)
        js = js_apply(copy.deepcopy(fc), cal, obs, int(t.timestamp() * 1000) if t else None, tc)
        assert js == json.loads(json.dumps(py))


@needs_php
def test_php_matches_python_with_recal():
    for fc, cal, obs, ot, tc in _with_recal(_cases()):
        t = datetime.fromisoformat(ot.replace("Z", "+00:00")) if ot else None
        py = model.apply_confidence(copy.deepcopy(fc), cal, obs, t, tc)
        job = {"mode": "apply", "hours": copy.deepcopy(fc), "cal": cal, "obs": obs, "target_class": tc}
        if ot:
            job["obs_time"] = ot
        assert php(job) == json.loads(json.dumps(py))


# ---------- Serveren ----------

GROUPS = [
    {"band": "20m", "loc": "JO59", "lat": 59.5, "lon": 10.9, "path": "eu", "n": 12, "tx": 1, "rx": 9,
     "snr": 41.0, "pwr": 37.0, "km": 1200.0},
    {"band": "40m", "loc": "JO59", "lat": 59.5, "lon": 10.9, "path": "nvis", "n": 4, "tx": 1, "rx": 3,
     "snr": 30.0, "pwr": 30.0, "km": 250.0},
]


@needs_php
def test_server_logs_percentages_and_counts_them(tmp_path):
    data = _site(tmp_path)
    db = tmp_path / "calib.sqlite"
    last = NOW.replace(minute=0) - timedelta(hours=1)
    hrs = {str(int((last - timedelta(hours=k)).timestamp())): GROUPS for k in range(6)}
    # Spotter timen før: 20 m åpent mot Europa rundt senderen (som wspr_cells).
    cell = {"band": "20m", "lat": 59.6, "lon": 10.5, "act": 8, "eu": [6, 20.0]}
    cells = {str(int((last - timedelta(hours=k)).timestamp())): [cell] for k in range(6)}
    out = php({"mode": "run", "dsn": f"sqlite:{db}", "data": str(data), "cells": cells,
               "runs": [{"now": int(NOW.timestamp()), "sources": {"wspr": hrs}}]})
    assert out["pending"] and all(p and len(p.split(",")) == 10 for p in out["pending"])
    probs = out["probs"]
    kinds = {p["kind"] for p in probs}
    assert {"open", "open_raw", "exact", "exact_raw", "rel", "relw0", "relw100"} <= kinds
    n_open = sum(int(p["n"]) for p in probs if p["kind"] == "open")
    n_counts = sum(int(c["n"]) for c in out["counts"])
    assert n_open == n_counts  # hver prognose som ble gjort opp, er talt én gang per slag
    # Det samme per bånd (conf_probb), som etterjusteringen lages av.
    assert sum(int(p["n"]) for p in out["probsb"] if p["kind"] == "open") == n_open
    assert {p["band"] for p in out["probsb"]} <= {b.name for b in model.BANDS}
    for p in probs:
        assert 0 <= int(p["h"]) <= int(p["n"]) and 0 <= int(p["bin"]) < 20
        assert int(p["bin"]) * 5 <= float(p["sp"]) / int(p["n"]) < int(p["bin"]) * 5 + 5 + 1e-9
    # 20 m mot Europa ble hørt hver time: treff for «går» på alle.
    eu = [p for p in probs if p["kind"] == "open" and p["path"] == "eu"]
    assert eu and all(int(p["h"]) == int(p["n"]) for p in eu)
    acc = json.loads((data / "calib" / "accuracy.json").read_text())
    rel = acc["reliability"]
    assert rel["kinds"]["open"]["all"]["n"] == n_open and rel["kinds"]["open"]["all"]["bins"]
    cal = json.loads((data / "calib" / "calibration.json").read_text())
    # For lite data ennå: ingen etterjustering, vekten fra før.
    assert cal["recal"]["maps"] == {} and cal["recal"]["rel_weight"] == 0.5
    assert cal["recal"]["version"] == 2 and cal["recal"]["maps_band"] == {}


def _rows(day, kind, path, lg, x, n, hits, band="20m"):
    return [day, kind, path, band, lg, x // 5, n, hits, float(x * n), float(x * x * n), float(x * hits)]


@needs_php
def test_recal_learns_from_overconfident_forecasts(tmp_path):
    now = int(NOW.timestamp())
    day = now - now % 86400
    rows = []
    # Europa, 0–3 t: 80 % slo bare til halvparten av gangene; 20 % stemte.
    rows += [_rows(day, "open_raw", "eu", 0, 82, 400, 200), _rows(day, "open_raw", "eu", 0, 22, 400, 88)]
    rows += [_rows(day, "open", "eu", 0, 82, 400, 200), _rows(day, "open", "eu", 0, 22, 400, 88)]
    # Vekter i rel: 25 % på historikken treffer best.
    for w, (x_hi, x_lo) in {0: (95, 5), 25: (70, 20), 50: (60, 40), 75: (55, 45), 100: (50, 50)}.items():
        rows += [_rows(day, f"relw{w}", "dx", 1, x_hi, 300, 210), _rows(day, f"relw{w}", "dx", 1, x_lo, 300, 60)]
    out = php({"mode": "verify", "dsn": f"sqlite:{tmp_path / 'v.sqlite'}", "now": now, "rows": rows})
    recal = out["recal"]
    knots = recal["maps"]["open"]["eu"][0]
    assert recal["maps"]["open"]["eu"][1] == []  # ingen data for 6–24 t
    ys = [k[1] for k in knots]
    assert ys == sorted(ys)
    cal = {"recal": recal}
    hi = model.recal_pct(cal, "open", "eu", 0, 82)
    assert 50 <= hi <= 56  # trukket nesten helt ned til 50 % (30 «riktige» av 430)
    assert abs(model.recal_pct(cal, "open", "eu", 0, 22) - 22) <= 1
    # Nær og DX har ingen egne data: de får snittet for alle avstandene (her bare Europa, litt mer
    # trukket mot «prosenten stemmer»).
    assert hi <= model.recal_pct(cal, "open", "dx", 0, 82) <= hi + 4
    assert recal["rel_weight"] == 0.25 and recal["maps"]["rel"]["dx"][1]
    rep = out["report"]
    o = rep["kinds"]["open"]["all"]
    assert o["n"] == 800 and o["observed"] == 36.0 and o["cal_error"] == 16.0
    assert abs(o["brier"] - (400 * (0.82 ** 2 * 0.5 + 0.18 ** 2 * 0.5) + 400 * (0.22 ** 2 * 0.78 + 0.78 ** 2 * 0.22)) / 800) < 1e-3
    assert [w["weight"] for w in rep["rel_weights"]] == [0, 0.25, 0.5, 0.75, 1]
    assert min(rep["rel_weights"], key=lambda w: w["brier"])["weight"] == 0.25


@needs_php
def test_recal_per_band_keeps_80m_apart_from_20m(tmp_path):
    """Kort hold 10.12.2026: 20 m (alltid stengt) og 80 m (nesten alltid åpent) fikk samme
    etterjustering, så 50–70 % på 80 m ble gjort om til 27 %. Per bånd holdes de fra hverandre."""
    now = int(NOW.timestamp())
    day = now - now % 86400
    rows = []
    for x in (45, 55, 65):
        rows.append(_rows(day, "open_raw", "nvis", 0, x, 300, 0, "20m"))
        rows.append(_rows(day, "open_raw", "nvis", 0, x, 300, 295, "80m"))
    out = php({"mode": "verify", "dsn": f"sqlite:{tmp_path / 'b.sqlite'}", "now": now, "rows": rows})
    cal = {"recal": out["recal"]}
    assert out["recal"]["version"] == 2
    assert model.recal_pct(cal, "open", "nvis", 0, 55, "80m") >= 90
    assert model.recal_pct(cal, "open", "nvis", 0, 55, "20m") <= 10
    # Uten bånd: snittet for avstanden, som før.
    assert 35 <= model.recal_pct(cal, "open", "nvis", 0, 55) <= 65
