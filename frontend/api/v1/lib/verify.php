<?php
/* Stemmer prosentene? Sjekk og etterjustering av p_open, p og rel (circuit reliability).
 *
 * Når confidence.php lagrer en prognose for en sender (conf_log), lagrer den også prosentene
 * slik nettsiden ville vist dem, med de samme WSPR-spottene fra timen før (verify_probs):
 *   open / open_raw    p_open: sjansen for at båndet går (minst «svakt»), med og uten etterjustering
 *   exact / exact_raw  p: sjansen for akkurat den ratingen prognosen viser
 *   rel                rel: sjansen for QSO, regnet som for et mål på samme avstand (100 W, ingen modus)
 *   relw0 … relw100    rel før etterjustering med vekt 0, 25, 50, 75 og 100 % på p_open
 * Når timen er gjort opp (conf_resolve), telles prognosene opp i 5 %-trinn per døgn, slag,
 * avstand og ledetidsgruppe (0–3 t og 6–24 t) i tabellen conf_prob: antall, treff og summer
 * som gir Brier-scoren nøyaktig.
 *
 * Det samme telles også per bånd i conf_probb (fra 10. des. 2026), som etterjusteringen lages av.
 *
 * Én gang i døgnet:
 *   - verify_recal lager etterjusteringen (calibration.json → "recal"): for hvert trinn, hvor ofte
 *     det faktisk slo til, trukket mot snittet for alle avstandene og videre mot «prosenten
 *     stemmer» der det er lite data, og gjort stigende (PAVA, så høyere prosent aldri betyr
 *     lavere sjanse). Velger også vekten i rel etter lavest Brier-score.
 *   - verify_report lager pålitelighetsdiagram, Brier-score og Brier skill score for de siste
 *     14 døgnene (accuracy.json → "reliability", treffsikkerhet.html og history.php?type=reliability).
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/model.php';
require_once __DIR__ . '/wspr.php';
require_once __DIR__ . '/reliability.php';

const VERIFY_BIN_PCT = 5;                      // trinn i pålitelighetsdiagrammet
const VERIFY_REL_WEIGHTS = [0, 25, 50, 75, 100];  // vekter på p_open i rel som prøves
const VERIFY_PRIOR_N = 30.0;                   // «prosenten stemmer» teller som så mange utfall per trinn
const VERIFY_MIN_N = 100.0;                    // så mange (vektede) utfall før en etterjustering lages
const VERIFY_REPORT_D = 14;                    // døgn i rapporten
const VERIFY_KEEP_D = 60;                      // døgn tellingene beholdes
const VERIFY_LEAD_GROUPS = ['0–3 t', '6–24 t'];

function verify_schema(\PDO $db): void
{
    $db->exec('CREATE TABLE IF NOT EXISTS conf_prob (
        day_ts INTEGER NOT NULL, kind VARCHAR(10) NOT NULL, path VARCHAR(4) NOT NULL, lg INTEGER NOT NULL,
        bin INTEGER NOT NULL, n INTEGER NOT NULL, h INTEGER NOT NULL, sp REAL NOT NULL, sp2 REAL NOT NULL, sph REAL NOT NULL,
        PRIMARY KEY (day_ts, kind, path, lg, bin))');
    $db->exec('CREATE TABLE IF NOT EXISTS conf_probb (
        day_ts INTEGER NOT NULL, kind VARCHAR(10) NOT NULL, path VARCHAR(4) NOT NULL, band VARCHAR(5) NOT NULL, lg INTEGER NOT NULL,
        bin INTEGER NOT NULL, n INTEGER NOT NULL, h INTEGER NOT NULL, sp REAL NOT NULL, sp2 REAL NOT NULL, sph REAL NOT NULL,
        PRIMARY KEY (day_ts, kind, path, band, lg, bin))');
    try {
        $db->query('SELECT probs FROM conf_pred LIMIT 1');
    } catch (\PDOException $e) {
        $db->exec('ALTER TABLE conf_pred ADD COLUMN probs VARCHAR(200) NULL');
    }
}

function verify_lead_group(float $lead): int { return $lead <= CONF_RECAL_NEAR_H ? 0 : 1; }

// ---------- Spottene fra timen før, som nettsiden ville brukt ----------

/** Setter (eller leser) funksjonen som henter WSPR-celler for en time; testene bytter den ut. */
function verify_cells_source(?callable $f = null, bool $reset = false): ?callable
{
    static $src = null;
    if ($reset) $src = null;
    if ($f !== null) $src = $f;
    return $src;
}

