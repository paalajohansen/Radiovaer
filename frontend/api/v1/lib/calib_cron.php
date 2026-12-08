<?php
/* Timesjobben for kalibreringen mot WSPR over tid (se calib.php). Kjøres fra cron på serveren:
 *
 *   20 * * * * php /sti/til/radiovaer/api/v1/lib/calib_cron.php >> $HOME/radiovaer-calib.log 2>&1
 *
 * Databaseoppsettet leses fra ~/.radiovaer-db.ini (eller filen i RADIOVAER_DB_INI):
 *   host = localhost
 *   name = radiovaer
 *   user = radiovaer
 *   password = ...
 *
 *   --force   regner ut ny kalibrering nå, selv om den forrige er fersk
 *   --check   sjekker bare databasetilkoblingen og datamappen
 */
declare(strict_types=1);

if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit;
}
require __DIR__ . '/calib.php';

$home = getenv('HOME') ?: (function_exists('posix_getpwuid') ? (posix_getpwuid(posix_geteuid())['dir'] ?? '') : '');
$ini = getenv('RADIOVAER_DB_INI') ?: rtrim((string)$home, '/') . '/.radiovaer-db.ini';
$dataDir = realpath(__DIR__ . '/../../../data') ?: __DIR__ . '/../../../data';
$args = array_slice($argv, 1);
$stamp = gmdate('Y-m-d H:i') . ' UTC';

// Bare én kjøring om gangen.
$lock = fopen(sys_get_temp_dir() . '/radiovaer-calib-' . md5(__DIR__) . '.lock', 'c');
if (!$lock || !flock($lock, LOCK_EX | LOCK_NB)) {
    echo "$stamp: en annen kjøring pågår\n";
    exit(0);
}
try {
    $db = Radiovaer\calib_db($ini);
    if (in_array('--check', $args, true)) {
        $n = $db->query('SELECT COUNT(*) FROM calib_obs')->fetchColumn();
        echo "$stamp: databasen svarer ($n rader i calib_obs). Datamappe: $dataDir"
            . (is_file("$dataDir/indices.json") ? '' : ' (FANT IKKE indices.json)') . "\n";
        exit(0);
    }
    echo "$stamp: " . Radiovaer\calib_run($db, $dataDir, time(), null, in_array('--force', $args, true)) . "\n";
} catch (Throwable $e) {
    fwrite(STDERR, "$stamp: feil: " . $e->getMessage() . "\n");
    exit(1);
}
