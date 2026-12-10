<?php
/* Faktiske spotter fra PSKReporter, Reverse Beacon Network og DX-cluster, samlet i
 * celler som i backend/radiovaer/spots.py (se der for kildene og SNR-omregningen).
 *
 * PSKReporter hentes for lokatorruten (4 tegn) stedet ligger i, høyst hvert tiende
 * minutt per rute (PSKReporter ber om høyst hvert femte). RBN og DX-cluster hentes
 * fra HamQTH for hele verden, høyst hvert femte minutt. Svarene lagres i serverens
 * midlertidige mappe; svarer ikke en kilde, brukes forrige svar (høyst 2 timer
 * gammelt) og ellers data/spots.json fra timesjobben.
 *
 * SNR fra PSKReporter og RBN normaliseres med hver stasjons typiske nivå når det er kjent
 * (data/calib/stations.json fra lib/stations.php): sender og mottakers nivå trekkes fra.
 *
 * Krever lib/model.php og lib/wspr.php (http_get).
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/stations.php';

const SPOTS_CELL_DEG = [2, 4];
const PSKR_URL = 'https://retrieve.pskreporter.info/query';
const PSKR_WINDOW_S = 900;
const PSKR_CACHE_S = 600;
const RBN_URL = 'https://www.hamqth.com/api/v2/rbn';
const RBN_WINDOW_S = 900;
const DXC_URL = 'https://www.hamqth.com/api/v2/spots';
const DXC_WINDOW_S = 3600;
const HAMQTH_CACHE_S = 300;
const SPOTS_STALE_S = 7200;
const PSKR_DBHZ = 34;
const RBN_DBHZ = 22;
const BAND_KHZ = [['160m', 1800, 2000], ['80m', 3500, 4000], ['60m', 5250, 5450], ['40m', 7000, 7300],
    ['30m', 10100, 10150], ['20m', 14000, 14350], ['17m', 18068, 18168], ['15m', 21000, 21450],
    ['12m', 24890, 24990], ['10m', 28000, 29700], ['6m', 50000, 54000]];

/** Avrunding med halve bort fra null, som _r i spots.py. */
function rnd(float $x, int $nd): float
{
    $f = 10 ** $nd;
    return ($x < 0 ? -1 : 1) * floor(abs($x) * $f + 0.5) / $f;
}

function band_of(float $khz): ?string
{
    foreach (BAND_KHZ as [$name, $lo, $hi]) if ($khz >= $lo && $khz <= $hi) return $name;
    return null;
}

/** Midten av en Maidenhead-lokator med 4 eller 6 tegn, som locator_latlon i spots.py. */
function locator_latlon(string $loc): ?array
{
    $loc = trim($loc);
    if (strlen($loc) < 4) return null;
    $a = strtoupper($loc[0]); $b = strtoupper($loc[1]); $c = $loc[2]; $d = $loc[3];
    if (!($a >= 'A' && $a <= 'R' && $b >= 'A' && $b <= 'R' && ctype_digit($c) && ctype_digit($d))) return null;
    $lon = (ord($a) - 65) * 20 + (int)$c * 2 - 180;
    $lat = (ord($b) - 65) * 10 + (int)$d - 90;
    if (strlen($loc) >= 6) {
        $e = strtolower($loc[4]); $f = strtolower($loc[5]);
        if ($e >= 'a' && $e <= 'x' && $f >= 'a' && $f <= 'x') {
            return [rnd($lat + (ord($f) - 97 + 0.5) / 24, 4), rnd($lon + (ord($e) - 97 + 0.5) / 12, 4)];
        }
    }
    return [$lat + 0.5, $lon + 1.0];
}

/** 4-tegns lokator for et sted. */
function square_of(float $lat, float $lon): string
{
    $lo = $lon + 180; $la = min($lat + 90, 179.999);
    return chr(65 + intdiv((int)floor($lo), 20)) . chr(65 + intdiv((int)floor($la), 10))
        . (string)intdiv((int)floor($lo) % 20, 2) . (string)((int)floor($la) % 10);
}

function path_of(float $km): ?string
{
    foreach (WSPR_PATH_KM as $p => [$lo, $hi]) if ($km >= $lo && $km <= $hi) return $p;
    return null;
}

