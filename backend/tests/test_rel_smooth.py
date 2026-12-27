"""Sjansen for QSO: MUF-leddet jevnet ut over ± en halvtime, og LUF-leddet for bånd uten SNR fra VOACAP."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "frontend" / "api" / "v1" / "lib" / "reliability.php"
pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="trenger php")


def php(body: str):
    code = f'require "{LIB}"; use Radiovaer as M; echo json_encode({body});'
    return json.loads(subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True).stdout)


def hours(mufs, step=30):
    return "[" + ",".join(f"['time' => M\\iso(1766700000 + {step * 60} * {i}), 'paths' => ['target' => ['muf' => {m}]]]"
                          for i, m in enumerate(mufs)) + "]"


def test_muf_factor_is_smoothed_over_half_an_hour():
    # MUF faller fra 13 til 8 MHz på en halvtime ved solnedgang; 30 m (10,12 MHz).
    sharp = php("[M\\rel_muf(13.0, 10.12), M\\rel_muf(8.0, 10.12)]")
    smooth = php(f"[M\\rel_muf_smooth({hours([13, 13, 8, 8])}, 1, 10.12, null), M\\rel_muf_smooth({hours([13, 13, 8, 8])}, 2, 10.12, null)]")
    assert sharp[0] - sharp[1] > 0.9
    assert smooth[0] - smooth[1] < 0.55
    # Jevn MUF endrer ingenting; med timessteg er naboen halvveis.
    assert php(f"M\\rel_muf_smooth({hours([9, 9, 9])}, 1, 10.12, null)") == pytest.approx(php("M\\rel_muf(9.0, 10.12)"))
    h = php(f"M\\rel_muf_smooth({hours([13, 8], 60)}, 0, 10.12, null)")
    assert h == pytest.approx(0.75 * php("M\\rel_muf(13.0, 10.12)") + 0.25 * php("M\\rel_muf(10.5, 10.12)"))


def test_bands_without_snr_get_a_luf_estimate():
    c = "['rating' => 3, 'es' => false, 'p_open' => 97]"
    assert php(f"M\\rel_parts({c}, null, 3, 1.0, M\\SNR_LEVELS)")[:2] == [0.97, None]
    hist, phys, _ = php(f"M\\rel_parts({c}, null, 3, 1.0, M\\SNR_LEVELS, M\\rel_luf(1.6, 1.85))")
    assert hist == 0.97 and 0.8 < phys < 0.9
    # Godt under LUF (dagslys i D-laget): nesten 0.
    assert php("M\\rel_luf(3.7, 1.85)") < 0.01
