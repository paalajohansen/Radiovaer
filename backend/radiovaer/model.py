"""Forenklet ionosfæremodell for HF-prognoser.

Beregner foF2, MUF og LUF over et sted time for time, og gir hvert amatørbånd
en rating fra 0 (stengt) til 3 (meget godt) for tre avstandsklasser.

Modellen er bevisst enkel og skal erstattes av VOACAP/IRI senere. Den samme
logikken finnes i frontend-prototypen, så tallene skal stemme overens.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

RAD = math.pi / 180


@dataclass(frozen=True)
class Band:
    name: str
    mhz: float


@dataclass(frozen=True)
class PathClass:
    id: str
    name: str
    m_factor: float  # MUF = foF2 * M
    luf_base: float
    luf_day: float
    aurora_weight: float


BANDS: list[Band] = [
    Band("6m", 50.2), Band("10m", 28.5), Band("12m", 24.93), Band("15m", 21.2),
    Band("17m", 18.1), Band("20m", 14.2), Band("30m", 10.12), Band("40m", 7.1),
    Band("60m", 5.36), Band("80m", 3.65), Band("160m", 1.85),
]

PATHS: list[PathClass] = [
    PathClass("nvis", "Nær (0–400 km)", 1.05, 1.2, 2.5, 0.6),
    PathClass("eu", "Europa (500–2500 km)", 2.7, 1.5, 4.5, 1.0),
    PathClass("dx", "DX (3000+ km)", 3.2, 1.6, 6.0, 1.0),
]

RATING_LABELS = ["Stengt", "Svakt", "Godt", "Meget godt"]

_J2000 = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def sun_cos(lat: float, lon: float, t: datetime) -> float:
    """Cosinus til solens senitvinkel (positiv = sola over horisonten)."""
    d = (t - _J2000).total_seconds() / 86400
    g = (357.529 + 0.98560028 * d) * RAD
    q = 280.459 + 0.98564736 * d
    lam = (q + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g)) * RAD
    eps = (23.439 - 0.00000036 * d) * RAD
    dec = math.asin(math.sin(eps) * math.sin(lam))
    ra = math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))
    gmst = (18.697374558 + 24.06570982441908 * d) % 24
    h = gmst * 15 * RAD + lon * RAD - ra
    return math.sin(lat * RAD) * math.sin(dec) + math.cos(lat * RAD) * math.cos(dec) * math.cos(h)


def geomag_lat(lat: float, lon: float) -> float:
    """Geomagnetisk breddegrad med dipolpol ved 80,7°N 72,7°V."""
    pl, pn = 80.7 * RAD, -72.7 * RAD
    s = math.sin(lat * RAD) * math.sin(pl) + math.cos(lat * RAD) * math.cos(pl) * math.cos(lon * RAD - pn)
    return math.asin(_clamp(s, -1, 1)) / RAD


def ssn_from_sfi(sfi: float) -> float:
    """Solflekktall fra F10.7 ved å invertere SFI = 63,7 + 0,728 R + 0,00089 R²."""
    a, b, c = 0.00089, 0.728, 63.7 - sfi
    disc = max(0.0, b * b - 4 * a * c)
    return max(0.0, (-b + math.sqrt(disc)) / (2 * a))


@dataclass
class Iono:
    fof2: float
    absorption: float  # D-lagsfaktor, 0 om natta
    aurora: float  # ekstra LUF i MHz fra nordlysabsorpsjon
    sun_cos: float
    ssn: float


def iono(lat: float, lon: float, t: datetime, sfi: float, kp: float) -> Iono:
    r = ssn_from_sfi(sfi)
    gm = abs(geomag_lat(lat, lon))

    # F2-laget henger etter sola: vektet snitt av solhøyden de siste fire timene.
    num = den = 0.0
    for k in range(9):
        w = math.exp(-k * 0.5 / 1.5)
        num += w * max(0.0, sun_cos(lat, lon, t - timedelta(minutes=30 * k)))
        den += w
    daylight = num / den

    day = 5.0 + 0.043 * r
    night = 2.3 + 0.012 * r
    doy = t.timetuple().tm_yday
    winter = -math.cos(2 * math.pi * (doy - 172) / 365.25) * (1 if lat >= 0 else -1)
    if abs(lat) > 25:
        day *= 1 + 0.12 * winter * min(1.0, r / 120)
        night *= 1 - 0.08 * winter

    lat_factor = 1 + 0.25 * math.exp(-(((gm - 15) / 12) ** 2)) - 0.3 * _clamp((gm - 55) / 35, 0, 1)
    fof2 = (night + (day - night) * min(1.0, daylight / 0.5) ** 0.3) * lat_factor
    fof2 *= 1 - 0.045 * max(0.0, kp - 3) * (0.4 + gm / 90)

    c0 = sun_cos(lat, lon, t)
    absorption = max(0.0, c0) ** 0.75 * (1 + 0.0037 * r) / 1.37
    aurora = max(0.0, kp - 3) * 1.4 * _clamp((gm - 58) / 10, 0, 1) if gm > 58 else 0.0
    return Iono(fof2=fof2, absorption=absorption, aurora=aurora, sun_cos=c0, ssn=r)


def path_freqs(io: Iono, p: PathClass) -> tuple[float, float]:
    muf = io.fof2 * p.m_factor
    luf = p.luf_base + p.luf_day * io.absorption + io.aurora * p.aurora_weight
    return muf, luf


def rate(f: float, muf: float, luf: float) -> int:
    """0–3 etter minste logaritmiske margin til LUF og MUF."""
    s = min(math.log(f / luf), math.log(muf / f))
    if s < 0:
        return 0
    if s < 0.12:
        return 1
    if s < 0.35:
        return 2
    return 3


def es_possible(lat: float, lon: float, t: datetime, p: PathClass, f: float) -> bool:
    """Grovt sesong- og tidsflagg for sporadisk E på de høye båndene."""
    if p.id != "eu" or f < 24:
        return False
    m = t.month
    season = (5 <= m <= 8) if lat >= 0 else (m == 12 or m <= 2)
    solar_hour = (t.hour + t.minute / 60 + lon / 15) % 24
    return season and 25 <= abs(lat) <= 65 and 8 <= solar_hour <= 22


# ---------- Justering mot målte ionosonder ----------

NOWCAST_MAX_KM = 2000.0  # ionosonder lenger unna enn dette brukes ikke
NOWCAST_MAX_AGE_H = 3.0  # eldre målinger brukes ikke
NOWCAST_TAU_H = 6.0  # hvor raskt justeringen klinger av mot ren modell


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = lat1 * RAD, lat2 * RAD
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin((lon2 - lon1) * RAD / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(_clamp(a, 0, 1)))


def nowcast(
    lat: float, lon: float, now: datetime, stations: list[dict], sfi: float, kp_at: Callable[[datetime], float]
) -> dict:
    """Korreksjonsfaktor for foF2 fra nærliggende ionosonder.

    For hver måling sammenlignes målt foF2 med modellens foF2 over ionosonden
    på måletidspunktet. Forholdene vektes etter avstand, alder og kvalitet (cs),
    og snittet (i log) blir faktoren som ganges inn i prognosen.
    """
    num = den = 0.0
    used = []
    for st in stations:
        t = datetime.fromisoformat(st["time"].replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        age_h = (now - t).total_seconds() / 3600
        d = distance_km(lat, lon, st["lat"], st["lon"])
        if st.get("fof2") is None or d > NOWCAST_MAX_KM or not (-0.25 <= age_h <= NOWCAST_MAX_AGE_H):
            continue
        modelled = iono(st["lat"], st["lon"], t, sfi, kp_at(t)).fof2
        w = (st.get("cs", 50) / 100) * math.exp(-max(0.0, age_h) / 2) / (1 + (d / 500) ** 2)
        num += w * math.log(st["fof2"] / modelled)
        den += w
        used.append({"code": st["code"], "name": st["name"], "km": round(d), "fof2": st["fof2"],
                     "model": round(modelled, 2), "time": st["time"]})
    if den == 0:
        return {"factor": 1.0, "stations": []}
    factor = _clamp(math.exp(num / den), 0.5, 1.8)
    used.sort(key=lambda u: u["km"])
    return {"factor": round(factor, 3), "stations": used}


def forecast(
    lat: float,
    lon: float,
    start: datetime,
    hours: int,
    sfi: float,
    kp_at: Callable[[datetime], float],
    correction: float = 1.0,
) -> list[dict]:
    """Time-for-time prognose. `kp_at` gir forventet Kp for et tidspunkt.

    `correction` er foF2-faktoren fra `nowcast`; den gjelder fullt ut den første
    timen og klinger av mot ren modell med tidskonstant NOWCAST_TAU_H.
    """
    start = start.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    out = []
    for i in range(hours):
        t = start + timedelta(hours=i)
        kp = kp_at(t)
        io = iono(lat, lon, t, sfi, kp)
        io.fof2 *= correction ** math.exp(-i / NOWCAST_TAU_H)
        paths = {}
        for p in PATHS:
            muf, luf = path_freqs(io, p)
            bands = {}
            for b in BANDS:
                r = rate(b.mhz, muf, luf)
                es = False
                if r < 1 and es_possible(lat, lon, t, p, b.mhz):
                    r, es = 1, True
                bands[b.name] = {"rating": r, "es": es}
            paths[p.id] = {"muf": round(muf, 2), "luf": round(luf, 2), "bands": bands}
        out.append({
            "time": t.isoformat().replace("+00:00", "Z"),
            "kp": kp,
            "fof2": round(io.fof2, 2),
            "sun_cos": round(io.sun_cos, 3),
            "paths": paths,
        })
    return out
