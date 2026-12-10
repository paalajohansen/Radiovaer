<?php
/* Lært MUF-grense på kort hold (nær-avstanden, 50–400 km).
 *
 * Modellens MUF på kort hold er VOACAP-tabellene festet til målt foF2 fra ionosonder og TEC
 * (O-bølgen, foF2 × ~1,05). I praksis går båndene et stykke over den: X-bølgen reflekteres ved
 * foF2 + fH/2, og foF2 varierer fra time til time. Hvor langt over, varierer med tiden på døgnet
 * (kveld 10.12.2026: 60 m 59+20 på 100–350 km ved modell-MUF 4,6 MHz; oktober: 60 m stengt ved
 * 4,7 MHz). Her læres grensen fra det som faktisk ble hørt:
 *
 *   P(hørt) = γ + (1 − λ − γ) · Φ((MUF + ekstra − f) / σ)
 *
 * per bånd og soltidsblokk (8 à 3 timer), der MUF er modellens MUF for timen slik den ble logget
 * i calib_obs (uten ekstra), f er båndets frekvens, λ er andelen stille godt under MUF (dempning,
 * få lyttere: noe annet enn MUF-en) og γ en liten andel hørt langt over (Es, spredning).
 *
 * Data: hørte og stille WSPR-grupper (calib.php, kjent effekt, stille = sender aktiv men ikke hørt av
 * minst 3 lyttere på avstanden) og grupper av QSO-rapporter fra ringqso (uhørt = stille), siste
 * CALIB_WINDOW_D døgn med vekt exp(−alder/CALIB_TAU_D). Hver gruppe teller én gang uansett SNR: et
 * filter på ventet SNR ville kastet nettopp gruppene over MUF, der VOACAP selv venter lite signal.
 *
 * Tilpasningen er MAP på et rutenett: først ekstra for hele båndet, med de faste tallene i
 * NVIS_MUF_EXTRA (model.php) som forhånd (sd MUF_PRIOR_EXTRA_SD MHz), så ekstra per soltidsblokk med
 * båndets ekstra som forhånd (sd MUF_BLOCK_SD) og én felles σ for båndet (forhånd MUF_PRIOR_LOGSIG_SD i log σ). Med lite
 * data blir det derfor de faste tallene. Som SNR-kalibreringen flytter den seg høyst muf_step() MHz
 * per døgn. Resultatet står i calibration.json "muf" og leses av model.py, model.js og model.php
 * (nvis_muf_extra), som interpolerer mellom blokkene i soltid.
 */
declare(strict_types=1);

namespace Radiovaer;

const MUF_SOURCES = ['wspr', 'rqso'];   // kilder med både hørt og stille
const MUF_X_BIN = 0.1;                  // MHz per bøtte for f − MUF
const MUF_X_MAX = 5.0;                  // |f − MUF| kuttes her
const MUF_EXTRA_GRID = [-1.0, 3.5, 0.05]; // [fra, til, steg] MHz
const MUF_SIGMA_GRID = [0.2, 0.25, 0.3, 0.35, 0.4, 0.5, 0.6, 0.7, 0.8, 1.0, 1.2, 1.5, 2.0];
const MUF_PRIOR_EXTRA_SD = 0.6;
const MUF_PRIOR_LOGSIG_SD = 0.4;
const MUF_BLOCK_SD = 0.5;
const MUF_LAPSE_X = -1.5;               // f under MUF − 1,5 MHz: stille der er ikke MUF-en
const MUF_LAPSE_PRIOR = [0.1, 5.0];     // [andel, vekt] som λ trekkes mot
const MUF_LAPSE_MAX = 0.6;
const MUF_GUESS = 0.02;                 // γ
const MUF_EDGE_X = 2.0;                 // «nær grensen»: |f − MUF − ekstra| under dette (i oppsummeringen og steget)
const MUF_STEP_MIN = 0.2;               // MHz per døgn med lite data ...
const MUF_STEP_MAX = 1.0;               // ... og med mye
const MUF_STEP_W = 30.0;                // halvveis ved så mye vekt nær grensen
const MUF_SIGMA_STEP = 0.5;             // σ flytter seg høyst denne andelen av ekstra-steget

function muf_band_mhz(string $band): ?float
{
    foreach (BANDS as $b) if ($b['name'] === $band) return (float)$b['mhz'];
    return null;
}

