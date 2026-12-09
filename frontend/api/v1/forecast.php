<?php
/* Prognose for ett sted, regnet på serveren.
 *
 *   GET forecast.php?lat=59.91&lon=10.75[&steps=96&step=30][&to=FN31pr | &to=40.7,-74.0]
 *                   [&mode=ft8|cw|ssb][&power=W][&gain=dBi]
 *
 * step er minutter per steg (60 eller 30, standard 30) og steps antall steg (standard 48 timer).
 * to er et mål (lokator eller «lat,lon»); da får hvert steg også paths.target, prognosen
 * langs storsirkelen mot målet, og svaret får target med avstand, retning og hopp, og
 * target.spots med det spotparene mellom stedet og målet viser (som spots.obs, per bånd).
 * mode, power og gain er din stasjon (modus, effekt i watt og antennegevinst i dBi); da
 * regnes ratingene for den i stedet for standardstasjonen (100 W, 2 dBi, blandede krav),
 * og svaret får station med justeringen (se station_profile i model.py).
 *
 * Bruker de samme dataene som nettsiden (data/indices.json, ionosondes.json og
 * VOACAP-tabellene fra timesjobben), men faktiske spotter som er høyst 10 minutter
 * gamle (WSPR, PSKReporter, Reverse Beacon Network og DX-cluster), ionosondemålinger som er høyst 5 minutter gamle (lib/ionosonde.php), solvind ved L1 som
 * er høyst 5 minutter gammel (lib/solarwind.php, hever Kp de nærmeste timene ved storm), det nyeste TEC-kartet fra GNSS (lib/tec.php) og
 * kalibreringen mot WSPR over tid (data/calib/calibration.json). Svaret har samme form
 * som prognosen i nettleseren (model.js). Hvert bånd har også "p" og "p_open": hvor sikker
 * ratingen er, i prosent (se apply_confidence i model.py).
 */
declare(strict_types=1);

require __DIR__ . '/lib/model.php';
require __DIR__ . '/lib/wspr.php';
require __DIR__ . '/lib/spots.php';
require __DIR__ . '/lib/ionosonde.php';
require __DIR__ . '/lib/solarwind.php';
require __DIR__ . '/lib/tec.php';

use Radiovaer as M;

header('Content-Type: application/json; charset=utf-8');
header('Access-Control-Allow-Origin: *');

function fail(int $code, string $msg): void
{
    http_response_code($code);
    echo json_encode(['error' => $msg], JSON_UNESCAPED_UNICODE);
    exit;
}

function read_json(string $path): ?array
{
    $s = @file_get_contents($path);
    return $s === false ? null : json_decode($s, true);
}

$lat = filter_input(INPUT_GET, 'lat', FILTER_VALIDATE_FLOAT);
$lon = filter_input(INPUT_GET, 'lon', FILTER_VALIDATE_FLOAT);
$stepMin = filter_input(INPUT_GET, 'step', FILTER_VALIDATE_INT, ['options' => ['default' => 30]]);
if ($stepMin !== 30 && $stepMin !== 60) fail(400, 'step må være 30 eller 60.');
$steps = filter_input(INPUT_GET, 'steps', FILTER_VALIDATE_INT,
    ['options' => ['default' => 48 * 60 / $stepMin, 'min_range' => 1, 'max_range' => 72 * 60 / $stepMin]]);
if ($lat === null || $lat === false || $lon === null || $lon === false || abs($lat) > 90 || abs($lon) > 180) {
    fail(400, 'Oppgi lat (−90–90) og lon (−180–180).');
}
if ($steps === false) fail(400, 'steps er for mange (høyst 72 timer).');

