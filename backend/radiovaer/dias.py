"""Ionosonder fra DIAS (European Digital Upper Atmosphere Server, National Observatory of Athens).

DIAS sitt Ionostream-API gir de autotolkede verdiene (SAO-filene) fra de europeiske
Digisondene nesten i sanntid, uten nøkkel:

    https://electron.space.noa.gr/ionostream/api/v2/idb/sao?start=...&end=...&stations=RL052

Det gir to ting KC2G ikke gir:
- Chilton (RL052, England), som ikke er med hos KC2G.
- Reserve for de andre europeiske ionosondene (Juliusruh, Průhonice, Dourbes, Sopron,
  Roma, Roquetes, Athen) hvis KC2G er nede eller henger etter.

Regelen er at KC2G brukes når den har en ferskere måling enn FRESH_MIN (den har
kvalitetsscoren cs fra GIRO), og DIAS bare fyller inn der KC2G mangler eller er gammel.

DIAS har ingen kvalitetsscore. Autotolkingen bommer ofte grovt: Chilton ga natt til
29. desember 2026 foF2 9–15 MHz i rundt hver tredje måling mellom målinger på 2–3 MHz.
Derfor kastes først målinger utenfor PLAUS (0,4–1,8 ganger modellens foF2; justeringen
mot ionosondene går uansett ikke utenfor 0,5–1,8), og så sammenlignes hver måling med naboene
(de SPIKE_NEAR nærmeste innen SPIKE_WIN_MIN minutter): er den mer enn SPIKE_RATIO ganger
fra over halvparten av dem, kastes den. Målinger med færre enn to naboer får lav cs og veier mindre.

Vilkår (dias.space.noa.gr/dias/ui/pages/rules): fritt for utdanning og ikke-kommersiell
bruk, med kreditering av DIAS. Verdiene merkes "source": "dias".
"""

from __future__ import annotations

import time as _time
from datetime import datetime, timedelta, timezone
from typing import Callable

import httpx

SAO_URL = "https://electron.space.noa.gr/ionostream/api/v2/idb/sao"
CHARS = ("foF2", "mufD", "hF2", "foEs")
# Ionosondene DIAS har (API-et godtar bare disse kodene). Koordinatene er de samme som hos KC2G.
STATIONS = {
    "AT138": ("Athens, Greece", 38.0, 23.5),
    "DB049": ("Dourbes, Belgium", 50.1, 4.6),
    "EA036": ("El Arenosillo, Spain", 37.1, -6.7),
    "EB040": ("Roquetes, Spain", 40.8, 0.5),
    "JR055": ("Juliusruh, Germany", 54.6, 13.4),
    "PQ052": ("Pruhonice, Czech Republic", 50.0, 14.6),
    "RL052": ("Chilton, United Kingdom", 51.5, -0.6),
    "RO041": ("Rome, Italy RO041", 41.8, 12.5),
    "SO148": ("Sopron, Hungary", 47.63, 16.72),
    "TR170": ("EISCAT Tromso, Norway", 69.58, 19.22),
}
RECENT_H = 2.0  # hvor langt tilbake det hentes hver gang (nok naboer til piggfilteret)
FRESH_MIN = 60.0  # KC2G-målinger nyere enn dette brukes framfor DIAS
SPIKE_WIN_MIN = 60.0  # naboene letes etter innenfor så mange minutter
SPIKE_NEAR = 4  # de så mange nærmeste naboene i tid sammenlignes med
SPIKE_RATIO = 1.6
PLAUS = (0.4, 1.8)  # målt/modell foF2 utenfor dette er feiltolkinger
CS_CHECKED = 75  # bestått sammenligning med minst to naboer
CS_LONE = 30  # for få naboer til å sjekke
HIST_CHUNK = timedelta(days=1)
HIST_MAX_FETCH = 6  # høyst så mange historikkspørringer per kjøring


def _parse_time(s: str) -> datetime:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _val(x) -> float | None:
    """DIAS bruker 9999 for «ikke tolket»."""
    if x is None:
        return None
    x = float(x)
    return None if x >= 9990 or x <= 0 else x


