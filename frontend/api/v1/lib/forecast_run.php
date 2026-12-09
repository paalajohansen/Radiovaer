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

/** Antennetyper som kan oppgis med antenna= i stedet for gain= (dBi, som i skjemaet «Din stasjon»). */
const ANTENNA_PRESETS = [
    'dipole' => 2.0, 'endfed' => 2.0, 'indoor' => -10.0, 'mobile' => -10.0, 'short_vertical' => -4.0,
    'vertical' => 0.0, 'hexbeam' => 5.0, 'yagi2' => 5.0, 'yagi3' => 7.0, 'yagi5' => 10.0,
];

function read_json_file(string $path): ?array
{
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
 * (en av ANTENNA_PRESETS, eller et tall i dBi). noise er støymiljøet der du bor (city, residential,
 * rural, quiet, eller menneskeskapt støy i dB over boligstrøk; se noise_value). Motstasjonen kan oppgis med to_power og
 * to_gain/to_antenna; ellers antas den å være standardstasjonen. Gir [stasjon eller null,
 * feilmelding eller null]; uten noen av parameterne er stasjonen null, og standardstasjonen
 * gjelder (100 W, 2 dBi i begge ender).
 */
function station_query(array $q): array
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
    $noise = isset($q['noise']) && is_scalar($q['noise']) ? trim((string)$q['noise']) : '';
    try {
        $noise = noise_value($noise === '' ? null : $noise);
    } catch (\InvalidArgumentException $e) {
        return [null, 'noise må være ' . implode(', ', array_keys(NOISE_ENVS)) . ' eller dB over boligstrøk (−25–25).'];
    }
    $remote = $toPowerW !== null || $toGainDbi !== null;
    $st = station_profile($mode, $powerW ?? ($remote ? STATION_REF_W : null), $gainDbi, $noise);
    if ($st === null) return [null, null];
    if ($ant !== null) $st['antenna'] = $ant;
    if ($remote) $st = station_with_remote($st, $toPowerW, $toGainDbi, $toAnt);
    return [$st, null];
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

/**
 * Hele prognosen for ett sted, eventuelt med mål og egen stasjon, slik forecast.php svarer
 * (uten api-innpakningen). Kaster RuntimeException når romværdata mangler.
 */
function forecast_run(string $dataDir, float $lat, float $lon, int $now, int $steps, int $stepMin,
                      ?array $target = null, ?array $station = null): array
{
    $live = read_json_file("$dataDir/indices.json");
    if (!$live) throw new \RuntimeException('Romværdata mangler.');

    $kpAt = kp_with_estimate(kp_from_series($live['kp_series'] ?? [], (float)$live['kp_now']), $live['kp_estimate'] ?? null);
    // Solvinden ved L1 (hentet direkte, høyst 5 minutter gammel) hever Kp de nærmeste timene
    // når en storm er på vei, 30–60 minutter før den når jorda (lib/solarwind.php).
    [$sw, $swsrc] = solarwind_latest($live['solar_wind'] ?? null, (float)$now);
    $kpAt = kp_with_solarwind($kpAt, $sw, (float)$now);
    $sfi = (float)$live['sfi'];
    $events = ['xray' => $live['xray']['flux'] ?? null, 'protons' => $live['protons']['flux'] ?? null];
    // Nordlysvarselet (OVATION) gir nordlysovalen de nærmeste timene; uten det regnes den fra Kp.
    $ovation = read_json_file("$dataDir/ovation.json");
    if ($ovation) $events['ovation'] = $ovation;

    // Ionosonder: én justering per avstand, regnet der signalet reflekteres, med
    // døgnprofil for timene framover (se nowcast() og correction_at() i model.py).
    // TEC-kartet fra GNSS fyller inn mellom ionosondene (kalibrert mot dem, se tec_field()).
    [$stations, $isrc, $itime] = ionosonde_stations($dataDir, $now);
    [$tecGrid, $tecSrc] = tec_latest($dataDir, $now);
    $tec = tec_field($tecGrid, $stations);
    $nc = nowcast_paths($lat, $lon, $now, $stations, $sfi, $kpAt, $tec);

    // Spottene rundt stedet nå (brukes til slutt, men spotparene trengs også for sporadisk E).
    [$wspr, $wsrc] = wspr_latest($dataDir, $now);
    [$sets, $sources] = spots_latest($dataDir, $lat, $lon, $now);
    // Sporadisk E: Es-celler fra timesjobben, ferske WSPR-spotter og spotparene over, og foEs
    // fra ionosondene (lib/es.php); de gir sjansen for Es på 17–6 m ("es_p") i model.php.
    [$esCells, $esSondes, $esInfo] = es_latest($live, $sets, $stations, $lat, $lon, $now);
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
    $fc = forecast($lat, $lon, $now, $steps, $sfi, $kpAt, $corr, $vc, $vsfi, $events, $measured, $stepMin, $cal, $target !== null, $station);

    // Mål: prognose langs storsirkelen mot målet, med ionosonder der stien reflekteres og
    // VOACAP-tabellene for den retningen og avstanden.
    $tinfo = null;
    if ($target) {
        $path = target_path($lat, $lon, $target[0], $target[1]);
        $tnc = nowcast_target($lat, $lon, $now, $stations, $sfi, $kpAt, $path, $tec);
        $vt = null;
        if ($meta && !empty($meta['targets']) && $path['class'] !== 'nvis') {
            $corners = [];
            foreach (target_corners($lat, $lon, $meta['lats'], $meta['lons']) as [$la, $lo]) {
                $corners[] = read_json_file("$dataDir/voacap/dir/{$la}_{$lo}.json");
            }
            if (!in_array(null, $corners, true)) $vt = voacap_target($lat, $lon, $corners, $path['az'], $path['km']);
        }
        $fc = add_target($fc, $lat, $lon, $path, $sfi, $kpAt, $tnc, $vt, $vsfi, $events, $cal, $station, true);
        // SNR fra VOACAP (trace) trengs bare for sjansen for QSO mot målet; ikke med i svaret.
        foreach ($fc as &$fh) foreach (PATHS as $pp) unset($fh['paths'][$pp['id']]['snr']);
        unset($fh);
        $tinfo = ['lat' => $target[0], 'lon' => $target[1], 'km' => $path['km'], 'az' => $path['az'], 'hops' => $path['hops'],
            'class' => $path['class'], 'points' => $path['points'], 'voacap' => $vt !== null, 'nowcast' => $tnc];
    }

    // Til slutt: flytt de nærmeste timene mot det spottene rundt stedet viser nå.
    if ($wspr) {
        array_unshift($sets, ['time' => $wspr['time'], 'cells' => $wspr['cells']]);
        $sources = ['wspr' => ['time' => $wspr['time'], 'from' => $wsrc, 'cells' => count($wspr['cells'])]] + $sources;
    }
    // Mot et mål: også WSPR-spotparene med én ende nær stedet (PSKReporter, RBN og
    // DX-cluster har sine par med i settene over).
    if ($target && $tinfo['class'] !== 'nvis') {
        $wl = wspr_links_latest($lat, $lon, $now);
        if ($wl) {
            $sets[] = ['time' => $wl['time'], 'cells' => [], 'links' => $wl['links'], 'link_srcs' => ['wspr']];
            if (isset($sources['wspr'])) $sources['wspr']['links'] = count($wl['links']);
        }
    }
    $spots = merge_spots($sets);
    $wn = null;
    $cobs = null;
    if ($spots) {
        $wn = wspr_nowcast($lat, $lon, $spots['cells'], $station);
        $fc = apply_wspr($fc, $wn, parse_time($spots['time']));
        $cobs = $wn;
        // Og stien mot målet mot det spotparene mellom stedet og målet viser.
        if ($target) {
            $tobs = target_spots($lat, $lon, $path, $spots, $station);
            $fc = apply_wspr($fc, $tobs, parse_time($spots['time']));
            $tinfo['spots'] = ['time' => $spots['time'], 'radius_km' => round(target_spot_radius((float)$path['km'])),
                'obs' => (object)($tobs['target'] ?? [])];
            if (!empty($tobs['target'])) $cobs['target'] = $tobs['target'];
        }
    }

    // Hvor sikker hver rating er ("p" og "p_open" i %), fra historikken i kalibreringen (lib/confidence.php)
    // og spottene nå. Uten historikk brukes modellens startverdier.
    $fc = apply_confidence($fc, $cal, $cobs, $spots ? parse_time($spots['time']) : null, $target ? $path['class'] : null);
    // Mot et mål: sjansen for QSO i prosent ("rel") for stasjonene og modusen (lib/reliability.php).
    if ($target) $fc = apply_reliability($fc, $station, $cal, $path['class']);

    return [
        'generated_at' => iso($now),
        'place' => ['lat' => $lat, 'lon' => $lon],
        'sfi' => $sfi, 'kp_now' => $live['kp_now'], 'ssn' => round(ssn_from_sfi($sfi)),
        'voacap' => $vc !== null, 'step_minutes' => $stepMin,
        'ovation' => $ovation['time'] ?? null,
        'calibration' => ($cal && $vc !== null) ? ['generated_at' => $cal['generated_at'] ?? null, 'groups' => $cal['groups'] ?? null] : null,
        'confidence' => !empty($cal['conf']) ? ['generated_at' => $cal['conf']['generated_at'] ?? null, 'outcomes' => $cal['conf']['outcomes'] ?? 0]
            : ['generated_at' => null, 'outcomes' => 0],
        'nowcast' => $nc,
        'target' => $tinfo,
        'station' => $station,
        'solar_wind' => $sw ? $sw + ['from' => $swsrc] : null,
        'ionosondes' => ['source' => $isrc, 'fetched_at' => $itime],
        'es' => $esInfo,
        'tec' => $tec ? ['time' => $tec['time'], 'source' => $tecSrc, 'calibration_stations' => count($tec['cal'])] : null,
        // "spots" har alle kildene; "wspr" er med for bakoverkompatibilitet og har samme obs.
        'spots' => $spots ? ['time' => $spots['time'], 'sources' => $sources ?: new \stdClass(), 'obs' => $wn ?: new \stdClass()] : null,
        'wspr' => $spots ? ['time' => $spots['time'], 'source' => $wspr ? $wsrc : 'none', 'obs' => $wn ?: new \stdClass()] : null,
        'hours' => $fc,
    ];
}
