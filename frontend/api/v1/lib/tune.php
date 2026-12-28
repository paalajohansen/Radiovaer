<?php
/* Selvjustering av sjansen for QSO (rel) mot QSO-rapportene fra ringqso.no.
 *
 * Etterjusteringen i verify.php og vekten den velger, lærer av WSPR om båndet gikk et sted i
 * avstandsklassen. Det er en annen hendelse enn det rel skal si: om du får QSO med akkurat det målet,
 * i din modus. Rapportene fra ringqso (rqso_eval, lib/ringqso.php) er den hendelsen: for hver gruppe
 * vet vi hvor mange som ble rapportert og hvor mange som ble hørt, og nok til å regne sjansen modellen
 * ville gitt på nytt (rqso_group_rel). Én gang i døgnet prøver tune_compute andre verdier for
 * parametrene i lib/reliability.php og beholder dem som treffer rapportene bedre (lavere Brier-score):
 *
 *   snr_sigma   σ for SNR fra dag til dag (dB)
 *   muf_sigma   σ for ln(MUF) fra dag til dag
 *   recal       hvordan etterjusteringen fra WSPR brukes: cap (bare ned) eller none. Den kan aldri løfte:
 *               den er lært av om båndet gikk et sted i avstandsklassen, så den er en øvre grense
 *   rel_weight  vekten på historikken (p_open) mot det fysiske anslaget
 *
 * Søket går én parameter om gangen (koordinatvis, TUNE_PASSES runder) fra standardverdiene. En ny verdi
 * tas bare i bruk når det er minst TUNE_MIN_REPORTS rapporter, når Brier-scoren blir minst TUNE_MIN_GAIN
 * bedre, og når den er bedre i begge halvdelene av dataene (partalls- og oddetallsdøgn) hver for seg,
 * så et tilfeldig utslag i noen få døgn ikke flytter modellen. Ellers gjelder standardverdiene.
 *
 * Rimelighetssjekken (sanity.php) er med vilje ikke med i målet: den skal se etter feil, ikke styre
 * hva som er riktig. Resultatet står i calibration.json → "tune" og vises på treffsikkerhet.html.
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/reliability.php';
require_once __DIR__ . '/ringqso.php';

const TUNE_WINDOW_D = 60;          // døgn med rapporter som brukes
const TUNE_MIN_REPORTS = 200;      // så mange rapporter (med SNR fra modellen) før noe endres
const TUNE_MIN_GAIN = 0.002;       // Brier-scoren må bli så mye bedre (0–1-skala) for å bytte verdi
const TUNE_PASSES = 2;
const TUNE_GRID = [
    'recal' => ['cap', 'none'],
    'rel_weight' => [null, 0.0, 0.25, 0.5, 0.75, 1.0],   // null: den verify.php har valgt mot WSPR
    'snr_sigma' => [5.0, 6.5, 8.0, 10.0, 12.0],
    'muf_sigma' => [0.08, 0.12, 0.16, 0.2],
];

/** Radene fra rqso_eval de siste TUNE_WINDOW_D døgnene, med det som trengs for rqso_group_rel. */
function tune_rows(\PDO $db, int $now): array
{
    rqso_eval_schema($db);
    $st = $db->prepare('SELECT ts, band, path, mode, km, n, h, snr_model, snr_off, muf, lat, lon, kp FROM rqso_eval
        WHERE ts >= ? AND snr_model IS NOT NULL AND n > 0');
    $st->execute([$now - TUNE_WINDOW_D * 86400]);
    return $st->fetchAll(\PDO::FETCH_ASSOC);
}

/** Brier-score for parametrene $params: [alle, partallsdøgn, oddetallsdøgn], summert over rapportene. */
function tune_score(array $rows, ?array $cal, array $params): array
{
    $saved = rel_tune();
    rel_tune($params);
    $s = [[0.0, 0], [0.0, 0], [0.0, 0]];
    try {
        foreach ($rows as $r) {
            $rel = rqso_group_rel($r, $cal);
            if ($rel === null) continue;
            $p = $rel / 100;
            $n = (int)$r['n']; $h = min($n, (int)$r['h']);
            $b = $h * (1 - $p) ** 2 + ($n - $h) * $p ** 2;
            $half = 1 + intdiv((int)$r['ts'], 86400) % 2;
            foreach ([0, $half] as $k) { $s[$k][0] += $b; $s[$k][1] += $n; }
        }
    } finally {
        rel_tune($saved);
    }
    return array_map(fn($x) => $x[1] > 0 ? $x[0] / $x[1] : null, $s);
}

/** Om $cand er tydelig bedre enn $base: samlet med minst TUNE_MIN_GAIN, og bedre i begge halvdelene. */
function tune_better(array $cand, array $base): bool
{
    if ($cand[0] === null || $base[0] === null) return false;
    if ($cand[0] > $base[0] - TUNE_MIN_GAIN) return false;
    foreach ([1, 2] as $k) {
        if ($cand[$k] !== null && $base[$k] !== null && $cand[$k] >= $base[$k]) return false;
    }
    return true;
}

/** calibration.json → "tune". $cal er den nye kalibreringen (med conf og recal), som sjansen regnes med. */
function tune_compute(array $rows, ?array $cal, int $now): array
{
    $reports = 0;
    foreach ($rows as $r) $reports += (int)$r['n'];
    $out = ['generated_at' => iso((float)$now), 'source' => 'QSO-rapporter fra ringqso.no, siste ' . TUNE_WINDOW_D . ' døgn (lib/tune.php)',
        'groups' => count($rows), 'reports' => $reports, 'min_reports' => TUNE_MIN_REPORTS, 'params' => new \stdClass(),
        'defaults' => ['snr_sigma' => REL_SNR_SIGMA_DB, 'muf_sigma' => REL_MUF_SIGMA, 'recal' => REL_RECAL_MODE, 'rel_weight' => null]];
    if ($reports < TUNE_MIN_REPORTS) {
        $out['status'] = 'Venter på flere rapporter (' . $reports . ' av ' . TUNE_MIN_REPORTS . '); standardverdiene gjelder.';
        return $out;
    }
    $cur = [];   // bare det som avviker fra standard
    $best = tune_score($rows, $cal, $cur);
    $out['brier_default'] = array_map(fn($x) => $x === null ? null : round($x, 4), $best);
    $tried = [];
    for ($pass = 0; $pass < TUNE_PASSES; $pass++) {
        $changed = false;
        foreach (TUNE_GRID as $k => $values) {
            foreach ($values as $v) {
                $cand = $cur;
                if ($v === null) unset($cand[$k]); else $cand[$k] = $v;
                if ($cand == $cur) continue;
                $sc = tune_score($rows, $cal, $cand);
                $tried[] = ['pass' => $pass + 1, 'param' => $k, 'value' => $v, 'brier' => $sc[0] === null ? null : round($sc[0], 4)];
                if (tune_better($sc, $best)) { $cur = $cand; $best = $sc; $changed = true; }
            }
        }
        if (!$changed) break;
    }
    // Standardverdier skrives ikke, så en senere endring av standarden i koden får virke.
    foreach (['snr_sigma' => REL_SNR_SIGMA_DB, 'muf_sigma' => REL_MUF_SIGMA, 'recal' => REL_RECAL_MODE] as $k => $d) {
        if (isset($cur[$k]) && $cur[$k] === $d) unset($cur[$k]);
    }
    $out['params'] = $cur ?: new \stdClass();
    $out['brier'] = array_map(fn($x) => $x === null ? null : round($x, 4), $best);
    $out['tried'] = $tried;
    $out['status'] = $cur ? 'Bruker verdiene som traff rapportene best.' : 'Standardverdiene treffer rapportene best.';
    return $out;
}
