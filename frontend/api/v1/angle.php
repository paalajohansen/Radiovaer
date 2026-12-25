<?php
/* Radiovær API v1: utstrålingsvinkel for en avstand og frekvens.
 *
 *   GET angle.php?km=418&mhz=1.853[&lat=59.91&lon=10.75 | &locator=JO59jw][&az=45][&time=2026-12-01T22:00Z]
 *   GET angle.php?locator=JO59jw&to=JO49hx&mhz=1.853   (avstand og retning regnes ut fra lokatorene)
 *   GET angle.php?locator=JO59jw&to=JO49hx&mhz=3.65&mode=ssb&power=100&antenna=dipole[&to_power=10&to_antenna=vertical]
 *
 * Med mode, power, gain/antenna, noise (din stasjon), to_power, to_gain/to_antenna (motstasjonen) eller
 * link=1 får svaret også station og link: ratingen og sjansen for QSO (reliability, 0–100 %) for
 * båndet frekvensen ligger i, på stien mot motstasjonen, på det tidspunktet, regnet med hele
 * prognosemodellen (som forecast.php med to=, se lib/reliability.php).
 *
 * Speiler frontend/angle.js (og de delene av frontend/model.js den bruker) linje for linje;
 * backend/tests/test_angle_parity.py sjekker at de svarer likt. Leser romvær og ionosonder
 * fra ../../data/ (indices.json og ionosondes.json), som deploy-jobben oppdaterer hver time.
 */

const R_EARTH = 6371.0;
const RAD = M_PI / 180;
const MIN_ELEV = 3;
const MAX_HOPS = 12;
const IONO_MAX_KM = 1500, IONO_MAX_AGE_H = 3, IONO_TAU_H = 6;
const J2000_MS = 946728000000; // Date.UTC(2000, 0, 1, 12)

function clampf($x, $a, $b) { return max($a, min($b, $x)); }
function r1($x) { return round($x * 10) / 10; }
function r2($x) { return round($x * 100) / 100; }
function js_round($x) { return (int)floor($x + 0.5); }

