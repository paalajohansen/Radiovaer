<?php
/* Timesjobben for kalibreringen mot WSPR over tid (se calib.php). Den startes også av forecast.php
 * når den er forfalt, så cron er valgfritt (men jevnere når siden har få besøk). Fra cron:
 *
 *   20 * * * * php /sti/til/radiovaer/api/v1/lib/calib_cron.php >> $HOME/radiovaer-calib.log 2>&1
 *
 * Databaseoppsettet leses fra lib/db.php (skrives av publiseringen fra GitHub-secrets
 * RADIOVAER_DB_HOST/_NAME/_USER/_PASSWORD), ellers ~/.radiovaer-db.ini (eller filen i RADIOVAER_DB_INI):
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

$ini = Radiovaer\calib_db_ini();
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
    $msg = Radiovaer\calib_run($db, $dataDir, time(), null, in_array('--force', $args, true));
    Radiovaer\calib_status_write($dataDir, time(), true, $msg, 'cron');
    echo "$stamp: $msg\n";
} catch (Throwable $e) {
    fwrite(STDERR, "$stamp: feil: " . $e->getMessage() . "\n");
    if (is_dir("$dataDir/calib")) Radiovaer\calib_status_write($dataDir, time(), false, Radiovaer\calib_public_error($e), 'cron');
    exit(1);
}
