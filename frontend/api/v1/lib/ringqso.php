<?php
/* Rapporter fra ringqso.no: hva deltakerne faktisk hørte, brukt som korreksjon i øyeblikket.
 *
 * ringqso sender hver rapport til report.php straks den er skrevet inn (se docs/ringqso-rapporter.md):
 * egen lokator, eget støygulv (S-meter), motstasjonens lokator og S-rapporten på motstasjonen,
 * pluss bånd/frekvens, modus, effekt og antenner når de er kjent. Rapportene lagres i tabellen
 * rqso_reports i MariaDB (samme database som kalibreringen, egne tabeller med prefiks rqso_).
 *
 * Omregning (rqso_derive): S-rapporten blir mottatt signal i dBm (S9 = −73 dBm, 6 dB per S-enhet,
 * som smeter_query i forecast_run.php). Med støygulvet trekkes støyen fra avlesningen (S-meteret viser
 * signal + støy), og SNR i båndbredden blir signal − støy. Til modellen regnes signalet om til
 * standardstasjonen (100 W og 2 dBi i begge ender, støy som i boligstrøk på stedet og tiden):
 *
 *     snr_ref [dB-Hz] = signal [dBm] + 174 − Fa_ref − (rx-gevinst − 2) − (10·log10(tx-effekt/100) + tx-gevinst − 2)
 *
 * der Fa_ref er støyfaktoren i boligstrøk med atmosfærisk og galaktisk støy (noise_fa med standardmiljøet).
 * Det er samme skala som spottenes SNR i wspr_nowcast, så ratingen for den som spør følger stasjonen hans.
 * En rapport som ikke ble hørt eller var uleselig (R1–R2), gir en øvre grense: SNR under det modusen
 * trenger for «svakt» (MODE_LEVELS) over støygulvet. Den kan bare senke prognosen.
 *
 * Bruk i prognosen (rqso_nowcast, apply_rqso): forholdene kan gå fra 59+20 til uleselig på 5–10 minutter,
 * så en rapport teller med vekt exp(−alder/10 min) og ikke i det hele tatt etter 30 minutter. Den kan
 * heve ratingen bare for steget som gjelder nå, aldri for tiden framover; senke kan den også de neste
 * stegene, med samme raske avtrapping regnet fra rapporten ble skrevet.
 */
declare(strict_types=1);

namespace Radiovaer;

require_once __DIR__ . '/model.php';
require_once __DIR__ . '/spots.php';
require_once __DIR__ . '/reliability.php';

const RQSO_TAU_S = 600.0;          // vekt exp(−alder/τ)
const RQSO_MAX_AGE_S = 1800;       // eldre rapporter brukes ikke i øyeblikket
const RQSO_MAX_PAST_S = 7 * 86400; // eldre rapporter tas ikke imot
const RQSO_MAX_FUTURE_S = 300;     // klokkeforskjell vi tåler
const RQSO_MIN_KM = 50.0;          // kortere er bakkebølge, ikke ionosfæren
const RQSO_W_MIN = 0.25;           // minste samlede vekt for å flytte en rating
const RQSO_BOUND_MARGIN = 6.0;     // en øvre grense teller som så mange dB under grensen i snittet
const RQSO_AT_NOISE_DB = 1.0;      // signal som leses så nær støygulvet, regnes som SNR 0 dB
const RQSO_DEFAULT_NOISE = 'S4';   // støygulvet vi går ut fra når en hørt rapport ikke har noise (Pål, 2026-12-27)
const RQSO_BW = ['ssb' => 2400.0, 'cw' => 500.0, 'ft8' => 2500.0];
const RQSO_MAX_BATCH = 50;
const RQSO_LOCAL_TZ = 'Europe/Oslo';  // tid uten sone fra ringqso
const RQSO_MODES = ['ssb' => 'ssb', 'lsb' => 'ssb', 'usb' => 'ssb', 'phone' => 'ssb', 'tale' => 'ssb', 'am' => 'ssb', 'fm' => 'ssb',
    'cw' => 'cw', 'ft8' => 'ft8', 'ft4' => 'ft8', 'digi' => 'ft8', 'data' => 'ft8'];

// ---------- Tolking ----------

/**
 * S-rapport eller støygulv: «S9+20», «S7», «9+20», «7», og RS(T) som «59», «59+20», «579», «5/9».
 * Gir ['s' => tekst, 'dbm' => dBm, 'r' => lesbarhet 1–5 eller null] eller null hvis teksten ikke kan tolkes.
 * Ikke hørt / uleselig gir ['s' => null, 'dbm' => null, 'r' => 0].
 */
function rqso_parse_s($v, bool $rst = true): ?array
{
    if (!is_scalar($v)) return null;
    $t = strtolower(trim(str_replace(',', '.', (string)$v)));
    if ($t === '') return null;
    if (in_array($t, ['0', 'nil', 'none', 'no', 'unheard', 'unreadable', 'uleselig', 'ikke hørt', 'ikkehørt', '-', 'x'], true)) {
        return ['s' => null, 'dbm' => null, 'r' => 0];
    }
    $r = null;
    if (preg_match('/^s\s*(\d(?:\.\d+)?)(?:\s*\+\s*(\d+(?:\.\d+)?)\s*(?:db)?)?$/', $t, $m)) {
        $s = (float)$m[1]; $over = isset($m[2]) ? (float)$m[2] : 0.0;
    } elseif ($rst && preg_match('/^([1-5])\s*\/?\s*([0-9])[1-9]?(?:\s*\+\s*(\d+(?:\.\d+)?)\s*(?:db)?)?$/', $t, $m)) {
        $r = (int)$m[1]; $s = (float)$m[2]; $over = isset($m[3]) ? (float)$m[3] : 0.0;
    } elseif (preg_match('/^(\d(?:\.\d+)?)(?:\s*\+\s*(\d+(?:\.\d+)?)\s*(?:db)?)?$/', $t, $m)) {
        $s = (float)$m[1]; $over = isset($m[2]) ? (float)$m[2] : 0.0;
    } else {
        return null;
    }
    if ($s > 9 || $over > 60 || ($over > 0 && $s < 9)) return null;
    $txt = 'S' . rtrim(rtrim(number_format($s, 1, '.', ''), '0'), '.')
        . ($over > 0 ? '+' . rtrim(rtrim(number_format($over, 1, '.', ''), '0'), '.') : '');
    return ['s' => $txt, 'dbm' => SMETER_S9_DBM + ($s - 9) * SMETER_DB_PER_S + $over, 'r' => $r];
}

