"""TEC-kart fra GNSS (tec.py) og hvordan modellen bruker dem (model.tec_*)."""

from __future__ import annotations

import json
import math
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from radiovaer import model, tec

MODEL_JS = Path(__file__).resolve().parents[2] / "frontend" / "model.js"


def tec_value(lat: float, lon: float) -> float:
    """Et kunstig TEC-kart: høyest mot ekvator, et hull (trau) rundt 65° N og litt variasjon i lengdegrad."""
    v = 4 + 30 * math.cos(math.radians(lat)) ** 2 + 2 * math.sin(math.radians(lon * 2))
    return round(v * (1 - 0.4 * math.exp(-(((lat - 65) / 5) ** 2))), 1)


def make_grid(time: str) -> dict:
    lats = [-88.75 + 2.5 * i for i in range(72)]
    lons = [-180.0 + 5 * j for j in range(72)]
    return {"time": time, "source": "test", "lats": lats, "lons": lons,
            "tec": [[tec_value(la, lo) for lo in lons] for la in lats]}


def geojson(grid: dict) -> dict:
    feats = []
    for i, la in enumerate(grid["lats"]):
        for j, lo in enumerate(grid["lons"]):
            lon = lo + 360 if lo < 0 else lo  # GloTEC kan bruke 0–360
            feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, la]},
                          "properties": {"tec": grid["tec"][i][j], "anomaly": 0.0, "quality_flag": 0}})
    return {"type": "FeatureCollection", "features": feats}


def test_parse_geojson_builds_sorted_grid():
    g = make_grid("2026-10-11T04:55:00Z")
    out = tec.parse_geojson(geojson(g), "2026-10-11T04:55:00Z")
    assert out["time"] == "2026-10-11T04:55:00Z"
    assert out["lats"] == g["lats"] and out["lons"] == g["lons"]
    assert out["tec"] == g["tec"]


def test_parse_geojson_polygons_and_missing_values():
    feats = []
    for la in range(0, 50, 5):
        for lo in range(0, 60, 5):
            ring = [[lo - 2.5, la - 1.25], [lo + 2.5, la - 1.25], [lo + 2.5, la + 1.25], [lo - 2.5, la + 1.25], [lo - 2.5, la - 1.25]]
            props = {"tec": None if (la, lo) == (10, 10) else la + lo / 10}
            feats.append({"geometry": {"type": "Polygon", "coordinates": [ring]}, "properties": props})
    out = tec.parse_geojson({"features": feats}, "2026-10-11T05:05:00Z")
    assert out["lats"][2] == 10 and out["lons"][2] == 10
    assert out["tec"][2][2] is None and out["tec"][3][1] == 15.5


def test_parse_geojson_rejects_unknown_format():
    with pytest.raises(ValueError, match="egenskaper"):
        tec.parse_geojson({"features": [{"geometry": {"type": "Point", "coordinates": [0, 0]},
                                         "properties": {"foo": 1}}] * 200}, "2026-10-11T05:05:00Z")


def test_tec_at_interpolates_and_wraps_longitude():
    g = make_grid("2026-10-11T04:55:00Z")
    assert model.tec_at(g, 61.25, 10.0) == pytest.approx(tec_value(61.25, 10.0))
    mid = model.tec_at(g, 62.5, 12.5)
    assert min(tec_value(61.25, 10), tec_value(63.75, 15)) - 1 < mid < max(tec_value(61.25, 10), tec_value(63.75, 15)) + 1
    # Mellom 175° og −180° (= 180°).
    w = model.tec_at(g, 61.25, 177.5)
    assert w == pytest.approx((tec_value(61.25, 175) + tec_value(61.25, -180)) / 2)
    assert model.tec_at(g, 89.9, 0) is None


def station(code, lat, lon, fof2, time="2026-10-11T04:50:00Z", cs=90):
    return {"code": code, "name": code, "lat": lat, "lon": lon, "fof2": fof2, "time": time, "cs": cs}


def test_tec_fof2_matches_ionosonde_at_its_location():
    g = make_grid("2026-10-11T04:55:00Z")
    f = model.tec_field(g, [station("JR055", 54.6, 13.4, 4.2)])
    assert len(f["cal"]) == 1
    assert model.tec_fof2(f, 54.6, 13.4) == pytest.approx(4.2, rel=1e-6)
    # Lenger nord er TEC lavere (trauet), så foF2 fra TEC blir lavere enn ved ionosonden.
    assert model.tec_fof2(f, 66.0, 15.0) < 4.2 * 0.9
    # Uten ionosonder innen TEC_CAL_MAX_KM brukes ikke kartet.
    assert model.tec_fof2(f, -30.0, 150.0) is None


def test_tec_field_skips_old_or_missing_measurements():
    g = make_grid("2026-10-11T04:55:00Z")
    f = model.tec_field(g, [station("A", 54.6, 13.4, 4.2, time="2026-10-11T02:00:00Z"),
                            {**station("B", 50, 5, 4.0), "fof2": None}])
    assert f["cal"] == []
    assert model.tec_field(None, []) is None


