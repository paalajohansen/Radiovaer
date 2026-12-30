<?php
/* Kalibrering per strekning (avstand).
 *
 * Korreksjonen i calib.php gjelder hele avstandsklasser: eu er alt fra 500 til 2500 km og dx
 * alt over 2500 km, målt mot VOACAP for 1300 og 6500 km. En strekning på 800 km og en på
 * 2300 km får da samme korreksjon, og det samme gjør 3500 og 15 000 km. Her lærer serveren i
 * tillegg hvor mye hver avstandsbøtte (CALIB_DIST_BINS) avviker fra klassens korreksjon:
 *
 *   1. Hver time hentes WSPR-spotter gruppert etter senderens lokator, bånd og avstandsbøtte
 *      (calib_dist_query), og lagres i tabellen calib_dist med målt SNR og modellens SNR for
 *      akkurat den avstanden: klassens SNR fra prognosen pluss forskjellen mellom VOACAP-tabellene
 *      for gruppens avstand og klassens avstand (retningsfilene i voacap/dir, snitt over 8 retninger).
 *   2. Når calibration.json regnes ut på nytt, finner calib_dist_compute avviket
 *      (målt − modell for avstanden − klassens nye korreksjon) per bøtte, bånd og soltidsblokk,
 *      med samme vekting, krymping, sensurering og daglige makssteg som calib_compute.
 *      Det lagres under "dist" i calibration.json, og add_target i modellen bruker det
 *      (calibration_target_offsets) for prognosen mot et mål og i angle.php.
 *
 * Nær-avstanden (under 400 km) har ingen bøtter: der er prognosen mot målet den samme som for
 * nær-klassen. Bare WSPR brukes (kjent effekt).
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/calib.php';

// [fra km, til km, avstandsklassen prognosen mot et mål bruker der (target_class)]
const CALIB_DIST_BINS = [[400, 1000, 'eu'], [1000, 2500, 'eu'], [2500, 5000, 'dx'], [5000, 10000, 'dx'], [10000, 20000, 'dx']];
const CALIB_DIST_AZ = [0, 45, 90, 135, 180, 225, 270, 315];
const CALIB_DIST_SRC = 'wspr';
// Grupper per bøtte og time: de korte avstandene har flest spotter og ville ellers fortrengt DX.
const CALIB_DIST_PER_BIN = 120;

function calib_dist_schema(\PDO $db): void
{
    $db->exec('CREATE TABLE IF NOT EXISTS calib_dist (
        ts INTEGER NOT NULL, src VARCHAR(8) NOT NULL, band VARCHAR(4) NOT NULL, dbin INTEGER NOT NULL, loc VARCHAR(4) NOT NULL,
        path VARCHAR(4), lat REAL, lon REAL, km REAL, n INTEGER, tx INTEGER, rx INTEGER, pwr REAL, snr_meas REAL,
        kp REAL, blk INTEGER, zone INTEGER, kpc INTEGER, snr_model REAL, snr_km REAL,
        PRIMARY KEY (ts, src, band, dbin, loc))');
    $db->exec('CREATE TABLE IF NOT EXISTS calib_dist_hours (ts INTEGER NOT NULL PRIMARY KEY, groups INTEGER, done_at INTEGER)');
}

// ---------- WSPR-grupper per avstandsbøtte ----------

function calib_dist_query(int $start, int $end): string
{
    $fmt = 'Y-m-d H:i:s';
    $cls = implode(', ', array_map(fn($b, $i) => "distance >= {$b[0]} AND distance < {$b[1]}, $i",
        CALIB_DIST_BINS, array_keys(CALIB_DIST_BINS)));
    $lo = CALIB_DIST_BINS[0][0];
    $hi = CALIB_DIST_BINS[count(CALIB_DIST_BINS) - 1][1];
    $bands = implode(',', array_keys(WSPR_BAND_CODES));
    return 'SELECT band, substring(tx_loc, 1, 4) AS loc, avg(tx_lat) AS lat, avg(tx_lon) AS lon, '
        . "multiIf($cls, -1) AS dbin, count() AS n, uniqExact(tx_sign) AS tx, uniqExact(rx_sign) AS rx, "
        . 'quantileExact(0.5)(toInt16(snr) + 84 - toInt16(power)) AS snr, '
        . 'quantileExact(0.5)(power) AS pwr, avg(distance) AS km '
        . "FROM wspr.rx WHERE time >= '" . gmdate($fmt, $start) . "' AND time < '" . gmdate($fmt, $end) . "' "
        . "AND band IN ($bands) AND power BETWEEN 20 AND 50 AND distance >= $lo AND distance < $hi "
        . 'GROUP BY band, loc, dbin HAVING n >= ' . CALIB_MIN_SPOTS
        . ' ORDER BY n DESC LIMIT ' . CALIB_DIST_PER_BIN . ' BY dbin FORMAT JSON';
}

function calib_dist_parse(array $data): array
{
    $out = [];
    foreach ($data['data'] ?? [] as $r) {
        $band = WSPR_BAND_CODES[(int)$r['band']] ?? null;
        $bin = (int)$r['dbin'];
        if ($band === null || !isset(CALIB_DIST_BINS[$bin]) || !preg_match('/^[A-R]{2}[0-9]{2}$/', (string)$r['loc'])) continue;
        $out[] = ['band' => $band, 'loc' => $r['loc'], 'lat' => (float)$r['lat'], 'lon' => (float)$r['lon'],
            'dbin' => $bin, 'path' => CALIB_DIST_BINS[$bin][2], 'n' => (int)$r['n'], 'tx' => (int)$r['tx'],
            'rx' => (int)$r['rx'], 'snr' => (float)$r['snr'], 'pwr' => (float)$r['pwr'], 'km' => (float)$r['km']];
    }
    return $out;
}

function calib_dist_fetch(int $hour): ?array
{
    $body = http_get(WSPR_URL . '?query=' . rawurlencode(calib_dist_query($hour, $hour + 3600)), 60);
    $data = $body === null ? null : json_decode($body, true);
    return is_array($data) && isset($data['data']) ? calib_dist_parse($data) : null;
}

// ---------- Modellen for gruppene ----------

/** VOACAP-SNR [bånd => dB-Hz] fra retningsfilene ved $t for avstanden $km, snitt over 8 retninger. */
function calib_dist_table(array $corners, float $lat, float $lon, float $km, float $t): array
{
    $sum = [];
    foreach (CALIB_DIST_AZ as $az) {
        $snr = voacap_hour(voacap_target($lat, $lon, $corners, (float)$az, $km), $t)['snr'][0];
        foreach ($snr as $k => $v) $sum[$k] = ($sum[$k] ?? 0.0) + $v;
    }
    $out = [];
    foreach (voacap_bands() as $k => $b) $out[$b['name']] = $sum[$k] / count(CALIB_DIST_AZ);
    return $out;
}

