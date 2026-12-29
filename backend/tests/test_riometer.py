"""Riometeret i Lycksele: fra volt til dB, stille dag-kurven og rettingen i modellen."""

from __future__ import annotations

import json
import math
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from radiovaer import model, riometer

MODEL_JS = Path(__file__).resolve().parents[2] / "frontend" / "model.js"
LYC = (64.61, 18.75)
NOW = datetime(2026, 12, 29, 8, 0, tzinfo=timezone.utc)
# conftest.py stenger nettet for static_build; testene her bruker den ekte funksjonen med falsk server.
update_history = riometer.update_history
build = riometer.build


def quiet_volt(t: float) -> float:
    """En stille dag: den kosmiske støyen følger stjernetiden (topp når Melkeveien står høyt)."""
    k = riometer.lst_bin(t)
    return 2.3 + 0.4 * math.sin(2 * math.pi * k / 144)


def day_lines(d: datetime, dip_db: float = 0.0, step: int = 1, until: datetime | None = None):
    """Linjer i IRFs format for et døgn, med `dip_db` dempning de siste to timene."""
    t0 = d.timestamp()
    end = (until or d + timedelta(days=1)).timestamp()
    t = t0
    while t < end:
        v = quiet_volt(t)
        if dip_db and t >= end - 7200:
            v *= 10 ** (-dip_db / 10)
        yield datetime.fromtimestamp(t, timezone.utc).strftime("%Y%m%d%H%M%S") + f" {v:.6f}"
        t += step


def test_parse_lines_makes_ten_minute_medians_and_skips_junk():
    lines = ["20261229000000 2.305250", "tull", "20261229000001 nan", "20261229000002 -1"]
    lines += [f"202612290000{s:02d} 2.0" for s in range(3, 60)] + [f"2026122900{m:02d}00 2.2" for m in range(1, 10)]
    lines += [f"202612290001{s:02d} 2.2" for s in range(1, 60)] * 2
    got = riometer.parse_lines(lines)
    b = int(datetime(2026, 12, 29, tzinfo=timezone.utc).timestamp())
    assert list(got) == [b] and got[b] == 2.2
    # For få sekunder i bingen: ingen median.
    assert riometer.parse_lines(lines[:50]) == {}


def test_lst_bin_moves_four_minutes_a_day():
    t = datetime(2026, 12, 1, 12, tzinfo=timezone.utc).timestamp()
    # Et stjernedøgn senere er det samme binge; et soldøgn senere har stjernetiden gått ~4 min.
    assert riometer.lst_bin(t) == riometer.lst_bin(t + riometer.SIDEREAL_DAY_S)
    assert riometer.lst_bin(t + 15 * 86400) != riometer.lst_bin(t)


def _hist(days=14, today_dip=0.0):
    saved = riometer.MIN_SAMPLES
    riometer.MIN_SAMPLES = 30  # testdataene har én verdi hvert tiende sekund
    try:
        bins = {}
        for i in range(days, 0, -1):
            d = datetime(NOW.year, NOW.month, NOW.day, tzinfo=timezone.utc) - timedelta(days=i)
            bins.update(riometer.parse_lines(day_lines(d, step=10)))
        today = datetime(NOW.year, NOW.month, NOW.day, tzinfo=timezone.utc)
        bins.update(riometer.parse_lines(day_lines(today, dip_db=today_dip, step=10, until=NOW)))
    finally:
        riometer.MIN_SAMPLES = saved
    return {"bins": {str(b): v for b, v in bins.items()}, "done": []}


def test_quiet_days_give_no_absorption_and_a_dip_is_measured():
    r = riometer.build(_hist(), NOW)
    assert r["status"] == "ok" and r["qdc_days"] >= 14 and r["time"] == "2026-12-29T08:00:00Z"
    assert all(a < 0.1 for _, a in r["series"]), max(a for _, a in r["series"])
    assert r["a30"] == 0
    r = riometer.build(_hist(today_dip=1.5), NOW)
    assert abs(r["a_db"] - 1.5) < 0.1
    assert abs(r["a30"] - (r["a_db"] - r["floor_db"]) * (38.2 / 30) ** 2) < 0.02 and r["floor_db"] >= 0.25
    assert len(json.dumps(r)) < 12_000


