<?php
/* Felles for API-endepunktene: prognosen slik forecast.php regner den (forecast_run), og
 * parameterne for din stasjon (station_query) og mål (parse_target). Brukes av forecast.php
 * og angle.php, så begge svarer likt for samme sted, mål og stasjon.
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/model.php';
require_once __DIR__ . '/wspr.php';
require_once __DIR__ . '/spots.php';
require_once __DIR__ . '/ionosonde.php';
require_once __DIR__ . '/solarwind.php';
require_once __DIR__ . '/tec.php';
require_once __DIR__ . '/es.php';
require_once __DIR__ . '/confidence.php';
require_once __DIR__ . '/reliability.php';
require_once __DIR__ . '/ringqso.php';

/** Antennetyper som kan oppgis med antenna= i stedet for gain= (dBi, som i skjemaet «Din stasjon»). */
const ANTENNA_PRESETS = [
    'dipole' => 2.0, 'endfed' => 2.0, 'indoor' => -10.0, 'mobile' => -10.0, 'short_vertical' => -4.0,
    'vertical' => 0.0, 'hexbeam' => 5.0, 'yagi2' => 5.0, 'yagi3' => 7.0, 'yagi5' => 10.0,
];

function read_json_file(string $path): ?array
{
    // I rimelighetssjekken (forecast_run_memo) leses hver fil bare én gang, selv om den gjør hundrevis av prognoser.
    if (forecast_run_memo()) {
        static $files = [];
        if (!array_key_exists($path, $files)) {
            $s = @file_get_contents($path);
            $d = $s === false ? null : json_decode($s, true);
            $files[$path] = is_array($d) ? $d : null;
        }
        return $files[$path];
    }
    $s = @file_get_contents($path);
    if ($s === false) return null;
    $d = json_decode($s, true);
    return is_array($d) ? $d : null;
}

/** Mål som Maidenhead-lokator (4, 6 eller 8 tegn, midten av ruta) eller «lat,lon». */
function parse_target(string $q): ?array
{
    $q = trim($q);
    if (preg_match('/^(-?\d+(?:\.\d+)?)\s*[,;]\s*(-?\d+(?:\.\d+)?)$/', $q, $m)) {
        $la = (float)$m[1]; $lo = (float)$m[2];
        return abs($la) <= 90 && abs($lo) <= 180 ? [$la, $lo] : null;
    }
    $u = strtoupper($q);
    if (!preg_match('/^[A-R]{2}[0-9]{2}([A-X]{2}([0-9]{2})?)?$/', $u)) return null;
    $lon = (ord($u[0]) - 65) * 20 - 180 + (int)$u[2] * 2; $lat = (ord($u[1]) - 65) * 10 - 90 + (int)$u[3];
    $dlon = 2; $dlat = 1;
    if (strlen($u) >= 6) { $dlon = 2 / 24; $dlat = 1 / 24; $lon += (ord($u[4]) - 65) * $dlon; $lat += (ord($u[5]) - 65) * $dlat; }
    if (strlen($u) === 8) { $dlon /= 10; $dlat /= 10; $lon += (int)$u[6] * $dlon; $lat += (int)$u[7] * $dlat; }
    return [$lat + $dlat / 2, $lon + $dlon / 2];
}

/** Gevinst fra gain= eller antenna= (type fra ANTENNA_PRESETS eller tall i dBi). Gir [dBi|null, type|null, feil|null]. */
function gain_query(array $q, string $gainKey, string $antKey): array
{
    $str = fn($k) => (isset($q[$k]) && is_scalar($q[$k]) && trim((string)$q[$k]) !== '') ? trim((string)$q[$k]) : null;
    $num = fn($v) => $v === null ? null : (is_numeric(str_replace(',', '.', $v)) ? (float)str_replace(',', '.', $v) : false);
    $gain = $num($str($gainKey));
    $ant = $str($antKey); $type = null;
    if ($ant !== null) {
        if ($gain !== null) return [null, null, "Oppgi enten $gainKey eller $antKey, ikke begge."];
        $key = strtolower(str_replace('-', '_', $ant));
        if (isset(ANTENNA_PRESETS[$key])) { $gain = ANTENNA_PRESETS[$key]; $type = $key; }
        else $gain = $num($ant);
        if ($gain === false) {
            return [null, null, "$antKey må være " . implode(', ', array_keys(ANTENNA_PRESETS)) . ' eller gevinst i dBi.'];
        }
    }
    if ($gain === false || ($gain !== null && ($gain < STATION_GAIN[0] || $gain > STATION_GAIN[1]))) {
        return [null, null, "$gainKey er antennegevinst i dBi (−20–20)."];
    }
    return [$gain, $type, null];
}

