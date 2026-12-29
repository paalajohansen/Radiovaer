<?php
/* Ferske ionosondemålinger (foF2, MUF(3000), hmF2, foEs) fra prop.kc2g.com, som samler dem
 * fra GIRO og INGV. Ionosondene måler hvert 5.–15. minutt; timesjobbens
 * data/ionosondes.json kan være opptil en time gammel. Her hentes siste måling
 * direkte, høyst hvert IONO_CACHE_S sekund, og flettes inn i timesjobbens liste, som
 * har døgnprofilene (se ionosondes.py). Svarer ikke KC2G, brukes forrige svar
 * (høyst IONO_STALE_S gammelt) og ellers timesjobbens fil alene. DIAS (lib/dias.php) fyller
 * inn ionosondene KC2G mangler eller henger etter med.
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/wspr.php';  // http_get()
require_once __DIR__ . '/dias.php';

const IONO_URL = 'https://prop.kc2g.com/api/stations.json?maxage=21600';
const IONO_CACHE_S = 300;
const IONO_STALE_S = 3 * 3600;
const IONO_MIN_CONFIDENCE = 25;

/** Siste gode måling per ionosonde fra stations.json, som parse_stations i ionosondes.py. */
function iono_parse(array $data): array
{
    $out = [];
    foreach ($data as $row) {
        $st = $row['station'] ?? [];
        if (!isset($row['fof2'], $row['time'], $st['code'])) continue;
        $cs = $row['cs'] ?? null;
        if ($cs !== null && $cs >= 0 && $cs < IONO_MIN_CONFIDENCE) continue;
        $item = [
            'code' => $st['code'], 'name' => $st['name'] ?? $st['code'],
            'lat' => (float)$st['latitude'], 'lon' => (float)$st['longitude'], 'id' => $st['id'] ?? null,
            'time' => iso(parse_time($row['time'])), 'fof2' => (float)$row['fof2'],
            'mufd' => isset($row['mufd']) ? (float)$row['mufd'] : null,
            'hmf2' => isset($row['hmf2']) ? round((float)$row['hmf2'], 1) : null,
            'hf2' => isset($row['hf2']) ? round((float)$row['hf2'], 1) : null,
            'cs' => ($cs !== null && $cs >= 0) ? $cs : 50,
            'src' => ($row['source'] ?? null) === 'dias' ? 'dias' : 'kc2g',
        ];
        // foEs (sporadisk E rett over ionosonden), til lib/es.php.
        if (isset($row['foes'])) $item['foes'] = round((float)$row['foes'], 2);
        $prev = $out[$item['code']] ?? null;
        if ($prev === null || $item['time'] > $prev['time']) $out[$item['code']] = $item;
    }
    return $out;
}

/** Timesjobbens ionosonder med ferskere målinger flettet inn. Svarer med [stasjoner, kilde, tidspunkt].
 * $plaus(lat, lon, t) er modellens foF2, til rensingen av DIAS; uten den regnes den fra indices.json. */
function ionosonde_stations(string $dataDir, ?int $now = null, ?callable $plaus = null): array
{
    $now = $now ?? time();
    $hourly = @file_get_contents($dataDir . '/ionosondes.json');
    $hourly = $hourly === false ? null : json_decode($hourly, true);
    $byCode = [];
    foreach ($hourly['stations'] ?? [] as $st) $byCode[$st['code']] = $st;
    [$live, $src, $time] = ionosonde_live($now);
    foreach ($live ?? [] as $code => $st) {
        $old = $byCode[$code] ?? null;
        if ($old !== null && $old['time'] >= $st['time']) continue;
        if ($old !== null && isset($old['profile'])) $st['profile'] = $old['profile'];
        $byCode[$code] = $st;
    }
    if ($plaus === null) {
        $idx = json_decode((string)@file_get_contents($dataDir . '/indices.json'), true);
        $psfi = (float)($idx['sfi'] ?? 120);
        $pkp = (float)($idx['kp_now'] ?? 2);
        $plaus = fn(float $la, float $lo, float $t): float => iono($la, $lo, $t, $psfi, $pkp)['fof2'];
    }
    $dias = dias_live($now, $plaus);
    if ($dias) {
        $byCode = dias_merge($byCode, $dias, $now);
        if ($live === null) $src = 'dias';
    }
    ksort($byCode);
    if ($live === null && !$dias) return [array_values($byCode), $hourly ? 'hourly' : 'none', $hourly['fetched_at'] ?? null];
    return [array_values($byCode), $src, $time ?? iso((float)$now)];
}

function ionosonde_live(int $now): array
{
    // Testene kjører uten nett: da brukes bare timesjobbens fil.
    if (getenv('RADIOVAER_NO_LIVE_WSPR')) return [null, 'hourly', null];
    $file = rtrim(sys_get_temp_dir(), '/') . '/radiovaer-iono-' . md5(__DIR__) . '.json';
    $cached = is_file($file) ? json_decode((string)file_get_contents($file), true) : null;
    $age = $cached ? $now - (int)$cached['fetched'] : PHP_INT_MAX;
    if ($cached && $age < IONO_CACHE_S) return [$cached['stations'], 'cache', iso((float)$cached['fetched'])];
    $lock = fopen($file . '.lock', 'c');
    if ($lock && flock($lock, LOCK_EX | LOCK_NB)) {
        $body = http_get(IONO_URL, 15);
        $data = $body === null ? null : json_decode($body, true);
        $fresh = is_array($data) && $data ? ['fetched' => $now, 'stations' => iono_parse($data)] : null;
        if ($fresh) {
            file_put_contents($file . '.tmp', json_encode($fresh));
            rename($file . '.tmp', $file);
        }
        flock($lock, LOCK_UN);
        fclose($lock);
        if ($fresh) return [$fresh['stations'], 'live', iso((float)$now)];
    } elseif ($lock) {
        fclose($lock);
    }
    if ($cached && $age < IONO_STALE_S) return [$cached['stations'], 'cache', iso((float)$cached['fetched'])];
    return [null, 'hourly', null];
}
