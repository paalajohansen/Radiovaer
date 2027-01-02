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
 *  3. Bakkebølgen (mål under 500 km, apply_groundwave i model.php): P_gw = Φ((SNR_gw − krav)/GW_SIGMA_DB), og
 *     sporadisk E (es_p) på bånd som ikke bare går via Es: sjansen for QSO er
 *     1 − (1 − P_ionosfære)(1 − P_gw)(1 − P_Es), siden én av veiene holder.
 *
 * MUF-leddet jevnes ut over ± en halvtime (rel_muf_smooth), siden tidspunktet båndet lukker ved
 * solnedgang er usikkert. Sporadisk E bruker bare p_open. Bånd uten SNR fra VOACAP (160 m, 6 m,
 * eller uten tabellene) har som fysisk anslag MUF-leddet ganger LUF-leddet Φ(ln(f/LUF)/σ_LUF),
 * σ_LUF = REL_LUF_SIGMA, og veies med p_open ganget med MUF-leddet som de andre. Kravet for QSO er den nederste grensen for modusen
 * (station.levels[0], «svakt»): FT8 13, CW 22, SSB 37 dB-Hz, eller 15 uten modus.
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/model.php';

const REL_SNR_SIGMA_DB = 8.0;    // SNR fra dag til dag (VOACAP-desilene ligger rundt ±10 dB)
const REL_MUF_SIGMA = 0.12;       // ln(MUF) fra dag til dag (desilene rundt ±15 %)
const REL_HISTORY_WEIGHT = 0.5;   // vekten på p_open mot det fysiske anslaget (til lib/verify.php har lært en)
const REL_MIN = 0.01, REL_MAX = 0.99;   // aldri helt sikkert
const REL_LUF_SIGMA = 0.15;       // ln(LUF): dempningen i D-laget varierer mer enn MUF
const REL_MUF_SMOOTH_MIN = 30.0;  // når båndet lukker ved solnedgang, er usikkert med om lag en halvtime
// Ekstra dempning (nordlys, PCA, flare; apply_absorption i model.php): tapet i dB trekkes fra SNR. For bånd uten
// SNR fra VOACAP (160 m, 6 m) stenger tapet båndet rundt der ratingen faller til «Stengt» (absorption_rating:
// 3, 6 og 10 dB for ett, to og tre trinn), med usikkerheten REL_ABS_SIGMA_DB.
const REL_VOACAP_MIN_MHZ = 2.0;   // under dette (160 m) er SNR forlenget fra 80 og 60 m, ikke regnet av VOACAP
const REL_ABS_STEPS_DB = [3.0, 6.0, 10.0], REL_ABS_SIGMA_DB = 2.0;

/** Tap ($loss dB) og trinn ($drop) fra dempningen for båndet i sporingen, eller [0, 0]. */
function rel_abs(?array $tr, string $name): array
{
    $a = $tr['abs'][$name] ?? null;
    return $a ? [(float)$a[0], (int)$a[1]] : [0.0, 0];
}

/** Sjansen for at dempningen $loss dB ikke stenger et bånd uten SNR fra VOACAP som hadde ratingen $rPre før. */
function rel_abs_open(float $loss, int $rPre): float
{
    if ($loss <= 0 || $rPre <= 0) return 1.0;
    return norm_cdf((REL_ABS_STEPS_DB[min($rPre, 3) - 1] - $loss) / REL_ABS_SIGMA_DB);
}
/** Etterjusteringen av rel (verify.php) er lært av om båndet gikk et sted i avstandsklassen, ikke mot
 * akkurat målet, og er derfor en øvre grense: "cap" lar den bare trekke ned, "none" bruker den ikke.
 * lib/tune.php velger mot ringqso-rapportene. Den gamle måten ("full", som også kunne løfte) er tatt
 * bort: valgt av selvjusteringen 27. des. ga den 6 m med MUF 2,5 MHz 85 % (fra 1 %) på alle bånd og
 * steder, fordi rapportene som avgjorde, nesten bare er fra noen få bånd. En lagret "full" leses som "cap". */
