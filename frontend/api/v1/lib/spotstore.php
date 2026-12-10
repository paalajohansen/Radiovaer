<?php
/* Eget spottarkiv i databasen: WSPR, PSKReporter, RBN og DX-cluster lagret time for time.
 *
 * Hvorfor: kalibreringen (calib.php) henter WSPR fra wspr.live for hver time og lagrer bare
 * gruppene den bruker (de 400 mest aktive senderne, med modellens svar). RBN og DX-cluster
 * gir bare siste time, og PSKReporter siste døgn, så alt annet forsvant. Arkivet tar vare på
 * målingene selv, uavhengig av modellen, slik at de kan brukes til ny kalibrering senere
 * (f.eks. MUF på kort hold), og som reserve når wspr.live ikke svarer.
 *
 * To tabeller, så størrelsen holder seg nede:
 *   spot_pairs  per time, kilde, bånd og par av 4-tegns lokatorer (sender → mottaker):
 *               antall spotter, stasjoner i hver ende, median SNR, effekt og avstand.
 *               Ingen kallesignaler. Beholdes SPOT_PAIRS_KEEP_D døgn.
 *   spot_long   langtidsarkivet: per 3 timer, kilde, bånd, senderens 4-tegns lokator og
 *               avstandsbøtte (SPOT_BINS, delt slik at både avstandsklassene og bøttene i
 *               calib_dist.php kan settes sammen av dem). Beholdes SPOT_LONG_KEEP_D døgn.
 *   spot_hours  hvilke timer som er lagret, per kilde.
 *
 * WSPR er stort (rundt 280 000 spotter i timen over hele verden), så bare par der minst én ende
 * er innenfor SPOT_BOX (Europa med omegn) lagres, og høyst SPOT_WSPR_PER_BAND par per bånd og
 * time (de med flest spotter). WSPR-timer som mangler, hentes igjen i opptil SPOT_BACKFILL_H timer
 * (wspr.live har historikken). De andre kildene lagres fra det kalibreringen uansett henter hver time.
 * Blir tabellene større enn SPOT_MAX_MB, slettes de eldste døgnene i spot_pairs først.
 *
 * SNR er median dB-Hz: for WSPR omregnet til 100 W (som i calib.php), ellers slik den ble målt
 * (PSKReporter FT8 +34, RBN +22, se spots.php). DX-cluster har ingen SNR (null).
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/model.php';
require_once __DIR__ . '/wspr.php';
require_once __DIR__ . '/spots.php';

const SPOT_SOURCES = ['wspr', 'pskr', 'rbn', 'dxc'];
const SPOT_BOX = [34.0, 72.0, -25.0, 45.0];   // lat fra, til, lon fra, til
const SPOT_WSPR_PER_BAND = 300;               // par per bånd og time
const SPOT_BACKFILL_H = 72;                   // WSPR-timer som tas igjen
const SPOT_HOURS_PER_RUN = 6;                 // ... høyst så mange per kjøring (nyeste først)
const SPOT_PAIRS_KEEP_D = 45;
const SPOT_LONG_KEEP_D = 800;                 // over to år, for årstider og solsyklus
const SPOT_LONG_BLOCK_S = 3 * 3600;
const SPOT_MAX_MB = 400.0;
const SPOT_BINS = [0, 50, 200, 400, 500, 1000, 1500, 2500, 3000, 5000, 7500, 10000, 20001];

function spotstore_schema(\PDO $db): void
{
    // Samme SQL for MariaDB og SQLite (testene).
    $db->exec('CREATE TABLE IF NOT EXISTS spot_pairs (
        ts INTEGER NOT NULL, src VARCHAR(4) NOT NULL, band VARCHAR(4) NOT NULL, tx CHAR(4) NOT NULL, rx CHAR(4) NOT NULL,
        n INTEGER NOT NULL, ntx SMALLINT, nrx SMALLINT, snr REAL NULL, pwr REAL NULL, km INTEGER,
        PRIMARY KEY (ts, src, band, tx, rx))');
    $db->exec('CREATE TABLE IF NOT EXISTS spot_long (
        ts INTEGER NOT NULL, src VARCHAR(4) NOT NULL, band VARCHAR(4) NOT NULL, tx CHAR(4) NOT NULL, bin SMALLINT NOT NULL,
        n INTEGER NOT NULL, ntx SMALLINT, nrx INTEGER, npair INTEGER, snr REAL NULL, pwr REAL NULL, km INTEGER,
        PRIMARY KEY (ts, src, band, tx, bin))');
    $db->exec('CREATE TABLE IF NOT EXISTS spot_hours (ts INTEGER NOT NULL, src VARCHAR(4) NOT NULL,
        pairs INTEGER, spots INTEGER, capped INTEGER, done_at INTEGER, PRIMARY KEY (ts, src))');
}

/** Indeksen i SPOT_BINS for en avstand, eller −1 utenfor. */
function spotstore_bin(float $km): int
{
    for ($i = 0; $i < count(SPOT_BINS) - 1; $i++) if ($km >= SPOT_BINS[$i] && $km < SPOT_BINS[$i + 1]) return $i;
    return -1;
}

