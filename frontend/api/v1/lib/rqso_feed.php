<?php
/* Lesesiden for rapportene fra ringqso.no (reports.php, ringen.html): de siste rapportene, hver med det
 * modellen ventet for samme bånd, avstand og time.
 *
 * Det modellen ventet, er det samme som i kalibreringen og treffsikkerheten (rqso_eval, lib/ringqso.php):
 * rapportene fra timen gruppert per bånd, avstand og 4-tegns lokator midt mellom endene, og modellens SNR
 * for standardstasjonen (100 W, 2 dBi, boligstrøk) med kalibreringen, uten rapportene selv. Timer som ikke er
 * gjort opp ennå (timen som går, og timen før timesjobben har vært innom), regnes ut her på samme måte og
 * mellomlagres i RQSO_FEED_CACHE_S sekunder. Rapportene ligger da på samme skala: snr_ref.
 *
 * Svaret har aldri lokatorer, kallesignaler eller id-er; avstanden rundes til 10 km.
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/calib.php';

const RQSO_FEED_DEFAULT_H = 12;
const RQSO_FEED_MAX_H = 7 * 24;
const RQSO_FEED_LIMIT = 300;      // flest rapporter i ett svar (de nyeste)
const RQSO_FEED_LIVE_H = 6;       // timer som kan regnes ut her når de ikke er gjort opp ennå
const RQSO_FEED_CACHE_S = 300;

/** Ratingen et signal (dB-Hz for standardstasjonen) gir i modusen, med samme MUF-grense som rqso_group_rel. */
function rqso_feed_rating(float $snr, string $mode, string $band, string $path, ?float $muf): int
{
    $r = snr_rate($snr, MODE_LEVELS[$mode] ?? MODE_LEVELS['ssb']);
    if ($muf === null) return $r;
    $mhz = 0.0;
    foreach (BANDS as $b) if ($b['name'] === $band) $mhz = $b['mhz'];
    if ($mhz > $muf + ($path === 'nvis' ? nvis_extra($band)[0] : 0.0)) $r = min($r, 1);
    return $r;
}

/** Gruppenøkkelen rapporten havner i (som rqso_hour_groups). */
function rqso_feed_key(array $r): string
{
    $loc = square_of(((float)$r['lat'] + (float)$r['to_lat']) / 2, ((float)$r['lon'] + (float)$r['to_lon']) / 2);
    return "{$r['band']}|{$r['path']}|$loc";
}

/** Timens grupper fra rqso_eval: [nøkkel => snr_model, snr_off, muf, rel]. */
function rqso_feed_eval(\PDO $db, int $hour): array
{
    $st = $db->prepare('SELECT band, path, loc, rel, snr_model, snr_off, muf FROM rqso_eval WHERE ts = ?');
    $st->execute([$hour]);
    $out = [];
    foreach ($st->fetchAll(\PDO::FETCH_ASSOC) as $g) {
        $out["{$g['band']}|{$g['path']}|{$g['loc']}"] = [
            'snr_model' => $g['snr_model'] === null ? null : (float)$g['snr_model'], 'snr_off' => (float)($g['snr_off'] ?? 0),
            'muf' => $g['muf'] === null ? null : (float)$g['muf'], 'rel' => $g['rel'] === null ? null : (float)$g['rel']];
    }
    return $out;
}