def measurements(entries: list) -> dict[str, list[dict]]:
    """SAO-svaret som målinger per ionosonde, eldste først: {"time", "fof2", "mufd", "hf2", "foes"}."""
    by: dict[str, dict[str, dict]] = {}
    for e in entries or []:
        ds, sc = e.get("dataset") or {}, e.get("scaled") or {}
        code, ts = ds.get("ursi_code"), ds.get("timestamp")
        if code not in STATIONS or not ts:
            continue
        t = _parse_time(ts).replace(microsecond=0)
        by.setdefault(code, {})[t.isoformat()] = {
            "time": t, "fof2": _val(sc.get("foF2")), "mufd": _val(sc.get("mufD")),
            "hf2": _val(sc.get("hF2")), "foes": _val(sc.get("foEs"))}
    return {c: [v[k] for k in sorted(v)] for c, v in sorted(by.items())}


def _agree(a: float, b: float) -> bool:
    return b / SPIKE_RATIO <= a <= b * SPIKE_RATIO


def _keep(x: float, others: list[float]) -> bool:
    """Minst halvparten av naboene er innenfor SPIKE_RATIO. (En median holder ikke: to
    feiltolkinger blant fire naboer, som hos Chilton, drar den med seg.)"""
    return 2 * sum(_agree(x, o) for o in others) >= len(others)


Plaus = Callable[[float, float, datetime], float]  # (lat, lon, tid) -> modellens foF2


def despike(ms: list[dict], code: str | None = None, plaus: Plaus | None = None) -> list[dict]:
    """Kaster foF2 (og MUF) som avviker grovt fra modellen (med `plaus`) eller naboene;
    setter cs. Målinger uten foF2 kastes."""
    win = timedelta(minutes=SPIKE_WIN_MIN)
    if plaus and code in STATIONS:
        _n, lat, lon = STATIONS[code]
        ms = [m if m["fof2"] is None or PLAUS[0] <= m["fof2"] / plaus(lat, lon, m["time"]) <= PLAUS[1]
              else {**m, "fof2": None} for m in ms]
    out = []
    for i, m in enumerate(ms):
        if m["fof2"] is None:
            continue
        near = sorted((o for j, o in enumerate(ms) if j != i and o["fof2"] is not None
                       and abs(o["time"] - m["time"]) <= win), key=lambda o: abs(o["time"] - m["time"]))[:SPIKE_NEAR]
        if near and not _keep(m["fof2"], [o["fof2"] for o in near]):
            continue
        r = {**m, "cs": CS_CHECKED if len(near) >= 2 else CS_LONE}
        mu = [o["mufd"] for o in near if o["mufd"] is not None]
        if r["mufd"] is not None and mu and not _keep(r["mufd"], mu):
            r["mufd"] = None
        out.append(r)
    return out


def kc2g_row(code: str, m: dict) -> dict:
    """En måling i samme form som en rad i KC2G sin stations.json."""
    name, lat, lon = STATIONS[code]
    return {"station": {"code": code, "name": name, "latitude": lat, "longitude": lon, "id": None},
            "time": m["time"].strftime("%Y-%m-%dT%H:%M:%S"), "fof2": m["fof2"], "mufd": m["mufd"],
            "hf2": m["hf2"], "hmf2": None, "foes": m["foes"], "cs": m["cs"], "source": "dias"}


def clean_rows(entries: list, plaus: Plaus | None = None) -> dict[str, list[dict]]:
    """SAO-svaret som rensede KC2G-rader per ionosonde, eldste først."""
    return {c: [kc2g_row(c, m) for m in despike(ms, c, plaus)] for c, ms in measurements(entries).items()}


def _latest_time(raw: list) -> dict[str, datetime]:
    out: dict[str, datetime] = {}
    for row in raw or []:
        code = (row.get("station") or {}).get("code")
        if not code or not row.get("time") or row.get("fof2") is None:
            continue
        t = _parse_time(row["time"])
        if code not in out or t > out[code]:
            out[code] = t
    return out


def needed(raw: list, now: datetime) -> set[str]:
    """Ionosondene der KC2G ikke har en måling nyere enn FRESH_MIN minutter."""
    lt = _latest_time(raw)
    return {c for c in STATIONS if c not in lt or now - lt[c] > timedelta(minutes=FRESH_MIN)}