/** WSPR-cellene (som wspr_fetch) for timen før $hour, eller null. */
function verify_cells(int $hour): ?array
{
    $f = verify_cells_source();
    if ($f !== null) return $f($hour);
    if (getenv('RADIOVAER_NO_LIVE_WSPR')) return null;
    $body = http_get(WSPR_URL . '?query=' . rawurlencode(wspr_query($hour - 3600, $hour)), 60);
    $data = $body === null ? null : json_decode($body, true);
    return is_array($data) && isset($data['data']) ? wspr_cells($data) : null;
}

// ---------- Prosentene for én prognose ----------

/** Prosentene for alle steg i $fc (forecast(..., trace: true) og apply_wspr), slik nettsiden
 * viser dem. Svarer med [steg][avstand][bånd] => probs og ratingen i "r". */
function verify_probs(array $fc, float $lat, float $lon, ?array $cal, ?array $obs, ?float $obsTime): array
{
    $noRecal = $cal;
    if ($noRecal !== null) unset($noRecal['recal']);
    $pub = apply_confidence($fc, $cal, $obs, $obsTime);
    $raw = apply_confidence($fc, $noRecal, $obs, $obsTime);
    $w = rel_weight($cal);
    $t0 = parse_time($fc[0]['time']);
    $out = [];
    foreach ($pub as $i => $h) {
        $t = parse_time($h['time']);
        $ahead = ($t - $t0) / 3600;
        $offs = calibration_offsets($cal, $lat, $lon, $t, (float)$h['kp']);
        foreach (PATHS as $p) {
            $pid = $p['id'];
            $pd = $h['paths'][$pid];
            foreach (BANDS as $b) {
                $name = $b['name'];
                $c = $pd['bands'][$name];
                $rc = $raw[$i]['paths'][$pid]['bands'][$name];
                $snr = $pd['snr'][$name] ?? null;
                $r0 = $c['rating'];
                // Dempningen (forecast(..., trace: true) legger tapet i "trace"): som dB i SNR, som på nettsiden.
                [$loss, $drop] = rel_abs($pd['trace'] ?? null, $name);
                if ($snr !== null) {
                    $snr = (float)$snr + (float)($offs[$pid][$name] ?? 0.0);
                    $r0 = snr_rate($snr);
                    if ($b['mhz'] > (float)$pd['muf'] + ($pid === 'nvis' ? nvis_extra($name, $pd['muf_extra'] ?? null)[0] : 0.0)) $r0 = min($r0, 1);
                    $snr -= $loss;
                    $r0 -= $drop;
                }
                $mfv = rel_muf((float)$pd['muf'], $b['mhz'], $pid === 'nvis' ? $name : null, $pd['muf_extra'] ?? null);
                // 160 m: også LUF fra dagslyset, som på nettsiden (apply_reliability).
                if ($snr !== null && $b['mhz'] < REL_VOACAP_MIN_MHZ && isset($pd['luf'])) $mfv *= rel_luf((float)($pd['trace']['luf0'] ?? $pd['luf']), $b['mhz']);
                $parts = rel_parts($c, $snr, (int)$r0, $mfv, SNR_LEVELS,
                    $snr === null && isset($pd['luf'])
                        ? rel_luf((float)($pd['trace']['luf0'] ?? $pd['luf']), $b['mhz']) * rel_abs_open($loss, (int)$c['rating'] + $drop) : null);
                $relw = array_map(fn($x) => (int)round(100 * rel_mix($parts, $x / 100)), VERIFY_REL_WEIGHTS);
                $out[$i][$pid][$name] = [
                    'r' => (int)$c['rating'],
                    'o' => [(int)$rc['p_open'], (int)$c['p_open']],
                    'e' => [(int)$rc['p'], (int)$c['p']],
                    'rel' => rel_recal($cal, $pid, $ahead, (int)round(100 * rel_mix($parts, $w)), $name),
                    'w' => $relw,
                ];
            }
        }
    }
    return $out;
}

/** Prosentene som én kort tekst til conf_pred.probs. */
function verify_pack(array $p): string
{
    return implode(',', array_merge($p['o'], $p['e'], [$p['rel']], $p['w']));
}

