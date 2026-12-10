<?php
/* Historikk fra databasen kalibreringen bygger på (se lib/calib.php og api.html).
 *
 *   GET history.php?type=obs&from=2026-12-01&to=2026-12-02[&band=20m&path=eu&loc=JO&src=wspr&format=csv]
 *       Hver spottgruppe time for time: målt og ventet SNR og rating. Høyst 7 døgn og 20 000 rader per kall.
 *   GET history.php?type=daily[&from=…&to=…&band=…&path=…&src=…]
 *       Treffsikkerhet per døgn (UTC), med og uten kalibreringen. Høyst 400 døgn.
 *   GET history.php?type=hours[&from=…&to=…]
 *       Hvilke timer som er logget, per kilde, med antall grupper.
 *   GET history.php?type=calibration[&at=2026-12-05]
 *       Uten at: listen over utregnede kalibreringer. Med at: kalibreringen som gjaldt da.
 *   GET history.php?type=dist&from=…&to=…[&band=20m&path=dx&loc=JO59&dbin=3&format=csv]
 *       WSPR-grupper per avstandsbøtte (lib/calib_dist.php): målt SNR, VOACAP for klassen og for
 *       gruppens avstand. Høyst 7 døgn og 20 000 rader per kall.
 *   GET history.php?type=confidence[&from=…&to=…&band=…&path=…&lead=6]
 *       Prognoser gjort opp mot WSPR (lib/confidence.php): antall per døgn, avstand, bånd, ledetid
 *       (timer), Kp-klasse, varslet rating og målt rating. Grunnlaget for "p" i prognosen. Høyst 400 døgn.
 *   GET history.php?type=reliability[&from=…&to=…&path=…&kind=open&lead_group=0]
 *       Stemmer prosentene? (lib/verify.php): prognoser gjort opp per døgn, slag (open, exact, rel, open_raw,
 *       exact_raw, relw0–relw100), avstand, ledetidsgruppe (0: 0–3 t, 1: 6–24 t) og 5 %-trinn, med antall,
 *       treff og snittprosent. "summary" har pålitelighetsdiagram og Brier-score for utvalget. Høyst 400 døgn.
 *   GET history.php?type=rqso[&from=…&to=…&band=…&path=…&format=csv]
 *       Rapportene fra ringqso gjort opp time for time (lib/ringqso.php): bånd, avstand, modus, antall
 *       rapporter og hvor mange som ble hørt, sjansen for QSO modellen ga (rel), rating og SNR fra modellen
 *       og målt. Uten lokatorer eller kallesignaler. Høyst 400 døgn.
 *   GET history.php?type=spots&from=…&to=…[&band=20m&src=wspr&path=nvis&loc=JO59&format=csv]
 *       Spottarkivet (lib/spotstore.php): par av 4-tegns lokatorer time for time, med antall spotter,
 *       stasjoner, median SNR, effekt og avstand. loc treffer sender eller mottaker. Høyst 7 døgn og 20 000 rader.
 *   GET history.php?type=spots_long&from=…&to=…[&band=…&src=…&path=…&loc=JO59&bin=3&format=csv]
 *       Langtidsarkivet: per 3 timer, senderens lokator og avstandsbøtte. Høyst 31 døgn og 20 000 rader.
 *   GET history.php?type=store
 *       Hva spottarkivet inneholder: rader, tidsrom og timer siste døgn per kilde, og størrelsen.
 */
declare(strict_types=1);

require __DIR__ . '/lib/calib.php';

use Radiovaer as M;

header('Access-Control-Allow-Origin: *');

function hfail(int $code, string $msg): void
{
    http_response_code($code);
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode(['error' => $msg], JSON_UNESCAPED_UNICODE);
    exit;
}

