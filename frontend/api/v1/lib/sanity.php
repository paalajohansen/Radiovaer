<?php
/* Rimelighetssjekken: leter hver time etter tall i prognosen som ikke henger sammen, og legger
 * funnene i data/sanity.json. De vises på driftssiden (treffsikkerhet.html#rimelig) og i
 * api/v1/health.php. Ingen varsler: bare oversikten.
 *
 * Sjekken regner prognosen mot mål (forecast_run, slik forecast.php og ringqso får den) fra noen
 * faste steder (SANITY_HOMES), i fire retninger og på en rekke avstander (SANITY_KM), for FT8, CW
 * og SSB, de neste SANITY_HOURS timene, med de samme ferske spottene, ionosondene og rapportene
 * som API-et bruker. Så ser den etter (SANITY_RULES):
 *
 *  - over_muf:  høy sjanse for QSO (rel) eller rating minst «Godt» på et bånd langt over MUF på stien,
 *               uten at det er sporadisk E. Med bakkebølge (under 500 km) gjelder det sjansen via ionosfæren alene.
 *  - jump_km:   stort sprang i sjansen mellom to nabomål i samme retning (for eksempel 400 og 420 km).
 *               Rundt 400, 2500 og 4000 km er tallene blandet (target.blend), så der skal det ikke skje.
 *               Sprang der MUF eller LUF selv endrer seg mye (grålinja), eller bakkebølgen faller bort, teller ikke
 *               (sanity_iono_explained).
 *  - mode:      FT8 får lavere sjanse enn CW eller SSB på samme sti og tid (FT8 krever minst signal).
 *  - jump_time: stort sprang i sjansen fra en halvtime til den neste.
 *  - rating:    ratingen og sjansen spriker («Godt» med nesten 0 %, «Stengt» med høy sjanse).
 *  - range:     prosenter utenfor 0–100, eller p (riktig rating) større enn p_open (åpent) for et åpent bånd.
 *  - muf_low:   som over_muf, men spotter på omtrent samme strekning viser at båndet går (spot_q minst
 *               SANITY_SPOT_PROOF, og spottene bærer minst SANITY_SPOT_SHARE av sjansen via ionosfæren):
 *               da er det MUF i modellen som er for lav, ikke sjansen (bare advarsel).
 *  - muf_split: nær en klassegrense gir de to klassene MUF som skiller seg med mer enn en faktor 1,5
 *               (bånd "-"): da blir blandingen et kompromiss mellom to modeller som er uenige.
 *
 * Hvert funn har grunnlaget for tallet ("basis": modell, spotter, ringqso-rapport, sporadisk E) og
 * forecast.php-spørringen som gir det samme svaret, så det kan sjekkes for hånd, og årsaken
 * ("cause", sanity_cause): hva i utregningen som ga tallet (etterjusteringen, historikken for ratingen,
 * spotter, MUF-, SNR- eller LUF-leddet). Da ser en med én gang om det er en regnefeil i koden.
 *
 * Ett sted og to av retningene per time (rundgang over 8 timer, sanity_slot_for), så hver kjøring
 * rekker å bli ferdig; sanity.json har de siste funnene fra hvert sted og retningspar (sanity_write). Med RADIOVAER_SANITY_ALL=1 sjekkes alle.
 *
 * Kjøres av timesjobben (backend/radiovaer/serverjobb.py) etter lese-API-et:
 *
 *   php api/v1/lib/sanity.php <data-mappen>
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/forecast_run.php';

/** Faste steder sjekken regner fra: [navn, lat, lon]. Ingen brukere, bare referansepunkter. */
const SANITY_HOMES = [['Trondheim', 63.43, 10.40], ['Oslo', 59.91, 10.75], ['Bergen', 60.39, 5.32], ['Tromsø', 69.65, 18.96]];
const SANITY_AZ = [0, 90, 180, 270];
/** Avstandene (km) mot målene. Tett rundt 400 km, der regnemåten skifter fra nær til Europa. */
const SANITY_KM = [30, 60, 100, 150, 200, 250, 300, 350, 380, 400, 420, 450, 500, 550, 650, 700, 800, 900, 1000, 1100, 1250, 1400,
    1600, 1800, 2000, 2200, 2500, 2700, 2800, 3000, 3300, 3600, 4000, 4500, 5000, 6000, 7000];
const SANITY_MODES = ['ft8', 'cw', 'ssb'];
const SANITY_HOURS = 6;            // timer framover, i halvtimessteg
const SANITY_STEP_MIN = 30;
const SANITY_TIME_LIMIT_S = 300;   // stopper (og sier fra) heller enn å holde timesjobben

