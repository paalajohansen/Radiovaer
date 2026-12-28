"""Bakkebølge og sporadisk E på kort hold: fysikken og virkningen mot et mål."""

from __future__ import annotations

import copy
from datetime import datetime, timezone

import pytest

from radiovaer import model

OSLO = (59.91, 10.75)
DEC = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
JUNE = datetime(2026, 6, 20, 17, tzinfo=timezone.utc)


def test_field_falls_with_distance_and_frequency_and_is_strongest_over_sea():
    f = model.groundwave_field
    assert f(3.65, 10) > f(3.65, 30) > f(3.65, 100) > f(3.65, 300)
    assert f(1.85, 50) > f(7.1, 50) > f(14.2, 50) > f(28.5, 50)
    assert f(14.2, 50, "sea") > f(14.2, 50, "land") + 30 > f(14.2, 50, "dry") + 30
    # Nær senderen er det nesten fri romutbredelse (300 mV/m på 1 km = 109,5 dBµV/m).
    assert f(1.85, 1, "sea") == pytest.approx(109.5, abs=1)
    # Over sjø når 160 m mye lenger enn 10 m (jordkrumningen og ledningsevnen).
    assert f(1.85, 300, "sea") - f(28.5, 300, "sea") > 25


def test_snr_explains_local_ft8_on_20m_but_not_ssb():
    # 30 km over land en desemberdag: FT8 går (som spottene viste), SSB med dipoler ikke.
    hours = [{"time": "2026-12-28T12:00:00Z", "paths": {}}]
    st = {"ft8": model.station_profile("ft8"), "ssb": model.station_profile("ssb")}
    out = {}
    for mode, s in st.items():
        pd = {"muf": 3.0, "luf": 2.0, "bands": {b.name: {"rating": 0, "es": False} for b in model.BANDS}}
        out[mode] = model.apply_groundwave(pd, 30.0, None, *OSLO, DEC, s)
    ft8, ssb = out["ft8"]["bands"]["20m"], out["ssb"]["bands"]["20m"]
    assert ft8["rating"] >= 1 and ft8.get("gw") is True and ft8["gw_p"] > 70
    assert ssb["rating"] == 0 and "gw" not in ssb and ssb["gw_p"] < 10
    assert out["ft8"]["groundwave"]["ground"] == "land" and hours


def test_vertical_antennas_and_sea_help_and_far_targets_get_nothing():
    pd = lambda: {"muf": 3.0, "luf": 2.0, "bands": {b.name: {"rating": 0, "es": False} for b in model.BANDS}}  # noqa: E731
    base = model.apply_groundwave(pd(), 60.0, None, *OSLO, DEC, None)["groundwave"]["snr"]["40m"]
    vert = {**model.station_profile(None, 100, 0), "antenna": "vertical", "remote": {"antenna": "vertical"}}
    v = model.apply_groundwave(pd(), 60.0, None, *OSLO, DEC, vert)["groundwave"]["snr"]["40m"]
    assert v - base == pytest.approx(2 * model.GW_HPOL_DB - 2, abs=0.11)  # 0 dBi mot 2 dBi
    sea = model.apply_groundwave(pd(), 60.0, "sea", *OSLO, DEC, None)["groundwave"]["snr"]["40m"]
    assert sea > base + 30
    far = model.apply_groundwave(pd(), 800.0, "sea", *OSLO, DEC, None)
    assert "groundwave" not in far and all("gw_p" not in c for c in far["bands"].values())


def test_groundwave_does_not_depend_on_time_of_day_except_noise():
    pd = lambda: {"muf": 3.0, "luf": 2.0, "bands": {b.name: {"rating": 0, "es": False} for b in model.BANDS}}  # noqa: E731
    noon = model.apply_groundwave(pd(), 40.0, None, *OSLO, DEC, None)["groundwave"]["snr"]["20m"]
    night = model.apply_groundwave(pd(), 40.0, None, *OSLO, DEC.replace(hour=0), None)["groundwave"]["snr"]["20m"]
    assert abs(noon - night) < 3  # på 20 m er det menneskeskapt støy, ikke tordenvær, som teller