def merge(raw: list, dias_rows: dict[str, list[dict]], now: datetime) -> list:
    """KC2G-radene pluss siste DIAS-måling for ionosondene KC2G mangler (se `needed`).
    Raden fra DIAS tas bare med når den er nyere enn KC2G sin."""
    raw = list(raw or [])
    lt = _latest_time(raw)
    for code in sorted(needed(raw, now)):
        rows = dias_rows.get(code) or []
        if rows and (code not in lt or _parse_time(rows[-1]["time"]) > lt[code]):
            raw.append(rows[-1])
    return raw


def _client() -> httpx.Client:
    return httpx.Client(timeout=40, headers={"User-Agent": "radiovaer/0.1 (lb7pj.no/radiovaer)"})


def fetch_sao(client: httpx.Client, start: datetime, end: datetime, stations: list[str] | None = None) -> list:
    params: list[tuple[str, str]] = [("start", start.strftime("%Y-%m-%dT%H:%M:%S")),
                                     ("end", end.strftime("%Y-%m-%dT%H:%M:%S"))]
    params += [("stations", s) for s in stations or []]
    params += [("characteristics", c) for c in CHARS]
    r = client.get(SAO_URL, params=params)
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, list):
        raise ValueError("DIAS svarte ikke med en liste")
    return data


def fetch_recent(client: httpx.Client | None = None, now: datetime | None = None,
                 plaus: Plaus | None = None) -> dict[str, list[dict]]:
    """De siste RECENT_H timene fra alle DIAS-ionosondene, renset."""
    now = now or datetime.now(timezone.utc)
    return clean_rows(fetch_sao(client or _client(), now - timedelta(hours=RECENT_H), now + timedelta(minutes=5)),
                      plaus)


def fill_history(hist: dict, prev: dict | None, recent: dict[str, list[dict]], kc2g_raw: list, now: datetime,
                 fetch: Callable[[str, datetime, datetime], list] | None, days: int,
                 plaus: Plaus | None = None) -> dict:
    """Legger DIAS-målingene inn i historikken fra ionosondes.update_history.

    - Ionosonder som finnes i forrige historikk, men som KC2G ikke lenger har med
      (f.eks. Chilton, eller alle når KC2G er nede), tas med videre.
    - For ionosondene KC2G mangler, legges de siste målingene fra DIAS inn, og det som
      mangler bakover (høyst `days` døgn) hentes med `fetch(code, start, end)`, ett døgn
      om gangen og høyst HIST_MAX_FETCH spørringer.
    """
    from .ionosondes import add_rows

    cut = now - timedelta(days=days)
    stations = dict(hist.get("stations") or {})
    for code, h in ((prev or {}).get("stations") or {}).items():
        if code in stations:
            continue
        rows = {k: v for k, v in (h.get("rows") or {}).items() if _parse_time(k) >= cut}
        if rows:
            stations[code] = {**h, "rows": rows}
    fetched = 0
    # Bare ionosonder DIAS faktisk har målinger fra nå; de med kortest historikk først.
    todo = [c for c in needed(kc2g_raw, now) if recent.get(c)]
    for code in sorted(todo, key=lambda c: (len((stations.get(c) or {}).get("rows") or {}), c)):
        name, lat, lon = STATIONS[code]
        h = stations.get(code) or {"id": None, "name": name, "lat": lat, "lon": lon, "rows": {}}
        rows = dict(h["rows"])
        first_recent = _parse_time(recent[code][0]["time"]) if recent.get(code) else now
        last = max((_parse_time(k) for k in rows), default=None)
        start = max(cut, last or cut)
        while fetch and fetched < HIST_MAX_FETCH and start < first_recent - timedelta(minutes=30):
            end = min(start + HIST_CHUNK, first_recent)
            try:
                add_rows(rows, [kc2g_row(code, m) for m in despike(measurements(fetch(code, start, end)).get(code, []), code, plaus)])
            except Exception:  # noqa: BLE001 - prøver igjen neste time
                break
            fetched += 1
            start = end
        add_rows(rows, recent.get(code) or [])
        if rows:
            stations[code] = {**h, "rows": dict(sorted(rows.items()))}
    return {**hist, "stations": dict(sorted(stations.items()))}


def fetch_history(client: httpx.Client | None = None) -> Callable[[str, datetime, datetime], list]:
    client = client or _client()

    def fetch(code: str, start: datetime, end: datetime) -> list:
        data = fetch_sao(client, start, end, [code])
        _time.sleep(0.5)  # skånsomt mot DIAS
        return data
    return fetch
