"""Henter målt foF2 fra ionosonder (GIRO/INGV, samlet av prop.kc2g.com; DIAS fyller inn, se dias.py).

I tillegg til siste måling per ionosonde holdes en historikk over de siste døgnene
(én verdi per halvtime), og av den regnes en døgnprofil: hvor mye modellen har
bommet til hver UTC-halvtime de siste PROFILE_DAYS døgnene (se model.nowcast).
Historikken hentes fra forrige publiserte fil og fylles på fra KC2G sin
sonde_export, bare med målingene som er kommet siden sist.
"""

from __future__ import annotations

import math
import statistics
import time as _time
from datetime import datetime, timedelta, timezone
from typing import Callable

import httpx

from . import model

STATIONS_URL = "https://prop.kc2g.com/api/stations.json"
EXPORT_URL = "https://prop.kc2g.com/api/sonde_export"
MIN_CONFIDENCE = 25  # KC2G sin kvalitetsscore (cs) fra 0 til 100
MAX_AGE = timedelta(hours=6)
HISTORY_DAYS = model.PROFILE_DAYS + 1
SLOT = timedelta(minutes=30)


def _parse_time(s: str) -> datetime:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def parse_stations(data: list, now: datetime) -> list[dict]:
    """Plukker ut ferske målinger av god kvalitet, nyeste per ionosonde."""
    latest: dict[str, dict] = {}
    for row in data:
        st = row.get("station") or {}
        fof2, cs = row.get("fof2"), row.get("cs")
        if fof2 is None or not row.get("time") or not st.get("code"):
            continue
        if cs is not None and 0 <= cs < MIN_CONFIDENCE:
            continue
        t = _parse_time(row["time"])
        if now - t > MAX_AGE:
            continue
        item = {
            "code": st["code"],
            "name": st.get("name", st["code"]),
            "lat": float(st["latitude"]),
            "lon": float(st["longitude"]),
            "id": st.get("id"),
            "time": t.isoformat().replace("+00:00", "Z"),
            "fof2": float(fof2),
            "mufd": float(row["mufd"]) if row.get("mufd") is not None else None,
            # hmF2 er reell høyde på F2-toppen (regnet om fra ionogrammet), hF2 er minste
            # virtuelle høyde (h'F) fra ekkotiden, som om signalet gikk med lysfart hele veien.
            "hmf2": round(float(row["hmf2"]), 1) if row.get("hmf2") is not None else None,
            "hf2": round(float(row["hf2"]), 1) if row.get("hf2") is not None else None,
            "cs": cs if cs is not None and cs >= 0 else 50,
            # Hvor målingen kom fra: KC2G, eller DIAS der KC2G manglet (se dias.py).
            "src": "dias" if row.get("source") == "dias" else "kc2g",
        }
        prev = latest.get(item["code"])
        if prev is None or item["time"] > prev["time"]:
            latest[item["code"]] = item
    return sorted(latest.values(), key=lambda x: x["code"])


def _client() -> httpx.Client:
    return httpx.Client(timeout=30, headers={"User-Agent": "radiovaer/0.1 (lb7pj.no/radiovaer)"})


def fetch_raw(client: httpx.Client | None = None) -> list:
    r = (client or _client()).get(STATIONS_URL)
    r.raise_for_status()
    return r.json()


def fetch_stations(client: httpx.Client | None = None, now: datetime | None = None) -> list[dict]:
    return parse_stations(fetch_raw(client), now or datetime.now(timezone.utc))


# ---------- Historikk og døgnprofil ----------

def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def _slot(t: datetime) -> datetime:
    """Nærmeste halvtime (samme inndeling som model.profile_slot)."""
    t = t.replace(second=0, microsecond=0)
    m = (t.minute + 15) // 30 * 30
    return t.replace(minute=0) + timedelta(minutes=m)


def _good(row: dict) -> bool:
    cs = row.get("cs")
    return row.get("fof2") is not None and row.get("time") is not None and not (cs is not None and 0 <= cs < MIN_CONFIDENCE)


