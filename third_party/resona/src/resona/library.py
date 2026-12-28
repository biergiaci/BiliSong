"""Offline Local Private Reference Library — incremental Chroma index + exact local waveform verification.

Allows users to index local OST albums, royalty-free BGM packs, or personal audio archives into
~/.cache/resona/local_library.db and identify clips 100% offline with millisecond waveform proof.
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import librosa
import numpy as np

from resona.cache import get_cache_root
from resona.media import resolve_ffmpeg, resolve_ffprobe
from resona.models import Verdict, VerificationResult
from resona.verify import verify_candidate

ProgressCallback = Callable[[str], None]
VerifyingCallback = Callable[[dict[str, Any]], None]

# WHY: Multiple local folders race concurrently in asyncio.to_thread; serialize SQLite index writes
# so two folders auto-indexing simultaneously never contend on the same DB write lock.
_INDEX_LOCK = threading.Lock()

SUPPORTED_LIBRARY_EXTS: frozenset[str] = frozenset(
    {
        ".mp3",
        ".wav",
        ".flac",
        ".m4a",
        ".aac",
        ".ogg",
        ".opus",
        ".wma",
        ".aiff",
        ".aif",
        ".webm",
        ".mp4",
        ".mkv",
        ".mov",
    }
)

_DIRECT_SOUNDFILE_EXTS: frozenset[str] = frozenset({".wav", ".flac", ".ogg", ".mp3", ".aiff", ".aif"})
_INDEX_SR = 11025
_INDEX_HOP = 2205  # 5 frames/sec (0.20s per frame) -> ~28 KB per 4-min song in float16
_INDEX_MAX_SECONDS = 900.0  # Cap at 15 min per file to keep RAM & index size bounded
_TRACK_NUM_PREFIX_RE = re.compile(r"^\s*\d{1,3}\s*[-._)]\s*")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_library_db_path(db_path: Path | None = None) -> Path:
    p = (db_path or (get_cache_root() / "local_library.db")).expanduser().resolve()
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _connect(db_path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(get_library_db_path(db_path)), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS library_tracks (
            path TEXT PRIMARY KEY,
            dir_root TEXT NOT NULL,
            title TEXT NOT NULL,
            artist TEXT NOT NULL,
            album TEXT,
            duration_seconds REAL NOT NULL,
            mtime_ns INTEGER NOT NULL,
            size_bytes INTEGER NOT NULL,
            chroma_frames INTEGER NOT NULL,
            chroma_blob BLOB NOT NULL,
            indexed_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_lib_dir_root ON library_tracks(dir_root)")
    return conn


def _decode_mono_float32(audio_path: Path, sr: int = _INDEX_SR, max_seconds: float = _INDEX_MAX_SECONDS) -> np.ndarray:
    """Decode any audio/video file via bundled ffmpeg pipe into mono float32 samples."""
    ffmpeg = resolve_ffmpeg()
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-v",
        "error",
        "-i",
        str(audio_path),
        "-t",
        f"{max_seconds:.1f}",
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(sr),
        "-f",
        "f32le",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=True)
    if not proc.stdout:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def _extract_chroma_signature(audio_path: Path, max_seconds: float = _INDEX_MAX_SECONDS) -> tuple[np.ndarray, float]:
    """Extract L2-normalized 12-bin STFT Chroma frames (5 fps) + duration in seconds."""
    y = _decode_mono_float32(audio_path, sr=_INDEX_SR, max_seconds=max_seconds)
    duration = float(y.size) / float(_INDEX_SR)
    if y.size < _INDEX_SR * 1.5:
        return np.zeros((12, 0), dtype=np.float16), duration
    chroma = librosa.feature.chroma_stft(y=y, sr=_INDEX_SR, n_fft=2048, hop_length=_INDEX_HOP)
    norms = np.linalg.norm(chroma, axis=0, keepdims=True)
    chroma = np.divide(chroma, norms, out=np.zeros_like(chroma), where=norms > 1e-8)
    return chroma.astype(np.float16), round(duration, 3)


def _extract_track_metadata(path: Path) -> tuple[str, str, str | None]:
    """Read (title, artist, album) from embedded media tags via ffprobe, with clean filename fallback."""
    title = ""
    artist = ""
    album: str | None = None
    ffprobe = resolve_ffprobe()
    if ffprobe:
        try:
            proc = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "format_tags=title,artist,album", "-of", "json", str(path)],
                capture_output=True,
                text=True,
                timeout=4.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                tags = ((json.loads(proc.stdout) or {}).get("format") or {}).get("tags") or {}
                lower_tags = {str(k).lower(): str(v).strip() for k, v in tags.items() if v}
                title = lower_tags.get("title", "")
                artist = lower_tags.get("artist", "")
                album = lower_tags.get("album") or None
        except Exception:
            pass

    if not title:
        stem = _TRACK_NUM_PREFIX_RE.sub("", path.stem).strip() or path.stem
        if " - " in stem and not artist:
            left, right = stem.split(" - ", 1)
            artist = left.strip()
            title = right.strip() or stem
        else:
            title = stem
    if not artist:
        artist = path.parent.name or "Local Library"
    if not album:
        album = path.parent.name or None
    return title, artist, album


def _iter_media_files(root_dir: Path) -> list[Path]:
    files: list[Path] = []
    for p in sorted(root_dir.rglob("*")):
        if not p.is_file():
            continue
        # Skip hidden files / dot-folders (e.g. .git, .DS_Store, ._AppleDouble)
        if any(part.startswith(".") for part in p.relative_to(root_dir).parts):
            continue
        if p.suffix.lower() in SUPPORTED_LIBRARY_EXTS:
            files.append(p.resolve())
    return files


def index_local_library(
    dirs: list[str | Path],
    *,
    db_path: Path | None = None,
    prune_missing: bool = True,
    prune_other_dirs: bool = True,
    on_progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Incrementally index audio/video files in `dirs` into the local Chroma fingerprint SQLite store."""
    resolved_dirs: list[Path] = []
    seen_dirs: set[str] = set()
    for raw in dirs:
        p = Path(raw).expanduser().resolve()
        s = str(p)
        if p.is_dir() and s not in seen_dirs:
            seen_dirs.add(s)
            resolved_dirs.append(p)

    indexed_new = 0
    skipped_cached = 0
    removed_stale = 0
    failed = 0
    active_paths: set[str] = set()
    scoped_roots = {str(d) for d in resolved_dirs}

    with _INDEX_LOCK:
        with _connect(db_path) as conn:
            existing_rows = {
                row["path"]: (str(row["dir_root"]), int(row["mtime_ns"]), int(row["size_bytes"]))
                for row in conn.execute("SELECT path, dir_root, mtime_ns, size_bytes FROM library_tracks").fetchall()
            }

            for root in resolved_dirs:
                root_str = str(root)
                candidates = _iter_media_files(root)
                if on_progress:
                    on_progress(f"扫描本地曲库目录 {root.name} ({len(candidates)} 个媒体文件)...")
                for idx, fpath in enumerate(candidates, 1):
                    fstr = str(fpath)
                    active_paths.add(fstr)
                    try:
                        st = fpath.stat()
                    except OSError:
                        failed += 1
                        continue

                    prev = existing_rows.get(fstr)
                    if prev is not None and (prev[1], prev[2]) == (st.st_mtime_ns, st.st_size):
                        skipped_cached += 1
                        continue

                    try:
                        chroma, dur = _extract_chroma_signature(fpath)
                        if chroma.shape[1] < 4:
                            failed += 1
                            continue
                        title, artist, album = _extract_track_metadata(fpath)
                        conn.execute(
                            """
                            INSERT INTO library_tracks (
                                path, dir_root, title, artist, album, duration_seconds,
                                mtime_ns, size_bytes, chroma_frames, chroma_blob, indexed_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(path) DO UPDATE SET
                                dir_root = excluded.dir_root,
                                title = excluded.title,
                                artist = excluded.artist,
                                album = excluded.album,
                                duration_seconds = excluded.duration_seconds,
                                mtime_ns = excluded.mtime_ns,
                                size_bytes = excluded.size_bytes,
                                chroma_frames = excluded.chroma_frames,
                                chroma_blob = excluded.chroma_blob,
                                indexed_at = excluded.indexed_at
                            """,
                            (
                                fstr,
                                root_str,
                                title,
                                artist,
                                album,
                                dur,
                                st.st_mtime_ns,
                                st.st_size,
                                int(chroma.shape[1]),
                                chroma.tobytes(),
                                _utc_now(),
                            ),
                        )
                        indexed_new += 1
                        if on_progress and (indexed_new % 10 == 0 or idx == len(candidates)):
                            on_progress(f"  已建立指纹索引 {indexed_new} 首 ({fpath.name})")
                    except Exception:
                        failed += 1

            if prune_missing:
                # WHY: When a single folder races during search (prune_other_dirs=False), only prune
                # stale files inside that folder so other configured folders' indexed tracks stay intact.
                if prune_other_dirs:
                    to_delete = [
                        p
                        for p in existing_rows
                        if (resolved_dirs and p not in active_paths) or (not Path(p).is_file())
                    ]
                    if not resolved_dirs:
                        to_delete = list(existing_rows.keys())
                else:
                    to_delete = [
                        p
                        for p, (d_root, _, _) in existing_rows.items()
                        if d_root in scoped_roots and (p not in active_paths or not Path(p).is_file())
                    ]
                for p in to_delete:
                    conn.execute("DELETE FROM library_tracks WHERE path = ?", (p,))
                    removed_stale += 1

            total = int(conn.execute("SELECT COUNT(*) FROM library_tracks").fetchone()[0])

    return {
        "dirs": [str(d) for d in resolved_dirs],
        "total_tracks": total,
        "indexed_new": indexed_new,
        "skipped_cached": skipped_cached,
        "removed_stale": removed_stale,
        "failed": failed,
        "db_path": str(get_library_db_path(db_path)),
    }


