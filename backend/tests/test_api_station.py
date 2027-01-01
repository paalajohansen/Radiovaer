"""Din stasjon og motstasjonen i API-et: antenna/to_* i forecast.php og station/link i angle.php."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from radiovaer import model

ROOT = Path(__file__).resolve().parents[2]
FX = Path(__file__).parent / "fixtures"

pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="php er ikke installert")


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    site = tmp_path_factory.mktemp("site")
    shutil.copytree(ROOT / "frontend" / "api", site / "api")
    data = site / "data"
    (data / "voacap").mkdir(parents=True)
    for lat in (55, 60):
        shutil.copy(FX / f"voacap_lat{lat}.json", data / "voacap" / f"lat{lat}.json")
    shutil.copytree(FX / "voacap_dir", data / "voacap" / "dir")
    (data / "voacap" / "meta.json").write_text(json.dumps({
        "lats": [55, 60], "lons": list(range(-180, 180, 10)), "ssn": 90, "generated_at": "x",
        "targets": {"file": "dir/{lat}_{lon}.json"}}))
    now = datetime.now(timezone.utc)
    hour = now.replace(minute=0, second=0, microsecond=0)
    (data / "indices.json").write_text(json.dumps({
        "sfi": 150.0, "kp_now": 2.33, "ssn": 120,
        "kp_series": [{"time": _iso(hour + timedelta(hours=3 * k)), "kp": 2} for k in range(4)],
        "xray": {"flux": 2e-6}, "protons": {"flux": 0.5}, "es": None}))
    (data / "ionosondes.json").write_text(json.dumps({"stations": []}))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(["php", "-S", f"127.0.0.1:{port}", "-t", str(site)],
                            env={**os.environ, "RADIOVAER_NO_LIVE_WSPR": "1", "RADIOVAER_NO_CALIB_RUN": "1"},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}/api/v1/"
    for _ in range(50):
        try:
            urllib.request.urlopen(url + "angle.php?km=500&mhz=7.1", timeout=10)
            break
        except OSError:
            time.sleep(0.1)
    yield url
    proc.terminate()


def get(base, q):
    return json.loads(urllib.request.urlopen(base + q, timeout=30).read())


def status(base, q):
    try:
        urllib.request.urlopen(base + q, timeout=30)
        return 200
    except urllib.error.HTTPError as e:
        return e.code


FC = "forecast.php?lat=59.91&lon=10.75&steps=4&step=30"


def test_antenna_type_is_same_as_gain(base):
    a = get(base, FC + "&mode=cw&power=10&antenna=yagi3")
    b = get(base, FC + "&mode=cw&power=10&gain=7")
    assert a["station"].pop("antenna") == "yagi3"
    assert a["station"] == b["station"]
    assert a["hours"] == b["hours"]
    assert get(base, FC + "&antenna=5")["station"]["gain"] == 5.0


def test_remote_default_changes_nothing(base):
    a = get(base, FC + "&mode=ft8&power=10&gain=0")
    b = get(base, FC + "&mode=ft8&power=10&gain=0&to_power=100&to_gain=2")
    assert b["station"].pop("remote") == {"power": 100.0, "gain": 2.0}
    assert a["station"] == b["station"] and a["hours"] == b["hours"]


def test_remote_station_in_both_directions(base):
    st = get(base, FC + "&power=10&gain=7&to_power=100&to_antenna=vertical")["station"]
    # Du sender: 10 W (−10 dB) + 5 + (−2); du lytter: 100 W (0) + (−2) + 5.
    assert (st["tx"], st["rx"], st["db"]) == (-7.0, 3.0, -7.0)
    assert st["remote"] == {"power": 100.0, "gain": 0.0, "antenna": "vertical"}
    # Bare motstasjonen oppgitt: din stasjon er standard.
    st = get(base, FC + "&to_power=5")["station"]
    assert st["power"] == 100.0 and st["rx"] == -13.0 and st["db"] == -13.0


@pytest.mark.parametrize("bad", ["antenna=yagi3&gain=7", "antenna=rombe", "to_power=0", "to_gain=40",
                                 "to_antenna=yagi3&to_gain=1", "mode=rtty", "noise=storby",
                                 "smeter=S10", "smeter=S5%2B10", "smeter=S7&smeter_bw=5", "smeter=S7&noise=city",
                                 "to_smeter=S7&to_noise=city", "to_noise=storby", "smeter=S7&smeter_mhz=80"])
def test_invalid_station_params(base, bad):
    assert status(base, FC + "&" + bad) == 400
    assert status(base, "angle.php?km=500&mhz=7.1&" + bad) == 400


def test_angle_unchanged_without_station(base):
    # Midt på dagen er det alltid et hopp på 80 m over ~600 km (om natta kan MUF falle under 3,65 MHz).
    now = datetime.now(timezone.utc)
    noon = now.replace(hour=11, minute=0, second=0, microsecond=0)
    t = (noon if noon > now else noon + timedelta(days=1)).strftime("%Y-%m-%dT%H:%MZ")
    out = get(base, f"angle.php?locator=JO59jw&to=JO49hx&mhz=3.65&time={t}")
    assert "link" not in out and "station" not in out and out["best"] is not None


def test_angle_link_matches_forecast(base):
    q = "&mode=ssb&power=10&antenna=dipole&to_power=100&to_antenna=yagi3"
    out = get(base, "angle.php?locator=JO59jw&to=JO49hx&mhz=3.65" + q)
    assert out["station"]["mode"] == "ssb" and out["station"]["remote"]["antenna"] == "yagi3"
    link = out["link"]
    assert link["band"] == "80m" and link["path"] in ("target",) and link["rating"] in (0, 1, 2, 3)
    assert 0 <= link["p"] <= 100 and 0 <= link["p_open"] <= 100
    # Midten av JO59jw uavrundet ("from" i svaret er avrundet til 0,01°): MUF for strekningen på kort
    # hold avhenger av avstanden, så et halvt km forskjell kan flytte den siste desimalen.
    assert (out["from"]["lat"], out["from"]["lon"]) == (round(59 + 22.5 / 24, 2), round(10 + 9.5 / 12, 2))
    lat, lon = 59 + 22.5 / 24, 10 + 9.5 / 12
    fc = get(base, f"forecast.php?lat={lat!r}&lon={lon!r}&steps=1&step=30&to=JO49hx" + q)
    assert fc["hours"][0]["time"] == link["time"]
    assert fc["hours"][0]["paths"]["target"]["bands"]["80m"]["rating"] == link["rating"]
    assert fc["hours"][0]["paths"]["target"]["muf"] == link["muf"]


def test_angle_link_later_time_and_distance_only(base):
    t = (datetime.now(timezone.utc) + timedelta(hours=10)).strftime("%Y-%m-%dT%H:%MZ")
    link = get(base, f"angle.php?km=800&mhz=7.1&link=1&time={t}")["link"]
    assert link["band"] == "40m" and link["path"] == "eu"
    lt = datetime.fromisoformat(link["time"].replace("Z", "+00:00"))
    assert timedelta(0) <= datetime.fromisoformat(t.replace("Z", ":00+00:00")) - lt < timedelta(minutes=30)


def test_angle_link_outside_bands_and_past(base):
    assert get(base, "angle.php?km=800&mhz=12&link=1")["link"]["band"] is None
    t = (datetime.now(timezone.utc) - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%MZ")
    link = get(base, f"angle.php?km=800&mhz=7.1&mode=cw&time={t}")["link"]
    assert link["band"] == "40m" and "rating" not in link and link["reason"]


# ---------- Circuit reliability (lib/reliability.php) ----------

def _rel(base, q, band="40m", to="41.9,12.5"):
    fc = get(base, f"forecast.php?lat=59.91&lon=10.75&steps=8&step=30&to={to}" + q)
    return [h["paths"]["target"]["bands"][band]["rel"] for h in fc["hours"]], fc


def test_reliability_on_target_bands(base):
    rels, fc = _rel(base, "")
    for h in fc["hours"]:
        pd = h["paths"]["target"]
        assert "trace" not in pd and pd["snr_required"] == 15.0
        for b in pd["bands"].values():
            assert 1 <= b["rel"] <= 99
        assert set(pd["snr"]) <= {"160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m"}
    # Uten mål: ingen rel på avstandsklassene.
    assert "rel" not in fc["hours"][0]["paths"]["eu"]["bands"]["40m"]


def test_reliability_near_path_uses_snr(base):
    _, fc = _rel(base, "&mode=ssb", "80m", "JO49hx")
    assert fc["target"]["class"] == "nvis" and "80m" in fc["hours"][0]["paths"]["target"]["snr"]
    assert "snr" not in fc["hours"][0]["paths"]["nvis"]


@pytest.mark.parametrize("band,to", [("80m", "41.9,12.5"), ("40m", "41.9,12.5"), ("20m", "41.9,12.5"),
                                     ("80m", "JO49hx"), ("40m", "JO49hx")])
def test_reliability_grows_with_power_and_easier_mode(base, band, to):
    low, _ = _rel(base, "&mode=cw&power=5&antenna=indoor", band, to)
    mid, _ = _rel(base, "&mode=cw&power=100", band, to)
    high, fh = _rel(base, "&mode=cw&power=1000&antenna=yagi3&to_antenna=yagi3", band, to)
    assert all(a <= b <= c for a, b, c in zip(low, mid, high))
    # Over MUF hele tiden: stengt uansett effekt, bortsett fra sporadisk E (es_p), som ikke avhenger av effekten.
    es = max(h["paths"]["target"]["bands"][band].get("es_p", 0) for h in fh["hours"])
    assert sum(low) < sum(high) or max(high) <= 2 + es
    ssb, _ = _rel(base, "&mode=ssb&power=100", band, to)
    ft8, _ = _rel(base, "&mode=ft8&power=100", band, to)
    assert all(a <= b <= c for a, b, c in zip(ssb, mid, ft8))


def test_reliability_moves_within_rating_step(base):
    """Halv effekt (−3 dB) endrer ofte ikke ratingen, men skal kunne endre sjansen.

    Om SNR ligger rett over en grense hele kvelden, krysser −3 dB den i alle steg. Derfor prøves
    tre effektpar 10 dB fra hverandre (over 100 W endrer ingenting, se station_profile): grensene
    for SSB ligger 8 dB fra hverandre, så minst ett av parene har steg der ratingen er den samme."""
    found = False
    for hi, lo in [(100, 50), (10, 5), (1, 0.5)]:
        a, fa = _rel(base, f"&mode=ssb&power={hi}", "40m")
        b, fb = _rel(base, f"&mode=ssb&power={lo}", "40m")
        ra = [h["paths"]["target"]["bands"]["40m"]["rating"] for h in fa["hours"]]
        rb = [h["paths"]["target"]["bands"]["40m"]["rating"] for h in fb["hours"]]
        same = [i for i in range(len(a)) if ra[i] == rb[i]]
        found = found or any(b[i] < a[i] for i in same)
        sa = fa["hours"][0]["paths"]["target"]["snr"]["40m"]
        sb = fb["hours"][0]["paths"]["target"]["snr"]["40m"]
        assert sa - sb == pytest.approx(3.0, abs=0.15)
    assert found


def test_angle_link_reliability(base):
    q = "&mode=ssb&power=100&antenna=dipole&to_power=100&to_antenna=dipole"
    out = get(base, "angle.php?locator=JO59jw&to=JO49hx&mhz=3.65" + q)
    link = out["link"]
    assert 1 <= link["reliability"] <= 99 and link["snr_required"] == 37.0 and link["snr"] is not None
    lat, lon = out["from"]["lat"], out["from"]["lon"]
    fc = get(base, f"forecast.php?lat={lat}&lon={lon}&steps=1&step=30&to=JO49hx" + q)
    assert fc["hours"][0]["paths"]["target"]["bands"]["80m"]["rel"] == link["reliability"]
    assert 1 <= get(base, "angle.php?km=800&mhz=7.1&link=1")["link"]["reliability"] <= 99


def test_noise_environment(base):
    city = get(base, FC + "&noise=city")
    assert city["station"]["noise"] == "city" and city["station"]["db"] == 0.0
    nd = city["hours"][0]["noise_db"]
    assert set(nd) >= {"160m", "80m", "20m"} and all(-4.5 <= x <= 0 for x in nd.values())
    # Boligstrøk er det tabellene er regnet for: ingen endring, og ingen noise_db.
    ref, res = get(base, FC), get(base, FC + "&noise=residential")
    assert "noise_db" not in res["hours"][0] and res["hours"] == ref["hours"]
    assert get(base, FC + "&noise=-6,5")["station"]["noise"] == -6.5
    # Mye effekt og stille QTH: mottaket blir bedre, men aldri bedre enn sendesiden.
    st = get(base, FC + "&power=1000&noise=quiet")
    h = st["hours"][0]
    assert all(h["noise_db"][b] > 5 for b in ("40m", "20m"))


# ---------- Målt støygulv (S-meter) ----------

def test_smeter_needs_frequency_in_forecast(base):
    assert status(base, FC + "&smeter=S7") == 400
    assert status(base, FC + "&smeter=S7&smeter_mhz=80m") == 200


def test_smeter_to_noise(base):
    st = get(base, FC + "&smeter=S9&smeter_mhz=80m")["station"]
    sm = st["smeter"]
    # S9 = −73 dBm i 2400 Hz: Fa = −73 − 33,8 + 174 = 67,2 dB, omtrent 10 dB over boligstrøk på 80 m.
    assert sm["dbm"] == -73.0 and sm["mhz"] == 3.65 and sm["bw"] == 2400.0 and sm["fa"] == 67.2
    assert 9 <= st["noise"] <= 10.4 and sm["noise"] == st["noise"] and not sm["below_natural"]
    # Pluss kan skrives som mellomrom (et «+» i URL-en blir mellomrom) eller %2B.
    a = get(base, FC + "&smeter=S9%2B10&smeter_mhz=3.65")["station"]
    b = get(base, FC + "&smeter=S9+10&smeter_mhz=3.65")["station"]
    assert a["smeter"]["s"] == b["smeter"]["s"] == "S9+10" and a["smeter"]["dbm"] == -63.0
    assert a["noise"] == b["noise"] and a["noise"] > st["noise"] + 9
    # Smalere båndbredde: samme S-verdi betyr mer støy per Hz.
    cw = get(base, FC + "&smeter=S9&smeter_mhz=80m&smeter_bw=500")["station"]
    assert abs(cw["noise"] - st["noise"] - 6.8) < 0.3
    # Under den naturlige støyen: settes til det laveste nivået, og det sies fra.
    q = get(base, FC + "&smeter=S0&smeter_mhz=80m")["station"]
    assert q["smeter"]["below_natural"] and q["noise"] == -25.0


def test_smeter_lowers_forecast(base):
    ref = get(base, FC + "&step=60&steps=24")
    loud = get(base, FC + "&step=60&steps=24&smeter=S9%2B30&smeter_mhz=80m")
    def total(fc):
        return sum(b["rating"] for h in fc["hours"] for p in ("nvis", "eu", "dx") for b in h["paths"][p]["bands"].values())
    assert total(loud) < total(ref)
    assert all(x < -15 for x in loud["hours"][0]["noise_db"].values() if x is not None)


def test_angle_smeter_uses_its_frequency(base):
    q = "angle.php?locator=JO59jw&to=JO49hx&mhz=3.65&mode=ssb"
    out = get(base, q + "&smeter=S9")
    assert out["station"]["smeter"]["mhz"] == 3.65
    loud = get(base, q + "&smeter=S9%2B30")["link"]
    quiet = get(base, q + "&smeter=S3")["link"]
    if loud.get("reliability") is not None and quiet.get("reliability") is not None:
        assert loud["reliability"] <= quiet["reliability"]


def test_remote_smeter(base):
    q = "forecast.php?lat=59.91&lon=10.75&steps=2&step=30&to=JO49hx&mode=ssb&power=400"
    st = get(base, q + "&to_smeter=S9%2B20&to_smeter_mhz=80m")["station"]
    r = st["remote"]
    assert r["smeter"]["applied"] and r["noise"] == r["smeter"]["noise"] > 15 and len(r["at"]) == 2
    fc = get(base, q + "&to_smeter=S9%2B20&to_smeter_mhz=80m")
    h = fc["hours"][0]
    assert h["paths"]["target"]["bands"]
    # Uten mål vet vi ikke hvor motstasjonen er.
    st = get(base, FC + "&to_smeter=S9&to_smeter_mhz=80m")["station"]
    assert st["remote"]["smeter"]["applied"] is False and "noise" not in st["remote"]
    # to_noise som miljø.
    assert get(base, q + "&to_noise=city")["station"]["remote"]["noise"] == "city"


def test_reliability_near_zero_well_above_muf(base):
    """Frekvens godt over MUF: nær 0 %, også når historikken (p_open) for ratingen er høy."""
    _, fc = _rel(base, "&mode=ssb", "80m", "JO49hx")
    seen = 0
    for h in fc["hours"]:
        pd = h["paths"]["target"]
        for b, mhz in (("60m", 5.36), ("40m", 7.1), ("30m", 10.12), ("20m", 14.2)):
            c = pd["bands"][b]
            # Mål på kort hold går et stykke over MUF (nvis_extra): godt over er da MUF + ekstra + 2σ.
            extra, sigma = model.nvis_extra(b) if fc["target"]["class"] == "nvis" else (0.0, 0.0)
            lim = pd["muf"] + extra + 2 * sigma if extra else 1.4 * pd["muf"]
            if mhz > lim and not c["es"] and not c.get("wspr", 0) > 0:
                seen += 1
                # Via F2 alene; sporadisk E (es_p) og bakkebølgen er egne veier som kommer i tillegg.
                assert c["rel_basis"].get("sky", c["rel"]) <= 3, (h["time"], b, pd["muf"], c)
                assert c["rel"] <= 3 + c.get("es_p", 0) + c.get("gw_p", 0)
    assert seen


def test_rel_parts_gates_history_by_muf():
    php = ROOT / "frontend" / "api" / "v1" / "lib" / "reliability.php"
    code = (f"require '{php}'; use Radiovaer as M; $lv = [37.0, 45.0, 53.0]; $m = M\\rel_muf(2.6, 5.36);"
            "$a = M\\rel_mix(M\\rel_parts(['rating' => 1, 'es' => false, 'p_open' => 90], 50.0, 1, $m, $lv), 0.5);"
            "$b = M\\rel_mix(M\\rel_parts(['rating' => 1, 'es' => false, 'p_open' => 90], null, 1, $m, $lv), 0.5);"
            "$c = M\\rel_mix(M\\rel_parts(['rating' => 2, 'es' => false, 'p_open' => 90, 'wspr' => 1], 50.0, 1, $m, $lv), 0.5);"
            "$d = M\\rel_mix(M\\rel_parts(['rating' => 1, 'es' => false, 'p_open' => 90], 50.0, 1, M\\rel_muf(9.0, 5.36), $lv), 0.5);"
            "echo json_encode([$a, $b, $c, $d]);")
    a, b, c, d = json.loads(subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True).stdout)
    assert a == 0.01 and b == 0.01          # MUF 2,6 på 5,36 MHz: stengt, selv med p_open 90
    assert c == pytest.approx(0.45, abs=0.01)  # spotter viser at det går: historikken teller
    assert d > 0.8                           # godt under MUF: som før


def test_rel_muf_short_range_goes_above_muf():
    """Kort hold (nvis) bruker MUF + ekstra per bånd med σ i MHz (nvis_extra), lært av WSPR:
    10.12.2026 ga 80 m 3 % på kort hold med MUF 2,9 MHz, mens WSPR hørte 80 m nesten hver slik time."""
    php = ROOT / "frontend" / "api" / "v1" / "lib" / "reliability.php"
    code = (f"require '{php}'; use Radiovaer as M;"
            "echo json_encode([M\\rel_muf(2.9, 3.6), M\\rel_muf(2.9, 3.6, '80m'), M\\rel_muf(1.6, 3.6, '80m'),"
            " M\\rel_muf(4.3, 5.36, '60m'), M\\rel_muf(9.0, 14.1, '20m')]);")
    eu, nv80, nv80lo, nv60, nv20 = json.loads(subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True).stdout)
    assert eu < 0.05                               # uten nvis: som før
    assert nv80 == pytest.approx(0.84, abs=0.02)   # Φ((2,9 + 1,15 − 3,6) / 0,45)
    assert nv80lo < 0.05                           # MUF 1,6 MHz: stengt
    assert 0.2 < nv60 < 0.3                        # 60 m: Φ((4,3 + 0,6 − 5,36) / 0,6)
    assert nv20 < 0.01


# ---------- Hva sjansen for QSO bygger på (rel_basis) ----------

BASIS_MAIN = {"es", "report", "spots", "muf", "snr", "luf", "history", "model"}


def test_rel_basis_on_target_bands(base):
    _, fc = _rel(base, "&mode=ssb")
    mains = set()
    for h in fc["hours"]:
        for name, b in h["paths"]["target"]["bands"].items():
            rb = b["rel_basis"]
            assert rb["main"] in BASIS_MAIN and rb["text"].endswith(".")
            assert 0 <= rb["history"] <= 100 and 0 <= rb["w_history"] <= 1
            assert (rb["muf"] is None) == b["es"]
            # Delene er avrundet til hele prosent, så 49,6 % vises som 50 (avhenger av klokkeslettet testen kjører).
            if rb["main"] == "muf":
                assert rb["muf"] <= 50 and "MUF" in rb["text"]
            if rb["main"] == "snr":
                assert rb["snr"] <= 50 and rb["muf"] >= 50
            if rb["main"] == "model":
                assert rb["snr"] >= 50 and rb["muf"] >= 50
            mains.add(rb["main"])
    assert {"muf"} <= mains and mains & {"model", "snr", "history"}
    assert "rel_basis" not in fc["hours"][0]["paths"]["eu"]["bands"]["40m"]


def test_rel_basis_in_angle_link(base):
    q = "&mode=ssb&power=100&antenna=dipole"
    link = get(base, "angle.php?locator=JO59jw&to=JO49hx&mhz=3.65" + q)["link"]
    assert link["reliability_basis"]["main"] in BASIS_MAIN
    km = get(base, "angle.php?km=800&mhz=28.5&link=1")["link"]["reliability_basis"]
    assert km["main"] in BASIS_MAIN and km["snr"] is None


def _basis(cell, parts, snr, r0, mf, muf=2.5, mhz=50.3):
    php = ROOT / "frontend" / "api" / "v1" / "lib" / "reliability.php"
    code = (f"require '{php}'; use Radiovaer as M;"
            f"echo json_encode(M\\rel_basis(json_decode('{json.dumps(cell)}', true), {json.dumps(parts)}, "
            f"{'null' if snr is None else snr}, {r0}, {mf}, [37.0, 45.0, 53.0], 0.5, {muf}, {mhz}));")
    return json.loads(subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True).stdout)


def test_rel_basis_explains_spots_over_muf():
    """Saken fra 25. desember: 6 m på 420 km med MUF 2,5 og en spott som hevet båndet."""
    rb = _basis({"rating": 1, "es": False, "p_open": 80, "wspr": 1}, [0.8, None], None, 0, 0.0)
    assert rb["main"] == "spots" and rb["muf_exempt"] is True and rb["muf"] == 0
    assert "MUF 2,5 MHz" in rb["text"] and rb["adjust"] == {"spots": 1}
    # Uten spotter: MUF avgjør.
    rb = _basis({"rating": 0, "es": False, "p_open": 10}, [0.0, None], None, 0, 0.0)
    assert rb["main"] == "muf" and rb["muf_exempt"] is False
    rb = _basis({"rating": 2, "es": False, "p_open": 70, "rqso": 1}, [0.7, 0.6], 40.0, 1, 0.99, 9.0, 7.1)
    assert rb["main"] == "report" and rb["adjust"] == {"report": 1}
    rb = _basis({"rating": 1, "es": True, "p_open": 40, "es_p": 40}, [0.4, None], None, 0, 0.0)
    assert rb["main"] == "es" and rb["muf"] is None and "40 %" in rb["text"]
    rb = _basis({"rating": 1, "es": False, "p_open": 70}, [0.7, 0.1], 20.0, 1, 0.99, 9.0, 7.1)
    assert rb["main"] == "snr" and "krav 37" in rb["text"]
