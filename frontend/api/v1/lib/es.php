<?php
/* Sporadisk E akkurat nå, live på serveren (som backend/radiovaer/es.py).
 *
 * Timesjobben legger Es-celler fra WSPR, RBN og DX-cluster og foEs fra ionosondene i
 * data/indices.json ("es"). En Es-sky lever sjelden mer enn en time eller to, så her
 * fylles det på med ferskere data:
 * - WSPR-spotter på 17–6 m og 500–2300 km siste time fra wspr.live, høyst hvert tiende minutt;
 * - spotparene ("links") fra PSKReporter, RBN og DX-cluster som spots_latest() allerede har hentet;
 * - foEs fra ionosondene som ionosonde_stations() allerede har hentet (hvert femte minutt).
 *
 * Krever lib/model.php, lib/wspr.php (http_get) og lib/spots.php (spots_cached).
 */
declare(strict_types=1);

namespace Radiovaer;

const ES_WSPR_BANDS = [18 => ['17m', 18.1], 21 => ['15m', 21.2], 24 => ['12m', 24.93], 28 => ['10m', 28.5], 50 => ['6m', 50.2]];
const ES_KM = [500, 2300];
const ES_WINDOW_MIN = 60;
const ES_CELL_DEG = 2;
const ES_MAX_SPOTS = 5000;
const ES_SONDE_MAX_AGE_S = 7200;

function es_band_mhz(string $band): ?float
{
    foreach (ES_WSPR_BANDS as [$name, $mhz]) if ($name === $band) return $mhz;
    return null;
}

function es_wspr_query(int $since): string
{
    $bands = implode(',', array_keys(ES_WSPR_BANDS));
    return 'SELECT time, band, tx_lat, tx_lon, rx_lat, rx_lon FROM wspr.rx '
        . "WHERE time >= '" . gmdate('Y-m-d H:i:s', $since) . "' AND band IN ($bands) "
        . 'AND distance BETWEEN ' . ES_KM[0] . ' AND ' . ES_KM[1] . ' ORDER BY time DESC LIMIT ' . ES_MAX_SPOTS . ' FORMAT JSON';
}

/** Midtpunktet langs storsirkelen (som midpoint i es.py). */
function es_midpoint(float $lat1, float $lon1, float $lat2, float $lon2): array
{
    $p1 = $lat1 * RAD; $p2 = $lat2 * RAD; $l1 = $lon1 * RAD;
    $dl = ($lon2 - $lon1) * RAD;
    $bx = cos($p2) * cos($dl); $by = cos($p2) * sin($dl);
    $lat = atan2(sin($p1) + sin($p2), hypot(cos($p1) + $bx, $by));
    $lon = $l1 + atan2($by, cos($p1) + $bx);
    return [$lat / RAD, fmod(fmod($lon / RAD + 540, 360) + 360, 360) - 180];
}

/** rows: [band, mhz, lat1, lon1, lat2, lon2, tid, n]. Som _cells i es.py. */
function es_group(array $rows, string $src): array
{
    $acc = [];
    foreach ($rows as [$band, $mhz, $la1, $lo1, $la2, $lo2, $t, $n]) {
        [$lat, $lon] = es_midpoint($la1, $lo1, $la2, $lo2);
        $key = $band . '|' . (int)floor($lat / ES_CELL_DEG) . '|' . (int)floor($lon / ES_CELL_DEG);
        $c = $acc[$key] ?? ['band' => $band, 'mhz' => $mhz, 'lat' => 0.0, 'lon' => 0.0, 'n' => 0, 'time' => $t, 'src' => $src];
        $c['lat'] += $lat * $n; $c['lon'] += $lon * $n; $c['n'] += $n;
        $c['time'] = max($c['time'], $t);
        $acc[$key] = $c;
    }
    $out = [];
    foreach ($acc as $c) {
        $c['lat'] = round($c['lat'] / $c['n'], 2);
        $c['lon'] = round($c['lon'] / $c['n'], 2);
        $out[] = $c;
    }
    usort($out, fn($a, $b) => [-$a['mhz'], -$a['n'], $a['lat'], $a['lon']] <=> [-$b['mhz'], -$b['n'], $b['lat'], $b['lon']]);
    return $out;
}

/** WSPR-svaret som Es-celler (som cells i es.py). */
function es_wspr_cells(array $data): array
{
    $rows = [];
    foreach ($data['data'] ?? [] as $r) {
        $b = ES_WSPR_BANDS[(int)$r['band']] ?? null;
        if ($b === null) continue;
        $t = str_replace(' ', 'T', (string)$r['time']);
        if (substr($t, -1) !== 'Z') $t .= 'Z';
        $rows[] = [$b[0], $b[1], (float)$r['tx_lat'], (float)$r['tx_lon'], (float)$r['rx_lat'], (float)$r['rx_lon'], $t, 1];
    }
    return es_group($rows, 'wspr');
}