/** Radene fra calib_obs for kort hold på båndene der MUF-en avgjør. */
function calib_muf_rows(\PDO $db, int $since): \Generator
{
    $bands = "'" . implode("','", NVIS_MUF_BANDS) . "'";
    $srcs = "'" . implode("','", MUF_SOURCES) . "'";
    $st = $db->prepare("SELECT ts, src, band, blk, muf, silent FROM calib_obs
        WHERE path = 'nvis' AND ts >= ? AND muf IS NOT NULL AND muf > 0 AND band IN ($bands) AND src IN ($srcs)");
    $st->execute([$since]);
    while ($r = $st->fetch(\PDO::FETCH_ASSOC)) yield $r;
}

function muf_step(float $w): float
{
    return MUF_STEP_MIN + (MUF_STEP_MAX - MUF_STEP_MIN) * $w / ($w + MUF_STEP_W);
}

/** log P(hørt) og log P(stille) for f − MUF = $x. */
function muf_logp(float $x, float $extra, float $sigma, float $lapse): array
{
    $p = MUF_GUESS + (1 - $lapse - MUF_GUESS) * norm_cdf(($extra - $x) / $sigma);
    $p = min(max($p, 1e-6), 1 - 1e-6);
    return [log($p), log(1 - $p)];
}

/** Log-likelihood for bøttene [x => [vekt hørt, vekt stille]]. */
function muf_ll(array $bins, float $extra, float $sigma, float $lapse): float
{
    $ll = 0.0;
    foreach ($bins as $xb => [$h, $s]) {
        [$lh, $ls] = muf_logp($xb * MUF_X_BIN, $extra, $sigma, $lapse);
        $ll += $h * $lh + $s * $ls;
    }
    return $ll;
}

/** Beste ekstra på rutenettet for fast σ, med forhånd N(e0, sdE). Svarer med [ekstra, log posterior]. */
function muf_fit_extra(array $bins, float $lapse, float $e0, float $sdE, float $sigma): array
{
    [$lo, $hi, $step] = MUF_EXTRA_GRID;
    $best = [$e0, -INF];
    for ($i = 0; $lo + $i * $step <= $hi + 1e-9; $i++) {
        $e = $lo + $i * $step;
        $v = muf_ll($bins, $e, $sigma, $lapse) - 0.5 * (($e - $e0) / $sdE) ** 2;
        if ($v > $best[1]) $best = [round($e, 2), $v];
    }
    return $best;
}

/** Log forhånd for σ: N(log s0, MUF_PRIOR_LOGSIG_SD) i log σ. */
function muf_sigma_prior(float $sigma, float $s0): float
{
    return -0.5 * ((log($sigma) - log($s0)) / MUF_PRIOR_LOGSIG_SD) ** 2;
}

/** Beste (ekstra, σ) for alle bøttene samlet, med forhånd rundt (e0, s0). */
function muf_fit(array $bins, float $lapse, float $e0, float $s0): array
{
    $best = [$e0, $s0, -INF];
    foreach (MUF_SIGMA_GRID as $sg) {
        [$e, $v] = muf_fit_extra($bins, $lapse, $e0, MUF_PRIOR_EXTRA_SD, $sg);
        $v += muf_sigma_prior($sg, $s0);
        if ($v > $best[2]) $best = [$e, $sg, $v];
    }
    return [$best[0], $best[1]];
}

/** Felles σ og ekstra per blokk: for hver σ tilpasses ekstra i hver blokk (forhånd N(eB, MUF_BLOCK_SD)),
 * og σ-en med høyest sum vinner. Samlet over blokkene ville σ ellers også fanget forskjellen mellom dem.
 * $blocks er [blokk => [bøtter, λ]]. Svarer med [σ, [blokk => ekstra]]. */
function muf_fit_blocks(array $blocks, float $eB, float $s0): array
{
    $best = [$s0, [], -INF];
    foreach (MUF_SIGMA_GRID as $sg) {
        $v = muf_sigma_prior($sg, $s0);
        $es = [];
        foreach ($blocks as $blk => [$bins, $lam]) {
            [$es[$blk], $vb] = muf_fit_extra($bins, $lam, $eB, MUF_BLOCK_SD, $sg);
            $v += $vb;
        }
        if ($v > $best[2]) $best = [$sg, $es, $v];
    }
    return [$best[0], $best[1]];
}

/** Ny MUF-grense fra radene (ts, src, band, blk, muf, silent). $prev er forrige "muf". */
function calib_muf_compute(iterable $rows, ?array $prev, int $now): array
{
    $nb = intdiv(24, CALIB_BLOCK_H);
    $acc = []; // bånd => blokk => x-bøtte => [hørt, stille]
    $lap = []; // bånd => blokk => [hørt, stille] godt under MUF
    $cnt = []; // bånd => [hørt, stille, rqso] (antall grupper)
    foreach ($rows as $r) {
        $band = (string)$r['band'];
        $mhz = muf_band_mhz($band);
        if ($mhz === null) continue;
        $blk = ((int)$r['blk'] % $nb + $nb) % $nb;
        $x = clamp($mhz - (float)$r['muf'], -MUF_X_MAX, MUF_X_MAX);
        $silent = !empty($r['silent']);
        $w = ($r['src'] === 'rqso' ? RQSO_CALIB_WEIGHT : 1.0) * exp(-max(0, $now - (int)$r['ts']) / 86400 / CALIB_TAU_D);
        $xb = (int)round($x / MUF_X_BIN);
        $acc[$band][$blk][$xb][0] = ($acc[$band][$blk][$xb][0] ?? 0.0) + ($silent ? 0.0 : $w);
        $acc[$band][$blk][$xb][1] = ($acc[$band][$blk][$xb][1] ?? 0.0) + ($silent ? $w : 0.0);
        if ($x < MUF_LAPSE_X) {
            $lap[$band][$blk][$silent ? 1 : 0] = ($lap[$band][$blk][$silent ? 1 : 0] ?? 0.0) + $w;
        }
        $cnt[$band][$silent ? 1 : 0] = ($cnt[$band][$silent ? 1 : 0] ?? 0) + 1;
        if ($r['src'] === 'rqso') $cnt[$band][2] = ($cnt[$band][2] ?? 0) + 1;
    }
    $lapse = function (?array $a, float $parent): float {
        [, $k] = MUF_LAPSE_PRIOR;
        $h = $a[0] ?? 0.0; $s = $a[1] ?? 0.0;
        return min(MUF_LAPSE_MAX, ($s + $k * $parent) / ($h + $s + $k));
    };
    // Vekt nær grensen: bøttene innenfor MUF_EDGE_X av MUF + ekstra (de som sier noe om ekstra).
    $edge = function (array $bins, float $extra): float {
        $w = 0.0;
        foreach ($bins as $xb => [$h, $s]) if (abs($xb * MUF_X_BIN - $extra) <= MUF_EDGE_X) $w += $h + $s;
        return $w;
    };
    $out = [];
    $summary = [];
    foreach (NVIS_MUF_BANDS as $band) {
        [$e0, $s0] = NVIS_MUF_EXTRA[$band] ?? NVIS_MUF_EXTRA_DEFAULT;
        $byBlk = $acc[$band] ?? [];
        // Hele båndet: alle blokkene sammen.
        $all = [];
        $lapAll = [0.0, 0.0];
        foreach ($byBlk as $blk => $bins) {
            foreach ($bins as $xb => [$h, $s]) {
                $all[$xb][0] = ($all[$xb][0] ?? 0.0) + $h;
                $all[$xb][1] = ($all[$xb][1] ?? 0.0) + $s;
            }
        }
        foreach ($lap[$band] ?? [] as $a) { $lapAll[0] += $a[0] ?? 0.0; $lapAll[1] += $a[1] ?? 0.0; }
        $lamB = $lapse($lapAll, MUF_LAPSE_PRIOR[0]);
        [$eB, $sP] = $all ? muf_fit($all, $lamB, $e0, $s0) : [$e0, $s0];
        $blocks = [];
        foreach ($byBlk as $blk => $bins) $blocks[$blk] = [$bins, $lapse($lap[$band][$blk] ?? null, $lamB)];
        [$sB, $eBlk] = $blocks ? muf_fit_blocks($blocks, $eB, $s0) : [$s0, []];
        $edgeB = $all ? $edge($all, $eB) : 0.0;
        $step = muf_step($edgeB);
        $extra = []; $sigma = []; $target = []; $blkW = [];
        for ($blk = 0; $blk < $nb; $blk++) {
            $bins = $byBlk[$blk] ?? [];
            $eT = $eBlk[$blk] ?? $eB;
            $oldE = (float)($prev['bands'][$band]['extra'][$blk] ?? $e0);
            $oldS = (float)($prev['bands'][$band]['sigma'][$blk] ?? $s0);
            $extra[$blk] = round($oldE + clamp($eT - $oldE, -$step, $step), 2);
            $ss = MUF_SIGMA_STEP * $step;
            $sigma[$blk] = round(clamp($oldS + clamp($sB - $oldS, -$ss, $ss), MUF_SIGMA_GRID[0], MUF_SIGMA_GRID[count(MUF_SIGMA_GRID) - 1]), 2);
            $target[$blk] = $eT;
            $blkW[$blk] = round($bins ? $edge($bins, $eT) : 0.0, 1);
        }
        $out[$band] = ['extra' => $extra, 'sigma' => $sigma];
        $summary[$band] = ['groups_heard' => (int)($cnt[$band][0] ?? 0), 'groups_silent' => (int)($cnt[$band][1] ?? 0),
            'groups_rqso' => (int)($cnt[$band][2] ?? 0), 'edge_weight' => round($edgeB, 1), 'lapse' => round($lamB, 3),
            'prior' => [$e0, $s0], 'target' => [$eB, $sB], 'sigma_pooled' => $sP, 'target_blocks' => $target, 'edge_weight_blocks' => $blkW,
            'step_mhz' => round($step, 2)];
    }
    return [
        'version' => 1,
        'generated_at' => iso($now),
        'source' => 'Hørte og stille WSPR-grupper og QSO-rapporter fra ringqso (vekt ' . RQSO_CALIB_WEIGHT
            . ') på 50–400 km, siste ' . CALIB_WINDOW_D . ' døgn, mot modellens MUF for timen',
        'model' => 'P(hørt) = γ + (1 − λ − γ)·Φ((MUF + ekstra − f)/σ), γ ' . MUF_GUESS . ', λ fra f under MUF − 1,5 MHz',
        'block_hours' => CALIB_BLOCK_H,
        // bands[bånd] = {"extra": [MHz per soltidsblokk], "sigma": [MHz per soltidsblokk]}
        'bands' => $out,
        'summary' => $summary,
    ];
}
