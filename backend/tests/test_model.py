from __future__ import annotations

from datetime import datetime, timezone

from radiovaer import model
from radiovaer.geocode import from_locator, parse_direct, to_locator

OSLO = (59.91, 10.75)


def at(*args):
    return datetime(*args, tzinfo=timezone.utc)


def test_ssn_from_sfi_inverts_formula():
    for r in (0, 50, 100, 200):
        sfi = 63.7 + 0.728 * r + 0.00089 * r * r
        assert abs(model.ssn_from_sfi(sfi) - r) < 0.01
    assert model.ssn_from_sfi(60) == 0


def test_sun_is_up_at_noon_and_down_at_midnight_in_oslo():
    assert model.sun_cos(*OSLO, at(2026, 6, 21, 11)) > 0.8
    assert model.sun_cos(*OSLO, at(2026, 12, 21, 23)) < -0.5


def test_geomag_lat_is_higher_than_geographic_in_norway():
    assert 56 < model.geomag_lat(*OSLO) < 62
    assert model.geomag_lat(69.65, 18.96) > 66


def test_day_fof2_beats_night_and_rises_with_solar_flux():
    day = model.iono(*OSLO, at(2026, 10, 11, 12), 145, 2)
    night = model.iono(*OSLO, at(2026, 10, 11, 2), 145, 2)
    assert day.fof2 > night.fof2 * 1.5
    low = model.iono(*OSLO, at(2026, 10, 11, 12), 70, 2)
    assert day.fof2 > low.fof2


def test_storm_lowers_muf_and_raises_luf_in_the_north():
    t = at(2026, 10, 11, 12)
    calm = model.iono(69.65, 18.96, t, 145, 1)
    storm = model.iono(69.65, 18.96, t, 145, 7)
    dx = model.PATHS[2]
    assert model.path_freqs(storm, dx)[0] < model.path_freqs(calm, dx)[0]
    # Nordlysdempningen kommer langs banen i forecast(): høyere LUF i Tromsø under storm.
    calm_fc = model.forecast(69.65, 18.96, t, 1, 145, lambda _t: 1)[0]["paths"]["dx"]
    storm_fc = model.forecast(69.65, 18.96, t, 1, 145, lambda _t: 7)[0]["paths"]["dx"]
    assert storm_fc["luf"] > calm_fc["luf"] and "aurora" in storm_fc["absorb"]["cause"]


def test_rate_boundaries():
    assert model.rate(30, muf=25, luf=5) == 0
    assert model.rate(3, muf=25, luf=5) == 0
    assert model.rate(14, muf=30, luf=5) == 3
    assert model.rate(24, muf=25, luf=5) == 1


def test_forecast_shape_and_daytime_high_bands():
    hours = model.forecast(*OSLO, at(2026, 10, 11, 0), 24, 150, lambda _t: 2)
    assert len(hours) == 24
    noon = hours[12]["paths"]["dx"]["bands"]
    midnight = hours[0]["paths"]["dx"]["bands"]
    assert noon["15m"]["rating"] > midnight["15m"]["rating"]
    assert midnight["80m"]["rating"] >= 2
    assert hours[0]["time"] == "2026-10-11T00:00:00Z"


def test_sporadic_e_only_in_summer_for_europe_path():
    summer = model.forecast(*OSLO, at(2026, 6, 15, 12), 1, 70, lambda _t: 2)[0]
    winter = model.forecast(*OSLO, at(2026, 12, 15, 12), 1, 70, lambda _t: 2)[0]
    assert summer["paths"]["eu"]["bands"]["6m"]["es"] is True
    assert winter["paths"]["eu"]["bands"]["6m"]["es"] is False
    assert summer["paths"]["dx"]["bands"]["6m"]["es"] is False


def test_locator_roundtrip():
    lat, lon = from_locator("JP20")
    assert to_locator(lat, lon)[:4] == "JP20"
    assert to_locator(59.91, 10.75) == "JO59jv"
    lat, lon = from_locator("jo59jv")
    assert abs(lat - 59.9) < 0.1 and abs(lon - 10.75) < 0.1


def test_parse_direct():
    assert parse_direct("59,9 10,7")["lat"] == 59.9
    assert parse_direct("JO59")["kind"] == "lokator"
    assert parse_direct("Bergen") is None
    assert parse_direct("100, 10") is None


# ---------- Gråsone ----------

def test_grayline_at_sunrise_and_sunset_in_oslo():
    from datetime import datetime, timezone
    from radiovaer import model as m
    day = [datetime(2026, 12, 8, h, mi, tzinfo=timezone.utc) for h in range(24) for mi in (0, 30)]
    gl = {t.strftime("%H:%M"): m.grayline(59.91, 10.75, t) for t in day}
    assert gl["08:00"]["phase"] == "sunrise" and gl["14:30"]["phase"] == "sunset"
    assert gl["11:00"] is None and gl["00:00"] is None


def test_grayline_not_all_day_in_polar_night_or_midnight_sun():
    from datetime import datetime, timedelta, timezone
    from radiovaer import model as m
    for start in (datetime(2026, 12, 21, tzinfo=timezone.utc), datetime(2026, 6, 21, tzinfo=timezone.utc)):
        n = sum(1 for k in range(48) if m.grayline(69.65, 18.96, start + timedelta(minutes=30 * k)))
        assert n <= 6, start


def test_grayline_lifts_low_bands_for_dx_only():
    from datetime import datetime, timezone
    from radiovaer import model as m
    t = datetime(2026, 12, 8, 7, 30, tzinfo=timezone.utc)
    base = m.forecast(59.91, 10.75, t, 1, 140, lambda _t: 2, step_minutes=30)[0]
    assert base["grayline"]["phase"] == "sunrise"
    assert base["paths"]["dx"]["grayline"] == ["40m", "60m", "80m", "160m"]
    assert "grayline" not in base["paths"]["nvis"]
    # Uten gråsone-løftet: samme tid med terminatoren skrudd av.
    orig = m.grayline
    m.grayline = lambda *_a: None
    try:
        plain = m.forecast(59.91, 10.75, t, 1, 140, lambda _t: 2, step_minutes=30)[0]
    finally:
        m.grayline = orig
    for b in ("40m", "80m", "160m"):
        assert base["paths"]["dx"]["bands"][b]["rating"] == min(3, plain["paths"]["dx"]["bands"][b]["rating"] + 1)
    assert base["paths"]["dx"]["bands"]["20m"] == plain["paths"]["dx"]["bands"]["20m"]
    assert base["paths"]["nvis"]["bands"] == plain["paths"]["nvis"]["bands"]


def test_no_grayline_lift_under_aurora():
    from radiovaer import model as m
    pd = {"muf": 10.0, "luf": 2.0, "bands": {b.name: {"rating": 1, "es": False} for b in m.BANDS}}
    out = m.apply_grayline(pd, aurora=True)
    assert out["grayline"] == [] and all(v["rating"] == 1 for v in out["bands"].values())
