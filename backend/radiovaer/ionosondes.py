"""Henter målt foF2 fra ionosonder (GIRO/INGV, samlet av prop.kc2g.com)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx

STATIONS_URL = "https://prop.kc2g.com/api/stations.json"
MIN_CONFIDENCE = 25  # KC2G sin kvalitetsscore (cs) fra 0 til 100
MAX_AGE = timedelta(hours=6)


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
            "time": t.isoformat().replace("+00:00", "Z"),
            "fof2": float(fof2),
            "mufd": float(row["mufd"]) if row.get("mufd") is not None else None,
            # hmF2 er reell høyde på F2-toppen (regnet om fra ionogrammet), hF2 er minste
            # virtuelle høyde (h'F) fra ekkotiden, som om signalet gikk med lysfart hele veien.
            "hmf2": round(float(row["hmf2"]), 1) if row.get("hmf2") is not None else None,
            "hf2": round(float(row["hf2"]), 1) if row.get("hf2") is not None else None,
            "cs": cs if cs is not None and cs >= 0 else 50,
        }
        prev = latest.get(item["code"])
        if prev is None or item["time"] > prev["time"]:
            latest[item["code"]] = item
    return sorted(latest.values(), key=lambda x: x["code"])


def fetch_stations(client: httpx.Client | None = None, now: datetime | None = None) -> list[dict]:
    client = client or httpx.Client(timeout=20, headers={"User-Agent": "radiovaer/0.1 (lb7pj.no/radiovaer)"})
    r = client.get(STATIONS_URL)
    r.raise_for_status()
    return parse_stations(r.json(), now or datetime.now(timezone.utc))
