"""Solvinden ved L1 fra NOAA SWPC (Real Time Solar Wind), for tidlig stormvarsel.

Satellittene ved L1 (i dag SWFO-L1, «SOLAR1», med DSCOVR, ACE og IMAP i reserve) måler
fart, tetthet og magnetfelt i solvinden 30–60 minutter før den treffer jorda. Herfra
regnes Kp som solvinden vil gi (model.kp_from_solarwind) og hvor lang tid den bruker
hit. model.kp_with_solarwind bruker det til å heve Kp de nærmeste timene.

NOAA flagger én satellitt som «active»; den brukes, og de andre bare hvis den mangler.
Samme utregning finnes i PHP (frontend/api/v1/lib/solarwind.php), som henter ferske
data hvert femte minutt; timesjobben skriver resultatet til indices.json.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import httpx

from . import model
from .swpc import BASE, _parse_time

WIND_URL = f"{BASE}/json/rtsw/rtsw_wind_1m.json"
MAG_URL = f"{BASE}/json/rtsw/rtsw_mag_1m.json"

WINDOW_MIN = 60  # Kp-formelen er tilpasset timemidler
RECENT_MIN = 10  # fart og felt «nå» er snitt over de siste minuttene
MAX_AGE_MIN = 120  # eldre målinger gir ikke noe varsel
DENSITY_DEFAULT = 5.0  # cm⁻³, brukes når tettheten mangler


def _num(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _by_minute(rows: list, fields: dict[str, tuple[str, ...]]) -> dict[str, dict]:
    """Én rad per minutt og satellitt: {minutt: {kilde: {felt: verdi, active: bool}}}."""
    out: dict[str, dict] = {}
    for r in rows or []:
        if not isinstance(r, dict) or not r.get("time_tag"):
            continue
        rec = {}
        for name, keys in fields.items():
            rec[name] = next((v for v in (_num(r.get(k)) for k in keys) if v is not None), None)
        rec["active"] = r.get("active", True) is not False
        out.setdefault(str(r["time_tag"])[:16], {})[str(r.get("source") or "?")] = rec
    return out


WIND_FIELDS = {"v": ("proton_speed", "speed"), "n": ("proton_density", "density")}
MAG_FIELDS = {"bt": ("bt",), "by": ("by_gsm",), "bz": ("bz_gsm",)}


def _pick(recs: dict, need: tuple[str, ...]) -> tuple[str, dict] | None:
    """Den aktive satellitten hvis den har målingen, ellers den første som har den."""
    ok = [(src, r) for src, r in sorted(recs.items()) if all(r.get(k) is not None for k in need)]
    if not ok:
        return None
    return next(((s, r) for s, r in ok if r["active"]), ok[0])


def summarize(wind: list, mag: list, now: datetime) -> dict | None:
    """Siste time med solvind slått sammen per minutt, og Kp den ventes å gi."""
    w = _by_minute(wind, WIND_FIELDS)
    m = _by_minute(mag, MAG_FIELDS)
    rows = []
    for minute in sorted(set(w) & set(m)):
        pw, pm = _pick(w[minute], ("v",)), _pick(m[minute], ("bt", "by", "bz"))
        if pw is None or pm is None:
            continue
        t = _parse_time(minute + ":00")
        if t > now + timedelta(minutes=5):
            continue
        rows.append((t, pw[0], pw[1], pm[1]))
    if not rows:
        return None
    last = rows[-1][0]
    if (now - last).total_seconds() > MAX_AGE_MIN * 60:
        return None
    win = [r for r in rows if (last - r[0]).total_seconds() < WINDOW_MIN * 60]
    recent = [r for r in win if (last - r[0]).total_seconds() < RECENT_MIN * 60]
    dens = [r[2]["n"] for r in win if r[2]["n"] is not None and r[2]["n"] > 0]
    n_fill = sum(dens) / len(dens) if dens else DENSITY_DEFAULT
    coupling = sum(model.newell_coupling(r[2]["v"], r[3]["by"], r[3]["bz"]) for r in win) / len(win)
    viscous = sum(math.sqrt(r[2]["n"] if r[2]["n"] and r[2]["n"] > 0 else n_fill) * r[2]["v"] ** 2
                  for r in win) / len(win)
    kp = model.kp_from_solarwind(coupling, viscous)

    def mean(xs):
        return sum(xs) / len(xs)
    speed = mean([r[2]["v"] for r in recent])
    rd = [r[2]["n"] for r in recent if r[2]["n"] is not None]
    srcs = [r[1] for r in recent]
    return {
        "time": last.isoformat().replace("+00:00", "Z"),
        "source": sorted(set(srcs), key=lambda x: (-srcs.count(x), x))[0],
        "speed": round(speed, 1),
        "density": round(mean(rd), 2) if rd else None,
        "bt": round(mean([r[3]["bt"] for r in recent]), 2),
        "bz": round(mean([r[3]["bz"] for r in recent]), 2),
        "bz_min": round(min(r[3]["bz"] for r in win), 2),
        "south_min": sum(1 for r in win if r[3]["bz"] < 0),
        "coupling": round(coupling),
        "kp_pred": round(kp, 2),
        "g": model.storm_level(kp),
        "lead_min": round(model.SW_L1_KM / speed / 60),
        "window_min": WINDOW_MIN,
        "samples": len(win),
    }


def fetch_solarwind(client: httpx.Client | None = None, now: datetime | None = None) -> dict | None:
    client = client or httpx.Client(timeout=30, headers={"User-Agent": "radiovaer/0.1"})
    now = now or datetime.now(timezone.utc)
    wind = client.get(WIND_URL)
    wind.raise_for_status()
    mag = client.get(MAG_URL)
    mag.raise_for_status()
    return summarize(wind.json(), mag.json(), now)
