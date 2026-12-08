<?php
// Hjelpeskript for test_solarwind.py: leser {wind, mag, now, kp, times} på stdin og skriver
// oppsummeringen fra sw_summarize() og Kp ved hvert tidspunkt etter kp_with_solarwind().
declare(strict_types=1);
require __DIR__ . '/../../../frontend/api/v1/lib/solarwind.php';
use Radiovaer as M;

$job = json_decode(stream_get_contents(STDIN), true);
$now = M\parse_time($job['now']);
$sw = M\sw_summarize($job['wind'], $job['mag'], $now);
$kp = (float)$job['kp'];
$kpAt = M\kp_with_solarwind(fn(float $t): float => $kp, $sw, $now);
echo json_encode([
    'sw' => $sw,
    'kp' => array_map(fn($t) => $kpAt(M\parse_time($t)), $job['times']),
], JSON_PRESERVE_ZERO_FRACTION);
