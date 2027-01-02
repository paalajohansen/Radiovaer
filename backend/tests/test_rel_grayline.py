"""Grålinja i sjansen for QSO: jevn i solhøyden, ikke av og på.

Rimelighetssjekken 2. jan. 2027: 29 sprang mellom nabomål om morgenen, for eksempel 160 m fra Oslo mot øst
93 % på 2000 km og 16 % på 2200 km kl. 06 UTC. Grålinjeløftet (ett trinn, rundt 10 dB i SNR for FT8) slo av
der soloppgangen i målenden passerte +3°.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from tests.test_rel_absorption import LIB, rel

pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="trenger php")


def php(body: str):
    code = f'require "{LIB}/model.php"; use Radiovaer as M; echo json_encode({body});'
    return json.loads(subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True).stdout)


def test_grayline_weight_is_smooth_along_the_path():
    rows = php("array_map(function ($km) { [$a, $b] = M\\destination(59.91, 10.75, 90.0, (float)$km);"
               " $t = M\\parse_time('2027-01-02T06:00:00Z');"
               " return [$km, M\\target_grayline_weight(59.91, 10.75, $a, $b, $t), (bool)M\\target_grayline(59.91, 10.75, $a, $b, $t)]; },"
               " range(1400, 3000, 100))")
    ws = [w for _, w, _ in rows]
    # Nabomål 200 km fra hverandre (som i sjekken): vekten endrer seg høyst en tredel.
    assert max(abs(a - b) for a, b in zip(ws, ws[2:])) < 0.34
    # Der ratingen får løftet, er vekten over 0,5; der den mister det, under.
    assert all((w >= 0.5) == on for _, w, on in rows if abs(w - 0.5) > 0.06)
    assert ws[0] > 0.9 and ws[-1] == 0.0
    # Ingen gråsone midt på dagen.
    assert php("M\\target_grayline_weight(59.91, 10.75, 45.0, 10.0, M\\parse_time('2027-01-02T12:00:00Z'))") == 0


def test_grayline_counts_in_snr_with_its_weight():
    # 80 m, VOACAP-SNR 18 dB-Hz (krav 15): med hele løftet (trinn og vekt 1), halvt (vekt 0,5) og uten.
    base = {"snr": {"80m": 18.0}, "r0": {"80m": 1}}
    full = rel({"80m": {"rating": 2, "es": False, "p_open": 70}}, {**base, "gl": ["80m"], "glw": {"80m": 1.0}}, "80m", muf=9.0)
    half_on = rel({"80m": {"rating": 2, "es": False, "p_open": 70}}, {**base, "gl": ["80m"], "glw": {"80m": 0.55}}, "80m", muf=9.0)
    half_off = rel({"80m": {"rating": 1, "es": False, "p_open": 70}}, {**base, "glw": {"80m": 0.45}}, "80m", muf=9.0)
    none = rel({"80m": {"rating": 1, "es": False, "p_open": 70}}, base, "80m", muf=9.0)
    assert full["rel"] > half_on["rel"] >= half_off["rel"] > none["rel"]
    # Rett på hver side av grensen for trinnet: nesten samme sjanse (historikken p_open er lik her; live veier den 0).
    assert half_on["rel"] - half_off["rel"] < 10
