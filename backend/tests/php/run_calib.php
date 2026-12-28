<?php
// Hjelpeskript for test_calib.py: leser en jobb som JSON på stdin og skriver svaret.
declare(strict_types=1);
require __DIR__ . '/../../../frontend/api/v1/lib/calib.php';
require_once __DIR__ . '/../../../frontend/api/v1/lib/forecast_run.php'; // rqso_derive i testene
use Radiovaer as M;
putenv('RADIOVAER_NO_LIVE_WSPR=1'); // ingen nett i testene (verify_cells)

$job = json_decode(stream_get_contents(STDIN), true);
switch ($job['mode']) {
    case 'query':
        echo json_encode(['query' => M\calib_query($job['start'], $job['end']), 'groups' => M\calib_parse($job['raw'])]);
        break;
    case 'silent':
        echo json_encode(['active' => M\calib_active_query($job['start'], $job['end']),
            'listen' => M\calib_listen_query($job['start'], $job['end']),
            'groups' => M\calib_silent($job['active'], $job['listen']),
            'kept' => M\calib_silent_for($job['heard'] ?? [], M\calib_silent($job['active'], $job['listen']))], JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'rqso_groups':
        echo json_encode(M\rqso_hour_groups($job['rows']), JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'resid':
        echo json_encode(M\calib_silent_resid($job['model'], $job['off'], $job['floor']));
        break;
    case 'muf':
        echo json_encode(M\calib_muf_compute($job['rows'], $job['prev'] ?? null, $job['now']), JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'gw':
        echo json_encode(M\calib_gw_compute($job['rows'], $job['prev'] ?? null, $job['now']), JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'gw_model':
        echo json_encode(array_map(fn($r) => M\calib_gw_model($r), $job['rows']), JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'muf_extra':
        echo json_encode(M\nvis_muf_extra($job['cal'], $job['lon'], $job['t']), JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'short_hop':
        echo json_encode(M\short_hop($job['pd'], (float)$job['km'], (float)$job['gm']), JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'compute':
        echo json_encode(M\calib_compute($job['obs'], $job['prev'] ?? null, $job['now']), JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'learn':
        // Timer med grupper gjennom stations_learn; svarer med gruppene (med snr_norm) og nivåene.
        $acc = [];
        $hours = [];
        foreach ($job['hours'] as [$hour, $rows]) {
            $dirty = [];
            $hours[] = M\stations_learn($acc, $rows, $job['src'], $hour, $dirty);
        }
        $levels = [];
        foreach ($acc as $role => $calls) {
            foreach ($calls as $call => $bands) $levels[$role][$call] = M\station_level($bands, $job['now']);
        }
        echo json_encode(['hours' => $hours, 'levels' => $levels], JSON_PRESERVE_ZERO_FRACTION);
        break;
    case 'maybe':
        $sources = [];
        foreach ($job['sources'] as $src => $byHour) {
            $sources[$src] = fn(int $h) => array_key_exists((string)$h, $byHour) ? $byHour[(string)$h] : null;
        }
        echo json_encode(['msg' => M\calib_maybe_run($job['data'], $job['now'], $sources), 'ini' => M\calib_db_ini()]);
        break;
    case 'run':
        $db = new PDO($job['dsn'], null, null, [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
        M\calib_schema($db);
        $sources = [];
        foreach ($job['sources'] as $src => $byHour) {
            $sources[$src] = fn(int $h) => array_key_exists((string)$h, $byHour) ? $byHour[(string)$h] : null;
        }
        // QSO-rapporter fra ringqso: rett inn i rqso_reports (som report.php), og kilden leser dem derfra.
        if (isset($job['rqso'])) {
            M\rqso_schema($db);
            foreach ($job['rqso'] as $q) {
                [$row, $err] = M\rqso_derive($q, (int)($q['received'] ?? $job['now']));
                if ($err) throw new RuntimeException($err);
                $row['received'] = (int)($q['received'] ?? $job['now']);
                M\rqso_store($db, $row);
            }
            $sources['rqso'] = fn(int $h) => M\rqso_calib_fetch($h, $db);
        }
        $msg = M\calib_run($db, $job['data'], $job['now'], $sources, $job['force'] ?? false);
        $rows = $db->query('SELECT * FROM calib_obs ORDER BY ts, src, band, path, loc')->fetchAll(PDO::FETCH_ASSOC);
        $eval = [];
        if (isset($job['rqso'])) { M\rqso_eval_schema($db); $eval = $db->query('SELECT * FROM rqso_eval ORDER BY ts, band, path, loc')->fetchAll(PDO::FETCH_ASSOC); }
        $stations = $db->query('SELECT * FROM calib_station ORDER BY src, role, callsign, band')->fetchAll(PDO::FETCH_ASSOC);
        echo json_encode(['msg' => $msg, 'rows' => $rows, 'stations' => $stations, 'rqso_eval' => $eval], JSON_PRESERVE_ZERO_FRACTION);
        break;
}
