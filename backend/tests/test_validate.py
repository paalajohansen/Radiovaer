"""Sjekken mot WSPR-spotter: spørring, sammenligning og historikk."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote

import httpx

from radiovaer import model, validate

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 10, 12, 12, 9, tzinfo=timezone.utc)
HOUR = datetime(2026, 10, 12, 11, tzinfo=timezone.utc)
INDICES = {"sfi": 130, "kp_now": 2, "kp_series": [{"time": "2026-10-12T09:00:00Z", "kp": 2.33, "observed": True}],
           "xray": None, "protons": None, "kp_estimate": None}


def groups():
    return validate.parse_groups(json.loads((FIXTURES / "wspr_groups.json").read_text()))


def data_dir(tmp_path):
    (tmp_path / "indices.json").write_text(json.dumps(INDICES))
    v = tmp_path / "voacap"
    v.mkdir()
    for lat in (55, 60):
        shutil.copy(FIXTURES / f"voacap_lat{lat}.json", v / f"lat{lat}.json")
    (v / "meta.json").write_text(json.dumps({"lats": [55, 60], "ssn": 75}))
    return tmp_path


def test_query_asks_for_one_hour_and_known_bands():
    q = validate.query(HOUR, HOUR + timedelta(hours=1))
    assert "time >= '2026-10-12 11:00:00' AND time < '2026-10-12 12:00:00'" in q
    assert "band IN (1,3,5,7,10,14,18,21,24,28,50)" in q
    assert "distance BETWEEN 500 AND 2500, 'eu'" in q and q.endswith("FORMAT JSON")


def test_parse_groups_maps_bands_and_drops_unknown():
    gs = groups()
    assert [g["band"] for g in gs] == ["20m", "40m", "10m", "80m"]  # 4 m er ikke med
    assert gs[0] == {"band": "20m", "loc": "JO59", "lat": 59.6, "lon": 10.9, "path": "eu", "n": 42, "tx": 3, "snr": 38.0}


def test_compare_uses_same_model_as_site(tmp_path):
    rows, meta = validate.load_voacap_rows(data_dir(tmp_path))
    gs = validate.compare(groups(), HOUR, INDICES, [], rows, meta)
    kp_at = validate.kp_function(INDICES)
    vc = model.voacap_at(59.6, 10.9, rows)
    f = model.forecast(59.6, 10.9, HOUR, 1, 130, kp_at, voacap=vc, voacap_sfi=model.sfi_from_ssn(75),
                       events={"xray": None, "protons": None})[0]
    assert gs[0]["model"] == f["paths"]["eu"]["bands"]["20m"]["rating"]
    assert [g["measured"] for g in gs] == [2, 3, 2, 0]


def test_summary_counts_hits_and_bias():
    gs = groups()
    for g, (m, r) in zip(gs, [(2, 2), (3, 3), (0, 2), (1, 0)]):
        g["model"], g["measured"] = m, r
    s = validate.summarize(gs, HOUR)
    a = s["all"]
    assert a["groups"] == 4 and a["spots"] == 68 and a["hit"] == 0.5 and a["within1"] == 0.75
    assert a["bias"] == -0.25 and a["closed"] == 1
    assert a["by_model"][0] == [1, 31.0] and a["by_model"][2] == [1, 38.0]
    assert set(s["bands"]) == {"10m", "20m", "40m", "80m"} and s["paths"]["dx"]["groups"] == 1


def test_run_appends_to_history_and_drops_old_hours(tmp_path):
    old_entry = {"hour": "2026-10-01T00:00:00Z", "all": {"groups": 1}, "bands": {}, "paths": {}}
    prev = validate.summarize([dict(g, model=1, measured=1) for g in groups()], HOUR - timedelta(hours=1))
    seen = []

    def handler(request):
        seen.append(request.url)
        if "wspr.live" in request.url.host:
            return httpx.Response(200, json=json.loads((FIXTURES / "wspr_groups.json").read_text()))
        return httpx.Response(200, json={"history": [old_entry, prev]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    out = validate.run(data_dir(tmp_path), "https://example.org/data/validation.json", NOW, client)
    assert "time >= '2026-10-12 11:00:00'" in unquote(str(seen[1]))
    assert [h["hour"] for h in out["history"]] == ["2026-10-12T10:00:00Z", "2026-10-12T11:00:00Z"]
    assert out["last"]["all"]["groups"] == 4 and out["voacap"] is True
    t = out["total"]
    assert t["hours"] == 2 and t["all"]["groups"] == 8 and t["all"]["spots"] == 136
    assert t["all"]["by_model"][1][0] == 4 + out["last"]["all"]["by_model"][1][0]


def test_run_survives_missing_previous_file(tmp_path):
    def handler(request):
        if "wspr.live" in request.url.host:
            return httpx.Response(200, json={"data": []})
        return httpx.Response(404)

    out = validate.run(data_dir(tmp_path), "https://example.org/data/validation.json", NOW,
                       httpx.Client(transport=httpx.MockTransport(handler)))
    assert out["total"]["hours"] == 1 and out["last"]["all"] == {"groups": 0}


def test_run_follows_redirect_to_previous_file(tmp_path):
    prev = validate.summarize([dict(g, model=1, measured=1) for g in groups()], HOUR - timedelta(hours=1))

    def handler(request):
        if "wspr.live" in request.url.host:
            return httpx.Response(200, json={"data": []})
        if request.url.host == "example.org":
            return httpx.Response(301, headers={"Location": "https://www.example.org/data/validation.json"})
        return httpx.Response(200, json={"history": [prev]})

    out = validate.run(data_dir(tmp_path), "https://example.org/data/validation.json", NOW,
                       httpx.Client(transport=httpx.MockTransport(handler)))
    assert out["total"]["hours"] == 2


def test_run_reads_previous_file_from_disk(tmp_path):
    prev = validate.summarize([dict(g, model=1, measured=1) for g in groups()], HOUR - timedelta(hours=1))
    f = tmp_path / "forrige.json"
    f.write_text(json.dumps({"history": [prev]}))

    def handler(request):
        return httpx.Response(200, json={"data": []})

    out = validate.run(data_dir(tmp_path), str(f), NOW, httpx.Client(transport=httpx.MockTransport(handler)))
    assert out["total"]["hours"] == 2


def test_run_backfills_hours_the_schedule_skipped(tmp_path):
    prev = validate.summarize([dict(g, model=1, measured=1) for g in groups()], HOUR - timedelta(hours=4))
    asked = []

    def handler(request):
        if "wspr.live" in request.url.host:
            asked.append(unquote(str(request.url)).split("time >= '")[1][:13])
            return httpx.Response(200, json=json.loads((FIXTURES / "wspr_groups.json").read_text()))
        return httpx.Response(200, json={"history": [prev]})

    out = validate.run(data_dir(tmp_path), "https://example.org/v.json", NOW,
                       httpx.Client(transport=httpx.MockTransport(handler)))
    assert asked == ["2026-10-12 08", "2026-10-12 09", "2026-10-12 10", "2026-10-12 11"]
    assert out["total"]["hours"] == 5 and out["last"]["hour"] == "2026-10-12T11:00:00Z"


def test_compare_picks_rows_around_each_group(tmp_path):
    """Med hele rutenettet lastet skal sammenligningen bruke radene rundt stedet, ikke de sørligste."""
    rows, meta = validate.load_voacap_rows(data_dir(tmp_path))
    south = json.loads(json.dumps(rows[0]))
    south["lat"] = -70
    for p in south["points"]:
        for v in p["paths"].values():
            v["snr"] = [[-10] * len(r) for r in v["snr"]]
            v["muf"] = [2.0] * len(v["muf"])
    south2 = json.loads(json.dumps(south))
    south2["lat"] = -65
    full = [south, south2] + rows
    assert validate.voacap_rows_around(59.6, full) == rows
    want = [g["model"] for g in validate.compare(groups(), HOUR, INDICES, [], rows, meta)]
    got = [g["model"] for g in validate.compare(groups(), HOUR, INDICES, [], full, meta)]
    assert got == want and any(want)
