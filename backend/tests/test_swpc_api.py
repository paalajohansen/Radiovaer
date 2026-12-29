from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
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
    now = datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None)
    st = {"code": "TR169", "name": "Tromso, Norway", "id": 35, "latitude": "69.6", "longitude": "19.2"}
    raw = [{"station": st, "time": now.isoformat(), "fof2": 3.35, "mufd": 11.0, "cs": 90}]
    # Historikken fra KC2G: samme halvtime fem døgn på rad.
    export = [{"time": (now - timedelta(days=d)).isoformat(), "fof2": 3.0, "mufd": 10.0, "cs": 90} for d in range(1, 6)]
    asked = []
    monkeypatch.setattr(static_build, "fetch_raw", lambda: raw)
    monkeypatch.setattr(static_build, "fetch_export", lambda: lambda sid, since: asked.append(sid) or export)
    out = tmp_path / "data"
    assert static_build.main(["x", str(out)]) == 0
    data = json.loads((out / "indices.json").read_text())
    assert data["sfi"] == 142.0 and data["ssn"] > 80 and data["kp_series"]
    iono = json.loads((out / "ionosondes.json").read_text())
    assert iono["stations"][0]["code"] == "TR169" and "kc2g" in iono["source"]
    assert asked == [35]
    prof = iono["stations"][0]["profile"]
    assert sum(v is not None for v in prof["f"]) == 1 and sum(v is not None for v in prof["u"]) == 1
    hist = json.loads((out / "ionosonde_history.json").read_text())
    assert len(hist["stations"]["TR169"]["rows"]) == 6
    # Neste time: historikken videreføres, og bare det som mangler hentes.
    asked.clear()
    assert static_build.main(["x", str(out), str(out / "ionosonde_history.json")]) == 0
    assert asked == []


def test_static_build_keeps_indices_when_ionosondes_fail(tmp_path, monkeypatch):
    from radiovaer import static_build

    def boom():
        raise RuntimeError("nede")

    monkeypatch.setattr(static_build, "SwpcClient", lambda: SwpcClient(mock_client()))
    monkeypatch.setattr(static_build, "fetch_raw", boom)
    prev = tmp_path / "prev.json"
    prev.write_text('{"stations": {}}')
    assert static_build.main(["x", str(tmp_path), str(prev)]) == 0
    # Forrige historikk skrives videre, så den ikke slettes på serveren.
    assert json.loads((tmp_path / "ionosonde_history.json").read_text()) == {"stations": {}}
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


def test_kp_to_ap_table():
    from radiovaer.swpc import kp_to_ap
    assert kp_to_ap(0) == 0 and kp_to_ap(2.33) == 9 and kp_to_ap(3) == 15
    assert kp_to_ap(5.33) == 56 and kp_to_ap(9) == 400


def test_a_index_daily_mean_today_so_far_and_forecast():
    from radiovaer.swpc import a_index
    d0 = datetime(2026, 10, 10, tzinfo=timezone.utc)
    series = [(d0 + timedelta(hours=3 * i), 2.0 if i < 8 else 3.0, i < 11) for i in range(24)]
    ap = {d0: 10}  # målt ap vinner over tabellen (Kp 2 = 7)
    now = d0 + timedelta(days=1, hours=7)  # tre blokker har startet i dag
    a = a_index(series, ap, now)
    assert a["yesterday"] == round((10 + 7 * 7) / 8)
    assert a["today"] == 15 and a["today_blocks"] == 3
    assert a["today_expected"] == 15 and a["tomorrow"] == 15
    assert [x["date"] for x in a["days"]] == ["2026-10-10", "2026-10-11", "2026-10-12"]
    assert a["days"][1]["observed"] == 3


def test_swpc_fetch_gives_ap_from_a_running():
    idx = SwpcClient(mock_client()).fetch()
    rows = {r["time"]: r for r in idx.to_json()["kp_series"]}
    assert rows["2026-10-11T03:00:00Z"]["ap"] == 15
    assert rows["2026-10-11T15:00:00Z"]["ap"] == 56  # prognose: fra Kp 5.33
    assert "a_index" in idx.to_json()


def test_static_build_uses_dias_when_kc2g_is_down(tmp_path, monkeypatch):
    from radiovaer import dias, static_build
    from tests.test_dias import sao

    now = datetime.now(timezone.utc).replace(microsecond=0)
    t0 = now - timedelta(minutes=30)
    entries = [sao("PQ052", t0 + timedelta(minutes=5 * i), 5.0 + 0.05 * i, 18.0, 3.2) for i in range(6)]

    def boom():
        raise RuntimeError("nede")

    monkeypatch.setattr(static_build, "SwpcClient", lambda: SwpcClient(mock_client()))
    monkeypatch.setattr(static_build, "fetch_raw", boom)
    monkeypatch.setattr(dias, "fetch_recent", lambda client=None, now=None, plaus=None: dias.clean_rows(entries, plaus))
    out = tmp_path / "data"
    assert static_build.main(["x", str(out)]) == 0
    iono = json.loads((out / "ionosondes.json").read_text())
    assert iono["source"].startswith("DIAS") and [s["code"] for s in iono["stations"]] == ["PQ052"]
    assert iono["stations"][0]["src"] == "dias"
    idx = json.loads((out / "indices.json").read_text())
    assert [s["code"] for s in idx["es"]["sondes"]] == ["PQ052"]
