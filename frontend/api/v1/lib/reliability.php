<?php
/* Circuit reliability: sjansen i prosent for å få gjennomført en QSO på et bånd, mot målet
 * (paths.target), for din stasjon, motstasjonen og modusen. Bare i PHP-API-et.
 *
 * To anslag veies sammen, likt (REL_HISTORY_WEIGHT):
 *
 *  1. Fysisk, som REL i VOACAP: sjansen for at SNR er over kravet for modusen og at frekvensen
 *     er under dagens MUF. Median SNR for din stasjon er SNR fra VOACAP + kalibreringen mot WSPR
 *     + stasjonsjusteringen (station.db, begge retninger). Trinn som grålinje, nordlys/PCA og
 *     spotter har lagt til eller trukket fra ratingen etterpå, teller som ett trinn i SNR
 *     (avstanden mellom grensene) hver. SNR varierer fra dag til dag med σ = REL_SNR_SIGMA_DB,
 *     MUF med σ = REL_MUF_SIGMA i ln(MUF), så P = Φ((SNR − krav)/σ) · Φ(ln(MUF/f)/σ_MUF). På kort
 *     hold (nvis) er MUF-leddet Φ((MUF + ekstra − f)/σ) med ekstra og σ i MHz per bånd (nvis_extra).
 *  2. Historisk: p_open fra apply_confidence, hvor ofte båndet faktisk gikk (minst «svakt») når
 *     prognosen hadde denne ratingen, for avstanden, båndet, ledetiden og Kp, dratt mot det
 *     spottene viser nå. Også den ganges med MUF-leddet, så frekvenser godt over MUF får nær 0 %,
 *     unntatt når spotter eller rapporter nå har hevet ratingen.
 *
 * Sporadisk E bruker bare p_open. Bånd uten SNR fra VOACAP (160 m, 6 m, eller uten tabellene)
 * bruker p_open ganget med MUF-leddet. Kravet for QSO er den nederste grensen for modusen
 * (station.levels[0], «svakt»): FT8 13, CW 22, SSB 37 dB-Hz, eller 15 uten modus.
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/model.php';

const REL_SNR_SIGMA_DB = 8.0;    // SNR fra dag til dag (VOACAP-desilene ligger rundt ±10 dB)
const REL_MUF_SIGMA = 0.12;       // ln(MUF) fra dag til dag (desilene rundt ±15 %)
const REL_HISTORY_WEIGHT = 0.5;   // vekten på p_open mot det fysiske anslaget (til lib/verify.php har lært en)
const REL_MIN = 0.01, REL_MAX = 0.99;   // aldri helt sikkert

function norm_cdf(float $x): float
{
    // Abramowitz og Stegun 7.1.26, feil under 1,5e-7.
    $z = abs($x) / M_SQRT2;
    $t = 1 / (1 + 0.3275911 * $z);
    $erf = 1 - ((((1.061405429 * $t - 1.453152027) * $t + 1.421413741) * $t - 0.284496736) * $t + 0.254829592) * $t * exp(-$z * $z);
    return $x >= 0 ? 0.5 * (1 + $erf) : 0.5 * (1 - $erf);
}

/** Sjansen for at frekvensen $mhz er under dagens MUF når prognosens (median) MUF er $muf. Med $nvisBand
 * (kort hold) er grensen MUF + ekstra for båndet med σ i MHz (nvis_extra i model.php), lært av WSPR og
 * ringqso per soltid ($mx: prognosens "muf_extra" for steget, ellers de faste tallene). */
function rel_muf(float $muf, float $mhz, ?string $nvisBand = null, ?array $mx = null): float
{
    if ($muf <= 0) return 0.0;
    if ($nvisBand !== null) {
        [$extra, $sigma] = nvis_extra($nvisBand, $mx);
        return norm_cdf(($muf + $extra - $mhz) / $sigma);
    }
    return norm_cdf(log($muf / $mhz) / REL_MUF_SIGMA);
}

/** Vekten på p_open (historikken) mot det fysiske anslaget: valgt av lib/verify.php ut fra hvilken
 * vekt som har truffet best (lavest Brier-score), ellers REL_HISTORY_WEIGHT. */
