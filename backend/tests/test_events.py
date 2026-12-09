"""Røntgenutbrudd, protonhendelser og estimert Kp: lesing og virkning i prognosen."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from radiovaer import events, model

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 10, 12, 12, 0, 30, tzinfo=timezone.utc)


def load(name):
    return json.loads((FIXTURES / name).read_text())


def test_parse_xray_uses_long_band_and_tracks_hourly_peak():
    x = events.parse_xray(load("goes_xrays.json"), NOW)
    assert x["flux"] == 1.2e-5 and x["peak_1h"] == 2.4e-5
    assert x["time"] == "2026-10-12T12:00:00Z"


def test_parse_protons_picks_10_mev_channel():
    p = events.parse_protons(load("goes_protons.json"), NOW)
    assert p["flux"] == 35.0 + 115 / 10


def test_parse_kp_1m_reads_estimated_kp_without_timezone():
    k = events.parse_kp_1m(load("kp_1m.json"), NOW)
    assert k == {"time": "2026-10-12T12:00:00Z", "kp": 5.33}


def test_stale_data_is_ignored():
    assert events.parse_xray(load("goes_xrays.json"), NOW + timedelta(hours=3)) is None


def test_fetch_events_survives_failing_source():
    def handler(request):
        if "xrays" in request.url.path:
            return httpx.Response(500)
        name = "goes_protons.json" if "protons" in request.url.path else "kp_1m.json"
        return httpx.Response(200, json=load(name))

    ev = events.fetch_events(httpx.Client(transport=httpx.MockTransport(handler)), NOW)
    assert ev["xray"] is None and ev["protons"]["flux"] > 10 and ev["kp_estimate"]["kp"] == 5.33
    assert len(ev["errors"]) == 1


def test_flare_absorbs_low_bands_on_day_side_only():
    noon = datetime(2026, 10, 12, 11, tzinfo=timezone.utc)  # midt på dagen i Oslo
    quiet = model.forecast(59.91, 10.75, noon, 4, 130, lambda _t: 2)
    flare = model.forecast(59.91, 10.75, noon, 4, 130, lambda _t: 2, events={"xray": 1e-4})  # X1
    q, f = quiet[0]["paths"]["eu"], flare[0]["paths"]["eu"]
    assert f["bands"]["40m"]["rating"] < q["bands"]["40m"]["rating"]
    assert q["bands"]["60m"]["rating"] > 0 and f["bands"]["60m"]["rating"] == 0
    assert f["luf"] > q["luf"]
    # Utbruddet klinger av: etter tre timer er det under M1 og tilbake til normalen.
    assert flare[3]["paths"]["eu"] == quiet[3]["paths"]["eu"]
    # Om natta er D-laget over Oslo borte; bare DX-retninger mot dagsiden merker utbruddet,
    # og det står i `absorb` uten å flytte ratingen (som følger medianretningen).
    night = datetime(2026, 10, 12, 0, tzinfo=timezone.utc)
    n = model.forecast(59.91, 10.75, night, 1, 130, lambda _t: 2, events={"xray": 1e-4})[0]["paths"]
    n0 = model.forecast(59.91, 10.75, night, 1, 130, lambda _t: 2)[0]["paths"]
    for pid in n:
        assert n[pid]["bands"] == n0[pid]["bands"] and n[pid]["luf"] == n0[pid]["luf"]
    assert "flare" in n["dx"]["absorb"]["cause"] and "absorb" not in n["nvis"]


def test_small_flares_and_background_protons_change_nothing():
    t = datetime(2026, 10, 12, 11, tzinfo=timezone.utc)
    base = model.forecast(69.65, 18.96, t, 2, 130, lambda _t: 2)
    assert model.forecast(69.65, 18.96, t, 2, 130, lambda _t: 2, events={"xray": 5e-6, "protons": 2.0}) == base


def test_proton_event_hits_polar_cap_but_not_southern_norway_when_quiet():
    t = datetime(2026, 10, 12, 11, tzinfo=timezone.utc)
    ev = {"protons": 100.0}  # S2
    tromso = model.forecast(69.65, 18.96, t, 1, 130, lambda _t: 1, events=ev)[0]["paths"]["nvis"]
    tromso_quiet = model.forecast(69.65, 18.96, t, 1, 130, lambda _t: 1)[0]["paths"]["nvis"]
    assert tromso_quiet["bands"]["80m"]["rating"] > 0 and tromso["bands"]["80m"]["rating"] == 0
    # Oslo ligger sør for polkalotten: nær-avstanden står, og baner sørover er urørt,
    # men banene nordover går gjennom kalotten, og det står i `absorb`.
    oslo = model.forecast(59.91, 10.75, t, 1, 130, lambda _t: 1, events=ev)[0]["paths"]
    oslo_quiet = model.forecast(59.91, 10.75, t, 1, 130, lambda _t: 1)[0]["paths"]
    assert oslo["nvis"] == oslo_quiet["nvis"]
    for pid in ("eu", "dx"):
        k = oslo[pid]["absorb"]["k"]
        assert oslo[pid]["absorb"]["cause"] == ["pca"] and k[0] > 500 and max(k[3:6]) == 0, pid  # nord, sør
    # Under en kraftig storm kryper polkalotten sørover.
    assert model.pca_cutoff(8) < model.pca_cutoff(1) - 8


def test_kp_estimate_replaces_block_value_near_measurement():
    at = model.kp_with_estimate(lambda _t: 2.0, {"time": "2026-10-12T12:00:00Z", "kp": 5.33})
    assert at(datetime(2026, 10, 12, 13, tzinfo=timezone.utc)) == 5.33
    assert at(datetime(2026, 10, 12, 15, tzinfo=timezone.utc)) == 2.0
    assert model.kp_with_estimate(lambda _t: 2.0, None)(NOW) == 2.0


def test_static_build_includes_events(tmp_path, monkeypatch):
    from radiovaer import static_build
    from radiovaer.swpc import SwpcClient
    from tests.test_swpc_api import mock_client

    monkeypatch.setattr(static_build, "SwpcClient", lambda: SwpcClient(mock_client()))
    monkeypatch.setattr(static_build, "fetch_raw", lambda: [])
    monkeypatch.setattr(static_build, "fetch_events", lambda: {
        "xray": {"time": "t", "flux": 2e-5, "peak_1h": 3e-5}, "protons": None,
        "kp_estimate": {"time": "2026-10-12T12:00:00Z", "kp": 4.33}, "errors": ["protons: nede"]})
    assert static_build.main(["x", str(tmp_path)]) == 0
    data = json.loads((tmp_path / "indices.json").read_text())
    assert data["xray"]["flux"] == 2e-5 and data["protons"] is None
    assert data["kp_now"] == 4.33 and "protons: nede" in data["errors"]
    assert data["source"] == "swpc"
