<?php
// Hjelpeskript for test_confidence.py: leser en jobb som JSON på stdin og skriver svaret.
declare(strict_types=1);
require __DIR__ . '/../../../frontend/api/v1/lib/calib.php';
use Radiovaer as M;

$job = json_decode(stream_get_contents(STDIN), true);
switch ($job['mode']) {
    case 'apply':
        $obsTime = isset($job['obs_time']) ? M\parse_time($job['obs_time']) : null;
        echo json_encode(M\apply_confidence($job['hours'], $job['cal'] ?? null, $job['obs'] ?? null, $obsTime, $job['target_class'] ?? null),
            JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'prior':
        echo json_encode(M\confidence_prior((float)$job['lead'], (int)$job['kpc'], (int)$job['rating']));
        break;
    case 'run':
        $db = new PDO($job['dsn'], null, null, [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
        M\calib_schema($db);
        $out = [];
        foreach ($job['runs'] as $run) {
            $sources = [];
            foreach ($run['sources'] as $src => $byHour) {
                $sources[$src] = fn(int $h) => array_key_exists((string)$h, $byHour) ? $byHour[(string)$h] : null;
            }
            $out[] = M\calib_run($db, $job['data'], $run['now'], $sources, $run['force'] ?? false);
        }
        echo json_encode(['msgs' => $out,
            'counts' => $db->query('SELECT * FROM conf_counts ORDER BY path, band, lead_h, r_pred, r_meas')->fetchAll(PDO::FETCH_ASSOC),
            'pred' => (int)$db->query('SELECT COUNT(*) FROM conf_pred')->fetchColumn()], JSON_PRESERVE_ZERO_FRACTION);
        break;
}