function rel_weight(?array $cal): float
{
    $w = $cal['recal']['rel_weight'] ?? null;
    return is_numeric($w) ? clamp((float)$w, 0.0, 1.0) : REL_HISTORY_WEIGHT;
}

/** Det fysiske anslaget for ett bånd (null for Es og bånd uten SNR fra VOACAP, der bare
 * historikken brukes), og historikken (p_open). $snr er median SNR med kalibrering og stasjon,
 * $r0 ratingen rett etter VOACAP, $r ratingen til slutt. */
function rel_parts(array $c, ?float $snr, int $r0, float $muf, array $levels): array
{
    $r = (int)$c['rating'];
    $hist = ($c['p_open'] ?? ($r > 0 ? 60 : 10)) / 100;
    if ($c['es']) return [$hist, null];
    // Over MUF går det ikke, uansett hva historikken for ratingen sier: MUF-leddet ganges inn i
    // begge anslagene. Unntak for historikken når spotter eller rapporter nå har hevet ratingen
    // ("wspr" > 0): da viser de at stien går likevel, og p_open er allerede dratt mot dem.
    $histMuf = ($c['wspr'] ?? 0) > 0 ? $hist : $hist * $muf;
    if ($snr === null) return [$histMuf, null];
    $gap = ($levels[2] - $levels[0]) / 2;
    $eff = $snr + ($r - $r0) * $gap;
    return [$histMuf, norm_cdf(($eff - $levels[0]) / REL_SNR_SIGMA_DB) * $muf];
}

/** Sjansen (0–1, før etterjusteringen) fra delene over med vekten $w på historikken. */
function rel_mix(array $parts, float $w): float
{
    [$hist, $phys] = $parts;
    return clamp($phys === null ? $hist : $w * $hist + (1 - $w) * $phys, REL_MIN, REL_MAX);
}

/**
 * Legger "rel" (0–100 %) på hvert bånd i paths.target, og "snr" (median SNR i dB-Hz for din
 * stasjon, per bånd med VOACAP-tall) og "snr_required" på stien. Fjerner sporingsdataene fra
 * add_target(..., trace: true). Med $cal brukes vekten og etterjusteringen som er lært av
 * hvor ofte prosentene har slått til (lib/verify.php); $cls er avstandsklassen for målet.
 */
function apply_reliability(array $hours, ?array $station, ?array $cal = null, ?string $cls = null): array
{
    $levels = $station['levels'] ?? SNR_LEVELS;
    $db = $station ? (float)$station['db'] : 0.0;
    $w = rel_weight($cal);
    $t0 = $hours ? parse_time($hours[0]['time']) : 0.0;
    foreach ($hours as $i => $h) {
        if (!isset($h['paths']['target'])) continue;
        $ahead = (parse_time($h['time']) - $t0) / 3600;
        $pd = $h['paths']['target'];
        $tr = $pd['trace'] ?? null;
        unset($pd['trace']);
        $snrOut = [];
        foreach (BANDS as $b) {
            $name = $b['name'];
            $c = $pd['bands'][$name];
            $r = (int)$c['rating'];
            if ($tr !== null && isset($tr['snr'][$name])) {
                $snr = (float)$tr['snr'][$name] + (float)($tr['offs'][$name] ?? 0.0) + (float)($tr['db'][$name] ?? $db);
                $snrOut[$name] = round($snr, 1);
            } else {
                $snr = null;
            }
            $parts = rel_parts($c, $snr, (int)($tr['r0'][$name] ?? $r), rel_muf((float)$pd['muf'], $b['mhz'], $cls === 'nvis' ? $name : null, $pd['muf_extra'] ?? null), $levels);
            $rel = (int)round(100 * rel_mix($parts, $w));
            $c['rel'] = $cls === null ? $rel : recal_pct($cal, 'rel', $cls, $ahead, $rel, $name);
            $pd['bands'][$name] = $c;
        }
        if ($snrOut) $pd['snr'] = $snrOut;
        $pd['snr_required'] = $levels[0];
        $hours[$i]['paths']['target'] = $pd;
    }
    return $hours;
}
