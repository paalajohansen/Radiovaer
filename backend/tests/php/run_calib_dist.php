<?php
// Hjelpeskript for test_calib_dist.py: leser en jobb som JSON på stdin og skriver svaret.
declare(strict_types=1);
require __DIR__ . '/../../../frontend/api/v1/lib/calib.php';
use Radiovaer as M;

$job = json_decode(stream_get_contents(STDIN), true);
switch ($job['mode']) {
    case 'query':
        echo json_encode(['query' => M\calib_dist_query($job['start'], $job['end']), 'groups' => M\calib_dist_parse($job['raw'])]);
        break;
    case 'compute':
        echo json_encode(M\calib_dist_compute($job['obs'], $job['prev'] ?? null, $job['snr'], $job['now']), JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'run':
        $db = new PDO($job['dsn'], null, null, [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
        M\calib_schema($db);
        $sources = [];
        foreach ($job['sources'] as $src => $byHour) {
            $sources[$src] = fn(int $h) => array_key_exists((string)$h, $byHour) ? $byHour[(string)$h] : null;
        }
        $msg = M\calib_run($db, $job['data'], $job['now'], $sources, $job['force'] ?? false);
        $rows = $db->query('SELECT * FROM calib_dist ORDER BY ts, band, dbin, loc')->fetchAll(PDO::FETCH_ASSOC);
        echo json_encode(['msg' => $msg, 'rows' => $rows], JSON_PRESERVE_ZERO_FRACTION);
        break;
}
