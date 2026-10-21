"""Midlertidig: nær-avstanden de siste timene, med dagens ionosondemålinger."""
import json, sys, time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
import httpx
from radiovaer import model, validate, ionosondes

data = Path(sys.argv[1])
c = httpx.Client(timeout=60, headers={"User-Agent": "radiovaer/0.1 (lb7pj.no/radiovaer)"})
now = datetime.now(timezone.utc)
raw = c.get(ionosondes.STATIONS_URL).json()
indices = json.loads((data / "indices.json").read_text())
rows, vmeta = validate.load_voacap_rows(data)
kp = validate.kp_function(indices)
vc = model.voacap_at(59.91, 10.75, rows)
print("VOACAP nær-MUF Oslo (SSN", vmeta["ssn"], "):", {h: round(vc["nvis"]["muf"][h], 2) for h in range(14, 24)})
stations = ionosondes.parse_stations(raw, now)
nc = model.nowcast_paths(59.91, 10.75, now, stations, indices["sfi"], kp)
print("nær-korreksjon Oslo:", nc["nvis"]["factor"], [(s["code"], s["fof2"], s["model"], s["km"]) for s in nc["nvis"]["stations"]])
start = now.replace(minute=0, second=0, microsecond=0)
corr = {p: x["factor"] for p, x in nc.items()}
meas = [p for p, x in nc.items() if x["stations"]]
for label, paths in (("før", ()), ("nå", ("nvis",))):
    model.ANCHORED_PATHS = paths
    fc = model.forecast(59.91, 10.75, start, 8, indices["sfi"], kp, corr, vc, model.sfi_from_ssn(vmeta["ssn"]), None, meas)
    print(label, [(h["time"][11:16], h["paths"]["nvis"]["muf"], h["paths"]["nvis"]["bands"]["60m"]["rating"], h["paths"]["nvis"]["bands"]["40m"]["rating"], h["paths"]["nvis"]["bands"]["80m"]["rating"]) for h in fc])

tot = defaultdict(lambda: [0, 0, 0, 0.0, 0.0])
for k in (3, 2, 1):
    hour = start - timedelta(hours=k)
    st = ionosondes.parse_stations(raw, hour + timedelta(minutes=30))
    st = [s for s in st if s["time"] <= (hour + timedelta(minutes=30)).isoformat()[:19] + "Z"]
    groups = [g for g in validate.fetch_groups(hour, c) if g["path"] == "nvis"]
    model.ANCHORED_PATHS = ()
    old = [g["model"] for g in validate.compare([dict(g) for g in groups], hour, indices, st, rows, vmeta)]
    model.ANCHORED_PATHS = ("nvis",)
    new = validate.compare([dict(g) for g in groups], hour, indices, st, rows, vmeta)
    for o, g in zip(old, new):
        for key in ("alle", g["band"]):
            t = tot[key]; t[0] += 1; t[1] += o == g["measured"]; t[2] += g["model"] == g["measured"]
            t[3] += o - g["measured"]; t[4] += g["model"] - g["measured"]
    time.sleep(3.5)
print("gruppe n treff_før treff_nå skjevhet_før skjevhet_nå")
for key, (n, a, b, x, y) in sorted(tot.items(), key=lambda kv: -kv[1][0]):
    print(key, n, round(a / n, 2), round(b / n, 2), round(x / n, 2), round(y / n, 2))
