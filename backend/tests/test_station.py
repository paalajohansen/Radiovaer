"""Din egen stasjon (effekt, antenne, modus): station_profile og hvordan den flytter prognosen.

Paritet mot PHP (lib/model.php) og nettleseren (model.js) sjekkes også her.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from radiovaer import model
from tests.test_php_parity import WSPR_TIME, _iso, compare, rows, wspr_cells

MODEL_JS = Path(__file__).resolve().parents[2] / "frontend" / "model.js"
START = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
OSLO = (59.91, 10.75)


def fc(station, **kw):
    vc = model.voacap_at(*OSLO, rows())
    return model.forecast(*OSLO, START, 24, 140, lambda _t: 2, voacap=vc, voacap_sfi=140, station=station, **kw)


def ratings(hours):
    return [[b["rating"] for p in h["paths"].values() for b in p["bands"].values()] for h in hours]


def test_profile_reference_and_weakest_direction():
    assert model.station_profile() is None
    ref = model.station_profile(None, 100, 2)
    assert ref["db"] == 0 and ref["levels"] == list(model.SNR_LEVELS)
    qrp = model.station_profile("ft8", 5, -6)
    assert qrp["tx"] == -21.0 and qrp["rx"] == -8.0 and qrp["db"] == -21.0 and qrp["levels"] == [13.0, 23.0, 33.0]
    # Mer enn 100 W hjelper bare motstasjonen; antennen teller begge veier.
    big = model.station_profile("cw", 1000, 8)
    assert big["tx"] == 16.0 and big["rx"] == 6.0 and big["db"] == 6.0
    assert model.station_profile("SSB")["mode"] == "ssb"
    with pytest.raises(ValueError):
        model.station_profile("rtty")
    # Utenfor gyldig område klippes verdiene.
    assert model.station_profile(None, 1e6, 99)["power"] == 1500.0


def test_reference_station_changes_nothing():
    assert fc(None) == fc(model.station_profile(None, 100, 2))


def test_more_gain_never_lowers_a_band():
    lo, hi = ratings(fc(model.station_profile("ssb", 100, -6))), ratings(fc(model.station_profile("ssb", 100, 10)))
    assert all(a <= b for ra, rb in zip(lo, hi) for a, b in zip(ra, rb))
    assert lo != hi


def test_ft8_is_easier_than_cw_which_is_easier_than_ssb():
    f, c, s = (ratings(fc(model.station_profile(m))) for m in ("ft8", "cw", "ssb"))
    assert all(a >= b >= d for x, y, z in zip(f, c, s) for a, b, d in zip(x, y, z))
    assert f != s


def test_luf_follows_mode():
    # Svakere krav (FT8) gir lavere eller lik LUF enn SSB.
    f, s = fc(model.station_profile("ft8")), fc(model.station_profile("ssb"))
    for a, b in zip(f, s):
        for pid in a["paths"]:
            assert a["paths"][pid]["luf"] <= b["paths"][pid]["luf"] + 1e-9


def test_simple_model_shifts_open_bands_only():
    assert model.station_steps(None) == 0
    assert model.station_steps(model.station_profile("ft8")) == 1
    assert model.station_steps(model.station_profile("ssb", 10, 0)) == -2
    pd = {"bands": {"a": {"rating": 0, "es": False}, "b": {"rating": 1, "es": True}, "c": {"rating": 3, "es": False}}}
    up = model.apply_station_simple(json.loads(json.dumps(pd)), model.station_profile("ft8"))
    assert [v["rating"] for v in up["bands"].values()] == [0, 2, 3]
    down = model.apply_station_simple(json.loads(json.dumps(pd)), model.station_profile("ssb", 10, 0))
    assert down["bands"]["b"] == {"rating": 0, "es": False} and down["bands"]["c"]["rating"] == 1
    base = ratings(model.forecast(*OSLO, START, 12, 140, lambda _t: 2))
    ft8 = ratings(model.forecast(*OSLO, START, 12, 140, lambda _t: 2, station=model.station_profile("ft8")))
    ssb = ratings(model.forecast(*OSLO, START, 12, 140, lambda _t: 2, station=model.station_profile("ssb", 10, 0)))
    assert all(f >= b >= d for x, y, z in zip(ft8, base, ssb) for f, b, d in zip(x, y, z))


def test_spot_obs_uses_station():
    cells = wspr_cells()
    base = model.wspr_nowcast(*OSLO, cells)
    ssb = model.wspr_nowcast(*OSLO, cells, model.station_profile("ssb", 5, 0))
    for pid, bands in base.items():
        for band, o in bands.items():
            s = ssb[pid][band]
            assert s["snr"] == o["snr"]  # SNR er fortsatt dB-Hz ved 100 W
            if o["obs"] is not None and o["obs"] > 0:
                # Holder ikke styrken til «svakt» i SSB med 5 W, løfter spottene ikke ratingen.
                if s.get("weak"):
                    assert s["obs"] is None and not s["open"]
                else:
                    assert 1 <= s["obs"] <= o["obs"]


STATIONS = [{"mode": "ft8", "power": 5, "gain": -6}, {"mode": "cw", "power": 400, "gain": 8},
            {"mode": "ssb", "power": 100, "gain": 2}, {"power": 50},
            {"mode": "cw", "power": 1000, "gain": 5, "noise": "quiet"}, {"noise": "city"}, {"power": 400, "noise": -8}]


@pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")
@pytest.mark.parametrize("station", STATIONS)
def test_php_matches_python(station):
    compare({"lat": 59.91, "lon": 10.75, "start": "2026-12-01T18:00:00Z", "hours": 12, "sfi": 150, "kp": 2, "step": 30,
             "rows": rows(), "vsfi": 140, "wspr": wspr_cells(), "wspr_time": _iso(WSPR_TIME), "station": station})
    compare({"lat": 69.65, "lon": 18.96, "start": "2026-01-15T06:00:00Z", "hours": 12, "sfi": 180, "kp": 6,
             "station": station})


@pytest.mark.parametrize("station", STATIONS)
def test_js_matches_python(station):
    job = {"lat": 59.91, "lon": 10.75, "start": "2026-12-01T18:00:00Z", "hours": 12, "sfi": 150, "kp": 2,
           "rows": rows(), "wspr": wspr_cells(), "wspr_time": _iso(WSPR_TIME), "station": station}
    script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const job = JSON.parse(require("fs").readFileSync(0, "utf8"));
const st = m.stationProfile(job.station.mode, job.station.power, job.station.gain, job.station.noise);
const vc = m.voacapAt(job.lat, job.lon, job.rows);
const out = {{ st: st, simple: m.forecast(job.lat, job.lon, Date.parse(job.start), job.hours, job.sfi, () => job.kp,
  1, null, null, null, [], 30, null, false, st) }};
const fc = m.forecast(job.lat, job.lon, Date.parse(job.start), job.hours, job.sfi, () => job.kp, 1, vc, 140, null, [], 30, null, false, st);
out.wn = m.wsprNowcast(job.lat, job.lon, job.wspr, st);
out.fc = m.applyWspr(fc, out.wn, Date.parse(job.wspr_time));
process.stdout.write(JSON.stringify(out));
"""
    js = json.loads(subprocess.run(["node", "-e", script], input=json.dumps(job), capture_output=True, text=True,
                                   check=True).stdout)
    s = job["station"]
    st = model.station_profile(s.get("mode"), s.get("power"), s.get("gain"), s.get("noise"))
    assert js["st"] == json.loads(json.dumps(st))
    start = datetime.fromisoformat(job["start"].replace("Z", "+00:00"))
    simple = model.forecast(job["lat"], job["lon"], start, 12, 150, lambda _t: 2, step_minutes=30, station=st)
    vc = model.voacap_at(job["lat"], job["lon"], job["rows"])
    py = model.forecast(job["lat"], job["lon"], start, 12, 150, lambda _t: 2, voacap=vc, voacap_sfi=140,
                        step_minutes=30, station=st)
    wn = model.wspr_nowcast(job["lat"], job["lon"], job["wspr"], st)
    py = model.apply_wspr(py, wn, WSPR_TIME)
    assert js["wn"] == json.loads(json.dumps(wn))
    for got, want in ((js["simple"], simple), (js["fc"], py)):
        assert len(want) == len(got)
        for a, b in zip(want, got):
            for pid in a["paths"]:
                assert a["paths"][pid]["bands"] == b["paths"][pid]["bands"], (a["time"], pid)
                assert abs(a["paths"][pid]["luf"] - b["paths"][pid]["luf"]) < 0.02


