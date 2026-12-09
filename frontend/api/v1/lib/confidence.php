<?php
/* Hvor sikker prognosen er, lært av historikken (se apply_confidence i model.py).
 *
 * Hver time logger kalibreringsjobben (calib.php) WSPR-spottene for forrige hele time.
 * Samtidig gjør denne fila to ting:
 *   1. Lagrer prognosen for hver senderlokator som ble hørt, slik den så ut 0, 1, 3, 6,
 *      12 og 24 timer fram (tabell conf_pred), for alle tre avstandene og båndene
 *      senderen brukte. Prognosen er flyttet mot WSPR-spottene fra timen før, som på
 *      nettsiden, og prosentene den ville vist lagres også (verify.php).
 *   2. Gjør opp prognosene som gjaldt timen som nettopp ble logget: hva sa prognosen,
 *      og hva viste spottene? En sender som ble hørt på båndet, men ikke på Europa-
 *      eller DX-avstand, teller som «stengt» der (det er mange mottakere på de
 *      avstandene, så stillhet betyr noe). Resultatet telles opp per døgn i conf_counts.
 * Én gang i døgnet (sammen med kalibreringen) blir tellingene til sannsynligheter:
 * hva det faktisk ble, gitt rating, avstand, bånd, ledetid og Kp-klasse. Tynne celler
 * trekkes mot snittet for avstanden og videre mot startverdiene i modellen
 * (confidence_prior), så tabellen er brukbar fra første dag og blir bedre etter hvert.
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/model.php';
require_once __DIR__ . '/verify.php';

const CONF_SILENT_MIN_N = 6;          // så mange spotter fra senderen på båndet før stillhet teller
const CONF_SILENT_PATHS = ['eu', 'dx'];
const CONF_PRIOR_WEIGHT_PATH = 20.0;  // startverdien teller som så mange utfall for avstanden
const CONF_PRIOR_WEIGHT_BAND = 10.0;  // avstandens snitt teller som så mange utfall for båndet
const CONF_PRED_KEEP_S = 2 * 86400;   // prognoser som aldri ble gjort opp, slettes etter dette
const CONF_SOURCE = 'wspr';           // bare WSPR har kjent effekt, som ratingen forutsetter

function conf_schema(\PDO $db): void
{
    $db->exec('CREATE TABLE IF NOT EXISTS conf_pred (
        ts_valid INTEGER NOT NULL, loc VARCHAR(4) NOT NULL, band VARCHAR(4) NOT NULL, path VARCHAR(4) NOT NULL,
        lead_h INTEGER NOT NULL, ts_issue INTEGER, kpc INTEGER, r_pred INTEGER,
        PRIMARY KEY (ts_valid, loc, band, path, lead_h))');
    $db->exec('CREATE TABLE IF NOT EXISTS conf_counts (
        day_ts INTEGER NOT NULL, path VARCHAR(4) NOT NULL, band VARCHAR(4) NOT NULL, lead_h INTEGER NOT NULL,
        kpc INTEGER NOT NULL, r_pred INTEGER NOT NULL, r_meas INTEGER NOT NULL, n INTEGER NOT NULL,
        PRIMARY KEY (day_ts, path, band, lead_h, kpc, r_pred, r_meas))');
    verify_schema($db); // prosentene i conf_pred.probs og tellingene i conf_prob (verify.php)
}

/** Lagrer prognosene fra timen $hour for senderne i $rows (fra calib_compare) og gjør opp timen.
 * Svarer med antall utfall som ble talt opp. */
