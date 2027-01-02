<?php
/* Ionosfæremodellen for Radiovær i PHP.
 * Speiler backend/radiovaer/model.py (og frontend/model.js) linje for linje;
 * backend/tests/test_php_parity.py sjekker at de gir samme svar.
 * Tider er Unix-sekunder (UTC).
 */
declare(strict_types=1);

namespace Radiovaer;

const RAD = M_PI / 180;

const BANDS = [
    ['name' => '6m', 'mhz' => 50.2], ['name' => '10m', 'mhz' => 28.5], ['name' => '12m', 'mhz' => 24.93],
    ['name' => '15m', 'mhz' => 21.2], ['name' => '17m', 'mhz' => 18.1], ['name' => '20m', 'mhz' => 14.2],
    ['name' => '30m', 'mhz' => 10.12], ['name' => '40m', 'mhz' => 7.1], ['name' => '60m', 'mhz' => 5.36],
    ['name' => '80m', 'mhz' => 3.65], ['name' => '160m', 'mhz' => 1.85],
];
const PATHS = [
    ['id' => 'nvis', 'name' => 'Nær (0–400 km)', 'm' => 1.05, 'luf_base' => 1.2, 'luf_day' => 2.5],
    ['id' => 'eu', 'name' => 'Europa (500–2500 km)', 'm' => 2.7, 'luf_base' => 1.5, 'luf_day' => 4.5],
    ['id' => 'dx', 'name' => 'DX (3000+ km)', 'm' => 3.2, 'luf_base' => 1.6, 'luf_day' => 6.0],
];
const J2000 = 946728000; // 2000-01-01 12:00 UTC

function clamp(float $x, float $lo, float $hi): float { return max($lo, min($hi, $x)); }
function round2(float $x): float { return round($x, 2); }

/** Cosinus til solens senitvinkel. */
function sun_cos(float $lat, float $lon, float $t): float
{
    $d = ($t - J2000) / 86400;
    $g = (357.529 + 0.98560028 * $d) * RAD;
    $q = 280.459 + 0.98564736 * $d;
    $lam = ($q + 1.915 * sin($g) + 0.020 * sin(2 * $g)) * RAD;
    $eps = (23.439 - 0.00000036 * $d) * RAD;
    $dec = asin(sin($eps) * sin($lam));
    $ra = atan2(cos($eps) * sin($lam), cos($lam));
    $gmst = fmod(fmod(18.697374558 + 24.06570982441908 * $d, 24) + 24, 24);
    $h = $gmst * 15 * RAD + $lon * RAD - $ra;
    return sin($lat * RAD) * sin($dec) + cos($lat * RAD) * cos($dec) * cos($h);
}

function geomag_lat(float $lat, float $lon): float
{
    $pl = 80.7 * RAD; $pn = -72.7 * RAD;
    $s = sin($lat * RAD) * sin($pl) + cos($lat * RAD) * cos($pl) * cos($lon * RAD - $pn);
    return asin(clamp($s, -1, 1)) / RAD;
}

function ssn_from_sfi(float $sfi): float
{
    $a = 0.00089; $b = 0.728; $c = 63.7 - $sfi;
    return max(0.0, (-$b + sqrt(max(0.0, $b * $b - 4 * $a * $c))) / (2 * $a));
}

function sfi_from_ssn(float $r): float { return 63.7 + 0.728 * $r + 0.00089 * $r * $r; }

function iono(float $lat, float $lon, float $t, float $sfi, float $kp): array
{
    $r = ssn_from_sfi($sfi);
    $gm = abs(geomag_lat($lat, $lon));
    $num = $den = 0.0;
    for ($k = 0; $k < 9; $k++) {
        $w = exp(-$k * 0.5 / 1.5);
        $num += $w * max(0.0, sun_cos($lat, $lon, $t - $k * 1800));
        $den += $w;
    }
    $daylight = $num / $den;
    $day = 5.0 + 0.043 * $r;
    $night = 2.3 + 0.012 * $r;
    $doy = (int)gmdate('z', (int)floor($t)) + 1;
    $winter = -cos(2 * M_PI * ($doy - 172) / 365.25) * ($lat >= 0 ? 1 : -1);
    if (abs($lat) > 25) {
        $day *= 1 + 0.12 * $winter * min(1.0, $r / 120);
        $night *= 1 - 0.08 * $winter;
    }
    $latFactor = 1 + 0.25 * exp(-((($gm - 15) / 12) ** 2)) - 0.3 * clamp(($gm - 55) / 35, 0, 1);
    $fof2 = ($night + ($day - $night) * min(1.0, $daylight / 0.5) ** 0.3) * $latFactor;
    $fof2 *= 1 - 0.045 * max(0.0, $kp - 3) * (0.4 + $gm / 90);
    $c0 = sun_cos($lat, $lon, $t);
    $absorption = max(0.0, $c0) ** 0.75 * (1 + 0.0037 * $r) / 1.37;
    return ['fof2' => $fof2, 'absorption' => $absorption, 'sun_cos' => $c0, 'ssn' => $r];
}

function path_freqs(array $io, array $p): array
{
    return [$io['fof2'] * $p['m'], $p['luf_base'] + $p['luf_day'] * $io['absorption']];
}

function rate(float $f, float $muf, float $luf): int
{
    $s = min(log($f / $luf), log($muf / $f));
    if ($s < 0) return 0;
    if ($s < 0.12) return 1;
    if ($s < 0.35) return 2;
    return 3;
}

function parse_time(string $s): float
{
    // Samme tidspunkter tolkes tusenvis av ganger per prognose (Es-celler, steg), så svaret huskes.
    static $seen = [];
    if (isset($seen[$s])) return $seen[$s];
    $k = $s;
    if (!preg_match('/(Z|[+-]\d\d:\d\d)$/', $s)) $s .= 'Z';
    if (count($seen) > 20000) $seen = [];
    return $seen[$k] = (float)(new \DateTimeImmutable($s))->getTimestamp();
}

function iso(float $t): string { return gmdate('Y-m-d\TH:i:s\Z', (int)round($t)); }

// ---------- Sporadisk E (som es_climate, es_prob og apply_es i model.py) ----------
const ES_MIN_MHZ = 7.0;   // 40 m og opp (se model.py)
const ES_CELL_MIN_MHZ = 18.0;
const ES_HEIGHT_KM = 105.0;
const EARTH_KM = 6371.0;
const ES_SEASON = [0.15, 0.08, 0.05, 0.15, 0.6, 1.0, 0.9, 0.5, 0.15, 0.05, 0.05, 0.2];
const ES_DAY_PEAKS = [[11.0, 4.0, 1.0], [19.0, 2.5, 0.8]];
const ES_NIGHT = 0.15;
const ES_PEAK_P = 0.6;
const ES_REF_MHZ = 28.0;
const ES_FREQ_EXP = 1.2;
const ES_EU_KM = 2 * 650.0;
const ES_TAIL_FOES = 10.5;
const ES_TAIL_SCALE = 1.5;
const ES_RADIUS_KM = 500.0;
const ES_TAU_H = 1.5;
const ES_SEEN_P = [0.6, 0.9];
const ES_SEEN_FULL = 4;
const ES_UPBAND = 0.3;
const ES_UPBAND_MAX = 2.0;
const ES_SONDE_KM = 400.0;
const ES_SONDE_P = 0.85;
const ES_SONDE_NEAR = [0.8, 0.4];
const ES_SONDE_MISS = 0.7;
const ES_RATING_P = [0.25, 0.6];
// Myke kanter (se model.py): radius, bånd over cellen og foEs mot båndet teller gradvis.
const ES_EDGE = [0.5, 1.5];
const ES_UPBAND_W = [[1.0, 1.0], [1.1, ES_UPBAND], [0.9 * ES_UPBAND_MAX, ES_UPBAND], [1.1 * ES_UPBAND_MAX, 0.0]];
const ES_SONDE_PQ = [[0.7, 0.0], [ES_SONDE_NEAR[0], ES_SONDE_NEAR[1]], [1.0, ES_SONDE_P]];
const ES_SONDE_MISS_Q = [[0.7, 1.0], [ES_SONDE_NEAR[0], 0.0]];

function es_climate(float $lat, float $lon, float $t, float $f, float $km = ES_EU_KM): float
{
    if ($f < ES_MIN_MHZ) return 0.0;
    $mo = (int)gmdate('n', (int)floor($t)) - 1;
    $m = $lat >= 0 ? $mo : ($mo + 6) % 12;
    $hour = (int)gmdate('G', (int)floor($t)) + (int)gmdate('i', (int)floor($t)) / 60;
    $h = fmod(fmod($hour + $lon / 15, 24) + 24, 24);
    $day = 0.0;
    foreach (ES_DAY_PEAKS as [$c, $w, $a]) {
        $x = fmod(fmod($h - $c + 12, 24) + 24, 24) - 12;
        $day = max($day, $a * exp(-(($x / $w) ** 2)));
    }
    $d = ES_NIGHT + (1 - ES_NIGHT) * $day;
    $al = abs($lat);
    $latF = $al < 25 ? 0.6 : ($al <= 60 ? 1.0 : max(0.2, 1 - ($al - 60) / 15));
    $fo = $f / es_obliquity($km);
    $foRef = ES_REF_MHZ / es_obliquity(ES_EU_KM);
    $pmax = min(ES_PEAK_P, ES_PEAK_P * ($foRef / $fo) ** ES_FREQ_EXP);
    $pmax *= exp(-max(0.0, $fo - ES_TAIL_FOES) / ES_TAIL_SCALE);
    return $pmax * ES_SEASON[$m] * $d * $latF;
}

function es_obliquity(float $km): float
{
    $th = $km / (2 * EARTH_KM);
    $x = EARTH_KM * sin($th);
    $y = ES_HEIGHT_KM + EARTH_KM * (1 - cos($th));
    return hypot($x, $y) / $y;
}

/** Lineært i tabellen [[x, y], ...], flatt utenfor endene (som es_interp i model.py). */
function es_interp(array $table, float $x): float
{
    if ($x <= $table[0][0]) return (float)$table[0][1];
    for ($i = 1; $i < count($table); $i++) {
        [$x0, $y0] = $table[$i - 1]; [$x1, $y1] = $table[$i];
        if ($x <= $x1) return $y0 + ($y1 - $y0) * ($x - $x0) / ($x1 - $x0);
    }
    return (float)$table[count($table) - 1][1];
}

/** Vekten 0–1 for en måling innenfor radiusen $r (som es_near_w i model.py). */
function es_near_w(array $pts, float $lat, float $lon, float $r): float
{
    $lo = ES_EDGE[0] * $r; $hi = ES_EDGE[1] * $r;
    $d = INF;
    $dLat = $hi / 111.0;   // raskt: punkter mer enn $hi km nord eller sør teller ikke
    foreach ($pts as [$a, $b]) if (abs($a - $lat) <= $dLat) $d = min($d, distance_km($a, $b, $lat, $lon));
    return clamp(($hi - $d) / ($hi - $lo), 0.0, 1.0);
}

/** Sannsynligheten for Es-åpning på $f; se es_prob i model.py. */
function es_prob(array $pts, float $t, float $f, float $km, float $clim, ?array $cells, ?array $sondes): float
{
    if ($f < ES_MIN_MHZ) return 0.0;
    $best = $clim; $miss = 0.0;
    $sec = es_obliquity($km);
    $fEu = $f * es_obliquity(ES_EU_KM) / $sec;
    foreach ($cells ?? [] as $c) {
        if ($c['mhz'] < ES_CELL_MIN_MHZ - 0.5) continue;
        $w = exp(-max(0.0, ($t - parse_time($c['time'])) / 3600) / ES_TAU_H);
        if ($w < 0.05) continue;
        $s = ES_SEEN_P[0] + (ES_SEEN_P[1] - ES_SEEN_P[0]) * min(1.0, ($c['n'] - 1) / (ES_SEEN_FULL - 1));
        $s *= es_interp(ES_UPBAND_W, $fEu / $c['mhz']);
        if ($s <= $clim) continue;
        $wd = es_near_w($pts, (float)$c['lat'], (float)$c['lon'], ES_RADIUS_KM);
        $best = max($best, $clim + ($s - $clim) * $w * $wd);
    }
    foreach ($sondes ?? [] as $s) {
        if (!isset($s['foes'])) continue;
        $w = exp(-max(0.0, ($t - parse_time($s['time'])) / 3600) / ES_TAU_H);
        if ($w < 0.05) continue;
        $wd = es_near_w($pts, (float)$s['lat'], (float)$s['lon'], ES_SONDE_KM);
        if ($wd <= 0) continue;
        $q = $s['foes'] * $sec / $f;
        $best = max($best, $clim + max(0.0, es_interp(ES_SONDE_PQ, $q) - $clim) * $w * $wd);
        $miss = max($miss, ES_SONDE_MISS * es_interp(ES_SONDE_MISS_Q, $q) * $w * $wd);
    }
    return $best > $clim ? $best : $clim * (1 - $miss);
}

function es_rating(float $p): int { return $p >= ES_RATING_P[1] ? 2 : ($p >= ES_RATING_P[0] ? 1 : 0); }

/** Es-cellene som kan telle for punktene $pts (es_near_w > 0); de andre endrer ikke es_prob. Huskes per punkter. */
function es_cells_near(array $pts, ?array $cells): ?array
{
    static $memo = [];
    if (!$cells) return $cells;
    $key = md5(serialize($pts)) . ':' . count($cells) . ':' . md5(serialize([$cells[0], end($cells)]));
    if (!isset($memo[$key])) {
        if (count($memo) > 500) $memo = [];
        $memo[$key] = array_values(array_filter($cells, fn($c) => es_near_w($pts, (float)$c['lat'], (float)$c['lon'], ES_RADIUS_KM) > 0));
    }
    return $memo[$key];
}

function apply_es(array $pd, array $pts, float $t, float $km, array $at, array $ev, float $scale = 1.0): array
{
    // Bare cellene nær punktene (samme svar, men langt raskere med tusenvis av celler fra spottene).
    if (!empty($ev['es'])) $ev['es'] = es_cells_near($pts, $ev['es']);
    foreach (BANDS as $b) {
        if ($b['mhz'] < ES_MIN_MHZ) continue;
        $clim = es_climate($at[0], $at[1], $t, $b['mhz'], $km);
        $p = $scale * es_prob($pts, $t, $b['mhz'], $km, $clim, $ev['es'] ?? null, $ev['es_sondes'] ?? null);
        if ($b['mhz'] < $pd['luf']) $p = 0.0;
        $old = $pd['bands'][$b['name']];
        $r = es_rating($p);
        if ($r > $old['rating']) {
            // Med sporing (bare PHP-API-et): hvor mange trinn Es hevet båndet, så lib/reliability.php regner
            // sjansen via F2 med ratingen før og legger Es-sjansen (es_p) til som en egen vei.
            if (isset($pd['trace'])) $pd['trace']['es'][$b['name']] = $r - (int)$old['rating'];
            $old = ['rating' => $r, 'es' => (int)$old['rating'] === 0 || $b['mhz'] > $pd['muf']];
        }
        $old['es_p'] = (int)floor($p * 100 + 0.5);
        $pd['bands'][$b['name']] = $old;
    }
    return $pd;
}

// ---------- Justering mot målte ionosonder ----------
const NOWCAST_MAX_KM = 2000.0;
const NOWCAST_MAX_AGE_H = 3.0;
const NOWCAST_TAU_H = 6.0;
const AZ8 = [0, 45, 90, 135, 180, 225, 270, 315];
const CONTROL_POINTS = ['nvis' => [[0.0, [0]]], 'eu' => [[650.0, AZ8]], 'dx' => [[1625.0, AZ8], [4875.0, AZ8]]];
const NOWCAST_PRIOR = 0.3;
const ANCHORED_PATHS = ['nvis'];
const ANCHOR_LIMITS = [0.5, 1.5];
const ANCHOR_CLOSED_MIN = 0.5;
// Kort hold går over MUF (X-bølgen, lav natt-foF2): [ekstra, σ] i MHz per bånd (som NVIS_MUF_EXTRA i model.py).
const NVIS_MUF_EXTRA = ['160m' => [1.15, 0.45], '80m' => [1.15, 0.45], '60m' => [0.6, 0.6], '40m' => [1.5, 0.8]];
const NVIS_MUF_EXTRA_DEFAULT = [0.45, 0.35];

