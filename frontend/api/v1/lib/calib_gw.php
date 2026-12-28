<?php
/* Bakkebølgen lært av QSO-rapportene fra ringqso på under 50 km (calibration.json "gw").
 *
 * Modellens bakkebølge (apply_groundwave i model.php) bygger på feltstyrken over middels tørr mark og
 * et anslått tap for horisontale antenner (GW_HPOL_DB per ende). Fjell, skog, sjø og hvordan antennene
 * faktisk henger, gjør at det virkelige nivået kan ligge langt fra det. Her læres én korreksjon i dB
 * ("offset_db") som legges til SNR-en via bakkebølgen, fra rapportene der begge stasjonene er
 * nærmere hverandre enn GW_FIT_KM (ringqso.php bruker dem ikke ellers, RQSO_MIN_KM).
 *
 * Rapporten (snr_ref, normalisert til standardstasjonen: 100 W, 2 dBi, boligstøy) er det som ble
 * hørt via bakkebølgen ELLER ionosfæren. Derfor:
 *   - hørt på 20 m og opp (f ≥ GW_FIT_MIN_MHZ): på så kort avstand går ikke ionosfæren så høyt
 *     (MUF på kort hold er under 10 MHz det meste av tiden), så SNR-en er bakkebølgen: et målepunkt.
 *   - alt annet (hørt på lavere bånd, og alle uhørte): bakkebølgen var høyst så sterk: en øvre grense.
 * Med σ = GW_SIGMA_DB er log-likelihood normalfordelingen for målepunktene og log Φ for grensene,
 * og korreksjonen er MAP på et rutenett med forhånd N(0, GW_PRIOR_SD). Rapporter veies med
 * exp(−alder/CALIB_TAU_D) over CALIB_WINDOW_D døgn. Med få rapporter blir den nær 0, og den flytter
 * seg høyst GW_STEP_DB per døgn.
 */
declare(strict_types=1);

namespace Radiovaer;

const GW_FIT_KM = 50.0;          // som RQSO_MIN_KM: kortere enn dette er mest bakkebølge
const GW_FIT_MIN_MHZ = 13.0;     // fra 20 m og opp regnes hørte rapporter som bakkebølge alene
const GW_PRIOR_SD = 10.0;        // dB
const GW_GRID = [-40.0, 30.0, 0.5];
const GW_STEP_DB = 6.0;          // høyst så mye per døgn
const GW_MIN_W = 3.0;            // under så mye vekt i målepunkter og grenser: ingen endring

/** Rapportene på under GW_FIT_KM siden $since: [ts, mhz, km, lat, lon, snr_ref, bound, heard, antenna, to_antenna]. */
function calib_gw_rows(\PDO $db, int $since): array
{
    try {
        $st = $db->prepare('SELECT ts, mhz, km, lat, lon, snr_ref, bound, heard, antenna, to_antenna FROM rqso_reports
            WHERE ts >= ? AND km < ? AND km > 0 AND snr_ref IS NOT NULL AND mhz IS NOT NULL');
        $st->execute([$since, GW_FIT_KM]);
        return $st->fetchAll(\PDO::FETCH_ASSOC);
    } catch (\PDOException $e) {
        return [];   // ingen rapporttabell ennå
    }
}

/** Modellens SNR via bakkebølgen (dB-Hz, standardstasjonen) for en rapport, før korreksjonen. */
function calib_gw_model(array $r): float
{
    $pol = 2 * GW_HPOL_DB - groundwave_pol_db(['antenna' => $r['antenna'] ?? null, 'remote' => ['antenna' => $r['to_antenna'] ?? null]]);
    return groundwave_snr((float)$r['mhz'], (float)$r['km'], GW_GROUND_DEFAULT, (float)$r['lat'], (float)$r['lon'], (float)$r['ts']) + $pol;
}

function calib_gw_log_phi(float $x): float
{
    return log(max(norm_cdf($x), 1e-12));
}

/**
 * Korreksjonen fra radene ($rows fra calib_gw_rows), med den forrige ($prev, calibration.json "gw").
 * Gir ["offset_db", "fit_db" (uten steggrensen), "n_points", "n_bounds", "w", "median_resid" (målt − modell
 * for målepunktene), "generated_at"].
 */
function calib_gw_compute(array $rows, ?array $prev, int $now): array
{
    $pts = []; $bounds = [];
    foreach ($rows as $r) {
        $w = exp(-max(0.0, $now - (float)$r['ts']) / 86400 / CALIB_TAU_D);
        $d = (float)$r['snr_ref'] - calib_gw_model($r);
        if ((int)$r['heard'] === 1 && (int)$r['bound'] === 0 && (float)$r['mhz'] >= GW_FIT_MIN_MHZ) $pts[] = [$d, $w];
        else $bounds[] = [$d, $w];
    }
    $wP = array_sum(array_column($pts, 1)); $wB = array_sum(array_column($bounds, 1));
    $old = (float)($prev['offset_db'] ?? 0.0);
    $best = $old; $bestL = -INF;
    [$lo, $hi, $step] = GW_GRID;
    for ($o = $lo; $o <= $hi + 1e-9; $o += $step) {
        $l = -0.5 * ($o / GW_PRIOR_SD) ** 2;
        foreach ($pts as [$d, $w]) $l += -0.5 * $w * (($d - $o) / GW_SIGMA_DB) ** 2;
        foreach ($bounds as [$d, $w]) $l += $w * calib_gw_log_phi(($d - $o) / GW_SIGMA_DB);
        if ($l > $bestL) { $bestL = $l; $best = $o; }
    }
    $fit = $best;
    if ($wP + $wB < GW_MIN_W) $new = $old;
    else $new = $old + clamp($fit - $old, -GW_STEP_DB, GW_STEP_DB);
    $res = array_column($pts, 0);
    sort($res);
    return [
        'offset_db' => round($new, 1), 'fit_db' => round($fit, 1),
        'n_points' => count($pts), 'n_bounds' => count($bounds), 'w' => round($wP + $wB, 2),
        'median_resid' => $res ? round($res[intdiv(count($res), 2)], 1) : null,
        'generated_at' => iso((float)$now),
    ];
}