function conf_log(\PDO $db, int $hour, array $rows, array &$in, ?array $cal): int
{
    conf_schema($db);
    $locs = [];
    foreach ($rows as $r) {
        $locs[$r['loc']] ??= ['lat' => (float)$r['lat'], 'lon' => (float)$r['lon'], 'bands' => []];
        $locs[$r['loc']]['bands'][$r['band']] = true;
    }
    $t = (float)($hour + 1800); // midt i timen, som calib_compare
    $steps = 2 * max(CONF_LEADS) + 1;
    // WSPR-spottene fra timen før, som nettsiden ville brukt da (verify.php).
    $cells = verify_cells($hour);
    $db->beginTransaction();
    $st = $db->prepare('REPLACE INTO conf_pred (ts_valid, loc, band, path, lead_h, ts_issue, kpc, r_pred, probs) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)');
    foreach ($locs as $loc => $l) {
        $vrows = calib_voacap($in, $l['lat']);
        $vc = $vrows ? voacap_at($l['lat'], $l['lon'], $vrows) : null;
        // Som prognosen på nettsiden: ionosondejustering med døgnprofil for timene framover.
        $nc = nowcast_paths($l['lat'], $l['lon'], $t, $in['stations'], $in['sfi'], $in['kpAt'], $in['tec'] ?? null);
        $measured = array_keys(array_filter($nc, fn($n) => count($n['stations']) > 0 || !empty($n['tec'])));
        $fc = forecast($l['lat'], $l['lon'], $t, $steps, $in['sfi'], $in['kpAt'], $nc, $vc, $vc ? $in['vsfi'] : null,
            $in['events'], $measured, 30, $cal, true);
        // Som på nettsiden: flyttet mot spottene, og prosentene slik de ville blitt vist.
        $obs = $cells ? wspr_nowcast($l['lat'], $l['lon'], $cells) : null;
        if ($obs) $fc = apply_wspr($fc, $obs, (float)$hour);
        $probs = verify_probs($fc, $l['lat'], $l['lon'], $cal, $obs ?: null, $obs ? (float)$hour : null);
        foreach (CONF_LEADS as $lead) {
            $h = $fc[2 * $lead];
            $kpc = $h['kp'] >= CALIB_KP_SPLIT ? 1 : 0;
            foreach (array_keys($l['bands']) as $band) {
                foreach (PATHS as $p) {
                    $st->execute([$hour + $lead * 3600, $loc, $band, $p['id'], $lead, $hour, $kpc,
                        $h['paths'][$p['id']]['bands'][$band]['rating'],
                        verify_pack($probs[2 * $lead][$p['id']][$band])]);
                }
            }
        }
    }
    $db->commit();
    return conf_resolve($db, $hour);
}

/** Sammenligner prognosene som gjaldt timen $hour med WSPR-spottene fra den timen. */
function conf_resolve(\PDO $db, int $hour): int
{
    $st = $db->prepare('SELECT loc, band, path, r_meas, n FROM calib_obs WHERE ts = ? AND src = ?');
    $st->execute([$hour, CONF_SOURCE]);
    $meas = []; $act = [];
    foreach ($st->fetchAll(\PDO::FETCH_ASSOC) as $r) {
        $meas["{$r['loc']}|{$r['band']}|{$r['path']}"] = (int)$r['r_meas'];
        $act["{$r['loc']}|{$r['band']}"] = ($act["{$r['loc']}|{$r['band']}"] ?? 0) + (int)$r['n'];
    }
    $st = $db->prepare('SELECT loc, band, path, lead_h, kpc, r_pred, probs FROM conf_pred WHERE ts_valid = ?');
    $st->execute([$hour]);
    $add = [];
    $done = [];
    foreach ($st->fetchAll(\PDO::FETCH_ASSOC) as $p) {
        $lb = "{$p['loc']}|{$p['band']}";
        if (!isset($act[$lb])) continue; // senderen var ikke på lufta: sier ingenting
        $key = "$lb|{$p['path']}";
        if (isset($meas[$key])) $rm = $meas[$key];
        elseif (in_array($p['path'], CONF_SILENT_PATHS, true) && $act[$lb] >= CONF_SILENT_MIN_N) $rm = 0;
        else continue;
        $k = implode('|', [$p['path'], $p['band'], (int)$p['lead_h'], (int)$p['kpc'], (int)$p['r_pred'], $rm]);
        $add[$k] = ($add[$k] ?? 0) + 1;
        $done[] = $p + ['r_meas' => $rm];
    }
    $day = $hour - $hour % 86400;
    $db->beginTransaction();
    $get = $db->prepare('SELECT n FROM conf_counts WHERE day_ts = ? AND path = ? AND band = ? AND lead_h = ? AND kpc = ? AND r_pred = ? AND r_meas = ?');
    $put = $db->prepare('REPLACE INTO conf_counts (day_ts, path, band, lead_h, kpc, r_pred, r_meas, n) VALUES (?, ?, ?, ?, ?, ?, ?, ?)');
    foreach ($add as $k => $n) {
        [$path, $band, $lead, $kpc, $rp, $rm] = explode('|', $k);
        $key = [$day, $path, $band, (int)$lead, (int)$kpc, (int)$rp, (int)$rm];
        $get->execute($key);
        $old = (int)($get->fetchColumn() ?: 0);
        $get->closeCursor();
        $put->execute(array_merge($key, [$old + $n]));
    }
    $db->commit();
    // Stemmer prosentene? Telles opp i conf_prob (verify.php).
    verify_count($db, $hour, $done);
    $db->prepare('DELETE FROM conf_pred WHERE ts_valid = ? OR ts_valid < ?')->execute([$hour, $hour - CONF_PRED_KEEP_S]);
    return array_sum($add);
}

