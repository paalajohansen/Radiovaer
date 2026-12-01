/* Radiovær: visning. Prognosen regnes ut i nettleseren med model.js fra
 * VOACAP-tabellene i data/voacap/, og romværet leses fra data/indices.json,
 * som publiseres hver time. */
(function () {
  "use strict";
  var M = window.RadiovaerModel;
  var RLABEL = ["Stengt", "Svakt", "Godt", "Meget godt"];
  var SHORT = { nvis: "Nær", eu: "Europa", dx: "DX" };
  var HOURS = 48;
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
  var state = {
    place: { name: "Oslo", lat: 59.91, lon: 10.75, tz: "Europe/Oslo" },
    path: "dx", live: null, data: null,
    voacap: { meta: null, rows: {} }
  };

  function $(id) { return document.getElementById(id); }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function bandLabel(n) { return n.replace("m", " m"); }
  function clamp(x, a, b) { return Math.max(a, Math.min(b, x)); }

  function fmt(t, opts) {
    try { return new Intl.DateTimeFormat("nb-NO", Object.assign({ timeZone: state.place.tz }, opts)).format(new Date(t)); }
    catch (e) { return new Intl.DateTimeFormat("nb-NO", Object.assign({ timeZone: "UTC" }, opts)).format(new Date(t)); }
  }
  function hourOf(t) { return fmt(t, { hour: "2-digit", hourCycle: "h23" }); }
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
    var kpAt = M.kpWithEstimate(M.kpFromSeries(live.kp_series, live.kp_now), live.kp_estimate);
    // Røntgenutbrudd og protonhendelser målt nå gir ekstra dempning som klinger av.
    var events = { xray: live.xray ? live.xray.flux : null, protons: live.protons ? live.protons.flux : null };
    // Sporadisk E sett i WSPR-spotter siste time åpner 12–6 m for Europa-avstanden.
    if (live.es && live.es.cells) events.es = live.es.cells;
    var p = state.place, now = Date.now();
    // Modellen justeres mot målte ionosonder i nærheten.
    // Én justering per avstand, regnet der signalet reflekteres (midtveis på hvert hopp).
    var none = { factor: 1, stations: [] };
    var nc = !state.ionosondes ? { nvis: none, eu: none, dx: none }
      : M.nowcastPaths(p.lat, p.lon, now, state.ionosondes.stations, sfi, kpAt);
    var corr = { nvis: nc.nvis.factor, eu: nc.eu.factor, dx: nc.dx.factor };
    function measuredPaths(nc) { return Object.keys(nc).filter(function (k) { return nc[k].stations.length > 0; }); }
    var vc = voacapHere(), meta = state.voacap.meta, vsfi = vc ? M.sfiFromSsn(meta.ssn) : null;
    // Til slutt flyttes de nærmeste timene mot det WSPR-spottene rundt stedet viste siste time.
    var ws = state.wspr, wn = ws ? M.wsprNowcast(p.lat, p.lon, ws.cells) : null;
    var hours = M.forecast(p.lat, p.lon, now, HOURS, sfi, kpAt, corr, vc, vsfi, events, measuredPaths(nc));
    if (wn) M.applyWspr(hours, wn, Date.parse(ws.time));
    state.data = {
      sfi: sfi, kpNow: kpNow, ssn: Math.round(M.ssnFromSfi(sfi)),
      locator: toLocator(p.lat, p.lon), gm: M.geomagLat(p.lat, p.lon), nowcast: nc, voacap: !!vc,
      hours: hours, wspr: wn, wsprTime: ws ? ws.time : null, server: false,
      raw: { now: now, kpAt: kpAt, events: events, vc: vc, vsfi: vsfi }
    };
    render();
    fetchServerForecast(p, state.data);
  }

  // Prognosen regnes også på serveren (api/v1/forecast.php), med WSPR-spotter som er
  // høyst 10 minutter gamle. Svarer den, erstatter den utregningen i nettleseren;
  // ellers blir nettleserens prognose stående.
  function fetchServerForecast(place, local) {
    var url = "api/v1/forecast.php?lat=" + place.lat.toFixed(4) + "&lon=" + place.lon.toFixed(4) + "&hours=" + HOURS;
    fetch(url).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (f) {
      if (state.place !== place || state.data !== local || !f.hours || f.hours.length !== local.hours.length) return;
      local.hours = f.hours;
      local.nowcast = f.nowcast;
      local.wspr = f.wspr ? f.wspr.obs : null;
      local.wsprTime = f.wspr ? f.wspr.time : null;
      local.server = true;
      render();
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
  function loadVoacapMeta() {
    return fetch("data/voacap/meta.json", { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (m) {
      var old = state.voacap.meta;
      if (!old || old.generated_at !== m.generated_at) state.voacap = { meta: m, rows: {} };
    }).catch(function () { state.voacap = { meta: null, rows: {} }; });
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

  function loadWspr() {
    return fetch("data/wspr.json", { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (d) { state.wspr = d; }).catch(function () { state.wspr = null; });
  }

  function loadAll() {
    return loadIonosondes().then(loadWspr).then(loadVoacapMeta).then(loadVoacapRows).then(loadIndices);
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
      '<p class="src">Skjevhet over null betyr at modellen lovet mer enn spottene viste. Målt SNR er omregnet til 100 W; tersklene er 15, 30 og 45 dB-Hz for svakt, godt og meget godt.</p>';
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
      el.textContent = "Prognose fra VOACAP (median for " + month + ", solflekktall " + m.ssn + "), justert for Kp, målt foF2 og WSPR-spotter" +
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
      if (l.kp_now >= 5) out.push("<b>Geomagnetisk storm G" + Math.min(5, Math.floor(l.kp_now) - 4) + "</b> · Kp " + l.kp_now.toFixed(1) + ". Lavere MUF og nordlysabsorpsjon langt nord.");
    }
    $("alerts").innerHTML = out.map(function (x) { return "<p>" + x + "</p>"; }).join("");
    $("alerts").hidden = !out.length;
  }

  // ---------- Rådata for gjeldende time ----------
  function num(x, d) { return x == null || isNaN(x) ? "–" : (+x).toFixed(d == null ? 1 : d); }
  function sci(x) { return x == null ? "–" : x.toExponential(1).replace("e", "·10^").replace("^+", "^").replace(/\^(-?\d+)/, "<sup>$1</sup>"); }
  // Celler med Es-spotter nær refleksjonspunktene for Europa-avstanden.
  function esSeen(p, cells, es) {
    if (!es) return "ingen data";
    var pts = null, near = (cells || []).filter(function (c) {
      pts = pts || M.controlPoints(p.lat, p.lon, "eu");
      return pts.some(function (q) { return M.distanceKm(q[0], q[1], c.lat, c.lon) <= M.ES_RADIUS_KM; });
    });
    var all = (es.cells || []).length;
    if (!near.length) return "ingen nær stedet (" + all + " steder i verden siste " + es.window_min + " min)";
    return near.map(function (c) {
      return c.band + " " + c.n + " spotter, siste " + c.time.slice(11, 16) + " UTC (" + num(c.lat, 0) + ", " + num(c.lon, 0) + ")";
    }).join(" · ") + " <small>midtpunkter fra WSPR</small>";
  }

  // Det WSPR-spottene rundt stedet sier per avstand: bånd som går (med SNR) og bånd som er stille.
  function wsprSeen(wn) {
    if (!state.data.wsprTime) return "ingen data";
    if (!wn || !Object.keys(wn).length) return "ingen WSPR-stasjoner inntil " + M.WSPR_RADIUS_KM + " km";
    return M.PATHS.map(function (pp) {
      var bs = wn[pp.id] || {}, open = [], quiet = [];
      M.BANDS.forEach(function (b) {
        var o = bs[b.name];
        if (!o || o.obs == null) return;
        if (o.obs > 0) open.push(bandLabel(b.name) + " " + num(o.snr, 0));
        else quiet.push(bandLabel(b.name));
      });
      return SHORT[pp.id] + ": " + (open.length ? open.join(", ") : "ingen") + (quiet.length ? " · stille: " + quiet.join(", ") : "");
    }).join(" · ") + " <small>åpne bånd med SNR i dB-Hz ved 100 W, hentet " + esc(state.data.wsprTime.slice(11, 16)) + " UTC</small>";
  }

  function renderRaw() {
    var d = state.data, r = d.raw, p = state.place, l = state.live || FALLBACK, h0 = d.hours[0];
    var t = Date.parse(h0.time), kp = r.kpAt(t), io = M.iono(p.lat, p.lon, t, d.sfi, kp);
    var elev = Math.asin(clamp(io.sunCos, -1, 1)) * 180 / Math.PI;
    var corr = h0.fof2, base = M.iono(p.lat, p.lon, t, r.vsfi == null ? d.sfi : r.vsfi, 0).fof2;
    var k = r.events ? r.events : {};
    var kpSrc = l.kp_estimate && Math.abs(t - Date.parse(l.kp_estimate.time)) <= 1.5 * 3600e3 ? "estimert fra minuttdata" : "3-timersblokk";
    var nc = d.nowcast, m = state.voacap.meta;
    var rows = [
      ["Time (UTC)", h0.time.replace("T", " ").replace(":00Z", "")],
      ["Sted", num(p.lat, 2) + ", " + num(p.lon, 2) + " · geomagnetisk " + num(d.gm, 1) + "°"],
      ["Solhøyde", num(elev, 1) + "° (cos χ " + num(io.sunCos, 3) + ")"],
      ["Solfluks F10.7", num(d.sfi, 1) + " sfu" + (l.sfi_time ? " · målt " + esc(l.sfi_time) : "")],
      ["Solflekktall", num(d.ssn, 0) + " (fra SFI)" + (m ? " · VOACAP-tabeller for " + m.ssn : "")],
      ["Kp brukt", num(kp, 2) + " · " + kpSrc],
      ["Røntgen 0,1–0,8 nm", l.xray ? sci(l.xray.flux) + " W/m² (" + flareClass(l.xray.flux) + "), topp siste time " + flareClass(l.xray.peak_1h || l.xray.flux) : "–"],
      ["Protoner ≥ 10 MeV", l.protons ? num(l.protons.flux, 2) + " pfu" : "–"],
      ["Polkalottgrense", num(M.pcaCutoff(kp), 1) + "° geomagnetisk"],
      ["foF2 enkel modell", num(io.fof2, 2) + " MHz (rolig dag " + num(base, 2) + ")"],
      ["Ionosondejustering", M.PATHS.map(function (pp) {
        var n = nc[pp.id];
        return SHORT[pp.id] + " × " + num(n.factor, 3) + " (" + (n.stations.length ? n.stations.slice(0, 3).map(function (x) {
          return esc(x.code) + " " + num(x.fof2, 2) + "/" + num(x.model, 2);
        }).join(", ") : "ingen") + ")";
      }).join(" · ") + " <small>målt/modell MHz</small>"],
      ["foF2 brukt", num(corr, 2) + " MHz over stedet · MUF-faktor mot VOACAP " + M.PATHS.map(function (pp) {
        return SHORT[pp.id] + " × " + num(io.fof2 * nc[pp.id].factor / base, 3);
      }).join(", ")],
      ["Ekstra D-lagsdempning", ["nvis", "eu", "dx"].map(function (pid) {
        var kk = M.dlayerK(p.lat, p.lon, t, 0, kp, k.xray, k.protons) * M.DLAYER_PASSES[pid];
        return SHORT[pid] + " " + (kk > 0 ? num(kk / 49, 1) + " dB på 40 m" : "0");
      }).join(" · ")],
      ["Sporadisk E sett", esSeen(p, k.es, l.es)],
      ["WSPR siste time", wsprSeen(d.wspr)],
      ["VOACAP", m ? (d.voacap ? "median for " + m.year + "-" + String(m.month).padStart(2, "0") + ", regnet " + esc(m.generated_at.replace("T", " ").slice(0, 16)) + " UTC" : "tabeller ikke lastet") : "mangler"]
    ];
    var html = '<table class="raw"><tbody>' + rows.map(function (x) { return "<tr><th scope=\"row\">" + x[0] + "</th><td>" + x[1] + "</td></tr>"; }).join("") + "</tbody></table>";
    var hour = new Date(t).getUTCHours();
    html += '<table class="raw bands"><thead><tr><th>Bånd</th>' + M.PATHS.map(function (pp) {
      return '<th colspan="2">' + SHORT[pp.id] + "</th>";
    }).join("") + '</tr><tr><th></th>' + M.PATHS.map(function () { return "<th>SNR</th><th>Rating</th>"; }).join("") + "</tr></thead><tbody>";
    html += '<tr><th scope="row">MUF / LUF</th>' + M.PATHS.map(function (pp) {
      var pd = h0.paths[pp.id], v = r.vc ? r.vc[pp.id].muf[hour] : null;
      return '<td colspan="2">' + num(pd.muf) + " / " + num(pd.luf) + (v ? " <small>(VOACAP " + num(v) + ")</small>" : "") + "</td>";
    }).join("") + "</tr>";
    M.BANDS.forEach(function (b) {
      var vi = M.VOACAP_BANDS.indexOf(b);
      html += '<tr><th scope="row">' + bandLabel(b.name) + "</th>" + M.PATHS.map(function (pp) {
        var snr = r.vc && vi >= 0 ? num(r.vc[pp.id].snr[hour][vi], 0) : "–", br = h0.paths[pp.id].bands[b.name];
        return "<td>" + snr + "</td><td>" + br.rating + (br.es ? " Es" : "") + (br.wspr ? " W" + (br.wspr > 0 ? "+" : "") + br.wspr : "") + "</td>";
      }).join("") + "</tr>";
    });
    $("raw").innerHTML = html + "</tbody></table>";
  }

  function renderNowcast() {
    var nc = state.data.nowcast, el = $("iono");
    var all = {};
    M.PATHS.forEach(function (p) { nc[p.id].stations.forEach(function (s) { all[s.code] = s; }); });
    if (!Object.keys(all).length) { el.textContent = "Ingen ionosonde har ferske målinger nær deg eller langs stiene, så prognosen er ren modell."; return; }
    var parts = M.PATHS.map(function (p) {
      var pct = Math.round((nc[p.id].factor - 1) * 100);
      return SHORT[p.id] + " " + (nc[p.id].stations.length ? (pct > 0 ? "+" : "") + pct + " %" : "ingen data");
    });
    var near = nc.nvis.stations[0];
    el.textContent = "MUF justert mot målt foF2 der signalet reflekteres: " + parts.join(", ") + ". " +
      (near ? "Nærmeste ionosonde: " + near.name.split(",")[0] + " " + near.fof2.toFixed(1) + " MHz (modellen sa " + near.model.toFixed(1) + "). " : "") +
      "Justeringen avtar mot ren modell de neste timene.";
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
    M.PATHS.forEach(function (p) { Object.keys(wn[p.id] || {}).forEach(function (b) { if (wn[p.id][b].obs != null) n++; }); });
    el.textContent = !n ? "For få WSPR-stasjoner nær deg siste time til å justere prognosen." :
      "WSPR-spotter nær deg siste time: " + (up || down ? (up ? up + " bånd hevet" : "") + (up && down ? " og " : "") + (down ? down + " senket" : "") +
        " nå (merket ↑ ↓), og justeringen avtar de neste par timene." : "prognosen stemmer med det som går nå.");
  }

  function renderIndices() {
    var d = state.data;
    $("sfiOut").textContent = Math.round(d.sfi);
    $("kpOut").textContent = (+d.kpNow).toFixed(d.kpNow % 1 ? 1 : 0);
    $("ssnOut").textContent = d.ssn;
  }
  function renderNow() {
    var h = state.data.hours[0];
    $("now").innerHTML = M.PATHS.map(function (p) {
      var pd = h.paths[p.id], max = 0, best = [];
      M.BANDS.forEach(function (b) { max = Math.max(max, pd.bands[b.name].rating); });
      if (max > 0) M.BANDS.forEach(function (b) { if (pd.bands[b.name].rating === max) best.push(bandLabel(b.name)); });
      return '<div class="now-card"><span class="lbl">' + SHORT[p.id] + ' nå</span>' +
        '<span class="best">' + (max ? listBands(best.slice(0, 3)) : "Stengt") + '</span>' +
        '<span class="sub">' + (max ? RLABEL[max] + " · " : "") + 'MUF ' + pd.muf.toFixed(1) + ' MHz · LUF ' + pd.luf.toFixed(1) + ' MHz</span></div>';
    }).join("");
  }
  function renderTabs() {
    $("tabs").innerHTML = M.PATHS.map(function (p) {
      return '<button type="button" class="tab" role="tab" aria-selected="' + (p.id === state.path) + '" data-path="' + p.id + '">' + esc(p.name) + '</button>';
    }).join("");
  }
  function renderGrid() {
    var d = state.data, p = M.PATHS.filter(function (x) { return x.id === state.path; })[0];
    $("gridTitle").textContent = "Neste 48 timer · " + p.name;
    var days = [], cur = null;
    d.hours.forEach(function (h) {
      var dd = dayOf(h.time);
      if (!cur || cur.d !== dd) { cur = { d: dd, n: 0 }; days.push(cur); }
      cur.n++;
    });
    var out = '<thead><tr class="days"><th></th>' + days.map(function (x) {
      return '<th colspan="' + x.n + '">' + (x.n >= 3 ? x.d : "") + '</th>';
    }).join("") + '</tr><tr><th></th>' + d.hours.map(function (h, i) {
      return '<th class="' + (i === 0 ? "nowcol" : "") + '">' + hourOf(h.time) + '</th>';
    }).join("") + '</tr></thead><tbody>';
    out += '<tr class="kp"><th scope="row"><b>Kp</b></th>' + d.hours.map(function (h) {
      return '<td class="' + (h.kp >= 5 ? "storm" : "") + '" title="Kp ' + h.kp + '">' + Math.round(h.kp) + '</td>';
    }).join("") + '</tr>';
    M.BANDS.forEach(function (b) {
      out += '<tr><th scope="row"><b>' + bandLabel(b.name) + '</b><i>' + (b.mhz < 10 ? b.mhz.toFixed(1) : Math.round(b.mhz)) + '</i></th>';
      d.hours.forEach(function (h, i) {
        var c = h.paths[state.path].bands[b.name];
        out += '<td class="r' + c.rating + (i === 0 ? " nowcol" : "") + '" title="' + bandLabel(b.name) + " kl. " + hourOf(h.time) + ": " + RLABEL[c.rating] + (c.es ? " (sporadisk E)" : "") +
          (c.wspr ? " (" + (c.wspr > 0 ? "hevet" : "senket") + " etter WSPR-spotter)" : "") + '">' + (c.es ? "Es" : c.wspr ? (c.wspr > 0 ? "↑" : "↓") : "") + '</td>';
      });
      out += '</tr>';
    });
    $("grid").innerHTML = out + '</tbody>';
  }
  function renderChart() {
    var d = state.data, W = 980, H = 318, L = 54, Rm = 40, T = 14, B = 52;
    var fmin = 1.5, fmax = 60, n = d.hours.length, cw = (W - L - Rm) / n;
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
    // MUF og LUF skrevet ut hver sjette time (LUF bare når den ligger godt under MUF).
    d.hours.forEach(function (h, i) {
      if (i === 0 || i % 6 !== 0 || i > n - 2) return;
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
      if (i % 3 === 0) s += '<text x="' + x(i).toFixed(1) + '" y="' + (H - B + 34) + '" text-anchor="middle">' + hourOf(h.time) + '</text>';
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
    renderPlace(); renderClock(); renderAlerts(); renderIndices(); renderModel(); renderNowcast(); renderWsprNote(); renderRaw(); renderNow(); renderTabs(); renderGrid(); renderChart();
  }

  // ---------- Søk ----------
  function choose(p) {
    state.place = { name: p.name, lat: p.lat, lon: p.lon, tz: p.tz };
    $("results").hidden = true;
    $("err").hidden = true;
    try { localStorage.setItem("radiovaer.place", JSON.stringify(state.place)); } catch (e) {}
    compute();
    loadVoacapRows().then(function (loaded) { if (loaded) compute(); });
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

  try {
    var sp = JSON.parse(localStorage.getItem("radiovaer.place") || "null");
    if (sp && typeof sp.lat === "number") state.place = sp;
    var pp = localStorage.getItem("radiovaer.path");
    if (pp === "nvis" || pp === "eu" || pp === "dx") state.path = pp;
  } catch (e) {}

  loadAll();
  loadValidation();
  setInterval(loadAll, 15 * 60 * 1000);
  setInterval(function () { if (state.place) renderClock(); }, 10 * 1000);
})();