/** SNR for en rapport med senderens og mottakerens kjente nivå trukket fra (som normalize i spots.py).
 * Svarer med [dB-Hz, om minst én av dem var kjent]. */
function normalize_snr(?array $stations, string $src, string $band, string $tx, string $rx, float $snr): array
{
    $ot = station_file_offset($stations, $src, 't', $tx, $band);
    $or = station_file_offset($stations, $src, 'r', $rx, $band);
    return [rnd($snr - ($ot ?? 0.0) - ($or ?? 0.0), 1), $ot !== null || $or !== null];
}

/** Rapportene med normalisert SNR (som normalize_reports i spots.py), til build_links. */
function normalize_reports(array $reports, string $src, ?array $stations): array
{
    if ($stations === null) return $reports;
    foreach ($reports as &$r) {
        if ($r[7] !== null) $r[7] = normalize_snr($stations, $src, $r[0], $r[3], $r[6], (float)$r[7])[0];
    }
    unset($r);
    return $reports;
}

/** Som build_cells i spots.py. Rapport: [bånd, lat1, lon1, kall1, lat2, lon2, kall2, dB-Hz eller null].
 * Med $stations (stations.json) normaliseres SNR, og cellen får "nrm": rapporter der minst én stasjon var kjent. */
function build_cells(array $reports, string $src, ?array $stations = null): array
{
    $acc = [];
    foreach ($reports as [$band, $la1, $lo1, $k1, $la2, $lo2, $k2, $snr]) {
        $p = path_of(distance_km($la1, $lo1, $la2, $lo2));
        $known = false;
        if ($stations !== null && $snr !== null) [$snr, $known] = normalize_snr($stations, $src, $band, $k1, $k2, (float)$snr);
        foreach ([[$la1, $lo1, $k1], [$la2, $lo2, $k2]] as [$la, $lo, $k]) {
            $key = $band . '|' . (int)floor($la / SPOTS_CELL_DEG[0]) . '|' . (int)floor($lo / SPOTS_CELL_DEG[1]);
            $c = $acc[$key] ?? ['band' => $band, 'lat' => 0.0, 'lon' => 0.0, 'n' => 0, 'nrm' => 0, 'act' => [], 'p' => []];
            $c['lat'] += $la; $c['lon'] += $lo; $c['n']++;
            if ($known) $c['nrm']++;
            $c['act'][$k] = true;
            if ($p !== null) {
                $c['p'][$p]['st'][$k] = true;
                if (!isset($c['p'][$p]['snr'])) $c['p'][$p]['snr'] = [];
                if ($snr !== null) $c['p'][$p]['snr'][] = $snr;
            }
            $acc[$key] = $c;
        }
    }
    $out = [];
    foreach ($acc as $c) {
        $cell = ['src' => $src, 'band' => $c['band'], 'lat' => rnd($c['lat'] / $c['n'], 2),
            'lon' => rnd($c['lon'] / $c['n'], 2), 'act' => $src !== 'dxc' ? count($c['act']) : 0];
        foreach ($c['p'] as $p => $q) {
            $s = $q['snr']; sort($s);
            $cell[$p] = [count($q['st']), $s ? (float)$s[intdiv(count($s), 2)] : null];
        }
        if ($stations !== null) $cell['nrm'] = $c['nrm'];
        $out[] = $cell;
    }
    usort($out, fn($a, $b) => [$a['band'], -$a['act'], $a['lat'], $a['lon']] <=> [$b['band'], -$b['act'], $b['lat'], $b['lon']]);
    return $out;
}

const LINK_MIN_KM = 400.0;