// Båndene der serveren lærer [ekstra, σ] per soltidsblokk (calibration.json "muf", lib/calib_muf.php).
const NVIS_MUF_BANDS = ['160m', '80m', '60m', '40m', '30m'];

/** [ekstra MHz over MUF, σ i MHz] for kort hold på båndet; $mx er fra nvis_muf_extra (lært). */
function nvis_extra(string $band, ?array $mx = null): array
{
    return $mx[$band] ?? NVIS_MUF_EXTRA[$band] ?? NVIS_MUF_EXTRA_DEFAULT;
}

/** [bånd => [ekstra, σ]] for kort hold, interpolert i soltid mellom blokkene (se nvis_muf_extra i model.py). */
function nvis_muf_extra(?array $cal, float $lon, float $t): array
{
    $learned = $cal['muf']['bands'] ?? [];
    $nb = intdiv(24, CALIB_BLOCK_H);
    $solar = fmod(fmod((int)gmdate('G', (int)$t) + (int)gmdate('i', (int)$t) / 60 + $lon / 15, 24) + 24, 24);
    $u = $solar / CALIB_BLOCK_H - 0.5;
    $i0 = (int)floor($u);
    $w = $u - $i0;
    $i1 = (($i0 + 1) % $nb + $nb) % $nb;
    $i0 = ($i0 % $nb + $nb) % $nb;
    $out = [];
    foreach (NVIS_MUF_BANDS as $band) {
        $lb = $learned[$band] ?? null;
        if ($lb && count($lb['extra'] ?? []) === $nb && count($lb['sigma'] ?? []) === $nb) {
            $out[$band] = [(1 - $w) * $lb['extra'][$i0] + $w * $lb['extra'][$i1],
                (1 - $w) * $lb['sigma'][$i0] + $w * $lb['sigma'][$i1]];
        } else {
            $out[$band] = NVIS_MUF_EXTRA[$band] ?? NVIS_MUF_EXTRA_DEFAULT;
        }
    }
    return $out;
}

// MUF for ett bestemt kort hopp (mål under 400 km, angle.php): nær-avstandens MUF gjelder et hopp på
// rundt 190 km (M = 1,05) for den ordinære bølgen. For strekningen regnes foF2 om til hoppets lengde
// med sekantloven (speilhøyde SHORT_HOP_H_KM) og den ekstraordinære bølgen (X), som reflekteres
// fH/2 høyere, legges til. Grensen prosenten regner med (MUF + lært ekstra) endres ikke: ekstraen
// blir det som er igjen over den nye MUF-en (se short_hop i model.py).
const SHORT_HOP_H_KM = 300.0;
const SHORT_HOP_FH_H_KM = 300.0;

/** Gyrofrekvensen fH i MHz i F-laget (dipolfelt) ved geomagnetisk breddegrad $gm. */
function gyro_mhz(float $gm): float
{
    $b = 0.312 * (EARTH_KM / (EARTH_KM + SHORT_HOP_FH_H_KM)) ** 3 * sqrt(1 + 3 * sin($gm * RAD) ** 2);
    return 2.8 * $b;
}

/** Sekantfaktoren for et hopp på $km km med speilhøyde SHORT_HOP_H_KM. */
function short_hop_sec(float $km): float
{
    return sqrt(1 + ($km / (2 * SHORT_HOP_H_KM)) ** 2);
}

/** MUF for kort hold over $km km fra nær-avstandens $pd (muf, muf_extra), med reflekspunktet ved
 * geomagnetisk breddegrad $gm: ['muf' (X-bølgen), 'muf_o' (O-bølgen), 'muf_extra' (per bånd)]. */
function short_hop(array $pd, float $km, float $gm): array
{
    $muf = (float)$pd['muf'];
    $fo = $muf / PATHS[0]['m'];
    $hh = gyro_mhz($gm) / 2;
    $sec = short_hop_sec($km);
    $mufO = $fo * $sec;
    $mufX = (sqrt($fo * $fo + $hh * $hh) + $hh) * $sec;
    $mx = $pd['muf_extra'] ?? null;
    $extra = [];
    foreach (BANDS as $b) {
        [$e, $s] = nvis_extra($b['name'], $mx);
        $extra[$b['name']] = [round2(max(0.0, $muf + $e - $mufX)), round2($s)];
    }
    return ['muf' => round2($mufX), 'muf_o' => round2($mufO), 'muf_extra' => $extra];
}

// Gulv for MUF mot et mål på Europa-avstanden: et kort hopp på samme lengde fra nær-avstanden
// (som target_short_floor i model.py).
const TARGET_SHORT_FLOOR_KM = [500.0, 1300.0];

/** [MUF for et kort hopp på stiens lengde (høyst TARGET_SHORT_FLOOR_KM[0]), km] fra nær-avstanden $nv, eller null. */
function target_short_floor(array $path, ?array $nv): ?array
{
    if (!$nv || $path['class'] !== 'eu' || $path['hops'] !== 1 || !isset($nv['muf'])) return null;
    $km = (float)$path['km'];
    if ($km >= TARGET_SHORT_FLOOR_KM[1]) return null;
    $mid = $path['hop_points'][0];
    return [(float)short_hop($nv, min($km, TARGET_SHORT_FLOOR_KM[0]), geomag_lat((float)$mid[0], (float)$mid[1]))['muf'], $km];
}

/** Europa-MUF $muf løftet til gulvet fra target_short_floor (aldri senket). */
function short_floor_muf(float $muf, ?array $floor): float
{
    if ($floor === null || $muf <= 0) return $muf;
    [$sh, $km] = $floor;
    [$a, $b] = TARGET_SHORT_FLOOR_KM;
    $u = clamp(($km - $a) / ($b - $a), 0.0, 1.0);
    $mEnd = $muf * interp_table(TARGET_M, $b) / interp_table(TARGET_M, $km);
    return max($muf, exp((1 - $u) * log($sh) + $u * log($mEnd)));
}

function distance_km(float $lat1, float $lon1, float $lat2, float $lon2): float
{
    $p1 = $lat1 * RAD; $p2 = $lat2 * RAD;
    $a = sin(($p2 - $p1) / 2) ** 2 + cos($p1) * cos($p2) * sin(($lon2 - $lon1) * RAD / 2) ** 2;
    return 2 * 6371.0 * asin(sqrt(clamp($a, 0, 1)));
}

function destination(float $lat, float $lon, float $az, float $km): array
{
    $d = $km / 6371.0; $p1 = $lat * RAD; $l1 = $lon * RAD; $a = $az * RAD;
    $p2 = asin(sin($p1) * cos($d) + cos($p1) * sin($d) * cos($a));
    $l2 = $l1 + atan2(sin($a) * sin($d) * cos($p1), cos($d) - sin($p1) * sin($p2));
    return [$p2 / RAD, fmod(fmod($l2 / RAD + 540, 360) + 360, 360) - 180];
}

function control_points(float $lat, float $lon, string $pid): array
{
    $pts = [];
    foreach (CONTROL_POINTS[$pid] as [$km, $azs]) {
        if ($km == 0) { $pts[] = [$lat, $lon]; continue; }
        foreach ($azs as $az) $pts[] = destination($lat, $lon, $az, $km);
    }
    return $pts;
}

// MUF(3000), døgnprofil og overgangen mellom dem; som i model.py.
const M3000_REF = 3.2;
const NOWCAST_KIND = ['nvis' => 'f', 'eu' => 'fu', 'dx' => 'u'];
const PROFILE_SLOTS = 48;
const PROFILE_TAU_H = 3.0;

function log_limits(): array { return [log(0.5), log(1.8)]; }

function station_ratio(array $st, float $modelled, string $kind): float
{
    $f = log($st['fof2'] / $modelled);
    if ($kind === 'f' || empty($st['mufd'])) return $f;
    $u = log($st['mufd'] / ($modelled * M3000_REF));
    return $kind === 'u' ? $u : ($f + $u) / 2;
}

function profile_slot(float $t): int
{
    return intdiv((int)gmdate('G', (int)$t) * 60 + (int)gmdate('i', (int)$t) + 15, 30) % PROFILE_SLOTS;
}

function nowcast(float $lat, float $lon, float $now, array $stations, float $sfi, callable $kpAt,
                 ?array $points = null, float $prior = 0.0, string $kind = 'f', ?array $tec = null): array
{
    $points = $points ?: [[$lat, $lon]];
    $num = $den = 0.0;
    $pnum = array_fill(0, PROFILE_SLOTS, 0.0);
    $pden = array_fill(0, PROFILE_SLOTS, 0.0);
    $used = [];
    foreach ($stations as $st) {
        $dists = array_map(fn($p) => distance_km($p[0], $p[1], $st['lat'], $st['lon']), $points);
        $dmin = min($dists);
        if ($dmin > NOWCAST_MAX_KM) continue;
        $ws = 0.0;
        foreach ($dists as $d) if ($d <= NOWCAST_MAX_KM) $ws += 1 / (1 + ($d / 500) ** 2);
        $prof = $st['profile'][$kind === 'u' ? 'u' : 'f'] ?? null;
        $profF = $st['profile']['f'] ?? null;
        if ($prof) {
            for ($k = 0; $k < PROFILE_SLOTS; $k++) {
                $v = $prof[$k];
                if ($kind === 'fu' && $v !== null && $profF && $profF[$k] !== null) $v = ($v + $profF[$k]) / 2;
                elseif ($kind !== 'f' && $v === null && $profF) $v = $profF[$k];
                if ($v === null) continue;
                $pnum[$k] += $ws * $v;
                $pden[$k] += $ws;
            }
        }
        $t = parse_time($st['time']);
        $ageH = ($now - $t) / 3600;
        if (!isset($st['fof2']) || !($ageH >= -0.25 && $ageH <= NOWCAST_MAX_AGE_H)) continue;
        $modelled = iono($st['lat'], $st['lon'], $t, $sfi, $kpAt($t))['fof2'];
        $q = (($st['cs'] ?? 50) / 100) * exp(-max(0.0, $ageH) / 2);
        $num += $q * $ws * station_ratio($st, $modelled, $kind);
        $den += $q * $ws;
        $used[$st['code']] = ['code' => $st['code'], 'name' => $st['name'], 'km' => (int)round($dmin),
            'fof2' => $st['fof2'], 'model' => round2($modelled), 'time' => $st['time']];
    }
    // foF2 fra TEC-kartet i hvert punkt, som en ionosonde rett under punktet (se tec_field).
    $tecUsed = null;
    if ($tec) {
        $tAge = ($now - $tec['t']) / 3600;
        if ($tAge >= -0.25 && $tAge <= TEC_MAX_AGE_H) {
            $q = TEC_WEIGHT * exp(-max(0.0, $tAge) / 2);
            $vals = [];
            foreach ($points as $p) {
                $v = tec_log_ratio($tec, $p[0], $p[1], $sfi, $kpAt);
                if ($v === null) continue;
                $num += $q * $v;
                $den += $q;
                $vals[] = $v;
            }
            if ($vals) $tecUsed = ['time' => $tec['time'], 'points' => count($vals),
                'factor' => round(exp(array_sum($vals) / count($vals)), 3)];
        }
    }
    $profile = null;
    if (max($pden) > 0) {
        $profile = [];
        for ($k = 0; $k < PROFILE_SLOTS; $k++) {
            $profile[] = $pden[$k] > 0 ? round(clamp($pnum[$k] / ($pden[$k] + $prior), ...log_limits()), 3) : null;
        }
    }
    if ($den == 0) return ['factor' => 1.0, 'stations' => [], 'profile' => $profile, 'tec' => null];
    $used = array_values($used);
    usort($used, fn($a, $b) => $a['km'] <=> $b['km']);
    return ['factor' => round(clamp(exp($num / ($den + $prior)), 0.5, 1.8), 3), 'stations' => $used, 'profile' => $profile,
        'tec' => $tecUsed];
}

function nowcast_paths(float $lat, float $lon, float $now, array $stations, float $sfi, callable $kpAt,
                       ?array $tec = null): array
{
    $out = [];
    foreach (array_keys(CONTROL_POINTS) as $pid) {
        $out[$pid] = nowcast($lat, $lon, $now, $stations, $sfi, $kpAt, control_points($lat, $lon, $pid),
            $pid === 'nvis' ? 0.0 : NOWCAST_PRIOR, NOWCAST_KIND[$pid], $tec);
    }
    return $out;
}

// ---------- foF2 fra GNSS-TEC mellom ionosondene (som tec_field og tec_fof2 i model.py) ----------
const TEC_K0 = 3.0;
const TEC_MIN = 1.0;
const TEC_MAX_AGE_H = 2.0;
const TEC_WEIGHT = 1.0;
const TEC_CAL_KM = 1000.0;
const TEC_CAL_MAX_KM = 3000.0;
const TEC_CAL_PRIOR = 0.5;
const TEC_CAL_MAX_DT_H = 1.0;

function tec_bracket(array $xs, float $x): ?array
{
    $n = count($xs);
    if ($x < $xs[0] || $x > $xs[$n - 1]) return null;
    for ($i = 0; $i < $n - 1; $i++) if ($x <= $xs[$i + 1]) return [$i, $i + 1, ($x - $xs[$i]) / ($xs[$i + 1] - $xs[$i])];
    return [$n - 1, $n - 1, 0.0];
}

function tec_at(array $grid, float $lat, float $lon): ?float
{
    $lats = $grid['lats']; $lons = $grid['lons']; $vals = $grid['tec'];
    $nl = count($lons);
    $bl = count($lats) > 1 ? tec_bracket($lats, $lat) : null;
    if ($bl === null) return null;
    $x = fmod(fmod($lon - $lons[0], 360) + 360, 360) + $lons[0];
    if ($x > $lons[$nl - 1]) {
        $span = $lons[0] + 360 - $lons[$nl - 1];
        if ($span > 2 * ($lons[1] - $lons[0])) return null;
        [$j0, $j1, $fx] = [$nl - 1, 0, ($x - $lons[$nl - 1]) / $span];
    } else {
        $b = tec_bracket($lons, $x);
        if ($b === null) return null;
        [$j0, $j1, $fx] = $b;
    }
    [$i0, $i1, $fy] = $bl;
    $c = [$vals[$i0][$j0], $vals[$i0][$j1], $vals[$i1][$j0], $vals[$i1][$j1]];
    foreach ($c as $v) if ($v === null) return null;
    $a = $c[0] + ($c[1] - $c[0]) * $fx;
    $b2 = $c[2] + ($c[3] - $c[2]) * $fx;
    return $a + ($b2 - $a) * $fy;
}

/** TEC-kartet klart til bruk: tidspunkt og kalibreringen mot ionosondene; se tec_field i model.py. */
function tec_field(?array $grid, array $stations): ?array
{
    if (!$grid || empty($grid['tec'])) return null;
    $t = parse_time($grid['time']);
    $cal = [];
    foreach ($stations as $st) {
        if (!isset($st['fof2']) || !empty($st['tec']) || empty($st['time'])) continue;
        $dt = abs(parse_time($st['time']) - $t) / 3600;
        $v = tec_at($grid, (float)$st['lat'], (float)$st['lon']);
        if ($dt > TEC_CAL_MAX_DT_H || $v === null || $v < TEC_MIN) continue;
        $cal[] = [(float)$st['lat'], (float)$st['lon'], log($st['fof2'] / sqrt(TEC_K0 * $v))];
    }
    return ['time' => $grid['time'], 't' => $t, 'grid' => $grid, 'cal' => $cal];
}

