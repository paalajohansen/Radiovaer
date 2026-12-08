"""Henter romvær og ionosondemålinger og skriver dem som statisk JSON for nettsiden.

Kjøres av GitHub Actions hver time før filene publiseres:

    python -m radiovaer.static_build ../frontend/data

Skriver `indices.json` (NOAA SWPC), `ionosondes.json` (målt foF2) og
`wspr.json` (hvilke bånd som gikk siste time, fra WSPR-spotter) og
`spots.json` (det samme fra Reverse Beacon Network og DX-cluster). Avslutter
med feilkode hvis NOAA ikke svarte i det hele tatt, slik at publiseringen
hopper over datafilene og serveren beholder forrige gode versjon. Feiler bare
ionosondene, skrives indeksene likevel, og siden viser ren modell.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import model
from .es import fetch_es
from .events import fetch_events
from .ionosondes import fetch_stations
from .swpc import SwpcClient
from . import spots as spotsrc
from .wsprnow import fetch_wspr, summary


def indices_json(client: SwpcClient) -> dict:
    idx = client.fetch()
    data = idx.to_json()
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
    if data["kp_estimate"] and data["source"] != "reserve":
        data["kp_now"] = data["kp_estimate"]["kp"]
    return data


def _write(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("Bruk: python -m radiovaer.static_build <datamappe>", file=sys.stderr)
        return 2
    out = Path(argv[1])
    data = indices_json(SwpcClient())
    if data["source"] == "reserve":
        print("NOAA SWPC svarte ikke: " + "; ".join(data["errors"]), file=sys.stderr)
        return 1
    out.mkdir(parents=True, exist_ok=True)
    _write(out / "indices.json", data)
    print(f"Skrev indices.json: SFI {data['sfi']}, Kp {data['kp_now']}, kilde {data['source']}, "
          f"røntgen {data['xray'] and data['xray']['flux']}, protoner {data['protons'] and data['protons']['flux']}, "
          f"Es-celler {data['es'] and len(data['es']['cells'])}")
    try:
        stations = fetch_stations()
        _write(out / "ionosondes.json", {
            "fetched_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "source": "GIRO/INGV via prop.kc2g.com",
            "stations": stations,
        })
        print(f"Skrev ionosondes.json: {len(stations)} ionosonder")
    except Exception as e:  # noqa: BLE001 - siden virker uten ionosondedata
        print(f"Fikk ikke hentet ionosondedata: {e}", file=sys.stderr)
    # Feiler WSPR, skrives ingen fil; publiseringen sletter da den gamle, så
    # siden aldri justerer etter spotter som er flere timer gamle.
    try:
        wspr = fetch_wspr()
        (out / "wspr.json").write_text(json.dumps(wspr, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"Skrev wspr.json: {summary(wspr)}, {(out / 'wspr.json').stat().st_size // 1024} kB")
    except Exception as e:  # noqa: BLE001 - siden virker uten WSPR-justering
        print(f"Fikk ikke hentet WSPR-spotter: {e}", file=sys.stderr)
    # RBN og DX-cluster (PSKReporter hentes bare live på serveren, per lokatorrute).
    try:
        sp = spotsrc.fetch_spots()
        if sp["sources"]:
            (out / "spots.json").write_text(json.dumps(sp, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            print(f"Skrev spots.json: {spotsrc.summary(sp)}, {(out / 'spots.json').stat().st_size // 1024} kB")
    except Exception as e:  # noqa: BLE001 - siden virker uten
        print(f"Fikk ikke hentet RBN/DX-cluster: {e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
