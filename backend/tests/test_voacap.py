"""VOACAP-tabellene: inndatafil, lesing av utdata, sammenslåing og bruk i prognosen."""

from __future__ import annotations

import json
import math
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from radiovaer import model, voacap

FIXTURES = Path(__file__).parent / "fixtures"


def rows():
    return [json.loads((FIXTURES / f"voacap_lat{lat}.json").read_text()) for lat in (55, 60)]


def test_cards_match_voacap_column_layout():
    # Samme kolonner som eksempelfila som følger med voacapl (tests/p2p/test01.dat).
    assert voacap.circuit_card(35.8, -5.9, 44.9, 20.5) == "CIRCUIT   35.80N     5.90W    44.90N    20.50E  S     0"
    lines = voacap.deck(2026, 10, 90, [(59.9, 10.7, 40.7, -74.0)]).splitlines()
    month = next(line for line in lines if line.startswith("MONTH"))
    assert month[10:15] == " 2026" and float(month[15:20]) == 10
    sunspot = next(line for line in lines if line.startswith("SUNSPOT"))
    assert float(sunspot[10:15]) == 90 and "." in sunspot[10:15]  # F5.2 uten punktum blir 0,90
    freq = next(line for line in lines if line.startswith("FREQUENCY"))
    fields = [float(freq[10 + 5 * k:15 + 5 * k]) for k in range(len(voacap.BANDS))]
    assert fields == [b.mhz for b in voacap.BANDS]


def test_one_execute_per_circuit():
    text = voacap.deck(2026, 10, 90, [(60, 10, 50, 0), (60, 10, 40, -74)])
    assert text.count("EXECUTE") == 2 and text.rstrip().endswith("QUIT")


def test_parse_output_reads_muf_and_snr_per_utc_hour():
    [res] = voacap.parse_output((FIXTURES / "voacap_oslo_newyork.out").read_text())
    assert len(res["muf"]) == 24 and len(res["snr"]) == 24
    assert res["muf"][15] == 27.2
    # Kolonnene står i samme rekkefølge som BANDS (10 m først, 80 m sist).
    assert res["snr"][15] == [10, 31, 32, 29, 21, -2, -37, -79, -232]
    assert res["muf"][0] == 12.9  # time 24 i VOACAP er 00 UTC


def test_aggregate_uses_mean_of_best_half():
    def circuit(m, s):
        return {"muf": [m] * 24, "snr": [[s] * len(voacap.BANDS)] * 24}

    agg = voacap.aggregate([circuit(10, 50), circuit(20, 30), circuit(5, -200), circuit(8, 0)])
    assert agg["muf"][0] == 15.0
    assert agg["snr"][0][0] == 40
    assert voacap.aggregate([circuit(10, -200)] * 2)["snr"][0][0] == voacap.SNR_FLOOR


def test_destination_is_at_requested_distance():
    for az in (0, 45, 135, 270):
        lat, lon = voacap.destination(59.9, 10.7, az, 1300)
        assert abs(model.distance_km(59.9, 10.7, lat, lon) - 1300) < 1
    lat, lon = voacap.destination(60, 170, 90, 2000)
    assert -180 <= lon < 180


def test_voacap_at_interpolates_between_grid_points():
    r = rows()
    at = model.voacap_at(57.5, 15, r)
    a = r[0]["points"][1]["paths"]["eu"]["muf"][12]  # 55N 10E
    b = r[0]["points"][2]["paths"]["eu"]["muf"][12]  # 55N 20E
    c = r[1]["points"][1]["paths"]["eu"]["muf"][12]
    d = r[1]["points"][2]["paths"]["eu"]["muf"][12]
    assert at["eu"]["muf"][12] == pytest.approx((a + b + c + d) / 4)
    exact = model.voacap_at(60, 10, r)
    assert exact["dx"]["snr"][6] == r[1]["points"][1]["paths"]["dx"]["snr"][6]


