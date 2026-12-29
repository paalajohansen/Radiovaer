"""Lese-API: prognosen ferdig utregnet som statiske JSON-filer.

Nettsiden regner ut prognosen i nettleseren. For andre programmer (skript,
widgeter, logger) regnes den samme prognosen her ut på forhånd for et fast
rutenett over kloden og for noen faste steder, og legges ut som filer under
`api/v1/`. Kjøres av GitHub Actions hver time, etter at datafilene er hentet:

    python -m radiovaer.api_build ../frontend/data ../frontend/api/v1

Filene (forklart for brukere i `frontend/api.html`):

- `index.json`         beskrivelse: bånd, avstandsklasser, rutenett, steder
- `spaceweather.json`  solfluks, Kp med prognose, røntgen og protoner nå
- `forecast/<lat>_<lon>.json`  prognose for et rutepunkt (5° × 10°)
- `places/<navn>.json`         prognose for et fast sted (eksakte koordinater)

Formatet er versjonert: felt kan legges til i v1, men ikke fjernes eller endre
betydning. Prognosen er den samme som siden viser (samme modell, samme data),
og den har samme oppløsning i tid som siden (`step_minutes`).
"""

from __future__ import annotations

import inspect
import json
import math
import multiprocessing
import os
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from . import model
from .validate import kp_function, load_voacap_rows, voacap_rows_around

