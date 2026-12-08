<?php
// Hjelpeskript for test_spots.py: cellene og sammenslåingen fra lib/spots.php og lib/model.php.
declare(strict_types=1);
require __DIR__ . '/../../../frontend/api/v1/lib/model.php';
require __DIR__ . '/../../../frontend/api/v1/lib/wspr.php';
require __DIR__ . '/../../../frontend/api/v1/lib/spots.php';
use Radiovaer as M;

$job = json_decode(stream_get_contents(STDIN), true);
$out = [
    'pskr' => M\build_cells(M\pskr_reports($job['xml']), 'pskr'),
    'rbn' => M\build_cells(M\rbn_reports($job['rbn']), 'rbn'),
    'dxc' => M\build_cells(M\dxc_reports($job['dxc'], M\parse_time($job['since'])), 'dxc'),
    'square' => M\square_of($job['lat'], $job['lon']),
    'url' => M\pskr_url('JO59'),
    'links' => [
        'pskr' => M\build_links(M\pskr_reports($job['xml']), 'pskr'),
        'rbn' => M\build_links(M\rbn_reports($job['rbn']), 'rbn'),
        'dxc' => M\build_links(M\dxc_reports($job['dxc'], M\parse_time($job['since'])), 'dxc'),
    ],
];
$out['merged'] = M\merge_spots($job['sets']);
$out['wn'] = M\wspr_nowcast($job['lat'], $job['lon'], $out['merged']['cells']);
echo json_encode($out, JSON_PRESERVE_ZERO_FRACTION);
