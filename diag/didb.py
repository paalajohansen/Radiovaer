import httpx, time
c = httpx.Client(timeout=30, follow_redirects=True)
for url in ["https://lgdc.uml.edu/common/DIDBGetValues?ursiCode=JR055&charName=foF2&DMUF=3000&fromDate=2026/10/21%2012:00:00&toDate=2026/10/21%2018:00:00",
            "https://giro.uml.edu/didbase/scaled.php",
            "https://prop.kc2g.com/api/history.json?station=JR055",
            "https://prop.kc2g.com/api/stations.json?time=2026-10-21T17:00:00Z"]:
    t = time.time()
    try:
        r = c.get(url); print(url, r.status_code, round(time.time()-t,1), repr(r.text[:600]))
    except Exception as e:
        print(url, "FEIL", e)