/** Effekt i watt fra spørringen. Gir [watt|null, feil|null]. */
function power_query(array $q, string $key): array
{
    $v = isset($q[$key]) && is_scalar($q[$key]) ? trim(str_replace(',', '.', (string)$q[$key])) : '';
    if ($v === '') return [null, null];
    if (!is_numeric($v) || (float)$v < STATION_POWER[0] || (float)$v > STATION_POWER[1]) {
        return [null, "$key er effekt i watt (0,1–1500)."];
    }
    return [(float)$v, null];
}

/**
 * Din stasjon fra spørringen: mode (ft8, cw, ssb), power (watt) og gain (dBi) eller antenna
 * (ground er bakken mellom dere for bakkebølgen: sea, land eller dry; se GW_GROUNDS i model.php)
 * (en av ANTENNA_PRESETS, eller et tall i dBi). noise er støymiljøet der du bor (city, residential,
 * rural, quiet, eller menneskeskapt støy i dB over boligstrøk; se noise_value). Motstasjonen kan oppgis med to_power og
 * to_gain/to_antenna; ellers antas den å være standardstasjonen. Gir [stasjon eller null,
 * feilmelding eller null]; uten noen av parameterne er stasjonen null, og standardstasjonen
 * gjelder (100 W, 2 dBi i begge ender).
 */
function station_query(array $q, ?float $defaultMhz = null): array
{
    $mode = isset($q['mode']) && is_scalar($q['mode']) ? strtolower(trim((string)$q['mode'])) : '';
    $mode = ($mode === '' || $mode === 'standard') ? null : $mode;
    if ($mode !== null && !isset(MODE_LEVELS[$mode])) return [null, 'mode må være ft8, cw eller ssb.'];
    [$powerW, $err] = power_query($q, 'power');
    if ($err) return [null, $err];
    [$gainDbi, $ant, $err] = gain_query($q, 'gain', 'antenna');
    if ($err) return [null, $err];
    [$toPowerW, $err] = power_query($q, 'to_power');
    if ($err) return [null, $err];
    [$toGainDbi, $toAnt, $err] = gain_query($q, 'to_gain', 'to_antenna');
    if ($err) return [null, $err];
    [$noise, $err] = noise_query($q, 'noise');
    if ($err) return [null, $err];
    [$toNoise, $err] = noise_query($q, 'to_noise');
    if ($err) return [null, $err];
    $ground = isset($q['ground']) && is_scalar($q['ground']) ? strtolower(trim((string)$q['ground'])) : '';
    if ($ground !== '' && !isset(GW_GROUNDS[$ground])) return [null, 'ground må være ' . implode(', ', array_keys(GW_GROUNDS)) . '.'];
    [$sm, $err] = smeter_query($q, 'smeter', $defaultMhz);
    if ($err) return [null, $err];
    [$toSm, $err] = smeter_query($q, 'to_smeter', $defaultMhz);
    if ($err) return [null, $err];
    if ($sm && $noise !== null) return [null, 'Oppgi enten noise eller smeter, ikke begge.'];
    if ($toSm && $toNoise !== null) return [null, 'Oppgi enten to_noise eller to_smeter, ikke begge.'];
    $remote = $toPowerW !== null || $toGainDbi !== null || $toNoise !== null || $toSm !== null;
    // Med smeter regnes støymiljøet ut i forecast_run (station_resolve_noise), når stedet og tiden er kjent.
    $st = station_profile($mode, $powerW ?? ($remote || $ground !== '' ? STATION_REF_W : null), $gainDbi, $sm ? 0.0 : $noise);
    if ($st === null) return [null, null];
    // Bakken mellom dere (sjø, land, tørr mark) for bakkebølgen på kort hold (apply_groundwave i model.php).
    if ($ground !== '') $st['ground'] = $ground;
    if ($sm) { $st['noise'] = null; $st['smeter'] = $sm; }
    if ($ant !== null) $st['antenna'] = $ant;
    if ($remote) {
        $st = station_with_remote($st, $toPowerW, $toGainDbi, $toAnt);
        if ($toNoise !== null) $st['remote']['noise'] = $toNoise;
        if ($toSm) $st['remote']['smeter'] = $toSm;
    }
    return [$st, null];
}

/** Støymiljø fra spørringen (se noise_value). Gir [miljø|tall|null, feil|null]. */
function noise_query(array $q, string $key): array
{
    $v = isset($q[$key]) && is_scalar($q[$key]) ? trim((string)$q[$key]) : '';
    try {
        return [noise_value($v === '' ? null : $v), null];
    } catch (\InvalidArgumentException $e) {
        return [null, "$key må være " . implode(', ', array_keys(NOISE_ENVS)) . ' eller dB over boligstrøk (−25–45).'];
    }
}

