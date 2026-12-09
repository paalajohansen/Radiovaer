<?php
/* Kalibrering av modellen mot WSPR over tid.
 *
 * Hver time (calib_cron.php, startet av cron på serveren):
 *   1. Henter WSPR-spotter for forrige hele time fra wspr.live, gruppert etter
 *      senderens 4-tegns lokator, bånd og avstand (som validate.py).
 *   2. Regner ut modellens prognose for samme sted og time, både uten og med
 *      kalibreringen, og lagrer målt og modellert SNR og rating i MariaDB.
 *   3. Skriver data/calib/accuracy.json (treffsikkerhet per døgn og bånd).
 * Én gang i døgnet regnes data/calib/calibration.json ut på nytt fra de siste
 * ukenes data. Den leses av modellen (model.py, model.js og model.php).
 *
 * Kalibreringen er en SNR-korreksjon i dB per avstand, bånd, lokal soltid
 * (8 blokker), geomagnetisk sone (3) og Kp (rolig/urolig). Den regnes som et
 * vektet snitt av (målt − modellert SNR), der nyere dager teller mest
 * (CALIB_TAU_D), og hver finere oppdeling trekkes mot den grovere når den har
 * lite data (CALIB_SHRINK). Den flytter seg høyst calib_step() dB per døgn: CALIB_MAX_STEP
 * med lite data, opp mot CALIB_FAST_STEP når avstanden og båndet har mye (målet er da et
 * glidende snitt over uker, så det hopper ikke fra dag til dag), og aldri mer enn
 * CALIB_MAX_DB fra modellen.
 *
 * WSPR ser bare signaler som kom gjennom (ned til −28 dB i 2500 Hz). Grupper der
 * modellen venter et signal nær den grensen, brukes derfor ikke til å regne ut
 * korreksjonen: der ville de svake signalene som ikke ble hørt, mangle, og
 * snittet bli for høyt.
 *
 * Spotter fra PSKReporter og RBN har ukjent effekt. De brukes til SNR-korreksjonen etter at
 * hver stasjons typiske nivå er lært og trukket fra (lib/stations.php), med halv vekt.
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/model.php';
require_once __DIR__ . '/wspr.php';
require_once __DIR__ . '/confidence.php';
require_once __DIR__ . '/stations.php';
require_once __DIR__ . '/calib_dist.php';

const CALIB_VERSION = 1;
const CALIB_MIN_SPOTS = 3;
const CALIB_MAX_GROUPS = 400;
const CALIB_BACKFILL_H = 6;      // så mange timer bakover tas igjen hvis cron har stått
const CALIB_LAG_S = 8 * 60;      // spotter kommer inn noen minutter etter timen; RBN/DX-cluster har bare siste time
const CALIB_WINDOW_D = 42;       // dager som brukes til korreksjonen
const CALIB_TAU_D = 14.0;        // vekt exp(−alder/τ): siste par uker teller mest (følger årstiden)
const CALIB_SHRINK = 8.0;        // «grupper» som trekker en celle mot nivået over
const CALIB_MAX_STEP = 2.0;      // dB endring per døgn med lite data
const CALIB_FAST_STEP = 8.0;     // ... og med mye data (vekten for avstand og bånd)
const CALIB_FAST_W = 20.0;       // halvveis mellom dem ved så mye vekt
const CALIB_MAX_DB = 15.0;       // største korreksjon
const CALIB_RESID_MAX = 25.0;    // enkeltavvik kuttes her, så én rar gruppe ikke drar
const CALIB_FLOOR_DB = -28.0;    // WSPR-dekoding, dB i 2500 Hz
const CALIB_CENSOR_MARGIN = 8.0; // modellen må vente minst så mye over grensen
const CALIB_EVERY_S = 20 * 3600; // ny korreksjon når den forrige er eldre enn dette
const CALIB_KEEP_D = 400;        // rådata eldre enn dette slettes (litt over ett år, for årstidene)
const CALIB_ACCURACY_D = 60;

// ---------- Database ----------

/** Hvor databaseoppsettet ligger: RADIOVAER_DB_INI, ellers lib/db.php (skrives av publiseringen
 * fra GitHub-secrets RADIOVAER_DB_*), ellers ~/.radiovaer-db.ini for brukeren som kjører PHP
 * (på webserveren: eieren av filene, siden HOME ofte mangler der). */
function calib_db_ini(): string
{
    $env = getenv('RADIOVAER_DB_INI');
    if ($env) return $env;
    if (is_file(__DIR__ . '/db.php')) return __DIR__ . '/db.php';
    $home = getenv('HOME') ?: '';
    if (!$home && function_exists('posix_getpwuid')) {
        $home = (posix_getpwuid(posix_geteuid())['dir'] ?? '') ?: (posix_getpwuid((int)fileowner(__FILE__))['dir'] ?? '');
    }
    return rtrim((string)$home, '/') . '/.radiovaer-db.ini';
}

