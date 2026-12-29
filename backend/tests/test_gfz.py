"""GFZ Potsdam som reserve for NOAAs Kp og F10.7, og Hp30 som Kp «nå» (gfz.py)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx

from radiovaer import gfz
from radiovaer.swpc import Indices

NOW = datetime(2026, 12, 29, 8, 10, tzinfo=timezone.utc)


def _z(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def payload(index: str, start: datetime, step_h: float, vals: list, status=None) -> dict:
    d = {"meta": {"source": "GFZ Potsdam", "license": "CC BY 4.0"},
         "datetime": [_z(start + timedelta(hours=step_h * i)) for i in range(len(vals))], index: vals}
    if status:
        d["status"] = status
    return d


def client():
    def handler(req: httpx.Request):
        ix = req.url.params["index"]
        if ix == "Kp":
            day0 = NOW.replace(hour=0, minute=0)
            return httpx.Response(200, json=payload("Kp", day0 - timedelta(days=2), 3, [2.0] * 16 + [3.333, 4.0, 4.667],
                                                    ["def"] * 16 + ["pre"] * 3))
        if ix == "Hp30":
            return httpx.Response(200, json=payload("Hp30", NOW - timedelta(hours=2, minutes=10), 0.5, [3.0, 4.333, -1, 5.0]))
        return httpx.Response(200, json=payload("Fobs", NOW.replace(hour=0, minute=0) - timedelta(days=2), 24, [151.2, 148.9, 150.4]))
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_fetch_and_summarize():
    g = gfz.fetch_gfz(client(), NOW)
    assert g["errors"] == []
    assert g["kp"][-1] == {"time": "2026-12-29T06:00:00Z", "kp": 4.667, "status": "pre"}
    assert len(g["kp"]) == 19
    assert [h["hp30"] for h in g["hp30"]] == [3.0, 4.333, 5.0]  # -1 = mangler
    assert g["hp30_now"] == {"time": "2026-12-29T07:30:00Z", "hp30": 5.0}
    assert g["f107"] == {"date": "2026-12-29", "flux": 150.4}


def test_part_failing_is_reported():
    def handler(req):
        if req.url.params["index"] == "Hp30":
            return httpx.Response(503)
        return httpx.Response(200, json={"datetime": [], req.url.params["index"]: []})
    g = gfz.fetch_gfz(httpx.Client(transport=httpx.MockTransport(handler)), NOW)
    assert len(g["errors"]) == 1 and g["hp30_now"] is None and g["kp"] == []


def _noaa_down(errors):
    return Indices(sfi=140.0, sfi_time=None, kp_now=2.0, kp_series=[], source="reserve", errors=errors)


def test_backup_fills_kp_and_sfi_when_noaa_is_down():
    g = gfz.fetch_gfz(client(), NOW)
    idx = _noaa_down(["f107: 503", "kp: 503", "kp-prognose: 503"])
    assert sorted(gfz.apply_backup(idx, g, NOW)) == ["f107", "kp"]
    assert idx.source == "gfz" and idx.sfi == 150.4 and idx.kp_now == 4.667
    assert all(obs for _, _, obs in idx.kp_series) and idx.a_index["yesterday"] is not None


def test_backup_only_where_noaa_failed():
    g = gfz.fetch_gfz(client(), NOW)
    t = NOW.replace(hour=6, minute=0)
    idx = Indices(sfi=155.0, sfi_time="x", kp_now=3.0, kp_series=[(t, 3.0, True), (t + timedelta(hours=3), 3.33, False)],
                  source="swpc", errors=[])
    assert gfz.apply_backup(idx, g, NOW) == [] and idx.sfi == 155.0 and idx.kp_now == 3.0
    # bare Kp borte: prognosen fra NOAA beholdes, målt fra GFZ legges inn
    idx = Indices(sfi=155.0, sfi_time="x", kp_now=2.0, kp_series=[(t + timedelta(hours=3), 3.33, False)],
                  source="delvis", errors=["kp: 503"])
    assert gfz.apply_backup(idx, g, NOW) == ["kp"]
    assert idx.source == "delvis" and idx.kp_now == 4.667 and idx.kp_series[-1] == (t + timedelta(hours=3), 3.33, False)
    # NOAA helt borte og GFZ uten F10.7: fortsatt reserve (siden skal ikke bruke 140 sfu)
    idx = _noaa_down(["f107: 503", "kp: 503", "kp-prognose: 503"])
    assert gfz.apply_backup(idx, {**g, "f107": None}, NOW) == ["kp"] and idx.source == "reserve"


def test_hp30_as_kp_estimate():
    g = gfz.fetch_gfz(client(), NOW)
    assert gfz.kp_estimate(g, NOW) == {"time": "2026-12-29T07:45:00Z", "kp": 5.0, "source": "gfz_hp30"}
    assert gfz.kp_estimate(g, NOW + timedelta(hours=2)) is None
    assert gfz.kp_estimate({"hp30_now": {"time": _z(NOW), "hp30": 11.667}}, NOW)["kp"] == 9.0
    assert gfz.kp_estimate(None, NOW) is None


def test_static_build_uses_gfz_and_donki(monkeypatch):
    from radiovaer import static_build

    class Down:
        def fetch(self):
            return _noaa_down(["f107: 503", "kp: 503", "kp-prognose: 503"])
    monkeypatch.setattr(static_build, "fetch_gfz", lambda now: gfz.fetch_gfz(client(), NOW))
    monkeypatch.setattr(static_build, "fetch_cme", lambda now: {"source": "x", "arrivals": [], "shocks": []})
    monkeypatch.setattr(static_build, "fetch_solarwind", lambda: None)
    data = static_build.indices_json(Down())
    assert data["source"] == "gfz" and data["sfi"] == 150.4
    assert sorted(data["gfz"]["used"]) == ["f107", "kp"] and data["cme"]["arrivals"] == []
    assert data["kp_series"][-1]["observed"] is True
    # Hp30 er for gammel her (testklokka er NOW, ekte klokke er senere): ingen estimert Kp
    assert data["kp_estimate"] is None or data["kp_estimate"]["source"] == "gfz_hp30"
