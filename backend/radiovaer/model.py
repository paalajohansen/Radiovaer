"""Forenklet ionosfæremodell for HF-prognoser.

Beregner foF2, MUF og LUF over et sted time for time, og gir hvert amatørbånd
en rating fra 0 (stengt) til 3 (meget godt) for tre avstandsklasser.

Modellen er bevisst enkel og skal erstattes av VOACAP/IRI senere. Den samme
logikken finnes i frontend-prototypen, så tallene skal stemme overens.
"""

from __future__ import annotations

import math
import statistics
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


# ---------- Sporadisk E ----------
#
# Sporadisk E (Es) er tynne, tette skyer i E-laget (95–125 km) som kommer og går på
# minutter til et par timer, mest om sommeren på dagtid. De kan reflektere 40–6 m i ett
# hopp på opptil 2300 km også når F2-laget ikke rekker opp. Hvilken frekvens en sky bærer,
# avhenger av avstanden: MUF(Es) = foEs × skråfaktoren (`es_obliquity`), som er 1,0 rett
# opp, 2,5 på 500 km og 4,8 på 1300 km. 10 m på 1300 km krever foEs 5,9 MHz (vanlig om
# sommeren), 40 m rett opp 7,1 MHz (av og til), 20 m rett opp 14 MHz (svært sjelden).
# Modellen regner en sannsynlighet for Es-åpning per bånd (`es_prob`): en klimatologi
# (`es_climate`) for foEs etter årstid, tid på døgnet og breddegrad, som flyttes av det som er målt
# nå: ferske spotter på 500–2300 km med midtpunkt nær refleksjonspunktene (`es.py`,
# fra WSPR, PSKReporter, RBN og DX-cluster) og foEs målt av ionosonder i nærheten.
# Målingene klinger av mot klimatologien med ES_TAU_H, siden en Es-sky sjelden lever
# mer enn en time eller to. Sannsynligheten gir ratingen (ES_RATING_P) og står som
# "es_p" (prosent) på båndene, og den er "p_open" i `apply_confidence`.
ES_MIN_MHZ = 7.0  # 40 m og opp (lavere bånd går nesten alltid via F2 når de går)
# Bare spot-celler på 17 m og opp regnes som Es (lavere går for ofte via F2 på samme avstand).
ES_CELL_MIN_MHZ = 18.0
ES_HEIGHT_KM = 105.0
EARTH_KM = 6371.0
# Hvor ofte Es forekommer per måned (nordlige halvkule, juni = 1); sørlige er forskjøvet et halvt år.
# Det er en liten topp rundt nyttår i tillegg til sommeren.
ES_SEASON = (0.15, 0.08, 0.05, 0.15, 0.6, 1.0, 0.9, 0.5, 0.15, 0.05, 0.05, 0.2)
# Døgnet (lokal soltid): en bred topp før middag og en mindre om kvelden.
ES_DAY_PEAKS = ((11.0, 4.0, 1.0), (19.0, 2.5, 0.8))  # (time, bredde, høyde)
ES_NIGHT = 0.15
# Sjansen for åpning på toppen av sesongen og døgnet, ved ES_REF_MHZ; høyere bånd sjeldnere.
ES_PEAK_P = 0.6
ES_REF_MHZ = 28.0
ES_FREQ_EXP = 1.2
ES_EU_KM = 2 * 650.0  # Europa-hoppet (CONTROL_POINTS["eu"] er midtpunktene)
# Over denne foEs faller sannsynligheten mye raskere (eksponentielt med ES_TAIL_SCALE MHz):
# foEs over 10–11 MHz er sjelden, over 14 MHz svært sjelden (ITU-R P.534, nordeuropeiske ionosonder).
# Ved ES_EU_KM tilsvarer grensen 6 m, så Europa-avstanden er som før.
ES_TAIL_FOES = 10.5
ES_TAIL_SCALE = 1.5
ES_RADIUS_KM = 500.0  # en spot-celle teller når midtpunktet er så nær et refleksjonspunkt
ES_TAU_H = 1.5
ES_SEEN_P = (0.6, 0.9)  # én stasjon, ES_SEEN_FULL eller flere
ES_SEEN_FULL = 4
ES_UPBAND = 0.3  # spotter på et lavere Es-bånd sier litt om høyere bånd
ES_UPBAND_MAX = 2.0  # men ikke om bånd mer enn dobbelt så høyt (10 m sier noe om 6 m, ikke 17 m om 6 m)
ES_SONDE_KM = 400.0  # en ionosonde ser Es-skyen rett over seg
ES_SONDE_P = 0.85  # foEs × skråfaktor når opp til båndet
ES_SONDE_NEAR = (0.8, 0.4)  # når opp til 80 % av båndet: skyen er flekkete, så kanskje
ES_SONDE_MISS = 0.7  # foEs målt, men for lavt: så mye lavere enn klimatologien
ES_RATING_P = (0.25, 0.6)  # svakt fra 25 %, godt fra 60 %
# Myke kanter, så sjansen ikke hopper fra over 80 % til 1 % når målet flyttes 100 km og
# refleksjonspunktet går ut av radiusen rundt en ionosonde eller en Es-celle:
ES_EDGE = (0.5, 1.5)  # full vekt innenfor 0,5 × radiusen, ingen utenfor 1,5 × (lineært imellom)
ES_UPBAND_W = ((1.0, 1.0), (1.1, ES_UPBAND), (0.9 * ES_UPBAND_MAX, ES_UPBAND), (1.1 * ES_UPBAND_MAX, 0.0))  # f_eu / cellens MHz
ES_SONDE_PQ = ((0.7, 0.0), (ES_SONDE_NEAR[0], ES_SONDE_NEAR[1]), (1.0, ES_SONDE_P))  # foEs × sec / f → sjanse
ES_SONDE_MISS_Q = ((0.7, 1.0), (ES_SONDE_NEAR[0], 0.0))  # hvor mye av ES_SONDE_MISS som gjelder


def es_climate(lat: float, lon: float, t: datetime, f: float, km: float = ES_EU_KM) -> float:
    """Sannsynligheten for Es-åpning på frekvensen f over `km` uten målinger (klimatologi), 0–1:
    sjansen for at foEs når f / skråfaktoren. Ved ES_EU_KM er det sjansen tabellene er satt for;
    kortere avstand krever høyere foEs, lengre lavere (`es_obliquity`)."""
    if f < ES_MIN_MHZ:
        return 0.0
    m = t.month - 1 if lat >= 0 else (t.month + 5) % 12
    h = (t.hour + t.minute / 60 + lon / 15) % 24
    day = max(a * math.exp(-(((h - c + 12) % 24 - 12) / w) ** 2) for c, w, a in ES_DAY_PEAKS)
    d = ES_NIGHT + (1 - ES_NIGHT) * day
    a = abs(lat)
    lat_f = 0.6 if a < 25 else 1.0 if a <= 60 else max(0.2, 1 - (a - 60) / 15)
    fo = f / es_obliquity(km)
    fo_ref = ES_REF_MHZ / es_obliquity(ES_EU_KM)
    pmax = min(ES_PEAK_P, ES_PEAK_P * (fo_ref / fo) ** ES_FREQ_EXP)
    pmax *= math.exp(-max(0.0, fo - ES_TAIL_FOES) / ES_TAIL_SCALE)
    return pmax * ES_SEASON[m] * d * lat_f


def es_obliquity(km: float) -> float:
    """Skråfaktoren sec φ for ett hopp via E-laget over km: MUF(Es) = foEs × denne."""
    th = km / (2 * EARTH_KM)
    x = EARTH_KM * math.sin(th)
    y = ES_HEIGHT_KM + EARTH_KM * (1 - math.cos(th))
    return math.hypot(x, y) / y


def _hours_since(t: datetime, iso_time: str) -> float:
    tc = datetime.fromisoformat(iso_time.replace("Z", "+00:00"))
    return max(0.0, (t - tc).total_seconds() / 3600)


