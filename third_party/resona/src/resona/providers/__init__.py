"""Multi-engine fingerprint orchestrator with sliding windows, plausibility filters, and speed scan."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable

from resona.audio import generate_speed_variant, slice_wav
from resona.models import MatchCandidate, WindowHit
from resona.providers.acrcloud import ACRCloudProvider
from resona.providers.audd import AudDProvider
from resona.providers.base import FingerprintProvider
from resona.providers.ncm import NeteaseProvider
from resona.providers.shazam import ShazamProvider

ProgressCallback = Callable[[str], None]


def build_providers(engine_names: list[str]) -> list[FingerprintProvider]:
    registry: dict[str, Callable[[], FingerprintProvider]] = {
        "shazam": ShazamProvider,
        "ncm": NeteaseProvider,
        "acrcloud": ACRCloudProvider,
        "audd": AudDProvider,
    }
    providers: list[FingerprintProvider] = []
    for raw in engine_names:
        name = raw.strip().lower()
        if not name:
            continue
        if name not in registry:
            raise ValueError(f"Unknown recognition engine: {name!r}. Supported: {', '.join(registry)}")
        providers.append(registry[name]())
    return providers


def plan_windows(clip_duration: float, engine_name: str) -> list[tuple[float, float]]:
    """Plan overlapping query windows tuned to each engine's optimal fingerprint length."""
    if engine_name == "ncm":
        # NetEase supports 2/3/4/6/9/12/15s; 6s & 9s overlapping windows cover intros well.
        if clip_duration <= 7.0:
            return [(0.0, max(2.0, clip_duration))]
        if clip_duration <= 16.0:
            mid = max(0.0, (clip_duration - 6.0) / 2.0)
            return [(0.0, 6.0), (round(mid, 1), 6.0), (round(max(0.0, clip_duration - 6.0), 1), 6.0)]
        # Sample 5-6 overlapping 6s/9s windows across the clip
        step = max(5.0, (clip_duration - 9.0) / 4.0)
        wins: list[tuple[float, float]] = []
        pos = 0.0
        while pos + 5.5 <= clip_duration and len(wins) < 6:
            dur = 9.0 if (pos + 9.0 <= clip_duration and len(wins) % 2 == 1) else 6.0
            wins.append((round(pos, 1), dur))
            pos += step
        return wins

    if engine_name == "acrcloud":
        # ACRCloud performs best with 10-12s clips; cap at 3 windows to conserve user API quota.
        if clip_duration <= 13.0:
            return [(0.0, clip_duration)]
        step = max(9.0, (clip_duration - 11.0) / 2.0)
        wins = []
        pos = 0.0
        while pos + 8.0 <= clip_duration and len(wins) < 3:
            wins.append((round(pos, 1), min(11.0, round(clip_duration - pos, 1))))
            pos += step
        return wins

    # Shazam / AudD work best with 12-14s overlapping windows
    if clip_duration <= 15.0:
        return [(0.0, clip_duration)]
    step = max(8.0, (clip_duration - 13.0) / 3.0)
    wins = []
    pos = 0.0
    while pos + 10.0 <= clip_duration and len(wins) < 4:
        wins.append((round(pos, 1), min(13.0, round(clip_duration - pos, 1))))
        pos += step
    return wins


def aggregate_and_filter_candidates(
    hits: list[WindowHit],
    video_upload_date: str | None = None,
) -> list[MatchCandidate]:
    """Group WindowHits into unique MatchCandidates and apply strict anti-false-positive filters.

    WHY: Uncatalogued music frequently produces spurious one-off collisions on drum beats or
    sustained chords (often with high |timeskew| or release dates newer than the video).
    """
    upload_year: int | None = None
    if video_upload_date and len(video_upload_date) >= 4 and video_upload_date[:4].isdigit():
        upload_year = int(video_upload_date[:4])

    grouped: dict[str, MatchCandidate] = {}
    for hit in hits:
        key = f"{hit.title.strip().lower()}::{hit.artist.strip().lower()}"
        cand = grouped.get(key)
        if cand is None:
            cand = MatchCandidate(
                title=hit.title,
                artist=hit.artist,
                source=hit.engine,
                album=hit.album,
                release_year=hit.release_year,
                url=hit.url,
                preview_url=hit.preview_url,
                track_id=hit.track_id,
            )
            grouped[key] = cand
        cand.hits.append(hit)
        if not cand.album and hit.album:
            cand.album = hit.album
        if not cand.release_year and hit.release_year:
            cand.release_year = hit.release_year
        if not cand.url and hit.url:
            cand.url = hit.url
        if not cand.preview_url and hit.preview_url:
            cand.preview_url = hit.preview_url

    candidates = list(grouped.values())
    for cand in candidates:
        # 1. Check multi-window linear offset consistency
        consistent = False
        timed_hits = [
            h for h in cand.hits if h.track_offset_seconds is not None and h.speed_factor == 1.0
        ]
        for i in range(len(timed_hits)):
            for j in range(i + 1, len(timed_hits)):
                h1, h2 = timed_hits[i], timed_hits[j]
                win_diff = h2.window_start - h1.window_start
                if abs(win_diff) < 0.8:
                    continue
                off_diff = (h2.track_offset_seconds or 0.0) - (h1.track_offset_seconds or 0.0)
                if abs(off_diff - win_diff) <= 0.75:
                    consistent = True
                    break
            if consistent:
                break
        cand.offset_consistent = consistent

        # 2. Release-year temporal plausibility check
        if upload_year is not None and cand.release_year is not None and cand.release_year > upload_year:
            cand.plausibility_status = "rejected_release_date"
            cand.plausibility_note = (
                f"发行年份({cand.release_year})晚于视频上传年份({upload_year})，判定为假匹配"
            )
            continue

        # 3. High Shazam timeskew warning (true original-speed matches usually have |timeskew| < 0.005)
        skews = [abs(h.timeskew) for h in cand.hits if h.timeskew is not None]
        if skews and min(skews) > 0.008 and not consistent:
            cand.plausibility_status = "high_skew"
            cand.plausibility_note = f"单次命中且时间漂移过大 (|timeskew|={min(skews):.4f})，高度疑似误报"
            continue

        # 4. Multi-engine or multi-window confirmation boosts confidence
        engines_hit = {h.engine for h in cand.hits}
        if len(engines_hit) >= 2 or consistent or len(cand.hits) >= 2:
            cand.plausibility_status = "ok"
            cand.plausibility_note = (
                "多引擎/多窗口时间偏移线性对齐" if (consistent or len(engines_hit) >= 2) else "多窗口重复命中"
            )
        else:
            cand.plausibility_status = "weak_single_hit"
            cand.plausibility_note = "仅单个时间窗命中，需本地波形验真确认"

    # Sort best candidates first
    priority = {"ok": 0, "weak_single_hit": 1, "high_skew": 2, "rejected_release_date": 3}
    candidates.sort(
        key=lambda c: (
            priority.get(c.plausibility_status, 9),
            not c.offset_consistent,
            -len({h.engine for h in c.hits}),
            -len(c.hits),
        )
    )
    return candidates