/** Som build_links i spots.py: spotpar mellom to celler, til prognosen mot et valgt mål. */
function build_links(array $reports, string $src): array
{
    $acc = [];
    foreach ($reports as [$band, $la1, $lo1, $k1, $la2, $lo2, $k2, $snr]) {
        if (distance_km($la1, $lo1, $la2, $lo2) < LINK_MIN_KM) continue;
        $e1 = [[(int)floor($la1 / SPOTS_CELL_DEG[0]), (int)floor($lo1 / SPOTS_CELL_DEG[1])], $la1, $lo1, $k1];
        $e2 = [[(int)floor($la2 / SPOTS_CELL_DEG[0]), (int)floor($lo2 / SPOTS_CELL_DEG[1])], $la2, $lo2, $k2];
        if ($e2[0] < $e1[0]) [$e1, $e2] = [$e2, $e1];
        $key = $band . '|' . implode(',', $e1[0]) . '|' . implode(',', $e2[0]);
        $x = $acc[$key] ?? ['band' => $band, 'a' => [0.0, 0.0], 'b' => [0.0, 0.0], 'm' => 0, 'pairs' => [], 'snr' => []];
        $x['a'][0] += $e1[1]; $x['a'][1] += $e1[2];
        $x['b'][0] += $e2[1]; $x['b'][1] += $e2[2];
        $x['m']++;
        $x['pairs'][$e1[3] . "\0" . $e2[3]] = true;
        if ($snr !== null) $x['snr'][] = $snr;
        $acc[$key] = $x;
    }
    $out = [];
    foreach ($acc as $x) {
        $s = $x['snr']; sort($s);
        $out[] = ['src' => $src, 'band' => $x['band'],
            'a' => [rnd($x['a'][0] / $x['m'], 2), rnd($x['a'][1] / $x['m'], 2)],
            'b' => [rnd($x['b'][0] / $x['m'], 2), rnd($x['b'][1] / $x['m'], 2)],
            'n' => count($x['pairs']), 'snr' => $s ? (float)$s[intdiv(count($s), 2)] : null];
    }
    usort($out, fn($p, $q) => [$p['band'], -$p['n'], $p['a'], $p['b']] <=> [$q['band'], -$q['n'], $q['a'], $q['b']]);
    return $out;
}

// ---------- PSKReporter ----------

function pskr_url(string $square, int $windowS = PSKR_WINDOW_S): string
{
    return PSKR_URL . "?callsign=$square&modify=grid&flowStartSeconds=-$windowS&mode=FT8&rronly=1&noactive=1";
}

function pskr_reports(string $xml, ?int $since = null, ?int $until = null): array
{
    $out = [];
    preg_match_all('/<receptionReport\s([^>]*?)\/?>/', $xml, $m);
    foreach ($m[1] as $attrs) {
        preg_match_all('/(\w+)="([^"]*)"/', $attrs, $am);
        $a = array_combine($am[1], array_map(fn($v) => html_entity_decode($v, ENT_QUOTES | ENT_XML1), $am[2]));
        $t = (int)($a['flowStartSeconds'] ?? 0);
        if (($since !== null && $t < $since) || ($until !== null && $t >= $until)) continue;
        $band = band_of((int)($a['frequency'] ?? 0) / 1000);
        $p1 = locator_latlon($a['senderLocator'] ?? '');
        $p2 = locator_latlon($a['receiverLocator'] ?? '');
        if (!$band || !$p1 || !$p2 || !isset($a['sNR'])) continue;
        $out[] = [$band, $p1[0], $p1[1], $a['senderCallsign'] ?? '', $p2[0], $p2[1], $a['receiverCallsign'] ?? '',
            (float)((int)$a['sNR'] + PSKR_DBHZ)];
    }
    return $out;
}

// ---------- HamQTH: RBN og DX-cluster ----------

function spot_positions(array $data): array
{
    $pos = [];
    foreach ($data['locations'] ?? [] as $l) {
        if (isset($l['lat'], $l['lon'])) $pos[strtoupper($l['call'])] = [(float)$l['lat'], (float)$l['lon']];
    }
    return $pos;
}

function rbn_reports(array $data, int $minAge = 0): array
{
    $pos = spot_positions($data); $out = [];
    foreach ($data['spots'] ?? [] as $s) {
        if ((int)($s['age'] ?? 0) < $minAge) continue;
        $band = band_of((float)$s['freq']);
        $dx = $pos[strtoupper($s['dxcall'])] ?? null;
        if (!$band || !$dx) continue;
        foreach ($s['skimmers'] ?? [] as $k) {
            $rx = $pos[strtoupper($k['call'])] ?? null;
            if ($rx) $out[] = [$band, $dx[0], $dx[1], $s['dxcall'], $rx[0], $rx[1], $k['call'], (float)($k['snr'] + RBN_DBHZ)];
        }
    }
    return $out;
}

