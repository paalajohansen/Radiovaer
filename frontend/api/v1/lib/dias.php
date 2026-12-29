<?php
/* Ionosonder fra DIAS (European Digital Upper Atmosphere Server, National Observatory of
 * Athens), som dias.py: Chilton (RL052), som KC2G ikke har, og reserve for de andre
 * europeiske ionosondene når KC2G mangler dem eller henger etter (eldre enn
 * DIAS_FRESH_MIN minutter). DIAS har ingen kvalitetsscore, så grove feiltolkinger
 * kastes: først alt utenfor DIAS_PLAUS ganger modellens foF2, så det som avviker fra
 * naboene i tid.
 * Hentes høyst hvert DIAS_CACHE_S sekund; svarer ikke DIAS, brukes forrige svar.
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/wspr.php';  // http_get()

const DIAS_URL = 'https://electron.space.noa.gr/ionostream/api/v2/idb/sao';
const DIAS_CHARS = ['foF2', 'mufD', 'hF2', 'foEs'];
const DIAS_STATIONS = [
    'AT138' => ['Athens, Greece', 38.0, 23.5],
    'DB049' => ['Dourbes, Belgium', 50.1, 4.6],
    'EA036' => ['El Arenosillo, Spain', 37.1, -6.7],
    'EB040' => ['Roquetes, Spain', 40.8, 0.5],
    'JR055' => ['Juliusruh, Germany', 54.6, 13.4],
    'PQ052' => ['Pruhonice, Czech Republic', 50.0, 14.6],
    'RL052' => ['Chilton, United Kingdom', 51.5, -0.6],
    'RO041' => ['Rome, Italy RO041', 41.8, 12.5],
    'SO148' => ['Sopron, Hungary', 47.63, 16.72],
    'TR170' => ['EISCAT Tromso, Norway', 69.58, 19.22],
];
const DIAS_RECENT_H = 2.0;
const DIAS_FRESH_MIN = 60.0;
const DIAS_SPIKE_WIN_MIN = 60.0;
const DIAS_SPIKE_NEAR = 4;
const DIAS_SPIKE_RATIO = 1.6;
const DIAS_PLAUS = [0.4, 1.8];
const DIAS_CS_CHECKED = 75;
const DIAS_CS_LONE = 30;
const DIAS_CACHE_S = 300;
const DIAS_STALE_S = 3 * 3600;

function dias_val($x): ?float
{
    if ($x === null) return null;
    $x = (float)$x;
    return ($x >= 9990 || $x <= 0) ? null : $x;
}

function dias_keep(float $x, array $others): bool
{
    $ok = 0;
    foreach ($others as $o) if ($x >= $o / DIAS_SPIKE_RATIO && $x <= $o * DIAS_SPIKE_RATIO) $ok++;
    return 2 * $ok >= count($others);
}

/** Siste rensede måling per ionosonde fra SAO-svaret, i samme form som iono_parse().
 * $plaus(lat, lon, t) gir modellens foF2 (som plaus i dias.py). */