/** Retningsfilene rundt et sted (null hvis noen mangler). */
function calib_dist_corners(array &$in, float $lat, float $lon): ?array
{
    $meta = $in['meta'];
    if (!$meta || empty($meta['targets'])) return null;
    $out = [];
    foreach (target_corners($lat, $lon, $meta['lats'], $meta['lons']) as [$la, $lo]) {
        $k = "dir_{$la}_{$lo}";
        if (!array_key_exists($k, $in['rows'])) $in['rows'][$k] = calib_read_json("{$in['dir']}/voacap/dir/{$la}_{$lo}.json");
        if (!$in['rows'][$k]) return null;
        $out[] = $in['rows'][$k];
    }
    return $out;
}

/** Legger modellens SNR for klassen (snr_model) og for gruppens avstand (snr_km) på hver gruppe. */
function calib_dist_compare(array $groups, int $hour, array &$in): array
{
    $t = $hour + 1800;
    $kp = ($in['kpAt'])((float)$t);
    $cache = [];
    $out = [];
    foreach ($groups as $g) {
        $key = $g['loc'];
        if (!isset($cache[$key])) {
            $rows = calib_voacap($in, $g['lat']);
            $vc = $rows ? voacap_at($g['lat'], $g['lon'], $rows) : null;
            $corners = $vc ? calib_dist_corners($in, $g['lat'], $g['lon']) : null;
            if (!$corners) { $cache[$key] = false; continue; }
            $nc = nowcast_paths($g['lat'], $g['lon'], (float)$t, $in['stations'], $in['sfi'], $in['kpAt'], $in['tec'] ?? null);
            $corr = array_map(fn($n) => $n['factor'], $nc);
            $measured = array_keys(array_filter($nc, fn($n) => count($n['stations']) > 0 || !empty($n['tec'])));
            $raw = forecast($g['lat'], $g['lon'], (float)$t, 1, $in['sfi'], $in['kpAt'], $corr, $vc,
                $in['vsfi'], $in['events'], $measured, 30, null, true)[0];
            $ref = [];
            foreach (['eu', 'dx'] as $pid) {
                $ref[$pid] = calib_dist_table($corners, $g['lat'], $g['lon'], (float)$in['meta']['paths'][$pid]['km'], (float)$t);
            }
            $cache[$key] = ['raw' => $raw, 'corners' => $corners, 'ref' => $ref,
                'cell' => calibration_cell($g['lat'], $g['lon'], (float)$t, $kp)];
        }
        $c = $cache[$key];
        if (!$c) continue;
        $model = $c['raw']['paths'][$g['path']]['snr'][$g['band']] ?? null;
        if ($model === null) continue;
        $tab = calib_dist_table($c['corners'], $g['lat'], $g['lon'], $g['km'], (float)$t);
        // 160 m og 6 m er ikke i retningstabellene (160 m har bare SNR forlenget fra 80 og 60 m for klassen).
        if (!isset($tab[$g['band']])) continue;
        $out[] = $g + ['ts' => $hour, 'kp' => $kp, 'blk' => $c['cell'][0], 'zone' => $c['cell'][1], 'kpc' => $c['cell'][2],
            'snr_model' => (float)$model,
            'snr_km' => round($model + $tab[$g['band']] - $c['ref'][$g['path']][$g['band']], 1)];
    }
    return $out;
}

