<?php
/* Solvinden ved L1 fra NOAA SWPC (Real Time Solar Wind), for tidlig stormvarsel.
 * Samme utregning som backend/radiovaer/solarwind.py. Timesjobbens indices.json kan
 * være en time gammel, og da er varselet (30–60 minutter) brukt opp. Her hentes
 * minuttdataene direkte, høyst hvert SW_CACHE_S sekund. Svarer ikke NOAA, brukes
 * forrige svar og ellers timesjobbens solar_wind.
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/model.php';
require_once __DIR__ . '/wspr.php';  // http_get()

const SW_WIND_URL = 'https://services.swpc.noaa.gov/json/rtsw/rtsw_wind_1m.json';
const SW_MAG_URL = 'https://services.swpc.noaa.gov/json/rtsw/rtsw_mag_1m.json';
const SW_CACHE_S = 300;
const SW_WINDOW_MIN = 60;
const SW_RECENT_MIN = 10;
const SW_SUMMARY_MAX_AGE_MIN = 120;
const SW_DENSITY_DEFAULT = 5.0;

function sw_num($x): ?float
{
    if (!is_numeric($x)) return null;
    $v = (float)$x;
    return is_finite($v) ? $v : null;
}

/** Én rad per minutt og satellitt, som _by_minute i solarwind.py. */
function sw_by_minute(?array $rows, array $fields): array
{
    $out = [];
    foreach ($rows ?? [] as $r) {
        if (!is_array($r) || empty($r['time_tag'])) continue;
        $rec = [];
        foreach ($fields as $name => $keys) {
            $rec[$name] = null;
            foreach ($keys as $k) {
                $v = sw_num($r[$k] ?? null);
                if ($v !== null) { $rec[$name] = $v; break; }
            }
        }
        $rec['active'] = ($r['active'] ?? true) !== false;
        $out[substr((string)$r['time_tag'], 0, 16)][(string)($r['source'] ?? '?')] = $rec;
    }
    return $out;
}

function sw_pick(array $recs, array $need): ?array
{
    ksort($recs, SORT_STRING);
    $ok = [];
    foreach ($recs as $src => $r) {
        $all = true;
        foreach ($need as $k) if ($r[$k] === null) { $all = false; break; }
        if ($all) $ok[] = [(string)$src, $r];
    }
    if (!$ok) return null;
    foreach ($ok as $x) if ($x[1]['active']) return $x;
    return $ok[0];
}

function sw_summarize(?array $wind, ?array $mag, float $now): ?array
{
    $w = sw_by_minute($wind, ['v' => ['proton_speed', 'speed'], 'n' => ['proton_density', 'density']]);
    $m = sw_by_minute($mag, ['bt' => ['bt'], 'by' => ['by_gsm'], 'bz' => ['bz_gsm']]);
    $minutes = array_keys(array_intersect_key($w, $m));
    sort($minutes, SORT_STRING);
    $rows = [];
    foreach ($minutes as $minute) {
        $pw = sw_pick($w[$minute], ['v']);
        $pm = sw_pick($m[$minute], ['bt', 'by', 'bz']);
        if ($pw === null || $pm === null) continue;
        $t = parse_time($minute . ':00');
        if ($t > $now + 300) continue;
        $rows[] = [$t, $pw[0], $pw[1], $pm[1]];
    }
    if (!$rows) return null;
    $last = $rows[count($rows) - 1][0];
    if ($now - $last > SW_SUMMARY_MAX_AGE_MIN * 60) return null;
    $win = array_values(array_filter($rows, fn($r) => $last - $r[0] < SW_WINDOW_MIN * 60));
    $recent = array_values(array_filter($win, fn($r) => $last - $r[0] < SW_RECENT_MIN * 60));
    $dens = [];
    foreach ($win as $r) if ($r[2]['n'] !== null && $r[2]['n'] > 0) $dens[] = $r[2]['n'];
    $nFill = $dens ? array_sum($dens) / count($dens) : SW_DENSITY_DEFAULT;
    $coupling = 0.0; $viscous = 0.0;
    foreach ($win as $r) {
        $coupling += newell_coupling($r[2]['v'], $r[3]['by'], $r[3]['bz']);
        $n = ($r[2]['n'] !== null && $r[2]['n'] > 0) ? $r[2]['n'] : $nFill;
        $viscous += sqrt($n) * $r[2]['v'] ** 2;
    }
    $coupling /= count($win);
    $viscous /= count($win);
    $kp = kp_from_solarwind($coupling, $viscous);
    $mean = fn(array $xs) => array_sum($xs) / count($xs);
    $speed = $mean(array_map(fn($r) => $r[2]['v'], $recent));
    $rd = [];
    foreach ($recent as $r) if ($r[2]['n'] !== null) $rd[] = $r[2]['n'];
    $srcs = array_count_values(array_map(fn($r) => $r[1], $recent));
    ksort($srcs, SORT_STRING);
    $source = '';
    foreach ($srcs as $s => $c) if ($source === '' || $c > $srcs[$source]) $source = (string)$s;
    $bzs = array_map(fn($r) => $r[3]['bz'], $win);
    return [
        'time' => iso($last),
        'source' => $source,
        'speed' => round($speed, 1),
        'density' => $rd ? round($mean($rd), 2) : null,
        'bt' => round($mean(array_map(fn($r) => $r[3]['bt'], $recent)), 2),
        'bz' => round($mean(array_map(fn($r) => $r[3]['bz'], $recent)), 2),
        'bz_min' => round(min($bzs), 2),
        'south_min' => count(array_filter($bzs, fn($b) => $b < 0)),
        'coupling' => (int)round($coupling),
        'kp_pred' => round($kp, 2),
        'g' => storm_level($kp),
        'lead_min' => (int)round(SW_L1_KM / $speed / 60),
        'window_min' => SW_WINDOW_MIN,
        'samples' => count($win),
    ];
}

/** Ferskeste solvind: [oppsummering eller null, kilde («live», «cache», «hourly» eller «none»)]. */
function solarwind_latest(?array $hourly, float $now): array
{
    $live = null; $src = 'none';
    if (!getenv('RADIOVAER_NO_LIVE_WSPR')) {
        $file = rtrim(sys_get_temp_dir(), '/') . '/radiovaer-sw-' . md5(__DIR__) . '.json';
        $cached = is_file($file) ? json_decode((string)file_get_contents($file), true) : null;
        $age = $cached ? $now - (float)$cached['fetched'] : INF;
        if ($cached && $age < SW_CACHE_S) {
            [$live, $src] = [$cached['sw'], 'cache'];
        } else {
            $lock = fopen($file . '.lock', 'c');
            if ($lock && flock($lock, LOCK_EX | LOCK_NB)) {
                $wb = http_get(SW_WIND_URL, 20);
                $mb = $wb === null ? null : http_get(SW_MAG_URL, 20);
                $sw = ($wb !== null && $mb !== null)
                    ? sw_summarize(json_decode($wb, true), json_decode($mb, true), $now) : null;
                if ($sw) {
                    file_put_contents($file . '.tmp', json_encode(['fetched' => $now, 'sw' => $sw]));
                    rename($file . '.tmp', $file);
                    [$live, $src] = [$sw, 'live'];
                }
                flock($lock, LOCK_UN);
            }
            if ($lock) fclose($lock);
            if (!$live && $cached && $cached['sw']) [$live, $src] = [$cached['sw'], 'cache'];
        }
    }
    // Den nyeste av den direkte hentede og timesjobbens.
    if ($hourly && (!$live || $hourly['time'] > $live['time'])) return [$hourly, 'hourly'];
    return [$live, $live ? $src : 'none'];
}
