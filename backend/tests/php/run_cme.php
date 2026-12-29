<?php
// Hjelpeskript for test_donki.py: leser {cme, now, kp, times} på stdin og skriver Kp ved hvert
// tidspunkt etter kp_with_cme().
declare(strict_types=1);
require __DIR__ . '/../../../frontend/api/v1/lib/model.php';
use Radiovaer as M;

$job = json_decode(stream_get_contents(STDIN), true);
$now = M\parse_time($job['now']);
$kp = (float)$job['kp'];
$kpAt = M\kp_with_cme(fn(float $t): float => $kp, $job['cme'], $now);
echo json_encode(['kp' => array_map(fn($t) => $kpAt(M\parse_time($t)), $job['times'])], JSON_PRESERVE_ZERO_FRACTION);
