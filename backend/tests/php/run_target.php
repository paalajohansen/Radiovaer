<?php
// Hjelpeskript for test_target.py: regner prognosen mot et mål i PHP for en jobb på stdin.
declare(strict_types=1);
require __DIR__ . '/../../../frontend/api/v1/lib/model.php';
use Radiovaer as M;

$job = json_decode(stream_get_contents(STDIN), true);
$kp = (float)$job['kp'];
$kpAt = fn(float $t): float => $kp;
$start = M\parse_time($job['start']);
$st = isset($job['station']) ? M\station_profile($job['station']['mode'] ?? null,
    isset($job['station']['power']) ? (float)$job['station']['power'] : null,
    isset($job['station']['gain']) ? (float)$job['station']['gain'] : null, $job['station']['noise'] ?? null) : null;
if ($st && !empty($job['station']['antenna'])) $st['antenna'] = $job['station']['antenna'];
$vc = isset($job['rows']) ? M\voacap_at($job['lat'], $job['lon'], $job['rows']) : null;
$vsfi = isset($job['vsfi']) ? (float)$job['vsfi'] : null;
$fc = M\forecast($job['lat'], $job['lon'], $start, (int)$job['hours'], (float)$job['sfi'], $kpAt, 1.0, $vc, $vsfi,
    $job['events'] ?? null, [], (int)($job['step'] ?? 60), null, false, $st);
$path = M\target_path($job['lat'], $job['lon'], $job['tlat'], $job['tlon']);
if (!empty($job['ground'])) $path['ground'] = $job['ground'];
$corr = 1.0; $nc = null;
if (isset($job['stations'])) {
    $nc = M\nowcast_target($job['lat'], $job['lon'], $start, $job['stations'], (float)$job['sfi'], $kpAt, $path);
    $corr = $nc;
}
$vt = isset($job['corners']) ? M\voacap_target($job['lat'], $job['lon'], $job['corners'], $path['az'], $path['km']) : null;
$fc = M\add_target($fc, $job['lat'], $job['lon'], $path, (float)$job['sfi'], $kpAt, $corr, $vt, $vsfi, $job['events'] ?? null, $job['cal'] ?? null, $st);
echo json_encode(['path' => $path, 'nc' => $nc, 'corners' => M\target_corners($job['lat'], $job['lon'], $job['lats'], $job['lons']),
    'fc' => $fc], JSON_PRESERVE_ZERO_FRACTION);
