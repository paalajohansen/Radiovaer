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