/** Dato (2026-12-01) eller tidspunkt (2026-12-01T13:00Z) til Unix-sekunder. */
function htime(?string $s, int $default): int
{
    if ($s === null || $s === '') return $default;
    if (!preg_match('/^\d{4}-\d{2}-\d{2}([T ]\d{2}(:\d{2}(:\d{2})?)?Z?)?$/', $s)) hfail(400, "Ugyldig tid: $s (bruk 2026-12-01 eller 2026-12-01T13:00Z)");
    $t = strtotime(rtrim(str_replace(' ', 'T', $s), 'Z') . (strlen($s) <= 10 ? 'T00:00:00' : '') . 'Z');
    if ($t === false) hfail(400, "Ugyldig tid: $s");
    return $t;
}

function hout(array $data, string $format, array $columns = []): void
{
    header('Cache-Control: public, max-age=300');
    if ($format === 'csv' && $columns) {
        header('Content-Type: text/csv; charset=utf-8');
        $f = fopen('php://output', 'w');
        fputcsv($f, $columns, ',', '"', '');
        foreach ($data['rows'] as $r) fputcsv($f, array_map(fn($c) => $r[$c] ?? '', $columns), ',', '"', '');
        exit;
    }
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode($data, JSON_UNESCAPED_UNICODE | JSON_PRESERVE_ZERO_FRACTION);
    exit;
}

$type = $_GET['type'] ?? 'obs';
$format = ($_GET['format'] ?? 'json') === 'csv' ? 'csv' : 'json';
$now = time();

try {
    $db = M\calib_db(M\calib_db_ini());
} catch (Throwable $e) {
    hfail(503, 'Historikken er ikke tilgjengelig (databasen svarer ikke).');
}

// Felles filtre.
$where = ['1 = 1'];
$args = [];
$bandNames = array_column(M\BANDS, 'name');
foreach (['band' => $bandNames, 'path' => ['nvis', 'eu', 'dx']] as $k => $ok) {
    if (isset($_GET[$k]) && $_GET[$k] !== '') {
        if (!in_array($_GET[$k], $ok, true)) hfail(400, "Ukjent $k: " . $_GET[$k]);
        $where[] = "$k = ?";
        $args[] = $_GET[$k];
    }
}
if (isset($_GET['src']) && $_GET['src'] !== '') {
    if (!preg_match('/^[a-z0-9_]{1,8}$/', $_GET['src'])) hfail(400, 'Ugyldig src.');
    $where[] = 'src = ?';
    $args[] = $_GET['src'];
}