// Grensene for når noe regnes som urimelig.
const SANITY_MUF_FACTOR = 0.05;    // MUF-leddet (rel_muf): under 5 % = langt over MUF
const SANITY_MUF_REL = 30;         // … og likevel minst 30 % sjanse
const SANITY_JUMP_KM = [60, 1.15];  // nabomål: høyst 60 km eller 15 % lengre (lenger unna kan antall hopp skifte)
const SANITY_GW_CHANGE_DB = 6.0;   // så mye endrer bakkebølgen seg (dB) før et sprang mellom nabomål er forklart
const SANITY_JUMP_KM_PP = 50;      // prosentpoeng mellom nabomål (skipsonen kan gi ekte sprang på 30–40)
const SANITY_MUF_SPLIT = 1.5;      // klassene i en blanding er uenige om MUF med mer enn en faktor 1,5
const SANITY_IONO_CHANGE = 0.15;   // MUF eller LUF ±15 % mellom nabomål: spranget har en forklaring
const SANITY_JUMP_TIME_PP = 70;    // prosentpoeng fra én halvtime til neste (solnedgang lukker raskt)
const SANITY_MODE_PP = 10;         // FT8 lavere enn CW/SSB med mer enn dette
const SANITY_RATING_LOW = 10;      // «Godt» eller bedre med under 10 %
const SANITY_RATING_HIGH = 60;     // «Stengt» med minst 60 %
const SANITY_ERROR_PP = 60;        // fra 60 (prosent eller prosentpoeng) er funnet en feil, ellers en advarsel
const SANITY_SPOT_PROOF = 0.5;     // spot_q: spottene viser at båndet går, så MUF i modellen er for lav …
const SANITY_SPOT_SHARE = 0.75;    // … når spot_q også er minst tre firedeler av sjansen via ionosfæren (sky)
const SANITY_WARN_ONLY = ['jump_time', 'rating', 'muf_split', 'muf_low'];   // kan ha en forklaring (solnedgang, grålinje): alltid bare advarsel
const SANITY_MAX_FINDINGS = 40;    // i fila; tellingene per regel tar med alle
const SANITY_HISTORY = 48;
const SANITY_PART_MAX_H = 10;      // funn fra et sted og retningspar som ikke er sjekket på så mange timer, tas ut

const SANITY_RULES = [
    'over_muf' => 'Høy sjanse langt over MUF',
    'jump_km' => 'Sprang mellom nabomål',
    'mode' => 'FT8 lavere enn CW/SSB',
    'jump_time' => 'Sprang fra én halvtime til neste',
    'rating' => 'Rating og prosent spriker',
    'range' => 'Ugyldige prosenter',
    'muf_split' => 'Klassene er uenige om MUF',
    'muf_low' => 'Spotter går over MUF i modellen',
];
const SANITY_MODE_NAMES = ['ft8' => 'FT8', 'cw' => 'CW', 'ssb' => 'SSB'];
const SANITY_BASIS_NAMES = ['model' => 'modell', 'spots' => 'spotter', 'rqso' => 'ringqso-rapport', 'es' => 'sporadisk E', 'gw' => 'bakkebølge'];

/** Hva tallet for båndet bygger på: spotter eller rapporter som har flyttet ratingen, sporadisk E, ellers modellen. */
function sanity_basis(array $c): array
{
    $b = [];
    if (!empty($c['es']) || ($c['rel_basis']['es'] ?? 0) >= 25) $b[] = 'es';
    if (!empty($c['gw']) || ($c['rel_basis']['main'] ?? null) === 'groundwave') $b[] = 'gw';
    if (!empty($c['wspr'])) $b[] = 'spots';
    if (!empty($c['rqso'])) $b[] = 'rqso';
    return $b ?: ['model'];
}

const SANITY_CAUSES = [
    'recal' => 'etterjusteringen',
    'history' => 'historikken for ratingen',
    'spots' => 'spotter eller rapporter',
    'muf' => 'MUF-leddet',
    'snr' => 'SNR-leddet',
    'luf' => 'LUF-leddet',
    'model' => 'modellen',
];
const SANITY_RECAL_PP = 15;   // etterjusteringen har flyttet prosenten minst så mye: den er årsaken

/**
 * Hva i utregningen som ga tallet, fra rel_basis (lib/reliability.php), så funnene sier selv hvor
 * feilen sitter: etterjusteringen (verify.php), historikken for ratingen (p_open), spotter/rapporter
 * eller ett av de fysiske leddene. Gir [nøkkel, setning].
 */
function sanity_cause(array $c): array
{
    $rb = $c['rel_basis'] ?? null;
    if (!$rb || !isset($c['rel'])) return ['model', ''];
    $rel = (float)$c['rel'];
    $raw = isset($rb['rel_model']) ? (float)$rb['rel_model'] : $rel;
    if (abs($rel - $raw) >= SANITY_RECAL_PP) {
        return ['recal', 'Etterjusteringen flyttet sjansen fra ' . round($raw) . ' til ' . round($rel) . ' %.'];
    }
    if (in_array($rb['main'] ?? '', ['spots', 'report'], true)) return ['spots', 'Spotter eller rapporter har flyttet ratingen.'];
    $w = (float)($rb['w_history'] ?? 0.5);
    $hist = (float)($rb['history'] ?? 0) * ($rb['muf_exempt'] ?? false ? 1.0 : (float)($rb['muf'] ?? 100) / 100);
    $phys = $rb['snr'] !== null ? (float)$rb['snr'] * (float)($rb['muf'] ?? 100) / 100
        : ($rb['luf'] !== null ? (float)$rb['luf'] * (float)($rb['muf'] ?? 100) / 100 : null);
    if ($phys !== null && abs($w * $hist - (1 - $w) * $phys) >= 20 && $w * $hist > (1 - $w) * $phys) {
        return ['history', 'Historikken for ratingen (' . round((float)$rb['history']) . ' %) veier ' . round(100 * $w) . ' % og trekker opp.'];
    }
    foreach (['muf', 'snr', 'luf'] as $k) {
        if (isset($rb[$k]) && $rb[$k] !== null && $rb[$k] < 50) {
            return [$k, ucfirst(SANITY_CAUSES[$k]) . ' er ' . round((float)$rb[$k]) . ' %.'];
        }
    }
    return ['model', ''];
}

