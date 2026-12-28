"""Pure-Python NetEase Cloud Music audio fingerprint provider (zero Node/Go/WASM deps)."""

from __future__ import annotations

import asyncio
import base64
import struct
import uuid
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import librosa
import numpy as np
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from scipy.ndimage import maximum_filter, uniform_filter

from resona.models import WindowHit
from resona.providers.base import FingerprintProvider

# WHY: NetEase /api/music/audio/match strictly rejects unsupported `duration` form values
# (e.g., duration=5 or 8 returns noMatchReason=10 even for valid songs).
# DO NOT pass arbitrary integer durations; always adapt clips to one of these supported lengths.
LEGAL_NCM_DURATIONS: tuple[int, ...] = (2, 3, 4, 6, 9, 12, 15)

_NCM_VERSION = b"hyai_1.2.0_client_1.0.0"
_NCM_AES_KEY = b"4B97221F27F02907"
_NCM_ENDPOINT = "https://interface.music.163.com/api/music/audio/match"
_NCM_SAMPLE_RATE = 8000
_FFT_SIZE = 2048
_HOP_SIZE = 160
_MIN_BIN = 25
_MAX_BIN = 1023


def choose_legal_duration(actual_seconds: float) -> tuple[int, float]:
    """Choose the closest server-supported NetEase duration (in seconds).

    Returns (form_duration, target_audio_seconds). When between two legal values,
    prefer padding up slightly rather than truncating musical content.
    """
    clamped = max(1.5, min(float(actual_seconds), 15.5))
    best_legal = min(
        LEGAL_NCM_DURATIONS,
        key=lambda d: (abs(d - clamped), -d),
    )
    # Keep actual length if within +/- 0.8s of chosen legal bucket; otherwise pad/trim to bucket.
    if abs(clamped - best_legal) <= 0.8:
        return best_legal, clamped
    return best_legal, float(best_legal)


