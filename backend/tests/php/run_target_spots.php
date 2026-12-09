<?php
// Hjelpeskript for test_target_spots.py: spotpar mot målet og virkningen på prognosen, i PHP.
declare(strict_types=1);
require __DIR__ . '/../../../frontend/api/v1/lib/model.php';
use Radiovaer as M;

$job = json_decode(stream_get_contents(STDIN), true);
$lat = (float)$job['lat']; $lon = (float)$job['lon'];
$start = M\parse_time('2026-12-08T20:00:00Z');
$kp = fn(float $t): float => 2.0;
$s = $job['station'] ?? null;
$st = $s ? M\station_profile($s['mode'] ?? null, isset($s['power']) ? (float)$s['power'] : null,
    isset($s['gain']) ? (float)$s['gain'] : null) : null;
$sp = M\merge_spots($job['sets']);
$path = M\target_path($lat, $lon, $job['tlat'], $job['tlon']);
$hours = M\add_target(M\forecast($lat, $lon, $start, 8, 150.0, $kp, 1.0, null, null, null, [], 30, null, false, $st), $lat, $lon, $path,
    150.0, $kp, 1.0, null, null, null, null, $st);
$obs = M\target_spots($lat, $lon, $path, $sp, $st);
$hours = M\apply_wspr($hours, $obs, M\parse_time($sp['time']));
echo json_encode(['obs' => $obs ?: new stdClass(), 'hours' => $hours], JSON_PRESERVE_ZERO_FRACTION);
