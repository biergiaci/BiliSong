"""Lightweight content-addressed local disk cache (~/.cache/resona) for downloaded audio."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path


def get_cache_root() -> Path:
    root = Path.home() / ".cache" / "resona"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _make_key(namespace: str, raw_key: str) -> str:
    digest = hashlib.sha256(f"{namespace}::{raw_key}".encode("utf-8")).hexdigest()[:24]
    return digest


def get_cached_file(namespace: str, raw_key: str, suffix: str = ".wav") -> Path | None:
    """Return cached file path if it exists and is non-empty."""
    path = get_cache_root() / namespace / f"{_make_key(namespace, raw_key)}{suffix}"
    if path.is_file() and path.stat().st_size > 0:
        return path
    return None


def put_cached_file(namespace: str, raw_key: str, source_file: Path, suffix: str | None = None) -> Path:
    """Store a copy of `source_file` in the local cache and return the cached path."""
    ext = suffix if suffix is not None else source_file.suffix
    target_dir = get_cache_root() / namespace
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{_make_key(namespace, raw_key)}{ext}"
    if source_file.resolve() != target.resolve():
        shutil.copy2(source_file, target)
    return target


def cache_stats() -> dict[str, int | str]:
    root = get_cache_root()
    total_files = 0
    total_bytes = 0
    for p in root.rglob("*"):
        # Exclude `bin` ffmpeg shim directory from media cache stats
        if p.is_file() and "bin" not in p.relative_to(root).parts:
            total_files += 1
            total_bytes += p.stat().st_size
    return {
        "cache_dir": str(root),
        "file_count": total_files,
        "total_bytes": total_bytes,
    }


def clear_cache() -> int:
    """Remove cached media files while preserving the `bin/` ffmpeg shim directory."""
    root = get_cache_root()
    removed = 0
    for child in root.iterdir():
        if child.name == "bin":
            continue
        if child.is_dir():
            for p in child.rglob("*"):
                if p.is_file():
                    removed += 1
            shutil.rmtree(child, ignore_errors=True)
        elif child.is_file():
            child.unlink(missing_ok=True)
            removed += 1
    return removed