function spotstore_in_box(float $lat, float $lon): bool
{
    [$a, $b, $c, $d] = SPOT_BOX;
    return $lat >= $a && $lat <= $b && $lon >= $c && $lon <= $d;
}

// ---------- WSPR fra wspr.live ----------

function spotstore_wspr_query(int $start, int $end): string
{
    $fmt = 'Y-m-d H:i:s';
    [$a, $b, $c, $d] = SPOT_BOX;
    $box = fn($p) => "({$p}_lat BETWEEN $a AND $b AND {$p}_lon BETWEEN $c AND $d)";
    $bands = implode(',', array_keys(WSPR_BAND_CODES));
    return 'SELECT band, substring(tx_loc, 1, 4) AS txl, substring(rx_loc, 1, 4) AS rxl, count() AS n, '
        . 'uniqExact(tx_sign) AS ntx, uniqExact(rx_sign) AS nrx, '
        . 'quantileExact(0.5)(toInt16(snr) + 84 - toInt16(power)) AS snr, quantileExact(0.5)(power) AS pwr, '
        . 'avg(distance) AS km '
        . "FROM wspr.rx WHERE time >= '" . gmdate($fmt, $start) . "' AND time < '" . gmdate($fmt, $end) . "' "
        . "AND band IN ($bands) AND (" . $box('tx') . ' OR ' . $box('rx') . ') '
        . 'GROUP BY band, txl, rxl ORDER BY band, n DESC LIMIT ' . SPOT_WSPR_PER_BAND . ' BY band FORMAT JSON';
}

/** Radene fra spotstore_wspr_query som par: band, tx, rx, n, ntx, nrx, snr, pwr, km. */
function spotstore_wspr_parse(array $data): array
{
    $out = [];
    foreach ($data['data'] ?? [] as $r) {
        $band = WSPR_BAND_CODES[(int)$r['band']] ?? null;
        $tx = strtoupper((string)$r['txl']); $rx = strtoupper((string)$r['rxl']);
        if ($band === null || !preg_match('/^[A-R]{2}[0-9]{2}$/', $tx) || !preg_match('/^[A-R]{2}[0-9]{2}$/', $rx)) continue;
        $out[] = ['band' => $band, 'tx' => $tx, 'rx' => $rx, 'n' => (int)$r['n'], 'ntx' => (int)$r['ntx'],
            'nrx' => (int)$r['nrx'], 'snr' => (float)$r['snr'], 'pwr' => (float)$r['pwr'], 'km' => (int)round((float)$r['km'])];
    }
    return $out;
}

function spotstore_wspr_fetch(int $hour): ?array
{
    $body = http_get(WSPR_URL . '?query=' . rawurlencode(spotstore_wspr_query($hour, $hour + 3600)), 60);
    $data = $body === null ? null : json_decode($body, true);
    return is_array($data) && isset($data['data']) ? spotstore_wspr_parse($data) : null;
}

// ---------- De andre kildene ----------

