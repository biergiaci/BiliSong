"""Strongly typed data contracts shared across all resona pipeline stages."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class Verdict(str, Enum):
    """Four-tier evidence confidence verdict. Never overclaim unverified matches."""

    VERIFIED_MASTER = "VERIFIED_MASTER"
    VERIFIED_MODIFIED = "VERIFIED_MODIFIED"
    MELODY_MATCH = "MELODY_MATCH"
    CLUES_FOUND = "CLUES_FOUND"
    UNIDENTIFIED = "UNIDENTIFIED"


@dataclass
class SourceInfo:
    """Metadata describing the user-supplied URL or local media file."""

    input_raw: str
    kind: str  # "bilibili" | "youtube" | "url" | "local_file"
    resolved_url: str | None = None
    source_id: str | None = None
    url_timestamp_seconds: float | None = None
    page_number: int | None = None
    title: str | None = None
    uploader: str | None = None
    uploader_id: str | None = None
    upload_date: str | None = None  # YYYYMMDD
    duration_seconds: float | None = None
    description: str | None = None
    tags: list[str] = field(default_factory=list)
    bgm_tags: list[dict[str, Any]] = field(default_factory=list)
    raw_music_meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ClipInfo:
    """Extracted audio clip metadata and file references."""

    start_seconds: float
    end_seconds: float
    duration_seconds: float
    auto_intro_detected: bool = False
    used_url_timestamp: bool = False
    sample_rate: int = 44100
    channels: int = 2
    sha256: str = ""
    raw_wav: str = ""
    listening_mp3: str = ""
    hpss_wav: str | None = None
    side_wav: str | None = None
    no_vocals_wav: str | None = None
    speech_energy_ratio: float | None = None
    rms_db: float | None = None


@dataclass
class TracklistEntry:
    """Single identified segment in a full-video tracklist scan."""

    start_seconds: float
    end_seconds: float
    title: str
    artist: str
    engine: str
    url: str | None = None
    confidence: str = "fingerprint"  # "verified" | "multi_hit" | "single_hit"
    ncc: float | None = None
    verdict: str | None = None


@dataclass
class WindowHit:
    """Single fingerprint recognition hit from a specific query window."""

    engine: str  # "shazam" | "ncm" | "audd"
    window_start: float
    window_duration: float
    speed_factor: float
    speed_mode: str  # "original" | "atempo" | "asetrate"
    variant: str  # "raw" | "hpss" | "no_vocals"
    title: str
    artist: str
    album: str | None = None
    release_year: int | None = None
    track_offset_seconds: float | None = None
    timeskew: float | None = None
    frequencyskew: float | None = None
    track_id: str | None = None
    url: str | None = None
    preview_url: str | None = None


@dataclass
class MatchCandidate:
    """Aggregated unique candidate track produced by fingerprint engines or clues."""

    title: str
    artist: str
    source: str  # "shazam" | "ncm" | "audd" | "clue_search"
    album: str | None = None
    release_year: int | None = None
    url: str | None = None
    preview_url: str | None = None
    track_id: str | None = None
    hits: list[WindowHit] = field(default_factory=list)
    offset_consistent: bool = False
    plausibility_status: str = "pending"  # "ok" | "rejected_release_date" | "weak_single_hit" | "high_skew"
    plausibility_note: str = ""
    clue_origin: str | None = None

    @property
    def key(self) -> str:
        return f"{self.title.strip().lower()}::{self.artist.strip().lower()}"


@dataclass
class ClueItem:
    """A community or metadata clue gathered from Bilibili/YouTube context."""

    source: str  # "bgm_tag" | "danmaku" | "series_danmaku" | "comment" | "description" | "frame"
    episode: str | None
    timestamp_seconds: float | None
    text: str
    extracted_queries: list[str] = field(default_factory=list)
    score: float = 0.0


@dataclass
class VerificationResult:
    """Local acoustic verification evidence comparing query clip against candidate recording."""

    candidate_title: str
    candidate_artist: str
    candidate_url: str | None
    candidate_duration_seconds: float | None
    query_duration_seconds: float
    sample_rate: int
    bandpass_hz: list[float]
    best_start_seconds: float
    best_end_seconds: float
    best_ncc: float
    best_abs_ncc: float
    background_median: float
    background_p99: float
    peak_to_p99_ratio: float
    subsegment_offsets: list[dict[str, Any]] = field(default_factory=list)
    speed_factor: float = 1.0
    chroma_similarity: float | None = None
    chroma_margin: float | None = None
    verdict: Verdict = Verdict.UNIDENTIFIED
    summary: str = ""
    rejected_reason: str | None = None


@dataclass
class IdentificationReport:
    """Final auditable output produced by `resona run`."""

    version: str
    verdict: Verdict
    source: SourceInfo
    clip: ClipInfo | None = None
    winner: VerificationResult | None = None
    verifications: list[VerificationResult] = field(default_factory=list)
    fingerprint_candidates: list[MatchCandidate] = field(default_factory=list)
    clues: list[ClueItem] = field(default_factory=list)
    suggested_queries: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    exported_clip: str | None = None
    winner_source: str | None = None

    def to_dict(self, include_paths: bool = False) -> dict[str, Any]:
        """Serialize report to JSON-safe dict; redacts absolute local paths by default."""
        data = asdict(self)
        data["verdict"] = self.verdict.value
        if data.get("winner") and isinstance(data["winner"].get("verdict"), Enum):
            data["winner"]["verdict"] = data["winner"]["verdict"].value
        for v in data.get("verifications", []):
            if isinstance(v.get("verdict"), Enum):
                v["verdict"] = v["verdict"].value

        if not include_paths:
            from pathlib import Path

            if data.get("clip"):
                for field_name in ("raw_wav", "listening_mp3", "hpss_wav", "side_wav", "no_vocals_wav"):
                    val = data["clip"].get(field_name)
                    if val:
                        data["clip"][field_name] = Path(val).name
            if data.get("source") and data["source"].get("kind") == "local_file":
                data["source"]["input_raw"] = Path(data["source"]["input_raw"]).name
            if data.get("exported_clip"):
                data["exported_clip"] = Path(data["exported_clip"]).name
        return data
