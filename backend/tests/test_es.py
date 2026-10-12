"""Sporadisk E fra ferske spotter: midtpunkter, celler og virkning i prognosen."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest

from radiovaer import es, model

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 10, 12, 12, 5, tzinfo=timezone.utc)


def cells():
    return es.cells(json.loads((FIXTURES / "wspr_es.json").read_text()))


def test_midpoint_is_halfway_along_great_circle():
    lat, lon = es.midpoint(59.9, 10.7, 48.1, 11.6)
    a = model.distance_km(59.9, 10.7, lat, lon)
    b = model.distance_km(48.1, 11.6, lat, lon)
    assert a == pytest.approx(b, abs=1) and a == pytest.approx(model.distance_km(59.9, 10.7, 48.1, 11.6) / 2, abs=1)
    assert es.midpoint(10, 170, 10, -170)[1] == pytest.approx(180, abs=0.01) or \
        es.midpoint(10, 170, 10, -170)[1] == pytest.approx(-180, abs=0.01)


def test_cells_group_midpoints_per_band():
    cs = cells()
    assert [(c["band"], c["n"]) for c in cs] == [("6m", 1), ("10m", 2)]  # 20 m er ikke med
    ten = cs[1]
    assert ten["time"] == "2026-10-12T11:52:00Z" and 53 < ten["lat"] < 55


def test_fetch_es_asks_for_last_hour():
    seen = []

    def handler(request):
        seen.append(unquote(str(request.url)))
        return httpx.Response(200, json=json.loads((FIXTURES / "wspr_es.json").read_text()))

    out = es.fetch_es(httpx.Client(transport=httpx.MockTransport(handler)), NOW)
    assert "time >= '2026-10-12 11:05:00'" in seen[0] and "band IN (24,28,50)" in seen[0]
    assert out["window_min"] == 60 and len(out["cells"]) == 2


def test_observed_es_opens_eu_path_for_a_while():
    cs = cells()
    t = datetime(2026, 10, 12, 12, tzinfo=timezone.utc)
    # Oslo: 10 m-midtpunktet over Danmark/Nord-Tyskland ligger nær et refleksjonspunkt.
    assert model.es_observed(59.9, 10.7, t, 28.5, cs) == 2
    assert model.es_observed(59.9, 10.7, t + timedelta(hours=1), 28.5, cs) == 1
    assert model.es_observed(59.9, 10.7, t + timedelta(hours=3), 28.5, cs) == 0
    assert model.es_observed(59.9, 10.7, t, 50.2, cs) == 0  # 10 m-spotter sier ikke noe om 6 m
    # 6 m sett mellom Madrid og London åpner også 10 m for Madrid.
    assert model.es_observed(40.4, -3.7, t, 28.5, cs) == 2 and model.es_observed(40.4, -3.7, t, 50.2, cs) == 2
    assert model.es_observed(35, 140, t, 28.5, cs) == 0


def test_forecast_uses_observed_es_only_for_eu():
    start = datetime(2026, 10, 12, 12, tzinfo=timezone.utc)
    base = model.forecast(59.9, 10.7, start, 3, 70, lambda _t: 2, events={"xray": None, "protons": None})
    with_es = model.forecast(59.9, 10.7, start, 3, 70, lambda _t: 2,
                             events={"xray": None, "protons": None, "es": cells()})
    eu0 = with_es[0]["paths"]["eu"]["bands"]
    assert eu0["10m"]["rating"] >= 2 and eu0["12m"]["rating"] >= 2
    assert with_es[0]["paths"]["dx"] == base[0]["paths"]["dx"]
    assert with_es[0]["paths"]["nvis"] == base[0]["paths"]["nvis"]
    assert with_es[2]["paths"]["eu"] == base[2]["paths"]["eu"]
    if base[0]["paths"]["eu"]["muf"] < 28.5:
        assert eu0["10m"]["es"] is True
