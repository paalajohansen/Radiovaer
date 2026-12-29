"""Riometeret i Lycksele (IRF, Institutet för rymdfysik): målt D-lagsdempning i sanntid.

Et riometer lytter på kosmisk radiostøy (her 38,2 MHz) rett opp. Når nordlyselektroner
eller solprotoner gjør D-laget tettere, svekkes støyen, og forholdet mot det samme
klokkeslettet en stille dag er dempningen i dB. Det er den samme dempningen modellen ellers
anslår fra Kp og OVATION (nordlys) og protonfluksen (PCA), så modellen bruker målingen til
å rette sitt eget anslag nær Lycksele de nærmeste timene (se `model.riometer_fix`).

IRF legger ut dagens målinger som tekst, én linje per sekund: «YYYYMMDDhhmmss volt»
(UTC). Tidligere døgn ligger på samme form under `digital-www-lyc-volt?YYYY/MM/DD`.
Dataene er CC BY 4.0 (IRF, Kiruna Geophysical Observatory).

Fra volt til dB:
1. Hvert døgn gjøres om til medianer over 10 minutter (144 per døgn). Medianene for de siste
   15 døgnene lagres i `riometer_history.json`, så hver time henter vi bare dagens fil (og
   gårsdagens hvis den ikke var hentet ferdig, og noen få manglende døgn).
2. «Stille dag»-kurven (QDC) lages omtrent som IRF beskriver (riographs/qd_algorithm.html):
   verdiene fra de siste 14 døgnene sorteres i 10-minuttersbinger etter stjernetid (den
   kosmiske støyen følger himmelen, ikke sola) og den største kastes (forstyrrelser). IRF tar
   snittet av de to neste, men i Lycksele varierer det rolige nivået rundt ±8 % fra døgn til
   døgn (målt desember 2026), så de to høyeste dagene ga en kurve rundt 0,5 dB over et vanlig
   rolig døgn. Vi bruker i stedet øvre kvartil (QDC_QUANTILE) av resten.
3. Dempningen er 10·log10(QDC / U). Riometeret gir en spenning som følger støyeffekten, så
   forholdet mellom spenningene er forholdet mellom effektene. Negative verdier (radioutbrudd
   fra sola, forstyrrelser) settes til 0.
4. Det rolige nivået siste døgn (`baseline_db`, 20-persentilen av dempningen, høyst
   RIO_BASELINE_MAX) og litt til for støy (RIO_FLOOR_DB, minst 0,25 dB i alt) trekkes fra
   før modellen bruker tallet. Dempningen regnes så om til 30 MHz med f⁻²:
   A30 = (A38 − gulv) · (38,2 / 30)². Ved 80 m er 0,4 dB ved 30 MHz nærmere 30 dB, så et
   lite fast avvik her ville stengt de lave båndene rundt Lycksele.
"""

from __future__ import annotations

import math
import statistics
import time
from datetime import date, datetime, timedelta, timezone

import httpx

BASE = "https://www2.irf.se/rio-bin"
TODAY_URL = f"{BASE}/digital-www-lyc-today-volt"
DAY_URL = BASE + "/digital-www-lyc-volt?{d:%Y/%m/%d}"
STATION = {"name": "Lycksele", "lat": 64.61, "lon": 18.75, "mhz": 38.2}
SOURCE = "IRF Lycksele riometer (CC BY 4.0)"

