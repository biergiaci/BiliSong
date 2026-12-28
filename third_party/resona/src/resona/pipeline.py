"""End-to-end adaptive BGM identification state machine."""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from pathlib import Path
from typing import Any, Callable

from resona import __version__
from resona.audio import (
    create_hpss_harmonic,
    create_side_channel_karaoke,
    demucs_available,
    generate_speed_variant,
    inspect_audio_health,
    separate_no_vocals,
    slice_wav,
)
from resona.cache import put_cached_file
from resona.clues.bilibili import mine_bilibili_clues
from resona.clues.youtube import mine_youtube_clues
from resona.config import default_active_engines, get_local_library_dirs
from resona.library import search_local_library
from resona.media import (
    download_candidate_audio,
    ensure_playable_track,
    ingest_media,
    search_bilibili_candidates,
    search_youtube_candidates,
    transcode_to_stereo_mp3,
)
from resona.models import (
    ClipInfo,
    ClueItem,
    IdentificationReport,
    MatchCandidate,
    SourceInfo,
    Verdict,
    VerificationResult,
    WindowHit,
)
from resona.providers import aggregate_and_filter_candidates, build_providers, plan_windows
from resona.providers.base import FingerprintProvider
from resona.verify import verify_candidate

ProgressCallback = Callable[[str], None]
ClipReadyCallback = Callable[[SourceInfo, ClipInfo, Path], None]
SourceEventCallback = Callable[[dict[str, Any]], None]


def _is_verified_winner(v: VerificationResult) -> bool:
    return v.verdict in (Verdict.VERIFIED_MASTER, Verdict.VERIFIED_MODIFIED)


async def _search_multi_source_candidates(query: str, yt_limit: int = 3, bili_limit: int = 2) -> list[dict]:
    """Three-tier candidate lookup: YouTube first, then Bilibili fallback for domestic/Chinese OSTs."""
    hits = await asyncio.to_thread(search_youtube_candidates, query, yt_limit)
    if len(hits) < 2:
        bili_hits = await asyncio.to_thread(search_bilibili_candidates, query, bili_limit)
        hits.extend(bili_hits)
    return hits


async def _verify_fingerprint_candidates(
    query_wav: Path,
    candidates: list[MatchCandidate],
    cand_dir: Path,
    max_verify: int = 3,
    use_cache: bool = True,
    on_progress: ProgressCallback | None = None,
    keep_original: bool = False,
    audio_sources: dict[int, tuple[str | None, str]] | None = None,
    slug_prefix: str = "",
    stop_event: asyncio.Event | None = None,
    on_candidate_verifying: Callable[[MatchCandidate], None] | None = None,
) -> list[VerificationResult]:
    """Locally verify top plausible fingerprint candidates against downloaded preview/official audio."""
    verifications: list[VerificationResult] = []
    # Skip temporally impossible matches (released after video upload date)
    to_check = [c for c in candidates if c.plausibility_status != "rejected_release_date"][:max_verify]

    for idx, cand in enumerate(to_check):
        if stop_event is not None and stop_event.is_set():
            return verifications
        if on_candidate_verifying is not None:
            on_candidate_verifying(cand)
        urls_to_try: list[tuple[str, str | None]] = []
        if cand.preview_url:
            urls_to_try.append((cand.preview_url, cand.url or cand.preview_url))
        # Direct YouTube/Bilibili URL from provider metadata (e.g. ACRCloud external_metadata.youtube.vid)
        if cand.url and any(dom in cand.url.lower() for dom in ("youtube.com/watch", "youtu.be/", "bilibili.com/video/")):
            if all(u[0] != cand.url for u in urls_to_try):
                urls_to_try.append((cand.url, cand.url))
        if not urls_to_try:
            search_q = f"{cand.title} {cand.artist}".strip()
            if on_progress:
                on_progress(f"  多源搜索候选原曲用于波形验真: {search_q}")
            found = await _search_multi_source_candidates(search_q, yt_limit=2, bili_limit=2)
            for item in found[:2]:
                urls_to_try.append((item["url"], item["url"]))

        # WHY: Include slug_prefix & src_idx so concurrent racing engines and secondary URLs
        # never collide on the same cached `<slug>.wav` inside cand_dir.
        for src_idx, (audio_url, display_url) in enumerate(urls_to_try):
            if stop_event is not None and stop_event.is_set():
                return verifications
            try:
                if on_progress:
                    on_progress(f"  下载并波形验真候选 [{idx+1}/{len(to_check)}]: {cand.title} - {cand.artist}")
                cand_wav, meta = await asyncio.to_thread(
                    download_candidate_audio,
                    audio_url,
                    cand_dir,
                    f"{slug_prefix}fp_{idx}_{src_idx}_{cand.title}",
                    use_cache,
                    keep_original,
                )
                if stop_event is not None and stop_event.is_set():
                    return verifications
                res = await asyncio.to_thread(
                    verify_candidate,
                    query_wav,
                    cand_wav,
                    cand.title,
                    cand.artist,
                    display_url or meta.get("url"),
                )
                if audio_sources is not None:
                    audio_sources[id(res)] = (meta.get("raw_audio_path"), audio_url)
                verifications.append(res)
                if _is_verified_winner(res):
                    return verifications
                # If preview didn't verify, try next source (e.g. YouTube/Bilibili full track)
            except Exception as exc:
                if on_progress:
                    on_progress(f"  候选验真下载失败 ({cand.title}): {type(exc).__name__}")
    return verifications