// S-meter etter IARU-standarden for HF: S9 = −73 dBm (50 µV i 50 Ω), 6 dB per S-enhet.
const SMETER_S9_DBM = -73.0;
const SMETER_DB_PER_S = 6.0;
const SMETER_BW = [100.0, 20000.0];
const SMETER_BW_DEFAULT = 2400.0;

/**
 * Målt støygulv fra spørringen: $key (S0–S9, S9+10 osv.; «+» kan skrives som %2B eller mellomrom),
 * {$key}_mhz (frekvens i MHz eller bånd som «80m», standard $defaultMhz) og {$key}_bw
 * (båndbredden S-meteret måler i, Hz, standard 2400). Gir [['s', 'dbm', 'mhz', 'bw'] | null, feil | null].
 */
function smeter_query(array $q, string $key, ?float $defaultMhz = null): array
{
    $v = isset($q[$key]) && is_scalar($q[$key]) ? strtolower(trim((string)$q[$key])) : '';
    if ($v === '') return [null, null];
    $msg = "$key er S-meteret på støygulvet: S0–S9, eller S9+10 til S9+60 (dB over S9).";
    if (!preg_match('/^s?\s*(\d+(?:[.,]\d+)?)(?:[\s+]+(\d+(?:[.,]\d+)?)\s*(?:db)?)?$/', $v, $m)) return [null, $msg];
    $s = (float)str_replace(',', '.', $m[1]);
    $over = isset($m[2]) ? (float)str_replace(',', '.', $m[2]) : 0.0;
    if ($s > 9 || $over > 60 || ($over > 0 && $s < 9)) return [null, $msg];
    $mv = isset($q["{$key}_mhz"]) && is_scalar($q["{$key}_mhz"]) ? strtolower(trim((string)$q["{$key}_mhz"])) : '';
    $mhz = $defaultMhz;
    if ($mv !== '') {
        $mhz = null;
        foreach (BANDS as $b) if ($b['name'] === $mv) $mhz = $b['mhz'];
        if ($mhz === null && is_numeric(str_replace(',', '.', $mv))) $mhz = (float)str_replace(',', '.', $mv);
    }
    if ($mhz === null || $mhz < 1.0 || $mhz > 60.0) {
        return [null, "{$key}_mhz må være frekvensen S-meteret ble lest av på, i MHz (1–60) eller som bånd (for eksempel 80m)."];
    }
    $bw = SMETER_BW_DEFAULT;
    $bv = isset($q["{$key}_bw"]) && is_scalar($q["{$key}_bw"]) ? trim(str_replace(',', '.', (string)$q["{$key}_bw"])) : '';
    if ($bv !== '') {
        if (!is_numeric($bv) || (float)$bv < SMETER_BW[0] || (float)$bv > SMETER_BW[1]) return [null, "{$key}_bw er båndbredden i Hz (100–20000)."];
        $bw = (float)$bv;
    }
    $txt = 'S' . rtrim(rtrim(number_format($s, 1, '.', ''), '0'), '.') . ($over > 0 ? '+' . rtrim(rtrim(number_format($over, 1, '.', ''), '0'), '.') : '');
    $dbm = SMETER_S9_DBM + ($s - 9) * SMETER_DB_PER_S + $over;
    return [['s' => $txt, 'dbm' => round($dbm, 1), 'mhz' => round($mhz, 3), 'bw' => $bw], null];
}

/**
 * Regner et målt støygulv om til støymiljø (menneskeskapt støy i dB over boligstrøk, som noise=).
 * Støyfaktoren er Fa = dBm − 10·log10(båndbredde) + 174. Det som er igjen når atmosfærisk og
 * galaktisk støy (atmos_fa, GALACTIC) på stedet og tidspunktet er trukket fra, er menneskeskapt
 * støy, og den antas å ha samme frekvensforløp som i ITU-R P.372 på alle bånd.
 */
function smeter_noise(array $sm, float $lat, float $lon, float $t): array
{
    $f = (float)$sm['mhz'];
    $fa = $sm['dbm'] - 10 * log10($sm['bw']) + 174.0;
    $nat = 10 * log10(10 ** (atmos_fa($lat, $lon, $t, $f) / 10) + 10 ** ((GALACTIC[0] - GALACTIC[1] * log10($f)) / 10));
    $resid = 10 ** ($fa / 10) - 10 ** ($nat / 10);
    $below = $resid <= 0;
    $offset = $below ? NOISE_OFFSET[0] : 10 * log10($resid) - manmade_fa(NOISE_REF, $f);
    $noise = noise_value($offset);
    return $sm + ['fa' => round($fa, 1), 'natural_fa' => round($nat, 1), 'residential_fa' => round(manmade_fa(NOISE_REF, $f), 1),
        'noise' => $noise, 'below_natural' => $below || $noise <= NOISE_OFFSET[0], 'time' => iso($t)];
}