/** Rapporter i formen fra spots.php ([band, lat, lon, kall, lat, lon, kall, dB-Hz|null]) som par. */
function spotstore_pairs_from_reports(array $reports): array
{
    $acc = [];
    foreach ($reports as [$band, $la1, $lo1, $k1, $la2, $lo2, $k2, $snr]) {
        $tx = square_of($la1, $lo1); $rx = square_of($la2, $lo2);
        $key = "$band|$tx|$rx";
        $x = $acc[$key] ?? ['band' => $band, 'tx' => $tx, 'rx' => $rx, 'n' => 0, 'ntx' => [], 'nrx' => [], 'snr' => [], 'km' => 0.0];
        $x['n']++;
        $x['ntx'][strtoupper((string)$k1)] = true;
        $x['nrx'][strtoupper((string)$k2)] = true;
        if ($snr !== null) $x['snr'][] = (float)$snr;
        $x['km'] += distance_km($la1, $lo1, $la2, $lo2);
        $acc[$key] = $x;
    }
    $out = [];
    foreach ($acc as $x) {
        $s = $x['snr']; sort($s);
        $out[] = ['band' => $x['band'], 'tx' => $x['tx'], 'rx' => $x['rx'], 'n' => $x['n'], 'ntx' => count($x['ntx']),
            'nrx' => count($x['nrx']), 'snr' => $s ? $s[intdiv(count($s), 2)] : null, 'pwr' => null,
            'km' => (int)round($x['km'] / $x['n'])];
    }
    return $out;
}

/** Mellomlager for rapportene kalibreringen henter (spots_calib_sources), til de lagres etter kjøringen.
 * Med $take tømmes lageret og innholdet returneres som [kilde => [time => rapporter]]. */
function spotstore_buffer(?string $src = null, ?int $hour = null, array $reports = [], bool $take = false): array
{
    static $buf = [];
    if ($src !== null && $hour !== null) {
        foreach ($reports as $r) $buf[$src][$hour][] = $r;
    }
    if (!$take) return [];
    $out = $buf;
    $buf = [];
    return $out;
}

// ---------- Lagring ----------

function spotstore_put(\PDO $db, int $hour, string $src, array $pairs, ?int $now = null, bool $capped = false): void
{
    $cols = ['ts', 'src', 'band', 'tx', 'rx', 'n', 'ntx', 'nrx', 'snr', 'pwr', 'km'];
    $db->beginTransaction();
    // Timen skrives på nytt i sin helhet (f.eks. når PSKReporter hentes for flere ruter).
    $old = $db->prepare('SELECT band, tx, rx, n, ntx, nrx, snr, pwr, km FROM spot_pairs WHERE ts = ? AND src = ?');
    $old->execute([$hour, $src]);
    $have = [];
    if ($src !== 'wspr') { // WSPR hentes for hele timen på en gang og erstatter det som var
        foreach ($old->fetchAll(\PDO::FETCH_ASSOC) as $r) $have["{$r['band']}|{$r['tx']}|{$r['rx']}"] = $r;
    }
    foreach ($pairs as $p) {
        $k = "{$p['band']}|{$p['tx']}|{$p['rx']}";
        // Samme par fra en tidligere henting i samme time (andre kilder enn WSPR): behold den med flest spotter.
        if (isset($have[$k]) && (int)$have[$k]['n'] > $p['n']) continue;
        $have[$k] = $p;
    }
    $db->prepare('DELETE FROM spot_pairs WHERE ts = ? AND src = ?')->execute([$hour, $src]);
    $st = $db->prepare('INSERT INTO spot_pairs (' . implode(',', $cols) . ') VALUES (' . implode(',', array_fill(0, count($cols), '?')) . ')');
    $spots = 0;
    foreach ($have as $p) {
        $p['ts'] = $hour;
        $p['src'] = $src;
        $spots += (int)$p['n'];
        $st->execute(array_map(fn($c) => $c === 'snr' || $c === 'pwr' ? ($p[$c] === null ? null : round((float)$p[$c], 1)) : $p[$c], $cols));
    }
    $db->prepare('REPLACE INTO spot_hours (ts, src, pairs, spots, capped, done_at) VALUES (?, ?, ?, ?, ?, ?)')
        ->execute([$hour, $src, count($have), $spots, $capped ? 1 : 0, $now ?? time()]);
    spotstore_rollup($db, intdiv($hour, SPOT_LONG_BLOCK_S) * SPOT_LONG_BLOCK_S, $src);
    $db->commit();
}

