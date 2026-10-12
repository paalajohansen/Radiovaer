"""Sporadisk E akkurat nå, fra ferske WSPR-spotter på 12, 10 og 6 m.

Spotter mellom 700 og 2300 km på disse båndene går nesten alltid via ett hopp
i E-laget (eller via F2 når MUF er høy; da er båndet åpent uansett). For hver
spot regnes midtpunktet ut, der signalet reflekteres, og midtpunktene samles i
celler på 2° × 2° per bånd. Modellen åpner båndet for Europa-avstanden der en
slik celle ligger nær et av refleksjonspunktene (se `model.es_observed`).

wspr.live er gratis for ikke-kommersiell bruk; dette er én spørring i timen.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx

WSPR_URL = "https://db1.wspr.live/"
ES_BANDS = {24: ("12m", 24.93), 28: ("10m", 28.5), 50: ("6m", 50.2)}
KM = (700, 2300)
WINDOW_MIN = 60
CELL_DEG = 2
MAX_SPOTS = 5000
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


def cells(data: dict) -> list[dict]:
    """Midtpunktene samlet per bånd og 2°-celle, med antall og siste tidspunkt."""
    acc: dict[tuple, dict] = {}
    for r in data.get("data", []):
        band = ES_BANDS.get(int(r["band"]))
        if band is None:
            continue
        lat, lon = midpoint(float(r["tx_lat"]), float(r["tx_lon"]), float(r["rx_lat"]), float(r["rx_lon"]))
        key = (band[0], math.floor(lat / CELL_DEG), math.floor(lon / CELL_DEG))
        t = r["time"].replace(" ", "T") + ("" if r["time"].endswith("Z") else "Z")
        c = acc.setdefault(key, {"band": band[0], "mhz": band[1], "lat": 0.0, "lon": 0.0, "n": 0, "time": t})
        c["lat"] += lat
        c["lon"] += lon
        c["n"] += 1
        c["time"] = max(c["time"], t)
    out = []
    for c in acc.values():
        c["lat"], c["lon"] = round(c["lat"] / c["n"], 2), round(c["lon"] / c["n"], 2)
        out.append(c)
    return sorted(out, key=lambda c: (-c["mhz"], -c["n"]))


def fetch_es(client: httpx.Client | None = None, now: datetime | None = None) -> dict:
    client = client or httpx.Client(timeout=60, headers={"User-Agent": "radiovaer/0.1 (lb7pj.no/radiovaer)"})
    now = now or datetime.now(timezone.utc)
    r = client.get(WSPR_URL + "?query=" + quote(query(now - timedelta(minutes=WINDOW_MIN))))
    r.raise_for_status()
    return {"time": now.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "window_min": WINDOW_MIN, "source": "WSPR via wspr.live", "cells": cells(r.json())}
