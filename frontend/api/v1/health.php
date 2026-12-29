<?php
/* Helsesjekk for serveren: når dataene sist ble oppdatert, og om timesjobben eller et av stegene
 * feilet. Ingen nøkler, stier eller kallesignaler. Vises på treffsikkerhetssiden.
 *
 *   GET health.php
 *
 * Leser data/status.json (skrevet av timesjobben, backend/radiovaer/serverjobb.py), data/sanity.json
 * (rimelighetssjekken, lib/sanity.php),
 * data/calib/last_run.json og calibration.json (kalibreringen, lib/calib.php), data/voacap/meta.json,
 * alderen på datafilene og lese-API-et, og rapportene fra ringqso (databasen).
 *
 * "status" er det verste av sjekkene: ok, warning eller error. Hver sjekk har id, name, status,
 * message og updated_at (UTC). Unntaket er sjekken "sanity" (tall som ikke henger sammen i
 * prognosen): den er en feil i modellen, ikke i driften, og teller ikke med i "status". Funnene
 * står under "sanity" i svaret (se lib/sanity.php).
 */
declare(strict_types=1);

require __DIR__ . '/lib/calib.php';
require_once __DIR__ . '/lib/ringqso.php';

use Radiovaer as M;

const H_JOB_WARN_S = 75 * 60;      // timesjobben går hver time (xx:07)
const H_JOB_ERROR_S = 150 * 60;    // to kjøringer uteblitt: cron står trolig
const H_RUNNING_MAX_S = 20 * 60;   // en vanlig kjøring tar 2–4 minutter
const H_DATA_WARN_S = 90 * 60;
const H_DATA_ERROR_S = 3 * 3600;
const H_CALIB_RUN_WARN_S = 3 * 3600;
const H_CALIB_WARN_S = 48 * 3600;  // ny kalibrering hvert 20. time
const H_SANITY_WARN_S = 3 * 3600;  // rimelighetssjekken går i timesjobben

