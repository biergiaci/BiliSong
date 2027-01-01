"""对 Resona 识别引擎的薄封装：进程内调用，进度直接回传。"""
from __future__ import annotations

import asyncio
import dataclasses
import math
import os
import re
import shutil
import sys
import tempfile
import time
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
    """延迟导入，避免页面启动时就加载 librosa/numba 等重依赖。

    便携版/未做 editable 安装时 ``resona`` 可能不在 sys.path；此时退回到仓库
    自带的 third_party/resona/src。其他依赖缺失（如 librosa）不做兜底。
    """
    try:
        from resona.pipeline import run_pipeline
        from resona.tracklist import build_tracklist
        return run_pipeline, build_tracklist
    except ModuleNotFoundError as first_error:
        missing = str(getattr(first_error, "name", "") or "")
        if missing != "resona" and not missing.startswith("resona."):
            raise
        bundled = Path(__file__).resolve().parent.parent / "third_party" / "resona" / "src"
        if not bundled.is_dir():
            raise
        bundled_text = str(bundled)
        if bundled_text not in sys.path:
            sys.path.insert(0, bundled_text)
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


def _notify(on_progress: Callable[[str], None] | None, message: str) -> None:
    """进度回调只是 UI 更新；回调自身报错不能中断识别或吞掉真正的异常。"""
    if on_progress and message:
        try:
            on_progress(message)
        except Exception:  # noqa: BLE001
            pass


def _report_has_match(report: dict[str, Any] | None) -> bool:
    """报告里是否有可信的命中原曲（而不是只有模糊线索）。"""
    if not isinstance(report, dict):
        return False
    verdict = str(report.get("verdict") or "").strip().upper()
    if verdict in {"VERIFIED_MASTER", "VERIFIED_MODIFIED", "MELODY_MATCH", "MATCH_FOUND"}:
        return True
    winner = report.get("winner")
    if isinstance(winner, dict) and (
        winner.get("candidate_title") or winner.get("candidate_artist")
    ):
        return True
    # CLUES_FOUND/UNIDENTIFIED 里的 fingerprint_candidates 只是未经确认的候选，
    # 不能当作命中提前返回，否则会跳过网易云指纹二次识别。
    return False


def _report_has_clues(report: dict[str, Any] | None) -> bool:
    """报告里是否有任何可用于后续搜索的线索（命中、候选、弹幕/BGM 标签）。"""
    if not isinstance(report, dict):
        return False
    if _report_has_match(report):
        return True
    if report.get("fingerprint_candidates") or report.get("clues") or report.get("suggested_queries"):
        return True
    source = report.get("source")
    if isinstance(source, dict) and (source.get("tags") or source.get("bgm_tags")):
        return True
    return False


def _entries_have_content(entries: Any) -> bool:
    for entry in entries or []:
        if dataclasses.is_dataclass(entry):
            entry = dataclasses.asdict(entry)
        if isinstance(entry, dict) and str(entry.get("title") or "").strip():
            return True
    return False


