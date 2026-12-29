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
 * Stille bånd teller også. En WSPR-sender som er hørt godt på båndet (minst CALIB_SILENT_MIN_N spotter),
 * men ikke av noen av minst CALIB_SILENT_MIN_RX mottakere som lyttet på båndet på en avstand, logges som en
 * «stille» gruppe der (silent = 1, r_meas = 0, ingen SNR). Uten dem ser kalibreringen bare timene da båndet
 * gikk, og blir for optimistisk på bånd som ofte er stengt. En stille gruppe sier at signalet var under det
 * WSPR kan høre. Den teller i korreksjonen med det signalet ventes å ha vært, gitt at det ikke ble hørt
 * (sensurert normalfordeling rundt dagens kalibrerte modell, CALIB_SILENT_SIGMA). Den brukes bare der
 * modellen venter et signal godt over grensen, akkurat som de hørte gruppene, så utvalget ikke avhenger av
 * utfallet. Er modellen riktig, veier hørte og stille grupper hverandre opp; er den for optimistisk, blir det
 * flere stille grupper enn ventet, og korreksjonen går ned.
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
require_once __DIR__ . '/reliability.php'; // norm_cdf
require_once __DIR__ . '/calib_dist.php';
require_once __DIR__ . '/ringqso.php';    // rapportene fra ringqso som kilde (rqso_calib_fetch)
require_once __DIR__ . '/spotstore.php';  // eget spottarkiv (spot_pairs, spot_long)
require_once __DIR__ . '/calib_gw.php';   // bakkebølgen mot ringqso under 50 km (calibration.json "gw")
require_once __DIR__ . '/calib_muf.php';  // MUF-grensen på kort hold (calibration.json "muf")
require_once __DIR__ . '/calib_cme.php';  // ENLIL-anslagene fra DONKI mot målt Kp (calibration.json "cme")
require_once __DIR__ . '/tune.php';       // parametrene i sjansen for QSO mot ringqso (calibration.json "tune")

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
const CALIB_SILENT_MIN_N = 6;    // senderen må være hørt så mange ganger på båndet (på andre avstander)
const CALIB_SILENT_MIN_RX = 3;   // ... og så mange mottakere må ha lyttet på båndet på avstanden
const CALIB_SILENT_SIGMA = 8.0;  // spredning i dB rundt modellen for det som ikke ble hørt
const CALIB_SILENT_WEIGHT = 1.0; // vekt per stille gruppe, som en hørt WSPR-gruppe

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
        snr_norm REAL NULL, n_norm INTEGER NULL, silent INTEGER NULL,
        PRIMARY KEY (ts, src, band, path, loc))');
    // Tabeller fra før stasjonsnivåene: legg til kolonnene for normalisert SNR.
    try {
        $db->query('SELECT snr_norm FROM calib_obs LIMIT 1');
    } catch (\PDOException $e) {
        $db->exec('ALTER TABLE calib_obs ADD COLUMN snr_norm REAL NULL');
        $db->exec('ALTER TABLE calib_obs ADD COLUMN n_norm INTEGER NULL');
    }
    // ... og fra før stille grupper.
    try {
        $db->query('SELECT silent FROM calib_obs LIMIT 1');
    } catch (\PDOException $e) {
        $db->exec('ALTER TABLE calib_obs ADD COLUMN silent INTEGER NULL');
    }
    stations_schema($db);
    spotstore_schema($db);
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

/** Senderlokatorer som er hørt minst CALIB_SILENT_MIN_N ganger på et bånd, med antall spotter per avstand.
 * Bare de som mangler spotter på minst én avstand, trengs. */
function calib_active_query(int $start, int $end): string
{
    $fmt = 'Y-m-d H:i:s';
    $per = implode(', ', array_map(fn($p, $r) => "countIf(distance BETWEEN {$r[0]} AND {$r[1]}) AS n_$p",
        array_keys(WSPR_PATH_KM), WSPR_PATH_KM));
    $none = implode(' OR ', array_map(fn($p) => "n_$p = 0", array_keys(WSPR_PATH_KM)));
    $bands = implode(',', array_keys(WSPR_BAND_CODES));
    return 'SELECT band, substring(tx_loc, 1, 4) AS loc, avg(tx_lat) AS lat, avg(tx_lon) AS lon, '
        . "count() AS n, uniqExact(tx_sign) AS tx, quantileExact(0.5)(power) AS pwr, $per "
        . "FROM wspr.rx WHERE time >= '" . gmdate($fmt, $start) . "' AND time < '" . gmdate($fmt, $end) . "' "
        . "AND band IN ($bands) AND power BETWEEN 20 AND 50 "
        . 'GROUP BY band, loc HAVING n >= ' . CALIB_SILENT_MIN_N . " AND ($none) FORMAT JSON";
}

