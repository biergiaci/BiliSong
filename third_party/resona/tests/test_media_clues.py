"""Unit tests for media parsing, clue extraction, and anti-false-positive plausibility filtering."""

from __future__ import annotations

from pathlib import Path

from resona.clues.bilibili import extract_search_queries_from_text, score_danmaku_clue
from resona.media import classify_target, parse_range, parse_timecode, resolve_ffmpeg_location_for_ytdlp
from resona.models import WindowHit
from resona.providers import aggregate_and_filter_candidates


def test_ffmpeg_ytdlp_shim_exposes_standard_name() -> None:
    import shutil

    loc = Path(resolve_ffmpeg_location_for_ytdlp())
    assert loc.is_dir()
    assert (loc / "ffmpeg").exists() or (loc / "ffmpeg.exe").exists()
    # Calling a second time (fast-path existing symlink) must still guarantee PATH resolution for yt-dlp FFmpegFD
    resolve_ffmpeg_location_for_ytdlp()
    assert shutil.which("ffmpeg") is not None


def test_timecode_and_range_parsing() -> None:
    assert parse_timecode("44.5") == 44.5
    assert parse_timecode("0:44.5") == 44.5
    assert parse_timecode("01:02:03") == 3723.0
    assert parse_range("0:00-0:44.5") == (0.0, 44.5)


def test_classify_target_supports_share_text_and_bvid(tmp_path: Path) -> None:
    share = "【莫卧儿帝国16】 https://www.bilibili.com/video/BV1n14y1H7ao/?vd_source=abc 很好看！"
    info = classify_target(share)
    assert info.kind == "bilibili"
    assert info.source_id == "BV1n14y1H7ao"
    assert info.resolved_url.startswith("https://www.bilibili.com/video/BV1n14y1H7ao/")

    bvid_only = classify_target("BV1n14y1H7ao")
    assert bvid_only.kind == "bilibili"
    assert bvid_only.resolved_url == "https://www.bilibili.com/video/BV1n14y1H7ao/"

    local = tmp_path / "sample.mp3"
    local.write_bytes(b"fake")
    loc_info = classify_target(str(local))
    assert loc_info.kind == "local_file"


def test_bilibili_clue_extraction_and_scoring() -> None:
    q1 = extract_search_queries_from_text("帝国时代2决定版被弃用的最后的可汗版BGM")
    assert any("Age of Empires 2" in q and "The Last Khans" in q for q in q1)

    q2 = extract_search_queries_from_text("发现《The Hunt》")
    assert "The Hunt" in q2

    # Question-only danmaku should score 0; informative answer danmaku should score high
    assert score_danmaku_clue("开头曲是什么", 2.0) == 0.0
    assert score_danmaku_clue("片头过瘾", 20.0) == 0.0
    assert score_danmaku_clue("帝国时代2决定版被弃用的最后的可汗版BGM", 0.7) >= 5.0


def test_plausibility_filter_rejects_future_release_and_flags_consistent_hits() -> None:
    hits = [
        WindowHit(
            engine="shazam",
            window_start=30.0,
            window_duration=13.0,
            speed_factor=1.0,
            speed_mode="original",
            variant="raw",
            title="Elegant Corporate",
            artist="Musway Studio",
            release_year=2024,
            track_offset_seconds=5.15,
            timeskew=-0.015,
        ),
        WindowHit(
            engine="ncm",
            window_start=10.0,
            window_duration=6.0,
            speed_factor=1.0,
            speed_mode="original",
            variant="raw",
            title="True Song",
            artist="Composer",
            release_year=2019,
            track_offset_seconds=20.0,
        ),
        WindowHit(
            engine="ncm",
            window_start=15.0,
            window_duration=6.0,
            speed_factor=1.0,
            speed_mode="original",
            variant="raw",
            title="True Song",
            artist="Composer",
            release_year=2019,
            track_offset_seconds=25.02,
        ),
    ]
    cands = aggregate_and_filter_candidates(hits, video_upload_date="20221118")
    assert cands[0].title == "True Song"
    assert cands[0].plausibility_status == "ok"
    assert cands[0].offset_consistent is True

    rejected = [c for c in cands if c.title == "Elegant Corporate"][0]
    assert rejected.plausibility_status == "rejected_release_date"