switch ($type) {
    case 'obs':
        $to = htime($_GET['to'] ?? null, $now);
        $from = htime($_GET['from'] ?? null, $to - 86400);
        if ($to <= $from) hfail(400, 'to må være etter from.');
        if ($to - $from > 7 * 86400) hfail(400, 'Høyst 7 døgn per kall.');
        if (isset($_GET['loc']) && $_GET['loc'] !== '') {
            $loc = strtoupper($_GET['loc']);
            if (!preg_match('/^[A-R]{2}([0-9]{2})?$/', $loc)) hfail(400, 'loc er 2 eller 4 tegn av en lokator, f.eks. JO eller JO59.');
            $where[] = 'loc LIKE ?';
            $args[] = "$loc%";
        }
        $cols = ['ts', 'src', 'band', 'path', 'loc', 'lat', 'lon', 'km', 'n', 'tx', 'rx', 'pwr', 'snr_meas', 'snr_model',
            'snr_off', 'muf', 'kp', 'nc', 'blk', 'zone', 'kpc', 'r_meas', 'r_model', 'r_cal', 'snr_norm', 'n_norm', 'silent'];
        $limit = 20000;
        $st = $db->prepare('SELECT ' . implode(',', $cols) . ' FROM calib_obs WHERE ts >= ? AND ts < ? AND '
            . implode(' AND ', $where) . " ORDER BY ts, src, band, path, loc LIMIT " . ($limit + 1));
        $st->execute(array_merge([$from, $to], $args));
        $rows = [];
        while ($r = $st->fetch(PDO::FETCH_ASSOC)) {
            foreach (['ts', 'n', 'tx', 'rx', 'blk', 'zone', 'kpc', 'r_meas', 'r_model', 'r_cal'] as $c) $r[$c] = (int)$r[$c];
            $r['n_norm'] = $r['n_norm'] === null ? null : (int)$r['n_norm'];
            $r['silent'] = (int)($r['silent'] ?? 0); // 1: senderen var aktiv, men ikke hørt på avstanden
            foreach (['lat', 'lon', 'km', 'pwr', 'snr_meas', 'snr_model', 'snr_off', 'muf', 'kp', 'nc', 'snr_norm'] as $c) {
                $r[$c] = $r[$c] === null ? null : round((float)$r[$c], in_array($c, ['lat', 'lon'], true) ? 2 : 2);
            }
            $r['time'] = M\iso($r['ts']);
            $rows[] = $r;
        }
        $more = count($rows) > $limit;
        if ($more) array_pop($rows);
        hout(['type' => 'obs', 'from' => M\iso($from), 'to' => M\iso($to), 'count' => count($rows), 'truncated' => $more,
            'rows' => $rows], $format, array_merge(['time'], $cols));

    case 'dist':
        M\calib_dist_schema($db);
        $to = htime($_GET['to'] ?? null, $now);
        $from = htime($_GET['from'] ?? null, $to - 86400);
        if ($to <= $from) hfail(400, 'to må være etter from.');
        if ($to - $from > 7 * 86400) hfail(400, 'Høyst 7 døgn per kall.');
        if (isset($_GET['loc']) && $_GET['loc'] !== '') {
            $loc = strtoupper($_GET['loc']);
            if (!preg_match('/^[A-R]{2}([0-9]{2})?$/', $loc)) hfail(400, 'loc er 2 eller 4 tegn av en lokator, f.eks. JO eller JO59.');
            $where[] = 'loc LIKE ?';
            $args[] = "$loc%";
        }
        if (isset($_GET['dbin']) && $_GET['dbin'] !== '') {
            if (!isset(M\CALIB_DIST_BINS[(int)$_GET['dbin']]) || !ctype_digit($_GET['dbin'])) hfail(400, 'dbin er 0–' . (count(M\CALIB_DIST_BINS) - 1) . '.');
            $where[] = 'dbin = ?';
            $args[] = (int)$_GET['dbin'];
        }
        $cols = ['ts', 'src', 'band', 'dbin', 'path', 'loc', 'lat', 'lon', 'km', 'n', 'tx', 'rx', 'pwr', 'snr_meas',
            'snr_model', 'snr_km', 'kp', 'blk', 'zone', 'kpc'];
        $limit = 20000;
        $st = $db->prepare('SELECT ' . implode(',', $cols) . ' FROM calib_dist WHERE ts >= ? AND ts < ? AND '
            . implode(' AND ', $where) . ' ORDER BY ts, band, dbin, loc LIMIT ' . ($limit + 1));
        $st->execute(array_merge([$from, $to], $args));
        $rows = [];
        while ($r = $st->fetch(PDO::FETCH_ASSOC)) {
            foreach (['ts', 'dbin', 'n', 'tx', 'rx', 'blk', 'zone', 'kpc'] as $c) $r[$c] = (int)$r[$c];
            foreach (['lat', 'lon', 'km', 'pwr', 'snr_meas', 'snr_model', 'snr_km', 'kp'] as $c) {
                $r[$c] = $r[$c] === null ? null : round((float)$r[$c], 2);
            }
            $r['km_bin'] = array_slice(M\CALIB_DIST_BINS[$r['dbin']], 0, 2);
            $r['time'] = M\iso($r['ts']);
            $rows[] = $r;
        }
        $more = count($rows) > $limit;
        if ($more) array_pop($rows);
        hout(['type' => 'dist', 'from' => M\iso($from), 'to' => M\iso($to), 'bins' => M\CALIB_DIST_BINS, 'count' => count($rows),
            'truncated' => $more, 'rows' => $rows], $format, array_merge(['time'], $cols));

    case 'daily':
        $to = htime($_GET['to'] ?? null, $now);
        $from = htime($_GET['from'] ?? null, $to - 30 * 86400);
        if ($to - $from > 400 * 86400) hfail(400, 'Høyst 400 døgn per kall.');
        $floor = M\CALIB_FLOOR_DB + 84 + M\CALIB_CENSOR_MARGIN;
        $use = "snr_model IS NOT NULL AND COALESCE(silent, 0) = 0 AND ((pwr IS NOT NULL AND snr_model + snr_off >= $floor - pwr) OR snr_norm IS NOT NULL)";
        $meas = 'COALESCE(snr_norm, snr_meas)';
        $st = $db->prepare("SELECT ts - (ts % 86400) AS d, COUNT(*) AS groups, SUM(n) AS spots,
            AVG(CASE WHEN r_model = r_meas THEN 1.0 ELSE 0.0 END) AS hit_raw,
            AVG(CASE WHEN r_cal = r_meas THEN 1.0 ELSE 0.0 END) AS hit_cal,
            AVG(r_model - r_meas) AS bias_raw, AVG(r_cal - r_meas) AS bias_cal,
            SUM(CASE WHEN $use THEN 1 ELSE 0 END) AS snr_groups,
            SUM(CASE WHEN $use THEN ABS($meas - snr_model) ELSE 0 END) AS mae_raw,
            SUM(CASE WHEN $use THEN ABS($meas - snr_model - snr_off) ELSE 0 END) AS mae_cal,
            SUM(CASE WHEN $use THEN $meas - snr_model ELSE 0 END) AS err_raw
            FROM calib_obs WHERE ts >= ? AND ts < ? AND " . implode(' AND ', $where) . ' GROUP BY ts - (ts % 86400) ORDER BY d');
        $st->execute(array_merge([$from, $to], $args));
        $rows = [];
        foreach ($st->fetchAll(PDO::FETCH_ASSOC) as $r) {
            $m = (int)$r['snr_groups'];
            $rows[] = ['day' => gmdate('Y-m-d', (int)$r['d']), 'groups' => (int)$r['groups'], 'spots' => (int)$r['spots'],
                'hit_raw' => round((float)$r['hit_raw'], 3), 'hit_cal' => round((float)$r['hit_cal'], 3),
                'bias_raw' => round((float)$r['bias_raw'], 3), 'bias_cal' => round((float)$r['bias_cal'], 3),
                'snr_groups' => $m,
                'mae_raw' => $m ? round((float)$r['mae_raw'] / $m, 2) : null,
                'mae_cal' => $m ? round((float)$r['mae_cal'] / $m, 2) : null,
                'snr_err_raw' => $m ? round((float)$r['err_raw'] / $m, 2) : null];
        }
        hout(['type' => 'daily', 'from' => M\iso($from), 'to' => M\iso($to), 'rows' => $rows], $format,
            ['day', 'groups', 'spots', 'hit_raw', 'hit_cal', 'bias_raw', 'bias_cal', 'snr_groups', 'mae_raw', 'mae_cal', 'snr_err_raw']);

    case 'hours':
        $to = htime($_GET['to'] ?? null, $now);
        $from = htime($_GET['from'] ?? null, $to - 7 * 86400);
        if ($to - $from > 400 * 86400) hfail(400, 'Høyst 400 døgn per kall.');
        $st = $db->prepare('SELECT ts, src, groups FROM calib_hours WHERE ts >= ? AND ts < ? ORDER BY ts, src');
        $st->execute([$from, $to]);
        $rows = array_map(fn($r) => ['time' => M\iso((int)$r['ts']), 'src' => $r['src'], 'groups' => (int)$r['groups']],
            $st->fetchAll(PDO::FETCH_ASSOC));
        hout(['type' => 'hours', 'from' => M\iso($from), 'to' => M\iso($to), 'rows' => $rows], $format, ['time', 'src', 'groups']);

    case 'calibration':
        if (isset($_GET['at']) && $_GET['at'] !== '') {
            $at = htime($_GET['at'], $now);
            // Kalibreringen som gjaldt ved tidspunktet: den siste som var regnet ut da.
            $st = $db->prepare('SELECT body FROM calib_runs WHERE ts <= ? ORDER BY ts DESC LIMIT 1');
            $st->execute([$at + (strlen($_GET['at']) <= 10 ? 86399 : 0)]);
            $body = $st->fetchColumn();
            if ($body === false) hfail(404, 'Ingen kalibrering fra før dette tidspunktet.');
            header('Content-Type: application/json; charset=utf-8');
            header('Cache-Control: public, max-age=3600');
            echo $body;
            exit;
        }
        $rows = array_map(fn($r) => ['generated_at' => M\iso((int)$r['ts']), 'groups' => (int)$r['groups']],
            $db->query('SELECT ts, groups FROM calib_runs ORDER BY ts')->fetchAll(PDO::FETCH_ASSOC));
        hout(['type' => 'calibration', 'rows' => $rows], $format, ['generated_at', 'groups']);

    case 'confidence':
        $to = htime($_GET['to'] ?? null, $now);
        $from = htime($_GET['from'] ?? null, $to - 30 * 86400);
        if ($to - $from > 400 * 86400) hfail(400, 'Høyst 400 døgn per kall.');
        M\conf_schema($db);
        $cw = array_values(array_filter($where, fn($w) => $w !== 'src = ?'));
        $ca = isset($_GET['src']) && $_GET['src'] !== '' ? array_slice($args, 0, -1) : $args;
        if (isset($_GET['lead']) && $_GET['lead'] !== '') {
            if (!in_array((int)$_GET['lead'], M\CONF_LEADS, true) || !ctype_digit((string)$_GET['lead'])) {
                hfail(400, 'lead må være en av ' . implode(', ', M\CONF_LEADS) . '.');
            }
            $cw[] = 'lead_h = ?';
            $ca[] = (int)$_GET['lead'];
        }
        $st = $db->prepare('SELECT day_ts, path, band, lead_h, kpc, r_pred, r_meas, n FROM conf_counts
            WHERE day_ts >= ? AND day_ts < ? AND ' . implode(' AND ', $cw) . ' ORDER BY day_ts, path, band, lead_h, kpc, r_pred, r_meas');
        $st->execute(array_merge([$from - $from % 86400, $to], $ca));
        $rows = array_map(fn($r) => ['day' => gmdate('Y-m-d', (int)$r['day_ts']), 'path' => $r['path'], 'band' => $r['band'],
            'lead_h' => (int)$r['lead_h'], 'kpc' => (int)$r['kpc'], 'r_pred' => (int)$r['r_pred'], 'r_meas' => (int)$r['r_meas'],
            'n' => (int)$r['n']], $st->fetchAll(PDO::FETCH_ASSOC));
        hout(['type' => 'confidence', 'from' => M\iso($from), 'to' => M\iso($to), 'rows' => $rows], $format,
            ['day', 'path', 'band', 'lead_h', 'kpc', 'r_pred', 'r_meas', 'n']);

    case 'reliability':
        $to = htime($_GET['to'] ?? null, $now);
        $from = htime($_GET['from'] ?? null, $to - 14 * 86400);
        if ($to - $from > 400 * 86400) hfail(400, 'Høyst 400 døgn per kall.');
        M\conf_schema($db);
        $rw = ['day_ts >= ?', 'day_ts < ?'];
        $ra = [$from - $from % 86400, $to];
        if (isset($_GET['path']) && $_GET['path'] !== '') { $rw[] = 'path = ?'; $ra[] = $_GET['path']; }
        $kinds = array_merge(['open', 'open_raw', 'exact', 'exact_raw', 'rel'], array_map(fn($w) => "relw$w", M\VERIFY_REL_WEIGHTS));
        $kind = $_GET['kind'] ?? 'open';
        if (!in_array($kind, $kinds, true)) hfail(400, 'kind må være en av ' . implode(', ', $kinds) . '.');
        $rw[] = 'kind = ?';
        $ra[] = $kind;
        if (isset($_GET['lead_group']) && $_GET['lead_group'] !== '') {
            if (!in_array($_GET['lead_group'], ['0', '1'], true)) hfail(400, 'lead_group må være 0 eller 1.');
            $rw[] = 'lg = ?';
            $ra[] = (int)$_GET['lead_group'];
        }
        $st = $db->prepare('SELECT day_ts, kind, path, lg, bin, n, h, sp, sp2, sph FROM conf_prob WHERE '
            . implode(' AND ', $rw) . ' ORDER BY day_ts, path, lg, bin');
        $st->execute($ra);
        $rows = [];
        $bins = [];
        foreach ($st->fetchAll(PDO::FETCH_ASSOC) as $r) {
            $n = (int)$r['n'];
            $rows[] = ['day' => gmdate('Y-m-d', (int)$r['day_ts']), 'kind' => $r['kind'], 'path' => $r['path'],
                'lead_group' => (int)$r['lg'], 'bin' => (int)$r['bin'] * M\VERIFY_BIN_PCT, 'n' => $n, 'hits' => (int)$r['h'],
                'mean_p' => $n ? round((float)$r['sp'] / $n, 1) : null];
            $b = $bins[(int)$r['bin']] ?? [0.0, 0.0, 0.0, 0.0, 0.0];
            foreach (['n', 'h', 'sp', 'sp2', 'sph'] as $i => $c) $b[$i] += (float)$r[$c];
            $bins[(int)$r['bin']] = $b;
        }
        ksort($bins);
        hout(['type' => 'reliability', 'kind' => $kind, 'from' => M\iso($from), 'to' => M\iso($to),
            'summary' => M\verify_summary($bins), 'rows' => $rows], $format,
            ['day', 'kind', 'path', 'lead_group', 'bin', 'n', 'hits', 'mean_p']);

    case 'rqso':
        $to = htime($_GET['to'] ?? null, $now);
        $from = htime($_GET['from'] ?? null, $to - 30 * 86400);
        if ($to - $from > 400 * 86400) hfail(400, 'Høyst 400 døgn per kall.');
        M\rqso_eval_schema($db);
        $qw = array_values(array_filter($where, fn($w) => $w !== 'src = ?'));
        $qa = isset($_GET['src']) && $_GET['src'] !== '' ? array_slice($args, 0, -1) : $args;
        $st = $db->prepare('SELECT ts, band, path, mode, km, n, h, rel, r_model, r_cal, r_meas, snr_meas, snr_model, snr_off, muf
            FROM rqso_eval WHERE ts >= ? AND ts < ? AND ' . implode(' AND ', $qw) . ' ORDER BY ts, path, band');
        $st->execute(array_merge([$from, $to], $qa));
        $num = fn($v) => $v === null ? null : (float)$v;
        $rows = array_map(fn($r) => ['time' => M\iso((float)$r['ts']), 'band' => $r['band'], 'path' => $r['path'], 'mode' => $r['mode'],
            'km' => $num($r['km']), 'reports' => (int)$r['n'], 'heard' => (int)$r['h'], 'rel' => $num($r['rel']),
            'r_model' => $r['r_model'] === null ? null : (int)$r['r_model'], 'r_cal' => $r['r_cal'] === null ? null : (int)$r['r_cal'],
            'r_meas' => (int)$r['r_meas'], 'snr_meas' => $num($r['snr_meas']), 'snr_model' => $num($r['snr_model']),
            'snr_off' => $num($r['snr_off']), 'muf' => $num($r['muf'])], $st->fetchAll(PDO::FETCH_ASSOC));
        hout(['type' => 'rqso', 'from' => M\iso($from), 'to' => M\iso($to), 'rows' => $rows], $format,
            ['time', 'band', 'path', 'mode', 'km', 'reports', 'heard', 'rel', 'r_model', 'r_cal', 'r_meas', 'snr_meas', 'snr_model', 'snr_off', 'muf']);

    case 'spots':
    case 'spots_long':
        $long = $type === 'spots_long';
        $to = htime($_GET['to'] ?? null, $now);
        $from = htime($_GET['from'] ?? null, $to - ($long ? 7 : 1) * 86400);
        if ($to <= $from) hfail(400, 'to må være etter from.');
        $maxD = $long ? 31 : 7;
        if ($to - $from > $maxD * 86400) hfail(400, "Høyst $maxD døgn per kall.");
        // path er ikke en kolonne her: den blir et avstandsintervall.
        $qw = []; $qa = [];
        foreach ($where as $i => $w) {
            if ($w === '1 = 1') continue;
            if ($w === 'path = ?') {
                [$lo, $hi] = M\WSPR_PATH_KM[array_shift($args)];
                $qw[] = 'km BETWEEN ? AND ?';
                array_push($qa, $lo, $hi);
                continue;
            }
            $qw[] = $w;
            $qa[] = array_shift($args);
        }
        if (isset($_GET['loc']) && $_GET['loc'] !== '') {
            $loc = strtoupper($_GET['loc']);
            if (!preg_match('/^[A-R]{2}([0-9]{2})?$/', $loc)) hfail(400, 'loc er 2 eller 4 tegn av en lokator, f.eks. JO eller JO59.');
            if ($long) {
                $qw[] = 'tx LIKE ?';
                $qa[] = "$loc%";
            } else {
                $qw[] = '(tx LIKE ? OR rx LIKE ?)';
                array_push($qa, "$loc%", "$loc%");
            }
        }
        if ($long && isset($_GET['bin']) && $_GET['bin'] !== '') {
            if (!ctype_digit((string)$_GET['bin']) || (int)$_GET['bin'] >= count(M\SPOT_BINS) - 1) hfail(400, 'Ugyldig bin.');
            $qw[] = 'bin = ?';
            $qa[] = (int)$_GET['bin'];
        }
        $cols = $long ? ['ts', 'src', 'band', 'tx', 'bin', 'n', 'ntx', 'nrx', 'npair', 'snr', 'pwr', 'km']
            : ['ts', 'src', 'band', 'tx', 'rx', 'n', 'ntx', 'nrx', 'snr', 'pwr', 'km'];
        $limit = 20000;
        $st = $db->prepare('SELECT ' . implode(',', $cols) . ' FROM ' . ($long ? 'spot_long' : 'spot_pairs')
            . ' WHERE ts >= ? AND ts < ?' . ($qw ? ' AND ' . implode(' AND ', $qw) : '')
            . ' ORDER BY ts, src, band, tx, ' . ($long ? 'bin' : 'rx') . ' LIMIT ' . ($limit + 1));
        $st->execute(array_merge([$from, $to], $qa));
        $rows = [];
        while ($r = $st->fetch(PDO::FETCH_ASSOC)) {
            foreach (['ts', 'n', 'ntx', 'nrx', 'npair', 'km', 'bin'] as $c) if (array_key_exists($c, $r)) $r[$c] = (int)$r[$c];
            foreach (['snr', 'pwr'] as $c) $r[$c] = $r[$c] === null ? null : round((float)$r[$c], 1);
            if ($long) $r['km_bin'] = [M\SPOT_BINS[$r['bin']], M\SPOT_BINS[$r['bin'] + 1]];
            $r = ['time' => M\iso($r['ts'])] + $r;
            unset($r['ts']);
            $rows[] = $r;
        }
        $more = count($rows) > $limit;
        if ($more) array_pop($rows);
        $outCols = array_merge(['time'], array_slice($cols, 1));
        hout(['type' => $type, 'from' => M\iso($from), 'to' => M\iso($to), 'count' => count($rows), 'truncated' => $more]
            + ($long ? ['bins' => M\SPOT_BINS, 'block_h' => M\SPOT_LONG_BLOCK_S / 3600] : []) + ['rows' => $rows], $format, $outCols);

    case 'store':
        header('Cache-Control: public, max-age=300');
        header('Content-Type: application/json; charset=utf-8');
        echo json_encode(['type' => 'store', 'time' => M\iso($now)] + M\spotstore_status($db, $now),
            JSON_UNESCAPED_UNICODE | JSON_PRESERVE_ZERO_FRACTION);
        exit;

    default:
        hfail(400, 'type må være obs, dist, daily, hours, calibration, confidence, reliability, rqso, spots, spots_long eller store.');
}
