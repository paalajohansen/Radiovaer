"""Nordlysvarselet OVATION Prime fra NOAA SWPC, pakket for nettsiden og PHP-modellen.

NOAA publiserer sannsynligheten (0–100 %) for synlig nordlys i et rutenett på 1°×1°
over hele kloden, for omtrent en halvtime fram. Det samme området gir dempning i
D-laget (nordlysabsorpsjon), så modellen bruker varselet til å finne ovalen de
nærmeste timene før den går over til en oval regnet ut fra Kp.

Vi beholder bare breddegradene der ovalen kan ligge (fra LAT0 og polover) og slår
sammen to og to lengdegrader, slik at fila blir rundt 30 kB.
"""

from __future__ import annotations

import math

import httpx

from .swpc import BASE, _parse_time

URL = f"{BASE}/json/ovation_aurora_latest.json"
LAT0 = 40
LON_STEP = 2


def _iso(s: str | None) -> str | None:
    if not s:
        return None
    return _parse_time(str(s)).isoformat().replace("+00:00", "Z")


def parse(data: dict) -> dict:
    """Gjør NOAAs punktliste ([lon, lat, %], lon 0–359) om til rader per breddegrad.

    Svarer med {"time": varseltid, "observed": måletid, "lat0", "lon_step",
    "north": [rad per breddegrad LAT0..90], "south": [rad per breddegrad -LAT0..-90]},
    der hver rad har 360 / LON_STEP verdier fra lengdegrad 0 østover.
    """
    n = 360 // LON_STEP
    acc = {h: [[[0, 0] for _ in range(n)] for _ in range(91 - LAT0)] for h in ("north", "south")}
    for lon, lat, val in data["coordinates"]:
        if abs(lat) < LAT0:
            continue
        rows = acc["north" if lat >= 0 else "south"]
        cell = rows[int(round(abs(lat))) - LAT0][int(math.floor(float(lon) % 360 / LON_STEP + 0.5)) % n]
        cell[0] += float(val)
        cell[1] += 1
    out = {"time": _iso(data.get("Forecast Time")), "observed": _iso(data.get("Observation Time")),
           "lat0": LAT0, "lon_step": LON_STEP}
    if out["time"] is None:
        raise ValueError("OVATION mangler «Forecast Time»")
    for h, rows in acc.items():
        out[h] = [[int(round(s / c)) if c else 0 for s, c in row] for row in rows]
    return out


def summary(ov: dict) -> str:
    peak = max(max(r) for r in ov["north"])
    return f"varsel {ov['time']}, høyest {peak} % i nord"


def fetch_ovation(client: httpx.Client | None = None) -> dict:
    client = client or httpx.Client(timeout=30, headers={"User-Agent": "radiovaer/0.1"})
    r = client.get(URL)
    r.raise_for_status()
    return parse(r.json())