/** Mottakerne som lyttet: alle som hørte minst én sender på båndet i timen, per 4-tegns lokator. */
function calib_listen_query(int $start, int $end): string
{
    $fmt = 'Y-m-d H:i:s';
    $bands = implode(',', array_keys(WSPR_BAND_CODES));
    return 'SELECT band, substring(rx_loc, 1, 4) AS loc, avg(rx_lat) AS lat, avg(rx_lon) AS lon, uniqExact(rx_sign) AS rx '
        . "FROM wspr.rx WHERE time >= '" . gmdate($fmt, $start) . "' AND time < '" . gmdate($fmt, $end) . "' "
        . "AND band IN ($bands) GROUP BY band, loc FORMAT JSON";
}

/** Stille grupper: senderlokatorer som var aktive på båndet, men ikke ble hørt på en avstand der minst
 * CALIB_SILENT_MIN_RX mottakere lyttet. Samme form som calib_parse, med snr null, n 0, rx = antall
 * mottakere som lyttet, km = deres snittavstand og silent true. */
function calib_silent(array $active, array $listen): array
{
    $ears = [];
    foreach ($listen['data'] ?? [] as $r) {
        $band = WSPR_BAND_CODES[(int)$r['band']] ?? null;
        if ($band === null || !preg_match('/^[A-R]{2}[0-9]{2}$/', (string)$r['loc'])) continue;
        $ears[$band][] = [(float)$r['lat'], (float)$r['lon'], (int)$r['rx']];
    }
    $out = [];
    foreach ($active['data'] ?? [] as $a) {
        $band = WSPR_BAND_CODES[(int)$a['band']] ?? null;
        if ($band === null || !preg_match('/^[A-R]{2}[0-9]{2}$/', (string)$a['loc'])) continue;
        if ((int)$a['n'] < CALIB_SILENT_MIN_N) continue;
        $lat = (float)$a['lat']; $lon = (float)$a['lon'];
        foreach (WSPR_PATH_KM as $path => [$lo, $hi]) {
            if ((int)($a["n_$path"] ?? 1) > 0) continue;
            $rx = 0; $km = 0.0;
            foreach ($ears[$band] ?? [] as [$elat, $elon, $n]) {
                $d = distance_km($lat, $lon, $elat, $elon);
                if ($d < $lo || $d > $hi) continue;
                $rx += $n;
                $km += $n * $d;
            }
            if ($rx < CALIB_SILENT_MIN_RX) continue;
            $out[] = ['band' => $band, 'loc' => $a['loc'], 'lat' => $lat, 'lon' => $lon, 'path' => $path,
                'n' => 0, 'tx' => (int)$a['tx'], 'rx' => $rx, 'snr' => null, 'pwr' => (float)$a['pwr'],
                'km' => round($km / $rx, 1), 'silent' => true];
        }
    }
    return $out;
}

/** Bare stille grupper fra sender-bånd som også er med blant de hørte gruppene. De hørte er kuttet til
 * CALIB_MAX_GROUPS (de mest aktive); uten dette ville stille grupper bli overrepresentert og trekke
 * korreksjonen for langt ned. Det holder også regnetiden nede, siden prognosen regnes per lokator. */
function calib_silent_for(array $heard, array $silent): array
{
    $keep = [];
    foreach ($heard as $g) $keep["{$g['loc']}|{$g['band']}"] = true;
    return array_values(array_filter($silent, fn($g) => isset($keep["{$g['loc']}|{$g['band']}"])));
}

function calib_wspr_json(string $query): ?array
{
    $body = http_get(WSPR_URL . '?query=' . rawurlencode($query), 60);
    $data = $body === null ? null : json_decode($body, true);
    return is_array($data) && isset($data['data']) ? $data : null;
}

