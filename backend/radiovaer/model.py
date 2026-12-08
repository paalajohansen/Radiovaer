"""Forenklet ionosfæremodell for HF-prognoser.

Beregner foF2, MUF og LUF over et sted time for time, og gir hvert amatørbånd
en rating fra 0 (stengt) til 3 (meget godt) for tre avstandsklasser.

Modellen er bevisst enkel og skal erstattes av VOACAP/IRI senere. Den samme
logikken finnes i frontend-prototypen, så tallene skal stemme overens.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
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


BANDS: list[Band] = [
    Band("6m", 50.2), Band("10m", 28.5), Band("12m", 24.93), Band("15m", 21.2),
    Band("17m", 18.1), Band("20m", 14.2), Band("30m", 10.12), Band("40m", 7.1),
    Band("60m", 5.36), Band("80m", 3.65), Band("160m", 1.85),
]

PATHS: list[PathClass] = [
    PathClass("nvis", "Nær (0–400 km)", 1.05, 1.2, 2.5),
    PathClass("eu", "Europa (500–2500 km)", 2.7, 1.5, 4.5),
    PathClass("dx", "DX (3000+ km)", 3.2, 1.6, 6.0),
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


def sfi_from_ssn(ssn: float) -> float:
    return 63.7 + 0.728 * ssn + 0.00089 * ssn * ssn


@dataclass
class Iono:
    fof2: float
    absorption: float  # D-lagsfaktor, 0 om natta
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
    return Iono(fof2=fof2, absorption=absorption, sun_cos=c0, ssn=r)


def path_freqs(io: Iono, p: PathClass) -> tuple[float, float]:
    muf = io.fof2 * p.m_factor
    luf = p.luf_base + p.luf_day * io.absorption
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


# Sporadisk E sett i ferske spotter (`es.py`): en celle med midtpunkter teller
# for Europa-avstanden når den ligger nær et av refleksjonspunktene, og for alle
# bånd opp til båndet den ble sett på. Es varer sjelden mer enn en time eller to.
ES_RADIUS_KM = 500.0
ES_HOLD_H = (1.0, 2.0)  # «godt» så lenge, deretter «svakt»


def es_observed(lat: float, lon: float, t: datetime, f: float, cells: list[dict]) -> int:
    """Rating sporadisk E fra spotter gir for Europa-avstanden ved frekvensen f og tiden t."""
    best = 0
    pts = None
    for c in cells:
        if c["mhz"] < f - 0.5:
            continue
        tc = datetime.fromisoformat(c["time"].replace("Z", "+00:00"))
        age = (t - tc).total_seconds() / 3600
        r = 2 if age <= ES_HOLD_H[0] else 1 if age <= ES_HOLD_H[1] else 0
        if r <= best:
            continue
        pts = pts or control_points(lat, lon, "eu")
        if any(distance_km(plat, plon, c["lat"], c["lon"]) <= ES_RADIUS_KM for plat, plon in pts):
            best = r
    return best


# ---------- Gråsone (sol-terminatoren) ----------

# Rundt soloppgang og solnedgang er D-laget (som demper de lave båndene) nesten
# borte, mens F-laget fortsatt er ionisert. Da går 160–40 m ofte langt bedre enn
# ellers på lange avstander, særlig langs terminatoren. Gråsonen regnes her som
# tiden sola står mellom GRAYLINE_ELEV grader og stiger eller synker minst
# GRAYLINE_MIN_RATE grader i timen; uten det kravet ville polarnatt og midnattssol
# gitt «gråsone» i mange timer rundt middag eller midnatt uten noen terminator.
GRAYLINE_ELEV = (-6.0, 3.0)
GRAYLINE_MIN_RATE = 2.0  # grader per time
GRAYLINE_MAX_MHZ = 7.5  # 160, 80, 60 og 40 m
GRAYLINE_PATHS = ("eu", "dx")


def sun_elev(lat: float, lon: float, t: datetime) -> float:
    """Solhøyden i grader (negativ under horisonten)."""
    return math.asin(_clamp(sun_cos(lat, lon, t), -1, 1)) / RAD


def grayline(lat: float, lon: float, t: datetime) -> dict | None:
    """{"phase": "sunrise"|"sunset", "elev": grader} når stedet ligger i gråsonen, ellers None."""
    e = sun_elev(lat, lon, t)
    if not GRAYLINE_ELEV[0] <= e <= GRAYLINE_ELEV[1]:
        return None
    dt = timedelta(minutes=10)
    rate = (sun_elev(lat, lon, t + dt) - sun_elev(lat, lon, t - dt)) * 3
    if abs(rate) < GRAYLINE_MIN_RATE:
        return None
    return {"phase": "sunrise" if rate > 0 else "sunset", "elev": round(e, 1)}


def apply_grayline(pd: dict, aurora: bool) -> dict:
    """Hever 160–40 m ett trinn på lange avstander i gråsonen, så lenge båndet ligger
    under MUF og det ikke er merkbar ekstra D-lagsdempning (nordlys, PCA, utbrudd). Bånd det gjelder listes i pd["grayline"]."""
    names = []
    if not aurora:
        for b in BANDS:
            if b.mhz > GRAYLINE_MAX_MHZ or b.mhz > pd["muf"]:
                continue
            old = pd["bands"][b.name]
            pd["bands"][b.name] = {"rating": min(3, old["rating"] + 1), "es": old["es"]}
            names.append(b.name)
    pd["grayline"] = names
    return pd


# ---------- Justering mot målte ionosonder ----------

NOWCAST_MAX_KM = 2000.0  # ionosonder lenger unna enn dette brukes ikke
NOWCAST_MAX_AGE_H = 3.0  # eldre målinger brukes ikke
NOWCAST_TAU_H = 6.0  # hvor raskt justeringen klinger av mot ren modell


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = lat1 * RAD, lat2 * RAD
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin((lon2 - lon1) * RAD / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(_clamp(a, 0, 1)))


def destination(lat: float, lon: float, az: float, km: float) -> tuple[float, float]:
    """Punktet `km` unna i retning `az` (grader fra nord) langs storsirkel."""
    d = km / 6371.0
    p1, l1, a = lat * RAD, lon * RAD, az * RAD
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(a))
    l2 = l1 + math.atan2(math.sin(a) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return p2 / RAD, (l2 / RAD + 540) % 360 - 180


AZ8 = [0, 45, 90, 135, 180, 225, 270, 315]
# Der signalet reflekteres i F2-laget (midt på hvert hopp), per avstandsklasse:
# (avstand fra stedet i km, retninger). Samme avstander som VOACAP-tabellene.
CONTROL_POINTS = {
    "nvis": [(0.0, [0])],
    "eu": [(650.0, AZ8)],
    "dx": [(1625.0, AZ8), (4875.0, AZ8)],
}
# Hvor mye ren modell teller når stien har få ionosonder i nærheten (som én
# fersk måling med full kvalitet rundt 750 km unna).
NOWCAST_PRIOR = 0.3
# Nær-avstanden reflekteres rett over stedet, så der kan VOACAP-tabellenes MUF
# festes til målt foF2 (begge regner MUF ≈ foF2 × 1,05 for et kort hopp). VOACAP er
# et månedsmedian og bommer ellers lett på kvelden, når foF2 faller raskt.
ANCHORED_PATHS = ("nvis",)
ANCHOR_LIMITS = (0.5, 1.5)
# Så lenge festet veier minst så mye, er MUF målt og ikke en median: bånd over den
# er da stengt på kort hold (signalet går rett gjennom), ikke bare «svakt».
ANCHOR_CLOSED_MIN = 0.5


def control_points(lat: float, lon: float, pid: str) -> list[tuple[float, float]]:
    pts = []
    for km, azs in CONTROL_POINTS[pid]:
        pts += [(lat, lon)] if km == 0 else [destination(lat, lon, az, km) for az in azs]
    return pts


# MUF(3000) er det ionosonden måler for et 3000 km-hopp: foF2 × M(3000). Modellen
# bruker en fast M for DX-hoppet, så forholdet mellom målt og modellert MUF(3000)
# fanger også feil i høyden på laget (som M avhenger av), ikke bare i foF2.
M3000_REF = 3.2
# Hvilket målt forhold som justerer hver avstand: foF2 (f) for kort hold, MUF(3000) (u)
# for DX, og snittet av de to (i log) for Europa-hoppet på rundt 1300 km.
NOWCAST_KIND = {"nvis": "f", "eu": "fu", "dx": "u"}
# Døgnprofil: snittet av forholdet målt/modell til samme UTC-halvtime de siste
# PROFILE_DAYS døgnene. Modellen bommer systematisk på formen gjennom døgnet
# (soloppgang, kveld, nordlyssonen), og det gjentar seg fra dag til dag.
# Prognosen går fra justeringen nå over mot profilen med tidskonstant PROFILE_TAU_H.
# Tilbakeprøving 10.11.–8.12.2026 (6 europeiske ionosonder, hver spådd fra de andre):
# feilen i foF2 12–24 timer fram falt fra 36 % til 27 %.
PROFILE_DAYS = 5
PROFILE_SLOTS = 48
PROFILE_TAU_H = 3.0
PROFILE_MIN_DAYS = 2
LOG_LIMITS = (math.log(0.5), math.log(1.8))


def station_ratio(st: dict, modelled: float, kind: str) -> float:
    """log(målt/modell) for én måling; MUF(3000) der den finnes, ellers foF2."""
    f = math.log(st["fof2"] / modelled)
    if kind == "f" or not st.get("mufd"):
        return f
    u = math.log(st["mufd"] / (modelled * M3000_REF))
    return u if kind == "u" else (f + u) / 2


def profile_slot(t: datetime) -> int:
    return (t.hour * 60 + t.minute + 15) // 30 % PROFILE_SLOTS


def nowcast(
    lat: float, lon: float, now: datetime, stations: list[dict], sfi: float, kp_at: Callable[[datetime], float],
    points: list[tuple[float, float]] | None = None, prior: float = 0.0, kind: str = "f",
) -> dict:
    """Korreksjon for foF2 fra ionosonder nær stedet eller nær `points`.

    For hver fersk måling sammenlignes målt foF2 (eller MUF(3000), se `kind`) med
    modellen over ionosonden på måletidspunktet. Forholdene vektes etter avstand til
    hvert punkt, alder og kvalitet (cs), og snittet (i log) blir `factor`.
    `profile` er døgnprofilene til ionosondene (se PROFILE_DAYS) vektet på samme måte
    etter avstand: 48 halvtimer i UTC med log-faktor, eller None der ingen har data.
    `prior` trekker begge mot ren modell når dekningen er tynn.
    """
    points = points or [(lat, lon)]
    num = den = 0.0
    pnum = [0.0] * PROFILE_SLOTS
    pden = [0.0] * PROFILE_SLOTS
    used = {}
    for st in stations:
        dists = [distance_km(plat, plon, st["lat"], st["lon"]) for plat, plon in points]
        if min(dists) > NOWCAST_MAX_KM:
            continue
        ws = [1 / (1 + (d / 500) ** 2) for d in dists if d <= NOWCAST_MAX_KM]
        prof = (st.get("profile") or {}).get("u" if kind == "u" else "f")
        prof_f = (st.get("profile") or {}).get("f")
        if prof:
            for k in range(PROFILE_SLOTS):
                v = prof[k]
                if kind == "fu" and v is not None and prof_f and prof_f[k] is not None:
                    v = (v + prof_f[k]) / 2
                elif kind != "f" and v is None and prof_f:
                    v = prof_f[k]
                if v is None:
                    continue
                pnum[k] += sum(ws) * v
                pden[k] += sum(ws)
        t = datetime.fromisoformat(st["time"].replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        age_h = (now - t).total_seconds() / 3600
        if st.get("fof2") is None or not (-0.25 <= age_h <= NOWCAST_MAX_AGE_H):
            continue
        modelled = iono(st["lat"], st["lon"], t, sfi, kp_at(t)).fof2
        q = (st.get("cs", 50) / 100) * math.exp(-max(0.0, age_h) / 2)
        num += q * sum(ws) * station_ratio(st, modelled, kind)
        den += q * sum(ws)
        used[st["code"]] = {"code": st["code"], "name": st["name"], "km": round(min(dists)), "fof2": st["fof2"],
                            "model": round(modelled, 2), "time": st["time"]}
    profile = None
    if any(pden):
        profile = [round(_clamp(pnum[k] / (pden[k] + prior), *LOG_LIMITS), 3) if pden[k] > 0 else None
                   for k in range(PROFILE_SLOTS)]
    if den == 0:
        return {"factor": 1.0, "stations": [], "profile": profile}
    factor = _clamp(math.exp(num / (den + prior)), 0.5, 1.8)
    return {"factor": round(factor, 3), "stations": sorted(used.values(), key=lambda u: u["km"]), "profile": profile}


def nowcast_paths(
    lat: float, lon: float, now: datetime, stations: list[dict], sfi: float, kp_at: Callable[[datetime], float]
) -> dict:
    """Én korreksjon per avstandsklasse, regnet der signalet reflekteres."""
    return {
        pid: nowcast(lat, lon, now, stations, sfi, kp_at, control_points(lat, lon, pid),
                     0.0 if pid == "nvis" else NOWCAST_PRIOR, NOWCAST_KIND[pid])
        for pid in CONTROL_POINTS
    }


def correction_at(c: float | dict, ahead: float, t: datetime) -> float:
    """foF2-faktoren `ahead` timer fram, ved tidspunkt `t`.

    `c` er et tall (gjelder fullt ut nå og klinger av mot ren modell med
    NOWCAST_TAU_H) eller svaret fra `nowcast`: da går justeringen fra målingene nå
    over mot døgnprofilen med PROFILE_TAU_H. Uten ferske målinger brukes profilen alene.
    """
    if not isinstance(c, dict):
        return c ** math.exp(-ahead / NOWCAST_TAU_H)
    f = c.get("factor", 1.0)
    prof = c.get("profile")
    p = prof[profile_slot(t)] if prof else None
    if p is None:
        return f ** math.exp(-ahead / NOWCAST_TAU_H)
    if not c.get("stations"):
        return math.exp(p)
    w = math.exp(-ahead / PROFILE_TAU_H)
    return math.exp(w * math.log(f) + (1 - w) * p)


# ---------- VOACAP-tabeller ----------

# Båndene i VOACAP-tabellene, i samme rekkefølge som der (2–30 MHz).
VOACAP_BANDS: list[Band] = [b for b in BANDS if 2 <= b.mhz <= 30]
# Median SNR (dB-Hz) som gir svakt (CW/FT8), godt og meget godt (SSB).
SNR_LEVELS = (15.0, 30.0, 45.0)


def snr_rate(snr: float) -> int:
    return sum(1 for level in SNR_LEVELS if snr >= level)


def voacap_at(lat: float, lon: float, rows: list[dict]) -> dict:
    """Interpolerer VOACAP-tabellene til et sted.

    `rows` er de to breddegradsradene rundt stedet (eller én, ved kanten), slik
    `voacap.py` skriver dem. Svarer med {avstandsklasse: {"muf": [24], "snr": [24][bånd]}}.
    """
    def along(row: dict) -> dict:
        pts = row["points"]
        step = pts[1]["lon"] - pts[0]["lon"]
        x = ((lon - pts[0]["lon"]) % 360) / step
        i = int(math.floor(x)) % len(pts)
        return _mix(pts[i]["paths"], pts[(i + 1) % len(pts)]["paths"], x - math.floor(x))

    if len(rows) == 1 or rows[0]["lat"] == rows[1]["lat"]:
        return along(rows[0])
    f = _clamp((lat - rows[0]["lat"]) / (rows[1]["lat"] - rows[0]["lat"]), 0, 1)
    return _mix(along(rows[0]), along(rows[1]), f)


def _mix(a: dict, b: dict, f: float) -> dict:
    out = {}
    for pid in a:
        out[pid] = {
            "muf": [x + (y - x) * f for x, y in zip(a[pid]["muf"], b[pid]["muf"])],
            "snr": [[x + (y - x) * f for x, y in zip(ra, rb)] for ra, rb in zip(a[pid]["snr"], b[pid]["snr"])],
        }
    return out


def _snr_at(freqs: list[float], snr: list[float], f: float) -> float:
    """SNR ved frekvensen f, lineært i log(f) mellom båndene (stigende frekvens)."""
    if f <= freqs[0]:
        return snr[0]
    for k in range(1, len(freqs)):
        if f <= freqs[k]:
            w = math.log(f / freqs[k - 1]) / math.log(freqs[k] / freqs[k - 1])
            return snr[k - 1] + (snr[k] - snr[k - 1]) * w
    return snr[-1]


def voacap_hour(vp: dict, t: datetime) -> dict:
    """VOACAP-tabellen for én avstandsklasse ved tidspunkt `t`, interpolert lineært
    mellom hele UTC-timer. Svarer med {"muf": [1], "snr": [1][bånd]}."""
    h, f = t.hour, t.minute / 60
    n = (h + 1) % 24
    if f == 0:
        return {"muf": [vp["muf"][h]], "snr": [vp["snr"][h]]}
    return {
        "muf": [vp["muf"][h] + (vp["muf"][n] - vp["muf"][h]) * f],
        "snr": [[x + (y - x) * f for x, y in zip(vp["snr"][h], vp["snr"][n])]],
    }


def voacap_path(vp: dict, hour: int, ratio: float, simple: dict,
                offsets: dict | None = None, trace: bool = False) -> dict:
    """Rating per bånd for én avstandsklasse og time fra VOACAP-tabellene.

    `ratio` er foF2 justert for Kp og ionosonder delt på foF2 en rolig dag; den
    flytter MUF-siden av kurven (bånd over toppen leses av ved f / ratio). Bånd
    over median-MUF åpner under halvparten av dagene og får høyst «svakt».
    Nordlys- og polkalottdempning legges på etterpå, langs banen (`absorption_k`).
    160 m og 6 m ligger utenfor VOACAP-tabellene og tas fra den enkle modellen,
    men 160 m blir aldri bedre enn 80 m, og 6 m følger 10 m når MUF når opp.
    `offsets` er {bånd: dB} fra kalibreringen mot WSPR (`calibration_offsets`); de
    legges til SNR-en før ratingen. Med `trace` får svaret også "snr": {bånd: dB}
    slik tabellene ga den, før kalibreringen (det er den som logges).
    """
    order = sorted(range(len(VOACAP_BANDS)), key=lambda k: VOACAP_BANDS[k].mhz)
    freqs = [VOACAP_BANDS[k].mhz for k in order]
    snr = [vp["snr"][hour][k] for k in order]
    peak = max(range(len(snr)), key=lambda k: snr[k])
    muf = vp["muf"][hour] * ratio
    bands = dict(simple["bands"])
    offsets = offsets or {}
    cal = [offsets.get(VOACAP_BANDS[k].name, 0.0) for k in order]
    raw = {}
    for k, f in enumerate(freqs):
        s = _snr_at(freqs, snr, max(freqs[peak], f / ratio)) if k > peak else snr[k]
        raw[VOACAP_BANDS[order[k]].name] = round(s, 1)
        r = snr_rate(s + cal[k])
        if f > muf:
            r = min(r, 1)
        bands[VOACAP_BANDS[order[k]].name] = {"rating": r, "es": False}
    lo, hi = VOACAP_BANDS[order[0]].name, VOACAP_BANDS[order[-1]].name
    for b in BANDS:
        if b.mhz < freqs[0]:
            bands[b.name] = {"rating": min(bands[b.name]["rating"], bands[lo]["rating"]), "es": False}
        elif b.mhz > freqs[-1]:
            bands[b.name] = {"rating": bands[hi]["rating"] if b.mhz <= muf else 0, "es": False}
    good = SNR_LEVELS[0]  # LUF: laveste frekvens med brukbar SNR (svakt eller bedre)
    if any(cal):
        snr = [x + c for x, c in zip(snr, cal)]
        peak = max(range(len(snr)), key=lambda k: snr[k])
    if snr[peak] < good:
        luf = muf
    elif snr[0] >= good:
        luf = min(simple["luf"], freqs[0])
    else:
        k = next(k for k in range(1, peak + 1) if snr[k] >= good)
        w = (good - snr[k - 1]) / (snr[k] - snr[k - 1])
        luf = freqs[k - 1] * (freqs[k] / freqs[k - 1]) ** w
    out = {"muf": round(muf, 2), "luf": round(min(luf, muf), 2), "bands": bands}
    if trace:
        out["snr"] = raw
    return out


# ---------- Kalibrering mot WSPR over tid ----------

# Kalibreringen (data/calib/calibration.json, regnet ut på serveren av
# frontend/api/v1/lib/calib.php) er en SNR-korreksjon i dB per avstand og bånd,
# delt opp etter lokal soltid (8 blokker à 3 timer), geomagnetisk breddegrad og
# Kp. Den legges til VOACAP-tabellenes SNR før ratingen.
CALIB_BLOCK_H = 3
CALIB_ZONES = (40.0, 55.0)  # |geomagnetisk breddegrad| under 40, 40–55 og over
CALIB_KP_SPLIT = 4.0  # Kp under dette er rolig, ellers urolig


def calibration_cell(lat: float, lon: float, t: datetime, kp: float) -> tuple[int, int, int]:
    """(soltidsblokk, sone, Kp-klasse) for et sted og tidspunkt."""
    solar = (t.hour + t.minute / 60 + lon / 15) % 24
    gm = abs(geomag_lat(lat, lon))
    zone = sum(1 for z in CALIB_ZONES if gm >= z)
    return int(solar // CALIB_BLOCK_H) % (24 // CALIB_BLOCK_H), zone, 1 if kp >= CALIB_KP_SPLIT else 0


def calibration_offsets(cal: dict | None, lat: float, lon: float, t: datetime, kp: float) -> dict:
    """{avstand: {bånd: dB}} fra kalibreringen for et sted og tidspunkt."""
    if not cal or not cal.get("snr"):
        return {}
    b, z, k = calibration_cell(lat, lon, t, kp)
    return {pid: {band: v[b][z][k] for band, v in bands.items()} for pid, bands in cal["snr"].items()}


# ---------- Solutbrudd, protonhendelser og fersk Kp ----------

XRAY_MIN = 1e-5  # M1-utbrudd, NOAA R1: under dette ligger dempningen innenfor normalen
PROTON_MIN = 10.0  # pfu over 10 MeV, NOAA S1
XRAY_TAU_H = 1.0  # et utbrudd klinger av i løpet av en time eller to
PROTON_TAU_H = 24.0  # en protonhendelse varer gjerne flere døgn
# Hvor mange ganger signalet går gjennom D-laget (med skrått innfall) per avstand.
DLAYER_PASSES = {"nvis": 2.0, "eu": 3.0, "dx": 6.0}
KP_ESTIMATE_WINDOW_H = 1.5


def kp_with_estimate(kp_at: Callable[[datetime], float], estimate: dict | None) -> Callable[[datetime], float]:
    """Bruker estimert Kp fra minuttdata rundt måletidspunktet, ellers `kp_at`."""
    if not estimate:
        return kp_at
    te = datetime.fromisoformat(estimate["time"].replace("Z", "+00:00"))
    if te.tzinfo is None:
        te = te.replace(tzinfo=timezone.utc)

    def at(t: datetime) -> float:
        if abs((t - te).total_seconds()) <= KP_ESTIMATE_WINDOW_H * 3600:
            return estimate["kp"]
        return kp_at(t)
    return at


def flare_haf(flux: float) -> float:
    """Høyeste frekvens med 1 dB dempning under sola ved røntgenfluks `flux` (W/m², som D-RAP)."""
    return 10 * math.log10(flux) + 65


def pca_cutoff(kp: float) -> float:
    """Geomagnetisk breddegrad der protonene slipper inn; den kryper sørover når Kp stiger."""
    return 65 - 1.2 * kp


def dlayer_k(lat: float, lon: float, t: datetime, hours_ahead: float, kp: float,
             xray: float | None, protons: float | None) -> float:
    """Ekstra D-lagsdempning som K i dB·MHz²: én gang gjennom laget demper f med K / f² dB."""
    c = sun_cos(lat, lon, t)
    k = 0.0
    if xray:
        x = xray * math.exp(-hours_ahead / XRAY_TAU_H)
        if x >= XRAY_MIN and c > 0:
            k += (flare_haf(x) * c ** 0.75) ** 2
    if protons:
        j = protons * math.exp(-hours_ahead / PROTON_TAU_H)
        if j >= PROTON_MIN:
            gm = abs(geomag_lat(lat, lon))
            w = _clamp((gm - pca_cutoff(kp) + 3) / 3, 0, 1)
            a30 = math.sqrt(j) * (0.020 + 0.095 * math.sqrt(max(0.0, c)))  # dB ved 30 MHz, natt → dag
            k += a30 * 900 * w
    return k


def apply_absorption(pd: dict, k: float, passes: float) -> dict:
    """Trekker ned ratingen der ekstra dempning er 3, 6 eller 10 dB eller mer, og hever LUF."""
    if k <= 0:
        return pd
    for b in BANDS:
        loss = passes * k / b.mhz ** 2
        drop = 3 if loss >= 10 else 2 if loss >= 6 else 1 if loss >= 3 else 0
        if drop:
            old = pd["bands"][b.name]
            r = max(0, old["rating"] - drop)
            pd["bands"][b.name] = {"rating": r, "es": old["es"] and r > 0}
    pd["luf"] = round(min(max(pd["luf"], math.sqrt(passes * k / 3)), pd["muf"]), 2)
    return pd


def forecast(
    lat: float,
    lon: float,
    start: datetime,
    hours: int,
    sfi: float,
    kp_at: Callable[[datetime], float],
    correction: float | dict = 1.0,
    voacap: dict | None = None,
    voacap_sfi: float | None = None,
    events: dict | None = None,
    measured: tuple[str, ...] | list[str] = (),
    step_minutes: int = 60,
    calibration: dict | None = None,
    trace: bool = False,
) -> list[dict]:
    """Prognose i steg på `step_minutes` (time for time som standard, 30 gir
    halvtimer). `hours` er antall steg. `kp_at` gir forventet Kp for et tidspunkt.

    `correction` er foF2-faktoren, eller én per avstandsklasse fra `nowcast_paths`
    (tall eller hele svaret fra `nowcast`, med døgnprofil); se `correction_at`.
    `voacap` er tabellene fra `voacap_at`; uten dem brukes bare den enkle modellen.
    `voacap_sfi` er solfluksen tabellene ble regnet for, slik at en annen SFI
    (live eller «hva hvis») flytter MUF tilsvarende.
    `events` er {"xray": W/m², "protons": pfu} målt nå; de gir ekstra D-lagsdempning
    som klinger av utover i prognosen. `events["ovation"]` er NOAAs nordlysvarsel
    (`ovation.py`); uten det regnes nordlysovalen ut fra Kp. Dempningen regnes der
    strålen går gjennom D-laget i åtte retninger, og ratingen følger medianretningen;
    retningene står i `absorb` når dempningen er merkbar. `events["es"]` er cellene fra `es.py`; de
    åpner 12–6 m for Europa-avstanden noen timer der sporadisk E er sett.
    `measured` er avstandsklassene der `correction` bygger på ionosonder i nærheten;
    for dem i ANCHORED_PATHS festes VOACAP-MUF til målt foF2 den første timen,
    og festet klinger av mot tabellene med samme tidskonstant.
    VOACAP-tabellene har én verdi per UTC-time; mellom hele timer interpoleres de.
    I gråsonen (`grayline`) heves 160–40 m ett trinn for Europa og DX; steget får
    "grayline" med fase og solhøyde, og avstandene listen over bånd som ble hevet.
    `calibration` er kalibreringen mot WSPR over tid (se `calibration_offsets`).
    Med `trace` får hver avstand også "snr": VOACAP-SNR per bånd før kalibreringen.
    """
    start = start.astimezone(timezone.utc).replace(second=0, microsecond=0)
    start = start.replace(minute=start.minute - start.minute % step_minutes if step_minutes < 60 else 0)
    out = []
    anchor: dict[str, float] = {}
    ev = events or {}
    geo = absorption_geometry(lat, lon)
    ov = ovation_usable(ev.get("ovation"), start)
    for i in range(hours):
        t = start + timedelta(minutes=i * step_minutes)
        ahead = i * step_minutes / 60
        kp = kp_at(t)
        sub = subsolar_mlon(t)
        w_ov = ovation_weight(ov, t)
        raw = iono(lat, lon, t, sfi, kp)
        decay = math.exp(-ahead / NOWCAST_TAU_H)
        gl = grayline(lat, lon, t)
        offs = calibration_offsets(calibration, lat, lon, t, kp) if voacap else {}
        paths = {}
        for p in PATHS:
            c = correction[p.id] if isinstance(correction, dict) and p.id in correction else correction
            io = replace(raw, fof2=raw.fof2 * correction_at(c, ahead, t))
            muf, luf = path_freqs(io, p)
            bands = {}
            for b in BANDS:
                bands[b.name] = {"rating": rate(b.mhz, muf, luf), "es": False}
            pd = {"muf": round(muf, 2), "luf": round(luf, 2), "bands": bands}
            if voacap:
                base = iono(lat, lon, t, sfi if voacap_sfi is None else voacap_sfi, 0).fof2
                ratio = io.fof2 / base
                vp = voacap_hour(voacap[p.id], t)
                if p.id in ANCHORED_PATHS and p.id in measured:
                    if p.id not in anchor:
                        a = muf / (vp["muf"][0] * ratio)
                        anchor[p.id] = _clamp(a, *ANCHOR_LIMITS)
                    ratio *= anchor[p.id] ** decay
                pd = voacap_path(vp, 0, ratio, pd, offs.get(p.id), trace)
                if p.id in anchor and decay >= ANCHOR_CLOSED_MIN:
                    for b in BANDS:
                        if b.mhz > pd["muf"]:
                            pd["bands"][b.name] = {"rating": 0, "es": False}
            # Ekstra D-lagsdempning langs banen; merkbar dempning tar også bort gråsoneløftet.
            ks, parts = absorption_k(p.id, geo[p.id], t, ahead, kp, ev, sub, w_ov)
            k = _median(ks)
            if gl and p.id in GRAYLINE_PATHS:
                pd = apply_grayline(pd, k >= ABSORB_REPORT_K)
            for b in BANDS:
                if pd["bands"][b.name]["rating"] < 1 and es_possible(lat, lon, t, p, b.mhz):
                    pd["bands"][b.name] = {"rating": 1, "es": True}
            if events and events.get("es") and p.id == "eu":
                for b in BANDS:
                    r = es_observed(lat, lon, t, b.mhz, events["es"]) if b.mhz >= 24 else 0
                    if r > pd["bands"][b.name]["rating"]:
                        pd["bands"][b.name] = {"rating": r, "es": b.mhz > pd["muf"]}
            pd = apply_absorption(pd, k, 1.0)
            if max(ks) >= ABSORB_REPORT_K:
                peak = max(parts.values())
                pd["absorb"] = {"k": [round(x) for x in ks],
                                "cause": [c for c in ABSORB_CAUSES if parts[c] >= 0.3 * peak]}
            paths[p.id] = pd
        out.append({
            "time": t.isoformat().replace("+00:00", "Z"),
            "kp": kp,
            "fof2": round(raw.fof2 * correction_at(correction["nvis"] if isinstance(correction, dict) and "nvis" in correction
                                                     else correction, ahead, t), 2),
            "sun_cos": round(raw.sun_cos, 3),
            "grayline": gl,
            "paths": paths,
        })
    return out


# ---------- Nordlys og polkalott langs banen ----------

# Der strålen går gjennom D-laget (rundt 85 km), som (km fra stedet, andel av
# dempningen) for hver avstandsklasse. Regnet for refleksjon i 300 km virtuell høyde:
# ett hopp på 1300 km for Europa (elevasjon ~21°) og to hopp på 3250 km for DX
# (~3°, så strålen går lenge lavt gjennom D-laget). Nær-avstanden går rett opp.
DLAYER_POINTS = {
    "nvis": [(0.0, 1.0)],
    "eu": [(200.0, 0.5), (1100.0, 0.5)],
    "dx": [(750.0, 0.25), (2500.0, 0.25), (4000.0, 0.25), (5750.0, 0.25)],
}
# Under denne Kp er nordlysdempningen så liten at VOACAP-medianen dekker den.
AURORA_KP0 = 1.5
# OVATION gir sannsynlighet (%) for nordlys. Under OVATION_MIN er det vanlig rolig
# nivå; over gir hvert prosentpoeng OVATION_DB dB dempning ved 30 MHz (riometer).
OVATION_MIN = 10.0
OVATION_DB = 0.015
OVATION_TAU_H = 1.5  # varselet gjelder ca. en halvtime fram; så tar Kp-modellen over
OVATION_MAX_AGE_H = 2.0
# Lavere enn dette (geomagnetisk) når ikke nordlysovalen, og uten utbrudd eller
# protoner er det da ingen ekstra dempning å regne på.
AURORA_MIN_GM = 45.0
# `absorb` tas med i prognosen når en retning har minst så mye (dB·MHz²):
# 30 gir 2 dB på 80 m og 0,15 dB på 20 m.
ABSORB_REPORT_K = 30.0
ABSORB_CAUSES = ("flare", "pca", "aurora")

_POLE_LAT, _POLE_LON = 80.7, -72.7


def geomag_lon(lat: float, lon: float) -> float:
    """Geomagnetisk lengdegrad (grader, østover) i samme dipol som `geomag_lat`."""
    pl, d = _POLE_LAT * RAD, (lon - _POLE_LON) * RAD
    x = math.cos(lat * RAD) * math.cos(d) * math.sin(pl) - math.sin(lat * RAD) * math.cos(pl)
    y = math.cos(lat * RAD) * math.sin(d)
    return math.atan2(y, x) / RAD


def subsolar_mlon(t: datetime) -> float:
    """Geomagnetisk lengdegrad til punktet der sola står i senit."""
    d = (t - _J2000).total_seconds() / 86400
    g = (357.529 + 0.98560028 * d) * RAD
    q = 280.459 + 0.98564736 * d
    lam = (q + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g)) * RAD
    eps = (23.439 - 0.00000036 * d) * RAD
    dec = math.asin(math.sin(eps) * math.sin(lam))
    ra = math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))
    gmst = (18.697374558 + 24.06570982441908 * d) % 24
    lon = (ra / RAD - gmst * 15 + 540) % 360 - 180
    return geomag_lon(dec / RAD, lon)


def mlt(mlon: float, sub_mlon: float) -> float:
    """Magnetisk lokaltid i timer (0 = magnetisk midnatt)."""
    return (12 + (mlon - sub_mlon) / 15) % 24


def oval_a30(gm: float, mlt_h: float, kp: float) -> float:
    """Nordlysdempning (dB ved 30 MHz, rett opp) i nordlysovalen ut fra Kp.

    Ekvatorgrensen følger NOAAs Kp-tabell om natta (66,5° ved Kp 0, 2° sørover per
    Kp) og ligger lenger nord på dagsiden. Dempningen er størst litt innenfor
    grensen og på morgensiden (MLT ~6), der energirike elektroner regner inn.
    """
    y = max(0.0, kp - AURORA_KP0)
    if y == 0:
        return 0.0
    x = (1 - math.cos(mlt_h * 15 * RAD)) / 2  # 0 midnatt, 1 middag
    eq = (66.5 - 2.05 * kp) * (1 - x) + (74.0 - 1.0 * kp) * x
    w = (5 + 0.5 * kp) * (1 - x) + (3 + 0.3 * kp) * x
    c, s = eq + 0.4 * w, 0.5 * w + 1
    prof = math.exp(-0.5 * ((abs(gm) - c) / s) ** 2)
    side = 0.6 + 0.4 * math.cos((mlt_h - 6) * 15 * RAD)
    return (0.06 * y + 0.03 * y * y) * side * prof


def ovation_usable(ov: dict | None, start: datetime) -> dict | None:
    """OVATION-varselet hvis det finnes og ikke er for gammelt; tid som datetime i `_t`."""
    if not ov or not ov.get("north"):
        return None
    t = datetime.fromisoformat(ov["time"].replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    if (start - t).total_seconds() > OVATION_MAX_AGE_H * 3600:
        return None
    return {**ov, "_t": t}


def ovation_weight(ov: dict | None, t: datetime) -> float:
    if not ov:
        return 0.0
    return math.exp(-max(0.0, (t - ov["_t"]).total_seconds() / 3600) / OVATION_TAU_H)


def ovation_at(ov: dict, lat: float, lon: float) -> float:
    """Sannsynlighet for nordlys (%) i nærmeste rute i OVATION-rutenettet."""
    rows = ov["north"] if lat >= 0 else ov["south"]
    i = int(math.floor(abs(lat) + 0.5)) - ov["lat0"]
    if i < 0 or i >= len(rows):
        return 0.0
    row = rows[i]
    j = int(math.floor((lon % 360) / ov["lon_step"] + 0.5)) % len(row)
    return float(row[j])


def absorption_geometry(lat: float, lon: float) -> dict:
    """D-lagspunktene per avstandsklasse og retning (AZ8), med geomagnetiske koordinater.

    Svarer med {avstandsklasse: [[(lat, lon, gm, mlon, andel), ...] per retning]}.
    Nær-avstanden har bare én retning.
    """
    def pt(la: float, lo: float, w: float) -> tuple:
        return (la, lo, geomag_lat(la, lo), geomag_lon(la, lo), w)
    out = {}
    for pid, pts in DLAYER_POINTS.items():
        azs = [0] if pid == "nvis" else AZ8
        out[pid] = [[pt(*(destination(lat, lon, az, km) if km else (lat, lon)), w) for km, w in pts] for az in azs]
    return out


def absorption_k(pid: str, dirs: list, t: datetime, ahead: float, kp: float, events: dict,
                 sub_mlon: float, w_ov: float) -> tuple[list[float], dict]:
    """Ekstra D-lagsdempning langs banen i hver retning, som K i dB·MHz² for hele banen
    (en frekvens f mister K / f² dB). Svarer med (K per retning i AZ8-rekkefølge,
    største bidrag fra hver årsak).
    """
    xray, protons, ov = events.get("xray"), events.get("protons"), events.get("ovation")
    ov = ov if w_ov > 0 else None
    passes = DLAYER_PASSES[pid]
    ks = []
    parts = {c: 0.0 for c in ABSORB_CAUSES}
    for pts in dirs:
        tot = {c: 0.0 for c in ABSORB_CAUSES}
        for la, lo, gm, ml, w in pts:
            if not xray and not protons and abs(gm) < AURORA_MIN_GM:
                continue
            if xray:
                tot["flare"] += w * dlayer_k(la, lo, t, ahead, kp, xray, None)
            if protons:
                tot["pca"] += w * dlayer_k(la, lo, t, ahead, kp, None, protons)
            if abs(gm) >= AURORA_MIN_GM:
                a = oval_a30(gm, mlt(ml, sub_mlon), kp)
                if ov:
                    a = w_ov * OVATION_DB * max(0.0, ovation_at(ov, la, lo) - OVATION_MIN) + (1 - w_ov) * a
                tot["aurora"] += w * 900 * a
        for c in ABSORB_CAUSES:
            parts[c] = max(parts[c], passes * tot[c])
        ks.append(passes * sum(tot.values()))
    if len(ks) == 1:
        ks = ks * len(AZ8)
    return ks, parts


def _median(xs: list[float]) -> float:
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


# ---------- Justering mot WSPR-spotter siste time ----------

# Celler fra `wsprnow.py` inntil så langt fra stedet teller, mer jo nærmere.
WSPR_RADIUS_KM = 500.0
WSPR_SCALE_KM = 250.0
# Så mange stasjoner (vektet etter avstand) med spotter på en avstand før
# båndet regnes som åpent der.
WSPR_OPEN_MIN = 2.0
# Så mange aktive stasjoner (vektet) på båndet uten én eneste spot på en avstand
# før den avstanden regnes som stengt. Bare for Europa og DX: på nær-avstand er
# det for få mottakere til at stillhet betyr noe.
WSPR_ACTIVE_MIN = 4.0
WSPR_CLOSED_PATHS = ("eu", "dx")
# Justeringen gjelder fullt ut nå og klinger av mot modellen med denne tidskonstanten.
WSPR_TAU_H = 2.0
WSPR_MAX_AGE_H = 2.0


def wspr_nowcast(lat: float, lon: float, cells: list[dict]) -> dict:
    """Hva WSPR-spottene rundt stedet sier om hvert bånd og hver avstand.

    Svarer med {avstand: {bånd: {"st", "act", "snr", "obs"}}}, der `obs` er
    den observerte ratingen (1–3 når båndet går, 0 når det er stille tross
    aktivitet) eller None når spottene ikke sier noe sikkert.
    """
    acc: dict[str, dict] = {}
    for c in cells:
        d = distance_km(lat, lon, c["lat"], c["lon"])
        if d > WSPR_RADIUS_KM:
            continue
        w = 1 / (1 + (d / WSPR_SCALE_KM) ** 2)
        for p in PATHS:
            a = acc.setdefault(p.id, {}).setdefault(c["band"], {"st": 0.0, "act": 0.0, "raw": 0, "snr": 0.0})
            a["act"] += w * c["act"]
            s = c.get(p.id)
            if s:
                a["st"] += w * s[0]
                a["raw"] += s[0]
                a["snr"] += w * s[0] * s[1]
    out: dict[str, dict] = {}
    for pid, bands in acc.items():
        for band, a in bands.items():
            snr = a["snr"] / a["st"] if a["st"] > 0 else None
            obs = None
            if a["st"] >= WSPR_OPEN_MIN:
                obs = max(1, snr_rate(snr))
            elif pid in WSPR_CLOSED_PATHS and a["raw"] == 0 and a["act"] >= WSPR_ACTIVE_MIN:
                obs = 0
            out.setdefault(pid, {})[band] = {"st": round(a["st"], 2), "act": round(a["act"], 2),
                                            "snr": None if snr is None else round(snr, 1), "obs": obs}
    return out


def wspr_target(model_rating: int, obs: int) -> int:
    """Ratingen nå når WSPR har sagt sitt.

    WSPR-stasjoner sender med noen få watt og enkle antenner, og bare spotter som
    kom gjennom telles, så målingene flytter ratingen høyst ett trinn: et bånd som
    går kan ikke være stengt, og et bånd som er stille tross aktivitet kan være
    høyst svakt (med 100 W og bedre antenne kan det likevel gå litt).
    """
    if obs == 0:
        return min(model_rating, 1)
    return max(1, _clamp(obs, model_rating - 1, model_rating + 1))


def _round_away(x: float) -> int:
    return int(math.floor(abs(x) + 0.5)) * (1 if x >= 0 else -1)


def apply_wspr(hours: list[dict], obs: dict, obs_time: datetime) -> list[dict]:
    """Flytter ratingen mot det WSPR viser nå, og lar justeringen klinge av.

    Forskjellen mellom observert og modellert rating i første steg legges til de
    neste stegene, ganget med exp(−timer / WSPR_TAU_H) og avrundet. Slik følger
    prognosen fortsatt modellens døgnrytme (et bånd som stenger, stenger), bare
    forskjøvet mot det som faktisk skjer. Endrede bånd får "wspr": endringen.
    """
    if not hours or not obs:
        return hours
    t0 = datetime.fromisoformat(hours[0]["time"].replace("Z", "+00:00"))
    if abs((t0 - obs_time).total_seconds()) > WSPR_MAX_AGE_H * 3600:
        return hours
    for pid, bands in obs.items():
        for band, o in bands.items():
            if o["obs"] is None:
                continue
            delta = wspr_target(hours[0]["paths"][pid]["bands"][band]["rating"], o["obs"]) \
                - hours[0]["paths"][pid]["bands"][band]["rating"]
            if delta == 0:
                continue
            for h in hours:
                t = datetime.fromisoformat(h["time"].replace("Z", "+00:00"))
                ahead = max(0.0, (t - obs_time).total_seconds() / 3600)
                d = _round_away(delta * math.exp(-ahead / WSPR_TAU_H))
                if d == 0:
                    break
                old = h["paths"][pid]["bands"][band]
                r = int(_clamp(old["rating"] + d, 0, 3))
                if r != old["rating"]:
                    h["paths"][pid]["bands"][band] = {"rating": r, "es": old["es"] and r > 0,
                                                      "wspr": r - old["rating"]}
    return hours