/** [slag => prosent] fra conf_pred.probs. */
function verify_unpack(?string $s): array
{
    if ($s === null || $s === '') return [];
    $v = array_map('intval', explode(',', $s));
    if (count($v) !== 5 + count(VERIFY_REL_WEIGHTS)) return [];
    $out = ['open_raw' => $v[0], 'open' => $v[1], 'exact_raw' => $v[2], 'exact' => $v[3], 'rel' => $v[4]];
    foreach (VERIFY_REL_WEIGHTS as $k => $w) $out["relw$w"] = $v[5 + $k];
    return $out;
}

// ---------- Oppgjør ----------

/** Teller opp prognosene som ble gjort opp. $done er rader med path, lead_h, r_pred, r_meas og probs. */
function verify_count(\PDO $db, int $hour, array $done): void
{
    verify_schema($db);
    $add = [];
    $addB = [];
    foreach ($done as $d) {
        $probs = verify_unpack($d['probs'] ?? null);
        if (!$probs) continue;
        $open = (int)$d['r_meas'] >= 1;
        $lg = verify_lead_group((float)$d['lead_h']);
        foreach ($probs as $kind => $x) {
            $hit = str_starts_with($kind, 'exact') ? (int)$d['r_meas'] === (int)$d['r_pred'] : $open;
            $bin = min(intdiv(100, VERIFY_BIN_PCT) - 1, intdiv(max(0, $x), VERIFY_BIN_PCT));
            $v = [1, $hit ? 1 : 0, $x, $x * $x, $hit ? $x : 0];
            $k = "$kind|{$d['path']}|$lg|$bin";
            $kb = "$kind|{$d['path']}|{$d['band']}|$lg|$bin";
            $add[$k] = verify_sum($add[$k] ?? null, $v);
            $addB[$kb] = verify_sum($addB[$kb] ?? null, $v);
        }
    }
    if (!$add) return;
    $day = $hour - $hour % 86400;
    verify_count_band($db, $day, $addB);
    $get = $db->prepare('SELECT n, h, sp, sp2, sph FROM conf_prob WHERE day_ts = ? AND kind = ? AND path = ? AND lg = ? AND bin = ?');
    $put = $db->prepare('REPLACE INTO conf_prob (day_ts, kind, path, lg, bin, n, h, sp, sp2, sph) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)');
    $db->beginTransaction();
    foreach ($add as $k => $a) {
        [$kind, $path, $lg, $bin] = explode('|', $k);
        $key = [$day, $kind, $path, (int)$lg, (int)$bin];
        $get->execute($key);
        $old = $get->fetch(\PDO::FETCH_NUM) ?: [0, 0, 0.0, 0.0, 0.0];
        $get->closeCursor();
        $put->execute(array_merge($key, [(int)$old[0] + $a[0], (int)$old[1] + $a[1], (float)$old[2] + $a[2],
            (float)$old[3] + $a[3], (float)$old[4] + $a[4]]));
    }
    $db->commit();
}

function verify_sum(?array $a, array $v): array
{
    $a ??= [0, 0, 0.0, 0.0, 0.0];
    for ($i = 0; $i < 5; $i++) $a[$i] += $v[$i];
    return $a;
}

/** Som verify_count, per bånd (conf_probb). $add: "slag|avstand|bånd|gruppe|trinn" => summer. */
function verify_count_band(\PDO $db, int $day, array $add): void
{
    $get = $db->prepare('SELECT n, h, sp, sp2, sph FROM conf_probb WHERE day_ts = ? AND kind = ? AND path = ? AND band = ? AND lg = ? AND bin = ?');
    $put = $db->prepare('REPLACE INTO conf_probb (day_ts, kind, path, band, lg, bin, n, h, sp, sp2, sph) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)');
    $db->beginTransaction();
    foreach ($add as $k => $a) {
        [$kind, $path, $band, $lg, $bin] = explode('|', $k);
        $key = [$day, $kind, $path, $band, (int)$lg, (int)$bin];
        $get->execute($key);
        $old = $get->fetch(\PDO::FETCH_NUM) ?: [0, 0, 0.0, 0.0, 0.0];
        $get->closeCursor();
        $put->execute(array_merge($key, [(int)$old[0] + $a[0], (int)$old[1] + $a[1], (float)$old[2] + $a[2],
            (float)$old[3] + $a[3], (float)$old[4] + $a[4]]));
    }
    $db->commit();
}

