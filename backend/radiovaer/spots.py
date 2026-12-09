"""Faktiske spotter fra flere kilder enn WSPR, samlet i celler som `wsprnow.py`.

Kildene, med hvordan SNR regnes om til dB-Hz ved 100 W (målet modellen bruker):

- **PSKReporter** (`pskr`): FT8-mottak der sender eller mottaker er i en bestemt
  4-tegns lokatorrute. SNR i 2500 Hz + 34, og effekten antas å være 100 W
  (den er ikke kjent). PSKReporter ber om høyst én henting per fem minutter for
  samme data, så serveren henter hver rute høyst hvert tiende minutt.
- **Reverse Beacon Network** (`rbn`): CW-skimmere over hele verden, via HamQTH
  sitt API (`/api/v2/rbn`), med posisjon for skimmerne og de hørte stasjonene.
  Skimmer-SNR er i en smalere båndbredde (omtrent 500 Hz → +27 dB), og de som
  kaller CQ på CW er ofte sterkere enn 100 W og en enkel antenne, så det trekkes
  fra 5 dB: SNR + 22.
- **DX-cluster** (`dxc`): spotter lagt inn av folk, via HamQTH (`/api/v2/spots`).
  Ingen SNR, så de sier bare at båndet går, og de teller halvt i modellen.

Hver spot telles i begge ender (hos sender og mottaker), og endene samles i
celler på 2° × 4° per bånd: `act` er antall ulike stasjoner i cellen på båndet,
og per avstandsklasse antall stasjoner med spotter på den avstanden og median SNR
(eller null). Cellene har "src" med kilden.

I tillegg samles spotparene i "links" (`build_links`): hvilke steder som faktisk
har hørt hverandre, til prognosen mot et valgt mål.

    data/spots.json  ←  fetch_spots()

Når hver stasjons typiske nivå er kjent (data/calib/stations.json, lært på
serveren av frontend/api/v1/lib/stations.php), trekkes senderens og mottakerens
nivå fra SNR før cellene bygges, og cellen får `nrm`: antall rapporter der minst
én av stasjonene var kjent.

Serveren (frontend/api/v1/lib/spots.php) gjør det samme live for stedet som
spørres om, med PSKReporter for lokatorruten stedet ligger i.
"""

from __future__ import annotations

import json
import math
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import httpx

from .model import distance_km
from .validate import PATH_KM

UA = "radiovaer/0.1 (lb7pj.no/radiovaer)"
CELL_DEG = (2, 4)
PSKR_URL = "https://retrieve.pskreporter.info/query"
PSKR_WINDOW_S = 900
RBN_URL = "https://www.hamqth.com/api/v2/rbn"
RBN_WINDOW_S = 900
DXC_URL = "https://www.hamqth.com/api/v2/spots"
DXC_WINDOW_S = 3600
# SNR → dB-Hz ved 100 W, per kilde (se over).
PSKR_DBHZ = 34
RBN_DBHZ = 22

# Båndgrenser i kHz.
BAND_KHZ = [("160m", 1800, 2000), ("80m", 3500, 4000), ("60m", 5250, 5450), ("40m", 7000, 7300),
            ("30m", 10100, 10150), ("20m", 14000, 14350), ("17m", 18068, 18168), ("15m", 21000, 21450),
            ("12m", 24890, 24990), ("10m", 28000, 29700), ("6m", 50000, 54000)]


def band_of(khz: float) -> str | None:
    for name, lo, hi in BAND_KHZ:
        if lo <= khz <= hi:
            return name
    return None