/** Kobler til databasen fra en ini-fil med host, port, name, user og password (eller dsn),
 * eller en .php-fil som svarer med de samme nøklene som en array. */
function calib_db(string $iniFile): \PDO
{
    $c = str_ends_with($iniFile, '.php') ? (is_file($iniFile) ? include $iniFile : null) : @parse_ini_file($iniFile);
    if (!$c) throw new \RuntimeException("Fant ikke databaseoppsettet i $iniFile");
    $dsn = $c['dsn'] ?? sprintf('mysql:host=%s;port=%d;dbname=%s;charset=utf8mb4',
        $c['host'] ?? 'localhost', (int)($c['port'] ?? 3306), $c['name']);
    $db = new \PDO($dsn, $c['user'] ?? null, $c['password'] ?? null, [\PDO::ATTR_ERRMODE => \PDO::ERRMODE_EXCEPTION]);
    calib_schema($db);
    return $db;
}

function calib_schema(\PDO $db): void
{
    // Samme SQL for MariaDB og SQLite (testene).
    $db->exec('CREATE TABLE IF NOT EXISTS calib_obs (
        ts INTEGER NOT NULL, src VARCHAR(8) NOT NULL, band VARCHAR(4) NOT NULL, path VARCHAR(4) NOT NULL, loc VARCHAR(4) NOT NULL,
        lat REAL, lon REAL, km REAL, n INTEGER, tx INTEGER, rx INTEGER, pwr REAL, snr_meas REAL,
        kp REAL, nc REAL, blk INTEGER, zone INTEGER, kpc INTEGER,
        snr_model REAL NULL, snr_off REAL, muf REAL, r_meas INTEGER, r_model INTEGER, r_cal INTEGER,
        snr_norm REAL NULL, n_norm INTEGER NULL,
        PRIMARY KEY (ts, src, band, path, loc))');
    // Tabeller fra før stasjonsnivåene: legg til kolonnene for normalisert SNR.
    try {
        $db->query('SELECT snr_norm FROM calib_obs LIMIT 1');
    } catch (\PDOException $e) {
        $db->exec('ALTER TABLE calib_obs ADD COLUMN snr_norm REAL NULL');
        $db->exec('ALTER TABLE calib_obs ADD COLUMN n_norm INTEGER NULL');
    }
    stations_schema($db);
    $db->exec('CREATE TABLE IF NOT EXISTS calib_hours (ts INTEGER NOT NULL, src VARCHAR(8) NOT NULL,
        groups INTEGER, done_at INTEGER, PRIMARY KEY (ts, src))');
    $db->exec('CREATE TABLE IF NOT EXISTS calib_runs (ts INTEGER NOT NULL PRIMARY KEY, groups INTEGER, body TEXT)');
}

// ---------- WSPR-grupper for én time ----------

function calib_query(int $start, int $end): string
{
    $fmt = 'Y-m-d H:i:s';
    $cls = implode(', ', array_map(fn($p, $r) => "distance BETWEEN {$r[0]} AND {$r[1]}, '$p'",
        array_keys(WSPR_PATH_KM), WSPR_PATH_KM));
    $bands = implode(',', array_keys(WSPR_BAND_CODES));
    return 'SELECT band, substring(tx_loc, 1, 4) AS loc, avg(tx_lat) AS lat, avg(tx_lon) AS lon, '
        . "multiIf($cls, '') AS path, count() AS n, uniqExact(tx_sign) AS tx, uniqExact(rx_sign) AS rx, "
        . 'quantileExact(0.5)(toInt16(snr) + 84 - toInt16(power)) AS snr, '
        . 'quantileExact(0.5)(power) AS pwr, avg(distance) AS km '
        . "FROM wspr.rx WHERE time >= '" . gmdate($fmt, $start) . "' AND time < '" . gmdate($fmt, $end) . "' "
        . "AND band IN ($bands) AND power BETWEEN 20 AND 50 AND path != '' "
        . 'GROUP BY band, loc, path HAVING n >= ' . CALIB_MIN_SPOTS
        . ' ORDER BY n DESC LIMIT ' . CALIB_MAX_GROUPS . ' FORMAT JSON';
}

