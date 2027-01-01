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
    { id: "nvis", name: "Nær (0–400 km)", m: 1.05, lufBase: 1.2, lufDay: 2.5 },
    { id: "eu", name: "Europa (500–2500 km)", m: 2.7, lufBase: 1.5, lufDay: 4.5 },
    { id: "dx", name: "DX (3000+ km)", m: 3.2, lufBase: 1.6, lufDay: 6.0 }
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

  function sfiFromSsn(r) { return 63.7 + 0.728 * r + 0.00089 * r * r; }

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
    return { fof2: fof2, absorption: absorption, sunCos: c0, ssn: r };
  }

  function pathFreqs(io, p) {
    return { muf: io.fof2 * p.m, luf: p.lufBase + p.lufDay * io.absorption };
  }

  function rate(f, muf, luf) {
    var s = Math.min(Math.log(f / luf), Math.log(muf / f));
    if (s < 0) return 0;
    if (s < 0.12) return 1;
    if (s < 0.35) return 2;
    return 3;
  }

  /* Kopi av et bånd med nye verdier (som {**old, ...} i model.py), så "es_p" følger med. */
  function withBand(old, upd) {
    var nb = {};
    Object.keys(old).forEach(function (k) { nb[k] = old[k]; });
    Object.keys(upd).forEach(function (k) { nb[k] = upd[k]; });
    return nb;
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

  function destination(lat, lon, az, km) {
    var d = km / 6371, p1 = lat * RAD, l1 = lon * RAD, a = az * RAD;
    var p2 = Math.asin(Math.sin(p1) * Math.cos(d) + Math.cos(p1) * Math.sin(d) * Math.cos(a));
    var l2 = l1 + Math.atan2(Math.sin(a) * Math.sin(d) * Math.cos(p1), Math.cos(d) - Math.sin(p1) * Math.sin(p2));
    return [p2 / RAD, ((l2 / RAD + 540) % 360 + 360) % 360 - 180];
  }

  // Der signalet reflekteres (midt på hvert hopp), per avstandsklasse; som CONTROL_POINTS i model.py.
  var AZ8 = [0, 45, 90, 135, 180, 225, 270, 315];
  var CONTROL_POINTS = { nvis: [[0, [0]]], eu: [[650, AZ8]], dx: [[1625, AZ8], [4875, AZ8]] };
  var NOWCAST_PRIOR = 0.3;
  // Nær-avstanden: VOACAP-MUF festes til målt foF2 (som ANCHORED_PATHS i model.py).
  var ANCHORED_PATHS = ["nvis"], ANCHOR_LIMITS = [0.5, 1.5], ANCHOR_CLOSED_MIN = 0.5;
  // Kort hold går over MUF (X-bølgen, lav natt-foF2): [ekstra, σ] i MHz per bånd (som NVIS_MUF_EXTRA i model.py).
  var NVIS_MUF_EXTRA = { "160m": [1.15, 0.45], "80m": [1.15, 0.45], "60m": [0.6, 0.6], "40m": [1.5, 0.8] };
  var NVIS_MUF_EXTRA_DEFAULT = [0.45, 0.35];
  // Båndene der serveren lærer [ekstra, σ] per soltidsblokk (calibration.json "muf", som NVIS_MUF_BANDS i model.py).
  var NVIS_MUF_BANDS = ["160m", "80m", "60m", "40m", "30m"];
  function nvisExtra(band, mx) { return (mx && mx[band]) || NVIS_MUF_EXTRA[band] || NVIS_MUF_EXTRA_DEFAULT; }
  // MUF for ett bestemt kort hopp (mål under 400 km): sekantloven og X-bølgen (se short_hop i model.py).
  var SHORT_HOP_H_KM = 300, SHORT_HOP_FH_H_KM = 300;
  function gyroMhz(gm) {
    var r = 6371 / (6371 + SHORT_HOP_FH_H_KM);
    return 2.8 * 0.312 * r * r * r * Math.sqrt(1 + 3 * Math.pow(Math.sin(gm * RAD), 2));
  }
  function shortHopSec(km) { return Math.sqrt(1 + Math.pow(km / (2 * SHORT_HOP_H_KM), 2)); }
  function shortHop(pd, km, gm) {
    var muf = pd.muf, fo = muf / PATHS[0].m, hh = gyroMhz(gm) / 2, sec = shortHopSec(km);
    var mufX = (Math.sqrt(fo * fo + hh * hh) + hh) * sec, extra = {};
    BANDS.forEach(function (b) {
      var x = nvisExtra(b.name, pd.muf_extra);
      extra[b.name] = [round2(Math.max(0, muf + x[0] - mufX)), round2(x[1])];
    });
    return { muf: round2(mufX), muf_o: round2(fo * sec), muf_extra: extra };
  }
  // Gulv for MUF mot et mål på Europa-avstanden: et kort hopp på samme lengde (som target_short_floor i model.py).
  var TARGET_SHORT_FLOOR_KM = [500, 1300];
  function targetShortFloor(path, nv) {
    if (!nv || path["class"] !== "eu" || path.hops !== 1 || nv.muf == null || path.km >= TARGET_SHORT_FLOOR_KM[1]) return null;
    var mid = path.hop_points[0];
    return [shortHop(nv, Math.min(path.km, TARGET_SHORT_FLOOR_KM[0]), geomagLat(mid[0], mid[1])).muf, path.km];
  }
  function shortFloorMuf(muf, floor) {
    if (floor == null || muf <= 0) return muf;
    var a = TARGET_SHORT_FLOOR_KM[0], b = TARGET_SHORT_FLOOR_KM[1], u = clamp((floor[1] - a) / (b - a), 0, 1);
    var mEnd = muf * interpTable(TARGET_M, b) / interpTable(TARGET_M, floor[1]);
    return Math.max(muf, Math.exp((1 - u) * Math.log(floor[0]) + u * Math.log(mEnd)));
  }
  /* {bånd: [ekstra, σ]} for kort hold, interpolert i soltid mellom blokkene (se nvis_muf_extra i model.py). */
  function nvisMufExtra(cal, lon, t) {
    var learned = (cal && cal.muf && cal.muf.bands) || {}, nb = 24 / CALIB_BLOCK_H, d = new Date(t);
    var u = ((((d.getUTCHours() + d.getUTCMinutes() / 60 + lon / 15) % 24) + 24) % 24) / CALIB_BLOCK_H - 0.5;
    var i0 = Math.floor(u), w = u - i0, out = {};
    var i1 = (((i0 + 1) % nb) + nb) % nb;
    i0 = ((i0 % nb) + nb) % nb;
    NVIS_MUF_BANDS.forEach(function (band) {
      var lb = learned[band];
      if (lb && lb.extra && lb.sigma && lb.extra.length === nb && lb.sigma.length === nb) {
        out[band] = [(1 - w) * lb.extra[i0] + w * lb.extra[i1], (1 - w) * lb.sigma[i0] + w * lb.sigma[i1]];
      } else out[band] = (NVIS_MUF_EXTRA[band] || NVIS_MUF_EXTRA_DEFAULT).slice();
    });
    return out;
  }

  function controlPoints(lat, lon, pid) {
    var pts = [];
    CONTROL_POINTS[pid].forEach(function (c) {
      if (c[0] === 0) pts.push([lat, lon]);
      else c[1].forEach(function (az) { pts.push(destination(lat, lon, az, c[0])); });
    });
    return pts;
  }
  // ---------- Sporadisk E (som es_climate, es_prob og apply_es i model.py) ----------
  var ES_MIN_MHZ = 7, ES_CELL_MIN_MHZ = 18, ES_HEIGHT_KM = 105, EARTH_KM = 6371;
  var ES_SEASON = [0.15, 0.08, 0.05, 0.15, 0.6, 1.0, 0.9, 0.5, 0.15, 0.05, 0.05, 0.2];
  var ES_DAY_PEAKS = [[11, 4, 1], [19, 2.5, 0.8]], ES_NIGHT = 0.15;
  var ES_PEAK_P = 0.6, ES_REF_MHZ = 28, ES_FREQ_EXP = 1.2;
  var ES_EU_KM = 2 * 650, ES_RADIUS_KM = 500, ES_TAU_H = 1.5, ES_TAIL_FOES = 10.5, ES_TAIL_SCALE = 1.5;
  var ES_SEEN_P = [0.6, 0.9], ES_SEEN_FULL = 4, ES_UPBAND = 0.3, ES_UPBAND_MAX = 2;
  var ES_SONDE_KM = 400, ES_SONDE_P = 0.85, ES_SONDE_NEAR = [0.8, 0.4], ES_SONDE_MISS = 0.7;
  var ES_RATING_P = [0.25, 0.6];
  // Myke kanter (se model.py): radius, bånd over cellen og foEs mot båndet teller gradvis.
  var ES_EDGE = [0.5, 1.5];
  var ES_UPBAND_W = [[1, 1], [1.1, ES_UPBAND], [0.9 * ES_UPBAND_MAX, ES_UPBAND], [1.1 * ES_UPBAND_MAX, 0]];
  var ES_SONDE_PQ = [[0.7, 0], [ES_SONDE_NEAR[0], ES_SONDE_NEAR[1]], [1, ES_SONDE_P]];
  var ES_SONDE_MISS_Q = [[0.7, 1], [ES_SONDE_NEAR[0], 0]];

  function esClimate(lat, lon, t, f, km) {
    if (f < ES_MIN_MHZ) return 0;
    if (km == null) km = ES_EU_KM;
    var dt = new Date(t), mo = dt.getUTCMonth();
    var m = lat >= 0 ? mo : (mo + 6) % 12;
    var h = ((dt.getUTCHours() + dt.getUTCMinutes() / 60 + lon / 15) % 24 + 24) % 24;
    var day = Math.max.apply(null, ES_DAY_PEAKS.map(function (k) {
      var x = (((h - k[0] + 12) % 24) + 24) % 24 - 12;
      return k[2] * Math.exp(-Math.pow(x / k[1], 2));
    }));
    var d = ES_NIGHT + (1 - ES_NIGHT) * day, a = Math.abs(lat);
    var latF = a < 25 ? 0.6 : a <= 60 ? 1 : Math.max(0.2, 1 - (a - 60) / 15);
    var fo = f / esObliquity(km), foRef = ES_REF_MHZ / esObliquity(ES_EU_KM);
    var pmax = Math.min(ES_PEAK_P, ES_PEAK_P * Math.pow(foRef / fo, ES_FREQ_EXP));
    pmax *= Math.exp(-Math.max(0, fo - ES_TAIL_FOES) / ES_TAIL_SCALE);
    return pmax * ES_SEASON[m] * d * latF;
  }

  function esObliquity(km) {
    var th = km / (2 * EARTH_KM), x = EARTH_KM * Math.sin(th), y = ES_HEIGHT_KM + EARTH_KM * (1 - Math.cos(th));
    return Math.sqrt(x * x + y * y) / y;
  }

  function esInterp(table, x) {
    if (x <= table[0][0]) return table[0][1];
    for (var i = 1; i < table.length; i++) {
      var x0 = table[i - 1][0], y0 = table[i - 1][1], x1 = table[i][0], y1 = table[i][1];
      if (x <= x1) return y0 + (y1 - y0) * (x - x0) / (x1 - x0);
    }
    return table[table.length - 1][1];
  }

  function esNearW(pts, lat, lon, r) {
    var lo = ES_EDGE[0] * r, hi = ES_EDGE[1] * r;
    var d = Math.min.apply(null, pts.map(function (q) { return distanceKm(q[0], q[1], lat, lon); }));
    return Math.min(1, Math.max(0, (hi - d) / (hi - lo)));
  }

  function esProb(pts, t, f, km, clim, cells, sondes) {
    if (f < ES_MIN_MHZ) return 0;
    var best = clim, miss = 0, sec = esObliquity(km), fEu = f * esObliquity(ES_EU_KM) / sec;
    (cells || []).forEach(function (c) {
      if (c.mhz < ES_CELL_MIN_MHZ - 0.5) return;
      var w = Math.exp(-Math.max(0, (t - parseUtc(c.time)) / 3600e3) / ES_TAU_H);
      if (w < 0.05) return;
      var s = ES_SEEN_P[0] + (ES_SEEN_P[1] - ES_SEEN_P[0]) * Math.min(1, (c.n - 1) / (ES_SEEN_FULL - 1));
      s *= esInterp(ES_UPBAND_W, fEu / c.mhz);
      if (s <= clim) return;
      best = Math.max(best, clim + (s - clim) * w * esNearW(pts, c.lat, c.lon, ES_RADIUS_KM));
    });
    (sondes || []).forEach(function (s) {
      if (s.foes == null) return;
      var w = Math.exp(-Math.max(0, (t - parseUtc(s.time)) / 3600e3) / ES_TAU_H);
      if (w < 0.05) return;
      var wd = esNearW(pts, s.lat, s.lon, ES_SONDE_KM);
      if (wd <= 0) return;
      var q = s.foes * sec / f;
      best = Math.max(best, clim + Math.max(0, esInterp(ES_SONDE_PQ, q) - clim) * w * wd);
      miss = Math.max(miss, ES_SONDE_MISS * esInterp(ES_SONDE_MISS_Q, q) * w * wd);
    });
    return best > clim ? best : clim * (1 - miss);
  }

  function esRating(p) { return p >= ES_RATING_P[1] ? 2 : p >= ES_RATING_P[0] ? 1 : 0; }

  function applyEs(pd, pts, t, km, at, ev, scale) {
    if (scale == null) scale = 1;
    BANDS.forEach(function (b) {
      if (b.mhz < ES_MIN_MHZ) return;
      var clim = esClimate(at[0], at[1], t, b.mhz, km);
      var p = scale * esProb(pts, t, b.mhz, km, clim, ev.es, ev.es_sondes);
      if (b.mhz < pd.luf) p = 0;
      var old = pd.bands[b.name], r = esRating(p);
      if (r > old.rating) old = { rating: r, es: old.rating === 0 || b.mhz > pd.muf };
      pd.bands[b.name] = withBand(old, { es_p: Math.floor(p * 100 + 0.5) });
    });
    return pd;
  }


  // MUF(3000), døgnprofil og overgangen mellom dem; som M3000_REF, NOWCAST_KIND og PROFILE_* i model.py.
  var M3000_REF = 3.2, NOWCAST_KIND = { nvis: "f", eu: "fu", dx: "u" };
  var PROFILE_SLOTS = 48, PROFILE_TAU_H = 3, LOG_LIMITS = [Math.log(0.5), Math.log(1.8)];

  function stationRatio(st, modelled, kind) {
    var f = Math.log(st.fof2 / modelled);
    if (kind === "f" || !st.mufd) return f;
    var u = Math.log(st.mufd / (modelled * M3000_REF));
    return kind === "u" ? u : (f + u) / 2;
  }

  function profileSlot(t) {
    var d = new Date(t);
    return Math.floor((d.getUTCHours() * 60 + d.getUTCMinutes() + 15) / 30) % PROFILE_SLOTS;
  }

  function nowcast(lat, lon, nowMs, stations, sfi, kpAt, points, prior, kind, tec) {
    points = points || [[lat, lon]]; prior = prior || 0; kind = kind || "f";
    var num = 0, den = 0, used = [], pnum = [], pden = [], k;
    for (k = 0; k < PROFILE_SLOTS; k++) { pnum.push(0); pden.push(0); }
    (stations || []).forEach(function (st) {
      var dists = points.map(function (pt) { return distanceKm(pt[0], pt[1], st.lat, st.lon); });
      var dmin = Math.min.apply(null, dists);
      if (dmin > NOWCAST_MAX_KM) return;
      var ws = 0;
      dists.forEach(function (d) { if (d <= NOWCAST_MAX_KM) ws += 1 / (1 + Math.pow(d / 500, 2)); });
      var pr = st.profile || {}, prof = pr[kind === "u" ? "u" : "f"], profF = pr.f;
      if (prof) {
        for (var j = 0; j < PROFILE_SLOTS; j++) {
          var v = prof[j];
          if (kind === "fu" && v != null && profF && profF[j] != null) v = (v + profF[j]) / 2;
          else if (kind !== "f" && v == null && profF) v = profF[j];
          if (v == null) continue;
          pnum[j] += ws * v; pden[j] += ws;
        }
      }
      var t = parseUtc(st.time), ageH = (nowMs - t) / 3600e3;
      if (st.fof2 == null || !(ageH >= -0.25 && ageH <= NOWCAST_MAX_AGE_H)) return;
      var modelled = iono(st.lat, st.lon, t, sfi, kpAt(t)).fof2;
      var q = ((st.cs == null ? 50 : st.cs) / 100) * Math.exp(-Math.max(0, ageH) / 2);
      num += q * ws * stationRatio(st, modelled, kind);
      den += q * ws;
      used.push({ code: st.code, name: st.name, km: Math.round(dmin), fof2: st.fof2, model: round2(modelled), time: st.time });
    });
    // foF2 fra TEC-kartet i hvert punkt, som en ionosonde rett under punktet (se tecField).
    var tecUsed = null;
    if (tec) {
      var tAge = (nowMs - tec.t) / 3600e3;
      if (tAge >= -0.25 && tAge <= TEC_MAX_AGE_H) {
        var tq = TEC_WEIGHT * Math.exp(-Math.max(0, tAge) / 2), tsum = 0, tn = 0;
        points.forEach(function (pt) {
          var v = tecLogRatio(tec, pt[0], pt[1], sfi, kpAt);
          if (v == null) return;
          num += tq * v; den += tq; tsum += v; tn++;
        });
        if (tn) tecUsed = { time: tec.time, points: tn, factor: Math.round(Math.exp(tsum / tn) * 1000) / 1000 };
      }
    }
    var profile = null;
    if (pden.some(function (x) { return x > 0; })) {
      profile = pden.map(function (d, j) {
        return d > 0 ? Math.round(clamp(pnum[j] / (d + prior), LOG_LIMITS[0], LOG_LIMITS[1]) * 1000) / 1000 : null;
      });
    }
    if (den === 0) return { factor: 1, stations: [], profile: profile, tec: null };
    used.sort(function (a, b) { return a.km - b.km; });
    return { factor: Math.round(clamp(Math.exp(num / (den + prior)), 0.5, 1.8) * 1000) / 1000, stations: used, profile: profile, tec: tecUsed };
  }

  // ---------- foF2 fra GNSS-TEC mellom ionosondene (som tec_field og tec_fof2 i model.py) ----------
  var TEC_K0 = 3, TEC_MIN = 1, TEC_MAX_AGE_H = 2, TEC_WEIGHT = 1;
  var TEC_CAL_KM = 1000, TEC_CAL_MAX_KM = 3000, TEC_CAL_PRIOR = 0.5, TEC_CAL_MAX_DT_H = 1;

  function bracket(xs, x) {
    if (x < xs[0] || x > xs[xs.length - 1]) return null;
    for (var i = 0; i < xs.length - 1; i++) if (x <= xs[i + 1]) return [i, i + 1, (x - xs[i]) / (xs[i + 1] - xs[i])];
    return [xs.length - 1, xs.length - 1, 0];
  }

  function tecAt(grid, lat, lon) {
    var lats = grid.lats, lons = grid.lons, vals = grid.tec;
    var bl = lats.length > 1 ? bracket(lats, lat) : null;
    if (!bl) return null;
    var x = (((lon - lons[0]) % 360) + 360) % 360 + lons[0], j0, j1, fx;
    if (x > lons[lons.length - 1]) {
      var span = lons[0] + 360 - lons[lons.length - 1];
      if (span > 2 * (lons[1] - lons[0])) return null;
      j0 = lons.length - 1; j1 = 0; fx = (x - lons[lons.length - 1]) / span;
    } else {
      var b = bracket(lons, x);
      if (!b) return null;
      j0 = b[0]; j1 = b[1]; fx = b[2];
    }
    var c = [vals[bl[0]][j0], vals[bl[0]][j1], vals[bl[1]][j0], vals[bl[1]][j1]];
    if (c.some(function (v) { return v == null; })) return null;
    var a = c[0] + (c[1] - c[0]) * fx, b2 = c[2] + (c[3] - c[2]) * fx;
    return a + (b2 - a) * bl[2];
  }

  function tecField(grid, stations) {
    if (!grid || !grid.tec || !grid.tec.length) return null;
    var t = parseUtc(grid.time), cal = [];
    (stations || []).forEach(function (st) {
      if (st.fof2 == null || st.tec || !st.time) return;
      var dt = Math.abs(parseUtc(st.time) - t) / 3600e3, v = tecAt(grid, st.lat, st.lon);
      if (dt > TEC_CAL_MAX_DT_H || v == null || v < TEC_MIN) return;
      cal.push([st.lat, st.lon, Math.log(st.fof2 / Math.sqrt(TEC_K0 * v))]);
    });
    return { time: grid.time, t: t, grid: grid, cal: cal };
  }

  function tecFof2(field, lat, lon) {
    var v = tecAt(field.grid, lat, lon);
    if (v == null || v < TEC_MIN) return null;
    var num = 0, den = 0, wide = 0, n = 0;
    field.cal.forEach(function (c) {
      var d = distanceKm(lat, lon, c[0], c[1]);
      if (d > TEC_CAL_MAX_KM) return;
      var w = 1 / (1 + Math.pow(d / TEC_CAL_KM, 2));
      num += w * c[2]; den += w; wide += c[2]; n++;
    });
    if (!n) return null;
    return Math.sqrt(TEC_K0 * v) * Math.exp((num + TEC_CAL_PRIOR * wide / n) / (den + TEC_CAL_PRIOR));
  }

  function tecLogRatio(field, lat, lon, sfi, kpAt) {
    var f = tecFof2(field, lat, lon);
    if (f == null) return null;
    return clamp(Math.log(f / iono(lat, lon, field.t, sfi, kpAt(field.t)).fof2), LOG_LIMITS[0], LOG_LIMITS[1]);
  }

  function nowcastPaths(lat, lon, nowMs, stations, sfi, kpAt, tec) {
    var out = {};
    Object.keys(CONTROL_POINTS).forEach(function (pid) {
      out[pid] = nowcast(lat, lon, nowMs, stations, sfi, kpAt, controlPoints(lat, lon, pid), pid === "nvis" ? 0 : NOWCAST_PRIOR, NOWCAST_KIND[pid], tec);
    });
    return out;
  }

  /* foF2-faktoren `ahead` timer fram ved tidspunkt t (som correction_at i model.py). */
  function correctionAt(c, ahead, t) {
    if (c == null) return 1;
    if (typeof c !== "object") return Math.pow(c, Math.exp(-ahead / NOWCAST_TAU_H));
    var f = c.factor == null ? 1 : c.factor, p = c.profile ? c.profile[profileSlot(t)] : null;
    if (p == null) return Math.pow(f, Math.exp(-ahead / NOWCAST_TAU_H));
    if ((!c.stations || !c.stations.length) && !c.tec) return Math.exp(p);
    var w = Math.exp(-ahead / PROFILE_TAU_H);
    return Math.exp(w * Math.log(f) + (1 - w) * p);
  }

  // ---------- VOACAP-tabeller (som voacap_at og voacap_path i model.py) ----------
  var VOACAP_BANDS = BANDS.filter(function (b) { return b.mhz >= 2 && b.mhz <= 30; });
  var SNR_LEVELS = [15, 30, 45];

  function snrRate(snr, levels) { return (levels || SNR_LEVELS).filter(function (l) { return snr >= l; }).length; }

  // ---------- Din egen stasjon (som station_profile i model.py) ----------
  // Tabellene er regnet for 100 W og 2 dBi. Grensene for svakt/godt/meget godt per modus i dB-Hz.
  var STATION_REF_W = 100, STATION_REF_DBI = 2, STATION_STEP_DB = 12;
  var MODE_LEVELS = { ft8: [13, 23, 33], cw: [22, 32, 42], ssb: [37, 45, 53] };
  var STATION_POWER = [0.1, 1500], STATION_GAIN = [-20, 20];
  function round1(x) { return Math.round(x * 10) / 10; }

  /* Din stasjon som justering, eller null for standardstasjonen. Forbindelsen er aldri bedre
     enn den svakeste retningen: mer enn 100 W hjelper motstasjonen, ikke deg. */
  function stationProfile(mode, powerW, gainDbi, noise) {
    mode = mode ? String(mode).toLowerCase() : null;
    if (mode && !MODE_LEVELS[mode]) throw new Error("ukjent modus: " + mode);
    noise = noiseValue(noise);
    if (!mode && powerW == null && gainDbi == null && noise == null) return null;
    var p = powerW == null ? STATION_REF_W : clamp(+powerW, STATION_POWER[0], STATION_POWER[1]);
    var g = gainDbi == null ? STATION_REF_DBI : clamp(+gainDbi, STATION_GAIN[0], STATION_GAIN[1]);
    var tx = 10 * Math.log10(p / STATION_REF_W) + g - STATION_REF_DBI, rx = g - STATION_REF_DBI;
    return { mode: mode, power: round1(p), gain: round1(g), tx: round1(tx), rx: round1(rx), db: round1(Math.min(tx, rx)),
      levels: (MODE_LEVELS[mode] || SNR_LEVELS).slice(), noise: noise };
  }
  function stationSteps(st, db) {
    if (!st) return 0;
    var m = (db == null ? st.db : db) - (st.levels[1] - SNR_LEVELS[1]);
    return clamp(roundAway(m / STATION_STEP_DB), -2, 2);
  }
  function stationBandDb(st, band) {
    if (!st) return 0;
    return st.bands_db && st.bands_db[band] != null ? st.bands_db[band] : st.db;
  }
  function applyStationSimple(pd, st) {
    if (!st) return pd;
    Object.keys(pd.bands).forEach(function (n) {
      var b = pd.bands[n], s = stationSteps(st, stationBandDb(st, n));
      if (s && b.rating > 0) { var r = clamp(b.rating + s, 0, 3); pd.bands[n] = { rating: r, es: b.es && r > 0 }; }
    });
    return pd;
  }

  // ---------- Støy der du bor (ITU-R P.372, som i model.py) ----------
  var NOISE_ENVS = { city: [76.8, 27.7], residential: [72.5, 27.7], rural: [67.2, 27.7], quiet: [53.6, 28.6] };
  var NOISE_REF = "residential", NOISE_OFFSET = [-25, 45], GALACTIC = [52, 23];
  var ATMOS_NIGHT = [95, 0.6, 6], ATMOS_DAY_DB = 28, ATMOS_SLOPE = [45, 30], NOISE_SUMMER_DAY = 171.5, YEAR_DAYS = 365.2422;
  function noiseValue(noise) {
    if (noise == null || noise === "") return null;
    if (typeof noise === "string") {
      var key = noise.trim().toLowerCase();
      if (NOISE_ENVS[key]) return key;
      var v = Number(key.replace(",", "."));
      if (!isFinite(v)) throw new Error("ukjent støymiljø: " + noise);
      noise = v;
    }
    return round1(clamp(+noise, NOISE_OFFSET[0], NOISE_OFFSET[1]));
  }
  function manmadeFa(noise, f) {
    var cd = typeof noise === "string" ? NOISE_ENVS[noise] : [NOISE_ENVS[NOISE_REF][0] + (noise || 0), NOISE_ENVS[NOISE_REF][1]];
    return cd[0] - cd[1] * Math.log10(f);
  }
  function atmosFa(lat, lon, t, f) {
    var d = (t - J2000) / 864e5;
    var summer = Math.cos(2 * Math.PI * (d - NOISE_SUMMER_DAY) / YEAR_DAYS) * (lat >= 0 ? 1 : -1), alat = Math.abs(lat);
    var night = ATMOS_NIGHT[0] - ATMOS_NIGHT[1] * alat + ATMOS_NIGHT[2] * summer * Math.min(1, alat / 20);
    var w = clamp((sunCos(lat, lon, t) + 0.1) / 0.3, 0, 1);
    return night - ATMOS_DAY_DB * w - (ATMOS_SLOPE[0] + (ATMOS_SLOPE[1] - ATMOS_SLOPE[0]) * w) * Math.log10(f);
  }
  function noiseFa(noise, lat, lon, t, f) {
    var parts = [manmadeFa(noise, f), atmosFa(lat, lon, t, f), GALACTIC[0] - GALACTIC[1] * Math.log10(f)];
    return 10 * Math.log10(parts.reduce(function (a, x) { return a + Math.pow(10, x / 10); }, 0));
  }
  /* {bånd: dB} som mottaket blir bedre (+) eller dårligere (−) enn i boligstrøk. */
  function noiseDelta(noise, lat, lon, t) {
    var out = {};
    BANDS.forEach(function (b) { out[b.name] = round1(noiseFa(NOISE_REF, lat, lon, t, b.mhz) - noiseFa(noise, lat, lon, t, b.mhz)); });
    return out;
  }
  /* Stasjonen ved tidspunktet t, med støyen på mottakssiden per bånd (se station_at i model.py). */
  function stationAt(st, lat, lon, t) {
    if (!st || st.noise == null || st.noise === NOISE_REF) return st;
    var nd = noiseDelta(st.noise, lat, lon, t), out = {}, bdb = {};
    Object.keys(st).forEach(function (k) { out[k] = st[k]; });
    Object.keys(nd).forEach(function (b) { bdb[b] = round1(Math.min(st.tx, st.rx + nd[b])); });
    out.noise_db = nd; out.bands_db = bdb;
    return out;
  }

  // ---------- Bakkebølge (som groundwave_field, groundwave_snr og apply_groundwave i model.py) ----------
  var GW_GROUNDS = { sea: [5.0, 70.0], land: [0.003, 22.0], dry: [0.001, 15.0] }, GW_GROUND_DEFAULT = "land";
  var GW_MAX_KM = 500, GW_E0_DBUV = 109.5, GW_REF_DB = -10, GW_HPOL_DB = 15, GW_SIGMA_DB = 8;
  var GW_POL_DB = { vertical: 0, short_vertical: 0, mobile: 0, endfed: 7.5 }, GW_EARTH_KM = 4 / 3 * 6371;
  function normCdf(x) {
    var z = Math.abs(x) / Math.SQRT2, t = 1 / (1 + 0.3275911 * z);
    var erf = 1 - ((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-z * z);
    return x >= 0 ? 0.5 * (1 + erf) : 0.5 * (1 - erf);
  }
  function groundwaveField(f, km, ground) {
    var g = GW_GROUNDS[ground] || GW_GROUNDS[GW_GROUND_DEFAULT], sigma = g[0], eps = g[1];
    km = Math.max(km, 0.1);
    var lam = 299.792458 / f, x = 1.8e4 * sigma / f;
    var b1 = Math.atan((eps - 1) / x), b2 = Math.atan(eps / x);
    var p = Math.PI * km * 1000 / (lam * x) * Math.pow(Math.cos(b2), 2) / Math.cos(b1), b = 2 * b2 - b1;
    var a = (2 + 0.3 * p) / (2 + p + 0.6 * p * p) - Math.sqrt(p / 2) * Math.exp(-5 * p / 8) * Math.sin(b);
    a = Math.max(a, 1e-6);
    var k = 2 * Math.PI / lam, re = GW_EARTH_KM * 1000;
    var q = Math.pow(k * re / 2, 1 / 3) / Math.sqrt(Math.sqrt(eps * eps + x * x));
    var imT = 0.88 + (2.02 - 0.88) * q * q / (1 + q * q);
    var alpha = 8.686 * imT * Math.pow(k / (2 * re * re), 1 / 3) * 1000, flat = 80 / Math.pow(f, 1 / 3);
    return GW_E0_DBUV - 20 * Math.log10(km) + 20 * Math.log10(a) - alpha * Math.max(0, km - flat);
  }
  function groundwavePolDb(st) {
    var own = st ? st.antenna : null, remote = st && st.remote ? st.remote.antenna : null;
    return [own, remote].reduce(function (s, a) { return s + (a ? (a in GW_POL_DB ? GW_POL_DB[a] : GW_HPOL_DB) : GW_HPOL_DB); }, 0);
  }
  function groundwaveSnr(f, km, ground, lat, lon, t) {
    var e = groundwaveField(f, km, ground) + GW_REF_DB - 2 * GW_HPOL_DB;
    return e - 20 * Math.log10(f) - 107.2 - (noiseFa(NOISE_REF, lat, lon, t, f) - 204);
  }
  // Korreksjonen lært mot QSO-rapporter på under 50 km (som groundwave_offset i model.py).
  function groundwaveOffset(cal) {
    var v = cal && cal.gw ? cal.gw.offset_db : null;
    return typeof v === "number" && isFinite(v) ? clamp(v, -40, 30) : 0;
  }
  function applyGroundwave(pd, km, ground, lat, lon, t, st, cal) {
    if (km > GW_MAX_KM) return pd;
    var g = ground && GW_GROUNDS[ground] ? ground : GW_GROUND_DEFAULT, levels = st ? st.levels : SNR_LEVELS;
    var pol = 2 * GW_HPOL_DB - groundwavePolDb(st) + groundwaveOffset(cal), snrs = {};
    BANDS.forEach(function (b) {
      var s = groundwaveSnr(b.mhz, km, g, lat, lon, t) + pol + stationBandDb(st, b.name);
      snrs[b.name] = round1(s);
      var c = Object.assign({}, pd.bands[b.name], { gw_p: Math.floor(normCdf((s - levels[0]) / GW_SIGMA_DB) * 100 + 0.5) });
      var r = snrRate(s, levels);
      if (r > c.rating) { c.rating = r; c.es = false; c.gw = true; }
      pd.bands[b.name] = c;
    });
    pd.groundwave = { ground: g, snr: snrs, offset_db: groundwaveOffset(cal) };
    return pd;
  }

  function mix(a, b, f) {
    var out = {};
    Object.keys(a).forEach(function (pid) {
      out[pid] = {
        muf: a[pid].muf.map(function (x, h) { return x + (b[pid].muf[h] - x) * f; }),
        snr: a[pid].snr.map(function (ra, h) { return ra.map(function (x, k) { return x + (b[pid].snr[h][k] - x) * f; }); })
      };
    });
    return out;
  }

  /* Interpolerer VOACAP-tabellene til et sted. rows er de to breddegradsradene rundt stedet. */
  function voacapAt(lat, lon, rows) {
    function along(row) {
      var pts = row.points, step = pts[1].lon - pts[0].lon;
      var x = (((lon - pts[0].lon) % 360) + 360) % 360 / step, i = Math.floor(x) % pts.length;
      return mix(pts[i].paths, pts[(i + 1) % pts.length].paths, x - Math.floor(x));
    }
    if (rows.length === 1 || rows[0].lat === rows[1].lat) return along(rows[0]);
    var f = clamp((lat - rows[0].lat) / (rows[1].lat - rows[0].lat), 0, 1);
    return mix(along(rows[0]), along(rows[1]), f);
  }

  function snrAt(freqs, snr, f) {
    if (f <= freqs[0]) return snr[0];
    for (var k = 1; k < freqs.length; k++) {
      if (f <= freqs[k]) {
        var w = Math.log(f / freqs[k - 1]) / Math.log(freqs[k] / freqs[k - 1]);
        return snr[k - 1] + (snr[k] - snr[k - 1]) * w;
      }
    }
    return snr[snr.length - 1];
  }

  /* Rating per bånd for én avstandsklasse og time fra VOACAP-tabellene (se model.py). */
  function voacapPath(vp, hour, ratio, simple, offsets, trace, station, nvis, mx, floor) {
    var order = VOACAP_BANDS.map(function (b, k) { return k; })
      .sort(function (a, b) { return VOACAP_BANDS[a].mhz - VOACAP_BANDS[b].mhz; });
    var freqs = order.map(function (k) { return VOACAP_BANDS[k].mhz; });
    var snr = order.map(function (k) { return vp.snr[hour][k]; });
    var peak = 0;
    snr.forEach(function (s, k) { if (s > snr[peak]) peak = k; });
    var levels = station ? station.levels : SNR_LEVELS;
    var muf = shortFloorMuf(vp.muf[hour] * ratio, floor), good = levels[0], luf, bands = {};
    Object.keys(simple.bands).forEach(function (n) { bands[n] = simple.bands[n]; });
    var cal = order.map(function (k) { var v = offsets && offsets[VOACAP_BANDS[k].name]; return (v == null ? 0 : v) + stationBandDb(station, VOACAP_BANDS[k].name); });
    var raw = {}, snrCal = {}, sv = [];
    freqs.forEach(function (f, k) {
      var name = VOACAP_BANDS[order[k]].name;
      var s = k > peak ? snrAt(freqs, snr, Math.max(freqs[peak], f / ratio)) : snr[k];
      sv.push(s);
      raw[name] = Math.round(s * 10) / 10;
      var r = snrRate(s + cal[k], levels);
      snrCal[name] = s + cal[k];
      if (f > muf + (nvis ? nvisExtra(name, mx)[0] : 0)) r = Math.min(r, 1);
      bands[name] = { rating: r, es: false };
    });
    var hi = VOACAP_BANDS[order[order.length - 1]].name;
    // Under VOACAP-båndene (160 m): SNR forlenget fra 80 og 60 m (se voacap_path i model.py).
    var slope = Math.max(0, (sv[1] - sv[0]) / Math.log(freqs[1] / freqs[0]));
    BANDS.forEach(function (b) {
      if (b.mhz < freqs[0]) {
        var s = sv[0] + slope * Math.log(b.mhz / freqs[0]);
        raw[b.name] = Math.round(s * 10) / 10;
        var ov = offsets && offsets[b.name], sc = s + (ov == null ? 0 : ov) + stationBandDb(station, b.name);
        snrCal[b.name] = sc;
        var r = snrRate(sc, levels);
        if (b.mhz > muf + (nvis ? nvisExtra(b.name, mx)[0] : 0)) r = Math.min(r, 1);
        bands[b.name] = { rating: Math.min(bands[b.name].rating, r), es: false };
      } else if (b.mhz > freqs[freqs.length - 1]) bands[b.name] = { rating: b.mhz <= muf ? bands[hi].rating : 0, es: false };
    });
    if (cal.some(function (c) { return c !== 0; })) {
      snr = snr.map(function (x, k) { return x + cal[k]; });
      peak = 0;
      snr.forEach(function (s, k) { if (s > snr[peak]) peak = k; });
    }
    if (snr[peak] < good) luf = muf;
    else if (snr[0] >= good) {
      luf = Math.min(simple.luf, freqs[0]);
      if (snr[1] > snr[0]) luf = Math.max(luf, freqs[0] * Math.exp((good - snr[0]) * Math.log(freqs[1] / freqs[0]) / (snr[1] - snr[0])));
    }
    else {
      var k = 1;
      while (snr[k] < good) k++;
      var w = (good - snr[k - 1]) / (snr[k] - snr[k - 1]);
      luf = freqs[k - 1] * Math.pow(freqs[k] / freqs[k - 1], w);
    }
    var out = { muf: round2(muf), luf: round2(Math.min(luf, muf)), bands: bands,
      snr_cal: { levels: levels.slice(), snr: snrCal } };   // til applyAbsorption, fjernes der
    if (trace) out.snr = raw;
    return out;
  }

  // ---------- Kalibrering mot WSPR over tid (som calibration_offsets i model.py) ----------
  var CALIB_BLOCK_H = 3, CALIB_ZONES = [40, 55], CALIB_KP_SPLIT = 4;

  function calibrationCell(lat, lon, t, kp) {
    var d = new Date(t), solar = (((d.getUTCHours() + d.getUTCMinutes() / 60 + lon / 15) % 24) + 24) % 24;
    var gm = Math.abs(geomagLat(lat, lon));
    var zone = CALIB_ZONES.filter(function (z) { return gm >= z; }).length;
    return [Math.floor(solar / CALIB_BLOCK_H) % (24 / CALIB_BLOCK_H), zone, kp >= CALIB_KP_SPLIT ? 1 : 0];
  }

  function calibrationOffsets(cal, lat, lon, t, kp) {
    if (!cal || !cal.snr) return {};
    var c = calibrationCell(lat, lon, t, kp), out = {};
    Object.keys(cal.snr).forEach(function (pid) {
      out[pid] = {};
      Object.keys(cal.snr[pid]).forEach(function (band) { out[pid][band] = cal.snr[pid][band][c[0]][c[1]][c[2]]; });
    });
    return out;
  }

  // Kalibreringen per strekning ("dist" i calibration.json, som calibration_dist i model.py).
  function calibrationDist(cal, cls, km, band, blk) {
    var d = (cal && cal.dist) || {}, bins = d.bins || [], delta = d.delta || [], pts = [];
    for (var i = 0; i < bins.length && i < delta.length; i++) {
      if (bins[i][2] === cls && delta[i][band]) pts.push([Math.log(Math.sqrt(bins[i][0] * bins[i][1])), delta[i][band][blk]]);
    }
    if (!pts.length) return 0;
    var x = Math.log(Math.max(km, 1));
    if (x <= pts[0][0]) return pts[0][1];
    for (var k = 1; k < pts.length; k++) {
      if (x <= pts[k][0]) return pts[k - 1][1] + (pts[k][1] - pts[k - 1][1]) * (x - pts[k - 1][0]) / (pts[k][0] - pts[k - 1][0]);
    }
    return pts[pts.length - 1][1];
  }

  function calibrationTargetOffsets(cal, lat, lon, t, kp, cls, km) {
    var offs = calibrationOffsets(cal, lat, lon, t, kp)[cls];
    if (!offs || !cal.dist) return offs;
    var b = calibrationCell(lat, lon, t, kp)[0], out = {};
    Object.keys(offs).forEach(function (band) { out[band] = offs[band] + calibrationDist(cal, cls, km, band, b); });
    return out;
  }

  // ---------- Solutbrudd, protonhendelser og fersk Kp (som i model.py) ----------
  var XRAY_MIN = 1e-5, PROTON_MIN = 10, XRAY_TAU_H = 1, PROTON_TAU_H = 24, KP_ESTIMATE_WINDOW_H = 1.5;
  var DLAYER_PASSES = { nvis: 2, eu: 3, dx: 6 };

  function kpWithEstimate(kpAt, est) {
    if (!est) return kpAt;
    var te = parseUtc(est.time);
    return function (t) { return Math.abs(t - te) <= KP_ESTIMATE_WINDOW_H * 3600e3 ? est.kp : kpAt(t); };
  }
  // ---------- Tidlig stormvarsel fra solvinden ved L1 (som i model.py) ----------
  var SW_L1_KM = 1.5e6, SW_RESPONSE_H = 0.5, SW_HOLD_H = 1, SW_TAU_H = 3, SW_MAX_AGE_H = 2;
  var STORM_KP = [4.67, 5.67, 6.67, 7.67, 8.67];

  function newellCoupling(v, by, bz) {
    var th = Math.atan2(by, bz);
    return Math.pow(v, 4 / 3) * Math.pow(Math.hypot(by, bz), 2 / 3) * Math.pow(Math.abs(Math.sin(th / 2)), 8 / 3);
  }
  function kpFromSolarwind(coupling, viscous) { return clamp(0.05 + 2.244e-4 * coupling + 2.844e-6 * viscous, 0, 9); }
  function stormLevel(kp) { return STORM_KP.filter(function (k) { return kp >= k; }).length; }
  function solarwindWeight(sw, t) {
    var h = (t - parseUtc(sw.time)) / 3600e3, lead = sw.lead_min / 60 + SW_RESPONSE_H;
    if (h <= 0) return 0;
    if (h < lead) return h / lead;
    if (h < lead + SW_HOLD_H) return 1;
    return Math.exp(-(h - lead - SW_HOLD_H) / SW_TAU_H);
  }
  function kpWithSolarwind(kpAt, sw, now) {
    if (!sw || sw.kp_pred == null || now - parseUtc(sw.time) > SW_MAX_AGE_H * 3600e3) return kpAt;
    return function (t) {
      var base = kpAt(t), w = solarwindWeight(sw, t);
      if (w <= 0 || sw.kp_pred <= base) return base;
      return Math.round((base + w * (sw.kp_pred - base)) * 100) / 100;
    };
  }
  // ---------- CME på vei, fra NASA CCMC DONKI (WSA-ENLIL), som kp_with_cme i model.py ----------
  var CME_ERR_H = 7, CME_RESPONSE_H = 1, CME_HOLD_H = 9, CME_TAU_H = 6, CME_MISS_H = 12;
  function cmeWeight(a, t, now) {
    var at = parseUtc(a.observed || a.eta);
    if (!a.observed && now - at > CME_MISS_H * 3600e3) return 0;
    var h = (t - at) / 3600e3, lo = a.observed ? 0 : -CME_ERR_H, p = a.observed || a.p == null ? 1 : a.p;
    if (h <= lo) return 0;
    if (h < CME_RESPONSE_H) return p * (h - lo) / (CME_RESPONSE_H - lo);
    if (h < CME_RESPONSE_H + CME_HOLD_H) return p;
    return p * Math.exp(-(h - CME_RESPONSE_H - CME_HOLD_H) / CME_TAU_H);
  }
  function kpWithCme(kpAt, cme, now) {
    var arr = ((cme && cme.arrivals) || []).filter(function (a) { return a.kp != null && a.eta; });
    if (!arr.length) return kpAt;
    return function (t) {
      var base = kpAt(t), best = base;
      arr.forEach(function (a) {
        var w = cmeWeight(a, t, now);
        if (w > 0 && a.kp > base) best = Math.max(best, base + w * (a.kp - base));
      });
      return best === base ? base : Math.round(best * 100) / 100;
    };
  }
  function flareHaf(flux) { return 10 * Math.log10(flux) + 65; }
  function pcaCutoff(kp) { return 65 - 1.2 * kp; }

  function dlayerK(lat, lon, t, hoursAhead, kp, xray, protons) {
    var c = sunCos(lat, lon, t), k = 0;
    if (xray) {
      var x = xray * Math.exp(-hoursAhead / XRAY_TAU_H);
      if (x >= XRAY_MIN && c > 0) k += Math.pow(flareHaf(x) * Math.pow(c, 0.75), 2);
    }
    if (protons) {
      var j = protons * Math.exp(-hoursAhead / PROTON_TAU_H);
      if (j >= PROTON_MIN) {
        var gm = Math.abs(geomagLat(lat, lon)), w = clamp((gm - pcaCutoff(kp) + 3) / 3, 0, 1);
        k += Math.sqrt(j) * (0.020 + 0.095 * Math.sqrt(Math.max(0, c))) * 900 * w;
      }
    }
    return k;
  }

  // Se absorption_rating i model.py.
  function absorptionRating(rating, loss, sc, name) {
    var s = sc ? sc.snr[name] : undefined;
    if (s == null) {
      var drop = loss >= 10 ? 3 : loss >= 6 ? 2 : loss >= 3 ? 1 : 0;
      return Math.max(0, rating - drop);
    }
    var r0 = snrRate(s, sc.levels);
    return Math.max(0, Math.min(rating, snrRate(s - loss, sc.levels) + Math.max(0, rating - r0)));
  }

  function applyAbsorption(pd, k, passes) {
    var sc = pd.snr_cal || null;
    delete pd.snr_cal;
    if (k <= 0) return pd;
    BANDS.forEach(function (b) {
      var loss = passes * k / (b.mhz * b.mhz);
      var old = pd.bands[b.name], r = absorptionRating(old.rating, loss, sc, b.name);
      if (r !== old.rating) pd.bands[b.name] = withBand(old, { rating: r, es: old.es && r > 0 });
    });
    pd.luf = round2(Math.min(Math.max(pd.luf, Math.sqrt(passes * k / 3)), pd.muf));
    return pd;
  }

  // ---------- Gråsone (sol-terminatoren), som grayline i model.py ----------
  var GRAYLINE_ELEV = [-6, 3], GRAYLINE_MIN_RATE = 2, GRAYLINE_MAX_MHZ = 7.5, GRAYLINE_PATHS = ["eu", "dx"];

  function sunElev(lat, lon, t) { return Math.asin(clamp(sunCos(lat, lon, t), -1, 1)) / RAD; }

  function grayline(lat, lon, t) {
    var e = sunElev(lat, lon, t);
    if (e < GRAYLINE_ELEV[0] || e > GRAYLINE_ELEV[1]) return null;
    var rate = (sunElev(lat, lon, t + 600e3) - sunElev(lat, lon, t - 600e3)) * 3;
    if (Math.abs(rate) < GRAYLINE_MIN_RATE) return null;
    return { phase: rate > 0 ? "sunrise" : "sunset", elev: Math.round(e * 10) / 10 };
  }

  function applyGrayline(pd, aurora) {
    var names = [];
    if (!aurora) {
      BANDS.forEach(function (b) {
        if (b.mhz > GRAYLINE_MAX_MHZ || b.mhz > pd.muf) return;
        var old = pd.bands[b.name];
        pd.bands[b.name] = { rating: Math.min(3, old.rating + 1), es: old.es };
        names.push(b.name);
      });
    }
    pd.grayline = names;
    return pd;
  }

  /* Time-for-time prognose. kpAt(tMs) gir forventet Kp for et tidspunkt.
   * correction er foF2-faktoren fra nowcast, som klinger av mot ren modell.
   * voacap er tabellene fra voacapAt; uten dem brukes bare den enkle modellen.
   * voacapSfi er solfluksen tabellene ble regnet for.
   * events er {xray: W/m², protons: pfu} målt nå; de gir ekstra D-lagsdempning. */
  /* VOACAP-tabellen ved tidspunkt t, interpolert mellom hele UTC-timer (som voacap_hour). */
  function voacapHour(vp, t) {
    var d = new Date(t), h = d.getUTCHours(), f = d.getUTCMinutes() / 60, n = (h + 1) % 24;
    if (f === 0) return { muf: [vp.muf[h]], snr: [vp.snr[h]] };
    return {
      muf: [vp.muf[h] + (vp.muf[n] - vp.muf[h]) * f],
      snr: [vp.snr[h].map(function (x, k) { return x + (vp.snr[n][k] - x) * f; })]
    };
  }

  /* `steps` steg på `stepMin` minutter (60 som standard, 30 gir halvtimer). */
  function forecast(lat, lon, startMs, steps, sfi, kpAt, correction, voacap, voacapSfi, events, measured, stepMin, calibration, trace, station) {
    var step = (stepMin || 60) * 60e3, start = Math.floor(startMs / step) * step, out = [], anchor = {};
    var ev = events || {}, geo = absorptionGeometry(lat, lon), ov = ovationUsable(ev.ovation, start);
    var esPts = controlPoints(lat, lon, "eu");
    function corr(pid) {
      return correction != null && typeof correction === "object" && pid in correction ? correction[pid] : correction;
    }
    for (var i = 0; i < steps; i++) {
      var t = start + i * step, ahead = i * step / 3600e3, kp = kpAt(t), raw = iono(lat, lon, t, sfi, kp), paths = {};
      var decay = Math.exp(-ahead / NOWCAST_TAU_H), sub = subsolarMlon(t), wOv = ovationWeight(ov, t);
      var decay = Math.exp(-ahead / NOWCAST_TAU_H), gl = grayline(lat, lon, t);
      var offs = voacap ? calibrationOffsets(calibration, lat, lon, t, kp) : {}, st = stationAt(station, lat, lon, t);
      var nmx = voacap ? nvisMufExtra(calibration, lon, t) : {};
      PATHS.forEach(function (p) {
        var io = {}; Object.keys(raw).forEach(function (k) { io[k] = raw[k]; });
        io.fof2 = raw.fof2 * correctionAt(corr(p.id), ahead, t);
        var fr = pathFreqs(io, p), bands = {};
        BANDS.forEach(function (b) { bands[b.name] = { rating: rate(b.mhz, fr.muf, fr.luf), es: false }; });
        var pd = { muf: round2(fr.muf), luf: round2(fr.luf), bands: bands };
        if (voacap) {
          var ratio = io.fof2 / iono(lat, lon, t, voacapSfi == null ? sfi : voacapSfi, 0).fof2, vp = voacapHour(voacap[p.id], t);
          if (ANCHORED_PATHS.indexOf(p.id) >= 0 && (measured || []).indexOf(p.id) >= 0) {
            if (!(p.id in anchor)) anchor[p.id] = clamp(fr.muf / (vp.muf[0] * ratio), ANCHOR_LIMITS[0], ANCHOR_LIMITS[1]);
            ratio *= Math.pow(anchor[p.id], decay);
          }
          pd = voacapPath(vp, 0, ratio, pd, offs[p.id], trace, st, p.id === "nvis", nmx);
          if (p.id in anchor && decay >= ANCHOR_CLOSED_MIN) {
            BANDS.forEach(function (b) {
              var x = p.id === "nvis" ? nvisExtra(b.name, nmx) : [0, 0];
              if (b.mhz > pd.muf + x[0] + x[1]) pd.bands[b.name] = { rating: 0, es: false };
            });
          }
          if (p.id === "nvis") {
            pd.muf_extra = {};
            Object.keys(nmx).forEach(function (b) { pd.muf_extra[b] = [round2(nmx[b][0]), round2(nmx[b][1])]; });
          }
        } else pd = applyStationSimple(pd, st);
        var ab = absorptionK(DLAYER_PASSES[p.id], geo[p.id], t, ahead, kp, ev, sub, wOv), kMed = median(ab.ks);
        if (gl && GRAYLINE_PATHS.indexOf(p.id) >= 0) pd = applyGrayline(pd, kMed >= ABSORB_REPORT_K);
        if (p.id === "eu") pd = applyEs(pd, esPts, t, ES_EU_KM, [lat, lon], ev);
        pd = applyAbsorption(pd, kMed, 1);
        var mx = Math.max.apply(null, ab.ks);
        if (mx >= ABSORB_REPORT_K) {
          var peakPart = Math.max.apply(null, ABSORB_CAUSES.map(function (c) { return ab.parts[c]; }));
          pd.absorb = { k: ab.ks.map(roundHalfEven), cause: ABSORB_CAUSES.filter(function (c) { return ab.parts[c] >= 0.3 * peakPart; }) };
        }
        paths[p.id] = pd;
      });
      var hour = {
        time: new Date(t).toISOString().replace(".000Z", "Z"),
        kp: kp, fof2: round2(raw.fof2 * correctionAt(corr("nvis"), ahead, t)), sun_cos: Math.round(raw.sunCos * 1000) / 1000, grayline: gl, paths: paths
      };
      if (st && st.noise_db) hour.noise_db = st.noise_db;
      out.push(hour);
    }
    return out;
  }

  // ---------- Nordlys og polkalott langs banen (som i model.py) ----------
  var DLAYER_POINTS = {
    nvis: [[0, 1]],
    eu: [[200, 0.5], [1100, 0.5]],
    dx: [[750, 0.25], [2500, 0.25], [4000, 0.25], [5750, 0.25]]
  };
  var AURORA_KP0 = 1.5, OVATION_MIN = 10, OVATION_DB = 0.015, OVATION_TAU_H = 1.5, OVATION_MAX_AGE_H = 2;
  var AURORA_MIN_GM = 45, ABSORB_REPORT_K = 30, ABSORB_CAUSES = ["flare", "pca", "aurora"];
  var POLE_LAT = 80.7, POLE_LON = -72.7;
  // Riometeret i Lycksele retter nordlys og PCA nær stasjonen (som i model.py).
  var RIO_SCALE_GM = 2, RIO_SCALE_MLON = 15, RIO_TAU_H = 1.5, RIO_MAX_AGE_H = 3, RIO_RATIO = [0.2, 5];

  // Pythons round() runder halvdeler til partall; gjør det samme her så API-ene blir like.
  function roundHalfEven(x) {
    var r = Math.round(x);
    return Math.abs(x % 1) === 0.5 && r % 2 !== 0 ? r - 1 : r;
  }

  function geomagLon(lat, lon) {
    var pl = POLE_LAT * RAD, d = (lon - POLE_LON) * RAD;
    var x = Math.cos(lat * RAD) * Math.cos(d) * Math.sin(pl) - Math.sin(lat * RAD) * Math.cos(pl);
    var y = Math.cos(lat * RAD) * Math.sin(d);
    return Math.atan2(y, x) / RAD;
  }

  function subsolarMlon(t) {
    var d = (t - J2000) / 864e5;
    var g = (357.529 + 0.98560028 * d) * RAD;
    var q = 280.459 + 0.98564736 * d;
    var lam = (q + 1.915 * Math.sin(g) + 0.020 * Math.sin(2 * g)) * RAD;
    var eps = (23.439 - 0.00000036 * d) * RAD;
    var dec = Math.asin(Math.sin(eps) * Math.sin(lam));
    var ra = Math.atan2(Math.cos(eps) * Math.sin(lam), Math.cos(lam));
    var gmst = ((18.697374558 + 24.06570982441908 * d) % 24 + 24) % 24;
    var lon = ((ra / RAD - gmst * 15 + 540) % 360 + 360) % 360 - 180;
    return geomagLon(dec / RAD, lon);
  }

  function mlt(mlon, subMlon) { return ((12 + (mlon - subMlon) / 15) % 24 + 24) % 24; }

  function ovalA30(gm, mltH, kp) {
    var y = Math.max(0, kp - AURORA_KP0);
    if (y === 0) return 0;
    var x = (1 - Math.cos(mltH * 15 * RAD)) / 2;
    var eq = (66.5 - 2.05 * kp) * (1 - x) + (74 - 1.0 * kp) * x;
    var w = (5 + 0.5 * kp) * (1 - x) + (3 + 0.3 * kp) * x;
    var c = eq + 0.4 * w, s = 0.5 * w + 1;
    var prof = Math.exp(-0.5 * Math.pow((Math.abs(gm) - c) / s, 2));
    var side = 0.6 + 0.4 * Math.cos((mltH - 6) * 15 * RAD);
    return (0.06 * y + 0.03 * y * y) * side * prof;
  }

  function ovationUsable(ov, startMs) {
    if (!ov || !ov.north) return null;
    var t = parseUtc(ov.time);
    if (startMs - t > OVATION_MAX_AGE_H * 3600e3) return null;
    var o = {}; Object.keys(ov).forEach(function (k) { o[k] = ov[k]; });
    o._t = t;
    return o;
  }

  function ovationWeight(ov, t) { return ov ? Math.exp(-Math.max(0, (t - ov._t) / 3600e3) / OVATION_TAU_H) : 0; }

  function ovationAt(ov, lat, lon) {
    var rows = lat >= 0 ? ov.north : ov.south, i = Math.floor(Math.abs(lat) + 0.5) - ov.lat0;
    if (i < 0 || i >= rows.length) return 0;
    var row = rows[i], j = Math.floor((((lon % 360) + 360) % 360) / ov.lon_step + 0.5) % row.length;
    return row[j];
  }

  /* Se riometer_fix i model.py. */
  function riometerFix(events, t, ahead, kp, subMlon, wOv) {
    var rio = events.riometer;
    if (!rio || rio.a30 == null || !rio.time) return null;
    var age = (t - parseUtc(rio.time)) / 3600e3;
    if (age > RIO_MAX_AGE_H + ahead || age < -1) return null;
    var w = Math.exp(-Math.max(0, age) / RIO_TAU_H);
    var la = +rio.lat, lo = +rio.lon, gm = geomagLat(la, lo), ml = geomagLon(la, lo);
    var ov = wOv > 0 ? events.ovation : null;
    var a = ovalA30(gm, mlt(ml, subMlon), kp);
    if (ov) a = wOv * OVATION_DB * Math.max(0, ovationAt(ov, la, lo) - OVATION_MIN) + (1 - wOv) * a;
    var mod = a + (events.protons ? dlayerK(la, lo, t, ahead, kp, null, events.protons) / 900 : 0);
    var flare = events.xray ? dlayerK(la, lo, t, ahead, kp, events.xray, null) / 900 : 0;
    var obs = Math.max(0, +rio.a30 - flare);
    return { w: w, gm: gm, mlon: ml, obs: obs, mod: mod, ratio: clamp((obs + 0.1) / (mod + 0.1), RIO_RATIO[0], RIO_RATIO[1]) };
  }

  /* Se riometer_apply i model.py. */
  function riometerApply(fix, gm, ml, a) {
    if (!fix) return a;
    var dm = ((ml - fix.mlon + 540) % 360 + 360) % 360 - 180;
    var ws = fix.w * Math.exp(-0.5 * (Math.pow((gm - fix.gm) / RIO_SCALE_GM, 2) + Math.pow(dm / RIO_SCALE_MLON, 2)));
    if (ws < 0.01) return a;
    var target = fix.obs >= fix.mod ? Math.max(a + fix.obs - fix.mod, a * fix.ratio) : a * fix.ratio;
    return a + ws * (target - a);
  }

  function absorptionGeometry(lat, lon) {
    var out = {};
    Object.keys(DLAYER_POINTS).forEach(function (pid) {
      var azs = pid === "nvis" ? [0] : AZ8;
      out[pid] = azs.map(function (az) {
        return DLAYER_POINTS[pid].map(function (pw) {
          var q = pw[0] ? destination(lat, lon, az, pw[0]) : [lat, lon];
          return [q[0], q[1], geomagLat(q[0], q[1]), geomagLon(q[0], q[1]), pw[1]];
        });
      });
    });
    return out;
  }

  /* Ekstra D-lagsdempning langs banen per retning (AZ8), K i dB·MHz² for hele banen.
   * Svarer med {ks: [...], parts: {flare, pca, aurora}} som absorption_k i model.py. */
  function absorptionK(passes, dirs, t, ahead, kp, events, subMlon, wOv) {
    var xray = events.xray, protons = events.protons, ov = wOv > 0 ? events.ovation : null;
    var fix = riometerFix(events, t, ahead, kp, subMlon, wOv);
    var ks = [], parts = { flare: 0, pca: 0, aurora: 0 };
    dirs.forEach(function (pts) {
      var tot = { flare: 0, pca: 0, aurora: 0 };
      pts.forEach(function (q) {
        var la = q[0], lo = q[1], gm = q[2], ml = q[3], w = q[4];
        if (!xray && !protons && Math.abs(gm) < AURORA_MIN_GM) return;
        if (xray) tot.flare += w * dlayerK(la, lo, t, ahead, kp, xray, null);
        var pca = protons ? dlayerK(la, lo, t, ahead, kp, null, protons) / 900 : 0, a = 0;
        if (Math.abs(gm) >= AURORA_MIN_GM) {
          a = ovalA30(gm, mlt(ml, subMlon), kp);
          if (ov) a = wOv * OVATION_DB * Math.max(0, ovationAt(ov, la, lo) - OVATION_MIN) + (1 - wOv) * a;
        }
        if (fix && Math.abs(gm) >= AURORA_MIN_GM) {
          var b = riometerApply(fix, gm, ml, a + pca), s = a + pca;
          if (s > 0) { a = a * b / s; pca = pca * b / s; } else a = b;
        }
        tot.pca += w * 900 * pca;
        tot.aurora += w * 900 * a;
      });
      ABSORB_CAUSES.forEach(function (c) { parts[c] = Math.max(parts[c], passes * tot[c]); });
      ks.push(passes * (tot.flare + tot.pca + tot.aurora));
    });
    if (ks.length === 1) ks = AZ8.map(function () { return ks[0]; });
    return { ks: ks, parts: parts };
  }

  /* Hvor langt fra hver ende av et hopp strålen krysser D-laget (som dlayer_offset_km i model.py). */
  function dlayerOffsetKm(hopKm, h, hd) {
    h = h == null ? 300 : h; hd = hd == null ? 85 : hd;
    var r = 6371, phi = hopKm / (2 * r);
    var b = Math.max(3 * RAD, Math.atan((Math.cos(phi) - r / (r + h)) / Math.sin(phi)));
    var th = Math.acos(r * Math.cos(b) / (r + hd)) - b;
    return Math.min(th * r, hopKm / 2);
  }

  /* D-lagspunktene mot målet, to per hopp (som target_absorption_points i model.py). */
  function targetAbsorptionPoints(lat, lon, path) {
    var n = path.hops, km = distanceKm(lat, lon, path.lat, path.lon), hop = km / n, off = dlayerOffsetKm(hop);
    var az = bearing(lat, lon, path.lat, path.lon), out = [];
    for (var i = 0; i < n; i++) {
      [hop * i + off, hop * (i + 1) - off].forEach(function (d) {
        var q = destination(lat, lon, az, d);
        out.push([q[0], q[1], geomagLat(q[0], q[1]), geomagLon(q[0], q[1]), 1 / (2 * n)]);
      });
    }
    return out;
  }

  function median(xs) {
    var s = xs.slice().sort(function (a, b) { return a - b; }), n = s.length;
    return n % 2 ? s[(n - 1) / 2] : (s[n / 2 - 1] + s[n / 2]) / 2;
  }

  // ---------- Justering mot faktiske spotter siste time (som wspr_nowcast og apply_wspr i model.py) ----------
  var WSPR_RADIUS_KM = 500, WSPR_SCALE_KM = 250, WSPR_OPEN_MIN = 2, WSPR_ACTIVE_MIN = 4;
  var WSPR_CLOSED_PATHS = ["eu", "dx"], WSPR_TAU_H = 2, WSPR_MAX_AGE_H = 2;
  var SPOT_WEIGHT = { wspr: 1, pskr: 1, rbn: 1, dxc: 0.5 };

  // [obs, open, weak] når spottene sier at båndet går (som spot_obs i model.py): holder ikke styrken
  // til «svakt» i modusen for din stasjon, løfter spottene ikke ratingen.
  function spotObs(snr, gain, levels) {
    if (snr == null) return [null, true, false];
    var r = snrRate(snr + gain, levels);
    return r < 1 ? [null, false, true] : [r, true, false];
  }
  function wsprNowcast(lat, lon, cells, station) {
    var acc = {}, out = {}, gain = station ? station.db : 0, levels = station ? station.levels : SNR_LEVELS;
    (cells || []).forEach(function (c) {
      var d = distanceKm(lat, lon, c.lat, c.lon);
      if (d > WSPR_RADIUS_KM) return;
      var src = c.src || "wspr", sw = SPOT_WEIGHT[src] != null ? SPOT_WEIGHT[src] : 1;
      var w = sw / (1 + Math.pow(d / WSPR_SCALE_KM, 2));
      PATHS.forEach(function (p) {
        acc[p.id] = acc[p.id] || {};
        var a = acc[p.id][c.band] = acc[p.id][c.band] || { st: 0, act: 0, raw: 0, snr: 0, sw: 0, src: {} };
        a.act += w * (c.act || 0);
        var s = c[p.id];
        if (s) {
          a.st += w * s[0]; a.raw += s[0]; a.src[src] = (a.src[src] || 0) + s[0];
          if (s[1] != null) { a.sw += w * s[0]; a.snr += w * s[0] * s[1]; }
        }
      });
    });
    Object.keys(acc).forEach(function (pid) {
      Object.keys(acc[pid]).forEach(function (band) {
        var a = acc[pid][band], snr = a.sw > 0 ? a.snr / a.sw : null, obs = null, open = a.st >= WSPR_OPEN_MIN, weak = false;
        if (open) { var so = spotObs(snr, gain, levels); obs = so[0]; open = so[1]; weak = so[2]; }
        else if (WSPR_CLOSED_PATHS.indexOf(pid) >= 0 && a.raw === 0 && a.act >= WSPR_ACTIVE_MIN) obs = 0;
        out[pid] = out[pid] || {};
        out[pid][band] = { st: round2(a.st), act: round2(a.act), snr: snr == null ? null : Math.round(snr * 10) / 10, obs: obs, open: open, src: a.src };
        if (weak) out[pid][band].weak = true;
      });
    });
    return out;
  }

  /* Slår sammen spotdata fra flere kilder (som merge_spots i model.py). */
  function mergeSpots(sets) {
    sets = (sets || []).filter(function (s) { return s && s.cells && s.time; });
    if (!sets.length) return null;
    var ts = sets.map(function (s) { return Date.parse(s.time); }), newest = Math.max.apply(null, ts), oldest = null, cells = [], links = [], srcs = {};
    sets.forEach(function (s, i) {
      if (newest - ts[i] > WSPR_MAX_AGE_H * 3600e3) return;
      oldest = oldest == null ? ts[i] : Math.min(oldest, ts[i]);
      cells = cells.concat(s.cells);
      links = links.concat(s.links || []);
      (s.link_srcs || []).forEach(function (x) { srcs[x] = true; });
    });
    return { time: new Date(oldest).toISOString().slice(0, 19) + "Z", cells: cells, links: links, link_srcs: Object.keys(srcs).sort() };
  }

  function wsprTarget(model, obs) {
    if (obs === 0) return Math.min(model, 1);
    return Math.max(1, clamp(obs, model - 1, model + 1));
  }

  function roundAway(x) { return Math.floor(Math.abs(x) + 0.5) * (x >= 0 ? 1 : -1); }

  /* Flytter ratingen mot det WSPR viser nå (se apply_wspr i model.py). obsMs er når spottene ble hentet. */
  function applyWspr(hours, obs, obsMs) {
    if (!hours || !hours.length || !obs) return hours;
    if (Math.abs(Date.parse(hours[0].time) - obsMs) > WSPR_MAX_AGE_H * 3600e3) return hours;
    Object.keys(obs).forEach(function (pid) {
      Object.keys(obs[pid]).forEach(function (band) {
        var o = obs[pid][band];
        var m0 = hours[0].paths[pid].bands[band].rating, delta;
        if (o.obs != null) delta = wsprTarget(m0, o.obs) - m0;
        else if (o.open) delta = Math.max(1, m0) - m0;
        else return;
        if (delta === 0) return;
        for (var i = 0; i < hours.length; i++) {
          var h = hours[i], ahead = Math.max(0, (Date.parse(h.time) - obsMs) / 3600e3);
          var d = roundAway(delta * Math.exp(-ahead / WSPR_TAU_H));
          if (d === 0) break;
          var old = h.paths[pid].bands[band], r = clamp(old.rating + d, 0, 3);
          if (r !== old.rating) h.paths[pid].bands[band] = withBand(old, { rating: r, es: old.es && r > 0, wspr: r - old.rating });
        }
      });
    });
    return hours;
  }

  // ---------- Hvor sikker prognosen er (som apply_confidence i model.py) ----------
  var CONF_LEADS = [0, 1, 3, 6, 12, 24];
  var CONF_PRIOR_HIT = [[0.70, 0.60], [0.50, 0.40], [0.55, 0.42], [0.65, 0.50]];
  var CONF_PRIOR_TAU_H = 12, CONF_STORM_FACTOR = 0.75, CONF_SPOT_HIT = 0.8, CONF_SPOT_FULL_ST = 4;
  var CONF_ES_HIT = 0.7;  // andelen av es_p på akkurat ratingen (se apply_confidence i model.py)

  function peaked(center, hit) {
    var w = [], s = 0, k;
    for (k = 0; k < 4; k++) { w.push(k === center ? 0 : 1 / ((k - center) * (k - center))); s += w[k]; }
    return w.map(function (x, k) { return k === center ? hit : (1 - hit) * x / s; });
  }
  function confidencePrior(lead, kpc, rating) {
    var h0 = CONF_PRIOR_HIT[rating][0], hinf = CONF_PRIOR_HIT[rating][1];
    var hit = hinf + (h0 - hinf) * Math.exp(-lead / CONF_PRIOR_TAU_H);
    if (kpc) hit = 0.25 + (hit - 0.25) * CONF_STORM_FACTOR;
    return peaked(rating, hit);
  }
  function leadWeights(leads, ahead) {
    if (ahead <= leads[0]) return [[0, 1]];
    for (var i = 1; i < leads.length; i++) {
      if (ahead <= leads[i]) {
        var f = (ahead - leads[i - 1]) / (leads[i] - leads[i - 1]);
        return [[i - 1, 1 - f], [i, f]];
      }
    }
    return [[leads.length - 1, 1]];
  }
  function confidenceDist(cal, pid, band, ahead, kp, rating) {
    var conf = (cal && cal.conf) || {}, leads = conf.leads || CONF_LEADS;
    var table = conf.p && conf.p[pid] ? conf.p[pid][band] : null;
    var kpc = kp >= CALIB_KP_SPLIT ? 1 : 0, out = [0, 0, 0, 0];
    leadWeights(leads, ahead).forEach(function (lw) {
      var d = table ? table[lw[0]][kpc][rating] : confidencePrior(leads[lw[0]], kpc, rating);
      for (var k = 0; k < 4; k++) out[k] += lw[1] * d[k];
    });
    return out;
  }
  function pct(x) { return Math.floor(x * 100 + 0.5); }
  /* Etterjustering av prosentene (som recal_pct i model.py): cal.recal.maps[slag][avstand][gruppe]
     = [[prosent ut av modellen, prosent det faktisk ble], ...]. Gruppe 0 er de første 3 timene. */
  var CONF_RECAL_NEAR_H = 3, RECAL_VERSION = 2;
  function recalPct(cal, kind, cls, ahead, x, band) {
    var rc = cal && cal.recal;
    if (!rc || (rc.version || 1) < RECAL_VERSION) return x;
    var lg = ahead <= CONF_RECAL_NEAR_H ? 0 : 1;
    var mb = rc.maps_band && rc.maps_band[kind] && rc.maps_band[kind][cls], g = band && mb ? mb[band] : null;
    var knots = g ? g[lg] : null, y, n;
    if (!knots || !knots.length) { g = rc.maps && rc.maps[kind] ? rc.maps[kind][cls] : null; knots = g ? g[lg] : null; }
    if (!knots || !knots.length) return x;
    n = knots.length;
    if (x <= knots[0][0]) y = x + knots[0][1] - knots[0][0];
    else if (x >= knots[n - 1][0]) y = x + knots[n - 1][1] - knots[n - 1][0];
    else {
      var i = 1;
      while (knots[i][0] < x) i++;
      var x0 = knots[i - 1][0], y0 = knots[i - 1][1], x1 = knots[i][0], y1 = knots[i][1];
      y = x1 > x0 ? y0 + (y1 - y0) * (x - x0) / (x1 - x0) : y1;
    }
    return Math.floor(Math.min(99, Math.max(1, y)) + 0.5);
  }
  /* Legger "p" (sannsynlighet i % for akkurat denne ratingen) og "p_open" (i % for at båndet går)
     på hvert bånd. obsMs er tiden for spottene i obs (wsprNowcast). Kjøres etter applyWspr. */
  function applyConfidence(hours, cal, obs, obsMs, targetClass) {
    if (!hours || !hours.length) return hours;
    var t0 = Date.parse(hours[0].time);
    hours.forEach(function (h) {
      var t = Date.parse(h.time), ahead = (t - t0) / 3600e3;
      Object.keys(h.paths).forEach(function (pid) {
        var cls = pid === "target" ? targetClass : pid;
        if (cls == null) return;
        var pd = h.paths[pid], po = obs ? obs[pid] : null;
        BANDS.forEach(function (b) {
          var c = pd.bands[b.name], r = c.rating, d;
          var pes = c.es_p != null ? c.es_p / 100 : null;
          if (c.gw && c.gw_p != null) pes = c.gw_p / 100;  // hevet av bakkebølgen
          if ((c.es || c.gw) && r > 0 && pes != null) {
            d = [1 - pes, 0, 0, 0];
            d[r] = pes * CONF_ES_HIT;
            var rest = [r - 1, r + 1].filter(function (k) { return k >= 1 && k <= 3; });
            rest.forEach(function (k) { d[k] = pes * (1 - CONF_ES_HIT) / rest.length; });
          } else {
            d = confidenceDist(cal, cls, b.name, ahead, h.kp, r);
            if (r === 0 && (pes || c.gw_p)) {
              var alt = 1 - (1 - (pes || 0)) * (1 - (c.gw_p || 0) / 100);
              d[1] += d[0] * alt; d[0] *= 1 - alt;
            }
          }
          var o = po ? po[b.name] : null;
          if (o && obsMs != null && (o.obs != null || o.open)) {
            var age = Math.max(0, (t - obsMs) / 3600e3);
            var n = o.obs === 0 ? o.act / 2 : o.st;
            var w = Math.min(1, n / CONF_SPOT_FULL_ST) * Math.exp(-age / WSPR_TAU_H);
            var sd = peaked(o.obs != null ? o.obs : Math.max(1, r), CONF_SPOT_HIT);
            d = d.map(function (x, k) { return (1 - w) * x + w * sd[k]; });
          }
          // Til slutt etterjusteringen mot det som faktisk skjedde (tom tabell: uendret).
          var open0 = pct(1 - d[0]), open = recalPct(cal, "open", cls, ahead, open0, b.name);
          if (r === 0) c.p = open === open0 ? pct(d[0]) : 100 - open;
          else c.p = Math.min(open, recalPct(cal, "exact", cls, ahead, pct(d[r]), b.name));
          c.p_open = open;
        });
      });
    });
    return hours;
  }

  // ---------- Prognose mot et valgt mål (som target_path, voacap_target og add_target i model.py) ----------
  var TARGET_NVIS_KM = 400, TARGET_HOP_KM = 4000, TARGET_CP_SINGLE_KM = 4000, TARGET_CP_END_KM = 2000;
  var TARGET_M = [[0, 1.05], [1300, 2.7], [3250, 3.2], [4000, 3.2]], TARGET_PASSES_PER_HOP = 3, TARGET_ES_KM = [500, 2500];
  // Myke grenser mellom avstandsklassene og Es-avstanden (som TARGET_BLEND_KM og TARGET_ES_FADE_KM i model.py).
  var TARGET_BLEND_KM = [["nvis", "eu", 300, 500], ["eu", "dx", 2000, 3000]];
  var TARGET_ES_FADE_KM = [[400, 600], [2300, 2700]];
  var TARGET_HOP_BLEND_KM = 400;  // myk overgang der ett hopp blir to (som TARGET_HOP_BLEND_KM i model.py)
  var TARGET_BLEND_BAND_KEYS = ["rating", "p", "p_open", "rel", "es_p", "gw_p"];

  function bearing(lat1, lon1, lat2, lon2) {
    var p1 = lat1 * RAD, p2 = lat2 * RAD, dl = (lon2 - lon1) * RAD;
    var y = Math.sin(dl) * Math.cos(p2), x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl);
    return (Math.atan2(y, x) / RAD + 360) % 360;
  }
  function interpTable(t, x) {
    if (x <= t[0][0]) return t[0][1];
    for (var i = 1; i < t.length; i++) if (x <= t[i][0]) return t[i - 1][1] + (t[i][1] - t[i - 1][1]) * (x - t[i - 1][0]) / (t[i][0] - t[i - 1][0]);
    return t[t.length - 1][1];
  }
  function targetClass(km) { return km < TARGET_NVIS_KM ? "nvis" : km <= 2500 ? "eu" : "dx"; }
  /* Klassene prognosen mot målet blandes av, med vekt (se target_blend i model.py). */
  function targetBlend(km) {
    for (var i = 0; i < TARGET_BLEND_KM.length; i++) {
      var z = TARGET_BLEND_KM[i];
      if (km > z[2] && km < z[3]) {
        var w = Math.round((km - z[2]) / (z[3] - z[2]) * 1000) / 1000;
        return [{ "class": z[0], w: Math.round((1 - w) * 1000) / 1000 }, { "class": z[1], w: w }];
      }
    }
    var k = Math.round(km / TARGET_HOP_KM);
    if (k >= 1 && Math.abs(km - k * TARGET_HOP_KM) < TARGET_HOP_BLEND_KM) {
      var wh = Math.round((km - (k * TARGET_HOP_KM - TARGET_HOP_BLEND_KM)) / (2 * TARGET_HOP_BLEND_KM) * 1000) / 1000;
      var cls = targetClass(km);
      return [{ "class": cls, w: Math.round((1 - wh) * 1000) / 1000, hops: k }, { "class": cls, w: wh, hops: k + 1 }];
    }
    return [{ "class": targetClass(km), w: 1 }];
  }
  /* Varianten som styrer resten av svaret (se target_blend_main i model.py). */
  function targetBlendMain(blend, path) {
    for (var i = 0; i < blend.length; i++) {
      if (blend[i]["class"] === path["class"] && (blend[i].hops == null ? path.hops : blend[i].hops) === path.hops) return i;
    }
    return 0;
  }
  function targetEsFade(km) {
    var b = TARGET_ES_FADE_KM[1];
    return clamp((b[1] - km) / (b[1] - b[0]), 0, 1);
  }
  /* Stien med en annen avstandsklasse eller et annet antall hopp (se target_as_class i model.py). */
  function targetAsClass(path, cls, hops) {
    var o = Object.assign({}, path); o["class"] = cls;
    if (hops == null || hops === path.hops) return o;
    var lat = path.samples[0][0], lon = path.samples[0][1], km = path.km, az = path.az, hop = km / hops, i;
    var points = hops === 1 ? [destination(lat, lon, az, km / 2)]
      : [destination(lat, lon, az, TARGET_CP_END_KM), destination(lat, lon, az, km - TARGET_CP_END_KM)];
    var hp = [];
    for (i = 0; i < hops; i++) hp.push(destination(lat, lon, az, hop * (i + 0.5)));
    o.hops = hops; o.hop_km = Math.round(hop); o.m = Math.round(interpTable(TARGET_M, hop) * 1000) / 1000;
    o.points = points.map(r3); o.hop_points = hp.map(r3);
    return o;
  }
  /* Blander paths.target fra prognosene for hver klasse; variants er [[hours, w], ...] (se blend_target i model.py). */
  function blendTarget(variants, main) {
    main = main || 0;
    var hours = variants[main][0];
    if (variants.length === 1) return hours;
    return hours.map(function (h, i) {
      var pds = variants.map(function (v) { return [v[0][i].paths.target, v[1]]; });
      var pd = Object.assign({}, h.paths.target);
      ["muf", "luf"].forEach(function (k) { pd[k] = round2(pds.reduce(function (s, x) { return s + x[1] * x[0][k]; }, 0)); });
      pd.muf_variants = pds.map(function (x) { return round2(x[0].muf); });
      if (pd.snr) {
        var snr = Object.assign({}, pd.snr);
        Object.keys(snr).forEach(function (name) {
          if (pds.every(function (x) { return x[0].snr && x[0].snr[name] != null; })) {
            snr[name] = Math.round(pds.reduce(function (s, x) { return s + x[1] * x[0].snr[name]; }, 0) * 10) / 10;
          }
        });
        pd.snr = snr;
      }
      var bands = {};
      BANDS.forEach(function (b) {
        var c = Object.assign({}, pd.bands[b.name]);
        TARGET_BLEND_BAND_KEYS.forEach(function (k) {
          var vals = pds.map(function (x) { var v = x[0].bands[b.name][k]; return v == null ? null : v; });
          if (vals.every(function (v) { return v === null; }) || (k !== "es_p" && k !== "gw_p" && vals.indexOf(null) >= 0)) return;
          c[k] = Math.floor(pds.reduce(function (s, x, j) { return s + x[1] * (vals[j] || 0); }, 0) + 0.5);
        });
        var esW = pds.reduce(function (s, x) { return s + (x[0].bands[b.name].es ? x[1] : 0); }, 0);
        c.es = esW >= 0.5 && c.rating > 0;
        var gwW = pds.reduce(function (s, x) { return s + (x[0].bands[b.name].gw ? x[1] : 0); }, 0);
        if (gwW >= 0.5 && c.rating > 0) c.gw = true; else delete c.gw;
        // p og p_open blandes hver for seg; ratingen avrundes (se _blend_consistent i model.py).
        if (c.p != null && c.p_open != null) c.p = c.rating > 0 ? Math.min(c.p, c.p_open) : 100 - c.p_open;
        bands[b.name] = c;
      });
      pd.bands = bands;
      var paths = Object.assign({}, h.paths); paths.target = pd;
      return Object.assign({}, h, { paths: paths });
    });
  }
  function r3(q) { return [Math.round(q[0] * 1000) / 1000, Math.round(q[1] * 1000) / 1000]; }

  /* Geometrien mot målet: avstand, retning, hopp og punktene som styrer MUF (se target_path i model.py). */
  function targetPath(lat, lon, tlat, tlon) {
    var km = distanceKm(lat, lon, tlat, tlon), az = bearing(lat, lon, tlat, tlon);
    var n = Math.max(1, Math.ceil(km / TARGET_HOP_KM)), hop = km / n, i;
    var points = km <= TARGET_CP_SINGLE_KM ? [destination(lat, lon, az, km / 2)]
      : [destination(lat, lon, az, TARGET_CP_END_KM), destination(lat, lon, az, km - TARGET_CP_END_KM)];
    var hops = [], samples = [], m = Math.max(1, Math.ceil(km / 500));
    for (i = 0; i < n; i++) hops.push(destination(lat, lon, az, hop * (i + 0.5)));
    for (i = 0; i <= m; i++) samples.push(destination(lat, lon, az, km * i / m));
    return {
      lat: tlat, lon: tlon, km: Math.round(km), az: Math.round(az * 10) / 10, hops: n, hop_km: Math.round(hop),
      m: Math.round(interpTable(TARGET_M, hop) * 1000) / 1000, "class": targetClass(km),
      points: points.map(r3), hop_points: hops.map(r3), samples: samples.map(r3)
    };
  }

  function targetCorner(c, az, km) {
    function atAz(s) {
      var n = s.az.length, x = (((az % 360) + 360) % 360) / (360 / n), i = Math.floor(x) % n, j = (i + 1) % n;
      return mix({ t: { muf: s.muf[i], snr: s.snr[i] } }, { t: { muf: s.muf[j], snr: s.snr[j] } }, x - Math.floor(x)).t;
    }
    var sets = c.sets, last = sets[sets.length - 1], v;
    if (km <= sets[0].km) {
      v = atAz(sets[0]);
      var k = interpTable(TARGET_M, km) / interpTable(TARGET_M, sets[0].km);
      return { muf: v.muf.map(function (x) { return x * k; }), snr: v.snr };
    }
    if (km >= last.km) {
      v = atAz(last);
      var loss = 20 * Math.log10(km / last.km);
      return { muf: v.muf, snr: v.snr.map(function (row) { return row.map(function (x) { return x - loss; }); }) };
    }
    var i = 1;
    while (km > sets[i].km) i++;
    var f = Math.log(km / sets[i - 1].km) / Math.log(sets[i].km / sets[i - 1].km);
    return mix({ t: atAz(sets[i - 1]) }, { t: atAz(sets[i]) }, f).t;
  }

  /* Rutepunktene [lat, lon] rundt stedet som retningsfilene trengs for (som target_corners i model.py). */
  function targetCorners(lat, lon, lats, lons) {
    var lo = lats[0], hi = lats[lats.length - 1], i;
    lats.forEach(function (l) { if (l <= lat) lo = l; });
    for (i = lats.length - 1; i >= 0; i--) if (lats[i] >= lat) hi = lats[i];
    if (lat < lats[0]) hi = lo;
    if (lat > lats[lats.length - 1]) lo = hi;
    var step = lons[1] - lons[0], x = (((lon - lons[0]) % 360) + 360) % 360;
    i = Math.floor(x / step) % lons.length;
    var j = (i + 1) % lons.length, out = [];
    (lo === hi ? [lo] : [lo, hi]).forEach(function (la) { out.push([la, lons[i]], [la, lons[j]]); });
    return out;
  }

  /* VOACAP-tabellen mot målet: {muf: [24], snr: [24][bånd]}, fra retningsfilene rundt stedet. */
  function voacapTarget(lat, lon, corners, az, km) {
    var vals = {};
    corners.forEach(function (c) { vals[c.lat + "_" + c.lon] = targetCorner(c, az, km); });
    var lats = corners.map(function (c) { return c.lat; }).filter(function (l, i, a) { return a.indexOf(l) === i; })
      .sort(function (a, b) { return a - b; });
    var rows = lats.map(function (la) {
      var pts = corners.filter(function (c) { return c.lat === la; }).sort(function (a, b) { return a.lon - b.lon; });
      if (pts.length === 1) return vals[la + "_" + pts[0].lon];
      var a = pts[0], b = pts[1];
      if ((((b.lon - a.lon) % 360) + 360) % 360 > 180) { a = pts[1]; b = pts[0]; }
      var step = (((b.lon - a.lon) % 360) + 360) % 360, f = ((((lon - a.lon) % 360) + 360) % 360) / step;
      return mix({ t: vals[la + "_" + a.lon] }, { t: vals[la + "_" + b.lon] }, clamp(f, 0, 1)).t;
    });
    if (rows.length === 1) return rows[0];
    return mix({ t: rows[0] }, { t: rows[1] }, clamp((lat - lats[0]) / (lats[1] - lats[0]), 0, 1)).t;
  }

  function nowcastTarget(lat, lon, nowMs, stations, sfi, kpAt, path, tec) {
    return nowcast(lat, lon, nowMs, stations, sfi, kpAt, path.points, NOWCAST_PRIOR, NOWCAST_KIND[path["class"]], tec);
  }

  /* Gråsone på stien mot målet (som target_grayline i model.py). */
  function targetGrayline(lat, lon, tlat, tlon, t) {
    var here = grayline(lat, lon, t), there = grayline(tlat, tlon, t), out = [];
    if (here && sunElev(tlat, tlon, t) <= GRAYLINE_ELEV[1]) out.push({ end: "here", phase: here.phase, elev: here.elev });
    if (there && sunElev(lat, lon, t) <= GRAYLINE_ELEV[1]) out.push({ end: "target", phase: there.phase, elev: there.elev });
    return out;
  }

  /* Legger prognosen mot målet inn som paths.target i hvert steg (se add_target i model.py). */
  function addTarget(hours, lat, lon, path, sfi, kpAt, correction, vtarget, voacapSfi, events, calibration, station) {
    if (!hours || !hours.length) return hours;
    var ev = events || {}, ground = path.ground;
    if (path["class"] === "nvis") {
      // Samme rating som nær-avstanden, men MUF for akkurat denne strekningen (shortHop),
      // sporadisk E for akkurat denne avstanden og bakkebølgen.
      var mid = path.points[0], gm = geomagLat(mid[0], mid[1]);
      hours.forEach(function (h) {
        var t = Date.parse(h.time), nv = h.paths.nvis, bands = {};
        Object.keys(nv.bands).forEach(function (b) { bands[b] = Object.assign({}, nv.bands[b]); });
        var sh = shortHop(nv, path.km, gm);
        var pd = { muf: sh.muf, muf_o: sh.muf_o, muf_extra: sh.muf_extra, luf: nv.luf, bands: bands };
        if (nv.absorb) pd.absorb = { k: nv.absorb.k[0], cause: nv.absorb.cause.slice() };
        pd = applyEs(pd, [mid], t, path.km, mid, ev);
        h.paths.target = applyGroundwave(pd, path.km, ground, lat, lon, t, stationAt(station, lat, lon, t), calibration);
      });
      return hours;
    }
    var p = PATHS.filter(function (x) { return x.id === path["class"]; })[0], t0 = Date.parse(hours[0].time);
    var hopPts = path.hop_points, corr = correction == null ? 1 : correction;
    var dpts = [targetAbsorptionPoints(lat, lon, path)], passes = TARGET_PASSES_PER_HOP * path.hops;
    var ov = ovationUsable(ev.ovation, t0);
    hours.forEach(function (h) {
      var t = Date.parse(h.time), ahead = (t - t0) / 3600e3, kp = kpAt(t);
      var c = correctionAt(corr, ahead, t), best = null;
      path.points.forEach(function (q) {
        var fo = iono(q[0], q[1], t, sfi, kp).fof2 * c;
        if (!best || fo < best[1]) best = [q, fo];
      });
      var floor = targetShortFloor(path, h.paths.nvis), muf = shortFloorMuf(best[1] * path.m, floor);
      // Dempningen i D-laget skjer der strålen krysser det, to steder per hopp (se add_target i model.py).
      var absorption = Math.max.apply(null, dpts[0].map(function (q) { return iono(q[0], q[1], t, sfi, kp).absorption; }));
      var luf = p.lufBase + p.lufDay * absorption, bands = {};
      // Ekstra D-lagsdempning (nordlys, PCA, utbrudd) der strålen krysser D-laget.
      var ab = absorptionK(passes, dpts, t, ahead, kp, ev, subsolarMlon(t), ovationWeight(ov, t)), k = ab.ks[0];
      var st = stationAt(station, lat, lon, t);
      BANDS.forEach(function (b) { bands[b.name] = { rating: rate(b.mhz, muf, luf), es: false }; });
      var pd = { muf: round2(muf), luf: round2(luf), bands: bands };
      if (vtarget) {
        var q = best[0], base = iono(q[0], q[1], t, voacapSfi == null ? sfi : voacapSfi, 0).fof2;
        pd = voacapPath(voacapHour(vtarget, t), 0, best[1] / base, pd, calibrationTargetOffsets(calibration, lat, lon, t, kp, p.id, path.km), false, st, false, null, floor);
      } else pd = applyStationSimple(pd, st);
      var ends = targetGrayline(lat, lon, path.lat, path.lon, t);
      if (ends.length) { pd = applyGrayline(pd, k >= ABSORB_REPORT_K); pd.grayline_at = ends; }
      mid = hopPts[0];
      var esFade = path.hops === 1 ? targetEsFade(path.km) : 0;
      if (esFade > 0) pd = applyEs(pd, [mid], t, path.km, mid, ev, esFade);
      pd = applyAbsorption(pd, k, 1);
      if (k >= ABSORB_REPORT_K) {
        var peakPart = Math.max(ab.parts.flare, ab.parts.pca, ab.parts.aurora);
        pd.absorb = { k: roundHalfEven(k), cause: ABSORB_CAUSES.filter(function (c) { return ab.parts[c] >= 0.3 * peakPart; }) };
      }
      h.paths.target = applyGroundwave(pd, path.km, ground, lat, lon, t, st, calibration);
    });
    return hours;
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

  // ---------- Spotter mot målet (som target_spots i model.py) ----------
  var TARGET_SPOT_FAR = [0.15, 500, 1500], TARGET_SPOT_OPEN_MIN = 1, TARGET_SILENT_SRCS = ["wspr"];

  // Under Es-avstanden kreves like mange par som på kort hold (som target_spot_open_min i model.py).
  function targetSpotOpenMin(km) {
    var z = TARGET_ES_FADE_KM[0];
    return WSPR_OPEN_MIN + (TARGET_SPOT_OPEN_MIN - WSPR_OPEN_MIN) * clamp((km - z[0]) / (z[1] - z[0]), 0, 1);
  }
  function targetSpotRadius(km) { return clamp(TARGET_SPOT_FAR[0] * km, TARGET_SPOT_FAR[1], TARGET_SPOT_FAR[2]); }
  // Vekten går mykt til null mot kanten av radiusen rundt målet (som target_spot_end_w i model.py).
  var TARGET_SPOT_EDGE = 0.3;
  function targetSpotEndW(d, r) {
    if (d >= r) return 0;
    var x = clamp((r - d) / (TARGET_SPOT_EDGE * r), 0, 1);
    return x * x * (3 - 2 * x) / (1 + Math.pow(2 * d / r, 2));
  }
  // Lengden på spotparet mot avstanden til målet (som target_spot_len_w i model.py).
  var TARGET_SPOT_LEN = [0.6, 1.15, 0.25];
  function targetSpotLenW(length, km) {
    if (km <= 0) return 1;
    var r = length / km, lo = TARGET_SPOT_LEN[0], hi = TARGET_SPOT_LEN[1], s = TARGET_SPOT_LEN[2];
    if (r > hi) return Math.exp(-Math.pow((r - hi) / s, 2));
    if (r < lo) return Math.exp(-Math.pow((lo - r) / s, 2));
    return 1;
  }

  /* Spotpar mellom stedet og målet → {target: {bånd: {st, act, snr, obs, open, src}}} for applyWspr. */
  function targetSpots(lat, lon, path, spots, station) {
    if (!spots) return {};
    if (path["class"] === "nvis") {
      var near = wsprNowcast(lat, lon, spots.cells || [], station).nvis;
      return near ? { target: near } : {};
    }
    var tlat = path.lat, tlon = path.lon, rt = targetSpotRadius(path.km), acc = {};
    function slot(band) { return acc[band] = acc[band] || { st: 0, here: 0, there: 0, raw: 0, snr: 0, sw: 0, src: {} }; }
    function sw(src) { return SPOT_WEIGHT[src] != null ? SPOT_WEIGHT[src] : 1; }
    (spots.links || []).forEach(function (x) {
      var ends = [[x.a, x.b], [x.b, x.a]];
      for (var i = 0; i < 2; i++) {
        var a = ends[i][0], b = ends[i][1];
        var d1 = distanceKm(lat, lon, a[0], a[1]), d2 = distanceKm(tlat, tlon, b[0], b[1]);
        if (d1 > WSPR_RADIUS_KM || d2 > rt) continue;
        var src = x.src || "wspr", w = sw(src) / (1 + Math.pow(d1 / WSPR_SCALE_KM, 2)) * targetSpotEndW(d2, rt)
          * targetSpotLenW(distanceKm(a[0], a[1], b[0], b[1]), path.km), s = slot(x.band);
        s.st += w * x.n; s.raw += x.n; s.src[src] = (s.src[src] || 0) + x.n;
        if (x.snr != null) { s.sw += w * x.n; s.snr += w * x.n * x.snr; }
        break;
      }
    });
    var silent = (spots.link_srcs || []).filter(function (x) { return TARGET_SILENT_SRCS.indexOf(x) >= 0; });
    (spots.cells || []).forEach(function (c) {
      var src = c.src || "wspr";
      if (silent.indexOf(src) < 0) return;
      var act = sw(src) * (c.act || 0), d1 = distanceKm(lat, lon, c.lat, c.lon), d2 = distanceKm(tlat, tlon, c.lat, c.lon);
      if (d1 <= WSPR_RADIUS_KM) slot(c.band).here += act / (1 + Math.pow(d1 / WSPR_SCALE_KM, 2));
      if (d2 <= rt) slot(c.band).there += act * targetSpotEndW(d2, rt);
    });
    var out = {}, any = false;
    Object.keys(acc).forEach(function (band) {
      var a = acc[band], snr = a.sw > 0 ? a.snr / a.sw : null, act = Math.min(a.here, a.there), open = a.st >= targetSpotOpenMin(path.km), obs = null, weak = false;
      if (open) { var so = spotObs(snr, station ? station.db : 0, station ? station.levels : null); obs = so[0]; open = so[1]; weak = so[2]; }
      else if (a.raw === 0 && act >= WSPR_ACTIVE_MIN) obs = 0;
      if (a.raw === 0 && obs == null) return;
      out[band] = { st: round2(a.st), act: round2(act), snr: snr == null ? null : Math.round(snr * 10) / 10, obs: obs, open: open, src: a.src };
      if (weak) out[band].weak = true;
      any = true;
    });
    return any ? { target: out } : {};
  }

  var api = {
    BANDS: BANDS, PATHS: PATHS, sunCos: sunCos, geomagLat: geomagLat, ssnFromSfi: ssnFromSfi, sfiFromSsn: sfiFromSsn,
    iono: iono, rate: rate, forecast: forecast, kpFromSeries: kpFromSeries,
    nowcast: nowcast, nowcastPaths: nowcastPaths, tecField: tecField, tecAt: tecAt, tecFof2: tecFof2, correctionAt: correctionAt, profileSlot: profileSlot, M3000_REF: M3000_REF, distanceKm: distanceKm, destination: destination,
    VOACAP_BANDS: VOACAP_BANDS, SNR_LEVELS: SNR_LEVELS, voacapAt: voacapAt, voacapHour: voacapHour, voacapPath: voacapPath, nvisExtra: nvisExtra, nvisMufExtra: nvisMufExtra, shortHop: shortHop, gyroMhz: gyroMhz, targetShortFloor: targetShortFloor, TARGET_SHORT_FLOOR_KM: TARGET_SHORT_FLOOR_KM,
    kpWithEstimate: kpWithEstimate, kpWithSolarwind: kpWithSolarwind, kpWithCme: kpWithCme, cmeWeight: cmeWeight, CME_ERR_H: CME_ERR_H, CME_MISS_H: CME_MISS_H, solarwindWeight: solarwindWeight, newellCoupling: newellCoupling,
    kpFromSolarwind: kpFromSolarwind, stormLevel: stormLevel, SW_L1_KM: SW_L1_KM, SW_RESPONSE_H: SW_RESPONSE_H, SW_MAX_AGE_H: SW_MAX_AGE_H, dlayerK: dlayerK, DLAYER_PASSES: DLAYER_PASSES, flareHaf: flareHaf, pcaCutoff: pcaCutoff, esClimate: esClimate, esProb: esProb, groundwaveField: groundwaveField, groundwaveSnr: groundwaveSnr, applyGroundwave: applyGroundwave, GW_GROUNDS: GW_GROUNDS, GW_MAX_KM: GW_MAX_KM, esObliquity: esObliquity, ES_RADIUS_KM: ES_RADIUS_KM, controlPoints: controlPoints, XRAY_MIN: XRAY_MIN, PROTON_MIN: PROTON_MIN,
    geomagLon: geomagLon, subsolarMlon: subsolarMlon, mlt: mlt, ovalA30: ovalA30, ovationAt: ovationAt, riometerFix: riometerFix, riometerApply: riometerApply,
    absorptionGeometry: absorptionGeometry, absorptionK: absorptionK, absorptionRating: absorptionRating, median: median, AZ8: AZ8,
    AURORA_KP0: AURORA_KP0, OVATION_MIN: OVATION_MIN, OVATION_DB: OVATION_DB, ABSORB_REPORT_K: ABSORB_REPORT_K,
    sunElev: sunElev, grayline: grayline, GRAYLINE_MAX_MHZ: GRAYLINE_MAX_MHZ, GRAYLINE_PATHS: GRAYLINE_PATHS,
    calibrationCell: calibrationCell, calibrationOffsets: calibrationOffsets,
    calibrationDist: calibrationDist, calibrationTargetOffsets: calibrationTargetOffsets,
    stationProfile: stationProfile, stationSteps: stationSteps, stationAt: stationAt, noiseDelta: noiseDelta, noiseValue: noiseValue, NOISE_ENVS: NOISE_ENVS, MODE_LEVELS: MODE_LEVELS, STATION_REF_W: STATION_REF_W, STATION_REF_DBI: STATION_REF_DBI,
    wsprNowcast: wsprNowcast, spotsNowcast: wsprNowcast, mergeSpots: mergeSpots, applyWspr: applyWspr, WSPR_RADIUS_KM: WSPR_RADIUS_KM,
    bearing: bearing, targetPath: targetPath, targetCorners: targetCorners, voacapTarget: voacapTarget,
    nowcastTarget: nowcastTarget, addTarget: addTarget, TARGET_NVIS_KM: TARGET_NVIS_KM,
    targetBlend: targetBlend, targetBlendMain: targetBlendMain, targetEsFade: targetEsFade, targetAsClass: targetAsClass, blendTarget: blendTarget, TARGET_BLEND_KM: TARGET_BLEND_KM,
    targetSpots: targetSpots, targetSpotRadius: targetSpotRadius, targetSpotEndW: targetSpotEndW,
    CONF_LEADS: CONF_LEADS, confidencePrior: confidencePrior, confidenceDist: confidenceDist, applyConfidence: applyConfidence, recalPct: recalPct
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.RadiovaerModel = api;
})(this);