/** Sjekkene og samlet status. $now og mappene kan settes i testene. */
function health(string $site, int $now, ?callable $rqso = null): array
{
    $data = "$site/data";
    $checks = [];
    $add = function (string $id, string $name, string $status, string $msg, ?string $at = null) use (&$checks) {
        $checks[] = ['id' => $id, 'name' => $name, 'status' => $status, 'message' => $msg, 'updated_at' => $at];
    };
    $ago = fn(int $s) => $s < 90 ? 'under to minutter' : ($s < 5400 ? round($s / 60) . ' min' : round($s / 3600, 1) . ' timer');
    $age = fn(?string $iso) => $iso ? $now - (int)M\parse_time($iso) : null;

    // Timesjobben.
    $st = M\calib_read_json("$data/status.json");
    if (!$st) {
        $add('job', 'Timesjobben', 'error', 'Finner ikke status.json: timesjobben har ikke kjørt med helsesjekk ennå.');
    } elseif (($st['state'] ?? '') === 'running') {
        $a = $age($st['started_at'] ?? null) ?? PHP_INT_MAX;
        if ($a > H_RUNNING_MAX_S) {
            $add('job', 'Timesjobben', 'error', 'Startet for ' . $ago($a) . ' siden og ble aldri ferdig (hengt eller stoppet).', $st['started_at']);
        } else {
            $add('job', 'Timesjobben', 'ok', 'Kjører nå (startet for ' . $ago($a) . ' siden).', $st['started_at']);
        }
    } else {
        $a = $age($st['finished_at'] ?? null) ?? PHP_INT_MAX;
        $state = $st['state'] ?? '';
        $txt = 'Sist ferdig for ' . $ago($a) . ' siden' . (isset($st['seconds']) ? ' (' . round((float)$st['seconds']) . ' s)' : '');
        if ($a > H_JOB_ERROR_S) {
            $add('job', 'Timesjobben', 'error', "$txt. Har ikke kjørt etter det: sjekk cron på serveren.", $st['finished_at']);
        } elseif ($state === 'failed') {
            $add('job', 'Timesjobben', 'error', "$txt, men feilet: " . rtrim((string)($st['message'] ?? 'ukjent feil'), '. ') . '.', $st['finished_at']);
        } elseif ($a > H_JOB_WARN_S) {
            $add('job', 'Timesjobben', 'warning', "$txt. Forrige time ble hoppet over.", $st['finished_at']);
        } elseif ($state === 'warning') {
            $add('job', 'Timesjobben', 'warning', "$txt, med feil i ett eller flere steg.", $st['finished_at']);
        } else {
            $add('job', 'Timesjobben', 'ok', "$txt.", $st['finished_at']);
        }
    }

    // Stegene i siste kjøring.
    $names = ['fetch' => 'Henting av data', 'validate' => 'WSPR-sjekk av forrige time', 'publish' => 'Utlegging av datafiler',
        'voacap' => 'VOACAP-utregning', 'api_build' => 'Bygging av lese-API', 'sanity' => 'Kjøring av rimelighetssjekken'];
    foreach ($names as $id => $name) {
        $s = $st['steps'][$id] ?? null;
        $last = $st['last_ok'][$id] ?? null;
        $since = $last ? ' Sist i orden for ' . $ago($age($last)) . ' siden.' : '';
        if (!$st) continue;
        if ($s === null) {
            // Rimelighetssjekken kom med senere; status.json fra før den har ikke steget.
            if ($id === 'sanity' && !isset($st['last_ok']['sanity'])) continue;
            if (($st['state'] ?? '') !== 'running') $add("step.$id", $name, 'warning', 'Ble ikke kjørt sist.' . $since, $last);
            continue;
        }
        $msg = isset($s['message']) ? rtrim((string)$s['message'], '. ') : null;
        if ($s['ok'] === true) {
            $add("step.$id", $name, 'ok', 'I orden' . (isset($s['seconds']) ? ' (' . round((float)$s['seconds']) . ' s)' : '') . ($msg ? ": $msg" : '') . '.', $s['at'] ?? null);
        } elseif ($s['ok'] === false) {
            $add("step.$id", $name, $id === 'fetch' ? 'error' : 'warning', 'Feilet: ' . ($msg ?? 'ukjent feil') . '.' . $since, $s['at'] ?? null);
        } else {
            $add("step.$id", $name, 'warning', ($msg ?? 'Ikke fullført') . '.', $s['at'] ?? null);
        }
    }

    // Kildene.
    $src = $st['sources'] ?? [];
    if ($src) {
        $labels = ['noaa' => 'NOAA', 'ionosondes' => 'ionosonder', 'wspr' => 'WSPR', 'spots' => 'RBN/DX-cluster',
            'ovation' => 'OVATION', 'tec' => 'TEC', 'riometer' => 'riometer (Lycksele)'];
        $bad = [];
        $why = [];
        foreach ($src as $k => $v) {
            if (!empty($v['ok'])) continue;
            $bad[] = $labels[$k] ?? $k;
            // Bare årsaken: "Fikk ikke hentet WSPR-spotter: ReadTimeout" → "ReadTimeout".
            if (!empty($v['message'])) $why[] = ($labels[$k] ?? $k) . ': ' . trim((string)preg_replace('/^[^:]*:\s*/', '', (string)$v['message']));
        }
        $part = $src['noaa']['message'] ?? null;
        if ($bad) {
            $add('sources', 'Datakilder', in_array('NOAA', $bad, true) ? 'error' : 'warning', 'Fikk ikke hentet ' . implode(', ', $bad) . ($why ? ' (' . rtrim(implode('; ', $why), '. ') . ')' : '') . '.', $st['steps']['fetch']['at'] ?? null);
        } else {
            $add('sources', 'Datakilder', 'ok', 'Alle hentet' . ($part ? " (NOAA $part)" : '') . '.', $st['steps']['fetch']['at'] ?? null);
        }
    }

    // Alderen på datafilene og lese-API-et (fanger også opp at timesjobben ikke skriver dit den skal).
    foreach (['data' => ["$data/indices.json", 'Romværdata (indices.json)'], 'api' => ["$site/api/v1/index.json", 'Lese-API (index.json)']] as $id => [$f, $name]) {
        $t = @filemtime($f);
        if ($t === false) { $add("fresh.$id", $name, 'error', 'Fila finnes ikke.'); continue; }
        $a = $now - $t;
        $add("fresh.$id", $name, $a > H_DATA_ERROR_S ? 'error' : ($a > H_DATA_WARN_S ? 'warning' : 'ok'),
            'Oppdatert for ' . $ago($a) . ' siden.', M\iso((float)$t));
    }

    // VOACAP-tabellene.
    $meta = M\calib_read_json("$data/voacap/meta.json");
    if (!$meta) {
        $add('voacap', 'VOACAP-tabeller', 'error', 'Finner ikke data/voacap/meta.json.');
    } else {
        $cur = (int)gmdate('Y', $now) === (int)($meta['year'] ?? 0) && (int)gmdate('n', $now) === (int)($meta['month'] ?? 0);
        $add('voacap', 'VOACAP-tabeller', $cur ? 'ok' : 'warning',
            sprintf('Regnet for %04d-%02d med solflekktall %s', $meta['year'] ?? 0, $meta['month'] ?? 0, $meta['ssn'] ?? '?')
            . ($cur ? '.' : ', ikke inneværende måned.'), $meta['generated_at'] ?? null);
    }

    // Kalibreringen.
    $run = M\calib_read_json("$data/calib/last_run.json");
    $cal = M\calib_read_json("$data/calib/calibration.json");
    $calAge = $age($cal['generated_at'] ?? null);
    $calTxt = $cal ? ' Siste kalibrering for ' . $ago($calAge) . ' siden.' : ' Ingen kalibrering ennå.';
    if (!$run) {
        $add('calib', 'Kalibrering', $cal && $calAge <= H_CALIB_WARN_S ? 'ok' : 'warning', 'Ingen status for siste kjøring ennå.' . $calTxt, $cal['generated_at'] ?? null);
    } else {
        $ra = $age($run['time'] ?? null) ?? PHP_INT_MAX;
        $via = ($run['via'] ?? '') === 'cron' ? 'fra cron' : 'fra en prognose';
        if (empty($run['ok'])) {
            $add('calib', 'Kalibrering', 'warning', 'Feilet for ' . $ago($ra) . " siden ($via): " . rtrim((string)($run['message'] ?? 'ukjent feil'), '. ') . '.' . $calTxt, $run['time'] ?? null);
        } elseif ($ra > H_CALIB_RUN_WARN_S || !$cal || $calAge > H_CALIB_WARN_S) {
            $add('calib', 'Kalibrering', 'warning', 'Sist kjørt for ' . $ago($ra) . " siden ($via)." . $calTxt, $run['time'] ?? null);
        } else {
            $add('calib', 'Kalibrering', 'ok', 'Sist kjørt for ' . $ago($ra) . " siden ($via)." . $calTxt, $run['time'] ?? null);
        }
    }

    // Rapportene fra ringqso (report.php).
    $rq = null;
    try {
        $rq = $rqso ? $rqso($now) : rqso_health($now);
    } catch (\Throwable $e) {
        $rq = ['db_ok' => false];
    }
    if ($rq !== null) {
        if (empty($rq['db_ok'])) {
            $add('ringqso', 'Rapporter fra ringqso', 'warning', 'Databasen svarte ikke.');
        } else {
            $fail = (int)($rq['failed_24h'] ?? 0);
            $n = (int)($rq['reports_24h'] ?? 0);
            $last = $rq['last_received'] ?? null;
            $msg = "$n rapporter siste døgn" . ($last ? ', siste for ' . $ago($age($last)) . ' siden' : '')
                . ($fail ? ", $fail avviste kall" : '') . '.';
            $add('ringqso', 'Rapporter fra ringqso', $fail && !(int)($rq['accepted_24h'] ?? 0) ? 'warning' : 'ok', $msg, $last);
        }
    }

    // Rimelighetssjekken: tall i prognosen som ikke henger sammen (lib/sanity.php).
    $san = M\calib_read_json("$data/sanity.json");
    if ($san) {
        $sa = $age($san['time'] ?? null) ?? PHP_INT_MAX;
        $n = (int)($san['total'] ?? 0); $e = (int)($san['errors'] ?? 0);
        $msg = $n === 0 ? 'Fant ingen tall som ikke henger sammen'
            : "Fant $n avvik" . ($e ? ", $e av dem klare feil" : '');
        $msg .= ' (' . (int)($san['checked']['forecasts'] ?? 0) . ' prognoser' . (empty($san['complete']) ? ', stoppet før alt var sjekket' : '') . ').';
        if ($sa > H_SANITY_WARN_S) $msg .= ' Sist kjørt for ' . $ago($sa) . ' siden.';
        $add('sanity', 'Rimelighetssjekk', $e ? 'error' : ($n ? 'warning' : 'ok'), $msg, $san['time'] ?? null);
    }

    $rank = ['ok' => 0, 'warning' => 1, 'error' => 2];
    $worst = 'ok';
    // Funnene i rimelighetssjekken er feil i modellen, ikke i driften: de vises, men teller ikke med i status.
    $ops = array_values(array_filter($checks, fn($c) => $c['id'] !== 'sanity'));
    foreach ($ops as $c) if ($rank[$c['status']] > $rank[$worst]) $worst = $c['status'];
    $bad = array_values(array_filter($ops, fn($c) => $c['status'] !== 'ok'));
    $summary = $worst === 'ok' ? 'Alt virker.' : implode(' ', array_map(fn($c) => $c['name'] . ': ' . $c['message'], array_slice($bad, 0, 3)));

    return ['time' => M\iso((float)$now), 'status' => $worst, 'summary' => $summary, 'checks' => $checks,
        'job' => $st ? array_intersect_key($st, array_flip(['started_at', 'finished_at', 'seconds', 'state', 'message', 'steps', 'sources', 'last_ok', 'history'])) : null,
        'calib' => ['last_run' => $run, 'generated_at' => $cal['generated_at'] ?? null, 'groups' => $cal['groups'] ?? null],
        'voacap' => $meta ? array_intersect_key($meta, array_flip(['generated_at', 'year', 'month', 'ssn'])) : null,
        'ringqso' => $rq,
        'sanity' => $san ? array_intersect_key($san, array_flip(['time', 'seconds', 'complete', 'checked', 'rules', 'total', 'errors', 'cases', 'by_rule', 'findings', 'history'])) : null];
}