/** Prosent med norsk desimaltegn i teksten. */
function sanity_num(float $x, int $dec = 1): string
{
    return str_replace('.', ',', (string)round($x, $dec));
}

/** Lokator med 6 tegn for et punkt (til spørringen og teksten). */
function sanity_locator(float $lat, float $lon): string
{
    $lon += 180; $lat += 90;
    $a = chr(65 + (int)($lon / 20)) . chr(65 + (int)($lat / 10));
    $b = (string)(int)fmod($lon / 2, 10) . (string)(int)fmod($lat, 10);
    $c = chr(97 + (int)(fmod($lon, 2) * 12)) . chr(97 + (int)(fmod($lat, 1) * 24));
    return $a . $b . $c;
}

/**
 * Sjekkene for én prognose (forecast_run med mål), uten sammenligning mot andre prognoser.
 * Gir funn som [rule, band, i (steg), value, ...]. $cls er avstandsklassen for målet, og $blend
 * klassene prognosen er blandet av nær grensene (target.blend): da er MUF-leddet veid likt, siden
 * kort hold regner med et tillegg over MUF som Europa-avstanden ikke har.
 */
function sanity_single(array $hours, string $cls, ?array $blend = null): array
{
    $classes = $blend ? array_map(fn($v) => [$v['class'], (float)$v['w']], $blend) : [[$cls, 1.0]];
    $names = ['nvis' => 'kort hold', 'eu' => 'Europa-avstanden', 'dx' => 'DX'];
    $out = [];
    $mhz = [];
    foreach (BANDS as $b) $mhz[$b['name']] = $b['mhz'];
    $prev = null;
    foreach ($hours as $i => $h) {
        $pd = $h['paths']['target'] ?? null;
        if (!$pd) continue;
        $muf = (float)($pd['muf'] ?? 0);
        $mv = $pd['muf_variants'] ?? null;
        // Klassene i blandingen skal være omtrent enige om MUF på samme strekning.
        if ($blend && $mv && count($mv) === count($classes) && min($mv) > 0 && max($mv) / min($mv) > SANITY_MUF_SPLIT
            && $classes[0][0] !== $classes[1][0]) {
            $out[] = ['rule' => 'muf_split', 'band' => '-', 'i' => $i, 'value' => round(100 * log(max($mv) / min($mv)), 1), 'basis' => ['model'],
                'values' => ['muf_variants' => $mv],
                'text' => ucfirst($names[$classes[0][0]]) . ' gir MUF ' . sanity_num($mv[0]) . ' MHz, ' . $names[$classes[1][0]] . ' ' . sanity_num($mv[1]) . ' MHz på samme strekning.'];
        }
        foreach ($pd['bands'] as $band => $c) {
            $rel = $c['rel'] ?? null;
            $r = (int)$c['rating'];
            $basis = sanity_basis($c);
            foreach (['rel', 'p', 'p_open'] as $k) {
                if (isset($c[$k]) && (!is_numeric($c[$k]) || $c[$k] < 0 || $c[$k] > 100)) {
                    $out[] = ['rule' => 'range', 'band' => $band, 'i' => $i, 'value' => 100.0, 'basis' => $basis,
                        'text' => "$k er " . json_encode($c[$k]) . ', utenfor 0–100.'];
                }
            }
            if ($r > 0 && isset($c['p'], $c['p_open']) && $c['p'] > $c['p_open'] + 1) {
                $out[] = ['rule' => 'range', 'band' => $band, 'i' => $i, 'value' => (float)($c['p'] - $c['p_open']), 'basis' => $basis,
                    'text' => "Sjansen for riktig rating ({$c['p']} %) er høyere enn sjansen for at båndet er åpent ({$c['p_open']} %)."];
            }
            if ($rel === null) continue;
            $rel = (float)$rel;
            // Bakkebølgen går uavhengig av MUF: over MUF er det sjansen via ionosfæren alene som skal være lav.
            $relSky = isset($c['rel_basis']['sky']) ? (float)$c['rel_basis']['sky'] : $rel;
            if (empty($c['es']) && $muf > 0) {
                // I blandingssonen: hver klasse med sin egen MUF (muf_variants), veid som prosenten.
                $mf = 0.0;
                foreach ($classes as $j => [$k, $w]) {
                    $mf += $w * ($mv && isset($mv[$j]) ? rel_muf((float)$mv[$j], $mhz[$band], $k === 'nvis' ? $band : null, $pd['muf_extra'] ?? null)
                        : rel_muf_smooth($hours, $i, $mhz[$band], $k === 'nvis' ? $band : null));
                }
                if ($mf < SANITY_MUF_FACTOR && ($relSky >= SANITY_MUF_REL || ($r >= 2 && empty($c['gw'])))) {
                    // Over MUF kan sjansen via ionosfæren bare komme fra spottene (MUF-leddet løftes med spot_q), og
                    // ratingen «Godt» fra at spottene hevet den. Da er det tallene fra spottene som gjelder: med
                    // 0,8 som grense ble 0,6–0,8 (75 % sjanse) feil og 0,8 (80 %) en advarsel for det samme.
                    $q = (float)($c['rel_basis']['spot_q'] ?? 0);
                    $proof = $q >= SANITY_SPOT_PROOF && 100 * $q >= SANITY_SPOT_SHARE * $relSky;
                    $out[] = ['cause' => sanity_cause($c), 'rule' => $proof ? 'muf_low' : 'over_muf', 'band' => $band, 'i' => $i, 'value' => max($rel, $r >= 2 ? (float)SANITY_ERROR_PP : 0.0),
                        'basis' => $basis, 'values' => ['rel' => $rel, 'rating' => $r, 'muf' => $muf, 'mhz' => $mhz[$band]],
                        'text' => sanity_num($mhz[$band], 2) . ' MHz med MUF ' . sanity_num($muf, 1) . ' MHz gir ' . round($rel) . ' % sjanse'
                            . ($r >= 2 ? ' og rating «' . ($r >= 3 ? 'Meget godt' : 'Godt') . '»' : '') . '.'
                            . ($proof ? ' Spotter på omtrent samme strekning viser at båndet går, så MUF i modellen er trolig for lav.' : '')];
                }
            }
            if (empty($c['es']) && empty($c['gw'])) {
                if ($r >= 2 && $rel < SANITY_RATING_LOW) {
                    $out[] = ['cause' => sanity_cause($c), 'rule' => 'rating', 'band' => $band, 'i' => $i, 'value' => 100 - $rel, 'basis' => $basis,
                        'values' => ['rel' => $rel, 'rating' => $r],
                        'text' => 'Rating «' . ($r >= 3 ? 'Meget godt' : 'Godt') . '», men bare ' . round($rel) . ' % sjanse.'];
                } elseif ($r === 0 && $rel >= SANITY_RATING_HIGH) {
                    $out[] = ['cause' => sanity_cause($c), 'rule' => 'rating', 'band' => $band, 'i' => $i, 'value' => $rel, 'basis' => $basis,
                        'values' => ['rel' => $rel, 'rating' => $r], 'text' => 'Rating «Stengt», men ' . round($rel) . ' % sjanse.'];
                }
            }
            $pc = $prev['bands'][$band] ?? null;
            if ($pc !== null && isset($pc['rel'])) {
                $d = abs($rel - (float)$pc['rel']);
                // Rapporter fra ringqso løfter bare halvtimen nå, med vilje; det springet er ikke et funn.
                if ($d >= SANITY_JUMP_TIME_PP && empty($pc['rqso']) && empty($c['rqso'])) {
                    $out[] = ['cause' => sanity_cause($c), 'rule' => 'jump_time', 'band' => $band, 'i' => $i, 'value' => $d, 'basis' => $basis,
                        'values' => ['rel' => $rel, 'rel_before' => (float)$pc['rel']],
                        'text' => 'Sjansen går fra ' . round((float)$pc['rel']) . ' % til ' . round($rel) . ' % på en halvtime.'];
                }
            }
        }
        $prev = $pd;
    }
    return $out;
}

