"""Sporadisk E fra ferske spotter: midtpunkter, celler og virkning i prognosen."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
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
    assert all(c["src"] == "wspr" for c in cs)
    ten = cs[1]
    assert ten["time"] == "2026-10-12T11:52:00Z" and 53 < ten["lat"] < 55


def test_fetch_es_asks_for_last_hour():
    seen = []

    def handler(request):
        seen.append(unquote(str(request.url)))
        return httpx.Response(200, json=json.loads((FIXTURES / "wspr_es.json").read_text()))

    out = es.fetch_es(httpx.Client(transport=httpx.MockTransport(handler)), NOW)
    assert "time >= '2026-10-12 11:05:00'" in seen[0] and "band IN (18,21,24,28,50)" in seen[0] and "BETWEEN 500 AND 2300" in seen[0]
    assert out["window_min"] == 60 and len(out["cells"]) == 2


def _eu_prob(lat, lon, t, f, cells=None, sondes=None):
    pts = model.control_points(lat, lon, "eu")
    clim = model.es_climate(lat, lon, t, f)
    return model.es_prob(pts, t, f, model.ES_EU_KM, clim, cells, sondes)


def test_climate_follows_season_time_of_day_and_frequency():
    june_noon = datetime(2026, 6, 20, 10, tzinfo=timezone.utc)
    assert model.es_climate(59.9, 10.7, june_noon, 28.5) > 0.4
    assert model.es_climate(59.9, 10.7, june_noon, 50.2) < model.es_climate(59.9, 10.7, june_noon, 28.5)
    assert model.es_climate(59.9, 10.7, datetime(2026, 6, 20, 1, tzinfo=timezone.utc), 28.5) < 0.12
    assert model.es_climate(59.9, 10.7, datetime(2026, 10, 12, 10, tzinfo=timezone.utc), 28.5) < 0.05
    # Sørlige halvkule har sommer i desember.
    assert model.es_climate(-33.9, 151.2, datetime(2026, 12, 20, 1, tzinfo=timezone.utc), 28.5) > 0.4
    assert model.es_climate(59.9, 10.7, june_noon, 5.36) == 0 and model.es_climate(59.9, 10.7, june_noon, 18.1) > 0.4


def test_obliquity_grows_with_distance():
    assert model.es_obliquity(500) == pytest.approx(2.5, abs=0.1)
    assert model.es_obliquity(2000) == pytest.approx(5.5, abs=0.1)


def test_observed_es_raises_chance_for_a_while():
    cs = cells()
    t = datetime(2026, 10, 12, 12, tzinfo=timezone.utc)
    # Oslo: 10 m-midtpunktet over Danmark/Nord-Tyskland ligger nær et refleksjonspunkt (2 stasjoner, 8 min gamle).
    now = _eu_prob(59.9, 10.7, t, 28.5, cs)
    assert 0.6 < now < 0.75 and model.es_rating(now) == 2
    later = _eu_prob(59.9, 10.7, t + timedelta(hours=1), 28.5, cs)
    assert model.es_rating(later) == 1
    t5 = t + timedelta(hours=5)
    assert _eu_prob(59.9, 10.7, t5, 28.5, cs) == pytest.approx(model.es_climate(59.9, 10.7, t5, 28.5))
    # 10 m-spotter sier bare litt om 6 m.
    assert model.es_rating(_eu_prob(59.9, 10.7, t, 50.2, cs)) == 0
    # 6 m sett mellom Madrid og London åpner også 10 m for Madrid.
    assert model.es_rating(_eu_prob(40.4, -3.7, t, 28.5, cs)) == 1 and model.es_rating(_eu_prob(40.4, -3.7, t, 50.2, cs)) == 1
    assert _eu_prob(35, 140, t, 28.5, cs) == pytest.approx(model.es_climate(35, 140, t, 28.5))


def test_ionosonde_foes_opens_or_closes():
    t = datetime(2026, 6, 20, 15, tzinfo=timezone.utc)
    clim = model.es_climate(59.9, 10.7, t, 50.2)
    # Juliusruh ligger nær refleksjonspunktet sørøst for Oslo.
    near = {"code": "JR055", "lat": 54.6, "lon": 13.4, "time": "2026-06-20T14:55:00Z"}
    strong = _eu_prob(59.9, 10.7, t, 50.2, sondes=[{**near, "foes": 11.0}])  # 11 × 4,8 ≈ 53 MHz
    assert strong > 0.75 and model.es_rating(strong) == 2
    patchy = _eu_prob(59.9, 10.7, t, 50.2, sondes=[{**near, "foes": 9.0}])  # ≈ 43 MHz: 86 % av 6 m
    assert 0.4 < patchy < 0.6 and patchy < strong
    weak = _eu_prob(59.9, 10.7, t, 50.2, sondes=[{**near, "foes": 3.0}])
    assert weak < clim * 0.4
    # Ingen foEs (ikke tolket) sier ingenting; det gjør heller ikke en ionosonde langt unna.
    assert _eu_prob(59.9, 10.7, t, 50.2, sondes=[{**near, "foes": None}]) == pytest.approx(clim)
    assert _eu_prob(59.9, 10.7, t, 50.2, sondes=[{**near, "lat": 37.0, "lon": -6.0, "foes": 11.0}]) == pytest.approx(clim)


def test_no_jump_at_the_edge_of_an_ionosonde_or_cell():
    # Rimelighetssjekken 2026-12-29: Tromsø 40 m 700 km 81 %, 800 km 1 %, fordi midtpunktet gikk fra
    # 356 til 406 km fra ionosonden i Tromsø (ES_SONDE_KM 400). Nå avtar vekten gradvis.
    t = datetime(2026, 12, 29, 3, tzinfo=timezone.utc)
    sonde = [{"code": "TR169", "lat": 69.6, "lon": 19.2, "foes": 4.0, "time": "2026-12-29T02:55:00Z"}]
    cell = [{"mhz": 18.1, "lat": 69.6, "lon": 19.2, "n": 4, "time": "2026-12-29T02:55:00Z"}]
    for ev, f, r in ((dict(sondes=sonde), 7.1, model.ES_SONDE_KM), (dict(cells=cell), 10.12, model.ES_RADIUS_KM)):
        ps = []
        for km in range(0, int(2 * r), 20):
            mid = model.destination(69.6, 19.2, 0, km)
            ps.append(model.es_prob([mid], t, f, 800, 0.01, ev.get("cells"), ev.get("sondes")))
        assert ps[0] > 0.6 and ps[-1] == pytest.approx(0.01)
        assert max(abs(a - b) for a, b in zip(ps, ps[1:])) < 0.06  # høyst 6 prosentpoeng per 20 km
    # foEs rett under eller over det båndet krever: heller ikke sprang i sjansen.
    qs = [model.es_prob([(69.6, 19.2)], t, 7.1, 800, 0.01, None, [{**sonde[0], "foes": fo / 100}]) for fo in range(100, 300, 5)]
    assert max(abs(a - b) for a, b in zip(qs, qs[1:])) < 0.1


def test_sondes_pick_newest_foes_also_without_fof2():
    now = datetime(2026, 6, 20, 15, tzinfo=timezone.utc)
    raw = [
        {"station": {"code": "JR055", "name": "Juliusruh", "latitude": "54.6", "longitude": "13.4"},
         "time": "2026-06-20T14:30:00", "cs": 80, "foes": 6.1, "fof2": 7.0},
        {"station": {"code": "JR055", "name": "Juliusruh", "latitude": "54.6", "longitude": "13.4"},
         "time": "2026-06-20T14:45:00", "cs": 80, "foes": 9.4, "fof2": None},
        {"station": {"code": "TR169", "name": "Tromsø", "latitude": "69.6", "longitude": "19.2"},
         "time": "2026-06-20T14:45:00", "cs": 80, "foes": None, "fof2": 5.0},
        {"station": {"code": "OLD01", "name": "Gammel", "latitude": "50", "longitude": "10"},
         "time": "2026-06-20T10:00:00", "cs": 80, "foes": 12.0},
        {"station": {"code": "BAD01", "name": "Dårlig", "latitude": "50", "longitude": "10"},
         "time": "2026-06-20T14:50:00", "cs": 10, "foes": 12.0},
    ]
    assert es.sondes(raw, now) == [{"code": "JR055", "name": "Juliusruh", "lat": 54.6, "lon": 13.4, "foes": 9.4,
                                    "time": "2026-06-20T14:45:00Z"}]


def test_link_cells_keep_short_skip_on_es_bands():
    links = [
        {"src": "rbn", "band": "10m", "a": [59.9, 10.7], "b": [48.1, 11.6], "n": 3, "snr": 40.0},  # ~1300 km
        {"src": "rbn", "band": "10m", "a": [59.9, 10.7], "b": [40.7, -74.0], "n": 1, "snr": 30.0},  # DX
        {"src": "dxc", "band": "6m", "a": [40.4, -3.7], "b": [51.5, -0.1], "n": 1, "snr": None},
        {"src": "rbn", "band": "20m", "a": [59.9, 10.7], "b": [48.1, 11.6], "n": 5, "snr": 30.0},
    ]
    cs = es.link_cells(links, "2026-06-20T14:50:00Z")
    assert [(c["src"], c["band"], c["n"]) for c in cs] == [("dxc", "6m", 1), ("rbn", "10m", 3)]
    assert all(c["time"] == "2026-06-20T14:50:00Z" for c in cs)
    out = es.add_sources(None, {"time": "2026-06-20T14:50:00Z", "links": links}, None,
                         datetime(2026, 6, 20, 15, tzinfo=timezone.utc))
    assert out["sources"] == {"dxc": 1, "rbn": 1} and len(out["cells"]) == 2 and out["sondes"] == []


def test_forecast_uses_observed_es_only_for_eu():
    start = datetime(2026, 10, 12, 12, tzinfo=timezone.utc)
    base = model.forecast(59.9, 10.7, start, 6, 70, lambda _t: 2, events={"xray": None, "protons": None})
    with_es = model.forecast(59.9, 10.7, start, 6, 70, lambda _t: 2,
                             events={"xray": None, "protons": None, "es": cells()})
    eu0 = with_es[0]["paths"]["eu"]["bands"]
    assert eu0["10m"]["rating"] >= 2 and eu0["12m"]["rating"] >= 2 and eu0["10m"]["es_p"] > 60
    assert base[0]["paths"]["eu"]["bands"]["10m"]["es_p"] < 5
    assert "es_p" not in eu0["60m"] and "es_p" not in with_es[0]["paths"]["dx"]["bands"]["10m"]
    assert with_es[0]["paths"]["dx"] == base[0]["paths"]["dx"]
    assert with_es[0]["paths"]["nvis"] == base[0]["paths"]["nvis"]
    assert with_es[5]["paths"]["eu"] == base[5]["paths"]["eu"]
    if base[0]["paths"]["eu"]["muf"] < 28.5:
        assert eu0["10m"]["es"] is True


def test_forecast_uses_ionosonde_foes():
    start = datetime(2026, 6, 20, 15, tzinfo=timezone.utc)
    sonde = {"code": "JR055", "lat": 54.6, "lon": 13.4, "foes": 11.0, "time": "2026-06-20T14:55:00Z"}
    fc = model.forecast(59.9, 10.7, start, 2, 70, lambda _t: 2,
                        events={"xray": None, "protons": None, "es_sondes": [sonde]})
    six = fc[0]["paths"]["eu"]["bands"]["6m"]
    assert six["rating"] == 2 and six["es"] is True and six["es_p"] > 75
    model.apply_confidence(fc)
    assert fc[0]["paths"]["eu"]["bands"]["6m"]["p_open"] == six["es_p"]


LINKS = [
    {"src": "rbn", "band": "10m", "a": [59.9, 10.7], "b": [48.1, 11.6], "n": 3, "snr": 40.0},
    {"src": "pskr", "band": "6m", "a": [59.9, 10.7], "b": [52.0, 4.0], "n": 2, "snr": 30.0},
    {"src": "pskr", "band": "17m", "a": [59.9, 10.7], "b": [45.0, 9.0], "n": 1, "snr": 20.0},
    {"src": "rbn", "band": "20m", "a": [59.9, 10.7], "b": [48.1, 11.6], "n": 5, "snr": 30.0},
]


@pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")
def test_php_es_matches_python():
    raw = json.loads((FIXTURES / "wspr_es.json").read_text())
    now = datetime(2026, 10, 12, 12, 5, tzinfo=timezone.utc)
    hourly = es.add_sources({"time": "2026-10-12T12:00:00Z", "window_min": 60, "source": "WSPR via wspr.live",
                             "cells": es.cells(raw), "sources": {"wspr": 2}, "sondes": []},
                            {"time": "2026-10-12T11:55:00Z", "links": LINKS[:1]},
                            [{"station": {"code": "JR055", "name": "Juliusruh", "latitude": "54.6", "longitude": "13.4"},
                              "time": "2026-10-12T11:30:00", "cs": 80, "foes": 6.0}], now)
    stations = [{"code": "JR055", "name": "Juliusruh", "lat": 54.6, "lon": 13.4, "time": "2026-10-12T12:00:00Z",
                 "fof2": 6.0, "foes": 8.2},
                {"code": "TR169", "name": "Tromsø", "lat": 69.6, "lon": 19.2, "time": "2026-10-12T12:00:00Z", "fof2": 4.0}]
    job = {"now": "2026-10-12T12:05:00Z", "raw": raw, "links": LINKS, "live": {"es": hourly},
           "sets": [{"time": "2026-10-12T12:00:00Z", "cells": [], "links": LINKS[1:]}], "stations": stations,
           "lat": 59.9, "lon": 10.7}
    res = subprocess.run(["php", str(Path(__file__).parent / "php" / "run_es.php")], input=json.dumps(job),
                         capture_output=True, text=True, check=True,
                         env={**os.environ, "RADIOVAER_NO_LIVE_WSPR": "1"})
    php = json.loads(res.stdout)
    assert php["query"] == es.query(now - timedelta(hours=1))
    assert php["wspr"] == es.cells(raw)
    assert php["links"] == es.link_cells(LINKS, "2026-10-12T12:05:00Z")
    assert php["cells"] == hourly["cells"] + es.link_cells(LINKS[1:], "2026-10-12T12:00:00Z")
    # Den ferske målingen fra Juliusruh erstatter timesjobbens.
    assert php["sondes"] == [{"code": "JR055", "name": "Juliusruh", "lat": 54.6, "lon": 13.4, "foes": 8.2,
                              "time": "2026-10-12T12:00:00Z"}]
    assert php["info"]["sondes"][0]["code"] == "JR055" and php["info"]["sondes"][0]["muf_es"] == pytest.approx(8.2 * model.es_obliquity(model.ES_EU_KM), abs=0.06)
    assert php["info"]["sources"]["pskr"]["cells"] == 2 and php["info"]["sources"]["rbn"]["from"] == "hourly"