const REL_RECAL_MODE = 'cap';

/**
 * Parametrene i sjansen for QSO som lib/tune.php lærer mot QSO-rapportene fra ringqso (calibration.json
 * "tune" → "params"): snr_sigma (dB), muf_sigma (ln MUF), recal (cap/none) og eventuelt rel_weight.
 * forecast_run setter dem fra kalibreringen; med $set = [] gjelder standardverdiene over igjen.
 */
function rel_tune(array|object|null $set = null): array
{
    static $p = null;
    if (is_object($set)) $set = (array)$set;   // tom "params" kommer som {} fra JSON
    $def = ['snr_sigma' => REL_SNR_SIGMA_DB, 'muf_sigma' => REL_MUF_SIGMA, 'recal' => REL_RECAL_MODE];
    if ($set !== null) {
        $p = $def;
        foreach (['snr_sigma' => [3.0, 20.0], 'muf_sigma' => [0.03, 0.4]] as $k => [$lo, $hi]) {
            if (isset($set[$k]) && is_numeric($set[$k])) $p[$k] = clamp((float)$set[$k], $lo, $hi);
        }
        if (($set['recal'] ?? null) === 'none') $p['recal'] = 'none';
        if (isset($set['rel_weight']) && is_numeric($set['rel_weight'])) $p['rel_weight'] = clamp((float)$set['rel_weight'], 0.0, 1.0);
    }
    return $p ?? $def;
}

/** Etterjusteringen av rel (recal_pct) slik rel_tune()['recal'] sier: "cap" bare ned, "none" ikke i det hele tatt. */
function rel_recal(?array $cal, string $cls, float $ahead, int $x, ?string $band): int
{
    $mode = rel_tune()['recal'];
    if ($mode === 'none') return $x;
    $y = recal_pct($cal, 'rel', $cls, $ahead, $x, $band);
    return min($x, $y);
}

// norm_cdf() er i model.php (bakkebølgen bruker den også).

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
    return norm_cdf(log($muf / $mhz) / rel_tune()['muf_sigma']);
}

/** Sjansen for at $mhz er over dagens LUF (dempningen i D-laget) når prognosens LUF er $luf. */
function rel_luf(float $luf, float $mhz): float
{
    return $luf <= 0 ? 1.0 : norm_cdf(log($mhz / $luf) / REL_LUF_SIGMA);
}

/**
 * MUF-leddet for steg $i, jevnet ut over ± REL_MUF_SMOOTH_MIN (vekt 1/4, 1/2, 1/4), med MUF lineært
 * mellom stegene. Akkurat når MUF faller under båndet ved solnedgang, vet vi ikke bedre enn på en
 * halvtime, og uten utjevningen kunne sjansen falle fra over 90 % til under 10 % på én halvtime.
 */
function rel_muf_smooth(array $hours, int $i, float $mhz, ?string $nvisBand): float
{
    $pd = $hours[$i]['paths']['target'];
    $at = function (int $dir) use ($hours, $i, $pd): float {
        $j = $i + $dir;
        if (!isset($hours[$j]['paths']['target']['muf'])) return (float)$pd['muf'];
        $dt = abs(parse_time($hours[$j]['time']) - parse_time($hours[$i]['time'])) / 60;
        $f = $dt > 0 ? min(1.0, REL_MUF_SMOOTH_MIN / $dt) : 0.0;
        return (1 - $f) * (float)$pd['muf'] + $f * (float)$hours[$j]['paths']['target']['muf'];
    };
    $mx = $pd['muf_extra'] ?? null;
    return 0.25 * rel_muf($at(-1), $mhz, $nvisBand, $mx) + 0.5 * rel_muf((float)$pd['muf'], $mhz, $nvisBand, $mx)
        + 0.25 * rel_muf($at(1), $mhz, $nvisBand, $mx);
}