/** Sjansen (rel) per steg og bånd: [i][bånd] => [rel, basis, rating, muf, luf, SNR via bakkebølgen|null, rel via ionosfæren]. */
function sanity_rels(array $hours): array
{
    $out = [];
    foreach ($hours as $i => $h) {
        $pd = $h['paths']['target'] ?? [];
        foreach ($pd['bands'] ?? [] as $band => $c) {
            if (isset($c['rel'])) {
                $gw = $pd['groundwave']['snr'][$band] ?? null;
                $out[$i][$band] = [(float)$c['rel'], sanity_basis($c), (int)$c['rating'], (float)($pd['muf'] ?? 0), (float)($pd['luf'] ?? 0),
                    $gw === null ? null : (float)$gw, (float)($c['rel_basis']['sky'] ?? $c['rel'])];
            }
        }
    }
    return $out;
}

/**
 * Om et sprang mellom to nabomål har en forklaring i ionosfæren: MUF eller LUF endrer seg minst
 * SANITY_IONO_CHANGE (i ln) mellom dem, for eksempel når den ene enden krysser grålinja og D-laget
 * i dagslys tar 160 m. Et brått skifte i regnemåten (klasse eller antall hopp uten blanding på
 * noen av sidene) er aldri forklart, siden MUF og LUF da hopper av seg selv.
 */