def es_interp(table, x: float) -> float:
    """Lineært i tabellen [(x, y), ...], flatt utenfor endene."""
    if x <= table[0][0]:
        return table[0][1]
    for (x0, y0), (x1, y1) in zip(table, table[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return table[-1][1]


def es_near_w(pts: list[tuple[float, float]], lat: float, lon: float, r: float) -> float:
    """Vekten (0–1) for en måling ved (lat, lon) som gjelder innenfor radiusen r: 1 nær et av
    refleksjonspunktene, avtagende lineært fra ES_EDGE[0] × r til 0 ved ES_EDGE[1] × r."""
    lo, hi = ES_EDGE[0] * r, ES_EDGE[1] * r
    d = min(distance_km(a, b, lat, lon) for a, b in pts)
    return min(1.0, max(0.0, (hi - d) / (hi - lo)))


def es_prob(pts: list[tuple[float, float]], t: datetime, f: float, km: float, clim: float,
            cells: list[dict] | None, sondes: list[dict] | None) -> float:
    """Sannsynligheten for Es-åpning på f ved tiden t, for refleksjonspunktene pts på en sti på km.

    `clim` er klimatologien (`es_climate`). `cells` er Es-cellene fra spotter (`es.py`):
    {"mhz", "lat", "lon", "n", "time"}. `sondes` er ionosonder med foEs:
    {"lat", "lon", "foes", "time"}. Det sterkeste positive tegnet vinner; finnes ingen,
    trekker en ionosonde som måler for lav foEs sannsynligheten ned. Avstanden til målingen,
    hvor høyt båndet er over cellen og hvor nær foEs er båndet, teller gradvis (ES_EDGE,
    ES_UPBAND_W, ES_SONDE_PQ), så sjansen ikke hopper mellom nabomål.
    """
    if f < ES_MIN_MHZ:
        return 0.0
    best, miss = clim, 0.0
    sec = es_obliquity(km)
    # Cellene er Es sett på rundt Europa-avstanden; samme sky gir lavere MUF på kortere avstand.
    f_eu = f * es_obliquity(ES_EU_KM) / sec
    for c in cells or ():
        if c["mhz"] < ES_CELL_MIN_MHZ - 0.5:
            continue
        w = math.exp(-_hours_since(t, c["time"]) / ES_TAU_H)
        if w < 0.05:
            continue
        s = ES_SEEN_P[0] + (ES_SEEN_P[1] - ES_SEEN_P[0]) * min(1.0, (c["n"] - 1) / (ES_SEEN_FULL - 1))
        s *= es_interp(ES_UPBAND_W, f_eu / c["mhz"])
        if s <= clim:
            continue
        wd = es_near_w(pts, c["lat"], c["lon"], ES_RADIUS_KM)
        best = max(best, clim + (s - clim) * w * wd)
    for s in sondes or ():
        if s.get("foes") is None:
            continue
        w = math.exp(-_hours_since(t, s["time"]) / ES_TAU_H)
        if w < 0.05:
            continue
        wd = es_near_w(pts, s["lat"], s["lon"], ES_SONDE_KM)
        if wd <= 0:
            continue
        q = s["foes"] * sec / f
        best = max(best, clim + max(0.0, es_interp(ES_SONDE_PQ, q) - clim) * w * wd)
        miss = max(miss, ES_SONDE_MISS * es_interp(ES_SONDE_MISS_Q, q) * w * wd)
    return best if best > clim else clim * (1 - miss)


def es_rating(p: float) -> int:
    return 2 if p >= ES_RATING_P[1] else 1 if p >= ES_RATING_P[0] else 0


def apply_es(pd: dict, pts: list[tuple[float, float]], t: datetime, km: float, clim_at: tuple[float, float],
             ev: dict, scale: float = 1.0) -> dict:
    """Åpner 40–6 m via sporadisk E der sannsynligheten (`es_prob`) er høy nok, og
    legger "es_p" (prosent) på disse båndene. "es" er sann når båndet bare går via Es.
    `scale` (0–1) demper sannsynligheten nær ytterkanten av Es-avstanden (`target_es_fade`).
    Under LUF tar D-laget signalet også via Es (strålen går gjennom det to ganger), så der er sjansen 0."""
    for b in BANDS:
        if b.mhz < ES_MIN_MHZ:
            continue
        clim = es_climate(clim_at[0], clim_at[1], t, b.mhz, km)
        p = scale * es_prob(pts, t, b.mhz, km, clim, ev.get("es"), ev.get("es_sondes"))
        if b.mhz < pd["luf"]:
            p = 0.0
        old = pd["bands"][b.name]
        r = es_rating(p)
        if r > old["rating"]:
            old = {"rating": r, "es": old["rating"] == 0 or b.mhz > pd["muf"]}
        pd["bands"][b.name] = {**old, "es_p": _pct(p)}
    return pd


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
# Kort hold går godt over MUF-en (O-bølgen, foF2 × ~1,05) som tabellene og festet gir: X-bølgen
# reflekteres ved foF2 + fH/2 (≈ +0,7 MHz i Skandinavia), og nattverdiene for foF2 ligger lavt.
# Tilpasset mot WSPR 30–400 km 26. nov.–10. des. 2026 (2261 hørte og stille grupper på 80–30 m):
# båndet går med sannsynlighet Φ((MUF + ekstra − f) / σ). Per bånd (ekstra, σ) i MHz. Med
# Φ(ln(MUF/f)/0,12) som før var 80 m «stengt» i 175 av 189 timer der det faktisk ble hørt.
# 60 m har få WSPR-data (33 grupper, mest over sjø). Pål hørte 60 m stengt på kort hold ved
# modell-MUF 4,7 MHz 21.–22.10.2026, men 59 til 59+20 på 100–350 km ved modell-MUF 4,6 MHz
# 10.12.2026 kl. 15 UTC (ringen, 11 QSO). Ekstra = X-bølgen (fH/2 ≈ 0,6 MHz), σ 0,6 MHz.
# Mellom MUF + ekstra og én σ over vises båndet som høyst «svakt», ikke stengt.
NVIS_MUF_EXTRA = {"160m": (1.15, 0.45), "80m": (1.15, 0.45), "60m": (0.6, 0.6), "40m": (1.5, 0.8)}
NVIS_MUF_EXTRA_DEFAULT = (0.45, 0.35)


# Båndene der MUF-en på kort hold avgjør om båndet går. Serveren lærer (ekstra, σ) for dem per
# soltidsblokk fra hørte og stille WSPR-grupper og ringqso-rapporter på 50–400 km (calibration.json
# "muf", lib/calib_muf.php). Uten læring brukes tallene over.
NVIS_MUF_BANDS = ("160m", "80m", "60m", "40m", "30m")


def nvis_extra(band: str, mx: dict | None = None) -> tuple[float, float]:
    """(ekstra MHz over MUF, σ i MHz) for kort hold på båndet. `mx` er fra `nvis_muf_extra`."""
    if mx and band in mx:
        return tuple(mx[band])
    return NVIS_MUF_EXTRA.get(band, NVIS_MUF_EXTRA_DEFAULT)


def nvis_muf_extra(cal: dict | None, lon: float, t: datetime) -> dict:
    """{bånd: (ekstra, σ)} for kort hold på stedet og tidspunktet, for båndene i NVIS_MUF_BANDS.

    Fra kalibreringen ("muf": {"bands": {bånd: {"extra": [...], "sigma": [...]}}}, én verdi per
    soltidsblokk), interpolert lineært i lokal soltid mellom midtpunktene i blokkene, slik at
    grensen ikke hopper hver tredje time. Bånd uten lærte tall får tallene i NVIS_MUF_EXTRA."""
    learned = ((cal or {}).get("muf") or {}).get("bands") or {}
    nb = 24 // CALIB_BLOCK_H
    u = ((t.hour + t.minute / 60 + lon / 15) % 24) / CALIB_BLOCK_H - 0.5
    i0 = math.floor(u)
    w = u - i0
    i0, i1 = i0 % nb, (i0 + 1) % nb
    out = {}
    for band in NVIS_MUF_BANDS:
        lb = learned.get(band)
        if lb and len(lb.get("extra") or []) == nb and len(lb.get("sigma") or []) == nb:
            # Uavrundet, så ratingen blir lik i Python, JS og PHP (avrunding av x,xx5 er ulik).
            out[band] = ((1 - w) * lb["extra"][i0] + w * lb["extra"][i1],
                         (1 - w) * lb["sigma"][i0] + w * lb["sigma"][i1])
        else:
            out[band] = NVIS_MUF_EXTRA.get(band, NVIS_MUF_EXTRA_DEFAULT)
    return out


# MUF for ett bestemt kort hopp (mål under 400 km, angle.php). Nær-avstandens MUF er foF2 × 1,05,
# et hopp på rundt 190 km for den ordinære bølgen (O). For strekningen regnes foF2 om til hoppets
# lengde med sekantloven (speilhøyde SHORT_HOP_H_KM), og den ekstraordinære bølgen (X), som
# reflekteres fH/2 høyere, er med: fx = √(fo² + (fH/2)²) + fH/2. Grensen prosenten og ratingen
# regner med (MUF + lært ekstra) endres ikke; ekstraen blir det som er igjen over den nye MUF-en.
SHORT_HOP_H_KM = 300.0
SHORT_HOP_FH_H_KM = 300.0


def gyro_mhz(gm: float) -> float:
    """Gyrofrekvensen fH i MHz i F-laget (dipolfelt) ved geomagnetisk breddegrad `gm`."""
    b = 0.312 * (EARTH_KM / (EARTH_KM + SHORT_HOP_FH_H_KM)) ** 3 * math.sqrt(1 + 3 * math.sin(gm * RAD) ** 2)
    return 2.8 * b


def short_hop_sec(km: float) -> float:
    """Sekantfaktoren for et hopp på `km` km med speilhøyde SHORT_HOP_H_KM."""
    return math.sqrt(1 + (km / (2 * SHORT_HOP_H_KM)) ** 2)


def short_hop(pd: dict, km: float, gm: float) -> dict:
    """MUF for kort hold over `km` km fra nær-avstandens `pd` (muf, muf_extra), med reflekspunktet
    ved geomagnetisk breddegrad `gm`: {"muf" (X-bølgen), "muf_o" (O-bølgen), "muf_extra" (per bånd)}."""
    muf = float(pd["muf"])
    fo = muf / PATHS[0].m_factor
    hh = gyro_mhz(gm) / 2
    sec = short_hop_sec(km)
    muf_x = (math.sqrt(fo * fo + hh * hh) + hh) * sec
    mx = pd.get("muf_extra")
    extra = {}
    for b in BANDS:
        e, s = nvis_extra(b.name, mx)
        extra[b.name] = [round(max(0.0, muf + e - muf_x), 2), round(s, 2)]
    return {"muf": round(muf_x, 2), "muf_o": round(fo * sec, 2), "muf_extra": extra}


# Mot et mål på Europa-avstanden skal MUF ikke bli lavere enn for et kort hopp på samme lengde, regnet fra
# nær-avstanden (short_hop: foF2 målt og ankret mot ionosondene, sekantloven og den ekstraordinære bølgen).
# VOACAP-tabellen for målet er regnet for 1300 km og skaleres ned med TARGET_M; om natta ga det MUF 2,8 MHz på
# 500 km fra Oslo mens kort hold på 400 km ga 3,2 MHz, og WSPR hørte 80 m på 400–650 km med 43–48 dB-Hz hver
# natt. Til TARGET_SHORT_FLOOR_KM[0] er gulvet det korte hoppet; derfra går det (i log) mot Europa-MUF-en ved
# [1], så MUF vokser jevnt med avstanden og er den samme som før fra 1300 km.
TARGET_SHORT_FLOOR_KM = (500.0, 1300.0)


def target_short_floor(path: dict, nv: dict | None) -> tuple[float, float] | None:
    """(MUF for et kort hopp på stiens lengde, høyst TARGET_SHORT_FLOOR_KM[0], km) fra nær-avstanden `nv`."""
    if not nv or path["class"] != "eu" or path["hops"] != 1 or nv.get("muf") is None:
        return None
    if path["km"] >= TARGET_SHORT_FLOOR_KM[1]:
        return None
    mid = path["hop_points"][0]
    return short_hop(nv, min(path["km"], TARGET_SHORT_FLOOR_KM[0]), geomag_lat(mid[0], mid[1]))["muf"], path["km"]


def short_floor_muf(muf: float, floor: tuple[float, float] | None) -> float:
    """Europa-MUF `muf` løftet til gulvet fra `target_short_floor` (aldri senket)."""
    if floor is None or muf <= 0:
        return muf
    sh, km = floor
    a, b = TARGET_SHORT_FLOOR_KM
    u = _clamp((km - a) / (b - a), 0.0, 1.0)
    m_end = muf * _interp(TARGET_M, b) / _interp(TARGET_M, km)  # Europa-MUF ved b, skalert som tabellen
    return max(muf, math.exp((1 - u) * math.log(sh) + u * math.log(m_end)))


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
    tec: dict | None = None,
) -> dict:
    """Korreksjon for foF2 fra ionosonder nær stedet eller nær `points`.

    For hver fersk måling sammenlignes målt foF2 (eller MUF(3000), se `kind`) med
    modellen over ionosonden på måletidspunktet. Forholdene vektes etter avstand til
    hvert punkt, alder og kvalitet (cs), og snittet (i log) blir `factor`.
    `profile` er døgnprofilene til ionosondene (se PROFILE_DAYS) vektet på samme måte
    etter avstand: 48 halvtimer i UTC med log-faktor, eller None der ingen har data.
    `prior` trekker begge mot ren modell når dekningen er tynn.
    `tec` er TEC-feltet fra `tec_field`: da teller også foF2 regnet fra GNSS-TEC i
    hvert punkt, som en ionosonde rett under punktet med vekt TEC_WEIGHT.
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
    tec_used = None
    if tec:
        age_h = (now - tec["t"]).total_seconds() / 3600
        if -0.25 <= age_h <= TEC_MAX_AGE_H:
            q = TEC_WEIGHT * math.exp(-max(0.0, age_h) / 2)
            vals = [v for v in (tec_log_ratio(tec, plat, plon, sfi, kp_at) for plat, plon in points) if v is not None]
            for v in vals:
                num += q * v
                den += q
            if vals:
                tec_used = {"time": tec["time"], "points": len(vals),
                            "factor": round(math.exp(statistics.fmean(vals)), 3)}
    profile = None
    if any(pden):
        profile = [round(_clamp(pnum[k] / (pden[k] + prior), *LOG_LIMITS), 3) if pden[k] > 0 else None
                   for k in range(PROFILE_SLOTS)]
    if den == 0:
        return {"factor": 1.0, "stations": [], "profile": profile, "tec": None}
    factor = _clamp(math.exp(num / (den + prior)), 0.5, 1.8)
    return {"factor": round(factor, 3), "stations": sorted(used.values(), key=lambda u: u["km"]), "profile": profile,
            "tec": tec_used}


def nowcast_paths(
    lat: float, lon: float, now: datetime, stations: list[dict], sfi: float, kp_at: Callable[[datetime], float],
    tec: dict | None = None,
) -> dict:
    """Én korreksjon per avstandsklasse, regnet der signalet reflekteres."""
    return {
        pid: nowcast(lat, lon, now, stations, sfi, kp_at, control_points(lat, lon, pid),
                     0.0 if pid == "nvis" else NOWCAST_PRIOR, NOWCAST_KIND[pid], tec)
        for pid in CONTROL_POINTS
    }


def correction_at(c: float | dict, ahead: float, t: datetime) -> float:
    """foF2-faktoren `ahead` timer fram, ved tidspunkt `t`.

    `c` er et tall (gjelder fullt ut nå og klinger av mot ren modell med
    NOWCAST_TAU_H) eller svaret fra `nowcast`: da går justeringen fra målingene nå
    over mot døgnprofilen med PROFILE_TAU_H. Uten ferske målinger (ionosonder eller
    TEC) brukes profilen alene.
    """
    if not isinstance(c, dict):
        return c ** math.exp(-ahead / NOWCAST_TAU_H)
    f = c.get("factor", 1.0)
    prof = c.get("profile")
    p = prof[profile_slot(t)] if prof else None
    if p is None:
        return f ** math.exp(-ahead / NOWCAST_TAU_H)
    if not c.get("stations") and not c.get("tec"):
        return math.exp(p)
    w = math.exp(-ahead / PROFILE_TAU_H)
    return math.exp(w * math.log(f) + (1 - w) * p)


# ---------- foF2 fra GNSS-TEC mellom ionosondene ----------

# TEC (totalt elektroninnhold, i TECU = 1e16 elektroner/m²) måles fra tusenvis av
# GNSS-mottakere og samles til kart (NOAA GloTEC, 2,5° × 5°, hvert 10. minutt). TEC er
# elektrontettheten integrert opp gjennom hele ionosfæren, så foF2² ∝ NmF2 = TEC / τ,
# der τ er «slabtykkelsen» (typisk 200–400 km). τ varierer med tid og sted, så den
# kalibreres mot ionosondene som har ferske målinger: log(målt foF2 / √(K0·TEC)) ved
# hver ionosonde interpoleres til punktet (tett vekt innen TEC_CAL_KM, ellers snittet av
# alle innen TEC_CAL_MAX_KM). TEC-kartet gir da formen mellom ionosondene, ionosondene
# nivået. Der det er langt til nærmeste ionosonde (f.eks. Nord-Norge når Tromsø
# mangler), er det TEC-kartet som bærer justeringen.
TEC_K0 = 3.0  # MHz² per TECU, som τ ≈ 270 km (foF2² = 80,6·NmF2 med NmF2 i 1e12 m⁻³)
TEC_MIN = 1.0  # under dette er TEC for usikkert (natt i polarområdet)
TEC_MAX_AGE_H = 2.0
TEC_WEIGHT = 1.0  # som en fersk ionosonde med full kvalitet rett under punktet (tilbakeprøving 2.–9.12.2026)
TEC_CAL_KM = 1000.0
TEC_CAL_MAX_KM = 3000.0
TEC_CAL_PRIOR = 0.5
TEC_CAL_MAX_DT_H = 1.0  # ionosondemålingen og TEC-kartet må være så nær hverandre i tid


def _parse_iso(s: str) -> datetime:
    t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t


def _bracket(xs: list[float], x: float) -> tuple[int, int, float] | None:
    """Indeksene rundt x i den stigende lista xs og andelen mellom dem."""
    if x < xs[0] or x > xs[-1]:
        return None
    for i in range(len(xs) - 1):
        if x <= xs[i + 1]:
            return i, i + 1, (x - xs[i]) / (xs[i + 1] - xs[i])
    return len(xs) - 1, len(xs) - 1, 0.0


def tec_at(grid: dict, lat: float, lon: float) -> float | None:
    """TEC i punktet, lineært mellom rutenettpunktene (lengdegrad rundt hele jorda)."""
    lats, lons, vals = grid["lats"], grid["lons"], grid["tec"]
    bl = _bracket(lats, lat) if len(lats) > 1 else None
    if bl is None:
        return None
    x = (lon - lons[0]) % 360 + lons[0]
    if x > lons[-1]:  # mellom siste og første lengdegrad
        j0, j1 = len(lons) - 1, 0
        span = lons[0] + 360 - lons[-1]
        if span > 2 * (lons[1] - lons[0]):
            return None
        fx = (x - lons[-1]) / span
    else:
        b = _bracket(lons, x)
        if b is None:
            return None
        j0, j1, fx = b
    i0, i1, fy = bl
    corners = [vals[i0][j0], vals[i0][j1], vals[i1][j0], vals[i1][j1]]
    if any(c is None for c in corners):
        return None
    a = corners[0] + (corners[1] - corners[0]) * fx
    b2 = corners[2] + (corners[3] - corners[2]) * fx
    return a + (b2 - a) * fy


def tec_field(grid: dict | None, stations: list[dict]) -> dict | None:
    """TEC-kartet klart til bruk: tidspunkt og kalibreringen mot ionosondene."""
    if not grid or not grid.get("tec"):
        return None
    t = _parse_iso(grid["time"])
    cal = []
    for st in stations:
        if st.get("fof2") is None or st.get("tec") or not st.get("time"):
            continue
        dt = abs((_parse_iso(st["time"]) - t).total_seconds()) / 3600
        v = tec_at(grid, st["lat"], st["lon"])
        if dt > TEC_CAL_MAX_DT_H or v is None or v < TEC_MIN:
            continue
        cal.append([st["lat"], st["lon"], math.log(st["fof2"] / math.sqrt(TEC_K0 * v))])
    return {"time": grid["time"], "t": t, "grid": grid, "cal": cal}


def tec_fof2(field: dict, lat: float, lon: float) -> float | None:
    """foF2 fra TEC i punktet, kalibrert mot ionosondene; None uten ionosonder innen TEC_CAL_MAX_KM."""
    v = tec_at(field["grid"], lat, lon)
    if v is None or v < TEC_MIN:
        return None
    num = den = wide = 0.0
    n = 0
    for clat, clon, c in field["cal"]:
        d = distance_km(lat, lon, clat, clon)
        if d > TEC_CAL_MAX_KM:
            continue
        w = 1 / (1 + (d / TEC_CAL_KM) ** 2)
        num += w * c
        den += w
        wide += c
        n += 1
    if n == 0:
        return None
    r = (num + TEC_CAL_PRIOR * wide / n) / (den + TEC_CAL_PRIOR)
    return math.sqrt(TEC_K0 * v) * math.exp(r)


def tec_log_ratio(field: dict, lat: float, lon: float, sfi: float, kp_at: Callable[[datetime], float]) -> float | None:
    """log(foF2 fra TEC / modellens foF2) i punktet."""
    f = tec_fof2(field, lat, lon)
    if f is None:
        return None
    t = field["t"]
    return _clamp(math.log(f / iono(lat, lon, t, sfi, kp_at(t)).fof2), *LOG_LIMITS)


# ---------- VOACAP-tabeller ----------

# Båndene i VOACAP-tabellene, i samme rekkefølge som der (2–30 MHz).
VOACAP_BANDS: list[Band] = [b for b in BANDS if 2 <= b.mhz <= 30]
# Median SNR (dB-Hz) som gir svakt (CW/FT8), godt og meget godt (SSB).
SNR_LEVELS = (15.0, 30.0, 45.0)


def snr_rate(snr: float, levels: tuple[float, ...] | list[float] = SNR_LEVELS) -> int:
    return sum(1 for level in levels if snr >= level)


# ---------- Din egen stasjon ----------

# VOACAP-tabellene er regnet for 100 W og en antenne med 2 dBi i begge ender
# (voacap.py). Med en annen stasjon flyttes SNR-en med forskjellen i dB, og
# grensene for svakt, godt og meget godt følger modusen (dB-Hz):
#   FT8: dekodes ned mot −21 dB i 2500 Hz (13 dB-Hz); −11 dB er godt, −1 dB meget godt.
#   CW:  lesbart ved rundt 22 dB-Hz (fra lytting i 500 Hz); 10 og 20 dB mer er godt og meget godt.
#   SSB: forståelig ved rundt 3 dB i 2400 Hz (37 dB-Hz), godt ved 11 dB, meget godt ved 19 dB.
# Uten modus brukes standardgrensene (15/30/45), som blander dem.
STATION_REF_W = 100.0
STATION_REF_DBI = 2.0
MODE_LEVELS = {"ft8": (13.0, 23.0, 33.0), "cw": (22.0, 32.0, 42.0), "ssb": (37.0, 45.0, 53.0)}
STATION_POWER = (0.1, 1500.0)
STATION_GAIN = (-20.0, 20.0)
# Ett trinn i den enkle modellen (uten VOACAP) tilsvarer så mange dB.
STATION_STEP_DB = 12.0


def station_profile(mode: str | None = None, power_w: float | None = None,
                    gain_dbi: float | None = None, noise: str | float | None = None) -> dict | None:
    """Din stasjon som justering av prognosen, eller None for standardstasjonen.

    Motstasjonen antas å være som i VOACAP-tabellene (100 W, 2 dBi), og en
    forbindelse er aldri bedre enn den svakeste retningen: mer effekt enn 100 W
    hjelper motstasjonen å høre deg, men du hører ikke dem bedre. Mindre effekt
    trekker ned. Antennegevinsten teller begge veier. Svarer med "tx" og "rx"
    (dB i hver retning), "db" (den svakeste) og "levels" for modusen.
    `noise` er støymiljøet der du bor (se `noise_value`); det står i "noise" og
    brukes time for time av `station_at`.
    """
    mode = (mode or "").lower() or None
    if mode is not None and mode not in MODE_LEVELS:
        raise ValueError(f"ukjent modus: {mode}")
    noise = noise_value(noise)
    if mode is None and power_w is None and gain_dbi is None and noise is None:
        return None
    p = STATION_REF_W if power_w is None else _clamp(float(power_w), *STATION_POWER)
    g = STATION_REF_DBI if gain_dbi is None else _clamp(float(gain_dbi), *STATION_GAIN)
    tx = 10 * math.log10(p / STATION_REF_W) + g - STATION_REF_DBI
    rx = g - STATION_REF_DBI
    return {"mode": mode, "power": round(p, 1), "gain": round(g, 1), "tx": round(tx, 1), "rx": round(rx, 1),
            "db": round(min(tx, rx), 1), "levels": list(MODE_LEVELS.get(mode, SNR_LEVELS)), "noise": noise}


def station_steps(station: dict | None, db: float | None = None) -> int:
    """Hvor mange trinn stasjonen flytter ratingen i den enkle modellen (−2 til 2).
    `db` erstatter station["db"] (for ett bånd med støyen tatt med, se `station_at`)."""
    if not station:
        return 0
    margin = (station["db"] if db is None else db) - (station["levels"][1] - SNR_LEVELS[1])
    return int(_clamp(_round_away(margin / STATION_STEP_DB), -2, 2))


def station_band_db(station: dict | None, band: str) -> float:
    """Stasjonsjusteringen i dB for ett bånd: med støyen hvis `station_at` har regnet den."""
    if not station:
        return 0.0
    return station.get("bands_db", {}).get(band, station["db"])


def apply_station_simple(pd: dict, station: dict | None) -> dict:
    """Flytter båndene som går i den enkle modellen med `station_steps`."""
    if not station:
        return pd
    for name, b in pd["bands"].items():
        s = station_steps(station, station_band_db(station, name))
        if s and b["rating"] > 0:
            r = int(_clamp(b["rating"] + s, 0, 3))
            pd["bands"][name] = {"rating": r, "es": b["es"] and r > 0}
    return pd


# ---------- Støy der du bor (ITU-R P.372) ----------

# Støyen på mottakersiden er summen (i effekt) av menneskeskapt støy, atmosfærisk
# støy fra tordenvær og galaktisk støy, som støyfaktor Fa i dB over kTb (−204 dBW/Hz).
# VOACAP-tabellene er regnet for boligstrøk (−145 dBW/Hz ved 3 MHz) pluss VOACAPs
# egen atmosfæriske og galaktiske støy. Et annet miljø flytter SNR-en med forskjellen
# i total støy mot boligstrøk, regnet med en forenklet atmosfærisk støy (`atmos_fa`).
# Der tordenværstøyen dominerer (tropene om natta, sommernetter på 160 og 80 m),
# betyr det lite om du bor i by eller på landet.
# Menneskeskapt støy, ITU-R P.372 tabell 1: Fa = c − d·log10(f MHz).
NOISE_ENVS = {
    "city": (76.8, 27.7),         # by, næringsområde
    "residential": (72.5, 27.7),  # boligstrøk (som VOACAP-tabellene)
    "rural": (67.2, 27.7),        # landlig
    "quiet": (53.6, 28.6),        # stille landlig
}
NOISE_REF = "residential"
NOISE_OFFSET = (-25.0, 45.0)  # eget nivå i dB over boligstrøk
GALACTIC = (52.0, 23.0)
# Atmosfærisk støy ved 1 MHz om natta: 95 dB ved ekvator, 0,6 dB lavere per breddegrad,
# opptil 6 dB mer om sommeren og mindre om vinteren utenfor tropene; om dagen demper
# D-laget den med 28 dB. Fra 1 MHz faller den med 45 dB per dekade om natta og 30 om dagen.
# Grovt tilpasset kartene i ITU-R P.372 (Fam ved 1 MHz per årstid og 4-timersblokk).
ATMOS_NIGHT = (95.0, 0.6, 6.0)
ATMOS_DAY_DB = 28.0
ATMOS_SLOPE = (45.0, 30.0)  # natt, dag
NOISE_SUMMER_DAY = 171.5  # dager etter 1.1.2000 kl. 12 til sommersolverv
YEAR_DAYS = 365.2422


def noise_value(noise: str | float | None) -> str | float | None:
    """Støymiljøet: en nøkkel i NOISE_ENVS, eller et tall (menneskeskapt støy i dB over
    boligstrøk, −25 til 45). None er boligstrøk uten at noe er valgt."""
    if noise is None or noise == "":
        return None
    if isinstance(noise, str):
        key = noise.strip().lower()
        if key in NOISE_ENVS:
            return key
        try:
            noise = float(key.replace(",", "."))
        except ValueError:
            raise ValueError(f"ukjent støymiljø: {noise}") from None
    return round(_clamp(float(noise), *NOISE_OFFSET), 1)


def manmade_fa(noise: str | float | None, f: float) -> float:
    if isinstance(noise, str):
        c, d = NOISE_ENVS[noise]
    else:
        c, d = NOISE_ENVS[NOISE_REF][0] + (noise or 0.0), NOISE_ENVS[NOISE_REF][1]
    return c - d * math.log10(f)


def atmos_fa(lat: float, lon: float, t: datetime, f: float) -> float:
    """Forenklet atmosfærisk støy (Fa i dB) ved frekvensen f MHz, sted og tid."""
    d = (t - _J2000).total_seconds() / 86400
    summer = math.cos(2 * math.pi * (d - NOISE_SUMMER_DAY) / YEAR_DAYS) * (1 if lat >= 0 else -1)
    alat = abs(lat)
    night = ATMOS_NIGHT[0] - ATMOS_NIGHT[1] * alat + ATMOS_NIGHT[2] * summer * min(1.0, alat / 20)
    w = _clamp((sun_cos(lat, lon, t) + 0.1) / 0.3, 0, 1)
    return night - ATMOS_DAY_DB * w - (ATMOS_SLOPE[0] + (ATMOS_SLOPE[1] - ATMOS_SLOPE[0]) * w) * math.log10(f)


def noise_fa(noise: str | float | None, lat: float, lon: float, t: datetime, f: float) -> float:
    """Total støy (Fa i dB over kTb) for støymiljøet."""
    parts = (manmade_fa(noise, f), atmos_fa(lat, lon, t, f), GALACTIC[0] - GALACTIC[1] * math.log10(f))
    return 10 * math.log10(sum(10 ** (x / 10) for x in parts))


def noise_delta(noise: str | float | None, lat: float, lon: float, t: datetime) -> dict:
    """{bånd: dB} som mottaket blir bedre (+) eller dårligere (−) enn i boligstrøk."""
    out = {}
    for b in BANDS:
        out[b.name] = round(noise_fa(NOISE_REF, lat, lon, t, b.mhz) - noise_fa(noise, lat, lon, t, b.mhz), 1)
    return out


def station_at(station: dict | None, lat: float, lon: float, t: datetime) -> dict | None:
    """Stasjonen ved tidspunktet `t`: med støymiljø får den "noise_db" ({bånd: dB} mot
    boligstrøk) og "bands_db" ({bånd: den svakeste retningen med støyen på mottakssiden})."""
    if not station or station.get("noise") in (None, NOISE_REF):
        return station
    nd = noise_delta(station["noise"], lat, lon, t)
    return {**station, "noise_db": nd,
            "bands_db": {b: round(min(station["tx"], station["rx"] + x), 1) for b, x in nd.items()}}


# ---------- Bakkebølge (kort hold) ----------

# Bakkebølgen følger bakken med vertikal polarisasjon og er uavhengig av ionosfæren: den
# går like godt dag og natt, men dempes raskt med frekvensen og avstanden og er mye sterkere
# over sjø enn over land. Feltstyrken regnes som i ITU-R P.368 for en kort vertikal antenne
# med 1 kW (300 mV/m på 1 km, GW_E0_DBUV): Nortons dempningsfaktor for flat jord
# (`groundwave_field`, tilnærmingen i Terman/Norton 1937) til jordkrumningen begynner å telle
# (Bremmer: 80/f^(1/3) km), og deretter dempningen til første diffraksjonsmodus rundt kula
# (4/3 jordradius). Fra feltstyrken regnes SNR i dB-Hz som i VOACAP-tabellene: 100 W, støyen
# der du bor (P.372, `noise_fa`) og stasjonsjusteringen. Vanlige amatørantenner er horisontale
# og kobler dårlig til bakkebølgen; det koster GW_HPOL_DB i hver ende (anslag, ingen kalibrering ennå).
# Fjell og skog langs veien er ikke med: i kupert terreng er det ofte mindre.
GW_GROUNDS = {  # ledningsevne σ (S/m) og relativ permittivitet ε (ITU-R P.527)
    "sea": (5.0, 70.0),      # sjø
    "land": (0.003, 22.0),   # middels tørr mark (standard)
    "dry": (0.001, 15.0),    # tørr mark, fjell
}
GW_GROUND_DEFAULT = "land"
GW_MAX_KM = 500.0  # lenger enn dette når bakkebølgen ikke på HF med amatøreffekter
GW_E0_DBUV = 109.5  # dBµV/m på 1 km for 1 kW i en kort vertikal (cymomotorisk kraft 300 V)
GW_REF_DB = -10.0  # 100 W mot 1 kW
GW_HPOL_DB = 15.0  # horisontal antenne mot vertikal, per ende (anslag)
# Antenner (antenna= i API-et) som ikke er horisontale: tapet mot bakkebølgen per ende i dB.
GW_POL_DB = {"vertical": 0.0, "short_vertical": 0.0, "mobile": 0.0, "endfed": 7.5}
GW_EARTH_KM = 4 / 3 * EARTH_KM  # effektiv jordradius
GW_SIGMA_DB = 8.0  # usikkerheten i SNR (terreng, antenner, bakken), som REL_SNR_SIGMA_DB


def _norm_cdf(x: float) -> float:
    """Φ(x) med Abramowitz og Stegun 7.1.26 (samme tall i model.js og model.php)."""
    z = abs(x) / math.sqrt(2)
    t = 1 / (1 + 0.3275911 * z)
    erf = 1 - ((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * math.exp(-z * z)
    return 0.5 * (1 + erf) if x >= 0 else 0.5 * (1 - erf)


def groundwave_field(f: float, km: float, ground: str = GW_GROUND_DEFAULT) -> float:
    """Feltstyrken (dBµV/m) fra bakkebølgen på `km` km ved f MHz for 1 kW i en kort vertikal."""
    sigma, eps = GW_GROUNDS.get(ground, GW_GROUNDS[GW_GROUND_DEFAULT])
    km = max(km, 0.1)
    lam = 299.792458 / f  # m
    x = 1.8e4 * sigma / f
    b1 = math.atan((eps - 1) / x)
    b2 = math.atan(eps / x)
    p = math.pi * km * 1000 / (lam * x) * math.cos(b2) ** 2 / math.cos(b1)  # numerisk avstand
    b = 2 * b2 - b1
    a = (2 + 0.3 * p) / (2 + p + 0.6 * p * p) - math.sqrt(p / 2) * math.exp(-5 * p / 8) * math.sin(b)
    a = max(a, 1e-6)
    # Jordkrumningen: første modus dempes med Im(t1)·(k/2a²)^(1/3) neper per meter. Im(t1) går fra
    # 0,88 (sjø, nær perfekt leder) mot 2,02 (land) med den normaliserte impedansen |q|.
    k = 2 * math.pi / lam
    re = GW_EARTH_KM * 1000
    q = (k * re / 2) ** (1 / 3) / math.sqrt(math.hypot(eps, x))
    im_t = 0.88 + (2.02 - 0.88) * q * q / (1 + q * q)
    alpha = 8.686 * im_t * (k / (2 * re * re)) ** (1 / 3) * 1000  # dB per km
    flat = 80 / f ** (1 / 3)
    return GW_E0_DBUV - 20 * math.log10(km) + 20 * math.log10(a) - alpha * max(0.0, km - flat)


def groundwave_pol_db(station: dict | None) -> float:
    """Tapet mot bakkebølgen for antennene i begge ender (dB): GW_HPOL_DB for horisontale."""
    own = (station or {}).get("antenna")
    remote = ((station or {}).get("remote") or {}).get("antenna")
    return sum(GW_POL_DB.get(a, GW_HPOL_DB) if a else GW_HPOL_DB for a in (own, remote))


def groundwave_snr(f: float, km: float, ground: str, lat: float, lon: float, t: datetime) -> float:
    """SNR (dB-Hz) via bakkebølgen for standardstasjonen (100 W, horisontale antenner i begge
    ender, støy som i boligstrøk), som VOACAP-tabellene; stasjonsjusteringen legges til etterpå."""
    e = groundwave_field(f, km, ground) + GW_REF_DB - 2 * GW_HPOL_DB
    pr = e - 20 * math.log10(f) - 107.2  # dBW i en isotrop antenne
    return pr - (noise_fa(NOISE_REF, lat, lon, t, f) - 204.0)


def groundwave_offset(calibration: dict | None) -> float:
    """Korreksjonen i dB som er lært mot QSO-rapporter på under 50 km (calibration["gw"], calib_gw.php)."""
    v = ((calibration or {}).get("gw") or {}).get("offset_db")
    return _clamp(float(v), -40.0, 30.0) if isinstance(v, (int, float)) else 0.0


def apply_groundwave(pd: dict, km: float, ground: str | None, lat: float, lon: float, t: datetime,
                     station: dict | None, calibration: dict | None = None) -> dict:
    """Bakkebølgen på en strekning på `km` km (bare opp til GW_MAX_KM): legger "groundwave"
    {"ground", "snr": {bånd: dB-Hz for din stasjon}} på stien og "gw_p" (prosent sjanse for at
    bakkebølgen når kravet for modusen, svakt) på båndene. Er bakkebølgen bedre enn ratingen
    via ionosfæren, hever den ratingen, og båndet får "gw": true. Dempning i D-laget, MUF og
    sporadisk E har ingenting å si for den, så den legges på til slutt. `calibration` gir korreksjonen
    som er lært mot ringqso-rapporter på kort hold (`groundwave_offset`)."""
    if km > GW_MAX_KM:
        return pd
    g = ground if ground in GW_GROUNDS else GW_GROUND_DEFAULT
    levels = station["levels"] if station else SNR_LEVELS
    pol = 2 * GW_HPOL_DB - groundwave_pol_db(station) + groundwave_offset(calibration)
    snrs = {}
    for b in BANDS:
        s = groundwave_snr(b.mhz, km, g, lat, lon, t) + pol + station_band_db(station, b.name)
        snrs[b.name] = round(s, 1)
        c = {**pd["bands"][b.name], "gw_p": _pct(_norm_cdf((s - levels[0]) / GW_SIGMA_DB))}
        r = snr_rate(s, levels)
        if r > c["rating"]:
            c.update(rating=r, es=False, gw=True)
        pd["bands"][b.name] = c
    pd["groundwave"] = {"ground": g, "snr": snrs, "offset_db": groundwave_offset(calibration)}
    return pd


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
                offsets: dict | None = None, trace: bool = False, station: dict | None = None,
                nvis: bool = False, mx: dict | None = None, floor: tuple[float, float] | None = None) -> dict:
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
    `station` er fra `station_profile`: SNR-en flyttes med "db", og ratingen og
    LUF følger grensene for modusen. Med `nvis` (kort hold) gjelder MUF-grensen
    MUF + ekstra for båndet (`nvis_extra`); `mx` er de lærte tallene (`nvis_muf_extra`).
    `floor` er fra `target_short_floor`: MUF løftes mot den (mål på Europa-avstanden under 1300 km).
    """
    order = sorted(range(len(VOACAP_BANDS)), key=lambda k: VOACAP_BANDS[k].mhz)
    freqs = [VOACAP_BANDS[k].mhz for k in order]
    snr = [vp["snr"][hour][k] for k in order]
    peak = max(range(len(snr)), key=lambda k: snr[k])
    muf = short_floor_muf(vp["muf"][hour] * ratio, floor)
    bands = dict(simple["bands"])
    offsets = offsets or {}
    levels = station["levels"] if station else SNR_LEVELS
    cal = [offsets.get(VOACAP_BANDS[k].name, 0.0) + station_band_db(station, VOACAP_BANDS[k].name) for k in order]
    raw = {}
    snr_cal = {}
    sv = []
    for k, f in enumerate(freqs):
        s = _snr_at(freqs, snr, max(freqs[peak], f / ratio)) if k > peak else snr[k]
        sv.append(s)
        raw[VOACAP_BANDS[order[k]].name] = round(s, 1)
        r = snr_rate(s + cal[k], levels)
        snr_cal[VOACAP_BANDS[order[k]].name] = s + cal[k]
        if f > muf + (nvis_extra(VOACAP_BANDS[order[k]].name, mx)[0] if nvis else 0.0):
            r = min(r, 1)
        bands[VOACAP_BANDS[order[k]].name] = {"rating": r, "es": False}
    hi = VOACAP_BANDS[order[-1]].name
    # Under VOACAP-båndene (160 m): SNR forlenget fra 80 og 60 m, lineært i ln(f) når SNR stiger med
    # frekvensen (dempningen i D-laget om dagen), ellers som på 80 m. Da får 160 m en SNR som ratingen,
    # dempningen og sjansen for QSO bruker, i stedet for å hoppe når 80 m krysser grensen for modusen.
    slope = max(0.0, (sv[1] - sv[0]) / math.log(freqs[1] / freqs[0]))
    for b in BANDS:
        if b.mhz < freqs[0]:
            s = sv[0] + slope * math.log(b.mhz / freqs[0])
            raw[b.name] = round(s, 1)
            sc = s + offsets.get(b.name, 0.0) + station_band_db(station, b.name)
            snr_cal[b.name] = sc
            r = snr_rate(sc, levels)
            if b.mhz > muf + (nvis_extra(b.name, mx)[0] if nvis else 0.0):
                r = min(r, 1)
            bands[b.name] = {"rating": min(bands[b.name]["rating"], r), "es": False}
        elif b.mhz > freqs[-1]:
            bands[b.name] = {"rating": bands[hi]["rating"] if b.mhz <= muf else 0, "es": False}
    good = levels[0]  # LUF: laveste frekvens med brukbar SNR (svakt eller bedre)
    if any(cal):
        snr = [x + c for x, c in zip(snr, cal)]
        peak = max(range(len(snr)), key=lambda k: snr[k])
    if snr[peak] < good:
        luf = muf
    elif snr[0] >= good:
        # Forlenget under 80 m som SNR-en over, så LUF ikke hopper når 80 m krysser grensen.
        luf = min(simple["luf"], freqs[0])
        if snr[1] > snr[0]:
            luf = max(luf, freqs[0] * math.exp((good - snr[0]) * math.log(freqs[1] / freqs[0]) / (snr[1] - snr[0])))
    else:
        k = next(k for k in range(1, peak + 1) if snr[k] >= good)
        w = (good - snr[k - 1]) / (snr[k] - snr[k - 1])
        luf = freqs[k - 1] * (freqs[k] / freqs[k - 1]) ** w
    out = {"muf": round(muf, 2), "luf": round(min(luf, muf), 2), "bands": bands,
           "snr_cal": {"levels": list(levels), "snr": snr_cal}}  # til apply_absorption, fjernes der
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


# Kalibreringen per strekning (calibration.json "dist"): avstandsklassene eu og dx dekker
# mange avstander (500–2500 og 2500–20 000 km). Serveren lærer i tillegg hvor mye en
# strekning av en bestemt lengde avviker fra klassens korreksjon, målt mot VOACAP for akkurat
# den lengden. "bins" er [fra km, til km, klasse], "delta" er {bånd: [dB per soltidsblokk]}
# for hver av dem. Prognosen mot et mål bruker klassens korreksjon pluss delta for målets
# avstand, interpolert (log km) mellom midtpunktene i bøttene av samme klasse.
def calibration_dist(cal: dict | None, cls: str, km: float, band: str, blk: int) -> float:
    """Ekstra dB for en strekning på `km` km i klassen `cls` (0 uten data)."""
    d = (cal or {}).get("dist") or {}
    pts = [(math.log(math.sqrt(lo * hi)), dl[band][blk])
           for (lo, hi, c), dl in zip(d.get("bins") or [], d.get("delta") or [])
           if c == cls and dl.get(band)]
    if not pts:
        return 0.0
    x = math.log(max(km, 1.0))
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, v0), (x1, v1) in zip(pts, pts[1:]):
        if x <= x1:
            return v0 + (v1 - v0) * (x - x0) / (x1 - x0)
    return pts[-1][1]


