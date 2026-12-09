"""Lese-API-et: filene som skrives, formatet og at tallene er de samme som siden viser."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from radiovaer import api_build, model, validate

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 10, 11, 8, 30, tzinfo=timezone.utc)
INDICES = {
    "sfi": 140, "ssn": 90, "kp_now": 2.33, "source": "noaa", "fetched_at": "2026-10-11T08:20:00Z",
    "kp_series": [{"time": "2026-10-11T06:00:00Z", "kp": 2.67}, {"time": "2026-10-11T09:00:00Z", "kp": 3.33}],
    "xray": {"flux": 2e-5, "peak_1h": 3e-5}, "protons": None, "kp_estimate": None,
    "es": {"cells": [{"lat": 55.0, "lon": 15.0, "mhz": 28.1, "band": "10m", "n": 4, "time": "2026-10-11T08:10:00Z"}]},
}
STATIONS = [{"code": "JR055", "name": "Juliusruh", "lat": 54.6, "lon": 13.4, "time": "2026-10-11T08:15:00Z",
             "fof2": 8.1, "cs": 90}]


def data_dir(tmp_path: Path) -> Path:
    d = tmp_path / "data"
    v = d / "voacap"
    v.mkdir(parents=True)
    (d / "indices.json").write_text(json.dumps(INDICES))
    (d / "ionosondes.json").write_text(json.dumps({"stations": STATIONS}))
    for lat in (55, 60):
        shutil.copy(FIXTURES / f"voacap_lat{lat}.json", v / f"lat{lat}.json")
    (v / "meta.json").write_text(json.dumps({"generated_at": "2026-10-01T00:00:00Z", "year": 2026, "month": 10,
                                             "ssn": 75, "lats": [55, 60]}))
    return d


def build(tmp_path: Path) -> Path:
    out = tmp_path / "api"
    api_build.build(data_dir(tmp_path), out, now=NOW, lats=[55, 60], lons=[0, 10])
    return out


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_writes_index_spaceweather_grid_and_places(tmp_path):
    out = build(tmp_path)
    assert sorted(p.name for p in (out / "forecast").iterdir()) == ["55_0.json", "55_10.json", "60_0.json", "60_10.json"]
    assert len(list((out / "places").iterdir())) == len(api_build.PLACES)
    idx = read(out / "index.json")
    assert idx["api_version"] == 1 and idx["grid"]["url"] == "forecast/{lat}_{lon}.json"
    assert [b["name"] for b in idx["bands"]] == [b.name for b in model.BANDS]
    assert {"name": "Ålesund", "id": "alesund", "lat": 62.47, "lon": 6.15, "url": "places/alesund.json"} in idx["places"]
    sw = read(out / "spaceweather.json")
    assert sw["sfi"] == 140 and sw["kp_series"] == INDICES["kp_series"] and "es" not in sw


def test_forecast_matches_site_model(tmp_path):
    """Samme utregning som app.js: ionosondejustering per sti, VOACAP, hendelser og Es."""
    out = build(tmp_path)
    doc = read(out / "places" / "oslo.json")
    lat, lon = 59.91, 10.75
    assert doc["place"] == {"type": "place", "id": "oslo", "name": "Oslo", "lat": lat, "lon": lon, "locator": "JO59jv"}
    assert doc["bands"] == [b.name for b in model.BANDS] and doc["step_minutes"] in (30, 60)
    assert len(doc["forecast"]) == 48 * 60 // doc["step_minutes"]

    kp_at = validate.kp_function(INDICES)
    rows = validate.load_voacap_rows(data_dir(tmp_path / "x"))[0]
    nc = model.nowcast_paths(lat, lon, NOW, STATIONS, 140, kp_at)
    assert nc["nvis"]["stations"] and doc["model"]["ionosondes"] == ["JR055"]
    kw = {"step_minutes": doc["step_minutes"]} if doc["step_minutes"] != 60 else {}
    want = model.forecast(lat, lon, NOW, len(doc["forecast"]), 140, kp_at, {p: c["factor"] for p, c in nc.items()},
                          voacap=model.voacap_at(lat, lon, rows), voacap_sfi=model.sfi_from_ssn(75),
                          events={"xray": 2e-5, "protons": None, "es": INDICES["es"]["cells"]},
                          measured=[p for p, c in nc.items() if c["stations"]], **kw)
    model.apply_confidence(want)
    assert doc["model"]["confidence"] is None  # ingen historikk ennå: startverdiene
    for got, w in zip(doc["forecast"], want):
        assert got["time"] == w["time"] and got["fof2"] == w["fof2"]
        for pid, pd in w["paths"].items():
            assert got["paths"][pid]["confidence"] == [pd["bands"][b]["p"] for b in doc["bands"]]
            assert got["paths"][pid]["p_open"] == [pd["bands"][b]["p_open"] for b in doc["bands"]]
        for pid, pd in w["paths"].items():
            g = got["paths"][pid]
            assert (g["muf"], g["luf"]) == (pd["muf"], pd["luf"])
            assert g["ratings"] == [pd["bands"][b]["rating"] for b in doc["bands"]]
            assert g.get("es", []) == [b for b in doc["bands"] if pd["bands"][b]["es"]]
    assert any("es" in s["paths"]["eu"] for s in doc["forecast"])  # Es-cellen sør for Oslo slår inn


def test_grid_point_and_nearest():
    assert api_build.nearest_grid(59.91, 10.75) == (60, 10)
    assert api_build.nearest_grid(62.5, 5.0) == (65, 10)  # halve runder opp, som Math.round
    assert api_build.nearest_grid(-89, -178) == (-70, -180)
    assert api_build.nearest_grid(88, 176) == (80, -180)
    assert api_build.grid_key(-35, 150) == "-35_150"
    assert api_build.locator(59.91, 10.75) == "JO59jv"
    assert api_build.slug("København") == "kobenhavn" and api_build.slug("New York") == "new-york"


def test_voacap_rows_around_picks_neighbours():
    rows = [{"lat": lat} for lat in (-5, 0, 5, 10)]
    assert validate.voacap_rows_around(3, rows) == [{"lat": 0}, {"lat": 5}]
    assert validate.voacap_rows_around(5, rows) == [{"lat": 5}]
    assert validate.voacap_rows_around(-20, rows) == [{"lat": -5}]
    assert validate.voacap_rows_around(40, rows) == [{"lat": 10}]


def test_step_carries_grayline_only_when_present():
    from datetime import datetime, timezone
    from radiovaer import api_build
    t = datetime(2026, 12, 8, 7, 30, tzinfo=timezone.utc)
    gray, noon = model.forecast(59.91, 10.75, t, 9, 140, lambda _t: 2, step_minutes=30)[::8]
    s = api_build._step(gray)
    assert s["grayline"]["phase"] == "sunrise"
    assert s["paths"]["dx"]["grayline"] == ["40m", "60m", "80m", "160m"]
    assert "grayline" not in s["paths"]["nvis"]
    s = api_build._step(noon)
    assert "grayline" not in s and all("grayline" not in p for p in s["paths"].values())


def test_ovation_and_absorb_reach_the_api(tmp_path):
    from radiovaer import ovation
    from tests.test_aurora import noaa_ovation
    d = data_dir(tmp_path)
    (d / "ovation.json").write_text(json.dumps(ovation.parse(noaa_ovation(ring=(60, 72), pct=70,
                                                                          t="2026-10-11T08:45:00Z"))))
    out = tmp_path / "api"
    api_build.build(d, out, now=NOW, lats=[60], lons=[10])
    sw = read(out / "spaceweather.json")
    assert sw["ovation"]["time"] == "2026-10-11T08:45:00Z" and sw["ovation"]["north_max"] == 70
    tromso = read(out / "places" / "tromso.json")
    assert tromso["model"]["ovation"] == "2026-10-11T08:45:00Z"
    ab = tromso["forecast"][0]["paths"]["nvis"]["absorb"]
    assert "aurora" in ab["cause"] and len(ab["k"]) == 8
    # Uten varsel: feltet er null, og prognosen bruker Kp-ovalen.
    assert read(build(tmp_path / "uten") / "index.json") and read(tmp_path / "uten" / "api" / "places" / "oslo.json")["model"]["ovation"] is None


def test_parallel_build_writes_the_same_files(tmp_path):
    """Med flere prosesser (som på serveren) blir filene de samme som med én."""
    d = data_dir(tmp_path)
    one, many = tmp_path / "en", tmp_path / "flere"
    n1 = api_build.build(d, one, now=NOW, lats=[55, 60], lons=[0, 10])
    n2 = api_build.build(d, many, now=NOW, lats=[55, 60], lons=[0, 10], jobs=3)
    assert n1 == n2 == 4 + len(api_build.PLACES)
    files = sorted(p.relative_to(one) for p in one.rglob("*.json"))
    assert files == sorted(p.relative_to(many) for p in many.rglob("*.json"))
    assert all((one / f).read_bytes() == (many / f).read_bytes() for f in files)
    assert not list(many.rglob("*.tmp"))