async def run_fingerprint_scan(
    wav_path: Path,
    clip_duration: float,
    work_dir: Path,
    engine_names: list[str],
    video_upload_date: str | None = None,
    variant: str = "raw",
    speed_scan: bool = False,
    on_progress: ProgressCallback | None = None,
) -> list[MatchCandidate]:
    """Run overlapping multi-engine recognition, plus optional speed-variant fallback scan."""
    providers = build_providers(engine_names)
    slice_dir = work_dir / f"slices_{variant}"
    slice_dir.mkdir(parents=True, exist_ok=True)
    all_hits: list[WindowHit] = []

    async def _run_provider_windows(prov: FingerprintProvider) -> list[WindowHit]:
        wins = plan_windows(clip_duration, prov.name)
        prov_hits: list[WindowHit] = []
        for idx, (w_start, w_dur) in enumerate(wins):
            clip_file = slice_dir / f"{prov.name}_{idx}_{w_start:.1f}_{w_dur:.1f}.wav"
            await asyncio.to_thread(slice_wav, wav_path, clip_file, w_start, w_dur)
            try:
                found = await prov.recognize_clip(
                    clip_file,
                    window_start=w_start,
                    window_duration=w_dur,
                    speed_factor=1.0,
                    speed_mode="original",
                    variant=variant,
                )
                prov_hits.extend(found)
            except Exception as exc:
                if on_progress:
                    on_progress(f"  [{prov.name}] 窗口 {w_start:.0f}-{w_start+w_dur:.0f}s 跳过: {type(exc).__name__}")
            # Gentle spacing to avoid edge rate-limiting
            await asyncio.sleep(0.35 if prov.name == "ncm" else 1.0)
        return prov_hits

    if on_progress:
        on_progress(f"多引擎指纹扫描 ({', '.join(p.name for p in providers)}, 音轨={variant})...")
    results = await asyncio.gather(*(_run_provider_windows(p) for p in providers))
    for batch in results:
        all_hits.extend(batch)

    candidates = aggregate_and_filter_candidates(all_hits, video_upload_date=video_upload_date)
    has_strong = any(c.plausibility_status == "ok" for c in candidates)

    if speed_scan and not has_strong and clip_duration >= 8.0:
        # Pick central musical window (avoiding fade-in/out) for fast speed-variant scan
        seg_start = round(min(max(0.0, clip_duration * 0.25), max(0.0, clip_duration - 12.0)), 1)
        seg_dur = min(12.0, clip_duration - seg_start)
        if on_progress:
            on_progress(f"原速未见高可信命中，对 {seg_start:.0f}-{seg_start+seg_dur:.0f}s 启动变速兜底扫描 (0.90x–1.15x)...")
        speed_dir = work_dir / f"speed_{variant}"
        speed_dir.mkdir(parents=True, exist_ok=True)
        # Prefer NetEase (fast, 0.3s/req) for speed grid, plus Shazam if ncm is absent
        fast_providers = [p for p in providers if p.name == "ncm"] or providers[:1]
        for mode in ("atempo", "asetrate"):
            for factor in (0.90, 0.95, 1.05, 1.10, 1.15):
                sp_wav = speed_dir / f"{mode}_{factor:.2f}.wav"
                await asyncio.to_thread(
                    generate_speed_variant, wav_path, sp_wav, factor, mode, seg_start, seg_dur
                )
                for prov in fast_providers:
                    try:
                        found = await prov.recognize_clip(
                            sp_wav,
                            window_start=seg_start,
                            window_duration=min(6.0 if prov.name == "ncm" else 11.0, seg_dur / factor),
                            speed_factor=factor,
                            speed_mode=mode,
                            variant=variant,
                        )
                        all_hits.extend(found)
                    except Exception:
                        pass
                    await asyncio.sleep(0.25)
        candidates = aggregate_and_filter_candidates(all_hits, video_upload_date=video_upload_date)

    return candidates