/** Tid som unix-sekunder eller ISO 8601. */
function rqso_parse_time($v): ?int
{
    if (!is_scalar($v) || trim((string)$v) === '') return null;
    $v = trim((string)$v);
    if (preg_match('/^\d{12,14}$/', $v)) return intdiv((int)$v, 1000);   // millisekunder (JavaScript)
    if (preg_match('/^\d{9,11}(\.\d+)?$/', $v)) return (int)$v;
    // Uten tidssone (for eksempel «2026-12-10 16:05:00» fra MySQL DATETIME) er tiden norsk lokaltid.
    $zoned = preg_match('/(Z|[+-]\d\d:?\d\d|UTC|GMT)$/i', $v);
    try {
        $d = new \DateTimeImmutable($v, new \DateTimeZone($zoned ? 'UTC' : RQSO_LOCAL_TZ));
    } catch (\Exception $e) {
        return null;
    }
    return $d->getTimestamp();
}

function rqso_call($v): ?string
{
    if (!is_scalar($v)) return null;
    $c = strtoupper(trim((string)$v));
    return preg_match('#^[A-Z0-9/]{3,16}$#', $c) ? $c : null;
}

/** Bånd og frekvens fra band= («40m») eller mhz=/khz=. Gir [bånd, MHz] eller null. */
function rqso_band(array $q): ?array
{
    $str = fn($k) => isset($q[$k]) && is_scalar($q[$k]) && trim((string)$q[$k]) !== '' ? strtolower(trim(str_replace(',', '.', (string)$q[$k]))) : null;
    $mhz = null;
    if (($v = $str('mhz')) !== null) {
        if (!is_numeric($v)) return null;
        $mhz = (float)$v;
        if ($mhz > 1000) $mhz /= 1000;   // kHz i mhz-feltet
    }
    elseif (($v = $str('khz')) !== null) { if (!is_numeric($v)) return null; $mhz = (float)$v / 1000; }
    if ($mhz !== null) {
        $b = band_of($mhz * 1000);
        return $b === null ? null : [$b, $mhz];
    }
    $b = $str('band');
    if ($b === null) return null;
    $b = str_replace(' ', '', $b);
    if (preg_match('/^\d+$/', $b)) $b .= 'm';
    foreach (BANDS as $x) if ($x['name'] === $b) return [$b, $x['mhz']];
    return null;
}

/**
 * Tolker og regner om én rapport. Gir [rad til rqso_reports, null] eller [null, feilmelding].
 * Feltene er som i docs/ringqso-rapporter.md.
 */
function rqso_derive(array $q, int $now): array
{
    $str = fn($k) => isset($q[$k]) && is_scalar($q[$k]) ? trim((string)$q[$k]) : '';
    $loc = strtoupper(str_replace(' ', '', $str('loc')));
    $toLoc = strtoupper(str_replace(' ', '', $str('to_loc')));
    $a = parse_target($loc); $b = parse_target($toLoc);
    if (!$a || !preg_match('/^[A-R]{2}\d{2}/', $loc)) return [null, 'loc må være din Maidenhead-lokator (4, 6 eller 8 tegn).'];
    if (!$b || !preg_match('/^[A-R]{2}\d{2}/', $toLoc)) return [null, 'to_loc må være motstasjonens Maidenhead-lokator (4, 6 eller 8 tegn).'];
    $bm = rqso_band($q);
    if (!$bm) return [null, 'Oppgi band (for eksempel 80m) eller mhz/khz innenfor et amatørbånd (160–6 m).'];
    [$band, $mhz] = $bm;

    // Ukjent modus regnes som SSB (ringene er stort sett tale).
    $mode = RQSO_MODES[strtolower($str('mode'))] ?? 'ssb';
    $bw = RQSO_BW[$mode];
    if ($str('bw') !== '') {
        $v = str_replace(',', '.', $str('bw'));
        if (!is_numeric($v) || (float)$v < SMETER_BW[0] || (float)$v > SMETER_BW[1]) return [null, 'bw er båndbredden i Hz (100–20000).'];
        $bw = (float)$v;
    }

    $heardRaw = $q['heard'] ?? null;
    $heard = $heardRaw === null || $heardRaw === '' ? null : filter_var($heardRaw, FILTER_VALIDATE_BOOLEAN, FILTER_NULL_ON_FAILURE);
    $rep = rqso_parse_s($q['report'] ?? null);
    if ($heard === false) $rep = ['s' => null, 'dbm' => null, 'r' => 0];
    if ($rep === null) return [null, 'report må være S-rapporten på motstasjonen: S0–S9, S9+20, RS(T) som 59+20 eller 579, eller «0» / heard=false hvis den ikke ble hørt.'];
    $noise = null;
    if ($str('noise') !== '') {
        $noise = rqso_parse_s($q['noise'], false);
        if (!$noise || $noise['dbm'] === null) return [null, 'noise må være støygulvet ditt på S-meteret: S0–S9 eller S9+10 osv.'];
    }

    [$power, $err] = power_query($q, 'power'); if ($err) return [null, $err];
    [$gain, $ant, $err] = gain_query($q, 'gain', 'antenna'); if ($err) return [null, $err];
    [$toPower, $err] = power_query($q, 'to_power'); if ($err) return [null, $err];
    [$toGain, $toAnt, $err] = gain_query($q, 'to_gain', 'to_antenna'); if ($err) return [null, $err];
    // Antennetype som ikke er en av typene våre: lagres som tekst, gevinsten antas som standard.
    if ($ant === null && $gain === null && $str('antenna') !== '') $ant = substr($str('antenna'), 0, 32);

    $ts = $str('time') === '' ? $now : rqso_parse_time($q['time']);
    if ($ts === null) return [null, 'time må være unix-tid i sekunder eller ISO 8601 (for eksempel 2026-12-09T19:05:00Z).'];
    if ($ts > $now + RQSO_MAX_FUTURE_S || $ts < $now - RQSO_MAX_PAST_S) return [null, 'time er for langt fra nå (høyst 7 døgn gammel).'];

    $km = distance_km($a[0], $a[1], $b[0], $b[1]);

    // Støyfaktoren i boligstrøk (med atmosfærisk og galaktisk støy) hos mottakeren, nå.
    $faRef = noise_fa(null, $a[0], $a[1], (float)$ts, $mhz);
    $rxOff = ($gain ?? STATION_REF_DBI) - STATION_REF_DBI;
    $txOff = 10 * log10(($toPower ?? STATION_REF_W) / STATION_REF_W) + ($toGain ?? STATION_REF_DBI) - STATION_REF_DBI;
    $thr = MODE_LEVELS[$mode][0] - 10 * log10($bw);   // SNR i båndbredden modusen trenger for «svakt»

    $unheard = $rep['dbm'] === null || ($rep['r'] !== null && $rep['r'] <= 2);
    // Hørt uten oppgitt støygulv: vi går ut fra S4. Uten det ble S-meterets signal målt mot hele støyen i
    // boligstrøk, og 59 på 160/80 m om kvelden ble «stengt». For uhørt beholdes støyen i boligstrøk, så en
    // ukjent (kanskje høy) støy ikke gir en for streng øvre grense.
    $noiseAssumed = false;
    if (!$noise && !$unheard) { $noise = rqso_parse_s(RQSO_DEFAULT_NOISE, false); $noiseAssumed = true; }
    $sig = $rep['dbm']; $snrDb = null; $atNoise = false;
    if ($noise && $sig !== null) {
        $p = 10 ** ($sig / 10) - 10 ** ($noise['dbm'] / 10);
        if ($sig - $noise['dbm'] < RQSO_AT_NOISE_DB || $p <= 0) { $atNoise = true; $sig = $noise['dbm']; }
        else $sig = 10 * log10($p);
        $snrDb = $sig - $noise['dbm'];
    }
    if ($unheard) {
        // Øvre grense: signalet var under det modusen trenger over støygulvet (eller over støyen i boligstrøk).
        $sig = $noise ? $noise['dbm'] + $thr : $faRef - 174 + 10 * log10($bw) + $thr + $rxOff;
        $snrDb = null;
    }
    // Naturlig støy (atmosfærisk og galaktisk) på stedet: ingen ekte antenne har mindre støy enn dette.
    $faNat = 10 * log10(10 ** (atmos_fa($a[0], $a[1], (float)$ts, $mhz) / 10) + 10 ** ((GALACTIC[0] - GALACTIC[1] * log10($mhz)) / 10));
    $faEff = null;
    if ($noise) {
        // Med støygulv: målt SNR (signal − støy, uavhengig av hvor riktig S-meteret er kalibrert) flyttet fra
        // støyen hos den som lyttet til støyen i boligstrøk. S-metre viser ofte for lite; et støygulv under den
        // naturlige støyen (S3–S4 på 80 m om kvelden) betyr at S-meteret viser lavt, ikke at det er så stille,
        // så støyen regnes aldri lavere enn den naturlige.
        $faEff = max($noise['dbm'] - 10 * log10($bw) + 174 - $rxOff, $faNat);
        $snrRef = ($sig - $noise['dbm']) + 10 * log10($bw) + $faEff - $faRef - $txOff;
    } else {
        // Uten støygulv: S-meterets signal i dBm mot støyen i 1 Hz (Fa − 174 dBm/Hz) i boligstrøk.
        $snrRef = $sig + 174 - $faRef - $rxOff - $txOff;
    }

    $row = [
        'ts' => $ts, 'received' => $now, 'band' => $band, 'mhz' => round($mhz, 4), 'mode' => $mode, 'bw' => $bw,
        'loc' => $loc, 'lat' => round($a[0], 4), 'lon' => round($a[1], 4),
        'to_loc' => $toLoc, 'to_lat' => round($b[0], 4), 'to_lon' => round($b[1], 4),
        'km' => round($km, 1), 'path' => rqso_path($km),
        'call_rx' => rqso_call($q['call'] ?? null), 'call_tx' => rqso_call($q['to_call'] ?? null),
        'report' => $unheard && $rep['dbm'] === null ? '0' : substr($str('report'), 0, 16),
        'r' => $rep['r'], 'sig_dbm' => $rep['dbm'] === null ? null : round($rep['dbm'], 1),
        'noise' => $noiseAssumed ? null : ($noise['s'] ?? null), 'noise_dbm' => $noise === null ? null : round($noise['dbm'], 1),
        'noise_assumed' => $noiseAssumed ? 1 : 0,
        'heard' => $unheard ? 0 : 1, 'at_noise' => $atNoise ? 1 : 0,
        'snr_db' => $snrDb === null ? null : round($snrDb, 1), 'snr_ref' => round($snrRef, 1), 'bound' => $unheard ? 1 : 0,
        'fa_ref' => round($faRef, 1), 'fa_nat' => round($faNat, 1), 'fa_eff' => $faEff === null ? null : round($faEff, 1),
        'power' => $power, 'gain' => $gain, 'antenna' => $ant, 'to_power' => $toPower, 'to_gain' => $toGain, 'to_antenna' => $toAnt,
    ];
    $ext = $str('id');
    $row['rid'] = $ext !== '' ? 'rq:' . substr(preg_replace('/[^A-Za-z0-9_.:-]/', '', $ext), 0, 60)
        : 'h:' . substr(sha1(implode('|', [intdiv($ts, 60), $loc, $toLoc, $band, $row['report'], $row['call_rx'], $row['call_tx']])), 0, 40);
    return [$row, null];
}

