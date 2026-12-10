<?php
/* Lese-API for rapportene fra ringqso.no: de siste QSO-rapportene og hva modellen ventet for dem.
 *
 *   GET reports.php[?hours=12&band=80m&path=nvis]
 *   GET reports.php?from=2026-12-10T15:00Z&to=2026-12-10T23:00Z
 *
 * Standard siste 12 timer, høyst 7 døgn per kall og de 300 nyeste rapportene. Uten lokatorer, kallesignaler
 * eller id-er. Se lib/rqso_feed.php og api.html#rapporter. (Å sende inn rapporter er report.php, som er internt.)
 */
declare(strict_types=1);

require __DIR__ . '/lib/rqso_feed.php';

use Radiovaer as M;

header('Access-Control-Allow-Origin: *');
header('Content-Type: application/json; charset=utf-8');

function rfail(int $code, string $msg): void
{
    http_response_code($code);
    echo json_encode(['error' => $msg], JSON_UNESCAPED_UNICODE);
    exit;
}

function rtime(?string $s): ?int
{
    if ($s === null || $s === '') return null;
    if (!preg_match('/^\d{4}-\d{2}-\d{2}([T ]\d{2}(:\d{2}(:\d{2})?)?Z?)?$/', $s)) rfail(400, "Ugyldig tid: $s (bruk 2026-12-01 eller 2026-12-01T13:00Z)");
    $t = strtotime(rtrim(str_replace(' ', 'T', $s), 'Z') . (strlen($s) <= 10 ? 'T00:00:00' : '') . 'Z');
    if ($t === false) rfail(400, "Ugyldig tid: $s");
    return $t;
}

$now = time();
$hours = $_GET['hours'] ?? '';
if ($hours !== '' && (!ctype_digit((string)$hours) || (int)$hours < 1 || (int)$hours > M\RQSO_FEED_MAX_H)) {
    rfail(400, 'hours er 1–' . M\RQSO_FEED_MAX_H . '.');
}
$to = rtime($_GET['to'] ?? null) ?? $now + M\RQSO_MAX_FUTURE_S;
$from = rtime($_GET['from'] ?? null) ?? $to - 3600 * ($hours !== '' ? (int)$hours : M\RQSO_FEED_DEFAULT_H);
if ($to <= $from) rfail(400, 'to må være etter from.');
if ($to - $from > M\RQSO_FEED_MAX_H * 3600 + M\RQSO_MAX_FUTURE_S) rfail(400, 'Høyst 7 døgn per kall.');
$filters = [];
$bandNames = array_column(M\BANDS, 'name');
foreach (['band' => $bandNames, 'path' => ['nvis', 'eu', 'dx']] as $k => $ok) {
    if (isset($_GET[$k]) && $_GET[$k] !== '') {
        if (!in_array($_GET[$k], $ok, true)) rfail(400, "Ukjent $k: " . $_GET[$k]);
        $filters[$k] = $_GET[$k];
    }
}

try {
    $db = M\rqso_db(false);
    if (!$db) rfail(503, 'Rapportene er ikke tilgjengelige (databasen er ikke satt opp).');
    $dataDir = realpath(__DIR__ . '/../../data') ?: __DIR__ . '/../../data';
    $out = M\rqso_feed($db, $dataDir, $now, $from, $to, $filters);
} catch (Throwable $e) {
    rfail(503, 'Rapportene er ikke tilgjengelige (databasen svarer ikke).');
}
header('Cache-Control: public, max-age=60');
echo json_encode($out, JSON_UNESCAPED_UNICODE | JSON_PRESERVE_ZERO_FRACTION);