function dxc_reports(array $data, float $since, ?float $until = null): array
{
    $pos = spot_positions($data); $out = [];
    foreach ($data['spots'] ?? [] as $s) {
        $t = parse_time($s['time']);
        if ($t < $since || ($until !== null && $t >= $until)) continue;
        $band = band_of((float)$s['freq']);
        $dx = $pos[strtoupper($s['dxcall'])] ?? null;
        $rx = $pos[strtoupper($s['spotter'])] ?? null;
        if ($band && $dx && $rx) $out[] = [$band, $dx[0], $dx[1], $s['dxcall'], $rx[0], $rx[1], $s['spotter'], null];
    }
    return $out;
}

// ---------- Henting med mellomlagring ----------

/** Henter med $fetch() når mellomlageret er eldre enn $ttl, ellers (eller ved feil) brukes det lagrede. */
function spots_cached(string $name, int $ttl, int $now, callable $fetch): ?array
{
    $file = rtrim(sys_get_temp_dir(), '/') . '/radiovaer-' . $name . '-' . md5(__DIR__) . '.json';
    $cached = is_file($file) ? json_decode((string)file_get_contents($file), true) : null;
    $age = $cached ? $now - (int)parse_time($cached['time']) : PHP_INT_MAX;
    // Når det sist ble forsøkt (filen berøres også når et forsøk feiler).
    $tried = $cached ? $now - (int)filemtime($file) : PHP_INT_MAX;
    if ($cached && min($age, $tried) < $ttl) return $cached;
    $lock = fopen($file . '.lock', 'c');
    if ($lock && flock($lock, LOCK_EX | LOCK_NB)) {
        $fresh = $fetch();
        if ($fresh) {
            file_put_contents($file . '.tmp', json_encode($fresh, JSON_PRESERVE_ZERO_FRACTION));
            rename($file . '.tmp', $file);
        } elseif ($cached) {
            // Feilet: vent en stund før neste forsøk, så kilden ikke spørres ved hvert kall.
            touch($file);
        }
        flock($lock, LOCK_UN);
        fclose($lock);
        if ($fresh) return $fresh;
    } elseif ($lock) {
        fclose($lock);
    }
    return ($cached && $age < SPOTS_STALE_S) ? $cached : null;
}

function json_get(string $url, int $timeout = 20): ?array
{
    $body = http_get($url, $timeout);
    $d = $body === null ? null : json_decode($body, true);
    return is_array($d) ? $d : null;
}

function pskr_fetch(string $square, int $now, ?array $stations = null): ?array
{
    $xml = http_get(pskr_url($square), 25);
    if ($xml === null || strpos($xml, '<receptionReports') === false) return null;
    $reps = pskr_reports($xml);
    return ['time' => iso($now), 'square' => $square, 'window_min' => PSKR_WINDOW_S / 60,
        'cells' => build_cells($reps, 'pskr', $stations), 'links' => build_links(normalize_reports($reps, 'pskr', $stations), 'pskr')];
}

function rbn_fetch(int $now, ?array $stations = null): ?array
{
    $d = json_get(RBN_URL . '?maxAge=' . RBN_WINDOW_S . '&modes=CW&include=locations');
    if (!$d || !isset($d['spots'])) return null;
    $reps = rbn_reports($d);
    return ['time' => iso($now), 'window_min' => RBN_WINDOW_S / 60, 'cells' => build_cells($reps, 'rbn', $stations),
        'links' => build_links(normalize_reports($reps, 'rbn', $stations), 'rbn')];
}

function dxc_fetch(int $now): ?array
{
    $d = json_get(DXC_URL . '?limit=200&include=locations');
    if (!$d || !isset($d['spots'])) return null;
    $reps = dxc_reports($d, $now - DXC_WINDOW_S);
    return ['time' => iso($now), 'window_min' => DXC_WINDOW_S / 60,
        'cells' => build_cells($reps, 'dxc'), 'links' => build_links($reps, 'dxc')];
}

