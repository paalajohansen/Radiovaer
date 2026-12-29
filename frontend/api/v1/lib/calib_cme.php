<?php
/* Hvor godt ENLIL-anslagene fra NASA DONKI treffer (calibration.json "cme").
 *
 * Hver time lagres de ventede CME-ankomstene fra indices.json ("cme", se backend/radiovaer/donki.py)
 * i cme_pred, én rad per CME (eller gruppe CME-er i samme kjøring), alltid med den nyeste kjøringen,
 * og målt Kp per 3-timersblokk i cme_kp (GFZs offisielle Kp når den finnes, ellers NOAAs).
 *
 * Når en ventet ankomst er minst CME_SETTLE_H timer gammel, gjøres den opp: målt sjokk ved jorda
 * eller ikke, tidsfeil (målt − ventet) og høyeste målte Kp fra 3 timer før til CME_WINDOW_H timer
 * etter ankomsten (ventet tid når sjokket uteble). Av de oppgjorte (vekt exp(−alder/CME_TAU_D)):
 *   p_hit    = sjansen for at et ventet treff faktisk kommer, trukket mot CME_P_PRIOR med CME_SHRINK_N
 *   kp_bias  = snittet av (høyeste målte Kp − anslått Kp) for treffene, trukket mot 0 med CME_SHRINK_N
 *   timing   = snitt og snittavvik av tidsfeilen i timer (bare vist, ikke brukt)
 * Timesjobben (static_build) legger p_hit og kp_bias inn i hver ankomst i indices.json: "kp" blir
 * ENLILs anslag + kp_bias, og "p" demper hevingen i model.kp_with_cme til et sjokk er målt.
 */
declare(strict_types=1);

namespace Radiovaer;

const CME_SETTLE_H = 36.0;   // så lenge etter ventet ankomst gjøres anslaget opp
const CME_WINDOW_H = 24.0;   // målt Kp så lenge etter ankomsten
const CME_TAU_D = 365.0;     // CME-er er sjeldne: et år gamle teller fortsatt mye
const CME_KEEP_D = 1100;
const CME_P_PRIOR = 0.7;     // før vi vet noe: ENLIL treffer jorda i omtrent 7 av 10 varslede tilfeller
const CME_SHRINK_N = 4.0;
const CME_BIAS_MAX = 3.0;

function cme_schema(\PDO $db): void
{
    $db->exec('CREATE TABLE IF NOT EXISTS cme_pred (
        cme_key VARCHAR(190) NOT NULL PRIMARY KEY, sim VARCHAR(64), model_time INTEGER, first_seen INTEGER, last_seen INTEGER,
        eta INTEGER NOT NULL, observed INTEGER NULL, kp REAL, kp_90 REAL NULL, kp_135 REAL NULL, kp_180 REAL NULL,
        glancing INTEGER, speed REAL NULL, start INTEGER NULL)');
    $db->exec('CREATE TABLE IF NOT EXISTS cme_kp (ts INTEGER NOT NULL PRIMARY KEY, kp REAL NOT NULL, src VARCHAR(8))');
}

function cme_ts(?string $s): ?int
{
    return $s ? (int)parse_time($s) : null;
}

