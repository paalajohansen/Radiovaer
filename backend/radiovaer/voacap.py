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

from . import model

# Båndene VOACAP dekker (2–30 MHz). 160 m og 6 m regnes med den enkle modellen.
BANDS = [b for b in model.BANDS if 2 <= b.mhz <= 30]

# Retninger og avstand per avstandsklasse. Kretsene går fra rutepunktet til
# punkter i disse retningene, og klassen får snittet av de beste halvparten.
DIRECTIONS = {
    "nvis": (200, [0, 90, 180, 270]),
    "eu": (1300, [0, 45, 90, 135, 180, 225, 270, 315]),
    "dx": (6500, [0, 45, 90, 135, 180, 225, 270, 315]),
}

# Lavere SNR enn dette lagres som dette, så filene holder seg små.
SNR_FLOOR = -10

LATS = list(range(-70, 81, 5))
LONS = list(range(-180, 180, 10))

# Typisk amatørstasjon: 100 W SSB, enkel antenne, boligstrøk-støy.
SYSTEM_CARD = "SYSTEM       1. 145. 3.00  90. 45.0 3.00 0.10"
TX_ANTENNA = "ANTENNA       1    1    2   30     2.000[samples/sample.00    ]  0.0    0.1000"
RX_ANTENNA = "ANTENNA       2    2    2   30     2.000[samples/sample.00    ]  0.0    0.0000"


def destination(lat: float, lon: float, az: float, km: float) -> tuple[float, float]:
    """Punktet `km` unna i retning `az` (grader fra nord) langs storsirkel."""
    d = km / 6371.0
    p1, l1, a = lat * model.RAD, lon * model.RAD, az * model.RAD
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(a))
    l2 = l1 + math.atan2(math.sin(a) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    lon2 = (l2 / model.RAD + 540) % 360 - 180
    return p2 / model.RAD, lon2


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


def parse_output(text: str) -> list[dict]:
    """Leser METHOD 30-utdata til én oppføring per krets.

    Hver oppføring har `muf` (24 verdier) og `snr` (24 lister med median SNR i
    dB-Hz per bånd i BANDS), indeksert etter UTC-time 0–23.
    """
    hours: list[tuple[int, float, list[float]]] = []
    pending = None
    for line in text.splitlines():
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


def run_deck(itshfbc: Path, text: str, voacapl: str = "voacapl") -> str:
    # voacapl skriver mellomfiler i kjøremappa, så parallelle kjøringer får hver sin.
    with tempfile.TemporaryDirectory(dir=itshfbc) as run_dir:
        Path(run_dir, "in.dat").write_text(text, encoding="latin-1")
        subprocess.run([voacapl, "--run-dir=" + run_dir, str(itshfbc), "in.dat", "out.txt"],
                       check=True, capture_output=True, timeout=600)
        return Path(run_dir, "out.txt").read_text(encoding="latin-1")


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


def compute_row(itshfbc: Path, lat: float, year: int, month: int, ssn: float, voacapl: str = "voacapl") -> dict:
    """Alle rutepunkter langs én breddegrad."""
    circuits, index = [], []
    for lon in LONS:
        for pid, (km, azs) in DIRECTIONS.items():
            for az in azs:
                circuits.append((lat, lon, *destination(lat, lon, az, km)))
                index.append((lon, pid))
    results = parse_output(run_deck(itshfbc, deck(year, month, ssn, circuits), voacapl))
    if len(results) != len(circuits):
        raise ValueError(f"Fikk {len(results)} kretser fra VOACAP, ventet {len(circuits)}")
    points = []
    for lon in LONS:
        paths = {}
        for pid in DIRECTIONS:
            paths[pid] = aggregate([r for r, (lo, p) in zip(results, index) if lo == lon and p == pid])
        points.append({"lon": lon, "paths": paths})
    return {"lat": lat, "points": points}


def row_file(lat: int) -> str:
    return f"lat{lat}.json"


def build(itshfbc: Path, out: Path, ssn: float, now: datetime, voacapl: str = "voacapl", workers: int = 0) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    ssn = round(ssn)
    workers = workers or os.cpu_count() or 2
    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(lambda lat: compute_row(itshfbc, lat, now.year, now.month, ssn, voacapl), LATS))
    for row in rows:
        (out / row_file(row["lat"])).write_text(json.dumps(row, separators=(",", ":")), encoding="utf-8")
    meta = {
        "generated_at": now.isoformat().replace("+00:00", "Z"),
        "year": now.year, "month": now.month, "ssn": ssn,
        "lats": LATS, "lons": LONS,
        "bands": [b.name for b in BANDS],
        "paths": {pid: {"km": km, "azimuths": azs} for pid, (km, azs) in DIRECTIONS.items()},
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