function calib_dist_store(\PDO $db, int $hour, array $rows): void
{
    $cols = ['ts', 'src', 'band', 'dbin', 'loc', 'path', 'lat', 'lon', 'km', 'n', 'tx', 'rx', 'pwr', 'snr_meas',
        'kp', 'blk', 'zone', 'kpc', 'snr_model', 'snr_km'];
    $db->beginTransaction();
    $st = $db->prepare('REPLACE INTO calib_dist (' . implode(',', $cols) . ') VALUES (' . implode(',', array_fill(0, count($cols), '?')) . ')');
    foreach ($rows as $r) {
        $r['snr_meas'] = $r['snr'];
        $r['src'] = CALIB_DIST_SRC;
        $st->execute(array_map(fn($c) => $r[$c], $cols));
    }
    $db->prepare('REPLACE INTO calib_dist_hours (ts, groups, done_at) VALUES (?, ?, ?)')->execute([$hour, count($rows), time()]);
    $db->commit();
}

/** Logger timene som mangler (høyst CALIB_BACKFILL_H bakover). Svarer med antall timer. */
function calib_dist_log(\PDO $db, string $dataDir, int $now, ?callable $fetch = null): int
{
    calib_dist_schema($db);
    $fetch = $fetch ?? __NAMESPACE__ . '\calib_dist_fetch';
    $last = intdiv($now - CALIB_LAG_S, 3600) * 3600 - 3600;
    $want = [];
    for ($k = CALIB_BACKFILL_H - 1; $k >= 0; $k--) $want[] = $last - $k * 3600;
    $done = array_map('intval', $db->query('SELECT ts FROM calib_dist_hours WHERE ts IN (' . implode(',', $want) . ')')
        ->fetchAll(\PDO::FETCH_COLUMN));
    $inputs = null;
    $n = 0;
    foreach (array_diff($want, $done) as $hour) {
        $groups = $fetch($hour);
        if ($groups === null) continue;
        $inputs = $inputs ?? calib_inputs($dataDir);
        if (!$inputs) return $n;
        calib_dist_store($db, $hour, calib_dist_compare($groups, $hour, $inputs));
        $n++;
    }
    return $n;
}

// ---------- Korreksjonen ----------

/** Ny korreksjon per strekning. $obs gir rader fra calib_dist; $snr er klassenes nye korreksjon
 * (calibration.json "snr"), $prev forrige "dist". */
function calib_dist_compute(iterable $obs, ?array $prev, array $snr, int $now): array
{
    $nb = intdiv(24, CALIB_BLOCK_H);
    $acc = []; // nivå => nøkkel => [vekt, vektet sum]
    $used = 0; $skipped = 0;
    foreach ($obs as $o) {
        if ($o['snr_km'] === null || $o['snr_meas'] === null || $o['pwr'] === null) continue;
        $bin = (int)$o['dbin'];
        if (!isset(CALIB_DIST_BINS[$bin])) continue;
        $path = CALIB_DIST_BINS[$bin][2];
        $band = (string)$o['band'];
        $blk = (int)$o['blk'];
        $cell = (float)($snr[$path][$band][$blk][(int)$o['zone']][(int)$o['kpc']] ?? 0.0);
        $old = (float)($prev['delta'][$bin][$band][$blk] ?? 0.0);
        $model = (float)$o['snr_km'];
        if (!calib_usable($model, $cell + $old, (float)$o['pwr'])) { $skipped++; continue; }
        $used++;
        $w = exp(-max(0, $now - (int)$o['ts']) / 86400 / CALIB_TAU_D);
        $r = clamp((float)$o['snr_meas'] - $model - $cell, -CALIB_RESID_MAX, CALIB_RESID_MAX);
        foreach (["$bin|$band", "$bin|$band|$blk"] as $lvl => $k) {
            $acc[$lvl][$k][0] = ($acc[$lvl][$k][0] ?? 0.0) + $w;
            $acc[$lvl][$k][1] = ($acc[$lvl][$k][1] ?? 0.0) + $w * $r;
        }
    }
    $shrink = fn(float $parent, ?array $a): float => $a ? $parent + ($a[1] - $a[0] * $parent) / ($a[0] + CALIB_SHRINK) : $parent;
    $delta = []; $summary = [];
    foreach (CALIB_DIST_BINS as $bin => $_) {
        $delta[$bin] = []; $summary[$bin] = [];
        foreach (voacap_bands() as $b) {
            $band = $b['name'];
            $a0 = $acc[0]["$bin|$band"] ?? [0.0, 0.0];
            $e0 = $shrink(0.0, $acc[0]["$bin|$band"] ?? null);
            $step = calib_step($a0[0]);
            $row = [];
            for ($blk = 0; $blk < $nb; $blk++) {
                $target = $shrink($e0, $acc[1]["$bin|$band|$blk"] ?? null);
                $old = (float)($prev['delta'][$bin][$band][$blk] ?? 0.0);
                $row[] = round(clamp($old + clamp($target - $old, -$step, $step), -CALIB_MAX_DB, CALIB_MAX_DB), 1);
            }
            $delta[$bin][$band] = $row;
            $summary[$bin][$band] = ['weight' => round($a0[0], 1), 'target' => round($e0, 1),
                'mean' => round(array_sum($row) / $nb, 1)];
        }
    }
    return [
        'generated_at' => iso($now),
        'source' => 'WSPR (kjent effekt) gruppert etter avstand, målt mot VOACAP for gruppens avstand',
        'groups' => $used, 'skipped_weak' => $skipped,
        // [fra km, til km, klasse]; delta[bøtte][bånd][soltidsblokk] i dB, i tillegg til klassens korreksjon
        'bins' => CALIB_DIST_BINS,
        'summary' => $summary,
        'delta' => $delta,
    ];
}