function sanity_iono_explained(array $a, array $b, array $ga, array $gb): bool
{
    // Bakkebølgen faller med 12–20 dB når avstanden dobles (30 → 60 km): et sprang der den endrer seg minst
    // SANITY_GW_CHANGE_DB og sjansen via ionosfæren alene ikke spriker, er fysikk, ikke en regnefeil.
    if (($a[5] ?? null) !== null && ($b[5] ?? null) !== null && abs($a[5] - $b[5]) >= SANITY_GW_CHANGE_DB
        && abs(($a[6] ?? $a[0]) - ($b[6] ?? $b[0])) < SANITY_JUMP_KM_PP) return true;
    $switch = $ga['class'] !== $gb['class'] || $ga['hops'] !== $gb['hops'];
    if ($switch && !$ga['blend'] && !$gb['blend']) return false;
    [, , , $ma, $la] = $a; [, , , $mb, $lb] = $b;
    $ch = fn(float $x, float $y) => $x > 0 && $y > 0 ? abs(log($y / $x)) : 0.0;
    return max($ch($ma, $mb), $ch($la, $lb)) >= SANITY_IONO_CHANGE;
}

/**
 * Hele sjekken. $run(lat, lon, target, mode) gir prognosen (forecast_run), så testene kan
 * sette inn sin egen. Gir dokumentet som skrives til data/sanity.json.
 */
