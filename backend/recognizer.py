"""对 Resona 识别引擎的薄封装：进程内调用，进度直接回传。"""
from __future__ import annotations

import asyncio
import dataclasses
import math
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Callable


# ---------------------------------------------------------------------------
# 音频抽样覆盖计划（纯函数，可单测）
# ---------------------------------------------------------------------------
# 2026-12-28 实测 BV1sWDeBaEkH（14784 秒 R&B 合集，DASH 音频约 383MB）：
#   - 整段音频下载约 94 秒（约 0.0064 秒/视频秒）；
#   - 单段 ffmpeg 解码 0.09–0.24 秒、指纹编码 0.05–0.09 秒、
#     网易云指纹请求 0.41–0.57 秒，加全局约 1 秒节流约 1.5–1.8 秒/段。
# 预算常量在实测值上留出约 35% 余量，用于在长视频上自动限制段数。
# 音频阶段硬上限 AUDIO_PHASE_TIMEOUT_SECONDS=390s 包含：
#   - 扫描器时间预算 390-15=375s（15s 安全余量用于已开始的单段超时/收尾）；
#   - 其中再为多平台候选匹配预留 AUDIO_SCAN_MATCH_RESERVE_SECONDS=45s。
# 任务总超时 JOB_TIMEOUT_SECONDS=480s，扫描结束后仍有约 90s 余量，避免任务被外层硬截断。
AUDIO_SCAN_SEGMENTS: dict[str, int] = {"quick": 6, "standard": 12, "full": 18}
# 长视频（>900 秒）不再稀疏抽样：旧版 180/120/90 秒目标间隔在 20 多分钟的
# 盘点/合集视频里只取 9~18 段，实测 BV1j7k1z2EJC（1433 秒）只命中 6 首。
# 新目标是每 36/24/12 秒取一个 12 秒窗口（quick/standard/full），full 覆盖全片；
# 实际段数仍受音频阶段预算与 200 段硬上限约束。
AUDIO_LONG_TARGET_INTERVALS: dict[str, float] = {
    "quick": 36.0,
    "standard": 24.0,
    "full": 12.0,
}
# 不同扫描强度允许使用长视频音频阶段预算的比例，避免 4 小时视频三档都顶到上限。
AUDIO_LONG_SCAN_BUDGET_WEIGHTS: dict[str, float] = {
    "quick": 0.6,
    "standard": 0.8,
    "full": 1.0,
}
AUDIO_COVERAGE_LONG_DURATION_SECONDS = 900.0
AUDIO_COVERAGE_MAX_SEGMENTS = 200
AUDIO_COVERAGE_WINDOW_SECONDS = 12.0
AUDIO_FINGERPRINT_WINDOW_SECONDS = 12.0
AUDIO_COVERAGE_TAIL_SECONDS = 12.0
AUDIO_PHASE_TIMEOUT_SECONDS = 390.0
AUDIO_SCAN_SAFETY_MARGIN_SECONDS = 15.0
AUDIO_SCAN_MATCH_RESERVE_SECONDS = 45.0
# 单段耗时（含解码、指纹编码、网易云请求）实测约 1.0~1.6 秒，并含约 1 秒
# 的全局请求节流间隔，这里按 1.8 秒做保守预算。
AUDIO_SEGMENT_BUDGET_SECONDS = 1.8
AUDIO_DOWNLOAD_SECONDS_PER_MEDIA_SECOND = 0.0085
AUDIO_MIN_DOWNLOAD_BUDGET_SECONDS = 10.0


def estimate_audio_scan_seconds(duration_seconds: float, segment_count: int) -> float:
    """按实测基准保守估算“下载音频 + 分段扫描”耗时（秒）。"""
    duration = max(0.0, float(duration_seconds or 0.0))
    download = max(
        AUDIO_MIN_DOWNLOAD_BUDGET_SECONDS,
        duration * AUDIO_DOWNLOAD_SECONDS_PER_MEDIA_SECOND,
    )
    return download + max(0, int(segment_count)) * AUDIO_SEGMENT_BUDGET_SECONDS


def _coverage_windows(
    duration: float,
    step_seconds: float,
    window_seconds: float,
    max_segments: int,
) -> list[tuple[float, float]]:
    """与 mobile_recognizer._plan_segments / resona.plan_tracklist_segments 对齐的窗口规划。"""
    if duration <= 2.0:
        return []
    windows: list[tuple[float, float]] = []
    cur = 0.0
    while cur + 4.0 < duration and len(windows) < max(1, max_segments):
        seg_end = min(duration, cur + window_seconds)
        if seg_end - cur >= 3.5:
            windows.append((round(cur, 2), round(seg_end, 2)))
        cur += step_seconds
    return windows


