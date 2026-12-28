"""Full-video / DJ-mix automatic tracklist segmentation and BGM identification."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import Callable

from resona.audio import slice_wav
from resona.media import (
    classify_target,
    detect_silence_gaps,
    download_candidate_audio,
    extract_audio_clip,
    get_audio_metadata,
    search_bilibili_candidates,
    search_youtube_candidates,
    _fetch_remote_audio,
)
from resona.models import SourceInfo, TracklistEntry, Verdict
from resona.providers import aggregate_and_filter_candidates, build_providers
from resona.verify import verify_candidate

ProgressCallback = Callable[[str], None]


def plan_tracklist_segments(
    total_duration: float,
    start: float = 0.0,
    end: float | None = None,
    step_seconds: float = 35.0,
    window_seconds: float = 12.0,
    silence_gaps: list[tuple[float, float, float]] | None = None,
    max_segments: int = 24,
) -> list[tuple[float, float]]:
    """Generate representative (seg_start, seg_end) windows across a long video or mix.

    Combines detected silence boundaries (track transitions) with uniform step coverage so
    both pause-separated OSTs and continuous DJ mixes are sampled reliably.
    """
    hi = min(total_duration, end) if end is not None else total_duration
    lo = max(0.0, start)
    if hi <= lo + 2.0:
        return []

    anchors: list[float] = [lo]
    if silence_gaps:
        for g_start, g_end, g_dur in silence_gaps:
            if g_dur >= 0.45 and lo + 5.0 < g_end < hi - 4.0:
                anchors.append(g_end + 0.5)
    anchors.sort()

    # Fill long spans between anchors using step_seconds, reserving space for exact silence anchors
    probe_starts: list[float] = []
    for idx, a in enumerate(anchors):
        has_next_anchor = idx + 1 < len(anchors)
        next_a = anchors[idx + 1] if has_next_anchor else hi
        cur = a
        while cur + 4.0 < next_a:
            if has_next_anchor and cur > a and (next_a - cur) < 10.0:
                break
            probe_starts.append(round(cur, 2))
            cur += step_seconds
            if len(probe_starts) >= max_segments:
                break
        if len(probe_starts) >= max_segments:
            break

    # Deduplicate probes closer than 8 seconds apart
    filtered: list[tuple[float, float]] = []
    for s in probe_starts:
        if filtered and (s - filtered[-1][0]) < 8.0:
            continue
        seg_end = min(hi, s + window_seconds)
        if seg_end - s >= 3.5:
            filtered.append((s, round(seg_end, 2)))
        if len(filtered) >= max_segments:
            break
    return filtered


def merge_adjacent_entries(entries: list[TracklistEntry], max_gap: float = 45.0) -> list[TracklistEntry]:
    """Merge consecutive tracklist hits belonging to the same song into continuous spans."""
    if not entries:
        return []
    merged: list[TracklistEntry] = [entries[0]]
    for cur in entries[1:]:
        prev = merged[-1]
        same_song = (
            prev.title.strip().lower() == cur.title.strip().lower()
            and prev.artist.strip().lower() == cur.artist.strip().lower()
        )
        if same_song and (cur.start_seconds - prev.end_seconds) <= max_gap:
            prev.end_seconds = max(prev.end_seconds, cur.end_seconds)
            if prev.confidence == "single_hit":
                prev.confidence = "multi_hit"
        else:
            merged.append(cur)
    return merged


async def build_tracklist(
    target: str,
    *,
    start: float | None = None,
    end: float | None = None,
    step_seconds: float = 35.0,
    window_seconds: float = 12.0,
    max_segments: int = 24,
    engines: list[str] | None = None,
    verify_matches: bool = False,
    use_cache: bool = True,
    use_silence_gaps: bool = True,
    on_progress: ProgressCallback | None = None,
) -> tuple[SourceInfo, list[TracklistEntry]]:
    """Scan a full video/audio file across segments and output a timestamped BGM tracklist."""
    active_engines = engines if engines is not None else ["shazam", "ncm"]
    providers = build_providers(active_engines)
    source = classify_target(target)

    with tempfile.TemporaryDirectory(prefix="resona_tl_") as td:
        work = Path(td)
        if source.kind == "local_file":
            media_path = Path(source.input_raw)
            total_dur, _, _ = get_audio_metadata(media_path)
            source.duration_seconds = total_dur
            dl_offset = 0.0
        else:
            assert source.resolved_url is not None
            if on_progress:
                on_progress("下载目标音轨用于全片分段扫描...")
            media_path, info = await asyncio.to_thread(
                _fetch_remote_audio, source.resolved_url, work, start, end, use_cache
            )
            dl_offset = float(start) if (start is not None and end is not None) else 0.0
            source.source_id = info.get("id") or source.source_id
            source.title = info.get("title")
            source.uploader = info.get("uploader")
            source.upload_date = info.get("upload_date")
            source.duration_seconds = float(info.get("duration")) if info.get("duration") else None
            dl_dur, _, _ = get_audio_metadata(media_path)
            if dl_offset and source.duration_seconds and abs(dl_dur - source.duration_seconds) < 5.0:
                dl_offset = 0.0
            total_dur = dl_dur

        wav_path, _ = await asyncio.to_thread(extract_audio_clip, media_path, work, 0.0, None)
        wav_dur, _, _ = get_audio_metadata(wav_path)

        rel_start = max(0.0, (start - dl_offset) if start is not None else 0.0)
        rel_end = min(wav_dur, (end - dl_offset) if end is not None else wav_dur)

        if on_progress:
            on_progress("检测静音切点并规划分段采样窗口..." if use_silence_gaps else "规划全片均匀采样窗口...")
        gaps = await asyncio.to_thread(
            detect_silence_gaps, wav_path, -38.0, 0.45, rel_start, rel_end - rel_start
        ) if use_silence_gaps else []
        segments = plan_tracklist_segments(
            wav_dur,
            start=rel_start,
            end=rel_end,
            step_seconds=step_seconds,
            window_seconds=window_seconds,
            silence_gaps=gaps,
            max_segments=max_segments,
        )

        raw_entries: list[TracklistEntry] = []
        seg_dir = work / "segments"
        seg_dir.mkdir(parents=True, exist_ok=True)

        for i, (seg_s, seg_e) in enumerate(segments):
            abs_s = round(dl_offset + seg_s, 2)
            abs_e = round(dl_offset + seg_e, 2)
            if on_progress:
                on_progress(f"扫描分段 [{i+1}/{len(segments)}] {abs_s:.1f}s–{abs_e:.1f}s ...")
            seg_wav = seg_dir / f"seg_{i:03d}.wav"
            await asyncio.to_thread(slice_wav, wav_path, seg_wav, seg_s, seg_e - seg_s)

            seg_hits = []
            for prov in providers:
                dur_arg = min(9.0, seg_e - seg_s) if prov.name == "ncm" else (seg_e - seg_s)
                try:
                    found = await prov.recognize_clip(seg_wav, window_start=abs_s, window_duration=dur_arg)
                    seg_hits.extend(found)
                except Exception:
                    pass
                await asyncio.sleep(0.25 if prov.name == "ncm" else 0.8)

            cands = aggregate_and_filter_candidates(seg_hits, video_upload_date=source.upload_date)
            valid = [c for c in cands if c.plausibility_status != "rejected_release_date"]
            if valid:
                top = valid[0]
                raw_entries.append(
                    TracklistEntry(
                        start_seconds=abs_s,
                        end_seconds=abs_e,
                        title=top.title,
                        artist=top.artist,
                        engine=top.source,
                        url=top.url or top.preview_url,
                        confidence="multi_hit" if top.plausibility_status == "ok" else "single_hit",
                    )
                )

        merged = merge_adjacent_entries(raw_entries, max_gap=step_seconds * 1.4)

        if verify_matches and merged:
            cand_dir = work / "verify_cands"
            for entry in merged:
                q_str = f"{entry.title} {entry.artist}".strip()
                if on_progress:
                    on_progress(f"波形验真歌单项: {q_str}")
                cand_hits = await asyncio.to_thread(search_youtube_candidates, q_str, 1)
                if not cand_hits:
                    cand_hits = await asyncio.to_thread(search_bilibili_candidates, q_str, 1)
                if not cand_hits:
                    continue
                try:
                    rep_wav = seg_dir / f"rep_{entry.start_seconds:.1f}.wav"
                    rel_rep_start = max(0.0, entry.start_seconds - dl_offset)
                    rel_rep_dur = min(20.0, max(6.0, entry.end_seconds - entry.start_seconds))
                    await asyncio.to_thread(slice_wav, wav_path, rep_wav, rel_rep_start, rel_rep_dur)
                    c_wav, _ = await asyncio.to_thread(
                        download_candidate_audio,
                        cand_hits[0]["url"],
                        cand_dir,
                        f"tl_{entry.title}",
                        use_cache,
                    )
                    vres = await asyncio.to_thread(
                        verify_candidate,
                        rep_wav,
                        c_wav,
                        entry.title,
                        entry.artist,
                        cand_hits[0]["url"],
                    )
                    entry.ncc = vres.best_ncc
                    entry.verdict = vres.verdict.value
                    if vres.verdict in (Verdict.VERIFIED_MASTER, Verdict.VERIFIED_MODIFIED):
                        entry.confidence = "verified"
                        entry.url = cand_hits[0]["url"]
                except Exception:
                    pass

        return source, merged