/**
 * Gjør smeter og to_smeter om til støymiljø (noise og remote.noise), med stedet, målet og tiden nå.
 * Uten mål vet vi ikke hvor motstasjonen er, og to_noise og to_smeter brukes ikke (remote.smeter.applied = false).
 */
function station_resolve_noise(?array $st, float $lat, float $lon, float $now, ?array $target): ?array
{
    if (!$st) return $st;
    // Motstasjonens sted, så støyen der også gjelder avstandsklassene (og nær-stien, som målet da følger).
    if ((isset($st['remote']['noise']) || isset($st['remote']['smeter'])) && $target) $st['remote']['at'] = [round((float)$target[0], 4), round((float)$target[1], 4)];
    if (!empty($st['smeter'])) {
        $st['smeter'] = smeter_noise($st['smeter'], $lat, $lon, $now);
        $st['noise'] = $st['smeter']['noise'];
    }
    if (!empty($st['remote']['smeter'])) {
        if ($target) {
            $st['remote']['smeter'] = smeter_noise($st['remote']['smeter'], (float)$target[0], (float)$target[1], $now) + ['applied' => true];
            $st['remote']['noise'] = $st['remote']['smeter']['noise'];
        } else {
            $st['remote']['smeter']['applied'] = false;
        }
    }
    return $st;
}

/**
 * Tar med motstasjonen i stasjonsjusteringen. Referansen (VOACAP-tabellene) er 100 W og 2 dBi
 * i begge ender, så når du sender er tx = effekt + din gevinst + motstasjonens gevinst, og når
 * du lytter er rx = motstasjonens effekt + begge gevinstene (alt i dB mot referansen).
 * db er den svakeste retningen, som i station_profile. Bare i PHP-API-et (nettsiden kjenner
 * ikke motstasjonen).
 */
function station_with_remote(array $st, ?float $toPowerW, ?float $toGainDbi, ?string $toAnt = null): array
{
    $rp = $toPowerW === null ? STATION_REF_W : clamp($toPowerW, ...STATION_POWER);
    $rg = $toGainDbi === null ? STATION_REF_DBI : clamp($toGainDbi, ...STATION_GAIN);
    $g = $st['gain'] - STATION_REF_DBI; $gr = $rg - STATION_REF_DBI;
    $tx = 10 * log10($st['power'] / STATION_REF_W) + $g + $gr;
    $rx = 10 * log10($rp / STATION_REF_W) + $gr + $g;
    $st['tx'] = round($tx, 1); $st['rx'] = round($rx, 1); $st['db'] = round(min($tx, $rx), 1);
    $st['remote'] = ['power' => round($rp, 1), 'gain' => round($rg, 1)] + ($toAnt !== null ? ['antenna' => $toAnt] : []);
    return $st;
}

/** Forklaringen av sjansen for QSO ("rel_basis") nær grensene mellom avstandsklassene: forklaringen er fra
 * klassen målet hører mest til, men prosenten er blandet av begge (blend_target), så det sies, og vektene
 * står i "blend". */
function blend_rel_basis(array $hours, array $blend): array
{
    $names = ['nvis' => 'kort hold', 'eu' => 'Europa-avstanden', 'dx' => 'DX'];
    $hopTxt = fn(int $n) => $n === 1 ? 'ett hopp' : ($n === 2 ? 'to hopp' : "$n hopp");
    if (isset($blend[0]['hops'])) {
        $txt = ' Nær avstanden der ' . $hopTxt($blend[0]['hops']) . ' blir ' . $hopTxt($blend[1]['hops']) . ' er prosenten blandet av begge ('
            . implode(', ', array_map(fn($v) => (int)round(100 * $v['w']) . ' % ' . $hopTxt($v['hops']), $blend)) . ').';
    } else {
        $txt = ' Nær grensen mellom ' . $names[$blend[0]['class']] . ' og ' . $names[$blend[1]['class']] . ' er prosenten blandet av begge ('
            . implode(', ', array_map(fn($v) => (int)round(100 * $v['w']) . ' % ' . $names[$v['class']], $blend)) . ').';
    }
    foreach ($hours as $i => $h) {
        foreach ($h['paths']['target']['bands'] ?? [] as $band => $c) {
            if (!isset($c['rel_basis'])) continue;
            $c['rel_basis']['blend'] = $blend;
            $c['rel_basis']['text'] .= $txt;
            $hours[$i]['paths']['target']['bands'][$band] = $c;
        }
    }
    return $hours;
}