def _affordable_long_segments(duration: float, scan_key: str = "full") -> int:
    download = max(
        AUDIO_MIN_DOWNLOAD_BUDGET_SECONDS,
        duration * AUDIO_DOWNLOAD_SECONDS_PER_MEDIA_SECOND,
    )
    available = max(
        0.0,
        AUDIO_PHASE_TIMEOUT_SECONDS
        - AUDIO_SCAN_SAFETY_MARGIN_SECONDS
        - AUDIO_SCAN_MATCH_RESERVE_SECONDS
        - download,
    )
    weight = AUDIO_LONG_SCAN_BUDGET_WEIGHTS.get(scan_key, 1.0)
    return max(1, int(available * weight / AUDIO_SEGMENT_BUDGET_SECONDS + 1e-9))


def plan_audio_coverage(
    duration_seconds: float,
    scan: str = "quick",
    strategy: str = "auto",
    requested_max_segments: int | None = None,
) -> dict[str, Any]:
    """自适应规划全片音频抽样。

    短/中视频（duration <= 900 秒）保持原有 quick/standard/full = 6/12/18 上限与
    ``max(35, (duration-12)/(total-1))`` 步长，不改变既有体验。
    长视频（>900 秒，且非 single 策略）按 scan 目标间隔（quick=36s、
    standard=24s、full=12s）提高段数，并受 ``AUDIO_COVERAGE_MAX_SEGMENTS``
    与音频阶段耗时预算双重上限约束；4 小时视频分别约为 68 / 90 / 113 段。
    长视频不再保留短/中视频的 35 秒步长下限，full 在常见 20~40 分钟视频上
    可以每 12 秒连续取窗覆盖全片。

    ``requested_max_segments`` 是显式传入的段数上限（API 的 max_segments）：
    短/中视频沿用 1..18 clamp；长视频允许放宽到预算允许的段数（最多 200）。
    返回的 ``segments`` 已按实际扫描器窗口算法展开，首窗口从 0 开始，
    窗口终点不会超过视频总时长。
    """
    duration = max(0.0, float(duration_seconds or 0.0))
    scan_key = str(scan or "quick").strip().lower()
    if scan_key not in AUDIO_SCAN_SEGMENTS:
        # 与历史 app 行为一致：未识别的 scan 走 standard/12 段。
        scan_key = "standard"
    strategy_key = str(strategy or "auto").strip().lower()
    if strategy_key not in ("auto", "single", "tracklist"):
        strategy_key = "auto"

    requested: int | None
    try:
        requested = int(requested_max_segments) if requested_max_segments is not None else None
    except (TypeError, ValueError):
        requested = None
    if requested is not None and requested <= 0:
        requested = None

    window = AUDIO_COVERAGE_WINDOW_SECONDS
    span = max(0.0, duration - AUDIO_COVERAGE_TAIL_SECONDS)
    base_segments = AUDIO_SCAN_SEGMENTS[scan_key]

    if strategy_key == "single":
        max_segments = 1
        step = 0.0
        is_long = False
        segments = _coverage_windows(duration, 35.0, window, 1)
    else:
        is_long = duration > AUDIO_COVERAGE_LONG_DURATION_SECONDS
        if not is_long:
            if requested is not None:
                max_segments = max(1, min(requested, 18))
            else:
                max_segments = base_segments
        else:
            safe_cap = max(
                1,
                min(
                    AUDIO_COVERAGE_MAX_SEGMENTS,
                    _affordable_long_segments(duration, scan_key),
                ),
            )
            if requested is not None:
                max_segments = max(1, min(requested, safe_cap))
            else:
                interval = AUDIO_LONG_TARGET_INTERVALS[scan_key]
                target_count = int(math.ceil(span / interval)) + 1 if span > 0 else 1
                # 刚过 900 秒时目标间隔推出的段数可能少于短/中视频的 6/12/18，
                # 取 max 保证长视频密度不会反而下降。
                max_segments = max(base_segments, target_count)
                max_segments = max(1, min(max_segments, safe_cap))
        if max_segments > 1 and duration > AUDIO_COVERAGE_TAIL_SECONDS:
            raw_step = span / (max_segments - 1)
            # 短/中视频保持旧步长下限；长视频去掉 35 秒下限才能真正加密覆盖。
            step = raw_step if is_long else max(35.0, raw_step)
        else:
            step = 35.0
        segments = _coverage_windows(duration, step, window, max_segments)

    return {
        "scan": scan_key,
        "strategy": strategy_key,
        "duration_seconds": duration,
        "is_long": is_long,
        "max_segments": max_segments,
        "segment_count": len(segments),
        "step_seconds": round(float(step), 6),
        "window_seconds": window,
        "fingerprint_window_seconds": AUDIO_FINGERPRINT_WINDOW_SECONDS,
        "segments": segments,
        "estimated_seconds": round(estimate_audio_scan_seconds(duration, len(segments)), 3),
    }