function calib_parse(array $data): array
{
    $out = [];
    foreach ($data['data'] ?? [] as $r) {
        $band = WSPR_BAND_CODES[(int)$r['band']] ?? null;
        if ($band === null || !isset(WSPR_PATH_KM[$r['path']]) || !preg_match('/^[A-R]{2}[0-9]{2}$/', (string)$r['loc'])) continue;
        $out[] = ['band' => $band, 'loc' => $r['loc'], 'lat' => (float)$r['lat'], 'lon' => (float)$r['lon'],
            'path' => $r['path'], 'n' => (int)$r['n'], 'tx' => (int)$r['tx'], 'rx' => (int)$r['rx'],
            'snr' => (float)$r['snr'], 'pwr' => (float)$r['pwr'], 'km' => (float)$r['km']];
    }
    return $out;
}

function calib_fetch(int $hour): ?array
{
    $body = http_get(WSPR_URL . '?query=' . rawurlencode(calib_query($hour, $hour + 3600)), 60);
    $data = $body === null ? null : json_decode($body, true);
    return is_array($data) && isset($data['data']) ? calib_parse($data) : null;
}

/** Kildene som logges. Hver kilde er en funksjon som får starten på en hel time (Unix-sekunder)
 * og svarer med grupper, eller null hvis kilden ikke svarte (timen prøves da igjen senere).
 * En gruppe er spotter fra én 4-tegns lokator på ett bånd og én avstand:
 *   band ('20m'), loc ('JO59'), lat, lon (stedet modellen regnes for), path ('nvis'|'eu'|'dx'),
 *   n (spotter), tx, rx (antall stasjoner), km (snittavstand),
 *   snr: median SNR i dB-Hz omregnet til 100 W, pwr: senderens median effekt i dBm.
 * En kilde som ikke kjenner effekten (f.eks. PSKReporter eller RBN), setter pwr til null og
 * snr til median SNR i dB-Hz slik den ble målt, og legger ved pairs: [sender, mottaker, dB-Hz]
 * per stasjonspar. Da læres stasjonenes typiske nivå (lib/stations.php), og når de er kjent,
 * får gruppen normalisert SNR (snr_norm) som brukes i SNR-korreksjonen. */
function calib_sources(): array
{
    $sources = ['wspr' => __NAMESPACE__ . '\calib_fetch'];
    // Flere kilder (RBN, DX-cluster, PSK Reporter) fra lib/spots.php når den finnes.
    if (is_file(__DIR__ . '/spots.php')) {
        require_once __DIR__ . '/spots.php';
        if (function_exists(__NAMESPACE__ . '\spots_calib_sources')) $sources += spots_calib_sources();
    }
    return $sources;
}

// ---------- Modellen for gruppene ----------

function calib_read_json(string $path): ?array
{
    $s = @file_get_contents($path);
    $d = $s === false ? null : json_decode($s, true);
    return is_array($d) ? $d : null;
}

/** Dataene prognosen bygger på, som i forecast.php (men uten WSPR-justeringen og observert Es,
 * som selv bygger på spottene). */
function calib_inputs(string $dataDir): ?array
{
    $live = calib_read_json("$dataDir/indices.json");
    if (!$live) return null;
    $meta = calib_read_json("$dataDir/voacap/meta.json");
    $stations = calib_read_json("$dataDir/ionosondes.json")['stations'] ?? [];
    return [
        'dir' => $dataDir,
        'sfi' => (float)$live['sfi'],
        'kpAt' => kp_with_estimate(kp_from_series($live['kp_series'] ?? [], (float)$live['kp_now']), $live['kp_estimate'] ?? null),
        'events' => ['xray' => $live['xray']['flux'] ?? null, 'protons' => $live['protons']['flux'] ?? null],
        'stations' => $stations,
        // TEC-kartet fra GNSS, som i forecast.php (her bare timesjobbens fil).
        'tec' => tec_field(calib_read_json("$dataDir/tec.json"), $stations),
        'meta' => $meta,
        'vsfi' => $meta ? sfi_from_ssn((float)$meta['ssn']) : null,
        'rows' => [],
    ];
}

function calib_voacap(array &$in, float $lat): ?array
{
    $meta = $in['meta'];
    if (!$meta) return null;
    $lats = $meta['lats'];
    $lo = $lats[0]; $hi = $lats[count($lats) - 1];
    foreach ($lats as $l) if ($l <= $lat) $lo = $l;
    for ($i = count($lats) - 1; $i >= 0; $i--) if ($lats[$i] >= $lat) $hi = $lats[$i];
    $pick = ($lo === $hi || $lat < $lats[0]) ? [$lo] : ($lat > $lats[count($lats) - 1] ? [$hi] : [$lo, $hi]);
    $rows = [];
    foreach ($pick as $l) {
        if (!array_key_exists($l, $in['rows'])) $in['rows'][$l] = calib_read_json("{$in['dir']}/voacap/lat$l.json");
        if (!$in['rows'][$l]) return null;
        $rows[] = $in['rows'][$l];
    }
    return $rows;
}