/**
 * Ferske spotdata for et sted fra alle kildene utenom WSPR.
 * Svarer med [liste med sett (time, cells, links, link_srcs), kilder: navn => [time, from, cells, links]].
 */
function spots_latest(string $dataDir, float $lat, float $lon, ?int $now = null): array
{
    $now = $now ?? time();
    $hourly = json_decode((string)@file_get_contents($dataDir . '/spots.json'), true);
    $live = !getenv('RADIOVAER_NO_LIVE_WSPR');
    $st = stations_file($dataDir);
    $sets = []; $sources = [];
    $add = function (string $name, ?array $d, string $from) use (&$sets, &$sources) {
        if (!$d) return;
        $set = ['time' => $d['time'], 'cells' => $d['cells']];
        // Spotpar til prognosen mot et mål (mellomlagre og timesfiler fra før de fantes, har dem ikke).
        if (isset($d['links'])) $set += ['links' => $d['links'], 'link_srcs' => [$name]];
        $sets[] = $set;
        $nrm = array_sum(array_map(fn($c) => $c['nrm'] ?? 0, $d['cells']));
        $sources[$name] = ['time' => $d['time'], 'from' => $from, 'cells' => count($d['cells'])]
            + (isset($d['links']) ? ['links' => count($d['links'])] : [])
            + (isset($d['square']) ? ['square' => $d['square']] : [])
            + ($nrm > 0 ? ['normalized' => $nrm] : []);
    };
    if ($live) {
        $sq = square_of($lat, $lon);
        $add('pskr', spots_cached("pskr-$sq", PSKR_CACHE_S, $now, fn() => pskr_fetch($sq, $now, $st)), 'live');
    }
    foreach (['rbn' => fn() => rbn_fetch($now, $st), 'dxc' => fn() => dxc_fetch($now)] as $name => $fetch) {
        $d = $live ? spots_cached($name, HAMQTH_CACHE_S, $now, $fetch) : null;
        if ($d) { $add($name, $d, 'live'); continue; }
        // Timesjobbens fil: bare cellene fra denne kilden.
        if ($hourly && isset($hourly['sources'][$name])) {
            $cells = array_values(array_filter($hourly['cells'] ?? [], fn($c) => ($c['src'] ?? '') === $name));
            $d = ['time' => $hourly['sources'][$name]['time'], 'cells' => $cells];
            if (isset($hourly['links'])) {
                $d['links'] = array_values(array_filter($hourly['links'], fn($x) => ($x['src'] ?? '') === $name));
            }
            $add($name, $d, 'hourly');
        }
    }
    return [$sets, $sources];
}

// ---------- Grupper for langtidskalibreringen (lib/calib.php) ----------

/**
 * Rapporter gruppert per senderens 4-tegns lokator, bånd og avstandsklasse, i formen
 * calib.php bruker for WSPR: band, loc, lat, lon, path, n, tx, rx, km, snr (median
 * dB-Hz omregnet som over, null for DX-cluster), pwr (alltid null: effekten er ukjent) og
 * pairs: [sender, mottaker, median dB-Hz] per stasjonspar, som stations.php lærer stasjonsnivåene av.
 * $only begrenser til én lokatorrute (PSKReporter, der bare ruten som ble spurt om er komplett).
 */