/** Avstandsklassen for et par: som WSPR_PATH_KM, men uten hull (nvis under 450 km, eu under 2750). */
function rqso_path(float $km): ?string
{
    if ($km < RQSO_MIN_KM) return null;
    return $km < 450 ? 'nvis' : ($km < 2750 ? 'eu' : 'dx');
}

// ---------- Database ----------

const RQSO_COLS = ['rid', 'ts', 'received', 'band', 'mhz', 'mode', 'bw', 'loc', 'lat', 'lon', 'to_loc', 'to_lat', 'to_lon', 'km', 'path',
    'call_rx', 'call_tx', 'report', 'r', 'sig_dbm', 'noise', 'noise_dbm', 'heard', 'at_noise', 'snr_db', 'snr_ref', 'bound', 'fa_ref',
    'power', 'gain', 'antenna', 'to_power', 'to_gain', 'to_antenna', 'noise_assumed'];

function rqso_schema(\PDO $db): void
{
    // Samme SQL for MariaDB og SQLite (testene).
    $db->exec('CREATE TABLE IF NOT EXISTS rqso_reports (
        rid VARCHAR(64) NOT NULL PRIMARY KEY, ts INTEGER NOT NULL, received INTEGER NOT NULL,
        band VARCHAR(4) NOT NULL, mhz REAL, mode VARCHAR(4), bw REAL,
        loc VARCHAR(8) NOT NULL, lat REAL, lon REAL, to_loc VARCHAR(8) NOT NULL, to_lat REAL, to_lon REAL, km REAL, path VARCHAR(4) NULL,
        call_rx VARCHAR(16) NULL, call_tx VARCHAR(16) NULL, report VARCHAR(16), r INTEGER NULL, sig_dbm REAL NULL,
        noise VARCHAR(16) NULL, noise_dbm REAL NULL, heard INTEGER, at_noise INTEGER, snr_db REAL NULL, snr_ref REAL, bound INTEGER, fa_ref REAL,
        power REAL NULL, gain REAL NULL, antenna VARCHAR(32) NULL, to_power REAL NULL, to_gain REAL NULL, to_antenna VARCHAR(32) NULL,
        noise_assumed INTEGER NULL)');
    $db->exec('CREATE INDEX IF NOT EXISTS rqso_reports_ts ON rqso_reports (ts)');
    $db->exec('CREATE TABLE IF NOT EXISTS rqso_attempts (ts INTEGER NOT NULL, code INTEGER NOT NULL, error VARCHAR(255) NULL,
        stored INTEGER, ctype VARCHAR(64) NULL, auth VARCHAR(16) NULL)');
    $db->exec('CREATE INDEX IF NOT EXISTS rqso_attempts_ts ON rqso_attempts (ts)');
    // Tabeller fra før innholdet i avviste kall ble lagret.
    try {
        $db->query('SELECT body FROM rqso_attempts LIMIT 1');
    } catch (\PDOException $e) {
        $db->exec('ALTER TABLE rqso_attempts ADD COLUMN body TEXT NULL');
    }
    // Tabeller fra før standard støygulv (S4): legg til kolonnen.
    try {
        $db->query('SELECT noise_assumed FROM rqso_reports LIMIT 1');
    } catch (\PDOException $e) {
        $db->exec('ALTER TABLE rqso_reports ADD COLUMN noise_assumed INTEGER NULL');
    }
    // Og regn om hørte rapporter uten støygulv som ikke er regnet om ennå (også om en tidligere omregning
    // stoppet halvveis). Raske spørringer: ingen rader å gjøre når alt er regnet om.
    try {
        rqso_rederive_no_noise($db);
    } catch (\Throwable $e) {
        // Rapportene skal ikke stoppe av dette; status viser hvor mange som venter (noise_pending).
    }
}

