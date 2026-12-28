"""Unit tests for pure-Python NetEase audio fingerprint encoding and legal duration adaptation."""

from __future__ import annotations

import base64
import struct
import zlib

import numpy as np
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from resona.providers.ncm import (
    LEGAL_NCM_DURATIONS,
    _NCM_AES_KEY,
    choose_legal_duration,
    encode_fingerprint,
)


def test_choose_legal_duration_always_returns_supported_bucket() -> None:
    for raw_sec in (0.5, 2.0, 3.0, 5.0, 5.5, 7.5, 8.0, 10.5, 13.5, 15.0, 30.0):
        form_dur, target_dur = choose_legal_duration(raw_sec)
        assert form_dur in LEGAL_NCM_DURATIONS
        assert abs(target_dur - form_dur) <= 0.81


def test_encode_fingerprint_wire_format_roundtrip() -> None:
    sr = 8000
    dur = 3.0
    t = np.arange(int(sr * dur), dtype=np.float32) / sr
    # Multi-tone signal inside 100-4000 Hz range
    pcm = (
        0.5 * np.sin(2 * np.pi * 440.0 * t)
        + 0.3 * np.sin(2 * np.pi * 1120.0 * t)
        + 0.2 * np.sin(2 * np.pi * 2340.0 * t)
    ).astype(np.float32)

    b64 = encode_fingerprint(pcm, dur)
    ct = base64.b64decode(b64)
    assert len(ct) % 16 == 0

    dec = Cipher(algorithms.AES(_NCM_AES_KEY), modes.ECB()).decryptor()
    pt = dec.update(ct) + dec.finalize()
    pad_len = pt[-1]
    assert 1 <= pad_len <= 16
    payload = zlib.decompress(pt[:-pad_len])

    assert payload.startswith(struct.pack("<I", 23) + b"hyai_1.2.0_client_1.0.0")
    idx_fp = payload.find(b"FPVER")
    idx_pk = payload.find(b"Peak")
    assert idx_fp == 39
    assert idx_pk == 71
    embedded_dur = struct.unpack("<f", payload[35:39])[0]
    assert abs(embedded_dur - dur) < 1e-4

    peak_count = struct.unpack("<I", payload[idx_pk + 4 : idx_pk + 8])[0]
    assert peak_count > 0
    assert len(payload) == idx_pk + 8 + 12 * peak_count