/** Legger modellens SNR og rating (uten og med kalibreringen) på hver gruppe. */
function calib_compare(array $groups, int $hour, array &$in, ?array $cal): array
{
    $t = $hour + 1800; // midt i timen
    $kp = ($in['kpAt'])((float)$t);
    $cache = [];
    $out = [];
    foreach ($groups as $g) {
        // Uten SNR (f.eks. DX-cluster) kan ratingen ikke sammenlignes; slike grupper logges ikke ennå.
        if (!isset($g['snr']) || !is_numeric($g['snr'])) continue;
        $g['snr'] = (float)$g['snr'];
        $key = $g['loc'];
        if (!isset($cache[$key])) {
            $rows = calib_voacap($in, $g['lat']);
            $vc = $rows ? voacap_at($g['lat'], $g['lon'], $rows) : null;
            $nc = nowcast_paths($g['lat'], $g['lon'], (float)$t, $in['stations'], $in['sfi'], $in['kpAt'], $in['tec'] ?? null);
            $corr = array_map(fn($n) => $n['factor'], $nc);
            $measured = array_keys(array_filter($nc, fn($n) => count($n['stations']) > 0 || !empty($n['tec'])));
            $args = [$g['lat'], $g['lon'], (float)$t, 1, $in['sfi'], $in['kpAt'], $corr, $vc,
                $vc ? $in['vsfi'] : null, $in['events'], $measured, 30];
            $raw = forecast(...array_merge($args, [null, true]))[0];
            $calf = $cal && $vc ? forecast(...array_merge($args, [$cal, false]))[0] : $raw;
            $cache[$key] = ['raw' => $raw, 'cal' => $calf, 'nc' => $corr,
                'offs' => $vc ? calibration_offsets($cal, $g['lat'], $g['lon'], (float)$t, $kp) : [],
                'cell' => calibration_cell($g['lat'], $g['lon'], (float)$t, $kp)];
        }
        $c = $cache[$key];
        $pr = $c['raw']['paths'][$g['path']];
        $snrModel = $pr['snr'][$g['band']] ?? null;
        $out[] = $g + [
            'ts' => $hour, 'kp' => $kp, 'nc' => $c['nc'][$g['path']],
            'blk' => $c['cell'][0], 'zone' => $c['cell'][1], 'kpc' => $c['cell'][2],
            'snr_model' => $snrModel, 'snr_off' => (float)($c['offs'][$g['path']][$g['band']] ?? 0.0),
            'muf' => $pr['muf'], 'r_meas' => snr_rate($g['snr']), 'pwr' => $g['pwr'] ?? null,
            'r_model' => $pr['bands'][$g['band']]['rating'],
            'r_cal' => $c['cal']['paths'][$g['path']]['bands'][$g['band']]['rating'],
        ];
    }
    return $out;
}

function calib_store(\PDO $db, int $hour, string $src, array $rows): void
{
    $cols = ['ts', 'src', 'band', 'path', 'loc', 'lat', 'lon', 'km', 'n', 'tx', 'rx', 'pwr', 'snr_meas', 'kp', 'nc',
        'blk', 'zone', 'kpc', 'snr_model', 'snr_off', 'muf', 'r_meas', 'r_model', 'r_cal', 'snr_norm', 'n_norm'];
    $db->beginTransaction();
    $st = $db->prepare('REPLACE INTO calib_obs (' . implode(',', $cols) . ') VALUES (' . implode(',', array_fill(0, count($cols), '?')) . ')');
    foreach ($rows as $r) {
        $r['snr_meas'] = $r['snr'];
        $r['src'] = $src;
        $r['snr_norm'] = $r['snr_norm'] ?? null;
        $r['n_norm'] = $r['n_norm'] ?? null;
        $st->execute(array_map(fn($c) => $r[$c], $cols));
    }
    $db->prepare('REPLACE INTO calib_hours (ts, src, groups, done_at) VALUES (?, ?, ?, ?)')
        ->execute([$hour, $src, count($rows), time()]);
    $db->commit();
}

/** Logger timene som mangler for hver kilde (høyst CALIB_BACKFILL_H bakover).
 * Svarer med ["kilde time" => antall grupper]. */