def prune_library_directory(dir_path: str | Path, *, db_path: Path | None = None) -> int:
    """Remove all indexed tracks under a removed library directory."""
    resolved = str(Path(dir_path).expanduser().resolve())
    with _connect(db_path) as conn:
        cur = conn.execute("DELETE FROM library_tracks WHERE dir_root = ?", (resolved,))
        return int(cur.rowcount)


def get_library_stats(
    dirs: list[str] | None = None,
    *,
    db_path: Path | None = None,
    sample_limit: int = 20,
) -> dict[str, Any]:
    """Return lightweight stats and sample entries from the local reference library."""
    with _connect(db_path) as conn:
        total = int(conn.execute("SELECT COUNT(*) FROM library_tracks").fetchone()[0])
        dir_rows = conn.execute(
            "SELECT dir_root, COUNT(*) AS cnt FROM library_tracks GROUP BY dir_root ORDER BY dir_root"
        ).fetchall()
        sample_rows = conn.execute(
            """
            SELECT path, dir_root, title, artist, album, duration_seconds, indexed_at
            FROM library_tracks
            ORDER BY indexed_at DESC
            LIMIT ?
            """,
            (sample_limit,),
        ).fetchall()

    counts_by_dir = {str(r["dir_root"]): int(r["cnt"]) for r in dir_rows}
    return {
        "configured_dirs": list(dirs or []),
        "total_tracks": total,
        "counts_by_dir": counts_by_dir,
        "recent_tracks": [dict(r) for r in sample_rows],
    }