/** Rapportene og avviste kall siste døgn, eller null uten databaseoppsett. */
function rqso_health(int $now): ?array
{
    $db = M\rqso_db(false);
    if (!$db) return null;
    $since = $now - 86400;
    $q = $db->prepare('SELECT SUM(code < 300) AS ok, SUM(code >= 400) AS bad FROM rqso_attempts WHERE ts >= ?');
    $q->execute([$since]);
    $a = $q->fetch(\PDO::FETCH_ASSOC) ?: [];
    $q = $db->prepare('SELECT COUNT(*) AS n, MAX(received) AS last FROM rqso_reports WHERE received >= ?');
    $q->execute([$since]);
    $r = $q->fetch(\PDO::FETCH_ASSOC) ?: [];
    $last = $db->query('SELECT MAX(received) FROM rqso_reports')->fetchColumn();
    return ['db_ok' => true, 'reports_24h' => (int)($r['n'] ?? 0), 'accepted_24h' => (int)($a['ok'] ?? 0),
        'failed_24h' => (int)($a['bad'] ?? 0), 'last_received' => $last ? M\iso((float)$last) : null];
}

if (realpath($_SERVER['SCRIPT_FILENAME'] ?? '') === __FILE__) {
    $site = realpath(__DIR__ . '/../..') ?: __DIR__ . '/../..';
    header('Content-Type: application/json; charset=utf-8');
    header('Cache-Control: no-cache');
    header('Access-Control-Allow-Origin: *');
    echo json_encode(health($site, time()), JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_PRESERVE_ZERO_FRACTION | JSON_PRETTY_PRINT);
}