BIN_S = 600                # 10 minutter
BINS_PER_DAY = 86400 // BIN_S
MIN_SAMPLES = 120          # så mange sekunder i en 10-minuttersbinge før medianen teller
KEEP_DAYS = 15             # medianer som lagres
QDC_DAYS = 14              # døgn i stille dag-kurven
QDC_MIN_DAYS = 7           # færre døgn enn dette: ingen dempning ennå
QDC_MIN_VALUES = 4         # verdier i en stjernetidsbinge før den teller
BACKFILL_PER_RUN = 4       # manglende eldre døgn som hentes per time
FETCH_BUDGET_S = 90.0      # brukt så lang tid, hentes ikke flere døgn denne timen (timesjobben skal bli ferdig)
QDC_QUANTILE = 0.75        # øvre kvartil av verdiene i en stjernetidsbinge (etter at den største er kastet)
RIO_FLOOR_DB = 0.15        # støy rundt det rolige nivået; trekkes fra sammen med baseline_db
RIO_FLOOR_MIN_DB = 0.25    # gulvet er aldri lavere enn dette
RIO_BASELINE_HOURS = 24    # det rolige nivået regnes over så mange timer (det rolige nivået flytter seg fra døgn til døgn)
RIO_BASELINE_Q = 0.2       # … som denne persentilen av dempningen
RIO_BASELINE_MAX = 0.6     # og aldri over dette (lange protonhendelser skal ikke spises opp)
SIDEREAL_DAY_S = 86164.0905
SERIES_HOURS = 24


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_lines(lines) -> dict[int, float]:
    """10-minuttersmedianer fra linjene «YYYYMMDDhhmmss volt»: {binge-start (unix s): volt}.
    Linjer som ikke kan leses, NaN og ikke-positive spenninger hoppes over."""
    acc: dict[int, list[float]] = {}
    for ln in lines:
        parts = ln.split()
        if len(parts) < 2 or len(parts[0]) != 14 or not parts[0].isdigit():
            continue
        try:
            v = float(parts[1])
            t = datetime.strptime(parts[0], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
        if not math.isfinite(v) or v <= 0:
            continue
        acc.setdefault(int(t) // BIN_S * BIN_S, []).append(v)
    return {b: round(statistics.median(vs), 5) for b, vs in acc.items() if len(vs) >= MIN_SAMPLES}


def fetch_lines(url: str, client: httpx.Client) -> dict[int, float]:
    """Henter en dagsfil (rundt 2 MB) linje for linje, så minnet holdes lavt."""
    with client.stream("GET", url) as r:
        r.raise_for_status()
        return parse_lines(r.iter_lines())


def lst_bin(t: float, lon: float = STATION["lon"]) -> int:
    """Hvilken 10-minuttersbinge i stjernedøgnet (lokal stjernetid ved `lon`) tidspunktet hører til."""
    d = t / 86400 - 10957.5  # døgn siden J2000
    gmst_h = (18.697374558 + 24.06570982441908 * d) % 24
    lst_s = ((gmst_h + lon / 15) % 24) * 3600 * SIDEREAL_DAY_S / 86400
    return int(lst_s // BIN_S) % int(math.ceil(SIDEREAL_DAY_S / BIN_S))


def quiet_day_curve(bins: dict[int, float], now: float) -> tuple[dict[int, float], int]:
    """Stille dag-kurven per stjernetidsbinge fra de siste QDC_DAYS døgnene, og hvor mange døgn
    som hadde data. Største verdi kastes, og øvre kvartil av resten brukes."""
    since = now - QDC_DAYS * 86400
    by: dict[int, list[float]] = {}
    days = set()
    for b, v in bins.items():
        if since <= b < now:
            by.setdefault(lst_bin(b + BIN_S / 2), []).append(v)
            days.add(b // 86400)
    qdc = {}
    for k, vs in by.items():
        if len(vs) >= QDC_MIN_VALUES:
            qdc[k] = _quantile(sorted(vs)[:-1], QDC_QUANTILE)
    return qdc, len(days)


def _quantile(xs: list[float], q: float) -> float:
    """Persentil `q` (0–1) av sorterte verdier, lineært mellom nabopunkter."""
    if not xs:
        raise ValueError("ingen verdier")
    x = q * (len(xs) - 1)
    i = int(math.floor(x))
    return xs[i] if i + 1 >= len(xs) else xs[i] + (x - i) * (xs[i + 1] - xs[i])


def _qdc_at(qdc: dict[int, float], k: int) -> float | None:
    """Kurven i binge `k`, eller snittet av nærmeste naboer innen tre binger hvis den mangler."""
    if k in qdc:
        return qdc[k]
    n = int(math.ceil(SIDEREAL_DAY_S / BIN_S))
    for d in (1, 2, 3):
        vs = [qdc[j] for j in ((k - d) % n, (k + d) % n) if j in qdc]
        if vs:
            return sum(vs) / len(vs)
    return None


def absorption_db(volt: float, quiet: float) -> float:
    """Dempning i dB ved riometerets frekvens; aldri negativ."""
    return max(0.0, 10 * math.log10(quiet / volt))


def floor_db(baseline: float) -> float:
    """Det som trekkes fra før modellen bruker tallet: rolig nivå pluss støy."""
    return max(RIO_FLOOR_MIN_DB, baseline + RIO_FLOOR_DB)


def to_30mhz(a_db: float, baseline: float = 0.0, mhz: float = STATION["mhz"]) -> float:
    """Dempning ved 30 MHz etter at det rolige nivået og støyen (`floor_db`) er trukket fra."""
    return max(0.0, a_db - floor_db(baseline)) * (mhz / 30.0) ** 2


def build(hist: dict, now: datetime) -> dict:
    """riometer.json: siste dempning og siste døgn, ut fra medianene i historikken."""
    bins = {int(k): v for k, v in hist.get("bins", {}).items()}
    ts = now.timestamp()
    qdc, ndays = quiet_day_curve(bins, ts)
    out = {**{k: STATION[k] for k in ("name", "lat", "lon", "mhz")}, "source": SOURCE,
           "fetched_at": _iso(ts), "qdc_days": ndays, "time": None, "a_db": None, "a30": None, "series": []}
    if ndays < QDC_MIN_DAYS:
        out["status"] = f"bygger stille dag-kurven ({ndays} av {QDC_MIN_DAYS} døgn)"
        return out
    series, recent = [], []
    for b in sorted(bins):
        if b < ts - RIO_BASELINE_HOURS * 3600:
            continue
        q = _qdc_at(qdc, lst_bin(b + BIN_S / 2))
        if q:
            a = absorption_db(bins[b], q)
            recent.append(a)
            if b >= ts - SERIES_HOURS * 3600:
                series.append([_iso(b + BIN_S), round(a, 2)])
    out["series"] = series
    if series:
        base = min(RIO_BASELINE_MAX, _quantile(sorted(recent), RIO_BASELINE_Q))
        t, a = series[-1]
        out.update({"time": t, "a_db": a, "baseline_db": round(base, 2), "floor_db": round(floor_db(base), 2),
                    "a30": round(to_30mhz(a, base), 2), "status": "ok"})
    else:
        out["status"] = "ingen ferske målinger"
    return out


def update_history(prev: dict | None, now: datetime, client: httpx.Client | None = None) -> tuple[dict, list[str]]:
    """Henter dagens fil, gårsdagens hvis den ikke er ferdig hentet, og opptil BACKFILL_PER_RUN
    manglende døgn bakover. Svarer med ny historikk og feilmeldingene underveis."""
    hist = {"bins": dict((prev or {}).get("bins", {})), "done": list((prev or {}).get("done", []))}
    errors: list[str] = []
    today = now.astimezone(timezone.utc).date()
    oldest = today - timedelta(days=KEEP_DAYS - 1)
    done = {d for d in hist["done"] if d >= oldest.isoformat()}
    have_days = {datetime.fromtimestamp(int(b), timezone.utc).date().isoformat() for b in hist["bins"]}
    wanted: list[tuple[date, str]] = [(today, TODAY_URL)]
    yesterday = today - timedelta(days=1)
    # Gårsdagen først (den fikk ikke sin siste time), deretter de nyeste manglende døgnene.
    if yesterday.isoformat() not in done:
        wanted.append((yesterday, DAY_URL.format(d=yesterday)))
    back = [today - timedelta(days=i) for i in range(2, KEEP_DAYS)]
    back = [d for d in back if d.isoformat() not in done and d.isoformat() not in have_days]
    wanted += [(d, DAY_URL.format(d=d)) for d in back[:BACKFILL_PER_RUN]]
    own = client is None
    client = client or httpx.Client(timeout=45, follow_redirects=True, headers={"User-Agent": "radiovaer"})
    t0 = time.monotonic()
    try:
        for d, url in wanted:
            if time.monotonic() - t0 > FETCH_BUDGET_S:
                errors.append(f"riometer: brukte over {FETCH_BUDGET_S:.0f} s, resten hentes neste time")
                break
            try:
                got = fetch_lines(url, client)
            except Exception as e:  # noqa: BLE001 - neste time prøver vi igjen
                errors.append(f"riometer {d}: {e}")
                continue
            hist["bins"].update({str(b): v for b, v in got.items()})
            if d < today:
                done.add(d.isoformat())
    finally:
        if own:
            client.close()
    cut = datetime(oldest.year, oldest.month, oldest.day, tzinfo=timezone.utc).timestamp()
    hist["bins"] = {k: v for k, v in sorted(hist["bins"].items(), key=lambda kv: int(kv[0])) if int(k) >= cut}
    hist["done"] = sorted(done)
    return hist, errors


def summary(r: dict) -> str:
    if r.get("a_db") is None:
        return f"{r.get('status')}, {r['qdc_days']} døgn"
    return f"{r['a_db']} dB ved {r['mhz']} MHz ({r['a30']} dB ved 30 MHz) {r['time']}, kurve av {r['qdc_days']} døgn"