function tec_fof2(array $field, float $lat, float $lon): ?float
{
    $v = tec_at($field['grid'], $lat, $lon);
    if ($v === null || $v < TEC_MIN) return null;
    $num = $den = $wide = 0.0;
    $n = 0;
    foreach ($field['cal'] as [$clat, $clon, $c]) {
        $d = distance_km($lat, $lon, $clat, $clon);
        if ($d > TEC_CAL_MAX_KM) continue;
        $w = 1 / (1 + ($d / TEC_CAL_KM) ** 2);
        $num += $w * $c;
        $den += $w;
        $wide += $c;
        $n++;
    }
    if ($n === 0) return null;
    return sqrt(TEC_K0 * $v) * exp(($num + TEC_CAL_PRIOR * $wide / $n) / ($den + TEC_CAL_PRIOR));
}

function tec_log_ratio(array $field, float $lat, float $lon, float $sfi, callable $kpAt): ?float
{
    $f = tec_fof2($field, $lat, $lon);
    if ($f === null) return null;
    $t = $field['t'];
    return clamp(log($f / iono($lat, $lon, $t, $sfi, $kpAt($t))['fof2']), ...log_limits());
}

/** foF2-faktoren $ahead timer fram ved tidspunkt $t; se correction_at i model.py. */
function correction_at($c, float $ahead, float $t): float
{
    if (!is_array($c)) return (float)$c ** exp(-$ahead / NOWCAST_TAU_H);
    $f = (float)($c['factor'] ?? 1.0);
    $p = !empty($c['profile']) ? $c['profile'][profile_slot($t)] : null;
    if ($p === null) return $f ** exp(-$ahead / NOWCAST_TAU_H);
    if (empty($c['stations']) && empty($c['tec'])) return exp($p);
    $w = exp(-$ahead / PROFILE_TAU_H);
    return exp($w * log($f) + (1 - $w) * $p);
}

// ---------- VOACAP-tabeller ----------
const SNR_LEVELS = [15.0, 30.0, 45.0];

function voacap_bands(): array
{
    return array_values(array_filter(BANDS, fn($b) => $b['mhz'] >= 2 && $b['mhz'] <= 30));
}

function snr_rate(float $snr, ?array $levels = null): int
{
    $n = 0;
    foreach ($levels ?? SNR_LEVELS as $l) if ($snr >= $l) $n++;
    return $n;
}

// ---------- Din egen stasjon (som station_profile i model.py) ----------
// Tabellene er regnet for 100 W og 2 dBi. Grensene for svakt/godt/meget godt per modus i dB-Hz.
const STATION_REF_W = 100.0;
const STATION_REF_DBI = 2.0;
const MODE_LEVELS = ['ft8' => [13.0, 23.0, 33.0], 'cw' => [22.0, 32.0, 42.0], 'ssb' => [37.0, 45.0, 53.0]];
const STATION_POWER = [0.1, 1500.0];
const STATION_GAIN = [-20.0, 20.0];
const STATION_STEP_DB = 12.0;

/** Din stasjon som justering, eller null for standardstasjonen (se station_profile i model.py). */
function station_profile(?string $mode = null, ?float $powerW = null, ?float $gainDbi = null, $noise = null): ?array
{
    $mode = $mode === null || $mode === '' ? null : strtolower($mode);
    if ($mode !== null && !isset(MODE_LEVELS[$mode])) throw new \InvalidArgumentException("ukjent modus: $mode");
    $noise = noise_value($noise);
    if ($mode === null && $powerW === null && $gainDbi === null && $noise === null) return null;
    $p = $powerW === null ? STATION_REF_W : clamp($powerW, ...STATION_POWER);
    $g = $gainDbi === null ? STATION_REF_DBI : clamp($gainDbi, ...STATION_GAIN);
    $tx = 10 * log10($p / STATION_REF_W) + $g - STATION_REF_DBI;
    $rx = $g - STATION_REF_DBI;
    return ['mode' => $mode, 'power' => round($p, 1), 'gain' => round($g, 1), 'tx' => round($tx, 1), 'rx' => round($rx, 1),
        'db' => round(min($tx, $rx), 1), 'levels' => MODE_LEVELS[$mode] ?? SNR_LEVELS, 'noise' => $noise];
}

function station_steps(?array $station, ?float $db = null): int
{
    if (!$station) return 0;
    $m = ($db ?? $station['db']) - ($station['levels'][1] - SNR_LEVELS[1]);
    return (int)clamp(round_away($m / STATION_STEP_DB), -2, 2);
}

/** Stasjonsjusteringen i dB for ett bånd, med støyen hvis station_at har regnet den. */
function station_band_db(?array $station, string $band): float
{
    if (!$station) return 0.0;
    return (float)($station['bands_db'][$band] ?? $station['db']);
}

function apply_station_simple(array $pd, ?array $station): array
{
    if (!$station) return $pd;
    foreach ($pd['bands'] as $name => $b) {
        $s = station_steps($station, station_band_db($station, $name));
        if ($s && $b['rating'] > 0) {
            $r = (int)clamp($b['rating'] + $s, 0, 3);
            $pd['bands'][$name] = ['rating' => $r, 'es' => $b['es'] && $r > 0];
        }
    }
    return $pd;
}

// ---------- Støy der du bor (ITU-R P.372, som i model.py) ----------
const NOISE_ENVS = ['city' => [76.8, 27.7], 'residential' => [72.5, 27.7], 'rural' => [67.2, 27.7], 'quiet' => [53.6, 28.6]];
const NOISE_REF = 'residential';
const NOISE_OFFSET = [-25.0, 45.0];
const GALACTIC = [52.0, 23.0];
const ATMOS_NIGHT = [95.0, 0.6, 6.0];
const ATMOS_DAY_DB = 28.0;
const ATMOS_SLOPE = [45.0, 30.0];
const NOISE_SUMMER_DAY = 171.5;
const YEAR_DAYS = 365.2422;

/** Støymiljøet: nøkkel i NOISE_ENVS, tall (dB over boligstrøk) eller null. Se noise_value i model.py. */
function noise_value($noise)
{
    if ($noise === null || $noise === '') return null;
    if (is_string($noise)) {
        $key = strtolower(trim($noise));
        if (isset(NOISE_ENVS[$key])) return $key;
        $key = str_replace(',', '.', $key);
        if (!is_numeric($key)) throw new \InvalidArgumentException("ukjent støymiljø: $noise");
        $noise = (float)$key;
    }
    return round(clamp((float)$noise, ...NOISE_OFFSET), 1);
}

function manmade_fa($noise, float $f): float
{
    [$c, $d] = is_string($noise) ? NOISE_ENVS[$noise] : [NOISE_ENVS[NOISE_REF][0] + (float)($noise ?? 0.0), NOISE_ENVS[NOISE_REF][1]];
    return $c - $d * log10($f);
}

function atmos_fa(float $lat, float $lon, float $t, float $f): float
{
    $d = ($t - J2000) / 86400;
    $summer = cos(2 * M_PI * ($d - NOISE_SUMMER_DAY) / YEAR_DAYS) * ($lat >= 0 ? 1 : -1);
    $alat = abs($lat);
    $night = ATMOS_NIGHT[0] - ATMOS_NIGHT[1] * $alat + ATMOS_NIGHT[2] * $summer * min(1.0, $alat / 20);
    $w = clamp((sun_cos($lat, $lon, $t) + 0.1) / 0.3, 0, 1);
    return $night - ATMOS_DAY_DB * $w - (ATMOS_SLOPE[0] + (ATMOS_SLOPE[1] - ATMOS_SLOPE[0]) * $w) * log10($f);
}

function noise_fa($noise, float $lat, float $lon, float $t, float $f): float
{
    $parts = [manmade_fa($noise, $f), atmos_fa($lat, $lon, $t, $f), GALACTIC[0] - GALACTIC[1] * log10($f)];
    return 10 * log10(array_sum(array_map(fn($x) => 10 ** ($x / 10), $parts)));
}

/** [bånd => dB] som mottaket blir bedre (+) eller dårligere (−) enn i boligstrøk. */
function noise_delta($noise, float $lat, float $lon, float $t): array
{
    $out = [];
    foreach (BANDS as $b) {
        $out[$b['name']] = round(noise_fa(NOISE_REF, $lat, $lon, $t, $b['mhz']) - noise_fa($noise, $lat, $lon, $t, $b['mhz']), 1);
    }
    return $out;
}

/** Stasjonen ved tidspunktet $t, med støyen på mottakssiden per bånd (se station_at i model.py). */
function station_at(?array $station, float $lat, float $lon, float $t, ?array $remoteAt = null): ?array
{
    if (!$station) return $station;
    $own = ($station['noise'] ?? null) !== null && $station['noise'] !== NOISE_REF;
    // Bare i PHP-API-et: støyen hos motstasjonen (remote.noise) flytter senderetningen, når vi vet hvor den er.
    $rn = $station['remote']['noise'] ?? null;
    $remoteAt = $remoteAt ?? ($station['remote']['at'] ?? null);
    $remote = $remoteAt !== null && $rn !== null && $rn !== NOISE_REF;
    if (!$own && !$remote) return $station;
    $zero = array_fill_keys(array_column(BANDS, 'name'), 0.0);
    $nd = $own ? noise_delta($station['noise'], $lat, $lon, $t) : $zero;
    $rd = $remote ? noise_delta($rn, (float)$remoteAt[0], (float)$remoteAt[1], $t) : $zero;
    if ($own) $station['noise_db'] = $nd;
    if ($remote) $station['remote_noise_db'] = $rd;
    $station['bands_db'] = [];
    foreach ($nd as $b => $x) $station['bands_db'][$b] = round(min($station['tx'] + $rd[$b], $station['rx'] + $x), 1);
    return $station;
}

// ---------- Bakkebølge (som groundwave_field, groundwave_snr og apply_groundwave i model.py) ----------
const GW_GROUNDS = ['sea' => [5.0, 70.0], 'land' => [0.003, 22.0], 'dry' => [0.001, 15.0]];
const GW_GROUND_DEFAULT = 'land';
const GW_MAX_KM = 500.0;
const GW_E0_DBUV = 109.5;
const GW_REF_DB = -10.0;
const GW_HPOL_DB = 15.0;
const GW_POL_DB = ['vertical' => 0.0, 'short_vertical' => 0.0, 'mobile' => 0.0, 'endfed' => 7.5];
const GW_EARTH_KM = 4 / 3 * EARTH_KM;
const GW_SIGMA_DB = 8.0;

/** Φ(x), Abramowitz og Stegun 7.1.26, feil under 1,5e-7 (samme som _norm_cdf i model.py). */
function norm_cdf(float $x): float
{
    $z = abs($x) / M_SQRT2;
    $t = 1 / (1 + 0.3275911 * $z);
    $erf = 1 - ((((1.061405429 * $t - 1.453152027) * $t + 1.421413741) * $t - 0.284496736) * $t + 0.254829592) * $t * exp(-$z * $z);
    return $x >= 0 ? 0.5 * (1 + $erf) : 0.5 * (1 - $erf);
}

function groundwave_field(float $f, float $km, string $ground = GW_GROUND_DEFAULT): float
{
    [$sigma, $eps] = GW_GROUNDS[$ground] ?? GW_GROUNDS[GW_GROUND_DEFAULT];
    $km = max($km, 0.1);
    $lam = 299.792458 / $f;
    $x = 1.8e4 * $sigma / $f;
    $b1 = atan(($eps - 1) / $x);
    $b2 = atan($eps / $x);
    $p = M_PI * $km * 1000 / ($lam * $x) * cos($b2) ** 2 / cos($b1);
    $b = 2 * $b2 - $b1;
    $a = (2 + 0.3 * $p) / (2 + $p + 0.6 * $p * $p) - sqrt($p / 2) * exp(-5 * $p / 8) * sin($b);
    $a = max($a, 1e-6);
    $k = 2 * M_PI / $lam;
    $re = GW_EARTH_KM * 1000;
    $q = ($k * $re / 2) ** (1 / 3) / sqrt(hypot($eps, $x));
    $imT = 0.88 + (2.02 - 0.88) * $q * $q / (1 + $q * $q);
    $alpha = 8.686 * $imT * ($k / (2 * $re * $re)) ** (1 / 3) * 1000;
    $flat = 80 / $f ** (1 / 3);
    return GW_E0_DBUV - 20 * log10($km) + 20 * log10($a) - $alpha * max(0.0, $km - $flat);
}

function groundwave_pol_db(?array $station): float
{
    $sum = 0.0;
    foreach ([$station['antenna'] ?? null, $station['remote']['antenna'] ?? null] as $a) {
        $sum += $a !== null && array_key_exists($a, GW_POL_DB) ? GW_POL_DB[$a] : GW_HPOL_DB;
    }
    return $sum;
}

function groundwave_snr(float $f, float $km, string $ground, float $lat, float $lon, float $t): float
{
    $e = groundwave_field($f, $km, $ground) + GW_REF_DB - 2 * GW_HPOL_DB;
    return $e - 20 * log10($f) - 107.2 - (noise_fa(NOISE_REF, $lat, $lon, $t, $f) - 204.0);
}

/** Se apply_groundwave i model.py. Med sporing ("trace" på stien, bare PHP-API-et) står hvor mange trinn
 * bakkebølgen hevet hvert bånd i trace.gw, så lib/reliability.php kan regne sjansen via ionosfæren for seg. */
/** Korreksjonen i dB lært mot QSO-rapporter på under 50 km (calibration.json "gw", lib/calib_gw.php). */
function groundwave_offset(?array $cal): float
{
    $v = $cal['gw']['offset_db'] ?? null;
    return is_int($v) || is_float($v) ? clamp((float)$v, -40.0, 30.0) : 0.0;
}

function apply_groundwave(array $pd, float $km, ?string $ground, float $lat, float $lon, float $t, ?array $station,
                          ?array $cal = null): array
{
    if ($km > GW_MAX_KM) return $pd;
    $g = ($ground !== null && isset(GW_GROUNDS[$ground])) ? $ground : GW_GROUND_DEFAULT;
    $levels = $station['levels'] ?? SNR_LEVELS;
    $pol = 2 * GW_HPOL_DB - groundwave_pol_db($station) + groundwave_offset($cal);
    $snrs = [];
    foreach (BANDS as $b) {
        $name = $b['name'];
        $s = groundwave_snr($b['mhz'], $km, $g, $lat, $lon, $t) + $pol + station_band_db($station, $name);
        $snrs[$name] = round($s, 1);
        $c = $pd['bands'][$name];
        $c['gw_p'] = (int)floor(norm_cdf(($s - $levels[0]) / GW_SIGMA_DB) * 100 + 0.5);
        $r = snr_rate($s, $levels);
        if ($r > (int)$c['rating']) {
            if (isset($pd['trace'])) $pd['trace']['gw'][$name] = $r - (int)$c['rating'];
            $c['rating'] = $r; $c['es'] = false; $c['gw'] = true;
        }
        $pd['bands'][$name] = $c;
    }
    $pd['groundwave'] = ['ground' => $g, 'snr' => $snrs, 'offset_db' => groundwave_offset($cal)];
    return $pd;
}

function mix(array $a, array $b, float $f): array
{
    $out = [];
    foreach ($a as $pid => $pa) {
        $muf = []; $snr = [];
        foreach ($pa['muf'] as $h => $x) $muf[] = $x + ($b[$pid]['muf'][$h] - $x) * $f;
        foreach ($pa['snr'] as $h => $ra) {
            $row = [];
            foreach ($ra as $k => $x) $row[] = $x + ($b[$pid]['snr'][$h][$k] - $x) * $f;
            $snr[] = $row;
        }
        $out[$pid] = ['muf' => $muf, 'snr' => $snr];
    }
    return $out;
}

function voacap_at(float $lat, float $lon, array $rows): array
{
    $along = function (array $row) use ($lon): array {
        $pts = $row['points'];
        $step = $pts[1]['lon'] - $pts[0]['lon'];
        $x = fmod(fmod($lon - $pts[0]['lon'], 360) + 360, 360) / $step;
        $i = ((int)floor($x)) % count($pts);
        return mix($pts[$i]['paths'], $pts[($i + 1) % count($pts)]['paths'], $x - floor($x));
    };
    if (count($rows) === 1 || $rows[0]['lat'] == $rows[1]['lat']) return $along($rows[0]);
    $f = clamp(($lat - $rows[0]['lat']) / ($rows[1]['lat'] - $rows[0]['lat']), 0, 1);
    return mix($along($rows[0]), $along($rows[1]), $f);
}

