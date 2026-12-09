<?php
/* Skrive-API for rapporter fra ringqso.no (internt, ikke på api.html). Se docs/ringqso-rapporter.md.
 *
 *   POST report.php   Authorization: Bearer <token>
 *   {"loc": "JO59jw", "noise": "S5", "to_loc": "JP53ec", "report": "59+20", "band": "80m", ...}
 *   eller {"reports": [ {...}, {...} ]} (høyst 50), eller som skjema (application/x-www-form-urlencoded).
 *
 * Svarer 201 med det vi regnet ut av hver rapport. Rapportene lagres i rqso_reports og brukes av
 * prognosen (forecast.php, angle.php) i 30 minutter, med raskt fallende vekt (lib/ringqso.php).
 */
declare(strict_types=1);

require __DIR__ . '/lib/forecast_run.php';

use Radiovaer as M;

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');

function fail(int $code, string $msg): void
{
    http_response_code($code);
    echo json_encode(['ok' => false, 'error' => $msg], JSON_UNESCAPED_UNICODE);
    exit;
}

/** Nøklene som gjelder: lib/report_token.php (skrevet av publiseringen fra secret RADIOVAER_REPORT_TOKEN)
 * eller miljøvariabelen RADIOVAER_REPORT_TOKEN. Flere nøkler kan skilles med komma (for bytte av nøkkel). */
function report_tokens(): array
{
    $t = getenv('RADIOVAER_REPORT_TOKEN') ?: '';
    $f = __DIR__ . '/lib/report_token.php';
    if ($t === '' && is_file($f)) $t = (string)(include $f);
    return array_values(array_filter(array_map('trim', explode(',', $t)), fn($x) => strlen($x) >= 16));
}

if (($_SERVER['REQUEST_METHOD'] ?? 'GET') !== 'POST') {
    header('Allow: POST');
    fail(405, 'Bruk POST.');
}
$tokens = report_tokens();
if (!$tokens) fail(503, 'Skrive-API-et er ikke satt opp (mangler nøkkel).');
$auth = $_SERVER['HTTP_AUTHORIZATION'] ?? $_SERVER['REDIRECT_HTTP_AUTHORIZATION'] ?? '';
$given = preg_match('/^Bearer\s+(\S+)$/i', trim($auth), $m) ? $m[1] : trim($_SERVER['HTTP_X_RADIOVAER_TOKEN'] ?? '');
$okTok = false;
foreach ($tokens as $t) if ($given !== '' && hash_equals($t, $given)) $okTok = true;
if (!$okTok) fail(401, 'Feil eller manglende nøkkel.');

$raw = (string)file_get_contents('php://input', false, null, 0, 256 * 1024);
$ctype = strtolower($_SERVER['CONTENT_TYPE'] ?? '');
if (str_contains($ctype, 'json') || ($raw !== '' && ($raw[0] === '{' || $raw[0] === '['))) {
    $body = json_decode($raw, true);
    if (!is_array($body)) fail(400, 'Ugyldig JSON.');
} else {
    $body = $_POST;
}
$items = isset($body['reports']) && is_array($body['reports']) ? $body['reports'] : (array_is_list($body) ? $body : [$body]);
if (!$items) fail(400, 'Ingen rapporter.');
if (count($items) > M\RQSO_MAX_BATCH) fail(400, 'For mange rapporter i én forespørsel (høyst ' . M\RQSO_MAX_BATCH . ').');

$now = time();
$rows = []; $errors = [];
foreach ($items as $i => $q) {
    if (!is_array($q)) { $errors[] = ['index' => $i, 'error' => 'Rapporten må være et objekt.']; continue; }
    [$row, $err] = M\rqso_derive($q, $now);
    if ($err !== null) $errors[] = ['index' => $i, 'error' => $err];
    else $rows[] = $row;
}
if ($errors) {
    http_response_code(400);
    echo json_encode(['ok' => false, 'error' => $errors[0]['error'], 'errors' => $errors], JSON_UNESCAPED_UNICODE);
    exit;
}

try {
    $db = M\rqso_db();
    if (!$db) fail(503, 'Databasen er ikke satt opp.');
    $db->beginTransaction();
    foreach ($rows as $row) M\rqso_store($db, $row);
    $db->commit();
} catch (Throwable $e) {
    fail(503, 'Kunne ikke lagre rapporten.');
}

http_response_code(201);
$out = array_map(fn($r) => [
    'id' => $r['rid'], 'time' => M\iso((float)$r['ts']), 'band' => $r['band'], 'km' => $r['km'], 'path' => $r['path'],
    'heard' => (bool)$r['heard'], 'signal_dbm' => $r['sig_dbm'], 'noise_dbm' => $r['noise_dbm'], 'snr_db' => $r['snr_db'],
    'snr_ref' => $r['snr_ref'], 'bound' => (bool)$r['bound'],
    'live_until' => $r['path'] === null ? null : M\iso((float)($r['ts'] + M\RQSO_MAX_AGE_S)),
], $rows);
echo json_encode(['ok' => true, 'stored' => count($rows), 'reports' => $out], JSON_UNESCAPED_UNICODE | JSON_PRESERVE_ZERO_FRACTION);