function sanity_check(callable $run, int $now, ?array $homes = null, ?array $kms = null, ?array $azs = null,
                      ?array $modes = null, ?float $deadline = null): array
{
    $t0 = microtime(true);
    $homes = $homes ?? SANITY_HOMES;
    $kms = $kms ?? SANITY_KM;
    $azs = $azs ?? SANITY_AZ;
    $modes = $modes ?? SANITY_MODES;
    $deadline = $deadline ?? $t0 + SANITY_TIME_LIMIT_S;
    $raw = [];   // alle funn før sammenslåingen
    $runs = 0;
    $complete = true;
    $times = [];
    $add = function (array $f, array $ctx) use (&$raw) { $raw[] = $f + $ctx; };

    foreach ($homes as [$name, $lat, $lon]) {
        foreach ($azs as $az) {
            $prevRels = null; $prevKm = null; $prevCtx = null; $prevGeo = null;
            foreach ($kms as $km) {
                if (microtime(true) > $deadline) { $complete = false; break 3; }
                $to = destination((float)$lat, (float)$lon, (float)$az, (float)$km);
                $rels = [];
                $cls = null;
                $geo = null;
                foreach ($modes as $mode) {
                    $fc = $run((float)$lat, (float)$lon, $to, $mode);
                    $runs++;
                    $cls = $fc['target']['class'] ?? 'eu';
                    foreach ($fc['hours'] as $i => $h) $times[$i] = $h['time'];
                    $ctx = ['home' => $name, 'lat' => $lat, 'lon' => $lon, 'az' => $az, 'km' => $km, 'to' => $to, 'mode' => $mode, 'cls' => $cls];
                    foreach (sanity_single($fc['hours'], $cls, $fc['target']['blend'] ?? null) as $f) $add($f, $ctx);
                    $rels[$mode] = sanity_rels($fc['hours']);
                    $geo = ['class' => $cls, 'hops' => $fc['target']['hops'] ?? null, 'blend' => !empty($fc['target']['blend'])];
                }
                $ctx = ['home' => $name, 'lat' => $lat, 'lon' => $lon, 'az' => $az, 'km' => $km, 'to' => $to, 'cls' => $cls];
                // FT8 krever minst signal, så den skal aldri ha lavere sjanse enn CW og SSB.
                if (isset($rels['ft8'])) {
                    foreach ($rels['ft8'] as $i => $bands) {
                        foreach ($bands as $band => [$rf, $basis]) {
                            foreach (['cw', 'ssb'] as $m) {
                                $ro = $rels[$m][$i][$band][0] ?? null;
                                if ($ro !== null && $ro - $rf > SANITY_MODE_PP) {
                                    $add(['rule' => 'mode', 'band' => $band, 'i' => $i, 'value' => $ro - $rf,
                                        'basis' => array_values(array_unique(array_merge($basis, $rels[$m][$i][$band][1]))),
                                        'values' => ['rel_ft8' => $rf, "rel_$m" => $ro],
                                        'text' => 'FT8 får ' . round($rf) . ' %, men ' . SANITY_MODE_NAMES[$m] . ' ' . round($ro) . ' %.'],
                                        $ctx + ['mode' => $m]);
                                }
                            }
                        }
                    }
                }
                // Nabomålet i samme retning: et lite skritt lenger skal ikke gi et stort sprang.
                if ($prevRels !== null && ($km - $prevKm <= SANITY_JUMP_KM[0] || $km <= $prevKm * SANITY_JUMP_KM[1])) {
                    foreach ($rels as $mode => $steps) {
                        foreach ($steps as $i => $bands) {
                            foreach ($bands as $band => [$r, $basis]) {
                                $p = $prevRels[$mode][$i][$band] ?? null;
                                if ($p === null) continue;
                                $d = abs($r - $p[0]);
                                if ($d < SANITY_JUMP_KM_PP || sanity_iono_explained($p, $steps[$i][$band], $prevGeo, $geo)) continue;
                                $add(['rule' => 'jump_km', 'band' => $band, 'i' => $i, 'value' => $d,
                                    'basis' => array_values(array_unique(array_merge($p[1], $basis))),
                                    'values' => ['km_before' => $prevKm, 'rel_before' => $p[0], 'rel' => $r],
                                    'text' => "$prevKm km gir " . round($p[0]) . " %, $km km gir " . round($r) . ' %'
                                        . ($prevCtx['cls'] !== $cls ? " (avstandsklassen skifter fra {$prevCtx['cls']} til $cls)" : '') . '.'],
                                    $ctx + ['mode' => $mode]);
                            }
                        }
                    }
                }
                $prevRels = $rels; $prevKm = $km; $prevCtx = $ctx; $prevGeo = $geo;
            }
        }
    }

    // Ett funn per regel, bånd og avstandsklasse (for sprang mellom nabomål: per avstand), med det
    // verste tilfellet som eksempel: det samme spranget ved 400 km fra alle stedene og i alle
    // retningene er én feil, ikke tjue.
    $groups = [];
    foreach ($raw as $f) {
        $key = implode('|', [$f['rule'], $f['band'], $f['rule'] === 'jump_km' ? $f['km'] : $f['cls']]);
        $g = $groups[$key] ?? ['worst' => null, 'cases' => [], 'places' => [], 'modes' => [], 'azimuths' => [], 'basis' => [], 'steps' => [], 'km' => [], 'causes' => []];
        if (isset($f['cause'])) $g['causes'][$f['cause'][0]] = ($g['causes'][$f['cause'][0]] ?? 0) + 1;
        $g['km'][$f['km']] = true;
        if ($g['worst'] === null || $f['value'] > $g['worst']['value']) $g['worst'] = $f;
        $g['cases'][implode('|', [$f['home'], $f['az'], $f['mode']])] = true;
        $g['steps'][$f['i']] = true;
        $g['places'][$f['home']] = true; $g['modes'][$f['mode']] = true; $g['azimuths'][$f['az']] = true;
        foreach ($f['basis'] as $b) $g['basis'][$b] = true;
        $groups[$key] = $g;
    }
    $findings = [];
    foreach ($groups as $g) {
        $f = $g['worst'];
        $sev = $f['value'] >= SANITY_ERROR_PP && !in_array($f['rule'], SANITY_WARN_ONLY, true) ? 'error' : 'warning';
        $q = sprintf('lat=%s&lon=%s&to=%.4f,%.4f&mode=%s&step=%d&steps=%d', $f['lat'], $f['lon'], $f['to'][0], $f['to'][1], $f['mode'],
            SANITY_STEP_MIN, SANITY_HOURS * 60 / SANITY_STEP_MIN);
        ksort($g['steps']);
        $findings[] = [
            'rule' => $f['rule'], 'name' => SANITY_RULES[$f['rule']], 'severity' => $sev,
            'band' => $f['band'], 'km' => $f['km'], 'km_range' => [min(array_keys($g['km'])), max(array_keys($g['km']))],
            'class' => $f['cls'], 'text' => $f['text'],
            'basis' => array_map(fn($b) => SANITY_BASIS_NAMES[$b] ?? $b, array_keys($g['basis'])),
            'cases' => count($g['cases']), 'places' => array_keys($g['places']), 'modes' => array_keys($g['modes']),
            'azimuths' => array_keys($g['azimuths']),
            'from' => array_map(fn($i) => $times[$i] ?? null, [array_key_first($g['steps']), array_key_last($g['steps'])]),
            'example' => ['place' => $f['home'], 'az' => $f['az'], 'km' => $f['km'], 'to' => sanity_locator($f['to'][0], $f['to'][1]),
                'mode' => $f['mode'], 'time' => $times[$f['i']] ?? null, 'values' => $f['values'] ?? null, 'query' => "forecast.php?$q"],
            'score' => round((float)$f['value'], 1),
            // Hva i utregningen som ga tallet (sanity_cause): den vanligste årsaken i gruppen, og eksempelets.
            'cause' => $g['causes'] ? array_keys($g['causes'], max($g['causes']))[0] : null,
            'causes' => $g['causes'] ?: new \stdClass(),
            'cause_text' => $f['cause'][1] ?? '',
        ];
    }
    $rank = ['error' => 1, 'warning' => 0];
    usort($findings, fn($a, $b) => [$rank[$b['severity']], $b['score'], $b['cases'], $a['km']] <=> [$rank[$a['severity']], $a['score'], $a['cases'], $b['km']]);
    $counts = array_fill_keys(array_keys(SANITY_RULES), 0);
    $errors = 0;
    foreach ($findings as $f) { $counts[$f['rule']]++; if ($f['severity'] === 'error') $errors++; }
    $cases = array_sum(array_map(fn($f) => $f['cases'], $findings));

    return [
        'time' => iso((float)$now), 'seconds' => round(microtime(true) - $t0, 1), 'complete' => $complete,
        // Sekunder per del av prognosen, summert over kjøringen (run_prof i forecast_run.php), så det synes hva som tar tiden.
        'profile' => array_map(fn($x) => round($x, 1), run_prof()),
        'checked' => ['places' => array_map(fn($h) => $h[0], $homes), 'azimuths' => $azs, 'km' => $kms, 'modes' => $modes,
            'hours' => SANITY_HOURS, 'forecasts' => $runs],
        'rules' => SANITY_RULES,
        'total' => count($findings), 'errors' => $errors, 'cases' => $cases, 'by_rule' => $counts,
        'findings' => array_slice($findings, 0, SANITY_MAX_FINDINGS),
        // Alle funnene, til sammenslåingen med stedene fra de forrige kjøringene (sanity_write).
        'all' => $findings,
    ];
}