def calibration_target_offsets(cal: dict | None, lat: float, lon: float, t: datetime, kp: float,
                               cls: str, km: float) -> dict | None:
    """{bånd: dB} for en strekning mot et mål: klassens korreksjon pluss den for avstanden."""
    offs = calibration_offsets(cal, lat, lon, t, kp).get(cls)
    if offs is None or not (cal or {}).get("dist"):
        return offs
    b = calibration_cell(lat, lon, t, kp)[0]
    return {band: v + calibration_dist(cal, cls, km, band, b) for band, v in offs.items()}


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


# ---------- Tidlig stormvarsel fra solvinden ved L1 ----------
# Satellittene ved L1 (SWFO-L1/SOLAR1, DSCOVR, ACE) måler solvinden 1,5 millioner km
# før den treffer jorda. Kp ventet fra solvinden (Newell mfl. 2008) brukes de nærmeste
# timene, men bare til å heve Kp: den offisielle prognosen tar med ting solvinden ved L1
# ikke viser ennå, som en CME som er på vei.
SW_L1_KM = 1.5e6
SW_RESPONSE_H = 0.5  # magnetosfæren og ionosfæren svarer omtrent en halvtime etter at plasmaet treffer
SW_HOLD_H = 1.0  # solvinden holder seg gjerne en stund; så lenge brukes den fullt ut
SW_TAU_H = 3.0  # deretter går Kp tilbake mot den offisielle prognosen
SW_MAX_AGE_H = 2.0  # eldre solvinddata brukes ikke
STORM_KP = (4.67, 5.67, 6.67, 7.67, 8.67)  # NOAA G1–G5 (Kp 5-, 6-, 7-, 8-, 9-)


