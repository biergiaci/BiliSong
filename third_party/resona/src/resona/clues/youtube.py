"""YouTube metadata, Content ID music attribution, chapter, and description clue extractor."""

from __future__ import annotations

import re
from typing import Any

from resona.models import ClueItem, SourceInfo

_MUSIC_LINE_RE = re.compile(
    r"^\s*(?:music|song|bgm|track|ost|intro|outro|配乐|背景音乐|片头曲?|片尾曲?)\s*[:：\-—]\s*(.{2,100})$",
    re.IGNORECASE,
)


def mine_youtube_clues(
    source: SourceInfo,
    raw_info: dict[str, Any] | None = None,
) -> tuple[list[ClueItem], list[str]]:
    """Extract high-signal music clues from YouTube official metadata, chapters, and description."""
    clues: list[ClueItem] = []
    queries: list[str] = []

    info = raw_info or {}

    # 1. Official YouTube Content ID / Music section attribution (`track` + `artist`)
    yt_track = str(info.get("track") or "").strip()
    yt_artist = str(info.get("artist") or info.get("creator") or "").strip()
    if yt_track:
        q = f"{yt_track} {yt_artist}".strip()
        clues.append(
            ClueItem(
                source="youtube_music_meta",
                episode=source.source_id,
                timestamp_seconds=None,
                text=f"YouTube 官方音乐署名: {yt_track}" + (f" - {yt_artist}" if yt_artist else ""),
                extracted_queries=[q],
                score=8.0,
            )
        )
        queries.append(q)

    # 2. Chapters mentioning intro/music/song/OST
    for chap in info.get("chapters") or []:
        title = str(chap.get("title") or "").strip()
        start = chap.get("start_time")
        if not title:
            continue
        if any(k in title.lower() for k in ("music", "bgm", "ost", "song", "theme", "intro", "片头", "音乐")):
            clues.append(
                ClueItem(
                    source="youtube_chapter",
                    episode=source.source_id,
                    timestamp_seconds=float(start) if start is not None else None,
                    text=f"章节标记: {title}",
                    extracted_queries=[title],
                    score=4.0,
                )
            )
            if title not in queries:
                queries.append(title)

    # 3. Description explicit music credits (e.g. "Music: xxx - yyy")
    desc = str(info.get("description") or source.description or "")
    for line in desc.splitlines():
        m = _MUSIC_LINE_RE.match(line.strip())
        if not m:
            continue
        credit = m.group(1).strip()
        # Drop pure URLs
        if credit.lower().startswith("http"):
            continue
        clues.append(
            ClueItem(
                source="youtube_description",
                episode=source.source_id,
                timestamp_seconds=None,
                text=f"简介配乐署名: {credit}",
                extracted_queries=[credit],
                score=6.0,
            )
        )
        if credit not in queries:
            queries.append(credit)

    clues.sort(key=lambda c: -c.score)
    # Deduplicate queries preserving order
    seen: set[str] = set()
    deduped: list[str] = []
    for q in queries:
        ql = q.lower()
        if ql not in seen:
            seen.add(ql)
            deduped.append(q)
    return clues, deduped
