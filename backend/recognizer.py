"""对 Resona 识别引擎的薄封装：进程内调用，进度直接回传。"""
from __future__ import annotations

import asyncio
import dataclasses
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Callable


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
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """对长视频/长音频分段识别，返回带时间轴的曲目列表。"""
    if _mobile_mode():
        from backend.mobile_recognizer import recognize_tracklist as recognize_tracklist_mobile

        return await recognize_tracklist_mobile(
            target,
            max_segments=max_segments,
            step_seconds=step_seconds,
            window_seconds=window_seconds,
            on_progress=on_progress,
        )
    _, build_tracklist = _load_resona()
    kwargs = dict(
        step_seconds=step_seconds,
        window_seconds=window_seconds,
        max_segments=max(1, min(18, int(max_segments))),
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
