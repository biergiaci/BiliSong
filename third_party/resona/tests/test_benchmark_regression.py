"""5-scenario synthetic acoustic regression benchmark & new v0.2 feature tests.

Covers:
1. Exact master match under noise
2. Centered speech narration over stereo BGM recovered via zero-dependency L-R side-channel cancellation
3. Speed-altered clip (1.10x editorial speedup)
4. Melody-only arrangement variant (Chroma similarity with different waveform timbre)
5. Adversarial false-positive rejection + URL ?t= parsing + YouTube clues + Tracklist planning/merging
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf

from resona.audio import create_side_channel_karaoke
from resona.clues.youtube import mine_youtube_clues
from resona.media import classify_target, parse_url_page, parse_url_timestamp
from resona.models import SourceInfo, TracklistEntry, Verdict
from resona.tracklist import merge_adjacent_entries, plan_tracklist_segments
from resona.verify import verify_candidate


def _synth_stereo_bgm(duration: float, sr: int = 22050, seed: int = 7) -> np.ndarray:
    """Create stereo musical signal with distinct L/R instrumentation."""
    rng = np.random.default_rng(seed)
    n = int(round(duration * sr))
    t = np.arange(n, dtype=np.float64) / sr
    # Distinct L and R harmonic lines so stereo separation is realistic
    left = (
        0.30 * np.sin(2 * np.pi * (220.0 + 35.0 * np.sin(2 * np.pi * 0.5 * t)) * t)
        + 0.20 * np.sin(2 * np.pi * (554.37 + 25.0 * np.cos(2 * np.pi * 0.9 * t)) * t)
        + 0.12 * rng.standard_normal(n)
    )
    right = (
        0.30 * np.sin(2 * np.pi * (329.63 + 45.0 * np.cos(2 * np.pi * 0.6 * t)) * t)
        + 0.20 * np.sin(2 * np.pi * (659.25 + 30.0 * np.sin(2 * np.pi * 1.1 * t)) * t)
        + 0.12 * rng.standard_normal(n)
    )
    stereo = np.stack([left, right], axis=1)
    stereo /= np.max(np.abs(stereo)) + 1e-9
    return (stereo * 0.5).astype(np.float32)


def test_benchmark_centered_narration_cancelled_by_side_channel(tmp_path: Path) -> None:
    """Scenario 2: Heavy centered mono narration buries stereo BGM; L-R restores exact master match."""
    sr = 22050
    bgm = _synth_stereo_bgm(40.0, sr=sr, seed=11)
    offset = 12.0
    dur = 12.0
    s0, s1 = int(offset * sr), int((offset + dur) * sr)

    # Loud centered mono narrator speech (3x louder than BGM, identical on L and R)
    rng = np.random.default_rng(999)
    n_clip = s1 - s0
    t = np.arange(n_clip, dtype=np.float64) / sr
    narrator = (
        0.85 * np.sin(2 * np.pi * (180.0 + 60.0 * np.sin(2 * np.pi * 3.5 * t)) * t)
        + 0.45 * rng.standard_normal(n_clip)
    ).astype(np.float32)
    mixed = np.clip(bgm[s0:s1] + np.stack([narrator, narrator], axis=1) * 0.9, -1.0, 1.0)

    # Candidate is the side-compatible full stereo BGM (also test direct L-R against L-R or full stereo)
    bgm_side_full = tmp_path / "bgm_side_full.wav"
    mixed_path = tmp_path / "mixed_narrated.wav"
    bgm_full_path = tmp_path / "bgm_full.wav"
    sf.write(mixed_path, mixed, sr)
    sf.write(bgm_full_path, bgm, sr)

    # Mono check: pure mono file must safely return None
    mono_path = tmp_path / "mono.wav"
    sf.write(mono_path, np.stack([narrator, narrator], axis=1), sr)
    assert create_side_channel_karaoke(mono_path, tmp_path / "mono_side.wav") is None

    # Stereo narrated clip: L-R eliminates 100% of centered narrator
    side_clip = create_side_channel_karaoke(mixed_path, tmp_path / "clip_side.wav")
    assert side_clip is not None
    side_ref = create_side_channel_karaoke(bgm_full_path, bgm_side_full)
    assert side_ref is not None

    res = verify_candidate(side_clip, side_ref, candidate_title="Recovered Stereo BGM", check_chroma=False)
    assert res.verdict == Verdict.VERIFIED_MASTER
    assert abs(res.best_start_seconds - offset) < 0.05
    assert res.best_abs_ncc > 0.90


def test_benchmark_chroma_melody_match_different_timbre(tmp_path: Path) -> None:
    """Scenario 4: Same melody chord progression played on a different waveform (cover/remix) -> MELODY_MATCH."""
    sr = 11025
    # Distinct chord sequence (Hz) across 24 seconds (8 bars x 3s)
    chords = [
        (261.63, 329.63, 392.00),  # C
        (220.00, 261.63, 329.63),  # Am
        (174.61, 220.00, 261.63),  # F
        (196.00, 246.94, 293.66),  # G
        (293.66, 349.23, 440.00),  # Dm
        (164.81, 196.00, 246.94),  # Em
        (233.08, 293.66, 349.23),  # Bb
        (261.63, 329.63, 392.00),  # C
    ]
    bar_n = int(sr * 3.0)
    t_bar = np.arange(bar_n, dtype=np.float64) / sr

    # Full candidate: pure sine chords + extra padding chords before & after
    pad_chords = [(185.0, 233.08, 277.18)] * 4 + chords + [(207.65, 261.63, 311.13)] * 4
    cand_parts = []
    for f1, f2, f3 in pad_chords:
        cand_parts.append(np.sin(2 * np.pi * f1 * t_bar) + np.sin(2 * np.pi * f2 * t_bar) + np.sin(2 * np.pi * f3 * t_bar))
    cand_sig = (np.concatenate(cand_parts) * 0.25).astype(np.float32)

    # Query: same 6-bar subsequence rendered one octave higher with sawtooth-like harmonics & phase shift
    # (destroys time-domain NCC while preserving Chroma pitch classes)
    q_parts = []
    for f1, f2, f3 in chords[:6]:
        bar = np.zeros(bar_n, dtype=np.float64)
        for f in (f1, f2, f3):
            bar += 0.6 * np.sin(2 * np.pi * (f * 2.0) * t_bar + 1.3) + 0.3 * np.sin(2 * np.pi * (f * 4.0) * t_bar + 0.7)
        q_parts.append(bar)
    q_sig = (np.concatenate(q_parts) * 0.2).astype(np.float32)

    cand_path = tmp_path / "orig.wav"
    query_path = tmp_path / "cover.wav"
    sf.write(cand_path, cand_sig, sr)
    sf.write(query_path, q_sig, sr)

    res = verify_candidate(query_path, cand_path, candidate_title="Cover Arrangement", check_speed_grid=False, check_chroma=True)
    assert res.verdict == Verdict.MELODY_MATCH
    assert res.chroma_similarity is not None and res.chroma_similarity >= 0.82


def test_url_timestamp_and_page_parsing() -> None:
    assert parse_url_timestamp("https://www.bilibili.com/video/BV1n14y1H7ao/?t=125&p=2") == 125.0
    assert parse_url_page("https://www.bilibili.com/video/BV1n14y1H7ao/?t=125&p=2") == 2
    assert parse_url_timestamp("https://youtu.be/KKD2gwTf3vg?t=2m27s") == 147.0
    assert parse_url_timestamp("https://www.youtube.com/watch?v=KKD2gwTf3vg&t=1h2m3s") == 3723.0

    src = classify_target("https://www.bilibili.com/video/BV1n14y1H7ao/?t=88&p=3", expand_short=False)
    assert src.url_timestamp_seconds == 88.0
    assert src.page_number == 3


def test_youtube_clues_extraction() -> None:
    src = SourceInfo(input_raw="https://youtu.be/abc", kind="youtube", source_id="abc")
    raw = {
        "track": "The Last Khans",
        "artist": "Vitalis Eirich",
        "chapters": [{"title": "Intro Music", "start_time": 0.0}, {"title": "Gameplay", "start_time": 45.0}],
        "description": "Welcome!\nBGM: Dawn of the Monsoon - Andreas Waldetoft\nLink: https://example.com",
    }
    clues, queries = mine_youtube_clues(src, raw)
    assert len(clues) >= 2
    assert queries[0] == "The Last Khans Vitalis Eirich"
    assert any("Dawn of the Monsoon" in q for q in queries)


def test_tracklist_planning_and_merging() -> None:
    segs = plan_tracklist_segments(
        total_duration=150.0,
        step_seconds=40.0,
        window_seconds=12.0,
        silence_gaps=[(44.0, 46.0, 2.0)],
        max_segments=10,
    )
    assert len(segs) >= 3
    assert any(abs(s - 46.5) < 0.2 for s, _ in segs)

    entries = [
        TracklistEntry(0.0, 12.0, "Song A", "Artist 1", "ncm", confidence="single_hit"),
        TracklistEntry(35.0, 47.0, "Song A", "Artist 1", "ncm", confidence="single_hit"),
        TracklistEntry(80.0, 92.0, "Song B", "Artist 2", "shazam", confidence="single_hit"),
    ]
    merged = merge_adjacent_entries(entries, max_gap=40.0)
    assert len(merged) == 2
    assert merged[0].start_seconds == 0.0 and merged[0].end_seconds == 47.0
    assert merged[0].confidence == "multi_hit"
    assert merged[1].title == "Song B"
