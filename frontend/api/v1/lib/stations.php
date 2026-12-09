<?php
/* Hver stasjons typiske nivå, lært over tid, så spotter fra kilder uten kjent effekt
 * (PSKReporter og Reverse Beacon Network) kan brukes til SNR-korreksjonen.
 *
 * En FT8-spot fra PSKReporter sier hvor sterkt én mottaker hørte én sender, men ikke med
 * hvilken effekt og antenne. Omregningen til dB-Hz ved 100 W (spots.php) antar en
 * gjennomsnittsstasjon. I virkeligheten sender noen med 5 W og andre med 1 kW, og noen
 * mottakere har stille, store antenner mens andre bor i byen. Det er typisk 10–20 dB
 * forskjell, mer enn feilen vi prøver å rette.
 *
 * Hver time (calib.php) sammenlignes hver spot med det kalibrerte modellnivået for samme
 * sted, bånd og avstand (modellens SNR + kalibreringen fra WSPR, som har kjent effekt):
 *
 *     avvik = målt − (modell + kalibrering) ≈ sender + mottaker + forholdene akkurat nå
 *
 * Over mange timer og mange motstasjoner jevner «forholdene akkurat nå» seg ut, og det som
 * står igjen er stasjonens eget nivå. Det læres som et vektet snitt der nyere timer teller
 * mest (STATION_TAU_D), per kilde, rolle (sender t / mottaker r), kallesignal og bånd. Når
 * en spot brukes til å lære senderen, trekkes mottakerens kjente nivå fra først, og omvendt
 * (vekselvis tilpasning). Få spotter trekkes mot 0 (kildens vanlige omregning), og et bånd
 * med få spotter mot stasjonens snitt over alle bånd (STATION_SHRINK).
 *
 * Når begge stasjonene i en spot har nok historikk (STATION_MIN_W), regnes spotten om til
 * «normalisert» SNR: målt − sender − mottaker. Det er det samme som en WSPR-spot omregnet til
 * 100 W, og den brukes i SNR-korreksjonen (calib_compute), med halv vekt (CALIB_SPOT_WEIGHT)
 * fordi stasjonsnivåene selv er lært mot modellen. WSPR alene bestemmer det absolutte nivået.
 * Normaliserte spotter fyller inn der WSPR er tynt: time på døgnet, Kp og breddegrad.
 *
 * Nivåene skrives til data/calib/stations.json, som spots.py og spots.php bruker for å
 * normalisere spottene i live-korreksjonen også.
 */
declare(strict_types=1);

namespace Radiovaer;

const STATION_VERSION = 1;
const STATION_SOURCES = ['pskr', 'rbn'];
const STATION_TAU_D = 21.0;     // vekt exp(−alder/τ)
const STATION_MIN_W = 6.0;      // effektive motstasjon-timer før nivået regnes som kjent
const STATION_SHRINK = 4.0;     // trekker mot 0 (stasjon) og mot stasjonens snitt (bånd)
const STATION_MAX_DB = 30.0;
const STATION_RESID_MAX = 30.0;
const STATION_KEEP_D = 120;     // stasjoner som ikke er hørt på så lenge, slettes
// Svakeste signal kilden melder, i dB-Hz slik spots.php regner om: FT8 ned til omtrent
// −21 dB i 2500 Hz (+34), CW-skimmere ned til omtrent 3 dB (+22).
const STATION_FLOOR_DBHZ = ['pskr' => 13.0, 'rbn' => 25.0];
const STATION_CENSOR_MARGIN = 6.0;
const STATION_NORM_MIN = 2;     // normaliserte spotter før en gruppe får snr_norm
const CALIB_SPOT_WEIGHT = 0.5;

function stations_schema(\PDO $db): void
{
    $db->exec('CREATE TABLE IF NOT EXISTS calib_station (
        src VARCHAR(8) NOT NULL, role CHAR(1) NOT NULL, callsign VARCHAR(16) NOT NULL, band VARCHAR(4) NOT NULL,
        w REAL NOT NULL, wr REAL NOT NULL, wrr REAL NOT NULL, ts INTEGER NOT NULL,
        PRIMARY KEY (src, role, callsign, band))');
}

function station_call(string $call): string
{
    return substr(strtoupper(trim($call)), 0, 16);
}