def _compute_log_spectrogram(pcm_8k: np.ndarray) -> np.ndarray:
    """Compute centered log-magnitude spectrogram (frames x 1025 bins) at 8 kHz."""
    if pcm_8k.size < _FFT_SIZE:
        pcm_8k = np.pad(pcm_8k, (0, _FFT_SIZE - pcm_8k.size))
    n_frames = 1 + (pcm_8k.size - _FFT_SIZE) // _HOP_SIZE
    if n_frames <= 0:
        return np.empty((0, _FFT_SIZE // 2 + 1), dtype=np.float32)

    # Exact symmetric Hamming window: 0.54 - 0.46 * cos(2*pi*n / (N-1))
    n = np.arange(_FFT_SIZE, dtype=np.float32)
    window = (0.54 - 0.46 * np.cos(2.0 * np.pi * n / (_FFT_SIZE - 1))).astype(np.float32)

    stride = pcm_8k.strides[0]
    frames = np.lib.stride_tricks.as_strided(
        pcm_8k,
        shape=(n_frames, _FFT_SIZE),
        strides=(_HOP_SIZE * stride, stride),
    )
    windowed = frames * window[None, :]
    spec = np.fft.rfft(windowed, n=_FFT_SIZE, axis=1)
    mag = np.sqrt(np.maximum(spec.real.astype(np.float32) ** 2 + spec.imag.astype(np.float32) ** 2, 1e-24))
    log_spec = np.log(mag).astype(np.float32)
    log_spec -= float(np.mean(log_spec))
    return log_spec


def _extract_peaks(log_spec: np.ndarray) -> list[tuple[int, int, float]]:
    """Extract constellation peaks with 3x3 local maxima, interference filter, and rival suppression."""
    n_frames, n_bins = log_spec.shape
    if n_frames == 0 or n_bins <= _MAX_BIN:
        return []

    # 1. 3x3 local maxima across time and frequency (including frame 0 boundary)
    local_max_3x3 = maximum_filter(log_spec, size=(3, 3), mode="nearest")
    is_local_max = (log_spec == local_max_3x3) & (log_spec > 0.0)

    # Restrict frequency bins to [25, 1023] (~100 Hz - 4000 Hz)
    bin_mask = np.zeros(n_bins, dtype=bool)
    bin_mask[_MIN_BIN : _MAX_BIN + 1] = True
    is_local_max &= bin_mask[None, :]

    # 2. Interference neighborhood mean (±5 frames, ±10 bins => 11 x 21)
    neigh_mean = uniform_filter(log_spec, size=(11, 21), mode="nearest")
    passes_interference = (neigh_mean > 2.0) | ((log_spec - neigh_mean) > 1.0)

    # 3. Rival suppression: drop peak if any point in ±8 frames / ±30 bins (17 x 61) is strictly larger
    rival_max = maximum_filter(log_spec, size=(17, 61), mode="nearest")
    survives_rival = log_spec >= rival_max

    # Combine candidate mask, then apply frame-skip rule per time scan
    candidate_mask = is_local_max & passes_interference & survives_rival

    peaks: list[tuple[int, int, float]] = []
    skip_next = False
    for frame_idx in range(n_frames):
        if skip_next:
            skip_next = False
            continue
        bins = np.flatnonzero(candidate_mask[frame_idx])
        if bins.size > 0:
            for bin_idx in bins:
                peaks.append((int(bin_idx), int(frame_idx), float(log_spec[frame_idx, bin_idx])))
            skip_next = True
    return peaks


def encode_fingerprint(pcm_8k: np.ndarray, duration_seconds: float) -> str:
    """Encode 8 kHz mono float32 PCM into encrypted base64 NetEase fingerprint payload."""
    log_spec = _compute_log_spectrogram(pcm_8k.astype(np.float32, copy=False))
    peaks = _extract_peaks(log_spec)

    # Wire format: header + duration + FPVER + Peak count + sorted (bin, frame, val) records
    chunks: list[bytes] = [
        struct.pack("<I", len(_NCM_VERSION)),
        _NCM_VERSION,
        struct.pack("<Iff", 0, 0.0, float(duration_seconds)),
        b"FPVER",
        struct.pack("<I", len(_NCM_VERSION)),
        _NCM_VERSION,
        b"Peak",
        struct.pack("<I", len(peaks)),
    ]
    for bin_idx, frame_idx, val in peaks:
        chunks.append(struct.pack("<iif", bin_idx, frame_idx, val))
    raw_payload = b"".join(chunks)

    compressed = zlib.compress(raw_payload, level=6)
    padder = padding.PKCS7(128).padder()
    padded = padder.update(compressed) + padder.finalize()

    encryptor = Cipher(algorithms.AES(_NCM_AES_KEY), modes.ECB()).encryptor()
    encrypted = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(encrypted).decode("ascii")


def fingerprint_file(audio_path: Path, offset: float = 0.0, duration: float | None = None) -> tuple[str, int]:
    """Load an audio file, adapt to a legal NetEase window, and return (rawdata_b64, form_duration)."""
    pcm, _ = librosa.load(
        str(audio_path),
        sr=_NCM_SAMPLE_RATE,
        mono=True,
        offset=max(0.0, float(offset)),
        duration=duration,
    )
    actual_dur = pcm.size / _NCM_SAMPLE_RATE
    form_duration, target_dur = choose_legal_duration(actual_dur)
    target_samples = int(round(target_dur * _NCM_SAMPLE_RATE))
    if pcm.size < target_samples:
        pcm = np.pad(pcm, (0, target_samples - pcm.size))
    elif pcm.size > target_samples:
        pcm = pcm[:target_samples]
    encoded = encode_fingerprint(pcm, target_dur)
    return encoded, form_duration


def _parse_publish_year(publish_ms: Any) -> int | None:
    try:
        ms = int(publish_ms)
        if ms <= 0:
            return None
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).year
    except Exception:
        return None


class NeteaseProvider(FingerprintProvider):
    """Pure-Python NetEase Cloud Music audio fingerprint provider."""

    name = "ncm"

    def is_available(self) -> tuple[bool, str]:
        return True, "pure-python hyai fingerprint ready (zero Node/Go/WASM deps)"

    async def recognize_clip(
        self,
        clip_path: Path,
        window_start: float,
        window_duration: float,
        speed_factor: float = 1.0,
        speed_mode: str = "original",
        variant: str = "raw",
        timeout: float = 15.0,
    ) -> list[WindowHit]:
        encoded, form_duration = await asyncio.to_thread(fingerprint_file, clip_path, 0.0, window_duration)
        params = {
            "sessionId": str(uuid.uuid4()),
            "algorithmCode": "shazam_v2",
            "duration": str(form_duration),
            "rawdata": encoded,
            "times": "2",
            "decrypt": "1",
        }
        headers = {
            "accept": "*/*",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "user-agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
        }
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(_NCM_ENDPOINT, data=params, headers=headers)
            resp.raise_for_status()
            payload = resp.json()

        results = (payload.get("data") or {}).get("result") or []
        hits: list[WindowHit] = []
        for item in results:
            song = item.get("song") or {}
            title = (song.get("name") or "").strip()
            if not title:
                continue
            artists = [a.get("name", "").strip() for a in (song.get("artists") or []) if a.get("name")]
            artist = " / ".join(artists) or "Unknown Artist"
            album_info = song.get("album") or {}
            song_id = song.get("id")
            start_ms = item.get("startTime")
            offset_sec = float(start_ms) / 1000.0 if start_ms is not None else None
            hits.append(
                WindowHit(
                    engine=self.name,
                    window_start=window_start,
                    window_duration=float(form_duration),
                    speed_factor=speed_factor,
                    speed_mode=speed_mode,
                    variant=variant,
                    title=title,
                    artist=artist,
                    album=album_info.get("name"),
                    release_year=_parse_publish_year(album_info.get("publishTime")),
                    track_offset_seconds=offset_sec,
                    track_id=str(song_id) if song_id is not None else None,
                    url=f"https://music.163.com/#/song?id={song_id}" if song_id else None,
                )
            )
        return hits