/**
 * Mange prognoser i samme kjøring (rimelighetssjekken, lib/sanity.php): de levende kildene (solvind, TEC,
 * ionosonder, spotter, Es, ringqso) hentes og leses bare én gang per sted i stedet for i hver prognose.
 * Av som standard: forecast.php gjør én prognose per kall. forecast_run_memo(true) slår det på.
 */
function forecast_run_memo(?bool $on = null): bool
{
    static $enabled = false;
    if ($on !== null) $enabled = $on;
    return $enabled;
}

/** $spots med bare spotparene som har én ende innenfor WSPR_RADIUS_KM av stedet (se target_spots). */
function spots_near_links(array $spots, float $lat, float $lon): array
{
    $dLat = WSPR_RADIUS_KM / 111.0;
    $spots['links'] = array_values(array_filter($spots['links'] ?? [], function ($x) use ($lat, $lon, $dLat) {
        foreach ([$x['a'], $x['b']] as $e) {
            if (abs((float)$e[0] - $lat) > $dLat) continue;   // raskt: for langt nord eller sør
            if (distance_km($lat, $lon, (float)$e[0], (float)$e[1]) <= WSPR_RADIUS_KM) return true;
        }
        return false;
    }));
    return $spots;
}

/** Tid i sekunder per del av forecast_run, summert over kjøringen når forecast_run_memo er på (til sanity.json "profile"). */
function run_prof(?string $key = null, ?float $since = null): array
{
    static $sum = [];
    if ($key !== null && forecast_run_memo()) $sum[$key] = ($sum[$key] ?? 0.0) + microtime(true) - $since;
    return $sum;
}

/** $f() én gang per $key når forecast_run_memo er på, ellers hver gang. */
function run_memo(string $key, callable $f)
{
    static $cache = [];
    if (!forecast_run_memo()) return $f();
    if (!array_key_exists($key, $cache)) $cache[$key] = $f();
    return $cache[$key];
}

/**
 * Hele prognosen for ett sted, eventuelt med mål og egen stasjon, slik forecast.php svarer
 * (uten api-innpakningen). Kaster RuntimeException når romværdata mangler.
 */