function spots_groups(array $reports, ?string $only = null): array
{
    $acc = [];
    foreach ($reports as [$band, $la1, $lo1, $k1, $la2, $lo2, $k2, $snr]) {
        $km = distance_km($la1, $lo1, $la2, $lo2);
        $p = path_of($km);
        if ($p === null) continue;
        $loc = square_of($la1, $lo1);
        if ($only !== null && $loc !== $only) continue;
        $key = "$band|$loc|$p";
        $g = $acc[$key] ?? ['band' => $band, 'loc' => $loc, 'path' => $p, 'lat' => 0.0, 'lon' => 0.0, 'km' => 0.0,
            'n' => 0, 'tx' => [], 'rx' => [], 'snr' => [], 'pairs' => []];
        $g['lat'] += $la1; $g['lon'] += $lo1; $g['km'] += $km; $g['n']++;
        $g['tx'][$k1] = true; $g['rx'][$k2] = true;
        if ($snr !== null) {
            $g['snr'][] = $snr;
            $g['pairs'][station_call($k1) . '|' . station_call($k2)][] = $snr;
        }
        $acc[$key] = $g;
    }
    $out = [];
    foreach ($acc as $g) {
        $s = $g['snr']; sort($s);
        $out[] = ['band' => $g['band'], 'loc' => $g['loc'], 'lat' => rnd($g['lat'] / $g['n'], 2),
            'lon' => rnd($g['lon'] / $g['n'], 2), 'path' => $g['path'], 'n' => $g['n'],
            'tx' => count($g['tx']), 'rx' => count($g['rx']), 'km' => (int)round($g['km'] / $g['n']),
            'snr' => $s ? (float)$s[intdiv(count($s), 2)] : null, 'pwr' => null,
            'pairs' => array_map(function ($k, $v) {
                sort($v);
                return [...explode('|', $k), (float)$v[intdiv(count($v), 2)]];
            }, array_keys($g['pairs']), array_values($g['pairs']))];
    }
    return $out;
}

/** Lokatorrutene serveren har hentet PSKReporter for de siste $maxAgeS sekundene (der folk faktisk ser). */
function pskr_recent_squares(int $now, int $maxAgeS = 7200, int $max = 10): array
{
    $files = glob(rtrim(sys_get_temp_dir(), '/') . '/radiovaer-pskr-*-' . md5(__DIR__) . '.json') ?: [];
    $sq = [];
    foreach ($files as $f) {
        if ($now - (int)filemtime($f) > $maxAgeS) continue;
        if (preg_match('/radiovaer-pskr-([A-R]{2}[0-9]{2})-/', basename($f), $m)) $sq[$m[1]] = filemtime($f);
    }
    arsort($sq);
    return array_slice(array_keys($sq), 0, $max);
}

/**
 * Hentere for calib_sources() i calib.php: hver får starten på en hel UTC-time og svarer
 * med grupper for den timen, eller null hvis kilden ikke svarte. RBN og DX-cluster gir bare
 * de siste 60 minuttene, så de må kalles kort etter at timen er over (cron :05 dekker ~55 min).
 */
function spots_calib_sources(?int $now = null, ?callable $keep = null): array
{
    $keep = $keep ?? fn(string $src, int $hour, array $reports) => null;
    return [
        'rbn' => function (int $hour) use ($now, $keep): ?array {
            $t = $now ?? time();
            $maxAge = min(3600, $t - $hour);
            if ($maxAge <= 0) return [];
            $d = json_get(RBN_URL . "?maxAge=$maxAge&modes=CW&include=locations", 30);
            if (!$d || !isset($d['spots'])) return null;
            $reps = rbn_reports($d, max(0, $t - ($hour + 3600)));
            $keep('rbn', $hour, $reps);
            return spots_groups($reps);
        },
        'dxc' => function (int $hour) use ($keep): ?array {
            $d = json_get(DXC_URL . '?limit=200&include=locations', 30);
            if (!$d || !isset($d['spots'])) return null;
            $reps = dxc_reports($d, (float)$hour, (float)($hour + 3600));
            $keep('dxc', $hour, $reps);
            return spots_groups($reps);
        },
        'pskr' => function (int $hour) use ($now, $keep): ?array {
            $t = $now ?? time();
            $win = min(86400, $t - $hour);
            if ($win <= 0) return [];
            $out = [];
            foreach (pskr_recent_squares($t) as $i => $sq) {
                if ($i > 0) sleep(2);
                $xml = http_get(pskr_url($sq, $win), 60);
                if ($xml === null || strpos($xml, '<receptionReports') === false) return null;
                $reps = pskr_reports($xml, $hour, $hour + 3600);
                // Til arkivet: bare rapporter der ruten selv er sender eller mottaker (den er komplett).
                $keep('pskr', $hour, array_values(array_filter($reps, fn($r) => square_of($r[1], $r[2]) === $sq || square_of($r[4], $r[5]) === $sq)));
                foreach (spots_groups($reps, $sq) as $g) $out[] = $g;
            }
            return $out;
        },
    ];
}
