"""Din stasjon og motstasjonen i API-et: antenna/to_* i forecast.php og station/link i angle.php."""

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
                                 "to_antenna=yagi3&to_gain=1", "mode=rtty", "noise=storby"])
def test_invalid_station_params(base, bad):
    assert status(base, FC + "&" + bad) == 400
    assert status(base, "angle.php?km=500&mhz=7.1&" + bad) == 400


def test_angle_unchanged_without_station(base):
    # Fast tidspunkt midt på dagen: om kvelden og natta i desember når 3,65 MHz ofte ikke fram på 800 km
    # (foF2 for lav for vinkelen), og da er "best" null uansett stasjon.
    noon = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    out = get(base, "angle.php?locator=JO59jw&to=JO49hx&mhz=3.65&time=" + noon.strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert "link" not in out and "station" not in out and out["best"] is not None


def test_angle_link_matches_forecast(base):
    q = "&mode=ssb&power=10&antenna=dipole&to_power=100&to_antenna=yagi3"
    out = get(base, "angle.php?locator=JO59jw&to=JO49hx&mhz=3.65" + q)
    assert out["station"]["mode"] == "ssb" and out["station"]["remote"]["antenna"] == "yagi3"
    link = out["link"]
    assert link["band"] == "80m" and link["path"] in ("target",) and link["rating"] in (0, 1, 2, 3)
    assert 0 <= link["p"] <= 100 and 0 <= link["p_open"] <= 100
    lat, lon = out["from"]["lat"], out["from"]["lon"]
    fc = get(base, f"forecast.php?lat={lat}&lon={lon}&steps=1&step=30&to=JO49hx" + q)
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
        assert set(pd["snr"]) <= {"80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m"}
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
    high, _ = _rel(base, "&mode=cw&power=1000&antenna=yagi3&to_antenna=yagi3", band, to)
    assert all(a <= b <= c for a, b, c in zip(low, mid, high))
    assert sum(low) < sum(high)
    ssb, _ = _rel(base, "&mode=ssb&power=100", band, to)
    ft8, _ = _rel(base, "&mode=ft8&power=100", band, to)
    assert all(a <= b <= c for a, b, c in zip(ssb, mid, ft8))


def test_reliability_moves_within_rating_step(base):
    """50 W mot 100 W endrer ofte ikke ratingen, men skal kunne endre sjansen."""
    a, fa = _rel(base, "&mode=ssb&power=100", "40m")
    b, fb = _rel(base, "&mode=ssb&power=50", "40m")
    ra = [h["paths"]["target"]["bands"]["40m"]["rating"] for h in fa["hours"]]
    rb = [h["paths"]["target"]["bands"]["40m"]["rating"] for h in fb["hours"]]
    same = [i for i in range(len(a)) if ra[i] == rb[i]]
    assert same and any(b[i] < a[i] for i in same)
    sa = fa["hours"][0]["paths"]["target"]["snr"]["40m"]
    sb = fb["hours"][0]["paths"]["target"]["snr"]["40m"]
    assert sa - sb == pytest.approx(3.0, abs=0.15)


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