/** Mål som Maidenhead-lokator (4, 6 eller 8 tegn, midten av ruta) eller «lat,lon». */
function parse_target(string $q): ?array
{
    $q = trim($q);
    if (preg_match('/^(-?\d+(?:\.\d+)?)\s*[,;]\s*(-?\d+(?:\.\d+)?)$/', $q, $m)) {
        $la = (float)$m[1]; $lo = (float)$m[2];
        return abs($la) <= 90 && abs($lo) <= 180 ? [$la, $lo] : null;
    }
    $u = strtoupper($q);
    if (!preg_match('/^[A-R]{2}[0-9]{2}([A-X]{2}([0-9]{2})?)?$/', $u)) return null;
    $lon = (ord($u[0]) - 65) * 20 - 180 + (int)$u[2] * 2; $lat = (ord($u[1]) - 65) * 10 - 90 + (int)$u[3];
    $dlon = 2; $dlat = 1;
    if (strlen($u) >= 6) { $dlon = 2 / 24; $dlat = 1 / 24; $lon += (ord($u[4]) - 65) * $dlon; $lat += (ord($u[5]) - 65) * $dlat; }
    if (strlen($u) === 8) { $dlon /= 10; $dlat /= 10; $lon += (int)$u[6] * $dlon; $lat += (int)$u[7] * $dlat; }
    return [$lat + $dlat / 2, $lon + $dlon / 2];
}
$target = null;
$to = filter_input(INPUT_GET, 'to');
if ($to !== null && $to !== false && $to !== '') {
    $target = parse_target((string)$to);
    if (!$target) fail(400, 'to må være en lokator (for eksempel FN31pr) eller «lat,lon».');
}

// Din stasjon: modus, effekt og antenne. Uten noen av dem gjelder standardstasjonen.
$station = null;
$mode = filter_input(INPUT_GET, 'mode');
$power = filter_input(INPUT_GET, 'power');
$gain = filter_input(INPUT_GET, 'gain');
$num = fn($v) => ($v === null || $v === false || $v === '') ? null : (is_numeric(str_replace(',', '.', (string)$v)) ? (float)str_replace(',', '.', (string)$v) : false);
$mode = ($mode === null || $mode === false || $mode === '' || strtolower((string)$mode) === 'standard') ? null : strtolower((string)$mode);
if ($mode !== null && !isset(M\MODE_LEVELS[$mode])) fail(400, 'mode må være ft8, cw eller ssb.');
$powerW = $num($power);
if ($powerW === false || ($powerW !== null && ($powerW < M\STATION_POWER[0] || $powerW > M\STATION_POWER[1]))) {
    fail(400, 'power er effekt i watt (0,1–1500).');
}
$gainDbi = $num($gain);
if ($gainDbi === false || ($gainDbi !== null && ($gainDbi < M\STATION_GAIN[0] || $gainDbi > M\STATION_GAIN[1]))) {
    fail(400, 'gain er antennegevinst i dBi (−20–20).');
}
$station = M\station_profile($mode, $powerW, $gainDbi);

$dataDir = realpath(__DIR__ . '/../../data') ?: __DIR__ . '/../../data';
$live = read_json("$dataDir/indices.json");
if (!$live) fail(503, 'Romværdata mangler.');
$now = time();

$kpAt = M\kp_with_estimate(M\kp_from_series($live['kp_series'] ?? [], (float)$live['kp_now']), $live['kp_estimate'] ?? null);
// Solvinden ved L1 (hentet direkte, høyst 5 minutter gammel) hever Kp de nærmeste timene
// når en storm er på vei, 30–60 minutter før den når jorda (lib/solarwind.php).
[$sw, $swsrc] = M\solarwind_latest($live['solar_wind'] ?? null, (float)$now);
$kpAt = M\kp_with_solarwind($kpAt, $sw, (float)$now);
$sfi = (float)$live['sfi'];
$events = ['xray' => $live['xray']['flux'] ?? null, 'protons' => $live['protons']['flux'] ?? null];
if (!empty($live['es']['cells'])) $events['es'] = $live['es']['cells'];
// Nordlysvarselet (OVATION) gir nordlysovalen de nærmeste timene; uten det regnes den fra Kp.
$ovation = read_json("$dataDir/ovation.json");
if ($ovation) $events['ovation'] = $ovation;

