import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from radiovaer.api import create_app
from radiovaer.geocode import Geocoder
from radiovaer.swpc import F107_URL, KP_FORECAST_URL, KP_URL, SwpcClient

FIX = Path(__file__).parent / "fixtures"


def mock_client(fail=False):
    files = {F107_URL: "f107.json", KP_URL: "kp.json", KP_FORECAST_URL: "kp_forecast.json"}

    def handler(request: httpx.Request):
        url = str(request.url).split("?")[0]
        if fail:
            return httpx.Response(503)
        if url in files:
            return httpx.Response(200, json=json.loads((FIX / files[url]).read_text()))
        if "geocoding-api" in url:
            return httpx.Response(200, json={"results": [
                {"name": "Bergen", "latitude": 60.39, "longitude": 5.32, "timezone": "Europe/Oslo",
                 "country": "Norge", "admin1": "Vestland"}]})
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_swpc_parses_latest_flux_and_merges_kp():
    idx = SwpcClient(mock_client()).fetch()
    assert idx.sfi == 142.0
    assert idx.source == "swpc"
    times = [t for t, _, _ in idx.kp_series]
    assert times == sorted(times) and len(times) == len(set(times))
    t = datetime(2026, 10, 11, 16, tzinfo=timezone.utc)
    assert idx.kp_at(t) == 5.33
    obs = {t.hour: o for t, _, o in idx.kp_series}
    assert obs[6] is True and obs[12] is False


def test_swpc_falls_back_when_noaa_is_down():
    idx = SwpcClient(mock_client(fail=True)).fetch()
    assert idx.source == "reserve"
    assert idx.sfi == 140.0 and idx.kp_now == 2.0
    assert len(idx.errors) == 3


def make_app():
    c = mock_client()
    return TestClient(create_app(SwpcClient(c), Geocoder(c)))


def test_forecast_endpoint():
    r = make_app().get("/api/forecast", params={"lat": 60.39, "lon": 5.32, "hours": 6})
    assert r.status_code == 200
    body = r.json()
    assert len(body["hours"]) == 6
    assert body["location"]["locator"].startswith("JP20")
    assert body["indices"]["sfi"] == 142.0
    assert set(body["hours"][0]["paths"]) == {"nvis", "eu", "dx"}


def test_forecast_override():
    r = make_app().get("/api/forecast", params={"lat": 60, "lon": 10, "hours": 2, "sfi": 200, "kp": 6})
    body = r.json()
    assert body["indices"]["overridden"] is True
    assert all(h["kp"] == 6 for h in body["hours"])


def test_forecast_validates_input():
    assert make_app().get("/api/forecast", params={"lat": 95, "lon": 0}).status_code == 422


def test_search_endpoint():
    app = make_app()
    assert app.get("/api/search", params={"q": "Bergen"}).json()["results"][0]["detail"] == "Vestland, Norge"
    assert app.get("/api/search", params={"q": "JO59"}).json()["results"][0]["kind"] == "lokator"


def test_indices_endpoint():
    body = make_app().get("/api/indices").json()
    assert body["ssn"] > 80 and body["sfi"] == 142.0


def test_static_build_writes_indices_and_ionosondes(tmp_path, monkeypatch):
    from radiovaer import static_build

    monkeypatch.setattr(static_build, "SwpcClient", lambda: SwpcClient(mock_client()))
    monkeypatch.setattr(static_build, "fetch_stations", lambda: [{"code": "TR169", "fof2": 3.35}])
    out = tmp_path / "data"
    assert static_build.main(["x", str(out)]) == 0
    data = json.loads((out / "indices.json").read_text())
    assert data["sfi"] == 142.0 and data["ssn"] > 80 and data["kp_series"]
    iono = json.loads((out / "ionosondes.json").read_text())
    assert iono["stations"][0]["code"] == "TR169" and "kc2g" in iono["source"]


def test_static_build_keeps_indices_when_ionosondes_fail(tmp_path, monkeypatch):
    from radiovaer import static_build

    def boom():
        raise RuntimeError("nede")

    monkeypatch.setattr(static_build, "SwpcClient", lambda: SwpcClient(mock_client()))
    monkeypatch.setattr(static_build, "fetch_stations", boom)
    assert static_build.main(["x", str(tmp_path)]) == 0
    assert (tmp_path / "indices.json").exists()
    assert not (tmp_path / "ionosondes.json").exists()


def test_static_build_refuses_to_write_fallback(tmp_path, monkeypatch):
    from radiovaer import static_build

    monkeypatch.setattr(static_build, "SwpcClient", lambda: SwpcClient(mock_client(fail=True)))
    assert static_build.main(["x", str(tmp_path / "data")]) == 1
    assert not (tmp_path / "data").exists()


def test_frontend_and_static_indices_are_served():
    app = make_app()
    assert "Radiovær" in app.get("/").text
    assert "RadiovaerModel" in app.get("/model.js").text
    assert app.get("/data/indices.json").json()["sfi"] == 142.0
