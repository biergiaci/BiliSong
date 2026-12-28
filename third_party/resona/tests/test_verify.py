"""Unit tests for two-stage local acoustic verification (bandpass NCC + speed/mismatch control)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf

from resona.models import Verdict
from resona.verify import verify_candidate


def _make_rich_signal(duration: float, sr: int = 11025, seed: int = 42, base_freq: float = 220.0) -> np.ndarray:
    """Synthesize a broadband musical-like signal with harmonic sweeps and rhythmic pulses."""
    rng = np.random.default_rng(seed)
    n = int(round(duration * sr))
    t = np.arange(n, dtype=np.float64) / sr
    sig = (
        0.35 * np.sin(2 * np.pi * (base_freq + 40.0 * np.sin(2 * np.pi * 0.4 * t)) * t)
        + 0.25 * np.sin(2 * np.pi * (base_freq * 2.0 + 80.0 * np.cos(2 * np.pi * 0.7 * t)) * t)
        + 0.20 * np.sin(2 * np.pi * (base_freq * 4.0 + 110.0 * np.sin(2 * np.pi * 1.1 * t)) * t)
        + 0.15 * rng.standard_normal(n)
    )
    # Add rhythmic envelope
    env = 0.6 + 0.4 * np.sin(2 * np.pi * 2.1 * t)
    sig = sig * env
    sig /= np.max(np.abs(sig)) + 1e-9
    return (sig * 0.8).astype(np.float32)


def test_verify_exact_master_match(tmp_path: Path) -> None:
    sr = 11025
    full = _make_rich_signal(60.0, sr=sr, seed=7)
    # Extract 18s clip starting at 23.5s, plus slight noise and polarity inversion
    offset_sec = 23.5
    clip_dur = 18.0
    s0 = int(offset_sec * sr)
    s1 = s0 + int(clip_dur * sr)
    rng = np.random.default_rng(99)
    query = -full[s0:s1] + 0.05 * rng.standard_normal(s1 - s0).astype(np.float32)

    cand_path = tmp_path / "cand.wav"
    query_path = tmp_path / "query.wav"
    sf.write(cand_path, full, sr)
    sf.write(query_path, query, sr)

    res = verify_candidate(query_path, cand_path, candidate_title="Test Master", check_chroma=False)
    assert res.verdict == Verdict.VERIFIED_MASTER
    assert abs(res.best_start_seconds - offset_sec) < 0.05
    assert res.best_abs_ncc > 0.90
    assert res.peak_to_p99_ratio > 6.0


def test_verify_rejects_unrelated_false_positive(tmp_path: Path) -> None:
    sr = 11025
    sig_a = _make_rich_signal(50.0, sr=sr, seed=1, base_freq=220.0)
    sig_b = _make_rich_signal(15.0, sr=sr, seed=2026, base_freq=311.13)

    cand_path = tmp_path / "cand.wav"
    query_path = tmp_path / "query.wav"
    sf.write(cand_path, sig_a, sr)
    sf.write(query_path, sig_b, sr)

    res = verify_candidate(
        query_path, cand_path, candidate_title="False Positive", check_speed_grid=False, check_chroma=False
    )
    assert res.verdict == Verdict.UNIDENTIFIED
    assert res.best_abs_ncc < 0.20
    assert res.rejected_reason == "waveform_and_melody_mismatch"


def test_verify_detects_speed_altered_clip(tmp_path: Path) -> None:
    sr = 11025
    full = _make_rich_signal(60.0, sr=sr, seed=123)
    # Take 12s from 15.0s and speed it up by 1.10x (compressing duration to ~10.9s)
    raw_seg = full[int(15.0 * sr) : int(27.0 * sr)]
    sped_len = int(round(raw_seg.size / 1.10))
    sped = np.interp(
        np.linspace(0.0, 1.0, sped_len),
        np.linspace(0.0, 1.0, raw_seg.size),
        raw_seg,
    ).astype(np.float32)

    cand_path = tmp_path / "cand.wav"
    query_path = tmp_path / "query_sped.wav"
    sf.write(cand_path, full, sr)
    sf.write(query_path, sped, sr)

    res = verify_candidate(query_path, cand_path, candidate_title="Sped Track", check_chroma=False)
    assert res.verdict == Verdict.VERIFIED_MODIFIED
    assert abs(res.speed_factor - 1.10) <= 0.02
    assert abs(res.best_start_seconds - 15.0) < 0.5
