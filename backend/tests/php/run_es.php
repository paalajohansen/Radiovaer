<?php
// Hjelpeskript for test_es.py: Es-cellene og ionosondene fra lib/es.php.
declare(strict_types=1);
require __DIR__ . '/../../../frontend/api/v1/lib/model.php';
require __DIR__ . '/../../../frontend/api/v1/lib/wspr.php';
require __DIR__ . '/../../../frontend/api/v1/lib/spots.php';
require __DIR__ . '/../../../frontend/api/v1/lib/es.php';
use Radiovaer as M;

$job = json_decode(stream_get_contents(STDIN), true);
$now = (int)M\parse_time($job['now']);
[$cells, $sondes, $info] = M\es_latest($job['live'], $job['sets'], $job['stations'], $job['lat'], $job['lon'], $now);
echo json_encode(['query' => M\es_wspr_query($now - 3600), 'wspr' => M\es_wspr_cells($job['raw']),
    'links' => M\es_link_cells($job['links'], $job['now']), 'cells' => $cells, 'sondes' => $sondes, 'info' => $info],
    JSON_PRESERVE_ZERO_FRACTION);