/** Leser akkumulatorene for én kilde: [rolle][kall][bånd] => [w, wr, wrr, ts]. */
function stations_load(\PDO $db, string $src): array
{
    $st = $db->prepare('SELECT role, callsign, band, w, wr, wrr, ts FROM calib_station WHERE src = ?');
    $st->execute([$src]);
    $acc = [];
    while ($r = $st->fetch(\PDO::FETCH_ASSOC)) {
        $acc[$r['role']][$r['callsign']][$r['band']] = [(float)$r['w'], (float)$r['wr'], (float)$r['wrr'], (int)$r['ts']];
    }
    return $acc;
}

/** Nivået til én stasjon ut fra akkumulatorene (vektene svekket fram til $now):
 * ['*' => snitt over bånd, bånd => nivå, ..., 'w' => vekt, 'wb' => [bånd => vekt]]. */
function station_level(array $bands, int $now): array
{
    $W = 0.0; $R = 0.0; $wb = [];
    foreach ($bands as $band => [$w, $wr, , $ts]) {
        $d = exp(-max(0, $now - $ts) / 86400 / STATION_TAU_D);
        $wb[$band] = [$w * $d, $wr * $d];
        $W += $w * $d; $R += $wr * $d;
    }
    $all = clamp($R / ($W + STATION_SHRINK), -STATION_MAX_DB, STATION_MAX_DB);
    $out = ['*' => $all, 'w' => $W, 'wb' => []];
    foreach ($wb as $band => [$w, $wr]) {
        $out[$band] = clamp($all + ($wr - $w * $all) / ($w + STATION_SHRINK), -STATION_MAX_DB, STATION_MAX_DB);
        $out['wb'][$band] = $w;
    }
    return $out;
}

/** [nivå i dB, kjent?] for en stasjon på et bånd. Ukjente stasjoner har nivå 0. */
function station_offset(array $acc, string $role, string $call, string $band, int $now, array &$memo): array
{
    $k = "$role|$call";
    if (!isset($memo[$k])) $memo[$k] = isset($acc[$role][$call]) ? station_level($acc[$role][$call], $now) : null;
    $l = $memo[$k];
    if (!$l) return [0.0, false];
    return [(float)($l[$band] ?? $l['*']), $l['w'] >= STATION_MIN_W];
}

/**
 * Lærer av én times grupper fra én kilde og legger normalisert SNR på gruppene.
 * Gruppene er slik calib_compare svarer (med snr_model, snr_off og pairs: [[sender,
 * mottaker, dB-Hz]] fra spots_groups). $acc oppdateres og svares med endrede nøkler i $dirty.
 */
function stations_learn(array &$acc, array $rows, string $src, int $hour, array &$dirty): array
{
    $floor = STATION_FLOOR_DBHZ[$src] ?? null;
    $t = $hour + 1800;
    $memo = [];
    $upd = []; // [rolle][kall][bånd] => [n, sum, sumsq]
    foreach ($rows as &$g) {
        $g['snr_norm'] = null; $g['n_norm'] = 0;
        if ($floor === null || $g['snr_model'] === null || empty($g['pairs'])) continue;
        $ref = (float)$g['snr_model'] + (float)$g['snr_off'];
        $band = $g['band'];
        $norm = [];
        foreach ($g['pairs'] as [$tx, $rx, $snr]) {
            $tx = station_call((string)$tx); $rx = station_call((string)$rx);
            if ($tx === '' || $rx === '' || !is_numeric($snr)) continue;
            [$ot, $kt] = station_offset($acc, 't', $tx, $band, $t, $memo);
            [$or, $kr] = station_offset($acc, 'r', $rx, $band, $t, $memo);
            // Ventet signal for akkurat disse stasjonene nær det kilden kan høre: de svake
            // spottene som ikke kom gjennom mangler, så avviket ville blitt for høyt.
            if ($ref + $ot + $or < $floor + STATION_CENSOR_MARGIN) continue;
            $r = clamp((float)$snr - $ref, -STATION_RESID_MAX, STATION_RESID_MAX);
            foreach ([['t', $tx, $r - $or], ['r', $rx, $r - $ot]] as [$role, $call, $x]) {
                $u = $upd[$role][$call][$band] ?? [0, 0.0, 0.0];
                $upd[$role][$call][$band] = [$u[0] + 1, $u[1] + $x, $u[2] + $x * $x];
            }
            if ($kt && $kr) $norm[] = (float)$snr - $ot - $or;
        }
        if (count($norm) >= STATION_NORM_MIN) {
            sort($norm);
            $g['snr_norm'] = round($norm[intdiv(count($norm), 2)], 1);
            $g['n_norm'] = count($norm);
        }
    }
    unset($g);
    // Oppdateres først etter hele timen (vekselvis tilpasning mot forrige times nivåer).
    foreach ($upd as $role => $calls) {
        foreach ($calls as $call => $bands) {
            foreach ($bands as $band => [$n, $s, $ss]) {
                [$w, $wr, $wrr, $ts] = $acc[$role][$call][$band] ?? [0.0, 0.0, 0.0, $hour];
                $d = exp(-max(0, $hour - $ts) / 86400 / STATION_TAU_D);
                $acc[$role][$call][$band] = [$w * $d + $n, $wr * $d + $s, $wrr * $d + $ss, max($hour, $ts)];
                $dirty["$role|$call|$band"] = true;
            }
        }
    }
    return $rows;
}

