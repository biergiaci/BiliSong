"""Optional ACRCloud audio & humming recognition provider (pure Python HMAC-SHA1 REST client).

Supports both standard commercial/indie audio fingerprinting (`metadata.music`) and
melody/humming recognition (`metadata.humming`) when enabled in the user's ACRCloud project.
Configure via env vars (`ACRCLOUD_HOST`, `ACRCLOUD_ACCESS_KEY`, `ACRCLOUD_ACCESS_SECRET`)
or persistently via `resona config --acrcloud-host ... --acrcloud-key ... --acrcloud-secret ...`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import time
from pathlib import Path
from typing import Any

import httpx

from resona.config import get_acrcloud_credentials
from resona.models import WindowHit
from resona.providers.base import FingerprintProvider

_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")


def build_acrcloud_signature(
    access_key: str,
    access_secret: str,
    timestamp: str,
    *,
    http_method: str = "POST",
    http_uri: str = "/v1/identify",
    data_type: str = "audio",
    signature_version: str = "1",
) -> str:
    """Compute official ACRCloud Identify API v1 HMAC-SHA1 base64 signature."""
    string_to_sign = "\n".join(
        [http_method, http_uri, access_key, data_type, signature_version, timestamp]
    )
    digest = hmac.new(
        access_secret.encode("utf-8"),
        string_to_sign.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def _extract_external_url(item: dict[str, Any]) -> str | None:
    ext = item.get("external_metadata")
    if not isinstance(ext, dict):
        return None
    yt = ext.get("youtube")
    if isinstance(yt, dict) and yt.get("vid"):
        return f"https://www.youtube.com/watch?v={str(yt['vid']).strip()}"
    sp = ext.get("spotify")
    if isinstance(sp, dict):
        track = sp.get("track")
        if isinstance(track, dict) and track.get("id"):
            return f"https://open.spotify.com/track/{str(track['id']).strip()}"
    dz = ext.get("deezer")
    if isinstance(dz, dict):
        track = dz.get("track")
        if isinstance(track, dict) and track.get("id"):
            return f"https://www.deezer.com/track/{str(track['id']).strip()}"
    return None


def parse_acrcloud_response(
    payload: dict[str, Any],
    *,
    window_start: float,
    window_duration: float,
    speed_factor: float = 1.0,
    speed_mode: str = "original",
    variant: str = "raw",
    engine_name: str = "acrcloud",
) -> list[WindowHit]:
    """Parse ACRCloud JSON response (`metadata.music` + `metadata.humming`) into WindowHits."""
    status = payload.get("status")
    if not isinstance(status, dict) or int(status.get("code", -1)) != 0:
        return []
    meta = payload.get("metadata")
    if not isinstance(meta, dict):
        return []

    hits: list[WindowHit] = []

    def _consume(entries: Any, *, is_humming: bool) -> None:
        if not isinstance(entries, list):
            return
        # Sort highest score first; keep up to 2 strongest entries per bucket
        scored = sorted(
            [e for e in entries if isinstance(e, dict) and e.get("title")],
            key=lambda e: float(e.get("score") or 0.0),
            reverse=True,
        )
        for item in scored[:2]:
            score = float(item.get("score") or 0.0)
            if is_humming and score < 0.45:
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            artists_raw = item.get("artists") or []
            artists = [
                str(a.get("name") or "").strip()
                for a in artists_raw
                if isinstance(a, dict) and str(a.get("name") or "").strip()
            ]
            artist = ", ".join(artists) if artists else "Unknown Artist"
            album_obj = item.get("album")
            album = str(album_obj.get("name") or "").strip() if isinstance(album_obj, dict) else None
            album = album or None

            year = None
            rel = str(item.get("release_date") or "")
            m = _YEAR_RE.search(rel)
            if m:
                year = int(m.group(1))

            offset_sec = None
            if item.get("play_offset_ms") is not None:
                try:
                    offset_sec = float(item["play_offset_ms"]) / 1000.0
                except (TypeError, ValueError):
                    pass

            hits.append(
                WindowHit(
                    engine=engine_name,
                    window_start=window_start,
                    window_duration=window_duration,
                    speed_factor=speed_factor,
                    speed_mode="humming" if is_humming else speed_mode,
                    variant=variant,
                    title=title,
                    artist=artist,
                    album=album,
                    release_year=year,
                    track_offset_seconds=offset_sec,
                    track_id=str(item.get("acrid") or "") or None,
                    url=_extract_external_url(item),
                )
            )

    _consume(meta.get("music"), is_humming=False)
    if not hits:
        _consume(meta.get("humming"), is_humming=True)
    return hits


class ACRCloudProvider(FingerprintProvider):
    """ACRCloud commercial + humming recognition provider (requires user's own free/paid API keys)."""

    name = "acrcloud"

    def __init__(
        self,
        host: str | None = None,
        access_key: str | None = None,
        access_secret: str | None = None,
    ) -> None:
        cfg_host, cfg_key, cfg_secret = get_acrcloud_credentials()
        self.host = (host or cfg_host).strip()
        self.access_key = (access_key or cfg_key).strip()
        self.access_secret = (access_secret or cfg_secret).strip()

    def is_available(self) -> tuple[bool, str]:
        if self.host and self.access_key and self.access_secret:
            return True, f"ACRCloud ready ({self.host}, music + humming)"
        return False, "未配置（可选：运行 resona config --acrcloud-host ... 或在 Web 设置中填写）"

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
        if not (self.host and self.access_key and self.access_secret):
            return []

        sample_bytes = clip_path.read_bytes()
        if not sample_bytes:
            return []

        ts = str(int(time.time()))
        sig = build_acrcloud_signature(self.access_key, self.access_secret, ts)
        endpoint = f"https://{self.host}/v1/identify"
        data = {
            "access_key": self.access_key,
            "sample_bytes": str(len(sample_bytes)),
            "timestamp": ts,
            "signature": sig,
            "data_type": "audio",
            "signature_version": "1",
        }
        files = {"sample": (clip_path.name, sample_bytes, "audio/wav")}
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(endpoint, data=data, files=files)
            resp.raise_for_status()
            payload = resp.json()

        return parse_acrcloud_response(
            payload,
            window_start=window_start,
            window_duration=window_duration,
            speed_factor=speed_factor,
            speed_mode=speed_mode,
            variant=variant,
            engine_name=self.name,
        )
