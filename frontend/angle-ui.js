/* Radiovær: skjemaet for utstrålingsvinkel. Regningen ligger i angle.js, som også
 * API-et (api/v1/angle.php) speiler. Sted, romvær og ionosonder hentes fra app.js. */
(function () {
  "use strict";
  var A = window.RadiovaerAngle;
  var STATUS = { ok: "Går", screened: "Stoppes av lavere lag", penetrates: "Går gjennom (over MUF)" };

  function $(id) { return document.getElementById(id); }
  function app() { return (window.RadiovaerApp && window.RadiovaerApp.state) || {}; }
  function num(v) { var x = parseFloat(String(v).replace(",", ".")); return isNaN(x) ? null : x; }
  function nb(x, d) { return x == null ? "–" : (+x).toFixed(d == null ? 1 : d).replace(".", ","); }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function tz() { return (app().place && app().place.tz) || "Europe/Oslo"; }
  function hourLabel(t) {
    try { return new Intl.DateTimeFormat("nb-NO", { timeZone: tz(), weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date(t)); }
    catch (e) { return new Date(t).toISOString().slice(11, 16) + " UTC"; }
  }
  function modeName(m) { return m.hops + " hopp via " + m.layer; }

  function fillTimes() {
    var sel = $("angTime"), keep = sel.value, now = Date.now(), base = Math.ceil(now / 3600e3) * 3600e3;
    var opts = ['<option value="now">Nå</option>'];
    for (var i = 0; i < 24; i++) opts.push('<option value="' + (base + i * 3600e3) + '">' + esc(hourLabel(base + i * 3600e3)) + "</option>");
    sel.innerHTML = opts.join("");
    if (keep && sel.querySelector('option[value="' + keep + '"]')) sel.value = keep;
  }

  function run() {
    var out = $("angOut"), km = num($("angKm").value), mhz = num($("angMhz").value), az = num($("angAz").value);
    if (km == null || km < 10 || km > 20000) { out.innerHTML = '<p class="src warn">Skriv inn en avstand mellom 10 og 20 000 km.</p>'; return; }
    if (mhz == null || mhz < 0.5 || mhz > 60) { out.innerHTML = '<p class="src warn">Skriv inn en frekvens mellom 0,5 og 60 MHz.</p>'; return; }
    var s = app(), p = s.place || { name: "Oslo", lat: 59.91, lon: 10.75 }, now = Date.now(), tv = $("angTime").value;
    var r = A.takeoff({
      lat: p.lat, lon: p.lon, az: az, km: km, mhz: mhz, t: tv === "now" ? now : +tv, now: now,
      live: s.live || { sfi: 140, kp_now: 2, kp_series: [] }, stations: s.ionosondes && s.ionosondes.stations
    });
    out.innerHTML = render(r, p, az);
  }

  function render(r, p, az) {
    var b = r.best, html = "";
    if (b) {
      html += '<div class="ang-best"><span class="ang-deg">' + nb(b.elevation) + "°</span><span>" + esc(modeName(b)) +
        "</span></div><p>Signalet reflekteres i virtuell høyde " + b.virtual_height + " km. Den reelle høyden der det snur, er " +
        b.real_height + " km, og en enkel trekant opp dit ville gitt " + nb(b.elevation_real_height) + "°. MUF for denne veien er " +
        nb(b.muf, 2) + " MHz.</p>";
    } else {
      var top = r.modes.reduce(function (a, m) { return !a || m.muf > a.muf ? m : a; }, null);
      html += '<p class="src warn">Ingen lag reflekterer ' + nb(r.mhz, 3) + " MHz på " + Math.round(r.km) + " km nå. " +
        (top ? "Høyeste MUF er " + nb(top.muf, 2) + " MHz (" + esc(modeName(top)) + "), så prøv en lavere frekvens." : "") + "</p>";
    }
    if (r.absorption > 0.15 && r.mhz < 5) html += '<p class="src warn">Sola står opp over refleksjonspunktet, og D-laget demper ' + nb(r.mhz, 3) + " MHz kraftig. Vinkelen stemmer, men signalet blir svakt.</p>";
    html += '<div class="scroll"><table class="raw ang"><thead><tr><th>Vei</th><th>Vinkel</th><th>Virtuell høyde</th><th>Reell høyde</th><th>Vinkel fra reell høyde</th><th>MUF</th><th>Status</th></tr></thead><tbody>' +
      r.modes.map(function (m) {
        var go = m.status !== "penetrates";
        return '<tr' + (b && m.layer === b.layer && m.hops === b.hops ? ' class="ang-pick"' : "") + '><th scope="row">' + esc(modeName(m)) + "</th><td>" +
          (go ? nb(m.elevation) + "°" : "–") + "</td><td>" + (go ? m.virtual_height + " km" : "–") + "</td><td>" + (go ? m.real_height + " km" : "–") +
          "</td><td>" + (go ? nb(m.elevation_real_height) + "°" : "–") + "</td><td>" + nb(m.muf, 2) + " MHz</td><td>" +
          esc(m.status === "screened" ? "Stoppes av " + m.screened_by + "-laget" : STATUS[m.status]) + "</td></tr>";
      }).join("") + "</tbody></table></div>";
    var lay = r.layers.map(function (l) { return l.name + " " + nb(l.fo, 2) + " MHz, topp " + l.hm + " km"; }).join(" · ");
    html += '<p class="src">Lag over ' + (az != null ? "midtpunktet (" + nb(r.reflection_point.lat, 1) + ", " + nb(r.reflection_point.lon, 1) + ")" : esc(p.name)) +
      " " + esc(hourLabel(Date.parse(r.time))) + ": " + lay + "." +
      (r.ionosondes.length ? " foF2 justert mot ionosonder (" + r.ionosondes.join(", ") + ")" + (r.hmf2_measured ? ", F2-toppen målt." : ".") : " Ingen ferske ionosonder i nærheten, så foF2 og høyden er modellverdier.") +
      ' Samme utregning i API-et: <a href="api/v1/angle.php?km=' + encodeURIComponent(r.km) + "&amp;mhz=" + encodeURIComponent(r.mhz) +
      "&amp;lat=" + p.lat.toFixed(2) + "&amp;lon=" + p.lon.toFixed(2) + (az != null ? "&amp;az=" + az : "") + '">angle.php</a>.</p>';
    return html;
  }

  function init() {
    if (!A || !$("angForm")) return;
    fillTimes();
    $("angForm").addEventListener("submit", function (e) { e.preventDefault(); run(); });
    ["angKm", "angMhz", "angAz", "angTime"].forEach(function (id) { $(id).addEventListener("change", run); });
    document.addEventListener("radiovaer:data", function () { fillTimes(); run(); });
    run();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