/** Vekten på p_open (historikken) mot det fysiske anslaget: lært mot ringqso-rapportene (lib/tune.php)
 * når det er nok av dem, ellers valgt av lib/verify.php ut fra hvilken vekt som har truffet best mot
 * WSPR (lavest Brier-score), ellers REL_HISTORY_WEIGHT. */
function rel_weight(?array $cal): float
{
    $t = rel_tune();
    if (isset($t['rel_weight'])) return $t['rel_weight'];
    $w = $cal['recal']['rel_weight'] ?? null;
    return is_numeric($w) ? clamp((float)$w, 0.0, 1.0) : REL_HISTORY_WEIGHT;
}

/** Det fysiske anslaget for ett bånd (null for Es, der bare historikken brukes), og historikken
 * (p_open). $snr er median SNR med kalibrering og stasjon, $r0 ratingen rett etter VOACAP, $r
 * ratingen til slutt. Uten SNR fra VOACAP (160 m, 6 m) er det fysiske anslaget MUF-leddet ganger
 * LUF-leddet $luf (rel_luf) når det er gitt, ellers null. Da følger prosenten ikke bare ratingen,
 * som hopper ett trinn når LUF passerer båndet. */
function rel_parts(array $c, ?float $snr, float $r0, float $muf, array $levels, ?float $luf = null): array
{
    $r = (int)$c['rating'];
    $hist = ($c['p_open'] ?? ($r > 0 ? 60 : 10)) / 100;
    if ($c['es']) return [$hist, null];
    // Over MUF går det ikke, uansett hva historikken for ratingen sier: MUF-leddet ganges inn i
    // begge anslagene. Mot et mål har apply_reliability allerede løftet MUF-leddet gradvis med det
    // spottene viser ("spot_q", se rel_spot_q), så da ganges begge med det. Uten (verify.php,
    // ringqso.php): unntak for historikken når spotter eller rapporter har hevet ratingen ("wspr" > 0).
    $soft = array_key_exists('spot_q', $c);
    $histMufOf = fn(float $h) => (!$soft && ($c['wspr'] ?? 0) > 0) ? $h : $h * $muf;
    if ($snr === null) return [$histMufOf($hist), $luf === null ? null : $muf * $luf, $hist];
    $gap = ($levels[2] - $levels[0]) / 2;
    $eff = $snr + ($r - $r0) * $gap;
    // Mot et mål med målt SNR fra spottene ("spot_snr", for din stasjon): SNR dras mot den med samme
    // vekt som MUF-leddet (spot_q), i stedet for at spottene bare flytter ett trinn.
    if ($soft && isset($c['spot_snr']) && $c['spot_q'] > 0) {
        $eff = $snr + ($r - (int)($c['wspr'] ?? 0) - $r0) * $gap;
        $eff += $c['spot_q'] * ((float)$c['spot_snr'] - $eff);
    }
    $sig = rel_tune()['snr_sigma'];
    // Historikken for ratingene SNR kan gi (p_open_r fra apply_confidence), veid med hvor sannsynlig hver
    // rating er når SNR varierer med σ: ellers hopper prosenten når SNR krysser en grense og ratingen
    // skifter (for eksempel 91 % ved 1400 km og 30 % ved 1600 km). Høyere rating gir aldri lavere
    // historikk. Ikke når spotter eller rapporter har flyttet ratingen: da gjelder p_open, som er dratt mot dem.
    if (isset($c['p_open_r']) && empty($c['wspr']) && empty($c['rqso'])) {
        $po = []; $m = 0.0;
        foreach ($c['p_open_r'] as $k => $v) { $m = max($m, (float)$v); $po[$k] = $m / 100; }
        $ge = array_map(fn($l) => norm_cdf(($eff - $l) / $sig), $levels);   // P(rating ≥ 1, 2, 3)
        $pk = [1 - $ge[0], $ge[0] - $ge[1], $ge[1] - $ge[2], $ge[2]];
        $hist = 0.0;
        foreach ($pk as $k => $q) $hist += max(0.0, $q) * $po[$k];
    }
    $snrF = norm_cdf(($eff - $levels[0]) / $sig);
    // Historikken (p_open) er hvor ofte båndet gikk for WSPR, uten modus. For en modus som krever mer
    // signal (CW, SSB) ganges den med hvor mye mindre sannsynlig det er å nå kravet for modusen enn
    // kravet uten modus (SNR_LEVELS[0]), så SSB ikke får 99 % fra historikken når SNR er for svak.
    $snrRef = norm_cdf(($eff - SNR_LEVELS[0]) / $sig);
    if ($levels[0] > SNR_LEVELS[0] && $snrRef > 0) $hist *= min(1.0, $snrF / $snrRef);
    return [$histMufOf($hist), $snrF * $muf, $hist, $eff];
}

