"""Midlertidig diagnose: 60 m nær Oslo kvelden 2026-10-21. Slettes etterpå."""
import json, math, sys
from datetime import datetime, timezone
from urllib.parse import quote
import httpx

c = httpx.Client(timeout=60, headers={"User-Agent": "radiovaer/0.1 (lb7pj.no/radiovaer)"})
LAT, LON = 59.9, 10.7

def km(a, b, c_, d):
    r = math.pi / 180
    x = math.sin(a*r)*math.sin(c_*r) + math.cos(a*r)*math.cos(c_*r)*math.cos((d-b)*r)
    return 6371 * math.acos(max(-1, min(1, x)))

print("== Ionosonder innen 2500 km ==")
for s in c.get("https://prop.kc2g.com/api/stations.json").json():
    st = s.get("station", {})
    la, lo = float(st.get("latitude", 0)), float(st.get("longitude", 0))
    if lo > 180: lo -= 360
    d = km(LAT, LON, la, lo)
    if d < 2500:
        print(f"{st.get('code')} {st.get('name')} {d:.0f} km fof2={s.get('fof2')} mufd={s.get('mufd')} md={s.get('md')} cs={s.get('cs')} t={s.get('time')}")

print("== Kp siste døgn ==")
for r in c.get("https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json").json()[-10:]:
    print(r)

def q(sql):
    r = c.get("https://db1.wspr.live/?query=" + quote(sql + " FORMAT JSON")); r.raise_for_status(); return r.json()["data"]

box = "tx_lat BETWEEN 55 AND 66 AND tx_lon BETWEEN 3 AND 25 AND rx_lat BETWEEN 55 AND 66 AND rx_lon BETWEEN 3 AND 25"
for band, name in [(3, "80m"), (5, "60m"), (7, "40m")]:
    print(f"== {name} 30-400 km i Skandinavia, per dag og time (UTC) ==")
    rows = q(f"SELECT toDate(time) AS d, toHour(time) AS h, count() AS n, uniqExact(tx_sign) AS tx, uniqExact(rx_sign) AS rx, "
             f"quantileExact(0.5)(toInt16(snr) + 84 - toInt16(power)) AS snr FROM wspr.rx "
             f"WHERE time >= now() - INTERVAL 8 DAY AND band = {band} AND distance BETWEEN 30 AND 400 AND {box} "
             f"AND toHour(time) BETWEEN 12 AND 23 GROUP BY d, h ORDER BY d, h")
    for r in rows:
        print(r["d"], f"{int(r['h']):02d}", "n", r["n"], "tx", r["tx"], "rx", r["rx"], "snr", r["snr"])
    print(f"== {name}: par som hørte hverandre 14-16 UTC i dag, og om de fortsatt gjorde det senere ==")
    rows = q(f"SELECT tx_sign, rx_sign, distance, groupArray(toHour(time)) AS hs, groupArray(snr) AS s FROM wspr.rx "
             f"WHERE time >= toStartOfDay(now()) AND band = {band} AND distance BETWEEN 30 AND 400 AND {box} "
             f"GROUP BY tx_sign, rx_sign, distance ORDER BY distance LIMIT 40")
    for r in rows:
        hs = sorted(set(int(h) for h in r["hs"]))
        print(r["tx_sign"], "->", r["rx_sign"], r["distance"], "km timer:", hs)
