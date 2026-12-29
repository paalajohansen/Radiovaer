"""Sporadisk E akkurat nå: ferske spotter på 17–6 m og foEs fra ionosondene.

Spotter mellom 500 og 2300 km på 17, 15, 12, 10 og 6 m går nesten alltid via ett hopp
i E-laget (eller via F2 når MUF er høy; da er båndet åpent uansett). For hver
spot regnes midtpunktet ut, der signalet reflekteres, og midtpunktene samles i
celler på 2° × 2° per bånd ({"band", "mhz", "lat", "lon", "n", "time", "src"}).
Kildene er WSPR (wspr.live, én spørring i timen) og spotparene ("links") fra RBN og
DX-cluster i spots.json; serveren legger til PSKReporter og ferskere WSPR og RBN
live (frontend/api/v1/lib/es.php).

Ionosondene (GIRO/INGV via prop.kc2g.com) måler foEs rett over seg: Es-skyens
kritiske frekvens. Med skråfaktoren for et hopp på avstanden gir den hvor høyt Es
reflekterer (se `model.es_prob`). `sondes` plukker ut ferske målinger, også fra
ionogrammer der F2 er skjult av Es (da mangler foF2).

    indices.json["es"] = {"time", "window_min", "source", "cells", "sondes", "sources"}
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx

from .model import distance_km

WSPR_URL = "https://db1.wspr.live/"
ES_BANDS = {18: ("17m", 18.1), 21: ("15m", 21.2), 24: ("12m", 24.93), 28: ("10m", 28.5), 50: ("6m", 50.2)}
BAND_MHZ = {name: mhz for name, mhz in ES_BANDS.values()}
KM = (500, 2300)
WINDOW_MIN = 60
CELL_DEG = 2
MAX_SPOTS = 5000
SONDE_MAX_AGE = timedelta(hours=2)
SONDE_MIN_CONFIDENCE = 25
RAD = math.pi / 180


def query(since: datetime) -> str:
    bands = ",".join(str(b) for b in ES_BANDS)
    return (
        "SELECT time, band, tx_lat, tx_lon, rx_lat, rx_lon FROM wspr.rx "
        f"WHERE time >= '{since.strftime('%Y-%m-%d %H:%M:%S')}' AND band IN ({bands}) "
        f"AND distance BETWEEN {KM[0]} AND {KM[1]} ORDER BY time DESC LIMIT {MAX_SPOTS} FORMAT JSON"
    )


def midpoint(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[float, float]:
    """Midtpunktet langs storsirkelen."""
    p1, p2, l1 = lat1 * RAD, lat2 * RAD, lon1 * RAD
    dl = (lon2 - lon1) * RAD
    bx, by = math.cos(p2) * math.cos(dl), math.cos(p2) * math.sin(dl)
    lat = math.atan2(math.sin(p1) + math.sin(p2), math.hypot(math.cos(p1) + bx, by))
    lon = l1 + math.atan2(by, math.cos(p1) + bx)
    return lat / RAD, (lon / RAD + 540) % 360 - 180


def _iso(s: str) -> str:
    return s.replace(" ", "T") + ("" if s.endswith("Z") else "Z")


def _cells(rows, src: str) -> list[dict]:
    """rows: (band, mhz, lat1, lon1, lat2, lon2, tid, n). Midtpunktene samlet per bånd og 2°-celle."""
    acc: dict[tuple, dict] = {}
    for band, mhz, la1, lo1, la2, lo2, t, n in rows:
        lat, lon = midpoint(la1, lo1, la2, lo2)
        key = (band, math.floor(lat / CELL_DEG), math.floor(lon / CELL_DEG))
        c = acc.setdefault(key, {"band": band, "mhz": mhz, "lat": 0.0, "lon": 0.0, "n": 0, "time": t, "src": src})
        c["lat"] += lat * n
        c["lon"] += lon * n
        c["n"] += n
        c["time"] = max(c["time"], t)
    out = []
    for c in acc.values():
        c["lat"], c["lon"] = round(c["lat"] / c["n"], 2), round(c["lon"] / c["n"], 2)
        out.append(c)
    return sorted(out, key=lambda c: (-c["mhz"], -c["n"], c["lat"], c["lon"]))


def cells(data: dict) -> list[dict]:
    """WSPR-svaret som Es-celler, med antall spotter og siste tidspunkt."""
    rows = []
    for r in data.get("data", []):
        band = ES_BANDS.get(int(r["band"]))
        if band is not None:
            rows.append((band[0], band[1], float(r["tx_lat"]), float(r["tx_lon"]), float(r["rx_lat"]),
                         float(r["rx_lon"]), _iso(r["time"]), 1))
    return _cells(rows, "wspr")


def link_cells(links: list[dict], time: str) -> list[dict]:
    """Spotpar ("links" fra spots.py/spots.php) på 17–6 m og 500–2300 km som Es-celler, per kilde.
    Hvert par teller med sitt antall stasjonspar; tidspunktet er når settet ble hentet."""
    by_src: dict[str, list] = {}
    for x in links:
        mhz = BAND_MHZ.get(x["band"])
        a, b = x["a"], x["b"]
        if mhz is None or not KM[0] <= distance_km(a[0], a[1], b[0], b[1]) <= KM[1]:
            continue
        by_src.setdefault(x.get("src", "spots"), []).append(
            (x["band"], mhz, a[0], a[1], b[0], b[1], time, max(1, int(x.get("n", 1)))))
    out = []
    for s, rows in sorted(by_src.items()):
        out += _cells(rows, s)
    return out


def _parse_time(s: str) -> datetime:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def sondes(raw: list, now: datetime) -> list[dict]:
    """Siste ferske foEs per ionosonde fra KC2G stations.json: {"code", "name", "lat", "lon", "foes", "time"}.
    Målinger uten foEs (ingen Es, eller ikke tolket) tas ikke med."""
    latest: dict[str, dict] = {}
    for row in raw:
        st = row.get("station") or {}
        foes, cs = row.get("foes"), row.get("cs")
        if foes is None or not row.get("time") or not st.get("code"):
            continue
        if cs is not None and 0 <= cs < SONDE_MIN_CONFIDENCE:
            continue
        t = _parse_time(row["time"])
        if now - t > SONDE_MAX_AGE:
            continue
        item = {"code": st["code"], "name": st.get("name", st["code"]), "lat": float(st["latitude"]),
                "lon": float(st["longitude"]), "foes": round(float(foes), 2),
                "time": t.isoformat().replace("+00:00", "Z")}
        prev = latest.get(item["code"])
        if prev is None or item["time"] > prev["time"]:
            latest[item["code"]] = item
    return sorted(latest.values(), key=lambda x: x["code"])


def fetch_es(client: httpx.Client | None = None, now: datetime | None = None) -> dict:
    client = client or httpx.Client(timeout=60, headers={"User-Agent": "radiovaer/0.1 (lb7pj.no/radiovaer)"})
    now = now or datetime.now(timezone.utc)
    r = client.get(WSPR_URL + "?query=" + quote(query(now - timedelta(minutes=WINDOW_MIN))))
    r.raise_for_status()
    cs = cells(r.json())
    return {"time": now.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "window_min": WINDOW_MIN, "source": "WSPR via wspr.live", "cells": cs,
            "sources": {"wspr": len(cs)}, "sondes": []}


def add_sources(es: dict | None, spots: dict | None, raw_sondes: list | None, now: datetime | None = None) -> dict:
    """Legger Es-cellene fra spotparene i spots.json og foEs fra ionosondene til `es`
    (svaret fra `fetch_es`, eller None når WSPR ikke svarte)."""
    now = now or datetime.now(timezone.utc)
    out = es or {"time": now.replace(microsecond=0).isoformat().replace("+00:00", "Z"), "window_min": WINDOW_MIN,
                 "source": "", "cells": [], "sources": {}, "sondes": []}
    out.setdefault("sources", {})
    out.setdefault("cells", [])
    names = [out["source"]] if out.get("source") else []
    if spots and spots.get("links"):
        extra = link_cells(spots["links"], spots["time"])
        out["cells"] = out["cells"] + extra
        for c in extra:
            out["sources"][c["src"]] = out["sources"].get(c["src"], 0) + 1
        if extra:
            names.append("RBN og DX-cluster via HamQTH")
    if raw_sondes:
        out["sondes"] = sondes(raw_sondes, now)
        if out["sondes"]:
            names.append("foEs fra GIRO/INGV via prop.kc2g.com")
    out["source"] = ", ".join(names)
    return out
