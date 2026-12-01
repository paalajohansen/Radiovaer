<?php
// Hjelpeskript for test_php_parity.py: spørringen og cellene fra lib/wspr.php.
declare(strict_types=1);
require __DIR__ . '/../../../frontend/api/v1/lib/model.php';
require __DIR__ . '/../../../frontend/api/v1/lib/wspr.php';
use Radiovaer as M;

$job = json_decode(stream_get_contents(STDIN), true);
echo json_encode(['query' => M\wspr_query($job['since'], $job['until']), 'cells' => M\wspr_cells($job['raw'])],
    JSON_PRESERVE_ZERO_FRACTION);