/** WSPR-gruppene for én time: de hørte (calib_parse) og de stille (calib_silent). */
function calib_fetch(int $hour): ?array
{
    $data = calib_wspr_json(calib_query($hour, $hour + 3600));
    if ($data === null) return null;
    $active = calib_wspr_json(calib_active_query($hour, $hour + 3600));
    $listen = $active === null ? null : calib_wspr_json(calib_listen_query($hour, $hour + 3600));
    if ($listen === null) return null; // prøves igjen neste time, så de stille timene ikke mangler
    $heard = calib_parse($data);
    return array_merge($heard, calib_silent_for($heard, calib_silent($active, $listen)));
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
        // Rapportene de henter, lagres også i spottarkivet (spotstore.php) etter kjøringen.
        if (function_exists(__NAMESPACE__ . '\spots_calib_sources')) {
            $sources += spots_calib_sources(null, fn(string $src, int $hour, array $reps) => spotstore_buffer($src, $hour, $reps));
        }
    }
    // QSO-rapportene fra ringqso (lib/ringqso.php), med kjent SNR for standardstasjonen.
    $sources[RQSO_SRC] = fn(int $hour) => rqso_calib_fetch($hour);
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
        // Unntaket er stille grupper: der er svaret «stengt».
        $silent = !empty($g['silent']);
        if (!$silent && (!isset($g['snr']) || !is_numeric($g['snr']))) continue;
        $g['snr'] = $silent ? null : (float)$g['snr'];
        unset($g['silent']);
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
            'muf' => $pr['muf'], 'r_meas' => $silent ? 0 : snr_rate($g['snr']), 'pwr' => $g['pwr'] ?? null,
            'silent' => $silent ? 1 : null,
            'r_model' => $pr['bands'][$g['band']]['rating'],
            'r_cal' => $c['cal']['paths'][$g['path']]['bands'][$g['band']]['rating'],
        ];
    }
    return $out;
}

