"""Kp, Hp30 og F10.7 fra GFZ Potsdam, som reserve for NOAA SWPC og et ferskere «nå».

GFZ lager den offisielle Kp-indeksen (NOAAs Kp er et anslag av den samme). Hp30 er en
Kp-lignende indeks for hver halvtime, som går over 9 i sterke stormer. F10.7 («Fobs») er
den målte solfluksen fra Penticton, én verdi per døgn. Alt hentes fra GFZs åpne
webtjeneste (CC BY 4.0):

    https://kp.gfz.de/app/json/?start=2026-12-28T00:00:00Z&end=2026-12-29T23:59:00Z&index=Kp

som svarer {"meta": …, "datetime": [...], "Kp": [...], "status": [...]} (status bare for Kp).

Brukes slik i timesjobben (static_build.indices_json):
- Svarer ikke NOAAs Kp, fylles de målte 3-timersblokkene inn fra GFZ (`apply_backup`).
- Svarer ikke NOAAs F10.7, brukes GFZs siste døgnverdi.
- Mangler NOAAs estimerte Kp fra minuttdata, brukes siste Hp30 (høyst 9) som Kp «nå».
NOAAs Kp-prognose har GFZ ingen offentlig reserve for; da holdes siste kjente Kp.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx

from .swpc import Indices, _parse_time, a_index, kp_to_ap

URL = "https://kp.gfz.de/app/json/"
SOURCE = "GFZ Potsdam (CC BY 4.0)"
KP_DAYS = 3
HP30_HOURS = 24
FOBS_DAYS = 5
HP30_MAX_AGE_H = 1.5  # som KP_ESTIMATE_WINDOW_H: eldre gir ikke et «nå»


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(data: dict, index: str) -> list[tuple[datetime, float, str | None]]:
    """(start på intervallet, verdi, status) sortert på tid; ugyldige verdier hoppes over."""
    times = data.get("datetime") or []
    vals = data.get(index) or []
    stat = data.get("status") or []
    out = []
    for i, (t, v) in enumerate(zip(times, vals)):
        try:
            val = float(v)
        except (TypeError, ValueError):
            continue
        if val < 0:  # GFZ bruker -1 for manglende verdier
            continue
        out.append((_parse_time(str(t)), val, stat[i] if i < len(stat) else None))
    return sorted(out, key=lambda x: x[0])


def summarize(kp: list, hp30: list, fobs: list, now: datetime) -> dict:
    last_hp = hp30[-1] if hp30 else None
    last_f = fobs[-1] if fobs else None
    return {
        "source": SOURCE,
        "fetched_at": _iso(now),
        "kp": [{"time": _iso(t), "kp": v, "status": s} for t, v, s in kp if t <= now],
        "hp30": [{"time": _iso(t), "hp30": v} for t, v, _ in hp30 if t <= now],
        "hp30_now": {"time": _iso(last_hp[0]), "hp30": last_hp[1]} if last_hp else None,
        "f107": {"date": last_f[0].date().isoformat(), "flux": last_f[1]} if last_f else None,
    }


def fetch_gfz(client: httpx.Client | None = None, now: datetime | None = None) -> dict:
    """Henter Kp (siste døgnene), Hp30 (siste døgnet) og F10.7; en del som feiler blir tom."""
    client = client or httpx.Client(timeout=20, headers={"User-Agent": "radiovaer/0.1"})
    now = now or datetime.now(timezone.utc)
    errors = []

    def get(index: str, start: datetime) -> list:
        try:
            r = client.get(URL, params={"start": _iso(start), "end": _iso(now + timedelta(hours=1)), "index": index})
            r.raise_for_status()
            return parse(r.json(), index)
        except Exception as e:  # noqa: BLE001 - én del som feiler skal ikke velte resten
            errors.append(f"gfz {index}: {e}")
            return []
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    out = summarize(get("Kp", day0 - timedelta(days=KP_DAYS - 1)),
                    get("Hp30", now - timedelta(hours=HP30_HOURS)),
                    get("Fobs", day0 - timedelta(days=FOBS_DAYS)), now)
    out["errors"] = errors
    return out


def apply_backup(idx: Indices, gfz: dict | None, now: datetime) -> list[str]:
    """Fyller inn det NOAA ikke leverte i `idx` fra GFZ. Svarer med det som ble brukt."""
    if not gfz:
        return []
    used = []
    errs = " ".join(idx.errors)
    if "f107:" in errs and gfz.get("f107"):
        idx.sfi, idx.sfi_time = float(gfz["f107"]["flux"]), gfz["f107"]["date"] + " (GFZ)"
        used.append("f107")
    if "kp:" in errs and gfz.get("kp"):
        obs = {_parse_time(r["time"]): float(r["kp"]) for r in gfz["kp"]}
        rows = {s: (s, kp, o) for s, kp, o in idx.kp_series}
        for s, kp in obs.items():
            rows[s] = (s, kp, True)  # målt vinner over prognose, som i merge_kp
        idx.kp_series = sorted(rows.values(), key=lambda x: x[0])
        for start, kp, _ in idx.kp_series:
            if start <= now:
                idx.kp_now = kp
        idx.ap_by_time = {s: kp_to_ap(kp) for s, kp, _ in idx.kp_series}
        idx.a_index = a_index(idx.kp_series, idx.ap_by_time, now)
        used.append("kp")
    if used:
        noaa_left = 3 - sum(1 for k in ("f107:", "kp:", "kp-prognose:") if k in errs)
        if noaa_left:
            idx.source = "delvis"
        elif set(used) == {"f107", "kp"}:  # NOAA helt borte, men GFZ dekker både Kp og solfluks
            idx.source = "gfz"
    return used


def kp_estimate(gfz: dict | None, now: datetime) -> dict | None:
    """Siste Hp30 som estimert Kp «nå» (som NOAAs minuttdata), når den er fersk nok.

    Hp30 gjelder halvtimen fra `time`; måletidspunktet settes midt i den."""
    hp = (gfz or {}).get("hp30_now")
    if not hp:
        return None
    t = _parse_time(hp["time"]) + timedelta(minutes=15)
    if (now - t).total_seconds() > HP30_MAX_AGE_H * 3600:
        return None
    return {"time": _iso(t), "kp": round(min(9.0, float(hp["hp30"])), 2), "source": "gfz_hp30"}
