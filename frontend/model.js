/* Forenklet ionosfæremodell for Radiovær.
 * Speiler backend/radiovaer/model.py linje for linje; testene sjekker at de gir samme svar.
 * Brukes både i nettleseren (window.RadiovaerModel) og fra Node (module.exports).
 */
(function (root) {
  "use strict";
  var RAD = Math.PI / 180;

  var BANDS = [
    { name: "6m", mhz: 50.2 }, { name: "10m", mhz: 28.5 }, { name: "12m", mhz: 24.93 }, { name: "15m", mhz: 21.2 },
    { name: "17m", mhz: 18.1 }, { name: "20m", mhz: 14.2 }, { name: "30m", mhz: 10.12 }, { name: "40m", mhz: 7.1 },
    { name: "60m", mhz: 5.36 }, { name: "80m", mhz: 3.65 }, { name: "160m", mhz: 1.85 }
  ];
  var PATHS = [
    { id: "nvis", name: "Nær (0–400 km)", m: 1.05, lufBase: 1.2, lufDay: 2.5, aurora: 0.6 },
    { id: "eu", name: "Europa (500–2500 km)", m: 2.7, lufBase: 1.5, lufDay: 4.5, aurora: 1.0 },
    { id: "dx", name: "DX (3000+ km)", m: 3.2, lufBase: 1.6, lufDay: 6.0, aurora: 1.0 }
  ];
  var J2000 = Date.UTC(2000, 0, 1, 12);

  function clamp(x, a, b) { return Math.max(a, Math.min(b, x)); }

  function sunCos(lat, lon, t) {
    var d = (t - J2000) / 864e5;
    var g = (357.529 + 0.98560028 * d) * RAD;
    var q = 280.459 + 0.98564736 * d;
    var lam = (q + 1.915 * Math.sin(g) + 0.020 * Math.sin(2 * g)) * RAD;
    var eps = (23.439 - 0.00000036 * d) * RAD;
    var dec = Math.asin(Math.sin(eps) * Math.sin(lam));
    var ra = Math.atan2(Math.cos(eps) * Math.sin(lam), Math.cos(lam));
    var gmst = ((18.697374558 + 24.06570982441908 * d) % 24 + 24) % 24;
    var h = gmst * 15 * RAD + lon * RAD - ra;
    return Math.sin(lat * RAD) * Math.sin(dec) + Math.cos(lat * RAD) * Math.cos(dec) * Math.cos(h);
  }

  function geomagLat(lat, lon) {
    var pl = 80.7 * RAD, pn = -72.7 * RAD;
    var s = Math.sin(lat * RAD) * Math.sin(pl) + Math.cos(lat * RAD) * Math.cos(pl) * Math.cos(lon * RAD - pn);
    return Math.asin(clamp(s, -1, 1)) / RAD;
  }

  function ssnFromSfi(sfi) {
    var a = 0.00089, b = 0.728, c = 63.7 - sfi;
    return Math.max(0, (-b + Math.sqrt(Math.max(0, b * b - 4 * a * c))) / (2 * a));
  }

  function dayOfYear(t) {
    var y = new Date(t).getUTCFullYear();
    return Math.floor((t - Date.UTC(y, 0, 0)) / 864e5);
  }

  function iono(lat, lon, t, sfi, kp) {
    var r = ssnFromSfi(sfi), gm = Math.abs(geomagLat(lat, lon));
    var num = 0, den = 0;
    for (var k = 0; k < 9; k++) {
      var w = Math.exp(-k * 0.5 / 1.5);
      num += w * Math.max(0, sunCos(lat, lon, t - k * 1800e3));
      den += w;
    }
    var daylight = num / den;
    var day = 5.0 + 0.043 * r, night = 2.3 + 0.012 * r;
    var winter = -Math.cos(2 * Math.PI * (dayOfYear(t) - 172) / 365.25) * (lat >= 0 ? 1 : -1);
    if (Math.abs(lat) > 25) {
      day *= 1 + 0.12 * winter * Math.min(1, r / 120);
      night *= 1 - 0.08 * winter;
    }
    var latFactor = 1 + 0.25 * Math.exp(-Math.pow((gm - 15) / 12, 2)) - 0.3 * clamp((gm - 55) / 35, 0, 1);
    var fof2 = (night + (day - night) * Math.pow(Math.min(1, daylight / 0.5), 0.3)) * latFactor;
    fof2 *= 1 - 0.045 * Math.max(0, kp - 3) * (0.4 + gm / 90);
    var c0 = sunCos(lat, lon, t);
    var absorption = Math.pow(Math.max(0, c0), 0.75) * (1 + 0.0037 * r) / 1.37;
    var aurora = gm > 58 ? Math.max(0, kp - 3) * 1.4 * clamp((gm - 58) / 10, 0, 1) : 0;
    return { fof2: fof2, absorption: absorption, aurora: aurora, sunCos: c0, ssn: r };
  }

  function pathFreqs(io, p) {
    return { muf: io.fof2 * p.m, luf: p.lufBase + p.lufDay * io.absorption + io.aurora * p.aurora };
  }

  function rate(f, muf, luf) {
    var s = Math.min(Math.log(f / luf), Math.log(muf / f));
    if (s < 0) return 0;
    if (s < 0.12) return 1;
    if (s < 0.35) return 2;
    return 3;
  }

  function esPossible(lat, lon, t, p, f) {
    if (p.id !== "eu" || f < 24) return false;
    var dt = new Date(t), m = dt.getUTCMonth() + 1;
    var season = lat >= 0 ? (m >= 5 && m <= 8) : (m === 12 || m <= 2);
    var solarHour = ((dt.getUTCHours() + dt.getUTCMinutes() / 60 + lon / 15) % 24 + 24) % 24;
    return season && Math.abs(lat) >= 25 && Math.abs(lat) <= 65 && solarHour >= 8 && solarHour <= 22;
  }

  function round2(x) { return Math.round(x * 100) / 100; }

  // ---------- Justering mot målte ionosonder (som nowcast i model.py) ----------
  var NOWCAST_MAX_KM = 2000, NOWCAST_MAX_AGE_H = 3, NOWCAST_TAU_H = 6;

  function distanceKm(lat1, lon1, lat2, lon2) {
    var p1 = lat1 * RAD, p2 = lat2 * RAD;
    var a = Math.pow(Math.sin((p2 - p1) / 2), 2) + Math.cos(p1) * Math.cos(p2) * Math.pow(Math.sin((lon2 - lon1) * RAD / 2), 2);
    return 2 * 6371 * Math.asin(Math.sqrt(clamp(a, 0, 1)));
  }

  function parseUtc(s) { return Date.parse(/[zZ]|[+-]\d\d:\d\d$/.test(s) ? s : s + "Z"); }

  function nowcast(lat, lon, nowMs, stations, sfi, kpAt) {
    var num = 0, den = 0, used = [];
    (stations || []).forEach(function (st) {
      var t = parseUtc(st.time), ageH = (nowMs - t) / 3600e3, d = distanceKm(lat, lon, st.lat, st.lon);
      if (st.fof2 == null || d > NOWCAST_MAX_KM || !(ageH >= -0.25 && ageH <= NOWCAST_MAX_AGE_H)) return;
      var modelled = iono(st.lat, st.lon, t, sfi, kpAt(t)).fof2;
      var cs = st.cs == null ? 50 : st.cs;
      var w = (cs / 100) * Math.exp(-Math.max(0, ageH) / 2) / (1 + Math.pow(d / 500, 2));
      num += w * Math.log(st.fof2 / modelled);
      den += w;
      used.push({ code: st.code, name: st.name, km: Math.round(d), fof2: st.fof2, model: round2(modelled), time: st.time });
    });
    if (den === 0) return { factor: 1, stations: [] };
    used.sort(function (a, b) { return a.km - b.km; });
    return { factor: Math.round(clamp(Math.exp(num / den), 0.5, 1.8) * 1000) / 1000, stations: used };
  }

  /* Time-for-time prognose. kpAt(tMs) gir forventet Kp for et tidspunkt.
   * correction er foF2-faktoren fra nowcast, som klinger av mot ren modell. */
  function forecast(lat, lon, startMs, hours, sfi, kpAt, correction) {
    var start = Math.floor(startMs / 3600e3) * 3600e3, out = [], c = correction == null ? 1 : correction;
    for (var i = 0; i < hours; i++) {
      var t = start + i * 3600e3, kp = kpAt(t), io = iono(lat, lon, t, sfi, kp), paths = {};
      io.fof2 *= Math.pow(c, Math.exp(-i / NOWCAST_TAU_H));
      PATHS.forEach(function (p) {
        var fr = pathFreqs(io, p), bands = {};
        BANDS.forEach(function (b) {
          var r = rate(b.mhz, fr.muf, fr.luf), es = false;
          if (r < 1 && esPossible(lat, lon, t, p, b.mhz)) { r = 1; es = true; }
          bands[b.name] = { rating: r, es: es };
        });
        paths[p.id] = { muf: round2(fr.muf), luf: round2(fr.luf), bands: bands };
      });
      out.push({
        time: new Date(t).toISOString().replace(".000Z", "Z"),
        kp: kp, fof2: round2(io.fof2), sun_cos: Math.round(io.sunCos * 1000) / 1000, paths: paths
      });
    }
    return out;
  }

  /* Kp for 3-timersblokka som inneholder t, ellers siste kjente verdi (som Indices.kp_at). */
  function kpFromSeries(series, kpNow) {
    var rows = (series || []).map(function (s) { return { t: Date.parse(s.time), kp: s.kp }; })
      .sort(function (a, b) { return a.t - b.t; });
    return function (t) {
      var val = kpNow;
      for (var i = 0; i < rows.length; i++) { if (rows[i].t <= t) val = rows[i].kp; else break; }
      return val;
    };
  }

  var api = {
    BANDS: BANDS, PATHS: PATHS, sunCos: sunCos, geomagLat: geomagLat, ssnFromSfi: ssnFromSfi,
    iono: iono, rate: rate, forecast: forecast, kpFromSeries: kpFromSeries,
    nowcast: nowcast, distanceKm: distanceKm
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.RadiovaerModel = api;
})(this);