def test_day_to_day_gain_jitter_gives_no_absorption_on_quiet_days():
    """Som i Lycksele i desember 2026: det rolige nivået varierer ±8 % fra døgn til døgn, og
    noen få døgn ligger høyt. Før ga det rundt 0,5 dB «dempning» hele døgnet."""
    gains = [1.17, 1.10, 1.03, 0.99, 1.02, 1.19, 1.14, 1.06, 1.08, 1.03, 1.08, 1.07, 1.05, 1.01]
    saved = riometer.MIN_SAMPLES
    riometer.MIN_SAMPLES = 30
    try:
        bins = {}
        days = [datetime(NOW.year, NOW.month, NOW.day, tzinfo=timezone.utc) - timedelta(days=i) for i in range(14, 0, -1)]
        for d, g in zip(days, gains):
            got = riometer.parse_lines(day_lines(d, step=10))
            bins.update({b: v * g for b, v in got.items()})
        today = datetime(NOW.year, NOW.month, NOW.day, tzinfo=timezone.utc)
        got = riometer.parse_lines(day_lines(today, step=10, until=NOW))
        bins.update({b: v * 1.0 for b, v in got.items()})
    finally:
        riometer.MIN_SAMPLES = saved
    hist = {"bins": {str(b): v for b, v in bins.items()}, "done": []}
    r = riometer.build(hist, NOW)
    assert r["a30"] == 0, r
    assert max(a for _, a in r["series"]) < 0.45  # IRFs «snitt av de to høyeste» ga ~0,6 her
    # En ekte dempning på 1,5 dB i dag kommer fortsatt fram.
    for b in list(hist["bins"]):
        if int(b) >= NOW.timestamp() - 7200:
            hist["bins"][b] *= 10 ** (-1.5 / 10)
    r = riometer.build(hist, NOW)
    assert r["a30"] > 1.2 * (38.2 / 30) ** 2 * 0.7, r["a30"]


def test_too_few_days_waits_for_the_curve():
    r = riometer.build(_hist(days=4), NOW)
    assert r["a_db"] is None and r["a30"] is None and "bygger" in r["status"]


def test_update_history_fetches_today_yesterday_and_a_few_missing_days():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if "today" in str(request.url):
            d = datetime(NOW.year, NOW.month, NOW.day, tzinfo=timezone.utc)
            return httpx.Response(200, text="\n".join(day_lines(d, until=NOW)))
        y, m, dd = request.url.query.decode().split("/")
        if dd == "20":
            return httpx.Response(500)
        return httpx.Response(200, text="\n".join(day_lines(datetime(int(y), int(m), int(dd), tzinfo=timezone.utc))))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    hist, errors = update_history(None, NOW, client)
    assert seen[0] == riometer.TODAY_URL and seen[1].endswith("?2026/12/28")
    assert len(seen) == 2 + riometer.BACKFILL_PER_RUN
    assert hist["done"] == ["2026-12-24", "2026-12-25", "2026-12-26", "2026-12-27", "2026-12-28"]
    assert len(hist["bins"]) == 5 * 144 + 48 and not errors
    # Neste time: i dag igjen og de neste manglende; 20. desember feiler og prøves igjen senere.
    seen.clear()
    hist, errors = update_history(hist, NOW + timedelta(hours=1), client)
    assert [u.rsplit("?", 1)[-1] for u in seen[1:]] == ["2026/12/23", "2026/12/22", "2026/12/21", "2026/12/20"]
    assert errors and "2026-12-20" in errors[0] and "2026-12-20" not in hist["done"]
    # Det som er eldre enn KEEP_DAYS, kastes.
    later, _ = update_history(hist, NOW + timedelta(days=10), httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(503))))
    cut = datetime(2026, 12, 25, tzinfo=timezone.utc).timestamp()
    assert all(int(b) >= cut for b in later["bins"]) and later["done"] == ["2026-12-25", "2026-12-26", "2026-12-27", "2026-12-28"]


def rio(a30: float, t: str = "2026-12-29T07:50:00Z") -> dict:
    return {"name": "Lycksele", "lat": LYC[0], "lon": LYC[1], "mhz": 38.2, "time": t, "a_db": a30, "a30": a30}


def k_at(lat, lon, ev, kp=2, t=datetime(2026, 12, 29, 8, tzinfo=timezone.utc), pid="nvis"):
    geo = model.absorption_geometry(lat, lon)
    ks, parts = model.absorption_k(model.DLAYER_PASSES[pid], geo[pid], t, 0, kp, ev, model.subsolar_mlon(t), 0.0)
    return model._median(ks), parts


def test_measured_absorption_raises_quiet_model_near_lycksele_only():
    # Kp 1: modellen har ingen nordlysdempning. Riometeret måler 2 dB ved 30 MHz.
    assert k_at(*LYC, {}, kp=1)[0] == 0
    k, parts = k_at(*LYC, {"riometer": rio(2.0)}, kp=1)
    assert abs(k / 900 / model.DLAYER_PASSES["nvis"] - 2.0 * math.exp(-1 / 6 / model.RIO_TAU_H)) < 0.05 and parts["aurora"] > 0
    # Umeå (litt sør, samme lengde) får mye av det, Oslo lite, Roma ingenting.
    ku = k_at(63.83, 20.26, {"riometer": rio(2.0)}, kp=1)[0]
    ko = k_at(59.91, 10.75, {"riometer": rio(2.0)}, kp=1)[0]
    assert 0.6 * k < ku < k and ko < 0.3 * ku
    assert k_at(41.9, 12.5, {"riometer": rio(2.0)}, kp=1)[0] == 0