function calib_log(\PDO $db, string $dataDir, int $now, ?array $cal, ?array $sources = null): array
{
    $sources = $sources ?? calib_sources();
    $last = intdiv($now - CALIB_LAG_S, 3600) * 3600 - 3600;
    $want = [];
    for ($k = CALIB_BACKFILL_H - 1; $k >= 0; $k--) $want[] = $last - $k * 3600;
    $in = '(' . implode(',', $want) . ')';
    $inputs = null;
    $out = [];
    foreach ($sources as $src => $fetch) {
        $st = $db->prepare("SELECT ts FROM calib_hours WHERE src = ? AND ts IN $in");
        $st->execute([$src]);
        $done = array_map('intval', $st->fetchAll(\PDO::FETCH_COLUMN));
        $learn = in_array($src, STATION_SOURCES, true);
        $acc = null;
        foreach (array_diff($want, $done) as $hour) {
            $groups = $fetch($hour);
            if ($groups === null) continue; // kilden svarte ikke; prøves igjen neste time
            $inputs = $inputs ?? calib_inputs($dataDir);
            if (!$inputs) return $out;
            $rows = calib_compare($groups, $hour, $inputs, $cal);
            $dirty = [];
            if ($learn) {
                $acc = $acc ?? stations_load($db, $src);
                $rows = stations_learn($acc, $rows, $src, $hour, $dirty);
            }
            calib_store($db, $hour, $src, $rows);
            // Prognosene fram i tid for de samme senderne, og oppgjør av dem som gjaldt denne timen (confidence.php).
            if ($src === CONF_SOURCE) conf_log($db, $hour, $rows, $inputs, $cal);
            stations_save($db, $src, $acc ?? [], $dirty);
            $out["$src " . gmdate('Y-m-d H', $hour)] = count($rows);
        }
    }
    return $out;
}

// ---------- Korreksjonen ----------

/** Bare grupper der modellen venter et signal godt over det WSPR kan høre, sier noe om snittet. */
function calib_usable(float $snrModel, float $off, float $pwr): bool
{
    $floor = CALIB_FLOOR_DB + 84 - $pwr; // dB-Hz ved 100 W
    return $snrModel + $off >= $floor + CALIB_CENSOR_MARGIN;
}

function calib_prev_offset(?array $prev, string $path, string $band, int $blk, int $zone, int $kpc): float
{
    return (float)($prev['snr'][$path][$band][$blk][$zone][$kpc] ?? 0.0);
}

/** Største endring per døgn for en avstand og et bånd med vekt $w (vektede WSPR-grupper). */
function calib_step(float $w): float
{
    return CALIB_MAX_STEP + (CALIB_FAST_STEP - CALIB_MAX_STEP) * $w / ($w + CALIB_FAST_W);
}

/** Ny kalibrering fra observasjonene. $obs gir rader med ts, path, band, blk, zone, kpc, pwr,
 * snr_meas, snr_model og eventuelt snr_norm. Rader med kjent effekt (WSPR) brukes med full
 * vekt; rader uten effekt, men med normalisert SNR (PSKReporter og RBN, se lib/stations.php),
 * med vekt CALIB_SPOT_WEIGHT. Der er de svake signalene alt sjekket per stasjonspar. */