/** Sannsynlighetstabellen modellen bruker (calibration.json → "conf"). */
function conf_table(\PDO $db, int $now): array
{
    conf_schema($db);
    $leads = CONF_LEADS;
    $li = array_flip($leads);
    $st = $db->prepare('SELECT day_ts, path, band, lead_h, kpc, r_pred, r_meas, n FROM conf_counts WHERE day_ts >= ?');
    $st->execute([$now - CALIB_WINDOW_D * 86400]);
    $c1 = []; $c2 = []; $raw = []; $total = 0;
    foreach ($st->fetchAll(\PDO::FETCH_ASSOC) as $r) {
        if (!isset($li[(int)$r['lead_h']])) continue;
        $i = $li[(int)$r['lead_h']];
        $w = (int)$r['n'] * exp(-max(0, $now - (int)$r['day_ts'] - 43200) / 86400 / CALIB_TAU_D);
        [$p, $b, $k, $rp, $rm] = [$r['path'], $r['band'], (int)$r['kpc'], (int)$r['r_pred'], (int)$r['r_meas']];
        $c1[$p][$i][$k][$rp][$rm] = ($c1[$p][$i][$k][$rp][$rm] ?? 0.0) + $w;
        $c2[$p][$b][$i][$k][$rp][$rm] = ($c2[$p][$b][$i][$k][$rp][$rm] ?? 0.0) + $w;
        $raw[$p][$b][$i] = ($raw[$p][$b][$i] ?? 0) + (int)$r['n'];
        $total += (int)$r['n'];
    }
    $mix = function (array $parent, ?array $cnt, float $a): array {
        $n = $cnt ? array_sum($cnt) : 0.0;
        $out = [];
        for ($m = 0; $m < 4; $m++) $out[$m] = (($cnt[$m] ?? 0.0) + $a * $parent[$m]) / ($n + $a);
        return $out;
    };
    $p = []; $n = [];
    foreach (PATHS as $pp) {
        $pid = $pp['id'];
        foreach (BANDS as $bb) {
            $band = $bb['name'];
            foreach ($leads as $i => $lead) {
                for ($k = 0; $k < 2; $k++) {
                    for ($r = 0; $r < 4; $r++) {
                        $d1 = $mix(confidence_prior((float)$lead, $k, $r), $c1[$pid][$i][$k][$r] ?? null, CONF_PRIOR_WEIGHT_PATH);
                        $d2 = $mix($d1, $c2[$pid][$band][$i][$k][$r] ?? null, CONF_PRIOR_WEIGHT_BAND);
                        $p[$pid][$band][$i][$k][$r] = array_map(fn($x) => round($x, 3), $d2);
                    }
                }
                $n[$pid][$band][$i] = $raw[$pid][$band][$i] ?? 0;
            }
        }
    }
    return [
        'generated_at' => iso($now),
        'source' => 'Prognoser lagret 0–24 timer før, sammenlignet med WSPR-spotter, siste ' . CALIB_WINDOW_D . ' døgn',
        'outcomes' => $total,
        'leads' => $leads,
        'kp_split' => CALIB_KP_SPLIT,
        // n[avstand][bånd][ledetid]: antall utfall bak tallene (uvektet)
        'n' => $n,
        // p[avstand][bånd][ledetid][kp-klasse][rating] = [stengt, svakt, godt, meget godt]
        'p' => $p,
    ];
}

/** Treffsikkerhet etter ledetid siste 14 døgn: andel der ratingen traff nøyaktig og innen ett trinn. */
function conf_by_lead(\PDO $db, int $now): array
{
    conf_schema($db);
    $st = $db->prepare('SELECT lead_h, SUM(n) AS n,
        SUM(CASE WHEN r_pred = r_meas THEN n ELSE 0 END) AS hit,
        SUM(CASE WHEN ABS(r_pred - r_meas) <= 1 THEN n ELSE 0 END) AS w1,
        SUM(CASE WHEN r_pred > 0 AND r_meas > 0 THEN n ELSE 0 END) AS open_ok,
        SUM(CASE WHEN r_pred > 0 THEN n ELSE 0 END) AS open_pred
        FROM conf_counts WHERE day_ts >= ? GROUP BY lead_h ORDER BY lead_h');
    $st->execute([intdiv($now, 86400) * 86400 - 13 * 86400]);
    $out = [];
    foreach ($st->fetchAll(\PDO::FETCH_ASSOC) as $r) {
        $n = (int)$r['n'];
        $out[] = ['lead_h' => (int)$r['lead_h'], 'outcomes' => $n,
            'hit' => $n ? round((float)$r['hit'] / $n, 3) : null,
            'within1' => $n ? round((float)$r['w1'] / $n, 3) : null,
            'open_when_forecast_open' => (int)$r['open_pred'] ? round((float)$r['open_ok'] / (int)$r['open_pred'], 3) : null];
    }
    return $out;
}