def _score_chroma_sliding(ref_chroma: np.ndarray, query_chroma: np.ndarray) -> tuple[float, float, float]:
    """Vectorized 12-band sliding cosine correlation -> (peak_sim, peak_seconds, margin_above_median)."""
    nq = query_chroma.shape[1]
    nr = ref_chroma.shape[1]
    if nq < 4 or nr < 4:
        return 0.0, 0.0, 0.0

    q = query_chroma.astype(np.float32)
    r = ref_chroma.astype(np.float32)
    if nq > nr:
        q = q[:, :nr]
        nq = nr

    sims = np.zeros(nr - nq + 1, dtype=np.float32)
    for pitch in range(12):
        sims += np.correlate(r[pitch], q[pitch], mode="valid")
    sims /= float(nq)

    peak_idx = int(np.argmax(sims))
    peak_val = float(sims[peak_idx])
    med_val = float(np.median(sims)) if sims.size > 1 else 0.0
    margin = max(0.0, peak_val - med_val)
    peak_sec = peak_idx * (_INDEX_HOP / float(_INDEX_SR))
    return peak_val, round(peak_sec, 2), margin


def _ensure_verifiable_path(src_path: Path, temp_dir: Path, idx: int) -> Path:
    """Pass WAV/FLAC/MP3/OGG straight through; transcode container formats (m4a/mp4/webm) to WAV via bundled ffmpeg."""
    if src_path.suffix.lower() in _DIRECT_SOUNDFILE_EXTS:
        return src_path
    out_wav = temp_dir / f"loc_{idx}.wav"
    ffmpeg = resolve_ffmpeg()
    subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-i", str(src_path), "-vn", "-ar", "22050", "-ac", "1", str(out_wav)],
        check=True,
    )
    return out_wav