function snr_at(array $freqs, array $snr, float $f): float
{
    if ($f <= $freqs[0]) return $snr[0];
    for ($k = 1; $k < count($freqs); $k++) {
        if ($f <= $freqs[$k]) {
            $w = log($f / $freqs[$k - 1]) / log($freqs[$k] / $freqs[$k - 1]);
            return $snr[$k - 1] + ($snr[$k] - $snr[$k - 1]) * $w;
        }
    }
    return $snr[count($snr) - 1];
}

/** VOACAP-tabellen ved tidspunktet $t, interpolert lineært mellom hele UTC-timer (som voacap_hour i model.py). */
function voacap_hour(array $vp, float $t): array
{
    $h = (int)gmdate('G', (int)$t);
    $f = (int)gmdate('i', (int)$t) / 60;
    $n = ($h + 1) % 24;
    if ($f == 0) return ['muf' => [$vp['muf'][$h]], 'snr' => [$vp['snr'][$h]]];
    $snr = [];
    foreach ($vp['snr'][$h] as $k => $x) $snr[] = $x + ($vp['snr'][$n][$k] - $x) * $f;
    return ['muf' => [$vp['muf'][$h] + ($vp['muf'][$n] - $vp['muf'][$h]) * $f], 'snr' => [$snr]];
}

/** Se voacap_path i model.py. $offsets er [bånd => dB] fra kalibreringen; med $trace får svaret
 * også 'snr' => [bånd => dB] før kalibreringen. */
function voacap_path(array $vp, int $hour, float $ratio, array $simple,
                     ?array $offsets = null, bool $trace = false, ?array $station = null, bool $nvis = false,
                     ?array $mx = null, ?array $floor = null): array
{
    $levels = $station ? $station['levels'] : SNR_LEVELS;
    $vb = voacap_bands();
    $order = array_keys($vb);
    usort($order, fn($a, $b) => $vb[$a]['mhz'] <=> $vb[$b]['mhz']);
    $freqs = array_map(fn($k) => $vb[$k]['mhz'], $order);
    $snr = array_map(fn($k) => $vp['snr'][$hour][$k], $order);
    $peak = 0;
    foreach ($snr as $k => $s) if ($s > $snr[$peak]) $peak = $k;
    $muf = short_floor_muf($vp['muf'][$hour] * $ratio, $floor);
    $bands = $simple['bands'];
    $cal = array_map(fn($k) => (float)($offsets[$vb[$k]['name']] ?? 0.0) + station_band_db($station, $vb[$k]['name']), $order);
    $raw = []; $snrCal = []; $sv = [];
    foreach ($freqs as $k => $f) {
        $name = $vb[$order[$k]]['name'];
        $s = $k > $peak ? snr_at($freqs, $snr, max($freqs[$peak], $f / $ratio)) : $snr[$k];
        $sv[] = $s;
        $raw[$name] = round($s, 1);
        $r = snr_rate($s + $cal[$k], $levels);
        $snrCal[$name] = $s + $cal[$k];
        if ($f > $muf + ($nvis ? nvis_extra($name, $mx)[0] : 0.0)) $r = min($r, 1);
        $bands[$name] = ['rating' => $r, 'es' => false];
    }
    $hi = $vb[$order[count($order) - 1]]['name'];
    // Under VOACAP-båndene (160 m): SNR forlenget fra 80 og 60 m (se voacap_path i model.py).
    $slope = max(0.0, ($sv[1] - $sv[0]) / log($freqs[1] / $freqs[0]));
    foreach (BANDS as $b) {
        if ($b['mhz'] < $freqs[0]) {
            $s = $sv[0] + $slope * log($b['mhz'] / $freqs[0]);
            $raw[$b['name']] = round($s, 1);
            $sc = $s + (float)($offsets[$b['name']] ?? 0.0) + station_band_db($station, $b['name']);
            $snrCal[$b['name']] = $sc;
            $r = snr_rate($sc, $levels);
            if ($b['mhz'] > $muf + ($nvis ? nvis_extra($b['name'], $mx)[0] : 0.0)) $r = min($r, 1);
            $bands[$b['name']] = ['rating' => min($bands[$b['name']]['rating'], $r), 'es' => false];
        } elseif ($b['mhz'] > $freqs[count($freqs) - 1]) {
            $bands[$b['name']] = ['rating' => $b['mhz'] <= $muf ? $bands[$hi]['rating'] : 0, 'es' => false];
        }
    }
    $good = $levels[0];
    if (count(array_filter($cal, fn($c) => $c != 0.0)) > 0) {
        foreach ($snr as $k => $x) $snr[$k] = $x + $cal[$k];
        $peak = 0;
        foreach ($snr as $k => $s) if ($s > $snr[$peak]) $peak = $k;
    }
    if ($snr[$peak] < $good) {
        $luf = $muf;
    } elseif ($snr[0] >= $good) {
        $luf = min($simple['luf'], $freqs[0]);
        if ($snr[1] > $snr[0]) $luf = max($luf, $freqs[0] * exp(($good - $snr[0]) * log($freqs[1] / $freqs[0]) / ($snr[1] - $snr[0])));
    } else {
        $k = 1;
        while ($snr[$k] < $good) $k++;
        $w = ($good - $snr[$k - 1]) / ($snr[$k] - $snr[$k - 1]);
        $luf = $freqs[$k - 1] * ($freqs[$k] / $freqs[$k - 1]) ** $w;
    }
    $out = ['muf' => round2($muf), 'luf' => round2(min($luf, $muf)), 'bands' => $bands,
        'snr_cal' => ['levels' => array_values($levels), 'snr' => $snrCal, 'luf_day' => (float)$simple['luf']]];   // til apply_absorption, fjernes der
    if ($trace) $out['snr'] = $raw;
    return $out;
}

// ---------- Kalibrering mot WSPR over tid (som calibration_offsets i model.py) ----------
const CALIB_BLOCK_H = 3;
const CALIB_ZONES = [40.0, 55.0];
const CALIB_KP_SPLIT = 4.0;

function calibration_cell(float $lat, float $lon, float $t, float $kp): array
{
    $solar = fmod(fmod((int)gmdate('G', (int)$t) + (int)gmdate('i', (int)$t) / 60 + $lon / 15, 24) + 24, 24);
    $gm = abs(geomag_lat($lat, $lon));
    $zone = count(array_filter(CALIB_ZONES, fn($z) => $gm >= $z));
    return [((int)floor($solar / CALIB_BLOCK_H)) % intdiv(24, CALIB_BLOCK_H), $zone, $kp >= CALIB_KP_SPLIT ? 1 : 0];
}

function calibration_offsets(?array $cal, float $lat, float $lon, float $t, float $kp): array
{
    if (!$cal || empty($cal['snr'])) return [];
    [$b, $z, $k] = calibration_cell($lat, $lon, $t, $kp);
    $out = [];
    foreach ($cal['snr'] as $pid => $bands) {
        foreach ($bands as $band => $v) $out[$pid][$band] = (float)$v[$b][$z][$k];
    }
    return $out;
}

/** Ekstra dB for en strekning på $km km i klassen $cls ("dist" i calibration.json, som
 * calibration_dist i model.py). */
function calibration_dist(?array $cal, string $cls, float $km, string $band, int $blk): float
{
    $d = $cal['dist'] ?? [];
    $pts = [];
    foreach ($d['bins'] ?? [] as $i => $bin) {
        $dl = $d['delta'][$i] ?? null;
        if ($bin[2] === $cls && !empty($dl[$band])) $pts[] = [log(sqrt($bin[0] * $bin[1])), (float)$dl[$band][$blk]];
    }
    if (!$pts) return 0.0;
    $x = log(max($km, 1.0));
    if ($x <= $pts[0][0]) return $pts[0][1];
    for ($k = 1; $k < count($pts); $k++) {
        if ($x <= $pts[$k][0]) {
            return $pts[$k - 1][1] + ($pts[$k][1] - $pts[$k - 1][1]) * ($x - $pts[$k - 1][0]) / ($pts[$k][0] - $pts[$k - 1][0]);
        }
    }
    return $pts[count($pts) - 1][1];
}

/** [bånd => dB] mot et mål: klassens korreksjon pluss den for strekningens lengde. */
function calibration_target_offsets(?array $cal, float $lat, float $lon, float $t, float $kp, string $cls, float $km): ?array
{
    $offs = calibration_offsets($cal, $lat, $lon, $t, $kp)[$cls] ?? null;
    if ($offs === null || empty($cal['dist'])) return $offs;
    $b = calibration_cell($lat, $lon, $t, $kp)[0];
    foreach ($offs as $band => $v) $offs[$band] = $v + calibration_dist($cal, $cls, $km, $band, $b);
    return $offs;
}

// ---------- Solutbrudd, protonhendelser og fersk Kp ----------
const XRAY_MIN = 1e-5;
const PROTON_MIN = 10.0;
const XRAY_TAU_H = 1.0;
const PROTON_TAU_H = 24.0;
const DLAYER_PASSES = ['nvis' => 2.0, 'eu' => 3.0, 'dx' => 6.0];
const KP_ESTIMATE_WINDOW_H = 1.5;

function kp_from_series(array $series, float $kpNow): callable
{
    $rows = array_map(fn($s) => [parse_time($s['time']), (float)$s['kp']], $series);
    usort($rows, fn($a, $b) => $a[0] <=> $b[0]);
    return function (float $t) use ($rows, $kpNow): float {
        $val = $kpNow;
        foreach ($rows as [$start, $kp]) {
            if ($start <= $t) $val = $kp; else break;
        }
        return $val;
    };
}

function kp_with_estimate(callable $kpAt, ?array $est): callable
{
    if (!$est) return $kpAt;
    $te = parse_time($est['time']);
    return fn(float $t): float => abs($t - $te) <= KP_ESTIMATE_WINDOW_H * 3600 ? (float)$est['kp'] : $kpAt($t);
}

// ---------- Tidlig stormvarsel fra solvinden ved L1 (som i model.py) ----------
const SW_L1_KM = 1.5e6;
const SW_RESPONSE_H = 0.5;
const SW_HOLD_H = 1.0;
const SW_TAU_H = 3.0;
const SW_MAX_AGE_H = 2.0;
const STORM_KP = [4.67, 5.67, 6.67, 7.67, 8.67];

function newell_coupling(float $v, float $by, float $bz): float
{
    $th = atan2($by, $bz);
    return $v ** (4 / 3) * hypot($by, $bz) ** (2 / 3) * abs(sin($th / 2)) ** (8 / 3);
}

function kp_from_solarwind(float $coupling, float $viscous): float
{
    return clamp(0.05 + 2.244e-4 * $coupling + 2.844e-6 * $viscous, 0.0, 9.0);
}

function storm_level(float $kp): int
{
    return count(array_filter(STORM_KP, fn($k) => $kp >= $k));
}

function solarwind_weight(array $sw, float $t): float
{
    $h = ($t - parse_time($sw['time'])) / 3600;
    $lead = $sw['lead_min'] / 60 + SW_RESPONSE_H;
    if ($h <= 0) return 0.0;
    if ($h < $lead) return $h / $lead;
    if ($h < $lead + SW_HOLD_H) return 1.0;
    return exp(-($h - $lead - SW_HOLD_H) / SW_TAU_H);
}

function kp_with_solarwind(callable $kpAt, ?array $sw, float $now): callable
{
    if (!$sw || !isset($sw['kp_pred']) || $now - parse_time($sw['time']) > SW_MAX_AGE_H * 3600) return $kpAt;
    $pred = (float)$sw['kp_pred'];
    return function (float $t) use ($kpAt, $sw, $pred): float {
        $base = $kpAt($t);
        $w = solarwind_weight($sw, $t);
        if ($w <= 0 || $pred <= $base) return $base;
        return round($base + $w * ($pred - $base), 2);
    };
}

// ---------- CME på vei, fra NASA CCMC DONKI (WSA-ENLIL), som kp_with_cme i model.py ----------
const CME_ERR_H = 7.0;
const CME_RESPONSE_H = 1.0;
const CME_HOLD_H = 9.0;
const CME_TAU_H = 6.0;
const CME_MISS_H = 12.0;

function cme_weight(array $a, float $t, float $now): float
{
    $seen = $a['observed'] ?? null;
    $at = parse_time($seen ?: $a['eta']);
    if (!$seen && $now - $at > CME_MISS_H * 3600) return 0.0;
    $h = ($t - $at) / 3600;
    $lo = $seen ? 0.0 : -CME_ERR_H;
    $p = $seen ? 1.0 : (float)($a['p'] ?? 1.0);
    if ($h <= $lo) return 0.0;
    if ($h < CME_RESPONSE_H) return $p * ($h - $lo) / (CME_RESPONSE_H - $lo);
    if ($h < CME_RESPONSE_H + CME_HOLD_H) return $p;
    return $p * exp(-($h - CME_RESPONSE_H - CME_HOLD_H) / CME_TAU_H);
}

function kp_with_cme(callable $kpAt, ?array $cme, float $now): callable
{
    $arr = array_values(array_filter($cme['arrivals'] ?? [], fn($a) => isset($a['kp']) && !empty($a['eta'])));
    if (!$arr) return $kpAt;
    return function (float $t) use ($kpAt, $arr, $now): float {
        $base = $kpAt($t);
        $best = $base;
        foreach ($arr as $a) {
            $w = cme_weight($a, $t, $now);
            if ($w > 0 && (float)$a['kp'] > $base) $best = max($best, $base + $w * ((float)$a['kp'] - $base));
        }
        return $best == $base ? $base : round($best, 2);
    };
}

function flare_haf(float $flux): float { return 10 * log10($flux) + 65; }
function pca_cutoff(float $kp): float { return 65 - 1.2 * $kp; }

function dlayer_k(float $lat, float $lon, float $t, float $ahead, float $kp, ?float $xray, ?float $protons): float
{
    $c = sun_cos($lat, $lon, $t);
    $k = 0.0;
    if ($xray) {
        $x = $xray * exp(-$ahead / XRAY_TAU_H);
        if ($x >= XRAY_MIN && $c > 0) $k += (flare_haf($x) * $c ** 0.75) ** 2;
    }
    if ($protons) {
        $j = $protons * exp(-$ahead / PROTON_TAU_H);
        if ($j >= PROTON_MIN) {
            $gm = abs(geomag_lat($lat, $lon));
            $w = clamp(($gm - pca_cutoff($kp) + 3) / 3, 0, 1);
            $k += sqrt($j) * (0.020 + 0.095 * sqrt(max(0.0, $c))) * 900 * $w;
        }
    }
    return $k;
}

/** Se absorption_rating i model.py. */
function absorption_rating(int $rating, float $loss, ?array $sc, string $name): int
{
    $s = $sc['snr'][$name] ?? null;
    if ($s === null) {
        $drop = $loss >= 10 ? 3 : ($loss >= 6 ? 2 : ($loss >= 3 ? 1 : 0));
        return max(0, $rating - $drop);
    }
    $r0 = snr_rate($s, $sc['levels']);
    return max(0, min($rating, snr_rate($s - $loss, $sc['levels']) + max(0, $rating - $r0)));
}

function apply_absorption(array $pd, float $k, float $passes): array
{
    $sc = $pd['snr_cal'] ?? null;
    unset($pd['snr_cal']);
    // LUF fra dagslyset (den enkle modellen) til sjansen for QSO på 160 m: LUF-en fra VOACAP følger SNR-kravet
    // for modusen, som SNR-leddet alt har med (bare PHP, med sporing).
    if ($sc !== null && isset($pd['trace'])) $pd['trace']['luf_day'] = $sc['luf_day'] ?? null;
    if ($k <= 0) return $pd;
    // Med sporing (bare PHP-API-et): tapet i dB og hvor mange trinn det tok per bånd, og LUF før
    // dempningen, så lib/reliability.php trekker det samme tapet fra SNR i sjansen for QSO.
    $tr = isset($pd['trace']);
    if ($tr && !isset($pd['trace']['luf0'])) $pd['trace']['luf0'] = $pd['luf'];
    foreach (BANDS as $b) {
        $loss = $passes * $k / $b['mhz'] ** 2;
        $old = $pd['bands'][$b['name']];
        $r = absorption_rating((int)$old['rating'], $loss, $sc, $b['name']);
        if ($tr && $loss >= 0.05) $pd['trace']['abs'][$b['name']] = [round($loss, 2), (int)$old['rating'] - $r];
        if ($r !== (int)$old['rating']) {
            $pd['bands'][$b['name']] = ['rating' => $r, 'es' => $old['es'] && $r > 0] + $old;
        }
    }
    $pd['luf'] = round2(min(max($pd['luf'], sqrt($passes * $k / 3)), $pd['muf']));
    return $pd;
}

