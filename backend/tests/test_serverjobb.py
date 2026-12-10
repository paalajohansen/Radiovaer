"""Timesjobben på serveren: arbeidsmappe, utlegging i data/, lese-API og VOACAP-forespørsel."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import os

import pytest

from radiovaer import api_build, serverjobb, static_build, validate, voacap

from .test_api_build import FIXTURES, INDICES, STATIONS


def site(tmp_path: Path) -> Path:
    s = tmp_path / "www" / "radiovaer"
    (s / "data" / "voacap").mkdir(parents=True)
    (s / "data" / "calib").mkdir()
    (s / "index.html").write_text("<html></html>")
    for lat in (55, 60):
        shutil.copy(FIXTURES / f"voacap_lat{lat}.json", s / "data" / "voacap" / f"lat{lat}.json")
    now = datetime.now(timezone.utc)
    (s / "data" / "voacap" / "meta.json").write_text(json.dumps(
        {"generated_at": "2026-10-01T00:00:00Z", "year": now.year, "month": now.month, "ssn": 90, "lats": [55, 60]}))
    (s / "data" / "calib" / "stations.json").write_text("{}")
    # Fra forrige time: en spotfil som ikke blir hentet nå, og WSPR-historikken.
    (s / "data" / "spots.json").write_text('{"gammel": true}')
    (s / "data" / "validation.json").write_text('{"gammel": true}')
    return s


def fake_static_build(calls):
    def main(argv):
        out, prev = Path(argv[1]), argv[2]
        calls.append(prev)
        assert (out / "voacap" / "meta.json").exists() and (out / "calib" / "stations.json").exists()
        (out / "indices.json").write_text(json.dumps(INDICES))
        (out / "ionosondes.json").write_text(json.dumps({"stations": STATIONS}))
        (out / "wspr.json").write_text('{"cells": []}')
        return 0
    return main


def test_run_publishes_data_and_api(tmp_path, monkeypatch):
    s = site(tmp_path)
    calls = []
    monkeypatch.setattr(static_build, "main", fake_static_build(calls))
    monkeypatch.setattr(validate, "run", lambda d, prev: (_ for _ in ()).throw(RuntimeError("wspr.live nede")))
    monkeypatch.setattr(api_build.build, "__defaults__", (None, [60], [10], 1))
    monkeypatch.setenv("RADIOVAER_JOBS", "2")
    monkeypatch.setenv("RADIOVAER_VOACAP", str(tmp_path / "ingen"))
    dispatched = []
    monkeypatch.setattr(serverjobb, "dispatch_voacap", lambda *a, **k: dispatched.append(a) or "ok")

    assert serverjobb.run(s, tmp_path / "work") == 0
    data = s / "data"
    assert calls == [str(data / "ionosonde_history.json")]
    assert json.loads((data / "indices.json").read_text())["sfi"] == 140
    assert (data / "wspr.json").exists()
    # Spotfila som ikke ble hentet, fjernes; WSPR-historikken beholdes når sjekken feiler.
    assert not (data / "spots.json").exists()
    assert json.loads((data / "validation.json").read_text()) == {"gammel": True}
    # Delte mapper er urørt (ikke erstattet av lenker eller slettet).
    assert (data / "voacap").is_dir() and not (data / "voacap").is_symlink() and (data / "calib" / "stations.json").exists()
    api = s / "api" / "v1"
    assert (api / "forecast" / "60_10.json").exists() and (api / "places" / "oslo.json").exists()
    assert json.loads((api / "index.json").read_text())["api_version"] == 1
    assert not list(s.rglob("*.tmp"))
    # SSN 90 og inneværende måned stemmer med meta.json: ingen ny VOACAP.
    assert dispatched == []


def test_noaa_down_keeps_everything(tmp_path, monkeypatch):
    s = site(tmp_path)
    monkeypatch.setattr(static_build, "main", lambda argv: 1)
    assert serverjobb.run(s, tmp_path / "work") == 1
    assert (s / "data" / "spots.json").exists() and not (s / "api").exists()


def test_voacap_wanted():
    now = datetime(2026, 12, 9, 21, tzinfo=timezone.utc)
    meta = {"year": 2026, "month": 12, "ssn": 90}
    assert serverjobb.voacap_wanted({"ssn": 91.4}, meta, now) is None
    assert serverjobb.voacap_wanted({"ssn": 93}, meta, now) == 95
    assert serverjobb.voacap_wanted({"ssn": 90}, {**meta, "month": 11}, now) == 90
    assert serverjobb.voacap_wanted({"ssn": 90}, None, now) == 90


class FakeClient:
    def __init__(self, status=204):
        self.status, self.calls = status, []

    def post(self, url, headers, json):
        self.calls.append((url, headers, json))
        return type("R", (), {"status_code": self.status, "text": "nei"})()


def test_dispatch_voacap_at_most_every_six_hours(tmp_path, monkeypatch):
    (tmp_path / "token").write_text("hemmelig\n")
    monkeypatch.setenv("RADIOVAER_GH_TOKEN_FILE", str(tmp_path / "token"))
    stamp, c = tmp_path / "stamp", FakeClient()
    assert "SSN 95" in serverjobb.dispatch_voacap(95, stamp, 1_000_000.0, c)
    url, headers, body = c.calls[0]
    assert url.endswith("/actions/workflows/voacap.yml/dispatches")
    assert headers["Authorization"] == "Bearer hemmelig" and body == {"ref": "main", "inputs": {"ssn": "95"}}
    assert "venter" in serverjobb.dispatch_voacap(95, stamp, 1_000_000.0 + 3600, c) and len(c.calls) == 1
    serverjobb.dispatch_voacap(95, stamp, 1_000_000.0 + 7 * 3600, c)
    assert len(c.calls) == 2
    # Feiler forespørselen, prøves det igjen neste time.
    bad = FakeClient(403)
    assert "403" in serverjobb.dispatch_voacap(95, tmp_path / "s2", 1.0, bad)
    assert not (tmp_path / "s2").exists()


def test_dispatch_without_token(tmp_path, monkeypatch):
    monkeypatch.setenv("RADIOVAER_GH_TOKEN_FILE", str(tmp_path / "mangler"))
    assert "fant ikke" in serverjobb.dispatch_voacap(95, tmp_path / "stamp", 1.0, FakeClient())


def test_voacap_wanted_with_code():
    now = datetime(2026, 12, 9, 21, tzinfo=timezone.utc)
    meta = {"year": 2026, "month": 12, "ssn": 90}
    # Tabeller fra GitHub har ikke fingeravtrykk: regnes på nytt én gang når serveren har voacapl.
    assert serverjobb.voacap_wanted({"ssn": 90}, meta, now, "abc") == 90
    assert serverjobb.voacap_wanted({"ssn": 90}, {**meta, "code": "abc"}, now, "abc") is None
    assert serverjobb.voacap_wanted({"ssn": 90}, {**meta, "code": "gml"}, now, "abc") == 90


def fake_pkg(tmp_path: Path) -> Path:
    pkg = tmp_path / "_jobb" / "voacap"
    (pkg / "itshfbc" / "run").mkdir(parents=True)
    (pkg / "voacapl").write_text("#!/bin/sh\n")
    os.chmod(pkg / "voacapl", 0o644)  # som etter en FTP-opplasting uten kjørbar-biten
    return pkg


def test_local_voacap_replaces_tables(tmp_path, monkeypatch):
    s = site(tmp_path)
    pkg = fake_pkg(tmp_path)
    calls = []

    def build(itshfbc, out, ssn, now, binary, workers):
        calls.append((itshfbc, ssn, binary, workers))
        assert itshfbc.is_dir() and not str(itshfbc).startswith(str(pkg))
        out.mkdir(parents=True)
        (out / "lat60.json").write_text("{}")
        (out / "meta.json").write_text("{}")
        return {"year": now.year, "month": now.month, "ssn": ssn, "lats": [60]}

    monkeypatch.setattr(voacap, "build", build)
    now = datetime(2026, 12, 9, 21, tzinfo=timezone.utc)
    msg = serverjobb.build_voacap(pkg, s / "data", tmp_path / "work", 95, now, 3)
    assert "SSN 95" in msg and len(calls) == 1 and calls[0][1:] == (95, str((pkg / "voacapl").resolve()), 3)
    assert os.access(pkg / "voacapl", os.X_OK)
    v = s / "data" / "voacap"
    assert sorted(p.name for p in v.iterdir()) == ["lat60.json", "meta.json"]
    meta = json.loads((v / "meta.json").read_text())
    assert meta["ssn"] == 95 and meta["code"] == serverjobb.voacap_code()
    assert not list((s / "data").glob(".voacap-*")) and not (tmp_path / "work" / "itshfbc").exists()


def test_failed_local_voacap_keeps_old_tables(tmp_path, monkeypatch):
    s = site(tmp_path)
    pkg = fake_pkg(tmp_path)
    monkeypatch.setattr(voacap, "build", lambda *a: (_ for _ in ()).throw(RuntimeError("voacapl krasjet")))
    with pytest.raises(RuntimeError):
        serverjobb.build_voacap(pkg, s / "data", tmp_path / "work", 95, datetime.now(timezone.utc), 2)
    assert (s / "data" / "voacap" / "lat60.json").exists()


@pytest.mark.skipif(not (Path(os.environ.get("VOACAP_PKG", "/nonexistent")) / "voacapl").exists(),
                    reason="trenger VOACAP_PKG med statisk voacapl + itshfbc/")
def test_real_static_voacapl_row(tmp_path):
    """Det statiske programmet (slik publiseringen pakker det) regner en ekte rad."""
    pkg = Path(os.environ["VOACAP_PKG"])
    itshfbc = tmp_path / "itshfbc"
    import shutil as sh
    sh.copytree(pkg / "itshfbc", itshfbc)
    row = voacap.compute_row(itshfbc, 60, 2026, 12, 90, str(pkg / "voacapl"))
    assert len(row["points"]) == len(voacap.LONS) and row["points"][0]["paths"]


def test_error_message_shows_cause():
    import subprocess
    try:
        subprocess.run(["sh", "-c", "echo feil fra voacapl >&2; exit 3"], check=True, capture_output=True)
    except subprocess.CalledProcessError as e:
        msg = serverjobb._err(e)
    assert "CalledProcessError" in msg and "feil fra voacapl" in msg and "subprocess.py" in msg
    try:
        raise MemoryError()
    except MemoryError as e:
        assert serverjobb._err(e).startswith("MemoryError: ")


def test_status_file_records_steps_and_sources(tmp_path, monkeypatch):
    s = site(tmp_path)

    def sb(argv):
        print("Fikk ikke hentet RBN/DX-cluster: tidsavbrudd", file=__import__("sys").stderr)
        return fake_static_build([])(argv)

    monkeypatch.setattr(static_build, "main", sb)
    monkeypatch.setattr(validate, "run", lambda d, prev: (_ for _ in ()).throw(RuntimeError("wspr.live nede")))
    monkeypatch.setattr(api_build.build, "__defaults__", (None, [60], [10], 1))
    monkeypatch.setenv("RADIOVAER_VOACAP", str(tmp_path / "ingen"))
    monkeypatch.setattr(serverjobb, "dispatch_voacap", lambda *a, **k: "ok")
    monkeypatch.setattr(serverjobb.Path, "home", classmethod(lambda cls: tmp_path))

    assert serverjobb.run(s, tmp_path / "work") == 0
    st = json.loads((s / "data" / "status.json").read_text())
    assert st["state"] == "warning" and st["finished_at"] and st["message"] == "feilet: validate"
    steps = st["steps"]
    assert steps["fetch"]["ok"] is True and "spots" in steps["fetch"]["message"]
    assert steps["validate"]["ok"] is False and "wspr.live nede" in steps["validate"]["message"]
    assert steps["publish"]["ok"] and steps["voacap"]["ok"] and steps["api_build"]["ok"]
    assert st["sources"]["wspr"] == {"ok": True, "message": None}
    assert st["sources"]["spots"]["ok"] is False and "tidsavbrudd" in st["sources"]["spots"]["message"]
    assert set(st["last_ok"]) == {"fetch", "publish", "voacap", "api_build"}
    assert st["history"] == [{"started_at": st["started_at"], "seconds": st["seconds"], "state": "warning",
                              "failed": ["validate"]}]
    # Ingen sti til hjemmemappa i den offentlige fila.
    assert str(tmp_path) not in (s / "data" / "status.json").read_text()

    # Neste time går alt bra: last_ok for WSPR-sjekken fylles inn, historikken vokser.
    monkeypatch.setattr(validate, "run", lambda d, prev: {"last": {"hour": "x", "all": {}}, "total": {"hours": 1, "all": {}}})
    assert serverjobb.run(s, tmp_path / "work") == 0
    st2 = json.loads((s / "data" / "status.json").read_text())
    assert st2["state"] == "ok" and "validate" in st2["last_ok"] and "job" in st2["last_ok"]
    assert [h["state"] for h in st2["history"]] == ["warning", "ok"]


def test_status_when_noaa_down_and_after_crash(tmp_path, monkeypatch):
    s = site(tmp_path)
    monkeypatch.setattr(static_build, "main", lambda argv: print("NOAA SWPC svarte ikke: 503", file=__import__("sys").stderr) or 1)
    assert serverjobb.run(s, tmp_path / "work") == 1
    st = json.loads((s / "data" / "status.json").read_text())
    assert st["state"] == "failed" and st["steps"]["fetch"]["ok"] is False and "503" in st["steps"]["fetch"]["message"]
    assert st["sources"]["noaa"]["ok"] is False and "503" in st["sources"]["noaa"]["message"]

    # Krasj midt i: main skriver "failed" og sender feilen videre til loggen.
    monkeypatch.setattr(static_build, "main", lambda argv: (_ for _ in ()).throw(MemoryError()))
    monkeypatch.setenv("RADIOVAER_WORK", str(tmp_path / "work"))
    with pytest.raises(MemoryError):
        serverjobb.main(["x", str(s)])
    st = json.loads((s / "data" / "status.json").read_text())
    assert st["state"] == "failed" and st["message"].startswith("stoppet: MemoryError")
    assert [h["state"] for h in st["history"]] == ["failed", "failed"]

    # En kjøring som ble drept (står som running), telles som avbrutt neste gang.
    st["state"] = "running"
    (s / "data" / "status.json").write_text(json.dumps(st))
    serverjobb.Status(s / "data" / "status.json", 0.0)
    st = json.loads((s / "data" / "status.json").read_text())
    assert [h["state"] for h in st["history"]][-1] == "aborted" and st["state"] == "running"