API_VERSION = 1
HOURS = 48
# Rutenettet følger VOACAP-tabellene, så hvert punkt bruker tabellene uten interpolasjon.
GRID_LAT_STEP, GRID_LON_STEP = 5, 10
GRID_LATS = list(range(-70, 81, GRID_LAT_STEP))
GRID_LONS = list(range(-180, 180, GRID_LON_STEP))
# Faste steder med prognose for eksakte koordinater (de samme som søket på siden kjenner).
PLACES = [
    ("Oslo", 59.91, 10.75), ("Bergen", 60.39, 5.32), ("Trondheim", 63.43, 10.39),
    ("Stavanger", 58.97, 5.73), ("Kristiansand", 58.15, 8.0), ("Ålesund", 62.47, 6.15),
    ("Bodø", 67.28, 14.4), ("Tromsø", 69.65, 18.96), ("Kirkenes", 69.73, 30.05),
    ("Longyearbyen", 78.22, 15.65), ("Stockholm", 59.33, 18.07), ("København", 55.68, 12.57),
    ("Helsingfors", 60.17, 24.94), ("London", 51.51, -0.13), ("Berlin", 52.52, 13.4),
    ("New York", 40.71, -74.0), ("Los Angeles", 34.05, -118.24), ("Tokyo", 35.68, 139.69),
    ("Sydney", -33.87, 151.21),
]
RATING_LABELS = model.RATING_LABELS
# Offentlig adresse til siden; publiseringen setter SITE_URL.
SITE = os.environ.get("SITE_URL", "https://lb7pj.no/radiovaer").rstrip("/") + "/"


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def _read(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def slug(name: str) -> str:
    """«Ålesund» → «alesund», «New York» → «new-york»."""
    s = name.lower().replace("ø", "o").replace("æ", "ae").replace("å", "a")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return "-".join("".join(c if c.isalnum() else " " for c in s).split())


def grid_key(lat: float, lon: float) -> str:
    return f"{lat:g}_{lon:g}"


def nearest_grid(lat: float, lon: float) -> tuple[int, int]:
    """Rutepunktet nærmest et sted (samme regel som står i API-dokumentasjonen)."""
    # Avrunding som Math.round i JavaScript (halve opp), så eksemplene i dokumentasjonen stemmer.
    glat = min(max(math.floor(lat / GRID_LAT_STEP + 0.5) * GRID_LAT_STEP, GRID_LATS[0]), GRID_LATS[-1])
    glon = (math.floor(lon / GRID_LON_STEP + 0.5) * GRID_LON_STEP + 180) % 360 - 180
    return int(glat), int(glon)


def locator(lat: float, lon: float) -> str:
    lo, la = lon + 180, lat + 90
    return (chr(65 + int(lo // 20)) + chr(65 + int(min(la, 179.999) // 10)) + str(int(lo % 20 // 2))
            + str(int(la % 10)) + chr(97 + int(lo % 2 * 12)) + chr(97 + int(la % 1 * 24)))


class Inputs:
    """Dataene prognosen bygger på, lest én gang fra datamappen."""

    def __init__(self, data_dir: Path, now: datetime):
        self.now = now
        self.indices = json.loads((data_dir / "indices.json").read_text(encoding="utf-8"))
        self.stations = (_read(data_dir / "ionosondes.json", {}) or {}).get("stations", [])
        self.rows, self.meta = load_voacap_rows(data_dir)
        self.wspr = _read(data_dir / "wspr.json")
        self.spots_file = _read(data_dir / "spots.json")
        # TEC-kart fra GNSS, kalibrert mot ionosondene (model.tec_field).
        self.tec = model.tec_field(_read(data_dir / "tec.json"), self.stations) if hasattr(model, "tec_field") else None
        # Kalibreringen mot spotter over tid, regnet ut på serveren (frontend/api/v1/lib/calib.php).
        cal = _read(data_dir / "calib" / "calibration.json")
        self.cal = cal if cal and cal.get("snr") else None
        # Hvor sikker prognosen er: tabellen fra historikken (lib/confidence.php), ellers startverdiene.
        self.conf_cal = cal if cal and cal.get("conf") else None
        ix = self.indices
        self.sfi = ix["sfi"]
        # CME-er på vei (NASA DONKI) hever Kp rundt ventet ankomst, og solvinden ved L1 de nærmeste timene.
        self.kp_at = model.kp_with_solarwind(kp_function(ix, now), ix.get("solar_wind"), now)
        self.events = {"xray": (ix.get("xray") or {}).get("flux"), "protons": (ix.get("protons") or {}).get("flux")}
        if (ix.get("es") or {}).get("cells"):
            self.events["es"] = ix["es"]["cells"]
        if (ix.get("es") or {}).get("sondes"):
            self.events["es_sondes"] = ix["es"]["sondes"]
        self.ovation = _read(data_dir / "ovation.json")
        if self.ovation:
            self.events["ovation"] = self.ovation
        # Målt dempning fra riometeret i Lycksele retter nordlys og PCA nær stasjonen.
        self.riometer = _read(data_dir / "riometer.json")
        if self.riometer and self.riometer.get("a30") is not None:
            self.events["riometer"] = self.riometer
        self.vsfi = model.sfi_from_ssn(self.meta["ssn"]) if self.meta else None
        # Halvtimesoppløsning og WSPR-justering brukes når modellen har dem, slik siden gjør.
        self.step = 30 if "step_minutes" in inspect.signature(model.forecast).parameters else 60
        self.use_wspr = bool(self.wspr and self.wspr.get("cells") and hasattr(model, "apply_wspr"))
        # Alle spotkildene samlet (WSPR, RBN, DX-cluster), slik siden gjør.
        self.spots = model.merge_spots([self.wspr, self.spots_file]) if hasattr(model, "merge_spots") else (
            self.wspr if self.use_wspr else None)
        self.spot_sources = sorted(({"wspr"} if self.wspr and self.wspr.get("cells") else set())
                                   | set(((self.spots_file or {}).get("sources") or {}).keys()))
        self.use_wspr = bool(self.spots and self.spots.get("cells") and hasattr(model, "apply_wspr"))

    def forecast(self, lat: float, lon: float) -> tuple[list[dict], dict]:
        nc = model.nowcast_paths(lat, lon, self.now, self.stations, self.sfi, self.kp_at, self.tec)
        vc = model.voacap_at(lat, lon, voacap_rows_around(lat, self.rows)) if self.rows else None
        kw = {"step_minutes": self.step} if self.step != 60 else {}
        steps = model.forecast(
            lat, lon, self.now, HOURS * 60 // self.step, self.sfi, self.kp_at,
            nc, voacap=vc, voacap_sfi=self.vsfi if vc else None,
            events=self.events, measured=[p for p, c in nc.items() if c["stations"] or c.get("tec")], calibration=self.cal, **kw)
        obs = obs_time = None
        if self.use_wspr:
            obs = model.wspr_nowcast(lat, lon, self.spots["cells"])
            obs_time = datetime.fromisoformat(self.spots["time"].replace("Z", "+00:00"))
            model.apply_wspr(steps, obs, obs_time)
        if hasattr(model, "apply_confidence"):
            model.apply_confidence(steps, self.conf_cal, obs, obs_time)
        return steps, nc


def _step(s: dict) -> dict:
    paths = {}
    for pid, pd in s["paths"].items():
        bands = pd["bands"]
        out = {"muf": pd["muf"], "luf": pd["luf"], "ratings": [bands[b.name]["rating"] for b in model.BANDS]}
        if "p" in bands[model.BANDS[0].name]:
            # Hvor sikker ratingen er, i %: akkurat denne ratingen, og at båndet går i det hele tatt.
            out["confidence"] = [bands[b.name]["p"] for b in model.BANDS]
            out["p_open"] = [bands[b.name]["p_open"] for b in model.BANDS]
        es = [b.name for b in model.BANDS if bands[b.name].get("es")]
        if es:
            out["es"] = es
        # Sjansen for sporadisk E i % per bånd (17–6 m; bare Europa-avstanden og målet).
        es_p = {b.name: bands[b.name]["es_p"] for b in model.BANDS if "es_p" in bands[b.name]}
        if es_p:
            out["es_p"] = es_p
        wspr = {b.name: bands[b.name]["wspr"] for b in model.BANDS if bands[b.name].get("wspr")}
        if wspr:
            out["wspr"] = wspr
        if pd.get("absorb"):
            out["absorb"] = pd["absorb"]
        if pd.get("grayline"):
            out["grayline"] = pd["grayline"]
        if pd.get("muf_extra"):
            # Hvor langt over MUF kort hold går per bånd: [tillegg, σ] i MHz (lært per soltid).
            out["muf_extra"] = pd["muf_extra"]
        paths[pid] = out
    step = {"time": s["time"], "kp": round(s["kp"], 2), "fof2": s["fof2"], "sun_cos": s["sun_cos"], "paths": paths}
    if s.get("grayline"):
        step["grayline"] = s["grayline"]
    return step


def forecast_doc(inp: Inputs, lat: float, lon: float, place: dict) -> dict:
    steps, nc = inp.forecast(lat, lon)
    return {
        "api_version": API_VERSION,
        "generated_at": _iso(inp.now),
        "place": place,
        "step_minutes": inp.step,
        # `ratings` i hvert steg står i denne rekkefølgen.
        "bands": [b.name for b in model.BANDS],
        "model": {
            "voacap": inp.meta is not None,
            "voacap_month": f"{inp.meta['year']}-{inp.meta['month']:02d}" if inp.meta and "year" in inp.meta else None,
            "voacap_ssn": inp.meta["ssn"] if inp.meta else None,
            "sfi": inp.sfi,
            "ionosonde_factor": {p: c["factor"] for p, c in nc.items()},
            "ionosondes": sorted({s["code"] for c in nc.values() for s in c["stations"]}),
            # TEC-kartet fra GNSS som er brukt (tidspunkt), og foF2-faktoren det alene gir per avstand.
            "tec": {"time": inp.tec["time"], "factor": {p: (c.get("tec") or {}).get("factor") for p, c in nc.items()}}
            if inp.tec and any(c.get("tec") for c in nc.values()) else None,
            "wspr": inp.use_wspr,
            "ovation": inp.ovation["time"] if inp.ovation else None,
            "riometer": riometer_summary(inp.riometer),
            # Hvilke spotkilder justeringen bygger på (wspr, rbn, dxc).
            "spot_sources": inp.spot_sources if inp.use_wspr else [],
            "calibration": {"generated_at": inp.cal.get("generated_at"), "groups": inp.cal.get("groups")}
            if inp.cal and inp.meta else None,
            # Historikken bak `confidence` (null: startverdier, ingen historikk ennå).
            "confidence": {"generated_at": inp.conf_cal["conf"].get("generated_at"),
                           "outcomes": inp.conf_cal["conf"].get("outcomes")} if inp.conf_cal else None,
        },
        "forecast": [_step(s) for s in steps],
    }


def riometer_summary(rio: dict | None, series: bool = False) -> dict | None:
    """Riometeret i Lycksele i API-et: siste måling (null mens stille dag-kurven bygges)."""
    if not rio:
        return None
    out = {k: rio.get(k) for k in ("name", "lat", "lon", "mhz", "time", "a_db", "baseline_db", "floor_db", "a30", "qdc_days", "status", "source")}
    if series:
        out["series"] = rio.get("series", [])
    return out


def index_doc(inp: Inputs) -> dict:
    return {
        "api_version": API_VERSION,
        "generated_at": _iso(inp.now),
        "docs": SITE + "api.html",
        "update_interval_minutes": 60,
        "step_minutes": inp.step,
        "hours": HOURS,
        "ratings": {str(i): label for i, label in enumerate(RATING_LABELS)},
        "bands": [{"name": b.name, "mhz": b.mhz} for b in model.BANDS],
        "paths": [{"id": p.id, "name": p.name} for p in model.PATHS],
        "grid": {"lat_step": GRID_LAT_STEP, "lon_step": GRID_LON_STEP,
                 "lat_min": GRID_LATS[0], "lat_max": GRID_LATS[-1], "lon_min": GRID_LONS[0], "lon_max": GRID_LONS[-1],
                 "url": "forecast/{lat}_{lon}.json"},
        "places": [{"name": n, "id": slug(n), "lat": la, "lon": lo, "url": f"places/{slug(n)}.json"}
                   for n, la, lo in PLACES],
        "spaceweather": "spaceweather.json",
    }


def spaceweather_doc(inp: Inputs) -> dict:
    ix = inp.indices
    return {
        "api_version": API_VERSION,
        "generated_at": _iso(inp.now),
        "fetched_at": ix.get("fetched_at"),
        "source": ix.get("source"),
        "sfi": ix.get("sfi"),
        "sfi_time": ix.get("sfi_time"),
        "ssn": ix.get("ssn"),
        "kp_now": ix.get("kp_now"),
        "kp_estimate": ix.get("kp_estimate"),
        "kp_series": ix.get("kp_series", []),
        "a_index": ix.get("a_index"),
        "xray": ix.get("xray"),
        "protons": ix.get("protons"),
        "ovation": {"time": inp.ovation["time"], "observed": inp.ovation.get("observed"),
                    "north_max": max(max(r) for r in inp.ovation["north"]),
                    "south_max": max(max(r) for r in inp.ovation["south"])} if inp.ovation else None,
        "riometer": riometer_summary(inp.riometer, series=True),
        "solar_wind": ix.get("solar_wind"),
        "cme": ix.get("cme"),
        "gfz": ix.get("gfz"),
    }


def _write(path: Path, data) -> None:
    """Skriver via en midlertidig fil og bytter den inn, så en leser aldri ser en halvskrevet fil
    (timesjobben på serveren skriver rett inn i mappen nettsiden serverer)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


# Dataene og målmappen for arbeiderprosessene (arves ved fork, så de leses bare én gang).
_INP: Inputs | None = None
_OUT: Path | None = None


def _job(job: tuple) -> int:
    kind, name, lat, lon = job
    if kind == "grid":
        place = {"type": "grid", "lat": lat, "lon": lon, "locator": locator(lat, lon)[:4]}
        _write(_OUT / "forecast" / f"{grid_key(lat, lon)}.json", forecast_doc(_INP, lat, lon, place))
    else:
        place = {"type": "place", "id": slug(name), "name": name, "lat": lat, "lon": lon, "locator": locator(lat, lon)}
        _write(_OUT / "places" / f"{slug(name)}.json", forecast_doc(_INP, lat, lon, place))
    return 1


def default_jobs() -> int:
    """Antall prosesser: RADIOVAER_JOBS, ellers antall kjerner, høyst 8 (serveren deles med andre sider)."""
    env = os.environ.get("RADIOVAER_JOBS", "").strip()
    if env.isdigit() and int(env) > 0:
        return int(env)
    return max(1, min(8, os.cpu_count() or 1))


def build(data_dir: Path, out: Path, now: datetime | None = None,
          lats: list[int] = GRID_LATS, lons: list[int] = GRID_LONS, jobs: int = 1) -> int:
    global _INP, _OUT
    inp = Inputs(data_dir, now or datetime.now(timezone.utc))
    _write(out / "index.json", index_doc(inp))
    _write(out / "spaceweather.json", spaceweather_doc(inp))
    work = [("grid", None, lat, lon) for lat in lats for lon in lons] + [("place", n, la, lo) for n, la, lo in PLACES]
    _INP, _OUT = inp, out
    try:
        if jobs > 1 and "fork" in multiprocessing.get_all_start_methods():
            with multiprocessing.get_context("fork").Pool(jobs) as pool:
                return sum(pool.imap_unordered(_job, work, chunksize=8))
        return sum(_job(j) for j in work)
    finally:
        _INP = _OUT = None


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("Bruk: python -m radiovaer.api_build <datamappe> <api-mappe>", file=sys.stderr)
        return 2
    n = build(Path(argv[1]), Path(argv[2]), jobs=default_jobs())
    print(f"Skrev lese-API: {n} prognoser i {argv[2]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
