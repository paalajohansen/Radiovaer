"""Henter romvær og ionosondemålinger og skriver dem som statisk JSON for nettsiden.

Kjøres av GitHub Actions hver time før filene publiseres:

    python -m radiovaer.static_build ../frontend/data [forrige ionosonde_history.json, sti eller URL]

Skriver `indices.json` (NOAA SWPC, med solvinden ved L1, GFZ Potsdam som reserve for Kp og
F10.7 og CME-er på vei fra NASA DONKI), `ionosondes.json` (målt foF2 med døgnprofil, fra KC2G og DIAS),
`ionosonde_history.json` (målingene de siste døgnene, se ionosondes.py),
`wspr.json` (hvilke bånd som gikk siste time, fra WSPR-spotter),
`spots.json` (det samme fra Reverse Beacon Network og DX-cluster),
`ovation.json` (NOAAs nordlysvarsel, for nordlysdempning langs banen) og `tec.json`
(siste TEC-kart fra GNSS, NOAA GloTEC; se tec.py) og `riometer.json` (målt nordlys- og
PCA-dempning fra riometeret i Lycksele, med medianene bak stille dag-kurven i
`riometer_history.json` i samme mappe som forrige ionosondehistorikk). Avslutter
med feilkode hvis NOAA ikke svarte i det hele tatt, slik at publiseringen
hopper over datafilene og serveren beholder forrige gode versjon. Feiler bare
ionosondene, skrives indeksene likevel, og siden viser ren modell.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx

from . import model
from . import dias as diassrc
from . import es as essrc
from .es import fetch_es
from .donki import apply_calib as apply_cme_calib, fetch_cme
from .events import fetch_events
from . import gfz as gfzsrc
from .gfz import fetch_gfz
from .ionosondes import fetch_export, fetch_raw, stations_with_profiles, update_history
from .ovation import fetch_ovation, summary as ovation_summary
from . import riometer as riosrc
from .solarwind import fetch_solarwind
from .swpc import SwpcClient
from . import spots as spotsrc
from . import tec as tecsrc
from .wsprnow import fetch_wspr, summary


def indices_json(client: SwpcClient) -> dict:
    idx = client.fetch()
    now = datetime.now(timezone.utc)
    # GFZ Potsdam (offisiell Kp, Hp30 hver halvtime og F10.7) fyller inn det NOAA ikke leverte.
    try:
        g = fetch_gfz(now=now)
    except Exception as e:  # noqa: BLE001 - NOAA alene holder
        g = {"errors": [f"gfz: {e}"]}
    used = gfzsrc.apply_backup(idx, g, now)
    data = idx.to_json()
    data["errors"] = data["errors"] + g.pop("errors", [])
    data["gfz"] = ({**g, "used": used} if g.get("source") else None)
    data["ssn"] = round(model.ssn_from_sfi(idx.sfi))
    # Røntgen, protoner og estimert Kp er tillegg: feiler de, blir feltene null.
    ev = fetch_events()
    for key in ("xray", "protons", "kp_estimate"):
        data[key] = ev.get(key)
    data["errors"] = data["errors"] + ev.get("errors", [])
    try:
        data["es"] = fetch_es()
    except Exception as e:  # noqa: BLE001 - siden virker uten Es-spotter
        data["es"] = None
        data["errors"].append(f"es: {e}")
    # Solvinden ved L1 gir tidlig varsel om at Kp stiger (se solarwind.py).
    try:
        data["solar_wind"] = fetch_solarwind()
    except Exception as e:  # noqa: BLE001 - siden virker uten stormvarsel
        data["solar_wind"] = None
        data["errors"].append(f"solvind: {e}")
    # CME-er på vei mot jorda (NASA CCMC DONKI, WSA-ENLIL), for Kp døgn i forveien.
    try:
        data["cme"] = fetch_cme(now=now)
    except Exception as e:  # noqa: BLE001 - siden virker uten
        data["cme"] = None
        data["errors"].append(f"donki: {e}")
    # Uten NOAAs Kp fra minuttdata gir siste Hp30 fra GFZ et ferskt «nå».
    if not data["kp_estimate"]:
        data["kp_estimate"] = gfzsrc.kp_estimate(data["gfz"], now)
    if data["kp_estimate"] and data["source"] != "reserve":
        data["kp_now"] = data["kp_estimate"]["kp"]
    return data


def _write(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def read_previous(src: str | None) -> dict | None:
    """Forrige historikk fra en fil eller en URL; None hvis den ikke finnes eller er ødelagt."""
    if not src:
        return None
    try:
        if src.startswith("http"):
            r = httpx.get(src, timeout=30, follow_redirects=True)
            r.raise_for_status()
            return r.json()
        return json.loads(Path(src).read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001 - da bygges historikken opp på nytt
        print(f"Fant ikke forrige ionosondehistorikk ({src}): {e}", file=sys.stderr)
        return None


def ionosondes(out: Path, data: dict, prev_src: str | None) -> list | None:
    """Skriver ionosondes.json og historikken; svarer med radene (KC2G pluss DIAS der
    KC2G mangler, se dias.py), som også gir foEs."""
    from .validate import kp_function
    now = datetime.now(timezone.utc)
    prev = read_previous(prev_src)
    kp = kp_function(data)

    def plaus(lat: float, lon: float, t: datetime) -> float:
        return model.iono(lat, lon, t, data["sfi"], kp(t)).fof2

    raw, recent, sources = None, {}, []
    try:
        raw = fetch_raw()
        sources.append("GIRO/INGV via prop.kc2g.com")
    except Exception as e:  # noqa: BLE001 - da brukes DIAS alene
        print(f"Fikk ikke hentet ionosondedata fra KC2G: {e}", file=sys.stderr)
    try:
        recent = diassrc.fetch_recent(now=now, plaus=plaus)
    except Exception as e:  # noqa: BLE001 - siden virker uten DIAS
        print(f"Fikk ikke hentet ionosondedata fra DIAS: {e}", file=sys.stderr)
    if raw is None and not recent:
        # Behold forrige historikk, så den ikke slettes på serveren ved neste opplasting.
        if prev:
            (out / "ionosonde_history.json").write_text(json.dumps(prev, separators=(",", ":")), encoding="utf-8")
        return None
    hist = update_history(prev, raw or [], now, fetch_export() if raw is not None else None)
    hist = diassrc.fill_history(hist, prev, recent, raw or [], now, diassrc.fetch_history(), hist["days"], plaus)
    merged = diassrc.merge(raw or [], recent, now)
    used = sorted({(r.get("station") or {}).get("code") for r in merged if r.get("source") == "dias"} - {None})
    if used:
        sources.append("DIAS (NOA): " + ", ".join(used))
    (out / "ionosonde_history.json").write_text(json.dumps(hist, separators=(",", ":")), encoding="utf-8")
    stations = stations_with_profiles(merged, hist, now, data["sfi"], kp)
    _write(out / "ionosondes.json", {
        "fetched_at": now.isoformat().replace("+00:00", "Z"),
        "source": ", ".join(sources),
        "profile_days": model.PROFILE_DAYS,
        "stations": stations,
    })
    n_prof = sum(1 for s in stations if s.get("profile"))
    print(f"Skrev ionosondes.json: {len(stations)} ionosonder, {n_prof} med døgnprofil, fra DIAS: {used or 'ingen'} "
          f"(historikk {'videreført' if prev else 'bygd på nytt'}, {len(hist['stations'])} ionosonder)")
    return merged


def write_tec(out: Path) -> None:
    """TEC-kart fra GNSS. Feiler det, skrives ingen fil, og publiseringen sletter den
    gamle; et kart over et par timer gammelt brukes uansett ikke (model.TEC_MAX_AGE_H)."""
    try:
        grid = tecsrc.fetch_latest()
        (out / "tec.json").write_text(json.dumps(grid, separators=(",", ":")), encoding="utf-8")
        print(f"Skrev tec.json: {tecsrc.summary(grid)}, {(out / 'tec.json').stat().st_size // 1024} kB")
    except Exception as e:  # noqa: BLE001 - siden virker uten TEC
        print(f"Fikk ikke hentet TEC-kart: {e}", file=sys.stderr)


def write_riometer(out: Path, prev_src: str | None) -> None:
    """riometer.json og historikken bak stille dag-kurven. Forrige historikk ligger ved siden av
    forrige ionosondehistorikk (nettmappens data/). Svarer ikke IRF, skrives den forrige videre."""
    now = datetime.now(timezone.utc)
    prev = None
    if prev_src and not prev_src.startswith("http"):
        try:
            prev = json.loads((Path(prev_src).parent / "riometer_history.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prev = None
    try:
        hist, errors = riosrc.update_history(prev, now)
    except Exception as e:  # noqa: BLE001 - siden virker uten riometeret
        hist, errors = prev, [f"riometer: {e}"]
    if hist:
        (out / "riometer_history.json").write_text(json.dumps(hist, separators=(",", ":")), encoding="utf-8")
    for e in errors:
        print(f"Riometeret: {e}", file=sys.stderr)
    if not hist:
        print("Fikk ikke hentet riometeret i Lycksele", file=sys.stderr)
        return
    rio = riosrc.build(hist, now)
    _write(out / "riometer.json", rio)
    print(f"Skrev riometer.json: {riosrc.summary(rio)}")


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print("Bruk: python -m radiovaer.static_build <datamappe> [forrige ionosonde_history.json]", file=sys.stderr)
        return 2
    out = Path(argv[1])
    data = indices_json(SwpcClient())
    if data["source"] == "reserve":
        print("NOAA SWPC svarte ikke: " + "; ".join(data["errors"]), file=sys.stderr)
        return 1
    out.mkdir(parents=True, exist_ok=True)
    # Det kalibreringen har lært om ENLIL-anslagene (calib/calibration.json "cme", calib_cme.php).
    try:
        cal = json.loads((out / "calib" / "calibration.json").read_text(encoding="utf-8")).get("cme")
        data["cme"] = apply_cme_calib(data["cme"], cal)
    except FileNotFoundError:
        pass
    except Exception as e:  # noqa: BLE001 - ulært er også greit
        print(f"Fikk ikke brukt CME-kalibreringen: {e}", file=sys.stderr)
    _write(out / "indices.json", data)
    print(f"Skrev indices.json: SFI {data['sfi']}, Kp {data['kp_now']}, kilde {data['source']}, "
          f"røntgen {data['xray'] and data['xray']['flux']}, protoner {data['protons'] and data['protons']['flux']}, "
          f"Es-celler {data['es'] and len(data['es']['cells'])}, solvind {data['solar_wind']}, "
          f"GFZ {data['gfz'] and (data['gfz']['hp30_now'], data['gfz']['used'])}, "
          f"CME {data['cme'] and [(a['eta'], a['kp']) for a in data['cme']['arrivals']]}")
    raw = None
    try:
        raw = ionosondes(out, data, argv[2] if len(argv) == 3 else None)
    except Exception as e:  # noqa: BLE001 - siden virker uten ionosondedata
        print(f"Fikk ikke laget ionosondes.json: {e}", file=sys.stderr)
    # Feiler WSPR, skrives ingen fil; publiseringen sletter da den gamle, så
    # siden aldri justerer etter spotter som er flere timer gamle.
    try:
        wspr = fetch_wspr()
        (out / "wspr.json").write_text(json.dumps(wspr, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"Skrev wspr.json: {summary(wspr)}, {(out / 'wspr.json').stat().st_size // 1024} kB")
    except Exception as e:  # noqa: BLE001 - siden virker uten WSPR-justering
        print(f"Fikk ikke hentet WSPR-spotter: {e}", file=sys.stderr)
    # RBN og DX-cluster (PSKReporter hentes bare live på serveren, per lokatorrute).
    # RBN normaliseres med stasjonsnivåene serveren har lært (calib/stations.json,
    # hentet av publiseringen før dette steget), når de finnes.
    sp = None
    try:
        sp = spotsrc.fetch_spots(stations=spotsrc.load_stations(out / "calib" / "stations.json"))
        if sp["sources"]:
            (out / "spots.json").write_text(json.dumps(sp, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            print(f"Skrev spots.json: {spotsrc.summary(sp)}, {(out / 'spots.json').stat().st_size // 1024} kB")
    except Exception as e:  # noqa: BLE001 - siden virker uten
        print(f"Fikk ikke hentet RBN/DX-cluster: {e}", file=sys.stderr)
    # Sporadisk E: Es-cellene fra WSPR får også spotparene fra RBN/DX-cluster og foEs fra ionosondene.
    try:
        data["es"] = essrc.add_sources(data["es"], sp, raw)
        _write(out / "indices.json", data)
        print(f"Sporadisk E: {data['es']['sources']} celler, {len(data['es']['sondes'])} ionosonder med foEs")
    except Exception as e:  # noqa: BLE001 - indices.json fra før er fortsatt gyldig
        print(f"Fikk ikke lagt til Es fra spotter og ionosonder: {e}", file=sys.stderr)
    # Nordlysvarselet: uten fil regner modellen ovalen ut fra Kp.
    try:
        ov = fetch_ovation()
        (out / "ovation.json").write_text(json.dumps(ov, separators=(",", ":")), encoding="utf-8")
        print(f"Skrev ovation.json: {ovation_summary(ov)}, {(out / 'ovation.json').stat().st_size // 1024} kB")
    except Exception as e:  # noqa: BLE001 - siden virker uten OVATION
        print(f"Fikk ikke hentet OVATION-nordlysvarselet: {e}", file=sys.stderr)
    write_tec(out)
    write_riometer(out, argv[2] if len(argv) == 3 else None)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
