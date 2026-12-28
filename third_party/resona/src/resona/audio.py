"""Audio preprocessing: acoustic inspection, HPSS denoising, optional Demucs, and speed variants."""

from __future__ import annotations

import base64
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import librosa
import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfilt

from resona.media import get_audio_metadata, resolve_ffmpeg


def _compute_log_mel_spectrogram(
    y: np.ndarray,
    sr: int,
    effective_bins: int,
    n_mels: int = 48,
    fmin: float = 45.0,
    fmax: float = 7800.0,
) -> dict[str, Any]:
    """Compute a compact uint8 base64 2D Log-Mel spectrogram aligned to `effective_bins` columns.

    Row 0 corresponds to highest frequency (`fmax`) and row `n_mels - 1` to lowest (`fmin`),
    matching HTML5 Canvas top-to-bottom ImageData scanline order directly.
    """
    if y.size < 256 or effective_bins < 4:
        return {"rows": 0, "cols": 0, "fmin_hz": int(fmin), "fmax_hz": int(fmax), "data_b64": ""}

    n_fft = 1024 if y.size >= 1024 else 512
    hop = max(128, min(1024, y.size // max(effective_bins * 2, 1)))
    mel = librosa.feature.melspectrogram(
        y=y,
        sr=sr,
        n_fft=n_fft,
        hop_length=hop,
        n_mels=n_mels,
        fmin=fmin,
        fmax=min(fmax, sr * 0.49),
        power=2.0,
    )
    if mel.size == 0 or mel.shape[1] == 0:
        return {"rows": 0, "cols": 0, "fmin_hz": int(fmin), "fmax_hz": int(fmax), "data_b64": ""}

    top_db = 68.0
    peak_val = float(np.max(mel))
    if peak_val <= 1e-12:
        norm = np.zeros_like(mel, dtype=np.float32)
    else:
        db = librosa.power_to_db(mel, ref=peak_val, top_db=top_db)
        norm = np.clip((db + top_db) / top_db, 0.0, 1.0).astype(np.float32)
        norm = np.power(norm, 1.15)

    t_frames = norm.shape[1]
    if t_frames == effective_bins:
        aligned = norm
    elif t_frames > effective_bins:
        # Peak-weighted pooling preserves sharp drum transients while keeping harmonic pads smooth
        edges = np.linspace(0, t_frames, effective_bins + 1, dtype=np.int32)
        aligned = np.empty((n_mels, effective_bins), dtype=np.float32)
        for i in range(effective_bins):
            lo = int(edges[i])
            hi = max(lo + 1, int(edges[i + 1]))
            sl = norm[:, lo:hi]
            aligned[:, i] = 0.62 * np.max(sl, axis=1) + 0.38 * np.mean(sl, axis=1)
    else:
        xs_src = np.linspace(0.0, 1.0, t_frames, dtype=np.float32)
        xs_dst = np.linspace(0.0, 1.0, effective_bins, dtype=np.float32)
        aligned = np.empty((n_mels, effective_bins), dtype=np.float32)
        for r in range(n_mels):
            aligned[r] = np.interp(xs_dst, xs_src, norm[r])

    # Flip vertically so high frequency sits at row 0 (top of Canvas)
    spec_u8 = np.clip(np.rint(aligned[::-1, :] * 255.0), 0, 255).astype(np.uint8)
    return {
        "rows": int(n_mels),
        "cols": int(effective_bins),
        "fmin_hz": int(fmin),
        "fmax_hz": int(min(fmax, sr * 0.49)),
        "data_b64": base64.b64encode(spec_u8.tobytes()).decode("ascii"),
    }


def compute_pro_waveform(audio_path: Path, bins: int = 360) -> dict[str, Any]:
    """Compute a high-resolution dual-layer pro-audio waveform (asymmetric peak + inner RMS + vocal band).

    WHY: Simple max-peak bar charts flatten loud mastered tracks into solid blocks. Computing
    true positive/negative peak envelopes alongside inner RMS energy and 300-3400 Hz bandpass
    speech energy reveals genuine beats, intros, drops, and vocal pockets at Logic Pro fidelity.
    """
    bins = max(64, min(720, int(bins)))
    orig_dur, orig_sr, orig_ch = get_audio_metadata(audio_path)

    sr = 16000
    ffmpeg = resolve_ffmpeg()
    proc = subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-i",
            str(audio_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(sr),
            "-f",
            "f32le",
            "pipe:1",
        ],
        capture_output=True,
        check=True,
    )
    y = np.frombuffer(proc.stdout, dtype=np.float32)
    if y.size == 0:
        return {
            "bins": 0,
            "duration_seconds": round(orig_dur, 3),
            "sample_rate": orig_sr,
            "channels": orig_ch,
            "rms_db": -120.0,
            "peak_db": -120.0,
            "speech_energy_ratio": 0.0,
            "pos": [],
            "neg": [],
            "rms": [],
            "speech": [],
            "spec": {"rows": 0, "cols": 0, "fmin_hz": 45, "fmax_hz": 7800, "data_b64": ""},
        }

    actual_dur = orig_dur if orig_dur > 0 else (y.size / sr)
    global_rms = float(np.sqrt(np.mean(y * y)))
    global_peak = float(np.max(np.abs(y)))
    rms_db = round(float(20.0 * np.log10(max(global_rms, 1e-9))), 2)
    peak_db = round(float(20.0 * np.log10(max(global_peak, 1e-9))), 2)

    # Exact 300-3400 Hz speech-band filter for per-frame vocal heat coloring
    sos = butter(3, [300.0, 3400.0], btype="bandpass", fs=sr, output="sos")
    y_speech = sosfilt(sos, y.astype(np.float64)).astype(np.float32)
    total_energy = float(np.sum(y * y)) + 1e-12
    global_speech_ratio = round(float(np.clip(np.sum(y_speech * y_speech) / total_energy, 0.0, 1.0)), 4)

    # Pad to exact multiple of bins for vectorized NumPy reshaping
    effective_bins = min(bins, y.size)
    chunk = max(1, y.size // effective_bins)
    trim = effective_bins * chunk
    frames = y[:trim].reshape(effective_bins, chunk)
    s_frames = y_speech[:trim].reshape(effective_bins, chunk)

    norm = max(global_peak, 1e-4)
    pos = np.clip(np.max(frames, axis=1) / norm, 0.0, 1.0)
    neg = np.clip(np.abs(np.min(frames, axis=1)) / norm, 0.0, 1.0)
    rms = np.clip(np.sqrt(np.mean(frames * frames, axis=1)) / norm, 0.0, 1.0)

    f_energy = np.mean(frames * frames, axis=1) + 1e-12
    s_energy = np.mean(s_frames * s_frames, axis=1)
    speech = np.clip(s_energy / f_energy, 0.0, 1.0)

    spec = _compute_log_mel_spectrogram(y, sr, effective_bins)

    return {
        "bins": int(effective_bins),
        "duration_seconds": round(float(actual_dur), 3),
        "sample_rate": int(orig_sr),
        "channels": int(orig_ch),
        "rms_db": rms_db,
        "peak_db": peak_db,
        "speech_energy_ratio": global_speech_ratio,
        "pos": [round(float(v), 3) for v in pos],
        "neg": [round(float(v), 3) for v in neg],
        "rms": [round(float(v), 3) for v in rms],
        "speech": [round(float(v), 3) for v in speech],
        "spec": spec,
    }


def inspect_audio_health(wav_path: Path) -> dict[str, float]:
    """Compute lightweight acoustic diagnostics (RMS dB and speech-band energy ratio)."""
    y, sr = librosa.load(str(wav_path), sr=16000, mono=True)
    if y.size == 0:
        return {"rms_db": -120.0, "speech_energy_ratio": 0.0, "duration_seconds": 0.0}
    rms = float(np.sqrt(np.mean(y * y)))
    rms_db = float(20.0 * np.log10(max(rms, 1e-9)))

    spec = np.abs(np.fft.rfft(y)) ** 2
    freqs = np.fft.rfftfreq(y.size, d=1.0 / sr)
    total_energy = float(np.sum(spec)) + 1e-12
    speech_mask = (freqs >= 300.0) & (freqs <= 3400.0)
    speech_ratio = float(np.sum(spec[speech_mask]) / total_energy)

    return {
        "rms_db": round(rms_db, 2),
        "speech_energy_ratio": round(speech_ratio, 4),
        "duration_seconds": round(y.size / sr, 3),
    }


def create_hpss_harmonic(
    wav_path: Path,
    out_wav: Path,
    analysis_rate: int = 22050,
    margin: float = 6.0,
) -> Path:
    """Create HPSS harmonic-emphasized derivative to suppress wind and broadband percussion noise.

    WHY: Adapted from Snoop2023's HPSS strategy. A moderate margin (6.0) reduces broadband wind
    and transient effects while retaining enough harmonic attack for fingerprint matching.
    DO NOT discard the original untouched WAV; always keep it as primary verification evidence.
    """
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    y, sr = librosa.load(str(wav_path), sr=analysis_rate, mono=True)
    harmonic = librosa.effects.harmonic(y, margin=margin)
    sf.write(str(out_wav), harmonic, sr, subtype="PCM_16")
    return out_wav


def create_side_channel_karaoke(wav_path: Path, out_wav: Path) -> Path | None:
    """Zero-dependency center-vocal cancellation (Stereo Side-Channel: 0.5 * (L - R)).

    WHY: Most commentary/narrator microphones in Bilibili/YouTube videos are mixed dead-center
    (identical in L and R), while stereo BGM carries rich stereo separation. Subtracting L-R
    eliminates centered narration by 15-25 dB in <0.1s with zero PyTorch/Demucs dependency.
    DO NOT apply blindly to mono sources (where L == R cancels to silence); returns None if
    residual side energy is negligible.
    """
    data, sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
    if data.shape[1] < 2 or data.shape[0] == 0:
        return None
    mid = 0.5 * (data[:, 0] + data[:, 1])
    side = 0.5 * (data[:, 0] - data[:, 1])
    mid_rms = float(np.sqrt(np.mean(mid * mid))) + 1e-12
    side_rms = float(np.sqrt(np.mean(side * side)))
    if side_rms < 1e-4 or (side_rms / mid_rms) < 0.03:
        # Pure mono or near-mono source — L-R would cancel the music too.
        return None
    # Normalize side track gently to prevent low-level clipping during fingerprinting
    peak = float(np.max(np.abs(side))) + 1e-9
    normalized = np.clip(side * min(0.85 / peak, 4.0), -1.0, 1.0).astype(np.float32)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), normalized, sr, subtype="PCM_16")
    return out_wav