def search_local_library(
    query_wav: Path,
    dirs: list[str | Path] | None = None,
    *,
    top_k: int = 5,
    db_path: Path | None = None,
    auto_index: bool = True,
    on_progress: ProgressCallback | None = None,
    on_verifying: VerifyingCallback | None = None,
) -> tuple[VerificationResult | None, list[VerificationResult], list[dict[str, Any]]]:
    """Two-stage offline search: fast vectorized Chroma prefilter -> exact local bandpass NCC verification."""
    if auto_index and dirs:
        index_local_library(
            dirs,
            db_path=db_path,
            prune_missing=True,
            prune_other_dirs=False,
            on_progress=on_progress,
        )

    q_chroma, _ = _extract_chroma_signature(query_wav, max_seconds=30.0)
    if q_chroma.shape[1] < 4:
        return None, [], []

    resolved_dir_strs = [str(Path(d).expanduser().resolve()) for d in (dirs or []) if str(d).strip()]
    with _connect(db_path) as conn:
        if resolved_dir_strs:
            placeholders = ",".join("?" for _ in resolved_dir_strs)
            rows = conn.execute(
                f"SELECT * FROM library_tracks WHERE dir_root IN ({placeholders})",
                resolved_dir_strs,
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM library_tracks").fetchall()

    if not rows:
        return None, [], []

    scored: list[dict[str, Any]] = []
    for row in rows:
        p = Path(row["path"])
        if not p.is_file():
            continue
        frames = int(row["chroma_frames"])
        if frames < 4:
            continue
        ref_chroma = np.frombuffer(row["chroma_blob"], dtype=np.float16).reshape(12, frames)
        peak_sim, peak_sec, margin = _score_chroma_sliding(ref_chroma, q_chroma)
        # Composite rank balances raw similarity with contrast against track background
        composite = peak_sim + 0.45 * margin
        scored.append(
            {
                "path": str(p),
                "title": str(row["title"]),
                "artist": str(row["artist"]),
                "album": row["album"],
                "duration_seconds": float(row["duration_seconds"]),
                "prefilter_similarity": round(peak_sim, 4),
                "prefilter_margin": round(margin, 4),
                "prefilter_offset_seconds": peak_sec,
                "score": round(composite, 4),
            }
        )

    scored.sort(key=lambda x: x["score"], reverse=True)
    shortlist = scored[: max(1, int(top_k))]

    verifications: list[VerificationResult] = []
    winner: VerificationResult | None = None
    with tempfile.TemporaryDirectory(prefix="resona_loclib_") as td:
        td_path = Path(td)
        for idx, item in enumerate(shortlist, 1):
            if on_verifying:
                on_verifying(item)
            if on_progress:
                on_progress(
                    f"  本地私有曲库波形验真 [{idx}/{len(shortlist)}]: {item['title']} - {item['artist']}"
                )
            try:
                src_path = Path(item["path"])
                ver_path = _ensure_verifiable_path(src_path, td_path, idx)
                vres = verify_candidate(
                    query_wav,
                    ver_path,
                    candidate_title=item["title"],
                    candidate_artist=item["artist"],
                    candidate_url=str(src_path),
                )
                verifications.append(vres)
                if vres.verdict in (Verdict.VERIFIED_MASTER, Verdict.VERIFIED_MODIFIED):
                    winner = vres
                    break
            except Exception:
                continue

    if winner is None:
        winner = next((v for v in verifications if v.verdict == Verdict.MELODY_MATCH), None)

    return winner, verifications, shortlist
