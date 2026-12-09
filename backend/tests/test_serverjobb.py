"""Timesjobben på serveren: arbeidsmappe, utlegging i data/, lese-API og VOACAP-forespørsel."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from radiovaer import api_build, serverjobb, static_build, validate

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