/** Spotpar på 17–6 m og 500–2300 km som Es-celler, per kilde (som link_cells i es.py). */
function es_link_cells(array $links, string $time): array
{
    $bySrc = [];
    foreach ($links as $x) {
        $mhz = es_band_mhz((string)$x['band']);
        [$a, $b] = [$x['a'], $x['b']];
        if ($mhz === null) continue;
        $km = distance_km((float)$a[0], (float)$a[1], (float)$b[0], (float)$b[1]);
        if ($km < ES_KM[0] || $km > ES_KM[1]) continue;
        $bySrc[$x['src'] ?? 'spots'][] = [$x['band'], $mhz, (float)$a[0], (float)$a[1], (float)$b[0], (float)$b[1], $time, max(1, (int)($x['n'] ?? 1))];
    }
    ksort($bySrc);
    $out = [];
    foreach ($bySrc as $src => $rows) $out = array_merge($out, es_group($rows, (string)$src));
    return $out;
}

function es_wspr_fetch(int $now): ?array
{
    $body = http_get(WSPR_URL . '?query=' . rawurlencode(es_wspr_query($now - ES_WINDOW_MIN * 60)), 25);
    $data = $body === null ? null : json_decode($body, true);
    if (!is_array($data) || !isset($data['data'])) return null;
    return ['time' => iso((float)$now), 'cells' => es_wspr_cells($data)];
}

/** Siste foEs per ionosonde: timesjobbens liste og de ferske målingene, nyeste per kode. */
function es_merge_sondes(array $hourly, array $stations, int $now): array
{
    $by = [];
    $items = $hourly;
    foreach ($stations as $s) {
        if (isset($s['foes'])) $items[] = ['code' => $s['code'], 'name' => $s['name'] ?? $s['code'], 'lat' => (float)$s['lat'],
            'lon' => (float)$s['lon'], 'foes' => (float)$s['foes'], 'time' => $s['time']];
    }
    foreach ($items as $s) {
        if (!isset($s['foes']) || $now - parse_time($s['time']) > ES_SONDE_MAX_AGE_S) continue;
        $prev = $by[$s['code']] ?? null;
        if ($prev === null || $s['time'] > $prev['time']) $by[$s['code']] = $s;
    }
    ksort($by);
    return array_values($by);
}

/**
 * Es-cellene og ionosondene med foEs for prognosen. $live er indices.json, $sets er settene fra
 * spots_latest(), $stations ionosondene fra ionosonde_stations().
 * Svarer med [cells, sondes, info til svaret: kilder per navn og ionosondene nær stedet].
 */
function es_latest(?array $live, array $sets, array $stations, float $lat, float $lon, ?int $now = null): array
{
    $now = $now ?? time();
    $es = $live['es'] ?? null;
    $cells = $es['cells'] ?? [];
    $sources = [];
    foreach ($cells as $c) {
        $s = $c['src'] ?? 'wspr';
        $sources[$s] = $sources[$s] ?? ['time' => $es['time'] ?? null, 'from' => 'hourly', 'cells' => 0];
        $sources[$s]['cells']++;
    }
    if (!getenv('RADIOVAER_NO_LIVE_WSPR')) {
        $w = spots_cached('es-wspr', WSPR_CACHE_S, $now, fn() => es_wspr_fetch($now));
        if ($w) {
            $cells = array_merge($cells, $w['cells']);
            $sources['wspr'] = ['time' => $w['time'], 'from' => 'live', 'cells' => count($w['cells'])];
        }
    }
    foreach ($sets as $set) {
        if (empty($set['links'])) continue;
        $lc = es_link_cells($set['links'], $set['time']);
        $cells = array_merge($cells, $lc);
        foreach ($lc as $c) {
            $s = $c['src'];
            if (($sources[$s]['from'] ?? '') !== 'spots') $sources[$s] = ['time' => $set['time'], 'from' => 'spots', 'cells' => 0];
            $sources[$s]['cells']++;
        }
    }
    $sondes = es_merge_sondes($es['sondes'] ?? [], $stations, $now);
    $near = [];
    foreach ($sondes as $s) {
        $km = distance_km($lat, $lon, $s['lat'], $s['lon']);
        if ($km <= 2000) $near[] = $s + ['km' => (int)round($km), 'muf_es' => round($s['foes'] * es_obliquity(ES_EU_KM), 1)];
    }
    usort($near, fn($a, $b) => $a['km'] <=> $b['km']);
    return [$cells, $sondes, ['sources' => $sources ?: new \stdClass(), 'sondes' => $near]];
}
