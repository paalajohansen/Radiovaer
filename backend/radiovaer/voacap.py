"""Forhåndsberegner VOACAP-prognoser på et rutenett for nettsiden.

VOACAP gir månedsmedianer for en gitt måned og et solflekktall, time for time
(UTC). For hvert rutepunkt regnes kretser ut i flere retninger for hver
avstandsklasse, og resultatet lagres som median signal/støy (SNR i dB-Hz) per
bånd og MUF per time. Nettleseren interpolerer mellom rutepunktene og justerer for Kp
og målte ionosonder (se `model.voacap_path`).

Kjøres av GitHub Actions når måned eller solflekktall endres:

    python -m radiovaer.voacap <itshfbc-mappe> <datamappe>/voacap [ssn]

Krever `voacapl` (https://github.com/jawatson/voacapl) i PATH og en
itshfbc-mappe laget med `makeitshfbc`.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from . import model
from .model import destination  # noqa: F401 - brukes også av testene

# Båndene VOACAP dekker (2–30 MHz). 160 m og 6 m regnes med den enkle modellen.
BANDS = [b for b in model.BANDS if 2 <= b.mhz <= 30]

# Retninger og avstand per avstandsklasse. Kretsene går fra rutepunktet til
# punkter i disse retningene, og klassen får snittet av de beste halvparten.
DIRECTIONS = {
    "nvis": (200, [0, 90, 180, 270]),
    "eu": (1300, model.AZ8),
    "dx": (6500, model.AZ8),
}

# Tabeller per retning for prognosen mot et valgt mål (`model.voacap_target`):
# avstand i km og retninger. 1300 og 6500 km i de åtte hovedretningene er de
# samme kretsene som over; de lange avstandene får 16 retninger, siden sidesprang
# på 22,5° der betyr mer enn tusen kilometer. Ett lite filnavn per rutepunkt.
AZ16 = [k * 22.5 for k in range(16)]
TARGET_SETS = [(1300, model.AZ8), (3500, model.AZ8), (6500, AZ16), (12000, AZ16)]

# Lavere SNR enn dette lagres som dette, så filene holder seg små.
SNR_FLOOR = -10

LATS = list(range(-70, 81, 5))
LONS = list(range(-180, 180, 10))

# Typisk amatørstasjon: 100 W SSB, enkel antenne, boligstrøk-støy.
SYSTEM_CARD = "SYSTEM       1. 145. 3.00  90. 45.0 3.00 0.10"
TX_ANTENNA = "ANTENNA       1    1    2   30     2.000[samples/sample.00    ]  0.0    0.1000"
RX_ANTENNA = "ANTENNA       2    2    2   30     2.000[samples/sample.00    ]  0.0    0.0000"


def _coord(lat: float, lon: float, lat_width: int) -> str:
    return (f"{abs(lat):{lat_width}.2f}{'N' if lat >= 0 else 'S'}"
            f"{abs(lon):9.2f}{'E' if lon >= 0 else 'W'}")


def circuit_card(lat1: float, lon1: float, lat2: float, lon2: float) -> str:
    return f"CIRCUIT   {_coord(lat1, lon1, 5)}{_coord(lat2, lon2, 9)}  S     0"


def deck(year: int, month: int, ssn: float, circuits: list[tuple[float, float, float, float]]) -> str:
    """VOACAP-inndatafil med én EXECUTE per krets."""
    freqs = "".join(f"{b.mhz:5.2f}" for b in BANDS)
    lines = [
        "LINEMAX      55       number of lines-per-page",
        "COEFFS    CCIR",
        "TIME          1   24    1    1",
        f"MONTH      {year:4d}{month:5.2f}",
        f"SUNSPOT   {ssn:5.1f}",
        "LABEL     RADIOVAER           RADIOVAER",
    ]
    for i, c in enumerate(circuits):
        lines.append(circuit_card(*c))
        if i == 0:
            lines += [SYSTEM_CARD, "FPROB      1.00 1.00 1.00 0.00", TX_ANTENNA, RX_ANTENNA,
                      f"FREQUENCY {freqs}", "METHOD       30    0"]
        lines.append("EXECUTE")
    lines.append("QUIT")
    return "\n".join(lines) + "\n"


def _field(line: str, k: int) -> float:
    """Kolonne k (0 = verdien ved MUF) i en fastbredde-rad fra METHOD 30."""
    try:
        return float(line[6 + 5 * k:11 + 5 * k])
    except ValueError:  # "-" betyr ingen verdi
        return 0.0


def parse_output(text: str | Iterable[str]) -> list[dict]:
    """Leser METHOD 30-utdata til én oppføring per krets.

    Hver oppføring har `muf` (24 verdier) og `snr` (24 lister med median SNR i
    dB-Hz per bånd i BANDS), indeksert etter UTC-time 0–23.
    """
    hours: list[tuple[int, float, list[float]]] = []
    pending = None
    # Utskriften er stor (rundt 90 MB per breddegrad), så den leses linje for linje fra fila
    # når den kommer derfra; bare FREQ- og SNR-linjene tas vare på.
    for line in (text.splitlines() if isinstance(text, str) else text):
        label = line[66:].strip()
        if label == "FREQ":
            pending = (int(round(float(line[:6]))) % 24, _field(line, 0))
        elif label == "SNR" and pending is not None:
            hours.append((pending[0], pending[1], [_field(line, k + 1) for k in range(len(BANDS))]))
            pending = None
    if len(hours) % 24:
        raise ValueError(f"Uventet antall timer i VOACAP-utdata: {len(hours)}")
    out = []
    for i in range(0, len(hours), 24):
        muf = [0.0] * 24
        snr = [[0.0] * len(BANDS) for _ in range(24)]
        for h, m, r in hours[i:i + 24]:
            muf[h] = m
            snr[h] = r
        out.append({"muf": muf, "snr": snr})
    return out


def run_deck(itshfbc: Path, text: str, voacapl: str = "voacapl") -> list[dict]:
    """Kjører én deck og gir kretsene (som parse_output). Utskriften leses linje for linje,
    så minnebruken holder seg lav også med mange kjøringer samtidig (webserveren har minnetak)."""
    # voacapl skriver mellomfiler i kjøremappa, så parallelle kjøringer får hver sin.
    with tempfile.TemporaryDirectory(dir=itshfbc) as run_dir:
        Path(run_dir, "in.dat").write_text(text, encoding="latin-1")
        subprocess.run([voacapl, "--run-dir=" + run_dir, str(itshfbc), "in.dat", "out.txt"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=600)
        with open(Path(run_dir, "out.txt"), encoding="latin-1") as f:
            return parse_output(f)


def aggregate(results: list[dict]) -> dict:
    """Slår sammen retningene for én avstandsklasse: snittet av de beste halvparten."""
    keep = max(1, len(results) // 2)
    muf, snr = [], []
    for h in range(24):
        mufs = sorted((r["muf"][h] for r in results), reverse=True)
        muf.append(round(sum(mufs[:keep]) / keep, 1))
        row = []
        for b in range(len(BANDS)):
            vals = sorted((r["snr"][h][b] for r in results), reverse=True)
            row.append(round(max(SNR_FLOOR, sum(vals[:keep]) / keep)))
        snr.append(row)
    return {"muf": muf, "snr": snr}


def target_set(results: list[dict], km: float, azs: list[float]) -> dict:
    """Kretsene i én avstand til mål, i retningsrekkefølge, avrundet som tabellene."""
    return {
        "km": km, "az": azs,
        "muf": [[round(m, 1) for m in r["muf"]] for r in results],
        "snr": [[[round(max(SNR_FLOOR, x)) for x in row] for row in r["snr"]] for r in results],
    }


def compute_row(itshfbc: Path, lat: float, year: int, month: int, ssn: float, voacapl: str = "voacapl",
                targets: bool = False) -> dict:
    """Alle rutepunkter langs én breddegrad.

    Med `targets` regnes også kretsene i TARGET_SETS, og hvert punkt får
    `targets`: én oppføring per avstand med MUF og SNR for hver retning.
    """
    circuits: list[tuple] = []
    index: dict[tuple, int] = {}

    def add(lon: float, az: float, km: float) -> None:
        if (lon, az, km) not in index:
            index[(lon, az, km)] = len(circuits)
            circuits.append((lat, lon, *destination(lat, lon, az, km)))

    for lon in LONS:
        for km, azs in DIRECTIONS.values():
            for az in azs:
                add(lon, az, km)
        if targets:
            for km, azs in TARGET_SETS:
                for az in azs:
                    add(lon, az, km)
    results = run_deck(itshfbc, deck(year, month, ssn, circuits), voacapl)
    if len(results) != len(circuits):
        raise ValueError(f"Fikk {len(results)} kretser fra VOACAP, ventet {len(circuits)}")
    points = []
    for lon in LONS:
        paths = {}
        for pid, (km, azs) in DIRECTIONS.items():
            paths[pid] = aggregate([results[index[(lon, az, km)]] for az in azs])
        pt = {"lon": lon, "paths": paths}
        if targets:
            pt["targets"] = [target_set([results[index[(lon, az, km)]] for az in azs], km, azs) for km, azs in TARGET_SETS]
        points.append(pt)
    return {"lat": lat, "points": points}


def row_file(lat: int) -> str:
    return f"lat{lat}.json"


def target_file(lat: int, lon: int) -> str:
    """Retningstabellene for ett rutepunkt, under `dir/` i tabellmappa."""
    return f"dir/{lat}_{lon}.json"


def build(itshfbc: Path, out: Path, ssn: float, now: datetime, voacapl: str = "voacapl", workers: int = 0) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    ssn = round(ssn)
    workers = workers or os.cpu_count() or 2
    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(lambda lat: compute_row(itshfbc, lat, now.year, now.month, ssn, voacapl, True), LATS))
    (out / "dir").mkdir(exist_ok=True)
    for row in rows:
        for pt in row["points"]:
            sets = pt.pop("targets")
            (out / target_file(row["lat"], pt["lon"])).write_text(
                json.dumps({"lat": row["lat"], "lon": pt["lon"], "sets": sets}, separators=(",", ":")), encoding="utf-8")
        (out / row_file(row["lat"])).write_text(json.dumps(row, separators=(",", ":")), encoding="utf-8")
    meta = {
        "generated_at": now.isoformat().replace("+00:00", "Z"),
        "year": now.year, "month": now.month, "ssn": ssn,
        "lats": LATS, "lons": LONS,
        "bands": [b.name for b in BANDS],
        "paths": {pid: {"km": km, "azimuths": azs} for pid, (km, azs) in DIRECTIONS.items()},
        "targets": {"file": "dir/{lat}_{lon}.json", "sets": [{"km": km, "azimuths": azs} for km, azs in TARGET_SETS]},
        "system": "100 W SSB, 2 dBi, boligstrøk-støy (-145 dBW), krav SNR 45 dB-Hz",
    }
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return meta


def main(argv: list[str]) -> int:
    if len(argv) not in (3, 4):
        print("Bruk: python -m radiovaer.voacap <itshfbc-mappe> <utmappe> [ssn]", file=sys.stderr)
        return 2
    if len(argv) == 4:
        ssn = float(argv[3])
    else:
        from .swpc import SwpcClient
        idx = SwpcClient().fetch()
        if idx.source == "reserve":
            print("NOAA SWPC svarte ikke, så VOACAP-tabellene beregnes ikke.", file=sys.stderr)
            return 1
        ssn = model.ssn_from_sfi(idx.sfi)
    meta = build(Path(argv[1]), Path(argv[2]), ssn, datetime.now(timezone.utc))
    print(f"Skrev VOACAP-tabeller: {len(meta['lats'])} breddegrader, SSN {meta['ssn']}, måned {meta['month']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
