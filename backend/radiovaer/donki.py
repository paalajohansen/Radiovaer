"""CME-er på vei mot jorda, fra NASA CCMC DONKI (Space Weather Database Of Notifications,
Knowledge, Information).

CCMC kjører modellen WSA-ENLIL+Cone for hver CME som kan treffe noe. Kjøringene ligger åpent
(uten nøkkel) som JSON:

    https://ccmc.gsfc.nasa.gov/DONKI/WS/get/WSAEnlilSimulations?startDate=2026-12-22&endDate=2026-12-29
    https://ccmc.gsfc.nasa.gov/DONKI/WS/get/IPS?startDate=2026-12-22&endDate=2026-12-29&location=Earth

En kjøring har `cmeInputs` (CME-ene, med `CMEID`, `cmeStartTime` og `speed`),
`estimatedShockArrivalTime` (når sjokket ventes ved jorda, null hvis den bommer),
`isEarthGB` (bare et streifslag), `estimatedDuration` (timer) og anslått Kp `kp_90`,
`kp_135` og `kp_180` (for tre retninger på magnetfeltet i CME-en; 180 er rett sørover,
som gir mest storm). IPS er sjokk som faktisk er målt ved jorda (L1), med `eventTime`
og `linkedEvents` (CME-ene de hører til).

Den nyeste kjøringen for hver CME gjelder (CCMC kjører på nytt når analysen blir bedre).
Et målt sjokk ved jorda som hører til CME-en, eller kommer innen
CME_MATCH_H timer fra ventet tid, gir faktisk ankomsttid. model.kp_with_cme bruker
dette til å heve Kp rundt ankomsten, døgn før solvinden ved L1 kan se det.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx

from .swpc import _parse_time

# kauai.ccmc.gsfc.nasa.gov videresender hit; den direkte adressen svarer raskere.
BASE = "https://ccmc.gsfc.nasa.gov/DONKI/WS/get"
ENLIL_URL = f"{BASE}/WSAEnlilSimulations"
IPS_URL = f"{BASE}/IPS"
SOURCE = "NASA CCMC DONKI (WSA-ENLIL)"
LOOKBACK_DAYS = 7  # en treg CME bruker opptil 4–5 døgn
CME_MATCH_H = 18.0  # et målt sjokk så nær ventet tid regnes som samme CME
KEEP_AFTER_H = 36.0  # ankomster så lenge siden tas med (stormen kan vare et døgn)
KP_GLANCING = 4.0  # uten Kp-anslag: streifslag
KP_DIRECT = 5.0  # uten Kp-anslag: fullt treff


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _t(s) -> datetime | None:
    if not s:
        return None
    try:
        return _parse_time(str(s))
    except ValueError:
        return None


def _num(x) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _cme_ids(sim: dict) -> list[str]:
    ids = [str(c.get("CMEID") or c.get("cmeid") or "") for c in sim.get("cmeInputs") or []]
    ids = [i for i in ids if i]
    return ids or [str(sim.get("simulationID") or "")]


def summarize(sims: list, ips: list, now: datetime) -> dict:
    """Ventede (og målte) ankomster ved jorda fra de nyeste ENLIL-kjøringene."""
    sims = [s for s in sims or [] if isinstance(s, dict) and _t(s.get("modelCompletionTime"))]
    # Den nyeste kjøringen for hver CME, også kjøringer som sier at den bommer på jorda.
    latest: dict[str, dict] = {}
    for s in sorted(sims, key=lambda s: _t(s["modelCompletionTime"])):
        for cid in _cme_ids(s):
            latest[cid] = s
    chosen = {id(s): s for s in latest.values()}.values()
    shocks = []
    for e in ips or []:
        if not isinstance(e, dict) or str(e.get("location", "Earth")).lower() != "earth":
            continue
        t = _t(e.get("eventTime"))
        if t is None or t > now:
            continue
        links = [str(x.get("activityID")) for x in e.get("linkedEvents") or [] if isinstance(x, dict)]
        shocks.append({"time": t, "id": str(e.get("activityID") or ""), "links": links})
    arrivals = []
    for s in chosen:
        eta = _t(s.get("estimatedShockArrivalTime"))
        if eta is None:
            continue
        ids = _cme_ids(s)
        inputs = s.get("cmeInputs") or []
        starts = [t for t in (_t(c.get("cmeStartTime")) for c in inputs) if t]
        speeds = [v for v in (_num(c.get("speed")) for c in inputs) if v]
        start = min(starts) if starts else None
        # Målt sjokk: lenket til CME-en, ellers det nærmeste innen CME_MATCH_H timer (etter utbruddet).
        hit = [x for x in shocks if set(ids) & set(x["links"])]
        if not hit:
            hit = [x for x in shocks if abs((x["time"] - eta).total_seconds()) <= CME_MATCH_H * 3600
                   and (start is None or x["time"] > start)]
        hit.sort(key=lambda x: abs((x["time"] - eta).total_seconds()))
        seen = hit[0]["time"] if hit else None
        at = seen or eta
        if (now - at).total_seconds() > KEEP_AFTER_H * 3600:
            continue
        kps = {k: _num(s.get(k)) for k in ("kp_90", "kp_135", "kp_180")}
        glancing = bool(s.get("isEarthGB") or s.get("isEarthMinorImpact"))
        kp = kps["kp_135"]
        if kp is None:
            known = [v for v in kps.values() if v is not None]
            kp = max(known) if known else (KP_GLANCING if glancing else KP_DIRECT)
        arrivals.append({
            "cmes": ids,
            "start": _iso(start) if start else None,
            "speed": round(max(speeds)) if speeds else None,
            "eta": _iso(eta),
            "observed": _iso(seen) if seen else None,
            "glancing": glancing,
            "kp": round(min(9.0, kp), 2),
            "kp_90": kps["kp_90"], "kp_135": kps["kp_135"], "kp_180": kps["kp_180"],
            "duration_h": _num(s.get("estimatedDuration")),
            "simulation": s.get("simulationID"),
            "model_time": _iso(_t(s["modelCompletionTime"])),
            "link": s.get("link"),
        })
    arrivals.sort(key=lambda a: a["observed"] or a["eta"])
    return {
        "source": SOURCE,
        "fetched_at": _iso(now),
        "arrivals": arrivals,
        "shocks": [{"time": _iso(x["time"]), "id": x["id"]} for x in sorted(shocks, key=lambda x: x["time"])],
    }


def fetch_cme(client: httpx.Client | None = None, now: datetime | None = None) -> dict:
    client = client or httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": "radiovaer/0.1"})
    now = now or datetime.now(timezone.utc)
    q = {"startDate": (now - timedelta(days=LOOKBACK_DAYS)).date().isoformat(),
         "endDate": (now + timedelta(days=1)).date().isoformat()}
    r = client.get(ENLIL_URL, params=q)
    r.raise_for_status()
    sims = r.json() if r.content.strip() else []
    ips = []
    try:  # uten målte sjokk virker det fortsatt, bare uten faktisk ankomsttid
        ri = client.get(IPS_URL, params={**q, "location": "Earth"})
        ri.raise_for_status()
        ips = ri.json() if ri.content.strip() else []
    except Exception:  # noqa: BLE001
        pass
    return summarize(sims, ips, now)


def apply_calib(cme: dict | None, cal: dict | None) -> dict | None:
    """Legger det calib_cme.php har lært (calibration.json "cme") inn i ankomstene: "kp" blir
    ENLILs anslag + kp_bias, og "p" (sjansen for at treffet kommer) demper Kp-hevingen til
    sjokket er målt. Uten læring er ankomstene uendret."""
    if not cme or not cal or cal.get("p_hit") is None:
        return cme
    bias = float(cal.get("kp_bias") or 0.0)
    for a in cme.get("arrivals", []):
        raw = a.get("kp_raw", a["kp"])
        a["kp_raw"] = raw
        a["kp"] = round(max(0.0, min(9.0, raw + bias)), 2)
        a["p"] = round(float(cal["p_hit"]), 3)
    cme["calib"] = {k: cal.get(k) for k in ("generated_at", "n", "n_hit", "p_hit", "kp_bias", "timing_mean_h", "timing_mae_h")}
    return cme
