"""Solutbrudd, protonhendelser og fersk Kp fra NOAA SWPC (GOES-satellittene).

Røntgenfluksen gir dempning i D-laget på dagsiden (radio blackout, NOAA R-skala),
protonfluksen gir dempning over polområdene (PCA, NOAA S-skala), og estimert
Kp fra minuttdata gir et ferskere «nå» enn 3-timersblokkene.
"""

from __future__ import annotations

from datetime import datetime, timezone

import httpx

from .swpc import BASE, _parse_time

XRAY_URL = f"{BASE}/json/goes/primary/xrays-6-hour.json"
PROTON_URL = f"{BASE}/json/goes/primary/integral-protons-6-hour.json"
KP_1M_URL = f"{BASE}/json/planetary_k_index_1m.json"

XRAY_BAND = "0.1-0.8nm"
PROTON_ENERGY = ">=10 MeV"
MAX_AGE_MIN = 60  # eldre målinger brukes ikke


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def _latest(rows: list[dict], now: datetime, key: str, keep) -> dict | None:
    best = None
    for r in rows:
        if not keep(r) or r.get(key) in (None, ""):
            continue
        try:
            t = _parse_time(str(r["time_tag"]))
            v = float(r[key])
        except (KeyError, ValueError):
            continue
        if (now - t).total_seconds() > MAX_AGE_MIN * 60:
            continue
        if best is None or t > best[0]:
            best = (t, v)
    return None if best is None else {"time": _iso(best[0]), "value": best[1]}


def parse_xray(data: list, now: datetime) -> dict | None:
    """Siste røntgenfluks (W/m², 0,1–0,8 nm) og høyeste verdi siste time."""
    rows = [r for r in data if r.get("energy") == XRAY_BAND and r.get("flux") is not None]
    last = _latest(rows, now, "flux", lambda r: True)
    if last is None:
        return None
    peak = max(float(r["flux"]) for r in rows
               if (now - _parse_time(str(r["time_tag"]))).total_seconds() <= 3600)
    return {"time": last["time"], "flux": last["value"], "peak_1h": max(peak, last["value"])}


def parse_protons(data: list, now: datetime) -> dict | None:
    last = _latest(data, now, "flux", lambda r: r.get("energy") == PROTON_ENERGY)
    return None if last is None else {"time": last["time"], "flux": last["value"]}


def parse_kp_1m(data: list, now: datetime) -> dict | None:
    last = _latest(data, now, "estimated_kp", lambda r: True)
    return None if last is None else {"time": last["time"], "kp": last["value"]}


def fetch_events(client: httpx.Client | None = None, now: datetime | None = None) -> dict:
    """Henter alle tre; en kilde som feiler blir None og nevnes i `errors`."""
    client = client or httpx.Client(timeout=15, headers={"User-Agent": "radiovaer/0.1"})
    now = now or datetime.now(timezone.utc)
    out: dict = {"errors": []}
    for name, url, parse in (("xray", XRAY_URL, parse_xray), ("protons", PROTON_URL, parse_protons),
                             ("kp_estimate", KP_1M_URL, parse_kp_1m)):
        try:
            r = client.get(url)
            r.raise_for_status()
            out[name] = parse(r.json(), now)
        except Exception as e:  # noqa: BLE001 - siden virker uten disse
            out[name] = None
            out["errors"].append(f"{name}: {e}")
    return out
