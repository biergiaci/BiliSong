"""Two-stage local acoustic verification (bandpass sliding NCC + speed/Chroma fallback).

Verification methodology builds upon Snoop2023's compare_candidate.py (MIT):
- Stage 1: 120-5000 Hz zero-phase Butterworth bandpass + FFT sliding normalized cross-correlation
  with peak-vs-background-p99 contrast and multi-subsegment offset linearity check.
- Stage 2: When Stage 1 is inconclusive (e.g., edited speed change or different arrangement/cover),
  runs a micro-speed NCC sweep and Chroma CQT melody cosine similarity check.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import librosa
import numpy as np
from scipy.signal import butter, fftconvolve, sosfiltfilt

from resona.models import Verdict, VerificationResult


def _load_bandpass(
    path: Path,
    sample_rate: int = 11025,
    low_hz: float = 120.0,
    high_hz: float = 5000.0,
    offset: float = 0.0,
    duration: float | None = None,
) -> np.ndarray:
    audio, _ = librosa.load(
        str(path),
        sr=sample_rate,
        mono=True,
        offset=max(0.0, float(offset)),
        duration=duration,
    )
    if audio.size < 32:
        return audio.astype(np.float64)
    nyq = sample_rate / 2.0
    hi = min(high_hz, nyq * 0.95)
    lo = min(low_hz, hi * 0.5)
    sos = butter(6, [lo, hi], btype="bandpass", fs=sample_rate, output="sos")
    return sosfiltfilt(sos, audio).astype(np.float64)


def sliding_ncc(reference: np.ndarray, query: np.ndarray) -> np.ndarray:
    """Compute exact sliding normalized cross-correlation using FFT + cumulative variance."""
    if query.size == 0 or reference.size == 0:
        raise ValueError("Empty audio passed to sliding_ncc")
    if query.size > reference.size:
        raise ValueError(
            f"Query ({query.size} samples) must not be longer than candidate ({reference.size} samples)"
        )
    centered_query = query - float(np.mean(query))
    query_norm = float(np.linalg.norm(centered_query))
    if query_norm < 1e-12:
        raise ValueError("Query segment is silent / zero variance")

    dots = fftconvolve(reference, centered_query[::-1], mode="valid")
    n = query.size
    prefix = np.concatenate(([0.0], np.cumsum(reference)))
    prefix_sq = np.concatenate(([0.0], np.cumsum(reference * reference)))
    sums = prefix[n:] - prefix[:-n]
    sums_sq = prefix_sq[n:] - prefix_sq[:-n]
    variances = np.maximum(sums_sq - (sums * sums / n), 0.0)
    denom = np.sqrt(variances) * query_norm
    return np.divide(dots, denom, out=np.zeros_like(dots), where=denom > 1e-12)


def _summarize_ncc(scores: np.ndarray, query_size: int, sample_rate: int) -> dict[str, float]:
    abs_scores = np.abs(scores)
    peak_idx = int(np.argmax(abs_scores))
    peak = float(scores[peak_idx])
    abs_peak = abs(peak)

    # Exclude +/- query length around peak so side-lobes of the true hit don't inflate background p99
    mask = np.ones(abs_scores.size, dtype=bool)
    lo = max(0, peak_idx - query_size)
    hi = min(mask.size, peak_idx + query_size + 1)
    mask[lo:hi] = False
    bg = abs_scores[mask] if np.any(mask) else abs_scores
    bg_med = float(np.median(bg))
    bg_p99 = float(np.quantile(bg, 0.99))
    ratio = abs_peak / max(bg_p99, 1e-6)
    return {
        "peak_idx": float(peak_idx),
        "best_start": peak_idx / sample_rate,
        "best_end": (peak_idx + query_size) / sample_rate,
        "best_ncc": peak,
        "best_abs_ncc": abs_peak,
        "bg_median": bg_med,
        "bg_p99": bg_p99,
        "ratio": ratio,
    }


def _chroma_similarity(query_path: Path, candidate_path: Path, sr: int = 11025) -> tuple[float, float] | None:
    """Compute sliding cosine similarity on L2-normalized Chroma CQT features (tempo-tolerant melody check)."""
    try:
        q_y, _ = librosa.load(str(query_path), sr=sr, mono=True, duration=30.0)
        c_y, _ = librosa.load(str(candidate_path), sr=sr, mono=True, duration=480.0)
        if q_y.size < sr * 4 or c_y.size < q_y.size:
            return None
        hop = 1024
        q_ch = librosa.feature.chroma_cqt(y=q_y, sr=sr, hop_length=hop)
        c_ch = librosa.feature.chroma_cqt(y=c_y, sr=sr, hop_length=hop)
        q_ch = q_ch / (np.linalg.norm(q_ch, axis=0, keepdims=True) + 1e-9)
        c_ch = c_ch / (np.linalg.norm(c_ch, axis=0, keepdims=True) + 1e-9)

        nq = q_ch.shape[1]
        nc = c_ch.shape[1]
        if nq >= nc or nq < 10:
            return None
        # Sliding frame-wise dot product averaged over nq frames
        sims = np.zeros(nc - nq + 1, dtype=np.float64)
        for pitch in range(12):
            sims += np.correlate(c_ch[pitch], q_ch[pitch], mode="valid")
        sims /= float(nq)
        peak_i = int(np.argmax(sims))
        peak_val = float(sims[peak_i])
        mask = np.ones(sims.size, dtype=bool)
        mask[max(0, peak_i - nq) : min(sims.size, peak_i + nq + 1)] = False
        bg = sims[mask] if np.any(mask) else sims
        p95 = float(np.quantile(bg, 0.95))
        return round(peak_val, 4), round(peak_val - p95, 4)
    except Exception:
        return None


def verify_candidate(
    query_path: Path,
    candidate_path: Path,
    candidate_title: str = "",
    candidate_artist: str = "",
    candidate_url: str | None = None,
    sample_rate: int = 11025,
    low_hz: float = 120.0,
    high_hz: float = 5000.0,
    check_speed_grid: bool = True,
    check_chroma: bool = True,
) -> VerificationResult:
    """Verify whether `query_path` actually comes from `candidate_path`."""
    q_sig = _load_bandpass(query_path, sample_rate=sample_rate, low_hz=low_hz, high_hz=high_hz)
    c_sig = _load_bandpass(candidate_path, sample_rate=sample_rate, low_hz=low_hz, high_hz=high_hz)

    q_dur = q_sig.size / sample_rate
    c_dur = c_sig.size / sample_rate

    # Handle shorter previews (e.g., 30s Apple Music preview vs 44s intro):
    # if candidate is shorter than query, slice the middle portion of query that fits inside candidate.
    used_query = q_sig
    query_slice_offset = 0.0
    if q_sig.size > c_sig.size:
        fit_len = max(int(sample_rate * 4.0), int(c_sig.size * 0.65))
        if fit_len >= c_sig.size:
            return VerificationResult(
                candidate_title=candidate_title or candidate_path.stem,
                candidate_artist=candidate_artist,
                candidate_url=candidate_url,
                candidate_duration_seconds=round(c_dur, 3),
                query_duration_seconds=round(q_dur, 3),
                sample_rate=sample_rate,
                bandpass_hz=[low_hz, high_hz],
                best_start_seconds=0.0,
                best_end_seconds=0.0,
                best_ncc=0.0,
                best_abs_ncc=0.0,
                background_median=0.0,
                background_p99=0.0,
                peak_to_p99_ratio=0.0,
                verdict=Verdict.UNIDENTIFIED,
                summary="候选试听音频过短，无法执行波形对齐。",
                rejected_reason="candidate_too_short",
            )
        start_idx = max(0, (q_sig.size - fit_len) // 2)
        used_query = q_sig[start_idx : start_idx + fit_len]
        query_slice_offset = start_idx / sample_rate

    # Stage 1: Exact original-speed bandpass sliding NCC
    scores = sliding_ncc(c_sig, used_query)
    stats = _summarize_ncc(scores, used_query.size, sample_rate)

    # Subsegment consistency check (3 segments of 8-10s across query) when full clip fits
    subsegments: list[dict[str, Any]] = []
    if used_query.size >= sample_rate * 18 and c_sig.size >= used_query.size:
        seg_len = int(sample_rate * min(10.0, (used_query.size / sample_rate) / 3.0))
        starts = [0, (used_query.size - seg_len) // 2, used_query.size - seg_len]
        for s_idx in starts:
            sub = used_query[s_idx : s_idx + seg_len]
            if np.linalg.norm(sub - np.mean(sub)) < 1e-9:
                continue
            sub_scores = sliding_ncc(c_sig, sub)
            sub_stat = _summarize_ncc(sub_scores, seg_len, sample_rate)
            expected_pos = stats["best_start"] + (s_idx / sample_rate)
            subsegments.append(
                {
                    "query_offset": round(query_slice_offset + s_idx / sample_rate, 3),
                    "matched_candidate_offset": round(sub_stat["best_start"], 3),
                    "offset_error": round(abs(sub_stat["best_start"] - expected_pos), 3),
                    "ncc": round(sub_stat["best_ncc"], 4),
                }
            )

    best_speed = 1.0
    verdict = Verdict.UNIDENTIFIED
    summary = ""
    rejected_reason: str | None = None

    # WHY: Real master matches even under compression or light ambience show a razor-sharp
    # spike far above the 99th percentile of all other lags (ratio >= 4.0 and abs_ncc >= 0.30,
    # or clean high correlation abs_ncc >= 0.60). Spurious tracks typically sit at abs_ncc < 0.08
    # with ratio ~ 1.1-1.8.
    is_strong_master = (stats["best_abs_ncc"] >= 0.60) or (
        stats["best_abs_ncc"] >= 0.30 and stats["ratio"] >= 4.0
    )

    if is_strong_master:
        verdict = Verdict.VERIFIED_MASTER
        summary = (
            f"原母带铁证匹配：全段带通波形相关系数 {stats['best_ncc']:+.4f} "
            f"(主峰/背景P99 = {stats['ratio']:.1f}x)，精确对齐原曲 "
            f"{stats['best_start']:.2f}s–{stats['best_end']:.2f}s。"
        )
    else:
        # Stage 2A: Speed-altered NCC sweep (catches 0.90x-1.15x edited clips)
        if check_speed_grid and used_query.size >= sample_rate * 6:
            probe_len = min(used_query.size, int(sample_rate * 12.0))
            probe_start = max(0, (used_query.size - probe_len) // 2)
            probe = used_query[probe_start : probe_start + probe_len]
            best_sp_stat = stats
            for factor in (0.90, 0.93, 0.96, 0.98, 1.02, 1.04, 1.07, 1.10, 1.15):
                # Resample probe to simulate undoing editorial speedup/slowdown
                new_len = int(round(probe.size * factor))
                if new_len < sample_rate * 4 or new_len > c_sig.size:
                    continue
                x_old = np.linspace(0.0, 1.0, probe.size)
                x_new = np.linspace(0.0, 1.0, new_len)
                stretched = np.interp(x_new, x_old, probe)
                sp_scores = sliding_ncc(c_sig, stretched)
                sp_stat = _summarize_ncc(sp_scores, stretched.size, sample_rate)
                if sp_stat["best_abs_ncc"] > best_sp_stat["best_abs_ncc"]:
                    best_sp_stat = sp_stat
                    best_speed = factor

            if (best_sp_stat["best_abs_ncc"] >= 0.50) or (
                best_sp_stat["best_abs_ncc"] >= 0.28 and best_sp_stat["ratio"] >= 4.0
            ):
                stats = best_sp_stat
                verdict = Verdict.VERIFIED_MODIFIED
                summary = (
                    f"变速剪辑版匹配（约 {1.0/best_speed:.2f}x 原速）：带通波形相关系数 "
                    f"{stats['best_ncc']:+.4f} (主峰/背景P99 = {stats['ratio']:.1f}x)，"
                    f"对齐原曲 {stats['best_start']:.2f}s–{stats['best_end']:.2f}s。"
                )

    # Stage 2B: Chroma melody similarity (catches cover/remix/different arrangement of same melody)
    chroma_sim: float | None = None
    chroma_margin: float | None = None
    if verdict == Verdict.UNIDENTIFIED and check_chroma:
        chroma_res = _chroma_similarity(query_path, candidate_path, sr=sample_rate)
        if chroma_res is not None:
            chroma_sim, chroma_margin = chroma_res
            if chroma_sim >= 0.82 and chroma_margin >= 0.14:
                verdict = Verdict.MELODY_MATCH
                summary = (
                    f"同旋律不同录音版本：时域波形未直接重合 (NCC={stats['best_ncc']:+.4f})，"
                    f"但旋律和声 Chroma 相似度高 ({chroma_sim:.3f}, 超出背景 P95 +{chroma_margin:.3f})，"
                    f"可能是翻唱、重编曲、Live 或加长/缩短变体。"
                )

    if verdict == Verdict.UNIDENTIFIED:
        rejected_reason = "waveform_and_melody_mismatch"
        summary = (
            f"本地验真未通过：波形相关系数仅 {stats['best_ncc']:+.4f} "
            f"(背景 P99={stats['bg_p99']:.4f}, 比值 {stats['ratio']:.2f}x)，判定为无关曲目或假匹配。"
        )

    return VerificationResult(
        candidate_title=candidate_title or candidate_path.stem,
        candidate_artist=candidate_artist,
        candidate_url=candidate_url,
        candidate_duration_seconds=round(c_dur, 3),
        query_duration_seconds=round(q_dur, 3),
        sample_rate=sample_rate,
        bandpass_hz=[low_hz, high_hz],
        best_start_seconds=round(stats["best_start"], 3),
        best_end_seconds=round(stats["best_end"], 3),
        best_ncc=round(stats["best_ncc"], 4),
        best_abs_ncc=round(stats["best_abs_ncc"], 4),
        background_median=round(stats["bg_median"], 4),
        background_p99=round(stats["bg_p99"], 4),
        peak_to_p99_ratio=round(stats["ratio"], 2),
        subsegment_offsets=subsegments,
        speed_factor=round(best_speed, 4),
        chroma_similarity=chroma_sim,
        chroma_margin=chroma_margin,
        verdict=verdict,
        summary=summary,
        rejected_reason=rejected_reason,
    )