def test_forecast_with_voacap_follows_tables_and_corrections():
    start = datetime(2026, 10, 11, 12, tzinfo=timezone.utc)
    vc = model.voacap_at(59.91, 10.75, rows())
    calm = model.forecast(59.91, 10.75, start, 24, 130, lambda _t: 1, voacap=vc)
    noon = calm[0]["paths"]["eu"]
    assert noon["muf"] == pytest.approx(vc["eu"]["muf"][12], abs=0.01)
    snr = vc["eu"]["snr"][12]
    for k, b in enumerate(model.VOACAP_BANDS):
        expected = model.snr_rate(snr[k])
        if b.mhz > noon["muf"]:
            expected = min(expected, 1)
        assert noon["bands"][b.name]["rating"] == expected, b.name
    # Lavere målt foF2 senker MUF og kan bare gjøre de høye båndene dårligere.
    low = model.forecast(59.91, 10.75, start, 1, 130, lambda _t: 1, correction=0.7, voacap=vc)[0]["paths"]["eu"]
    assert low["muf"] == pytest.approx(noon["muf"] * 0.7, abs=0.02)
    for b in model.VOACAP_BANDS:
        assert low["bands"][b.name]["rating"] <= noon["bands"][b.name]["rating"]
    # 160 m og 6 m ligger utenfor VOACAP: 160 m blir aldri bedre enn 80 m eller
    # den enkle modellen, og 6 m er stengt når MUF ikke når 50 MHz.
    simple = model.forecast(59.91, 10.75, start, 1, 130, lambda _t: 1)[0]["paths"]["eu"]
    assert noon["bands"]["160m"]["rating"] <= min(simple["bands"]["160m"]["rating"], noon["bands"]["80m"]["rating"])
    assert noon["muf"] < 50 and noon["bands"]["6m"]["rating"] == 0


def test_measured_fof2_anchors_near_path_voacap_muf():
    # Kvelden 21.10.2026: VOACAP-medianen ga 60 m «meget godt» nær Oslo kl. 20 lokal tid,
    # mens ionosondene målte foF2 rundt 4,6 MHz og 60 m var stengt på kort hold.
    start = datetime(2026, 10, 21, 18, tzinfo=timezone.utc)
    vc = model.voacap_at(59.91, 10.75, rows())
    plain = model.forecast(59.91, 10.75, start, 12, 115, lambda _t: 3, voacap=vc)
    anchored = model.forecast(59.91, 10.75, start, 12, 115, lambda _t: 3, voacap=vc, measured=["nvis", "eu"])
    simple = model.forecast(59.91, 10.75, start, 1, 115, lambda _t: 3)[0]["paths"]["nvis"]
    first = anchored[0]["paths"]["nvis"]
    # Første time følger målingen (her den enkle modellen uten korreksjon), ikke medianen.
    assert first["muf"] == pytest.approx(simple["muf"], abs=0.02)
    assert first["muf"] < plain[0]["paths"]["nvis"]["muf"]
    # Pål hørte 60 m stengt da, men 59+20 ved nesten samme modell-MUF 10.12.2026: høyst «svakt».
    assert first["bands"]["60m"]["rating"] <= 1 < plain[0]["paths"]["nvis"]["bands"]["60m"]["rating"]
    # Over målt MUF (+ det kort hold går over den, nvis_extra) er båndene stengt så lenge festet
    # veier tungt, deretter høyst «svakt» igjen.
    for h in anchored:
        nv = h["paths"]["nvis"]
        weight = math.exp(-anchored.index(h) / model.NOWCAST_TAU_H)
        for b in model.BANDS:
            extra, sigma = model.nvis_extra(b.name)
            if b.mhz > nv["muf"] + extra and not nv["bands"][b.name]["es"]:
                assert nv["bands"][b.name]["rating"] <= 1
                if b.mhz > nv["muf"] + extra + sigma and weight >= model.ANCHOR_CLOSED_MIN:
                    assert nv["bands"][b.name]["rating"] == 0
    # Festet klinger av mot tabellene, og Europa-avstanden festes ikke.
    gap = [abs(a["paths"]["nvis"]["muf"] / b["paths"]["nvis"]["muf"] - 1) for a, b in zip(anchored, plain)]
    assert gap[-1] < gap[0]
    assert [h["paths"]["eu"] for h in anchored] == [h["paths"]["eu"] for h in plain]