def newell_coupling(v: float, by: float, bz: float) -> float:
    """dΦ/dt = v^(4/3) · B_T^(2/3) · sin^(8/3)(θ/2), der B_T = √(By² + Bz²) og θ = atan2(By, Bz)
    i GSM: feltet på tvers av jord–sol-linjen og retningen det peker (rett sør gir θ = 180°)."""
    theta = math.atan2(by, bz)
    return v ** (4 / 3) * math.hypot(by, bz) ** (2 / 3) * abs(math.sin(theta / 2)) ** (8 / 3)


def kp_from_solarwind(coupling: float, viscous: float) -> float:
    """Kp fra timemidler av Newell-koblingen og √n·v² (Newell mfl. 2008, JGR 113, A04218)."""
    return _clamp(0.05 + 2.244e-4 * coupling + 2.844e-6 * viscous, 0.0, 9.0)


def storm_level(kp: float) -> int:
    """NOAA G-skala: 0 = ingen storm, 1–5 = G1–G5."""
    return sum(1 for k in STORM_KP if kp >= k)


def solarwind_weight(sw: dict, t: datetime) -> float:
    """Hvor mye Kp fra solvinden teller ved tidspunktet t (0–1).

    Øker fra 0 ved måletidspunktet til 1 når plasmaet har nådd jorda og ionosfæren har
    svart, holder seg en time og klinger så av mot den offisielle prognosen."""
    ts = datetime.fromisoformat(sw["time"].replace("Z", "+00:00"))
    h = (t - ts).total_seconds() / 3600
    lead = sw["lead_min"] / 60 + SW_RESPONSE_H
    if h <= 0:
        return 0.0
    if h < lead:
        return h / lead
    if h < lead + SW_HOLD_H:
        return 1.0
    return math.exp(-(h - lead - SW_HOLD_H) / SW_TAU_H)


def kp_with_solarwind(kp_at: Callable[[datetime], float], sw: dict | None,
                      now: datetime) -> Callable[[datetime], float]:
    """Hever Kp de nærmeste timene når solvinden ved L1 varsler mer uro enn `kp_at`."""
    if not sw or sw.get("kp_pred") is None:
        return kp_at
    ts = datetime.fromisoformat(sw["time"].replace("Z", "+00:00"))
    if (now - ts).total_seconds() > SW_MAX_AGE_H * 3600:
        return kp_at
    pred = sw["kp_pred"]

    def at(t: datetime) -> float:
        base = kp_at(t)
        w = solarwind_weight(sw, t)
        if w <= 0 or pred <= base:
            return base
        return round(base + w * (pred - base), 2)
    return at


# ---------- CME på vei, fra NASA CCMC DONKI (WSA-ENLIL) ----------
# ENLIL gir ventet ankomst for sjokket ved jorda (typisk ±7 timer) og anslått Kp, døgn før
# solvinden ved L1 kan se det. Kp heves gradvis fra CME_ERR_H timer før ventet ankomst til
# ionosfæren har svart, holdes CME_HOLD_H timer og går så tilbake mot prognosen. Er sjokket
# målt ved jorda, brukes den faktiske tiden. Uteblir det mer enn CME_MISS_H timer etter
# ventet tid, regnes CME-en som bom. Som solvinden brukes den bare til å heve Kp.
CME_ERR_H = 7.0
CME_RESPONSE_H = 1.0
CME_HOLD_H = 9.0
CME_TAU_H = 6.0
CME_MISS_H = 12.0


def _utc(s: str) -> datetime:
    t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def cme_weight(a: dict, t: datetime, now: datetime) -> float:
    """Hvor mye Kp fra én CME-ankomst teller ved tidspunktet t (0–1)."""
    seen = a.get("observed")
    at = _utc(seen or a["eta"])
    if not seen and (now - at).total_seconds() > CME_MISS_H * 3600:
        return 0.0
    h = (t - at).total_seconds() / 3600
    lo = 0.0 if seen else -CME_ERR_H
    # Før sjokket er målt: sjansen for at ENLIL-treffet faktisk kommer (lært i calib_cme.php).
    p = 1.0 if seen else float(a.get("p", 1.0))
    if h <= lo:
        return 0.0
    if h < CME_RESPONSE_H:
        return p * (h - lo) / (CME_RESPONSE_H - lo)
    if h < CME_RESPONSE_H + CME_HOLD_H:
        return p
    return p * math.exp(-(h - CME_RESPONSE_H - CME_HOLD_H) / CME_TAU_H)


