"""Henter siste TEC-kart fra GNSS (NOAA SWPC GloTEC) og skriver det som et rutenett.

GloTEC er en dataassimilerende modell av ionosfæren som bruker TEC målt fra tusenvis
av bakkebaserte GNSS-mottakere (IGS, UNAVCO, NRCan m.fl.) og COSMIC-2. Kartet kommer
hvert 10. minutt, rundt 15–30 minutter forsinket, i 2,5° breddegrad × 5° lengdegrad.
Data fra NOAA SWPC er offentlige (US Government work) og fritt brukbare.

Index: `geojson_2d_urt.json` lister filene (url, time_tag) for de siste døgnene.
Hver fil er GeoJSON med ett punkt per rutenettpunkt og TEC i egenskapen `tec`.
Rutenettet lagres som {time, lats, lons, tec[lat][lon]} (se model.tec_at).
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone

import httpx

BASE = "https://services.swpc.noaa.gov"
INDEX_URL = f"{BASE}/products/glotec/geojson_2d_urt.json"
TEC_KEYS = ("tec", "TEC", "vtec", "VTEC")


def _client() -> httpx.Client:
    return httpx.Client(timeout=60, headers={"User-Agent": "radiovaer/0.1 (lb7pj.no/radiovaer)"}, follow_redirects=True)


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _point(geom: dict) -> tuple[float, float] | None:
    """(lat, lon) for et punkt, eller midten av en rute."""
    if not geom:
        return None
    c = geom.get("coordinates")
    if geom.get("type") == "Point" and c:
        return float(c[1]), float(c[0])
    if geom.get("type") == "Polygon" and c and c[0]:
        ring = c[0][:-1] if len(c[0]) > 1 and c[0][0] == c[0][-1] else c[0]
        return sum(p[1] for p in ring) / len(ring), sum(p[0] for p in ring) / len(ring)
    return None


def parse_geojson(data: dict, time_tag: str | None = None) -> dict:
    """Rutenett fra én GloTEC-fil. Kaster ValueError hvis den ikke har TEC-verdier."""
    vals: dict[tuple[float, float], float] = {}
    for f in data.get("features", []):
        pt = _point(f.get("geometry") or {})
        props = f.get("properties") or {}
        v = next((props[k] for k in TEC_KEYS if props.get(k) is not None), None)
        if pt is None or v is None:
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        if v != v or v < 0 or v > 500:  # NaN og fyllverdier
            continue
        lat, lon = round(pt[0], 3), round((pt[1] + 180) % 360 - 180, 3)
        vals[(lat, lon)] = v
    if len(vals) < 100:
        keys = sorted({k for f in data.get("features", [])[:5] for k in (f.get("properties") or {})})
        raise ValueError(f"for få TEC-verdier ({len(vals)}); egenskaper: {keys}")
    lats = sorted({k[0] for k in vals})
    lons = sorted({k[1] for k in vals})
    tec = [[(round(vals[(la, lo)], 1) if (la, lo) in vals else None) for lo in lons] for la in lats]
    t = time_tag or data.get("time_tag") or (data.get("properties") or {}).get("time_tag")
    if not t:
        raise ValueError("mangler tidspunkt")
    t = _iso(datetime.fromisoformat(t.replace("Z", "+00:00")).replace(tzinfo=timezone.utc))
    return {"time": t, "source": "NOAA SWPC GloTEC (GNSS)", "lats": lats, "lons": lons, "tec": tec}


def fetch_index(client: httpx.Client | None = None) -> list[dict]:
    r = (client or _client()).get(INDEX_URL)
    r.raise_for_status()
    return sorted(r.json(), key=lambda e: e["time_tag"])


def fetch_grid(entry: dict, client: httpx.Client | None = None) -> dict:
    r = (client or _client()).get(BASE + entry["url"])
    r.raise_for_status()
    return parse_geojson(r.json(), entry["time_tag"])


def fetch_latest(client: httpx.Client | None = None) -> dict:
    """Det nyeste kartet; prøver de tre siste filene i indeksen."""
    client = client or _client()
    err: Exception | None = None
    for entry in reversed(fetch_index(client)[-3:]):
        try:
            return fetch_grid(entry, client)
        except Exception as e:  # noqa: BLE001 - prøv forrige fil
            err = e
    raise RuntimeError(f"ingen brukbare GloTEC-filer: {err}")


def summary(grid: dict) -> str:
    n = sum(v is not None for row in grid["tec"] for v in row)
    top = max(v for row in grid["tec"] for v in row if v is not None)
    return f"{grid['time']}, {len(grid['lats'])}×{len(grid['lons'])} punkter ({n} med verdi), maks {top} TECU"


if __name__ == "__main__":
    g = fetch_latest()
    print(summary(g), file=sys.stderr)
