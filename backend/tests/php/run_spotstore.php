<?php
// Hjelpeskript for test_spotstore.py: leser en jobb som JSON på stdin og skriver svaret.
declare(strict_types=1);
require __DIR__ . '/../../../frontend/api/v1/lib/calib.php';
use Radiovaer as M;

$job = json_decode(stream_get_contents(STDIN), true);
$db = isset($job['dsn']) ? new PDO($job['dsn'], null, null, [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]) : null;
if ($db) M\calib_schema($db);
$byHour = fn(array $m) => fn(int $h) => array_key_exists((string)$h, $m) ? $m[(string)$h] : null;
$dump = fn() => [
    'pairs' => $db->query('SELECT * FROM spot_pairs ORDER BY ts, src, band, tx, rx')->fetchAll(PDO::FETCH_ASSOC),
    'long' => $db->query('SELECT * FROM spot_long ORDER BY ts, src, band, tx, bin')->fetchAll(PDO::FETCH_ASSOC),
    'hours' => $db->query('SELECT * FROM spot_hours ORDER BY ts, src')->fetchAll(PDO::FETCH_ASSOC),
];
switch ($job['mode']) {
    case 'query':
        echo json_encode(['query' => M\spotstore_wspr_query($job['start'], $job['end']), 'pairs' => M\spotstore_wspr_parse($job['raw']),
            'bins' => array_map(fn($km) => M\spotstore_bin((float)$km), $job['km'])]);
        break;
    case 'reports':
        echo json_encode(M\spotstore_pairs_from_reports($job['reports']), JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'log':
        $msgs = [];
        foreach ($job['runs'] as $run) {
            $m = M\spotstore_log_wspr($db, $run['now'], $byHour($run['wspr'] ?? []));
            $o = M\spotstore_log_buffered($db, $run['now'], $run['buffered'] ?? []);
            $msgs[] = $m . ($o !== '' ? ", $o" : '');
        }
        echo json_encode(['msgs' => $msgs] + $dump() + ['status' => M\spotstore_status($db, $job['runs'][count($job['runs']) - 1]['now'])],
            JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'groups':
        foreach ($job['puts'] as $p) M\spotstore_put($db, $p['hour'], $p['src'], $p['pairs'], 0, $p['capped'] ?? false);
        echo json_encode(M\spotstore_calib_groups($db, $job['hour']), JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'run':
        $sources = [];
        foreach ($job['sources'] as $src => $m) $sources[$src] = $byHour($m);
        $msg = M\calib_run($db, $job['data'], $job['now'], $sources);
        echo json_encode(['msg' => $msg, 'obs' => $db->query('SELECT * FROM calib_obs ORDER BY ts, band, path, loc')->fetchAll(PDO::FETCH_ASSOC)]
            + $dump(), JSON_PRESERVE_ZERO_FRACTION);
        break;
}