function calib_dist_rows(\PDO $db, int $since): \Generator
{
    $st = $db->prepare('SELECT ts, dbin, band, blk, zone, kpc, pwr, snr_meas, snr_km FROM calib_dist
        WHERE ts >= ? AND snr_km IS NOT NULL AND snr_meas IS NOT NULL AND pwr IS NOT NULL');
    $st->execute([$since]);
    while ($r = $st->fetch(\PDO::FETCH_ASSOC)) yield $r;
}

/** Hvor godt SNR-en treffer per avstandsbøtte siste 14 døgn: med bare klassens korreksjon og
 * med korreksjonen for strekningen i tillegg (for treffsikkerhet.html). */
function calib_dist_accuracy(\PDO $db, int $now, ?array $cal): ?array
{
    if (!$cal || empty($cal['snr'])) return null;
    $dist = $cal['dist'] ?? null;
    $acc = [];
    foreach (calib_dist_rows($db, $now - 14 * 86400) as $o) {
        $bin = (int)$o['dbin'];
        if (!isset(CALIB_DIST_BINS[$bin])) continue;
        $path = CALIB_DIST_BINS[$bin][2];
        $band = (string)$o['band'];
        $blk = (int)$o['blk'];
        $cell = (float)($cal['snr'][$path][$band][$blk][(int)$o['zone']][(int)$o['kpc']] ?? 0.0);
        $d = (float)($dist['delta'][$bin][$band][$blk] ?? 0.0);
        if (!calib_usable((float)$o['snr_km'], $cell + $d, (float)$o['pwr'])) continue;
        $e = (float)$o['snr_meas'] - (float)$o['snr_km'];
        $a = &$acc[$bin];
        $a['n'] = ($a['n'] ?? 0) + 1;
        $a['raw'] = ($a['raw'] ?? 0.0) + abs($e);
        $a['cls'] = ($a['cls'] ?? 0.0) + abs($e - $cell);
        $a['dist'] = ($a['dist'] ?? 0.0) + abs($e - $cell - $d);
        $a['bias_cls'] = ($a['bias_cls'] ?? 0.0) + ($e - $cell);
        $a['bias_dist'] = ($a['bias_dist'] ?? 0.0) + ($e - $cell - $d);
        unset($a);
    }
    $out = [];
    foreach (CALIB_DIST_BINS as $bin => [$lo, $hi, $path]) {
        $a = $acc[$bin] ?? ['n' => 0];
        $n = $a['n'];
        $f = fn($k) => $n ? round($a[$k] / $n, 1) : null;
        $out[] = ['km' => [$lo, $hi], 'path' => $path, 'groups' => $n, 'mae_raw' => $f('raw'), 'mae_class' => $f('cls'),
            'mae_dist' => $f('dist'), 'err_class' => $f('bias_cls'), 'err_dist' => $f('bias_dist')];
    }
    return $out;
}

function calib_dist_prune(\PDO $db, int $now): void
{
    $db->prepare('DELETE FROM calib_dist WHERE ts < ?')->execute([$now - CALIB_KEEP_D * 86400]);
    $db->prepare('DELETE FROM calib_dist_hours WHERE ts < ?')->execute([$now - CALIB_KEEP_D * 86400]);
}