function forecast_run(string $dataDir, float $lat, float $lon, int $now, int $steps, int $stepMin,
                      ?array $target = null, ?array $station = null): array
{
    $tp = microtime(true);
    $live = read_json_file("$dataDir/indices.json");
    if (!$live) throw new \RuntimeException('Romværdata mangler.');
    $station = station_resolve_noise($station, $lat, $lon, (float)$now, $target);

    // CME-er på vei (NASA DONKI, WSA-ENLIL) hever Kp rundt ventet ankomst; målt Kp «nå» vinner.
    $kpAt = kp_with_estimate(kp_with_cme(kp_from_series($live['kp_series'] ?? [], (float)$live['kp_now']), $live['cme'] ?? null, (float)$now),
        $live['kp_estimate'] ?? null);
    // Solvinden ved L1 (hentet direkte, høyst 5 minutter gammel) hever Kp de nærmeste timene
    // når en storm er på vei, 30–60 minutter før den når jorda (lib/solarwind.php).
    [$sw, $swsrc] = run_memo("sw:$now", fn() => solarwind_latest($live['solar_wind'] ?? null, (float)$now));
    $kpAt = kp_with_solarwind($kpAt, $sw, (float)$now);
    $sfi = (float)$live['sfi'];
    $events = ['xray' => $live['xray']['flux'] ?? null, 'protons' => $live['protons']['flux'] ?? null];
    // Nordlysvarselet (OVATION) gir nordlysovalen de nærmeste timene; uten det regnes den fra Kp.
    $ovation = read_json_file("$dataDir/ovation.json");
    if ($ovation) $events['ovation'] = $ovation;
    // Målt dempning fra riometeret i Lycksele retter nordlys og PCA nær stasjonen.
    $riometer = read_json_file("$dataDir/riometer.json");
    if ($riometer && isset($riometer['a30'])) $events['riometer'] = $riometer;

    // Ionosonder: én justering per avstand, regnet der signalet reflekteres, med
    // døgnprofil for timene framover (se nowcast() og correction_at() i model.py).
    // TEC-kartet fra GNSS fyller inn mellom ionosondene (kalibrert mot dem, se tec_field()).
    [$stations, $isrc, $itime] = run_memo("iono:$now", fn() => ionosonde_stations($dataDir, $now,
        fn(float $la, float $lo, float $t): float => iono($la, $lo, $t, $sfi, $kpAt($t))['fof2']));
    [$tecGrid, $tecSrc] = run_memo("tec:$now", fn() => tec_latest($dataDir, $now));
    $tec = run_memo("tecf:$now", fn() => tec_field($tecGrid, $stations));
    $nc = run_memo("nc:$lat,$lon,$now", fn() => nowcast_paths($lat, $lon, $now, $stations, $sfi, $kpAt, $tec));

    // Spottene rundt stedet nå (brukes til slutt, men spotparene trengs også for sporadisk E).
    [$wspr, $wsrc] = run_memo("wspr:$now", fn() => wspr_latest($dataDir, $now));
    [$sets, $sources] = run_memo("spots:$lat,$lon,$now", fn() => spots_latest($dataDir, $lat, $lon, $now));
    // Sporadisk E: Es-celler fra timesjobben, ferske WSPR-spotter og spotparene over, og foEs
    // fra ionosondene (lib/es.php); de gir sjansen for Es på 17–6 m ("es_p") i model.php.
    [$esCells, $esSondes, $esInfo] = run_memo("es:$lat,$lon,$now", fn() => es_latest($live, $sets, $stations, $lat, $lon, $now));
    if ($esCells) $events['es'] = $esCells;
    if ($esSondes) $events['es_sondes'] = $esSondes;
    $corr = $nc;
    $measured = array_keys(array_filter($nc, fn($n) => count($n['stations']) > 0 || !empty($n['tec'])));

    // VOACAP: de to breddegradsradene rundt stedet.
    $vc = null; $vsfi = null;
    $meta = read_json_file("$dataDir/voacap/meta.json");
    if ($meta) {
        $lats = $meta['lats'];
        $lo = $lats[0]; $hi = $lats[count($lats) - 1];
        foreach ($lats as $l) if ($l <= $lat) $lo = $l;
        for ($i = count($lats) - 1; $i >= 0; $i--) if ($lats[$i] >= $lat) $hi = $lats[$i];
        $pick = ($lo === $hi || $lat < $lats[0]) ? [$lo] : ($lat > $lats[count($lats) - 1] ? [$hi] : [$lo, $hi]);
        $rows = array_map(fn($l) => read_json_file("$dataDir/voacap/lat$l.json"), $pick);
        if (!in_array(null, $rows, true)) {
            $vc = voacap_at($lat, $lon, $rows);
            $vsfi = sfi_from_ssn((float)$meta['ssn']);
        }
    }

    // Kalibreringen mot WSPR over tid (lib/calib.php, regnes ut én gang i døgnet på serveren).
    $cal = read_json_file("$dataDir/calib/calibration.json");
    // Parametrene i sjansen for QSO som er lært mot ringqso-rapportene (lib/tune.php), ellers standardverdiene.
    rel_tune($cal['tune']['params'] ?? []);
    run_prof('inputs', $tp); $tp = microtime(true);
    // I rimelighetssjekken er prognosen for stedet den samme for alle mål med samme stasjon: regnes én gang.
    $fc = run_memo('fc:' . md5(serialize([$lat, $lon, $now, $steps, $stepMin, $target !== null, $station])),
        fn() => forecast($lat, $lon, $now, $steps, $sfi, $kpAt, $corr, $vc, $vsfi, $events, $measured, $stepMin, $cal, $target !== null, $station));
    run_prof('forecast', $tp); $tp = microtime(true);

    // Mål: prognose langs storsirkelen mot målet, med ionosonder der stien reflekteres og
    // VOACAP-tabellene for den retningen og avstanden. Nær grensene mellom avstandsklassene
    // (300–500 km og 2000–3000 km) regnes målet for begge klassene og blandes til slutt
    // (target_blend og blend_target), så sjansen ikke hopper ved 400 eller 2500 km. Rundt 4000 km
    // (3600–4400) regnes det på samme måte med både ett og to hopp.
    $path = $target ? target_path($lat, $lon, $target[0], $target[1]) : null;
    // Bakkebølgen på kort hold regnes over bakken som er oppgitt (ground=), ellers middels tørr mark.
    if ($path) $path['ground'] = $station['ground'] ?? GW_GROUND_DEFAULT;
    $blend = $path ? target_blend((float)$path['km']) : [];
    $farClass = (bool)array_filter($blend, fn($v) => $v['class'] !== 'nvis');
    $vt = null;
    if ($path && $meta && !empty($meta['targets']) && $farClass) {
        $corners = [];
        foreach (target_corners($lat, $lon, $meta['lats'], $meta['lons']) as [$la, $lo]) {
            $corners[] = read_json_file("$dataDir/voacap/dir/{$la}_{$lo}.json");
        }
        if (!in_array(null, $corners, true)) $vt = voacap_target($lat, $lon, $corners, $path['az'], $path['km']);
    }

    // Spottene rundt stedet nå, til slutt i hver variant under.
    if ($wspr) {
        array_unshift($sets, ['time' => $wspr['time'], 'cells' => $wspr['cells']]);
        $sources = ['wspr' => ['time' => $wspr['time'], 'from' => $wsrc, 'cells' => count($wspr['cells'])]] + $sources;
    }
    // Mot et mål: også WSPR-spotparene med én ende nær stedet (PSKReporter, RBN og
    // DX-cluster har sine par med i settene over).
    if ($path && $farClass) {
        $wl = run_memo("links:$lat,$lon,$now", fn() => wspr_links_latest($lat, $lon, $now));
        if ($wl) {
            $sets[] = ['time' => $wl['time'], 'cells' => [], 'links' => $wl['links'], 'link_srcs' => ['wspr']];
            if (isset($sources['wspr'])) $sources['wspr']['links'] = count($wl['links']);
        }
    }
    run_prof('voacap_target', $tp); $tp = microtime(true);
    $spots = run_memo('merge:' . md5(serialize([$lat, $lon, $now, count($sets)])), fn() => merge_spots($sets));
    // Spotparene der én ende er nær stedet: bare de kan telle i target_spots. Det er de samme parene for alle
    // mål fra stedet, og alle parene i Europa er mange, så de plukkes ut én gang (target_spots gir det samme svaret).
    $spotsNear = $spots ? run_memo('near:' . md5(serialize([$lat, $lon, $now, count($sets)])), fn() => spots_near_links($spots, $lat, $lon)) : null;
    $wn = $spots ? run_memo('wn:' . md5(serialize([$lat, $lon, $now, $station])), fn() => wspr_nowcast($lat, $lon, $spots['cells'], $station)) : null;
    run_prof('spots', $tp);
    $rqRep = run_memo("rqso:$now", fn() => rqso_recent($now));

    // Resten av prognosen for én avstandsklasse mot målet (eller uten mål).
    $finish = function (array $fc, ?array $path) use ($lat, $lon, $now, $stations, $sfi, $kpAt, $tec, $vt, $vsfi,
                                                      $events, $cal, $station, $spots, $spotsNear, $wn, $rqRep): array {
        $tinfo = null;
        $tp = microtime(true);
        if ($path) {
            $tnc = nowcast_target($lat, $lon, $now, $stations, $sfi, $kpAt, $path, $tec);
            $pvt = $path['class'] !== 'nvis' ? $vt : null;
            $fc = add_target($fc, $lat, $lon, $path, $sfi, $kpAt, $tnc, $pvt, $vsfi, $events, $cal, $station, true);
            // SNR fra VOACAP (trace) trengs bare for sjansen for QSO mot målet; ikke med i svaret.
            foreach ($fc as &$fh) foreach (PATHS as $pp) unset($fh['paths'][$pp['id']]['snr'], $fh['paths'][$pp['id']]['trace']);
            unset($fh);
            $tinfo = ['lat' => $path['lat'], 'lon' => $path['lon'], 'km' => $path['km'], 'az' => $path['az'], 'hops' => $path['hops'],
                'class' => $path['class'], 'points' => $path['points'], 'voacap' => $pvt !== null, 'nowcast' => $tnc,
                'ground' => $path['ground'], 'groundwave' => (float)$path['km'] <= GW_MAX_KM];
        }
        run_prof('add_target', $tp); $tp = microtime(true);
        // Flytt de nærmeste timene mot det spottene rundt stedet viser nå.
        $cobs = null;
        if ($spots) {
            $fc = apply_wspr($fc, $wn, parse_time($spots['time']));
            $cobs = $wn;
            // Og stien mot målet mot det spotparene mellom stedet og målet viser.
            if ($path) {
                $tobs = target_spots($lat, $lon, $path, $spotsNear, $station);
                $fc = apply_wspr($fc, $tobs, parse_time($spots['time']));
                $tinfo['spots'] = ['time' => $spots['time'], 'radius_km' => round(target_spot_radius((float)$path['km'])),
                    'obs' => (object)($tobs['target'] ?? [])];
                if (!empty($tobs['target'])) $cobs['target'] = $tobs['target'];
            }
        }
        // Rapporter fra ringqso.no siste halvtime (lib/ringqso.php): det deltakerne faktisk hørte. De kan
        // heve bare steget som gjelder nå, og vekten faller med en tidskonstant på 10 minutter.
        run_prof('target_spots', $tp); $tp = microtime(true);
        $rq = null;
        if ($rqRep) {
            $rqObs = rqso_nowcast($lat, $lon, $rqRep, $now, $station, $path);
            if ($rqObs) {
                $fc = apply_rqso($fc, $rqObs, $now);
                $rq = ['time' => iso((float)max(array_map(fn($r) => (int)$r['ts'], $rqRep))), 'obs' => $rqObs];
            }
        }
        // Hvor sikker hver rating er ("p" og "p_open" i %), fra historikken i kalibreringen (lib/confidence.php)
        // og spottene nå. Uten historikk brukes modellens startverdier.
        run_prof('rqso', $tp); $tp = microtime(true);
        $fc = apply_confidence($fc, $cal, $cobs, $spots ? parse_time($spots['time']) : null, $path ? $path['class'] : null, $path !== null);
        run_prof('confidence', $tp); $tp = microtime(true);
        // Mot et mål: sjansen for QSO i prosent ("rel") for stasjonene og modusen (lib/reliability.php).
        if ($path) {
            $fc = apply_reliability($fc, $station, $cal, $path['class'], (array)($tinfo['spots']['obs'] ?? []),
                $spots ? parse_time($spots['time']) : null, (float)$path['km']);
            // Spotter mellom dere som var for svake for modusen (obs "weak"), og derfor ikke hevet båndet:
            // nevnes i forklaringen for steget nå.
            foreach ((array)($tinfo['spots']['obs'] ?? []) as $band => $o) {
                $rb = $fc[0]['paths']['target']['bands'][$band]['rel_basis'] ?? null;
                if (empty(((array)$o)['weak']) || $rb === null || $rb['main'] === 'spots') continue;
                $rb['spots_weak'] = true;
                $rb['text'] .= ' Spotter er hørt mellom dere, men for svake for modusen.';
                $fc[0]['paths']['target']['bands'][$band]['rel_basis'] = $rb;
            }
        }
        run_prof('reliability', $tp);
        return [$fc, $tinfo, $rq];
    };

    if (!$path) {
        [$fc, $tinfo, $rq] = $finish($fc, null);
    } else {
        $runs = [];
        foreach ($blend as $v) $runs[] = $finish($fc, target_as_class($path, $v['class'], $v['hops'] ?? null)) + [3 => (float)$v['w']];
        $main = target_blend_main($blend, $path);
        $fc = blend_target(array_map(fn($r) => [$r[0], $r[3]], $runs), $main);
        [, $tinfo, $rq] = $runs[$main];
        $tinfo['blend'] = count($blend) > 1 ? $blend : null;
        $tinfo['voacap'] = $vt !== null;
        if (count($blend) > 1) $fc = blend_rel_basis($fc, $blend);
    }

    return [
        'generated_at' => iso($now),
        'place' => ['lat' => $lat, 'lon' => $lon],
        'sfi' => $sfi, 'kp_now' => $live['kp_now'], 'a_index' => $live['a_index'] ?? null, 'ssn' => round(ssn_from_sfi($sfi)),
        'voacap' => $vc !== null, 'step_minutes' => $stepMin,
        'ovation' => $ovation['time'] ?? null,
        'riometer' => $riometer ? array_intersect_key($riometer, array_flip(['name', 'lat', 'lon', 'mhz', 'time', 'a_db', 'baseline_db', 'floor_db', 'a30', 'qdc_days', 'status', 'source'])) : null,
        'calibration' => ($cal && $vc !== null) ? ['generated_at' => $cal['generated_at'] ?? null, 'groups' => $cal['groups'] ?? null] : null,
        'confidence' => !empty($cal['conf']) ? ['generated_at' => $cal['conf']['generated_at'] ?? null, 'outcomes' => $cal['conf']['outcomes'] ?? 0]
            : ['generated_at' => null, 'outcomes' => 0],
        'nowcast' => $nc,
        'target' => $tinfo,
        'station' => $station,
        'solar_wind' => $sw ? $sw + ['from' => $swsrc] : null,
        'cme' => $live['cme'] ?? null,
        'ionosondes' => ['source' => $isrc, 'fetched_at' => $itime],
        'es' => $esInfo,
        'tec' => $tec ? ['time' => $tec['time'], 'source' => $tecSrc, 'calibration_stations' => count($tec['cal'])] : null,
        // "spots" har alle kildene; "wspr" er med for bakoverkompatibilitet og har samme obs.
        'spots' => $spots ? ['time' => $spots['time'], 'sources' => $sources ?: new \stdClass(), 'obs' => $wn ?: new \stdClass()] : null,
        'reports' => $rq,
        'wspr' => $spots ? ['time' => $spots['time'], 'source' => $wspr ? $wsrc : 'none', 'obs' => $wn ?: new \stdClass()] : null,
        'hours' => $fc,
    ];
}