def test_nowcast_fills_gap_with_tec():
    """Nord-Norge uten Tromsø: nærmeste ionosonde er 1700 km unna og teller lite; TEC-kartet bærer justeringen."""
    now = datetime(2026, 10, 11, 5, 10, tzinfo=timezone.utc)
    stations = [station("JR055", 54.6, 13.4, 4.2), station("PQ052", 50.0, 14.6, 4.6)]
    g = make_grid("2026-10-11T04:55:00Z")
    tf = model.tec_field(g, stations)
    kp = lambda _t: 2  # noqa: E731
    without = model.nowcast(69.65, 18.96, now, stations, 145, kp)
    with_tec = model.nowcast(69.65, 18.96, now, stations, 145, kp, tec=tf)
    assert without["tec"] is None and with_tec["tec"]["points"] == 1
    a, b, t = math.log(without["factor"]), math.log(with_tec["factor"]), math.log(with_tec["tec"]["factor"])
    assert abs(b - t) < abs(b - a)  # nærmere TEC enn den fjerne ionosonden
    # Langt fra alle ionosonder: bare TEC.
    far = model.nowcast(69.65, 18.96, now, [], 145, kp, tec=tf)
    assert far["stations"] == [] and far["factor"] == far["tec"]["factor"]
    assert model.correction_at(far, 0, now) == pytest.approx(far["factor"])
    # For gammelt kart brukes ikke.
    old = model.tec_field(make_grid("2026-10-11T02:00:00Z"), stations)
    assert model.nowcast(69.65, 18.96, now, stations, 145, kp, tec=old)["tec"] is None


def test_js_tec_matches_python():
    now = datetime(2026, 10, 11, 5, 10, tzinfo=timezone.utc)
    stations = [station("JR055", 54.6, 13.4, 4.2), station("PQ052", 50.0, 14.6, 4.6, cs=60)]
    g = make_grid("2026-10-11T04:55:00Z")
    tf = model.tec_field(g, stations)
    pts = [(69.65, 18.96), (59.91, 10.75), (78.2, 15.6), (40.0, -170.0)]
    py = {"at": [model.tec_at(g, *p) for p in pts], "fof2": [model.tec_fof2(tf, *p) for p in pts],
          "nc": model.nowcast_paths(69.65, 18.96, now, stations, 145, lambda _t: 2, tf)}
    script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const g = {json.dumps(g)}, st = {json.dumps(stations)}, pts = {json.dumps(pts)};
const tf = m.tecField(g, st);
process.stdout.write(JSON.stringify({{
  at: pts.map(p => m.tecAt(g, p[0], p[1])), fof2: pts.map(p => m.tecFof2(tf, p[0], p[1])),
  nc: m.nowcastPaths(69.65, 18.96, {int(now.timestamp() * 1000)}, st, 145, () => 2, tf)}}));
"""
    js = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    for a, b in zip(py["at"] + py["fof2"], js["at"] + js["fof2"]):
        assert (a is None) == (b is None) and (a is None or abs(a - b) < 1e-6)
    for pid in py["nc"]:
        assert abs(py["nc"][pid]["factor"] - js["nc"][pid]["factor"]) < 0.0015
        assert py["nc"][pid]["tec"] == js["nc"][pid]["tec"]


def test_static_build_writes_tec(tmp_path, monkeypatch):
    from radiovaer import static_build
    grid = make_grid("2026-10-11T04:55:00Z")
    monkeypatch.setattr(static_build.tecsrc, "fetch_latest", lambda: grid)
    # Bare TEC-delen: resten av main() er dekket andre steder.
    out = tmp_path
    static_build.write_tec(out)
    assert json.loads((out / "tec.json").read_text()) == grid
    monkeypatch.setattr(static_build.tecsrc, "fetch_latest", lambda: (_ for _ in ()).throw(RuntimeError("nede")))
    (out / "tec.json").unlink()
    static_build.write_tec(out)
    assert not (out / "tec.json").exists()


def test_backtest_runs_offline(tmp_path, monkeypatch):
    """tec_backtest med kunstige data: ionosonder som følger TEC-kartet, så TEC skal slå ren modell."""
    from radiovaer import tec_backtest as bt
    t0 = datetime(2026, 12, 1, 0, 5, tzinfo=timezone.utc)
    index = [{"url": f"/x/{k}", "time_tag": (t0 + timedelta(minutes=10 * k)).strftime("%Y-%m-%dT%H:%M:%SZ")}
             for k in range(6 * 12)]
    monkeypatch.setattr(bt.tec, "fetch_index", lambda _c=None: index)
    monkeypatch.setattr(bt.tec, "fetch_grid", lambda e, _c=None: make_grid(e["time_tag"]))
    sites = {"TR169": (69.6, 19.2), "JR055": (54.6, 13.4), "PQ052": (50.0, 14.6), "RO041": (41.9, 12.5),
             "EB040": (40.8, 0.5), "AT138": (38.0, 23.5)}
    raw = [{"station": {"code": c, "name": c, "id": i, "latitude": str(la), "longitude": str(lo)}}
           for i, (c, (la, lo)) in enumerate(sites.items())]
    monkeypatch.setattr(bt, "fetch_raw", lambda _c=None: raw)
    codes = list(sites)

    def export(sid, since):
        la, lo = sites[codes[sid]]
        return [{"time": (t0 + timedelta(minutes=15 * k)).strftime("%Y-%m-%dT%H:%M:%S"), "cs": 80,
                 "fof2": round(1.1 * math.sqrt(model.TEC_K0 * tec_value(la, lo)), 2)} for k in range(4 * 12)]
    monkeypatch.setattr(bt, "fetch_export", lambda _c=None: export)
    monkeypatch.setattr(bt, "sfi_now", lambda _c: 140.0)
    monkeypatch.setattr(bt, "kp_function", lambda _c: (lambda _t: 2.0))
    res = bt.run(7, tmp_path / "cache")
    assert res["hours"] == 13 and set(res["per_station"]) == set(sites)
    tot = res["total"]
    assert tot["tec"]["n"] == tot["modell"]["n"] > 50
    assert tot["tec"]["rms_pct"] < 2 and tot["tec"]["rms_pct"] < tot["iono"]["rms_pct"]
    assert tot["iono+tec w=3.0"]["rms_pct"] < tot["iono"]["rms_pct"]
    bt.print_report(res)