// ---------- Gråsone (sol-terminatoren), som grayline i model.py ----------
const GRAYLINE_ELEV = [-6.0, 3.0];
const GRAYLINE_MIN_RATE = 2.0;
const GRAYLINE_MAX_MHZ = 7.5;
const GRAYLINE_PATHS = ['eu', 'dx'];

function sun_elev(float $lat, float $lon, float $t): float
{
    return asin(clamp(sun_cos($lat, $lon, $t), -1, 1)) / RAD;
}

/** ['phase' => 'sunrise'|'sunset', 'elev' => grader] i gråsonen, ellers null. */
function grayline(float $lat, float $lon, float $t): ?array
{
    $e = sun_elev($lat, $lon, $t);
    if ($e < GRAYLINE_ELEV[0] || $e > GRAYLINE_ELEV[1]) return null;
    $rate = (sun_elev($lat, $lon, $t + 600) - sun_elev($lat, $lon, $t - 600)) * 3;
    if (abs($rate) < GRAYLINE_MIN_RATE) return null;
    return ['phase' => $rate > 0 ? 'sunrise' : 'sunset', 'elev' => round($e, 1)];
}

function apply_grayline(array $pd, bool $aurora): array
{
    $names = [];
    if (!$aurora) {
        foreach (BANDS as $b) {
            if ($b['mhz'] > GRAYLINE_MAX_MHZ || $b['mhz'] > $pd['muf']) continue;
            $old = $pd['bands'][$b['name']];
            $pd['bands'][$b['name']] = ['rating' => min(3, $old['rating'] + 1), 'es' => $old['es']];
            $names[] = $b['name'];
        }
    }
    $pd['grayline'] = $names;
    return $pd;
}

/** Prognose i steg på $stepMinutes (60 eller 30); se forecast() i model.py. $hours er antall steg.
 * $correction er tall eller [avstand => faktor eller svaret fra nowcast()]. */
function forecast(float $lat, float $lon, float $start, int $hours, float $sfi, callable $kpAt,
                  $correction = 1.0, ?array $voacap = null, ?float $voacapSfi = null, ?array $events = null,
                  array $measured = [], int $stepMinutes = 60, ?array $calibration = null,
                  bool $trace = false, ?array $station = null): array
{
    $step = $stepMinutes * 60;
    $start = floor($start / $step) * $step;
    $out = [];
    $anchor = [];
    $corr = fn(string $pid) => is_array($correction) && array_key_exists($pid, $correction) ? $correction[$pid] : $correction;
    $ev = $events ?? [];
    $geo = absorption_geometry($lat, $lon);
    $ov = ovation_usable($ev['ovation'] ?? null, $start);
    $esPts = control_points($lat, $lon, 'eu');
    for ($i = 0; $i < $hours; $i++) {
        $t = $start + $i * $step;
        $ahead = $i * $stepMinutes / 60;
        $kp = $kpAt($t);
        $raw = iono($lat, $lon, $t, $sfi, $kp);
        $decay = exp(-$ahead / NOWCAST_TAU_H);
        $sub = subsolar_mlon($t);
        $wOv = ovation_weight($ov, $t);
        $gl = grayline($lat, $lon, $t);
        $offs = $voacap ? calibration_offsets($calibration, $lat, $lon, $t, $kp) : [];
        $mx = $voacap ? nvis_muf_extra($calibration, $lon, $t) : [];
        $st = station_at($station, $lat, $lon, $t);
        $paths = [];
        foreach (PATHS as $p) {
            $io = $raw;
            $io['fof2'] = $raw['fof2'] * correction_at($corr($p['id']), $ahead, $t);
            [$muf, $luf] = path_freqs($io, $p);
            $bands = [];
            foreach (BANDS as $b) $bands[$b['name']] = ['rating' => rate($b['mhz'], $muf, $luf), 'es' => false];
            $pd = ['muf' => round2($muf), 'luf' => round2($luf), 'bands' => $bands];
            if ($voacap) {
                $base = iono($lat, $lon, $t, $voacapSfi ?? $sfi, 0)['fof2'];
                $ratio = $io['fof2'] / $base;
                $vp = voacap_hour($voacap[$p['id']], $t);
                if (in_array($p['id'], ANCHORED_PATHS, true) && in_array($p['id'], $measured, true)) {
                    if (!isset($anchor[$p['id']])) {
                        $anchor[$p['id']] = clamp($muf / ($vp['muf'][0] * $ratio), ...ANCHOR_LIMITS);
                    }
                    $ratio *= $anchor[$p['id']] ** $decay;
                }
                $nv = $p['id'] === 'nvis';
                $pd = voacap_path($vp, 0, $ratio, $pd, $offs[$p['id']] ?? null, $trace, $st, $nv, $mx);
                if (isset($anchor[$p['id']]) && $decay >= ANCHOR_CLOSED_MIN) {
                    foreach (BANDS as $b) {
                        $x = $nv ? nvis_extra($b['name'], $mx) : [0.0, 0.0];
                        if ($b['mhz'] > $pd['muf'] + $x[0] + $x[1]) $pd['bands'][$b['name']] = ['rating' => 0, 'es' => false];
                    }
                }
                if ($nv) $pd['muf_extra'] = array_map(fn($x) => [round2($x[0]), round2($x[1])], $mx); // [bånd => [ekstra, σ]] MHz
            } else {
                $pd = apply_station_simple($pd, $st);
            }
            [$ks, $parts] = absorption_k((float)DLAYER_PASSES[$p['id']], $geo[$p['id']], $t, $ahead, $kp, $ev, $sub, $wOv);
            $kMed = median($ks);
            // Sporing for sjansen for QSO (bare PHP): dempningen under (apply_absorption) legges i "trace".
            if ($trace) $pd['trace'] = [];
            if ($gl && in_array($p['id'], GRAYLINE_PATHS, true)) $pd = apply_grayline($pd, $kMed >= ABSORB_REPORT_K);
            if ($p['id'] === 'eu') $pd = apply_es($pd, $esPts, $t, ES_EU_KM, [$lat, $lon], $ev);
            $pd = apply_absorption($pd, $kMed, 1.0);
            if (max($ks) >= ABSORB_REPORT_K) {
                $peakPart = max($parts);
                $pd['absorb'] = [
                    'k' => array_map(fn($x) => (int)round($x, 0, PHP_ROUND_HALF_EVEN), $ks),
                    'cause' => array_values(array_filter(ABSORB_CAUSES, fn($c) => $parts[$c] >= 0.3 * $peakPart)),
                ];
            }
            $paths[$p['id']] = $pd;
        }
        $hour = ['time' => iso($t), 'kp' => $kp, 'fof2' => round2($raw['fof2'] * correction_at($corr('nvis'), $ahead, $t)),
            'sun_cos' => round($raw['sun_cos'], 3), 'grayline' => $gl, 'paths' => $paths];
        if ($st && isset($st['noise_db'])) $hour['noise_db'] = $st['noise_db'];
        $out[] = $hour;
    }
    return $out;
}

// ---------- Nordlys og polkalott langs banen (som i model.py) ----------
const DLAYER_POINTS = [
    'nvis' => [[0.0, 1.0]],
    'eu' => [[200.0, 0.5], [1100.0, 0.5]],
    'dx' => [[750.0, 0.25], [2500.0, 0.25], [4000.0, 0.25], [5750.0, 0.25]],
];
const AURORA_KP0 = 1.5;
const OVATION_MIN = 10.0;
const OVATION_DB = 0.015;
const OVATION_TAU_H = 1.5;
const OVATION_MAX_AGE_H = 2.0;
const AURORA_MIN_GM = 45.0;
const ABSORB_REPORT_K = 30.0;
const ABSORB_CAUSES = ['flare', 'pca', 'aurora'];
// Riometeret i Lycksele retter nordlys og PCA nær stasjonen (som i model.py).
const RIO_SCALE_GM = 2.0;
const RIO_SCALE_MLON = 15.0;
const RIO_TAU_H = 1.5;
const RIO_MAX_AGE_H = 3.0;
const RIO_RATIO = [0.2, 5.0];
const POLE_LAT = 80.7;
const POLE_LON = -72.7;

function geomag_lon(float $lat, float $lon): float
{
    $pl = POLE_LAT * RAD; $d = ($lon - POLE_LON) * RAD;
    $x = cos($lat * RAD) * cos($d) * sin($pl) - sin($lat * RAD) * cos($pl);
    $y = cos($lat * RAD) * sin($d);
    return atan2($y, $x) / RAD;
}

function subsolar_mlon(float $t): float
{
    $d = ($t - J2000) / 86400;
    $g = (357.529 + 0.98560028 * $d) * RAD;
    $q = 280.459 + 0.98564736 * $d;
    $lam = ($q + 1.915 * sin($g) + 0.020 * sin(2 * $g)) * RAD;
    $eps = (23.439 - 0.00000036 * $d) * RAD;
    $dec = asin(sin($eps) * sin($lam));
    $ra = atan2(cos($eps) * sin($lam), cos($lam));
    $gmst = fmod(fmod(18.697374558 + 24.06570982441908 * $d, 24) + 24, 24);
    $lon = fmod(fmod($ra / RAD - $gmst * 15 + 540, 360) + 360, 360) - 180;
    return geomag_lon($dec / RAD, $lon);
}

function mlt(float $mlon, float $subMlon): float { return fmod(fmod(12 + ($mlon - $subMlon) / 15, 24) + 24, 24); }

function oval_a30(float $gm, float $mltH, float $kp): float
{
    $y = max(0.0, $kp - AURORA_KP0);
    if ($y == 0) return 0.0;
    $x = (1 - cos($mltH * 15 * RAD)) / 2;
    $eq = (66.5 - 2.05 * $kp) * (1 - $x) + (74.0 - 1.0 * $kp) * $x;
    $w = (5 + 0.5 * $kp) * (1 - $x) + (3 + 0.3 * $kp) * $x;
    $c = $eq + 0.4 * $w; $s = 0.5 * $w + 1;
    $prof = exp(-0.5 * ((abs($gm) - $c) / $s) ** 2);
    $side = 0.6 + 0.4 * cos(($mltH - 6) * 15 * RAD);
    return (0.06 * $y + 0.03 * $y * $y) * $side * $prof;
}

function ovation_usable(?array $ov, float $start): ?array
{
    if (!$ov || empty($ov['north'])) return null;
    $t = parse_time($ov['time']);
    if ($start - $t > OVATION_MAX_AGE_H * 3600) return null;
    $ov['_t'] = $t;
    return $ov;
}

function ovation_weight(?array $ov, float $t): float
{
    return $ov ? exp(-max(0.0, ($t - $ov['_t']) / 3600) / OVATION_TAU_H) : 0.0;
}

function ovation_at(array $ov, float $lat, float $lon): float
{
    $rows = $lat >= 0 ? $ov['north'] : $ov['south'];
    $i = (int)floor(abs($lat) + 0.5) - (int)$ov['lat0'];
    if ($i < 0 || $i >= count($rows)) return 0.0;
    $row = $rows[$i];
    $j = ((int)floor(fmod(fmod($lon, 360) + 360, 360) / $ov['lon_step'] + 0.5)) % count($row);
    return (float)$row[$j];
}

/** Se riometer_fix i model.py. */
function riometer_fix(array $events, float $t, float $ahead, float $kp, float $subMlon, float $wOv): ?array
{
    $rio = $events['riometer'] ?? null;
    if (!$rio || !isset($rio['a30']) || empty($rio['time'])) return null;
    $age = ($t - parse_time($rio['time'])) / 3600;
    if ($age > RIO_MAX_AGE_H + $ahead || $age < -1) return null;
    $w = exp(-max(0.0, $age) / RIO_TAU_H);
    $la = (float)$rio['lat']; $lo = (float)$rio['lon'];
    $gm = geomag_lat($la, $lo); $ml = geomag_lon($la, $lo);
    $xray = $events['xray'] ?? null; $protons = $events['protons'] ?? null;
    $ov = $wOv > 0 ? ($events['ovation'] ?? null) : null;
    $a = oval_a30($gm, mlt($ml, $subMlon), $kp);
    if ($ov) $a = $wOv * OVATION_DB * max(0.0, ovation_at($ov, $la, $lo) - OVATION_MIN) + (1 - $wOv) * $a;
    $mod = $a + ($protons ? dlayer_k($la, $lo, $t, $ahead, $kp, null, (float)$protons) / 900 : 0.0);
    $flare = $xray ? dlayer_k($la, $lo, $t, $ahead, $kp, (float)$xray, null) / 900 : 0.0;
    $obs = max(0.0, (float)$rio['a30'] - $flare);
    $ratio = clamp(($obs + 0.1) / ($mod + 0.1), RIO_RATIO[0], RIO_RATIO[1]);
    return ['w' => $w, 'gm' => $gm, 'mlon' => $ml, 'obs' => $obs, 'mod' => $mod, 'ratio' => $ratio];
}

/** Se riometer_apply i model.py. */
function riometer_apply(?array $fix, float $gm, float $ml, float $a): float
{
    if (!$fix) return $a;
    $dm = fmod(fmod($ml - $fix['mlon'] + 540, 360) + 360, 360) - 180;
    $ws = $fix['w'] * exp(-0.5 * ((($gm - $fix['gm']) / RIO_SCALE_GM) ** 2 + ($dm / RIO_SCALE_MLON) ** 2));
    if ($ws < 0.01) return $a;
    $target = $fix['obs'] >= $fix['mod'] ? max($a + $fix['obs'] - $fix['mod'], $a * $fix['ratio']) : $a * $fix['ratio'];
    return $a + $ws * ($target - $a);
}

function absorption_geometry(float $lat, float $lon): array
{
    $out = [];
    foreach (DLAYER_POINTS as $pid => $pts) {
        $azs = $pid === 'nvis' ? [0] : AZ8;
        $out[$pid] = array_map(function ($az) use ($pts, $lat, $lon) {
            return array_map(function ($pw) use ($az, $lat, $lon) {
                [$la, $lo] = $pw[0] ? destination($lat, $lon, $az, $pw[0]) : [$lat, $lon];
                return [$la, $lo, geomag_lat($la, $lo), geomag_lon($la, $lo), $pw[1]];
            }, $pts);
        }, $azs);
    }
    return $out;
}

/** Ekstra D-lagsdempning langs banen per retning; se absorption_k i model.py. */
function absorption_k(float $passes, array $dirs, float $t, float $ahead, float $kp, array $events,
                      float $subMlon, float $wOv): array
{
    $xray = $events['xray'] ?? null; $protons = $events['protons'] ?? null;
    $ov = $wOv > 0 ? ($events['ovation'] ?? null) : null;
    $fix = riometer_fix($events, $t, $ahead, $kp, $subMlon, $wOv);
    $ks = [];
    $parts = ['flare' => 0.0, 'pca' => 0.0, 'aurora' => 0.0];
    foreach ($dirs as $pts) {
        $tot = ['flare' => 0.0, 'pca' => 0.0, 'aurora' => 0.0];
        foreach ($pts as [$la, $lo, $gm, $ml, $w]) {
            if (!$xray && !$protons && abs($gm) < AURORA_MIN_GM) continue;
            if ($xray) $tot['flare'] += $w * dlayer_k($la, $lo, $t, $ahead, $kp, (float)$xray, null);
            $pca = $protons ? dlayer_k($la, $lo, $t, $ahead, $kp, null, (float)$protons) / 900 : 0.0;
            $a = 0.0;
            if (abs($gm) >= AURORA_MIN_GM) {
                $a = oval_a30($gm, mlt($ml, $subMlon), $kp);
                if ($ov) $a = $wOv * OVATION_DB * max(0.0, ovation_at($ov, $la, $lo) - OVATION_MIN) + (1 - $wOv) * $a;
            }
            if ($fix && abs($gm) >= AURORA_MIN_GM) {
                $b = riometer_apply($fix, $gm, $ml, $a + $pca);
                if ($a + $pca > 0) { $s = $a + $pca; $a = $a * $b / $s; $pca = $pca * $b / $s; }
                else $a = $b;
            }
            $tot['pca'] += $w * 900 * $pca;
            $tot['aurora'] += $w * 900 * $a;
        }
        foreach (ABSORB_CAUSES as $c) $parts[$c] = max($parts[$c], $passes * $tot[$c]);
        $ks[] = $passes * array_sum($tot);
    }
    if (count($ks) === 1) $ks = array_fill(0, count(AZ8), $ks[0]);
    return [$ks, $parts];
}