// ---------- Etterjusteringen ----------

/** Tellingene per bånd siden $since, vektet som kalibreringen: [slag][avstand][bånd][gruppe][trinn]. */
function verify_load_band(\PDO $db, int $since, int $decayNow): array
{
    verify_schema($db);
    $st = $db->prepare('SELECT day_ts, kind, path, band, lg, bin, n, h, sp, sp2, sph FROM conf_probb WHERE day_ts >= ?');
    $st->execute([$since]);
    $out = [];
    foreach ($st->fetchAll(\PDO::FETCH_ASSOC) as $r) {
        $w = exp(-max(0, $decayNow - (int)$r['day_ts'] - 43200) / 86400 / CALIB_TAU_D);
        $a = &$out[$r['kind']][$r['path']][$r['band']][(int)$r['lg']][(int)$r['bin']];
        $a ??= [0.0, 0.0, 0.0, 0.0, 0.0];
        foreach (['n', 'h', 'sp', 'sp2', 'sph'] as $i => $c) $a[$i] += $w * (float)$r[$c];
        unset($a);
    }
    return $out;
}

/** Tellingene siden $since, vektet som kalibreringen hvis $decayNow er satt:
 * [slag][avstand][gruppe][trinn] = [n, h, sp, sp2, sph]. */
function verify_load(\PDO $db, int $since, ?int $decayNow = null): array
{
    verify_schema($db);
    $st = $db->prepare('SELECT day_ts, kind, path, lg, bin, n, h, sp, sp2, sph FROM conf_prob WHERE day_ts >= ?');
    $st->execute([$since]);
    $out = [];
    foreach ($st->fetchAll(\PDO::FETCH_ASSOC) as $r) {
        $w = $decayNow === null ? 1.0 : exp(-max(0, $decayNow - (int)$r['day_ts'] - 43200) / 86400 / CALIB_TAU_D);
        $a = &$out[$r['kind']][$r['path']][(int)$r['lg']][(int)$r['bin']];
        $a ??= [0.0, 0.0, 0.0, 0.0, 0.0];
        foreach (['n', 'h', 'sp', 'sp2', 'sph'] as $i => $c) $a[$i] += $w * (float)$r[$c];
        unset($a);
    }
    return $out;
}

/** Slår sammen trinn fra flere avstander. */
function verify_pool(array $byPath): array
{
    $out = [];
    foreach ($byPath as $bins) {
        foreach ($bins as $bin => $a) {
            $o = $out[$bin] ?? [0.0, 0.0, 0.0, 0.0, 0.0];
            for ($i = 0; $i < 5; $i++) $o[$i] += $a[$i];
            $out[$bin] = $o;
        }
    }
    ksort($out);
    return $out;
}

/** Stigende tilpasning (pool adjacent violators) av [[x, y, vekt], ...] sortert på x. */
function verify_pava(array $pts): array
{
    $blocks = [];
    foreach ($pts as [$x, $y, $w]) {
        $blocks[] = ['xs' => [$x], 'y' => $y, 'w' => $w];
        while (count($blocks) > 1 && $blocks[count($blocks) - 2]['y'] > $blocks[count($blocks) - 1]['y']) {
            $b = array_pop($blocks);
            $a = array_pop($blocks);
            $w2 = $a['w'] + $b['w'];
            $blocks[] = ['xs' => array_merge($a['xs'], $b['xs']), 'y' => ($a['y'] * $a['w'] + $b['y'] * $b['w']) / $w2, 'w' => $w2];
        }
    }
    $out = [];
    foreach ($blocks as $b) foreach ($b['xs'] as $x) $out[] = [$x, $b['y']];
    return $out;
}

/** Som recal_pct, men uten avrunding. */
function verify_interp(array $knots, float $x): float
{
    $n = count($knots);
    if ($x <= $knots[0][0]) return $x + $knots[0][1] - $knots[0][0];
    if ($x >= $knots[$n - 1][0]) return $x + $knots[$n - 1][1] - $knots[$n - 1][0];
    $i = 1;
    while ($knots[$i][0] < $x) $i++;
    [$x0, $y0] = $knots[$i - 1]; [$x1, $y1] = $knots[$i];
    return $x1 > $x0 ? $y0 + ($y1 - $y0) * ($x - $x0) / ($x1 - $x0) : $y1;
}

