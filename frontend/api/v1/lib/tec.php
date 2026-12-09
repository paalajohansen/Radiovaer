<?php
/* TEC-kart fra GNSS (NOAA SWPC GloTEC), som tec.py. Timesjobbens data/tec.json kan
 * være opptil en time gammel; GloTEC kommer hvert 10. minutt (filer på HH:M5, rundt
 * 15–30 minutter forsinket). Her hentes siste fil direkte, høyst hvert TEC_CACHE_S
 * sekund, og den nyeste av den og timesjobbens fil brukes. Svarer ikke NOAA, prøves
 * det ikke igjen før etter TEC_CACHE_S.
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/wspr.php';  // http_get()

const TEC_BASE = 'https://services.swpc.noaa.gov/products/glotec/geojson_2d_urt/glotec_icao_';
const TEC_CACHE_S = 600;
const TEC_LATENCY_S = 900;
const TEC_TRIES = 4;
const TEC_KEYS = ['tec', 'TEC', 'vtec', 'VTEC'];

/** Rutenett fra én GloTEC-fil, som parse_geojson i tec.py; null hvis den ikke har TEC. */
function tec_parse(array $data, string $timeTag): ?array
{
    $vals = [];
    $lats = [];
    $lons = [];
    foreach ($data['features'] ?? [] as $f) {
        $g = $f['geometry'] ?? [];
        $c = $g['coordinates'] ?? null;
        if (($g['type'] ?? '') === 'Point' && $c) {
            $la = (float)$c[1]; $lo = (float)$c[0];
        } elseif (($g['type'] ?? '') === 'Polygon' && !empty($c[0])) {
            $ring = $c[0];
            if (count($ring) > 1 && $ring[0] == $ring[count($ring) - 1]) array_pop($ring);
            $la = array_sum(array_column($ring, 1)) / count($ring);
            $lo = array_sum(array_column($ring, 0)) / count($ring);
        } else {
            continue;
        }
        $v = null;
        foreach (TEC_KEYS as $k) if (isset($f['properties'][$k]) && is_numeric($f['properties'][$k])) { $v = (float)$f['properties'][$k]; break; }
        if ($v === null || is_nan($v) || $v < 0 || $v > 500) continue;
        $la = round($la, 3);
        $lo = round(fmod(fmod($lo + 180, 360) + 360, 360) - 180, 3);
        $vals["$la|$lo"] = $v;
        $lats["$la"] = $la;
        $lons["$lo"] = $lo;
    }
    if (count($vals) < 100) return null;
    $lats = array_values($lats); sort($lats);
    $lons = array_values($lons); sort($lons);
    $tec = [];
    foreach ($lats as $la) {
        $row = [];
        foreach ($lons as $lo) $row[] = isset($vals["$la|$lo"]) ? round($vals["$la|$lo"], 1) : null;
        $tec[] = $row;
    }
    return ['time' => iso(parse_time($timeTag)), 'source' => 'NOAA SWPC GloTEC (GNSS)', 'lats' => $lats, 'lons' => $lons, 'tec' => $tec];
}

/** Nyeste TEC-kart (live eller timesjobbens). Svarer med [rutenett eller null, kilde]. */
function tec_latest(string $dataDir, ?int $now = null): array
{
    $now = $now ?? time();
    $s = @file_get_contents($dataDir . '/tec.json');
    $hourly = $s === false ? null : json_decode($s, true);
    $live = tec_live($now);
    if ($live && (!$hourly || $live['time'] > $hourly['time'])) return [$live, 'live'];
    return [$hourly ?: null, $hourly ? 'hourly' : 'none'];
}

function tec_live(int $now): ?array
{
    // Testene kjører uten nett.
    if (getenv('RADIOVAER_NO_LIVE_WSPR')) return null;
    $file = rtrim(sys_get_temp_dir(), '/') . '/radiovaer-tec-' . md5(__DIR__) . '.json';
    $cached = is_file($file) ? json_decode((string)file_get_contents($file), true) : null;
    if ($cached && $now - (int)$cached['fetched'] < TEC_CACHE_S) return $cached['grid'];
    $lock = fopen($file . '.lock', 'c');
    if (!$lock || !flock($lock, LOCK_EX | LOCK_NB)) {
        if ($lock) fclose($lock);
        return $cached['grid'] ?? null;
    }
    // Filene heter etter tidspunktet, på hele ti minutter pluss fem.
    $t = intdiv($now - TEC_LATENCY_S - 300, 600) * 600 + 300;
    $grid = null;
    for ($i = 0; $i < TEC_TRIES && $grid === null; $i++, $t -= 600) {
        if ($cached && !empty($cached['grid']) && $cached['grid']['time'] >= iso((float)$t)) break;
        $body = http_get(TEC_BASE . gmdate('Ymd\THis\Z', $t) . '.geojson', 20);
        $data = $body === null ? null : json_decode($body, true);
        if (is_array($data)) $grid = tec_parse($data, gmdate('Y-m-d\TH:i:s\Z', $t));
    }
    $grid = $grid ?? ($cached['grid'] ?? null);
    file_put_contents($file . '.tmp', json_encode(['fetched' => $now, 'grid' => $grid]));
    rename($file . '.tmp', $file);
    flock($lock, LOCK_UN);
    fclose($lock);
    return $grid;
}