/** Se dlayer_offset_km i model.py. */
function dlayer_offset_km(float $hopKm, float $h = 300.0, float $hd = 85.0): float
{
    $r = 6371.0;
    $phi = $hopKm / (2 * $r);
    $b = max(3 * RAD, atan((cos($phi) - $r / ($r + $h)) / sin($phi)));
    $th = acos($r * cos($b) / ($r + $hd)) - $b;
    return min($th * $r, $hopKm / 2);
}

/** D-lagspunktene mot målet, to per hopp; se target_absorption_points i model.py. */
function target_absorption_points(float $lat, float $lon, array $path): array
{
    $n = (int)$path['hops'];
    $km = distance_km($lat, $lon, (float)$path['lat'], (float)$path['lon']);
    $hop = $km / $n;
    $off = dlayer_offset_km($hop);
    $az = bearing($lat, $lon, (float)$path['lat'], (float)$path['lon']);
    $out = [];
    for ($i = 0; $i < $n; $i++) {
        foreach ([$hop * $i + $off, $hop * ($i + 1) - $off] as $d) {
            [$la, $lo] = destination($lat, $lon, $az, $d);
            $out[] = [$la, $lo, geomag_lat($la, $lo), geomag_lon($la, $lo), 1 / (2 * $n)];
        }
    }
    return $out;
}

function median(array $xs): float
{
    sort($xs);
    $n = count($xs);
    return $n % 2 ? $xs[intdiv($n, 2)] : ($xs[$n / 2 - 1] + $xs[$n / 2]) / 2;
}

// ---------- Justering mot faktiske spotter siste time (som wspr_nowcast i model.py) ----------
const WSPR_RADIUS_KM = 500.0;
const WSPR_SCALE_KM = 250.0;
const WSPR_OPEN_MIN = 2.0;
const WSPR_ACTIVE_MIN = 4.0;
const WSPR_CLOSED_PATHS = ['eu', 'dx'];
const WSPR_TAU_H = 2.0;
const WSPR_MAX_AGE_H = 2.0;
const SPOT_WEIGHT = ['wspr' => 1.0, 'pskr' => 1.0, 'rbn' => 1.0, 'dxc' => 0.5];

/** [obs, open, weak] når spottene sier at båndet går (som spot_obs i model.py): når styrken, omregnet
 * til din stasjon, ikke holder til «svakt» i modusen, løfter spottene ikke ratingen. */
function spot_obs(?float $snr, float $gain, ?array $levels): array
{
    if ($snr === null) return [null, true, false];
    $r = snr_rate($snr + $gain, $levels);
    return $r < 1 ? [null, false, true] : [$r, true, false];
}

function wspr_nowcast(float $lat, float $lon, array $cells, ?array $station = null): array
{
    $gain = $station ? (float)$station['db'] : 0.0;
    $levels = $station ? $station['levels'] : SNR_LEVELS;
    $acc = [];
    foreach ($cells as $c) {
        $d = distance_km($lat, $lon, $c['lat'], $c['lon']);
        if ($d > WSPR_RADIUS_KM) continue;
        $src = $c['src'] ?? 'wspr';
        $w = (SPOT_WEIGHT[$src] ?? 1.0) / (1 + ($d / WSPR_SCALE_KM) ** 2);
        foreach (PATHS as $p) {
            $a = $acc[$p['id']][$c['band']] ?? ['st' => 0.0, 'act' => 0.0, 'raw' => 0, 'snr' => 0.0, 'sw' => 0.0, 'src' => []];
            $a['act'] += $w * ($c['act'] ?? 0);
            if (!empty($c[$p['id']])) {
                $s = $c[$p['id']];
                $a['st'] += $w * $s[0];
                $a['raw'] += $s[0];
                $a['src'][$src] = ($a['src'][$src] ?? 0) + $s[0];
                if ($s[1] !== null) {
                    $a['sw'] += $w * $s[0];
                    $a['snr'] += $w * $s[0] * $s[1];
                }
            }
            $acc[$p['id']][$c['band']] = $a;
        }
    }
    $out = [];
    foreach ($acc as $pid => $bands) {
        foreach ($bands as $band => $a) {
            $snr = $a['sw'] > 0 ? $a['snr'] / $a['sw'] : null;
            $obs = null;
            $open = $a['st'] >= WSPR_OPEN_MIN;
            $weak = false;
            if ($open) [$obs, $open, $weak] = spot_obs($snr, $gain, $levels);
            elseif (in_array($pid, WSPR_CLOSED_PATHS, true) && $a['raw'] == 0 && $a['act'] >= WSPR_ACTIVE_MIN) $obs = 0;
            $o = ['st' => round2($a['st']), 'act' => round2($a['act']),
                'snr' => $snr === null ? null : round($snr, 1), 'obs' => $obs, 'open' => $open, 'src' => (object)$a['src']];
            if ($weak) $o['weak'] = true;
            $out[$pid][$band] = $o;
        }
    }
    return $out;
}

/** Som merge_spots i model.py: slår sammen spotdata fra flere kilder. */
function merge_spots(array $sets): ?array
{
    $sets = array_values(array_filter($sets, fn($s) => is_array($s) && isset($s['cells'], $s['time'])));
    if (!$sets) return null;
    $ts = array_map(fn($s) => parse_time($s['time']), $sets);
    $newest = max($ts);
    $oldest = null; $cells = []; $links = []; $srcs = [];
    foreach ($sets as $i => $s) {
        if ($newest - $ts[$i] > WSPR_MAX_AGE_H * 3600) continue;
        $oldest = $oldest === null ? $ts[$i] : min($oldest, $ts[$i]);
        foreach ($s['cells'] as $c) $cells[] = $c;
        foreach ($s['links'] ?? [] as $x) $links[] = $x;
        foreach ($s['link_srcs'] ?? [] as $x) $srcs[$x] = true;
    }
    $srcs = array_keys($srcs);
    sort($srcs);
    return ['time' => iso($oldest), 'cells' => $cells, 'links' => $links, 'link_srcs' => $srcs];
}

function wspr_target(int $model, int $obs): int
{
    if ($obs === 0) return min($model, 1);
    return max(1, (int)clamp($obs, $model - 1, $model + 1));
}

function round_away(float $x): int { return (int)floor(abs($x) + 0.5) * ($x >= 0 ? 1 : -1); }

function apply_wspr(array $hours, array $obs, float $obsTime): array
{
    if (!$hours || !$obs) return $hours;
    if (abs(parse_time($hours[0]['time']) - $obsTime) > WSPR_MAX_AGE_H * 3600) return $hours;
    foreach ($obs as $pid => $bands) {
        foreach ($bands as $band => $o) {
            $m0 = $hours[0]['paths'][$pid]['bands'][$band]['rating'];
            if ($o['obs'] !== null) $delta = wspr_target($m0, $o['obs']) - $m0;
            elseif (!empty($o['open'])) $delta = max(1, $m0) - $m0;
            else continue;
            if ($delta === 0) continue;
            foreach ($hours as $i => $h) {
                $ahead = max(0.0, (parse_time($h['time']) - $obsTime) / 3600);
                $d = round_away($delta * exp(-$ahead / WSPR_TAU_H));
                if ($d === 0) break;
                $old = $h['paths'][$pid]['bands'][$band];
                $r = (int)clamp($old['rating'] + $d, 0, 3);
                if ($r !== $old['rating']) {
                    $hours[$i]['paths'][$pid]['bands'][$band] = ['rating' => $r, 'es' => $old['es'] && $r > 0, 'wspr' => $r - $old['rating']] + $old;
                }
            }
        }
    }
    return $hours;
}

// ---------- Spotter mot målet (som target_spots i model.py) ----------
const TARGET_SPOT_FAR = [0.15, 500.0, 1500.0];
const TARGET_SPOT_OPEN_MIN = 1.0;
const TARGET_SILENT_SRCS = ['wspr'];

/** Vektede par før stien mot målet regnes som åpen: under Es-avstanden like mye som på kort hold,
 * lineært over sonen der Es tones inn (TARGET_ES_FADE_KM[0]), så kravet ikke hopper ved 500 km. */
function target_spot_open_min(float $km): float
{
    [$a, $b] = TARGET_ES_FADE_KM[0];
    return WSPR_OPEN_MIN + (TARGET_SPOT_OPEN_MIN - WSPR_OPEN_MIN) * clamp(($km - $a) / ($b - $a), 0, 1);
}

// Lengden på spotparet mot avstanden til målet: like vekt fra 0,6 til 1,15 ganger, så avtagende. MUF øker
// med avstanden, så et par på 1000 km på 20 m sier lite om 550 km (som target_spot_len_w i model.py).
const TARGET_SPOT_LEN = [0.6, 1.15, 0.25];

function target_spot_len_w(float $length, float $km): float
{
    if ($km <= 0) return 1.0;
    $r = $length / $km;
    [$lo, $hi, $s] = TARGET_SPOT_LEN;
    if ($r > $hi) return exp(-((($r - $hi) / $s) ** 2));
    if ($r < $lo) return exp(-((($lo - $r) / $s) ** 2));
    return 1.0;
}

function target_spot_radius(float $km): float
{
    return clamp(TARGET_SPOT_FAR[0] * $km, TARGET_SPOT_FAR[1], TARGET_SPOT_FAR[2]);
}

// Vekten går mykt til null mot kanten av radiusen rundt målet (som target_spot_end_w i model.py).
const TARGET_SPOT_EDGE = 0.3;

function target_spot_end_w(float $d, float $r): float
{
    if ($d >= $r) return 0.0;
    $x = clamp(($r - $d) / (TARGET_SPOT_EDGE * $r), 0.0, 1.0);
    return $x * $x * (3 - 2 * $x) / (1 + (2 * $d / $r) ** 2);
}

/** Spotpar mellom stedet og målet → ['target' => [bånd => st, act, snr, obs, open, src]] for apply_wspr. */
function target_spots(float $lat, float $lon, array $path, ?array $spots, ?array $station = null): array
{
    if (!$spots) return [];
    if ($path['class'] === 'nvis') {
        $near = wspr_nowcast($lat, $lon, $spots['cells'] ?? [], $station)['nvis'] ?? null;
        return $near ? ['target' => $near] : [];
    }
    $tlat = (float)$path['lat']; $tlon = (float)$path['lon'];
    $rt = target_spot_radius((float)$path['km']);
    $acc = [];
    $empty = ['st' => 0.0, 'here' => 0.0, 'there' => 0.0, 'raw' => 0, 'snr' => 0.0, 'sw' => 0.0, 'src' => []];
    foreach ($spots['links'] ?? [] as $x) {
        foreach ([[$x['a'], $x['b']], [$x['b'], $x['a']]] as [$a, $b]) {
            $d1 = distance_km($lat, $lon, (float)$a[0], (float)$a[1]);
            $d2 = distance_km($tlat, $tlon, (float)$b[0], (float)$b[1]);
            if ($d1 > WSPR_RADIUS_KM || $d2 > $rt) continue;
            $src = $x['src'] ?? 'wspr';
            $w = (SPOT_WEIGHT[$src] ?? 1.0) / (1 + ($d1 / WSPR_SCALE_KM) ** 2) * target_spot_end_w($d2, $rt);
            $w *= target_spot_len_w(distance_km((float)$a[0], (float)$a[1], (float)$b[0], (float)$b[1]), (float)$path['km']);
            $s = $acc[$x['band']] ?? $empty;
            $s['st'] += $w * $x['n'];
            $s['raw'] += $x['n'];
            $s['src'][$src] = ($s['src'][$src] ?? 0) + $x['n'];
            if (($x['snr'] ?? null) !== null) {
                $s['sw'] += $w * $x['n'];
                $s['snr'] += $w * $x['n'] * $x['snr'];
            }
            $acc[$x['band']] = $s;
            break;
        }
    }
    $silent = array_values(array_intersect($spots['link_srcs'] ?? [], TARGET_SILENT_SRCS));
    foreach ($spots['cells'] ?? [] as $c) {
        $src = $c['src'] ?? 'wspr';
        if (!in_array($src, $silent, true)) continue;
        $act = (SPOT_WEIGHT[$src] ?? 1.0) * ($c['act'] ?? 0);
        $d1 = distance_km($lat, $lon, (float)$c['lat'], (float)$c['lon']);
        $d2 = distance_km($tlat, $tlon, (float)$c['lat'], (float)$c['lon']);
        if ($d1 <= WSPR_RADIUS_KM) {
            $s = $acc[$c['band']] ?? $empty;
            $s['here'] += $act / (1 + ($d1 / WSPR_SCALE_KM) ** 2);
            $acc[$c['band']] = $s;
        }
        if ($d2 <= $rt) {
            $s = $acc[$c['band']] ?? $empty;
            $s['there'] += $act * target_spot_end_w($d2, $rt);
            $acc[$c['band']] = $s;
        }
    }
    $out = [];
    foreach ($acc as $band => $a) {
        $snr = $a['sw'] > 0 ? $a['snr'] / $a['sw'] : null;
        $act = min($a['here'], $a['there']);
        $open = $a['st'] >= target_spot_open_min((float)$path['km']);
        $obs = null;
        $weak = false;
        if ($open) [$obs, $open, $weak] = spot_obs($snr, $station ? (float)$station['db'] : 0.0, $station['levels'] ?? null);
        elseif ($a['raw'] == 0 && $act >= WSPR_ACTIVE_MIN) $obs = 0;
        if ($a['raw'] == 0 && $obs === null) continue;
        $out[$band] = ['st' => round2($a['st']), 'act' => round2($act), 'snr' => $snr === null ? null : round($snr, 1),
            'obs' => $obs, 'open' => $open, 'src' => (object)$a['src']];
        if ($weak) $out[$band]['weak'] = true;
    }
    return $out ? ['target' => $out] : [];
}

// ---------- Hvor sikker prognosen er (som apply_confidence i model.py) ----------
const CONF_LEADS = [0, 1, 3, 6, 12, 24];
const CONF_PRIOR_HIT = [[0.70, 0.60], [0.50, 0.40], [0.55, 0.42], [0.65, 0.50]];
const CONF_PRIOR_TAU_H = 12.0;
const CONF_STORM_FACTOR = 0.75;
const CONF_SPOT_HIT = 0.8;
const CONF_SPOT_FULL_ST = 4.0;
const CONF_ES_HIT = 0.7;  // andelen av es_p på akkurat ratingen (se apply_confidence i model.py)

function conf_peaked(int $center, float $hit): array
{
    $w = []; $s = 0.0;
    for ($k = 0; $k < 4; $k++) { $w[$k] = $k === $center ? 0.0 : 1 / (($k - $center) ** 2); $s += $w[$k]; }
    $out = [];
    for ($k = 0; $k < 4; $k++) $out[$k] = $k === $center ? $hit : (1 - $hit) * $w[$k] / $s;
    return $out;
}

function confidence_prior(float $lead, int $kpc, int $rating): array
{
    [$h0, $hinf] = CONF_PRIOR_HIT[$rating];
    $hit = $hinf + ($h0 - $hinf) * exp(-$lead / CONF_PRIOR_TAU_H);
    if ($kpc) $hit = 0.25 + ($hit - 0.25) * CONF_STORM_FACTOR;
    return conf_peaked($rating, $hit);
}

