"""Midlertidig: sammenlign gammel og ny nær-avstand mot WSPR de siste døgnene."""
import json, sys, time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
import httpx
from radiovaer import model, validate

data = Path(sys.argv[1])
HOURS = int(sys.argv[2])
c = httpx.Client(timeout=60, headers={"User-Agent": "radiovaer/0.1 (lb7pj.no/radiovaer)"})
now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
t0 = now - timedelta(hours=HOURS + 3)

# Ionosondehistorikk fra GIRO DIDBase for stasjonene KC2G kjenner med ferske data.
cur = c.get("https://prop.kc2g.com/api/stations.json").json()
meta = {}
for r in cur:
    st = r.get("station") or {}
    if st.get("code") and r.get("time") and r["time"] > (now - timedelta(days=2)).isoformat()[:19]:
        lon = float(st["longitude"]); lon = lon - 360 if lon > 180 else lon
        meta[st["code"]] = {"code": st["code"], "name": st.get("name", st["code"]), "lat": float(st["latitude"]), "lon": lon}
hist = defaultdict(list)
fmt = "%Y/%m/%d %H:%M:%S"
for code in meta:
    url = (f"https://lgdc.uml.edu/common/DIDBGetValues?ursiCode={code}&charName=foF2,CS&DMUF=3000"
           f"&fromDate={quote(t0.strftime(fmt))}&toDate={quote(now.strftime(fmt))}")
    try:
        txt = c.get(url).text
    except Exception as e:
        print("feil", code, e); continue
    for line in txt.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        p = line.split()
        try:
            t = datetime.fromisoformat(p[0].replace("Z", "+00:00"))
            cs = float(p[1]); f = float(p[2])
        except (ValueError, IndexError):
            continue
        if cs < 0 or cs >= 25:
            hist[code].append((t, f, cs if cs >= 0 else 50))
print("ionosonder med historikk:", sum(1 for k in hist if hist[k]), "av", len(meta))

def stations_at(t):
    out = []
    for code, rows in hist.items():
        ok = [r for r in rows if t - timedelta(hours=3) <= r[0] <= t]
        if ok:
            tt, f, cs = max(ok)
            out.append({**meta[code], "time": tt.isoformat().replace("+00:00", "Z"), "fof2": f, "mufd": None, "cs": cs})
    return out

indices = json.loads((data / "indices.json").read_text())
rows, vmeta = validate.load_voacap_rows(data)
stats = defaultdict(lambda: [0, 0, 0, 0])  # n, treff gammel, treff ny, |bias| ...
diff = defaultdict(list)
for k in range(HOURS, 0, -1):
    hour = now - timedelta(hours=k)
    try:
        groups = [g for g in validate.fetch_groups(hour, c) if g["path"] == "nvis"]
    except Exception as e:
        print("wspr-feil", hour, e); time.sleep(5); continue
    st = stations_at(hour + timedelta(minutes=30))
    model.ANCHORED_PATHS = ()
    old = [g["model"] for g in validate.compare([dict(g) for g in groups], hour, indices, st, rows, vmeta)]
    model.ANCHORED_PATHS = ("nvis",)
    new = validate.compare([dict(g) for g in groups], hour, indices, st, rows, vmeta)
    for o, g in zip(old, new):
        near = model.nowcast(g["lat"], g["lon"], hour + timedelta(minutes=30), st, indices["sfi"], validate.kp_function(indices))["stations"]
        if not near:
            continue
        for key in (("alle",), (g["band"],), ("kveld" if 16 <= (hour.hour + g["lon"] / 15) % 24 < 24 else "dag",)):
            s = stats[key]
            s[0] += 1; s[1] += o == g["measured"]; s[2] += g["model"] == g["measured"]
            diff[key].append((o - g["measured"], g["model"] - g["measured"]))
    time.sleep(3.2)

print(f"{'gruppe':10} {'n':>5} {'treff før':>10} {'treff nå':>9} {'skjevhet før':>13} {'skjevhet nå':>12}")
for key in sorted(stats, key=lambda k: -stats[k][0]):
    n, a, b, _ = stats[key]
    d = diff[key]
    print(f"{key[0]:10} {n:5d} {a/n:10.2f} {b/n:9.2f} {sum(x for x, _ in d)/n:13.2f} {sum(y for _, y in d)/n:12.2f}")