/** Timens grupper regnet ut nå (som calib_log gjør for timen), mellomlagret. Null uten data. */
function rqso_feed_live(\PDO $db, string $dataDir, int $hour, array $reports, int $now, ?array &$inputs, ?array $cal): ?array
{
    $sig = md5(json_encode(array_map(fn($r) => [$r['ts'], $r['received'], $r['band'], $r['snr_ref']], $reports)));
    $file = rtrim(sys_get_temp_dir(), '/') . '/radiovaer-rqsofeed-' . $hour . '-' . md5(__DIR__) . '.json';
    $c = is_file($file) ? json_decode((string)file_get_contents($file), true) : null;
    if (is_array($c) && ($c['sig'] ?? '') === $sig && $now - (int)filemtime($file) < RQSO_FEED_CACHE_S) return $c['groups'];
    $groups = rqso_calib_fetch($hour, $db);
    if (!$groups) return null;
    $inputs = $inputs ?? calib_inputs($dataDir);
    if (!$inputs) return null;
    $out = [];
    foreach (calib_compare($groups, $hour, $inputs, $cal) as $g) {
        $out["{$g['band']}|{$g['path']}|{$g['loc']}"] = [
            'snr_model' => $g['snr_model'] === null ? null : (float)$g['snr_model'], 'snr_off' => (float)$g['snr_off'],
            'muf' => $g['muf'] === null ? null : (float)$g['muf'], 'rel' => rqso_group_rel($g, $cal)];
    }
    @file_put_contents($file . '.tmp', json_encode(['sig' => $sig, 'groups' => $out], JSON_PRESERVE_ZERO_FRACTION));
    @rename($file . '.tmp', $file);
    return $out;
}

/**
 * Rapportene fra $from til $to (nyeste først), hver med "expected" fra modellen, og et sammendrag per bånd.
 * $filters: band, path.
 */