async def run_pipeline(
    target: str,
    *,
    start: float | None = None,
    end: float | None = None,
    duration: float | None = None,
    auto_intro: bool = False,
    engines: list[str] | None = None,
    speed_scan: bool = True,
    use_hpss_fallback: bool = True,
    use_side_fallback: bool = True,
    force_side: bool = False,
    use_demucs: bool = False,
    mine_clues: bool = True,
    auto_search_clues: bool = True,
    max_clue_candidates: int = 5,
    use_cache: bool = True,
    export_clip: Path | None = None,
    export_track: Path | None = None,
    library_dirs: list[str] | None = None,
    offline: bool = False,
    library_db_path: Path | None = None,
    work_dir: Path | None = None,
    on_progress: ProgressCallback | None = None,
    on_clip_ready: ClipReadyCallback | None = None,
    on_source_event: SourceEventCallback | None = None,
) -> IdentificationReport:
    """Execute the full waveform-verified BGM identification pipeline.

    All enabled sources (each local library folder, each cloud fingerprint engine, and
    community/official clues) race concurrently and emit structured live events; the first
    source whose candidate passes local waveform verification wins immediately and cancels
    remaining in-flight sources.
    """
    active_engines = list(engines) if engines is not None else default_active_engines()
    effective_library_dirs = list(library_dirs) if library_dirs is not None else get_local_library_dirs()
    notes: list[str] = []

    source_terminal_states: dict[str, str] = {}
    source_meta: dict[str, tuple[str, str]] = {}

    def _emit_source(
        source_id: str,
        kind: str,
        label: str,
        state: str,
        *,
        detail: str = "",
        title: str | None = None,
        artist: str | None = None,
        match_pct: int | None = None,
        match_start: float | None = None,
        verdict: str | None = None,
    ) -> None:
        source_meta[source_id] = (kind, label)
        if state in ("hit", "miss", "skipped", "error"):
            source_terminal_states[source_id] = state
        if on_source_event is None:
            return
        payload: dict[str, Any] = {
            "source_id": source_id,
            "kind": kind,
            "label": label,
            "state": state,
        }
        if detail:
            payload["detail"] = detail
        if title:
            payload["title"] = title
        if artist:
            payload["artist"] = artist
        if match_pct is not None:
            payload["match_pct"] = match_pct
        if match_start is not None:
            payload["match_start"] = match_start
        if verdict:
            payload["verdict"] = verdict
        on_source_event(payload)

    temp_ctx = None
    if work_dir is None:
        temp_ctx = tempfile.TemporaryDirectory(prefix="resona_")
        active_work_dir = Path(temp_ctx.name)
    else:
        active_work_dir = work_dir.expanduser().resolve()
        active_work_dir.mkdir(parents=True, exist_ok=True)

    try:
        # Stage 1: Ingest & clip
        if on_progress:
            on_progress("步骤 1/4 · 提取音频并定位音乐片段...")
        source, clip = await asyncio.to_thread(
            ingest_media,
            target,
            active_work_dir,
            start=start,
            end=end,
            duration=duration,
            auto_intro=auto_intro,
            use_cache=use_cache,
        )
        query_wav = Path(clip.raw_wav)

        health = await asyncio.to_thread(inspect_audio_health, query_wav)
        clip.rms_db = health["rms_db"]
        clip.speech_energy_ratio = health["speech_energy_ratio"]

        if clip.used_url_timestamp:
            notes.append(
                f"从链接时间戳 ?t= 自动定位区间: {clip.start_seconds:.2f}s–{clip.end_seconds:.2f}s。"
            )
        elif clip.auto_intro_detected:
            notes.append(
                f"自动静音检测定位片头区间: {clip.start_seconds:.2f}s–{clip.end_seconds:.2f}s (时长 {clip.duration_seconds:.2f}s)。"
            )

        exported_path: str | None = None
        if export_clip is not None:
            dest = export_clip.expanduser().resolve()
            dest.parent.mkdir(parents=True, exist_ok=True)
            src_export = Path(clip.raw_wav) if dest.suffix.lower() == ".wav" else Path(clip.listening_mp3)
            shutil.copy2(src_export, dest)
            exported_path = str(dest)
            if on_clip_ready is not None:
                on_clip_ready(source, clip, dest)

        # Optional vocal isolation before primary fingerprint pass
        active_query_for_fp = query_wav
        fp_variant = "raw"
        if use_demucs:
            if demucs_available():
                if on_progress:
                    on_progress("  启用 Demucs 本地去人声分离背景音乐...")
                no_voc = await asyncio.to_thread(separate_no_vocals, query_wav, active_work_dir)
                clip.no_vocals_wav = str(no_voc)
                active_query_for_fp = no_voc
                fp_variant = "no_vocals"
            else:
                notes.append('未安装可选扩展 demucs（如需去人声请运行: pip install "resona[speech]"），自动继续其他路径。')
        elif force_side:
            side_wav = active_work_dir / "music_side_channel.wav"
            side_res = await asyncio.to_thread(create_side_channel_karaoke, query_wav, side_wav)
            if side_res is not None:
                clip.side_wav = str(side_res)
                active_query_for_fp = side_res
                fp_variant = "side"
            else:
                notes.append("音频为单声道或左右声道完全一致，跳过中置人声相消。")

        cand_dir = active_work_dir / "candidates"
        cand_dir.mkdir(parents=True, exist_ok=True)
        verifications: list[VerificationResult] = []
        fp_candidates: list[MatchCandidate] = []
        clues: list[ClueItem] = []
        suggested_queries: list[str] = []
        winner: VerificationResult | None = None
        winner_source: str | None = None
        keep_orig = export_track is not None
        audio_sources: dict[int, tuple[str | None, str]] = {}

        stop_event = asyncio.Event()
        side_lock = asyncio.Lock()
        side_computed = False
        side_wav_cached: Path | None = None
        hpss_lock = asyncio.Lock()
        hpss_computed = False
        hpss_wav_cached: Path | None = None

        def _claim_winner(source_id: str, kind: str, label: str, vres: VerificationResult) -> bool:
            nonlocal winner, winner_source
            if winner is not None or not _is_verified_winner(vres):
                return False
            winner = vres
            winner_source = source_id
            stop_event.set()
            pct = min(100, max(0, round(abs(vres.best_ncc) * 100)))
            _emit_source(
                source_id,
                kind,
                label,
                "hit",
                title=vres.candidate_title,
                artist=vres.candidate_artist,
                match_pct=pct,
                match_start=round(vres.best_start_seconds, 2),
                verdict=vres.verdict.value,
            )
            if on_progress:
                on_progress(f"✓ [{label}] 波形验真命中: {vres.candidate_title} - {vres.candidate_artist} ({pct}%)")
            return True

        async def _get_side_wav() -> Path | None:
            nonlocal side_computed, side_wav_cached
            async with side_lock:
                if not side_computed:
                    side_computed = True
                    out = active_work_dir / "music_side_channel.wav"
                    side_wav_cached = await asyncio.to_thread(create_side_channel_karaoke, query_wav, out)
                    if side_wav_cached is not None:
                        clip.side_wav = str(side_wav_cached)
                return side_wav_cached

        async def _get_hpss_wav() -> Path | None:
            nonlocal hpss_computed, hpss_wav_cached
            async with hpss_lock:
                if not hpss_computed:
                    hpss_computed = True
                    out = active_work_dir / "music_harmonic_hpss.wav"
                    await asyncio.to_thread(create_hpss_harmonic, query_wav, out)
                    if out.is_file():
                        hpss_wav_cached = out
                        clip.hpss_wav = str(out)
                return hpss_wav_cached

        def _append_fp_candidates(cands: list[MatchCandidate]) -> None:
            existing = {c.key for c in fp_candidates}
            for c in cands:
                if c.key not in existing:
                    fp_candidates.append(c)
                    existing.add(c.key)

        async def _race_local_folder(folder_path: str) -> None:
            resolved_dir = str(Path(folder_path).expanduser().resolve())
            sid = f"local:{resolved_dir}"
            label = Path(resolved_dir).name or resolved_dir
            _emit_source(sid, "local", label, "searching")
            try:
                loc_winner, loc_verifications, _ = await asyncio.to_thread(
                    search_local_library,
                    query_wav,
                    [resolved_dir],
                    top_k=3,
                    db_path=library_db_path,
                    auto_index=True,
                    on_progress=on_progress,
                    on_verifying=lambda item: (
                        not stop_event.is_set()
                        and _emit_source(
                            sid,
                            "local",
                            label,
                            "verifying",
                            title=item.get("title"),
                            artist=item.get("artist"),
                        )
                    ),
                )
                if stop_event.is_set():
                    return
                for lv in loc_verifications:
                    if lv.candidate_url:
                        audio_sources[id(lv)] = (lv.candidate_url, lv.candidate_url)
                    verifications.append(lv)
                if loc_winner is not None and _claim_winner(sid, "local", label, loc_winner):
                    notes.append(f"已在本地私有曲库「{label}」完成离线波形验真命中。")
                    return
                if not stop_event.is_set():
                    _emit_source(sid, "local", label, "miss")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not stop_event.is_set():
                    _emit_source(sid, "local", label, "error", detail=type(exc).__name__)

        speed_engine_name = "ncm" if "ncm" in active_engines else (active_engines[0] if active_engines else "")

        async def _race_engine(prov: FingerprintProvider) -> None:
            sid = prov.name
            label = prov.name
            _emit_source(sid, "engine", label, "searching")
            verified_keys: set[str] = set()
            all_prov_hits: list[WindowHit] = []
            pass_counter = 0

            async def _verify_new_hits(
                hits_so_far: list[WindowHit],
                verify_wav: Path,
                max_v: int = 2,
            ) -> bool:
                nonlocal pass_counter
                cands = aggregate_and_filter_candidates(hits_so_far, video_upload_date=source.upload_date)
                _append_fp_candidates(cands)
                fresh = [
                    c
                    for c in cands
                    if c.key not in verified_keys and c.plausibility_status != "rejected_release_date"
                ]
                if not fresh or stop_event.is_set():
                    return False
                to_try = fresh[:max_v]
                for c in to_try:
                    verified_keys.add(c.key)
                pass_counter += 1
                more_v = await _verify_fingerprint_candidates(
                    verify_wav,
                    to_try,
                    cand_dir,
                    max_verify=len(to_try),
                    use_cache=use_cache,
                    on_progress=on_progress,
                    keep_original=keep_orig,
                    audio_sources=audio_sources,
                    slug_prefix=f"{sid}_r{pass_counter}_",
                    stop_event=stop_event,
                    on_candidate_verifying=lambda c: _emit_source(
                        sid,
                        "engine",
                        label,
                        "verifying",
                        title=c.title,
                        artist=c.artist,
                    ),
                )
                verifications.extend(more_v)
                for vres in more_v:
                    if _claim_winner(sid, "engine", label, vres):
                        return True
                # If verification failed, return to searching while trying remaining windows/fallbacks
                if not stop_event.is_set():
                    _emit_source(sid, "engine", label, "searching")
                return False

            async def _scan_windows(
                scan_wav: Path,
                variant_name: str,
                verify_wav: Path,
                early_check: bool = True,
            ) -> bool:
                slice_dir = active_work_dir / f"slices_{sid}_{variant_name}"
                slice_dir.mkdir(parents=True, exist_ok=True)
                wins = plan_windows(clip.duration_seconds, prov.name)
                local_hits: list[WindowHit] = []
                for idx, (w_start, w_dur) in enumerate(wins):
                    if stop_event.is_set():
                        return False
                    clip_file = slice_dir / f"{sid}_{idx}_{w_start:.1f}_{w_dur:.1f}.wav"
                    await asyncio.to_thread(slice_wav, scan_wav, clip_file, w_start, w_dur)
                    if stop_event.is_set():
                        return False
                    try:
                        found = await prov.recognize_clip(
                            clip_file,
                            window_start=w_start,
                            window_duration=w_dur,
                            speed_factor=1.0,
                            speed_mode="original",
                            variant=variant_name,
                        )
                        if found:
                            local_hits.extend(found)
                            all_prov_hits.extend(found)
                            if early_check and await _verify_new_hits(local_hits, verify_wav, max_v=1):
                                return True
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        if on_progress and not stop_event.is_set():
                            on_progress(
                                f"  [{sid}] 窗口 {w_start:.0f}-{w_start+w_dur:.0f}s 跳过: {type(exc).__name__}"
                            )
                    if idx + 1 < len(wins) and not stop_event.is_set():
                        await asyncio.sleep(0.35 if prov.name == "ncm" else 0.85)
                if local_hits and not stop_event.is_set():
                    return await _verify_new_hits(local_hits, verify_wav, max_v=2)
                return False

            try:
                # Pass 1: Primary audio windows with fast early-window waveform verification
                if await _scan_windows(active_query_for_fp, fp_variant, query_wav, early_check=True):
                    return

                # Pass 2: Speed-variant scan (0.90x-1.15x) for sped-up / pitched edits
                if (
                    speed_scan
                    and prov.name == speed_engine_name
                    and clip.duration_seconds >= 8.0
                    and not stop_event.is_set()
                ):
                    seg_start = round(min(max(0.0, clip.duration_seconds * 0.25), max(0.0, clip.duration_seconds - 12.0)), 1)
                    seg_dur = min(12.0, clip.duration_seconds - seg_start)
                    speed_dir = active_work_dir / f"speed_{sid}_{fp_variant}"
                    speed_dir.mkdir(parents=True, exist_ok=True)
                    speed_hits: list[WindowHit] = []
                    for mode in ("atempo", "asetrate"):
                        for factor in (0.90, 0.95, 1.05, 1.10, 1.15):
                            if stop_event.is_set():
                                return
                            sp_wav = speed_dir / f"{mode}_{factor:.2f}.wav"
                            await asyncio.to_thread(
                                generate_speed_variant,
                                active_query_for_fp,
                                sp_wav,
                                factor,
                                mode,
                                seg_start,
                                seg_dur,
                            )
                            try:
                                found = await prov.recognize_clip(
                                    sp_wav,
                                    window_start=seg_start,
                                    window_duration=min(6.0 if prov.name == "ncm" else 11.0, seg_dur / factor),
                                    speed_factor=factor,
                                    speed_mode=mode,
                                    variant=fp_variant,
                                )
                                if found:
                                    speed_hits.extend(found)
                                    all_prov_hits.extend(found)
                                    if await _verify_new_hits(speed_hits, query_wav, max_v=1):
                                        return
                            except asyncio.CancelledError:
                                raise
                            except Exception:
                                pass
                            if not stop_event.is_set():
                                await asyncio.sleep(0.25 if prov.name == "ncm" else 0.7)

                # Pass 3: Zero-dependency L-R center vocal cancellation fallback when commentary is heavy
                if (
                    use_side_fallback
                    and fp_variant == "raw"
                    and clip.channels >= 2
                    and (clip.speech_energy_ratio or 0.0) >= 0.45
                    and not stop_event.is_set()
                ):
                    side_wav = await _get_side_wav()
                    if side_wav is not None and not stop_event.is_set():
                        if await _scan_windows(side_wav, "side", side_wav, early_check=True):
                            return

                # Pass 4: HPSS harmonic denoising fallback
                if use_hpss_fallback and fp_variant == "raw" and not stop_event.is_set():
                    hpss_wav = await _get_hpss_wav()
                    if hpss_wav is not None and not stop_event.is_set():
                        if await _scan_windows(hpss_wav, "hpss", query_wav, early_check=True):
                            return

                if not stop_event.is_set():
                    _emit_source(sid, "engine", label, "miss")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not stop_event.is_set():
                    _emit_source(sid, "engine", label, "error", detail=type(exc).__name__)

        async def _race_clues() -> None:
            sid = "clues"
            label = "clues"
            if source.kind not in ("youtube", "bilibili"):
                _emit_source(sid, "clues", label, "skipped", detail="url_only")
                return
            _emit_source(sid, "clues", label, "searching")
            try:
                local_queries: list[str] = []
                if source.kind == "youtube" and source.raw_music_meta:
                    yt_clues, yt_queries = mine_youtube_clues(source, source.raw_music_meta)
                    clues.extend(yt_clues)
                    for q in yt_queries:
                        if q not in suggested_queries:
                            suggested_queries.append(q)
                        if q not in local_queries:
                            local_queries.append(q)
                elif source.kind == "bilibili" and (source.resolved_url or source.source_id):
                    bili_clues, bgm_tags, bili_queries = await asyncio.to_thread(
                        mine_bilibili_clues,
                        source.resolved_url or source.source_id or "",
                        65.0,
                        True,
                        5,
                        True,
                        on_progress,
                    )
                    if stop_event.is_set():
                        return
                    clues.extend(bili_clues)
                    for q in bili_queries:
                        if q not in suggested_queries:
                            suggested_queries.append(q)
                        if q not in local_queries:
                            local_queries.append(q)
                    if bgm_tags:
                        source.bgm_tags = bgm_tags

                if auto_search_clues and local_queries and not stop_event.is_set():
                    seen_ids: set[str] = set()
                    checked_count = 0
                    limit_cands = 2 if source.kind == "youtube" else max_clue_candidates
                    for q in local_queries[:4]:
                        if stop_event.is_set() or checked_count >= limit_cands:
                            break
                        _emit_source(sid, "clues", label, "verifying", title=q)
                        entries = await _search_multi_source_candidates(
                            q,
                            yt_limit=2 if source.kind == "youtube" else 4,
                            bili_limit=0 if source.kind == "youtube" else 2,
                        )
                        for entry in entries:
                            if stop_event.is_set() or checked_count >= limit_cands:
                                break
                            eid = entry["id"]
                            if eid in seen_ids:
                                continue
                            seen_ids.add(eid)
                            checked_count += 1
                            _emit_source(
                                sid,
                                "clues",
                                label,
                                "verifying",
                                title=entry.get("title"),
                                artist=entry.get("uploader"),
                            )
                            if on_progress:
                                on_progress(f"  拉取并验真线索候选 [{checked_count}/{limit_cands}]: {entry['title']}")
                            try:
                                cand_wav, c_meta = await asyncio.to_thread(
                                    download_candidate_audio,
                                    entry["url"],
                                    cand_dir,
                                    f"clue_{eid}",
                                    use_cache,
                                    keep_orig,
                                )
                                if stop_event.is_set():
                                    return
                                res = await asyncio.to_thread(
                                    verify_candidate,
                                    query_wav,
                                    cand_wav,
                                    entry["title"],
                                    entry.get("uploader") or "",
                                    entry["url"],
                                )
                                audio_sources[id(res)] = (c_meta.get("raw_audio_path"), entry["url"])
                                verifications.append(res)
                                if _claim_winner(sid, "clues", label, res):
                                    return
                            except asyncio.CancelledError:
                                raise
                            except Exception as exc:
                                if on_progress and not stop_event.is_set():
                                    on_progress(f"  线索候选验真失败 ({entry['title'][:30]}): {type(exc).__name__}")

                if not stop_event.is_set():
                    _emit_source(
                        sid,
                        "clues",
                        label,
                        "miss",
                        detail="clues_found" if (clues or suggested_queries) else "",
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not stop_event.is_set():
                    _emit_source(sid, "clues", label, "error", detail=type(exc).__name__)

        # Build concurrent source racer tasks (local folders + cloud engines + community clues)
        racer_tasks: list[asyncio.Task[None]] = []
        active_source_ids: list[str] = []

        if effective_library_dirs:
            for d in effective_library_dirs:
                resolved_d = str(Path(d).expanduser().resolve())
                sid = f"local:{resolved_d}"
                source_meta[sid] = ("local", Path(resolved_d).name or resolved_d)
                active_source_ids.append(sid)
                racer_tasks.append(asyncio.create_task(_race_local_folder(resolved_d)))
        elif offline:
            notes.append("已开启纯离线模式 (--offline)，但尚未配置本地私有曲库目录。请先运行 resona library add <目录>。")

        if not offline:
            for prov in build_providers(active_engines):
                avail, reason = prov.is_available()
                if not avail:
                    _emit_source(prov.name, "engine", prov.name, "skipped", detail=reason)
                    continue
                source_meta[prov.name] = ("engine", prov.name)
                active_source_ids.append(prov.name)
                racer_tasks.append(asyncio.create_task(_race_engine(prov)))

            if mine_clues:
                if source.kind in ("youtube", "bilibili"):
                    source_meta["clues"] = ("clues", "clues")
                    active_source_ids.append("clues")
                    racer_tasks.append(asyncio.create_task(_race_clues()))
                else:
                    _emit_source("clues", "clues", "clues", "skipped", detail="url_only")

        if racer_tasks:
            if on_progress:
                on_progress(f"步骤 2/4 · {len(racer_tasks)} 个音库源并行识曲与波形验真竞速中...")
            stop_waiter = asyncio.create_task(stop_event.wait())
            all_done = asyncio.gather(*racer_tasks, return_exceptions=True)
            try:
                await asyncio.wait({stop_waiter, all_done}, return_when=asyncio.FIRST_COMPLETED)
                if stop_event.is_set():
                    # First-Verified-Win: cancel remaining in-flight sources immediately
                    for t in racer_tasks:
                        if not t.done():
                            t.cancel()
                    for sid in active_source_ids:
                        if sid not in source_terminal_states:
                            k, lbl = source_meta.get(sid, ("engine", sid))
                            _emit_source(sid, k, lbl, "skipped", detail="other_won")
                    await asyncio.gather(*racer_tasks, return_exceptions=True)
                else:
                    stop_waiter.cancel()
                    try:
                        await stop_waiter
                    except asyncio.CancelledError:
                        pass
            finally:
                if not stop_waiter.done():
                    stop_waiter.cancel()
                for t in racer_tasks:
                    if not t.done():
                        t.cancel()
                await asyncio.gather(*racer_tasks, return_exceptions=True)

        # Pick best non-master match (e.g. MELODY_MATCH) if no exact master found
        if winner is None:
            melody = next((v for v in verifications if v.verdict == Verdict.MELODY_MATCH), None)
            if melody is not None:
                winner = melody

        # Export high-quality stereo MP3 of the verified original track for instant in-app playback
        if export_track is not None and winner is not None:
            try:
                raw_path_str, src_audio_url = audio_sources.get(id(winner), (None, winner.candidate_url or ""))
                if raw_path_str and Path(raw_path_str).is_file():
                    await asyncio.to_thread(transcode_to_stereo_mp3, Path(raw_path_str), export_track)
                    if use_cache and src_audio_url:
                        try:
                            put_cached_file("tracks_mp3", src_audio_url, export_track, suffix=".mp3")
                        except Exception:
                            pass
                elif src_audio_url:
                    await asyncio.to_thread(ensure_playable_track, src_audio_url, export_track, use_cache)
            except Exception:
                # Optional playback export must never fail an already-verified identification
                pass

        if winner is not None:
            final_verdict = winner.verdict
        elif clues or suggested_queries:
            final_verdict = Verdict.CLUES_FOUND
        else:
            final_verdict = Verdict.UNIDENTIFIED

        return IdentificationReport(
            version=__version__,
            verdict=final_verdict,
            source=source,
            clip=clip,
            winner=winner,
            verifications=verifications,
            fingerprint_candidates=fp_candidates,
            clues=clues[:15],
            suggested_queries=suggested_queries[:8],
            notes=notes,
            exported_clip=exported_path,
            winner_source=winner_source,
        )
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()