function stations_save(\PDO $db, string $src, array $acc, array $dirty): void
{
    if (!$dirty) return;
    $st = $db->prepare('REPLACE INTO calib_station (src, role, callsign, band, w, wr, wrr, ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?)');
    foreach (array_keys($dirty) as $k) {
        [$role, $call, $band] = explode('|', $k);
        [$w, $wr, $wrr, $ts] = $acc[$role][$call][$band];
        $st->execute([$src, $role, $call, $band, round($w, 4), round($wr, 3), round($wrr, 2), $ts]);
    }
}

function stations_prune(\PDO $db, int $now): void
{
    $db->prepare('DELETE FROM calib_station WHERE ts < ?')->execute([$now - STATION_KEEP_D * 86400]);
}

/** Nivåene for alle kjente stasjoner, som skrives til data/calib/stations.json. */
function stations_export(\PDO $db, int $now): array
{
    $sources = []; $n = 0;
    foreach (STATION_SOURCES as $src) {
        $out = ['t' => [], 'r' => []];
        foreach (stations_load($db, $src) as $role => $calls) {
            foreach ($calls as $call => $bands) {
                $l = station_level($bands, $now);
                if ($l['w'] < STATION_MIN_W) continue;
                $e = ['*' => round($l['*'], 1)];
                foreach ($l['wb'] as $band => $w) {
                    // Eget tall for båndet bare når det har noe data og skiller seg ut.
                    if ($w >= 2 && abs($l[$band] - $l['*']) >= 0.5) $e[$band] = round($l[$band], 1);
                }
                $out[$role][$call] = $e;
                $n++;
            }
            ksort($out[$role]);
        }
        $sources[$src] = ['t' => (object)$out['t'], 'r' => (object)$out['r']];
    }
    return [
        'version' => STATION_VERSION,
        'generated_at' => iso($now),
        'source' => 'Spotter fra PSKReporter og Reverse Beacon Network sammenlignet med den WSPR-kalibrerte modellen',
        'tau_d' => STATION_TAU_D, 'min_weight' => STATION_MIN_W, 'stations' => $n,
        // sources[kilde][t|r][kallesignal] = {"*": dB, bånd: dB}: målt minus forventet for en
        // gjennomsnittsstasjon. Trekk sender (t) og mottaker (r) fra SNR for å normalisere.
        'sources' => $sources,
    ];
}

// ---------- Bruk av nivåene (live-korreksjonen) ----------

/** data/calib/stations.json, lest én gang per kall. */
function stations_file(string $dataDir): ?array
{
    static $cache = [];
    if (!array_key_exists($dataDir, $cache)) {
        $d = json_decode((string)@file_get_contents("$dataDir/calib/stations.json"), true);
        $cache[$dataDir] = is_array($d) && isset($d['sources']) ? $d['sources'] : null;
    }
    return $cache[$dataDir];
}

/** Nivået fra stations.json for en stasjon, eller null når den ikke er kjent. Som station_offset i spots.py. */
function station_file_offset(?array $stations, string $src, string $role, string $call, string $band): ?float
{
    $e = $stations[$src][$role][station_call($call)] ?? null;
    if (!is_array($e)) return null;
    return (float)($e[$band] ?? $e['*']);
}
