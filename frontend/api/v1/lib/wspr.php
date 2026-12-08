<?php
/* WSPR-spotter siste time fra wspr.live, samlet i celler som i backend/radiovaer/wsprnow.py.
 * Svaret lagres i serverens midlertidige mappe og hentes på nytt når det er eldre
 * enn WSPR_CACHE_S. Svarer ikke wspr.live, brukes forrige svar (høyst 2 timer
 * gammelt) og ellers data/wspr.json fra timesjobben.
 *
 * For prognosen mot et valgt mål hentes også spotparene der én ende er nær stedet
 * (wspr_links_latest), i samme form som "links" i backend/radiovaer/spots.py.
 * Krever lib/spots.php (spots_cached).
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

// ---------- Spotpar rundt et sted, til prognosen mot et valgt mål ----------

const WSPR_LINK_RADIUS_KM = 600.0;  // litt mer enn WSPR_RADIUS_KM i model.php
const WSPR_LINK_MIN_KM = 400;
const WSPR_LINK_MAX_ROWS = 5000;

/** SQL-vilkår for at ($la, $lo) ligger i en boks rundt stedet (tar hensyn til datolinja). */
function wspr_box_sql(string $la, string $lo, float $lat, float $lon): string
{
    $dlat = WSPR_LINK_RADIUS_KM / 111.0;
    $sql = sprintf('%s BETWEEN %.2f AND %.2f', $la, $lat - $dlat, $lat + $dlat);
    $cos = cos(min(89.0, abs($lat) + $dlat) * M_PI / 180);
    $dlon = WSPR_LINK_RADIUS_KM / (111.0 * max($cos, 0.01));
    if ($dlon >= 180) return $sql;
    $w = $lon - $dlon; $e = $lon + $dlon;
    if ($w < -180) return $sql . sprintf(' AND (%s >= %.2f OR %s <= %.2f)', $lo, $w + 360, $lo, $e);
    if ($e > 180) return $sql . sprintf(' AND (%s >= %.2f OR %s <= %.2f)', $lo, $w, $lo, $e - 360);
    return $sql . sprintf(' AND %s BETWEEN %.2f AND %.2f', $lo, $w, $e);
}

function wspr_links_query(int $since, int $until, float $lat, float $lon): string
{
    $fmt = 'Y-m-d H:i:s';
    $bands = implode(',', array_keys(WSPR_BAND_CODES));
    [$dy, $dx] = WSPR_CELL_DEG;
    return "SELECT band, floor(tx_lat / $dy) AS cy1, floor(tx_lon / $dx) AS cx1, "
        . "floor(rx_lat / $dy) AS cy2, floor(rx_lon / $dx) AS cx2, "
        . 'avg(toFloat64(tx_lat)) AS lat1, avg(toFloat64(tx_lon)) AS lon1, '
        . 'avg(toFloat64(rx_lat)) AS lat2, avg(toFloat64(rx_lon)) AS lon2, '
        . 'uniqExact(tx_sign, rx_sign) AS n, '
        . 'quantileExact(0.5)(toInt16(snr) + 84 - toInt16(power)) AS snr '
        . 'FROM wspr.rx '
        . "WHERE time >= '" . gmdate($fmt, $since) . "' AND time < '" . gmdate($fmt, $until) . "' "
        . "AND band IN ($bands) AND power BETWEEN 20 AND 50 AND distance >= " . WSPR_LINK_MIN_KM . ' '
        . 'AND ((' . wspr_box_sql('tx_lat', 'tx_lon', $lat, $lon) . ') OR ('
        . wspr_box_sql('rx_lat', 'rx_lon', $lat, $lon) . ')) '
        . 'GROUP BY band, cy1, cx1, cy2, cx2 ORDER BY n DESC LIMIT ' . WSPR_LINK_MAX_ROWS . ' FORMAT JSON';
}

/**
 * Rader fra wspr_links_query → lenker som build_links i spots.php. Sender→mottaker og
 * mottaker→sender mellom de samme cellene slås sammen: antallene legges sammen og SNR
 * blir snittet av medianene, vektet med antall.
 */
function wspr_links(array $data): array
{
    $acc = [];
    foreach ($data['data'] ?? [] as $r) {
        $band = WSPR_BAND_CODES[(int)$r['band']] ?? null;
        if ($band === null) continue;
        $n = (int)$r['n'];
        $e1 = [[(int)(float)$r['cy1'], (int)(float)$r['cx1']], (float)$r['lat1'], (float)$r['lon1']];
        $e2 = [[(int)(float)$r['cy2'], (int)(float)$r['cx2']], (float)$r['lat2'], (float)$r['lon2']];
        if ($e2[0] < $e1[0]) [$e1, $e2] = [$e2, $e1];
        $key = $band . '|' . implode(',', $e1[0]) . '|' . implode(',', $e2[0]);
        $x = $acc[$key] ?? ['band' => $band, 'a' => [0.0, 0.0], 'b' => [0.0, 0.0], 'n' => 0, 'snr' => 0.0];
        $x['a'][0] += $e1[1] * $n; $x['a'][1] += $e1[2] * $n;
        $x['b'][0] += $e2[1] * $n; $x['b'][1] += $e2[2] * $n;
        $x['n'] += $n;
        $x['snr'] += (float)$r['snr'] * $n;
        $acc[$key] = $x;
    }
    $out = [];
    foreach ($acc as $x) {
        if ($x['n'] <= 0) continue;
        $out[] = ['src' => 'wspr', 'band' => $x['band'],
            'a' => [round($x['a'][0] / $x['n'], 2), round($x['a'][1] / $x['n'], 2)],
            'b' => [round($x['b'][0] / $x['n'], 2), round($x['b'][1] / $x['n'], 2)],
            'n' => $x['n'], 'snr' => round($x['snr'] / $x['n'], 1)];
    }
    usort($out, fn($p, $q) => [$p['band'], -$p['n'], $p['a'], $p['b']] <=> [$q['band'], -$q['n'], $q['a'], $q['b']]);
    return $out;
}

/** Spotpar fra wspr.live med én ende nær stedet, siste time. Mellomlagres per rute på 1° × 2° i 10 minutter. */
function wspr_links_latest(float $lat, float $lon, ?int $now = null): ?array
{
    $now = $now ?? time();
    if (getenv('RADIOVAER_NO_LIVE_WSPR')) return null;
    $clat = floor($lat) + 0.5; $clon = 2 * floor($lon / 2) + 1;
    $name = sprintf('wsprlinks-%d_%d', (int)floor($lat), (int)floor($lon / 2) * 2);
    return spots_cached($name, WSPR_CACHE_S, $now, function () use ($now, $clat, $clon): ?array {
        $q = wspr_links_query($now - WSPR_WINDOW_MIN * 60, $now, $clat, $clon);
        $body = http_get(WSPR_URL . '?query=' . rawurlencode($q), 25);
        $data = $body === null ? null : json_decode($body, true);
        if (!is_array($data) || !isset($data['data'])) return null;
        return ['time' => iso($now), 'window_min' => WSPR_WINDOW_MIN, 'links' => wspr_links($data)];
    });
}
