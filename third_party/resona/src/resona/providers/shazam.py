"""Shazam audio fingerprint provider with timeout and rate-limit safety."""

from __future__ import annotations

import asyncio
import importlib.util
import re
from pathlib import Path
from typing import Any

from resona.models import WindowHit
from resona.providers.base import FingerprintProvider

_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")


def _extract_release_year(track: dict[str, Any]) -> int | None:
    for sec in track.get("sections") or []:
        if sec.get("type") == "SONG":
            for meta in sec.get("metadata") or []:
                if str(meta.get("title", "")).lower() in ("released", "release date", "year"):
                    m = _YEAR_RE.search(str(meta.get("text", "")))
                    if m:
                        return int(m.group(1))
    return None


def _extract_album(track: dict[str, Any]) -> str | None:
    for sec in track.get("sections") or []:
        if sec.get("type") == "SONG":
            for meta in sec.get("metadata") or []:
                if str(meta.get("title", "")).lower() == "album":
                    text = str(meta.get("text", "")).strip()
                    if text:
                        return text
    return None


def _extract_preview_url(track: dict[str, Any]) -> str | None:
    hub = track.get("hub") or {}
    for action in hub.get("actions") or []:
        uri = action.get("uri")
        if isinstance(uri, str) and uri.startswith("http"):
            return uri
    return None


class ShazamProvider(FingerprintProvider):
    """Shazam provider via unofficial shazamio client."""

    name = "shazam"

    def is_available(self) -> tuple[bool, str]:
        if importlib.util.find_spec("shazamio") is None:
            return False, "shazamio not installed"
        return True, "shazamio ready"

    async def recognize_clip(
        self,
        clip_path: Path,
        window_start: float,
        window_duration: float,
        speed_factor: float = 1.0,
        speed_mode: str = "original",
        variant: str = "raw",
        timeout: float = 18.0,
    ) -> list[WindowHit]:
        from shazamio import Shazam

        shazam = Shazam()
        # WHY: shazamio can hang indefinitely when rate-limited by Shazam's edge servers,
        # and leaves unclosed aiohttp ClientSessions unless `close()` is awaited explicitly.
        # DO NOT call shazam.recognize() without timeout and cleanup.
        try:
            out = await asyncio.wait_for(shazam.recognize(str(clip_path)), timeout=timeout)
        finally:
            close_fn = getattr(shazam, "close", None)
            if callable(close_fn):
                await close_fn()
        track = out.get("track")
        if not track:
            return []

        matches = out.get("matches") or []
        first_match = matches[0] if matches else {}
        offset = first_match.get("offset")
        timeskew = first_match.get("timeskew")
        freqskew = first_match.get("frequencyskew")

        return [
            WindowHit(
                engine=self.name,
                window_start=window_start,
                window_duration=window_duration,
                speed_factor=speed_factor,
                speed_mode=speed_mode,
                variant=variant,
                title=str(track.get("title") or "").strip(),
                artist=str(track.get("subtitle") or "Unknown Artist").strip(),
                album=_extract_album(track),
                release_year=_extract_release_year(track),
                track_offset_seconds=float(offset) if offset is not None else None,
                timeskew=float(timeskew) if timeskew is not None else None,
                frequencyskew=float(freqskew) if freqskew is not None else None,
                track_id=str(track.get("key")) if track.get("key") is not None else None,
                url=track.get("url"),
                preview_url=_extract_preview_url(track),
            )
        ]