/**
 * Hvor sterkt spottene mellom stedet og målet viser at båndet går under MUF, 0–1, for et steg $ahead
 * timer etter spottene: 1 − exp(−st/krav) for de vektede parene (target_spots), og så avtagende med
 * WSPR_TAU_H. Spotter som er for svake for modusen teller også: de viser at frekvensen er under MUF,
 * selv om SNR-leddet sier at signalet er svakt. Gradvis, så sjansen ikke hopper mellom nabomål der
 * parene akkurat når eller ikke når grensen for «åpen», eller når løftet i ratingen tar slutt.
 */
function rel_spot_q(?array $o, float $km, float $ahead): float
{
    if (!$o || empty($o['st']) || (($o['obs'] ?? null) === 0 && empty($o['open']))) return 0.0;
    $min = $km > 0 ? target_spot_open_min($km) : WSPR_OPEN_MIN;
    return (1 - exp(-(float)$o['st'] / $min)) * exp(-max(0.0, $ahead) / WSPR_TAU_H);
}

/** Sjansen (0–1, før etterjusteringen) fra delene over med vekten $w på historikken. */
function rel_mix(array $parts, float $w): float
{
    [$hist, $phys] = $parts;
    return clamp($phys === null ? $hist : $w * $hist + (1 - $w) * $phys, REL_MIN, REL_MAX);
}

/** 0–1 som hel prosent, til forklaringen. */
function rel_pct(float $x): int
{
    return (int)round(100 * clamp($x, 0.0, 1.0));
}

/** Tall med desimalkomma, til teksten. */
function rel_num(float $x, int $dec = 1): string
{
    return str_replace('.', ',', (string)round($x, $dec));
}

/**
 * Hva sjansen for QSO bygger på, for ett bånd: "rel_basis" i paths.target. "main" er det som
 * avgjorde prosenten mest, i denne rekkefølgen:
 *   es      båndet går bare via sporadisk E, så sjansen er Es-sjansen
 *   report  QSO-rapporter fra ringqso.no siste halvtime har hevet eller senket ratingen
 *   spots   spotter (WSPR, PSKReporter, RBN, DX-cluster) mellom dere nå har hevet eller senket den
 *   groundwave  bakkebølgen bærer (under 500 km) der ionosfæren ikke gjør det (rel_groundwave)
 *   muf     frekvensen er trolig over MUF (under 50 % sjanse for at den er under)
 *   snr     signalet er trolig for svakt for modusen (under 50 % sjanse for å nå kravet)
 *   history MUF holder, uten SNR fra VOACAP: hvor ofte båndet har gått ved samme prognose
 *   model   MUF og SNR holder: blandingen av historikken og det fysiske anslaget
 * Delene er i prosent: "muf" (frekvensen under MUF), "snr" (SNR over kravet, null uten VOACAP),
 * "history" (p_open før MUF-leddet), "w_history" (vekten på historikken) og "muf_exempt" (true
 * når spotter eller rapporter gjorde at historikken ikke ble ganget med MUF-leddet). "text" er en
 * ferdig setning på norsk. $parts er svaret fra rel_parts; prosenten selv kan i tillegg være
 * etterjustert (recal_pct).
 */