// ---------- Fra model.js ----------
function sun_cos($lat, $lon, $t) {
    $d = ($t - J2000_MS) / 864e5;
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

function geomag_lat($lat, $lon) {
    $pl = 80.7 * RAD; $pn = -72.7 * RAD;
    $s = sin($lat * RAD) * sin($pl) + cos($lat * RAD) * cos($pl) * cos($lon * RAD - $pn);
    return asin(clampf($s, -1, 1)) / RAD;
}

function ssn_from_sfi($sfi) {
    $a = 0.00089; $b = 0.728; $c = 63.7 - $sfi;
    return max(0, (-$b + sqrt(max(0, $b * $b - 4 * $a * $c))) / (2 * $a));
}

function day_of_year($t) {
    $y = (int)gmdate('Y', (int)floor($t / 1000));
    return (int)floor(($t - gmmktime(0, 0, 0, 12, 31, $y - 1) * 1000) / 864e5);
}

function iono($lat, $lon, $t, $sfi, $kp) {
    $r = ssn_from_sfi($sfi); $gm = abs(geomag_lat($lat, $lon));
    $num = 0; $den = 0;
    for ($k = 0; $k < 9; $k++) {
        $w = exp(-$k * 0.5 / 1.5);
        $num += $w * max(0, sun_cos($lat, $lon, $t - $k * 1800e3));
        $den += $w;
    }
    $daylight = $num / $den;
    $day = 5.0 + 0.043 * $r; $night = 2.3 + 0.012 * $r;
    $winter = -cos(2 * M_PI * (day_of_year($t) - 172) / 365.25) * ($lat >= 0 ? 1 : -1);
    if (abs($lat) > 25) {
        $day *= 1 + 0.12 * $winter * min(1, $r / 120);
        $night *= 1 - 0.08 * $winter;
    }
    $latFactor = 1 + 0.25 * exp(-pow(($gm - 15) / 12, 2)) - 0.3 * clampf(($gm - 55) / 35, 0, 1);
    $fof2 = ($night + ($day - $night) * pow(min(1, $daylight / 0.5), 0.3)) * $latFactor;
    $fof2 *= 1 - 0.045 * max(0, $kp - 3) * (0.4 + $gm / 90);
    $c0 = sun_cos($lat, $lon, $t);
    $absorption = pow(max(0, $c0), 0.75) * (1 + 0.0037 * $r) / 1.37;
    return ['fof2' => $fof2, 'absorption' => $absorption, 'sunCos' => $c0, 'ssn' => $r];
}

function distance_km($lat1, $lon1, $lat2, $lon2) {
    $p1 = $lat1 * RAD; $p2 = $lat2 * RAD;
    $a = pow(sin(($p2 - $p1) / 2), 2) + cos($p1) * cos($p2) * pow(sin(($lon2 - $lon1) * RAD / 2), 2);
    return 2 * 6371 * asin(sqrt(clampf($a, 0, 1)));
}

function destination($lat, $lon, $az, $km) {
    $d = $km / 6371; $p1 = $lat * RAD; $l1 = $lon * RAD; $a = $az * RAD;
    $p2 = asin(sin($p1) * cos($d) + cos($p1) * sin($d) * cos($a));
    $l2 = $l1 + atan2(sin($a) * sin($d) * cos($p1), cos($d) - sin($p1) * sin($p2));
    return [$p2 / RAD, fmod(fmod($l2 / RAD + 540, 360) + 360, 360) - 180];
}

function parse_ms($s) {
    $ts = strtotime($s);
    return $ts === false ? null : $ts * 1000.0;
}

// ---------- Fra angle.js ----------
function kp_at($live, $t) {
    $kp = isset($live['kp_now']) && $live['kp_now'] !== null ? $live['kp_now'] : 2;
    $best = -INF;
    foreach (($live['kp_series'] ?? []) as $s) {
        $ts = parse_ms($s['time']);
        if ($ts !== null && $ts <= $t && $ts > $best) { $best = $ts; $kp = $s['kp']; }
    }
    return $kp;
}

function layers_at($lat, $lon, $t, $sfi, $kp, $stations, $nowMs) {
    $io = iono($lat, $lon, $t, $sfi, $kp); $c = $io['sunCos']; $ssn = $io['ssn'];
    $num = 0; $den = 0; $hnum = 0; $hden = 0; $used = [];
    $near = abs($t - $nowMs) / 3600e3;
    foreach (($stations ?? []) as $st) {
        if (!isset($st['fof2']) || $st['fof2'] === null) continue;
        $ts = parse_ms($st['time']);
        if ($ts === null) continue;
        $age = ($nowMs - $ts) / 3600e3;
        $km = distance_km($lat, $lon, $st['lat'], $st['lon']);
        if ($km > IONO_MAX_KM || !($age >= -0.25 && $age <= IONO_MAX_AGE_H)) continue;
        $w = (isset($st['cs']) && $st['cs'] !== null ? $st['cs'] : 50) / 100 / (1 + pow($km / 500, 2));
        $model = iono($st['lat'], $st['lon'], $ts, $sfi, $kp)['fof2'];
        $num += $w * log($st['fof2'] / $model); $den += $w;
        if (isset($st['hmf2']) && $st['hmf2'] !== null) { $hnum += $w * $st['hmf2']; $hden += $w; }
        $used[] = $st['code'];
    }
    $factor = $den > 0 ? clampf(exp($num / ($den + 0.3)), 0.5, 1.8) : 1;
    $factor = pow($factor, exp(-$near / IONO_TAU_H));
    $fof2 = $io['fof2'] * $factor;
    $day = clampf(($c + 0.1) / 0.4, 0, 1);
    $measured = $hden > 0 && $near <= IONO_MAX_AGE_H;
    $hmf2 = $measured ? $hnum / $hden : 320 - 50 * $day;
    $foe = $c > 0 ? max(0.6, 0.9 * pow((180 + 1.44 * $ssn) * $c, 0.25)) : 0.6;
    $fof1 = $c > 0.3 ? (4.3 + 0.01 * $ssn) * pow($c, 0.2) : null;
    if ($fof1 !== null && $fof1 >= 0.9 * $fof2) $fof1 = null;
    $layers = [['name' => 'E', 'fo' => r2($foe), 'hm' => 110, 'ym' => 20]];
    if ($fof1 !== null) $layers[] = ['name' => 'F1', 'fo' => r2($fof1), 'hm' => 190, 'ym' => 40];
    $hm = js_round($hmf2);
    $layers[] = ['name' => 'F2', 'fo' => r2($fof2), 'hm' => $hm, 'ym' => min(100, $hm - 140)];
    return [
        'layers' => $layers, 'sun_cos' => r2($c), 'absorption' => r2($io['absorption']), 'ssn' => js_round($ssn),
        'ionosondes' => $used, 'hmf2_measured' => $measured,
    ];
}

function elevation($hopKm, $h) {
    $th = $hopKm / (2 * R_EARTH);
    return atan2(cos($th) - R_EARTH / (R_EARTH + $h), sin($th)) / RAD;
}

function cos_inc($beta, $hAt) {
    $s = R_EARTH * cos($beta * RAD) / (R_EARTH + $hAt);
    return sqrt(max(0, 1 - $s * $s));
}

function retardation($L, $a) { return $L['ym'] * (log((1 + $a) / (1 - $a)) / $a - 2); }

function solve_hop($L, $below, $hopKm, $f) {
    $hb = $L['hm'] - $L['ym']; $hv = $hb + 0.5 * $L['ym'];
    for ($i = 0; $i < 80; $i++) {
        $beta = elevation($hopKm, $hv);
        if ($beta < 0) return null;
        $fv = $f * cos_inc($beta, $hv);
        $rr = $fv / $L['fo'];
        if ($rr >= 0.999 || $hv > $L['hm'] + 4 * $L['ym']) return ['status' => 'penetrates', 'elevation' => $beta];
        $retard = 0;
        foreach ($below as $B) {
            $a = $B['fo'] / ($f * cos_inc($beta, $B['hm']));
            if ($a < 0.999) $retard += retardation($B, $a);
        }
        $next = $hb + $L['ym'] * ($rr / 2) * log((1 + $rr) / (1 - $rr)) + $retard;
        if (abs($next - $hv) < 0.02) { $hv = $next; break; }
        $hv = 0.5 * ($hv + $next);
    }
    $beta = elevation($hopKm, $hv);
    $fv = $f * cos_inc($beta, $hv); $rr = min($fv / $L['fo'], 0.999);
    $real = $L['hm'] - $L['ym'] * sqrt(1 - $rr * $rr);
    $screen = null;
    foreach ($below as $B) {
        if ($screen === null && $f * cos_inc($beta, $B['hm']) < $B['fo']) $screen = $B['name'];
    }
    return [
        'status' => $screen !== null ? 'screened' : 'ok', 'screened_by' => $screen, 'elevation' => $beta,
        'elevation_real' => elevation($hopKm, $real), 'virtual_height' => $hv, 'real_height' => $real, 'fv' => $fv,
    ];
}

function mode_muf($L, $below, $hopKm) {
    $lo = $L['fo']; $hi = $L['fo'] * 12;
    for ($i = 0; $i < 40; $i++) {
        $mid = ($lo + $hi) / 2; $s = solve_hop($L, $below, $hopKm, $mid);
        if ($s !== null && $s['status'] !== 'penetrates') $lo = $mid; else $hi = $mid;
    }
    return $lo;
}

function compute_modes($km, $mhz, $layers) {
    $modes = [];
    foreach ($layers as $idx => $L) {
        $below = array_slice($layers, 0, $idx); $found = 0;
        for ($n = 1; $n <= MAX_HOPS && $found < 2; $n++) {
            $hop = $km / $n;
            $s = solve_hop($L, $below, $hop, $mhz);
            if ($s === null || $s['elevation'] < MIN_ELEV) continue;
            $found++;
            $m = ['layer' => $L['name'], 'hops' => $n, 'hop_km' => js_round($hop), 'status' => $s['status'], 'muf' => r2(mode_muf($L, $below, $hop))];
            if ($s['status'] !== 'penetrates') {
                $m['elevation'] = r1($s['elevation']); $m['elevation_real_height'] = r1($s['elevation_real']);
                $m['virtual_height'] = js_round($s['virtual_height']); $m['real_height'] = js_round($s['real_height']);
                if ($s['screened_by'] !== null) $m['screened_by'] = $s['screened_by'];
            }
            $modes[] = $m;
            if ($s['status'] === 'penetrates') break;
        }
    }
    $ok = array_values(array_filter($modes, function ($m) { return $m['status'] === 'ok'; }));
    usort($ok, function ($a, $b) { return ($a['hops'] - $b['hops']) ?: ($a['elevation'] <=> $b['elevation']); });
    return ['modes' => $modes, 'best' => $ok ? $ok[0] : null];
}

function takeoff($o) {
    $mid = [$o['lat'], $o['lon']];
    if (isset($o['az']) && $o['az'] !== null) $mid = destination($o['lat'], $o['lon'], $o['az'], $o['km'] / 2);
    $kp = kp_at($o['live'], $o['t']);
    $sfi = !empty($o['live']['sfi']) ? $o['live']['sfi'] : 140;
    $lay = layers_at($mid[0], $mid[1], $o['t'], $sfi, $kp, $o['stations'], $o['now']);
    $res = compute_modes($o['km'], $o['mhz'], $lay['layers']);
    return [
        'km' => $o['km'] + 0, 'mhz' => $o['mhz'] + 0, 'time' => gmdate('Y-m-d\TH:i:s\Z', (int)floor($o['t'] / 1000)),
        'from' => ['lat' => r2($o['lat']), 'lon' => r2($o['lon']), 'locator' => to_locator($o['lat'], $o['lon'])],
        'az' => isset($o['az']) && $o['az'] !== null ? r1($o['az']) : null,
        'reflection_point' => ['lat' => r2($mid[0]), 'lon' => r2($mid[1])], 'sfi' => $sfi, 'kp' => $kp,
        'layers' => $lay['layers'], 'sun_cos' => $lay['sun_cos'], 'absorption' => $lay['absorption'], 'ionosondes' => $lay['ionosondes'],
        'hmf2_measured' => $lay['hmf2_measured'], 'modes' => $res['modes'], 'best' => $res['best'],
    ];
}

function locator_to_latlon($loc) {
    $u = strtoupper(trim((string)$loc));
    if (!preg_match('/^[A-R]{2}[0-9]{2}([A-X]{2}([0-9]{2})?)?$/', $u)) return null;
    $lon = (ord($u[0]) - 65) * 20 - 180 + (int)$u[2] * 2; $lat = (ord($u[1]) - 65) * 10 - 90 + (int)$u[3];
    $dlon = 2; $dlat = 1;
    if (strlen($u) >= 6) { $dlon = 2 / 24; $dlat = 1 / 24; $lon += (ord($u[4]) - 65) * $dlon; $lat += (ord($u[5]) - 65) * $dlat; }
    if (strlen($u) === 8) { $dlon /= 10; $dlat /= 10; $lon += (int)$u[6] * $dlon; $lat += (int)$u[7] * $dlat; }
    return [$lat + $dlat / 2, $lon + $dlon / 2];
}

function to_locator($lat, $lon) {
    $lo = clampf($lon + 180, 0, 359.9999); $la = clampf($lat + 90, 0, 179.9999);
    return chr(65 + (int)floor($lo / 20)) . chr(65 + (int)floor($la / 10)) .
        (int)floor(fmod($lo, 20) / 2) . (int)floor(fmod($la, 10)) .
        chr(97 + (int)floor(fmod($lo, 2) * 12)) . chr(97 + (int)floor(fmod($la, 1) * 24));
}

function bearing($lat1, $lon1, $lat2, $lon2) {
    $p1 = $lat1 * RAD; $p2 = $lat2 * RAD; $dl = ($lon2 - $lon1) * RAD;
    $b = atan2(sin($dl) * cos($p2), cos($p1) * sin($p2) - sin($p1) * cos($p2) * cos($dl)) / RAD;
    return fmod($b + 360, 360);
}

// ---------- HTTP ----------
function read_json($path) {
    $raw = @file_get_contents($path);
    $d = $raw === false ? null : json_decode($raw, true);
    return is_array($d) ? $d : null;
}

function fail($code, $msg) {
    http_response_code($code);
    echo json_encode(['api_version' => 1, 'error' => $msg], JSON_UNESCAPED_UNICODE);
    exit;
}

function num_param($name, $min, $max, $required) {
    if (!isset($_GET[$name]) || $_GET[$name] === '') {
        if ($required) fail(400, "Mangler parameteren $name.");
        return null;
    }
    $v = str_replace(',', '.', $_GET[$name]);
    if (!is_numeric($v) || (float)$v < $min || (float)$v > $max) fail(400, "$name må være et tall mellom $min og $max.");
    return (float)$v;
}

/**
 * Ratingen for forbindelsen: båndet nærmest frekvensen, på stien mot motstasjonen (to, eller
 * az og km), i halvtimen som inneholder tidspunktet. Uten retning brukes avstandsklassen.
 */
function angle_link($dataDir, $lat, $lon, $to, $az, $km, $mhz, $t, $now, $station) {
    $band = null; $bi = null; $bestd = INF;
    foreach (Radiovaer\BANDS as $i => $b) {
        $d = abs(log($mhz / $b['mhz']));
        if ($d < $bestd) { $bestd = $d; $band = $b['name']; $bi = $i; }
    }
    if ($bestd > log(1.1)) return ['band' => null, 'reason' => 'Frekvensen ligger ikke i et bånd modellen regner på (160–6 m).'];
    $nowS = (int)floor($now / 1000); $tS = (int)floor($t / 1000);
    if ($tS < $nowS - 1800) return ['band' => $band, 'reason' => 'Prognosen gjelder bare fra nå og 72 timer framover.'];
    $target = null;
    // Motstasjonens lokator uavrundet, som i forecast.php (to i svaret er avrundet til 0,01°),
    // så avstanden og MUF for strekningen blir de samme.
    if ($to !== null) $target = locator_to_latlon($to['locator']) ?? [$to['lat'], $to['lon']];
    elseif ($az !== null) $target = destination($lat, $lon, $az, $km);
    $steps = max(1, min(144, (int)floor(($tS - intdiv($nowS, 3600) * 3600) / 1800) + 2));
    try {
        $fc = Radiovaer\forecast_run(realpath($dataDir) ?: $dataDir, (float)$lat, (float)$lon, $nowS, $steps, 30, $target, $station);
    } catch (RuntimeException $e) {
        return ['band' => $band, 'reason' => $e->getMessage()];
    }
    $h = $fc['hours'][0];
    foreach ($fc['hours'] as $x) if (Radiovaer\parse_time($x['time']) <= $tS) $h = $x;
    $pid = $target !== null ? 'target' : Radiovaer\target_class((float)$km);
    $pd = $h['paths'][$pid];
    // Bare km på kort hold: MUF for akkurat denne avstanden, som for et mål (short_hop i lib/model.php).
    if ($pid === 'nvis') $pd = Radiovaer\short_hop($pd, (float)$km, Radiovaer\geomag_lat((float)$lat, (float)$lon)) + $pd;
    $b = $pd['bands'][$band];
    $cls = $pid === 'target' ? ($fc['target']['class'] ?? null) : $pid;
    // Kort hold: prosenten regner med at båndet går til MUF + ekstra (lært av WSPR og ringqso).
    $mx = $cls === 'nvis' && !$b['es'] ? Radiovaer\nvis_extra($band, $pd['muf_extra'] ?? null) : null;
    // Uten retning (bare km): sjansen er p_open ganget med sjansen for at frekvensen er under MUF.
    if (!isset($b['rel']) && isset($b['p_open'])) {
        $m = $b['es'] ? 1.0 : Radiovaer\rel_muf((float)$pd['muf'], (float)$mhz, $cls === 'nvis' ? $band : null, $pd['muf_extra'] ?? null);
        $b['rel'] = (int)round(clampf($b['p_open'] * $m, 1, 99));
        $r = (int)$b['rating'];
        $b['rel_basis'] = Radiovaer\rel_basis($b, [$b['p_open'] / 100 * $m, null], null, $r, $m, Radiovaer\SNR_LEVELS, 1.0, (float)$pd['muf'], (float)$mhz);
    }
    return [
        'band' => $band, 'band_mhz' => Radiovaer\BANDS[$bi]['mhz'], 'time' => $h['time'], 'path' => $pid,
        'rating' => $b['rating'], 'reliability' => $b['rel'] ?? null, 'reliability_basis' => $b['rel_basis'] ?? null,
        'snr' => $pd['snr'][$band] ?? null, 'snr_required' => $pd['snr_required'] ?? null,
        'p' => $b['p'] ?? null, 'p_open' => $b['p_open'] ?? null, 'es' => $b['es'] ?? false,
        'muf' => $pd['muf'], 'luf' => $pd['luf'],
        'muf_o' => $pd['muf_o'] ?? null,
        'muf_extra' => $mx !== null ? [round($mx[0], 2), round($mx[1], 2)] : null,
        'muf_limit' => $mx !== null ? round((float)$pd['muf'] + $mx[0], 2) : null,
        'km' => $fc['target']['km'] ?? (int)round($km), 'voacap' => $target !== null ? ($fc['target']['voacap'] ?? false) : $fc['voacap'],
        'spots' => $fc['spots']['time'] ?? null,
    ];
}

// Testene laster bare funksjonene (RADIOVAER_ANGLE_TEST=1 fra kommandolinja).
if (!(PHP_SAPI === 'cli' && getenv('RADIOVAER_ANGLE_TEST'))) {
    header('Content-Type: application/json; charset=utf-8');
    header('Access-Control-Allow-Origin: *');
    header('Cache-Control: public, max-age=300');
    $mhz = num_param('mhz', 0.5, 60, true);
    $lat = num_param('lat', -90, 90, false);
    $lon = num_param('lon', -180, 180, false);
    if (($lat === null) !== ($lon === null)) fail(400, 'Oppgi både lat og lon, eller ingen av dem.');
    if (isset($_GET['locator']) && $_GET['locator'] !== '') {
        if ($lat !== null) fail(400, 'Oppgi enten locator eller lat/lon, ikke begge.');
        $p = locator_to_latlon($_GET['locator']);
        if ($p === null) fail(400, 'locator må være en Maidenhead-lokator med 4, 6 eller 8 tegn, f.eks. JO59 eller JO59jw.');
        [$lat, $lon] = $p;
    }
    $lat = $lat ?? 59.91; $lon = $lon ?? 10.75;
    $km = num_param('km', 10, 20000, false);
    $az = num_param('az', 0, 360, false);
    $to = null;
    if (isset($_GET['to']) && $_GET['to'] !== '') {
        $q = locator_to_latlon($_GET['to']);
        if ($q === null) fail(400, 'to må være en Maidenhead-lokator med 4, 6 eller 8 tegn, f.eks. JO49 eller JO49hx.');
        $to = ['lat' => r2($q[0]), 'lon' => r2($q[1]), 'locator' => strtoupper(trim($_GET['to']))];
        if ($km === null) $km = distance_km($lat, $lon, $q[0], $q[1]);
        if ($az === null) $az = bearing($lat, $lon, $q[0], $q[1]);
    }
    if ($km === null) fail(400, 'Mangler parameteren km (eller to med motstasjonens lokator).');
    if ($km < 10 || $km > 20000) fail(400, 'Avstanden må være mellom 10 og 20000 km.');
    $km = r1($km);
    $now = floor(microtime(true) * 1000);
    $t = $now;
    if (isset($_GET['time']) && $_GET['time'] !== '') {
        $t = parse_ms($_GET['time']);
        if ($t === null) fail(400, 'time må være en ISO 8601-tid, f.eks. 2026-12-01T22:00Z.');
        if (abs($t - $now) > 72 * 3600e3) fail(400, 'time må ligge innenfor 72 timer fra nå.');
    }
    $data = __DIR__ . '/../../data/';
    $live = read_json($data . 'indices.json') ?? ['sfi' => 140, 'kp_now' => 2, 'kp_series' => []];
    $iono = read_json($data . 'ionosondes.json');
    $out = takeoff([
        'lat' => $lat, 'lon' => $lon, 'az' => $az, 'km' => $km, 'mhz' => $mhz,
        't' => $t, 'now' => $now, 'live' => $live, 'stations' => $iono['stations'] ?? [],
    ]);
    if ($to !== null) $out['to'] = $to;
    // Din stasjon og motstasjonen: modus, effekt og antenne. Da får svaret også link, ratingen
    // for denne forbindelsen fra prognosemodellen (lib/forecast_run.php).
    require_once __DIR__ . '/lib/forecast_run.php';
    [$station, $err] = Radiovaer\station_query($_GET, (float)$mhz);
    if ($err !== null) fail(400, $err);
    $wantLink = !empty($_GET['link']) && $_GET['link'] !== '0';
    if ($station !== null || $wantLink) {
        $out['station'] = $station;
        $out['link'] = angle_link($data, $lat, $lon, $to, $az, $km, $mhz, $t, $now, $station);
    }
    echo json_encode(['api_version' => 1, 'generated_at' => gmdate('Y-m-d\TH:i:s\Z')] + $out,
        JSON_UNESCAPED_UNICODE | JSON_PRESERVE_ZERO_FRACTION);
}
