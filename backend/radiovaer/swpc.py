"""Henter romværindekser fra NOAA SWPC og cacher dem i minnet."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import httpx

BASE = "https://services.swpc.noaa.gov"
F107_URL = f"{BASE}/json/f107_cm_flux.json"
KP_URL = f"{BASE}/products/noaa-planetary-k-index.json"
KP_FORECAST_URL = f"{BASE}/products/noaa-planetary-k-index-forecast.json"

CACHE_SECONDS = 15 * 60
FALLBACK_SFI = 140.0
FALLBACK_KP = 2.0


@dataclass
class Indices:
    sfi: float
    sfi_time: str | None
    kp_now: float
    # (start på 3-timersblokk, kp, observert?) sortert på tid
    kp_series: list[tuple[datetime, float, bool]] = field(default_factory=list)
    source: str = "swpc"
    fetched_at: str = ""
    errors: list[str] = field(default_factory=list)
    # ap per 3-timersblokk (NOAAs a_running der den finnes, ellers regnet fra Kp)
    ap_by_time: dict = field(default_factory=dict)
    a_index: dict | None = None

    def kp_at(self, t: datetime) -> float:
        """Kp for blokka som inneholder t, ellers siste kjente verdi."""
        val = self.kp_now
        for start, kp, _ in self.kp_series:
            if start <= t:
                val = kp
            else:
                break
        return val

    def to_json(self) -> dict:
        return {
            "sfi": self.sfi,
            "sfi_time": self.sfi_time,
            "kp_now": self.kp_now,
            "kp_series": [
                {"time": s.isoformat().replace("+00:00", "Z"), "kp": kp, "observed": obs,
                 "ap": self.ap_by_time.get(s, kp_to_ap(kp))}
                for s, kp, obs in self.kp_series
            ],
            "a_index": self.a_index,
            "source": self.source,
            "fetched_at": self.fetched_at,
            "errors": self.errors,
        }


def _parse_time(s: str) -> datetime:
    s = s.strip().replace(" ", "T").rstrip("Z")
    dt = datetime.fromisoformat(s)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _rows(data: list) -> list[dict]:
    """SWPC leverer både lister med header-rad og lister med objekter."""
    if not data:
        return []
    if isinstance(data[0], list):
        header = [str(h).lower() for h in data[0]]
        return [dict(zip(header, row)) for row in data[1:]]
    return [{str(k).lower(): v for k, v in row.items()} for row in data]


def parse_f107(data: list) -> tuple[float, str] | None:
    rows = [r for r in _rows(data) if r.get("flux") not in (None, "")]
    if not rows:
        return None
    rows.sort(key=lambda r: r.get("time_tag", ""))
    last = rows[-1]
    return float(last["flux"]), str(last.get("time_tag"))


def parse_kp(data: list, observed_default: bool) -> list[tuple[datetime, float, bool]]:
    out = []
    for r in _rows(data):
        kp = r.get("kp", r.get("kp_index", r.get("estimated_kp")))
        if kp in (None, ""):
            continue
        obs = r.get("observed")
        is_obs = observed_default if obs is None else str(obs).lower() in ("observed", "estimated", "true")
        out.append((_parse_time(str(r["time_tag"])), float(kp), is_obs))
    return sorted(out, key=lambda x: x[0])


# Kp i tredjedeler (0o, 0+, 1-, 1o, …, 9o) til ap i nT, standardtabellen.
AP_TABLE = (0, 2, 3, 4, 5, 6, 7, 9, 12, 15, 18, 22, 27, 32, 39, 48, 56, 67, 80, 94,
            111, 132, 154, 179, 207, 236, 300, 400)


def kp_to_ap(kp: float) -> int:
    return AP_TABLE[max(0, min(len(AP_TABLE) - 1, round(float(kp) * 3)))]


def parse_ap(data: list) -> dict:
    """ap per blokk fra NOAAs a_running-kolonne (tom hvis den mangler)."""
    out = {}
    for r in _rows(data):
        a = r.get("a_running", r.get("ap"))
        if a in (None, "") or r.get("time_tag") in (None, ""):
            continue
        try:
            out[_parse_time(str(r["time_tag"]))] = round(float(a))
        except ValueError:
            continue
    return out


def a_index(series: list, ap_by_time: dict, now: datetime) -> dict:
    """Daglig A-indeks (snittet av de åtte ap-verdiene i et UTC-døgn).

    Gir hele døgn i serien, med i dag så langt (blokker som har startet). Døgn i
    framtiden og resten av i dag regnes fra NOAAs Kp-prognose."""
    days: dict = {}
    for start, kp, obs in series:
        d = days.setdefault(start.date(), {"aps": [], "observed": 0, "started": []})
        ap = ap_by_time.get(start, kp_to_ap(kp))
        d["aps"].append(ap)
        d["observed"] += 1 if obs else 0
        if start <= now:
            d["started"].append(ap)
    today = now.date()
    out_days = []
    for date in sorted(days):
        d = days[date]
        if len(d["aps"]) < 8 and date != today:
            continue  # halve døgn i kanten av serien
        out_days.append({
            "date": date.isoformat(),
            "a": round(sum(d["aps"]) / len(d["aps"])),
            "blocks": len(d["aps"]),
            "observed": d["observed"],
        })
    by = {x["date"]: x for x in out_days}
    t = days.get(today)
    yday = by.get((today - timedelta(days=1)).isoformat())
    tmw = by.get((today + timedelta(days=1)).isoformat())
    return {
        "yesterday": yday["a"] if yday else None,
        "today": round(sum(t["started"]) / len(t["started"])) if t and t["started"] else None,
        "today_blocks": len(t["started"]) if t else 0,
        "today_expected": by[today.isoformat()]["a"] if today.isoformat() in by else None,
        "tomorrow": tmw["a"] if tmw else None,
        "days": out_days,
    }


def merge_kp(observed: list, forecast: list) -> list[tuple[datetime, float, bool]]:
    by_time: dict[datetime, tuple[datetime, float, bool]] = {}
    for row in forecast:
        by_time[row[0]] = row
    for row in observed:  # observerte verdier vinner over prognose
        by_time[row[0]] = row
    return sorted(by_time.values(), key=lambda x: x[0])


class SwpcClient:
    def __init__(self, client: httpx.Client | None = None, cache_seconds: int = CACHE_SECONDS):
        self._client = client or httpx.Client(timeout=15, headers={"User-Agent": "radiovaer/0.1"})
        self._cache: Indices | None = None
        self._cache_at = 0.0
        self.cache_seconds = cache_seconds

    def _get(self, url: str):
        r = self._client.get(url)
        r.raise_for_status()
        return r.json()

    def fetch(self) -> Indices:
        errors: list[str] = []
        sfi, sfi_time = FALLBACK_SFI, None
        observed: list = []
        fc: list = []
        ap_by_time: dict = {}
        try:
            parsed = parse_f107(self._get(F107_URL))
            if parsed:
                sfi, sfi_time = parsed
        except Exception as e:  # noqa: BLE001 - én kilde som feiler skal ikke velte resten
            errors.append(f"f107: {e}")
        try:
            kp_data = self._get(KP_URL)
            observed = parse_kp(kp_data, observed_default=True)
            ap_by_time = parse_ap(kp_data)
        except Exception as e:  # noqa: BLE001
            errors.append(f"kp: {e}")
        try:
            fc = parse_kp(self._get(KP_FORECAST_URL), observed_default=False)
        except Exception as e:  # noqa: BLE001
            errors.append(f"kp-prognose: {e}")

        series = merge_kp(observed, fc)
        now = datetime.now(timezone.utc)
        kp_now = FALLBACK_KP
        for start, kp, _ in series:
            if start <= now:
                kp_now = kp
        source = "swpc" if not errors else ("reserve" if len(errors) == 3 else "delvis")
        return Indices(
            sfi=sfi, sfi_time=sfi_time, kp_now=kp_now, kp_series=series, source=source,
            fetched_at=now.isoformat().replace("+00:00", "Z"), errors=errors,
            ap_by_time=ap_by_time, a_index=a_index(series, ap_by_time, now) if series else None,
        )

    def get(self) -> Indices:
        # Prøv igjen raskere når NOAA ikke svarte helt.
        ttl = self.cache_seconds if self._cache is None or self._cache.source == "swpc" else 60
        if self._cache is None or time.monotonic() - self._cache_at > ttl:
            self._cache = self.fetch()
            self._cache_at = time.monotonic()
        return self._cache