def add_rows(rows: dict[str, list], measurements: list[dict]) -> None:
    """Legger målinger inn i `rows` ({halvtime: [fof2, mufd, cs]}), medianen per halvtime."""
    by: dict[str, list] = {}
    for m in measurements:
        if not _good(m):
            continue
        k = _iso(_slot(_parse_time(m["time"])))
        mufd = m.get("mufd")
        by.setdefault(k, []).append([float(m["fof2"]), float(mufd) if mufd is not None else None,
                                     m["cs"] if m.get("cs") is not None and m["cs"] >= 0 else 50])
    for k, vals in by.items():
        old = rows.get(k)
        if old:
            vals.append(old)
        vals.sort(key=lambda v: v[0])
        rows[k] = vals[len(vals) // 2]


def update_history(prev: dict | None, raw: list, now: datetime, fetch: Callable[[int, datetime], list] | None,
                   max_fetch: int = 80) -> dict:
    """Ny historikk: forrige (`prev`) + det som er kommet siden, beskåret til HISTORY_DAYS.

    `raw` er stations.json fra KC2G. For hver ionosonde med nyere måling enn historikken
    hentes det som mangler med `fetch(station_id, since)` (KC2G sonde_export); går det
    ikke, legges i det minste den siste målingen inn.
    """
    old = (prev or {}).get("stations", {})
    cut = now - timedelta(days=HISTORY_DAYS)
    out: dict[str, dict] = {}
    fetched = 0
    for row in raw:
        st = row.get("station") or {}
        code = st.get("code")
        if not code or not row.get("time"):
            continue
        latest = _parse_time(row["time"])
        if latest < cut:
            continue
        h = old.get(code) or {}
        rows = {k: v for k, v in (h.get("rows") or {}).items() if _parse_time(k) >= cut}
        last = max((_parse_time(k) for k in rows), default=None)
        if fetch and st.get("id") is not None and fetched < max_fetch and (last is None or latest > last + SLOT):
            since = max(cut, (last or cut) - SLOT)
            try:
                add_rows(rows, fetch(int(st["id"]), since))
                fetched += 1
            except Exception:  # noqa: BLE001 - da brukes bare siste måling
                pass
        add_rows(rows, [row])
        if rows:
            out[code] = {"id": st.get("id"), "name": st.get("name", code), "lat": float(st["latitude"]),
                         "lon": float(st["longitude"]), "rows": dict(sorted(rows.items()))}
    return {"updated": _iso(now), "days": HISTORY_DAYS, "stations": dict(sorted(out.items()))}


def fetch_export(client: httpx.Client | None = None) -> Callable[[int, datetime], list]:
    client = client or _client()

    def fetch(station_id: int, since: datetime) -> list:
        r = client.get(EXPORT_URL, params={"station": station_id, "format": "json",
                                           "since": since.strftime("%Y-%m-%dT%H:%M:%S")})
        r.raise_for_status()
        _time.sleep(0.2)  # skånsomt mot KC2G
        return r.json()
    return fetch


def profile(h: dict, now: datetime, sfi: float, kp_at: Callable[[datetime], float]) -> dict | None:
    """Døgnprofilen til én ionosonde fra historikken: for hver UTC-halvtime snittet av
    log(målt/modell) de siste PROFILE_DAYS døgnene, for foF2 (f) og MUF(3000) (u).
    Halvtimer med færre enn PROFILE_MIN_DAYS målinger blir None."""
    start = now - timedelta(days=model.PROFILE_DAYS)
    acc = {"f": [[] for _ in range(model.PROFILE_SLOTS)], "u": [[] for _ in range(model.PROFILE_SLOTS)]}
    for k, (fof2, mufd, _cs) in h["rows"].items():
        t = _parse_time(k)
        if not (start < t <= now):
            continue
        modelled = model.iono(h["lat"], h["lon"], t, sfi, kp_at(t)).fof2
        slot = model.profile_slot(t)
        acc["f"][slot].append(math.log(fof2 / modelled))
        if mufd:
            acc["u"][slot].append(math.log(mufd / (modelled * model.M3000_REF)))
    out = {}
    for kind, slots in acc.items():
        vals = [round(model._clamp(statistics.fmean(v), *model.LOG_LIMITS), 3) if len(v) >= model.PROFILE_MIN_DAYS
                else None for v in slots]
        out[kind] = vals if any(v is not None for v in vals) else None
    return out if out["f"] else None


def stations_with_profiles(raw: list, history: dict, now: datetime, sfi: float,
                           kp_at: Callable[[datetime], float]) -> list[dict]:
    """Ferske målinger (som parse_stations) pluss døgnprofil. Ionosonder uten fersk
    måling, men med profil, tas også med (med siste måling), så profilen kan brukes."""
    fresh = {s["code"]: s for s in parse_stations(raw, now)}
    for code, h in history.get("stations", {}).items():
        prof = profile(h, now, sfi, kp_at)
        if not prof:
            continue
        if code not in fresh:
            last = max(h["rows"])
            fof2, mufd, cs = h["rows"][last]
            fresh[code] = {"code": code, "name": h["name"], "lat": h["lat"], "lon": h["lon"], "id": h.get("id"),
                           "time": last, "fof2": fof2, "mufd": mufd, "hmf2": None, "hf2": None, "cs": cs}
        fresh[code]["profile"] = prof
    return sorted(fresh.values(), key=lambda x: x["code"])
