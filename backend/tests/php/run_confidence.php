<?php
// Hjelpeskript for test_confidence.py: leser en jobb som JSON på stdin og skriver svaret.
declare(strict_types=1);
require __DIR__ . '/../../../frontend/api/v1/lib/calib.php';
use Radiovaer as M;
putenv('RADIOVAER_NO_LIVE_WSPR=1'); // ingen nett i testene (verify_cells)

$job = json_decode(stream_get_contents(STDIN), true);
switch ($job['mode']) {
    case 'apply':
        $obsTime = isset($job['obs_time']) ? M\parse_time($job['obs_time']) : null;
        echo json_encode(M\apply_confidence($job['hours'], $job['cal'] ?? null, $job['obs'] ?? null, $obsTime, $job['target_class'] ?? null),
            JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'recal':
        echo json_encode(M\recal_pct($job['cal'], $job['kind'], $job['cls'], (float)$job['ahead'], (int)$job['x']));
        break;
    case 'verify':
        // Tellinger rett inn i conf_prob, så etterjusteringen og rapporten for dem.
        $db = new PDO($job['dsn'], null, null, [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
        M\conf_schema($db);
        $st = $db->prepare('REPLACE INTO conf_prob (day_ts, kind, path, lg, bin, n, h, sp, sp2, sph) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)');
        foreach ($job['rows'] as $r) $st->execute($r);
        echo json_encode(['recal' => M\verify_recal($db, $job['now']), 'report' => M\verify_report($db, $job['now'])], JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'prior':
        echo json_encode(M\confidence_prior((float)$job['lead'], (int)$job['kpc'], (int)$job['rating']));
        break;
    case 'run':
        $db = new PDO($job['dsn'], null, null, [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
        M\calib_schema($db);
        $out = [];
        // WSPR-cellene fra timen før hver logget time (verify.php), når testen gir dem.
        if (isset($job['cells'])) M\verify_cells_source(fn(int $h) => $job['cells'][(string)$h] ?? null);
        foreach ($job['runs'] as $run) {
            $sources = [];
            foreach ($run['sources'] as $src => $byHour) {
                $sources[$src] = fn(int $h) => array_key_exists((string)$h, $byHour) ? $byHour[(string)$h] : null;
            }
            $out[] = M\calib_run($db, $job['data'], $run['now'], $sources, $run['force'] ?? false);
        }
        echo json_encode(['msgs' => $out,
            'counts' => $db->query('SELECT * FROM conf_counts ORDER BY path, band, lead_h, r_pred, r_meas')->fetchAll(PDO::FETCH_ASSOC),
            'pred' => (int)$db->query('SELECT COUNT(*) FROM conf_pred')->fetchColumn(),
            'probs' => $db->query('SELECT * FROM conf_prob ORDER BY kind, path, lg, bin')->fetchAll(PDO::FETCH_ASSOC),
            'pending' => $db->query('SELECT probs FROM conf_pred LIMIT 5')->fetchAll(PDO::FETCH_COLUMN)], JSON_PRESERVE_ZERO_FRACTION);
        break;
}
