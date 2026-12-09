from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

from radiovaer import model
from radiovaer.ionosondes import parse_stations

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 10, 11, 5, 0, tzinfo=timezone.utc)
OSLO = (59.91, 10.75)


def stations():
    return parse_stations(json.loads((FIX / "kc2g_stations.json").read_text()), NOW)


def kp2(_t):
    return 2


def test_parse_keeps_latest_good_measurement_per_station():
    st = stations()
    assert [s["code"] for s in st] == ["JR055", "TR169"]
    tromso = st[1]
    assert tromso["fof2"] == 3.35 and tromso["time"] == "2026-10-11T04:34:29Z"
    assert tromso["lat"] == 69.6 and tromso["lon"] == 19.2


def test_nowcast_follows_measurement_direction():
    st = stations()
    base = model.nowcast(*OSLO, NOW, st, 145, kp2)
    assert base["stations"] and 0.5 <= base["factor"] <= 1.8
    # Doble målt foF2 skal gi høyere faktor enn halvert.
    high = [dict(s, fof2=s["fof2"] * 2) for s in st]
    low = [dict(s, fof2=s["fof2"] / 2) for s in st]
    assert model.nowcast(*OSLO, NOW, high, 145, kp2)["factor"] > base["factor"] > model.nowcast(*OSLO, NOW, low, 145, kp2)["factor"]


def test_nowcast_ignores_far_and_old_stations():
    st = stations()
    assert model.nowcast(-33.87, 151.21, NOW, st, 145, kp2) == {"factor": 1.0, "stations": [], "profile": None, "tec": None}
    later = datetime(2026, 10, 11, 9, 0, tzinfo=timezone.utc)
    assert model.nowcast(*OSLO, later, st, 145, kp2)["factor"] == 1.0


def test_correction_raises_muf_now_and_fades():
    plain = model.forecast(*OSLO, NOW, 24, 145, kp2)
    boosted = model.forecast(*OSLO, NOW, 24, 145, kp2, correction=1.3)
    r0 = boosted[0]["paths"]["dx"]["muf"] / plain[0]["paths"]["dx"]["muf"]
    r23 = boosted[23]["paths"]["dx"]["muf"] / plain[23]["paths"]["dx"]["muf"]
    assert abs(r0 - 1.3) < 0.01
    assert 1.0 < r23 < 1.05


def synthetic(code, lat, lon, ratio, sfi=145):
    """En ionosonde som måler `ratio` ganger modellens foF2 akkurat nå."""
    t = NOW.replace(minute=0)
    return {"code": code, "name": code, "lat": lat, "lon": lon, "cs": 100,
            "time": t.isoformat().replace("+00:00", "Z"),
            "fof2": round(model.iono(lat, lon, t, sfi, 2).fof2 * ratio, 3)}


def test_path_nowcast_uses_stations_where_the_signal_reflects():
    # Høy foF2 over Sør-Tyskland (midtveis Oslo–Alpene), lav over Oslo.
    st = [synthetic("OSL", 59.9, 10.7, 0.7), synthetic("MID", 54.1, 11.0, 1.4)]
    nc = model.nowcast_paths(*OSLO, NOW, st, 145, kp2)
    assert nc["nvis"]["factor"] < 0.9  # nær: Oslo-sonden dominerer
    assert nc["eu"]["factor"] > nc["nvis"]["factor"]
    assert nc["dx"]["stations"] == [] or nc["dx"]["factor"] != nc["nvis"]["factor"]


def test_path_nowcast_shrinks_toward_model_when_coverage_is_thin():
    one_far = [synthetic("FAR", 47.0, 35.0, 1.6)]  # bare én sonde, langt fra de fleste kontrollpunktene
    nc = model.nowcast_paths(*OSLO, NOW, one_far, 145, kp2)
    assert 1.0 < nc["eu"]["factor"] < 1.3
    assert nc["nvis"]["factor"] == 1.0  # over 2000 km fra Oslo


def test_forecast_accepts_one_correction_per_path():
    start = NOW
    same = model.forecast(*OSLO, start, 3, 145, kp2, correction=1.3)
    per = model.forecast(*OSLO, start, 3, 145, kp2, correction={"nvis": 1.3, "eu": 1.3, "dx": 1.3})
    assert same == per
    mixed = model.forecast(*OSLO, start, 1, 145, kp2, correction={"nvis": 1.0, "eu": 1.3, "dx": 0.7})[0]
    plain = model.forecast(*OSLO, start, 1, 145, kp2)[0]
    assert mixed["paths"]["nvis"] == plain["paths"]["nvis"]
    assert mixed["paths"]["eu"]["muf"] > plain["paths"]["eu"]["muf"] > 0
    assert mixed["paths"]["dx"]["muf"] < plain["paths"]["dx"]["muf"]


