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
$authSeen = '-';

/** Hvert kall lagres i rqso_attempts (tid, svarkode, feil), så report.php?status viser om ringqso når fram. */
function log_attempt(int $code, ?string $err, int $stored = 0): void
{
    try {
        $db = M\rqso_db();
        if ($db) M\rqso_log_attempt($db, time(), $code, $err, $stored, (string)($_SERVER['CONTENT_TYPE'] ?? ''), $GLOBALS['authSeen'] ?? '-',
            $code === 400 ? ($GLOBALS['sentBody'] ?? null) : null);
    } catch (Throwable $e) {
        // Databasen svarer ikke; status viser det.
    }
}

function fail(int $code, string $msg, array $extra = []): void
{
    log_attempt($code, $msg);
    http_response_code($code);
    echo json_encode(['ok' => false, 'error' => $msg] + $extra, JSON_UNESCAPED_UNICODE);
    exit;
}

/** Nøklene som gjelder: lib/report_token.php (skrevet av publiseringen fra secret RADIOVAER_REPORT_TOKEN)
 * eller miljøvariabelen RADIOVAER_REPORT_TOKEN. Flere nøkler kan skilles med komma (for bytte av nøkkel). */
function report_tokens(): array
{
    $t = getenv('RADIOVAER_REPORT_TOKEN') ?: '';
    $f = __DIR__ . '/lib/report_token.php';
    if ($t === '' && is_file($f)) $t = (string)(include $f);
    return array_values(array_filter(array_map(fn($x) => trim($x, " \t\n\r\0\x0B\"'"), explode(',', $t)), fn($x) => $x !== ''));
}

$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
if ($method === 'GET' && isset($_GET['status'])) {
    // Offentlig status uten nøkler, lokatorer eller kallesignaler: om oppsettet er på plass og hva som er mottatt.
    $tokens = report_tokens();
    $out = ['token_configured' => (bool)$tokens, 'db_ok' => false, 'time' => M\iso((float)time())];
    try {
        $db = M\rqso_db();
        if ($db) $out = array_merge($out, ['db_ok' => true], M\rqso_status($db, time()));
    } catch (Throwable $e) {
        $out['db_error'] = 'Databasen svarte ikke.';
    }
    header('Access-Control-Allow-Origin: *');
    echo json_encode($out, JSON_UNESCAPED_UNICODE | JSON_PRESERVE_ZERO_FRACTION | JSON_PRETTY_PRINT);
    exit;
}
if ($method !== 'POST') {
    header('Allow: POST');
    fail(405, 'Bruk POST (eller GET report.php?status for status).');
}

$raw = (string)file_get_contents('php://input', false, null, 0, 256 * 1024);
$ctype = strtolower($_SERVER['CONTENT_TYPE'] ?? '');
$body = null;
if (str_contains($ctype, 'json') || ($raw !== '' && ($raw[0] === '{' || $raw[0] === '['))) {
    $body = json_decode($raw, true);
} elseif ($_POST) {
    $body = $_POST;
}

// Nøkkelen: X-Radiovaer-Token, Authorization: Bearer (noen CGI-oppsett fjerner den; se api/.htaccess),
// eller feltet "token" i kroppen.
$tokens = report_tokens();
if (!$tokens) fail(503, 'Skrive-API-et er ikke satt opp (mangler nøkkel).');
$auth = $_SERVER['HTTP_AUTHORIZATION'] ?? $_SERVER['REDIRECT_HTTP_AUTHORIZATION'] ?? getenv('HTTP_AUTHORIZATION') ?: '';
$given = '';
$seen = [];
if (preg_match('/^Bearer\s+(\S+)$/i', trim((string)$auth), $m)) { $given = $m[1]; $seen[] = 'bearer'; }
if ($given === '' && trim($_SERVER['HTTP_X_RADIOVAER_TOKEN'] ?? '') !== '') { $given = trim($_SERVER['HTTP_X_RADIOVAER_TOKEN']); $seen[] = 'header'; }
if ($given === '' && is_array($body) && isset($body['token']) && is_scalar($body['token'])) { $given = trim((string)$body['token']); $seen[] = 'body'; }
if (is_array($body)) unset($body['token']);
// Det som ble sendt (uten nøkkel), lagret bare hvis kallet avvises.
$sentBody = is_array($body) ? json_encode($body, JSON_UNESCAPED_UNICODE) : ($raw !== '' ? $raw : null);
if (is_string($sentBody) && isset($given) && $given !== '') $sentBody = str_replace($given, '***', $sentBody);
$authSeen = $seen ? implode(',', $seen) : ($auth !== '' ? 'auth?' : 'none');
$okTok = false;
foreach ($tokens as $t) if ($given !== '' && hash_equals($t, $given)) $okTok = true;
if (!$okTok) fail(401, $given === '' ? 'Mangler nøkkel (X-Radiovaer-Token).' : 'Feil nøkkel.');
if (!is_array($body)) fail(400, $raw === '' ? 'Tom forespørsel.' : 'Ugyldig JSON.');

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
if ($errors) fail(400, $errors[0]['error'], ['errors' => $errors]);

try {
    $db = M\rqso_db();
    if (!$db) fail(503, 'Databasen er ikke satt opp.');
    $db->beginTransaction();
    foreach ($rows as $row) M\rqso_store($db, $row);
    $db->commit();
} catch (Throwable $e) {
    fail(503, 'Kunne ikke lagre rapporten.');
}

log_attempt(201, null, count($rows));
http_response_code(201);
$out = array_map(fn($r) => [
    'id' => $r['rid'], 'time' => M\iso((float)$r['ts']), 'band' => $r['band'], 'km' => $r['km'], 'path' => $r['path'],
    'heard' => (bool)$r['heard'], 'signal_dbm' => $r['sig_dbm'], 'noise_dbm' => $r['noise_dbm'], 'noise_assumed' => (bool)$r['noise_assumed'], 'snr_db' => $r['snr_db'],
    'snr_ref' => $r['snr_ref'], 'bound' => (bool)$r['bound'],
    'live_until' => $r['path'] === null ? null : M\iso((float)($r['ts'] + M\RQSO_MAX_AGE_S)),
], $rows);
echo json_encode(['ok' => true, 'stored' => count($rows), 'reports' => $out], JSON_UNESCAPED_UNICODE | JSON_PRESERVE_ZERO_FRACTION);