def test_quiet_riometer_lowers_a_storm_model_and_old_data_is_ignored():
    t = datetime(2026, 12, 29, 3, tzinfo=timezone.utc)
    k0 = k_at(*LYC, {}, kp=6, t=t)[0]
    assert k0 > 1000
    assert k_at(*LYC, {"riometer": rio(0.0, "2026-12-29T02:50:00Z")}, kp=6, t=t)[0] < 0.35 * k0
    # Fire timer gammel måling, eller en prognose som starter før målingen: ingen retting.
    assert k_at(*LYC, {"riometer": rio(0.0, "2026-12-28T23:00:00Z")}, kp=6, t=t)[0] == k0
    assert k_at(*LYC, {"riometer": rio(0.0, "2026-12-29T08:00:00Z")}, kp=6, t=t)[0] == k0
    # Mangler tallet (stille dag-kurven bygges), brukes ikke målingen.
    assert k_at(*LYC, {"riometer": {**rio(0.0, "2026-12-29T02:50:00Z"), "a30": None}}, kp=6, t=t)[0] == k0


def test_correction_fades_over_the_forecast():
    ev = {"riometer": rio(3.0, "2026-12-29T08:00:00Z")}
    fc = model.forecast(*LYC, datetime(2026, 12, 29, 8, tzinfo=timezone.utc), 8, 150, lambda _t: 1, events=ev)
    ks = [max(h["paths"]["nvis"].get("absorb", {"k": [0]})["k"]) for h in fc]
    assert ks[0] > 2000 and ks[0] > ks[2] > ks[5] and ks[7] < 0.1 * ks[0]
    plain = model.forecast(*LYC, datetime(2026, 12, 29, 8, tzinfo=timezone.utc), 1, 150, lambda _t: 1)[0]
    total = lambda h: sum(b["rating"] for b in h["paths"]["nvis"]["bands"].values())  # noqa: E731
    assert total(fc[0]) < total(plain)


def test_js_riometer_matches_python():
    t = datetime(2026, 12, 29, 8, tzinfo=timezone.utc)
    cases = [(LYC, 1, 2.0), (LYC, 6, 0.0), ((69.65, 18.96), 4, 1.2), ((63.83, 20.26), 3, 4.0)]
    py = []
    for (la, lo), kp, a in cases:
        ev = {"riometer": rio(a), "protons": 50.0}
        geo = model.absorption_geometry(la, lo)
        py.append({pid: model.absorption_k(model.DLAYER_PASSES[pid], geo[pid], t, 0, kp, ev, model.subsolar_mlon(t), 0.0)[0]
                   for pid in ("nvis", "eu", "dx")})
    script = f"""
const m = require({json.dumps(str(MODEL_JS))});
const t = {int(t.timestamp() * 1000)}, cases = {json.dumps([[c[0][0], c[0][1], c[1], c[2]] for c in cases])};
const rio = {json.dumps(rio(0))};
process.stdout.write(JSON.stringify(cases.map(([la, lo, kp, a]) => {{
  const ev = {{riometer: Object.assign({{}}, rio, {{a30: a}}), protons: 50}}, geo = m.absorptionGeometry(la, lo), out = {{}};
  for (const pid of ["nvis", "eu", "dx"]) out[pid] = m.absorptionK(m.DLAYER_PASSES[pid], geo[pid], t, 0, kp, ev, m.subsolarMlon(t), 0).ks;
  return out;
}})));
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    for a, b in zip(py, json.loads(res.stdout)):
        for pid in a:
            assert all(abs(x - y) < 1e-6 * max(1, x) for x, y in zip(a[pid], b[pid])), pid


def test_static_build_writes_riometer_and_keeps_history_when_irf_is_down(tmp_path, monkeypatch):
    from radiovaer import static_build
    data = tmp_path / "data"
    data.mkdir()
    (data / "riometer_history.json").write_text(json.dumps(_hist()), encoding="utf-8")
    monkeypatch.setattr(static_build.riosrc, "update_history", lambda prev, now, client=None: (prev, ["riometer: nede"]))
    monkeypatch.setattr(static_build.riosrc, "build", lambda hist, now: build(hist, NOW))
    out = tmp_path / "work"
    out.mkdir()
    static_build.write_riometer(out, str(data / "ionosonde_history.json"))
    assert json.loads((out / "riometer_history.json").read_text())["bins"]
    r = json.loads((out / "riometer.json").read_text())
    assert r["status"] == "ok" and r["source"].startswith("IRF")
    # Uten forrige historikk og uten IRF skrives ingenting.
    empty = tmp_path / "empty"
    empty.mkdir()
    static_build.write_riometer(empty, str(tmp_path / "nowhere" / "ionosonde_history.json"))
    assert not (empty / "riometer.json").exists()


def test_api_build_uses_riometer(tmp_path):
    from radiovaer import api_build
    assert api_build.riometer_summary(None) is None
    s = api_build.riometer_summary({**rio(1.0), "series": [["2026-12-29T07:50:00Z", 1.0]], "qdc_days": 14,
                                     "status": "ok", "source": riometer.SOURCE}, series=True)
    assert s["a30"] == 1.0 and s["series"] and "series" not in api_build.riometer_summary(s)