function rel_basis(array $c, array $parts, ?float $snr, int $r0, float $mf, array $levels, float $w, float $muf, float $mhz,
                   ?float $lufF = null, ?float $luf = null): array
{
    $r = (int)$c['rating'];
    $hist = $parts[2] ?? ($c['p_open'] ?? ($r > 0 ? 60 : 10)) / 100;
    [$histPart, $phys] = $parts;
    $snrF = null;
    $eff = null;
    if ($snr !== null && !$c['es']) {
        $eff = $parts[3] ?? $snr + ($r - $r0) * ($levels[2] - $levels[0]) / 2;
        $snrF = norm_cdf(($eff - $levels[0]) / rel_tune()['snr_sigma']);
    }
    $exempt = !$c['es'] && $histPart > $hist * $mf + 1e-9;
    $rq = (int)($c['rqso'] ?? 0);
    $sp = (int)($c['wspr'] ?? 0);
    $mufTxt = 'MUF ' . rel_num($muf) . ' MHz';
    if ($c['es']) {
        $main = 'es';
        $text = 'Båndet går bare via sporadisk E' . (isset($c['es_p']) ? ' (sjanse for Es ' . (int)$c['es_p'] . ' %)' : '') . ', så prosenten er sjansen for Es.';
    } elseif ($rq !== 0) {
        $main = 'report';
        $text = $rq > 0 ? 'QSO-rapporter fra ringqso.no siste halvtime viser at båndet går' . ($exempt ? ", selv om $mufTxt er under frekvensen" : '') . '.'
            : 'QSO-rapporter fra ringqso.no siste halvtime viser at båndet er dårligere enn ventet.';
    } elseif ($sp !== 0) {
        $main = 'spots';
        $text = $sp > 0 ? 'Spotter mellom dere siste time viser at båndet går' . ($exempt ? ", selv om $mufTxt er under frekvensen" : '') . '.'
            : 'Spotter siste time viser at båndet er dårligere enn ventet.';
    } elseif ($mf < 0.5) {
        $main = 'muf';
        $text = rel_num($mhz) . " MHz er trolig over $mufTxt (" . rel_pct($mf) . ' % sjanse for at den er under).';
    } elseif ($snrF === null && $lufF !== null && $lufF < 0.5) {
        $main = 'luf';
        $text = rel_num($mhz) . ' MHz er trolig under LUF ' . rel_num((float)$luf) . ' MHz, så dempningen i D-laget tar signalet ('
            . rel_pct($lufF) . ' % sjanse for at den er over).';
    } elseif ($snrF !== null && $snrF < 0.5) {
        $main = 'snr';
        $text = 'Signalet er trolig for svakt: ventet SNR ' . rel_num($eff, 0) . ' dB-Hz mot krav ' . rel_num((float)$levels[0], 0) . ' for modusen.';
    } elseif ($snrF === null) {
        $main = 'history';
        $text = "Under $mufTxt. Prosenten er hvor ofte båndet har gått ved samme prognose (" . rel_pct($hist) . ' %)'
            . ($lufF !== null ? ', sammen med sjansen for at frekvensen er over LUF ' . rel_num((float)$luf) . ' MHz (' . rel_pct($lufF) . ' %)' : '') . '.';
    } else {
        $main = 'model';
        $text = "Under $mufTxt og ventet SNR " . rel_num($eff, 0) . ' dB-Hz mot krav ' . rel_num((float)$levels[0], 0) . ', sammen med hvor ofte båndet har gått ved samme prognose (' . rel_pct($hist) . ' %).';
    }
    $adjust = [];
    if ($rq !== 0) $adjust['report'] = $rq;
    if ($sp !== 0) $adjust['spots'] = $sp;
    if ($r !== $r0 && $r - $r0 !== $rq + $sp) $adjust['other'] = $r - $r0 - $rq - $sp;
    return ['main' => $main, 'text' => $text,
        'muf' => $c['es'] ? null : rel_pct($mf), 'snr' => $snrF === null ? null : rel_pct($snrF),
        'luf' => ($c['es'] || $snrF !== null || $lufF === null) ? null : rel_pct($lufF),
        'history' => rel_pct($hist), 'w_history' => $phys === null ? 1.0 : round($w, 2), 'muf_exempt' => $exempt,
        'adjust' => $adjust ?: new \stdClass()];
}