// Ionosonder: én justering per avstand, regnet der signalet reflekteres, med
// døgnprofil for timene framover (se nowcast() og correction_at() i model.py).
// TEC-kartet fra GNSS fyller inn mellom ionosondene (kalibrert mot dem, se tec_field()).
[$stations, $isrc, $itime] = M\ionosonde_stations($dataDir, $now);
[$tecGrid, $tecSrc] = M\tec_latest($dataDir, $now);
$tec = M\tec_field($tecGrid, $stations);
$nc = M\nowcast_paths($lat, $lon, $now, $stations, $sfi, $kpAt, $tec);
$corr = $nc;
$measured = array_keys(array_filter($nc, fn($n) => count($n['stations']) > 0 || !empty($n['tec'])));

// VOACAP: de to breddegradsradene rundt stedet.
$vc = null; $vsfi = null;
$meta = read_json("$dataDir/voacap/meta.json");
if ($meta) {
    $lats = $meta['lats'];
    $lo = $lats[0]; $hi = $lats[count($lats) - 1];
    foreach ($lats as $l) if ($l <= $lat) $lo = $l;
    for ($i = count($lats) - 1; $i >= 0; $i--) if ($lats[$i] >= $lat) $hi = $lats[$i];
    $pick = ($lo === $hi || $lat < $lats[0]) ? [$lo] : ($lat > $lats[count($lats) - 1] ? [$hi] : [$lo, $hi]);
    $rows = array_map(fn($l) => read_json("$dataDir/voacap/lat$l.json"), $pick);
    if (!in_array(null, $rows, true)) {
        $vc = M\voacap_at($lat, $lon, $rows);
        $vsfi = M\sfi_from_ssn((float)$meta['ssn']);
    }
}

// Kalibreringen mot WSPR over tid (lib/calib.php, regnes ut én gang i døgnet på serveren).
$cal = read_json("$dataDir/calib/calibration.json");
$fc = M\forecast($lat, $lon, $now, $steps, $sfi, $kpAt, $corr, $vc, $vsfi, $events, $measured, $stepMin, $cal, false, $station);

// Mål: prognose langs storsirkelen mot målet, med ionosonder der stien reflekteres og
// VOACAP-tabellene for den retningen og avstanden.
$tinfo = null;
if ($target) {
    $path = M\target_path($lat, $lon, $target[0], $target[1]);
    $tnc = M\nowcast_target($lat, $lon, $now, $stations, $sfi, $kpAt, $path, $tec);
    $vt = null;
    if ($meta && !empty($meta['targets']) && $path['class'] !== 'nvis') {
        $corners = [];
        foreach (M\target_corners($lat, $lon, $meta['lats'], $meta['lons']) as [$la, $lo]) {
            $corners[] = read_json("$dataDir/voacap/dir/{$la}_{$lo}.json");
        }
        if (!in_array(null, $corners, true)) $vt = M\voacap_target($lat, $lon, $corners, $path['az'], $path['km']);
    }
    $fc = M\add_target($fc, $lat, $lon, $path, $sfi, $kpAt, $tnc, $vt, $vsfi, $events, $cal, $station);
    $tinfo = ['lat' => $target[0], 'lon' => $target[1], 'km' => $path['km'], 'az' => $path['az'], 'hops' => $path['hops'],
        'class' => $path['class'], 'points' => $path['points'], 'voacap' => $vt !== null, 'nowcast' => $tnc];
}