def locator_latlon(loc: str) -> tuple[float, float] | None:
    """Midten av en Maidenhead-lokator med 4 eller 6 tegn (lengre kuttes til 6)."""
    loc = (loc or "").strip()
    if len(loc) < 4:
        return None
    a, b, c, d = loc[0].upper(), loc[1].upper(), loc[2], loc[3]
    if not ("A" <= a <= "R" and "A" <= b <= "R" and c.isdigit() and d.isdigit()):
        return None
    lon = (ord(a) - 65) * 20 + int(c) * 2 - 180
    lat = (ord(b) - 65) * 10 + int(d) - 90
    if len(loc) >= 6:
        e, f = loc[4].lower(), loc[5].lower()
        if "a" <= e <= "x" and "a" <= f <= "x":
            return _r(lat + (ord(f) - 97 + 0.5) / 24, 4), _r(lon + (ord(e) - 97 + 0.5) / 12, 4)
    return lat + 0.5, lon + 1.0


def path_of(km: float) -> str | None:
    for p, (lo, hi) in PATH_KM.items():
        if lo <= km <= hi:
            return p
    return None


def _r(x: float, nd: int) -> float:
    """Avrunding med halve bort fra null, likt i PHP (Pythons round runder halve til partall)."""
    f = 10 ** nd
    return math.copysign(math.floor(abs(x) * f + 0.5), x) / f


def load_stations(path: Path | str) -> dict | None:
    """Stasjonsnivåene fra stations.json (feltet "sources"), eller None."""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d.get("sources") if isinstance(d, dict) and isinstance(d.get("sources"), dict) else None


def station_offset(stations: dict | None, src: str, role: str, call: str, band: str) -> float | None:
    """Nivået til en stasjon (rolle "t" sender, "r" mottaker) på et bånd, eller None når den ikke er kjent."""
    e = ((stations or {}).get(src) or {}).get(role, {}).get(call.strip().upper()[:16])
    if not isinstance(e, dict):
        return None
    return float(e.get(band, e["*"]))


def normalize(stations: dict | None, src: str, band: str, tx: str, rx: str, snr: float) -> tuple[float, bool]:
    """SNR med senderens og mottakerens kjente nivå trukket fra, og om minst én av dem var kjent."""
    ot = station_offset(stations, src, "t", tx, band)
    orx = station_offset(stations, src, "r", rx, band)
    return _r(snr - (ot or 0.0) - (orx or 0.0), 1), ot is not None or orx is not None


def normalize_reports(reports: list[tuple], src: str, stations: dict | None) -> list[tuple]:
    """Rapportene med normalisert SNR (som i build_cells), til build_links."""
    if stations is None:
        return reports
    return [(*r[:7], None if r[7] is None else normalize(stations, src, r[0], r[3], r[6], float(r[7]))[0])
            for r in reports]