function conf_lead_weights(array $leads, float $ahead): array
{
    if ($ahead <= $leads[0]) return [[0, 1.0]];
    for ($i = 1; $i < count($leads); $i++) {
        if ($ahead <= $leads[$i]) {
            $f = ($ahead - $leads[$i - 1]) / ($leads[$i] - $leads[$i - 1]);
            return [[$i - 1, 1 - $f], [$i, $f]];
        }
    }
    return [[count($leads) - 1, 1.0]];
}

function confidence_dist(?array $cal, string $pid, string $band, float $ahead, float $kp, int $rating): array
{
    $conf = $cal['conf'] ?? [];
    $leads = $conf['leads'] ?? CONF_LEADS;
    $table = $conf['p'][$pid][$band] ?? null;
    $kpc = $kp >= CALIB_KP_SPLIT ? 1 : 0;
    $out = [0.0, 0.0, 0.0, 0.0];
    foreach (conf_lead_weights($leads, $ahead) as [$i, $w]) {
        $d = $table ? $table[$i][$kpc][$rating] : confidence_prior((float)$leads[$i], $kpc, $rating);
        for ($k = 0; $k < 4; $k++) $out[$k] += $w * $d[$k];
    }
    return $out;
}

function conf_pct(float $x): int { return (int)floor($x * 100 + 0.5); }

// Etterjustering av prosentene (som recal_pct i model.py): calibration.json "recal" har
// maps[slag][avstand][ledetidsgruppe] = [[prosent ut av modellen, prosent det faktisk ble], ...],
// lært av hvor ofte prognosene slo til (lib/verify.php). Ledetidsgruppe 0 er de første
// CONF_RECAL_NEAR_H timene (der spottene teller), 1 resten.
const CONF_RECAL_NEAR_H = 3.0;
// Fra versjon 2 også per bånd (maps_band[slag][avstand][bånd][gruppe]); versjon 1 slo sammen alle bånd.
const RECAL_VERSION = 2;

function recal_pct(?array $cal, string $kind, string $cls, float $ahead, int $x, ?string $band = null): int
{
    $rc = $cal['recal'] ?? null;
    if (!$rc || (int)($rc['version'] ?? 1) < RECAL_VERSION) return $x;
    $lg = $ahead <= CONF_RECAL_NEAR_H ? 0 : 1;
    $knots = ($band !== null ? ($rc['maps_band'][$kind][$cls][$band][$lg] ?? null) : null) ?: ($rc['maps'][$kind][$cls][$lg] ?? null);
    if (!$knots) return $x;
    $n = count($knots);
    if ($x <= $knots[0][0]) $y = $x + $knots[0][1] - $knots[0][0];
    elseif ($x >= $knots[$n - 1][0]) $y = $x + $knots[$n - 1][1] - $knots[$n - 1][0];
    else {
        $i = 1;
        while ($knots[$i][0] < $x) $i++;
        [$x0, $y0] = $knots[$i - 1]; [$x1, $y1] = $knots[$i];
        $y = $x1 > $x0 ? $y0 + ($y1 - $y0) * ($x - $x0) / ($x1 - $x0) : $y1;
    }
    return (int)floor(clamp($y, 1.0, 99.0) + 0.5);
}

/** Legger "p" (sannsynlighet i % for akkurat denne ratingen) og "p_open" (i % for at båndet går)
 * på hvert bånd. $obs er spottene rundt stedet (wspr_nowcast) fra $obsTime. Kjøres etter apply_wspr. */
function apply_confidence(array $hours, ?array $cal = null, ?array $obs = null, ?float $obsTime = null, ?string $targetClass = null,
                          bool $byRating = false): array
{
    if (!$hours) return $hours;
    $t0 = parse_time($hours[0]['time']);
    foreach ($hours as $i => $h) {
        $t = parse_time($h['time']);
        $ahead = ($t - $t0) / 3600;
        foreach ($h['paths'] as $pid => $pd) {
            $cls = $pid === 'target' ? $targetClass : $pid;
            if ($cls === null) continue;
            $po = $obs[$pid] ?? null;
            foreach (BANDS as $b) {
                $name = $b['name'];
                $c = $pd['bands'][$name];
                $r = (int)$c['rating'];
                $pes = isset($c['es_p']) ? $c['es_p'] / 100 : null;
                if (!empty($c['gw']) && isset($c['gw_p'])) $pes = $c['gw_p'] / 100;   // hevet av bakkebølgen
                if (($c['es'] || !empty($c['gw'])) && $r > 0 && $pes !== null) {
                    $d = [1 - $pes, 0.0, 0.0, 0.0];
                    $d[$r] = $pes * CONF_ES_HIT;
                    $rest = array_values(array_filter([$r - 1, $r + 1], fn($k) => $k >= 1 && $k <= 3));
                    foreach ($rest as $k) $d[$k] = $pes * (1 - CONF_ES_HIT) / count($rest);
                } else {
                    $d = confidence_dist($cal, $cls, $name, $ahead, (float)$h['kp'], $r);
                    if ($r === 0 && ($pes || !empty($c['gw_p']))) {
                        $alt = 1 - (1 - ($pes ?? 0.0)) * (1 - ($c['gw_p'] ?? 0) / 100);
                        $d[1] += $d[0] * $alt; $d[0] *= 1 - $alt;
                    }
                }
                $o = $po[$name] ?? null;
                $spot = function (array $d, int $r) use ($o, $obsTime, $t): array {
                    if ($o && $obsTime !== null && ($o['obs'] !== null || !empty($o['open']))) {
                        $age = max(0.0, ($t - $obsTime) / 3600);
                        $n = $o['obs'] === 0 ? $o['act'] / 2 : $o['st'];
                        $w = min(1.0, $n / CONF_SPOT_FULL_ST) * exp(-$age / WSPR_TAU_H);
                        $sd = conf_peaked($o['obs'] !== null ? (int)$o['obs'] : max(1, $r), CONF_SPOT_HIT);
                        for ($k = 0; $k < 4; $k++) $d[$k] = (1 - $w) * $d[$k] + $w * $sd[$k];
                    }
                    return $d;
                };
                $d = $spot($d, $r);
                // Til slutt etterjusteringen mot det som faktisk skjedde (tom tabell: uendret).
                $open0 = conf_pct(1 - $d[0]);
                $open = recal_pct($cal, 'open', $cls, $ahead, $open0, $name);
                // Mot et mål, med $byRating (bare PHP-API-et): p_open for hver rating 0–3, så sjansen for
                // QSO kan bruke historikken for ratingene SNR kan gi (rel_parts), og ikke hopper når SNR
                // krysser en grense. Fjernes igjen i apply_reliability.
                if ($byRating && $pid === 'target' && !$c['es']) {
                    $c['p_open_r'] = array_map(fn($k) => recal_pct($cal, 'open', $cls, $ahead,
                        conf_pct(1 - $spot(confidence_dist($cal, $cls, $name, $ahead, (float)$h['kp'], $k), $k)[0]), $name), [0, 1, 2, 3]);
                }
                if ($r === 0) $c['p'] = $open === $open0 ? conf_pct($d[0]) : 100 - $open;
                else $c['p'] = min($open, recal_pct($cal, 'exact', $cls, $ahead, conf_pct($d[$r]), $name));
                $c['p_open'] = $open;
                $hours[$i]['paths'][$pid]['bands'][$name] = $c;
            }
        }
    }
    return $hours;
}

// ---------- Prognose mot et valgt mål (som target_path, voacap_target og add_target i model.py) ----------
const TARGET_NVIS_KM = 400.0;
const TARGET_HOP_KM = 4000.0;
const TARGET_CP_SINGLE_KM = 4000.0;
const TARGET_CP_END_KM = 2000.0;
const TARGET_M = [[0.0, 1.05], [1300.0, 2.7], [3250.0, 3.2], [4000.0, 3.2]];
const TARGET_PASSES_PER_HOP = 3.0;
const TARGET_ES_KM = [500.0, 2500.0];
// Myke grenser mellom avstandsklassene (som TARGET_BLEND_KM i model.py): [nedre klasse, øvre, fra km, til km].
const TARGET_BLEND_KM = [['nvis', 'eu', 300.0, 500.0], ['eu', 'dx', 2000.0, 3000.0]];
// Es tones inn og ut rundt TARGET_ES_KM (som TARGET_ES_FADE_KM i model.py).
const TARGET_ES_FADE_KM = [[400.0, 600.0], [2300.0, 2700.0]];
// Myk overgang der ett hopp blir to (som TARGET_HOP_BLEND_KM i model.py): ± km rundt hver TARGET_HOP_KM.
const TARGET_HOP_BLEND_KM = 400.0;

function bearing(float $lat1, float $lon1, float $lat2, float $lon2): float
{
    $p1 = $lat1 * RAD; $p2 = $lat2 * RAD; $dl = ($lon2 - $lon1) * RAD;
    $y = sin($dl) * cos($p2);
    $x = cos($p1) * sin($p2) - sin($p1) * cos($p2) * cos($dl);
    return fmod(atan2($y, $x) / RAD + 360, 360);
}

function interp_table(array $table, float $x): float
{
    if ($x <= $table[0][0]) return $table[0][1];
    for ($i = 1; $i < count($table); $i++) {
        [$x0, $y0] = $table[$i - 1]; [$x1, $y1] = $table[$i];
        if ($x <= $x1) return $y0 + ($y1 - $y0) * ($x - $x0) / ($x1 - $x0);
    }
    return $table[count($table) - 1][1];
}

function target_class(float $km): string { return $km < TARGET_NVIS_KM ? 'nvis' : ($km <= 2500 ? 'eu' : 'dx'); }

/** Klassene prognosen mot målet blandes av, med vekt (som target_blend i model.py): én klasse med
 * vekt 1 utenfor overgangssonene, ellers to med vekt som går lineært over sonen. */
function target_blend(float $km): array
{
    foreach (TARGET_BLEND_KM as [$a, $b, $lo, $hi]) {
        if ($km > $lo && $km < $hi) {
            $w = round(($km - $lo) / ($hi - $lo), 3);
            return [['class' => $a, 'w' => round(1 - $w, 3)], ['class' => $b, 'w' => $w]];
        }
    }
    $k = (int)round($km / TARGET_HOP_KM);
    if ($k >= 1 && abs($km - $k * TARGET_HOP_KM) < TARGET_HOP_BLEND_KM) {
        $w = round(($km - ($k * TARGET_HOP_KM - TARGET_HOP_BLEND_KM)) / (2 * TARGET_HOP_BLEND_KM), 3);
        $cls = target_class($km);
        return [['class' => $cls, 'w' => round(1 - $w, 3), 'hops' => $k], ['class' => $cls, 'w' => $w, 'hops' => $k + 1]];
    }
    return [['class' => target_class($km), 'w' => 1.0]];
}

/** Varianten som styrer resten av svaret (som target_blend_main i model.py). */
function target_blend_main(array $blend, array $path): int
{
    foreach ($blend as $i => $v) {
        if ($v['class'] === $path['class'] && ($v['hops'] ?? $path['hops']) === $path['hops']) return $i;
    }
    return 0;
}

/** Hvor mye av Es-sjansen som gjelder på en strekning (0–1, som target_es_fade i model.py). */
function target_es_fade(float $km): float
{
    [$b0, $b1] = TARGET_ES_FADE_KM[1];
    return clamp(($b1 - $km) / ($b1 - $b0), 0, 1);
}

/** Stien med en annen avstandsklasse eller et annet antall hopp (som target_as_class i model.py). */
function target_as_class(array $path, string $cls, ?int $hops = null): array
{
    $out = ['class' => $cls] + $path;
    if ($hops === null || $hops === $path['hops']) return $out;
    [$lat, $lon] = $path['samples'][0];
    $km = (float)$path['km']; $az = (float)$path['az']; $hop = $km / $hops;
    $points = $hops === 1 ? [destination($lat, $lon, $az, $km / 2)]
        : [destination($lat, $lon, $az, TARGET_CP_END_KM), destination($lat, $lon, $az, $km - TARGET_CP_END_KM)];
    $hp = [];
    for ($i = 0; $i < $hops; $i++) $hp[] = destination($lat, $lon, $az, $hop * ($i + 0.5));
    $r3 = fn(array $ps) => array_map(fn($q) => [round($q[0], 3), round($q[1], 3)], $ps);
    $out['hops'] = $hops; $out['hop_km'] = (int)round($hop); $out['m'] = round(interp_table(TARGET_M, $hop), 3);
    $out['points'] = $r3($points); $out['hop_points'] = $r3($hp);
    return $out;
}

const TARGET_BLEND_BAND_KEYS = ['rating', 'p', 'p_open', 'rel', 'es_p', 'gw_p'];

/**
 * Blander paths.target fra prognosene for hver klasse (som blend_target i model.py). $variants er
 * [[hours, w], ...] i samme rekkefølge som target_blend(); resten av svaret tas fra variant nummer
 * $main (den med target_class() for avstanden). MUF, LUF, SNR og tallene på båndene veies lineært; ratingen avrundes. Es-sjansen er 0
 * der en variant ikke har den.
 */
function blend_target(array $variants, int $main = 0): array
{
    $hours = $variants[$main][0];
    if (count($variants) === 1) return $hours;
    foreach ($hours as $i => $h) {
        $pds = array_map(fn($v) => [$v[0][$i]['paths']['target'], (float)$v[1]], $variants);
        $pd = $h['paths']['target'];
        foreach (['muf', 'luf'] as $k) $pd[$k] = round2(array_sum(array_map(fn($x) => $x[1] * (float)$x[0][$k], $pds)));
        // MUF for hver variant (samme rekkefølge som target.blend, som "muf_variants" i model.py).
        $pd['muf_variants'] = array_map(fn($x) => round2((float)$x[0]['muf']), $pds);
        if (isset($pd['snr'])) {
            foreach ($pd['snr'] as $name => $v) {
                $vals = array_map(fn($x) => $x[0]['snr'][$name] ?? null, $pds);
                if (!in_array(null, $vals, true)) $pd['snr'][$name] = round(array_sum(array_map(fn($x) => $x[1] * $x[0]['snr'][$name], $pds)), 1);
            }
        }
        foreach (BANDS as $b) {
            $name = $b['name'];
            $c = $pd['bands'][$name];
            foreach (TARGET_BLEND_BAND_KEYS as $k) {
                $sum = 0.0; $any = false;
                foreach ($pds as [$x, $w]) {
                    $v = $x['bands'][$name][$k] ?? null;
                    if ($v !== null) $any = true;
                    elseif ($k === 'es_p' || $k === 'gw_p') $v = 0;
                    else continue 2;
                    $sum += $w * $v;
                }
                if ($any) $c[$k] = (int)floor($sum + 0.5);
            }
            $esW = 0.0;
            foreach ($pds as [$x, $w]) if (!empty($x['bands'][$name]['es'])) $esW += $w;
            $c['es'] = $esW >= 0.5 && $c['rating'] > 0;
            $gwW = 0.0;
            foreach ($pds as [$x, $w]) if (!empty($x['bands'][$name]['gw'])) $gwW += $w;
            if ($gwW >= 0.5 && $c['rating'] > 0) $c['gw'] = true; else unset($c['gw']);
            // p og p_open blandes hver for seg; ratingen avrundes (som _blend_consistent i model.py).
            if (isset($c['p'], $c['p_open'])) $c['p'] = $c['rating'] > 0 ? min($c['p'], $c['p_open']) : 100 - $c['p_open'];
            $pd['bands'][$name] = $c;
        }
        $hours[$i]['paths']['target'] = $pd;
    }
    return $hours;
}

