<?php
// Hjelpeskript for test_calib_cme.py: leser {snapshots: [[now, indices]], now} på stdin, logger hver
// time med cme_log() i en SQLite-base i minnet og skriver cme_calib_compute().
declare(strict_types=1);
require __DIR__ . '/../../../frontend/api/v1/lib/calib.php';
use Radiovaer as M;

$job = json_decode(stream_get_contents(STDIN), true);
$db = new \PDO('sqlite::memory:', null, null, [\PDO::ATTR_ERRMODE => \PDO::ERRMODE_EXCEPTION]);
$logged = [];
foreach ($job['snapshots'] as [$now, $live]) $logged[] = M\cme_log($db, $live, (int)$now);
echo json_encode(['logged' => $logged, 'cal' => M\cme_calib_compute($db, (int)$job['now'])], JSON_PRESERVE_ZERO_FRACTION);