function calib_store(\PDO $db, int $hour, string $src, array $rows, ?int $now = null): void
{
    $cols = ['ts', 'src', 'band', 'path', 'loc', 'lat', 'lon', 'km', 'n', 'tx', 'rx', 'pwr', 'snr_meas', 'kp', 'nc',
        'blk', 'zone', 'kpc', 'snr_model', 'snr_off', 'muf', 'r_meas', 'r_model', 'r_cal', 'snr_norm', 'n_norm', 'silent'];
    $db->beginTransaction();
    $st = $db->prepare('REPLACE INTO calib_obs (' . implode(',', $cols) . ') VALUES (' . implode(',', array_fill(0, count($cols), '?')) . ')');
    foreach ($rows as $r) {
        $r['snr_meas'] = $r['snr'];
        $r['src'] = $src;
        $r['snr_norm'] = $r['snr_norm'] ?? null;
        $r['n_norm'] = $r['n_norm'] ?? null;
        $r['silent'] = $r['silent'] ?? null;
        $st->execute(array_map(fn($c) => $r[$c], $cols));
    }
    $db->prepare('REPLACE INTO calib_hours (ts, src, groups, done_at) VALUES (?, ?, ?, ?)')
        ->execute([$hour, $src, count($rows), $now ?? time()]);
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
        // Rapporter fra ringqso kan komme etter at timen er logget (høyst 7 døgn gamle): de timene tas igjen.
        $hours = array_diff($want, $done);
        if ($src === RQSO_SRC) $hours = array_values(array_unique(array_merge($hours, rqso_late_hours($db, $now))));
        $learn = in_array($src, STATION_SOURCES, true);
        $acc = null;
        foreach ($hours as $hour) {
            $groups = $fetch($hour);
            // wspr.live svarte ikke: bruk spottarkivet hvis timen er lagret der (spotstore_calib_groups).
            if ($groups === null && $src === 'wspr') $groups = spotstore_calib_groups($db, $hour, CALIB_MIN_SPOTS, CALIB_MAX_GROUPS);
            if ($groups === null) continue; // kilden svarte ikke; prøves igjen neste time
            $inputs = $inputs ?? calib_inputs($dataDir);
            if (!$inputs) return $out;
            $rows = calib_compare($groups, $hour, $inputs, $cal);
            $dirty = [];
            if ($learn) {
                $acc = $acc ?? stations_load($db, $src);
                $rows = stations_learn($acc, $rows, $src, $hour, $dirty);
            }
            calib_store($db, $hour, $src, $rows, $now);
            // Prognosene fram i tid for de samme senderne, og oppgjør av dem som gjaldt denne timen (confidence.php).
            if ($src === CONF_SOURCE) conf_log($db, $hour, $rows, $inputs, $cal);
            // Sjansen modellen ga mot hvor mange rapporter som ble hørt (treffsikkerhet mot ringqso).
            if ($src === RQSO_SRC) rqso_eval_log($db, $hour, $rows, $cal);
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

/** Hva en stille gruppe sier om avviket (målt − modell) i dB: forventet signal gitt at det var under
 * grensen $floor, når det ventes normalfordelt rundt $mu (modell + dagens korreksjon $off). */
function calib_silent_resid(float $model, float $off, float $floor): float
{
    $s = CALIB_SILENT_SIGMA;
    $a = ($floor - ($model + $off)) / $s;
    $phi = exp(-0.5 * $a * $a) / sqrt(2 * M_PI);
    $cdf = max(norm_cdf($a), 1e-12);
    return $off - $s * $phi / $cdf;
}

/** Ny kalibrering fra observasjonene. $obs gir rader med ts, path, band, blk, zone, kpc, pwr,
 * snr_meas, snr_model og eventuelt snr_norm og silent. Rader med kjent effekt (WSPR) brukes med full
 * vekt; rader uten effekt, men med normalisert SNR (PSKReporter og RBN, se lib/stations.php),
 * med vekt CALIB_SPOT_WEIGHT. Der er de svake signalene alt sjekket per stasjonspar. Stille
 * WSPR-grupper (silent) teller med det signalet ventes å ha vært når det ikke ble hørt
 * (calib_silent_resid), og bare der modellen venter et signal godt over grensen, som de hørte. */
function calib_compute(iterable $obs, ?array $prev, int $now): array
{
    $acc = []; // nivå => nøkkel => [vekt, vektet sum]
    $used = 0; $skipped = 0; $usedSpots = 0; $usedSilent = 0; $skippedSilent = 0; $usedRqso = 0;
    $silentW = []; // avstand|bånd => vektet antall stille grupper som ble brukt
    foreach ($obs as $o) {
        if ($o['snr_model'] === null) continue;
        $norm = $o['snr_norm'] ?? null;
        if ($o['pwr'] === null && $norm === null) continue;
        $path = (string)$o['path']; $band = (string)$o['band'];
        $blk = (int)$o['blk']; $zone = (int)$o['zone']; $kpc = (int)$o['kpc'];
        $model = (float)$o['snr_model'];
        $silent = !empty($o['silent']);
        if ($o['pwr'] !== null) {
            $off = calib_prev_offset($prev, $path, $band, $blk, $zone, $kpc);
            if (!calib_usable($model, $off, (float)$o['pwr'])) {
                if ($silent) $skippedSilent++; else $skipped++;
                continue;
            }
            if ($silent) {
                $meas = $model + calib_silent_resid($model, $off, CALIB_FLOOR_DB + 84 - (float)$o['pwr']);
                $w = CALIB_SILENT_WEIGHT;
                $usedSilent++;
            } else {
                $meas = (float)$o['snr_meas'];
                $w = 1.0;
                $used++;
            }
        } elseif (($o['src'] ?? null) === RQSO_SRC) {
            // QSO-rapporter fra ringqso: SNR for standardstasjonen; uhørt er en øvre grense (Tobit som stille WSPR).
            $off = calib_prev_offset($prev, $path, $band, $blk, $zone, $kpc);
            $meas = $silent ? $model + calib_silent_resid($model, $off, (float)$norm) : (float)$norm;
            $w = RQSO_CALIB_WEIGHT;
            $usedRqso++;
        } else {
            $meas = (float)$norm;
            $w = CALIB_SPOT_WEIGHT;
            $usedSpots++;
        }
        $w *= exp(-max(0, $now - (int)$o['ts']) / 86400 / CALIB_TAU_D);
        $r = clamp($meas - $model, -CALIB_RESID_MAX, CALIB_RESID_MAX);
        if ($silent) $silentW["$path|$band"] = ($silentW["$path|$band"] ?? 0.0) + $w;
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
            $summary[$path][$band] = ['weight' => round($a0[0], 1), 'silent' => round($silentW["$path|$band"] ?? 0.0, 1),
                'target' => round($e0, 1),
                'mean' => round($sum / ($nb * (count(CALIB_ZONES) + 1) * 2), 1)];
        }
    }
    return [
        'version' => CALIB_VERSION,
        'generated_at' => iso($now),
        'source' => 'Spotter med kjent effekt (WSPR fra wspr.live), og PSKReporter og RBN normalisert med '
            . 'stasjonenes typiske nivå (halv vekt), siste ' . CALIB_WINDOW_D . ' døgn. Stille WSPR-grupper '
            . '(sender aktiv, men ikke hørt på avstanden) teller som signal under grensen. QSO-rapporter fra ringqso '
            . 'teller ' . RQSO_CALIB_WEIGHT . ' ganger en WSPR-gruppe',
        'groups' => $used, 'groups_spots' => $usedSpots, 'groups_rqso' => $usedRqso, 'rqso_weight' => RQSO_CALIB_WEIGHT, 'spot_weight' => CALIB_SPOT_WEIGHT, 'skipped_weak' => $skipped,
        'groups_silent' => $usedSilent, 'skipped_silent' => $skippedSilent, 'silent_sigma_db' => CALIB_SILENT_SIGMA,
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
    $st = $db->prepare('SELECT ts, src, path, band, blk, zone, kpc, pwr, snr_meas, snr_model, snr_norm, silent FROM calib_obs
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
    // Stille grupper har ingen SNR og teller bare i ratingtallene.
    $use = "snr_model IS NOT NULL AND COALESCE(silent, 0) = 0 AND ((pwr IS NOT NULL AND snr_model + snr_off >= $floor - pwr) OR snr_norm IS NOT NULL)";
    $meas = 'COALESCE(snr_norm, snr_meas)';
    $sel = "COUNT(*) AS groups, SUM(n) AS spots, SUM(COALESCE(silent, 0)) AS silent,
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
        return ['groups' => $n, 'spots' => (int)$r['spots'], 'silent' => (int)$r['silent'],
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
            'groups_spots' => $cal['groups_spots'] ?? 0, 'groups_silent' => $cal['groups_silent'] ?? 0, 'summary' => $cal['summary'] ?? null,
            'muf' => isset($cal['muf']) ? ['bands' => $cal['muf']['bands'], 'summary' => $cal['muf']['summary'] ?? null] : null,
            'gw' => $cal['gw'] ?? null] : null,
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

/** Feilen slik den kan vises offentlig: databasefeil uten brukernavn, vert eller passord. */
function calib_public_error(\Throwable $e): string
{
    if ($e instanceof \PDOException) return 'Databasefeil (SQLSTATE ' . $e->getCode() . ')';
    return get_class($e) . ': ' . preg_replace("/'[^']*'@'[^']*'/", "'…'", $e->getMessage());
}

/** Hvordan siste kalibreringskjøring gikk, i data/calib/last_run.json (leses av health.php).
 * $via er "cron" eller "forecast" (startet av en prognoseforespørsel). */
function calib_status_write(string $dataDir, int $now, bool $ok, string $msg, string $via): void
{
    $file = "$dataDir/calib/last_run.json";
    $prev = calib_read_json($file) ?? [];
    $out = ['time' => iso((float)$now), 'ok' => $ok, 'via' => $via, 'message' => mb_substr($msg, 0, 600),
        'last_ok' => $ok ? iso((float)$now) : ($prev['last_ok'] ?? null)];
    try {
        calib_write($file, $out);
    } catch (\Throwable $e) { // statusen skal aldri stoppe kalibreringen
    }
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
        calib_status_write($dataDir, $now, true, $msg, 'forecast');
        return $msg;
    } catch (\Throwable $e) { // loggen ligger i lib/, som er stengt for nettlesere
        @file_put_contents(__DIR__ . '/calib.log', gmdate('Y-m-d H:i') . ' UTC: feil: ' . $e->getMessage() . "\n");
        calib_status_write($dataDir, $now, false, calib_public_error($e), 'forecast');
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
    // Sjansen for QSO som logges for rapportene (rqso_eval), med parametrene som er i bruk (lib/tune.php).
    rel_tune($cal['tune']['params'] ?? []);
    // Kalibrering per strekning (calib_dist.php): WSPR gruppert etter avstand (i testene kilden 'wspr_dist').
    $distFetch = $sources === null ? null : ($sources[CALIB_DIST_SRC . '_dist'] ?? fn(int $h) => null);
    if ($sources !== null) unset($sources[CALIB_DIST_SRC . '_dist']);
    // Spottarkivet (spotstore.php): WSPR først, så kalibreringen kan bruke det hvis wspr.live svikter
    // underveis (i testene kilden 'wspr_store'), og rapportene fra de andre kildene etterpå.
    $storeFetch = $sources === null ? null : ($sources['wspr_store'] ?? fn(int $h) => null);
    if ($sources !== null) unset($sources['wspr_store']);
    try {
        $store = spotstore_log_wspr($db, $now, $storeFetch);
    } catch (\Throwable $e) {
        $store = 'spottarkiv feilet: ' . $e->getMessage();
    }
    $logged = calib_log($db, $dataDir, $now, $cal, $sources);
    try {
        $other = spotstore_log_buffered($db, $now);
        if ($other !== '') $store .= ", $other";
        spotstore_prune($db, $now);
    } catch (\Throwable $e) {
        $store .= '; lagring av spotter feilet: ' . $e->getMessage();
    }
    $msg = 'logget ' . count($logged) . ' timer (' . array_sum($logged) . ' grupper)';
    $msg .= "; $store";
    $msg .= ', ' . calib_dist_log($db, $dataDir, $now, $distFetch) . ' timer per avstand';
    try {
        [$nc, $nk] = cme_log($db, calib_read_json("$dataDir/indices.json"), $now);
        $msg .= ", $nc CME-anslag og $nk Kp-blokker lagret";
    } catch (\Throwable $e) {
        $msg .= '; CME-logging feilet: ' . $e->getMessage();
    }
    $age = $cal ? $now - (int)parse_time($cal['generated_at']) : PHP_INT_MAX;
    if ($force || $age >= CALIB_EVERY_S) {
        $new = calib_compute(calib_rows($db, $now - CALIB_WINDOW_D * 86400), $cal, $now);
        $new['conf'] = conf_table($db, $now); // hvor sikker prognosen er (confidence.php)
        $new['dist'] = calib_dist_compute(calib_dist_rows($db, $now - CALIB_WINDOW_D * 86400), $cal['dist'] ?? null, $new['snr'], $now);
        // Hvor langt over MUF kort hold går, per bånd og soltid (calib_muf.php).
        $new['muf'] = calib_muf_compute(calib_muf_rows($db, $now - CALIB_WINDOW_D * 86400), $cal['muf'] ?? null, $now);
        // Bakkebølgen mot QSO-rapporter på under 50 km (calib_gw.php).
        $new['gw'] = calib_gw_compute(calib_gw_rows($db, $now - CALIB_WINDOW_D * 86400), $cal['gw'] ?? null, $now);
        // Hvor godt ENLIL-anslagene for CME-er treffer (calib_cme.php).
        try {
            $new['cme'] = cme_calib_compute($db, $now);
        } catch (\Throwable $e) {
            $new['cme'] = ($cal['cme'] ?? null);
        }
        $new['recal'] = verify_recal($db, $now); // etterjustering av prosentene (verify.php)
        // Parametrene i sjansen for QSO, prøvd mot QSO-rapportene fra ringqso (tune.php). Feiler det,
        // beholdes de forrige.
        try {
            $new['tune'] = tune_compute(tune_rows($db, $now), $new, $now);
        } catch (\Throwable $e) {
            $new['tune'] = ($cal['tune'] ?? []) + ['error' => $e->getMessage()];
        }
        rel_tune($new['tune']['params'] ?? []);
        verify_prune($db, $now);
        calib_write($calFile, $new);
        $db->prepare('REPLACE INTO calib_runs (ts, groups, body) VALUES (?, ?, ?)')
            ->execute([$now, $new['groups'], json_encode($new)]);
        $db->prepare('DELETE FROM calib_obs WHERE ts < ?')->execute([$now - CALIB_KEEP_D * 86400]);
        $db->prepare('DELETE FROM calib_hours WHERE ts < ?')->execute([$now - CALIB_KEEP_D * 86400]);
        stations_prune($db, $now);
        calib_dist_prune($db, $now);
        $cal = $new;
        $msg .= "; ny kalibrering fra {$new['groups']} grupper ({$new['skipped_weak']} for svake),"
            . " {$new['groups_silent']} stille grupper og {$new['groups_spots']} normaliserte spottgrupper";
    }
    $stations = stations_export($db, $now);
    calib_write("$dataDir/calib/stations.json", $stations);
    $msg .= "; {$stations['stations']} stasjonsnivåer";
    calib_write("$dataDir/calib/accuracy.json", calib_accuracy($db, $now, $cal) + ['by_lead' => conf_by_lead($db, $now),
        'reliability' => verify_report($db, $now), 'by_distance' => calib_dist_accuracy($db, $now, $cal),
        'rqso' => rqso_report($db, $now), 'cme' => $cal['cme'] ?? null, 'tune' => isset($cal['tune']) ? array_diff_key($cal['tune'], ['tried' => 1]) + ['tried_n' => count($cal['tune']['tried'] ?? [])] : null]);
    return $msg;
}