/** Alle trinnlistene for ett slag, [avstand][gruppe][trinn] → liste av [trinn]. */
function verify_flat(array $byPathLg): array
{
    $out = [];
    foreach ($byPathLg as $g) foreach ($g as $bins) $out[] = $bins;
    return $out;
}

/** Knutepunktene [[x, y], ...] for ett sett trinn. $parent er knutepunktene det trekkes mot
 * (null: «prosenten stemmer»). $shape er trinnene som skal være med (fra det sammenslåtte settet). */
function verify_fit(array $bins, ?array $parent, array $shape): ?array
{
    $pts = [];
    foreach ($shape as $bin => $s) {
        $a = $bins[$bin] ?? null;
        $n = $a ? $a[0] : 0.0;
        $x = $n > 0 ? $a[2] / $n : $s[2] / max($s[0], 1e-9);
        $prior = $parent ? verify_interp($parent, $x) : $x;
        $y = (100 * ($a ? $a[1] : 0.0) + VERIFY_PRIOR_N * $prior) / ($n + VERIFY_PRIOR_N);
        $pts[] = [$x, $y, $n + VERIFY_PRIOR_N];
    }
    if (!$pts) return null;
    usort($pts, fn($a, $b) => $a[0] <=> $b[0]);
    return array_map(fn($p) => [round($p[0], 1), round($p[1], 1)], verify_pava($pts));
}

/** Brier-score (0–1) fra summene. */
function verify_brier(array $a): ?float
{
    return $a[0] > 0 ? ($a[3] / 1e4 - 2 * $a[4] / 100 + $a[1]) / $a[0] : null;
}

/** calibration.json → "recal". */
function verify_recal(\PDO $db, int $now): array
{
    // Per bånd: [slag][avstand][bånd][gruppe][trinn]. $data er det samme slått sammen over båndene.
    $byBand = verify_load_band($db, $now - CALIB_WINDOW_D * 86400, $now);
    $data = [];
    foreach ($byBand as $kind => $paths) {
        foreach ($paths as $pid => $bands) {
            foreach ([0, 1] as $lg) {
                $pooled = verify_pool(array_map(fn($g) => $g[$lg] ?? [], $bands));
                if ($pooled) $data[$kind][$pid][$lg] = $pooled;
            }
        }
    }
    // Vekten i rel: den som har gitt lavest Brier-score, når det er nok data.
    $briers = [];
    foreach (VERIFY_REL_WEIGHTS as $w) {
        $all = verify_pool(verify_flat($data["relw$w"] ?? []));
        $sum = [0.0, 0.0, 0.0, 0.0, 0.0];
        foreach ($all as $a) for ($i = 0; $i < 5; $i++) $sum[$i] += $a[$i];
        if ($sum[0] >= VERIFY_MIN_N) $briers[$w] = verify_brier($sum);
    }
    $relW = $briers ? array_keys($briers, min($briers))[0] : (int)round(100 * REL_HISTORY_WEIGHT);
    $maps = [];
    $mapsBand = [];
    $n = [];
    foreach (['open' => 'open_raw', 'exact' => 'exact_raw', 'rel' => "relw$relW"] as $kind => $src) {
        foreach ([0, 1] as $lg) {
            $pooled = verify_pool(array_map(fn($g) => $g[$lg] ?? [], $data[$src] ?? []));
            $tot = array_sum(array_map(fn($a) => $a[0], $pooled));
            $n[$kind][$lg] = (int)round($tot);
            if ($tot < VERIFY_MIN_N) continue;
            $parent = verify_fit($pooled, null, $pooled);
            foreach (PATHS as $p) {
                $pid = $p['id'];
                $maps[$kind][$pid] ??= [[], []];
                $maps[$kind][$pid][$lg] = verify_fit($data[$src][$pid][$lg] ?? [], $parent, $pooled);
                // Per bånd, trukket mot avstanden: bånd med lite data følger den.
                foreach ($byBand[$src][$pid] ?? [] as $band => $g) {
                    if (!isset($g[$lg])) continue;
                    $mapsBand[$kind][$pid][$band] ??= [[], []];
                    $mapsBand[$kind][$pid][$band][$lg] = verify_fit($g[$lg], $maps[$kind][$pid][$lg], $pooled);
                }
            }
        }
    }
    return [
        'version' => RECAL_VERSION,
        'generated_at' => iso($now),
        'source' => 'Hvor ofte prosentene slo til, siste ' . CALIB_WINDOW_D . ' døgn (lib/verify.php)',
        'lead_groups' => VERIFY_LEAD_GROUPS,
        'near_h' => CONF_RECAL_NEAR_H,
        // n[slag][ledetidsgruppe]: vektede utfall bak justeringen
        'n' => $n,
        'rel_weight' => $relW / 100,
        'rel_brier' => array_map(fn($b) => round($b, 4), $briers),
        // maps[slag][avstand][ledetidsgruppe] = [[prosent fra modellen, prosent det faktisk ble], ...]
        'maps' => $maps ?: new \stdClass(),
        // maps_band[slag][avstand][bånd][ledetidsgruppe]: det samme per bånd (brukes først)
        'maps_band' => $mapsBand ?: new \stdClass(),
    ];
}