/**
 * Slår sammen funn fra flere kjøringer (hver med sine steder) til én liste, gruppert som i
 * sanity_check: per regel, bånd og avstandsklasse (for sprang mellom nabomål: per avstand).
 */
function sanity_merge(array $lists): array
{
    $groups = [];
    foreach ($lists as $list) {
        foreach ($list as $f) {
            $key = implode('|', [$f['rule'], $f['band'], $f['rule'] === 'jump_km' ? $f['km'] : $f['class']]);
            $g = $groups[$key] ?? null;
            if ($g === null) { $groups[$key] = $f + ['causes' => [], 'cause' => null]; $groups[$key]['causes'] = (array)$f['causes']; continue; }
            $worst = $f['score'] > $g['score'] ? $f : $g;
            $u = fn(string $k) => array_values(array_unique(array_merge($g[$k] ?? [], $f[$k] ?? [])));
            $causes = $g['causes'];
            foreach ((array)($f['causes'] ?? []) as $c => $n) $causes[$c] = ($causes[$c] ?? 0) + $n;
            $from = [min(array_filter([$g['from'][0], $f['from'][0]])), max(array_filter([$g['from'][1], $f['from'][1]]))];
            $groups[$key] = array_merge($worst, [
                'severity' => in_array('error', [$g['severity'], $f['severity']], true) ? 'error' : 'warning',
                'km_range' => [min($g['km_range'][0], $f['km_range'][0]), max($g['km_range'][1], $f['km_range'][1])],
                'basis' => $u('basis'), 'places' => $u('places'), 'modes' => $u('modes'), 'azimuths' => $u('azimuths'),
                'cases' => $g['cases'] + $f['cases'], 'from' => $from, 'causes' => $causes,
            ]);
        }
    }
    $out = [];
    foreach ($groups as $g) {
        $g['cause'] = $g['causes'] ? array_keys($g['causes'], max($g['causes']))[0] : null;
        $g['causes'] = $g['causes'] ?: new \stdClass();
        $out[] = $g;
    }
    $rank = ['error' => 1, 'warning' => 0];
    usort($out, fn($a, $b) => [$rank[$b['severity']], $b['score'], $b['cases'], $a['km']] <=> [$rank[$a['severity']], $a['score'], $a['cases'], $b['km']]);
    return $out;
}

/**
 * Skriver sjekken til $dataDir/sanity.json. Timesjobben sjekker ett sted per time (SANITY_HOMES på
 * rundgang, så hver kjøring blir ferdig innen tidsgrensen), og funnene her er de siste fra hvert sted
 * som ikke er eldre enn SANITY_PART_MAX_H ("parts"). "run" er kjøringen nå, "history" de siste.
 */