// Venter: hørt, uten støygulv og ikke regnet om. −1 var «kunne ikke regnes om» før 2026-12-27 kl. 15, da omregningen
// feilet når første kall kom fra reports.php (parse_target var ikke lastet); de prøves på nytt. Nå betyr −2 det.
const RQSO_PENDING_WHERE = 'noise IS NULL AND noise_dbm IS NULL AND bound = 0 AND (noise_assumed IS NULL OR noise_assumed IN (0, -1))';

/** Regner om lagrede hørte rapporter uten støygulv med standard støygulv (RQSO_DEFAULT_NOISE). Gir antallet. */
function rqso_rederive_no_noise(\PDO $db): int
{
    $rows = $db->query('SELECT * FROM rqso_reports WHERE ' . RQSO_PENDING_WHERE)->fetchAll(\PDO::FETCH_ASSOC);
    if (!$rows) return 0;
    // rqso_derive trenger tolkingen fra forecast_run.php (parse_target, power_query, gain_query), som
    // reports.php og calib.php ellers ikke laster.
    require_once __DIR__ . '/forecast_run.php';
    $up = $db->prepare('UPDATE rqso_reports SET noise_dbm = ?, at_noise = ?, snr_db = ?, snr_ref = ?, noise_assumed = 1 WHERE rid = ?');
    $bad = $db->prepare('UPDATE rqso_reports SET noise_assumed = -2 WHERE rid = ?');   // kunne ikke regnes om; prøves ikke igjen
    $n = 0; $hours = [];
    foreach ($rows as $r) {
        $q = ['loc' => $r['loc'], 'to_loc' => $r['to_loc'], 'report' => $r['report'], 'mhz' => $r['mhz'], 'mode' => $r['mode'],
            'bw' => $r['bw'], 'time' => (int)$r['ts'], 'gain' => $r['gain'], 'to_power' => $r['to_power'], 'to_gain' => $r['to_gain']];
        $q = array_map(fn($v) => is_float($v) || is_int($v) ? (string)$v : $v, array_filter($q, fn($v) => $v !== null && $v !== ''));
        try {
            [$d] = rqso_derive($q, (int)$r['ts']);
        } catch (\Throwable $e) {
            $d = null;
        }
        if (!$d || empty($d['noise_assumed'])) { $bad->execute([$r['rid']]); continue; }
        $up->execute([$d['noise_dbm'], $d['at_noise'], $d['snr_db'], $d['snr_ref'], $r['rid']]);
        $hours[intdiv((int)$r['ts'], 3600) * 3600] = true;
        $n++;
    }
    // Timene som er logget i kalibreringen med de gamle tallene, logges på nytt ved neste kjøring (rqso_late_hours).
    try {
        $del = $db->prepare('DELETE FROM calib_hours WHERE ts = ? AND src = ?');
        foreach (array_keys($hours) as $h) $del->execute([$h, RQSO_SRC]);
    } catch (\PDOException $e) {
        // Ingen kalibreringstabell ennå.
    }
    return $n;
}

const RQSO_MASK_KEYS = ['loc', 'to_loc', 'call', 'to_call'];

/** Viser formen, ikke innholdet: store bokstaver blir A, små a, sifre 9 (JO59jw → AA99aa, LA1ABC → AA9AAA). */
function rqso_mask_value($v)
{
    if (!is_scalar($v) || is_bool($v)) return $v;
    return preg_replace(['/[A-ZÆØÅ]/u', '/[a-zæøå]/u', '/[0-9]/'], ['A', 'a', '9'], (string)$v);
}

/** Det som ble sendt, med lokatorer og kallesignaler maskert, til den åpne statussiden. */
function rqso_mask_body(?string $body)
{
    if ($body === null || $body === '') return null;
    $d = json_decode($body, true);
    if (!is_array($d)) {
        // Ikke JSON: maskér alt som blander bokstaver og sifre (lokatorer, kallesignaler).
        return preg_replace_callback('#[A-Za-z0-9/]*(?:[A-Za-z][A-Za-z0-9/]*[0-9]|[0-9][A-Za-z0-9/]*[A-Za-z])[A-Za-z0-9/]*#',
            fn($m) => rqso_mask_value($m[0]), mb_substr($body, 0, 500));
    }
    $walk = function ($x) use (&$walk) {
        if (!is_array($x)) return $x;
        foreach ($x as $k => $v) {
            if (is_string($k) && in_array(strtolower($k), RQSO_MASK_KEYS, true)) $x[$k] = rqso_mask_value($v);
            elseif (is_array($v)) $x[$k] = $walk($v);
        }
        return $x;
    };
    return $walk($d);
}

/** Lagrer ett kall til report.php (uten nøkkel; innholdet bare for avviste kall), og sletter kall eldre enn 30 døgn. */
function rqso_log_attempt(\PDO $db, int $now, int $code, ?string $err, int $stored, string $ctype, string $auth, ?string $body = null): void
{
    $db->prepare('INSERT INTO rqso_attempts (ts, code, error, stored, ctype, auth, body) VALUES (?, ?, ?, ?, ?, ?, ?)')
        ->execute([$now, $code, $err === null ? null : mb_substr($err, 0, 250), $stored, substr($ctype, 0, 60), substr($auth, 0, 16),
            $body === null ? null : mb_substr($body, 0, 8000)]);
    if (random_int(0, 50) === 0) $db->prepare('DELETE FROM rqso_attempts WHERE ts < ?')->execute([$now - 30 * 86400]);
}