/** Navnene på bakken i forklaringen (GW_GROUNDS i model.php). */
const REL_GROUND_NAMES = ['sea' => 'sjø', 'land' => 'land', 'dry' => 'tørr mark'];

/**
 * Bakkebølgen i forklaringen av sjansen for QSO: "groundwave" (prosent sjanse for at bakkebølgen alene når
 * kravet), "groundwave_snr" (dB-Hz for din stasjon) og "sky" (sjansen via ionosfæren alene). Bærer
 * bakkebølgen når ionosfæren ikke gjør det (minst 50 % mot under 50 %), er "main" "groundwave".
 */
function rel_groundwave(array $basis, float $snr, float $pgw, int $relSky, array $levels, string $ground): array
{
    $basis['groundwave'] = rel_pct($pgw);
    $basis['groundwave_snr'] = round($snr, 1);
    $basis['sky'] = $relSky;
    if ($pgw >= 0.5 && $relSky < 50 && !in_array($basis['main'], ['report', 'spots'], true)) {
        $basis['main'] = 'groundwave';
        $basis['text'] = 'Bakkebølgen bærer på denne avstanden over ' . (REL_GROUND_NAMES[$ground] ?? $ground) . ': ventet SNR '
            . rel_num($snr, 0) . ' dB-Hz mot krav ' . rel_num((float)$levels[0], 0) . ' for modusen (' . rel_pct($pgw)
            . ' % sjanse), uavhengig av ionosfæren. Via ionosfæren alene ' . $relSky . ' %.';
    } elseif ($pgw >= 0.05 && $relSky < 95) {
        $basis['text'] .= ' Bakkebølgen gir i tillegg ' . rel_pct($pgw) . ' % sjanse (SNR ' . rel_num($snr, 0) . ' dB-Hz).';
    }
    return $basis;
}

/**
 * Legger "rel" (0–100 %) og "rel_basis" (hva prosenten bygger på, se rel_basis) på hvert bånd i paths.target, og "snr" (median SNR i dB-Hz for din
 * stasjon, per bånd med VOACAP-tall) og "snr_required" på stien. Fjerner sporingsdataene fra
 * add_target(..., trace: true). Med $cal brukes vekten og etterjusteringen som er lært av
 * hvor ofte prosentene har slått til (lib/verify.php); $cls er avstandsklassen for målet.
 */