def demucs_available() -> bool:
    return importlib.util.find_spec("demucs") is not None


def _detect_demucs_device() -> str:
    try:
        import torch

        if torch.cuda.is_available():
            return "cuda"
        if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
            return "mps"
    except Exception:
        pass
    return "cpu"


def separate_no_vocals(
    wav_path: Path,
    out_dir: Path,
    model: str = "htdemucs",
    device: str = "auto",
) -> Path:
    """Separate vocals using optional Demucs extension and return path to `music_no_vocals.wav`."""
    if not demucs_available():
        raise RuntimeError(
            'Optional dependency `demucs` is not installed. Run: pip install "resona[speech]"'
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    resolved_device = _detect_demucs_device() if device == "auto" else device
    demucs_out = out_dir / "demucs_raw"
    cmd = [
        sys.executable,
        "-m",
        "demucs",
        "--two-stems=vocals",
        "--name",
        model,
        "--device",
        resolved_device,
        "--out",
        str(demucs_out),
        str(wav_path),
    ]
    subprocess.run(cmd, check=True)
    matches = list((demucs_out / model).rglob("no_vocals.wav"))
    if not matches:
        raise FileNotFoundError(f"Demucs finished but no_vocals.wav not found under {demucs_out}")
    final_wav = out_dir / "music_no_vocals.wav"
    shutil.copy2(matches[0], final_wav)
    return final_wav


def slice_wav(
    wav_path: Path,
    out_path: Path,
    start: float,
    duration: float,
) -> Path:
    """Fast lossless WAV slice via ffmpeg."""
    ffmpeg = resolve_ffmpeg()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-ss",
            f"{start:.3f}",
            "-i",
            str(wav_path),
            "-t",
            f"{duration:.3f}",
            "-c:a",
            "pcm_s16le",
            str(out_path),
        ],
        check=True,
    )
    return out_path


def generate_speed_variant(
    wav_path: Path,
    out_path: Path,
    speed_factor: float,
    mode: str = "atempo",
    start: float = 0.0,
    duration: float | None = None,
) -> Path:
    """Create a speed-adjusted clip to recover songs that were sped up / slowed down in video editing.

    mode="atempo": changes speed while preserving pitch (modern NLE time-stretch).
    mode="asetrate": changes speed and pitch together (naive resample / vinyl speedup).
    """
    ffmpeg = resolve_ffmpeg()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if mode == "atempo":
        af = f"atempo={speed_factor:.4f}"
    elif mode == "asetrate":
        new_rate = max(8000, int(round(44100 * speed_factor)))
        af = f"asetrate={new_rate},aresample=44100"
    else:
        raise ValueError(f"Unknown speed mode: {mode}")

    cmd = [ffmpeg, "-y", "-v", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(wav_path)]
    if duration is not None:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-af", af, "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(out_path)]
    subprocess.run(cmd, check=True)
    return out_path
