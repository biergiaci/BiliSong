"""Base provider interface and shared helpers for audio fingerprint engines."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from resona.models import WindowHit


class FingerprintProvider(ABC):
    """Unified interface for all audio fingerprint backends."""

    name: str = "base"

    @abstractmethod
    def is_available(self) -> tuple[bool, str]:
        """Return (available, human-readable status message)."""

    @abstractmethod
    async def recognize_clip(
        self,
        clip_path: Path,
        window_start: float,
        window_duration: float,
        speed_factor: float = 1.0,
        speed_mode: str = "original",
        variant: str = "raw",
        timeout: float = 20.0,
    ) -> list[WindowHit]:
        """Recognize a single extracted audio clip and return structured WindowHits."""