def _mobile_mode() -> bool:
    """Android 独立版不加载 librosa/scipy，走纯 numpy + MediaCodec 路径。"""
    return os.environ.get("BILISONG_MOBILE") == "1"


def _load_resona() -> tuple[Any, Any]:
    """延迟导入，避免页面启动时就加载 librosa/numba 等重依赖。"""
    from resona.pipeline import run_pipeline
    from resona.tracklist import build_tracklist
    return run_pipeline, build_tracklist


def _short_exc(exc: Exception, limit: int = 120) -> str:
    text = " ".join(f"{type(exc).__name__}: {exc}".split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _patch_source_from_meta(report: dict[str, Any], meta: dict[str, Any]) -> None:
    """备用链路把本地文件交给 Resona 时，source.title 会是本地文件名；用视频元信息还原。"""
    source = report.get("source")
    if not isinstance(source, dict) or not meta:
        return
    if meta.get("title"):
        source["title"] = meta["title"]
    if meta.get("owner"):
        source["uploader"] = meta["owner"]
    if meta.get("duration"):
        source["duration_seconds"] = meta["duration"]


async def _download_audio_fallback(
    target: str,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """用移动端那套多线路下载（DASH 候选 + html5 durl）把音频落到本地，返回 (路径, 临时目录, 视频元信息)。

    Resona 自带的 yt-dlp 下载在 B 站 CDN 节点失效时会直接报“下载音频失败”；
    这里先换成更耐用的下载链路拿到本地文件，再交给 Resona 跑完整识别。
    """
    from backend import mobile_recognizer

    root = Path(__file__).resolve().parent.parent
    data_dir = Path(os.environ.get("BILISONG_DATA") or (root / "data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    if on_progress:
        on_progress("正在用备用链路下载音频…")
    meta = await mobile_recognizer._resolve_audio(target)
    workdir = tempfile.mkdtemp(prefix="bilisong_audio_", dir=str(data_dir))
    audio_path = Path(workdir) / "audio.m4a"
    try:
        await mobile_recognizer._download_audio(meta["candidates"], audio_path)
    except Exception:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    return str(audio_path), workdir, meta


async def recognize_single(
    target: str,
    *,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """对单个视频/音频跑完整识曲流水线，返回 Resona 的 JSON 字典。"""
    if _mobile_mode():
        from backend.mobile_recognizer import recognize_single as recognize_single_mobile

        return await recognize_single_mobile(target, on_progress=on_progress)
    run_pipeline, _ = _load_resona()
    try:
        report = await run_pipeline(
            target,
            engines=["shazam", "ncm"],
            use_demucs=False,
            on_progress=on_progress,
        )
        return report.to_dict()
    except Exception as first_error:  # noqa: BLE001
        if on_progress:
            on_progress(f"官方链路获取音频失败（{_short_exc(first_error)}），改用备用链路重试…")
        workdir = ""
        try:
            local_audio, workdir, meta = await _download_audio_fallback(target, on_progress)
            report = await run_pipeline(
                local_audio,
                engines=["shazam", "ncm"],
                use_demucs=False,
                on_progress=on_progress,
            )
            data = report.to_dict()
            _patch_source_from_meta(data, meta)
            return data
        except Exception as second_error:  # noqa: BLE001
            raise RuntimeError(
                f"音频获取失败：{_short_exc(first_error, 200)}；备用链路：{_short_exc(second_error, 200)}"
            ) from second_error
        finally:
            if workdir:
                shutil.rmtree(workdir, ignore_errors=True)


async def recognize_tracklist(
    target: str,
    *,
    max_segments: int = 18,
    step_seconds: float = 35.0,
    window_seconds: float = 12.0,
    use_mobile_scanner: bool = False,
    time_budget_seconds: float | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """对长视频/长音频分段识别，返回带时间轴的曲目列表。"""
    requested = max(1, min(AUDIO_COVERAGE_MAX_SEGMENTS, int(max_segments)))
    # 移动端本来就走纯 NCM 扫描；桌面端的长视频自适应计划（或 >18 段的新计划）也走
    # 同一条解码/指纹链路：它只下载压缩音频并按窗口解码，不必把 4 小时音轨展开成
    # 44.1kHz 双声道 WAV，也不需要每段调用两次外部指纹（resona 双引擎在 4 小时
    # 长度上会明显超出任务预算）。短/中视频（<=18 段）仍保留原 resona 路径。
    if _mobile_mode() or use_mobile_scanner or requested > 18:
        from backend.mobile_recognizer import recognize_tracklist as recognize_tracklist_mobile

        return await recognize_tracklist_mobile(
            target,
            max_segments=requested,
            step_seconds=step_seconds,
            window_seconds=window_seconds,
            time_budget_seconds=time_budget_seconds,
            on_progress=on_progress,
        )
    _, build_tracklist = _load_resona()
    kwargs = dict(
        step_seconds=step_seconds,
        window_seconds=window_seconds,
        max_segments=requested,
        engines=["shazam", "ncm"],
        verify_matches=False,
        use_silence_gaps=False,
        on_progress=on_progress,
    )
    workdir = ""
    meta: dict[str, Any] = {}
    try:
        source, entries = await build_tracklist(target, **kwargs)
    except Exception as first_error:  # noqa: BLE001
        if on_progress:
            on_progress(f"官方链路获取音频失败（{_short_exc(first_error)}），改用备用链路重试…")
        try:
            local_audio, workdir, meta = await _download_audio_fallback(target, on_progress)
            source, entries = await build_tracklist(local_audio, **kwargs)
        except Exception as second_error:  # noqa: BLE001
            raise RuntimeError(
                f"音频获取失败：{_short_exc(first_error, 200)}；备用链路：{_short_exc(second_error, 200)}"
            ) from second_error
        finally:
            if workdir:
                shutil.rmtree(workdir, ignore_errors=True)
    source_dict = dataclasses.asdict(source) if dataclasses.is_dataclass(source) else dict(source or {})
    if meta:
        _patch_source_from_meta({"source": source_dict}, meta)
    return {
        "source": source_dict,
        "entries": [dataclasses.asdict(e) if dataclasses.is_dataclass(e) else dict(e) for e in entries],
    }


def extract_audio_queries(report: dict[str, Any]) -> tuple[list[str], list[str]]:
    """从 Resona 报告里提炼搜索网易云的查询词。

    优先级：B站“发现《歌名》”标签 > 识别到的指纹候选/胜出曲目 > 弹幕线索。
    返回 (queries, evidence)。queries 去重且保持优先级，最多 6 个。
    """
    source = report.get("source") or {}
    evidence: list[str] = []
    primary: list[str] = []
    secondary: list[str] = []

    tags = list(source.get("tags") or [])
    tags.extend(source.get("bgm_tags") or [])
    for tag in tags:
        if isinstance(tag, str):
            for m in re.finditer(r"发现\s*[《<\"]([^》>\"】]+)[》>\"】]", tag):
                primary.append(m.group(1).strip())
        elif isinstance(tag, dict):
            for key in ("title", "name", "music_name"):
                if tag.get(key):
                    primary.append(str(tag[key]).strip())

    for clue in report.get("clues") or []:
        text = str(clue.get("text") or "")
        if "B站识别标签" in text or "bgm_tag" in str(clue.get("source") or ""):
            for m in re.finditer(r"发现\s*[《<\"]([^》>\"】]+)[》>\"】]", text):
                primary.append(m.group(1).strip())
        for q in clue.get("extracted_queries") or []:
            q = str(q).strip()
            if q and not re.search(r"(歌单|bgm|背景音乐|音乐)", q, re.IGNORECASE) and 1 < len(q) <= 40:
                secondary.append(q)
        if text:
            evidence.append(f"{clue.get('source', '线索')}：{text}")

    for c in report.get("fingerprint_candidates") or []:
        title = str(c.get("title") or "").strip()
        artist = str(c.get("artist") or "").strip()
        if title:
            # 网易云个别曲目把“歌手-歌名”塞进 title 字段
            if " - " in title or "-" in title and len(title) > 12:
                left, _, right = title.partition("-")
                if left.strip() and right.strip():
                    title = right.strip() if artist in ("", "ㅤ") else title
            primary.append(title)
        if artist and artist not in ("ㅤ", "未知") and not re.fullmatch(
            r"(unknown(\s+(artist|artists|singer))?|various\s+artists|va|n/?a|none|null|未知歌手|未知艺术家|未知艺人|佚名|无名|群星)",
            artist.strip(),
            re.IGNORECASE,
        ):
            primary.append(f"{title} {artist}")
        evidence.append(f"指纹引擎 {c.get('source', '')}：{title} — {artist or '未知歌手'}（{c.get('plausibility_note', '')}）")

    winner = report.get("winner") or {}
    if winner.get("candidate_title"):
        primary.append(str(winner["candidate_title"]).strip())
        if winner.get("candidate_artist"):
            primary.append(f"{winner['candidate_title']} {winner['candidate_artist']}")
        if winner.get("summary"):
            evidence.append("波形验真：" + str(winner["summary"]))

    for q in report.get("suggested_queries") or []:
        secondary.append(str(q).strip())

    queries: list[str] = []
    for q in primary + secondary:
        q = re.sub(r"\s+", " ", q).strip()
        if not q or len(q) > 60:
            continue
        if q not in queries:
            queries.append(q)
        if len(queries) >= 6:
            break
    return queries, evidence
