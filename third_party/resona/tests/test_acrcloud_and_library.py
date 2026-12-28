"""Unit & end-to-end acoustic tests for ACRCloud provider and Offline Local Reference Library."""

from __future__ import annotations

import asyncio
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from resona.config import default_active_engines, load_config, redact_config_for_api, save_config
from resona.library import get_library_stats, index_local_library, prune_library_directory, search_local_library
from resona.models import Verdict
from resona.pipeline import run_pipeline
from resona.providers.acrcloud import build_acrcloud_signature, parse_acrcloud_response
from resona.server import create_app


def _make_chord_track(path: Path, chords_hz: list[tuple[float, float, float]], dur: float = 20.0, sr: int = 11025, seed: int = 1) -> Path:
    """Synthesize a rich multi-chord polyphonic track so STFT Chroma & bandpass NCC are realistic."""
    rng = np.random.default_rng(seed)
    n = int(dur * sr)
    t = np.arange(n, dtype=np.float64) / sr
    sig = np.zeros(n, dtype=np.float64)
    seg_n = max(1, n // len(chords_hz))
    for i, triad in enumerate(chords_hz):
        lo = i * seg_n
        hi = n if i == len(chords_hz) - 1 else (i + 1) * seg_n
        ts = t[lo:hi]
        env = 0.7 + 0.3 * np.sin(2 * np.pi * (1.5 + 0.3 * i) * ts)
        for k, f0 in enumerate(triad):
            sig[lo:hi] += env * (0.28 * np.sin(2 * np.pi * f0 * ts) + 0.12 * np.sin(2 * np.pi * 2 * f0 * ts + k))
    sig += 0.03 * rng.standard_normal(n)
    sig = np.clip(sig / (np.max(np.abs(sig)) + 1e-6) * 0.85, -1.0, 1.0)
    sf.write(path, sig.astype(np.float32), sr)
    return path


def test_acrcloud_signature_and_music_humming_parsing() -> None:
    sig = build_acrcloud_signature("test_key", "test_secret", "1700000000")
    assert isinstance(sig, str) and len(sig) == 28 and sig.endswith("=")
    # Deterministic across calls
    assert sig == build_acrcloud_signature("test_key", "test_secret", "1700000000")

    music_payload = {
        "status": {"code": 0, "msg": "Success"},
        "metadata": {
            "music": [
                {
                    "title": "Far Side of the Moon",
                    "artists": [{"name": "ZUN"}, {"name": "Team Shanghai Alice"}],
                    "album": {"name": "Magical Astronomy"},
                    "release_date": "2006-08-13",
                    "play_offset_ms": 5040,
                    "score": 100,
                    "acrid": "acr_12345",
                    "external_metadata": {"youtube": {"vid": "NxZr3256ais"}},
                }
            ]
        },
    }
    hits = parse_acrcloud_response(music_payload, window_start=0.0, window_duration=10.0)
    assert len(hits) == 1
    assert hits[0].engine == "acrcloud"
    assert hits[0].title == "Far Side of the Moon"
    assert hits[0].artist == "ZUN, Team Shanghai Alice"
    assert hits[0].release_year == 2006
    assert hits[0].track_offset_seconds == 5.04
    assert hits[0].url == "https://www.youtube.com/watch?v=NxZr3256ais"
    assert hits[0].speed_mode == "original"

    hum_payload = {
        "status": {"code": 0, "msg": "Success"},
        "metadata": {
            "humming": [
                {"title": "Low Score Noise", "artists": [{"name": "Nobody"}], "score": 0.2},
                {"title": "Hummed Melody", "artists": [{"name": "Composer"}], "score": 0.82, "play_offset_ms": 12000},
            ]
        },
    }
    hum_hits = parse_acrcloud_response(hum_payload, window_start=0.0, window_duration=10.0)
    assert len(hum_hits) == 1
    assert hum_hits[0].title == "Hummed Melody"
    assert hum_hits[0].speed_mode == "humming"


def test_config_acrcloud_redaction_and_default_engines(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("ACRCLOUD_HOST", raising=False)
    monkeypatch.delenv("ACRCLOUD_ACCESS_KEY", raising=False)
    monkeypatch.delenv("ACRCLOUD_ACCESS_SECRET", raising=False)

    cfg_path = tmp_path / "config.json"
    assert default_active_engines(cfg_path) == ["shazam", "ncm"]

    saved = save_config(
        {
            "acrcloud": {
                "host": "https://identify-ap-southeast-1.acrcloud.com/",
                "access_key": "my_key_123",
                "access_secret": "super_secret_xyz",
            }
        },
        config_path=cfg_path,
    )
    assert saved["acrcloud"]["host"] == "identify-ap-southeast-1.acrcloud.com"
    assert default_active_engines(cfg_path) == ["shazam", "ncm", "acrcloud"]

    redacted = redact_config_for_api(load_config(cfg_path), config_path=cfg_path)
    assert redacted["acrcloud"]["configured"] is True
    assert redacted["acrcloud"]["host"] == "identify-ap-southeast-1.acrcloud.com"
    assert "super_secret_xyz" not in str(redacted)
    assert "my_key_123" not in str(redacted)

    save_config({"clear_acrcloud": True}, config_path=cfg_path)
    assert default_active_engines(cfg_path) == ["shazam", "ncm"]


def test_local_library_incremental_index_and_offline_waveform_match(tmp_path: Path) -> None:
    ost_dir = tmp_path / "ost_album"
    ost_dir.mkdir()
    db_path = tmp_path / "local_library.db"
    sr = 11025

    t1 = _make_chord_track(
        ost_dir / "01 - Composer A - Starlight Theme.wav",
        [(261.6, 329.6, 392.0), (220.0, 261.6, 329.6), (174.6, 220.0, 261.6), (196.0, 246.9, 293.7)],
        dur=20.0,
        sr=sr,
        seed=11,
    )
    t2 = _make_chord_track(
        ost_dir / "02 - Composer B - Forest March.wav",
        [(293.7, 370.0, 440.0), (246.9, 293.7, 370.0), (329.6, 415.3, 493.9), (220.0, 277.2, 329.6)],
        dur=20.0,
        sr=sr,
        seed=22,
    )
    _make_chord_track(
        ost_dir / "03 - Composer C - Ocean Breeze.wav",
        [(311.1, 392.0, 466.2), (261.6, 311.1, 392.0), (349.2, 440.0, 523.3), (233.1, 293.7, 349.2)],
        dur=20.0,
        sr=sr,
        seed=33,
    )
    assert t1.is_file() and t2.is_file()

    # First index scans all 3 tracks
    idx1 = index_local_library([ost_dir], db_path=db_path)
    assert idx1["total_tracks"] == 3
    assert idx1["indexed_new"] == 3
    assert idx1["skipped_cached"] == 0

    # Second index skips all 3 unchanged files via (mtime_ns, size_bytes)
    idx2 = index_local_library([ost_dir], db_path=db_path)
    assert idx2["indexed_new"] == 0
    assert idx2["skipped_cached"] == 3

    # Cut a noisy 7s clip starting at 6.5s from Track 2 ("Forest March")
    raw_t2, _ = sf.read(t2, dtype="float32")
    rng = np.random.default_rng(99)
    snippet = raw_t2[int(6.5 * sr) : int(13.5 * sr)] + (0.02 * rng.standard_normal(int(7.0 * sr))).astype(np.float32)
    clip_path = tmp_path / "query_clip.wav"
    sf.write(clip_path, snippet, sr)

    winner, verifications, shortlist = search_local_library(
        clip_path,
        [ost_dir],
        top_k=3,
        db_path=db_path,
        auto_index=False,
    )
    assert winner is not None
    assert winner.verdict == Verdict.VERIFIED_MASTER
    assert winner.candidate_title == "Forest March"
    assert winner.candidate_artist == "Composer B"
    assert abs(winner.best_start_seconds - 6.5) < 0.15
    assert shortlist and len(verifications) >= 1

    # End-to-end offline run_pipeline matches local library + exports playable stereo MP3 with zero cloud calls
    exported_track = tmp_path / "exported_master.mp3"
    events: list[dict] = []
    report = asyncio.run(
        run_pipeline(
            str(clip_path),
            library_dirs=[str(ost_dir)],
            offline=True,
            library_db_path=db_path,
            export_track=exported_track,
            use_cache=False,
            on_source_event=events.append,
        )
    )
    assert report.verdict == Verdict.VERIFIED_MASTER
    assert report.winner is not None
    assert report.winner.candidate_title == "Forest March"
    assert report.winner_source == f"local:{ost_dir.resolve()}"
    assert exported_track.is_file() and exported_track.stat().st_size > 1000
    ev_states = [e["state"] for e in events if e.get("source_id") == f"local:{ost_dir.resolve()}"]
    assert "searching" in ev_states and "verifying" in ev_states and "hit" in ev_states

    # Multi-folder concurrent race: second folder holds a distractor track; racing must NOT prune either folder
    other_dir = tmp_path / "other_pack"
    other_dir.mkdir()
    _make_chord_track(
        other_dir / "01 - Composer Z - Quiet Rain.wav",
        [(392.0, 493.9, 587.3), (349.2, 440.0, 523.3), (329.6, 392.0, 493.9), (261.6, 329.6, 392.0)],
        dur=20.0,
        sr=sr,
        seed=77,
    )
    index_local_library([ost_dir, other_dir], db_path=db_path)
    race_events: list[dict] = []
    race_report = asyncio.run(
        run_pipeline(
            str(clip_path),
            library_dirs=[str(other_dir), str(ost_dir)],
            offline=True,
            library_db_path=db_path,
            use_cache=False,
            on_source_event=race_events.append,
        )
    )
    assert race_report.verdict == Verdict.VERIFIED_MASTER
    assert race_report.winner_source == f"local:{ost_dir.resolve()}"
    # Both folders keep all 4 indexed tracks intact (no cross-folder pruning during concurrent search)
    assert get_library_stats([str(ost_dir), str(other_dir)], db_path=db_path)["total_tracks"] == 4
    # Sibling folder reaches a clean terminal state (miss or skipped when winner pops first)
    other_states = [e["state"] for e in race_events if e.get("source_id") == f"local:{other_dir.resolve()}"]
    assert any(st in ("miss", "skipped") for st in other_states)

    # Prune directories clears all rows cleanly
    removed_ost = prune_library_directory(ost_dir, db_path=db_path)
    removed_other = prune_library_directory(other_dir, db_path=db_path)
    assert removed_ost == 3 and removed_other == 1
    assert get_library_stats([], db_path=db_path)["total_tracks"] == 0


def test_remote_mode_blocks_local_library_endpoints(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "jobs.db",
        uploads_dir=tmp_path / "uploads",
        exports_dir=tmp_path / "exports",
        allow_local_paths=False,
    )
    client = TestClient(app)

    assert client.get("/api/v1/library").status_code == 403
    assert client.post("/api/v1/library/pick-folder").status_code == 403
    assert client.post("/api/v1/library/index", json={"dir_path": str(tmp_path)}).status_code == 403
    assert client.post("/api/v1/library/remove", json={"dir_path": str(tmp_path)}).status_code == 403
    assert client.put("/api/v1/config", json={"local_library_dirs": [str(tmp_path)]}).status_code == 403

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert 'id="sourceRail"' in r_home.text

    r_cfg = client.get("/api/v1/config")
    assert r_cfg.status_code == 200
    body = r_cfg.json()
    assert body["allow_local_paths"] is False
    assert body["config"]["local_library_dirs"] == []
    assert "acrcloud" in body["config"]
    assert "access_secret" not in body["config"]["acrcloud"]