# ---------- Støymiljø (ITU-R P.372) ----------

WINTER_NIGHT = datetime(2026, 1, 15, 23, tzinfo=timezone.utc)
SUMMER_NIGHT = datetime(2026, 7, 15, 23, tzinfo=timezone.utc)


def test_noise_value():
    assert model.noise_value(None) is None and model.noise_value("") is None
    assert model.noise_value("City") == "city" and model.noise_value("-6,5") == -6.5
    assert model.noise_value(99) == 45.0
    with pytest.raises(ValueError):
        model.noise_value("storby")


def test_noise_delta_against_residential():
    assert all(x == 0 for x in model.noise_delta("residential", 60, 10, WINTER_NIGHT).values())
    city = model.noise_delta("city", 60, 10, WINTER_NIGHT)
    assert all(-4.4 <= x <= -4.0 for x in city.values())
    # Som tallet: +6 dB over boligstrøk er 6 dB dårligere når menneskeskapt støy dominerer.
    assert -6.1 <= model.noise_delta(6, 60, 10, WINTER_NIGHT)["20m"] <= -5.5
    quiet = model.noise_delta("quiet", 60, 10, WINTER_NIGHT)
    assert quiet["80m"] > 13


def test_atmospheric_noise_limits_quiet_qth():
    # Sommernatt gir mer tordenværstøy enn vinternatt, mest på de lave båndene.
    w, s = (model.noise_delta("quiet", 60, 10, t) for t in (WINTER_NIGHT, SUMMER_NIGHT))
    assert s["160m"] < w["160m"] - 2
    assert s["160m"] < s["40m"]
    # I tropene om natta dominerer den atmosfæriske støyen: by eller land betyr lite på 80 m.
    trop = datetime(2026, 1, 15, 3, tzinfo=timezone.utc)
    assert abs(model.noise_delta("city", -10, -50, trop)["80m"]) < 1.5
    assert model.noise_delta("quiet", -10, -50, trop)["80m"] < 2