function apply_reliability(array $hours, ?array $station, ?array $cal = null, ?string $cls = null, ?array $spotObs = null,
                           ?float $spotTime = null, float $km = 0.0): array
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
            // Dempningen i D-laget (nordlys, PCA, flare) trekkes fra SNR som dB, ikke som trinn i ratingen: ellers
            // fikk 80 m «Stengt» 95 % sjanse fordi tre trinn er færre dB enn tapet, og 160 m «Godt» 1 %.
            [$loss, $drop] = rel_abs($tr, $name);
            if ($tr !== null && isset($tr['snr'][$name])) {
                $snr = (float)$tr['snr'][$name] + (float)($tr['offs'][$name] ?? 0.0) + (float)($tr['db'][$name] ?? $db) - $loss;
                $snrOut[$name] = round($snr, 1);
            } else {
                $snr = null;
            }
            $r0 = (int)($tr['r0'][$name] ?? $r) - $drop;
            // Grålinja løfter ett trinn, men ikke over «Meget godt»: da teller løftet likevel i SNR, så en
            // modus som alt var på toppen (FT8) ikke får lavere sjanse enn en som fikk trinnet (CW).
            $glStep = in_array($name, $tr['gl'] ?? [], true) ? 1 : 0;
            if ($r0 === 3 && $glStep) $r0 = 2;
            // I SNR teller grålinja med vekten (trace.glw, 0–1, jevn i solhøyden i begge ender) i stedet for hele
            // trinnet, så sjansen ikke hopper fra 93 til 16 % der målenden passerer +3° ved soloppgang.
            $r0s = $r0 + $glStep - (float)($tr['glw'][$name] ?? 0.0);
            $mf = rel_muf_smooth($hours, $i, $b['mhz'], $cls === 'nvis' ? $name : null);
            // Uten SNR: LUF før dempningen, og så sjansen for at tapet ikke stenger båndet (rel_abs_open), i stedet
            // for LUF etter dempningen, som er der tapet bare er 3 dB (ett trinn).
            $lufF = $snr === null && isset($pd['luf'])
                ? rel_luf((float)($tr['luf0'] ?? $pd['luf']), $b['mhz']) * rel_abs_open($loss, $r + $drop) : null;
            $gwSnr = $pd['groundwave']['snr'][$name] ?? null;
            $pgw = $gwSnr === null ? 0.0 : norm_cdf(((float)$gwSnr - $levels[0]) / GW_SIGMA_DB);
            // Spotter mot målet løfter MUF-leddet gradvis (rel_spot_q), i stedet for å slå det av. På kort
            // hold, der bakkebølgen alene kan forklare spottene (P_gw), sier de tilsvarende mindre om
            // ionosfæren: ellers fikk 40 m på 30 km 99 % via ionosfæren med MUF 3,5 MHz.
            // 160 m har SNR forlenget fra 80 og 60 m (voacap_path), men LUF fra dagslyset (før den ekstra dempningen,
            // som alt er trukket fra SNR) gjelder også: ellers fikk 160 m 92 % i dagslys der ratingen er «Stengt».
            $lufDay = $tr['luf_day'] ?? null;
            $lufSky = ($snr !== null && $b['mhz'] < REL_VOACAP_MIN_MHZ && $lufDay !== null)
                ? rel_luf((float)$lufDay, $b['mhz']) : null;
            $mfEff = $lufSky === null ? $mf : $mf * $lufSky;
            if ($spotObs !== null) {
                $q = $spotTime === null ? 0.0 : rel_spot_q($spotObs[$name] ?? null, $km, (parse_time($h['time']) - $spotTime) / 3600);
                $q *= 1 - $pgw;
                $c['spot_q'] = $q;
                $sso = $spotObs[$name]['snr'] ?? null;
                if ($sso !== null && $snr !== null) $c['spot_snr'] = (float)$sso + (float)($tr['db'][$name] ?? $db);
                $mfEff = $mfEff + (1 - $mfEff) * $q;
            }
            // Bakkebølgen (apply_groundwave i model.php) er en egen vei, uavhengig av ionosfæren: sjansen via
            // ionosfæren regnes med ratingen før bakkebølgen hevet den, og så er QSO mulig om én av dem bærer.
            $lift = (int)($tr['gw'][$name] ?? 0);
            $cs = $c;
            if ($lift > 0) {
                $cs['rating'] = max(0, $r - $lift);
                unset($cs['gw']);
                $cs['p_open'] = $c['p_open_r'][$cs['rating']] ?? ($cs['rating'] > 0 ? 60 : 10);
            }
            // Det samme for sporadisk E (trace.es fra apply_es): sjansen via F2 med ratingen før Es-løftet, og
            // Es-sjansen (es_p) som egen vei under. Ellers ble sjansen p_open for Es-ratingen, som hoppet fra
            // 77 til 5 % mellom 2200 og 2500 km der Es-løftet tar slutt.
            $esLift = (int)($tr['es'][$name] ?? 0);
            if (!empty($cs['es']) && $esLift > 0 && isset($c['es_p'])) {
                $cs['rating'] = max(0, (int)$cs['rating'] - $esLift);
                $cs['es'] = false;
                $cs['p_open'] = $c['p_open_r'][$cs['rating']] ?? ($cs['rating'] > 0 ? 60 : 10);
            }
            $parts = rel_parts($cs, $snr, $r0s, $mfEff, $levels, $lufF);
            $rel = (int)round(100 * rel_mix($parts, $w));
            $relSky = $cls === null ? $rel : rel_recal($cal, $cls, $ahead, $rel, $name);
            // Sporadisk E er også en egen vei når båndet går via F2 eller ikke er hevet av Es (for den modusen):
            // ellers kunne FT8, som når opp via F2 og derfor ikke får Es-løftet, få lavere sjanse enn CW, som får det.
            $pes = (empty($cs['es']) && !empty($c['es_p'])) ? (float)$c['es_p'] / 100 : 0.0;
            $withGw = fn(int $x): int => ($gwSnr === null && $pes <= 0) ? $x
                : (int)round(100 * clamp(1 - (1 - $x / 100) * (1 - $pgw) * (1 - $pes), REL_MIN, REL_MAX));
            $c['rel'] = $withGw($relSky);
            $rel = $withGw($rel);
            $c['rel_basis'] = rel_basis($cs, $parts, $snr, $r0, $mf, $levels, $w, (float)$pd['muf'], (float)$b['mhz'], $lufF, isset($pd['luf']) ? (float)$pd['luf'] : null);
            if ($lufSky !== null) {
                $c['rel_basis']['luf'] = rel_pct($lufSky);
                if ($lufSky < 0.5 && in_array($c['rel_basis']['main'], ['model', 'history'], true)) {
                    $c['rel_basis']['main'] = 'luf';
                    $c['rel_basis']['text'] = rel_num((float)$b['mhz']) . ' MHz er trolig under LUF ' . rel_num((float)$lufDay)
                        . ' MHz, så dempningen i D-laget tar signalet (' . rel_pct($lufSky) . ' % sjanse for at den er over).';
                }
            }
            if ($gwSnr !== null) $c['rel_basis'] = rel_groundwave($c['rel_basis'], (float)$gwSnr, $pgw, $relSky, $levels, $pd['groundwave']['ground'] ?? GW_GROUND_DEFAULT);
            if ($pes > 0) {
                // Sjansen via F2 alene står i "sky" (rimelighetssjekken bruker den over MUF), Es-sjansen i "es".
                $c['rel_basis']['sky'] = $relSky;
                $c['rel_basis']['es'] = (int)$c['es_p'];
                if ($pes >= 0.5 && $relSky < 50 && !in_array($c['rel_basis']['main'], ['report', 'spots', 'groundwave'], true)) {
                    $c['rel_basis']['main'] = 'es';
                    $c['rel_basis']['text'] = 'Båndet går trolig via sporadisk E (sjanse for Es ' . (int)$c['es_p'] . ' %). Via F2 alene ' . $relSky . ' %.';
                } elseif ($pes >= 0.1 && $relSky < 95) {
                    $c['rel_basis']['text'] .= ' Sporadisk E gir i tillegg ' . (int)$c['es_p'] . ' % sjanse.';
                }
            }
            // Før etterjusteringen, så det synes hvor mye den flyttet prosenten (rimelighetssjekken bruker det).
            $c['rel_basis']['rel_model'] = $rel;
            if (isset($c['spot_q']) && $c['spot_q'] > 0.005) $c['rel_basis']['spot_q'] = round($c['spot_q'], 2);
            unset($c['p_open_r'], $c['spot_q'], $c['spot_snr']);
            $pd['bands'][$name] = $c;
        }
        if ($snrOut) $pd['snr'] = $snrOut;
        $pd['snr_required'] = $levels[0];
        $hours[$i]['paths']['target'] = $pd;
    }
    return $hours;
}
