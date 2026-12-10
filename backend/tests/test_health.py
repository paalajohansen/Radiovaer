"""Helsesjekken (api/v1/health.php) lest fra status.json, kalibreringen og VOACAP-tabellene."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="trenger php")


def health(site: Path, now: int, rqso: dict | None = None) -> dict:
    fn = "null" if rqso is None else f"fn($n) => json_decode('{json.dumps(rqso)}', true)"
    code = f'require "{ROOT}/frontend/api/v1/health.php"; echo json_encode(health("{site}", {now}, {fn}));'
    out = subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def make_site(tmp_path: Path, now: int, state: str = "ok", finished_ago: int = 600) -> Path:
    s = tmp_path / "site"
    (s / "data" / "calib").mkdir(parents=True)
    (s / "data" / "voacap").mkdir()
    (s / "api" / "v1").mkdir(parents=True)
    t = now - finished_ago
    steps = {k: {"ok": True, "at": iso(t), "seconds": 3.0, "message": None}
             for k in ("fetch", "validate", "publish", "voacap", "api_build")}
    if state == "warning":
        steps["validate"] = {"ok": False, "at": iso(t), "seconds": 1.0, "message": "RuntimeError: wspr.live nede"}
    (s / "data" / "status.json").write_text(json.dumps({
        "started_at": iso(t - 150), "finished_at": iso(t), "seconds": 150.0, "state": state,
        "message": "feilet: validate" if state == "warning" else None, "steps": steps,
        "sources": {"noaa": {"ok": True, "message": None}, "wspr": {"ok": True, "message": None},
                    "spots": {"ok": False, "message": "Fikk ikke hentet RBN/DX-cluster: tidsavbrudd"}},
        "last_ok": {"fetch": iso(t), "validate": iso(t - 7200)}, "history": []}))
    for f in (s / "data" / "indices.json", s / "api" / "v1" / "index.json"):
        f.write_text("{}")
        os.utime(f, (t, t))
    gm = time.gmtime(now)
    (s / "data" / "voacap" / "meta.json").write_text(json.dumps(
        {"generated_at": iso(now - 86400), "year": gm.tm_year, "month": gm.tm_mon, "ssn": 70}))
    (s / "data" / "calib" / "calibration.json").write_text(json.dumps({"generated_at": iso(now - 3600), "groups": 100}))
    (s / "data" / "calib" / "last_run.json").write_text(json.dumps(
        {"time": iso(now - 1200), "ok": True, "via": "forecast", "message": "logget 1 timer", "last_ok": iso(now - 1200)}))
    return s


def by_id(h: dict) -> dict:
    return {c["id"]: c for c in h["checks"]}


def test_healthy_but_one_source_missing(tmp_path):
    now = int(time.time())
    h = health(make_site(tmp_path, now), now, {"db_ok": True, "reports_24h": 4, "accepted_24h": 4, "failed_24h": 0,
                                               "last_received": iso(now - 300)})
    c = by_id(h)
    assert c["job"]["status"] == "ok" and "10 min" in c["job"]["message"]
    assert all(c[f"step.{k}"]["status"] == "ok" for k in ("fetch", "validate", "publish", "voacap", "api_build"))
    assert c["sources"]["status"] == "warning" and "RBN/DX-cluster" in c["sources"]["message"]
    assert c["fresh.data"]["status"] == c["fresh.api"]["status"] == c["voacap"]["status"] == c["calib"]["status"] == "ok"
    assert c["ringqso"]["status"] == "ok" and "4 rapporter" in c["ringqso"]["message"]
    assert h["status"] == "warning" and h["job"]["state"] == "ok"


def test_failed_step_and_stale_job(tmp_path):
    now = int(time.time())
    h = health(make_site(tmp_path, now, "warning"), now)
    c = by_id(h)
    assert c["job"]["status"] == "warning"
    assert c["step.validate"]["status"] == "warning" and "wspr.live nede" in c["step.validate"]["message"]
    assert "ringqso" not in c  # uten databaseoppsett

    # Tre timer uten kjøring: cron står.
    h = health(make_site(tmp_path / "b", now, finished_ago=3 * 3600 + 600), now)
    c = by_id(h)
    assert h["status"] == "error" and c["job"]["status"] == "error" and "cron" in c["job"]["message"]
    assert c["fresh.data"]["status"] == "error"


def test_hung_job_old_voacap_and_failed_calib(tmp_path):
    now = int(time.time())
    s = make_site(tmp_path, now)
    st = json.loads((s / "data" / "status.json").read_text())
    st.update(state="running", started_at=iso(now - 3600), finished_at=None, steps={})
    (s / "data" / "status.json").write_text(json.dumps(st))
    (s / "data" / "voacap" / "meta.json").write_text(json.dumps({"year": 2020, "month": 1, "ssn": 10}))
    (s / "data" / "calib" / "last_run.json").write_text(json.dumps(
        {"time": iso(now - 600), "ok": False, "via": "cron", "message": "Databasefeil (SQLSTATE 2002)"}))
    c = by_id(health(s, now, {"db_ok": False}))
    assert c["job"]["status"] == "error" and "aldri ferdig" in c["job"]["message"]
    assert not any(k.startswith("step.") for k in c)  # kjøringen er ikke ferdig
    assert c["voacap"]["status"] == "warning"
    assert c["calib"]["status"] == "warning" and "SQLSTATE 2002" in c["calib"]["message"] and "fra cron" in c["calib"]["message"]
    assert c["ringqso"]["status"] == "warning"


def test_no_status_file(tmp_path):
    s = tmp_path / "tom"
    (s / "data").mkdir(parents=True)
    h = health(s, int(time.time()))
    assert h["status"] == "error" and by_id(h)["job"]["status"] == "error" and h["job"] is None


def test_calib_status_hides_db_details(tmp_path):
    (tmp_path / "calib").mkdir()
    code = (f'require "{ROOT}/frontend/api/v1/lib/calib.php"; use Radiovaer as M; '
            f'$e = new PDOException("SQLSTATE[HY000] [1045] Access denied for user \'hemmelig\'@\'db.example\'"); '
            f'M\\calib_status_write("{tmp_path}", 1765400000, false, M\\calib_public_error($e), "cron"); '
            f'M\\calib_status_write("{tmp_path}", 1765400100, false, M\\calib_public_error(new RuntimeException("x \'a\'@\'b\' y")), "cron");')
    subprocess.run(["php", "-r", code], check=True)
    run = json.loads((tmp_path / "calib" / "last_run.json").read_text())
    assert run["ok"] is False and run["via"] == "cron" and "'a'" not in run["message"] and run["last_ok"] is None
    code = (f'require "{ROOT}/frontend/api/v1/lib/calib.php"; use Radiovaer as M; '
            f'$e = new PDOException("Access denied for user \'hemmelig\'"); echo M\\calib_public_error($e);')
    out = subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True).stdout
    assert "hemmelig" not in out and "Databasefeil" in out