function target_path(float $lat, float $lon, float $tlat, float $tlon): array
{
    $km = distance_km($lat, $lon, $tlat, $tlon);
    $az = bearing($lat, $lon, $tlat, $tlon);
    $n = max(1, (int)ceil($km / TARGET_HOP_KM));
    $hop = $km / $n;
    $points = $km <= TARGET_CP_SINGLE_KM ? [destination($lat, $lon, $az, $km / 2)]
        : [destination($lat, $lon, $az, TARGET_CP_END_KM), destination($lat, $lon, $az, $km - TARGET_CP_END_KM)];
    $hops = [];
    for ($i = 0; $i < $n; $i++) $hops[] = destination($lat, $lon, $az, $hop * ($i + 0.5));
    $m = max(1, (int)ceil($km / 500));
    $samples = [];
    for ($i = 0; $i <= $m; $i++) $samples[] = destination($lat, $lon, $az, $km * $i / $m);
    $r3 = fn(array $ps) => array_map(fn($q) => [round($q[0], 3), round($q[1], 3)], $ps);
    return ['lat' => $tlat, 'lon' => $tlon, 'km' => (int)round($km), 'az' => round($az, 1), 'hops' => $n,
        'hop_km' => (int)round($hop), 'm' => round(interp_table(TARGET_M, $hop), 3), 'class' => target_class($km),
        'points' => $r3($points), 'hop_points' => $r3($hops), 'samples' => $r3($samples)];
}

function target_corner(array $c, float $az, float $km): array
{
    $atAz = function (array $s) use ($az): array {
        $n = count($s['az']);
        $x = fmod(fmod($az, 360) + 360, 360) / (360 / $n);
        $i = ((int)floor($x)) % $n;
        $j = ($i + 1) % $n;
        return mix(['t' => ['muf' => $s['muf'][$i], 'snr' => $s['snr'][$i]]],
            ['t' => ['muf' => $s['muf'][$j], 'snr' => $s['snr'][$j]]], $x - floor($x))['t'];
    };
    $sets = $c['sets'];
    $last = $sets[count($sets) - 1];
    if ($km <= $sets[0]['km']) {
        $v = $atAz($sets[0]);
        $k = interp_table(TARGET_M, $km) / interp_table(TARGET_M, (float)$sets[0]['km']);
        return ['muf' => array_map(fn($x) => $x * $k, $v['muf']), 'snr' => $v['snr']];
    }
    if ($km >= $last['km']) {
        $v = $atAz($last);
        $loss = 20 * log10($km / $last['km']);
        return ['muf' => $v['muf'], 'snr' => array_map(fn($row) => array_map(fn($x) => $x - $loss, $row), $v['snr'])];
    }
    $k = 1;
    while ($km > $sets[$k]['km']) $k++;
    $f = log($km / $sets[$k - 1]['km']) / log($sets[$k]['km'] / $sets[$k - 1]['km']);
    return mix(['t' => $atAz($sets[$k - 1])], ['t' => $atAz($sets[$k])], $f)['t'];
}

/** Rutepunktene [lat, lon] rundt stedet hvis retningsfiler trengs (som target_corners i model.py). */
function target_corners(float $lat, float $lon, array $lats, array $lons): array
{
    $lo = $lats[0]; $hi = $lats[count($lats) - 1];
    foreach ($lats as $l) if ($l <= $lat) $lo = $l;
    for ($i = count($lats) - 1; $i >= 0; $i--) if ($lats[$i] >= $lat) $hi = $lats[$i];
    if ($lat < $lats[0]) $hi = $lo;
    if ($lat > $lats[count($lats) - 1]) $lo = $hi;
    $step = $lons[1] - $lons[0];
    $x = fmod(fmod($lon - $lons[0], 360) + 360, 360);
    $i = ((int)floor($x / $step)) % count($lons);
    $j = ($i + 1) % count($lons);
    $out = [];
    foreach ($lo === $hi ? [$lo] : [$lo, $hi] as $la) { $out[] = [$la, $lons[$i]]; $out[] = [$la, $lons[$j]]; }
    return $out;
}

function voacap_target(float $lat, float $lon, array $corners, float $az, float $km): array
{
    $vals = [];
    foreach ($corners as $c) $vals[$c['lat'] . '_' . $c['lon']] = target_corner($c, $az, $km);
    $lats = array_values(array_unique(array_map(fn($c) => $c['lat'], $corners)));
    sort($lats);
    $rows = [];
    foreach ($lats as $la) {
        $pts = array_values(array_filter($corners, fn($c) => $c['lat'] == $la));
        usort($pts, fn($a, $b) => $a['lon'] <=> $b['lon']);
        if (count($pts) === 1) { $rows[] = $vals[$la . '_' . $pts[0]['lon']]; continue; }
        [$a, $b] = $pts;
        if (fmod(fmod($b['lon'] - $a['lon'], 360) + 360, 360) > 180) [$a, $b] = [$b, $a];
        $step = fmod(fmod($b['lon'] - $a['lon'], 360) + 360, 360);
        $f = fmod(fmod($lon - $a['lon'], 360) + 360, 360) / $step;
        $rows[] = mix(['t' => $vals[$la . '_' . $a['lon']]], ['t' => $vals[$la . '_' . $b['lon']]], clamp($f, 0, 1))['t'];
    }
    if (count($rows) === 1) return $rows[0];
    $f = clamp(($lat - $lats[0]) / ($lats[1] - $lats[0]), 0, 1);
    return mix(['t' => $rows[0]], ['t' => $rows[1]], $f)['t'];
}

function nowcast_target(float $lat, float $lon, float $now, array $stations, float $sfi, callable $kpAt, array $path,
                        ?array $tec = null): array
{
    return nowcast($lat, $lon, $now, $stations, $sfi, $kpAt, $path['points'], NOWCAST_PRIOR, NOWCAST_KIND[$path['class']], $tec);
}

// Bare i PHP-API-et (sjansen for QSO, lib/reliability.php): hvor mye av grålinjeløftet som gjelder, 0–1. Selve
// løftet i ratingen slår på og av ved grensene i GRAYLINE_ELEV og GRAYLINE_MIN_RATE, men sjansen skal ikke hoppe
// med det: 2. januar 2027 ga 160 m fra Oslo mot øst 93 % på 2000 km og 16 % på 2200 km kl. 06 UTC, fordi
// soloppgangen i målenden var forbi +3° på 2200 km (solhøyden endrer seg rundt 0,85° per 100 km). Vekten går derfor jevnt over ± GRAYLINE_SOFT grader rundt
// hver grense (og 1 °/t rundt kravet til endringstakt), så den er 0,5 akkurat der ratingen skifter.
const GRAYLINE_SOFT = 3.0;

function gl_ramp(float $x, float $a, float $b): float { return clamp(($x - $a) / ($b - $a), 0.0, 1.0); }

/** Hvor mye enden ved ($lat, $lon) er i gråsonen (0–1), jevnt over grensene i grayline(). */
function grayline_weight(float $lat, float $lon, float $t): float
{
    $e = sun_elev($lat, $lon, $t);
    [$lo, $hi] = GRAYLINE_ELEV;
    $w = gl_ramp($e, $lo - GRAYLINE_SOFT, $lo + GRAYLINE_SOFT) * (1 - gl_ramp($e, $hi - GRAYLINE_SOFT, $hi + GRAYLINE_SOFT));
    if ($w <= 0) return 0.0;
    $rate = abs((sun_elev($lat, $lon, $t + 600) - sun_elev($lat, $lon, $t - 600)) * 3);
    return $w * gl_ramp($rate, GRAYLINE_MIN_RATE - 0.5, GRAYLINE_MIN_RATE + 0.5);
}

/** Hvor mørk den andre enden er for grålinja (1 under GRAYLINE_ELEV[1], jevnt ned til 0). */
function grayline_dark(float $lat, float $lon, float $t): float
{
    $hi = GRAYLINE_ELEV[1];
    return 1 - gl_ramp(sun_elev($lat, $lon, $t), $hi - GRAYLINE_SOFT, $hi + GRAYLINE_SOFT);
}

/** Vekten 0–1 for grålinjeløftet på stien mot målet: den enden som er mest i gråsonen mens den andre er mørk. */
function target_grayline_weight(float $lat, float $lon, float $tlat, float $tlon, float $t): float
{
    return max(grayline_weight($lat, $lon, $t) * grayline_dark($tlat, $tlon, $t),
        grayline_weight($tlat, $tlon, $t) * grayline_dark($lat, $lon, $t));
}

/** Gråsone på stien mot målet (som target_grayline i model.py). */
function target_grayline(float $lat, float $lon, float $tlat, float $tlon, float $t): array
{
    $here = grayline($lat, $lon, $t); $there = grayline($tlat, $tlon, $t);
    $out = [];
    if ($here && sun_elev($tlat, $tlon, $t) <= GRAYLINE_ELEV[1]) $out[] = ['end' => 'here'] + $here;
    if ($there && sun_elev($lat, $lon, $t) <= GRAYLINE_ELEV[1]) $out[] = ['end' => 'target'] + $there;
    return $out;
}

/** Legger prognosen mot målet inn som paths.target i hvert steg (som add_target i model.py). */
function add_target(array $hours, float $lat, float $lon, array $path, float $sfi, callable $kpAt, $correction = 1.0,
                    ?array $vtarget = null, ?float $voacapSfi = null, ?array $events = null, ?array $calibration = null,
                    ?array $station = null, bool $trace = false): array
{
    if (!$hours) return $hours;
    $ev = $events ?? [];
    $ground = $path['ground'] ?? null;
    if ($path['class'] === 'nvis') {
        // Samme rating som nær-avstanden, men MUF for akkurat denne strekningen (short_hop),
        // sporadisk E for akkurat denne avstanden og bakkebølgen.
        $mid = $path['points'][0];
        $gm = geomag_lat((float)$mid[0], (float)$mid[1]);
        foreach ($hours as &$h) {
            $nv = $h['paths']['nvis'];
            $h['paths']['target'] = short_hop($nv, (float)$path['km'], $gm)
                + ['luf' => $nv['luf'], 'bands' => $nv['bands']];
            if ($trace && isset($nv['snr'])) {
                // Se trace under; her fra forecast(..., trace: true) for nærstien.
                $t = parse_time($h['time']);
                // Ratingen før dempningen (nordlys, PCA, flare): tapet trekkes fra SNR i stedet (trace.abs).
                $abs = $nv['trace']['abs'] ?? [];
                $h['paths']['target']['trace'] = ['snr' => $nv['snr'],
                    'offs' => calibration_offsets($calibration, $lat, $lon, $t, $kpAt($t))['nvis'] ?? [],
                    'r0' => array_combine(array_keys($nv['bands']),
                        array_map(fn($x, $n) => $x['rating'] + ($abs[$n][1] ?? 0), $nv['bands'], array_keys($nv['bands']))),
                    'abs' => $abs] + array_intersect_key($nv['trace'] ?? [], ['luf0' => 1, 'luf_day' => 1]);
            }
            if (!empty($nv['absorb'])) {
                $h['paths']['target']['absorb'] = ['k' => $nv['absorb']['k'][0], 'cause' => $nv['absorb']['cause']];
            }
            $t = parse_time($h['time']);
            $h['paths']['target'] = apply_es($h['paths']['target'], [$mid], $t, (float)$path['km'], $mid, $ev);
            $h['paths']['target'] = apply_groundwave($h['paths']['target'], (float)$path['km'], $ground, $lat, $lon, $t,
                station_at($station, $lat, $lon, $t, [(float)$path['lat'], (float)$path['lon']]), $calibration);
        }
        unset($h);
        return $hours;
    }
    $p = null;
    foreach (PATHS as $x) if ($x['id'] === $path['class']) $p = $x;
    $t0 = parse_time($hours[0]['time']);
    $hopPts = $path['hop_points'];
    $dpts = [target_absorption_points($lat, $lon, $path)];
    $passes = TARGET_PASSES_PER_HOP * $path['hops'];
    $ov = ovation_usable($ev['ovation'] ?? null, $t0);
    foreach ($hours as &$h) {
        $t = parse_time($h['time']);
        $ahead = ($t - $t0) / 3600;
        $kp = $kpAt($t);
        $c = correction_at($correction, $ahead, $t);
        $best = null;
        foreach ($path['points'] as $q) {
            $fo = iono($q[0], $q[1], $t, $sfi, $kp)['fof2'] * $c;
            if ($best === null || $fo < $best[1]) $best = [$q, $fo];
        }
        $floor = target_short_floor($path, $h['paths']['nvis'] ?? null);
        $muf = short_floor_muf($best[1] * $path['m'], $floor);
        // Dempningen i D-laget skjer der strålen krysser det, to steder per hopp (ikke midt på hoppet),
        // så LUF ikke hopper når ett hopp blir to og midtpunktet flytter seg.
        $absorption = max(array_map(fn($q) => iono($q[0], $q[1], $t, $sfi, $kp)['absorption'], $dpts[0]));
        $luf = $p['luf_base'] + $p['luf_day'] * $absorption;
        // Ekstra D-lagsdempning (nordlys, PCA, utbrudd) der strålen krysser D-laget.
        [$ks, $parts] = absorption_k((float)$passes, $dpts, $t, $ahead, $kp, $ev, subsolar_mlon($t), ovation_weight($ov, $t));
        $k = $ks[0];
        $st = station_at($station, $lat, $lon, $t, [(float)$path['lat'], (float)$path['lon']]);
        $bands = [];
        foreach (BANDS as $b) $bands[$b['name']] = ['rating' => rate($b['mhz'], $muf, $luf), 'es' => false];
        $pd = ['muf' => round2($muf), 'luf' => round2($luf), 'bands' => $bands];
        if ($vtarget) {
            $q = $best[0];
            $base = iono($q[0], $q[1], $t, $voacapSfi ?? $sfi, 0)['fof2'];
            $offs = calibration_target_offsets($calibration, $lat, $lon, $t, $kp, $p['id'], (float)$path['km']);
            $pd = voacap_path(voacap_hour($vtarget, $t), 0, $best[1] / $base, $pd, $offs, $trace, $st, false, null, $floor);
            if ($trace) {
                // Bare i PHP-API-et: SNR fra VOACAP før kalibrering og ratingen før justeringene under,
                // så lib/reliability.php kan regne sannsynligheten for QSO (fjernes før svaret sendes).
                $pd['trace'] = ['snr' => $pd['snr'], 'offs' => $offs ?? [], 'db' => $st['bands_db'] ?? null,
                    'r0' => array_map(fn($x) => $x['rating'], $pd['bands'])];
                unset($pd['snr']);
            }
        } else {
            $pd = apply_station_simple($pd, $st);
        }
        $ends = target_grayline($lat, $lon, (float)$path['lat'], (float)$path['lon'], $t);
        if ($ends) {
            $pd = apply_grayline($pd, $k >= ABSORB_REPORT_K);
            $pd['grayline_at'] = $ends;
            // Bånd som alt var på «Meget godt» får ikke trinnet, men SNR-tillegget skal med i sjansen for QSO.
            if (isset($pd['trace'])) $pd['trace']['gl'] = $pd['grayline'];
        }
        if (isset($pd['trace']) && $k < ABSORB_REPORT_K) {
            // Sjansen for QSO bruker vekten i stedet for trinnet (reliability.php), også like utenfor gråsonen.
            $glw = target_grayline_weight($lat, $lon, (float)$path['lat'], (float)$path['lon'], $t);
            if ($glw > 0) {
                foreach (BANDS as $b) {
                    if ($b['mhz'] <= GRAYLINE_MAX_MHZ && $b['mhz'] <= $pd['muf']) $pd['trace']['glw'][$b['name']] = $glw;
                }
            }
        }
        $mid = $hopPts[0];
        $esFade = $path['hops'] === 1 ? target_es_fade((float)$path['km']) : 0.0;
        if ($esFade > 0) $pd = apply_es($pd, [$mid], $t, (float)$path['km'], $mid, $ev, $esFade);
        $pd = apply_absorption($pd, $k, 1.0);
        if ($k >= ABSORB_REPORT_K) {
            $peakPart = max($parts);
            $pd['absorb'] = [
                'k' => (int)round($k, 0, PHP_ROUND_HALF_EVEN),
                'cause' => array_values(array_filter(ABSORB_CAUSES, fn($c) => $parts[$c] >= 0.3 * $peakPart)),
            ];
        }
        $h['paths']['target'] = apply_groundwave($pd, (float)$path['km'], $ground, $lat, $lon, $t, $st, $calibration);
    }
    unset($h);
    return $hours;
}