def kp_with_cme(kp_at: Callable[[datetime], float], cme: dict | None,
                now: datetime) -> Callable[[datetime], float]:
    """Hever Kp rundt ankomsten til CME-er som ENLIL venter treffer jorda."""
    arr = [a for a in (cme or {}).get("arrivals") or [] if a.get("kp") is not None and a.get("eta")]
    if not arr:
        return kp_at

    def at(t: datetime) -> float:
        base = kp_at(t)
        best = base
        for a in arr:
            w = cme_weight(a, t, now)
            if w > 0 and a["kp"] > base:
                best = max(best, base + w * (a["kp"] - base))
        return base if best == base else round(best, 2)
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


def absorption_rating(rating: int, loss: float, sc: dict | None, name: str) -> int:
    """Ratingen etter `loss` dB ekstra dempning. Med SNR fra VOACAP (`sc`, se voacap_path) trekkes tapet
    fra SNR og ratingen regnes på nytt mot grensene for modusen; trinn som er lagt til etterpå (gråsone,
    Es) beholdes, og ratingen blir aldri høyere. Ellers (160 m, 6 m, uten VOACAP) ett, to eller tre trinn
    ned ved 3, 6 og 10 dB. Slik stenger 12 dB ikke 80 m på 30 km der SNR har 30 dB å gå på."""
    s = sc["snr"].get(name) if sc else None
    if s is None:
        drop = 3 if loss >= 10 else 2 if loss >= 6 else 1 if loss >= 3 else 0
        return max(0, rating - drop)
    r0 = snr_rate(s, sc["levels"])
    return max(0, min(rating, snr_rate(s - loss, sc["levels"]) + max(0, rating - r0)))


def apply_absorption(pd: dict, k: float, passes: float) -> dict:
    """Trekker ned ratingen der ekstra dempning tar SNR under grensene (absorption_rating), og hever LUF."""
    sc = pd.pop("snr_cal", None)
    if k <= 0:
        return pd
    for b in BANDS:
        loss = passes * k / b.mhz ** 2
        old = pd["bands"][b.name]
        r = absorption_rating(old["rating"], loss, sc, b.name)
        if r != old["rating"]:
            pd["bands"][b.name] = {**old, "rating": r, "es": old["es"] and r > 0}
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
    station: dict | None = None,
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
    retningene står i `absorb` når dempningen er merkbar. `events["es"]` er Es-cellene fra spotter (`es.py`)
    og `events["es_sondes"]` ionosonder med foEs; sammen med klimatologien gir de
    sjansen for sporadisk E på 17–6 m for Europa-avstanden (`apply_es`).
    `measured` er avstandsklassene der `correction` bygger på ionosonder i nærheten;
    for dem i ANCHORED_PATHS festes VOACAP-MUF til målt foF2 den første timen,
    og festet klinger av mot tabellene med samme tidskonstant.
    VOACAP-tabellene har én verdi per UTC-time; mellom hele timer interpoleres de.
    I gråsonen (`grayline`) heves 160–40 m ett trinn for Europa og DX; steget får
    "grayline" med fase og solhøyde, og avstandene listen over bånd som ble hevet.
    `calibration` er kalibreringen mot WSPR over tid (se `calibration_offsets`).
    Med `trace` får hver avstand også "snr": VOACAP-SNR per bånd før kalibreringen.
    `station` er din stasjon fra `station_profile` (None er standardstasjonen). Med
    støymiljø regnes støyen for hvert steg (`station_at`), og steget får "noise_db".
    """
    start = start.astimezone(timezone.utc).replace(second=0, microsecond=0)
    start = start.replace(minute=start.minute - start.minute % step_minutes if step_minutes < 60 else 0)
    out = []
    anchor: dict[str, float] = {}
    ev = events or {}
    geo = absorption_geometry(lat, lon)
    ov = ovation_usable(ev.get("ovation"), start)
    es_pts = control_points(lat, lon, "eu")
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
        mx = nvis_muf_extra(calibration, lon, t) if voacap else {}
        st = station_at(station, lat, lon, t)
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
                pd = voacap_path(vp, 0, ratio, pd, offs.get(p.id), trace, st, nvis=p.id == "nvis", mx=mx)
                if p.id in anchor and decay >= ANCHOR_CLOSED_MIN:
                    for b in BANDS:
                        if b.mhz > pd["muf"] + (sum(nvis_extra(b.name, mx)) if p.id == "nvis" else 0.0):
                            pd["bands"][b.name] = {"rating": 0, "es": False}
                if p.id == "nvis":
                    # Hvor langt over MUF kort hold går, per bånd: [ekstra, σ] i MHz (lært eller fast).
                    pd["muf_extra"] = {b: [round(x[0], 2), round(x[1], 2)] for b, x in mx.items()}
            else:
                pd = apply_station_simple(pd, st)
            # Ekstra D-lagsdempning langs banen; merkbar dempning tar også bort gråsoneløftet.
            ks, parts = absorption_k(DLAYER_PASSES[p.id], geo[p.id], t, ahead, kp, ev, sub, w_ov)
            k = _median(ks)
            if gl and p.id in GRAYLINE_PATHS:
                pd = apply_grayline(pd, k >= ABSORB_REPORT_K)
            if p.id == "eu":
                pd = apply_es(pd, es_pts, t, ES_EU_KM, (lat, lon), ev)
            pd = apply_absorption(pd, k, 1.0)
            if max(ks) >= ABSORB_REPORT_K:
                peak = max(parts.values())
                pd["absorb"] = {"k": [round(x) for x in ks],
                                "cause": [c for c in ABSORB_CAUSES if parts[c] >= 0.3 * peak]}
            paths[p.id] = pd
        hour = {
            "time": t.isoformat().replace("+00:00", "Z"),
            "kp": kp,
            "fof2": round(raw.fof2 * correction_at(correction["nvis"] if isinstance(correction, dict) and "nvis" in correction
                                                     else correction, ahead, t), 2),
            "sun_cos": round(raw.sun_cos, 3),
            "grayline": gl,
            "paths": paths,
        }
        if st and "noise_db" in st:
            hour["noise_db"] = st["noise_db"]
        out.append(hour)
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
# Riometeret i Lycksele (`riometer.py`) måler dempningen rett opp ved 30 MHz. Modellens
# nordlys- og PCA-dempning nær stasjonen rettes mot målingen: full vekt der, mindre jo
# lenger unna i geomagnetisk bredde (RIO_SCALE_GM grader) og lengde (RIO_SCALE_MLON),
# siden nordlyset ligger i bånd langs ovalen. Rettingen klinger av med RIO_TAU_H timer
# fra målingen, og er målingen eldre enn RIO_MAX_AGE_H, brukes den ikke.
RIO_SCALE_GM = 2.0
RIO_SCALE_MLON = 15.0
RIO_TAU_H = 1.5
RIO_MAX_AGE_H = 3.0
RIO_RATIO = (0.2, 5.0)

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


def riometer_fix(events: dict, t: datetime, ahead: float, kp: float, sub_mlon: float, w_ov: float) -> dict | None:
    """Hvor mye modellens nordlys- og PCA-dempning ved riometeret bommer, til `riometer_apply`.

    Svarer med None når det ikke er noen brukbar måling. Ellers {"w": vekt i tid, "gm"/"mlon":
    stasjonens geomagnetiske koordinater, "obs": målt dempning ved 30 MHz uten modellens
    flaredempning, "mod": modellens nordlys + PCA der, "ratio": forholdet mellom dem}.
    """
    rio = events.get("riometer")
    if not rio or rio.get("a30") is None or not rio.get("time"):
        return None
    tr = datetime.fromisoformat(rio["time"].replace("Z", "+00:00"))
    age = (t - tr).total_seconds() / 3600
    # En prognose som starter lenger tilbake (tilbaketesting) får ikke målingen.
    if age > RIO_MAX_AGE_H + ahead or age < -1:
        return None
    w = math.exp(-max(0.0, age) / RIO_TAU_H)
    la, lo = float(rio["lat"]), float(rio["lon"])
    gm, ml = geomag_lat(la, lo), geomag_lon(la, lo)
    xray, protons, ov = events.get("xray"), events.get("protons"), events.get("ovation") if w_ov > 0 else None
    a = oval_a30(gm, mlt(ml, sub_mlon), kp)
    if ov:
        a = w_ov * OVATION_DB * max(0.0, ovation_at(ov, la, lo) - OVATION_MIN) + (1 - w_ov) * a
    mod = a + (dlayer_k(la, lo, t, ahead, kp, None, protons) / 900 if protons else 0.0)
    flare = dlayer_k(la, lo, t, ahead, kp, xray, None) / 900 if xray else 0.0
    obs = max(0.0, float(rio["a30"]) - flare)
    ratio = _clamp((obs + 0.1) / (mod + 0.1), *RIO_RATIO)
    return {"w": w, "gm": gm, "mlon": ml, "obs": obs, "mod": mod, "ratio": ratio}


def riometer_apply(fix: dict | None, gm: float, ml: float, a: float) -> float:
    """Nordlys + PCA (dB ved 30 MHz) i et D-lagspunkt, rettet mot riometeret (`riometer_fix`).

    Målte riometeret mer enn modellen, legges forskjellen til (eller ganges med forholdet om
    det gir mer); målte det mindre, ganges modellen ned. Vekten faller med avstanden fra
    stasjonen langs og på tvers av ovalen og med tiden siden målingen.
    """
    if not fix:
        return a
    dm = (ml - fix["mlon"] + 540) % 360 - 180
    ws = fix["w"] * math.exp(-0.5 * (((gm - fix["gm"]) / RIO_SCALE_GM) ** 2 + (dm / RIO_SCALE_MLON) ** 2))
    if ws < 0.01:
        return a
    if fix["obs"] >= fix["mod"]:
        target = max(a + fix["obs"] - fix["mod"], a * fix["ratio"])
    else:
        target = a * fix["ratio"]
    return a + ws * (target - a)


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


def absorption_k(passes: float, dirs: list, t: datetime, ahead: float, kp: float, events: dict,
                 sub_mlon: float, w_ov: float) -> tuple[list[float], dict]:
    """Ekstra D-lagsdempning langs banen i hver retning, som K i dB·MHz² for hele banen
    (en frekvens f mister K / f² dB). `passes` er hvor mange ganger strålen går gjennom
    D-laget i alt (`DLAYER_PASSES`). Svarer med (K per retning i AZ8-rekkefølge, eller
    én verdi gjentatt når `dirs` har én retning, og største bidrag fra hver årsak).
    """
    xray, protons, ov = events.get("xray"), events.get("protons"), events.get("ovation")
    ov = ov if w_ov > 0 else None
    fix = riometer_fix(events, t, ahead, kp, sub_mlon, w_ov)
    ks = []
    parts = {c: 0.0 for c in ABSORB_CAUSES}
    for pts in dirs:
        tot = {c: 0.0 for c in ABSORB_CAUSES}
        for la, lo, gm, ml, w in pts:
            if not xray and not protons and abs(gm) < AURORA_MIN_GM:
                continue
            if xray:
                tot["flare"] += w * dlayer_k(la, lo, t, ahead, kp, xray, None)
            pca = dlayer_k(la, lo, t, ahead, kp, None, protons) / 900 if protons else 0.0
            a = 0.0
            if abs(gm) >= AURORA_MIN_GM:
                a = oval_a30(gm, mlt(ml, sub_mlon), kp)
                if ov:
                    a = w_ov * OVATION_DB * max(0.0, ovation_at(ov, la, lo) - OVATION_MIN) + (1 - w_ov) * a
            if fix and abs(gm) >= AURORA_MIN_GM:
                # Riometeret retter nordlys og PCA sammen; det nye fordeles som før, og
                # er det helt nytt (modellen hadde null), regnes det som nordlys.
                b = riometer_apply(fix, gm, ml, a + pca)
                if a + pca > 0:
                    a, pca = a * b / (a + pca), pca * b / (a + pca)
                else:
                    a = b
            tot["pca"] += w * 900 * pca
            tot["aurora"] += w * 900 * a
        for c in ABSORB_CAUSES:
            parts[c] = max(parts[c], passes * tot[c])
        ks.append(passes * sum(tot.values()))
    if len(ks) == 1:
        ks = ks * len(AZ8)
    return ks, parts


def dlayer_offset_km(hop_km: float, h: float = 300.0, hd: float = 85.0) -> float:
    """Hvor langt fra hver ende av et hopp på `hop_km` strålen krysser D-laget (i høyde
    `hd`) med refleksjon i virtuell høyde `h`, med jordkrumning og minst 3° elevasjon."""
    r = 6371.0
    phi = hop_km / (2 * r)
    b = max(3 * RAD, math.atan((math.cos(phi) - r / (r + h)) / math.sin(phi)))
    th = math.acos(r * math.cos(b) / (r + hd)) - b
    return min(th * r, hop_km / 2)


def target_absorption_points(lat: float, lon: float, path: dict) -> list[tuple]:
    """D-lagspunktene mot målet (to per hopp), i samme form som `absorption_geometry`."""
    n, km = path["hops"], distance_km(lat, lon, path["lat"], path["lon"])
    hop = km / n
    off = dlayer_offset_km(hop)
    az = bearing(lat, lon, path["lat"], path["lon"])
    out = []
    for i in range(n):
        for d in (hop * i + off, hop * (i + 1) - off):
            la, lo = destination(lat, lon, az, d)
            out.append((la, lo, geomag_lat(la, lo), geomag_lon(la, lo), 1 / (2 * n)))
    return out


def _median(xs: list[float]) -> float:
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


# ---------- Justering mot faktiske spotter siste time ----------

# Celler fra `wsprnow.py` (WSPR) og `spots.py` (PSKReporter, Reverse Beacon
# Network og DX-cluster) inntil så langt fra stedet teller, mer jo nærmere.
WSPR_RADIUS_KM = 500.0
WSPR_SCALE_KM = 250.0
# Så mange stasjoner (vektet etter avstand og kilde) med spotter på en avstand
# før båndet regnes som åpent der.
WSPR_OPEN_MIN = 2.0
# Så mange aktive stasjoner (vektet) på båndet uten én eneste spot på en avstand
# før den avstanden regnes som stengt. Bare for Europa og DX: på nær-avstand er
# det for få mottakere til at stillhet betyr noe.
WSPR_ACTIVE_MIN = 4.0
WSPR_CLOSED_PATHS = ("eu", "dx")
# Justeringen gjelder fullt ut nå og klinger av mot modellen med denne tidskonstanten.
WSPR_TAU_H = 2.0
WSPR_MAX_AGE_H = 2.0
# Hvor mye én stasjon fra hver kilde teller. DX-cluster er spotter lagt inn av
# folk, som helst melder det sjeldne, så der teller hver stasjon halvt.
# Celler uten "src" er WSPR.
SPOT_WEIGHT = {"wspr": 1.0, "pskr": 1.0, "rbn": 1.0, "dxc": 0.5}


def spot_obs(snr: float | None, gain: float, levels) -> tuple[int | None, bool, bool]:
    """(obs, open, weak) for et bånd der spottene sier at det går.

    Spottene beviser bare at signalet kom fram med den styrken de ble hørt med.
    Holder ikke styrken (omregnet til din stasjon) kravet for «svakt» i modusen,
    for eksempel et svakt FT8-signal via tropo eller nordlys når du vil køre SSB,
    løfter de ikke ratingen: da er obs None, open False og weak True.
    Uten SNR (DX-cluster) er båndet bare åpent (obs None).
    """
    if snr is None:
        return None, True, False
    r = snr_rate(snr + gain, levels)
    if r < 1:
        return None, False, True
    return r, True, False


def wspr_nowcast(lat: float, lon: float, cells: list[dict], station: dict | None = None) -> dict:
    """Hva spottene rundt stedet sier om hvert bånd og hver avstand.

    Svarer med {avstand: {bånd: {"st", "act", "snr", "obs", "open", "src"}}}, der
    `obs` er den observerte ratingen (1–3 når båndet går og SNR er kjent, 0 når
    det er stille tross aktivitet) eller None når spottene ikke sier noe sikkert
    om styrken. `open` er sann når båndet går (også når bare DX-cluster uten SNR
    har sett det), og `src` er antall stasjoner med spotter per kilde.
    Med `station` (`station_profile`) regnes `obs` for din stasjon og modus;
    `snr` er fortsatt dB-Hz ved 100 W.
    """
    gain = station["db"] if station else 0.0
    levels = station["levels"] if station else SNR_LEVELS
    acc: dict[str, dict] = {}
    for c in cells:
        d = distance_km(lat, lon, c["lat"], c["lon"])
        if d > WSPR_RADIUS_KM:
            continue
        src = c.get("src", "wspr")
        w = SPOT_WEIGHT.get(src, 1.0) / (1 + (d / WSPR_SCALE_KM) ** 2)
        for p in PATHS:
            a = acc.setdefault(p.id, {}).setdefault(
                c["band"], {"st": 0.0, "act": 0.0, "raw": 0, "snr": 0.0, "sw": 0.0, "src": {}})
            a["act"] += w * c.get("act", 0)
            s = c.get(p.id)
            if s:
                a["st"] += w * s[0]
                a["raw"] += s[0]
                a["src"][src] = a["src"].get(src, 0) + s[0]
                if s[1] is not None:
                    a["sw"] += w * s[0]
                    a["snr"] += w * s[0] * s[1]
    out: dict[str, dict] = {}
    for pid, bands in acc.items():
        for band, a in bands.items():
            snr = a["snr"] / a["sw"] if a["sw"] > 0 else None
            obs = None
            is_open = a["st"] >= WSPR_OPEN_MIN
            weak = False
            if is_open:
                obs, is_open, weak = spot_obs(snr, gain, levels)
            elif pid in WSPR_CLOSED_PATHS and a["raw"] == 0 and a["act"] >= WSPR_ACTIVE_MIN:
                obs = 0
            o = {"st": round(a["st"], 2), "act": round(a["act"], 2),
                 "snr": None if snr is None else round(snr, 1), "obs": obs, "open": is_open, "src": a["src"]}
            if weak:
                o["weak"] = True
            out.setdefault(pid, {})[band] = o
    return out


spots_nowcast = wspr_nowcast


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
            m0 = hours[0]["paths"][pid]["bands"][band]["rating"]
            if o["obs"] is not None:
                delta = wspr_target(m0, o["obs"]) - m0
            elif o.get("open"):
                # Åpent, men uten kjent styrke (bare DX-cluster): i alle fall svakt.
                delta = max(1, m0) - m0
            else:
                continue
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
                    h["paths"][pid]["bands"][band] = {**old, "rating": r, "es": old["es"] and r > 0,
                                                      "wspr": r - old["rating"]}
    return hours


def merge_spots(sets: list) -> dict | None:
    """Slår sammen spotdata fra flere kilder (wspr.json, spots.json, live-henting).

    Hvert sett har "time" og "cells", og kan ha "links" (spotpar mellom to steder,
    se `target_spots`) og "link_srcs" (kildene settet har par fra, også når det
    ikke ble noen). Sett som er mer enn WSPR_MAX_AGE_H eldre enn det nyeste, tas
    ikke med. Tiden for det samlede settet er det eldste som er
    med, så justeringen ikke gjelder fullt ut lenger enn den eldste kilden tilsier.
    """
    sets = [s for s in sets if s and s.get("cells") is not None and s.get("time")]
    if not sets:
        return None
    ts = [datetime.fromisoformat(s["time"].replace("Z", "+00:00")) for s in sets]
    newest = max(ts)
    keep = [(t, s) for t, s in zip(ts, sets) if (newest - t).total_seconds() <= WSPR_MAX_AGE_H * 3600]
    oldest = min(t for t, _ in keep)
    return {"time": oldest.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "cells": [c for _, s in keep for c in s["cells"]],
            "links": [x for _, s in keep for x in s.get("links") or []],
            "link_srcs": sorted({x for _, s in keep for x in s.get("link_srcs") or []})}


# ---------- Prognose mot et valgt mål ----------

# Kortere enn dette er målet «nær», og prognosen er den samme som for nær-avstanden.
TARGET_NVIS_KM = 400.0
# Lengste hopp i F2-laget; lengre stier deles i like lange hopp.
TARGET_HOP_KM = 4000.0
# Stier opp til så lange reflekteres midtveis; lengre stier styres av to punkter
# så langt inn fra hver ende (CCIR-metoden VOACAP også bruker).
TARGET_CP_SINGLE_KM = 4000.0
TARGET_CP_END_KM = 2000.0
# MUF-faktor (MUF = foF2 × M) etter hopplengde, lineært mellom punktene. Samme
# verdier som avstandsklassene: nær 1,05, Europa (1300 km) 2,7 og DX 3,2.
TARGET_M = [(0.0, 1.05), (1300.0, 2.7), (3250.0, 3.2), (4000.0, 3.2)]
# Hvor mange ganger signalet går gjennom D-laget per hopp (skrått innfall).
TARGET_PASSES_PER_HOP = 3.0
# Sporadisk E kan bære ett hopp på denne avstanden.
TARGET_ES_KM = (500.0, 2500.0)
# Myke grenser mellom avstandsklassene: (nedre klasse, øvre klasse, fra km, til km). Inne i
# sonen regnes målet for begge klassene, og resultatet blandes med vekt som går lineært over
# sonen (`target_blend`, `blend_target`). Ellers hopper sjansen ved 400 og 2500 km: på 399 km
# var det kort hold (nær-avstandens rating), på 420 km Europa (VOACAP, Es og spotpar).
TARGET_BLEND_KM = (("nvis", "eu", 300.0, 500.0), ("eu", "dx", 2000.0, 3000.0))
# Es-sjansen tones ut mot lengste ett-hopps Es i stedet for å slå brått av: full til 2300 km,
# 0 over 2700 km. Den nedre sonen (400–600 km) brukes bare av kravet til spotpar
# (`target_spot_open_min`); Es-sjansen på kortere avstand følger av foEs og skråfaktoren
# (`es_climate`), så den trenger ingen nedre grense.
TARGET_ES_FADE_KM = ((400.0, 600.0), (2300.0, 2700.0))
# Myk overgang der antall hopp skifter (hver TARGET_HOP_KM): innenfor ± så mange km regnes målet
# med begge antallene hopp og blandes, som mellom klassene. Ellers hopper LUF, dempningen og
# punktene som styrer MUF brått ved 4000 km (ett hopp blir to).
TARGET_HOP_BLEND_KM = 400.0


def bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Retning (grader fra nord) langs storsirkelen fra punkt 1 mot punkt 2."""
    p1, p2, dl = lat1 * RAD, lat2 * RAD, (lon2 - lon1) * RAD
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.atan2(y, x) / RAD + 360) % 360