def build_cells(reports: list[tuple], src: str, stations: dict | None = None) -> list[dict]:
    """Celler som i wsprnow.cells, fra rapporter (bånd, lat1, lon1, kall1, lat2, lon2, kall2, dB-Hz eller None).

    Med `stations` (stations.json) normaliseres SNR, og cellen får "nrm".
    """
    acc: dict[tuple, dict] = {}
    for band, la1, lo1, k1, la2, lo2, k2, snr in reports:
        p = path_of(distance_km(la1, lo1, la2, lo2))
        known = False
        if stations is not None and snr is not None:
            snr, known = normalize(stations, src, band, k1, k2, float(snr))
        for la, lo, k in ((la1, lo1, k1), (la2, lo2, k2)):
            key = (band, math.floor(la / CELL_DEG[0]), math.floor(lo / CELL_DEG[1]))
            c = acc.setdefault(key, {"band": band, "lat": 0.0, "lon": 0.0, "n": 0, "nrm": 0, "act": set(), "p": {}})
            c["lat"] += la
            c["lon"] += lo
            c["n"] += 1
            c["nrm"] += known
            c["act"].add(k)
            if p:
                q = c["p"].setdefault(p, {"st": set(), "snr": []})
                q["st"].add(k)
                if snr is not None:
                    q["snr"].append(snr)
    out = []
    for c in acc.values():
        cell = {"src": src, "band": c["band"], "lat": _r(c["lat"] / c["n"], 2),
                "lon": _r(c["lon"] / c["n"], 2), "act": len(c["act"]) if src != "dxc" else 0}
        for p, q in c["p"].items():
            s = sorted(q["snr"])
            cell[p] = [len(q["st"]), float(s[len(s) // 2]) if s else None]
        if stations is not None:
            cell["nrm"] = c["nrm"]
        out.append(cell)
    return sorted(out, key=lambda c: (c["band"], -c["act"], c["lat"], c["lon"]))


# Kortere spotpar enn dette tas ikke med i "links" (målet er da nær-avstanden).
LINK_MIN_KM = 400.0


def build_links(reports: list[tuple], src: str) -> list[dict]:
    """Spotpar mellom to celler på 2° × 4°, for prognosen mot et valgt mål (`model.target_spots`).

    Rapportene er som i `build_cells`. Hvert par av celler per bånd blir én lenke
    {"src", "band", "a": [lat, lon], "b": [lat, lon], "n", "snr"}: snittposisjonen
    i hver ende, antall ulike par av stasjoner og median dB-Hz (eller None). Enden
    i cellen som sorterer først, er "a"; retningen spiller ingen rolle (en sti går
    begge veier).
    """
    acc: dict[tuple, dict] = {}
    for band, la1, lo1, k1, la2, lo2, k2, snr in reports:
        if distance_km(la1, lo1, la2, lo2) < LINK_MIN_KM:
            continue
        e1 = ((math.floor(la1 / CELL_DEG[0]), math.floor(lo1 / CELL_DEG[1])), la1, lo1, k1)
        e2 = ((math.floor(la2 / CELL_DEG[0]), math.floor(lo2 / CELL_DEG[1])), la2, lo2, k2)
        if e2[0] < e1[0]:
            e1, e2 = e2, e1
        x = acc.setdefault((band, e1[0], e2[0]), {"band": band, "a": [0.0, 0.0], "b": [0.0, 0.0], "m": 0,
                                                   "pairs": set(), "snr": []})
        x["a"][0] += e1[1]
        x["a"][1] += e1[2]
        x["b"][0] += e2[1]
        x["b"][1] += e2[2]
        x["m"] += 1
        x["pairs"].add((e1[3], e2[3]))
        if snr is not None:
            x["snr"].append(snr)
    out = []
    for x in acc.values():
        s = sorted(x["snr"])
        out.append({"src": src, "band": x["band"], "a": [_r(x["a"][0] / x["m"], 2), _r(x["a"][1] / x["m"], 2)],
                    "b": [_r(x["b"][0] / x["m"], 2), _r(x["b"][1] / x["m"], 2)], "n": len(x["pairs"]),
                    "snr": float(s[len(s) // 2]) if s else None})
    return sorted(out, key=lambda x: (x["band"], -x["n"], x["a"], x["b"]))


# ---------- PSKReporter ----------

def pskr_reports(xml: str, since: int | None = None, until: int | None = None) -> list[tuple]:
    out = []
    for r in ET.fromstring(xml).iter("receptionReport"):
        a = r.attrib
        t = int(a.get("flowStartSeconds", "0"))
        if (since is not None and t < since) or (until is not None and t >= until):
            continue
        band = band_of(int(a.get("frequency", "0")) / 1000)
        p1, p2 = locator_latlon(a.get("senderLocator", "")), locator_latlon(a.get("receiverLocator", ""))
        if not band or not p1 or not p2 or "sNR" not in a:
            continue
        out.append((band, *p1, a.get("senderCallsign", ""), *p2, a.get("receiverCallsign", ""),
                    float(int(a["sNR"]) + PSKR_DBHZ)))
    return out


def pskr_url(square: str, window_s: int = PSKR_WINDOW_S) -> str:
    return f"{PSKR_URL}?callsign={square}&modify=grid&flowStartSeconds=-{window_s}&mode=FT8&rronly=1&noactive=1"


# ---------- HamQTH: Reverse Beacon Network og DX-cluster ----------

def _positions(data: dict) -> dict[str, tuple[float, float]]:
    return {l["call"].upper(): (float(l["lat"]), float(l["lon"]))
            for l in data.get("locations", []) if l.get("lat") is not None and l.get("lon") is not None}


def rbn_reports(data: dict, min_age: int = 0) -> list[tuple]:
    """Én rapport per skimmer som hørte et signal. min_age hopper over signaler som er nyere."""
    pos, out = _positions(data), []
    for s in data.get("spots", []):
        if int(s.get("age", 0)) < min_age:
            continue
        band, dx = band_of(float(s["freq"])), pos.get(s["dxcall"].upper())
        if not band or not dx:
            continue
        for k in s.get("skimmers", []):
            rx = pos.get(k["call"].upper())
            if rx:
                out.append((band, *dx, s["dxcall"], *rx, k["call"], float(k["snr"] + RBN_DBHZ)))
    return out


def dxc_reports(data: dict, since: datetime, until: datetime | None = None) -> list[tuple]:
    pos, out = _positions(data), []
    for s in data.get("spots", []):
        t = datetime.fromisoformat(s["time"].replace("Z", "+00:00"))
        if t < since or (until is not None and t >= until):
            continue
        band, dx, rx = band_of(float(s["freq"])), pos.get(s["dxcall"].upper()), pos.get(s["spotter"].upper())
        if band and dx and rx:
            out.append((band, *dx, s["dxcall"], *rx, s["spotter"], None))
    return out


def fetch_rbn(client: httpx.Client, now: datetime, stations: dict | None = None) -> dict:
    r = client.get(RBN_URL, params={"maxAge": RBN_WINDOW_S, "modes": "CW", "include": "locations"})
    r.raise_for_status()
    reps = rbn_reports(r.json())
    return {"time": _iso(now), "window_min": RBN_WINDOW_S // 60, "cells": build_cells(reps, "rbn", stations),
            "links": build_links(normalize_reports(reps, "rbn", stations), "rbn")}


def fetch_dxc(client: httpx.Client, now: datetime, stations: dict | None = None) -> dict:
    r = client.get(DXC_URL, params={"limit": 200, "include": "locations"})
    r.raise_for_status()
    since = datetime.fromtimestamp(now.timestamp() - DXC_WINDOW_S, timezone.utc)
    reps = dxc_reports(r.json(), since)
    return {"time": _iso(now), "window_min": DXC_WINDOW_S // 60,
            "cells": build_cells(reps, "dxc"), "links": build_links(reps, "dxc")}


def _iso(t: datetime) -> str:
    return t.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def fetch_spots(client: httpx.Client | None = None, now: datetime | None = None,
                stations: dict | None = None) -> dict:
    """RBN og DX-cluster for hele verden (PSKReporter hentes bare live per lokatorrute på serveren).

    `stations` er stasjonsnivåene fra stations.json (se load_stations), som normaliserer RBN.
    """
    client = client or httpx.Client(timeout=60, headers={"User-Agent": UA})
    now = now or datetime.now(timezone.utc)
    sources, cells, links = {}, [], []
    for name, fetch in (("rbn", fetch_rbn), ("dxc", fetch_dxc)):
        try:
            d = fetch(client, now, stations)
        except Exception as e:  # noqa: BLE001 - de andre kildene kan fortsatt brukes
            print(f"Fikk ikke hentet {name}: {e}", file=sys.stderr)
            continue
        sources[name] = {"time": d["time"], "window_min": d["window_min"], "cells": len(d["cells"]),
                         "links": len(d["links"])}
        nrm = sum(c.get("nrm", 0) for c in d["cells"])
        if nrm:
            sources[name]["normalized"] = nrm
        cells += d["cells"]
        links += d["links"]
    return {"time": _iso(now), "source": "Reverse Beacon Network og DX-cluster via HamQTH",
            "sources": sources, "cells": cells, "links": links, "link_srcs": sorted(sources)}


def summary(data: dict) -> str:
    return ", ".join(f"{k}: {v['cells']} celler" for k, v in data["sources"].items()) or "ingen kilder"
