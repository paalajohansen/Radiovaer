<?php
/* Prognose for ett sted, regnet på serveren.
 *
 *   GET forecast.php?lat=59.91&lon=10.75[&steps=96&step=30][&to=FN31pr | &to=40.7,-74.0]
 *                   [&mode=ft8|cw|ssb][&power=W][&gain=dBi | &antenna=yagi3][&noise=city|residential|rural|quiet|dB]
 *                   [&ground=land|sea|dry]
 *
 * step er minutter per steg (60 eller 30, standard 30) og steps antall steg (standard 48 timer).
 * to er et mål (lokator eller «lat,lon»); da får hvert steg også paths.target, prognosen
 * langs storsirkelen mot målet, og svaret får target med avstand, retning og hopp, og
 * target.spots med det spotparene mellom stedet og målet viser (som spots.obs, per bånd).
 * mode, power og gain er din stasjon (modus, effekt i watt og antennegevinst i dBi); da
 * regnes ratingene for den i stedet for standardstasjonen (100 W, 2 dBi, blandede krav),
 * og svaret får station med justeringen (se station_profile i model.py). antenna kan brukes
 * i stedet for gain: dipole, endfed, indoor, mobile, short_vertical, vertical, hexbeam, yagi2,
 * yagi3, yagi5 (se ANTENNA_PRESETS i lib/forecast_run.php) eller et tall i dBi.
 * noise er støymiljøet der du bor (ITU-R P.372): city, residential (standard), rural, quiet, eller
 * menneskeskapt støy i dB over boligstrøk (−25–45). Da får hvert steg noise_db: hvor mange dB
 * bedre (+) eller dårligere (−) mottaket er enn i boligstrøk per bånd, med atmosfærisk støy tatt med.
 * smeter=S7&smeter_mhz=80m[&smeter_bw=2400] er målt støygulv i stedet for noise (smeter_noise i
 * lib/forecast_run.php). to_noise og to_smeter er det samme for motstasjonen (krever to=).
 * ground er bakken mellom dere for bakkebølgen mot mål under 500 km: land (middels tørr mark, standard),
 * sea (sjø) eller dry (tørr mark, fjell). Da får paths.target "groundwave" (SNR per bånd) og båndene "gw_p",
 * og "gw": true der bakkebølgen bærer bedre enn ionosfæren (apply_groundwave i lib/model.php).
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

require __DIR__ . '/lib/forecast_run.php';

use Radiovaer as M;

header('Content-Type: application/json; charset=utf-8');
header('Access-Control-Allow-Origin: *');

function fail(int $code, string $msg): void
{
    http_response_code($code);
    echo json_encode(['error' => $msg], JSON_UNESCAPED_UNICODE);
    exit;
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

$target = null;
$to = filter_input(INPUT_GET, 'to');
if ($to !== null && $to !== false && $to !== '') {
    $target = M\parse_target((string)$to);
    if (!$target) fail(400, 'to må være en lokator (for eksempel FN31pr) eller «lat,lon».');
}

// Din stasjon: modus, effekt og antenne (gain i dBi eller antenna som type). Uten noen av dem
// gjelder standardstasjonen.
[$station, $err] = M\station_query($_GET);
if ($err !== null) fail(400, $err);

$dataDir = realpath(__DIR__ . '/../../data') ?: __DIR__ . '/../../data';
$now = time();
try {
    $out = M\forecast_run($dataDir, (float)$lat, (float)$lon, $now, $steps, $stepMin, $target, $station);
} catch (RuntimeException $e) {
    fail(503, $e->getMessage());
}

header('Cache-Control: public, max-age=120');
ob_start();
echo json_encode($out, JSON_UNESCAPED_UNICODE | JSON_PRESERVE_ZERO_FRACTION);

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