function dias_parse(array $entries, ?callable $plaus = null): array
{
    $by = [];
    foreach ($entries as $e) {
        $code = $e['dataset']['ursi_code'] ?? null;
        $ts = $e['dataset']['timestamp'] ?? null;
        if (!isset(DIAS_STATIONS[$code]) || !$ts) continue;
        $sc = $e['scaled'] ?? [];
        $t = parse_time($ts);
        $by[$code][(string)(int)$t] = ['t' => $t, 'fof2' => dias_val($sc['foF2'] ?? null), 'mufd' => dias_val($sc['mufD'] ?? null),
            'hf2' => dias_val($sc['hF2'] ?? null), 'foes' => dias_val($sc['foEs'] ?? null)];
    }
    $out = [];
    ksort($by);
    foreach ($by as $code => $rows) {
        ksort($rows);
        [, $plat, $plon] = DIAS_STATIONS[$code];
        $ms = array_values(array_filter($rows, function ($m) use ($plaus, $plat, $plon) {
            if ($m['fof2'] === null) return false;
            if ($plaus === null) return true;
            $r = $m['fof2'] / $plaus($plat, $plon, $m['t']);
            return $r >= DIAS_PLAUS[0] && $r <= DIAS_PLAUS[1];
        }));
        // Nyeste først: den første som består sammenligningen, er siste gode måling.
        for ($i = count($ms) - 1; $i >= 0; $i--) {
            $m = $ms[$i];
            $near = [];
            foreach ($ms as $j => $o) {
                if ($j !== $i && abs($o['t'] - $m['t']) <= DIAS_SPIKE_WIN_MIN * 60) $near[] = $o;
            }
            usort($near, fn($a, $b) => abs($a['t'] - $m['t']) <=> abs($b['t'] - $m['t']));
            $near = array_slice($near, 0, DIAS_SPIKE_NEAR);
            if ($near && !dias_keep($m['fof2'], array_column($near, 'fof2'))) continue;
            $mu = array_values(array_filter(array_column($near, 'mufd'), fn($v) => $v !== null));
            $mufd = ($m['mufd'] !== null && $mu && !dias_keep($m['mufd'], $mu)) ? null : $m['mufd'];
            [$name, $lat, $lon] = DIAS_STATIONS[$code];
            $item = ['code' => $code, 'name' => $name, 'lat' => $lat, 'lon' => $lon, 'id' => null,
                'time' => iso($m['t']), 'fof2' => $m['fof2'], 'mufd' => $mufd, 'hmf2' => null,
                'hf2' => $m['hf2'] !== null ? round($m['hf2'], 1) : null,
                'cs' => count($near) >= 2 ? DIAS_CS_CHECKED : DIAS_CS_LONE, 'src' => 'dias'];
            if ($m['foes'] !== null) $item['foes'] = round($m['foes'], 2);
            $out[$code] = $item;
            break;
        }
    }
    return $out;
}

/** Fletter DIAS inn der $byCode mangler ionosonden eller har en måling eldre enn DIAS_FRESH_MIN. */
function dias_merge(array $byCode, array $dias, int $now): array
{
    foreach ($dias as $code => $st) {
        $old = $byCode[$code] ?? null;
        if ($old !== null && ($now - parse_time($old['time']) <= DIAS_FRESH_MIN * 60 || $old['time'] >= $st['time'])) continue;
        if ($old !== null && isset($old['profile'])) $st['profile'] = $old['profile'];
        $byCode[$code] = $st;
    }
    ksort($byCode);
    return $byCode;
}

function dias_live(int $now, ?callable $plaus = null): ?array
{
    // Testene kjører uten nett (RADIOVAER_NO_DIAS: testen av KC2G-cachen alene).
    if (getenv('RADIOVAER_NO_LIVE_WSPR') || getenv('RADIOVAER_NO_DIAS')) return null;
    $file = rtrim(sys_get_temp_dir(), '/') . '/radiovaer-dias-' . md5(__DIR__) . '.json';
    $cached = is_file($file) ? json_decode((string)file_get_contents($file), true) : null;
    $age = $cached ? $now - (int)$cached['fetched'] : PHP_INT_MAX;
    // Svarte ikke DIAS sist, prøves det ikke igjen før om DIAS_CACHE_S sekunder.
    $tried = $cached ? $now - (int)($cached['tried'] ?? $cached['fetched']) : PHP_INT_MAX;
    if ($cached && ($age < DIAS_CACHE_S || $tried < DIAS_CACHE_S)) return $age < DIAS_STALE_S ? $cached['stations'] : null;
    $lock = fopen($file . '.lock', 'c');
    if ($lock && flock($lock, LOCK_EX | LOCK_NB)) {
        $q = 'start=' . gmdate('Y-m-d\TH:i:s', $now - (int)(DIAS_RECENT_H * 3600))
            . '&end=' . gmdate('Y-m-d\TH:i:s', $now + 300);
        foreach (DIAS_CHARS as $c) $q .= '&characteristics=' . $c;
        $body = http_get(DIAS_URL . '?' . $q, 10);
        $data = $body === null ? null : json_decode($body, true);
        $fresh = is_array($data) && array_is_list($data) ? ['fetched' => $now, 'tried' => $now, 'stations' => dias_parse($data, $plaus)] : null;
        $write = $fresh ?? ['fetched' => $cached['fetched'] ?? 0, 'tried' => $now, 'stations' => $cached['stations'] ?? []];
        file_put_contents($file . '.tmp', json_encode($write));
        rename($file . '.tmp', $file);
        flock($lock, LOCK_UN);
        fclose($lock);
        if ($fresh) return $fresh['stations'];
    } elseif ($lock) {
        fclose($lock);
    }
    return ($cached && $age < DIAS_STALE_S) ? $cached['stations'] : null;
}
