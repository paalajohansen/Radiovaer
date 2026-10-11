"""Henter romvær fra NOAA og skriver det som statisk JSON for nettsiden.

Kjøres av GitHub Actions hver time før filene publiseres:

    python -m radiovaer.static_build ../frontend/data/indices.json

Avslutter med feilkode hvis NOAA ikke svarte i det hele tatt, slik at
publiseringen hopper over og serveren beholder forrige gode fil.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from . import model
from .swpc import SwpcClient


def indices_json(client: SwpcClient) -> dict:
    idx = client.fetch()
    data = idx.to_json()
    data["ssn"] = round(model.ssn_from_sfi(idx.sfi))
    return data


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("Bruk: python -m radiovaer.static_build <utfil.json>", file=sys.stderr)
        return 2
    data = indices_json(SwpcClient())
    if data["source"] == "reserve":
        print("NOAA SWPC svarte ikke: " + "; ".join(data["errors"]), file=sys.stderr)
        return 1
    out = Path(argv[1])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Skrev {out}: SFI {data['sfi']}, Kp {data['kp_now']}, kilde {data['source']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
