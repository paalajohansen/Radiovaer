"""Stedsoppslag: koordinater, Maidenhead-lokator eller stedsnavn via Open-Meteo."""

from __future__ import annotations

import re

import httpx

OPEN_METEO_URL = "https://geocoding-api.open-meteo.com/v1/search"

_COORD = re.compile(r"^\s*(-?\d+(?:[.,]\d+)?)\s*[,;\s]\s*(-?\d+(?:[.,]\d+)?)\s*$")
_LOCATOR = re.compile(r"^\s*([A-R]{2})(\d{2})([A-X]{2})?\s*$", re.IGNORECASE)


def to_locator(lat: float, lon: float) -> str:
    lo, la = lon + 180, lat + 90
    s = chr(65 + int(lo // 20)) + chr(65 + int(la // 10)) + str(int((lo % 20) // 2)) + str(int(la % 10))
    return s + chr(97 + int((lo % 2) * 12)) + chr(97 + int((la % 1) * 24))


def from_locator(s: str) -> tuple[float, float] | None:
    m = _LOCATOR.match(s)
    if not m:
        return None
    u = s.strip().upper()
    lon = (ord(u[0]) - 65) * 20 - 180 + int(u[2]) * 2
    lat = (ord(u[1]) - 65) * 10 - 90 + int(u[3])
    if m.group(3):
        lon += (ord(u[4]) - 65) * 5 / 60 + 2.5 / 60
        lat += (ord(u[5]) - 65) * 2.5 / 60 + 1.25 / 60
    else:
        lon += 1
        lat += 0.5
    return lat, lon


def approx_tz(lon: float) -> str:
    off = round(lon / 15)
    return "Etc/GMT" if off == 0 else f"Etc/GMT{'-' if off > 0 else '+'}{abs(off)}"


def parse_direct(q: str) -> dict | None:
    """Tolker koordinater og lokatorer uten nettverkskall."""
    c = _COORD.match(q)
    if c:
        lat, lon = float(c.group(1).replace(",", ".")), float(c.group(2).replace(",", "."))
        if abs(lat) <= 90 and abs(lon) <= 180:
            return {"name": f"{lat:.2f}, {lon:.2f}", "lat": lat, "lon": lon, "tz": approx_tz(lon), "kind": "koordinater"}
    loc = from_locator(q)
    if loc:
        lat, lon = loc
        return {"name": f"Lokator {q.strip().upper()}", "lat": lat, "lon": lon, "tz": approx_tz(lon), "kind": "lokator"}
    return None


class Geocoder:
    def __init__(self, client: httpx.Client | None = None):
        self._client = client or httpx.Client(timeout=10, headers={"User-Agent": "radiovaer/0.1"})

    def search(self, q: str, count: int = 6) -> list[dict]:
        direct = parse_direct(q)
        if direct:
            return [direct]
        if len(q.strip()) < 2:
            return []
        r = self._client.get(OPEN_METEO_URL, params={"name": q.strip(), "count": count, "language": "nb", "format": "json"})
        r.raise_for_status()
        out = []
        for x in r.json().get("results", []) or []:
            detail = ", ".join(v for v in (x.get("admin1"), x.get("country")) if v)
            out.append({
                "name": x["name"],
                "detail": detail,
                "lat": x["latitude"],
                "lon": x["longitude"],
                "tz": x.get("timezone") or approx_tz(x["longitude"]),
                "kind": "sted",
            })
        return out