function sanity_write(string $dataDir, array $doc): void
{
    $file = "$dataDir/sanity.json";
    // Ikke read_json_file: den husker filene i rimelighetssjekken (forecast_run_memo), og denne skrives hver gang.
    $prev = json_decode((string)@file_get_contents($file), true);
    if (!is_array($prev)) $prev = null;
    $now = parse_time($doc['time']);
    $places = $doc['checked']['places'];
    $azs = $doc['checked']['azimuths'];
    $parts = [];
    foreach ($prev['parts'] ?? [] as $p) {
        // Erstattes av kjøringen nå: samme sted og minst én av de samme retningene.
        if (array_intersect($p['places'], $places) && array_intersect($p['azimuths'] ?? SANITY_AZ, $azs)) continue;
        if ($now - parse_time($p['time']) > SANITY_PART_MAX_H * 3600) continue;
        $parts[] = $p;
    }
    $parts[] = ['time' => $doc['time'], 'places' => $places, 'azimuths' => $azs, 'complete' => $doc['complete'],
        'forecasts' => $doc['checked']['forecasts'], 'seconds' => $doc['seconds'], 'findings' => $doc['all']];
    usort($parts, fn($a, $b) => strcmp($a['time'], $b['time']));

    $all = sanity_merge(array_map(fn($p) => $p['findings'], $parts));
    $counts = array_fill_keys(array_keys(SANITY_RULES), 0);
    $causes = [];
    $errors = 0;
    foreach ($all as $f) {
        $counts[$f['rule']]++;
        if ($f['severity'] === 'error') $errors++;
        if ($f['cause'] !== null) $causes[$f['cause']] = ($causes[$f['cause']] ?? 0) + 1;
    }
    $covered = array_merge(...array_map(fn($p) => $p['places'], $parts));
    // Ferdig når hvert sted er sjekket i alle retningene, og ingen av kjøringene stoppet på tiden.
    $complete = !array_filter($parts, fn($p) => !$p['complete']);
    foreach (SANITY_HOMES as [$name]) {
        $seen = [];
        foreach ($parts as $p) if (in_array($name, $p['places'], true)) $seen = array_merge($seen, $p['azimuths'] ?? SANITY_AZ);
        if (array_diff(SANITY_AZ, $seen)) $complete = false;
    }
    unset($doc['all']);
    $out = [
        'time' => $doc['time'], 'seconds' => $doc['seconds'], 'complete' => $complete,
        'checked' => $doc['checked'], 'rules' => SANITY_RULES, 'causes' => SANITY_CAUSES,
        'total' => count($all), 'errors' => $errors, 'cases' => array_sum(array_map(fn($f) => $f['cases'], $all)),
        'by_rule' => $counts, 'by_cause' => $causes ?: new \stdClass(),
        'findings' => array_slice($all, 0, SANITY_MAX_FINDINGS),
        'run' => ['time' => $doc['time'], 'places' => $places, 'azimuths' => $azs, 'complete' => $doc['complete'], 'seconds' => $doc['seconds'],
            'profile' => $doc['profile'] ?? null,
            'forecasts' => $doc['checked']['forecasts'], 'total' => $doc['total']],
        'parts' => $parts,
    ];
    $out['checked']['places'] = array_values(array_unique($covered));
    $out['checked']['forecasts'] = array_sum(array_map(fn($p) => $p['forecasts'], $parts));
    $hist = $prev['history'] ?? [];
    $hist[] = ['time' => $out['time'], 'total' => $out['total'], 'errors' => $errors, 'by_rule' => $counts,
        'by_cause' => $out['by_cause'], 'complete' => $complete, 'places' => $places];
    $out['history'] = array_slice($hist, -SANITY_HISTORY);
    $tmp = "$file." . getmypid() . '.tmp';
    file_put_contents($tmp, json_encode($out, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_PRESERVE_ZERO_FRACTION));
    rename($tmp, $file);
}

/** Retningene som sjekkes sammen i én kjøring: to og to, så ett sted og to retninger rekker seg innen tidsgrensen. */
const SANITY_AZ_SLOTS = [[0, 180], [90, 270]];

/**
 * Stedet og retningene timesjobben sjekker denne timen: [steder, retninger], på rundgang over alle
 * stedene og begge retningsparene (8 timer for alt), eller alt med RADIOVAER_SANITY_ALL.
 */
function sanity_slot_for(int $now): array
{
    if (getenv('RADIOVAER_SANITY_ALL')) return [SANITY_HOMES, SANITY_AZ];
    $n = count(SANITY_HOMES);
    $k = intdiv($now, 3600) % ($n * count(SANITY_AZ_SLOTS));
    return [[SANITY_HOMES[$k % $n]], SANITY_AZ_SLOTS[intdiv($k, $n)]];
}

/** Bare stedene (for kall som ikke bryr seg om retningene). */
function sanity_homes_for(int $now): array
{
    return sanity_slot_for($now)[0];
}

/** Prognosen slik forecast.php regner den, for sjekken. */
function sanity_forecast_runner(string $dataDir, int $now): callable
{
    $stations = [];
    foreach (SANITY_MODES as $m) $stations[$m] = station_query(['mode' => $m])[0];
    // Samme levende data for alle prognosene i kjøringen: hentes én gang (forecast_run_memo).
    forecast_run_memo(true);
    return fn(float $lat, float $lon, array $to, string $mode) =>
        forecast_run($dataDir, $lat, $lon, $now, SANITY_HOURS * 60 / SANITY_STEP_MIN, SANITY_STEP_MIN, $to, $stations[$mode]);
}

if (PHP_SAPI === 'cli' && realpath($_SERVER['SCRIPT_FILENAME'] ?? '') === __FILE__) {
    $dir = $argv[1] ?? (__DIR__ . '/../../../data');
    $dataDir = realpath($dir);
    if ($dataDir === false || !is_file("$dataDir/indices.json")) {
        fwrite(STDERR, "Bruk: php sanity.php <data-mappen> (fant ikke indices.json i $dir)\n");
        exit(2);
    }
    $now = time();
    [$homes, $azs] = sanity_slot_for($now);
    $doc = sanity_check(sanity_forecast_runner($dataDir, $now), $now, $homes, null, $azs);
    sanity_write($dataDir, $doc);
    printf("Rimelighetssjekk (%s): %d prognoser på %s s, %d funn (%d feil)%s\n", implode(', ', $doc['checked']['places']),
        $doc['checked']['forecasts'], $doc['seconds'], $doc['total'], $doc['errors'], $doc['complete'] ? '' : ', stoppet før alt var sjekket');
}
