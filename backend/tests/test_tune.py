"""Selvjusteringen av sjansen for QSO mot ringqso (lib/tune.php), etterjusteringen som bare trekker ned
(rel_recal), og rimelighetssjekken på rundgang med årsak (lib/sanity.php)."""

from __future__ import annotations

import json
import math
import random
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "frontend" / "api" / "v1" / "lib"
pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="trenger php")

# Etterjustering lært av «gikk båndet et sted i klassen»: løfter lave prosenter kraftig.
LIFT = [[2, 80], [30, 90], [60, 96], [95, 99]]
CAL = {"recal": {"version": 2, "maps": {"rel": {"eu": [LIFT, LIFT]}}, "maps_band": {}}}


def php(code: str, stdin: str = "") -> object:
    out = subprocess.run(["php", "-r", f'require "{LIB}/tune.php"; require_once "{LIB}/sanity.php"; use Radiovaer as M; ' + code],
                         input=stdin, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_recal_only_pulls_down():
    # Også en lagret "full" (valgt av selvjusteringen 27. des.) leses som "cap": 4 % blir ikke 80 %.
    code = ('$cal = json_decode(stream_get_contents(STDIN), true); $o = [];'
            'foreach ([[], ["recal" => "full"], ["recal" => "none"], (object)[]] as $p) { M\\rel_tune($p);'
            ' $o[] = [M\\rel_recal($cal, "eu", 0.0, 4, "20m"), M\\rel_recal($cal, "eu", 0.0, 99, "20m")]; }'
            'echo json_encode($o);')
    cap, full, none, empty = php(code, json.dumps(CAL))
    assert cap == full == none == empty == [4, 99]
    low = {**CAL, "recal": {**CAL["recal"], "maps": {"rel": {"eu": [[[2, 1], [95, 60]], [[2, 1], [95, 60]]]}}}}
    got = php('$cal = json_decode(stream_get_contents(STDIN), true); M\\rel_tune([]); $a = M\\rel_recal($cal, "eu", 0.0, 90, "20m");'
              ' M\\rel_tune(["recal" => "none"]); echo json_encode([$a, M\\rel_recal($cal, "eu", 0.0, 90, "20m")]);', json.dumps(low))
    assert got[0] < 90 and got[1] == 90


def test_tune_params_are_clamped_and_reset():
    got = php('M\\rel_tune(["snr_sigma" => 100, "muf_sigma" => 0.2, "recal" => "tull", "rel_weight" => 2]); $a = M\\rel_tune();'
              ' M\\rel_tune([]); echo json_encode([$a, M\\rel_tune(), M\\rel_weight(["recal" => ["rel_weight" => 0.25]])]);')
    a, reset, w = got
    assert a["snr_sigma"] == 20.0 and a["muf_sigma"] == 0.2 and a["recal"] == "cap" and a["rel_weight"] == 1.0
    assert reset == {"snr_sigma": 8.0, "muf_sigma": 0.12, "recal": "cap"} and w == 0.25


def _rows(n_groups: int, sigma: float, reports: int = 4, seed: int = 1) -> list[dict]:
    """Grupper på 40 m SSB, 1000 km, godt under MUF, der det som faktisk ble hørt følger SNR med σ = sigma."""
    rnd = random.Random(seed)
    rows = []
    for k in range(n_groups):
        snr = rnd.uniform(15, 60)
        p = 0.5 * (1 + math.erf((snr - 37) / sigma / math.sqrt(2)))
        h = sum(rnd.random() < p for _ in range(reports))
        rows.append({"ts": 1766000000 + 3600 * k, "band": "40m", "path": "eu", "mode": "ssb", "km": 1000, "n": reports, "h": h,
                     "snr_model": snr, "snr_off": 0.0, "muf": 14.0, "lat": 60.0, "lon": 10.0, "kp": 2.0})
    return rows


def tune(rows: list[dict]) -> dict:
    return php('echo json_encode(M\\tune_compute(json_decode(stream_get_contents(STDIN), true), null, 1767000000));', json.dumps(rows))


def test_waits_for_enough_reports():
    t = tune(_rows(20, 8.0))
    assert t["reports"] == 80 and t["params"] == {} and "Venter" in t["status"]


def test_learns_physical_model_when_reports_say_so():
    # Rapportene følger SNR alene, med større spredning enn standarden: historikken skal veie mindre
    # og σ for SNR bli større, og Brier-scoren bedre enn med standardverdiene.
    t = tune(_rows(600, 14.0))
    assert t["reports"] == 2400 and t["params"]
    assert t["brier"][0] < t["brier_default"][0] - 0.002
    assert t["params"].get("snr_sigma", 8.0) > 8.0 or "rel_weight" in t["params"]
    assert all(b < d for b, d in zip(t["brier"], t["brier_default"]))   # bedre i begge halvdelene


def test_noise_does_not_move_defaults():
    # Få rapporter per gruppe og ingen sammenheng med SNR: ingen verdi er tydelig bedre i begge halvdelene,
    # eller den som er det, flytter bare vekten. Uansett skal recal ikke bli «full» av støy.
    rows = _rows(120, 8.0, reports=2, seed=7)
    for r in rows:
        r["h"] = 1
    t = tune(rows)
    assert t["params"].get("recal", "cap") in ("cap", "none")
    assert all(x["value"] != "full" for x in t.get("tried", []) if x["param"] == "recal")


def _part(place: str, time: str, finding: dict) -> dict:
    return {"time": time, "total": 1, "errors": 0, "seconds": 1.0, "complete": True,
            "checked": {"places": [place], "forecasts": 10, "azimuths": [0], "km": [500], "modes": ["ft8"], "hours": 6},
            "all": [finding]}


def _finding(place: str, score: float, cause: str) -> dict:
    return {"rule": "over_muf", "name": "x", "severity": "error" if score >= 60 else "warning", "band": "20m", "km": 500,
            "km_range": [500, 500], "class": "eu", "text": f"{place} {score}", "basis": ["modell"], "cases": 2, "places": [place],
            "modes": ["ft8"], "azimuths": [0], "from": ["2026-12-27T07:00:00Z", "2026-12-27T08:00:00Z"],
            "example": {"place": place}, "score": score, "cause": cause, "causes": {cause: 2}, "cause_text": "t"}


def test_sanity_rotation_merges_latest_per_place(tmp_path):
    code = ('$d = "' + str(tmp_path) + '"; foreach (json_decode(stream_get_contents(STDIN), true) as $doc) M\\sanity_write($d, $doc);'
            'echo file_get_contents("$d/sanity.json");')
    docs = [_part("Oslo", "2026-12-27T06:07:00Z", _finding("Oslo", 90, "recal")),
            _part("Bergen", "2026-12-27T07:07:00Z", _finding("Bergen", 40, "history")),
            _part("Oslo", "2026-12-27T08:07:00Z", _finding("Oslo", 50, "recal"))]   # erstatter Oslo fra 06:07
    s = php(code, json.dumps(docs))
    assert [p["places"] for p in s["parts"]] == [["Bergen"], ["Oslo"]]
    assert s["total"] == 1 and len(s["findings"]) == 1
    f = s["findings"][0]
    assert f["cases"] == 4 and sorted(f["places"]) == ["Bergen", "Oslo"] and f["score"] == 50 and f["severity"] == "warning"
    assert f["causes"] == {"recal": 2, "history": 2}
    assert s["complete"] is False and s["run"]["places"] == ["Oslo"] and len(s["history"]) == 3
    assert s["by_cause"] and s["causes"]["recal"] == "etterjusteringen"


def test_sanity_cause_names_recal_and_history():
    code = ('echo json_encode([M\\sanity_cause(["rel" => 85, "rel_basis" => ["rel_model" => 4, "main" => "muf", "muf" => 1, "snr" => 90,'
            ' "luf" => null, "history" => 90, "w_history" => 0.5]]),'
            ' M\\sanity_cause(["rel" => 60, "rel_basis" => ["rel_model" => 60, "main" => "snr", "muf" => 100, "snr" => 10, "luf" => null,'
            ' "history" => 95, "w_history" => 0.5]]),'
            ' M\\sanity_cause(["rel" => 5, "rel_basis" => ["rel_model" => 5, "main" => "muf", "muf" => 3, "snr" => 90, "luf" => null,'
            ' "history" => 20, "w_history" => 0.5]])]);')
    recal, hist, muf = php(code)
    assert recal[0] == "recal" and "4 til 85" in recal[1]
    assert hist[0] == "history" and muf[0] == "muf"