function calib_compute(iterable $obs, ?array $prev, int $now): array
{
    $acc = []; // nivå => nøkkel => [vekt, vektet sum]
    $used = 0; $skipped = 0; $usedSpots = 0;
    foreach ($obs as $o) {
        if ($o['snr_model'] === null) continue;
        $norm = $o['snr_norm'] ?? null;
        if ($o['pwr'] === null && $norm === null) continue;
        $path = (string)$o['path']; $band = (string)$o['band'];
        $blk = (int)$o['blk']; $zone = (int)$o['zone']; $kpc = (int)$o['kpc'];
        $model = (float)$o['snr_model'];
        if ($o['pwr'] !== null) {
            if (!calib_usable($model, calib_prev_offset($prev, $path, $band, $blk, $zone, $kpc), (float)$o['pwr'])) {
                $skipped++;
                continue;
            }
            $meas = (float)$o['snr_meas'];
            $w = 1.0;
            $used++;
        } else {
            $meas = (float)$norm;
            $w = CALIB_SPOT_WEIGHT;
            $usedSpots++;
        }
        $w *= exp(-max(0, $now - (int)$o['ts']) / 86400 / CALIB_TAU_D);
        $r = clamp($meas - $model, -CALIB_RESID_MAX, CALIB_RESID_MAX);
        $keys = ["$path|$band", "$path|$band|$blk", "$path|$band|$blk|$zone", "$path|$band|$blk|$zone|$kpc"];
        foreach ($keys as $lvl => $k) {
            $acc[$lvl][$k][0] = ($acc[$lvl][$k][0] ?? 0.0) + $w;
            $acc[$lvl][$k][1] = ($acc[$lvl][$k][1] ?? 0.0) + $w * $r;
        }
    }
    $shrink = function (float $parent, ?array $a): float {
        if (!$a) return $parent;
        return $parent + ($a[1] - $a[0] * $parent) / ($a[0] + CALIB_SHRINK);
    };
    $snr = []; $summary = [];
    $nb = intdiv(24, CALIB_BLOCK_H);
    foreach (PATHS as $p) {
        $path = $p['id'];
        foreach (voacap_bands() as $b) {
            $band = $b['name'];
            $e0 = $shrink(0.0, $acc[0]["$path|$band"] ?? null);
            $step = calib_step($acc[0]["$path|$band"][0] ?? 0.0);
            $cells = [];
            $sum = 0.0;
            for ($blk = 0; $blk < $nb; $blk++) {
                $e1 = $shrink($e0, $acc[1]["$path|$band|$blk"] ?? null);
                for ($zone = 0; $zone <= count(CALIB_ZONES); $zone++) {
                    $e2 = $shrink($e1, $acc[2]["$path|$band|$blk|$zone"] ?? null);
                    for ($kpc = 0; $kpc < 2; $kpc++) {
                        $target = $shrink($e2, $acc[3]["$path|$band|$blk|$zone|$kpc"] ?? null);
                        $old = calib_prev_offset($prev, $path, $band, $blk, $zone, $kpc);
                        $v = $old + clamp($target - $old, -$step, $step);
                        $v = round(clamp($v, -CALIB_MAX_DB, CALIB_MAX_DB), 1);
                        $cells[$blk][$zone][$kpc] = $v;
                        $sum += $v;
                    }
                }
            }
            $snr[$path][$band] = $cells;
            $a0 = $acc[0]["$path|$band"] ?? [0.0, 0.0];
            $summary[$path][$band] = ['weight' => round($a0[0], 1), 'target' => round($e0, 1),
                'mean' => round($sum / ($nb * (count(CALIB_ZONES) + 1) * 2), 1)];
        }
    }
    return [
        'version' => CALIB_VERSION,
        'generated_at' => iso($now),
        'source' => 'Spotter med kjent effekt (WSPR fra wspr.live), og PSKReporter og RBN normalisert med '
            . 'stasjonenes typiske nivå (halv vekt), siste ' . CALIB_WINDOW_D . ' døgn',
        'groups' => $used, 'groups_spots' => $usedSpots, 'spot_weight' => CALIB_SPOT_WEIGHT, 'skipped_weak' => $skipped,
        'block_hours' => CALIB_BLOCK_H, 'zones' => CALIB_ZONES, 'kp_split' => CALIB_KP_SPLIT,
        'max_step_db' => CALIB_MAX_STEP, 'fast_step_db' => CALIB_FAST_STEP, 'fast_weight' => CALIB_FAST_W,
        'max_db' => CALIB_MAX_DB,
        'summary' => $summary,
        // snr[avstand][bånd][soltidsblokk][sone][kp-klasse] i dB
        'snr' => $snr,
    ];
}