function rqso_feed(\PDO $db, string $dataDir, int $now, int $from, int $to, array $filters = []): array
{
    rqso_schema($db);
    rqso_eval_schema($db);
    $where = ['ts >= ?', 'ts < ?', 'path IS NOT NULL'];
    $args = [$from, $to];
    foreach (['band', 'path'] as $k) {
        if (($filters[$k] ?? null) !== null) { $where[] = "$k = ?"; $args[] = $filters[$k]; }
    }
    $st = $db->prepare('SELECT ts, received, band, mhz, mode, bw, lat, lon, to_lat, to_lon, km, path, report, noise, noise_assumed, heard, at_noise,
        snr_db, snr_ref, bound FROM rqso_reports WHERE ' . implode(' AND ', $where) . ' ORDER BY ts DESC, received DESC LIMIT '
        . (RQSO_FEED_LIMIT + 1));
    $st->execute($args);
    $rows = $st->fetchAll(\PDO::FETCH_ASSOC);
    $truncated = count($rows) > RQSO_FEED_LIMIT;
    if ($truncated) array_pop($rows);

    $byHour = [];
    foreach ($rows as $r) $byHour[intdiv((int)$r['ts'], 3600) * 3600][] = $r;
    $cal = calib_read_json("$dataDir/calib/calibration.json");
    $inputs = null;
    $groups = [];
    $source = [];
    foreach ($byHour as $hour => $rs) {
        $g = rqso_feed_eval($db, $hour);
        $missing = false;
        foreach ($rs as $r) if (!isset($g[rqso_feed_key($r)])) $missing = true;
        $source[$hour] = 'eval';
        if ($missing && $hour >= intdiv($now, 3600) * 3600 - (RQSO_FEED_LIVE_H - 1) * 3600) {
            // Alle rapportene fra timen (også dem filtrene tok bort), så gruppene blir som i kalibreringen.
            $q = $db->prepare('SELECT ts, received, band, snr_ref FROM rqso_reports WHERE ts >= ? AND ts < ? AND path IS NOT NULL ORDER BY ts, received, band');
            $q->execute([$hour, $hour + 3600]);
            $live = rqso_feed_live($db, $dataDir, $hour, $q->fetchAll(\PDO::FETCH_ASSOC), $now, $inputs, $cal);
            if ($live !== null) { $g = $live + $g; $source[$hour] = 'live'; }
        }
        $groups[$hour] = $g;
    }

    $out = [];
    $sum = [];
    foreach ($rows as $r) {
        $hour = intdiv((int)$r['ts'], 3600) * 3600;
        $g = $groups[$hour][rqso_feed_key($r)] ?? null;
        $mode = (string)($r['mode'] ?: 'ssb');
        $heard = (bool)$r['heard'];
        $snrRef = (float)$r['snr_ref'];
        $exp = null;
        if ($g && $g['snr_model'] !== null) {
            $e = $g['snr_model'] + $g['snr_off'];
            $exp = ['snr_ref' => round($e, 1), 'rating' => rqso_feed_rating($e, $mode, $r['band'], $r['path'], $g['muf']),
                'rel' => $g['rel'] === null ? null : (int)round($g['rel']), 'muf' => $g['muf'] === null ? null : round($g['muf'], 1),
                'from' => $source[$hour] === 'live' ? 'now' : 'hourly'];
        }
        $item = [
            'time' => iso((float)$r['ts']), 'band' => $r['band'], 'mode' => $mode, 'km' => (int)(round((float)$r['km'] / 10) * 10),
            'path' => $r['path'], 'report' => $r['report'], 'noise' => $r['noise'], 'noise_assumed' => (int)($r['noise_assumed'] ?? 0) === 1, 'heard' => $heard, 'at_noise' => (bool)$r['at_noise'],
            'snr_db' => $r['snr_db'] === null ? null : (float)$r['snr_db'], 'snr_ref' => $snrRef, 'bound' => (bool)$r['bound'],
            'rating' => $heard ? snr_rate($snrRef, MODE_LEVELS[$mode] ?? MODE_LEVELS['ssb']) : 0,
            // Ratingen for den som lyttet, ut fra målt SNR (signal over støygulvet i båndbredden). En hørt og
            // lesbar rapport er minst «svakt». Uten SNR (gammel rapport som ikke kunne regnes om): som rating.
            'rating_own' => !$heard ? 0 : ($r['snr_db'] === null ? snr_rate($snrRef, MODE_LEVELS[$mode] ?? MODE_LEVELS['ssb'])
                : max(1, snr_rate((float)$r['snr_db'] + 10 * log10((float)($r['bw'] ?: RQSO_BW[$mode] ?? 2400.0)), MODE_LEVELS[$mode] ?? MODE_LEVELS['ssb']))),
            'expected' => $exp,
            // Målt minus ventet (dB). For uhørte rapporter en øvre grense.
            'diff' => $exp ? round($snrRef - $exp['snr_ref'], 1) : null,
        ];
        $out[] = $item;
        $s = &$sum[$r['band']];
        $s ??= ['reports' => 0, 'heard' => 0, 'compared' => 0, 'diff_sum' => 0.0, 'rel_sum' => 0.0, 'rel_n' => 0, 'hit' => 0];
        $s['reports']++;
        $s['heard'] += $heard ? 1 : 0;
        if ($exp && $heard) { $s['compared']++; $s['diff_sum'] += $item['diff']; }
        if ($exp) $s['hit'] += $exp['rating'] === $item['rating'] ? 1 : 0;
        if ($exp && $exp['rel'] !== null) { $s['rel_sum'] += $exp['rel']; $s['rel_n']++; }
        unset($s);
    }
    $bands = [];
    foreach (BANDS as $b) {
        $s = $sum[$b['name']] ?? null;
        if (!$s) continue;
        $bands[$b['name']] = ['reports' => $s['reports'], 'heard' => $s['heard'],
            'mean_diff' => $s['compared'] ? round($s['diff_sum'] / $s['compared'], 1) : null, 'compared' => $s['compared'],
            'mean_rel' => $s['rel_n'] ? (int)round($s['rel_sum'] / $s['rel_n']) : null,
            'rating_hits' => $s['hit']];
    }
    $levels = [];
    foreach (MODE_LEVELS as $m => $l) $levels[$m] = $l;
    $last = $db->query('SELECT MAX(ts) FROM rqso_reports WHERE path IS NOT NULL')->fetchColumn();
    return ['time' => iso((float)$now), 'from' => iso((float)$from), 'to' => iso((float)$to), 'count' => count($out),
        'truncated' => $truncated, 'last_report' => $last ? iso((float)$last) : null, 'levels' => $levels,
        'bw' => RQSO_BW, 'bands' => (object)$bands, 'reports' => $out];
}
