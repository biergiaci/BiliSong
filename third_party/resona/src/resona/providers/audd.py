"""Optional AudD audio recognition provider (uses AUDD_API_TOKEN env var or free test token)."""

from __future__ import annotations

import os
import re
from pathlib import Path

import httpx

from resona.models import WindowHit
from resona.providers.base import FingerprintProvider

_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")


class AudDProvider(FingerprintProvider):
    """AudD API provider."""

    name = "audd"

    def __init__(self, api_token: str | None = None) -> None:
        self.api_token = api_token or os.environ.get("AUDD_API_TOKEN") or "test"

    def is_available(self) -> tuple[bool, str]:
        mode = "custom token" if self.api_token != "test" else "free test token (rate-limited)"
        return True, f"AudD API ready ({mode})"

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
        data = {"api_token": self.api_token}
        with clip_path.open("rb") as fh:
            files = {"file": (clip_path.name, fh, "audio/wav")}
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post("https://api.audd.io/", data=data, files=files)
                resp.raise_for_status()
                payload = resp.json()

        res = payload.get("result")
        if not isinstance(res, dict) or not res.get("title"):
            return []

        year = None
        rel = str(res.get("release_date") or "")
        m = _YEAR_RE.search(rel)
        if m:
            year = int(m.group(1))

        offset_sec = None
        tc = str(res.get("timecode") or "")
        if ":" in tc:
            parts = tc.split(":")
            try:
                if len(parts) == 2:
                    offset_sec = float(parts[0]) * 60 + float(parts[1])
                elif len(parts) == 3:
                    offset_sec = float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
            except ValueError:
                pass

        return [
            WindowHit(
                engine=self.name,
                window_start=window_start,
                window_duration=window_duration,
                speed_factor=speed_factor,
                speed_mode=speed_mode,
                variant=variant,
                title=str(res.get("title") or "").strip(),
                artist=str(res.get("artist") or "Unknown Artist").strip(),
                album=res.get("album"),
                release_year=year,
                track_offset_seconds=offset_sec,
                url=res.get("song_link"),
            )
        ]