def test_es_needs_higher_foes_on_short_paths():
    c = model.es_climate
    # Samme sky: 10 m på 1300 km (foEs 5,9) er vanlig om sommeren, 10 m på 30 km (foEs 28) skjer ikke.
    assert c(*OSLO, JUNE, 28.5, model.ES_EU_KM) > 0.3
    assert c(*OSLO, JUNE, 28.5, 30) < 0.001
    # 40 m rett opp krever foEs 7,1 MHz: av og til en sommerkveld, nesten aldri i desember.
    assert 0.15 < c(*OSLO, JUNE, 7.1, 30) < 0.5
    assert c(*OSLO, DEC, 7.1, 30) < 0.1 and model.es_rating(c(*OSLO, DEC, 7.1, 30)) == 0
    # 20 m rett opp (foEs 14) er svært sjelden, så Es forklarer ikke 20 m på 30 km i desember.
    assert c(*OSLO, JUNE, 14.2, 30) < 0.03 and c(*OSLO, DEC, 14.2, 30) < 0.005
    # Europa-avstanden er som før (samme tall som tabellene ble satt for).
    assert c(*OSLO, JUNE, 50.2) == pytest.approx((28 / 50.2) ** 1.2 * c(*OSLO, JUNE, 28.0), rel=1e-9)
    # Lengre enn Europa-hoppet trengs lavere foEs.
    assert c(*OSLO, JUNE, 50.2, 2000) > c(*OSLO, JUNE, 50.2, 1300) > c(*OSLO, JUNE, 50.2, 700)


def test_es_cell_on_10m_supports_40m_short_skip_but_only_partly_overhead():
    t = JUNE
    cell = [{"mhz": 28.1, "lat": OSLO[0], "lon": OSLO[1], "n": 4, "time": "2026-06-20T16:50:00Z"}]
    at500 = model.es_prob([OSLO], t, 7.1, 500, model.es_climate(*OSLO, t, 7.1, 500), cell, None)
    at30 = model.es_prob([OSLO], t, 7.1, 30, model.es_climate(*OSLO, t, 7.1, 30), cell, None)
    assert at500 > 0.8 and at30 < at500


def test_short_target_gets_es_and_groundwave_but_not_below_luf():
    kp = lambda _t: 2  # noqa: E731
    ev = {"es": [{"mhz": 28.1, "lat": OSLO[0] + 1, "lon": OSLO[1], "n": 4, "time": "2026-06-20T16:55:00Z"}]}
    fc = model.forecast(*OSLO, JUNE, 6, 150, kp, events=ev)
    tlat, tlon = model.destination(*OSLO, 0.0, 250.0)
    path = model.target_path(*OSLO, tlat, tlon)
    assert path["class"] == "nvis"
    out = model.add_target(copy.deepcopy(fc), *OSLO, path, 150, kp, events=ev)
    tg = out[0]["paths"]["target"]
    assert tg["bands"]["40m"]["es_p"] > 50  # skyen bærer 40 m på 250 km
    assert "es_p" not in tg["bands"]["60m"] and "groundwave" in tg
    for h in out:
        for b in model.BANDS:
            c = h["paths"]["target"]["bands"][b.name]
            if b.mhz < h["paths"]["target"]["luf"] and "es_p" in c:
                assert c["es_p"] == 0


def test_blend_keeps_groundwave_flag_with_most_weight():
    mk = lambda r, gw: {"paths": {"target": {"muf": 5.0, "luf": 2.0, "bands": {  # noqa: E731
        b.name: {"rating": r, "es": False, "gw_p": 80 if gw else 0, **({"gw": True} if gw else {})} for b in model.BANDS}}}}
    out = model.blend_target([([mk(2, True)], 0.7), ([mk(0, False)], 0.3)], 0)
    c = out[0]["paths"]["target"]["bands"]["40m"]
    assert c["gw"] is True and c["gw_p"] == 56 and c["rating"] == 1
    out = model.blend_target([([mk(2, True)], 0.3), ([mk(0, False)], 0.7)], 0)
    assert "gw" not in out[0]["paths"]["target"]["bands"]["40m"]
