"""Hvilke bånd som faktisk går akkurat nå, fra WSPR-spotter siste time.

Hver spot telles i begge ender: hos senderen og hos mottakeren. Endene samles
i celler på 2° × 4° per bånd, og for hver celle tas med:

- `act`: hvor mange ulike WSPR-stasjoner i cellen som hørte eller ble hørt på
  båndet i det hele tatt (alle avstander), altså om det er aktivitet der,
- per avstandsklasse (nær, Europa, DX): antall stasjoner med spotter på den
  avstanden og median SNR omregnet til dB-Hz ved 100 W, som i `validate.py`.

Nettsiden bruker cellene rundt stedet til å justere prognosen de nærmeste
timene (se `model.wspr_nowcast` og `model.apply_wspr`).

    data/wspr.json  ←  fetch_wspr()

wspr.live er gratis for ikke-kommersiell bruk; dette er én spørring i timen.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx

from .validate import PATH_KM, WSPR_BANDS, WSPR_URL

WINDOW_MIN = 60
CELL_DEG = (2, 4)  # breddegrad, lengdegrad
MAX_ROWS = 20000


def query(since: datetime, until: datetime) -> str:
    fmt = "%Y-%m-%d %H:%M:%S"
    cls = ", ".join(f"distance BETWEEN {lo} AND {hi}, '{p}'" for p, (lo, hi) in PATH_KM.items())
    bands = ",".join(str(b) for b in WSPR_BANDS)
    return (
        f"SELECT band, floor(e.1 / {CELL_DEG[0]}) AS cy, floor(e.2 / {CELL_DEG[1]}) AS cx, "
        "avg(e.1) AS lat, avg(e.2) AS lon, "
        f"multiIf({cls}, 'x') AS path, count() AS n, uniqExact(e.3) AS st, "
        # SNR i 2500 Hz → dB-Hz (+34) og omregnet til 100 W (50 dBm).
        "quantileExact(0.5)(toInt16(snr) + 84 - toInt16(power)) AS snr "
        "FROM wspr.rx ARRAY JOIN [(toFloat64(tx_lat), toFloat64(tx_lon), toString(tx_sign)), "
        "(toFloat64(rx_lat), toFloat64(rx_lon), toString(rx_sign))] AS e "
        f"WHERE time >= '{since.strftime(fmt)}' AND time < '{until.strftime(fmt)}' "
        f"AND band IN ({bands}) AND power BETWEEN 20 AND 50 "
        f"GROUP BY band, cy, cx, path ORDER BY n DESC LIMIT {MAX_ROWS} FORMAT JSON"
    )


def cells(data: dict) -> list[dict]:
    """Én celle per bånd og 2° × 4°-rute: aktivitet og spotter per avstandsklasse."""
    acc: dict[tuple, dict] = {}
    for r in data.get("data", []):
        band = WSPR_BANDS.get(int(r["band"]))
        if band is None:
            continue
        n = int(r["n"])
        c = acc.setdefault((band, int(float(r["cy"])), int(float(r["cx"]))),
                           {"band": band, "lat": 0.0, "lon": 0.0, "n": 0, "act": 0})
        c["lat"] += float(r["lat"]) * n
        c["lon"] += float(r["lon"]) * n
        c["n"] += n
        # Stasjoner telles per avstand; samme stasjon kan være med i flere, så det
        # største tallet er det beste anslaget for hvor mange som er aktive.
        c["act"] = max(c["act"], int(r["st"]))
        if r["path"] in PATH_KM:
            c[r["path"]] = [int(r["st"]), round(float(r["snr"]), 1)]
    out = []
    for c in acc.values():
        c["lat"], c["lon"] = round(c["lat"] / c["n"], 2), round(c["lon"] / c["n"], 2)
        del c["n"]
        out.append(c)
    return sorted(out, key=lambda c: (c["band"], -c["act"]))


def fetch_wspr(client: httpx.Client | None = None, now: datetime | None = None) -> dict:
    client = client or httpx.Client(timeout=90, headers={"User-Agent": "radiovaer/0.1 (lb7pj.no/radiovaer)"})
    now = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    r = client.get(WSPR_URL + "?query=" + quote(query(now - timedelta(minutes=WINDOW_MIN), now)))
    r.raise_for_status()
    return {"time": now.isoformat().replace("+00:00", "Z"), "window_min": WINDOW_MIN,
            "source": "WSPR via wspr.live", "cells": cells(r.json())}


def summary(data: dict) -> str:
    cs = data["cells"]
    return f"{len(cs)} celler, {sum(c['act'] for c in cs)} stasjonstreff, " \
           f"{len({(round(c['lat']), round(c['lon'])) for c in cs})} steder"