@pytest.mark.skipif(shutil.which("voacapl") is None, reason="voacapl er ikke installert")
def test_compute_row_with_real_voacapl(tmp_path):  # pragma: no cover - kjøres i CI der voacapl finnes
    import os

    itshfbc = Path(os.environ.get("ITSHFBC", Path.home() / "itshfbc"))
    row = voacap.compute_row(itshfbc, 60, 2026, 10, 90)
    assert len(row["points"]) == len(voacap.LONS)
    assert set(row["points"][0]["paths"]) == set(voacap.DIRECTIONS)
    # Med retningstabeller: én oppføring per avstand, én rad per retning, polare stier svakere.
    full = voacap.compute_row(itshfbc, 60, 2026, 10, 90, targets=True)
    pt = full["points"][1]
    assert pt["paths"] == row["points"][1]["paths"]
    assert [s["km"] for s in pt["targets"]] == [km for km, _ in voacap.TARGET_SETS]
    dx = pt["targets"][2]
    assert len(dx["muf"]) == len(dx["az"]) == 16 and len(dx["snr"][0][12]) == len(voacap.BANDS)


def test_build_writes_one_direction_file_per_grid_point(tmp_path, monkeypatch):
    def fake_row(_itshfbc, lat, _y, _m, _ssn, _v="voacapl", targets=False):
        circ = {"muf": [10.0] * 24, "snr": [[20] * len(voacap.BANDS)] * 24}
        pts = []
        for lon in voacap.LONS:
            pt = {"lon": lon, "paths": {pid: circ for pid in voacap.DIRECTIONS}}
            if targets:
                pt["targets"] = [voacap.target_set([circ] * len(azs), km, azs) for km, azs in voacap.TARGET_SETS]
            pts.append(pt)
        return {"lat": lat, "points": pts}

    monkeypatch.setattr(voacap, "compute_row", fake_row)
    meta = voacap.build(Path("."), tmp_path, 90, datetime(2026, 12, 1, tzinfo=timezone.utc), workers=2)
    assert meta["targets"]["file"] == "dir/{lat}_{lon}.json"
    files = list((tmp_path / "dir").glob("*.json"))
    assert len(files) == len(voacap.LATS) * len(voacap.LONS)
    d = json.loads((tmp_path / voacap.target_file(60, -180)).read_text())
    assert d["lat"] == 60 and d["lon"] == -180 and [s["km"] for s in d["sets"]] == [1300, 3500, 6500, 12000]
    row = json.loads((tmp_path / "lat60.json").read_text())
    assert "targets" not in row["points"][0]


def test_80m_short_range_open_just_below_muf():
    """10.12.2026: med MUF 2,9–3,5 MHz på kvelden ble 80 m satt stengt på kort hold, mens WSPR
    (30–400 km) hørte 80 m i 175 av 189 slike timer. Kort hold går over MUF (nvis_extra)."""
    start = datetime(2026, 10, 21, 18, tzinfo=timezone.utc)
    vc = model.voacap_at(59.91, 10.75, rows())
    for fac in (0.6, 0.65, 0.7):
        fc = model.forecast(59.91, 10.75, start, 1, 115, lambda _t: 3, correction={"nvis": fac},
                            voacap=vc, measured=["nvis"])
        nv = fc[0]["paths"]["nvis"]
        assert nv["muf"] < 3.6
        if nv["muf"] + model.nvis_extra("80m")[0] > 3.6:
            assert nv["bands"]["80m"]["rating"] >= 1
    # Langt under (MUF + ekstra < f) er det fortsatt stengt.
    fc = model.forecast(59.91, 10.75, start, 1, 115, lambda _t: 3, correction={"nvis": 0.4},  # MUF 1,9 MHz
                        voacap=vc, measured=["nvis"])
    assert fc[0]["paths"]["nvis"]["bands"]["80m"]["rating"] == 0