def _interp(table: list[tuple[float, float]], x: float) -> float:
    if x <= table[0][0]:
        return table[0][1]
    for (x0, y0), (x1, y1) in zip(table, table[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return table[-1][1]


def target_class(km: float) -> str:
    """Avstandsklassen som passer til en stilengde (for LUF, Es og dempning)."""
    return "nvis" if km < TARGET_NVIS_KM else "eu" if km <= 2500 else "dx"


def target_blend(km: float) -> list[dict]:
    """Variantene prognosen mot målet blandes av, med vekt: én med vekt 1 utenfor
    overgangssonene, ellers to med vekt som går lineært over sonen. I sonene i TARGET_BLEND_KM
    er det to avstandsklasser; ± TARGET_HOP_BLEND_KM rundt hver TARGET_HOP_KM er det samme
    klasse med to antall hopp ("hops")."""
    for a, b, lo, hi in TARGET_BLEND_KM:
        if lo < km < hi:
            w = round((km - lo) / (hi - lo), 3)
            return [{"class": a, "w": round(1 - w, 3)}, {"class": b, "w": w}]
    k = round(km / TARGET_HOP_KM)
    if k >= 1 and abs(km - k * TARGET_HOP_KM) < TARGET_HOP_BLEND_KM:
        w = round((km - (k * TARGET_HOP_KM - TARGET_HOP_BLEND_KM)) / (2 * TARGET_HOP_BLEND_KM), 3)
        cls = target_class(km)
        return [{"class": cls, "w": round(1 - w, 3), "hops": k}, {"class": cls, "w": w, "hops": k + 1}]
    return [{"class": target_class(km), "w": 1.0}]


def target_blend_main(blend: list[dict], path: dict) -> int:
    """Varianten som styrer resten av svaret: den med stiens egen klasse og antall hopp."""
    for i, v in enumerate(blend):
        if v["class"] == path["class"] and v.get("hops", path["hops"]) == path["hops"]:
            return i
    return 0


def target_es_fade(km: float) -> float:
    """Hvor mye av Es-sjansen som gjelder på en strekning (0–1): 1 opp til 2300 km, så ned til 0
    ved 2700 km (TARGET_ES_FADE_KM)."""
    b0, b1 = TARGET_ES_FADE_KM[1]
    return _clamp((b1 - km) / (b1 - b0), 0, 1)


def target_as_class(path: dict, cls: str, hops: int | None = None) -> dict:
    """Stien med en annen avstandsklasse, eller et annet antall hopp (for blandingen i
    overgangssonene). Med `hops` regnes hoppene, hopplengden, M-faktoren og punktene som styrer
    MUF på nytt fra starten av stien (ett punkt midtveis for ett hopp, ellers to inn fra endene)."""
    out = {**path, "class": cls}
    if hops is None or hops == path["hops"]:
        return out
    lat, lon = path["samples"][0]
    km, az = float(path["km"]), float(path["az"])
    hop = km / hops
    points = ([destination(lat, lon, az, km / 2)] if hops == 1
              else [destination(lat, lon, az, TARGET_CP_END_KM), destination(lat, lon, az, km - TARGET_CP_END_KM)])
    out.update(hops=hops, hop_km=round(hop), m=round(_interp(TARGET_M, hop), 3),
               points=[[round(a, 3), round(b, 3)] for a, b in points],
               hop_points=[[round(a, 3), round(b, 3)] for a, b in
                           (destination(lat, lon, az, hop * (i + 0.5)) for i in range(hops))])
    return out


TARGET_BLEND_BAND_KEYS = ("rating", "p", "p_open", "rel", "es_p", "gw_p")


def _blend_consistent(c: dict) -> None:
    """p og p_open blandes hver for seg, men ratingen avrundes: sørg for at de passer sammen igjen.
    For et åpent bånd kan sjansen for akkurat denne ratingen ikke være større enn sjansen for at
    båndet er åpent; for «Stengt» er den sjansen for at båndet er stengt."""
    if c.get("p") is None or c.get("p_open") is None:
        return
    c["p"] = min(c["p"], c["p_open"]) if c["rating"] > 0 else 100 - c["p_open"]


def blend_target(variants: list, main: int = 0) -> list:
    """Blander paths["target"] fra prognosene for hver klasse.

    `variants` er [(hours, w), ...] i samme rekkefølge som `target_blend`; resten av
    svaret tas fra variant nummer `main` (den med `target_class` for avstanden). MUF,
    LUF, SNR og tallene på båndene (rating, p, p_open, rel, es_p, gw_p) veies lineært, og
    heltallene avrundes. Es- og bakkebølgesjansen er 0 der en variant ikke har den, og "es"
    ("gw") er sann når varianter med minst halve vekten har Es (bakkebølge) og båndet er åpent.
    """
    hours = variants[main][0]
    if len(variants) == 1:
        return hours
    out = []
    for i, h in enumerate(hours):
        pds = [(v[0][i]["paths"]["target"], float(v[1])) for v in variants]
        pd = dict(h["paths"]["target"])
        for k in ("muf", "luf"):
            pd[k] = round(sum(w * x[k] for x, w in pds), 2)
        # MUF for hver variant (samme rekkefølge som target.blend): kort hold regner med et tillegg
        # over MUF som de lengre klassene ikke har, så den blandede MUF-en alene forklarer ikke båndene.
        pd["muf_variants"] = [round(x["muf"], 2) for x, _ in pds]
        if "snr" in pd:
            snr = dict(pd["snr"])
            for name in snr:
                vals = [x.get("snr", {}).get(name) for x, _ in pds]
                if None not in vals:
                    snr[name] = round(sum(w * v for (_, w), v in zip(pds, vals)), 1)
            pd["snr"] = snr
        bands = {}
        for b in BANDS:
            c = dict(pd["bands"][b.name])
            for k in TARGET_BLEND_BAND_KEYS:
                vals = [x["bands"][b.name].get(k) for x, _ in pds]
                if all(v is None for v in vals) or (k not in ("es_p", "gw_p") and None in vals):
                    continue
                c[k] = math.floor(sum(w * (v or 0) for (_, w), v in zip(pds, vals)) + 0.5)
            es_w = sum(w for x, w in pds if x["bands"][b.name].get("es"))
            c["es"] = es_w >= 0.5 and c["rating"] > 0
            gw_w = sum(w for x, w in pds if x["bands"][b.name].get("gw"))
            if gw_w >= 0.5 and c["rating"] > 0:
                c["gw"] = True
            else:
                c.pop("gw", None)
            _blend_consistent(c)
            bands[b.name] = c
        pd["bands"] = bands
        out.append({**h, "paths": {**h["paths"], "target": pd}})
    return out


def target_path(lat: float, lon: float, tlat: float, tlon: float) -> dict:
    """Geometrien mot målet: avstand, retning, hopp og punktene som styrer MUF.

    `points` er refleksjonspunktene som bestemmer MUF (ett midtveis på stier opp
    til 4000 km, ellers 2000 km inn fra hver ende), `hops` midtpunktet på hvert hopp
    og `samples` hele banen med høyst 500 km mellomrom (for kart og visning).
    Nordlys-, PCA- og flaredempningen regnes der strålen krysser D-laget, to steder
    per hopp (`target_absorption_points`).
    """
    km = distance_km(lat, lon, tlat, tlon)
    az = bearing(lat, lon, tlat, tlon)
    n = max(1, math.ceil(km / TARGET_HOP_KM))
    hop = km / n
    if km <= TARGET_CP_SINGLE_KM:
        points = [destination(lat, lon, az, km / 2)]
    else:
        points = [destination(lat, lon, az, TARGET_CP_END_KM), destination(lat, lon, az, km - TARGET_CP_END_KM)]
    hops = [destination(lat, lon, az, hop * (i + 0.5)) for i in range(n)]
    m = max(1, math.ceil(km / 500))
    samples = [destination(lat, lon, az, km * i / m) for i in range(m + 1)]
    return {"lat": tlat, "lon": tlon, "km": round(km), "az": round(az, 1), "hops": n,
            "hop_km": round(hop), "m": round(_interp(TARGET_M, hop), 3), "class": target_class(km),
            "points": [[round(a, 3), round(b, 3)] for a, b in points],
            "hop_points": [[round(a, 3), round(b, 3)] for a, b in hops],
            "samples": [[round(a, 3), round(b, 3)] for a, b in samples]}


def _target_corner(c: dict, az: float, km: float) -> dict:
    """VOACAP for retning `az` og avstand `km` fra ett rutepunkt (lineært i retning, log i avstand)."""
    def at_az(s: dict) -> dict:
        n = len(s["az"])
        x = (az % 360) / (360 / n)
        i = int(math.floor(x)) % n
        f = x - math.floor(x)
        j = (i + 1) % n
        return {"muf": [a + (b - a) * f for a, b in zip(s["muf"][i], s["muf"][j])],
                "snr": [[a + (b - a) * f for a, b in zip(ra, rb)] for ra, rb in zip(s["snr"][i], s["snr"][j])]}

    sets = c["sets"]
    if km <= sets[0]["km"]:
        # Kortere enn første avstand: lavere MUF (brattere hopp), samme SNR.
        v = at_az(sets[0])
        k = _interp(TARGET_M, km) / _interp(TARGET_M, sets[0]["km"])
        return {"muf": [x * k for x in v["muf"]], "snr": v["snr"]}
    if km >= sets[-1]["km"]:
        # Lengre enn siste avstand: samme MUF, mer spredningstap.
        v = at_az(sets[-1])
        loss = 20 * math.log10(km / sets[-1]["km"])
        return {"muf": v["muf"], "snr": [[x - loss for x in row] for row in v["snr"]]}
    k = next(k for k in range(1, len(sets)) if km <= sets[k]["km"])
    a, b = at_az(sets[k - 1]), at_az(sets[k])
    f = math.log(km / sets[k - 1]["km"]) / math.log(sets[k]["km"] / sets[k - 1]["km"])
    return _mix({"t": a}, {"t": b}, f)["t"]


def target_corners(lat: float, lon: float, lats: list[int], lons: list[int]) -> list[tuple[int, int]]:
    """De fire rutepunktene rundt stedet (færre ved kanten av rutenettet)."""
    lo, hi = lats[0], lats[-1]
    for la in lats:
        if la <= lat:
            lo = la
    for la in reversed(lats):
        if la >= lat:
            hi = la
    if lat < lats[0]:
        hi = lo
    if lat > lats[-1]:
        lo = hi
    step = lons[1] - lons[0]
    x = (lon - lons[0]) % 360
    i = int(math.floor(x / step)) % len(lons)
    j = (i + 1) % len(lons)
    out = []
    for la in ([lo] if lo == hi else [lo, hi]):
        out += [(la, lons[i]), (la, lons[j])]
    return out


def voacap_target(lat: float, lon: float, corners: list[dict], az: float, km: float) -> dict:
    """VOACAP-tabellen mot målet: {"muf": [24], "snr": [24][bånd]}.

    `corners` er retningsfilene (`voacap.target_file`) for rutepunktene rundt
    stedet, som `target_corners` gir dem. Hvert punkt leses av i retning og
    avstand, og så interpoleres det mellom punktene som i `voacap_at`.
    """
    vals = {(c["lat"], c["lon"]): _target_corner(c, az, km) for c in corners}
    lats = sorted({c["lat"] for c in corners})
    rows = []
    for la in lats:
        pts = sorted((c for c in corners if c["lat"] == la), key=lambda c: c["lon"])
        if len(pts) == 1:
            rows.append(vals[(la, pts[0]["lon"])])
            continue
        a, b = pts
        if (b["lon"] - a["lon"]) % 360 > 180:  # over datolinja: b ligger vest for a
            a, b = b, a
        step = (b["lon"] - a["lon"]) % 360
        f = ((lon - a["lon"]) % 360) / step
        rows.append(_mix({"t": vals[(la, a["lon"])]}, {"t": vals[(la, b["lon"])]}, _clamp(f, 0, 1))["t"])
    if len(rows) == 1:
        return rows[0]
    f = _clamp((lat - lats[0]) / (lats[1] - lats[0]), 0, 1)
    return _mix({"t": rows[0]}, {"t": rows[1]}, f)["t"]


def nowcast_target(lat: float, lon: float, now: datetime, stations: list[dict], sfi: float,
                   kp_at: Callable[[datetime], float], path: dict, tec: dict | None = None) -> dict:
    """Ionosondejustering regnet der signalet mot målet reflekteres."""
    pts = [tuple(p) for p in path["points"]]
    return nowcast(lat, lon, now, stations, sfi, kp_at, pts, NOWCAST_PRIOR, NOWCAST_KIND[path["class"]], tec)


def add_target(
    hours: list[dict],
    lat: float,
    lon: float,
    path: dict,
    sfi: float,
    kp_at: Callable[[datetime], float],
    correction: float | dict = 1.0,
    vtarget: dict | None = None,
    voacap_sfi: float | None = None,
    events: dict | None = None,
    calibration: dict | None = None,
    station: dict | None = None,
) -> list[dict]:
    """Legger prognosen mot målet inn som `paths["target"]` i hvert steg av `forecast`.

    `path` er fra `target_path`. Den enkle modellen regnes langs banen: MUF er
    den laveste av foF2 × M i punktene som styrer stien, LUF følger dagslyset der
    hoppene krysser D-laget. `correction` er
    foF2-faktoren (eller hele svaret) fra `nowcast_target`, og den går over i
    døgnprofilen som i `forecast` (`correction_at`). `calibration` er kalibreringen
    mot spotter; avstandsklassen stien ligner mest, bestemmer hvilken som brukes, og
    korreksjonen for strekningens lengde legges til (`calibration_target_offsets`).
    `vtarget` er VOACAP-tabellen fra `voacap_target`; bånd- og MUF-siden flyttes
    som for avstandsklassene, med foF2-forholdet i punktet som styrer MUF.
    Ekstra D-lagsdempning (nordlys med OVATION eller Kp, PCA, utbrudd) regnes der
    strålen krysser D-laget, som `absorption_k`; `absorb` har da `k` som ett tall. Er målet
    nærmere enn 400 km, er prognosen den samme som for nær-avstanden, med sporadisk E for
    akkurat den avstanden. Opp til GW_MAX_KM legges bakkebølgen på (`apply_groundwave`), over
    bakken i `path["ground"]` (GW_GROUNDS, standard middels tørr mark).
    `station` er din stasjon fra `station_profile`, som i `forecast`.
    """
    if not hours:
        return hours
    ev = events or {}
    ground = path.get("ground")
    if path["class"] == "nvis":
        # Samme rating som nær-avstanden, men MUF for akkurat denne strekningen (short_hop),
        # sporadisk E for akkurat denne avstanden og bakkebølgen.
        mid = tuple(path["points"][0])
        gm = geomag_lat(*mid)
        for h in hours:
            t = datetime.fromisoformat(h["time"].replace("Z", "+00:00"))
            nv = h["paths"]["nvis"]
            pd = {**short_hop(nv, path["km"], gm), "luf": nv["luf"],
                  "bands": {b: dict(v) for b, v in nv["bands"].items()}}
            if nv.get("absorb"):
                pd["absorb"] = {"k": nv["absorb"]["k"][0], "cause": list(nv["absorb"]["cause"])}
            pd = apply_es(pd, [mid], t, path["km"], mid, ev)
            pd = apply_groundwave(pd, path["km"], ground, lat, lon, t, station_at(station, lat, lon, t), calibration)
            h["paths"]["target"] = pd
        return hours
    p = next(x for x in PATHS if x.id == path["class"])
    t0 = datetime.fromisoformat(hours[0]["time"].replace("Z", "+00:00"))
    pts = [tuple(x) for x in path["points"]]
    hop_pts = [tuple(x) for x in path["hop_points"]]
    dpts = [target_absorption_points(lat, lon, path)]
    passes = TARGET_PASSES_PER_HOP * path["hops"]
    ov = ovation_usable(ev.get("ovation"), t0)
    for h in hours:
        t = datetime.fromisoformat(h["time"].replace("Z", "+00:00"))
        ahead = (t - t0).total_seconds() / 3600
        kp = kp_at(t)
        c = correction_at(correction, ahead, t)
        # MUF: punktet med lavest foF2 × M styrer.
        best = None
        for q in pts:
            fo = iono(q[0], q[1], t, sfi, kp).fof2 * c
            if best is None or fo < best[1]:
                best = (q, fo)
        floor = target_short_floor(path, h["paths"].get("nvis"))
        muf = short_floor_muf(best[1] * path["m"], floor)
        # Dempningen i D-laget skjer der strålen krysser det, to steder per hopp (ikke midt på
        # hoppet), så LUF ikke hopper når ett hopp blir to og midtpunktet flytter seg.
        absorption = max(iono(q[0], q[1], t, sfi, kp).absorption for q in dpts[0])
        luf = p.luf_base + p.luf_day * absorption
        # Ekstra D-lagsdempning (nordlys, PCA, utbrudd) der strålen krysser D-laget.
        ks, parts = absorption_k(passes, dpts, t, ahead, kp, ev, subsolar_mlon(t), ovation_weight(ov, t))
        k = ks[0]
        st = station_at(station, lat, lon, t)
        bands = {b.name: {"rating": rate(b.mhz, muf, luf), "es": False} for b in BANDS}
        pd = {"muf": round(muf, 2), "luf": round(luf, 2), "bands": bands}
        if vtarget:
            q = best[0]
            base = iono(q[0], q[1], t, sfi if voacap_sfi is None else voacap_sfi, 0).fof2
            offs = calibration_target_offsets(calibration, lat, lon, t, kp, p.id, path["km"])
            pd = voacap_path(voacap_hour(vtarget, t), 0, best[1] / base, pd, offs, station=st, floor=floor)
        else:
            pd = apply_station_simple(pd, st)
        ends = target_grayline(lat, lon, path["lat"], path["lon"], t)
        if ends:
            pd = apply_grayline(pd, k >= ABSORB_REPORT_K)
            pd["grayline_at"] = ends
        mid = hop_pts[0]
        es_fade = target_es_fade(path["km"]) if path["hops"] == 1 else 0.0
        if es_fade > 0:
            pd = apply_es(pd, [mid], t, path["km"], mid, ev, es_fade)
        pd = apply_absorption(pd, k, 1.0)
        if k >= ABSORB_REPORT_K:
            peak = max(parts.values())
            pd["absorb"] = {"k": round(k), "cause": [c for c in ABSORB_CAUSES if parts[c] >= 0.3 * peak]}
        pd = apply_groundwave(pd, path["km"], ground, lat, lon, t, st, calibration)
        h["paths"]["target"] = pd
    return hours


# ---------- Spotter mot målet ----------

# Spotpar (sender og mottaker) der én ende er nær stedet (som i `wspr_nowcast`)
# og den andre nær målet. Nær målet betyr innenfor en andel av stilengden, men
# minst og høyst så mange km: et par 900 km fra New York sier fortsatt mye om
# stien Oslo–New York, et par 900 km fra Roma sier lite om Oslo–Roma.
TARGET_SPOT_FAR = (0.15, 500.0, 1500.0)  # andel, minst km, høyst km
# Lengden på spotparet mot avstanden til målet: like vekt fra 0,6 til 1,15 ganger, så avtagende. MUF øker
# med avstanden, så et par på 1000 km på 20 m sier lite om 550 km (rimelighetssjekken 28. des.).
TARGET_SPOT_LEN = (0.6, 1.15, 0.25)


def target_spot_len_w(length: float, km: float) -> float:
    """Vekten på et spotpar på `length` km for et mål `km` km unna (TARGET_SPOT_LEN)."""
    if km <= 0:
        return 1.0
    r = length / km
    lo, hi, s = TARGET_SPOT_LEN
    if r > hi:
        return math.exp(-(((r - hi) / s) ** 2))
    if r < lo:
        return math.exp(-(((lo - r) / s) ** 2))
    return 1.0
# Så mange par (vektet etter avstand i begge ender og kilde) før stien regnes
# som åpen. Ett tydelig par holder: det er direkte bevis for akkurat denne stien.
TARGET_SPOT_OPEN_MIN = 1.0
# Under Es-avstanden (TARGET_ES_KM[0]) kreves like mye som på kort hold (WSPR_OPEN_MIN):
# der kan ett enkelt par være tropo, nordlys eller meteorer, ikke ionosfæren banen regnes på,
# og grensen mot kort hold ved 400 km skal ikke gi et sprang.
# Bare disse kildene kan si at stien er stille. WSPR-stasjoner sender og lytter
# i samme mønster over hele verden, så aktivitet i begge ender uten ett eneste par
# betyr noe. RBN-skimmere hører bare dem som kaller CQ, og to skimmere hører
# aldri hverandre, så der betyr stillhet ingenting.
TARGET_SILENT_SRCS = ("wspr",)


def target_spot_open_min(km: float) -> float:
    """Så mange vektede par som trengs før stien mot målet regnes som åpen: under
    Es-avstanden like mye som på kort hold, lineært over sonen der Es tones inn
    (TARGET_ES_FADE_KM[0]), så kravet ikke hopper ved 500 km."""
    a, b = TARGET_ES_FADE_KM[0]
    return WSPR_OPEN_MIN + (TARGET_SPOT_OPEN_MIN - WSPR_OPEN_MIN) * _clamp((km - a) / (b - a), 0, 1)


def target_spot_radius(km: float) -> float:
    """Hvor nær målet den andre enden av et spotpar må være."""
    return _clamp(TARGET_SPOT_FAR[0] * km, TARGET_SPOT_FAR[1], TARGET_SPOT_FAR[2])


# Vekten går mykt til null over den ytterste delen av radiusen rundt målet, i stedet for å stoppe brått på
# 0,2 ved kanten: ellers kom en klynge spotter med når målet flyttet seg 100 km, og sjansen hoppet fra
# 7 til 78 % mellom 900 og 1000 km.
TARGET_SPOT_EDGE = 0.3


def target_spot_end_w(d: float, r: float) -> float:
    """Vekten for enden av et spotpar (eller en aktiv rute) $d km fra målet, med radius r."""
    if d >= r:
        return 0.0
    x = _clamp((r - d) / (TARGET_SPOT_EDGE * r), 0.0, 1.0)
    return x * x * (3 - 2 * x) / (1 + (2 * d / r) ** 2)


def target_spots(lat: float, lon: float, path: dict, spots: dict | None, station: dict | None = None) -> dict:
    """Hva spottene mellom stedet og målet sier om hvert bånd mot målet.

    `path` er fra `target_path`, `spots` fra `merge_spots` (med "links": spotpar
    {"src", "band", "a": [lat, lon], "b": [lat, lon], "n": antall par, "snr"}).
    Et par teller når én ende er innenfor WSPR_RADIUS_KM fra stedet og den andre
    innenfor `target_spot_radius` fra målet, med vekt etter avstanden i begge ender.

    Svarer med {"target": {bånd: {"st", "act", "snr", "obs", "open", "src"}}} i samme
    form som `wspr_nowcast`, så `apply_wspr` kan flytte prognosen mot målet. Er
    målet så nært at det er nær-avstanden, er det spottene rundt stedet for den.
    """
    if not spots:
        return {}
    if path["class"] == "nvis":
        near = wspr_nowcast(lat, lon, spots.get("cells") or [], station).get("nvis")
        return {"target": near} if near else {}
    tlat, tlon = path["lat"], path["lon"]
    rt = target_spot_radius(path["km"])
    acc: dict[str, dict] = {}

    def slot(band: str) -> dict:
        return acc.setdefault(band, {"st": 0.0, "here": 0.0, "there": 0.0, "raw": 0, "snr": 0.0, "sw": 0.0, "src": {}})

    for x in spots.get("links") or []:
        for a, b in ((x["a"], x["b"]), (x["b"], x["a"])):
            d1 = distance_km(lat, lon, a[0], a[1])
            d2 = distance_km(tlat, tlon, b[0], b[1])
            if d1 > WSPR_RADIUS_KM or d2 > rt:
                continue
            src = x.get("src", "wspr")
            w = SPOT_WEIGHT.get(src, 1.0) / (1 + (d1 / WSPR_SCALE_KM) ** 2) * target_spot_end_w(d2, rt)
            w *= target_spot_len_w(distance_km(a[0], a[1], b[0], b[1]), path["km"])
            s = slot(x["band"])
            s["st"] += w * x["n"]
            s["raw"] += x["n"]
            s["src"][src] = s["src"].get(src, 0) + x["n"]
            if x.get("snr") is not None:
                s["sw"] += w * x["n"]
                s["snr"] += w * x["n"] * x["snr"]
            break  # samme par skal ikke telle to ganger
    silent = [x for x in spots.get("link_srcs") or [] if x in TARGET_SILENT_SRCS]
    for c in spots.get("cells") or []:
        src = c.get("src", "wspr")
        if src not in silent:
            continue
        sw = SPOT_WEIGHT.get(src, 1.0) * c.get("act", 0)
        d1 = distance_km(lat, lon, c["lat"], c["lon"])
        d2 = distance_km(tlat, tlon, c["lat"], c["lon"])
        if d1 <= WSPR_RADIUS_KM:
            slot(c["band"])["here"] += sw / (1 + (d1 / WSPR_SCALE_KM) ** 2)
        if d2 <= rt:
            slot(c["band"])["there"] += sw * target_spot_end_w(d2, rt)
    out: dict[str, dict] = {}
    for band, a in acc.items():
        snr = a["snr"] / a["sw"] if a["sw"] > 0 else None
        act = min(a["here"], a["there"])
        is_open = a["st"] >= target_spot_open_min(path["km"])
        obs = None
        weak = False
        if is_open:
            obs, is_open, weak = spot_obs(snr, station["db"] if station else 0.0,
                                          station["levels"] if station else SNR_LEVELS)
        elif a["raw"] == 0 and act >= WSPR_ACTIVE_MIN:
            obs = 0
        if a["raw"] == 0 and obs is None:
            continue
        out[band] = {"st": round(a["st"], 2), "act": round(act, 2), "snr": None if snr is None else round(snr, 1),
                     "obs": obs, "open": is_open, "src": a["src"]}
        if weak:
            out[band]["weak"] = True
    return {"target": out} if out else {}


def target_grayline(lat: float, lon: float, tlat: float, tlon: float, t: datetime) -> list[dict]:
    """Gråsone på stien mot målet: terminatoren passerer den ene enden mens den
    andre også er i mørke eller gråsone. Svarer med endene som ligger i gråsonen
    ({"end": "here"|"target", "phase", "elev"}), eller tom liste."""
    here, there = grayline(lat, lon, t), grayline(tlat, tlon, t)
    out = []
    if here and sun_elev(tlat, tlon, t) <= GRAYLINE_ELEV[1]:
        out.append({"end": "here", **here})
    if there and sun_elev(lat, lon, t) <= GRAYLINE_ELEV[1]:
        out.append({"end": "target", **there})
    return out


# ---------- Hvor sikker prognosen er ----------

# Hver rating får en sannsynlighetsfordeling over hva det faktisk blir (stengt,
# svakt, godt, meget godt). Fordelingen kommer fra historikken på serveren
# (frontend/api/v1/lib/confidence.php): prognoser lagret 0–24 timer før, sammenlignet
# med WSPR-spottene da timen kom. Den ligger i calibration.json under "conf" som
# p[avstand][bånd][ledetid][kp-klasse][rating] = [4 sannsynligheter]. Uten historikk
# (eller for tynn historikk) brukes startverdiene under, som er anslag.
CONF_LEADS = (0, 1, 3, 6, 12, 24)  # timer fram i tabellen; lenger fram brukes 24 t
# Sannsynligheten for at ratingen treffer nøyaktig: (nå, langt fram), per rating.
# Ytterpunktene (stengt og meget godt) treffer oftere enn midten.
CONF_PRIOR_HIT = ((0.70, 0.60), (0.50, 0.40), (0.55, 0.42), (0.65, 0.50))
CONF_PRIOR_TAU_H = 12.0
# Urolig geomagnetisk (Kp ≥ CALIB_KP_SPLIT): treffsikkerheten trekkes mot 25 % (ren gjetning).
CONF_STORM_FACTOR = 0.75
# Spotter rundt stedet nå: så sikker er ratingen spottene viser, og så mange stasjoner
# (vektet) gir full vekt. Vekten klinger av som WSPR-justeringen (WSPR_TAU_H).
CONF_SPOT_HIT = 0.8
CONF_SPOT_FULL_ST = 4.0
# Sporadisk E: sjansen for at båndet går er "es_p" (se `es_prob`); av den er så mye
# på akkurat den ratingen modellen gir, og resten på nabotrinnene.
CONF_ES_HIT = 0.7


def _peaked(center: int, hit: float) -> list[float]:
    """Fordeling med `hit` på `center` og resten på naboene, avtagende med avstanden i kvadrat."""
    w = [0.0 if k == center else 1 / (k - center) ** 2 for k in range(4)]
    s = sum(w)
    return [hit if k == center else (1 - hit) * w[k] / s for k in range(4)]


def confidence_prior(lead: float, kpc: int, rating: int) -> list[float]:
    """Startverdien før det finnes historikk: fordelingen for hva det faktisk blir."""
    h0, hinf = CONF_PRIOR_HIT[rating]
    hit = hinf + (h0 - hinf) * math.exp(-lead / CONF_PRIOR_TAU_H)
    if kpc:
        hit = 0.25 + (hit - 0.25) * CONF_STORM_FACTOR
    return _peaked(rating, hit)


def _lead_weights(leads: list | tuple, ahead: float) -> list[tuple[int, float]]:
    if ahead <= leads[0]:
        return [(0, 1.0)]
    for i in range(1, len(leads)):
        if ahead <= leads[i]:
            f = (ahead - leads[i - 1]) / (leads[i] - leads[i - 1])
            return [(i - 1, 1 - f), (i, f)]
    return [(len(leads) - 1, 1.0)]


def confidence_dist(calibration: dict | None, pid: str, band: str, ahead: float, kp: float, rating: int) -> list[float]:
    """Fordelingen [stengt, svakt, godt, meget godt] for en rating `ahead` timer fram."""
    conf = (calibration or {}).get("conf") or {}
    leads = conf.get("leads") or CONF_LEADS
    table = (conf.get("p") or {}).get(pid, {}).get(band)
    kpc = 1 if kp >= CALIB_KP_SPLIT else 0
    out = [0.0] * 4
    for i, w in _lead_weights(leads, ahead):
        d = table[i][kpc][rating] if table else confidence_prior(leads[i], kpc, rating)
        for k in range(4):
            out[k] += w * d[k]
    return out


def _pct(x: float) -> int:
    return int(math.floor(x * 100 + 0.5))


# Etterjustering av prosentene: calibration["recal"]["maps"][slag][avstand][ledetidsgruppe] =
# [[prosent ut av modellen, prosent det faktisk ble], ...], lært på serveren av hvor ofte
# prognosene slo til (frontend/api/v1/lib/verify.php). Ledetidsgruppe 0 er de første
# CONF_RECAL_NEAR_H timene (der spottene teller), 1 resten.
CONF_RECAL_NEAR_H = 3.0
# Fra versjon 2 er etterjusteringen også per bånd ("maps_band"[slag][avstand][bånd][gruppe]).
# Versjon 1 slo sammen alle bånd per avstand, så 20 m som alltid er stengt på kort hold dro ned
# 80 m som nesten alltid går; den brukes ikke lenger.
RECAL_VERSION = 2


def recal_pct(calibration: dict | None, kind: str, cls: str, ahead: float, x: int,
              band: str | None = None) -> int:
    """Prosenten `x` etterjustert med tabellen for `kind` ("open", "exact" eller "rel"),
    for båndet `band` hvis det har en egen tabell, ellers for avstanden."""
    rc = (calibration or {}).get("recal") or {}
    if (rc.get("version") or 1) < RECAL_VERSION:
        return x
    lg = 0 if ahead <= CONF_RECAL_NEAR_H else 1
    groups = (((rc.get("maps_band") or {}).get(kind) or {}).get(cls) or {}).get(band) if band else None
    knots = groups[lg] if groups else None
    if not knots:
        groups = ((rc.get("maps") or {}).get(kind) or {}).get(cls)
        knots = groups[lg] if groups else None
    if not knots:
        return x
    if x <= knots[0][0]:
        y = x + knots[0][1] - knots[0][0]
    elif x >= knots[-1][0]:
        y = x + knots[-1][1] - knots[-1][0]
    else:
        i = 1
        while knots[i][0] < x:
            i += 1
        (x0, y0), (x1, y1) = knots[i - 1], knots[i]
        y = y0 + (y1 - y0) * (x - x0) / (x1 - x0) if x1 > x0 else y1
    return int(math.floor(min(99.0, max(1.0, y)) + 0.5))


def apply_confidence(hours: list[dict], calibration: dict | None = None, obs: dict | None = None,
                     obs_time: datetime | None = None, target_class: str | None = None) -> list[dict]:
    """Legger på hvor sikker hver rating er: "p" (sannsynlighet i % for at det blir
    akkurat det ratingen sier) og "p_open" (sannsynlighet i % for at båndet går i det
    hele tatt, svakt eller bedre).

    Fordelingen kommer fra historikken i `calibration["conf"]` (eller startverdiene).
    `obs` er spottene rundt stedet nå (`wspr_nowcast`, og for målet `target_spots` under
    nøkkelen "target") fra `obs_time`: der de sier noe om et bånd, trekkes fordelingen
    mot det de viser, mest de første timene. For 40–6 m er sjansen for sporadisk E
    ("es_p") med: bånd som bare går via Es, går med den sannsynligheten. `target_class` er avstandsklassen for målet (fra
    `target_path`), som bestemmer hvilken historikk paths["target"] bruker.
    Kjøres til slutt, etter `apply_wspr`.
    """
    if not hours:
        return hours
    t0 = datetime.fromisoformat(hours[0]["time"].replace("Z", "+00:00"))
    for h in hours:
        t = datetime.fromisoformat(h["time"].replace("Z", "+00:00"))
        ahead = (t - t0).total_seconds() / 3600
        for pid, pd in h["paths"].items():
            cls = target_class if pid == "target" else pid
            if cls is None:
                continue
            po = (obs or {}).get(pid)
            for b in BANDS:
                c = pd["bands"][b.name]
                r = c["rating"]
                pes = c["es_p"] / 100 if c.get("es_p") is not None else None
                if c.get("gw") and c.get("gw_p") is not None:
                    # Hevet av bakkebølgen: den går med sannsynligheten for at SNR når kravet.
                    pes = c["gw_p"] / 100
                if (c["es"] or c.get("gw")) and r > 0 and pes is not None:
                    d = [1 - pes] + [0.0] * 3
                    d[r] = pes * CONF_ES_HIT
                    rest = [k for k in (r - 1, r + 1) if 1 <= k <= 3]
                    for k in rest:
                        d[k] = pes * (1 - CONF_ES_HIT) / len(rest)
                else:
                    d = confidence_dist(calibration, cls, b.name, ahead, h["kp"], r)
                    if r == 0 and (pes or c.get("gw_p")):
                        # Stengt for F2, men Es eller bakkebølgen kan åpne det.
                        alt = 1 - (1 - (pes or 0.0)) * (1 - (c.get("gw_p") or 0) / 100)
                        d[1] += d[0] * alt
                        d[0] *= 1 - alt
                o = (po or {}).get(b.name)
                if o and obs_time is not None and (o["obs"] is not None or o.get("open")):
                    age = max(0.0, (t - obs_time).total_seconds() / 3600)
                    # Stille tross aktivitet: halvparten av de aktive stasjonene teller.
                    n = o["act"] / 2 if o["obs"] == 0 else o["st"]
                    w = min(1.0, n / CONF_SPOT_FULL_ST) * math.exp(-age / WSPR_TAU_H)
                    sd = _peaked(o["obs"] if o["obs"] is not None else max(1, r), CONF_SPOT_HIT)
                    d = [(1 - w) * x + w * y for x, y in zip(d, sd)]
                # Til slutt etterjusteringen mot det som faktisk skjedde (tom tabell: uendret).
                open0 = _pct(1 - d[0])
                p_open = recal_pct(calibration, "open", cls, ahead, open0, b.name)
                if r == 0:
                    c["p"] = _pct(d[0]) if p_open == open0 else 100 - p_open
                else:
                    c["p"] = min(p_open, recal_pct(calibration, "exact", cls, ahead, _pct(d[r]), b.name))
                c["p_open"] = p_open
    return hours