def test_parse_stations_keeps_hmf2():
    st = {s["code"]: s for s in stations()}
    assert st["JR055"]["hmf2"] == 266.4 and st["TR169"]["hmf2"] == 177.9
    assert st["JR055"]["hf2"] == 227.5


# ---------- Døgnprofil og MUF(3000) ----------

def flat_profile(v, mufd=None):
    return {"f": [v] * model.PROFILE_SLOTS, "u": [mufd if mufd is not None else v] * model.PROFILE_SLOTS}


def test_dx_follows_measured_muf3000_not_only_fof2():
    # Samme foF2-forhold, men målt MUF(3000) 20 % over modellens: DX skal opp, nær ikke.
    st = synthetic("MID", 54.1, 11.0, 1.0)
    st["mufd"] = round(st["fof2"] * model.M3000_REF * 1.2, 3)
    nc = model.nowcast_paths(*OSLO, NOW, [st], 145, kp2)
    assert nc["nvis"]["factor"] == 1.0 or abs(nc["nvis"]["factor"] - 1.0) < 0.01
    assert nc["dx"]["factor"] > nc["eu"]["factor"] > 1.0


def test_profile_is_interpolated_and_used_when_no_fresh_measurement():
    old = synthetic("OSL", 59.9, 10.7, 1.0)
    old["time"] = "2026-10-10T05:00:00Z"  # et døgn gammel: ikke fersk
    old["profile"] = flat_profile(0.2)
    nc = model.nowcast(*OSLO, NOW, [old], 145, kp2)
    assert nc["stations"] == [] and nc["factor"] == 1.0
    assert nc["profile"][0] == 0.2
    plain = model.forecast(*OSLO, NOW, 6, 145, kp2)
    prof = model.forecast(*OSLO, NOW, 6, 145, kp2, correction={"nvis": nc, "eu": 1.0, "dx": 1.0})
    for a, b in zip(plain, prof):
        assert abs(b["paths"]["nvis"]["muf"] / a["paths"]["nvis"]["muf"] - math.exp(0.2)) < 0.01


def test_forecast_moves_from_measurement_to_profile():
    st = synthetic("OSL", 59.9, 10.7, 1.4)
    st["profile"] = flat_profile(math.log(0.9))
    nc = model.nowcast_paths(*OSLO, NOW, [st], 145, kp2)
    plain = model.forecast(*OSLO, NOW, 25, 145, kp2)
    fc = model.forecast(*OSLO, NOW, 25, 145, kp2, correction=nc)
    r = [b["paths"]["nvis"]["muf"] / a["paths"]["nvis"]["muf"] for a, b in zip(plain, fc)]
    assert abs(r[0] - 1.4) < 0.02
    assert abs(r[24] - 0.9) < 0.01  # et døgn fram: profilen alene
    assert r[0] > r[3] > r[24]


def test_profile_from_history():
    from radiovaer.ionosondes import add_rows, profile, update_history
    now = datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc)
    lat, lon = 54.6, 13.4
    meas = []
    for d in range(0, 6):
        t = now - timedelta(days=d, minutes=3)
        mod = model.iono(lat, lon, t.replace(minute=0, second=0) + timedelta(minutes=0), 120, 2).fof2
        meas.append({"time": t.strftime("%Y-%m-%dT%H:%M:%S"), "fof2": mod * 1.25, "mufd": mod * model.M3000_REF, "cs": 80})
    raw = [{"station": {"code": "JR055", "name": "Juliusruh", "id": 10, "latitude": "54.6", "longitude": "13.4"},
            "time": meas[0]["time"], "fof2": meas[0]["fof2"], "mufd": meas[0]["mufd"], "cs": 80}]
    hist = update_history(None, raw, now, lambda sid, since: meas)
    rows = hist["stations"]["JR055"]["rows"]
    assert len(rows) == 6 and min(rows) >= "2026-12-02T20:00:00Z"
    prof = profile(hist["stations"]["JR055"], now, 120, kp2)
    k = model.profile_slot(now)
    assert abs(prof["f"][k] - math.log(1.25)) < 0.01 and abs(prof["u"][k]) < 0.01
    assert sum(v is not None for v in prof["f"]) == 1
    # Samme halvtime med to målinger: medianen (her den midterste av tre) beholdes.
    r = {}
    add_rows(r, [{"time": "2026-12-08T10:01:00", "fof2": x, "mufd": None, "cs": 90} for x in (3.0, 5.0, 4.0)])
    assert r == {"2026-12-08T10:00:00Z": [4.0, None, 90]}
