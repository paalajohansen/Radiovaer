"""Rimelighetssjekken må bli ferdig på serveren: spotparene nær stedet plukkes ut én gang."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parents[2] / "frontend" / "api" / "v1" / "lib"
pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="trenger php")


def test_near_links_give_the_same_target_spots():
    code = f'''require "{LIB}/forecast_run.php"; use Radiovaer as M;
mt_srand(7); $links = [];
for ($i = 0; $i < 3000; $i++) {{
    $a = [50 + mt_rand(0, 2000) / 100, -10 + mt_rand(0, 4000) / 100];
    $b = [40 + mt_rand(0, 3500) / 100, -30 + mt_rand(0, 9000) / 100];
    $links[] = ['a' => $a, 'b' => $b, 'band' => ['20m', '40m', '80m'][$i % 3], 'n' => 1 + $i % 4, 'snr' => -10 + $i % 20,
        'src' => ['wspr', 'psk', 'rbn'][$i % 3]];
}}
$spots = ['time' => '2026-12-30T19:00:00Z', 'cells' => [], 'links' => $links, 'link_srcs' => ['wspr', 'psk', 'rbn']];
$near = M\\spots_near_links($spots, 59.91, 10.75);
$out = [];
foreach ([[800, 90], [1400, 180], [2200, 270], [3300, 45]] as [$km, $az]) {{
    [$tl, $to] = M\\destination(59.91, 10.75, $az, $km);
    $p = M\\target_path(59.91, 10.75, $tl, $to);
    $out[] = [M\\target_spots(59.91, 10.75, $p, $spots), M\\target_spots(59.91, 10.75, $p, $near)];
}}
echo json_encode(['n' => count($near['links']), 'pairs' => $out]);'''
    r = json.loads(subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True).stdout)
    assert 0 < r["n"] < 3000
    for full, near in r["pairs"]:
        assert full == near
    assert any(full for full, _ in r["pairs"])


def test_es_cells_near_give_the_same_es_prob():
    # apply_es bruker bare cellene nær punktene (es_cells_near); es_prob skal gi det samme som med alle.
    code = f'''require "{LIB}/model.php"; use Radiovaer as M;
mt_srand(3); $cells = [];
for ($i = 0; $i < 800; $i++) {{
    $cells[] = ['lat' => 40 + mt_rand(0, 3000) / 100, 'lon' => -20 + mt_rand(0, 6000) / 100, 'mhz' => [21.1, 24.9, 28.1, 50.3][$i % 4],
        'n' => 1 + $i % 6, 'time' => sprintf('2026-12-29T08:%02d:00Z', $i % 60), 'src' => 'psk'];
}}
$t = M\\parse_time('2026-12-29T09:00:00Z'); $out = [];
foreach ([[[59.9, 10.7]], [[60.2, 12.0], [61.0, 20.0]], [[45.0, 5.0]]] as $pts) {{
    $near = M\\es_cells_near($pts, $cells);
    foreach ([7.1, 14.2, 21.2, 28.5, 50.3] as $f) {{
        $out[] = [M\\es_prob($pts, $t, $f, 1300.0, 0.05, $cells, null), M\\es_prob($pts, $t, $f, 1300.0, 0.05, $near, null), count($near)];
    }}
}}
echo json_encode($out);'''
    out = json.loads(subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True).stdout)
    for full, near, n in out:
        assert full == pytest.approx(near, abs=1e-12) and n < 800
    assert any(full > 0.05 for full, _, _ in out)
