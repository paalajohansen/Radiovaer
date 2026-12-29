"""Sjekker prognosen mot WSPR-spotter fra wspr.live.

WSPR-sendere over hele verden sender svake signaler med kjent effekt, og
mottakerne rapporterer SNR. Spottene for siste hele time grupperes etter
senderens 4-tegns lokator, bånd og avstandsklasse. SNR omregnes til det samme
målet VOACAP-tabellene bruker: dB-Hz ved 100 W (WSPR oppgir SNR i 2500 Hz og
effekt i dBm), og gir en målt rating med de samme tersklene som modellen
(15/30/45 dB-Hz). Så regnes modellens rating ut for samme sted, time og
avstandsklasse, med de samme dataene som nettsiden bruker.

Merk: WSPR dekoder ned til omtrent −28 dB, og bare spotter som kom gjennom
telles. Svake åpninger ser derfor litt bedre ut i målingene enn de er, så
«modellen er for pessimistisk» skal leses med en klype salt. Det motsatte
(modellen lover mer enn spottene viser) er et sikrere tegn.

Resultatet legges til en historikk (siste 7 døgn) i `validation.json`:

    python -m radiovaer.validate <datamappe> [forrige validation.json, URL eller fil]

wspr.live er gratis for ikke-kommersiell bruk og tåler 20 spørringer i
minuttet; dette gjør én spørring i timen.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean
from urllib.parse import quote

import httpx

from . import model, voacap

WSPR_URL = "https://db1.wspr.live/"
# Båndkodene i wspr.live (heltalls-MHz) til våre båndnavn.
WSPR_BANDS = {1: "160m", 3: "80m", 5: "60m", 7: "40m", 10: "30m", 14: "20m",
              18: "17m", 21: "15m", 24: "12m", 28: "10m", 50: "6m"}
# Avstandsklassene med et gap mellom, så spotter nær grensene ikke telles feil.
PATH_KM = {"nvis": (50, 400), "eu": (500, 2500), "dx": (3000, 10000)}
MIN_SPOTS = 3
MAX_GROUPS = 400
HISTORY_HOURS = 24 * 7
# GitHub kjører timesjobben ujevnt, så timer som ble hoppet over tas igjen,
# men høyst så mange (wspr.live tåler 20 spørringer i minuttet).
MAX_BACKFILL = 12


def query(start: datetime, end: datetime) -> str:
    fmt = "%Y-%m-%d %H:%M:%S"
    cls = ", ".join(f"distance BETWEEN {lo} AND {hi}, '{p}'" for p, (lo, hi) in PATH_KM.items())
    bands = ",".join(str(b) for b in WSPR_BANDS)
    return (
        "SELECT band, substring(tx_loc, 1, 4) AS loc, avg(tx_lat) AS lat, avg(tx_lon) AS lon, "
        f"multiIf({cls}, '') AS path, count() AS n, uniqExact(tx_sign) AS tx, "
        # SNR i 2500 Hz → dB-Hz (+34) og omregnet til 100 W (50 dBm).
        "quantileExact(0.5)(toInt16(snr) + 84 - toInt16(power)) AS snr "
        f"FROM wspr.rx WHERE time >= '{start.strftime(fmt)}' AND time < '{end.strftime(fmt)}' "
        f"AND band IN ({bands}) AND power BETWEEN 20 AND 50 AND path != '' "
        f"GROUP BY band, loc, path HAVING n >= {MIN_SPOTS} ORDER BY n DESC LIMIT {MAX_GROUPS} FORMAT JSON"
    )


def parse_groups(data: dict) -> list[dict]:
    out = []
    for r in data.get("data", []):
        band = WSPR_BANDS.get(int(r["band"]))
        if band is None or r["path"] not in PATH_KM:
            continue
        out.append({"band": band, "loc": r["loc"], "lat": float(r["lat"]), "lon": float(r["lon"]),
                    "path": r["path"], "n": int(r["n"]), "tx": int(r["tx"]), "snr": float(r["snr"])})
    return out


def fetch_groups(hour: datetime, client: httpx.Client | None = None) -> list[dict]:
    client = client or httpx.Client(timeout=60, headers={"User-Agent": "radiovaer/0.1 (lb7pj.no/radiovaer)"})
    r = client.get(WSPR_URL + "?query=" + quote(query(hour, hour + timedelta(hours=1))))
    r.raise_for_status()
    return parse_groups(r.json())


def load_voacap_rows(data_dir: Path) -> tuple[list[dict], dict | None]:
    vdir = data_dir / "voacap"
    meta_file = vdir / "meta.json"
    if not meta_file.exists():
        return [], None
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    rows = [json.loads((vdir / voacap.row_file(lat)).read_text(encoding="utf-8")) for lat in meta["lats"]]
    return rows, meta


def voacap_rows_around(lat: float, rows: list[dict]) -> list[dict]:
    """De to breddegradsradene rundt `lat` (eller én ved kanten), slik `model.voacap_at` vil ha dem."""
    rows = sorted(rows, key=lambda r: r["lat"])
    if lat <= rows[0]["lat"]:
        return [rows[0]]
    if lat >= rows[-1]["lat"]:
        return [rows[-1]]
    hi = next(k for k, r in enumerate(rows) if r["lat"] >= lat)
    return [rows[hi]] if rows[hi]["lat"] == lat else [rows[hi - 1], rows[hi]]


def kp_function(indices: dict, now: datetime | None = None):
    """Kp per tidspunkt fra indices.json. Med `now` (prognose, ikke etterkontroll) heves Kp også
    rundt ankomsten til CME-er som er på vei (model.kp_with_cme); målt Kp «nå» vinner like fullt."""
    series = sorted((datetime.fromisoformat(s["time"].replace("Z", "+00:00")), s["kp"])
                    for s in indices.get("kp_series", []))

    def at(t: datetime) -> float:
        val = indices["kp_now"]
        for start, kp in series:
            if start <= t:
                val = kp
            else:
                break
        return val
    if now is not None:
        at = model.kp_with_cme(at, indices.get("cme"), now)
    return model.kp_with_estimate(at, indices.get("kp_estimate"))


def compare(groups: list[dict], hour: datetime, indices: dict, stations: list[dict],
            rows: list[dict], meta: dict | None, calibration: dict | None = None) -> list[dict]:
    """Legger modellens rating og den målte ratingen på hver gruppe."""
    kp_at = kp_function(indices)
    sfi = indices["sfi"]
    events = {"xray": (indices.get("xray") or {}).get("flux"), "protons": (indices.get("protons") or {}).get("flux")}
    vsfi = model.sfi_from_ssn(meta["ssn"]) if meta else None
    cache: dict[str, dict] = {}
    for g in groups:
        f = cache.get(g["loc"])
        if f is None:
            vc = model.voacap_at(g["lat"], g["lon"], voacap_rows_around(g["lat"], rows)) if rows else None
            corr = model.nowcast_paths(g["lat"], g["lon"], hour + timedelta(minutes=30), stations, sfi, kp_at)
            f = cache[g["loc"]] = model.forecast(
                g["lat"], g["lon"], hour, 1, sfi, kp_at, corr,
                voacap=vc, voacap_sfi=vsfi, events=events,
                measured=[p for p, c in corr.items() if c["stations"]], calibration=calibration)[0]
        g["model"] = f["paths"][g["path"]]["bands"][g["band"]]["rating"]
        g["measured"] = model.snr_rate(g["snr"])
    return groups


def _stats(gs: list[dict]) -> dict:
    if not gs:
        return {"groups": 0}
    diff = [g["model"] - g["measured"] for g in gs]
    return {
        "groups": len(gs),
        "spots": sum(g["n"] for g in gs),
        "hit": round(sum(d == 0 for d in diff) / len(gs), 3),
        "within1": round(sum(abs(d) <= 1 for d in diff) / len(gs), 3),
        "bias": round(mean(diff), 2),  # > 0: modellen lover mer enn spottene viser
        "closed": sum(g["model"] == 0 for g in gs),  # modellen sa stengt, men det kom spotter
        "snr": round(mean(g["snr"] for g in gs), 1),
        # Målt SNR (dB-Hz) i snitt og antall grupper for hver rating modellen ga,
        # så tersklene kan justeres: «meget godt» bør ligge rundt 45 og over.
        "by_model": [[len(s), round(mean(s), 1) if s else None]
                     for s in ([g["snr"] for g in gs if g["model"] == r] for r in range(4))],
    }


def summarize(groups: list[dict], hour: datetime) -> dict:
    return {
        "hour": hour.isoformat().replace("+00:00", "Z"),
        "all": _stats(groups),
        "bands": {b.name: _stats([g for g in groups if g["band"] == b.name])
                  for b in model.BANDS if any(g["band"] == b.name for g in groups)},
        "paths": {p: _stats([g for g in groups if g["path"] == p]) for p in PATH_KM},
    }


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def merge_history(old: dict | None, entry: dict, now: datetime) -> list[dict]:
    hist = [h for h in (old or {}).get("history", []) if h.get("hour") != entry["hour"]] + [entry]
    cutoff = now - timedelta(hours=HISTORY_HOURS)
    hist = [h for h in hist if datetime.fromisoformat(h["hour"].replace("Z", "+00:00")) >= cutoff]
    return sorted(hist, key=lambda h: h["hour"])


def _combine_mean(parts: list[list]) -> list:
    n = sum(c for c, _ in parts)
    return [n, round(sum(c * m for c, m in parts if c) / n, 1) if n else None]


def totals(history: list[dict]) -> dict:
    """Vektet sammendrag av historikken (etter antall grupper)."""
    def combine(parts: list[dict]) -> dict:
        parts = [p for p in parts if p.get("groups")]
        n = sum(p["groups"] for p in parts)
        if not n:
            return {"groups": 0}
        w = lambda k: round(sum(p[k] * p["groups"] for p in parts) / n, 3)
        return {"groups": n, "spots": sum(p["spots"] for p in parts), "hit": w("hit"),
                "within1": w("within1"), "bias": round(w("bias"), 2),
                "closed": sum(p["closed"] for p in parts), "snr": round(w("snr"), 1),
                "by_model": [_combine_mean([p["by_model"][r] for p in parts]) for r in range(4)]}
    names = [b.name for b in model.BANDS]
    return {
        "hours": len(history),
        "all": combine([h["all"] for h in history]),
        "bands": {b: combine([h["bands"].get(b, {}) for h in history])
                  for b in names if any(h["bands"].get(b) for h in history)},
        "paths": {p: combine([h["paths"].get(p, {}) for h in history]) for p in PATH_KM},
    }


def _read(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def run(data_dir: Path, previous_url: str | None, now: datetime | None = None,
        client: httpx.Client | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    hour = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    client = client or httpx.Client(timeout=60, headers={"User-Agent": "radiovaer/0.1 (lb7pj.no/radiovaer)"})
    old = None
    if previous_url:
        try:
            if not previous_url.startswith(("http://", "https://")):
                # En lokal fil, f.eks. hentet med FTP fra serveren rett før.
                old = json.loads(Path(previous_url).read_text(encoding="utf-8"))
            else:
                # Siden kan sende videre til en annen adresse (f.eks. fra lb7pj.no til et annet vertsnavn).
                r = client.get(previous_url, follow_redirects=True)
                r.raise_for_status()
                old = r.json()
        except Exception as e:  # noqa: BLE001 - starter ny historikk
            print(f"Fant ikke forrige validation.json: {e}", file=sys.stderr)
    indices = json.loads((data_dir / "indices.json").read_text(encoding="utf-8"))
    stations = (_read(data_dir / "ionosondes.json", {}) or {}).get("stations", [])
    rows, meta = load_voacap_rows(data_dir)
    # Prognosen sjekkes slik siden viser den, med kalibreringen mot spotter over tid.
    cal = _read(data_dir / "calib" / "calibration.json")
    cal = cal if cal and cal.get("snr") else None
    done = {h.get("hour") for h in (old or {}).get("history", [])}
    hours = [hour - timedelta(hours=k) for k in range(MAX_BACKFILL)]
    hours = [h for h in hours if h == hour or _iso(h) not in done]
    if done:
        last = max(done)
        hours = [h for h in hours if h == hour or _iso(h) > last]
    else:
        hours = [hour]
    history = (old or {}).get("history", [])
    for h in sorted(hours):
        groups = compare(fetch_groups(h, client), h, indices, stations, rows, meta, cal)
        entry = summarize(groups, h)
        history = merge_history({"history": history}, entry, now)
    return {
        "generated_at": now.isoformat().replace("+00:00", "Z"),
        "source": "WSPR-spotter fra wspr.live",
        "voacap": meta is not None,
        "last": entry,
        "total": totals(history),
        "history": history,
    }


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print("Bruk: python -m radiovaer.validate <datamappe> [forrige validation.json, URL eller fil]", file=sys.stderr)
        return 2
    data_dir = Path(argv[1])
    out = run(data_dir, argv[2] if len(argv) == 3 else None)
    (data_dir / "validation.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")),
                                              encoding="utf-8")
    a, t = out["last"]["all"], out["total"]["all"]
    print(f"WSPR-sjekk {out['last']['hour']}: {a.get('groups', 0)} grupper, treff {a.get('hit')}, "
          f"skjevhet {a.get('bias')}; {out['total']['hours']} timer totalt, treff {t.get('hit')}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
