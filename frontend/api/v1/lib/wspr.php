<?php
/* WSPR-spotter siste time fra wspr.live, samlet i celler som i backend/radiovaer/wsprnow.py.
 * Svaret lagres i serverens midlertidige mappe og hentes på nytt når det er eldre
 * enn WSPR_CACHE_S. Svarer ikke wspr.live, brukes forrige svar (høyst 2 timer
 * gammelt) og ellers data/wspr.json fra timesjobben.
 */
declare(strict_types=1);

namespace Radiovaer;

const WSPR_URL = 'https://db1.wspr.live/';
const WSPR_BAND_CODES = [1 => '160m', 3 => '80m', 5 => '60m', 7 => '40m', 10 => '30m', 14 => '20m',
    18 => '17m', 21 => '15m', 24 => '12m', 28 => '10m', 50 => '6m'];
const WSPR_PATH_KM = ['nvis' => [50, 400], 'eu' => [500, 2500], 'dx' => [3000, 10000]];
const WSPR_WINDOW_MIN = 60;
const WSPR_CELL_DEG = [2, 4];
const WSPR_MAX_ROWS = 20000;
const WSPR_CACHE_S = 600;
const WSPR_STALE_S = 7200;

function wspr_query(int $since, int $until): string
{
    $fmt = 'Y-m-d H:i:s';
    $cls = implode(', ', array_map(fn($p, $r) => "distance BETWEEN {$r[0]} AND {$r[1]}, '$p'",
        array_keys(WSPR_PATH_KM), WSPR_PATH_KM));
    $bands = implode(',', array_keys(WSPR_BAND_CODES));
    [$dy, $dx] = WSPR_CELL_DEG;
    return "SELECT band, floor(e.1 / $dy) AS cy, floor(e.2 / $dx) AS cx, "
        . 'avg(e.1) AS lat, avg(e.2) AS lon, '
        . "multiIf($cls, 'x') AS path, count() AS n, uniqExact(e.3) AS st, "
        . 'quantileExact(0.5)(toInt16(snr) + 84 - toInt16(power)) AS snr '
        . 'FROM wspr.rx ARRAY JOIN [(toFloat64(tx_lat), toFloat64(tx_lon), toString(tx_sign)), '
        . '(toFloat64(rx_lat), toFloat64(rx_lon), toString(rx_sign))] AS e '
        . "WHERE time >= '" . gmdate($fmt, $since) . "' AND time < '" . gmdate($fmt, $until) . "' "
        . "AND band IN ($bands) AND power BETWEEN 20 AND 50 "
        . 'GROUP BY band, cy, cx, path ORDER BY n DESC LIMIT ' . WSPR_MAX_ROWS . ' FORMAT JSON';
}

/** Som cells() i wsprnow.py. */
function wspr_cells(array $data): array
{
    $acc = [];
    foreach ($data['data'] ?? [] as $r) {
        $band = WSPR_BAND_CODES[(int)$r['band']] ?? null;
        if ($band === null) continue;
        $n = (int)$r['n'];
        $key = $band . '|' . (int)(float)$r['cy'] . '|' . (int)(float)$r['cx'];
        $c = $acc[$key] ?? ['band' => $band, 'lat' => 0.0, 'lon' => 0.0, 'n' => 0, 'act' => 0];
        $c['lat'] += (float)$r['lat'] * $n;
        $c['lon'] += (float)$r['lon'] * $n;
        $c['n'] += $n;
        $c['act'] = max($c['act'], (int)$r['st']);
        if (isset(WSPR_PATH_KM[$r['path']])) $c[$r['path']] = [(int)$r['st'], round((float)$r['snr'], 1)];
        $acc[$key] = $c;
    }
    $out = [];
    foreach ($acc as $c) {
        $c['lat'] = round($c['lat'] / $c['n'], 2);
        $c['lon'] = round($c['lon'] / $c['n'], 2);
        unset($c['n']);
        $out[] = $c;
    }
    usort($out, fn($a, $b) => [$a['band'], -$a['act']] <=> [$b['band'], -$b['act']]);
    return $out;
}

function http_get(string $url, int $timeout): ?string
{
    if (function_exists('curl_init')) {
        $ch = curl_init($url);
        curl_setopt_array($ch, [CURLOPT_RETURNTRANSFER => true, CURLOPT_TIMEOUT => $timeout,
            CURLOPT_FOLLOWLOCATION => true, CURLOPT_USERAGENT => 'radiovaer/0.1 (lb7pj.no/radiovaer)']);
        $body = curl_exec($ch);
        $ok = $body !== false && curl_getinfo($ch, CURLINFO_HTTP_CODE) === 200;
        curl_close($ch);
        return $ok ? $body : null;
    }
    $ctx = stream_context_create(['http' => ['timeout' => $timeout, 'user_agent' => 'radiovaer/0.1 (lb7pj.no/radiovaer)']]);
    $body = @file_get_contents($url, false, $ctx);
    return $body === false ? null : $body;
}

function wspr_fetch(int $now): ?array
{
    $body = http_get(WSPR_URL . '?query=' . rawurlencode(wspr_query($now - WSPR_WINDOW_MIN * 60, $now)), 25);
    $data = $body === null ? null : json_decode($body, true);
    if (!is_array($data) || !isset($data['data'])) return null;
    return ['time' => gmdate('Y-m-d\TH:i:s\Z', $now), 'window_min' => WSPR_WINDOW_MIN,
        'source' => 'WSPR via wspr.live', 'cells' => wspr_cells($data)];
}

/** Ferske celler: fra cachen, fra wspr.live, eller fra timesjobbens fil. Svarer med [data, kilde]. */
function wspr_latest(string $dataDir, ?int $now = null): array
{
    $now = $now ?? time();
    // Testene kjører uten nett: da brukes bare timesjobbens fil.
    if (getenv('RADIOVAER_NO_LIVE_WSPR')) return wspr_hourly($dataDir);
    $file = rtrim(sys_get_temp_dir(), '/') . '/radiovaer-wspr-' . md5(__DIR__) . '.json';
    $cached = is_file($file) ? json_decode((string)file_get_contents($file), true) : null;
    $age = $cached ? $now - (int)parse_time($cached['time']) : PHP_INT_MAX;
    if ($cached && $age < WSPR_CACHE_S) return [$cached, 'cache'];
    // Bare én forespørsel om gangen henter nytt; de andre bruker det de har.
    $lock = fopen($file . '.lock', 'c');
    if ($lock && flock($lock, LOCK_EX | LOCK_NB)) {
        $fresh = wspr_fetch($now);
        if ($fresh) {
            file_put_contents($file . '.tmp', json_encode($fresh));
            rename($file . '.tmp', $file);
        }
        flock($lock, LOCK_UN);
        fclose($lock);
        if ($fresh) return [$fresh, 'live'];
    } elseif ($lock) {
        fclose($lock);
    }
    if ($cached && $age < WSPR_STALE_S) return [$cached, 'cache'];
    return wspr_hourly($dataDir);
}

function wspr_hourly(string $dataDir): array
{
    $hourly = @file_get_contents($dataDir . '/wspr.json');
    $hourly = $hourly === false ? null : json_decode($hourly, true);
    return $hourly ? [$hourly, 'hourly'] : [null, 'none'];
}
