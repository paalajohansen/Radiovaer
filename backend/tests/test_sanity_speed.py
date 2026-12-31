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
