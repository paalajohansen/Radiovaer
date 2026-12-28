"""Prognose mot et valgt mål: geometri, VOACAP per retning og samme svar i Python, JS og PHP."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from radiovaer import model, voacap
from radiovaer.ionosondes import parse_stations

FX = Path(__file__).parent / "fixtures"
MODEL_JS = Path(__file__).resolve().parents[2] / "frontend" / "model.js"
PHP_RUNNER = Path(__file__).parent / "php" / "run_target.php"
OSLO = (59.91, 10.75)
TARGETS = {
    "new_york": (40.71, -74.0), "tokyo": (35.68, 139.69), "sydney": (-33.87, 151.21),
    "roma": (41.9, 12.5), "bergen": (60.39, 5.32), "anchorage": (61.22, -149.9),
}


def corners():
    return [json.loads((FX / "voacap_dir" / f"{a}_{b}.json").read_text()) for a in (55, 60) for b in (10, 20)]


def rows():
    return [json.loads((FX / f"voacap_lat{lat}.json").read_text()) for lat in (55, 60)]


def test_bearing_and_distance_match_known_paths():
    assert model.bearing(*OSLO, *TARGETS["new_york"]) == pytest.approx(289.6, abs=0.5)
    assert model.bearing(*OSLO, *TARGETS["tokyo"]) == pytest.approx(40.7, abs=0.5)
    assert model.bearing(0, 0, 10, 0) == pytest.approx(0)
    assert model.bearing(0, 0, 0, 10) == pytest.approx(90)
    p = model.target_path(*OSLO, *TARGETS["new_york"])
    assert 5850 < p["km"] < 5950 and p["hops"] == 2 and p["class"] == "dx"


def test_control_points_midway_on_short_paths_and_2000_km_from_ends_on_long():
    short = model.target_path(*OSLO, *TARGETS["roma"])
    assert len(short["points"]) == 1
    assert model.distance_km(*OSLO, *short["points"][0]) == pytest.approx(short["km"] / 2, abs=2)
    long = model.target_path(*OSLO, *TARGETS["sydney"])
    assert len(long["points"]) == 2 and long["hops"] == 4
    assert model.distance_km(*OSLO, *long["points"][0]) == pytest.approx(2000, abs=2)
    assert model.distance_km(*TARGETS["sydney"], *long["points"][1]) == pytest.approx(2000, abs=5)
    assert len(long["samples"]) == math.ceil(long["km"] / 500) + 1


def test_m_factor_follows_hop_length():
    assert model.target_path(*OSLO, *TARGETS["roma"])["m"] == pytest.approx(2.88, abs=0.01)
    assert model.target_path(*OSLO, *TARGETS["sydney"])["m"] == 3.2


def test_target_corners_wrap_and_clamp():
    lats, lons = voacap.LATS, voacap.LONS
    assert model.target_corners(59.9, 10.7, lats, lons) == [(55, 10), (55, 20), (60, 10), (60, 20)]
    assert model.target_corners(-20, 175, lats, lons) == [(-20, 170), (-20, -180)]
    assert model.target_corners(85, 0, lats, lons) == [(80, 0), (80, 10)]


def test_voacap_target_reads_tables_exactly_on_grid_points():
    c = corners()
    pt = next(x for x in c if x["lat"] == 60 and x["lon"] == 10)
    s = pt["sets"][2]  # 6500 km, 16 retninger
    v = model.voacap_target(60, 10, c, 22.5, 6500)
    assert v["muf"] == pytest.approx(s["muf"][1])
    assert v["snr"][15] == pytest.approx(s["snr"][1][15])
    # Midt mellom to avstander og to retninger: snittet i log(km) og vinkel.
    mid = model.voacap_target(60, 10, c, 11.25, math.sqrt(6500 * 12000))
    expect = sum(pt["sets"][k]["muf"][a][12] for k in (2, 3) for a in (0, 1)) / 4
    assert mid["muf"][12] == pytest.approx(expect)


def test_voacap_target_extrapolates_beyond_longest_distance_with_spreading_loss():
    c = corners()
    a = model.voacap_target(60, 10, c, 60, 12000)
    b = model.voacap_target(60, 10, c, 60, 18000)
    assert b["muf"] == pytest.approx(a["muf"])
    assert b["snr"][10][0] == pytest.approx(a["snr"][10][0] - 20 * math.log10(1.5))


def _target_hours(tlat, tlon, start, sfi=150.0, kp=2.0, events=None, step=60, hours=24):
    vsfi = model.sfi_from_ssn(90)
    path = model.target_path(*OSLO, tlat, tlon)
    vc = model.voacap_at(*OSLO, rows())
    fc = model.forecast(*OSLO, start, hours, sfi, lambda _t: kp, voacap=vc, voacap_sfi=vsfi, events=events, step_minutes=step)
    vt = model.voacap_target(*OSLO, corners(), path["az"], path["km"])
    return model.add_target(fc, *OSLO, path, sfi, lambda _t: kp, 1.0, vt, vsfi, events), path


def test_short_target_copies_near_path():
    fc, path = _target_hours(*TARGETS["bergen"], datetime(2026, 12, 8, tzinfo=timezone.utc))
    assert path["class"] == "nvis"
    for h in fc:
        tg, nv = h["paths"]["target"], h["paths"]["nvis"]
        # Samme rating som nær-avstanden (bakkebølgen og Es er for svake på 305 km en desemberdag),
        # med sjansen for Es og bakkebølge for akkurat denne avstanden i tillegg.
        assert {b: c["rating"] for b, c in tg["bands"].items()} == {b: c["rating"] for b, c in nv["bands"].items()}
        assert all("gw_p" in c for c in tg["bands"].values()) and tg["groundwave"]["ground"] == "land"
        # MUF for akkurat 305 km (sekantlov + X-bølgen) er over nær-avstandens, grensen er den samme.
        assert tg["muf"] > nv["muf"]
        e = model.nvis_extra("60m", nv.get("muf_extra"))[0]
        assert tg["muf"] + tg["muf_extra"]["60m"][0] == pytest.approx(max(tg["muf"], nv["muf"] + e), abs=0.011)


def test_direction_matters_on_dx_paths():
    start = datetime(2026, 12, 8, tzinfo=timezone.utc)
    ny, _ = _target_hours(*TARGETS["new_york"], start)
    ja, _ = _target_hours(*TARGETS["tokyo"], start)
    differ = sum(a["paths"]["target"]["bands"] != b["paths"]["target"]["bands"] for a, b in zip(ny, ja))
    assert differ >= 12
    # Midt på dagen i Oslo går 15 m mot New York, men ikke over polen mot Japan om kvelden der.
    noon = next(h for h in ny if h["time"].endswith("15:00:00Z"))
    assert noon["paths"]["target"]["bands"]["15m"]["rating"] >= 1


def test_grayline_at_the_far_end_lifts_low_bands():
    # Soloppgang i Tokyo rundt 21.40 UTC i desember, mens det er mørkt i Oslo.
    fc, _ = _target_hours(*TARGETS["tokyo"], datetime(2026, 12, 8, 18, tzinfo=timezone.utc), step=30, hours=12)
    hits = [h for h in fc if h["paths"]["target"].get("grayline_at")]
    assert hits and all(e["end"] == "target" and e["phase"] == "sunrise" for h in hits for e in h["paths"]["target"]["grayline_at"])
    assert all("21:" in h["time"] or "22:" in h["time"] for h in hits)
    t = datetime.fromisoformat(hits[0]["time"].replace("Z", "+00:00"))
    assert model.target_grayline(*OSLO, *TARGETS["tokyo"], t)
    # Soloppgang i Oslo samtidig med solnedgang i Tokyo: gråsone i begge ender.
    both = model.target_grayline(*OSLO, *TARGETS["tokyo"], datetime(2026, 12, 9, 7, 30, tzinfo=timezone.utc))
    assert [e["end"] for e in both] == ["here", "target"]
    # Midt på dagen i Oslo er det ingen gråsone på stien.
    assert model.target_grayline(*OSLO, *TARGETS["tokyo"], datetime(2026, 12, 9, 11, 0, tzinfo=timezone.utc)) == []


def test_auroral_path_is_damped_during_storm():
    start = datetime(2026, 12, 8, 0, tzinfo=timezone.utc)
    calm, _ = _target_hours(*TARGETS["anchorage"], start, kp=2)
    storm, path = _target_hours(*TARGETS["anchorage"], start, kp=7)
    assert max(abs(model.geomag_lat(*q)) for q in path["samples"]) > 65
    total = lambda fc: sum(b["rating"] for h in fc for b in h["paths"]["target"]["bands"].values())  # noqa: E731
    assert total(storm) < total(calm)


def test_aurora_damps_polar_target_but_not_southern_one():
    from radiovaer import ovation
    from tests.test_aurora import noaa_ovation
    ov = ovation.parse(noaa_ovation(ring=(62, 72), pct=60, t="2026-12-08T22:10:00Z"))
    start = datetime(2026, 12, 8, 22, tzinfo=timezone.utc)
    ev = {"ovation": ov}
    tokyo, path = _target_hours(*TARGETS["tokyo"], start, kp=3, events=ev, hours=1)
    roma, _ = _target_hours(*TARGETS["roma"], start, kp=3, events=ev, hours=1)
    ab = tokyo[0]["paths"]["target"]["absorb"]
    assert ab["cause"] == ["aurora"] and isinstance(ab["k"], int) and ab["k"] / 14.2 ** 2 > 3
    assert "absorb" not in roma[0]["paths"]["target"]
    # D-lagspunktene ligger to per hopp, nærmere endene på lange hopp.
    pts = model.target_absorption_points(*OSLO, path)
    assert len(pts) == 2 * path["hops"]
    assert model.distance_km(*OSLO, pts[0][0], pts[0][1]) == pytest.approx(model.dlayer_offset_km(path["km"] / path["hops"]), abs=2)


def test_nowcast_uses_ionosondes_along_the_path():
    job = next(j for j in _jobs() if j["name"] == "nowcast")
    nc = python(job)["nc"]
    assert {"MHJ45", "RK"} <= {s["code"] for s in nc["stations"]}
    assert nc["factor"] != 1.0


def test_calibration_for_the_path_class_is_applied():
    job = {k: v for k, v in next(j for j in _jobs() if j["name"] == "new_york").items() if k != "events"}
    with_cal = python(job)
    without = python({k: v for k, v in job.items() if k != "cal"})
    changed = sum(a["paths"]["target"]["bands"] != b["paths"]["target"]["bands"] for a, b in zip(with_cal["fc"], without["fc"]))
    assert changed > 0


def test_calibration_for_the_path_length_is_applied():
    jobs = {j["name"]: j for j in _jobs()}
    for name in ("tokyo", "new_york"):
        base = {k: v for k, v in jobs[name].items() if k != "events"}
        dist = {k: v for k, v in jobs[f"{name}_dist"].items() if k != "events"}
        a, b = python(base)["fc"], python(dist)["fc"]
        assert sum(x["paths"]["target"]["bands"] != y["paths"]["target"]["bands"] for x, y in zip(a, b)) > 0, name


def test_proton_event_damps_polar_target():
    start = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    quiet, _ = _target_hours(*TARGETS["anchorage"], start, events={"xray": None, "protons": None})
    pca, _ = _target_hours(*TARGETS["anchorage"], start, events={"xray": None, "protons": 1000.0})
    assert pca[0]["paths"]["target"]["luf"] > quiet[0]["paths"]["target"]["luf"]


# ---------- Samme svar i JS og PHP ----------

def _iso(t):
    return t.isoformat().replace("+00:00", "Z")


def _jobs():
    stations = parse_stations(json.loads((FX / "kc2g_stations.json").read_text()), datetime(2026, 10, 11, 5, tzinfo=timezone.utc))
    stations += [
        {"code": "MHJ45", "name": "Millstone Hill", "lat": 42.6, "lon": -71.5, "cs": 90, "time": "2026-10-11T04:45:00Z", "fof2": 4.1},
        {"code": "RK", "name": "Reykjavik", "lat": 64.1, "lon": -21.9, "cs": 70, "time": "2026-10-11T04:15:00Z", "fof2": 3.0},
    ]
    es_cells = [{"lat": 50.0, "lon": 12.0, "band": "10m", "mhz": 28.1, "n": 4, "time": "2026-06-20T11:40:00Z"}]
    out = []
    for name, (tlat, tlon) in TARGETS.items():
        out.append({"name": name, "lat": OSLO[0], "lon": OSLO[1], "tlat": tlat, "tlon": tlon, "start": "2026-12-08T00:00:00Z",
                    "hours": 24, "step": 30, "sfi": 150.0, "kp": 2.0, "vsfi": model.sfi_from_ssn(90), "rows": rows(), "corners": corners(),
                    "events": {"xray": 5e-5, "protons": 50.0}})
    from radiovaer import ovation
    from tests.test_aurora import noaa_ovation
    ov = ovation.parse(noaa_ovation(ring=(62, 72), pct=60, t="2026-12-08T22:10:00Z"))
    out.append({"name": "ovation", "lat": OSLO[0], "lon": OSLO[1], "tlat": 35.68, "tlon": 139.69, "start": "2026-12-08T22:00:00Z",
                "hours": 8, "step": 30, "sfi": 150.0, "kp": 4.0, "events": {"xray": None, "protons": 20.0, "ovation": ov}})
    out.append({"name": "storm", "lat": OSLO[0], "lon": OSLO[1], "tlat": 61.22, "tlon": -149.9, "start": "2026-01-15T06:00:00Z",
                "hours": 12, "sfi": 180.0, "kp": 6.0, "step": 30})
    out.append({"name": "es", "lat": OSLO[0], "lon": OSLO[1], "tlat": 41.9, "tlon": 12.5, "start": "2026-06-20T12:00:00Z",
                "hours": 6, "sfi": 120.0, "kp": 1.0, "events": {"xray": None, "protons": None, "es": es_cells,
                           "es_sondes": [{"code": "X", "lat": 51.0, "lon": 12.0, "foes": 10.5, "time": "2026-06-20T11:50:00Z"}]}})
    out.append({"name": "nowcast", "lat": OSLO[0], "lon": OSLO[1], "tlat": 40.71, "tlon": -74.0, "start": "2026-10-11T05:00:00Z",
                "hours": 12, "sfi": 145.0, "kp": 2.0, "stations": stations})
    # Kalibrering: +12 dB på 20 og 15 m for DX-stier om natta (soltid 0–6), −8 dB på 30 m ellers.
    cal = {"snr": {"dx": {"20m": [[[12.0, 12.0]] * 3 if b < 2 else [[0.0, 0.0]] * 3 for b in range(8)],
                          "15m": [[[12.0, 12.0]] * 3 if b < 2 else [[0.0, 0.0]] * 3 for b in range(8)],
                          "30m": [[[-8.0, -8.0]] * 3 for _ in range(8)]}}}
    next(j for j in out if j["name"] == "tokyo")["cal"] = cal
    # Egen stasjon: QRP FT8 med kompromissantenne mot New York, og CW med beam (enkel modell) mot Alaska.
    ny = next(j for j in out if j["name"] == "new_york")
    out.append({**ny, "name": "station_ft8_qrp", "station": {"mode": "ft8", "power": 5, "gain": -6}})
    out.append({**next(j for j in out if j["name"] == "storm"), "name": "station_cw_beam",
                "station": {"mode": "cw", "power": 400, "gain": 8}})
    out.append({**ny, "name": "station_ssb", "cal": cal, "station": {"mode": "ssb"}})
    out.append({**ny, "name": "station_quiet", "station": {"mode": "cw", "power": 1000, "noise": "quiet"}})
    out.append({**ny, "name": "station_city", "cal": cal, "station": {"noise": "city"}})
    next(j for j in out if j["name"] == "new_york")["cal"] = cal
    # Kalibrering per strekning: −10 dB på 20 m for 5000–10 000 km utenom kvelden, +3 dB for 10 000–20 000 km.
    dist = {"bins": [[400, 1000, "eu"], [1000, 2500, "eu"], [2500, 5000, "dx"], [5000, 10000, "dx"], [10000, 20000, "dx"]],
            "delta": [{}, {}, {"20m": [1.0] * 8}, {"20m": [-10.0] * 6 + [0.0] * 2}, {"20m": [3.0] * 8, "15m": [4.0] * 8}]}
    for name in ("new_york", "tokyo"):
        j = next(j for j in out if j["name"] == name)
        out.append({**j, "name": f"{name}_dist", "cal": {**cal, "dist": dist}})
    # Bakkebølge og Es på kort hold: 40 km over sjø med vertikal, 120 km over land en sommerdag med Es,
    # og 420 km (mellom klassene) med FT8.
    near = model.destination(*OSLO, 200.0, 40.0)
    out.append({"name": "gw_sea_vertical", "lat": OSLO[0], "lon": OSLO[1], "tlat": near[0], "tlon": near[1],
                "start": "2026-12-08T00:00:00Z", "hours": 12, "step": 30, "sfi": 150.0, "kp": 2.0, "rows": rows(),
                "ground": "sea", "station": {"mode": "cw", "antenna": "vertical"}})
    mid = model.destination(*OSLO, 170.0, 120.0)
    out.append({"name": "gw_es_summer", "lat": OSLO[0], "lon": OSLO[1], "tlat": mid[0], "tlon": mid[1],
                "start": "2026-06-20T12:00:00Z", "hours": 6, "sfi": 120.0, "kp": 1.0, "rows": rows(),
                "station": {"mode": "ft8", "noise": "rural"},
                "events": {"xray": None, "protons": None, "es": [{**es_cells[0], "lat": 59.0, "lon": 11.0}],
                           "es_sondes": [{"code": "X", "lat": 59.5, "lon": 10.5, "foes": 8.0, "time": "2026-06-20T11:50:00Z"}]}})
    edge = model.destination(*OSLO, 250.0, 420.0)
    out.append({"name": "gw_edge", "lat": OSLO[0], "lon": OSLO[1], "tlat": edge[0], "tlon": edge[1],
                "start": "2026-06-20T12:00:00Z", "hours": 6, "sfi": 120.0, "kp": 1.0, "rows": rows(), "corners": corners(),
                "ground": "dry", "station": {"mode": "ft8"}})
    gw = next(j for j in out if j["name"] == "gw_sea_vertical")
    out.append({**gw, "name": "gw_calibrated", "ground": "land", "station": {"mode": "ssb"}, "cal": {"gw": {"offset_db": 12.5}}})
    for j in out:
        j["lats"], j["lons"] = voacap.LATS, voacap.LONS
    return out


def python(job):
    start = datetime.fromisoformat(job["start"].replace("Z", "+00:00"))
    kp_at = lambda _t: job["kp"]  # noqa: E731
    st = model.station_profile(job["station"].get("mode"), job["station"].get("power"), job["station"].get("gain"), job["station"].get("noise")) if "station" in job else None
    if st and job["station"].get("antenna"):
        st["antenna"] = job["station"]["antenna"]
    vc = model.voacap_at(job["lat"], job["lon"], job["rows"]) if "rows" in job else None
    fc = model.forecast(job["lat"], job["lon"], start, job["hours"], job["sfi"], kp_at, voacap=vc,
                        voacap_sfi=job.get("vsfi"), events=job.get("events"), step_minutes=job.get("step", 60), station=st)
    path = model.target_path(job["lat"], job["lon"], job["tlat"], job["tlon"])
    if job.get("ground"):
        path["ground"] = job["ground"]
    nc, corr = None, 1.0
    if "stations" in job:
        nc = model.nowcast_target(job["lat"], job["lon"], start, job["stations"], job["sfi"], kp_at, path)
        corr = nc
    vt = model.voacap_target(job["lat"], job["lon"], job["corners"], path["az"], path["km"]) if "corners" in job else None
    fc = model.add_target(fc, job["lat"], job["lon"], path, job["sfi"], kp_at, corr, vt, job.get("vsfi"), job.get("events"),
                          job.get("cal"), st)
    return {"path": path, "nc": nc, "corners": [list(c) for c in model.target_corners(job["lat"], job["lon"], job["lats"], job["lons"])],
            "fc": fc}


def run_js(job):
    script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const job = JSON.parse(require("fs").readFileSync(0, "utf8"));
const kpAt = () => job.kp, start = Date.parse(job.start);
const st = job.station ? m.stationProfile(job.station.mode, job.station.power, job.station.gain, job.station.noise) : null;
if (st && job.station.antenna) st.antenna = job.station.antenna;
const vc = job.rows ? m.voacapAt(job.lat, job.lon, job.rows) : null;
let fc = m.forecast(job.lat, job.lon, start, job.hours, job.sfi, kpAt, 1, vc, job.vsfi == null ? null : job.vsfi, job.events || null, [], job.step || 60, null, false, st);
const path = m.targetPath(job.lat, job.lon, job.tlat, job.tlon);
if (job.ground) path.ground = job.ground;
let nc = null, corr = 1;
if (job.stations) {{ nc = m.nowcastTarget(job.lat, job.lon, start, job.stations, job.sfi, kpAt, path); corr = nc; }}
const vt = job.corners ? m.voacapTarget(job.lat, job.lon, job.corners, path.az, path.km) : null;
fc = m.addTarget(fc, job.lat, job.lon, path, job.sfi, kpAt, corr, vt, job.vsfi == null ? null : job.vsfi, job.events || null, job.cal || null, st);
process.stdout.write(JSON.stringify({{path, nc, corners: m.targetCorners(job.lat, job.lon, job.lats, job.lons), fc}}));
"""
    res = subprocess.run(["node", "-e", script], input=json.dumps(job), capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def run_php(job):
    res = subprocess.run(["php", str(PHP_RUNNER)], input=json.dumps(job), capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def _compare(py, other, name):
    for k in ("km", "hops", "hop_km", "class"):
        assert py["path"][k] == other["path"][k], (name, k)
    assert py["path"]["az"] == pytest.approx(other["path"]["az"], abs=0.11)
    assert py["path"]["m"] == pytest.approx(other["path"]["m"], abs=0.002)
    assert py["corners"] == other["corners"], name
    if py["nc"]:
        assert other["nc"]["factor"] == pytest.approx(py["nc"]["factor"], abs=0.0015)
    assert len(py["fc"]) == len(other["fc"])
    for a, b in zip(py["fc"], other["fc"]):
        pa, pb = a["paths"]["target"], b["paths"]["target"]
        assert pa["muf"] == pytest.approx(pb["muf"], abs=0.02) and pa["luf"] == pytest.approx(pb["luf"], abs=0.02), (name, a["time"])
        assert pa["bands"] == pb["bands"], (name, a["time"])
        assert pa.get("groundwave") == pb.get("groundwave"), (name, a["time"])
        assert pa.get("grayline") == pb.get("grayline"), (name, a["time"])
        assert ("absorb" in pa) == ("absorb" in pb), (name, a["time"])
        if "absorb" in pa:
            assert pa["absorb"]["cause"] == pb["absorb"]["cause"] and abs(pa["absorb"]["k"] - pb["absorb"]["k"]) <= 1, (name, a["time"])
        assert [e["end"] for e in pa.get("grayline_at", [])] == [e["end"] for e in pb.get("grayline_at", [])], (name, a["time"])


@pytest.mark.parametrize("job", _jobs(), ids=lambda j: j["name"])
def test_js_target_matches_python(job):
    _compare(python(job), run_js(job), job["name"])


@pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")
@pytest.mark.parametrize("job", _jobs(), ids=lambda j: j["name"])
def test_php_target_matches_python(job):
    _compare(python(job), run_php(job), job["name"])