// ---------- Rapporten ----------

function verify_summary(array $bins): array
{
    $sum = [0.0, 0.0, 0.0, 0.0, 0.0];
    $rows = [];
    $ece = 0.0;
    foreach ($bins as $bin => $a) {
        if ($a[0] <= 0) continue;
        for ($i = 0; $i < 5; $i++) $sum[$i] += $a[$i];
        $p = $a[2] / $a[0];
        $f = 100 * $a[1] / $a[0];
        $ece += $a[0] * abs($f - $p);
        $rows[] = ['bin' => $bin * VERIFY_BIN_PCT, 'n' => (int)round($a[0]), 'p' => round($p, 1), 'f' => round($f, 1)];
    }
    $n = $sum[0];
    if ($n <= 0) return ['n' => 0];
    $base = $sum[1] / $n;
    $brier = verify_brier($sum);
    $ref = $base * (1 - $base);
    return [
        'n' => (int)round($n),
        'mean_p' => round($sum[2] / $n, 1),      // snitt av prosentene
        'observed' => round(100 * $base, 1),     // hvor ofte det slo til, i %
        'brier' => round($brier, 4),
        'brier_ref' => round($ref, 4),           // Brier-score for å alltid si snittet
        'bss' => $ref > 0 ? round(1 - $brier / $ref, 3) : null,
        'cal_error' => round($ece / $n, 1),      // snittavvik mellom prosent og utfall, i prosentpoeng
        'bins' => $rows,
    ];
}

/** accuracy.json → "reliability". */
function verify_report(\PDO $db, int $now): array
{
    $data = verify_load($db, intdiv($now, 86400) * 86400 - (VERIFY_REPORT_D - 1) * 86400);
    $kinds = [];
    foreach (array_keys($data) as $kind) {
        if (str_starts_with($kind, 'relw')) continue;
        $k = ['all' => verify_summary(verify_pool(verify_flat($data[$kind]))), 'paths' => [], 'lead_groups' => []];
        foreach ($data[$kind] as $pid => $g) $k['paths'][$pid] = verify_summary(verify_pool(array_values($g)));
        foreach ([0, 1] as $lg) $k['lead_groups'][] = verify_summary(verify_pool(array_map(fn($g) => $g[$lg] ?? [], $data[$kind])));
        $kinds[$kind] = $k;
    }
    $weights = [];
    foreach (VERIFY_REL_WEIGHTS as $w) {
        if (!isset($data["relw$w"])) continue;
        $s = verify_summary(verify_pool(verify_flat($data["relw$w"])));
        $weights[] = ['weight' => $w / 100, 'n' => $s['n'], 'brier' => $s['brier'] ?? null, 'bss' => $s['bss'] ?? null];
    }
    return ['days' => VERIFY_REPORT_D, 'bin_pct' => VERIFY_BIN_PCT, 'lead_groups' => VERIFY_LEAD_GROUPS,
        'kinds' => (object)$kinds, 'rel_weights' => $weights];
}

function verify_prune(\PDO $db, int $now): void
{
    verify_schema($db);
    $db->prepare('DELETE FROM conf_prob WHERE day_ts < ?')->execute([$now - VERIFY_KEEP_D * 86400]);
    $db->prepare('DELETE FROM conf_probb WHERE day_ts < ?')->execute([$now - VERIFY_KEEP_D * 86400]);
}
