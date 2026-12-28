"""Standard MCP (Model Context Protocol) server exposing `resona` to any external MCP agent."""

from __future__ import annotations

import asyncio
import json
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any

from resona import __version__
from resona.audio import demucs_available
from resona.cache import cache_stats
from resona.clues.bilibili import mine_bilibili_clues
from resona.config import get_local_library_dirs
from resona.library import get_library_stats, index_local_library
from resona.media import download_candidate_audio, parse_range, parse_timecode, resolve_ffmpeg
from resona.pipeline import run_pipeline
from resona.providers import build_providers
from resona.tracklist import build_tracklist
from resona.verify import verify_candidate


def create_mcp_server():
    """Construct an MCP server compatible with both mcp 2.x (MCPServer) and mcp 1.x (FastMCP)."""
    server_cls = None
    try:
        from mcp.server.mcpserver import MCPServer

        server_cls = MCPServer
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP

            server_cls = FastMCP
        except ImportError as exc:
            raise RuntimeError(
                'Optional dependency `mcp` is not installed. Run: pip install "resona[mcp]"'
            ) from exc

    mcp = server_cls("resona")

    @mcp.tool()
    async def identify_bgm(
        target: str,
        intro: bool = False,
        time_range: str | None = None,
        start: str | None = None,
        duration: float | None = None,
        engines: list[str] | None = None,
        speed_scan: bool = True,
        force_side: bool = False,
        demucs: bool = False,
        mine_clues: bool = True,
        auto_search_clues: bool = True,
        export_clip: str | None = None,
        library_dirs: list[str] | None = None,
        offline: bool = False,
    ) -> str:
        """Identify and waveform-verify background music from a Bilibili/YouTube URL, share text, or local media file.

        Returns strict JSON with verdict (VERIFIED_MASTER / VERIFIED_MODIFIED / MELODY_MATCH / CLUES_FOUND / UNIDENTIFIED),
        aligned timestamps, NCC vs background P99 proof, rejected false positives, and community clues.
        """
        s_val = parse_timecode(start) if start else None
        e_val = None
        d_val = duration
        if time_range:
            s_val, e_val = parse_range(time_range)
            d_val = None
        report = await run_pipeline(
            target,
            start=s_val,
            end=e_val,
            duration=d_val,
            auto_intro=intro,
            engines=engines,
            speed_scan=speed_scan,
            force_side=force_side,
            use_demucs=demucs,
            mine_clues=mine_clues,
            auto_search_clues=auto_search_clues,
            export_clip=Path(export_clip) if export_clip else None,
            library_dirs=library_dirs,
            offline=offline,
        )
        return json.dumps(report.to_dict(include_paths=bool(export_clip)), ensure_ascii=False, indent=2)

    @mcp.tool()
    async def batch_identify_bgm(
        targets: list[str],
        intro: bool = True,
        max_concurrency: int = 2,
        speed_scan: bool = False,
        auto_search_clues: bool = True,
    ) -> str:
        """Identify BGM across multiple video URLs or local files with bounded concurrency to prevent rate limits."""
        sem = asyncio.Semaphore(max(1, min(max_concurrency, 4)))

        async def _one(t: str) -> dict[str, Any]:
            async with sem:
                try:
                    rep = await run_pipeline(
                        t,
                        auto_intro=intro,
                        speed_scan=speed_scan,
                        auto_search_clues=auto_search_clues,
                    )
                    return {
                        "target": t,
                        "status": "succeeded",
                        "verdict": rep.verdict.value,
                        "winner": asdict(rep.winner) if rep.winner else None,
                        "source_title": rep.source.title,
                    }
                except Exception as exc:
                    return {"target": t, "status": "failed", "error": f"{type(exc).__name__}: {exc}"}

        results = await asyncio.gather(*(_one(t) for t in targets[:30]))
        return json.dumps({"total": len(results), "results": results}, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def tracklist_bgm(
        target: str,
        time_range: str | None = None,
        step_seconds: float = 35.0,
        max_segments: int = 20,
        verify: bool = False,
    ) -> str:
        """Scan a long video or mix across silence-aligned segments and return a timestamped BGM tracklist."""
        s_val, e_val = parse_range(time_range) if time_range else (None, None)
        source, entries = await build_tracklist(
            target,
            start=s_val,
            end=e_val,
            step_seconds=step_seconds,
            max_segments=max_segments,
            verify_matches=verify,
        )
        return json.dumps(
            {"source": asdict(source), "entries": [asdict(e) for e in entries]},
            ensure_ascii=False,
            indent=2,
        )

    @mcp.tool()
    async def verify_bgm_candidate(
        query_audio_path: str,
        candidate_path_or_url: str,
        title: str = "",
        artist: str = "",
    ) -> str:
        """Independently verify whether a clipped audio file matches a candidate recording via 2-stage bandpass NCC + Chroma."""
        q_path = Path(query_audio_path).expanduser().resolve()
        if not q_path.is_file():
            raise FileNotFoundError(f"Query audio file not found: {query_audio_path}")
        with tempfile.TemporaryDirectory(prefix="resona_mcp_ver_") as td:
            c_path = Path(candidate_path_or_url).expanduser()
            c_url = None
            if not c_path.is_file():
                c_url = candidate_path_or_url
                c_path, meta = await asyncio.to_thread(
                    download_candidate_audio, candidate_path_or_url, Path(td), "mcp_cand", True
                )
                title = title or str(meta.get("title") or "")
                artist = artist or str(meta.get("uploader") or "")
            res = await asyncio.to_thread(verify_candidate, q_path, c_path, title, artist, c_url)
        data = asdict(res)
        data["verdict"] = res.verdict.value
        return json.dumps(data, ensure_ascii=False, indent=2)

    @mcp.tool()
    async def mine_bilibili_music_clues(
        url_or_bvid: str,
        scan_series: bool = True,
        scan_comments: bool = True,
        max_series_eps: int = 5,
    ) -> str:
        """Mine Bilibili BGM tags, comments, and current + anthology early-episode danmaku for uncatalogued music clues."""
        clues, bgm_tags, queries = await asyncio.to_thread(
            mine_bilibili_clues,
            url_or_bvid,
            65.0,
            scan_series,
            max_series_eps,
            scan_comments,
        )
        return json.dumps(
            {
                "bgm_tags": bgm_tags,
                "suggested_queries": queries,
                "clues": [asdict(c) for c in clues[:20]],
            },
            ensure_ascii=False,
            indent=2,
        )

    @mcp.tool()
    async def index_local_music_library(directories: list[str] | None = None) -> str:
        """Incrementally index local audio/video folders into resona's offline Chroma reference database."""
        dirs = directories if directories else get_local_library_dirs()
        summary = await asyncio.to_thread(index_local_library, dirs)
        return json.dumps(summary, ensure_ascii=False, indent=2)

    @mcp.tool()
    def check_resona_environment() -> str:
        """Inspect resona version, ffmpeg/yt-dlp availability, fingerprint providers, local library, Demucs, and cache."""
        ffmpeg_ok = True
        try:
            resolve_ffmpeg()
        except Exception:
            ffmpeg_ok = False
        engines = {p.name: p.is_available()[1] for p in build_providers(["shazam", "ncm", "acrcloud", "audd"])}
        loc = get_library_stats(get_local_library_dirs(), sample_limit=0)
        return json.dumps(
            {
                "version": __version__,
                "ffmpeg": ffmpeg_ok,
                "engines": engines,
                "local_library": loc,
                "demucs": demucs_available(),
                "cache": cache_stats(),
            },
            ensure_ascii=False,
            indent=2,
        )

    return mcp


def run_mcp_stdio() -> None:
    """Start the resona MCP server over stdio."""
    mcp = create_mcp_server()
    mcp.run(transport="stdio")