/** Vektet median (vekt n) av [verdi, vekt]-par. */
function spotstore_wmedian(array $vw): ?float
{
    $vw = array_values(array_filter($vw, fn($x) => $x[0] !== null && $x[1] > 0));
    if (!$vw) return null;
    usort($vw, fn($a, $b) => $a[0] <=> $b[0]);
    $half = array_sum(array_column($vw, 1)) / 2;
    $cum = 0;
    foreach ($vw as [$v, $w]) {
        $cum += $w;
        if ($cum >= $half) return (float)$v;
    }
    return (float)end($vw)[0];
}

/** Regner langtidsraden for en 3-timersblokk på nytt fra parene i blokken. */
function spotstore_rollup(\PDO $db, int $block, string $src): void
{
    $st = $db->prepare('SELECT band, tx, rx, n, ntx, nrx, snr, pwr, km FROM spot_pairs WHERE ts >= ? AND ts < ? AND src = ?');
    $st->execute([$block, $block + SPOT_LONG_BLOCK_S, $src]);
    $acc = [];
    while ($r = $st->fetch(\PDO::FETCH_ASSOC)) {
        $bin = spotstore_bin((float)$r['km']);
        if ($bin < 0) continue;
        $k = "{$r['band']}|{$r['tx']}|$bin";
        $x = $acc[$k] ?? ['band' => $r['band'], 'tx' => $r['tx'], 'bin' => $bin, 'n' => 0, 'ntx' => 0, 'nrx' => 0,
            'pairs' => [], 'snr' => [], 'pwr' => [], 'km' => 0.0];
        $n = (int)$r['n'];
        $x['n'] += $n;
        $x['ntx'] = max($x['ntx'], (int)$r['ntx']);
        $x['nrx'] += (int)$r['nrx'];
        $x['pairs'][$r['rx']] = true;
        $x['snr'][] = [$r['snr'] === null ? null : (float)$r['snr'], $n];
        $x['pwr'][] = [$r['pwr'] === null ? null : (float)$r['pwr'], $n];
        $x['km'] += $n * (float)$r['km'];
        $acc[$k] = $x;
    }
    $db->prepare('DELETE FROM spot_long WHERE ts = ? AND src = ?')->execute([$block, $src]);
    $ins = $db->prepare('INSERT INTO spot_long (ts, src, band, tx, bin, n, ntx, nrx, npair, snr, pwr, km) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)');
    foreach ($acc as $x) {
        $snr = spotstore_wmedian($x['snr']);
        $pwr = spotstore_wmedian($x['pwr']);
        $ins->execute([$block, $src, $x['band'], $x['tx'], $x['bin'], $x['n'], $x['ntx'], $x['nrx'], count($x['pairs']),
            $snr === null ? null : round($snr, 1), $pwr === null ? null : round($pwr, 1), (int)round($x['km'] / $x['n'])]);
    }
}

/** Henter WSPR-timene som mangler (nyeste først, høyst SPOT_HOURS_PER_RUN). Svarer med en kort logglinje. */
function spotstore_log_wspr(\PDO $db, int $now, ?callable $fetch = null): string
{
    $fetch = $fetch ?? __NAMESPACE__ . '\spotstore_wspr_fetch';
    $last = intdiv($now - 8 * 60, 3600) * 3600 - 3600; // som i calib.php: spottene kommer inn noen minutter etter timen
    $st = $db->prepare("SELECT ts FROM spot_hours WHERE src = 'wspr' AND ts >= ?");
    $st->execute([$last - (SPOT_BACKFILL_H - 1) * 3600]);
    $done = array_flip(array_map('intval', $st->fetchAll(\PDO::FETCH_COLUMN)));
    $hours = 0; $pairs = 0;
    for ($k = 0; $k < SPOT_BACKFILL_H && $hours < SPOT_HOURS_PER_RUN; $k++) {
        $h = $last - $k * 3600;
        if (isset($done[$h])) continue;
        $rows = $fetch($h);
        if ($rows === null) break; // wspr.live svarer ikke: prøv igjen neste time
        $capped = false;
        foreach (array_count_values(array_column($rows, 'band')) as $c) if ($c >= SPOT_WSPR_PER_BAND) $capped = true;
        spotstore_put($db, $h, 'wspr', $rows, $now, $capped);
        $hours++; $pairs += count($rows);
    }
    return "spottarkiv $hours WSPR-timer ($pairs par)";
}

