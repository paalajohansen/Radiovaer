import json
from datetime import datetime, timezone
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
    assert model.nowcast(-33.87, 151.21, NOW, st, 145, kp2) == {"factor": 1.0, "stations": []}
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
