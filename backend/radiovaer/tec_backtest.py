"""Tilbakeprøving: hjelper TEC-kartet fra GNSS å treffe foF2 der det ikke er ionosonder?

Henter GloTEC-kartene NOAA har liggende (omtrent siste uke, ett per time) og målt foF2
fra de europeiske ionosondene for de samme timene (KC2G sonde_export). For hver time og
hver ionosonde regnes foF2 der den står, *uten* å bruke den selv (som om den var nede,
slik Tromsø ofte er), på fire måter:

    modell    ren modell
    iono      modell justert mot de andre ionosondene (som i dag)
    tec       foF2 fra TEC-kartet alene, kalibrert mot de andre ionosondene
    iono+tec  ionosondene og TEC sammen (nowcast med tec), for flere vekter på TEC

Skriver RMS-feil (i % av foF2) og skjevhet totalt, per ionosonde og etter avstand til
nærmeste andre ionosonde, og lagrer alt som JSON.

    cd backend && python -m radiovaer.tec_backtest [--days 7] [--cache /tmp/tec-cache] [--out tec_backtest.json]
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import model, tec
from .ionosondes import _client as kc2g_client, _parse_time, fetch_export, fetch_raw, MIN_CONFIDENCE

REGION = (30.0, 80.0, -30.0, 50.0)  # Europa og nærområdene: lat min, lat maks, lon min, lon maks
WEIGHTS = (0.1, 0.3, 1.0, 3.0)
CAL_KMS = (500.0, 1000.0, 2000.0)
MATCH_MIN = 20  # ionosondemåling innen så mange minutter fra kartet


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def cached_json(cache: Path, name: str, fetch):
    f = cache / name
    if f.exists():
        return json.loads(f.read_text())
    data = fetch()
    f.write_text(json.dumps(data, separators=(",", ":")))
    return data


def hourly_entries(index: list[dict], days: float) -> list[dict]:
    """Ett kart per hele time (det nærmeste), de siste `days` døgnene."""
    if not index:
        return []
    last = _parse_time(index[-1]["time_tag"])
    start = last - timedelta(days=days)
    best: dict[datetime, tuple[float, dict]] = {}
    for e in index:
        t = _parse_time(e["time_tag"])
        if t < start:
            continue
        h = (t + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)
        d = abs((t - h).total_seconds())
        if h not in best or d < best[h][0]:
            best[h] = (d, e)
    return [best[h][1] for h in sorted(best)]


def kp_function(client) -> callable:
    try:
        r = client.get("https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json")
        r.raise_for_status()
        rows = r.json()
        series = []
        for row in rows[1:] if isinstance(rows[0], list) else rows:
            t, kp = (row[0], row[1]) if isinstance(row, list) else (row["time_tag"], row["Kp"])
            series.append((_parse_time(t), float(kp)))
        series.sort()
    except Exception as e:  # noqa: BLE001
        print(f"Fikk ikke Kp-historikk ({e}); bruker Kp 2", file=sys.stderr)
        series = []

    def at(t: datetime) -> float:
        val = 2.0
        for s, kp in series:
            if s <= t:
                val = kp
            else:
                break
        return val
    return at


def sfi_now(client) -> float:
    try:
        r = client.get("https://services.swpc.noaa.gov/json/f107_cm_flux.json")
        r.raise_for_status()
        vals = [float(x["flux"]) for x in r.json() if x.get("flux")]
        return statistics.median(vals[-30:]) if vals else 150.0
    except Exception as e:  # noqa: BLE001
        print(f"Fikk ikke F10.7 ({e}); bruker 150", file=sys.stderr)
        return 150.0


def measurements_at(rows_by_station: dict[str, list[dict]], meta: dict[str, dict], t: datetime) -> list[dict]:
    """Nærmeste gode måling innen MATCH_MIN minutter, per ionosonde, i samme form som ionosondes.json."""
    out = []
    for code, rows in rows_by_station.items():
        best = None
        for r in rows:
            dt = abs((r["_t"] - t).total_seconds()) / 60
            if dt <= MATCH_MIN and (best is None or dt < best[0]):
                best = (dt, r)
        if best:
            r = best[1]
            cs = r.get("cs")
            out.append({"code": code, "name": meta[code]["name"], "lat": meta[code]["lat"], "lon": meta[code]["lon"],
                        "time": _iso(r["_t"]), "fof2": float(r["fof2"]), "cs": cs if cs is not None and cs >= 0 else 50})
    return out


class Acc:
    def __init__(self):
        self.e: list[float] = []

    def add(self, est: float | None, meas: float) -> None:
        if est is not None and est > 0:
            self.e.append(math.log(est / meas))

    def stats(self) -> dict:
        if not self.e:
            return {"n": 0}
        rms = math.sqrt(statistics.fmean(x * x for x in self.e))
        return {"n": len(self.e), "rms_pct": round(100 * (math.exp(rms) - 1), 1),
                "bias_pct": round(100 * (math.exp(statistics.fmean(self.e)) - 1), 1)}


def run(days: float, cache: Path) -> dict:
    cache.mkdir(parents=True, exist_ok=True)
    tc = tec._client()
    kc = kc2g_client()
    index = tec.fetch_index(tc)
    entries = hourly_entries(index, days)
    print(f"GloTEC: {len(index)} filer i indeksen ({index[0]['time_tag']} – {index[-1]['time_tag']}), "
          f"{len(entries)} timer brukes", file=sys.stderr)
    grids = []
    for e in entries:
        name = "glotec_" + e["time_tag"].replace(":", "") + ".json"
        try:
            grids.append(cached_json(cache, name, lambda e=e: tec.fetch_grid(e, tc)))
        except Exception as ex:  # noqa: BLE001
            print(f"  hoppet over {e['time_tag']}: {ex}", file=sys.stderr)
    if not grids:
        raise SystemExit("Ingen TEC-kart")
    print(f"Hentet {len(grids)} kart; første: {tec.summary(grids[0])}", file=sys.stderr)

    start = _parse_time(grids[0]["time"]) - timedelta(hours=1)
    raw = fetch_raw(kc)
    meta, rows_by = {}, {}
    fetch = fetch_export(kc)
    for row in raw:
        st = row.get("station") or {}
        la, lo = float(st.get("latitude", 0)), float(st.get("longitude", 0))
        if st.get("id") is None or not (REGION[0] <= la <= REGION[1] and REGION[2] <= lo <= REGION[3]):
            continue
        code = st["code"]
        if code in meta:
            continue
        meta[code] = {"name": st.get("name", code), "lat": la, "lon": lo}
        name = f"sonde_{st['id']}_{start:%Y%m%d}.json"
        try:
            data = cached_json(cache, name, lambda sid=int(st["id"]): fetch(sid, start))
        except Exception as ex:  # noqa: BLE001
            print(f"  {code}: {ex}", file=sys.stderr)
            continue
        good = []
        for r in data:
            cs = r.get("cs")
            if r.get("fof2") is None or not r.get("time") or (cs is not None and 0 <= cs < MIN_CONFIDENCE):
                continue
            r["_t"] = _parse_time(r["time"])
            good.append(r)
        if good:
            rows_by[code] = good
    print(f"Ionosonder i området: {', '.join(f'{c} ({len(v)})' for c, v in sorted(rows_by.items()))}", file=sys.stderr)

    sfi = sfi_now(tc)
    kp_at = kp_function(tc)
    keys = ["modell", "iono", "tec"] + [f"iono+tec w={w}" for w in WEIGHTS] + [f"tec cal_km={k}" for k in CAL_KMS]
    total = {k: Acc() for k in keys}
    per_station: dict[str, dict[str, Acc]] = {}
    by_gap: dict[str, dict[str, Acc]] = {}
    w0, k0 = model.TEC_WEIGHT, model.TEC_CAL_KM
    try:
        for g in grids:
            t = _parse_time(g["time"])
            obs = measurements_at(rows_by, meta, t)
            for target in obs:
                others = [s for s in obs if s["code"] != target["code"]]
                gap = min((model.distance_km(target["lat"], target["lon"], s["lat"], s["lon"]) for s in others), default=1e9)
                bucket = "<500 km" if gap < 500 else "500–1000 km" if gap < 1000 else ">1000 km"
                meas = target["fof2"]
                base = model.iono(target["lat"], target["lon"], t, sfi, kp_at(t)).fof2
                pt = [(target["lat"], target["lon"])]
                est = {"modell": base,
                       "iono": base * model.nowcast(target["lat"], target["lon"], t, others, sfi, kp_at, pt)["factor"]}
                model.TEC_CAL_KM = k0
                field = model.tec_field(g, others)
                est["tec"] = model.tec_fof2(field, target["lat"], target["lon"]) if field else None
                for w in WEIGHTS:
                    model.TEC_WEIGHT = w
                    nc = model.nowcast(target["lat"], target["lon"], t, others, sfi, kp_at, pt, tec=field)
                    est[f"iono+tec w={w}"] = base * nc["factor"]
                model.TEC_WEIGHT = w0
                for k in CAL_KMS:
                    model.TEC_CAL_KM = k
                    est[f"tec cal_km={k}"] = model.tec_fof2(field, target["lat"], target["lon"]) if field else None
                model.TEC_CAL_KM = k0
                if est["tec"] is None:
                    continue  # sammenlign bare der alle metodene har et svar
                ps = per_station.setdefault(target["code"], {k: Acc() for k in keys})
                bg = by_gap.setdefault(bucket, {k: Acc() for k in keys})
                for k in keys:
                    for acc in (total[k], ps[k], bg[k]):
                        acc.add(est[k], meas)
    finally:
        model.TEC_WEIGHT, model.TEC_CAL_KM = w0, k0

    return {
        "generated_at": _iso(datetime.now(timezone.utc)),
        "period": [grids[0]["time"], grids[-1]["time"]], "hours": len(grids), "sfi": sfi,
        "total": {k: a.stats() for k, a in total.items()},
        "by_gap": {b: {k: a.stats() for k, a in d.items()} for b, d in sorted(by_gap.items())},
        "per_station": {c: {k: a.stats() for k, a in d.items()} for c, d in sorted(per_station.items())},
    }


def print_report(res: dict) -> None:
    keys = list(res["total"])
    print(f"\nTilbakeprøving {res['period'][0]} – {res['period'][1]} ({res['hours']} timer, SFI {res['sfi']:.0f})")
    print("RMS-feil i foF2 (%), skjevhet i parentes; hver ionosonde spådd uten seg selv\n")

    def line(label: str, d: dict) -> None:
        cells = [f"{d[k]['rms_pct']:5.1f} ({d[k]['bias_pct']:+5.1f})" if d[k].get("n") else "      –      " for k in keys]
        n = max(v.get("n", 0) for v in d.values())
        print(f"{label:16s} {n:5d}  " + "  ".join(cells))
    print(f"{'':16s} {'n':>5s}  " + "  ".join(f"{k:>13s}" for k in keys))
    line("Alle", res["total"])
    for b, d in res["by_gap"].items():
        line("gap " + b, d)
    for c, d in res["per_station"].items():
        line(c, d)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=float, default=7.0)
    ap.add_argument("--cache", type=Path, default=Path("/tmp/radiovaer-tec-cache"))
    ap.add_argument("--out", type=Path, default=Path("tec_backtest.json"))
    a = ap.parse_args(argv)
    res = run(a.days, a.cache)
    a.out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print_report(res)
    print(f"\nLagret {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