function calib_rows(\PDO $db, int $since): \Generator
{
    $st = $db->prepare('SELECT ts, path, band, blk, zone, kpc, pwr, snr_meas, snr_model, snr_norm FROM calib_obs
        WHERE ts >= ? AND snr_model IS NOT NULL AND (pwr IS NOT NULL OR snr_norm IS NOT NULL)');
    $st->execute([$since]);
    while ($r = $st->fetch(\PDO::FETCH_ASSOC)) yield $r;
}

// ---------- Treffsikkerhet ----------

function calib_accuracy(\PDO $db, int $now, ?array $cal): array
{
    $floor = CALIB_FLOOR_DB + 84 + CALIB_CENSOR_MARGIN;
    // Samme utvalg for begge SNR-avvikene: grupper der det kalibrerte signalet ventes godt over grensen
    // (WSPR), og grupper med normalisert SNR (PSKReporter og RBN, der det er sjekket per stasjonspar).
    $use = "snr_model IS NOT NULL AND ((pwr IS NOT NULL AND snr_model + snr_off >= $floor - pwr) OR snr_norm IS NOT NULL)";
    $meas = 'COALESCE(snr_norm, snr_meas)';
    $sel = "COUNT(*) AS groups, SUM(n) AS spots,
        SUM(CASE WHEN r_model = r_meas THEN 1 ELSE 0 END) AS hit_raw,
        SUM(CASE WHEN r_cal = r_meas THEN 1 ELSE 0 END) AS hit_cal,
        SUM(CASE WHEN ABS(r_model - r_meas) <= 1 THEN 1 ELSE 0 END) AS w1_raw,
        SUM(CASE WHEN ABS(r_cal - r_meas) <= 1 THEN 1 ELSE 0 END) AS w1_cal,
        SUM(r_model - r_meas) AS bias_raw, SUM(r_cal - r_meas) AS bias_cal,
        SUM(CASE WHEN $use THEN 1 ELSE 0 END) AS snr_n,
        SUM(CASE WHEN $use THEN ABS($meas - snr_model) ELSE 0 END) AS mae_raw,
        SUM(CASE WHEN $use THEN ABS($meas - snr_model - snr_off) ELSE 0 END) AS mae_cal,
        SUM(CASE WHEN $use THEN $meas - snr_model ELSE 0 END) AS err_raw,
        SUM(CASE WHEN $use THEN $meas - snr_model - snr_off ELSE 0 END) AS err_cal";
    $fmt = function (array $r): array {
        $n = (int)$r['groups'];
        $m = (int)$r['snr_n'];
        $q = fn($k) => $n ? round((float)$r[$k] / $n, 3) : null;
        $s = fn($k) => $m ? round((float)$r[$k] / $m, 1) : null;
        return ['groups' => $n, 'spots' => (int)$r['spots'],
            'hit_raw' => $q('hit_raw'), 'hit_cal' => $q('hit_cal'),
            'within1_raw' => $q('w1_raw'), 'within1_cal' => $q('w1_cal'),
            'bias_raw' => $q('bias_raw'), 'bias_cal' => $q('bias_cal'),
            'snr_groups' => $m, 'mae_raw' => $s('mae_raw'), 'mae_cal' => $s('mae_cal'),
            'snr_err_raw' => $s('err_raw'), 'snr_err_cal' => $s('err_cal')];
    };
    $since = intdiv($now, 86400) * 86400 - (CALIB_ACCURACY_D - 1) * 86400;
    $days = [];
    $st = $db->prepare("SELECT ts - (ts % 86400) AS d, $sel FROM calib_obs WHERE ts >= ? GROUP BY ts - (ts % 86400) ORDER BY d");
    $st->execute([$since]);
    foreach ($st->fetchAll(\PDO::FETCH_ASSOC) as $r) $days[] = ['day' => gmdate('Y-m-d', (int)$r['d'])] + $fmt($r);
    $since14 = $now - 14 * 86400;
    $bands = [];
    $st = $db->prepare("SELECT path, band, $sel FROM calib_obs WHERE ts >= ? GROUP BY path, band");
    $st->execute([$since14]);
    foreach ($st->fetchAll(\PDO::FETCH_ASSOC) as $r) $bands[$r['path']][$r['band']] = $fmt($r);
    $st = $db->prepare("SELECT $sel FROM calib_obs WHERE ts >= ?");
    $st->execute([$since14]);
    $total = $fmt($st->fetch(\PDO::FETCH_ASSOC));
    $sources = [];
    $st = $db->prepare("SELECT src, $sel FROM calib_obs WHERE ts >= ? GROUP BY src");
    $st->execute([$since14]);
    foreach ($st->fetchAll(\PDO::FETCH_ASSOC) as $r) $sources[$r['src']] = $fmt($r);
    $first = $db->query('SELECT MIN(ts) FROM calib_obs')->fetchColumn();
    return [
        'generated_at' => iso($now),
        'source' => 'Spotter (' . implode(', ', array_keys(calib_sources())) . ') sammenlignet med prognosen time for time',
        'first_hour' => $first ? iso((int)$first) : null,
        'hours' => (int)$db->query('SELECT COUNT(*) FROM calib_hours')->fetchColumn(),
        'days' => $days,
        'last14' => ['all' => $total, 'paths' => $bands, 'sources' => $sources],
        'calibration' => $cal ? ['generated_at' => $cal['generated_at'], 'groups' => $cal['groups'],
            'groups_spots' => $cal['groups_spots'] ?? 0, 'summary' => $cal['summary'] ?? null] : null,
        'stations' => calib_station_counts($db, $now),
    ];
}

/** Hvor mange stasjoner per kilde som har kjent nivå (nok historikk). */
function calib_station_counts(\PDO $db, int $now): array
{
    $out = [];
    foreach (STATION_SOURCES as $src) {
        $n = ['t' => 0, 'r' => 0];
        foreach (stations_load($db, $src) as $role => $calls) {
            foreach ($calls as $bands) if (station_level($bands, $now)['w'] >= STATION_MIN_W) $n[$role]++;
        }
        $out[$src] = ['tx' => $n['t'], 'rx' => $n['r']];
    }
    return $out;
}

// ---------- Alt sammen ----------

function calib_write(string $file, array $data): void
{
    @mkdir(dirname($file), 0755, true);
    file_put_contents("$file.tmp", json_encode($data, JSON_UNESCAPED_UNICODE | JSON_PRESERVE_ZERO_FRACTION));
    rename("$file.tmp", $file);
}

/** Det cron-jobben gjør hver time. Svarer med en kort logglinje. */
/** Kjører timesjobben fra en vanlig forespørsel (forecast.php), slik at det ikke trengs en egen
 * cron-linje: høyst én gang i timen, etter at spottene for forrige time er kommet inn, og bare én om
 * gangen. Kalles etter at svaret er sendt. Gjør ingenting uten databaseoppsett. */
function calib_maybe_run(string $dataDir, ?int $now = null, ?array $sources = null): ?string
{
    $now = $now ?? time();
    $ini = calib_db_ini();
    if (!is_file($ini) || !is_dir($dataDir)) return null;
    $stamp = "$dataDir/calib/last_run";
    $last = is_file($stamp) ? (int)@file_get_contents($stamp) : 0;
    $due = intdiv($now - CALIB_LAG_S, 3600) * 3600 + CALIB_LAG_S; // siste tidspunkt jobben skulle kjørt
    if ($last >= $due) return null;
    @mkdir("$dataDir/calib", 0755, true);
    $lock = @fopen(sys_get_temp_dir() . '/radiovaer-calib-' . md5(__DIR__) . '.lock', 'c');
    if (!$lock || !flock($lock, LOCK_EX | LOCK_NB)) return null;
    try {
        file_put_contents($stamp, (string)$now); // også ved feil, så en feil ikke prøves på hvert kall
        @set_time_limit(600);
        $msg = calib_run(calib_db($ini), $dataDir, $now, $sources);
        @file_put_contents(__DIR__ . '/calib.log', gmdate('Y-m-d H:i') . " UTC: $msg\n");
        return $msg;
    } catch (\Throwable $e) { // loggen ligger i lib/, som er stengt for nettlesere
        @file_put_contents(__DIR__ . '/calib.log', gmdate('Y-m-d H:i') . ' UTC: feil: ' . $e->getMessage() . "\n");
        return null;
    } finally {
        flock($lock, LOCK_UN);
        fclose($lock);
    }
}

function calib_run(\PDO $db, string $dataDir, int $now, ?array $sources = null, bool $force = false): string
{
    $calFile = "$dataDir/calib/calibration.json";
    $cal = calib_read_json($calFile);
    // Kalibrering per strekning (calib_dist.php): WSPR gruppert etter avstand (i testene kilden 'wspr_dist').
    $distFetch = $sources === null ? null : ($sources[CALIB_DIST_SRC . '_dist'] ?? fn(int $h) => null);
    if ($sources !== null) unset($sources[CALIB_DIST_SRC . '_dist']);
    $logged = calib_log($db, $dataDir, $now, $cal, $sources);
    $msg = 'logget ' . count($logged) . ' timer (' . array_sum($logged) . ' grupper)';
    $msg .= ', ' . calib_dist_log($db, $dataDir, $now, $distFetch) . ' timer per avstand';
    $age = $cal ? $now - (int)parse_time($cal['generated_at']) : PHP_INT_MAX;
    if ($force || $age >= CALIB_EVERY_S) {
        $new = calib_compute(calib_rows($db, $now - CALIB_WINDOW_D * 86400), $cal, $now);
        $new['conf'] = conf_table($db, $now); // hvor sikker prognosen er (confidence.php)
        $new['dist'] = calib_dist_compute(calib_dist_rows($db, $now - CALIB_WINDOW_D * 86400), $cal['dist'] ?? null, $new['snr'], $now);
        $new['recal'] = verify_recal($db, $now); // etterjustering av prosentene (verify.php)
        verify_prune($db, $now);
        calib_write($calFile, $new);
        $db->prepare('REPLACE INTO calib_runs (ts, groups, body) VALUES (?, ?, ?)')
            ->execute([$now, $new['groups'], json_encode($new)]);
        $db->prepare('DELETE FROM calib_obs WHERE ts < ?')->execute([$now - CALIB_KEEP_D * 86400]);
        $db->prepare('DELETE FROM calib_hours WHERE ts < ?')->execute([$now - CALIB_KEEP_D * 86400]);
        stations_prune($db, $now);
        calib_dist_prune($db, $now);
        $cal = $new;
        $msg .= "; ny kalibrering fra {$new['groups']} grupper ({$new['skipped_weak']} for svake)"
            . " og {$new['groups_spots']} normaliserte spottgrupper";
    }
    $stations = stations_export($db, $now);
    calib_write("$dataDir/calib/stations.json", $stations);
    $msg .= "; {$stations['stations']} stasjonsnivåer";
    calib_write("$dataDir/calib/accuracy.json", calib_accuracy($db, $now, $cal) + ['by_lead' => conf_by_lead($db, $now),
        'reliability' => verify_report($db, $now), 'by_distance' => calib_dist_accuracy($db, $now, $cal)]);
    return $msg;
}