def test_station_at_takes_weakest_direction():
    st = model.station_profile(None, None, None, "quiet")
    assert st["noise"] == "quiet" and st["db"] == 0.0
    at = model.station_at(st, 60, 10, WINTER_NIGHT)
    # 100 W: du hører bedre, men motstasjonen hører deg ikke bedre.
    assert all(x == 0.0 for x in at["bands_db"].values())
    big = model.station_at(model.station_profile(None, 1000, None, "quiet"), 60, 10, WINTER_NIGHT)
    assert big["bands_db"]["80m"] == 10.0
    city = model.station_at(model.station_profile(None, None, None, "city"), 60, 10, WINTER_NIGHT)
    assert city["bands_db"]["80m"] == city["noise_db"]["80m"] < -4
    assert model.station_at(model.station_profile("ft8", None, None, "residential"), 60, 10, WINTER_NIGHT).get("bands_db") is None


def test_noisy_qth_lowers_forecast():
    vc = model.voacap_at(*OSLO, rows())
    def fc(st):
        return ratings(model.forecast(*OSLO, START, 12, 150, lambda _t: 2, voacap=vc, voacap_sfi=140, station=st))
    ref, noisy = fc(None), fc(model.station_profile(None, None, None, 15))
    assert noisy <= ref and noisy < ref
    hours = model.forecast(*OSLO, START, 2, 150, lambda _t: 2, voacap=vc, voacap_sfi=140,
                           station=model.station_profile(None, None, None, "city"))
    assert "noise_db" in hours[0] and "noise_db" not in model.forecast(*OSLO, START, 1, 150, lambda _t: 2)[0]