/** Lagrer rapportene kalibreringen har hentet fra de andre kildene (spotstore_buffer). */
function spotstore_log_buffered(\PDO $db, int $now, ?array $buffered = null): string
{
    $other = [];
    foreach ($buffered ?? spotstore_buffer(null, null, [], true) as $src => $byHour) {
        if (!in_array($src, SPOT_SOURCES, true) || $src === 'wspr') continue;
        foreach ($byHour as $h => $reports) {
            $p = spotstore_pairs_from_reports($reports);
            spotstore_put($db, (int)$h, $src, $p, $now);
            $other[$src] = ($other[$src] ?? 0) + count($p);
        }
    }
    return implode(', ', array_map(fn($s, $n) => "$s $n par", array_keys($other), $other));
}

// ---------- Opprydding og størrelse ----------

/** Tabellenes størrelse i MB (bare MariaDB/MySQL; ellers null). */
function spotstore_size_mb(\PDO $db): ?float
{
    if ($db->getAttribute(\PDO::ATTR_DRIVER_NAME) !== 'mysql') return null;
    $v = $db->query("SELECT SUM(data_length + index_length) FROM information_schema.tables
        WHERE table_schema = DATABASE() AND table_name IN ('spot_pairs', 'spot_long', 'spot_hours')")->fetchColumn();
    return $v === null ? null : round((float)$v / 1048576, 1);
}

function spotstore_prune(\PDO $db, int $now): void
{
    $db->prepare('DELETE FROM spot_pairs WHERE ts < ?')->execute([$now - SPOT_PAIRS_KEEP_D * 86400]);
    $db->prepare('DELETE FROM spot_long WHERE ts < ?')->execute([$now - SPOT_LONG_KEEP_D * 86400]);
    $db->prepare('DELETE FROM spot_hours WHERE ts < ?')->execute([$now - SPOT_LONG_KEEP_D * 86400]);
    // For stort: slett det eldste døgnet med par (men aldri den siste uka). Langtidsarkivet beholdes.
    $mb = spotstore_size_mb($db);
    if ($mb !== null && $mb > SPOT_MAX_MB) {
        $old = (int)$db->query('SELECT MIN(ts) FROM spot_pairs')->fetchColumn();
        if ($old > 0 && $old < $now - 7 * 86400) $db->prepare('DELETE FROM spot_pairs WHERE ts < ?')->execute([$old + 86400]);
    }
}

/** Oversikt for history.php?type=store. */
function spotstore_status(\PDO $db, int $now): array
{
    $out = ['sources' => [], 'size_mb' => spotstore_size_mb($db), 'max_mb' => SPOT_MAX_MB,
        'keep_days' => ['pairs' => SPOT_PAIRS_KEEP_D, 'long' => SPOT_LONG_KEEP_D], 'box' => SPOT_BOX,
        'wspr_pairs_per_band' => SPOT_WSPR_PER_BAND, 'bins' => SPOT_BINS];
    foreach (['spot_pairs' => 'pairs', 'spot_long' => 'long'] as $t => $k) {
        foreach ($db->query("SELECT src, COUNT(*) c, MIN(ts) a, MAX(ts) b FROM $t GROUP BY src")->fetchAll(\PDO::FETCH_ASSOC) as $r) {
            $out['sources'][$r['src']][$k] = ['rows' => (int)$r['c'], 'from' => iso((int)$r['a']), 'to' => iso((int)$r['b'])];
        }
    }
    $st = $db->prepare('SELECT src, COUNT(*) h, SUM(pairs) p, SUM(spots) s, SUM(capped) c FROM spot_hours WHERE ts >= ? GROUP BY src');
    $st->execute([$now - 86400]);
    foreach ($st->fetchAll(\PDO::FETCH_ASSOC) as $r) {
        $out['sources'][$r['src']]['last_24h'] = ['hours' => (int)$r['h'], 'pairs' => (int)$r['p'], 'spots' => (int)$r['s'],
            'capped_hours' => (int)$r['c']];
    }
    ksort($out['sources']);
    return $out;
}

// ---------- Reserve for kalibreringen ----------

/**
 * WSPR-grupper for calib.php (samme form som calib_fetch) laget av arkivet, når wspr.live ikke svarer.
 * Bare sendere innenfor SPOT_BOX (der alle parene er lagret), og stille grupper bare med mottakere
 * innenfor SPOT_BOX og når ingen bånd nådde taket på antall par (ellers kan par mangle). Antall
 * sendere og mottakere og medianene er omtrentlige (satt sammen av parene). Null når timen mangler.
 */
function spotstore_calib_groups(\PDO $db, int $hour, int $minSpots = 3, int $maxGroups = 400): ?array
{
    $h = $db->prepare("SELECT capped FROM spot_hours WHERE ts = ? AND src = 'wspr'");
    $h->execute([$hour]);
    $capped = $h->fetchColumn();
    if ($capped === false) return null;
    $st = $db->prepare("SELECT band, tx, rx, n, ntx, nrx, snr, pwr, km FROM spot_pairs WHERE ts = ? AND src = 'wspr'");
    $st->execute([$hour]);
    $codes = array_flip(WSPR_BAND_CODES);
    $heard = []; $active = []; $listen = [];
    while ($r = $st->fetch(\PDO::FETCH_ASSOC)) {
        $tx = locator_latlon($r['tx']); $rx = locator_latlon($r['rx']);
        if (!$tx || !$rx) continue;
        $n = (int)$r['n'];
        if (spotstore_in_box($rx[0], $rx[1])) {
            $l = "{$r['band']}|{$r['rx']}";
            $listen[$l] = ['band' => $codes[$r['band']] ?? 0, 'loc' => $r['rx'], 'lat' => $rx[0], 'lon' => $rx[1],
                'rx' => ($listen[$l]['rx'] ?? 0) + (int)$r['nrx']];
        }
        if (!spotstore_in_box($tx[0], $tx[1])) continue;
        $pwr = (float)$r['pwr'];
        if ($pwr < 20 || $pwr > 50) continue; // som calib_query
        $path = path_of((float)$r['km']);
        $a = "{$r['band']}|{$r['tx']}";
        $active[$a] = $active[$a] ?? ['band' => $codes[$r['band']] ?? 0, 'loc' => $r['tx'], 'lat' => $tx[0], 'lon' => $tx[1],
            'n' => 0, 'tx' => 0, 'pwr' => [], 'n_nvis' => 0, 'n_eu' => 0, 'n_dx' => 0];
        $active[$a]['n'] += $n;
        $active[$a]['tx'] = max($active[$a]['tx'], (int)$r['ntx']);
        $active[$a]['pwr'][] = [$pwr, $n];
        if ($path === null) continue;
        $active[$a]["n_$path"] += $n;
        $g = "{$r['band']}|{$r['tx']}|$path";
        $x = $heard[$g] ?? ['band' => $r['band'], 'loc' => $r['tx'], 'lat' => $tx[0], 'lon' => $tx[1], 'path' => $path,
            'n' => 0, 'tx' => 0, 'rx' => 0, 'snr' => [], 'pwr' => [], 'km' => 0.0];
        $x['n'] += $n;
        $x['tx'] = max($x['tx'], (int)$r['ntx']);
        $x['rx'] += (int)$r['nrx'];
        $x['snr'][] = [(float)$r['snr'], $n];
        $x['pwr'][] = [$pwr, $n];
        $x['km'] += $n * (float)$r['km'];
        $heard[$g] = $x;
    }
    $groups = [];
    foreach ($heard as $x) {
        if ($x['n'] < $minSpots) continue;
        $groups[] = ['band' => $x['band'], 'loc' => $x['loc'], 'lat' => $x['lat'], 'lon' => $x['lon'], 'path' => $x['path'],
            'n' => $x['n'], 'tx' => $x['tx'], 'rx' => $x['rx'], 'snr' => spotstore_wmedian($x['snr']),
            'pwr' => spotstore_wmedian($x['pwr']), 'km' => round($x['km'] / $x['n'], 1)];
    }
    usort($groups, fn($a, $b) => $b['n'] <=> $a['n']);
    $groups = array_slice($groups, 0, $maxGroups);
    if ((int)$capped === 0 && function_exists(__NAMESPACE__ . '\calib_silent')) {
        $act = array_map(fn($a) => ['pwr' => spotstore_wmedian($a['pwr'])] + $a, array_values($active));
        $silent = calib_silent(['data' => $act], ['data' => array_values($listen)]);
        $groups = array_merge($groups, calib_silent_for($groups, $silent));
    }
    return $groups;
}