/** Status for report.php?status: kallene og rapportene siste døgn, uten lokatorer og kallesignaler. */
function rqso_status(\PDO $db, int $now): array
{
    $since = $now - 86400;
    $q = $db->prepare('SELECT code, COUNT(*) AS n FROM rqso_attempts WHERE ts >= ? GROUP BY code');
    $q->execute([$since]);
    $codes = [];
    foreach ($q->fetchAll(\PDO::FETCH_ASSOC) as $r) $codes[(string)$r['code']] = (int)$r['n'];
    $q = $db->prepare('SELECT ts, code, error, stored, ctype, auth FROM rqso_attempts ORDER BY ts DESC LIMIT 20');
    $q->execute();
    $att = array_map(fn($r) => ['time' => iso((float)$r['ts']), 'code' => (int)$r['code'], 'error' => $r['error'],
        'stored' => (int)$r['stored'], 'content_type' => $r['ctype'], 'key_from' => $r['auth']], $q->fetchAll(\PDO::FETCH_ASSOC));
    $q = $db->prepare('SELECT COUNT(*) FROM rqso_reports WHERE received >= ?');
    $q->execute([$since]);
    $n24 = (int)$q->fetchColumn();
    $q = $db->prepare('SELECT received, ts, band, mode, km, path, heard, report, noise, noise_assumed, snr_ref, bound FROM rqso_reports ORDER BY received DESC, ts DESC LIMIT 15');
    $q->execute();
    $rep = array_map(fn($r) => ['received' => iso((float)$r['received']), 'time' => iso((float)$r['ts']), 'band' => $r['band'],
        'mode' => $r['mode'], 'km' => (float)$r['km'], 'path' => $r['path'], 'heard' => (bool)$r['heard'], 'report' => $r['report'],
        'noise' => $r['noise'], 'noise_assumed' => (int)($r['noise_assumed'] ?? 0) === 1, 'snr_ref' => (float)$r['snr_ref'], 'bound' => (bool)$r['bound'],
        'used_now' => $r['path'] !== null && (int)$r['ts'] >= $now - RQSO_MAX_AGE_S && (int)$r['ts'] <= $now + RQSO_MAX_FUTURE_S,
        'note' => $r['path'] === null ? 'under 50 km (bakkebølge), brukes ikke' : null], $q->fetchAll(\PDO::FETCH_ASSOC));
    // Avviste kall med det som ble sendt (maskert), så formatet kan rettes hos ringqso.
    $q = $db->prepare('SELECT ts, code, error, body FROM rqso_attempts WHERE code = 400 ORDER BY ts DESC LIMIT 20');
    $q->execute();
    $rej = array_map(fn($r) => ['time' => iso((float)$r['ts']), 'error' => $r['error'], 'sent' => rqso_mask_body($r['body'])],
        $q->fetchAll(\PDO::FETCH_ASSOC));
    // Standard støygulv (S4): hvor mange hørte rapporter uten støygulv som er regnet om, ikke kunne regnes om, eller venter.
    $ns = ['assumed' => 0, 'failed' => 0, 'pending' => 0];
    foreach ($db->query('SELECT noise_assumed, COUNT(*) AS n FROM rqso_reports WHERE noise IS NULL AND bound = 0 GROUP BY noise_assumed')
        ->fetchAll(\PDO::FETCH_ASSOC) as $r) {
        $k = (int)$r['noise_assumed'] === 1 ? 'assumed' : ((int)$r['noise_assumed'] === -2 ? 'failed' : 'pending');
        $ns[$k] += (int)$r['n'];
    }
    return ['noise_s4' => $ns, 'rejected' => $rej, 'attempts_24h' => (object)$codes, 'reports_24h' => $n24, 'last_attempts' => $att, 'last_reports' => $rep];
}

/** Databasen (samme oppsett som kalibreringen, se calib_db_ini i calib.php), eller null uten oppsett.
 * Med $schema lages tabellen om den mangler (skrive-API-et); prognosen bare leser. */
function rqso_db(bool $schema = true): ?\PDO
{
    static $db = false;
    if ($db !== false) return $db;
    $db = null;
    require_once __DIR__ . '/calib.php';
    $ini = calib_db_ini();
    if (!is_file($ini)) return null;
    $c = str_ends_with($ini, '.php') ? include $ini : @parse_ini_file($ini);
    if (!$c) return null;
    $dsn = $c['dsn'] ?? sprintf('mysql:host=%s;port=%d;dbname=%s;charset=utf8mb4',
        $c['host'] ?? 'localhost', (int)($c['port'] ?? 3306), $c['name']);
    $db = new \PDO($dsn, $c['user'] ?? null, $c['password'] ?? null,
        [\PDO::ATTR_ERRMODE => \PDO::ERRMODE_EXCEPTION, \PDO::ATTR_TIMEOUT => 3]);
    if ($schema) rqso_schema($db);
    return $db;
}

function rqso_store(\PDO $db, array $row): void
{
    $vals = array_map(fn($c) => $row[$c] ?? null, RQSO_COLS);
    $st = $db->prepare('REPLACE INTO rqso_reports (' . implode(', ', RQSO_COLS) . ') VALUES ('
        . implode(', ', array_fill(0, count(RQSO_COLS), '?')) . ')');
    $st->execute($vals);
}

