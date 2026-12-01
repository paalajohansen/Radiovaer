/* Radiovær: utstrålingsvinkel (take-off angle) for en gitt avstand og frekvens.
 *
 * Ionosfæren beskrives som parabolske lag (E, F1 om dagen, F2) med kritisk frekvens fo,
 * toppen hm og halvtykkelse ym. Vinkelen regnes med jordkrumning (jordradius 6371 km).
 *
 * Etter Breit og Tuves og Martyns teoremer gir en speilrefleksjon i den VIRTUELLE høyden h'
 * riktig vinkel og gangtid for en skrå sti, når h' er den virtuelle høyden en ionosonde ville
 * målt rett opp på den ekvivalente frekvensen fv = f·cos(φ) (φ = innfallsvinkelen mot laget).
 * Den reelle høyden der signalet snur, er lavere; en trekant tegnet til den gir for lav vinkel.
 * Begge vises, men det er vinkelen fra den virtuelle høyden som er den fysisk riktige.
 *
 * Brukes i nettleseren (window.RadiovaerAngle) og fra Node. frontend/api/v1/angle.php speiler
 * denne fila linje for linje; backend/tests/test_angle_parity.py sjekker at de svarer likt.
 */
(function (root) {
  "use strict";
  var M = typeof module !== "undefined" && module.exports ? require("./model.js") : root.RadiovaerModel;
  var R = 6371, RAD = Math.PI / 180;
  var MIN_ELEV = 3;          // grader; lavere enn dette er lite realistisk med vanlige antenner
  var MAX_HOPS = 12;
  var IONO_MAX_KM = 1500, IONO_MAX_AGE_H = 3, IONO_TAU_H = 6;

  function clamp(x, a, b) { return Math.max(a, Math.min(b, x)); }
  function r1(x) { return Math.round(x * 10) / 10; }
  function r2(x) { return Math.round(x * 100) / 100; }

  /* Kp for tidspunktet t fra indices.json (siste 3-timersblokk som har startet, ellers kp_now). */
  function kpAt(live, t) {
    var kp = live && live.kp_now != null ? live.kp_now : 2, best = -Infinity;
    ((live && live.kp_series) || []).forEach(function (s) {
      var ts = M.parseUtc ? M.parseUtc(s.time) : Date.parse(s.time);
      if (ts <= t && ts > best) { best = ts; kp = s.kp; }
    });
    return kp;
  }

  /* Lagene over et punkt ved tidspunktet t. foF2 fra modellen, justert mot ionosonder inntil
   * 1500 km unna (målt de siste 3 timene, justeringen klinger av med 6 timers tidskonstant).
   * hmF2 målt fra de samme ionosondene når t er nær nå, ellers typisk dag/natt-verdi. */
  function layersAt(lat, lon, t, sfi, kp, stations, nowMs) {
    var io = M.iono(lat, lon, t, sfi, kp), c = io.sunCos, ssn = io.ssn;
    var num = 0, den = 0, hnum = 0, hden = 0, used = [];
    var near = Math.abs(t - nowMs) / 3600e3;
    (stations || []).forEach(function (st) {
      if (st.fof2 == null) return;
      var ts = Date.parse(st.time), age = (nowMs - ts) / 3600e3;
      var km = M.distanceKm(lat, lon, st.lat, st.lon);
      if (km > IONO_MAX_KM || !(age >= -0.25 && age <= IONO_MAX_AGE_H)) return;
      var w = (st.cs != null ? st.cs : 50) / 100 / (1 + Math.pow(km / 500, 2));
      var model = M.iono(st.lat, st.lon, ts, sfi, kp).fof2;
      num += w * Math.log(st.fof2 / model); den += w;
      if (st.hmf2 != null) { hnum += w * st.hmf2; hden += w; }
      used.push(st.code);
    });
    var factor = den > 0 ? clamp(Math.exp(num / (den + 0.3)), 0.5, 1.8) : 1;
    factor = Math.pow(factor, Math.exp(-near / IONO_TAU_H));
    var fof2 = io.fof2 * factor;
    var day = clamp((c + 0.1) / 0.4, 0, 1);
    var hmf2 = hden > 0 && near <= IONO_MAX_AGE_H ? hnum / hden : 320 - 50 * day;
    var foe = c > 0 ? Math.max(0.6, 0.9 * Math.pow((180 + 1.44 * ssn) * c, 0.25)) : 0.6;
    var fof1 = c > 0.3 ? (4.3 + 0.01 * ssn) * Math.pow(c, 0.2) : null;
    if (fof1 != null && fof1 >= 0.9 * fof2) fof1 = null;
    var layers = [{ name: "E", fo: r2(foe), hm: 110, ym: 20 }];
    if (fof1 != null) layers.push({ name: "F1", fo: r2(fof1), hm: 190, ym: 40 });
    layers.push({ name: "F2", fo: r2(fof2), hm: Math.round(hmf2), ym: Math.min(100, Math.round(hmf2) - 140) });
    return {
      layers: layers, sun_cos: r2(c), absorption: r2(io.absorption), ssn: Math.round(ssn),
      ionosondes: used, hmf2_measured: hden > 0 && near <= IONO_MAX_AGE_H
    };
  }

  /* Elevasjon (grader) for et hopp på hopKm med speilpunkt i høyden h, og innfallsvinkelens
   * cosinus i høyden hAt (krum jord, rett linje opp til speilpunktet). */
  function elevation(hopKm, h) {
    var th = hopKm / (2 * R);
    return Math.atan2(Math.cos(th) - R / (R + h), Math.sin(th)) / RAD;
  }
  function cosInc(beta, hAt) {
    var s = R * Math.cos(beta * RAD) / (R + hAt);
    return Math.sqrt(Math.max(0, 1 - s * s));
  }

  /* Ekstra virtuell høyde fra å gå gjennom et helt parabolsk lag (a = fo/fv < 1). */
  function retardation(L, a) { return L.ym * (Math.log((1 + a) / (1 - a)) / a - 2); }

  /* Ett hopp på hopKm som reflekteres i lag L. Returnerer null når geometrien ikke går
   * (ville krevd negativ vinkel), ellers status ok/penetrates/screened med vinkler og høyder. */
  function solveHop(L, below, hopKm, f) {
    var hb = L.hm - L.ym, hv = hb + 0.5 * L.ym, beta, fv, rr, retard;
    for (var i = 0; i < 80; i++) {
      beta = elevation(hopKm, hv);
      if (beta < 0) return null;
      fv = f * cosInc(beta, hv);
      rr = fv / L.fo;
      if (rr >= 0.999 || hv > L.hm + 4 * L.ym) return { status: "penetrates", elevation: beta };
      retard = 0;
      for (var j = 0; j < below.length; j++) {
        var a = below[j].fo / (f * cosInc(beta, below[j].hm));
        if (a < 0.999) retard += retardation(below[j], a);
      }
      var next = hb + L.ym * (rr / 2) * Math.log((1 + rr) / (1 - rr)) + retard;
      if (Math.abs(next - hv) < 0.02) { hv = next; break; }
      hv = 0.5 * (hv + next);
    }
    beta = elevation(hopKm, hv);
    fv = f * cosInc(beta, hv); rr = Math.min(fv / L.fo, 0.999);
    var real = L.hm - L.ym * Math.sqrt(1 - rr * rr);
    var screen = null;
    below.forEach(function (B) {
      if (!screen && f * cosInc(beta, B.hm) < B.fo) screen = B.name;
    });
    return {
      status: screen ? "screened" : "ok", screened_by: screen, elevation: beta,
      elevation_real: elevation(hopKm, real), virtual_height: hv, real_height: real, fv: fv
    };
  }

  /* Høyeste frekvens laget reflekterer på denne hopplengden (MUF for moden). */
  function modeMuf(L, below, hopKm) {
    var lo = L.fo, hi = L.fo * 12;
    for (var i = 0; i < 40; i++) {
      var mid = (lo + hi) / 2, s = solveHop(L, below, hopKm, mid);
      if (s && s.status !== "penetrates") lo = mid; else hi = mid;
    }
    return lo;
  }

  /* Alle moder (lag × antall hopp) for avstanden km og frekvensen mhz.
   * For hvert lag tas færrest mulige hopp (vinkel minst MIN_ELEV) og ett hopp til. */
  function compute(km, mhz, layers) {
    var modes = [];
    layers.forEach(function (L, idx) {
      var below = layers.slice(0, idx), found = 0;
      for (var n = 1; n <= MAX_HOPS && found < 2; n++) {
        var hop = km / n;
        var s = solveHop(L, below, hop, mhz);
        if (!s || s.elevation < MIN_ELEV) continue;
        found++;
        var m = { layer: L.name, hops: n, hop_km: Math.round(hop), status: s.status, muf: r2(modeMuf(L, below, hop)) };
        if (s.status !== "penetrates") {
          m.elevation = r1(s.elevation); m.elevation_real_height = r1(s.elevation_real);
          m.virtual_height = Math.round(s.virtual_height); m.real_height = Math.round(s.real_height);
          if (s.screened_by) m.screened_by = s.screened_by;
        }
        modes.push(m);
        if (s.status === "penetrates") break;   // flere hopp gir brattere vinkel og går like fullt gjennom
      }
    });
    var ok = modes.filter(function (m) { return m.status === "ok"; });
    ok.sort(function (a, b) { return a.hops - b.hops || a.elevation - b.elevation; });
    return { modes: modes, best: ok.length ? ok[0] : null };
  }

  /* Alt i ett: lag over midtpunktet (eller over stedet når retning mangler) og modene. */
  function takeoff(opts) {
    var lat = opts.lat, lon = opts.lon, mid = [lat, lon];
    if (opts.az != null && !isNaN(opts.az)) mid = M.destination(lat, lon, opts.az, opts.km / 2);
    var kp = kpAt(opts.live, opts.t), sfi = opts.live && opts.live.sfi ? opts.live.sfi : 140;
    var lay = layersAt(mid[0], mid[1], opts.t, sfi, kp, opts.stations, opts.now);
    var res = compute(opts.km, opts.mhz, lay.layers);
    return {
      km: opts.km, mhz: opts.mhz, time: new Date(opts.t).toISOString().replace(/\.\d{3}Z$/, "Z"),
      from: { lat: r2(lat), lon: r2(lon), locator: toLocator(lat, lon) }, az: opts.az != null && !isNaN(opts.az) ? r1(opts.az) : null,
      reflection_point: { lat: r2(mid[0]), lon: r2(mid[1]) }, sfi: sfi, kp: kp,
      layers: lay.layers, sun_cos: lay.sun_cos, absorption: lay.absorption, ionosondes: lay.ionosondes,
      hmf2_measured: lay.hmf2_measured, modes: res.modes, best: res.best
    };
  }

  /* Maidenhead-lokator (4, 6 eller 8 tegn, f.eks. JO59 / JO59jw / JO59jw12) til midten av ruta.
   * Returnerer [lat, lon] eller null. */
  function locatorToLatLon(loc) {
    var u = String(loc || "").trim().toUpperCase();
    if (!/^[A-R]{2}[0-9]{2}([A-X]{2}([0-9]{2})?)?$/.test(u)) return null;
    var lon = (u.charCodeAt(0) - 65) * 20 - 180 + (+u[2]) * 2, lat = (u.charCodeAt(1) - 65) * 10 - 90 + (+u[3]);
    var dlon = 2, dlat = 1;
    if (u.length >= 6) { dlon = 2 / 24; dlat = 1 / 24; lon += (u.charCodeAt(4) - 65) * dlon; lat += (u.charCodeAt(5) - 65) * dlat; }
    if (u.length === 8) { dlon /= 10; dlat /= 10; lon += (+u[6]) * dlon; lat += (+u[7]) * dlat; }
    return [lat + dlat / 2, lon + dlon / 2];
  }

  /* Lokator med 6 tegn for et punkt. */
  function toLocator(lat, lon) {
    var lo = clamp(lon + 180, 0, 359.9999), la = clamp(lat + 90, 0, 179.9999);
    return String.fromCharCode(65 + Math.floor(lo / 20), 65 + Math.floor(la / 10)) +
      Math.floor((lo % 20) / 2) + Math.floor(la % 10) +
      String.fromCharCode(97 + Math.floor((lo % 2) * 12), 97 + Math.floor((la % 1) * 24));
  }

  /* Retning (grader fra nord) langs storsirkelen fra punkt 1 mot punkt 2. */
  function bearing(lat1, lon1, lat2, lon2) {
    var p1 = lat1 * RAD, p2 = lat2 * RAD, dl = (lon2 - lon1) * RAD;
    var b = Math.atan2(Math.sin(dl) * Math.cos(p2), Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl)) / RAD;
    return (b + 360) % 360;
  }

  var api = { locatorToLatLon: locatorToLatLon, toLocator: toLocator, bearing: bearing, distanceKm: M.distanceKm, compute: compute, layersAt: layersAt, takeoff: takeoff, kpAt: kpAt, elevation: elevation, MIN_ELEV: MIN_ELEV };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.RadiovaerAngle = api;
})(this);