def _build_tracklist_report(
    source: Any,
    entries: Any,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    source_dict = dataclasses.asdict(source) if dataclasses.is_dataclass(source) else dict(source or {})
    entry_list = [
        dataclasses.asdict(e) if dataclasses.is_dataclass(e) else dict(e)
        for e in (entries or [])
        if isinstance(e, dict) or dataclasses.is_dataclass(e)
    ]
    report = {"source": source_dict, "entries": entry_list}
    if meta:
        _patch_source_from_meta(report, meta)
    return report


async def _recognize_single_ncm(
    target: str,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """桌面端 resona 失败/无命中时的网易云音频指纹兜底（移动端同一条实现）。"""
    from backend import mobile_recognizer

    func = getattr(mobile_recognizer, "recognize_single", None)
    if not callable(func):
        raise RuntimeError("当前安装缺少网易云音频指纹兜底接口")
    return await func(target, on_progress=on_progress)


async def _recognize_tracklist_ncm(
    target: str,
    *,
    max_segments: int,
    step_seconds: float,
    window_seconds: float,
    time_budget_seconds: float | None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    from backend import mobile_recognizer

    func = getattr(mobile_recognizer, "recognize_tracklist", None)
    if not callable(func):
        raise RuntimeError("当前安装缺少网易云分段指纹扫描接口")
    return await func(
        target,
        max_segments=max_segments,
        step_seconds=step_seconds,
        window_seconds=window_seconds,
        time_budget_seconds=time_budget_seconds,
        on_progress=on_progress,
    )


async def _download_audio_fallback(
    target: str,
    on_progress: Callable[[str], None] | None = None,
    *,
    time_budget_seconds: float | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """用移动端那套多线路下载（DASH 候选 + html5 durl）把音频落到本地，返回 (路径, 临时目录, 视频元信息)。

    Resona 自带的 yt-dlp 下载在 B 站 CDN 节点失效时会直接报“下载音频失败”；
    这里先换成更耐用的下载链路拿到本地文件，再交给 Resona 跑完整识别。
    """
    from backend import mobile_recognizer

    root = Path(__file__).resolve().parent.parent
    data_dir = Path(os.environ.get("BILISONG_DATA") or (root / "data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    _notify(on_progress, "正在用备用链路下载音频…")
    if time_budget_seconds is not None and float(time_budget_seconds) <= 0:
        raise RuntimeError("备用音频下载失败：音频阶段时间预算已用完")
    meta = await mobile_recognizer._resolve_audio(target)
    workdir = tempfile.mkdtemp(prefix="bilisong_audio_", dir=str(data_dir))
    audio_path = Path(workdir) / "audio.m4a"
    try:
        refresh = getattr(mobile_recognizer, "_download_audio_with_refresh", None)
        if callable(refresh):
            # 移动端新链路自带下载硬时限，失败后会重新解析一次 playurl 再重试；
            # 这里复用同一实现，并把调用方剩余的音频阶段预算传进去。
            hard_timeout = float(getattr(mobile_recognizer, "_DOWNLOAD_HARD_TIMEOUT_SECONDS", 300.0))
            budget = (
                hard_timeout
                if time_budget_seconds is None
                else max(0.0, min(hard_timeout, float(time_budget_seconds)))
            )
            try:
                meta = await refresh(target, meta, audio_path, time.monotonic() + budget)
            except Exception as download_error:  # noqa: BLE001
                raise RuntimeError(f"备用音频下载失败：{_short_exc(download_error, 300)}") from download_error
        else:
            # 兼容旧版 mobile_recognizer：没有带刷新重试的下载入口时在这里做一次重解析。
            if time_budget_seconds is not None and float(time_budget_seconds) <= 0:
                raise RuntimeError("备用音频下载失败：音频阶段时间预算已用完")
            try:
                await mobile_recognizer._download_audio(meta["candidates"], audio_path)
            except Exception as first_download_error:  # noqa: BLE001
                # playurl 签名/节点可能已过期：重新解析一次拿新地址，再用全部候选兜底。
                _notify(on_progress, "备用音频节点均失败，正在重新解析播放地址后重试…")
                try:
                    refreshed = await mobile_recognizer._resolve_audio(target)
                    await mobile_recognizer._download_audio(refreshed["candidates"], audio_path)
                except Exception as second_download_error:  # noqa: BLE001
                    raise RuntimeError(
                        f"备用音频下载失败：{_short_exc(first_download_error, 200)}；"
                        f"重新解析后仍失败：{_short_exc(second_download_error, 200)}"
                    ) from second_download_error
                meta = refreshed
        return str(audio_path), workdir, meta
    except BaseException:
        # 包括任务取消（CancelledError）在内，失败时都不能把临时目录留在 data/ 下。
        shutil.rmtree(workdir, ignore_errors=True)
        raise


async def recognize_single(
    target: str,
    *,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """对单个视频/音频跑完整识曲流水线，返回 Resona 的 JSON 字典。

    降级顺序：Resona 官方链路 → 备用多线路下载 + 本地 Resona → 网易云音频指纹
    （多窗口）。前一级“能跑但没命中”时继续下一级；全部失败才报错，且错误信息
    区分是引擎加载、音频下载、识曲还是指纹兜底失败。
    """
    if _mobile_mode():
        from backend.mobile_recognizer import recognize_single as recognize_single_mobile

        return await recognize_single_mobile(target, on_progress=on_progress)

    errors: list[str] = []
    run_pipeline: Any = None
    try:
        run_pipeline, _ = _load_resona()
    except Exception as load_error:  # noqa: BLE001
        errors.append(f"Resona 识曲引擎不可用（{_short_exc(load_error, 200)}）")
        _notify(on_progress, f"Resona 识曲引擎不可用（{_short_exc(load_error)}），改用网易云指纹兜底…")

    report_dict: dict[str, Any] | None = None
    if run_pipeline is not None:
        try:
            report = await run_pipeline(
                target,
                engines=["shazam", "ncm"],
                use_demucs=False,
                on_progress=on_progress,
            )
            report_dict = report.to_dict()
        except Exception as first_error:  # noqa: BLE001
            errors.append(f"官方识曲链路失败（{_short_exc(first_error, 200)}）")
            _notify(
                on_progress,
                f"官方识曲链路失败（{_short_exc(first_error)}），改用备用下载链路重试…",
            )
            workdir = ""
            try:
                try:
                    local_audio, workdir, meta = await _download_audio_fallback(target, on_progress)
                except Exception as download_error:  # noqa: BLE001
                    errors.append(f"备用下载失败（{_short_exc(download_error, 200)}）")
                else:
                    try:
                        report = await run_pipeline(
                            local_audio,
                            engines=["shazam", "ncm"],
                            use_demucs=False,
                            on_progress=on_progress,
                        )
                        data = report.to_dict()
                        _patch_source_from_meta(data, meta)
                        report_dict = data
                    except Exception as local_error:  # noqa: BLE001
                        errors.append(f"备用本地识曲失败（{_short_exc(local_error, 200)}）")
            finally:
                if workdir:
                    shutil.rmtree(workdir, ignore_errors=True)

        if report_dict is not None and _report_has_match(report_dict):
            return report_dict

    _notify(
        on_progress,
        "Resona 未确认命中，改用网易云音频指纹（多窗口）兜底…"
        if report_dict is not None
        else "改用网易云音频指纹（多窗口）兜底…",
    )
    try:
        ncm_report = await _recognize_single_ncm(target, on_progress=on_progress)
    except Exception as ncm_error:  # noqa: BLE001
        errors.append(f"网易云指纹兜底失败（{_short_exc(ncm_error, 200)}）")
        if report_dict is not None:
            _notify(on_progress, f"网易云指纹兜底失败（{_short_exc(ncm_error)}），保留 Resona 已有线索…")
            return report_dict
        raise RuntimeError("音频识别失败：" + "；".join(errors)) from ncm_error

    if _report_has_match(ncm_report):
        return ncm_report
    if isinstance(ncm_report, dict) and ncm_report.get("rate_limited"):
        _notify(on_progress, "网易云指纹接口临时限流，未能完成兜底识别…")
    if report_dict is not None and _report_has_clues(report_dict):
        return report_dict
    if isinstance(ncm_report, dict):
        return ncm_report
    if report_dict is not None:
        return report_dict
    raise RuntimeError("音频识别失败：" + "；".join(errors or ["所有识曲引擎均未返回结果"]))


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
    """对长视频/长音频分段识别，返回带时间轴的曲目列表。

    长计划/显式移动扫描直接走网易云指纹；短/中计划先走 Resona，失败或没有任何
    有效条目时再用网易云指纹按同一份分段计划补扫。预算会扣除 Resona 已经花掉的
    时间，避免兜底扫描突破音频阶段上限。
    """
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

    started_at = time.monotonic()
    errors: list[str] = []
    build_tracklist: Any = None
    try:
        _, build_tracklist = _load_resona()
    except Exception as load_error:  # noqa: BLE001
        errors.append(f"Resona 识曲引擎不可用（{_short_exc(load_error, 200)}）")
        _notify(on_progress, f"Resona 识曲引擎不可用（{_short_exc(load_error)}），改用网易云指纹分段扫描…")

    kwargs = dict(
        step_seconds=step_seconds,
        window_seconds=window_seconds,
        max_segments=requested,
        engines=["shazam", "ncm"],
        verify_matches=False,
        use_silence_gaps=False,
        on_progress=on_progress,
    )
    resona_report: dict[str, Any] | None = None
    if build_tracklist is not None:
        try:
            source, entries = await build_tracklist(target, **kwargs)
            resona_report = _build_tracklist_report(source, entries)
        except Exception as first_error:  # noqa: BLE001
            errors.append(f"官方识曲链路失败（{_short_exc(first_error, 200)}）")
            _notify(
                on_progress,
                f"官方识曲链路失败（{_short_exc(first_error)}），改用备用下载链路重试…",
            )
            workdir = ""
            meta: dict[str, Any] = {}
            try:
                try:
                    fallback_budget: float | None = None
                    if time_budget_seconds is not None:
                        fallback_budget = max(
                            0.0, float(time_budget_seconds) - (time.monotonic() - started_at)
                        )
                    local_audio, workdir, meta = await _download_audio_fallback(
                        target, on_progress, time_budget_seconds=fallback_budget
                    )
                except Exception as download_error:  # noqa: BLE001
                    errors.append(f"备用下载失败（{_short_exc(download_error, 200)}）")
                else:
                    try:
                        source, entries = await build_tracklist(local_audio, **kwargs)
                        resona_report = _build_tracklist_report(source, entries, meta)
                    except Exception as local_error:  # noqa: BLE001
                        errors.append(f"备用本地识曲失败（{_short_exc(local_error, 200)}）")
            finally:
                if workdir:
                    shutil.rmtree(workdir, ignore_errors=True)

    if resona_report is not None and _entries_have_content(resona_report.get("entries")):
        return resona_report

    remaining_budget: float | None = None
    if time_budget_seconds is not None:
        remaining_budget = max(0.0, float(time_budget_seconds) - (time.monotonic() - started_at))
        if remaining_budget <= 0:
            errors.append("音频阶段时间预算已用完，未能尝试网易云指纹兜底")
            if resona_report is not None:
                return resona_report
            raise RuntimeError("音频识别失败：" + "；".join(errors))

    _notify(
        on_progress,
        "Resona 分段未命中，改用网易云音频指纹兜底扫描…"
        if resona_report is not None
        else "改用网易云音频指纹分段扫描…",
    )
    try:
        mobile_raw = await _recognize_tracklist_ncm(
            target,
            max_segments=requested,
            step_seconds=step_seconds,
            window_seconds=window_seconds,
            time_budget_seconds=remaining_budget,
            on_progress=on_progress,
        )
    except Exception as ncm_error:  # noqa: BLE001
        errors.append(f"网易云指纹兜底失败（{_short_exc(ncm_error, 200)}）")
        if resona_report is not None:
            _notify(on_progress, f"网易云指纹兜底失败（{_short_exc(ncm_error)}），保留 Resona 已识别条目…")
            return resona_report
        raise RuntimeError("音频识别失败：" + "；".join(errors)) from ncm_error

    if isinstance(mobile_raw, dict) and isinstance(mobile_raw.get("entries"), list):
        return mobile_raw
    if resona_report is not None:
        return resona_report
    raise RuntimeError("音频识别失败：" + "；".join(errors or ["网易云指纹兜底没有返回结果"]))


def extract_audio_queries(report: dict[str, Any]) -> tuple[list[str], list[str]]:
    """从 Resona 报告里提炼搜索网易云的查询词。

    优先级：B站“发现《歌名》”标签 > 识别到的指纹候选/胜出曲目 > 弹幕线索。
    返回 (queries, evidence)。queries 去重且保持优先级，最多 6 个。
    """
    source = report.get("source")
    if not isinstance(source, dict):
        source = {}
    evidence: list[str] = []
    primary: list[str] = []
    secondary: list[str] = []

    def _items(value: Any) -> list[Any]:
        if isinstance(value, (list, tuple)):
            return list(value)
        return [value] if value else []

    tags = _items(source.get("tags")) + _items(source.get("bgm_tags"))
    for tag in tags:
        if isinstance(tag, str):
            for m in re.finditer(r"发现\s*[《<\"]([^》>\"】]+)[》>\"】]", tag):
                primary.append(m.group(1).strip())
        elif isinstance(tag, dict):
            for key in ("title", "name", "music_name"):
                if tag.get(key):
                    primary.append(str(tag[key]).strip())

    for clue in _items(report.get("clues")):
        if not isinstance(clue, dict):
            continue
        text = str(clue.get("text") or "")
        if "B站识别标签" in text or "bgm_tag" in str(clue.get("source") or ""):
            for m in re.finditer(r"发现\s*[《<\"]([^》>\"】]+)[》>\"】]", text):
                primary.append(m.group(1).strip())
        for q in _items(clue.get("extracted_queries")):
            q = str(q).strip()
            if q and not re.search(r"(歌单|bgm|背景音乐|音乐)", q, re.IGNORECASE) and 1 < len(q) <= 40:
                secondary.append(q)
        if text:
            evidence.append(f"{clue.get('source', '线索')}：{text}")

    for c in _items(report.get("fingerprint_candidates")):
        if not isinstance(c, dict):
            continue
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

    winner = report.get("winner")
    if not isinstance(winner, dict):
        winner = {}
    if winner.get("candidate_title"):
        primary.append(str(winner["candidate_title"]).strip())
        if winner.get("candidate_artist"):
            primary.append(f"{winner['candidate_title']} {winner['candidate_artist']}")
        if winner.get("summary"):
            evidence.append("波形验真：" + str(winner["summary"]))

    for q in _items(report.get("suggested_queries")):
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