/** Rapportene fra de siste RQSO_MAX_AGE_S sekundene, til prognosen. Tom liste uten database eller ved feil. */
function rqso_recent(int $now): array
{
    if (getenv('RADIOVAER_NO_RQSO')) return [];
    try {
        $db = rqso_db(false);
        if (!$db) return [];
        $st = $db->prepare('SELECT ts, band, loc, to_loc, call_rx, call_tx, lat, lon, to_lat, to_lon, km, path, snr_ref, bound FROM rqso_reports
            WHERE ts >= ? AND ts <= ? AND path IS NOT NULL');
        $st->execute([$now - RQSO_MAX_AGE_S, $now + RQSO_MAX_FUTURE_S]);
        return rqso_newest_per_link($st->fetchAll(\PDO::FETCH_ASSOC));
    } catch (\Throwable $e) {
        return [];
    }
}

/** Hvem som lyttet og hvem som ble hørt, på hvilket bånd: kallesignal når det finnes, ellers lokator. */
function rqso_link_key(array $r): string
{
    $rx = strtoupper((string)(($r['call_rx'] ?? '') ?: ($r['loc'] ?? '')));
    $tx = strtoupper((string)(($r['call_tx'] ?? '') ?: ($r['to_loc'] ?? '')));
    return "{$r['band']}|$rx|$tx";
}

/**
 * Bare den nyeste rapporten per forbindelse (bånd, lytter, hørt stasjon). ringqso kan sende flere rapporter
 * for samme QSO etter hvert som signalet endrer seg (pil opp/ned); i øyeblikket er det den siste som gjelder,
 * og flere avlesninger av samme forbindelse skal ikke telle som flere stasjoner.
 */
function rqso_newest_per_link(array $rows): array
{
    $best = [];
    foreach ($rows as $r) {
        $k = rqso_link_key($r);
        if (!isset($best[$k]) || (int)$r['ts'] >= (int)$best[$k]['ts']) $best[$k] = $r;
    }
    return array_values($best);
}

// ---------- I prognosen ----------

/** Vekten til en rapport: alder og avstand fra stedet til nærmeste ende. */
function rqso_weight(array $r, int $now, float $d): float
{
    $age = max(0, $now - (int)$r['ts']);
    if ($age > RQSO_MAX_AGE_S) return 0.0;
    return exp(-$age / RQSO_TAU_S) / (1 + ($d / WSPR_SCALE_KM) ** 2);
}

/** Slår sammen vektede rapporter til [st, snr, bound] (snr i dB-Hz for standardstasjonen). */
function rqso_combine(array $items): ?array
{
    $w = 0.0; $s = 0.0; $n = 0; $allBound = true; $newest = 0;
    foreach ($items as [$wi, $snr, $bound, $ts]) {
        $w += $wi; $n++;
        $s += $wi * ($bound ? $snr - RQSO_BOUND_MARGIN : $snr);
        if (!$bound) $allBound = false;
        $newest = max($newest, $ts);
    }
    if ($w <= 0) return null;
    return ['n' => $n, 'w' => $w, 'snr' => $s / $w + ($allBound ? RQSO_BOUND_MARGIN : 0.0), 'bound' => $allBound, 'ts' => $newest];
}

/**
 * Rapportene rundt stedet per avstand og bånd, og mot målet om det er valgt.
 * Gir [sti => [bånd => n, w, snr, bound, obs, time]], der obs er ratingen rapportene viser for stasjonen
 * (som wspr_nowcast) og bound at alle var uhørt/uleselig (obs er da en øvre grense).
 */
function rqso_nowcast(float $lat, float $lon, array $reports, int $now, ?array $station = null, ?array $path = null): array
{
    $gain = $station ? (float)$station['db'] : 0.0;
    $levels = $station ? $station['levels'] : SNR_LEVELS;
    $acc = [];
    foreach ($reports as $r) {
        $da = distance_km($lat, $lon, (float)$r['lat'], (float)$r['lon']);
        $db = distance_km($lat, $lon, (float)$r['to_lat'], (float)$r['to_lon']);
        $item = fn(float $w) => [$w, (float)$r['snr_ref'], (bool)$r['bound'], (int)$r['ts']];
        $d = min($da, $db);
        if ($d <= WSPR_RADIUS_KM && $r['path'] !== null) {
            $w = rqso_weight($r, $now, $d);
            if ($w > 0) $acc[$r['path']][$r['band']][] = $item($w);
        }
        // Mot målet: én ende nær stedet og den andre nær målet (NVIS-mål bruker nær-stien under).
        if ($path && $path['class'] !== 'nvis') {
            $rt = target_spot_radius((float)$path['km']);
            $tl = (float)$path['lat']; $to = (float)$path['lon'];
            foreach ([[$da, (float)$r['to_lat'], (float)$r['to_lon']], [$db, (float)$r['lat'], (float)$r['lon']]] as [$dh, $la, $lo]) {
                $dt = distance_km($tl, $to, $la, $lo);
                if ($dh > WSPR_RADIUS_KM || $dt > $rt) continue;
                $w = rqso_weight($r, $now, $dh) / (1 + (2 * $dt / $rt) ** 2);
                if ($w > 0) $acc['target'][$r['band']][] = $item($w);
                break;
            }
        }
    }
    if ($path && $path['class'] === 'nvis' && isset($acc['nvis'])) $acc['target'] = $acc['nvis'];
    $out = [];
    foreach ($acc as $pid => $bands) {
        foreach ($bands as $band => $items) {
            $c = rqso_combine($items);
            if (!$c) continue;
            $out[$pid][$band] = ['n' => $c['n'], 'w' => round2($c['w']), 'snr' => round($c['snr'], 1), 'bound' => $c['bound'],
                'obs' => snr_rate($c['snr'] + $gain, $levels), 'time' => iso((float)$c['ts'])];
        }
    }
    return $out;
}

/**
 * Flytter ratingene mot det rapportene viser. Heve: bare steget som gjelder nå. Senke: også stegene
 * etter, med vekten exp(−(steg − nå)/τ). En øvre grense (uhørt) kan bare senke. Endringen står som
 * "rqso" på båndet (ratingsteg, + eller −).
 */
function apply_rqso(array $hours, array $obs, int $now): array
{
    if (!$hours || !$obs) return $hours;
    foreach ($obs as $pid => $bands) {
        foreach ($bands as $band => $o) {
            if (!isset($hours[0]['paths'][$pid]['bands'][$band]) || $o['w'] < RQSO_W_MIN) continue;
            $m0 = (int)$hours[0]['paths'][$pid]['bands'][$band]['rating'];
            $delta = $o['obs'] - $m0;
            if ($o['bound']) $delta = min(0, $delta);
            if ($delta === 0) continue;
            $w = min(1.0, (float)$o['w']);
            foreach ($hours as $i => $h) {
                if ($i > 0 && $delta > 0) break;
                $ahead = max(0.0, parse_time($h['time']) - $now);
                $d = round_away($delta * $w * exp(-$ahead / RQSO_TAU_S));
                if ($d === 0) break;
                $old = $h['paths'][$pid]['bands'][$band];
                $r = (int)clamp($old['rating'] + $d, 0, 3);
                if ($r === $old['rating']) continue;
                $new = $old;
                $new['rating'] = $r;
                $new['rqso'] = $r - $old['rating'];
                if (isset($new['es'])) $new['es'] = $old['es'] && $r > 0;
                $hours[$i]['paths'][$pid]['bands'][$band] = $new;
            }
        }
    }
    return $hours;
}

// ---------- Over tid: kalibrering og treffsikkerhet (calib.php) ----------
//
// Rapportene lagres for alltid i rqso_reports. Hver time (calib_log) blir rapportene fra timen en kilde
// i kalibreringen på samme måte som WSPR: gruppert per bånd, avstand og 4-tegns lokator midt mellom
// endene, med SNR for standardstasjonen (snr_ref) som normalisert SNR. Uhørt/uleselig er en øvre grense
// og teller som en stille gruppe (Tobit, calib_silent_resid). Korreksjonen i calibration.json flyttes så
// i de samme små stegene per døgn som for WSPR (calib_step), og rapportene veier RQSO_CALIB_WEIGHT
// ganger en WSPR-gruppe. Samtidig lagres sjansen for QSO modellen ville gitt (rel, uten rapportene selv)
// og hvor mange av rapportene som faktisk ble hørt, i rqso_eval: grunnlaget for kurven mot ringqso
// på treffsikkerhet.html (accuracy.json → "rqso", history.php?type=rqso).

const RQSO_SRC = 'rqso';
const RQSO_CALIB_WEIGHT = 2.0;   // vekt per gruppe i kalibreringen, mot 1 for en WSPR-gruppe
const RQSO_REPORT_D = 60;        // døgn i treffsikkerheten
const RQSO_REL_BIN = 10;         // %-trinn i pålitelighetsdiagrammet

/** Rapportene fra én time ($rows fra rqso_reports) som kalibreringsgrupper (se calib_sources). */
function rqso_hour_groups(array $rows): array
{
    // Flere avlesninger av samme forbindelse i timen (pil opp/ned i ringqso) slås sammen til én:
    // medianen av de hørte, eller den strammeste grensen hvis den aldri ble hørt.
    $links = [];
    foreach ($rows as $r) {
        if ($r['path'] === null || $r['snr_ref'] === null) continue;
        $links[rqso_link_key($r)][] = $r;
    }
    $rows = [];
    foreach ($links as $rs) {
        $heard = array_values(array_filter($rs, fn($x) => !(int)$x['bound']));
        $use = $heard ?: $rs;
        $vals = array_map(fn($x) => (float)$x['snr_ref'], $use);
        sort($vals);
        $one = $use[count($use) - 1];
        $one['snr_ref'] = $heard ? $vals[intdiv(count($vals) - 1, 2)] / 2 + $vals[intdiv(count($vals), 2)] / 2 : $vals[0];
        $one['bound'] = $heard ? 0 : 1;
        $rows[] = $one;
    }
    $acc = [];
    foreach ($rows as $r) {
        if ($r['path'] === null || $r['snr_ref'] === null) continue;
        $mlat = ((float)$r['lat'] + (float)$r['to_lat']) / 2;
        $mlon = ((float)$r['lon'] + (float)$r['to_lon']) / 2;
        $loc = square_of($mlat, $mlon);
        $k = "{$r['band']}|{$r['path']}|$loc";
        $g = $acc[$k] ?? ['band' => $r['band'], 'path' => $r['path'], 'loc' => $loc, 'lat' => 0.0, 'lon' => 0.0, 'km' => 0.0,
            'n' => 0, 'heard' => [], 'bounds' => [], 'calls' => [], 'rxs' => [], 'modes' => []];
        $g['n']++;
        $g['lat'] += $mlat; $g['lon'] += $mlon; $g['km'] += (float)$r['km'];
        if ((int)$r['bound']) $g['bounds'][] = (float)$r['snr_ref']; else $g['heard'][] = (float)$r['snr_ref'];
        $g['calls'][(string)($r['call_tx'] ?? $r['to_loc'])] = true;
        $g['rxs'][(string)($r['call_rx'] ?? $r['loc'])] = true;
        $m = (string)($r['mode'] ?? 'ssb');
        $g['modes'][$m] = ($g['modes'][$m] ?? 0) + 1;
        $acc[$k] = $g;
    }
    $out = [];
    foreach ($acc as $g) {
        $n = $g['n'];
        $heard = $g['heard'];
        sort($heard);
        $silent = !$heard;
        // Hørt: median SNR av de hørte. Ingen hørt: den strammeste øvre grensen.
        $snr = $silent ? min($g['bounds']) : $heard[intdiv(count($heard) - 1, 2)] / 2 + $heard[intdiv(count($heard), 2)] / 2;
        arsort($g['modes']);
        $out[] = ['band' => $g['band'], 'loc' => $g['loc'], 'lat' => round($g['lat'] / $n, 4), 'lon' => round($g['lon'] / $n, 4),
            'path' => $g['path'], 'n' => $n, 'tx' => count($g['calls']), 'rx' => count($g['rxs']), 'km' => round($g['km'] / $n, 1),
            'snr' => $silent ? null : round($snr, 1), 'pwr' => null, 'snr_norm' => round($snr, 1), 'silent' => $silent,
            'mode' => array_key_first($g['modes']), 'h' => count($heard)];
    }
    return $out;
}

/** Kilden for calib_log: rapportene fra timen som grupper (tom liste uten rapporter), null uten database. */
function rqso_calib_fetch(int $hour, ?\PDO $db = null): ?array
{
    try {
        $db = $db ?? rqso_db(false);
        if (!$db) return null;
        rqso_schema($db);
        $st = $db->prepare('SELECT ts, band, mode, loc, lat, lon, to_loc, to_lat, to_lon, km, path, call_rx, call_tx, snr_ref, bound
            FROM rqso_reports WHERE ts >= ? AND ts < ? AND path IS NOT NULL');
        $st->execute([$hour, $hour + 3600]);
        return rqso_hour_groups($st->fetchAll(\PDO::FETCH_ASSOC));
    } catch (\Throwable $e) {
        return null;
    }
}

function rqso_eval_schema(\PDO $db): void
{
    $db->exec('CREATE TABLE IF NOT EXISTS rqso_eval (
        ts INTEGER NOT NULL, band VARCHAR(4) NOT NULL, path VARCHAR(4) NOT NULL, loc VARCHAR(8) NOT NULL, mode VARCHAR(4),
        km REAL, n INTEGER NOT NULL, h INTEGER NOT NULL, rel REAL NULL, r_model INTEGER NULL, r_cal INTEGER NULL, r_meas INTEGER,
        snr_meas REAL NULL, snr_model REAL NULL, snr_off REAL NULL, muf REAL NULL, PRIMARY KEY (ts, band, path, loc))');
    // Fra 27. des. 2026: det som trengs for å regne sjansen på nytt med andre parametre (lib/tune.php).
    try {
        $db->query('SELECT kp FROM rqso_eval LIMIT 1');
    } catch (\PDOException $e) {
        $db->exec('ALTER TABLE rqso_eval ADD COLUMN lat REAL NULL');
        $db->exec('ALTER TABLE rqso_eval ADD COLUMN lon REAL NULL');
        $db->exec('ALTER TABLE rqso_eval ADD COLUMN kp REAL NULL');
    }
}

/** Sjansen for QSO (0–100) modellen ga for gruppen, uten rapportene selv: som apply_reliability, med
 * kalibreringen mot WSPR, modusen fra rapportene og 100 W/2 dBi. Null uten SNR fra VOACAP. */
function rqso_group_rel(array $row, ?array $cal): ?float
{
    if ($row['snr_model'] === null) return null;
    $band = $row['band'];
    $mhz = 0.0;
    foreach (BANDS as $b) if ($b['name'] === $band) $mhz = $b['mhz'];
    $levels = MODE_LEVELS[$row['mode'] ?? 'ssb'] ?? SNR_LEVELS;
    $snr = (float)$row['snr_model'] + (float)$row['snr_off'];
    $nvis = $row['path'] === 'nvis' ? $band : null;
    // Det lærte på kort hold for stedet og midt i timen (som prognosen ville brukt).
    $mx = $nvis !== null ? nvis_muf_extra($cal, (float)($row['lon'] ?? 0.0), (float)$row['ts'] + 1800) : null;
    $r = snr_rate($snr, $levels);
    if ($mhz > (float)$row['muf'] + ($nvis !== null ? nvis_extra($band, $mx)[0] : 0.0)) $r = min($r, 1);
    $d = confidence_dist($cal, $row['path'], $band, 0.0, (float)$row['kp'], $r);
    $open = recal_pct($cal, 'open', $row['path'], 0.0, conf_pct(1 - $d[0]), $band);
    $parts = rel_parts(['rating' => $r, 'es' => false, 'p_open' => $open], $snr, $r, rel_muf((float)$row['muf'], $mhz, $nvis, $mx), $levels);
    return (float)rel_recal($cal, $row['path'], 0.0, (int)round(100 * rel_mix($parts, rel_weight($cal))), $band);
}

/** Lagrer timens grupper (fra calib_compare) med sjansen modellen ga og hvor mange som ble hørt. */
function rqso_eval_log(\PDO $db, int $hour, array $rows, ?array $cal): void
{
    rqso_eval_schema($db);
    $st = $db->prepare('REPLACE INTO rqso_eval (ts, band, path, loc, mode, km, n, h, rel, r_model, r_cal, r_meas, snr_meas, snr_model, snr_off, muf, lat, lon, kp)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)');
    foreach ($rows as $r) {
        $rel = rqso_group_rel($r, $cal);
        $st->execute([$hour, $r['band'], $r['path'], $r['loc'], $r['mode'] ?? 'ssb', $r['km'], (int)$r['n'], (int)($r['h'] ?? 0),
            $rel, $r['r_model'], $r['r_cal'], $r['r_meas'], $r['snr'] ?? null, $r['snr_model'], $r['snr_off'], $r['muf'],
            $r['lat'] ?? null, $r['lon'] ?? null, $r['kp'] ?? null]);
    }
}

/** accuracy.json → "rqso": treffsikkerhet mot rapportene fra ringqso per døgn, pålitelighetsdiagram for
 * sjansen for QSO, og per bånd og avstand. */
function rqso_report(\PDO $db, int $now): array
{
    rqso_eval_schema($db);
    $since = intdiv($now, 86400) * 86400 - (RQSO_REPORT_D - 1) * 86400;
    $st = $db->prepare('SELECT ts, band, path, n, h, rel, r_model, r_cal, r_meas, snr_meas, snr_model, snr_off FROM rqso_eval WHERE ts >= ? ORDER BY ts');
    $st->execute([$since]);
    $rows = $st->fetchAll(\PDO::FETCH_ASSOC);
    $nb = intdiv(100, RQSO_REL_BIN);
    $sum = function (array $rs) use ($nb): array {
        $n = 0; $h = 0; $sp = 0.0; $brier = 0.0; $rn = 0; $hitRaw = 0; $hitCal = 0; $sn = 0; $errRaw = 0.0; $errCal = 0.0;
        $bins = [];
        foreach ($rs as $r) {
            $n += (int)$r['n']; $h += (int)$r['h'];
            if ($r['rel'] !== null) {
                $p = (float)$r['rel'];
                $rn += (int)$r['n'];
                $sp += $p * (int)$r['n'];
                // Brier summert over rapportene: h treff og n − h bom med samme prosent.
                $brier += (int)$r['h'] * (1 - $p / 100) ** 2 + ((int)$r['n'] - (int)$r['h']) * ($p / 100) ** 2;
                $b = min($nb - 1, intdiv((int)$p, RQSO_REL_BIN));
                $bins[$b] ??= [0, 0, 0.0];
                $bins[$b][0] += (int)$r['n']; $bins[$b][1] += (int)$r['h']; $bins[$b][2] += $p * (int)$r['n'];
            }
            if ($r['r_model'] !== null) {
                $hitRaw += (int)$r['r_model'] === (int)$r['r_meas'] ? 1 : 0;
                $hitCal += (int)$r['r_cal'] === (int)$r['r_meas'] ? 1 : 0;
            }
            if ($r['snr_meas'] !== null && $r['snr_model'] !== null) {
                $sn++;
                $errRaw += (float)$r['snr_meas'] - (float)$r['snr_model'];
                $errCal += (float)$r['snr_meas'] - (float)$r['snr_model'] - (float)$r['snr_off'];
            }
        }
        ksort($bins);
        $groups = count($rs);
        $base = $n ? $h / $n : null;
        return ['groups' => $groups, 'reports' => $n, 'heard' => $h, 'observed' => $base === null ? null : round(100 * $base, 1),
            'mean_rel' => $rn ? round($sp / $rn, 1) : null, 'brier' => $rn ? round($brier / $rn, 4) : null,
            'hit_raw' => $groups ? round($hitRaw / $groups, 3) : null, 'hit_cal' => $groups ? round($hitCal / $groups, 3) : null,
            'snr_groups' => $sn, 'snr_err_raw' => $sn ? round($errRaw / $sn, 1) : null, 'snr_err_cal' => $sn ? round($errCal / $sn, 1) : null,
            'bins' => array_map(fn($b, $a) => ['bin' => $b * RQSO_REL_BIN, 'n' => $a[0], 'p' => round($a[2] / max(1, $a[0]), 1),
                'f' => round(100 * $a[1] / max(1, $a[0]), 1)], array_keys($bins), array_values($bins))];
    };
    $byDay = []; $byBand = [];
    foreach ($rows as $r) {
        $byDay[gmdate('Y-m-d', (int)$r['ts'])][] = $r;
        $byBand[$r['path']][$r['band']][] = $r;
    }
    $days = [];
    foreach ($byDay as $d => $rs) {
        $s = $sum($rs);
        unset($s['bins']);
        $days[] = ['day' => $d] + $s;
    }
    $bands = [];
    foreach ($byBand as $p => $bs) foreach ($bs as $b => $rs) { $s = $sum($rs); unset($s['bins']); $bands[$p][$b] = $s; }
    $first = $db->query('SELECT MIN(ts) FROM rqso_eval')->fetchColumn();
    return ['days_window' => RQSO_REPORT_D, 'bin_pct' => RQSO_REL_BIN, 'first_hour' => $first ? iso((int)$first) : null,
        'all' => $sum($rows), 'days' => $days, 'paths' => $bands];
}

/** Timer (siste 7 døgn) med rapporter som kom inn etter at timen ble logget i kalibreringen, eller som
 * aldri ble logget fordi de kom for sent til CALIB_BACKFILL_H. Høyst 24 timer per kjøring. */
function rqso_late_hours(\PDO $db, int $now): array
{
    try {
        rqso_schema($db);
        $st = $db->prepare('SELECT r.ts - (r.ts % 3600) AS h, MAX(r.received) AS rec FROM rqso_reports r
            WHERE r.ts >= ? AND r.ts < ? AND r.path IS NOT NULL GROUP BY r.ts - (r.ts % 3600)');
        $st->execute([$now - RQSO_MAX_PAST_S, intdiv($now - CALIB_LAG_S, 3600) * 3600]);
        $hours = $st->fetchAll(\PDO::FETCH_ASSOC);
        if (!$hours) return [];
        $q = $db->prepare('SELECT done_at FROM calib_hours WHERE ts = ? AND src = ?');
        $out = [];
        foreach ($hours as $h) {
            $q->execute([(int)$h['h'], RQSO_SRC]);
            $done = $q->fetchColumn();
            $q->closeCursor();
            if ($done === false || (int)$done < (int)$h['rec']) $out[] = (int)$h['h'];
        }
        sort($out);
        return array_slice($out, -24);
    } catch (\Throwable $e) {
        return [];
    }
}
