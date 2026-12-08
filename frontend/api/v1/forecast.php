<?php
/* Prognose for ett sted, regnet på serveren.
 *
 *   GET forecast.php?lat=59.91&lon=10.75[&steps=96&step=30]
 *
 * step er minutter per steg (60 eller 30, standard 30) og steps antall steg (standard 48 timer).
 *
 * Bruker de samme dataene som nettsiden (data/indices.json, ionosondes.json og
 * VOACAP-tabellene fra timesjobben), men faktiske spotter som er høyst 10 minutter
 * gamle (WSPR, PSKReporter, Reverse Beacon Network og DX-cluster), ionosondemålinger som er høyst 5 minutter gamle (lib/ionosonde.php) og
 * kalibreringen mot WSPR over tid (data/calib/calibration.json). Svaret har samme form
 * som prognosen i nettleseren (model.js).
 */
declare(strict_types=1);

require __DIR__ . '/lib/model.php';
require __DIR__ . '/lib/wspr.php';
require __DIR__ . '/lib/spots.php';
require __DIR__ . '/lib/ionosonde.php';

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

$dataDir = realpath(__DIR__ . '/../../data') ?: __DIR__ . '/../../data';
$live = read_json("$dataDir/indices.json");
if (!$live) fail(503, 'Romværdata mangler.');
$now = time();

$kpAt = M\kp_with_estimate(M\kp_from_series($live['kp_series'] ?? [], (float)$live['kp_now']), $live['kp_estimate'] ?? null);
$sfi = (float)$live['sfi'];
$events = ['xray' => $live['xray']['flux'] ?? null, 'protons' => $live['protons']['flux'] ?? null];
if (!empty($live['es']['cells'])) $events['es'] = $live['es']['cells'];

// Ionosonder: én justering per avstand, regnet der signalet reflekteres, med
// døgnprofil for timene framover (se nowcast() og correction_at() i model.py).
[$stations, $isrc, $itime] = M\ionosonde_stations($dataDir, $now);
$nc = M\nowcast_paths($lat, $lon, $now, $stations, $sfi, $kpAt);
$corr = $nc;
$measured = array_keys(array_filter($nc, fn($n) => count($n['stations']) > 0));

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
$fc = M\forecast($lat, $lon, $now, $steps, $sfi, $kpAt, $corr, $vc, $vsfi, $events, $measured, $stepMin, $cal);

// Til slutt: flytt de nærmeste timene mot det spottene rundt stedet viser nå.
[$wspr, $wsrc] = M\wspr_latest($dataDir, $now);
[$sets, $sources] = M\spots_latest($dataDir, $lat, $lon, $now);
if ($wspr) {
    array_unshift($sets, ['time' => $wspr['time'], 'cells' => $wspr['cells']]);
    $sources = ['wspr' => ['time' => $wspr['time'], 'from' => $wsrc, 'cells' => count($wspr['cells'])]] + $sources;
}
$spots = M\merge_spots($sets);
$wn = null;
if ($spots) {
    $wn = M\wspr_nowcast($lat, $lon, $spots['cells']);
    $fc = M\apply_wspr($fc, $wn, M\parse_time($spots['time']));
}

header('Cache-Control: public, max-age=120');
ob_start();
echo json_encode([
    'generated_at' => M\iso($now),
    'place' => ['lat' => $lat, 'lon' => $lon],
    'sfi' => $sfi, 'kp_now' => $live['kp_now'], 'ssn' => round(M\ssn_from_sfi($sfi)),
    'voacap' => $vc !== null, 'step_minutes' => $stepMin,
    'calibration' => ($cal && $vc !== null) ? ['generated_at' => $cal['generated_at'] ?? null, 'groups' => $cal['groups'] ?? null] : null,
    'nowcast' => $nc,
    'ionosondes' => ['source' => $isrc, 'fetched_at' => $itime],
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
