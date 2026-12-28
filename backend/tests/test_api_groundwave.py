"""Bakkebølgen i forecast.php: ground=, groundwave på stien og i sjansen for QSO."""

from __future__ import annotations

import shutil

import pytest

from radiovaer import model
from tests.test_api_station import base, get, status  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")

OSLO = (59.91, 10.75)


def _to(km: float, az: float = 200.0) -> str:
    lat, lon = model.destination(*OSLO, az, km)
    return f"{lat:.4f},{lon:.4f}"


def _fc(base, km, extra=""):  # noqa: F811
    return get(base, f"forecast.php?lat={OSLO[0]}&lon={OSLO[1]}&steps=4&step=30&to={_to(km)}{extra}")


def test_groundwave_on_short_target_and_ground_choice(base):  # noqa: F811
    land = _fc(base, 30, "&mode=ft8")
    sea = _fc(base, 30, "&mode=ft8&ground=sea")
    assert land["target"]["ground"] == "land" and land["target"]["groundwave"] is True
    assert sea["target"]["ground"] == "sea" and sea["station"]["ground"] == "sea"
    tl, ts = land["hours"][0]["paths"]["target"], sea["hours"][0]["paths"]["target"]
    assert ts["groundwave"]["snr"]["40m"] > tl["groundwave"]["snr"]["40m"] + 30
    # 20 m på 30 km: FT8 går via bakkebølgen, og sjansen for QSO er minst sjansen bakkebølgen gir.
    c = tl["bands"]["20m"]
    rb = c["rel_basis"]
    assert rb["groundwave"] >= 70 and c["rel"] >= rb["groundwave"] - 1 and "sky" in rb
    assert c["rating"] >= 1 and c["gw_p"] == rb["groundwave"]
    # Over sjø bærer bakkebølgen alle bånd.
    assert all(b["rel"] >= 95 for b in ts["bands"].values())
    assert any(b["rel_basis"]["main"] == "groundwave" for b in ts["bands"].values())


def test_ssb_needs_more_than_groundwave_gives_on_land(base):  # noqa: F811
    tl = _fc(base, 30, "&mode=ssb")["hours"][0]["paths"]["target"]
    c = tl["bands"]["20m"]
    assert c["rel_basis"]["groundwave"] < 10 and "gw" not in c


def test_far_target_has_no_groundwave_and_bad_ground_is_rejected(base):  # noqa: F811
    far = _fc(base, 1200)
    assert far["target"]["groundwave"] is False
    assert "groundwave" not in far["hours"][0]["paths"]["target"]
    assert status(base, f"forecast.php?lat={OSLO[0]}&lon={OSLO[1]}&to={_to(30)}&ground=myr") == 400


def test_vertical_antennas_lift_groundwave(base):  # noqa: F811
    a = _fc(base, 60, "&mode=cw")["hours"][0]["paths"]["target"]["groundwave"]["snr"]["80m"]
    b = _fc(base, 60, "&mode=cw&antenna=vertical&to_antenna=vertical")["hours"][0]["paths"]["target"]["groundwave"]["snr"]["80m"]
    assert b - a == pytest.approx(2 * model.GW_HPOL_DB - 4, abs=0.2)  # 0 dBi mot 2 dBi i begge ender