/** Lagrer ankomstene og målt Kp fra indices.json. Svarer med [ankomster, Kp-blokker]. */
function cme_log(\PDO $db, ?array $live, int $now): array
{
    if (!$live) return [0, 0];
    cme_schema($db);
    $n = 0;
    $keys = [];
    foreach (($live['cme']['arrivals'] ?? []) as $a) {
        if (empty($a['eta']) || empty($a['cmes'])) continue;
        $key = mb_substr(implode(',', $a['cmes']), 0, 190);
        $st = $db->prepare('SELECT first_seen FROM cme_pred WHERE cme_key = ?');
        $st->execute([$key]);
        $first = $st->fetchColumn();
        $db->prepare('REPLACE INTO cme_pred (cme_key, sim, model_time, first_seen, last_seen, eta, observed, kp, kp_90, kp_135, kp_180, glancing, speed, start)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)')->execute([
            $key, $a['simulation'] ?? null, cme_ts($a['model_time'] ?? null), $first !== false ? (int)$first : $now, $now,
            cme_ts($a['eta']), cme_ts($a['observed'] ?? null), (float)($a['kp_raw'] ?? $a['kp']),
            $a['kp_90'] ?? null, $a['kp_135'] ?? null, $a['kp_180'] ?? null, !empty($a['glancing']) ? 1 : 0,
            $a['speed'] ?? null, cme_ts($a['start'] ?? null)]);
        $keys[] = $key;
        $n++;
    }
    // En nyere kjøring har trukket anslaget tilbake (eller slått CME-en sammen med en annen): det
    // gjøres ikke opp. Bare før ventet ankomst, og bare når DONKI faktisk svarte.
    if (isset($live['cme']['arrivals'])) {
        $st = $db->prepare('SELECT cme_key FROM cme_pred WHERE eta > ? AND observed IS NULL');
        $st->execute([$now]);
        foreach (array_diff($st->fetchAll(\PDO::FETCH_COLUMN), $keys) as $gone) {
            $db->prepare('DELETE FROM cme_pred WHERE cme_key = ?')->execute([$gone]);
        }
    }
    // Målt Kp: NOAA først, så GFZ over (offisiell).
    $k = 0;
    $put = $db->prepare('REPLACE INTO cme_kp (ts, kp, src) VALUES (?, ?, ?)');
    foreach (($live['kp_series'] ?? []) as $r) {
        if (empty($r['observed']) || cme_ts($r['time']) > $now) continue;
        $put->execute([cme_ts($r['time']), (float)$r['kp'], 'noaa']);
        $k++;
    }
    foreach (($live['gfz']['kp'] ?? []) as $r) {
        if (cme_ts($r['time']) > $now) continue;
        $put->execute([cme_ts($r['time']), (float)$r['kp'], 'gfz']);
        $k++;
    }
    $db->prepare('DELETE FROM cme_pred WHERE eta < ?')->execute([$now - CME_KEEP_D * 86400]);
    $db->prepare('DELETE FROM cme_kp WHERE ts < ?')->execute([$now - CME_KEEP_D * 86400]);
    return [$n, $k];
}

/** Høyeste målte Kp i blokkene som overlapper [fra, til]; null uten målinger. */
function cme_kp_max(\PDO $db, int $from, int $to): ?float
{
    $st = $db->prepare('SELECT MAX(kp) FROM cme_kp WHERE ts > ? AND ts <= ?');
    $st->execute([$from - 3 * 3600, $to]);
    $v = $st->fetchColumn();
    return $v === null || $v === false ? null : (float)$v;
}

/** Oppgjøret og læringen (calibration.json "cme"). */
function cme_calib_compute(\PDO $db, int $now): array
{
    cme_schema($db);
    $st = $db->prepare('SELECT * FROM cme_pred WHERE eta <= ? ORDER BY eta');
    $st->execute([$now - (int)(CME_SETTLE_H * 3600)]);
    $events = [];
    $wAll = 0.0; $wHit = 0.0; $wBias = 0.0; $sBias = 0.0; $dt = [];
    foreach ($st->fetchAll(\PDO::FETCH_ASSOC) as $r) {
        $eta = (int)$r['eta'];
        $obs = $r['observed'] !== null ? (int)$r['observed'] : null;
        $at = $obs ?? $eta;
        $kmax = cme_kp_max($db, $at, $at + (int)(CME_WINDOW_H * 3600));
        $w = exp(-max(0, $now - $eta) / 86400 / CME_TAU_D);
        $wAll += $w;
        if ($obs !== null) {
            $wHit += $w;
            $dt[] = ($obs - $eta) / 3600;
            if ($kmax !== null) { $sBias += $w * ($kmax - (float)$r['kp']); $wBias += $w; }
        }
        $events[] = ['cmes' => explode(',', $r['cme_key']), 'eta' => iso((float)$eta), 'observed' => $obs ? iso((float)$obs) : null,
            'kp' => (float)$r['kp'], 'kp_measured' => $kmax, 'glancing' => (bool)$r['glancing'],
            'error_h' => $obs !== null ? round(($obs - $eta) / 3600, 1) : null,
            'lead_h' => $r['first_seen'] !== null ? round(($eta - (int)$r['first_seen']) / 3600, 1) : null];
    }
    $pHit = ($wHit + CME_P_PRIOR * CME_SHRINK_N) / ($wAll + CME_SHRINK_N);
    $bias = clamp($sBias / ($wBias + CME_SHRINK_N), -CME_BIAS_MAX, CME_BIAS_MAX);
    $mean = $dt ? array_sum($dt) / count($dt) : null;
    $mae = $dt ? array_sum(array_map('abs', $dt)) / count($dt) : null;
    return [
        'generated_at' => iso((float)$now),
        'n' => count($events), 'n_hit' => count($dt),
        'p_hit' => round($pHit, 3), 'kp_bias' => round($bias, 2),
        'timing_mean_h' => $mean === null ? null : round($mean, 1), 'timing_mae_h' => $mae === null ? null : round($mae, 1),
        'events' => array_slice(array_reverse($events), 0, 30),
    ];
}
