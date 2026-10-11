"""Henter romværindekser fra NOAA SWPC og cacher dem i minnet."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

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
                {"time": s.isoformat().replace("+00:00", "Z"), "kp": kp, "observed": obs}
                for s, kp, obs in self.kp_series
            ],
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
        try:
            parsed = parse_f107(self._get(F107_URL))
            if parsed:
                sfi, sfi_time = parsed
        except Exception as e:  # noqa: BLE001 - én kilde som feiler skal ikke velte resten
            errors.append(f"f107: {e}")
        try:
            observed = parse_kp(self._get(KP_URL), observed_default=True)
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
        )

    def get(self) -> Indices:
        # Prøv igjen raskere når NOAA ikke svarte helt.
        ttl = self.cache_seconds if self._cache is None or self._cache.source == "swpc" else 60
        if self._cache is None or time.monotonic() - self._cache_at > ttl:
            self._cache = self.fetch()
            self._cache_at = time.monotonic()
        return self._cache