// Til slutt: flytt de nærmeste timene mot det spottene rundt stedet viser nå.
[$wspr, $wsrc] = M\wspr_latest($dataDir, $now);
[$sets, $sources] = M\spots_latest($dataDir, $lat, $lon, $now);
if ($wspr) {
    array_unshift($sets, ['time' => $wspr['time'], 'cells' => $wspr['cells']]);
    $sources = ['wspr' => ['time' => $wspr['time'], 'from' => $wsrc, 'cells' => count($wspr['cells'])]] + $sources;
}
// Mot et mål: også WSPR-spotparene med én ende nær stedet (PSKReporter, RBN og
// DX-cluster har sine par med i settene over).
if ($target && $tinfo['class'] !== 'nvis') {
    $wl = M\wspr_links_latest($lat, $lon, $now);
    if ($wl) {
        $sets[] = ['time' => $wl['time'], 'cells' => [], 'links' => $wl['links'], 'link_srcs' => ['wspr']];
        if (isset($sources['wspr'])) $sources['wspr']['links'] = count($wl['links']);
    }
}
$spots = M\merge_spots($sets);
$wn = null;
$cobs = null;
if ($spots) {
    $wn = M\wspr_nowcast($lat, $lon, $spots['cells'], $station);
    $fc = M\apply_wspr($fc, $wn, M\parse_time($spots['time']));
    $cobs = $wn;
    // Og stien mot målet mot det spotparene mellom stedet og målet viser.
    if ($target) {
        $tobs = M\target_spots($lat, $lon, $path, $spots, $station);
        $fc = M\apply_wspr($fc, $tobs, M\parse_time($spots['time']));
        $tinfo['spots'] = ['time' => $spots['time'], 'radius_km' => round(M\target_spot_radius((float)$path['km'])),
            'obs' => (object)($tobs['target'] ?? [])];
        if (!empty($tobs['target'])) $cobs['target'] = $tobs['target'];
    }
}

// Hvor sikker hver rating er ("p" og "p_open" i %), fra historikken i kalibreringen (lib/confidence.php)
// og spottene nå. Uten historikk brukes modellens startverdier.
$fc = M\apply_confidence($fc, $cal, $cobs, $spots ? M\parse_time($spots['time']) : null, $target ? $path['class'] : null);

header('Cache-Control: public, max-age=120');
ob_start();
echo json_encode([
    'generated_at' => M\iso($now),
    'place' => ['lat' => $lat, 'lon' => $lon],
    'sfi' => $sfi, 'kp_now' => $live['kp_now'], 'ssn' => round(M\ssn_from_sfi($sfi)),
    'voacap' => $vc !== null, 'step_minutes' => $stepMin,
    'ovation' => $ovation['time'] ?? null,
    'calibration' => ($cal && $vc !== null) ? ['generated_at' => $cal['generated_at'] ?? null, 'groups' => $cal['groups'] ?? null] : null,
    'confidence' => !empty($cal['conf']) ? ['generated_at' => $cal['conf']['generated_at'] ?? null, 'outcomes' => $cal['conf']['outcomes'] ?? 0]
        : ['generated_at' => null, 'outcomes' => 0],
    'nowcast' => $nc,
    'target' => $tinfo,
    'station' => $station,
    'solar_wind' => $sw ? $sw + ['from' => $swsrc] : null,
    'ionosondes' => ['source' => $isrc, 'fetched_at' => $itime],
    'tec' => $tec ? ['time' => $tec['time'], 'source' => $tecSrc, 'calibration_stations' => count($tec['cal'])] : null,
    // "spots" har alle kildene; "wspr" er med for bakoverkompatibilitet og har samme obs.
    'spots' => $spots ? ['time' => $spots['time'], 'sources' => $sources ?: new stdClass(), 'obs' => $wn ?: new stdClass()] : null,
    'wspr' => $spots ? ['time' => $spots['time'], 'source' => $wspr ? $wsrc : 'none', 'obs' => $wn ?: new stdClass()] : null,
    'hours' => $fc,
], JSON_UNESCAPED_UNICODE | JSON_PRESERVE_ZERO_FRACTION);

// Timesjobben for kalibreringen (lib/calib.php) går her når den er forfalt, etter at svaret er
// sendt, så ingen egen cron-linje trengs. Den gjør ingenting før databaseoppsettet finnes.
if (getenv('RADIOVAER_NO_CALIB_RUN')) {
    ob_end_flush();
} else {
    // Svaret er komplett før jobben starter, så nettleseren ikke venter på den.
    header('Content-Length: ' . ob_get_length());
    header('Connection: close');
    ob_end_flush();
    flush();
    if (function_exists('fastcgi_finish_request')) fastcgi_finish_request();
    ignore_user_abort(true);
    require_once __DIR__ . '/lib/calib.php';
    try {
        M\calib_maybe_run($dataDir, $now);
    } catch (Throwable $e) {
        // Prognosen er allerede sendt; feilen står i lib/calib.log.
    }
}
