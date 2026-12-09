<?php
// Hjelpeskript for test_php_parity.py: leser en jobb som JSON på stdin og skriver svaret.
declare(strict_types=1);
require __DIR__ . '/../../../frontend/api/v1/lib/model.php';
use Radiovaer as M;

$job = json_decode(stream_get_contents(STDIN), true);
$kp = (float)$job['kp'];
$kpAt = M\kp_with_estimate(fn(float $t): float => $kp, $job['est'] ?? null);
$start = M\parse_time($job['start']);
$out = [];
$corr = $job['corr'] ?? 1.0;
$measured = $job['measured'] ?? [];
if (isset($job['stations'])) {
    $tec = M\tec_field($job['tec'] ?? null, $job['stations']);
    $nc = M\nowcast_paths($job['lat'], $job['lon'], $start, $job['stations'], (float)$job['sfi'], $kpAt, $tec);
    $corr = !empty($job['full']) ? $nc : array_map(fn($n) => $n['factor'], $nc);
    $out['nc'] = $nc;
}
$st = isset($job['station']) ? M\station_profile($job['station']['mode'] ?? null,
    isset($job['station']['power']) ? (float)$job['station']['power'] : null,
    isset($job['station']['gain']) ? (float)$job['station']['gain'] : null, $job['station']['noise'] ?? null) : null;
$vc = isset($job['rows']) ? M\voacap_at($job['lat'], $job['lon'], $job['rows']) : null;
$fc = M\forecast($job['lat'], $job['lon'], $start, (int)$job['hours'], (float)$job['sfi'], $kpAt, $corr, $vc,
    isset($job['vsfi']) ? (float)$job['vsfi'] : null, $job['events'] ?? null, $measured, (int)($job['step'] ?? 60),
    $job['cal'] ?? null, (bool)($job['trace'] ?? false), $st);
if (isset($job['wspr'])) {
    $wn = M\wspr_nowcast($job['lat'], $job['lon'], $job['wspr'], $st);
    $fc = M\apply_wspr($fc, $wn, M\parse_time($job['wspr_time']));
    $out['wn'] = $wn;
}
$out['fc'] = $fc;
echo json_encode($out, JSON_PRESERVE_ZERO_FRACTION);
