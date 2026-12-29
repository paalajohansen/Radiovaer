/* Radiovær: visning. Prognosen regnes ut i nettleseren med model.js fra
 * VOACAP-tabellene i data/voacap/, og romværet leses fra data/indices.json,
 * som publiseres hver time. */
(function () {
  "use strict";
  var M = window.RadiovaerModel;
  var RLABEL = ["Stengt", "Svakt", "Godt", "Meget godt"];
  var SHORT = { nvis: "Nær", eu: "Europa", dx: "DX" };
  var HOURS = 48, STEP_MIN = 30, STEPS = HOURS * 60 / STEP_MIN;
  var FALLBACK = { sfi: 140, kp_now: 2, kp_series: [], source: "reserve", fetched_at: null };
  var CITIES = [
    ["Oslo", 59.91, 10.75, "Europe/Oslo"], ["Bergen", 60.39, 5.32, "Europe/Oslo"], ["Trondheim", 63.43, 10.39, "Europe/Oslo"],
    ["Stavanger", 58.97, 5.73, "Europe/Oslo"], ["Kristiansand", 58.15, 8.0, "Europe/Oslo"], ["Ålesund", 62.47, 6.15, "Europe/Oslo"],
    ["Bodø", 67.28, 14.4, "Europe/Oslo"], ["Tromsø", 69.65, 18.96, "Europe/Oslo"], ["Kirkenes", 69.73, 30.05, "Europe/Oslo"],
    ["Longyearbyen", 78.22, 15.65, "Arctic/Longyearbyen"], ["Stockholm", 59.33, 18.07, "Europe/Stockholm"],
    ["København", 55.68, 12.57, "Europe/Copenhagen"], ["Helsingfors", 60.17, 24.94, "Europe/Helsinki"],
    ["London", 51.51, -0.13, "Europe/London"], ["Berlin", 52.52, 13.4, "Europe/Berlin"], ["New York", 40.71, -74.0, "America/New_York"],
    ["Los Angeles", 34.05, -118.24, "America/Los_Angeles"], ["Tokyo", 35.68, 139.69, "Asia/Tokyo"], ["Sydney", -33.87, 151.21, "Australia/Sydney"]
  ];
  // Faste mål for prognosen mot et område (navn, by, lat, lon).
  var TARGETS = [
    ["USA østkyst", "New York", 40.71, -74.0], ["USA midtvest", "Chicago", 41.88, -87.63],
    ["USA vestkyst", "Los Angeles", 34.05, -118.24], ["Alaska", "Anchorage", 61.22, -149.9],
    ["Hawaii", "Honolulu", 21.31, -157.86], ["Karibia", "Puerto Rico", 18.22, -66.59],
    ["Brasil", "São Paulo", -23.55, -46.63], ["Argentina", "Buenos Aires", -34.6, -58.38],
    ["Kanariøyene", "Tenerife", 28.29, -16.63], ["Sør-Europa", "Roma", 41.9, 12.5],
    ["Sør-Afrika", "Johannesburg", -26.2, 28.05], ["Midtøsten", "Dubai", 25.2, 55.27],
    ["India", "Delhi", 28.61, 77.21], ["Kina", "Beijing", 39.9, 116.4], ["Japan", "Tokyo", 35.68, 139.69],
    ["Sørøst-Asia", "Singapore", 1.35, 103.82], ["Australia vest", "Perth", -31.95, 115.86],
    ["Australia øst (VK)", "Sydney", -33.87, 151.21], ["New Zealand (ZL)", "Auckland", -36.85, 174.76]
  ];
  var state = {
    place: { name: "Oslo", lat: 59.91, lon: 10.75, tz: "Europe/Oslo" },
    path: "dx", live: null, data: null, target: null,
    voacap: { meta: null, rows: {}, dir: {} }, calib: null,
    station: null  // din stasjon: { mode, power, gain }, eller null for standardstasjonen
  };
  window.RadiovaerApp = { state: state };  // leses av angle-ui.js

  function $(id) { return document.getElementById(id); }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function bandLabel(n) { return n.replace("m", " m"); }
  function clamp(x, a, b) { return Math.max(a, Math.min(b, x)); }

  function fmt(t, opts) {
    try { return new Intl.DateTimeFormat("nb-NO", Object.assign({ timeZone: state.place.tz }, opts)).format(new Date(t)); }
    catch (e) { return new Intl.DateTimeFormat("nb-NO", Object.assign({ timeZone: "UTC" }, opts)).format(new Date(t)); }
  }
  function hourOf(t) { return fmt(t, { hour: "2-digit", hourCycle: "h23" }); }
  function timeOf(t) { return fmt(t, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }); }
  function fullHour(t) { return new Date(t).getUTCMinutes() === 0; }
  function dayOf(t) { return fmt(t, { weekday: "long", day: "numeric", month: "short" }); }
  function listBands(arr) {
    if (arr.length === 1) return arr[0];
    return arr.slice(0, -1).join(", ") + " og " + arr[arr.length - 1];
  }

  // ---------- Lokator og koordinater ----------
  function toLocator(lat, lon) {
    var lo = lon + 180, la = lat + 90;
    return String.fromCharCode(65 + Math.floor(lo / 20), 65 + Math.floor(la / 10)) +
      Math.floor((lo % 20) / 2) + Math.floor(la % 10) +
      String.fromCharCode(97 + Math.floor((lo % 2) * 12), 97 + Math.floor((la % 1) * 24));
  }
  function approxTz(lon) {
    var off = Math.round(lon / 15);
    return off === 0 ? "Etc/GMT" : "Etc/GMT" + (off > 0 ? "-" : "+") + Math.abs(off);
  }
  function parseDirect(q) {
    var c = /^\s*(-?\d+(?:[.,]\d+)?)\s*[,;\s]\s*(-?\d+(?:[.,]\d+)?)\s*$/.exec(q);
    if (c) {
      var la = parseFloat(c[1].replace(",", ".")), lo = parseFloat(c[2].replace(",", "."));
      if (Math.abs(la) <= 90 && Math.abs(lo) <= 180) return { name: la.toFixed(2) + ", " + lo.toFixed(2), lat: la, lon: lo, tz: approxTz(lo) };
    }
    var m = /^\s*([A-R]{2})(\d{2})([A-X]{2})?\s*$/i.exec(q);
    if (m) {
      var U = q.trim().toUpperCase();
      var lon = (U.charCodeAt(0) - 65) * 20 - 180 + (+U[2]) * 2, lat = (U.charCodeAt(1) - 65) * 10 - 90 + (+U[3]);
      if (m[3]) { lon += (U.charCodeAt(4) - 65) * 5 / 60 + 2.5 / 60; lat += (U.charCodeAt(5) - 65) * 2.5 / 60 + 1.25 / 60; }
      else { lon += 1; lat += 0.5; }
      return { name: "Lokator " + U, lat: lat, lon: lon, tz: approxTz(lon) };
    }
    return null;
  }
  function localCities(q) {
    var ql = q.trim().toLowerCase();
    return CITIES.filter(function (c) { return c[0].toLowerCase().indexOf(ql) === 0; })
      .map(function (c) { return { name: c[0], lat: c[1], lon: c[2], tz: c[3] }; });
  }

  // ---------- Data ----------
  function compute() {
    var live = state.live || FALLBACK, sfi = live.sfi, kpNow = live.kp_now;
    var p = state.place, now = Date.now();
    // Solvinden ved L1 hever Kp de nærmeste timene når en storm er på vei (30–60 min forvarsel).
    // CME-er på vei (NASA DONKI, WSA-ENLIL) hever Kp rundt ventet ankomst; målt Kp «nå» vinner.
    var kpAt = M.kpWithSolarwind(M.kpWithEstimate(M.kpWithCme(M.kpFromSeries(live.kp_series, live.kp_now), live.cme, now), live.kp_estimate),
      live.solar_wind, now);
    // Røntgenutbrudd og protonhendelser målt nå gir ekstra dempning som klinger av.
    var events = { xray: live.xray ? live.xray.flux : null, protons: live.protons ? live.protons.flux : null };
    // Sporadisk E: spotter på 17–6 m over 500–2300 km siste time og foEs fra ionosondene; sjansen regnes for 40–6 m
    // gir sjansen for Es-åpning (es_p) for Europa-avstanden og mot et mål.
    if (live.es && live.es.cells) events.es = live.es.cells;
    if (live.es && live.es.sondes) events.es_sondes = live.es.sondes;
    // NOAAs nordlysvarsel (OVATION) gir nordlysovalen de nærmeste timene; ellers regnes den fra Kp.
    if (state.ovation) events.ovation = state.ovation;
    // Målt dempning fra riometeret i Lycksele retter nordlys og PCA nær stasjonen.
    if (state.riometer && state.riometer.a30 != null) events.riometer = state.riometer;
    // Modellen justeres mot målte ionosonder i nærheten.
    // Én justering per avstand, regnet der signalet reflekteres (midtveis på hvert hopp).
    // Timene framover går justeringen over mot døgnprofilen: hvor mye modellen har bommet
    // til samme tid de siste døgnene.
    // TEC-kartet fra GNSS fyller inn mellom ionosondene (kalibrert mot dem).
    var none = { factor: 1, stations: [], profile: null, tec: null };
    var tec = state.ionosondes ? M.tecField(state.tec, state.ionosondes.stations) : null;
    var nc = !state.ionosondes ? { nvis: none, eu: none, dx: none }
      : M.nowcastPaths(p.lat, p.lon, now, state.ionosondes.stations, sfi, kpAt, tec);
    var corr = nc;
    function measuredPaths(nc) { return Object.keys(nc).filter(function (k) { return nc[k].stations.length > 0 || !!nc[k].tec; }); }
    var vc = voacapHere(), meta = state.voacap.meta, vsfi = vc ? M.sfiFromSsn(meta.ssn) : null;
    // Til slutt flyttes de nærmeste timene mot det spottene rundt stedet viste siste time
    // (WSPR, Reverse Beacon Network og DX-cluster fra timesjobben; serveren legger til PSKReporter).
    // Din stasjon (modus, effekt, antenne) flytter SNR-en og grensene for svakt/godt/meget godt.
    var sp = stationProfile();
    var ws = M.mergeSpots([state.wspr, state.spots]), wn = ws ? M.wsprNowcast(p.lat, p.lon, ws.cells, sp) : null;
    // Kalibreringen mot spotter over tid (data/calib/calibration.json, regnet ut på serveren hvert døgn).
    var base = M.forecast(p.lat, p.lon, now, STEPS, sfi, kpAt, corr, vc, vsfi, events, measuredPaths(nc), STEP_MIN, state.calib, false, sp);
    // Resten av prognosen for én avstandsklasse mot målet (eller uten mål), på en kopi av timene.
    function finish(tp) {
      var hours = JSON.parse(JSON.stringify(base)), tg = null;
      // Mot et valgt mål: langs storsirkelen, med ionosonder der stien reflekteres og VOACAP for den retningen.
      if (tp) {
        var tnc = state.ionosondes ? M.nowcastTarget(p.lat, p.lon, now, state.ionosondes.stations, sfi, kpAt, tp, tec) : none;
        var vt = voacapTargetHere(tp), tsfi = meta ? M.sfiFromSsn(meta.ssn) : null;
        M.addTarget(hours, p.lat, p.lon, tp, sfi, kpAt, tnc, vt, tsfi, events, state.calib, sp);
        tg = { path: tp, nowcast: tnc, voacap: !!vt && tp["class"] !== "nvis", vt: vt };
      }
      if (wn) M.applyWspr(hours, wn, Date.parse(ws.time));
      // Stien mot målet flyttes mot det spotparene mellom stedet og målet viser (RBN og DX-cluster
      // fra timesjobben; serveren legger til WSPR og PSKReporter).
      var cobs = wn ? Object.assign({}, wn) : null;
      if (tg && ws) {
        var tobs = M.targetSpots(p.lat, p.lon, tg.path, ws, sp);
        M.applyWspr(hours, tobs, Date.parse(ws.time));
        tg.spots = { time: ws.time, radius_km: Math.round(M.targetSpotRadius(tg.path.km)), obs: tobs.target || {} };
        if (tobs.target) { cobs = cobs || {}; cobs.target = tobs.target; }
      }
      // Hvor sikker hver rating er (p og p_open i %), fra historikken i kalibreringen og spottene nå.
      M.applyConfidence(hours, state.calib, cobs, ws ? Date.parse(ws.time) : null, tg ? tg.path["class"] : null);
      return { hours: hours, tg: tg };
    }
    var hours, tg = null;
    if (!state.target) hours = finish(null).hours;
    else {
      // Nær grensene mellom avstandsklassene (300–500 km og 2000–3000 km) regnes målet for begge
      // klassene og blandes, så tallene ikke hopper ved 400 eller 2500 km, og rundt 4000 km med
      // både ett og to hopp (som forecast_run.php).
      var tp0 = M.targetPath(p.lat, p.lon, state.target.lat, state.target.lon), blend = M.targetBlend(tp0.km);
      if (stationGround()) tp0.ground = stationGround();  // bakken for bakkebølgen (apply_groundwave)
      var runs = blend.map(function (v) { return finish(M.targetAsClass(tp0, v["class"], v.hops)); });
      var main = M.targetBlendMain(blend, tp0);
      hours = M.blendTarget(runs.map(function (r, i) { return [r.hours, blend[i].w]; }), main);
      tg = runs[main].tg;
      tg.path = tp0;
      tg.blend = blend.length > 1 ? blend : null;
      tg.voacap = runs.some(function (r) { return r.tg.voacap; });
    }
    state.data = {
      sfi: sfi, kpNow: kpNow, ssn: Math.round(M.ssnFromSfi(sfi)),
      locator: toLocator(p.lat, p.lon), gm: M.geomagLat(p.lat, p.lon), nowcast: nc, voacap: !!vc,
      hours: hours, station: sp, wspr: wn, wsprTime: ws ? ws.time : null, spotSources: localSources(), server: false, target: tg,
      solarWind: live.solar_wind || null,
      raw: { now: now, kpAt: kpAt, events: events, vc: vc, vsfi: vsfi }
    };
    render();
    try { document.dispatchEvent(new Event("radiovaer:data")); } catch (e) {}
    fetchServerForecast(p, state.data);
  }

  // Prognosen regnes også på serveren (api/v1/forecast.php), med spotter (WSPR, PSKReporter, RBN, DX-cluster) som er
  // høyst 10 minutter gamle. Svarer den, erstatter den utregningen i nettleseren;
  // ellers blir nettleserens prognose stående.
  function fetchServerForecast(place, local) {
    var target = state.target;
    var url = "api/v1/forecast.php?lat=" + place.lat.toFixed(4) + "&lon=" + place.lon.toFixed(4) + "&steps=" + STEPS + "&step=" + STEP_MIN +
      (target ? "&to=" + target.lat.toFixed(4) + "," + target.lon.toFixed(4) : "") + stationQuery();
    fetch(url).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (f) {
      if (state.place !== place || state.data !== local || !f.hours || f.hours.length !== local.hours.length) return;
      if (state.target !== target || (target && !f.target)) return;
      local.hours = f.hours;
      if (target) {
        local.target.nowcast = f.target.nowcast; local.target.voacap = f.target.voacap; local.target.spots = f.target.spots || null;
        local.target.blend = f.target.blend || null;
      }
      local.nowcast = f.nowcast;
      if (f.solar_wind) local.solarWind = f.solar_wind;
      local.wspr = f.wspr ? f.wspr.obs : null;
      local.wsprTime = f.wspr ? f.wspr.time : null;
      if (f.spots) { local.wspr = f.spots.obs; local.wsprTime = f.spots.time; local.spotSources = f.spots.sources; }
      local.reports = f.reports || null;
      local.server = true;
      render();
      try { document.dispatchEvent(new Event("radiovaer:data")); } catch (e) {}
    }).catch(function () { /* nettleserens prognose gjelder */ });
  }

  // ---------- VOACAP-tabeller ----------
  // Én fil per breddegrad; stedet trenger de to radene rundt seg.
  function voacapLats(lat) {
    var lats = state.voacap.meta.lats, lo = lats[0], hi = lats[lats.length - 1];
    lats.forEach(function (l) { if (l <= lat) lo = l; });
    for (var i = lats.length - 1; i >= 0; i--) if (lats[i] >= lat) hi = lats[i];
    return lo === hi || lat < lats[0] ? [lo] : lat > lats[lats.length - 1] ? [hi] : [lo, hi];
  }
  function voacapHere() {
    if (!state.voacap.meta) return null;
    var rows = voacapLats(state.place.lat).map(function (l) { return state.voacap.rows[l]; });
    if (rows.some(function (r) { return !r; })) return null;
    return M.voacapAt(state.place.lat, state.place.lon, rows);
  }
  // Retningstabellene (data/voacap/dir/{lat}_{lon}.json) for rutepunktene rundt stedet,
  // bare når et mål er valgt.
  function voacapTargetHere(tp) {
    var v = state.voacap;
    if (!v.meta || !v.meta.targets) return null;
    var cs = M.targetCorners(state.place.lat, state.place.lon, v.meta.lats, v.meta.lons).map(function (c) { return v.dir[c[0] + "_" + c[1]]; });
    if (cs.some(function (c) { return !c; })) return null;
    return M.voacapTarget(state.place.lat, state.place.lon, cs, tp.az, tp.km);
  }
  function loadVoacapDir() {
    var v = state.voacap;
    if (!v.meta || !v.meta.targets || !state.target) return Promise.resolve(false);
    var missing = M.targetCorners(state.place.lat, state.place.lon, v.meta.lats, v.meta.lons)
      .map(function (c) { return c[0] + "_" + c[1]; }).filter(function (k) { return !v.dir[k]; });
    return Promise.all(missing.map(function (k) {
      return fetch("data/voacap/dir/" + k + ".json?v=" + encodeURIComponent(v.meta.generated_at)).then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      }).then(function (d) { if (state.voacap === v) v.dir[k] = d; });
    })).then(function () { return missing.length > 0; }).catch(function () { return false; });
  }

  function loadVoacapMeta() {
    return fetch("data/voacap/meta.json", { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (m) {
      var old = state.voacap.meta;
      if (!old || old.generated_at !== m.generated_at) state.voacap = { meta: m, rows: {}, dir: {} };
    }).catch(function () { state.voacap = { meta: null, rows: {}, dir: {} }; });
  }
  function loadVoacapRows() {
    var v = state.voacap;
    if (!v.meta) return Promise.resolve(false);
    var missing = voacapLats(state.place.lat).filter(function (l) { return !v.rows[l]; });
    return Promise.all(missing.map(function (l) {
      return fetch("data/voacap/lat" + l + ".json?v=" + encodeURIComponent(v.meta.generated_at)).then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      }).then(function (row) { if (state.voacap === v) v.rows[l] = row; });
    })).then(function () { return missing.length > 0; }).catch(function () { return false; });
  }

  function loadIonosondes() {
    return fetch("data/ionosondes.json", { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) { state.ionosondes = d; }).catch(function () { state.ionosondes = null; });
  }

  function loadTec() {
    return fetch("data/tec.json", { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) { state.tec = d; }).catch(function () { state.tec = null; });
  }

  function loadWspr() {
    return fetch("data/wspr.json", { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) { state.wspr = d; }).catch(function () { state.wspr = null; });
  }

  function loadOvation() {
    return fetch("data/ovation.json", { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) { state.ovation = d; }).catch(function () { state.ovation = null; });
  }

  function loadRiometer() {
    return fetch("data/riometer.json", { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) { state.riometer = d; }).catch(function () { state.riometer = null; });
  }

  function loadSpots() {
    return fetch("data/spots.json", { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) { state.spots = d; }).catch(function () { state.spots = null; });
  }

  // Kildene nettleseren selv har spotter fra (samme form som "sources" fra serveren).
  function localSources() {
    var out = {};
    if (state.wspr) out.wspr = { time: state.wspr.time, from: "hourly", cells: state.wspr.cells.length };
    var sp = state.spots && state.spots.sources;
    if (sp) Object.keys(sp).forEach(function (k) { out[k] = { time: sp[k].time, from: "hourly", cells: sp[k].cells }; });
    return out;
  }

  function loadCalibration() {
    return fetch("data/calib/calibration.json", { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) { state.calib = d && d.snr ? d : null; }).catch(function () { state.calib = null; });
  }

  function loadAll() {
    return loadIonosondes().then(loadTec).then(loadWspr).then(loadSpots).then(loadCalibration).then(loadOvation).then(loadRiometer).then(loadVoacapMeta).then(loadVoacapRows).then(loadVoacapDir).then(loadIndices);
  }

  function loadIndices() {
    return fetch("data/indices.json", { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) {
      state.live = d;
      var src = $("src");
      var when = d.fetched_at ? new Intl.DateTimeFormat("nb-NO", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }).format(new Date(d.fetched_at)) : "";
      var age = d.fetched_at ? (Date.now() - Date.parse(d.fetched_at)) / 3600e3 : 99;
      if (d.source === "reserve") { src.textContent = "NOAA SWPC svarte ikke. Viser reserveverdier."; src.className = "src warn"; }
      else if (age > 6) { src.textContent = "Romværdata fra NOAA SWPC er gamle (hentet " + when + ")."; src.className = "src warn"; }
      else { src.textContent = "Fra NOAA SWPC, hentet " + when; src.className = "src"; }
    }).catch(function () {
      state.live = null;
      $("src").textContent = "Fant ikke romværdata. Viser reserveverdier.";
      $("src").className = "src warn";
    }).then(compute);
  }

  // ---------- Sjekk mot WSPR ----------
  function loadValidation() {
    return fetch("data/validation.json", { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(renderValidation).catch(function () {
      $("check").innerHTML = '<p class="src">Ingen sjekk mot WSPR-spotter ennå.</p>';
    });
  }

  function pct(x) { return x == null ? "–" : Math.round(x * 100) + " %"; }

  function renderValidation(v) {
    var t = v.total, a = t.all, last = v.last.all;
    if (!a || !a.groups) { $("check").innerHTML = '<p class="src">Ingen WSPR-spotter å sjekke mot ennå.</p>'; return; }
    function row(name, s) {
      if (!s || !s.groups) return "";
      return "<tr><th>" + esc(name) + "</th><td>" + s.groups + "</td><td>" + pct(s.hit) + "</td><td>" + pct(s.within1) +
        "</td><td>" + (s.bias > 0 ? "+" : "") + num(s.bias, 2) + "</td><td>" + num(s.snr, 0) + "</td></tr>";
    }
    var head = "<thead><tr><th></th><th>grupper</th><th>treff</th><th>±1</th><th>skjevhet</th><th>SNR</th></tr></thead>";
    var bands = M.BANDS.map(function (b) { return row(b.name, t.bands[b.name]); }).join("");
    var names = { nvis: "Nær", eu: "Europa", dx: "DX" };
    var paths = Object.keys(names).map(function (p) { return row(names[p], t.paths[p]); }).join("");
    var levels = ["stengt", "svakt", "godt", "meget godt"];
    var byModel = a.by_model.map(function (c, r) {
      return "<tr><th>" + levels[r] + "</th><td>" + c[0] + "</td><td>" + (c[1] == null ? "–" : num(c[1], 0) + " dB-Hz") + "</td></tr>";
    }).join("");
    $("check").innerHTML =
      '<p class="src">Siste ' + t.hours + " timer: modellen traff nøyaktig i " + pct(a.hit) + " av " + a.groups +
      " grupper med WSPR-spotter, og var høyst ett trinn unna i " + pct(a.within1) + ". Siste time: " +
      last.groups + " grupper, " + pct(last.hit) + " treff.</p>" +
      '<table class="raw bands">' + head + "<tbody>" + bands + "</tbody></table>" +
      '<table class="raw bands">' + head + "<tbody>" + paths + "</tbody></table>" +
      '<table class="raw bands"><thead><tr><th>modellen sa</th><th>grupper</th><th>målt SNR</th></tr></thead><tbody>' + byModel + "</tbody></table>" +
      '<p class="src">Skjevhet over null betyr at modellen lovet mer enn spottene viste. Målt SNR er omregnet til 100 W; tersklene er 15, 30 og 45 dB-Hz for svakt, godt og meget godt.</p>' +
      '<p class="src"><a href="treffsikkerhet.html">Treffsikkerhet over tid og kalibreringen av modellen</a></p>';
  }

  // ---------- Visning ----------
  function renderPlace() {
    var pl = state.place, d = state.data;
    $("pname").textContent = pl.name;
    $("pmeta").textContent = Math.abs(pl.lat).toFixed(2) + "°" + (pl.lat >= 0 ? "N" : "S") + " " + Math.abs(pl.lon).toFixed(2) + "°" + (pl.lon >= 0 ? "Ø" : "V") +
      " · lokator " + d.locator + " · geomagnetisk bredde " + Math.round(d.gm) + "°" + (Math.abs(d.gm) > 58 ? " (nordlyssone)" : "");
  }
  function renderModel() {
    var m = state.voacap.meta, el = $("model");
    if (state.data.voacap) {
      var month = new Intl.DateTimeFormat("nb-NO", { month: "long" }).format(new Date(Date.UTC(m.year, m.month - 1, 15)));
      el.textContent = "Prognose fra VOACAP (median for " + month + ", solflekktall " + m.ssn + "), justert for Kp, målt foF2 og faktiske spotter" +
        (state.calib && state.calib.groups ? ", kalibrert mot spotter over tid" : "") +
        (state.data.server ? ", regnet på serveren." : ".");
      el.className = "src";
    } else {
      el.textContent = m ? "Henter VOACAP-tabeller …" : "VOACAP-tabellene mangler, så prognosen bruker den enkle modellen.";
      el.className = m ? "src" : "src warn";
    }
  }
  // NOAA-skalaene for radio blackout (R) og protonstormer (S).
  function flareClass(f) {
    var cls = ["A", "B", "C", "M", "X"], e = Math.floor(Math.log10(f)), i = clamp(e + 8, 0, 4);
    return cls[i] + (f / Math.pow(10, i - 8)).toFixed(1);
  }
  function rScale(f) { return f >= 2e-3 ? 5 : f >= 1e-3 ? 4 : f >= 1e-4 ? 3 : f >= 5e-5 ? 2 : f >= 1e-5 ? 1 : 0; }
  function sScale(j) { return j >= 1e5 ? 5 : j >= 1e4 ? 4 : j >= 1e3 ? 3 : j >= 100 ? 2 : j >= 10 ? 1 : 0; }

  // CME-er som NASA-modellen WSA-ENLIL venter treffer jorda (NASA CCMC DONKI, se kpWithCme i model.js).
  function utcWhen(iso) {
    var t = new Date(iso), now = new Date(), pad = function (n) { return (n < 10 ? "0" : "") + n; };
    var day = t.toISOString().slice(0, 10) === now.toISOString().slice(0, 10) ? "" : t.getUTCDate() + "." + (t.getUTCMonth() + 1) + ". ";
    return day + pad(t.getUTCHours()) + ":" + pad(t.getUTCMinutes()) + " UTC";
  }
  function cmeKpText(a) {
    var r = [a.kp_90, a.kp_180].filter(function (x) { return x != null; });
    return "Kp rundt " + num(a.kp, 0) + (r.length === 2 && r[0] !== r[1] ? " (" + num(r[0], 0) + "–" + num(r[1], 0) + ")" : "");
  }
  function cmeAlerts(l) {
    var now = Date.now();
    return ((l.cme && l.cme.arrivals) || []).filter(function (a) {
      // Bare de som fortsatt teller, og som ventes å gi storm (G1, Kp 5-) eller mer enn Kp nå.
      var at = Date.parse(a.observed || a.eta);
      if (!a.observed && now - at > M.CME_MISS_H * 3600e3) return false;  // uteble: bom
      return a.kp >= 4.67 && a.kp > l.kp_now && now - at < 12 * 3600e3;
    }).map(function (a) {
      var eta = Date.parse(a.eta), head;
      if (a.observed) head = "CME traff jorda " + utcWhen(a.observed);
      else if (eta > now) head = "CME på vei, ventes " + utcWhen(a.eta) + " (±" + M.CME_ERR_H + " t)";
      else head = "CME ventet " + utcWhen(a.eta) + ", ikke målt ennå";
      return "<b>" + head + "</b> · NASA-modellen WSA-ENLIL anslår " + cmeKpText(a) + (a.glancing ? ", streifslag" : "") +
        (!a.observed && a.p != null ? ". Slike varsler har truffet i " + Math.round(a.p * 100) + " % av tilfellene" : "") +
        (a.speed ? " (" + a.speed + " km/s fra sola)" : "") + ". MUF kan falle og nordlige stier bli dempet i timene etter. " +
        "Prognosen regner med det" + (a.observed ? "" : ", og solvinden ved L1 bekrefter det omtrent en time før") + ".";
    });
  }

  function renderAlerts() {
    var l = state.live, out = [];
    if (l) {
      if (l.xray && rScale(l.xray.peak_1h || l.xray.flux)) {
        var pk = l.xray.peak_1h || l.xray.flux;
        out.push("<b>Radio blackout R" + rScale(pk) + "</b> · " + flareClass(pk) + "-utbrudd siste time (nå " + flareClass(l.xray.flux) +
          "). Lave bånd kan være dempet eller stengt på dagsiden. Prognosen regner med at det klinger av i løpet av noen timer.");
      }
      if (l.protons && sScale(l.protons.flux)) {
        out.push("<b>Protonhendelse S" + sScale(l.protons.flux) + "</b> · " + Math.round(l.protons.flux) +
          " pfu over 10 MeV. Stier gjennom polområdet (PCA) er dempet, mest om dagen og på de lave båndene.");
      }
      var sw = state.data && state.data.solarWind;
      if (sw && sw.kp_pred != null && Date.now() - Date.parse(sw.time) <= M.SW_MAX_AGE_H * 3600e3 &&
          (sw.g >= 1 || (sw.kp_pred >= 4 && sw.kp_pred - l.kp_now >= 1)) && sw.kp_pred > l.kp_now) {
        var eta = Math.max(0, Math.round((Date.parse(sw.time) + (sw.lead_min + M.SW_RESPONSE_H * 60) * 60e3 - Date.now()) / 60e3));
        out.push("<b>" + (sw.g >= 1 ? "Stormvarsel G" + sw.g : "Økende uro") + " fra solvinden</b> · Kp ventes rundt " + sw.kp_pred.toFixed(1) +
          (eta > 0 ? " om ca. " + eta + " min" : " nå") + " (målt ved L1: " + Math.round(sw.speed) + " km/s, Bz " + num(sw.bz, 1) + " nT). " +
          "MUF kan falle og nordlige stier bli dempet. Prognosen for de nærmeste timene regner med det.");
      }
      cmeAlerts(l).forEach(function (x) { out.push(x); });
      var ab = absorbAlert();
      if (ab) out.push(ab);
      if (l.kp_now >= 5) out.push("<b>Geomagnetisk storm G" + Math.min(5, Math.floor(l.kp_now) - 4) + "</b> · Kp " + l.kp_now.toFixed(1) + ". Lavere MUF og nordlysabsorpsjon langt nord.");
    }
    $("alerts").innerHTML = out.map(function (x) { return "<p>" + x + "</p>"; }).join("");
    $("alerts").hidden = !out.length;
  }

  // Retninger der nordlys, polkalott eller utbrudd demper banen merkbart (3 dB eller mer på 40 m).
  var DIRS = ["N", "NØ", "Ø", "SØ", "S", "SV", "V", "NV"];
  var CAUSE = { aurora: "nordlys", pca: "polkalottabsorpsjon (PCA)", flare: "solutbrudd" };
  var ABSORB_ALERT_K = 3 * 7.1 * 7.1;
  function dampedDirs(pd) {
    if (!pd || !pd.absorb) return [];
    return pd.absorb.k.map(function (k, i) { return { dir: DIRS[i], k: k }; })
      .filter(function (x) { return x.k >= ABSORB_ALERT_K; });
  }
  function absorbAlert() {
    var d = state.data;
    if (!d || !d.hours) return null;
    var n = Math.min(d.hours.length, 24 * 60 / STEP_MIN);
    // Mot et valgt mål: én bane, så dempningen står rett i ratingen.
    if (state.target && d.hours[0].paths.target) {
      for (var j = 0; j < n; j++) {
        var ta = d.hours[j].paths.target.absorb;
        if (!ta || ta.k < ABSORB_ALERT_K) continue;
        var tt = ta.cause.indexOf("aurora") >= 0 ? "Nordlysdempning" : ta.cause.indexOf("pca") >= 0 ? "Polkalottdempning" : "D-lagsdempning";
        return "<b>" + tt + " mot " + esc(state.target.name) + (j === 0 ? "" : " fra kl. " + timeOf(Date.parse(d.hours[j].time))) + "</b> · " +
          "Banen er dempet av " + listBands(ta.cause.map(function (c) { return CAUSE[c]; })) + ", omtrent " + num(ta.k / (7.1 * 7.1), 0) +
          " dB på 40 m og " + num(ta.k / (14.2 * 14.2), 0) + " dB på 20 m.";
      }
    }
    for (var i = 0; i < n; i++) {
      var h = d.hours[i], dx = dampedDirs(h.paths.dx);
      if (!dx.length) continue;
      var pd = h.paths.dx, all = dx.length === 8, worst = Math.max.apply(null, dx.map(function (x) { return x.k; }));
      var causes = pd.absorb.cause.map(function (c) { return CAUSE[c]; });
      var title = pd.absorb.cause.indexOf("aurora") >= 0 ? "Nordlysdempning" : pd.absorb.cause.indexOf("pca") >= 0 ? "Polkalottdempning" : "D-lagsdempning";
      return "<b>" + title + (i === 0 ? "" : " fra kl. " + timeOf(Date.parse(h.time))) + "</b> · " +
        (all ? "DX i alle retninger" : "DX mot " + listBands(dx.map(function (x) { return x.dir; }))) +
        " er dempet av " + listBands(causes) + ", opptil " + num(worst / (7.1 * 7.1), 0) + " dB på 40 m og " + num(worst / (14.2 * 14.2), 0) +
        " dB på 20 m." + (dx.length < 4 ? " Ratingen for DX følger de andre retningene, så disse banene kan være stengt selv om tabellen ser grei ut." : " Ratingen for DX er trukket ned tilsvarende.") +
        (function () {
          var eu = dampedDirs(h.paths.eu);
          if (!eu.length) return "";
          return " Europa " + (eu.length === 8 ? "i alle retninger" : "mot " + listBands(eu.map(function (x) { return x.dir; }))) + " er også dempet.";
        })();
    }
    return null;
  }

  // ---------- Rådata for gjeldende time ----------
  function num(x, d) { return x == null || isNaN(x) ? "–" : (+x).toFixed(d == null ? 1 : d); }
  function sci(x) { return x == null ? "–" : x.toExponential(1).replace("e", "·10^").replace("^+", "^").replace(/\^(-?\d+)/, "<sup>$1</sup>"); }
  // Celler med Es-spotter nær refleksjonspunktene for Europa-avstanden.
  function esNear(p, cells) {
    var pts = null;
    return (cells || []).filter(function (c) {
      pts = pts || M.controlPoints(p.lat, p.lon, "eu");
      return pts.some(function (q) { return M.distanceKm(q[0], q[1], c.lat, c.lon) <= M.ES_RADIUS_KM; });
    });
  }
  // Nærmeste ionosonde med fersk foEs: Es-skyen over den, og hvor høyt den reflekterer på Europa-hoppet.
  function foesText(p, es) {
    var best = null;
    ((es && es.sondes) || []).forEach(function (s) {
      var km = M.distanceKm(p.lat, p.lon, s.lat, s.lon);
      if (km <= 1500 && (Date.now() - Date.parse(s.time)) < 2 * 3600e3 && (!best || km < best.km)) best = { s: s, km: km };
    });
    if (!best) return "";
    var s = best.s;
    return " · foEs " + num(s.foes) + " MHz i " + esc(s.name.split(",")[0]) + " " + s.time.slice(11, 16) + " UTC (når opp til ≈ " +
      Math.round(s.foes * M.esObliquity(1300)) + " MHz på 1300 km)";
  }
  function esSeen(p, cells, es) {
    if (!es) return "ingen data";
    var near = esNear(p, cells);
    var all = (es.cells || []).length;
    if (!near.length) return "ingen nær stedet (" + all + " steder i verden siste " + es.window_min + " min)";
    return near.map(function (c) {
      return c.band + " " + c.n + " spotter, siste " + c.time.slice(11, 16) + " UTC (" + num(c.lat, 0) + ", " + num(c.lon, 0) + ")";
    }).join(" · ") + " <small>midtpunkter fra WSPR</small>";
  }

  var SPOT_NAMES = { wspr: "WSPR", pskr: "PSKReporter", rbn: "RBN", dxc: "DX-cluster" };

  // Det spottene rundt stedet sier per avstand: bånd som går (med SNR) og bånd som er stille.
  function wsprSeen(wn) {
    if (!state.data.wsprTime) return "ingen data";
    if (!wn || !Object.keys(wn).length) return "ingen spottende stasjoner inntil " + M.WSPR_RADIUS_KM + " km";
    return M.PATHS.map(function (pp) {
      var bs = wn[pp.id] || {}, open = [], quiet = [];
      M.BANDS.forEach(function (b) {
        var o = bs[b.name];
        if (!o) return;
        if (o.obs > 0) open.push(bandLabel(b.name) + " " + num(o.snr, 0));
        else if (o.obs == null && o.open) open.push(bandLabel(b.name));
        else if (o.obs === 0) quiet.push(bandLabel(b.name));
      });
      return SHORT[pp.id] + ": " + (open.length ? open.join(", ") : "ingen") + (quiet.length ? " · stille: " + quiet.join(", ") : "");
    }).join(" · ") + " <small>åpne bånd med SNR i dB-Hz ved 100 W, hentet " + esc(state.data.wsprTime.slice(11, 16)) + " UTC fra " +
      esc(spotSourceList()) + "</small>";
  }

  // Solvinden ved L1 og Kp den ventes å gi (se kpWithSolarwind i model.js).
  function swText(sw) {
    if (!sw) return "ingen data";
    var ahead = (Date.now() - Date.parse(sw.time)) / 60e3;
    return Math.round(sw.speed) + " km/s · " + (sw.density == null ? "tetthet –" : num(sw.density, 1) + " cm⁻³") +
      " · Bt " + num(sw.bt, 1) + " nT · Bz " + num(sw.bz, 1) + " nT (laveste " + num(sw.bz_min, 1) + ", sør " + sw.south_min + " av " + sw.samples + " min)" +
      " · Kp fra solvinden " + num(sw.kp_pred, 1) + " · når jorda om ca. " + sw.lead_min + " min" +
      " <small>" + esc(sw.source) + ", målt " + esc(sw.time.slice(11, 16)) + " UTC (" + Math.round(ahead) + " min siden), snitt siste " + sw.window_min + " min</small>";
  }

  function cmeText(c) {
    if (!c) return "ingen data fra NASA DONKI";
    var arr = c.arrivals || [];
    return (arr.length ? arr.map(function (a) {
      return (a.observed ? "traff " + utcWhen(a.observed) + " (ventet " + utcWhen(a.eta) + ")" : "ventes " + utcWhen(a.eta)) +
        ", " + cmeKpText(a) + (a.glancing ? ", streifslag" : "") + (a.speed ? ", " + a.speed + " km/s" : "");
    }).join(" · ") : "ingen CME ventet ved jorda") +
      " <small>NASA CCMC DONKI (WSA-ENLIL), hentet " + esc(c.fetched_at.slice(11, 16)) + " UTC</small>";
  }
  function gfzText(g) {
    if (!g) return "ingen data";
    var hp = g.hp30_now, used = g.used || [];
    return (hp ? "Hp30 " + num(hp.hp30, 2) + " (halvtimen fra " + esc(hp.time.slice(11, 16)) + " UTC)" : "Hp30 mangler") +
      (g.kp && g.kp.length ? " · offisiell Kp " + num(g.kp[g.kp.length - 1].kp, 2) + " (" + esc(g.kp[g.kp.length - 1].time.slice(11, 16)) + " UTC)" : "") +
      (used.length ? " · brukt i stedet for NOAA: " + used.map(function (u) { return u === "kp" ? "Kp" : "F10.7"; }).join(", ") : " · reserve, ikke i bruk") +
      (l0().kp_estimate && l0().kp_estimate.source === "gfz_hp30" ? " · Hp30 brukt som Kp nå" : "");
  }
  function l0() { return state.live || FALLBACK; }

  function spotSourceList() {
    var s = state.data.spotSources || {};
    return Object.keys(s).filter(function (k) { return s[k].cells > 0; }).map(function (k) { return SPOT_NAMES[k] || k; }).join(", ") || "ingen kilder";
  }

  // Nordlysovalen over stedet: OVATION-sannsynlighet, magnetisk lokaltid og Kp-ovalens grense.
  function auroraHere(p, t, kp) {
    var gm = M.geomagLat(p.lat, p.lon), ml = M.mlt(M.geomagLon(p.lat, p.lon), M.subsolarMlon(t));
    var x = (1 - Math.cos(ml * 15 * Math.PI / 180)) / 2, eq = (66.5 - 2.05 * kp) * (1 - x) + (74 - kp) * x;
    var ov = state.ovation ? "OVATION " + Math.round(M.ovationAt(state.ovation, p.lat, p.lon)) + " % (varsel " + esc(state.ovation.time.slice(11, 16)) + " UTC)" : "OVATION mangler";
    return ov + " · magnetisk lokaltid " + num(ml, 1) + " · Kp-ovalens sørgrense " + num(eq, 1) +
      "° geomagnetisk (stedet " + num(Math.abs(gm), 1) + "°) · " + num(M.ovalA30(gm, ml, kp), 2) + " dB ved 30 MHz fra Kp · " + riometerHere();
  }

  // Siste måling fra riometeret i Lycksele (målt dempning rett opp).
  function riometerHere() {
    var r = state.riometer;
    if (!r) return "riometeret i Lycksele mangler";
    if (r.a_db == null) return "riometeret i Lycksele: " + esc(r.status || "ingen måling");
    return "riometeret i Lycksele " + num(r.a_db, 2) + " dB ved " + num(r.mhz, 1) + " MHz (" + num(r.a30, 2) +
      " dB ved 30 MHz, " + esc(r.time.slice(11, 16)) + " UTC)";
  }

  function renderRaw() {
    var d = state.data, r = d.raw, p = state.place, l = state.live || FALLBACK, h0 = d.hours[0];
    var t = Date.parse(h0.time), kp = r.kpAt(t), io = M.iono(p.lat, p.lon, t, d.sfi, kp);
    var elev = Math.asin(clamp(io.sunCos, -1, 1)) * 180 / Math.PI;
    var corr = h0.fof2, base = M.iono(p.lat, p.lon, t, r.vsfi == null ? d.sfi : r.vsfi, 0).fof2;
    var k = r.events ? r.events : {};
    var kpSrc = l.kp_estimate && Math.abs(t - Date.parse(l.kp_estimate.time)) <= 1.5 * 3600e3
      ? (l.kp_estimate.source === "gfz_hp30" ? "Hp30 fra GFZ (NOAAs minuttdata mangler)" : "estimert fra minuttdata") : "3-timersblokk";
    var nc = d.nowcast, m = state.voacap.meta;
    var rows = [
      ["Time (UTC)", h0.time.replace("T", " ").replace(":00Z", "")],
      ["Sted", num(p.lat, 2) + ", " + num(p.lon, 2) + " · geomagnetisk " + num(d.gm, 1) + "°"],
      ["Solhøyde", num(elev, 1) + "° (cos χ " + num(io.sunCos, 3) + ")" + (h0.grayline ? " · gråsone ved " + (h0.grayline.phase === "sunrise" ? "soloppgang" : "solnedgang") : "")],
      ["Solfluks F10.7", num(d.sfi, 1) + " sfu" + (l.sfi_time ? " · målt " + esc(l.sfi_time) : "")],
      ["Solflekktall", num(d.ssn, 0) + " (fra SFI)" + (m ? " · VOACAP-tabeller for " + m.ssn : "")],
      ["Kp brukt", num(kp, 2) + " · " + kpSrc],
      ["A-indeks", aText(l.a_index)],
      ["Solvind ved L1", swText(d.solarWind)],
      ["CME på vei", cmeText(l.cme)],
      ["GFZ Potsdam", gfzText(l.gfz)],
      ["Røntgen 0,1–0,8 nm", l.xray ? sci(l.xray.flux) + " W/m² (" + flareClass(l.xray.flux) + "), topp siste time " + flareClass(l.xray.peak_1h || l.xray.flux) : "–"],
      ["Protoner ≥ 10 MeV", l.protons ? num(l.protons.flux, 2) + " pfu" : "–"],
      ["Polkalottgrense", num(M.pcaCutoff(kp), 1) + "° geomagnetisk"],
      ["foF2 enkel modell", num(io.fof2, 2) + " MHz (rolig dag " + num(base, 2) + ")"],
      ["Ionosondejustering", M.PATHS.map(function (pp) {
        var n = nc[pp.id];
        var pf = n.profile ? n.profile[M.profileSlot(t)] : null;
        return SHORT[pp.id] + " × " + num(n.factor, 3) + (pf != null ? ", døgnprofil × " + num(Math.exp(pf), 3) : "") + " (" + (n.stations.length ? n.stations.slice(0, 3).map(function (x) {
          return esc(x.code) + " " + num(x.fof2, 2) + "/" + num(x.model, 2);
        }).join(", ") : "ingen") + ")";
      }).join(" · ") + " <small>målt/modell MHz</small>"],
      ["TEC-kart (GNSS)", M.PATHS.some(function (pp) { return nc[pp.id].tec; }) ? M.PATHS.map(function (pp) {
        var tc = nc[pp.id].tec;
        return SHORT[pp.id] + " " + (tc ? "× " + num(tc.factor, 3) : "–");
      }).join(" · ") + " <small>foF2 fra TEC / modell, kart " + esc(((M.PATHS.map(function (pp) { return nc[pp.id].tec; }).filter(Boolean)[0] || {}).time || "").replace("T", " ").replace(":00Z", "")) + " UTC</small>" : "ikke brukt"],
      ["foF2 brukt", num(corr, 2) + " MHz over stedet · MUF-faktor mot VOACAP " + M.PATHS.map(function (pp) {
        return SHORT[pp.id] + " × " + num(io.fof2 * M.correctionAt(nc[pp.id], 0, t) / base, 3);
      }).join(", ")],
      ["Nordlysoval", auroraHere(p, t, kp)],
      ["Ekstra D-lagsdempning", ["nvis", "eu", "dx"].map(function (pid) {
        var ab = h0.paths[pid].absorb;
        if (!ab) return SHORT[pid] + " 0";
        var med = M.median(ab.k);
        return SHORT[pid] + " " + num(med / 50.41, 1) + " dB på 40 m" + (pid === "nvis" ? "" : " (median; " +
          ab.k.map(function (x, i) { return DIRS[i] + " " + num(x / 50.41, 0); }).join(", ") + ")");
      }).join(" · ") + " <small>flare, PCA og nordlys der strålen går gjennom D-laget</small>"],
      ["Sporadisk E sett", esSeen(p, k.es, l.es)],
      ["Spotter siste time", wsprSeen(d.wspr)],
      ["VOACAP", m ? (d.voacap ? "median for " + m.year + "-" + String(m.month).padStart(2, "0") + ", regnet " + esc(m.generated_at.replace("T", " ").slice(0, 16)) + " UTC" : "tabeller ikke lastet") : "mangler"]
    ];
    var html = '<table class="raw"><tbody>' + rows.map(function (x) { return "<tr><th scope=\"row\">" + x[0] + "</th><td>" + x[1] + "</td></tr>"; }).join("") + "</tbody></table>";
    var hour = new Date(t).getUTCHours(), ps = shownPaths();
    function vtab(id) { return id === "target" ? (d.target && d.target.vt) : r.vc ? r.vc[id] : null; }
    html += '<table class="raw bands"><thead><tr><th>Bånd</th>' + ps.map(function (pp) {
      return '<th colspan="2">' + esc(pp.short) + "</th>";
    }).join("") + '</tr><tr><th></th>' + ps.map(function () { return "<th>SNR</th><th>Rating</th>"; }).join("") + "</tr></thead><tbody>";
    html += '<tr><th scope="row">MUF / LUF</th>' + ps.map(function (pp) {
      var pd = h0.paths[pp.id], vv = vtab(pp.id), v = vv ? vv.muf[hour] : null;
      return '<td colspan="2">' + num(pd.muf) + " / " + num(pd.luf) + (v ? " <small>(VOACAP " + num(v) + ")</small>" : "") + "</td>";
    }).join("") + "</tr>";
    M.BANDS.forEach(function (b) {
      var vi = M.VOACAP_BANDS.indexOf(b);
      html += '<tr><th scope="row">' + bandLabel(b.name) + "</th>" + ps.map(function (pp) {
        var vv = vtab(pp.id), snr = vv && vi >= 0 ? num(vv.snr[hour][vi], 0) : "–", br = h0.paths[pp.id].bands[b.name];
        var gl = (h0.paths[pp.id].grayline || []).indexOf(b.name) >= 0;
        return "<td>" + snr + "</td><td>" + br.rating + (br.es ? " Es" : "") + (gl ? " G" : "") + (br.wspr ? " W" + (br.wspr > 0 ? "+" : "") + br.wspr : "") +
          (br.p != null ? " <small>" + br.p + " %</small>" : "") + "</td>";
      }).join("") + "</tr>";
    });
    $("raw").innerHTML = html + "</tbody></table>";
  }

  // Nærmeste ionosonde med ferskt målt hmF2 (høyden på F2-toppen).
  var HMF2_MAX_KM = 1500, HMF2_MAX_AGE_H = 3;
  function nearestHmf2(p, now) {
    var best = null;
    ((state.ionosondes && state.ionosondes.stations) || []).forEach(function (st) {
      if (st.hmf2 == null) return;
      var km = M.distanceKm(p.lat, p.lon, st.lat, st.lon), age = (now - Date.parse(st.time)) / 3600e3;
      if (km > HMF2_MAX_KM || !(age >= -0.25 && age <= HMF2_MAX_AGE_H)) return;
      if (!best || km < best.km) best = { st: st, km: km };
    });
    return best;
  }

  // Høyden på lagene over stedet akkurat nå: typiske høyder, kritiske frekvenser fra enkle
  // formler (foE og foF1 etter solhøyde og solflekktall), foF2 fra prognosen og hmF2 målt.
  function renderLayers() {
    var d = state.data, p = state.place, l = state.live || FALLBACK, h0 = d.hours[0];
    var t = Date.now(), io = M.iono(p.lat, p.lon, t, d.sfi, d.raw.kpAt(t)), c = io.sunCos, r = d.ssn;
    var day = c > 0, hm = nearestHmf2(p, t);
    var foE = day ? 0.9 * Math.pow((180 + 1.44 * r) * c, 0.25) : null;
    var foF1 = c > 0.3 ? (4.3 + 0.01 * r) * Math.pow(c, 0.2) : null;
    var es = esNear(p, d.raw.events.es), esBands = es.map(function (x) { return bandLabel(x.band); })
      .filter(function (b, i, a) { return a.indexOf(b) === i; });
    var f2 = hm
      ? "Toppen ≈ " + Math.round(hm.st.hmf2) + " km (hmF2" + (hm.st.hf2 != null ? "; bunnen h'F " + Math.round(hm.st.hf2) + " km virtuelt" : "") +
        "), målt " + esc(hm.st.name.split(",")[0]) + " " + hm.st.time.slice(11, 16) + " UTC"
      : "Toppen typisk " + (day ? "250–300" : "300–350") + " km";
    var rows = [
      ["D", "60–90 km", day ? "Til stede, demper de lave båndene" : "Borte om natta"],
      ["E", "90–130 km", day ? "foE ≈ " + num(foE) + " MHz" : "Svakt, foE under 1 MHz"],
      ["Es", "95–125 km", (!l.es ? "Ingen data" : es.length ? "Sett siste time (" + esBands.join(", ") + ")" : "Ikke sett nær deg siste time") + foesText(p, l.es)],
      ["F1", "150–220 km", foF1 ? "foF1 ≈ " + num(foF1) + " MHz" : "Ikke til stede, går i ett med F2"],
      ["F2", "220–400 km", f2 + " · foF2 " + num(h0.fof2) + " MHz"]
    ];
    $("layers").innerHTML = '<table class="raw layers"><thead><tr><th>Lag</th><th>Reell høyde</th><th>Nå over stedet</th></tr></thead><tbody>' +
      rows.map(function (x) { return '<tr><th scope="row">' + x[0] + "</th><td>" + x[1] + "</td><td>" + x[2] + "</td></tr>"; }).join("") +
      "</tbody></table>" +
      '<p class="src">Høydene er reelle høyder. En ionosonde måler ekkotiden og regner som om signalet gikk med lysfart, men i ionosfæren går pulsen saktere (gruppehastigheten faller mot null der den reflekteres). ' +
      "Den virtuelle høyden (h') blir derfor høyere enn den reelle for samme refleksjonspunkt, ofte 20–100 km for F2-laget. hmF2 er regnet om til reell høyde fra hele ionogrammet. h'F er den virtuelle høyden der F-laget begynner, så den kan likevel ligge under hmF2.</p>";
  }

  function renderNowcast() {
    var nc = state.data.nowcast, el = $("iono");
    var all = {};
    M.PATHS.forEach(function (p) { nc[p.id].stations.forEach(function (s) { all[s.code] = s; }); });
    var hasProfile = M.PATHS.some(function (p) { return nc[p.id].profile; });
    var profText = "De neste timene går justeringen over mot døgnprofilen: hvor mye modellen har bommet til samme tid på døgnet de siste " +
      "fem døgnene, målt av de samme ionosondene.";
    var tecPaths = M.PATHS.filter(function (p) { return nc[p.id].tec; });
    var tecText = tecPaths.length ? "TEC-kartet fra GNSS fyller inn mellom ionosondene (" + tecPaths.map(function (p) {
      var pct = Math.round((nc[p.id].tec.factor - 1) * 100);
      return SHORT[p.id] + " " + (pct > 0 ? "+" : "") + pct + " %";
    }).join(", ") + "). " : "";
    if (!Object.keys(all).length && tecPaths.length) {
      el.textContent = "Ingen ionosonde har ferske målinger nær deg eller langs stiene. " + tecText +
        (hasProfile ? profText : "Justeringen avtar mot ren modell de neste timene.");
      return;
    }
    if (!Object.keys(all).length) {
      el.textContent = hasProfile ? "Ingen ionosonde har ferske målinger nær deg eller langs stiene, så prognosen justeres bare etter døgnprofilen: " +
        "hvor mye modellen har bommet til samme tid på døgnet de siste fem døgnene."
        : "Ingen ionosonde har målinger nær deg eller langs stiene, så prognosen er ren modell.";
      return;
    }
    var parts = M.PATHS.map(function (p) {
      var pct = Math.round((nc[p.id].factor - 1) * 100);
      return SHORT[p.id] + " " + (nc[p.id].stations.length || nc[p.id].tec ? (pct > 0 ? "+" : "") + pct + " %" : "ingen data");
    });
    var near = nc.nvis.stations[0];
    el.textContent = "MUF justert mot målinger der signalet reflekteres (foF2 på kort hold, MUF(3000) for DX): " + parts.join(", ") + ". " +
      (near ? "Nærmeste ionosonde: " + near.name.split(",")[0] + " " + near.fof2.toFixed(1) + " MHz (modellen sa " + near.model.toFixed(1) + "). " : "") +
      tecText + (hasProfile ? profText : "Justeringen avtar mot ren modell de neste timene.");
  }


  // Når siste rapport fra ringqso.no for båndet på avstanden som vises ble skrevet, som « kl. 19:05».
  function rqsoTime(band) {
    var o = state.data.reports && state.data.reports.obs[state.path], r = o && o[band];
    return r && r.time ? " kl. " + timeOf(r.time) : "";
  }

  function renderWsprNote() {
    var wn = state.data.wspr, el = $("wsprnote"), n = 0, up = 0, down = 0;
    if (!el) return;
    if (!wn) { el.textContent = ""; return; }
    state.data.hours.slice(0, 1).forEach(function (h) {
      M.PATHS.forEach(function (p) {
        M.BANDS.forEach(function (b) { var w = h.paths[p.id].bands[b.name].wspr; if (w > 0) up++; if (w < 0) down++; });
      });
    });
    M.PATHS.forEach(function (p) { Object.keys(wn[p.id] || {}).forEach(function (b) { if (wn[p.id][b].obs != null || wn[p.id][b].open) n++; }); });
    el.textContent = !n ? "For få spottende stasjoner nær deg siste time til å justere prognosen." :
      "Spotter nær deg siste time (" + spotSourceList() + "): " + (up || down ? (up ? up + " bånd hevet" : "") + (up && down ? " og " : "") + (down ? down + " senket" : "") +
        " nå (merket ↑ ↓), og justeringen avtar de neste par timene." : "prognosen stemmer med det som går nå.");
  }

  function renderIndices() {
    var d = state.data;
    $("sfiOut").textContent = Math.round(d.sfi);
    $("kpOut").textContent = (+d.kpNow).toFixed(d.kpNow % 1 ? 1 : 0);
    $("ssnOut").textContent = d.ssn;
    var a = state.live && state.live.a_index, aEl = $("aOut");
    aEl.textContent = a ? (a.yesterday == null ? "–" : a.yesterday) + " / " + (a.today == null ? "–" : a.today) : "–";
    aEl.title = a ? aText(a) : "";
  }
  /* A-indeksen i ord, til verktøytipset og rådatatabellen. */
  function aText(a) {
    if (!a) return "–";
    var p = [];
    if (a.yesterday != null) p.push("i går " + a.yesterday);
    if (a.today != null) p.push("i dag " + a.today + " så langt (" + a.today_blocks + " av 8 blokker)" + (a.today_expected != null && a.today_expected !== a.today ? ", ventet " + a.today_expected + " for hele døgnet" : ""));
    if (a.tomorrow != null) p.push("i morgen ventet " + a.tomorrow);
    return p.join(" · ") || "–";
  }
  function renderNow() {
    var h = state.data.hours[0];
    $("now").innerHTML = shownPaths().map(function (p) {
      var pd = h.paths[p.id], max = 0, best = [];
      M.BANDS.forEach(function (b) { max = Math.max(max, pd.bands[b.name].rating); });
      if (max > 0) M.BANDS.forEach(function (b) { if (pd.bands[b.name].rating === max) best.push(bandLabel(b.name)); });
      return '<div class="now-card"><span class="lbl">' + esc(p.short) + ' nå</span>' +
        '<span class="best">' + (max ? listBands(best.slice(0, 3)) : "Stengt") + '</span>' +
        '<span class="sub">' + (max ? RLABEL[max] + confText(firstBest(pd, max), true) + " · " : "") + 'MUF ' + pd.muf.toFixed(1) + ' MHz · LUF ' + pd.luf.toFixed(1) + ' MHz</span></div>';
    }).join("");
  }
  // Hvor sikker en rating er: «(80 %)», og i verktøytipset også sjansen for at båndet går i det hele tatt.
  var LOW_CONF = 45;
  function confText(c, short) {
    if (!c || c.p == null) return "";
    return " (" + c.p + " %" + (short || c.rating === 0 ? "" : ", går: " + c.p_open + " %") + ")";
  }
  // Mot et mål (fra serveren): sjansen for QSO og hva den bygger på (rel_basis i API-et).
  function relText(c) {
    if (c.rel == null) return "";
    return " · Sjanse for QSO " + c.rel + " %" + (c.rel_basis && c.rel_basis.text ? ". " + c.rel_basis.text : "");
  }
  function firstBest(pd, max) {
    for (var i = 0; i < M.BANDS.length; i++) if (pd.bands[M.BANDS[i].name].rating === max) return pd.bands[M.BANDS[i].name];
    return null;
  }
  // Avstandsklassene, og målet som en fjerde «avstand» når det er valgt.
  function shownPaths() {
    var out = M.PATHS.map(function (p) { return { id: p.id, name: p.name, short: SHORT[p.id] }; });
    var tg = state.data && state.data.target;
    if (tg && state.target) out.push({ id: "target", name: "Mot " + state.target.name + " (" + kmText(tg.path.km) + ")", short: "Mot " + state.target.name });
    return out;
  }
  function kmText(km) { return String(km).replace(/\B(?=(\d{3})+(?!\d))/g, "\u00a0") + " km"; }
  function compass(az) {
    return ["nord", "nordøst", "øst", "sørøst", "sør", "sørvest", "vest", "nordvest"][Math.round(az / 45) % 8];
  }
  function latLonText(q) {
    return Math.abs(q[0]).toFixed(0) + "°" + (q[0] >= 0 ? "N" : "S") + " " + Math.abs(q[1]).toFixed(0) + "°" + (q[1] >= 0 ? "Ø" : "V");
  }
  function renderTarget() {
    var tg = state.data.target, el = $("targetInfo");
    $("targetClear").hidden = !state.target;
    var more = ' <a href="modell.html#retning">Slik regnes det</a>';
    if (!tg) { el.innerHTML = "Velg et område eller skriv et sted for å se prognosen langs storsirkelen dit, ikke bare for avstanden." + more; return; }
    var tp = tg.path, nc = tg.nowcast;
    var pts = tp.points.length === 1 ? "midtveis (" + latLonText(tp.points[0]) + ")"
      : "2000 km inn fra hver ende (" + tp.points.map(latLonText).join(" og ") + ")";
    el.innerHTML = esc("Mot " + state.target.name + ": " + kmText(tp.km) + " i retning " + Math.round(tp.az) + "° (" + compass(tp.az) + "), " +
      (tp["class"] === "nvis" ? "så nær at prognosen er den samme som for nær-avstanden." :
        tp.hops + " hopp. MUF styres der signalet reflekteres " + pts + ". " +
        (nc.stations.length ? "Ionosonder langs stien: " + nc.stations.slice(0, 3).map(function (x) { return x.name.split(",")[0]; }).join(", ") +
          " (" + ((nc.factor - 1) * 100 > 0 ? "+" : "") + Math.round((nc.factor - 1) * 100) + " % på foF2). " : "Ingen ionosonder med ferske målinger langs stien. ") +
        (nc.tec ? "TEC-kartet fra GNSS gir " + ((nc.tec.factor - 1) * 100 > 0 ? "+" : "") + Math.round((nc.tec.factor - 1) * 100) + " % på foF2 der. " : "") +
        (tg.voacap ? "VOACAP for denne retningen og avstanden." : "VOACAP-tabellene per retning er ikke lastet, så målet bruker den enkle modellen.") +
        " " + targetSpotText(tg))) + (tg.blend ? " " + esc(blendText(tg.blend)) : "") + more;
  }
  // Overgangssonene mellom avstandsklassene: hvor mye av hver som er med.
  function blendText(bl) {
    var names = { nvis: "kort hold", eu: "Europa-avstanden", dx: "DX" };
    if (bl[0].hops != null) {
      var hop = function (n) { return n === 1 ? "ett hopp" : n === 2 ? "to hopp" : n + " hopp"; };
      return "Nær avstanden der " + hop(bl[0].hops) + " blir " + hop(bl[1].hops) + " blandes de to (" +
        bl.map(function (v) { return Math.round(v.w * 100) + " % " + hop(v.hops); }).join(", ") + "), så tallene ikke hopper der.";
    }
    return "Nær grensen mellom " + names[bl[0]["class"]] + " og " + names[bl[1]["class"]] + " blandes de to (" +
      bl.map(function (v) { return Math.round(v.w * 100) + " % " + names[v["class"]]; }).join(", ") + "), så tallene ikke hopper ved grensen.";
  }
  // Det spotparene mellom stedet og målet sier: bånd som går (med SNR) og bånd som er stille.
  function targetSpotText(tg) {
    var sp = tg.spots;
    if (!sp) return "";
    var open = [], quiet = [];
    M.BANDS.forEach(function (b) {
      var o = sp.obs[b.name];
      if (!o) return;
      if (o.obs > 0) open.push(bandLabel(b.name) + " (" + Math.round(o.snr) + " dB-Hz)");
      else if (o.obs == null && o.open) open.push(bandLabel(b.name));
      else if (o.obs === 0) quiet.push(bandLabel(b.name));
    });
    if (!open.length && !quiet.length) return "Ingen spotter mellom området ditt og målet siste time.";
    return "Spotter mellom området ditt og målet siste time: " + (open.length ? open.join(", ") + " går" : "ingen bånd går") +
      (quiet.length ? ", stille på " + quiet.join(", ") : "") + ". Prognosen de nærmeste timene følger det (endrede bånd er merket ↑ ↓).";
  }
  function renderTabs() {
    var ps = shownPaths();
    if (!ps.some(function (p) { return p.id === state.path; })) state.path = "dx";
    $("tabs").innerHTML = ps.map(function (p) {
      return '<button type="button" class="tab" role="tab" aria-selected="' + (p.id === state.path) + '" data-path="' + p.id + '">' + esc(p.name) + '</button>';
    }).join("");
  }
  function renderGrid() {
    var d = state.data, p = shownPaths().filter(function (x) { return x.id === state.path; })[0];
    $("gridTitle").textContent = "Neste 48 timer, per halvtime · " + p.name;
    var days = [], cur = null;
    d.hours.forEach(function (h) {
      var dd = dayOf(h.time);
      if (!cur || cur.d !== dd) { cur = { d: dd, n: 0 }; days.push(cur); }
      cur.n++;
    });
    var out = '<thead><tr class="days"><th></th>' + days.map(function (x) {
      return '<th colspan="' + x.n + '">' + (x.n >= 6 ? x.d : "") + '</th>';
    }).join("") + '</tr><tr class="hrs"><th></th>';
    // Ett klokkeslett per time over begge halvtimene; en halv time først står alene.
    for (var i = 0; i < d.hours.length; ) {
      var span = fullHour(d.hours[i].time) && i + 1 < d.hours.length ? 2 : 1;
      out += '<th colspan="' + span + '">' + (span === 2 ? hourOf(d.hours[i].time) : "") + '</th>';
      i += span;
    }
    out += '</tr></thead><tbody>';
    function cls(h, i, extra) {
      var c = (extra ? [extra] : []).concat(i === 0 ? ["nowcol"] : [], fullHour(h.time) ? [] : ["half"]);
      return c.length ? ' class="' + c.join(" ") + '"' : "";
    }
    out += '<tr class="kp"><th scope="row"><b>Kp</b></th>' + d.hours.map(function (h, i) {
      return '<td' + cls(h, i, h.kp >= 5 ? "storm" : "") + ' title="Kp ' + h.kp + '">' + (fullHour(h.time) ? Math.round(h.kp) : "") + '</td>';
    }).join("") + '</tr>';
    // Gråsone: sol-terminatoren passerer stedet, og 160–40 m går ekstra godt på lange avstander.
    // Mot et mål teller gråsonen i begge ender av stien (her og hos målet).
    out += '<tr class="gl"><th scope="row"><b>Gråsone</b></th>' + d.hours.map(function (h, i) {
      var ends = state.path === "target" ? (h.paths.target.grayline_at || []) : h.grayline ? [Object.assign({ end: "here" }, h.grayline)] : [];
      var g = ends[0];
      var title = ends.map(function (e) {
        return "Gråsone " + (e.end === "target" ? "hos målet" : "her") + " ved " + (e.phase === "sunrise" ? "soloppgang" : "solnedgang") +
          " kl. " + timeOf(h.time) + ", sola " + String(e.elev).replace(".", ",") + "° over horisonten";
      }).join("; ");
      return '<td' + cls(h, i, g ? "glc" : "") + (g ? ' title="' + esc(title) + '"' : "") + '>' + (g ? (g.phase === "sunrise" ? "↗" : "↘") : "") + '</td>';
    }).join("") + '</tr>';
    M.BANDS.forEach(function (b) {
      out += '<tr><th scope="row"><b>' + bandLabel(b.name) + '</b><i>' + (b.mhz < 10 ? b.mhz.toFixed(1) : Math.round(b.mhz)) + '</i></th>';
      d.hours.forEach(function (h, i) {
        var c = h.paths[state.path].bands[b.name], gl = (h.paths[state.path].grayline || []).indexOf(b.name) >= 0;
        var lc = c.p != null && c.p < LOW_CONF;
        out += '<td' + cls(h, i, "r" + c.rating + (gl ? " gl" : "") + (lc ? " lc" : "")) + ' title="' + bandLabel(b.name) + " kl. " + timeOf(h.time) + ": " + RLABEL[c.rating] + confText(c) + (c.es ? " (sporadisk E)" : "") + (c.gw ? " (bakkebølge)" : "") +
          (c.es_p != null && (c.es || c.es_p >= 10) ? " · sjanse for sporadisk E " + c.es_p + " %" : "") +
          (c.gw_p != null && (c.gw || c.gw_p >= 10) ? " · bakkebølgen bærer med " + c.gw_p + " % sjanse" : "") +
          (gl ? " (gråsone-forsterkning)" : "") +
          (c.wspr ? " (" + (c.wspr > 0 ? "hevet" : "senket") + " etter faktiske spotter)" : "") +
          (c.rqso ? " (" + (c.rqso > 0 ? "hevet" : "senket") + " etter QSO-rapporter fra ringqso.no" + rqsoTime(b.name) + ")" : "") +
          relText(c) + '">' +
          (c.rqso ? '<span class="rq">Q' + (c.rqso > 0 ? "↑" : "↓") + '</span>' : c.es ? "Es" : c.gw ? "B" : c.wspr ? (c.wspr > 0 ? "↑" : "↓") : "") + '</td>';
      });
      out += '</tr>';
    });
    $("grid").innerHTML = out + '</tbody>';
  }
  function renderChart() {
    var d = state.data, W = 980, H = 318, L = 54, Rm = 40, T = 14, B = 52;
    var fmin = 1.5, fmax = 60, n = d.hours.length, cw = (W - L - Rm) / n, per = 60 / STEP_MIN;
    var f0 = fullHour(d.hours[0].time) ? 0 : 1;  // første hele time
    function every(i, hrs) { return i >= f0 && (i - f0) % (hrs * per) === 0; }
    function x(i) { return L + (i + 0.5) * cw; }
    function y(f) { f = clamp(f, fmin, fmax); return T + (Math.log(fmax) - Math.log(f)) / (Math.log(fmax) - Math.log(fmin)) * (H - T - B); }
    function pts(a) { return a.map(function (q) { return q[0].toFixed(1) + "," + q[1].toFixed(1); }).join(" "); }
    var s = '<svg viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="MUF og LUF de neste 48 timene">';
    d.hours.forEach(function (h, i) {
      if (h.sun_cos < -0.05) s += '<rect x="' + (L + i * cw).toFixed(1) + '" y="' + T + '" width="' + (cw + 0.5).toFixed(1) + '" height="' + (H - T - B) + '" fill="var(--night)"/>';
    });
    var labelled = { "160m": 1, "80m": 1, "40m": 1, "20m": 1, "15m": 1, "10m": 1, "6m": 1 };
    M.BANDS.forEach(function (b) {
      var yy = y(b.mhz).toFixed(1);
      s += '<line x1="' + L + '" x2="' + (W - Rm) + '" y1="' + yy + '" y2="' + yy + '" stroke="var(--line)" stroke-dasharray="' + (labelled[b.name] ? "0" : "3 4") + '"/>';
      if (labelled[b.name]) s += '<text x="' + (L - 8) + '" y="' + (+yy + 4) + '" text-anchor="end">' + bandLabel(b.name) + '</text>';
    });
    var top = [], bot = [], luf = [];
    d.hours.forEach(function (h, i) {
      var pd = h.paths[state.path];
      top.push([x(i), y(pd.muf)]); bot.push([x(i), y(Math.min(pd.luf, pd.muf))]); luf.push([x(i), y(pd.luf)]);
    });
    s += '<polygon points="' + pts(top.concat(bot.slice().reverse())) + '" fill="var(--r2)" fill-opacity="0.18"/>';
    s += '<polyline points="' + pts(top) + '" fill="none" stroke="var(--accent)" stroke-width="2.5" stroke-linejoin="round"/>';
    s += '<polyline points="' + pts(luf) + '" fill="none" stroke="var(--luf)" stroke-width="2.5" stroke-linejoin="round"/>';
    // MHz-skala til høyre, så kurvene kan leses av hele veien bortover.
    [2, 3, 5, 7, 10, 14, 20, 30, 50].forEach(function (f) {
      s += '<text x="' + (W - Rm + 6) + '" y="' + (y(f) + 4).toFixed(1) + '">' + f + '</text>';
    });
    s += '<text x="' + (W - Rm + 6) + '" y="' + (T - 2) + '">MHz</text>';
    // MUF og LUF skrevet ut hver sjette hele time (LUF bare når den ligger godt under MUF).
    d.hours.forEach(function (h, i) {
      if (i < 3 * per || !every(i, 6) || i > n - 2) return;
      var pd = h.paths[state.path];
      s += '<circle cx="' + x(i).toFixed(1) + '" cy="' + top[i][1].toFixed(1) + '" r="3" fill="var(--accent)"/>';
      s += '<text class="val" x="' + x(i).toFixed(1) + '" y="' + (top[i][1] - 8).toFixed(1) + '" text-anchor="middle" style="fill:var(--ink)">' + pd.muf.toFixed(1) + '</text>';
      if (pd.luf < pd.muf * 0.8) {
        s += '<circle cx="' + x(i).toFixed(1) + '" cy="' + luf[i][1].toFixed(1) + '" r="3" fill="var(--luf)"/>';
        s += '<text class="val" x="' + x(i).toFixed(1) + '" y="' + (luf[i][1] + 16).toFixed(1) + '" text-anchor="middle" style="fill:var(--luf)">' + pd.luf.toFixed(1) + '</text>';
      }
    });
    s += '<line x1="' + x(0) + '" x2="' + x(0) + '" y1="' + T + '" y2="' + (H - B) + '" stroke="var(--accent)" stroke-width="1"/>';
    s += '<circle cx="' + x(0) + '" cy="' + top[0][1].toFixed(1) + '" r="4" fill="var(--accent)"/>';
    s += '<text x="' + (x(0) + 8) + '" y="' + (top[0][1] - 8).toFixed(1) + '" style="fill:var(--ink)">' + d.hours[0].paths[state.path].muf.toFixed(1) + ' MHz</text>';
    d.hours.forEach(function (h, i) {
      if (every(i, 3)) s += '<text x="' + x(i).toFixed(1) + '" y="' + (H - B + 34) + '" text-anchor="middle">' + hourOf(h.time) + '</text>';
    });
    s += '<text x="' + L + '" y="' + (H - 1) + '">Lokal tid · tall i MHz: MUF oransje, LUF lilla</text>';
    $("chart").innerHTML = s + '</svg>';
  }
  // ---------- Klokke ----------
  function two(n) { return (n < 10 ? "0" : "") + n; }
  function renderClock() {
    var now = Date.now(), u = new Date(now);
    $("clockLocal").textContent = fmt(now, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
    $("clockUtc").textContent = two(u.getUTCHours()) + ":" + two(u.getUTCMinutes());
  }
  function render() {
    renderStation(); renderPlace(); renderClock(); renderAlerts(); renderIndices(); renderModel(); renderNowcast(); renderWsprNote(); renderLayers(); renderRaw(); renderTabs(); renderTarget(); renderNow(); renderGrid(); renderChart();
  }

  // ---------- Søk ----------
  function choose(p) {
    state.place = { name: p.name, lat: p.lat, lon: p.lon, tz: p.tz };
    $("results").hidden = true;
    $("err").hidden = true;
    try { localStorage.setItem("radiovaer.place", JSON.stringify(state.place)); } catch (e) {}
    compute();
    Promise.all([loadVoacapRows(), loadVoacapDir()]).then(function (l) { if (l[0] || l[1]) compute(); });
  }
  function showResults(q, res) {
    if (!res.length) {
      $("err").textContent = "Fant ikke «" + q + "». Prøv et stedsnavn, en Maidenhead-lokator (for eksempel JP20) eller koordinater (59.9, 10.7).";
      $("err").hidden = false; $("results").hidden = true;
      return;
    }
    if (res.length === 1) return choose(res[0]);
    var ul = $("results");
    ul.innerHTML = "";
    res.forEach(function (r) {
      var li = document.createElement("li"), b = document.createElement("button");
      b.type = "button";
      b.innerHTML = esc(r.name) + (r.detail ? "<small>" + esc(r.detail) + "</small>" : "");
      b.addEventListener("click", function () { choose(r); });
      li.appendChild(b); ul.appendChild(li);
    });
    $("err").hidden = true;
    ul.hidden = false;
  }
  function search(q) {
    q = q.trim();
    if (!q) return;
    var direct = parseDirect(q);
    if (direct) return choose(direct);
    var url = "https://geocoding-api.open-meteo.com/v1/search?count=6&language=nb&format=json&name=" + encodeURIComponent(q);
    fetch(url).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) {
      showResults(q, (d.results || []).map(function (x) {
        return {
          name: x.name, detail: [x.admin1, x.country].filter(Boolean).join(", "),
          lat: x.latitude, lon: x.longitude, tz: x.timezone || approxTz(x.longitude)
        };
      }));
    }).catch(function () {
      showResults(q, localCities(q));
    });
  }

  ["Bergen", "Tromsø", "JO59", "New York", "Sydney"].forEach(function (ex) {
    var b = document.createElement("button");
    b.type = "button"; b.textContent = ex;
    b.addEventListener("click", function () { $("q").value = ex; search(ex); });
    document.querySelector(".ex").appendChild(b);
  });
  $("search").addEventListener("submit", function (e) { e.preventDefault(); search($("q").value); });
  $("tabs").addEventListener("click", function (e) {
    var b = e.target.closest("[data-path]");
    if (!b) return;
    state.path = b.getAttribute("data-path");
    try { localStorage.setItem("radiovaer.path", state.path); } catch (er) {}
    render();
  });

  // ---------- Din stasjon ----------
  // Lagres bare i nettleseren. Tomme felt betyr standardverdien (100 W, 2 dBi, blandede krav).
  function stationProfile() {
    var s = state.station;
    try {
      var st = s && (s.mode || s.power != null || s.gain != null || s.noise) ? M.stationProfile(s.mode || null, s.power, s.gain, s.noise || null) : null;
      // Vertikale antenner kobler til bakkebølgen (GW_POL_DB i model.py); samme typer som antenna= i API-et.
      if (st && ANT_TYPES[s.gain]) st.antenna = ANT_TYPES[s.gain];
      return st;
    } catch (e) { return null; }
  }
  var ANT_TYPES = { "0": "vertical", "-4": "short_vertical" };
  function stationGround() { return state.station && state.station.ground ? state.station.ground : null; }
  function stationQuery() {
    var s = state.station;
    if (!s) return "";
    return (s.mode ? "&mode=" + s.mode : "") + (s.power != null ? "&power=" + s.power : "") +
      (s.gain != null ? (ANT_TYPES[s.gain] ? "&antenna=" + ANT_TYPES[s.gain] : "&gain=" + s.gain) : "") + (s.noise ? "&noise=" + s.noise : "") +
      (s.ground ? "&ground=" + s.ground : "");
  }
  function renderStation() {
    $("stReset").hidden = !stationProfile() && !stationGround();
  }
  function setStation(s) {
    if (s && !s.mode && s.power == null && s.gain == null && !s.noise && !s.ground) s = null;
    state.station = s;
    try { localStorage.setItem("radiovaer.station", JSON.stringify(s)); } catch (e) {}
    compute();
  }
  function stationFromForm() {
    var mode = $("stMode").value, ant = $("stAnt").value;
    var pw = parseFloat(String($("stPower").value).replace(",", "."));
    var gain = ant === "custom" ? parseFloat(String($("stGain").value).replace(",", ".")) : ant === "" ? NaN : +ant;
    $("stGainWrap").hidden = ant !== "custom";
    return {
      mode: mode || null,
      power: isFinite(pw) && pw > 0 ? clamp(pw, 0.1, 1500) : null,
      gain: isFinite(gain) ? clamp(gain, -20, 20) : null,
      noise: $("stNoise").value || null,
      ground: $("stGround").value || null
    };
  }
  function fillStationForm(s) {
    s = s || {};
    $("stMode").value = s.mode || "";
    $("stPower").value = s.power != null ? s.power : "";
    var preset = Array.prototype.some.call($("stAnt").options, function (o) { return o.value !== "custom" && o.value !== "" && +o.value === s.gain; });
    $("stAnt").value = s.gain == null ? "" : preset ? String(s.gain) : "custom";
    $("stGain").value = s.gain != null ? s.gain : "";
    $("stGainWrap").hidden = $("stAnt").value !== "custom";
    $("stNoise").value = typeof s.noise === "string" && M.NOISE_ENVS[s.noise] ? s.noise : "";
    $("stGround").value = s.ground && M.GW_GROUNDS[s.ground] ? s.ground : "";
  }
  (function () {
    ["stMode", "stAnt", "stPower", "stGain", "stNoise", "stGround"].forEach(function (id) {
      $(id).addEventListener("change", function () { setStation(stationFromForm()); });
    });
    $("stationForm").addEventListener("submit", function (e) { e.preventDefault(); setStation(stationFromForm()); });
    $("stReset").addEventListener("click", function () { fillStationForm(null); setStation(null); });
  })();

  // ---------- Mål ----------
  function setTarget(t) {
    state.target = t;
    $("targetErr").hidden = true;
    if (t) state.path = "target";
    else if (state.path === "target") state.path = "dx";
    try {
      localStorage.setItem("radiovaer.target", JSON.stringify(t));
      localStorage.setItem("radiovaer.path", state.path);
    } catch (e) {}
    compute();
    loadVoacapDir().then(function (loaded) { if (loaded) compute(); });
  }
  function targetError(msg) { $("targetErr").textContent = msg; $("targetErr").hidden = false; }
  function searchTarget(q) {
    q = q.trim();
    if (!q) return;
    var direct = parseDirect(q);
    if (direct) { $("targetPreset").value = ""; return setTarget({ name: direct.name, lat: direct.lat, lon: direct.lon }); }
    var url = "https://geocoding-api.open-meteo.com/v1/search?count=1&language=nb&format=json&name=" + encodeURIComponent(q);
    fetch(url).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) {
      var x = (d.results || [])[0];
      if (!x) throw new Error("ingen treff");
      $("targetPreset").value = "";
      setTarget({ name: x.name + (x.country ? ", " + x.country : ""), lat: x.latitude, lon: x.longitude });
    }).catch(function () {
      var c = localCities(q)[0];
      if (c) setTarget({ name: c.name, lat: c.lat, lon: c.lon });
      else targetError("Fant ikke «" + q + "» som mål. Prøv en by, en lokator (for eksempel PM95) eller koordinater (35.7, 139.7).");
    });
  }
  (function () {
    var err = document.createElement("p");
    err.className = "err"; err.id = "targetErr"; err.hidden = true;
    $("targetForm").appendChild(err);
    var sel = $("targetPreset");
    TARGETS.forEach(function (t, i) {
      var o = document.createElement("option");
      o.value = String(i); o.textContent = t[0] + " (" + t[1] + ")";
      sel.appendChild(o);
    });
    sel.addEventListener("change", function () {
      if (sel.value === "") return;
      var t = TARGETS[+sel.value];
      $("targetQ").value = "";
      setTarget({ name: t[0], lat: t[2], lon: t[3] });
    });
    $("targetForm").addEventListener("submit", function (e) { e.preventDefault(); searchTarget($("targetQ").value); });
    $("targetClear").addEventListener("click", function () { sel.value = ""; $("targetQ").value = ""; setTarget(null); });
  })();

  try {
    var sp = JSON.parse(localStorage.getItem("radiovaer.place") || "null");
    if (sp && typeof sp.lat === "number") state.place = sp;
    var st = JSON.parse(localStorage.getItem("radiovaer.target") || "null");
    if (st && typeof st.lat === "number") {
      state.target = st;
      TARGETS.forEach(function (t, i) { if (t[0] === st.name && t[2] === st.lat) $("targetPreset").value = String(i); });
    }
    var ss = JSON.parse(localStorage.getItem("radiovaer.station") || "null");
    if (ss && typeof ss === "object") { state.station = ss; fillStationForm(ss); }
    var pp = localStorage.getItem("radiovaer.path");
    if (pp === "nvis" || pp === "eu" || pp === "dx" || (pp === "target" && state.target)) state.path = pp;
  } catch (e) {}

  loadAll();
  loadValidation();
  setInterval(loadAll, 15 * 60 * 1000);
  setInterval(function () { if (state.place) renderClock(); }, 10 * 1000);
})();
