"""scripts/chain_test.py's analysis: comb lines in the IQ window, floors that compare between configurations."""
from __future__ import annotations

import importlib.util
import pathlib

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("chain_test", ROOT / "scripts" / "chain_test.py")
ct = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ct)


def test_comb_lines_cover_the_three_2m_lines_and_skip_dc():
    assert ct.comb_lines(145_620_000) == [144_750_000, 145_500_000, 146_250_000]
    assert ct.comb_lines(250_120_000) == [249_750_000, 250_500_000]
    assert 145_500_000 not in ct.comb_lines(145_500_000)            # on the DC spike


def _cu8(path, center, amp, seed):
    rng = np.random.default_rng(seed)
    n = ct.IQ_RATE // 2
    t = np.arange(n) / ct.IQ_RATE
    z = amp * (rng.normal(size=n) + 1j * rng.normal(size=n)) + 4 * np.exp(2j * np.pi * (145_500_000 - center) * t)
    iq = np.empty(2 * n, np.uint8)
    iq[0::2], iq[1::2] = np.clip(127.4 + z.real, 0, 255), np.clip(127.4 + z.imag, 0, 255)
    iq.tofile(path)


def test_floor_drops_with_less_noise_and_the_comb_line_shows(tmp_path):
    _cu8(tmp_path / "a.cu8", 145_620_000, 6.0, 1)
    _cu8(tmp_path / "b.cu8", 145_620_000, 2.0, 2)
    a, b = ct.iq_stats(tmp_path / "a.cu8", 145_620_000), ct.iq_stats(tmp_path / "b.cu8", 145_620_000)
    assert 8 < a["floor_dbfs_hz"] - b["floor_dbfs_hz"] < 11                # 3x the noise amplitude: ~9.5 dB
    assert b["comb_db"]["145.500"] > 20 and a["clip_frac"] == 0
