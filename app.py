"""B站听歌收藏助手 — 一个输入 BV 号就能识别歌曲并收藏到歌单的本地小工具。

启动：双击「启动.bat」，或 `.venv\\Scripts\\python.exe app.py`。
"""
from __future__ import annotations

import asyncio
import base64
import contextvars
import hmac
import io
import json
import math
import os
import re
import secrets
import socket
import sys
import threading
import time
import uuid
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("BILISONG_DATA") or (ROOT / "data"))
HISTORY_DIR = DATA_DIR / "history"
for _p in (DATA_DIR, HISTORY_DIR):
    _p.mkdir(parents=True, exist_ok=True)

from backend.bilibili import extract_bvid, extract_page, fetch_image_bytes, fetch_video_info
from backend.kugou import KugouError, kugou_client
from backend.matching import (
    build_search_queries,
    candidate_relevance,
    is_placeholder_artist,
    rank_candidates,
)
from backend.netease import ncm_client
from backend.parser import format_timestamp, parse_from_video
from backend.qqmusic import QQMusicError, qq_client
from backend.recognizer import (
    AUDIO_COVERAGE_LONG_DURATION_SECONDS,
    AUDIO_COVERAGE_MAX_SEGMENTS,
    AUDIO_COVERAGE_WINDOW_SECONDS,
    AUDIO_PHASE_TIMEOUT_SECONDS,
    extract_audio_queries,
    plan_audio_coverage,
    recognize_single,
    recognize_tracklist,
)

APP_NAME = "B站听歌收藏助手"
APP_VERSION = "2.6.2"
MOBILE_KEY_FILE = DATA_DIR / "mobile_access.txt"
MOBILE_COOKIE_NAME = "bilisong_key"
MOBILE_HEADER_NAME = "X-BiliSong-Key"
MOBILE_UA_RE = re.compile(r"Android|iPhone|iPad|iPod|Mobile|HarmonyOS", re.I)
APK_NAME_RE = re.compile(r"^BiliSongMobile-(\d+(?:\.\d+)*)\.apk$")
APK_MIRROR_FILE = DATA_DIR / "apk_mirror.txt"
MOBILE_KEY_LOCK = threading.Lock()


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path: Path, value: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------------------
# 手机版 / 局域网访问
# ---------------------------------------------------------------------------
def client_is_loopback(request: Request) -> bool:
    host = (request.client.host if request.client else "").strip().lower()
    return host in {"127.0.0.1", "::1", "localhost"} or host.startswith("::ffff:127.")


def mobile_access_key() -> str:
    """读取（必要时生成）手机访问码。只保存在本机 data 目录。"""
    if MOBILE_KEY_FILE.exists():
        try:
            existing = MOBILE_KEY_FILE.read_text(encoding="utf-8").strip()
            if len(existing) >= 20:
                return existing
        except Exception:
            pass
    with MOBILE_KEY_LOCK:
        if MOBILE_KEY_FILE.exists():
            try:
                existing = MOBILE_KEY_FILE.read_text(encoding="utf-8").strip()
                if len(existing) >= 20:
                    return existing
            except Exception:
                pass
        key = secrets.token_urlsafe(18)
        MOBILE_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        MOBILE_KEY_FILE.write_text(key, encoding="utf-8")
        return key


def mobile_key_matches(value: str) -> bool:
    return bool(value) and hmac.compare_digest(value.strip(), mobile_access_key())


def set_mobile_cookie(response: Response) -> None:
    response.set_cookie(
        key=MOBILE_COOKIE_NAME,
        value=mobile_access_key(),
        max_age=30 * 24 * 3600,
        httponly=True,
        samesite="lax",
        path="/",
    )


def get_lan_ips() -> list[str]:
    """返回可供手机访问的本机 IPv4 地址，默认路由所在网卡优先。"""
    ips: list[str] = []
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("8.8.8.8", 80))
            primary = probe.getsockname()[0]
        finally:
            probe.close()
        if primary and not primary.startswith("127.") and primary != "0.0.0.0":
            ips.append(primary)
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127.") and not ip.startswith("169.254.") and ip != "0.0.0.0":
                ips.append(ip)
    except OSError:
        pass
    return ips


def make_qr_data_url(text: str) -> str:
    import qrcode

    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=2)
    qr.add_data(text)
    qr.make(fit=True)
    image = qr.make_image(fill_color="#0b0d17", back_color="#ffffff").convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def mobile_page_response() -> FileResponse:
    return FileResponse(ROOT / "static" / "mobile.html", media_type="text/html")


def latest_android_apk() -> Path | None:
    """返回版本号最高的安卓安装包；同版本取最新修改的文件。"""
    candidates: list[tuple[tuple[int, ...], float, Path]] = []
    for path in (ROOT / "static" / "download").glob("BiliSongMobile-*.apk"):
        match = APK_NAME_RE.match(path.name)
        if not match:
            continue
        try:
            version = tuple(int(part) for part in match.group(1).split("."))
            candidates.append((version, path.stat().st_mtime, path))
        except (OSError, ValueError):
            continue
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item[0], item[1]))[2]


def latest_android_apk_info() -> dict[str, Any]:
    """返回最新安卓安装包的版本与大小信息。"""
    apk = latest_android_apk()
    if apk is None:
        return {"ok": False, "message": "安卓安装包尚未构建"}
    match = APK_NAME_RE.match(apk.name)
    version = match.group(1) if match else ""
    size = apk.stat().st_size
    return {
        "ok": True,
        "name": apk.name,
        "version": version,
        "size": size,
        "size_label": f"{size / 1024 / 1024:.1f} MB",
        "url": "/download/apk",
        "min_android": "7.0",
    }


def public_apk_url() -> str:
    """返回可选的手机公网下载页地址，优先环境变量，其次 data 目录中的配置。"""
    candidates: list[str] = []
    env_url = os.environ.get("BILISONG_APK_PUBLIC_URL", "").strip()
    if env_url:
        candidates.append(env_url)
    try:
        for line in APK_MIRROR_FILE.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                candidates.append(line)
                break
    except OSError:
        pass
    for url in candidates:
        if url.startswith(("https://", "http://")) and " " not in url and len(url) <= 2048:
            return url
    return ""


# ---------------------------------------------------------------------------
# 任务与本地数据
# ---------------------------------------------------------------------------
JOBS: dict[str, dict[str, Any]] = {}
TASKS: dict[str, asyncio.Task[Any]] = {}
JOB_SEMAPHORE = asyncio.Semaphore(2)
MATCH_SEARCH_SEMAPHORE = asyncio.Semaphore(6)
PLATFORMS = ("netease", "qq", "kugou")
PLATFORM_NAMES = {
    "netease": "网易云音乐",
    "qq": "QQ 音乐",
    "kugou": "酷狗概念版",
}
PLATFORM_SHORT_NAMES = {
    "netease": "网易云",
    "qq": "QQ 音乐",
    "kugou": "酷狗",
}
SEARCH_TIMEOUT_SECONDS = 15.0
# 严格匹配只在歌名与歌手都有较强吻合时才提前停止备选词重试；
# 同名翻唱/只有部分合作歌手命中的弱严格候选不应挡住后面更准确的搜索词。
STRONG_MATCH_SCORE = 3.7
# 搜索时每平台先取更大的候选池，排序过滤后再截断到需要的条数（网易云/酷狗一次可返回 20 条）。
SEARCH_POOL_LIMIT = 20
# 4 小时长视频自适应音频扫描（最重 full 约 166 段）实测/预算见 backend/recognizer.py：
# 下载约 94s + 分段约 141s；音频阶段硬上限 AUDIO_PHASE_TIMEOUT_SECONDS=390s
# 包含扫描（375s 时间预算，预留 45s 给多平台匹配）和匹配，任务总时限 480s
# 再为后续收尾留出约 90s，避免任务被外层硬截断。
JOB_TIMEOUT_SECONDS = 480.0
AUDIO_MATCH_RESERVE_SECONDS = 60.0
# 交给 mobile 扫描器的时间预算比外层 _timed 少 15s，便于在预算耗尽时提前收尾并
# 保留已扫描出的部分结果（而不是被 wait_for 取消后整批丢失）。
AUDIO_PHASE_SAFETY_MARGIN_SECONDS = 15.0


def job_public_view(job: dict[str, Any]) -> dict[str, Any]:
    """去掉不适合回传给前端的大字段。"""
    view = dict(job)
    view.pop("report", None)
    view.pop("error_trace", None)
    return view


def update_job(job_id: str, **fields: Any) -> None:
    job = JOBS.get(job_id)
    if job is not None:
        job.update(fields)


def save_history(job: dict[str, Any]) -> None:
    try:
        write_json(HISTORY_DIR / f"{job['id']}.json", job_public_view(job))
        # 只保留最近 80 个历史任务文件
        files = sorted(HISTORY_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[80:]:
            old.unlink(missing_ok=True)
    except Exception as exc:
        print(f"[history] 保存失败: {exc}")


def next_occurrence_text(times: list[float]) -> str:
    if not times:
        return ""
    return "、".join(format_timestamp(t) or "" for t in times if t is not None)


# ---------------------------------------------------------------------------
# 三平台搜索与匹配
# ---------------------------------------------------------------------------
def normalize_platforms(value: Any = None) -> list[str]:
    """把平台参数归一为受支持、不重复的平台列表。"""
    if value is None:
        return list(PLATFORMS)
    if isinstance(value, str):
        value = [part.strip() for part in value.split(",") if part.strip()]
    if not isinstance(value, (list, tuple, set)):
        raise ValueError("平台参数格式不正确")
    result: list[str] = []
    for item in value:
        name = str(item).strip().lower()
        if name not in PLATFORMS:
            raise ValueError(f"不支持的匹配平台：{item}")
        if name not in result:
            result.append(name)
    if not result:
        raise ValueError("至少选择一个匹配平台")
    return result


def _short_error(exc: Any, limit: int = 140) -> str:
    text = (str(exc) or exc.__class__.__name__).strip().replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def search_netease(
    query: str,
    limit: int = 5,
    errors: list[str] | None = None,
) -> list[dict[str, Any]]:
    """搜索网易云；失败时返回空列表，并可把错误原因收集给调用方做提示。"""
    try:
        return await ncm_client.search_song(query, limit=limit)
    except Exception as exc:
        print(f"[netease] 搜索失败 {query!r}: {exc}")
        if errors is not None:
            message = str(exc)
            if message not in errors:
                errors.append(message)
        return []


def _safe_int(value: Any) -> int:
    """把接口里的数值/数字字符串安全转成 int，脏数据降级为 0。"""
    try:
        if isinstance(value, bool) or value in (None, ""):
            return 0
        return max(0, int(float(value)))
    except (TypeError, ValueError, OverflowError):
        return 0


def _parse_duration_ms(value: Any, *, seconds: bool) -> int:
    """解析时长：支持毫秒/秒数字、数字字符串和 mm:ss、hh:mm:ss，非法值返回 0。"""
    try:
        if isinstance(value, bool) or value in (None, ""):
            return 0
        if isinstance(value, (int, float)):
            number = float(value)
            return max(0, int(round(number * (1000 if seconds else 1))))
        text = str(value).strip()
        if not text:
            return 0
        if ":" in text:
            parts = text.split(":")
            if len(parts) not in (2, 3):
                return 0
            total = 0.0
            for part in parts:
                total = total * 60 + float(part)
            return max(0, int(round(total * 1000)))
        number = float(text)
        return max(0, int(round(number * (1000 if seconds else 1))))
    except (TypeError, ValueError, OverflowError):
        return 0


def clean_candidate(c: dict[str, Any], platform: str = "netease") -> dict[str, Any]:
    """把三平台搜索结果整理成前端统一的曲目结构。"""
    if platform not in PLATFORMS:
        raise ValueError(f"不支持的平台：{platform}")
    raw_id = c.get("id")
    if raw_id in (None, ""):
        raw_id = c.get("hash") if platform == "kugou" else c.get("track_id")
    track_id = str(raw_id) if raw_id not in (None, "") else ""
    duration = _safe_int(c.get("duration_ms"))
    if not duration and platform == "kugou":
        # 酷狗新版搜索已直接给出毫秒级 timelen；旧字段 duration 是秒数（也可能是 mm:ss）。
        duration = _safe_int(c.get("timelen")) or _parse_duration_ms(c.get("duration"), seconds=True)
    elif not duration:
        raw_duration = c.get("duration")
        if isinstance(raw_duration, str) and ":" in raw_duration:
            duration = _parse_duration_ms(raw_duration, seconds=True)
        else:
            duration = _safe_int(raw_duration)
    item: dict[str, Any] = {
        "key": f"{platform}:{track_id}",
        "platform": platform,
        "platform_name": PLATFORM_NAMES[platform],
        "id": raw_id,
        "track_id": track_id,
        "name": c.get("name") or "",
        "artists": c.get("artists") or "",
        "album": c.get("album") or "",
        "duration_ms": duration,
        "fee": c.get("fee") or 0,
    }
    for field in ("type", "mid", "album_id", "mix_song_id", "hash", "filename", "mv_id", "audio_id"):
        if c.get(field) not in (None, ""):
            item[field] = c[field]
    return item


async def search_platform(
    platform: str,
    query: str,
    limit: int = 5,
    platform_errors: dict[str, str] | None = None,
    stats: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """搜索单个平台；超时或风控只记录在该平台上，不中断其他平台。"""
    name = PLATFORM_NAMES.get(platform, platform)
    if stats is not None:
        stats["attempted"] = True
        stats["raw_count"] = int(stats.get("raw_count") or 0)
    try:
        async with MATCH_SEARCH_SEMAPHORE:
            if platform == "netease":
                local_errors: list[str] = []
                raw = await asyncio.wait_for(
                    search_netease(query, limit=limit, errors=local_errors),
                    timeout=SEARCH_TIMEOUT_SECONDS,
                )
                if local_errors:
                    raise RuntimeError("；".join(local_errors))
            elif platform == "qq":
                raw = await asyncio.wait_for(
                    qq_client.search_song(query, limit=limit),
                    timeout=SEARCH_TIMEOUT_SECONDS,
                )
            else:
                raw = await asyncio.wait_for(
                    kugou_client.search_song(query, limit=limit),
                    timeout=SEARCH_TIMEOUT_SECONDS,
                )
    except asyncio.TimeoutError:
        message = f"{name}搜索超时（超过 {SEARCH_TIMEOUT_SECONDS:.0f} 秒）"
        print(f"[match] {platform} 搜索超时 {query!r}")
        if platform_errors is not None:
            platform_errors.setdefault(platform, message)
        return []
    except Exception as exc:
        message = f"{name}：{_short_error(exc)}"
        print(f"[match] {platform} 搜索失败 {query!r}: {exc}")
        if platform_errors is not None:
            platform_errors.setdefault(platform, message)
        return []
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for candidate in raw or []:
        try:
            cleaned = clean_candidate(candidate, platform)
        except Exception as exc:
            # 单条脏数据只跳过该候选，不能击穿整个多平台 gather。
            print(f"[match] {platform} 候选清洗失败 {query!r}: {exc}")
            continue
        if not cleaned["track_id"] or cleaned["key"] in seen:
            continue
        seen.add(cleaned["key"])
        results.append(cleaned)
    if stats is not None:
        stats["raw_count"] += len(results)
    return results


def _merge_platform_stats(
    previous: dict[str, Any] | None,
    current: dict[str, Any],
) -> dict[str, Any]:
    """合并同一平台多轮搜索统计：累计原始条数、保留首次真实错误。"""
    previous = previous if isinstance(previous, dict) else {}
    merged: dict[str, Any] = {
        "attempted": bool(previous.get("attempted")) or bool(current.get("attempted")),
        "raw_count": _safe_int(previous.get("raw_count")) + _safe_int(current.get("raw_count")),
    }
    error = current.get("error") or previous.get("error")
    if error:
        merged["error"] = error
    return merged


async def search_all_platforms(
    query: str,
    platforms: list[str],
    limit: int = 5,
    platform_errors: dict[str, str] | None = None,
    *,
    title: str = "",
    artist: str = "",
    platform_details: dict[str, dict[str, Any]] | None = None,
    expand_queries: bool = False,
) -> list[dict[str, Any]]:
    """并行搜索所选平台；清洗备选词逐轮重试、过滤跑偏候选，失败时由其他平台兜底。"""
    strict = bool(title or artist)
    # 每首歌使用独立的错误表：一首歌 QQ 超时/风控不影响下一首继续尝试 QQ（临时超时恢复后
    # 后面的歌仍能正常匹配），汇总后再并回外部 platform_errors 用于整体受限提示。
    song_errors: dict[str, str] = {}

    async def search_one(platform: str) -> list[dict[str, Any]]:
        stats: dict[str, Any] = {"attempted": False, "raw_count": 0}
        try:
            try:
                result = await _search_one_platform(platform, stats)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # 防御清洗/排序等非网络阶段的意外异常：只记在该平台，其他平台继续返回。
                name = PLATFORM_NAMES.get(platform, platform)
                song_errors.setdefault(platform, f"{name}：{_short_error(exc)}")
                result = []
        finally:
            platform_error = song_errors.get(platform)
            if platform_error:
                stats["error"] = platform_error
            if platform_details is not None:
                platform_details[platform] = _merge_platform_stats(platform_details.get(platform), stats)
        return result

    async def _search_one_platform(platform: str, stats: dict[str, Any]) -> list[dict[str, Any]]:
        # QQ 完整曲库接口支持 50 条/页，足够在严格匹配前保留足够的同名/多歌手版本；
        # 网易云/酷狗仍用 20 条池，避免无谓放大请求和节流压力。
        pool_limit = max(int(limit), 50 if platform == "qq" else SEARCH_POOL_LIMIT)
        relaxed_pool: list[dict[str, Any]] = []
        strict_by_key: dict[str, tuple[float, dict[str, Any]]] = {}
        # 没有目标歌手参与打分时，歌名精确匹配最高只有 3.25（歌手项给中性 0.5），
        # 因此纯歌名搜索的提前停止线单独设为 3.2，避免每次精确命中都白跑后续备选词。
        strong_threshold = STRONG_MATCH_SCORE if not is_placeholder_artist(artist) else 3.2
        queries = build_search_queries(title, artist, query)
        if not strict and not expand_queries:
            # 非严格模式（音频结果多轮 query 兜底）：调用方已经在外面逐个 query 重试，
            # 这里只搜传进来的这一个词，避免内外两层循环叠加出大量重复请求。
            queries = queries[:1]
        # expand_queries=True 时保留所有清洗备选词（用于手动搜索：先搜原词，没结果再试去括号等）。
        for attempted_query in queries:
            if platform in song_errors:
                break
            group = await search_platform(
                platform,
                attempted_query,
                limit=pool_limit,
                platform_errors=song_errors,
                stats=stats,
            )
            if not group:
                continue
            if strict:
                strict_group = rank_candidates(group, title, artist)[:limit]
                if strict_group:
                    for candidate in strict_group:
                        candidate["searched_query"] = attempted_query
                        key = candidate["key"]
                        score = candidate_relevance(candidate, title, artist) or 0.0
                        previous = strict_by_key.get(key)
                        if previous is None or score > previous[0]:
                            strict_by_key[key] = (score, candidate)
                    # 高置信命中（歌名和完整歌手都吻合）直接返回，避免无谓增加平台请求和限流压力。
                    # 只有弱严格候选（同名翻唱/部分歌手吻合）才继续尝试后续搜索词，最终仍保留最好的弱候选。
                    if max(score for score, _ in strict_by_key.values()) >= strong_threshold:
                        candidates = [candidate for _, candidate in strict_by_key.values()]
                        return rank_candidates(candidates, title, artist)[:limit]
                # 这组结果没有强吻合的候选：留作放宽回退或弱严格备选，再试下一个搜索词。
                for candidate in group:
                    candidate.setdefault("searched_query", attempted_query)
                relaxed_pool.extend(group)
                continue
            group = group[:limit]
            for candidate in group:
                candidate["searched_query"] = attempted_query
            return group
        if strict and strict_by_key:
            # 所有搜索词都只有弱严格候选：仍按相关度排序返回（不标成放宽匹配），
            # 不能因为后面的词无结果就把第一轮已经找到的同名版本丢掉。
            candidates = [candidate for _, candidate in strict_by_key.values()]
            return rank_candidates(candidates, title, artist)[:limit]
        if strict and relaxed_pool:
            # 所有搜索词都没有严格吻合的候选：放宽到同名/近似歌名（歌手对不上也保留并排在后面），
            # 避免“曲库里有这首歌但整平台候选为空”。
            relaxed_group = rank_candidates(relaxed_pool, title, artist, relaxed=True)
            seen_relaxed: set[str] = set()
            trimmed: list[dict[str, Any]] = []
            for candidate in relaxed_group:
                if candidate["key"] in seen_relaxed:
                    continue
                seen_relaxed.add(candidate["key"])
                candidate["relaxed_match"] = True
                trimmed.append(candidate)
                if len(trimmed) >= limit:
                    break
            if trimmed:
                return trimmed
        return []

    groups = await asyncio.gather(
        *(search_one(p) for p in platforms)
    )
    if platform_errors is not None:
        for p, error in song_errors.items():
            platform_errors.setdefault(p, error)
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for group in groups:
        for candidate in group:
            if candidate["key"] in seen:
                continue
            seen.add(candidate["key"])
            merged.append(candidate)
    if strict and title:
        # 跨平台合并时，某平台没有严格命中会回退到同名/近似歌手的放宽候选。
        # 不能因为平台先后顺序让放宽候选（甚至错歌手翻唱）排在另一平台的严格命中之前，
        # 否则 default_key 会默认选中错歌；同分时稳定排序保持原平台顺序。
        merged.sort(
            key=lambda c: (
                bool(c.get("relaxed_match")),
                -(candidate_relevance(c, title, artist) or 0.0),
            )
        )
    return merged


def platform_info_for(
    candidates: list[dict[str, Any]],
    platforms: list[str],
    platform_errors: dict[str, str] | None = None,
    platform_details: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    counts = {p: 0 for p in platforms}
    for candidate in candidates:
        platform = candidate.get("platform") or "netease"
        if platform in counts:
            counts[platform] += 1
    details = platform_details or {}

    def _error(p: str) -> str | None:
        info = details.get(p)
        if isinstance(info, dict):
            # details 记录了本次请求的真实诊断，不能回退到可能来自其他歌曲/旧任务的错误。
            return (info.get("error") or None) if counts[p] == 0 else None
        # 只有调用方根本没传该平台的 details 时，才回退到任务级平台错误。
        return (platform_errors or {}).get(p) if counts[p] == 0 else None

    return {
        p: {
            "name": PLATFORM_NAMES[p],
            "count": counts[p],
            "raw_count": int((details.get(p) or {}).get("raw_count") or 0),
            "attempted": bool((details.get(p) or {}).get("attempted", True)),
            "error": _error(p) if counts[p] == 0 else None,
        }
        for p in platforms
    }


def aggregate_platform_info(
    results: list[dict[str, Any]],
    platforms: list[str],
) -> dict[str, dict[str, Any]]:
    """把每首歌的平台诊断汇总成任务级信息，供前端展示各平台版本数与受限提示。"""
    agg: dict[str, dict[str, Any]] = {
        p: {
            "name": PLATFORM_NAMES[p],
            "count": 0,
            "raw_count": 0,
            "attempted": False,
            "error": None,
        }
        for p in platforms
    }
    for song in results:
        info = song.get("platform_info") or {}
        if not isinstance(info, dict):
            continue
        for p in platforms:
            item = info.get(p)
            if not isinstance(item, dict):
                continue
            target = agg[p]
            target["count"] += int(item.get("count") or 0)
            target["raw_count"] += int(item.get("raw_count") or 0)
            target["attempted"] = target["attempted"] or bool(item.get("attempted", True))
            if not target["error"] and item.get("error"):
                target["error"] = item.get("error")
    return agg


def platform_warning(
    platform_errors: dict[str, str],
    platforms: list[str] | None = None,
) -> list[str]:
    if not platform_errors:
        return []
    detail = "；".join(platform_errors.values())
    if len(detail) > 180:
        detail = detail[:179] + "…"
    if platforms is not None and len(platforms) == 1:
        return [f"搜索受限（{detail}），稍后可点「搜其他版本」重试。"]
    return [f"部分平台搜索受限（{detail}），已自动采用其他平台结果；稍后可点「搜其他版本」重试。"]


_TEXT_PHASE_BUDGET: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "bilisong_text_phase_budget", default=None
)


async def build_text_results(
    job_id: str,
    parsed: dict[str, Any],
    video: dict[str, Any],
    platforms: list[str] | None = None,
    time_budget_seconds: float | None = None,
) -> list[dict[str, Any]]:
    if time_budget_seconds is None:
        time_budget_seconds = _TEXT_PHASE_BUDGET.get()
    platforms = normalize_platforms(platforms)
    platform_names = " / ".join(PLATFORM_SHORT_NAMES[p] for p in platforms)
    songs = parsed["songs"]
    sem = asyncio.Semaphore(4)
    platform_errors: dict[str, str] = {}
    completed = 0
    total = len(songs)
    label = parsed.get("source_label") or "视频文字"

    async def match_one(i: int, song: dict[str, Any]) -> dict[str, Any]:
        nonlocal completed
        async with sem:
            title = str(song.get("title") or song.get("query") or "")
            raw_artist = str(song.get("artist") or "")
            artist = "" if is_placeholder_artist(raw_artist) else raw_artist

            async def search_orientation(
                target_title: str,
                target_artist: str,
            ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, str]]:
                local_details: dict[str, dict[str, Any]] = {}
                local_errors: dict[str, str] = {}
                found = await search_all_platforms(
                    f"{target_title} {target_artist}".strip() or target_title,
                    platforms,
                    limit=5,
                    platform_errors=local_errors,
                    title=target_title,
                    artist=target_artist,
                    platform_details=local_details,
                )
                return found, local_details, local_errors

            def orientation_score(
                found: list[dict[str, Any]],
                target_title: str,
                target_artist: str,
            ) -> tuple[float, int]:
                scores: list[float] = []
                for candidate in found:
                    if candidate.get("relaxed_match"):
                        continue
                    score = candidate_relevance(
                        candidate,
                        target_title,
                        target_artist,
                        allow_inline_credit=False,
                    )
                    if score is not None:
                        scores.append(score)
                return (max(scores) if scores else -1.0, len(found))

            cleaned, details, errors = await search_orientation(title, artist)
            default_details, default_errors = details, errors
            searched_cleaned = list(cleaned)
            query_title, query_artist = title, artist
            # “歌手-歌名”与“歌名-歌手”字面无法可靠区分：先用默认顺序检索；
            # 若没有精确命中（双平台/官方曲目缺失或候选跑偏），再交换顺序重试，
            # 选择更有把握的一侧，避免把 QQ 音乐里明明存在的歌判成“未匹配”。
            if (
                song.get("order_ambiguous")
                and title
                and artist
                and title.strip().lower() != artist.strip().lower()
            ):
                best_score, best_count = orientation_score(cleaned, title, artist)
                if best_score < STRONG_MATCH_SCORE:
                    swapped_title, swapped_artist = artist, title
                    swapped_cleaned, swapped_details, swapped_errors = await search_orientation(
                        swapped_title, swapped_artist
                    )
                    searched_cleaned.extend(swapped_cleaned)
                    swapped_score, swapped_count = orientation_score(
                        swapped_cleaned, swapped_title, swapped_artist
                    )
                    # 两个检索方向都真实请求过：无论最终是否采纳交换方向，平台统计都要
                    # 累加、任一轮遇到的限流/超时错误都要保留（最终无候选时才会暴露）。
                    merged_details: dict[str, dict[str, Any]] = {}
                    for p in platforms:
                        first_info = default_details.get(p)
                        second_info = swapped_details.get(p)
                        if isinstance(first_info, dict) or isinstance(second_info, dict):
                            merged_details[p] = _merge_platform_stats(first_info, second_info or {})
                    merged_errors = dict(default_errors)
                    for p, error in swapped_errors.items():
                        merged_errors.setdefault(p, error)
                    details, errors = merged_details, merged_errors
                    if (
                        swapped_score > best_score + 0.05
                        or (
                            swapped_score > 0
                            and abs(swapped_score - best_score) <= 0.05
                            and swapped_count > best_count
                        )
                    ):
                        cleaned = swapped_cleaned
                        query_title, query_artist = swapped_title, swapped_artist
            # 平台本轮已经给出候选时，不再把同一平台早先的报错当成任务级受限提示。
            found_platforms = {c.get("platform") for c in searched_cleaned}
            errors = {p: e for p, e in errors.items() if p not in found_platforms}
            for p in found_platforms:
                info = details.get(p)
                if isinstance(info, dict) and info.get("error"):
                    # 该平台在另一个检索方向已有候选：保留统计，但不能再标“受限/报错”。
                    details[p] = {**info, "error": None}
            if errors:
                platform_errors.update(errors)
            completed += 1
            update_job(
                job_id,
                message=f"正在匹配 {platform_names}：{completed}/{total} 首",
                progress=min(94, 20 + int(70 * completed / max(1, total))),
                stage="matching",
            )
        return {
            "index": i + 1,
            "time": song.get("time"),
            "start_seconds": song.get("time_seconds"),
            "end_seconds": None,
            "query_title": query_title,
            "query_artist": query_artist,
            "query": f"{query_title} {query_artist}".strip() or query_title,
            "recognized_by": "text",
            "confidence": "text_playlist",
            "evidence": f"来自：{label}",
            "candidates": cleaned,
            "default_track_id": cleaned[0]["id"] if cleaned else None,
            "default_key": cleaned[0]["key"] if cleaned else None,
            "platform_info": platform_info_for(cleaned, platforms, platform_errors, details),
            "occurrences": [song["time_seconds"]] if song.get("time_seconds") is not None else [],
        }

    def add_job_note(note: str) -> None:
        if job_id not in JOBS or not note:
            return
        existing = list(JOBS[job_id].get("warnings") or [])
        if note not in existing:
            update_job(job_id, warnings=existing + [note])

    def incomplete_item(i: int, song: dict[str, Any], note: str) -> dict[str, Any]:
        """整批文字匹配超时/异常时，为未完成歌曲保留占位，避免丢掉已完成歌曲。"""
        title = str(song.get("title") or song.get("query") or "")
        raw_artist = str(song.get("artist") or "")
        artist = "" if is_placeholder_artist(raw_artist) else raw_artist
        return {
            "index": i + 1,
            "time": song.get("time"),
            "start_seconds": song.get("time_seconds"),
            "end_seconds": None,
            "query_title": title,
            "query_artist": artist,
            "query": f"{title} {artist}".strip() or title,
            "recognized_by": "text",
            "confidence": "text_playlist",
            "evidence": f"来自：{label}",
            "candidates": [],
            "default_track_id": None,
            "default_key": None,
            "platform_info": {
                p: {
                    "name": PLATFORM_NAMES[p],
                    "count": 0,
                    "raw_count": 0,
                    "attempted": False,
                    "error": note,
                }
                for p in platforms
            },
            "occurrences": [song["time_seconds"]] if song.get("time_seconds") is not None else [],
        }

    if time_budget_seconds is None or time_budget_seconds <= 0:
        results = list(await asyncio.gather(*[match_one(i, s) for i, s in enumerate(songs)]))
    else:
        tasks = [asyncio.create_task(match_one(i, s)) for i, s in enumerate(songs)]
        done, pending = await asyncio.wait(tasks, timeout=float(time_budget_seconds))
        if pending:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        results = []
        timed_out = 0
        failed = 0
        for i, (song, task) in enumerate(zip(songs, tasks)):
            if task in done and not task.cancelled():
                exc = task.exception()
                if exc is None:
                    results.append(task.result())
                    continue
                failed += 1
                note = f"匹配失败：{_short_error(exc)}"
            else:
                timed_out += 1
                note = f"文字歌单匹配超时（超过 {float(time_budget_seconds):.0f} 秒），未完成匹配"
            results.append(incomplete_item(i, song, note))
        if timed_out:
            add_job_note(
                f"文字歌单匹配达到 {float(time_budget_seconds):.0f} 秒时间上限，已完成 {total - timed_out - failed}/{total} 首，"
                f"其余 {timed_out} 首未完成；可稍后重试、逐首点「搜其他版本」，或改用音频识别。"
            )
        if failed:
            add_job_note(f"文字歌单有 {failed}/{total} 首在匹配阶段异常，已保留其余歌曲结果；可稍后重试这些歌曲。")
    for warning in platform_warning(platform_errors, platforms):
        add_job_note(warning)
    return results


async def build_audio_tracklist_results(
    job_id: str,
    target: str,
    video: dict[str, Any],
    max_segments: int,
    platforms: list[str] | None = None,
    plan: dict[str, Any] | None = None,
    time_budget_seconds: float | None = None,
) -> list[dict[str, Any]]:
    phase_started_at = time.monotonic()
    platforms = normalize_platforms(platforms)
    platform_names = " / ".join(PLATFORM_SHORT_NAMES[p] for p in platforms)
    duration = float(video.get("duration") or 0)
    if plan is None:
        # 直接调用本函数时也按同一套自适应规则复算；显式 max_segments 已由
        # plan_audio_coverage 做 API 安全上限（200）与耗时预算 clamp。
        plan = plan_audio_coverage(duration, "standard", "tracklist", requested_max_segments=max_segments)
    total = max(1, int(plan.get("max_segments") or 1))
    planned_segments = max(1, int(plan.get("segment_count") or total))
    step_seconds = float(plan.get("step_seconds") or 35.0)
    window_seconds = float(plan.get("window_seconds") or AUDIO_COVERAGE_WINDOW_SECONDS)
    fingerprint_seconds = float(plan.get("fingerprint_window_seconds") or 12.0)

    def on_progress(msg: str) -> None:
        if not msg:
            return
        m = re.search(r"\[(\d+)\s*/\s*(\d+)\]", msg)
        progress = 25
        if m:
            cur, den = int(m.group(1)), max(1, int(m.group(2)))
            progress = 20 + int(68 * (cur - 1) / den)
        update_job(job_id, stage="recognizing", message=msg, progress=max(20, progress))

    update_job(
        job_id,
        stage="recognizing",
        message=f"正在下载音频并全片抽样识别（计划 {planned_segments} 段，约每 {step_seconds:.0f} 秒取一段，每段约 {fingerprint_seconds:.0f} 秒）…",
        progress=15,
        scan_segments_used=planned_segments,
    )
    raw = await recognize_tracklist(
        target,
        max_segments=total,
        step_seconds=step_seconds,
        window_seconds=window_seconds,
        use_mobile_scanner=bool(plan.get("is_long")),
        time_budget_seconds=time_budget_seconds,
        on_progress=on_progress,
    )
    entries = raw.get("entries") or []
    failed_segments = int(raw.get("failed_segments") or 0)
    raw_total_segments = int(raw.get("total_segments") or 0)
    total_segments = raw_total_segments or planned_segments
    scanned_segments = int(raw.get("scanned_segments") or total_segments)
    has_segment_stats = bool(raw_total_segments) and raw.get("hit_segments") is not None
    hit_segments = int(raw.get("hit_segments") or 0) if has_segment_stats else None
    stopped_early = bool(raw.get("stopped_early"))
    rate_limited = bool(raw.get("rate_limited"))

    def add_warning(note: str) -> None:
        if job_id not in JOBS or not note:
            return
        existing = list(JOBS[job_id].get("warnings") or [])
        if note not in existing:
            update_job(job_id, warnings=existing + [note])

    if failed_segments:
        add_warning(f"音频抽样有 {failed_segments}/{max(1, total_segments)} 段解码或指纹失败，可能漏歌；可重试或改用文字歌单。")
    if rate_limited:
        add_warning("网易云音频指纹触发临时限流，扫描已提前结束，结果可能不完整；请稍后再试或降低抽样强度。")

    # 合并重复出现的同一首歌（按 标题+歌手），保留第一次出现的时间和出现次数
    merged: dict[str, dict[str, Any]] = {}
    for e in entries:
        title = str(e.get("title") or "").strip()
        artist = str(e.get("artist") or "").strip()
        if is_placeholder_artist(artist):
            artist = ""
        if not title:
            continue
        key = re.sub(r"\s+", "", title.lower()) + "::" + re.sub(r"\s+", "", artist.lower())
        start = float(e.get("start_seconds") or 0)
        if key in merged:
            merged[key]["occurrences"].append(start)
            merged[key]["max_confidence"] = max(merged[key]["max_confidence"], 1 if e.get("confidence") == "multi_hit" else 0)
            continue
        merged[key] = {
            "title": title,
            "artist": artist,
            "engine": e.get("engine") or "",
            "start": start,
            "end": e.get("end_seconds"),
            "url": e.get("url"),
            "confidence": e.get("confidence") or "single_hit",
            "max_confidence": 1 if e.get("confidence") == "multi_hit" else 0,
            "occurrences": [start],
        }
    items = list(merged.values())
    if has_segment_stats and hit_segments is not None:
        add_warning(
            f"音频共抽样扫描 {scanned_segments}/{total_segments} 段，命中 {hit_segments} 段，"
            f"去重后识别出 {len(items)} 首歌。"
        )
        unhit = max(0, total_segments - hit_segments)
        if stopped_early:
            add_warning(
                f"音频阶段达到时间上限，已扫描 {scanned_segments}/{total_segments} 段"
                f"（命中 {hit_segments} 段），结果可能不完整；可重试或改用更轻的抽样强度。"
            )
        elif rate_limited:
            add_warning(
                f"音频扫描因限流提前结束，已扫描 {scanned_segments}/{total_segments} 段"
                f"（命中 {hit_segments} 段），结果可能不完整；请稍后重试。"
            )
        elif unhit > 0 and (
            duration > AUDIO_COVERAGE_LONG_DURATION_SECONDS
            or unhit >= max(2, int(total_segments * 0.25))
        ):
            add_warning(
                f"音频有 {unhit}/{total_segments} 段未命中指纹（实际抽样 {scanned_segments} 段、"
                f"命中 {hit_segments} 段）；若识别歌曲数明显少于预期，可提高抽样强度或粘贴文字歌单。"
            )
    update_job(
        job_id,
        scan_segments_used=scanned_segments,
        audio_scan_stats={
            "planned_segments": planned_segments,
            "total_segments": total_segments,
            "scanned_segments": scanned_segments,
            "hit_segments": hit_segments,
            "failed_segments": failed_segments,
            "stopped_early": stopped_early,
            "rate_limited": rate_limited,
            "distinct_entries": len(entries),
            "songs": len(items),
        },
    )
    update_job(job_id, stage="matching", message=f"音频扫描命中 {len(items)} 首，正在匹配 {platform_names} 候选…", progress=90)

    sem = asyncio.Semaphore(4)
    platform_errors: dict[str, str] = {}
    completed = 0

    async def match_one(i: int, item: dict[str, Any]) -> dict[str, Any]:
        nonlocal completed
        query = f"{item['title']} {item['artist']}".strip()
        details: dict[str, dict[str, Any]] = {}
        local_errors: dict[str, str] = {}
        async with sem:
            searched = await search_all_platforms(
                query,
                platforms,
                limit=4,
                platform_errors=local_errors,
                title=item["title"],
                artist=item["artist"],
                platform_details=details,
            )
            completed += 1
            update_job(job_id, message=f"正在匹配 {platform_names}：{completed}/{max(1, len(items))} 首", progress=min(98, 90 + int(8 * completed / max(1, len(items)))))
        cands: list[dict[str, Any]] = []
        # 若本段是网易云指纹直接命中且用户选择了网易云，优先放回精确曲目
        if item.get("engine") == "ncm" and item.get("url") and "netease" in platforms:
            m = re.search(r"id=(\d+)", item["url"] or "")
            if m:
                cands.append(clean_candidate({
                    "id": int(m.group(1)),
                    "name": item["title"],
                    "artists": item["artist"],
                    "album": "",
                    "duration_ms": 0,
                    "fee": 0,
                }, "netease"))
        for cc in searched:
            if cc["track_id"] and all(x["key"] != cc["key"] for x in cands):
                cands.append(cc)
        found_platforms = {c.get("platform") for c in cands}
        local_errors = {p: e for p, e in local_errors.items() if p not in found_platforms}
        for p, error in local_errors.items():
            platform_errors.setdefault(p, error)
        confidence = "multi_hit" if item["max_confidence"] else item["confidence"]
        return {
            "index": i + 1,
            "time": format_timestamp(item["start"]),
            "start_seconds": item["start"],
            "end_seconds": item["end"],
            "query_title": item["title"],
            "query_artist": item["artist"],
            "query": query,
            "recognized_by": "audio_tracklist",
            "confidence": confidence,
            "evidence": f"音频指纹（{item['engine'] or '引擎'}），{confidence}；共出现 {len(item['occurrences'])} 次" + (f"：{next_occurrence_text(item['occurrences'])}" if len(item["occurrences"]) > 1 else ""),
            "candidates": cands,
            "default_track_id": cands[0]["id"] if cands else None,
            "default_key": cands[0]["key"] if cands else None,
            "platform_info": platform_info_for(cands, platforms, local_errors, details),
            "occurrences": item["occurrences"],
            "engine_url": item.get("url"),
        }

    def incomplete_audio_item(i: int, item: dict[str, Any], note: str) -> dict[str, Any]:
        query = f"{item['title']} {item['artist']}".strip()
        confidence = "multi_hit" if item["max_confidence"] else item["confidence"]
        return {
            "index": i + 1,
            "time": format_timestamp(item["start"]),
            "start_seconds": item["start"],
            "end_seconds": item["end"],
            "query_title": item["title"],
            "query_artist": item["artist"],
            "query": query,
            "recognized_by": "audio_tracklist",
            "confidence": confidence,
            "evidence": f"音频指纹（{item['engine'] or '引擎'}），{confidence}；共出现 {len(item['occurrences'])} 次"
            + (f"：{next_occurrence_text(item['occurrences'])}" if len(item["occurrences"]) > 1 else "")
            + f"；{note}",
            "candidates": [],
            "default_track_id": None,
            "default_key": None,
            "platform_info": platform_info_for([], platforms, {p: note for p in platforms}, {}),
            "occurrences": item["occurrences"],
            "engine_url": item.get("url"),
        }

    match_budget: float | None = None
    if time_budget_seconds is not None and float(time_budget_seconds) > 0:
        match_budget = max(0.0, float(time_budget_seconds) - (time.monotonic() - phase_started_at))
    if not items:
        results = []
    elif match_budget is None:
        results = list(await asyncio.gather(*[match_one(i, it) for i, it in enumerate(items)]))
    else:
        tasks = [asyncio.create_task(match_one(i, it)) for i, it in enumerate(items)]
        done, pending = await asyncio.wait(tasks, timeout=match_budget)
        if pending:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        results = []
        timed_out = 0
        failed = 0
        for i, (item, task) in enumerate(zip(items, tasks)):
            if task in done and not task.cancelled():
                exc = task.exception()
                if exc is None:
                    results.append(task.result())
                    continue
                failed += 1
                note = f"候选匹配失败：{_short_error(exc)}"
            else:
                timed_out += 1
                note = "音频匹配时间上限已到，未完成候选匹配"
            results.append(incomplete_audio_item(i, item, note))
        total_items = len(items)
        if timed_out:
            add_warning(
                f"音频匹配达到 {match_budget:.1f} 秒时间上限，已完成 {total_items - timed_out - failed}/{total_items} 首，"
                f"其余 {timed_out} 首未完成；可稍后重试或减少抽样段数/改用文字歌单。"
            )
        if failed:
            add_warning(f"音频匹配阶段有 {failed}/{total_items} 首异常，已保留其余歌曲结果；可稍后重试这些歌曲。")
    warnings = platform_warning(platform_errors, platforms)
    if warnings:
        # 不要覆盖前面已写入的覆盖率/失败分段 warning（平台报错只是补充说明）。
        existing = list(JOBS[job_id].get("warnings") or []) if job_id in JOBS else []
        for warning in warnings:
            if warning not in existing:
                existing.append(warning)
        update_job(job_id, warnings=existing)
    return results


async def build_audio_single_results(
    job_id: str,
    target: str,
    video: dict[str, Any],
    platforms: list[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    platforms = normalize_platforms(platforms)
    platform_names = " / ".join(PLATFORM_SHORT_NAMES[p] for p in platforms)
    def on_progress(msg: str) -> None:
        if msg:
            update_job(job_id, stage="recognizing", message=msg, progress=45)

    if os.environ.get("BILISONG_MOBILE") == "1":
        update_job(job_id, stage="recognizing", message="正在下载并解码音频，提取网易云音频指纹…", progress=25)
    else:
        update_job(job_id, stage="recognizing", message="正在下载音频并进行多引擎识曲 + 波形验真，约需 30–60 秒…", progress=25)
        update_job(job_id, message="正在识曲，请耐心等待（首次识别需要下载并解码音频）…")
    report = await recognize_single(target, on_progress=on_progress)
    queries, evidence = extract_audio_queries(report)

    update_job(job_id, stage="matching", message=f"识曲完成，正在 {platform_names} 检索候选曲目…", progress=80)
    cands: list[dict[str, Any]] = []
    platform_errors: dict[str, str] = {}
    details: dict[str, dict[str, Any]] = {}
    for q in queries[:6]:
        results = await search_all_platforms(
            q, platforms, limit=5, platform_errors=platform_errors, platform_details=details
        )
        for cc in results:
            if cc["track_id"] and all(x["key"] != cc["key"] for x in cands):
                # 内层 search_all_platforms 可能做了清洗/改写查询词，保留其记录的实际检索词。
                cc.setdefault("searched_query", q)
                cands.append(cc)
    # 精确网易云指纹命中始终优先放在候选最前（选了网易云时），即使其他平台也有结果；
    # 不能让 QQ 搜索命中把真正的原曲挤到后面或丢掉。
    exact_audio: list[dict[str, Any]] = []
    if "netease" in platforms:
        for c in report.get("fingerprint_candidates") or []:
            if c.get("source") == "ncm" and str(c.get("track_id") or "").isdigit():
                candidate = clean_candidate({
                    "id": int(c["track_id"]),
                    "name": c.get("title") or "",
                    "artists": c.get("artist") or "",
                    "album": c.get("album") or "",
                    "duration_ms": 0,
                    "fee": 0,
                }, "netease")
                if all(x["key"] != candidate["key"] for x in exact_audio):
                    exact_audio.append(candidate)
    exact_keys = {c["key"] for c in exact_audio}
    remaining_cands = [c for c in cands if c["key"] not in exact_keys]

    def audio_match_target() -> tuple[str, str]:
        """取最可信的识曲目标，用于把跨平台候选按歌名/歌手相关度排序。"""
        fallback_title = ""
        winner_info = report.get("winner")
        if isinstance(winner_info, dict):
            w_title = str(winner_info.get("candidate_title") or "").strip()
            w_artist = str(winner_info.get("candidate_artist") or "").strip()
            if w_title and not is_placeholder_artist(w_artist):
                return w_title, w_artist
            fallback_title = w_title
        for fp in report.get("fingerprint_candidates") or []:
            if not isinstance(fp, dict) or fp.get("source") != "ncm":
                continue
            f_title = str(fp.get("title") or "").strip()
            f_artist = str(fp.get("artist") or "").strip()
            if f_title and not is_placeholder_artist(f_artist):
                return f_title, f_artist
            if f_title and not fallback_title:
                fallback_title = f_title
        return fallback_title, ""

    target_title, target_artist = audio_match_target()
    if target_title:
        # 识曲结果可能来自多个线索词；平台返回顺序不等于相关度，若不排序，
        # 第一个同名翻唱就可能成为默认候选。稳定排序只调整顺序，不丢弃任何平台候选。
        def _audio_candidate_rank(candidate: dict[str, Any]) -> float:
            value = candidate_relevance(
                candidate, target_title, target_artist, relaxed=True
            )
            return value if value is not None else -1.0

        remaining_cands.sort(key=_audio_candidate_rank, reverse=True)
    cands = exact_audio + remaining_cands
    found_platforms = {c.get("platform") for c in cands}
    platform_errors = {p: e for p, e in platform_errors.items() if p not in found_platforms}
    warnings = platform_warning(platform_errors, platforms)
    if warnings and job_id in JOBS:
        existing = list(JOBS[job_id].get("warnings") or [])
        for warning in warnings:
            if warning not in existing:
                existing.append(warning)
        update_job(job_id, warnings=existing)

    source = report.get("source") or {}
    winner = report.get("winner") or {}
    verdict = report.get("verdict") or ""
    if not queries and not (report.get("fingerprint_candidates") or []):
        # 音频指纹没有任何命中时不造一首“视频标题”假歌，否则用户会看到“识别到 1 首但 0 候选”。
        return [], {
            "verdict": verdict,
            "winner": winner,
            "queries": [],
            "evidence": evidence[:8],
            "source": {k: source.get(k) for k in ("title", "uploader", "duration_seconds", "tags", "bgm_tags")},
            "suggested_queries": report.get("suggested_queries") or [],
            "fingerprint_count": len(report.get("fingerprint_candidates") or []),
        }
    start_seconds = source.get("url_timestamp_seconds")
    query_title = winner.get("candidate_title") or (queries[0] if queries else video.get("title") or "")
    query_artist = winner.get("candidate_artist") or ""
    if is_placeholder_artist(query_artist):
        query_artist = ""
    confidence = "audio_verified" if verdict in ("VERIFIED_MASTER", "VERIFIED_MODIFIED") else ("audio_match" if verdict else "audio_fallback")
    item = {
        "index": 1,
        "time": format_timestamp(start_seconds) if start_seconds is not None else None,
        "start_seconds": start_seconds,
        "end_seconds": None,
        "query_title": query_title,
        "query_artist": query_artist,
        "query": (queries[0] if queries else query_title),
        "recognized_by": "audio_single",
        "confidence": confidence,
        "evidence": "；".join(evidence[:4]) or f"识曲判定：{verdict}",
        "candidates": cands,
        "default_track_id": cands[0]["id"] if cands else None,
        "default_key": cands[0]["key"] if cands else None,
        "platform_info": platform_info_for(cands, platforms, platform_errors, details),
        "occurrences": [start_seconds] if start_seconds is not None else [],
        "audio_queries": queries,
        "resona_verdict": verdict,
        "resona_winner": winner,
    }
    report_summary = {
        "verdict": verdict,
        "winner": winner,
        "queries": queries,
        "evidence": evidence[:8],
        "source": {k: source.get(k) for k in ("title", "uploader", "duration_seconds", "tags", "bgm_tags")},
        "suggested_queries": report.get("suggested_queries") or [],
        "fingerprint_count": len(report.get("fingerprint_candidates") or []),
    }
    return [item], report_summary


def choose_audio_strategy(video: dict[str, Any], requested: str) -> str:
    if requested == "single":
        return "single"
    if requested == "tracklist":
        return "tracklist"
    duration = float(video.get("duration") or 0)
    title = (video.get("title") or "").lower()
    compilation_words = ("盘点", "合集", "歌单", "串烧", "小时", "top", "playlist", "mix", "精选", "合集")
    if duration <= 480 and not any(w in title for w in compilation_words):
        return "single"
    if duration <= 120:
        return "single"
    return "tracklist"


# ---------------------------------------------------------------------------
# 后台任务
# ---------------------------------------------------------------------------
async def _timed(awaitable: Any, seconds: float, label: str) -> Any:
    try:
        return await asyncio.wait_for(awaitable, timeout=seconds)
    except asyncio.TimeoutError as exc:
        raise RuntimeError(f"{label}超时（超过 {seconds:.0f} 秒），任务已自动停止，请重试或改用文字歌单。") from exc


class _NoJobSlot:
    """已拿到任务槽的调用方使用，避免在 _execute_job 内重复 acquire 造成自锁。"""

    async def __aenter__(self) -> "_NoJobSlot":
        return self

    async def __aexit__(self, *exc_info: Any) -> bool:
        return False


async def _execute_job(job_id: str, started: float, acquire_slot: bool = True) -> None:
    job = JOBS[job_id]
    platforms = normalize_platforms(job.get("platforms"))
    platform_names = " / ".join(PLATFORM_SHORT_NAMES[p] for p in platforms)
    slot = JOB_SEMAPHORE if acquire_slot else _NoJobSlot()
    async with slot:
        update_job(job_id, status="running", stage="fetching", message="正在获取 B 站视频信息…", progress=2)
        info = await _timed(fetch_video_info(job["input"]), 25, "获取视频信息")
        video = {
            "bvid": info["bvid"],
            "aid": info["aid"],
            "title": info["title"],
            "pic": info["pic"],
            "owner": info["owner"],
            "duration": info["duration"],
            "tname": info.get("tname") or "",
            "desc": (info.get("desc") or "")[:3000],
            "pages": info.get("pages") or [],
            "url": f"https://www.bilibili.com/video/{info['bvid']}/",
        }
        update_job(job_id, video=video, progress=6, stage="parsing", message="正在读取简介、置顶评论、热评与分P标题中的歌单…")
        parsed = parse_from_video(info)

        requested_mode = job.get("mode") or "smart"
        requested_strategy = job.get("audio_strategy") or "auto"
        mode_used = "text" if (requested_mode == "text" or (requested_mode == "smart" and parsed["songs"])) else "audio"
        if requested_mode == "text" and not parsed["songs"]:
            raise RuntimeError("没有在简介、置顶评论、热评或分P标题里找到可解析的歌单。请改用“智能”或“音频识别”，或手动把歌单文字贴到输入框旁的解析入口。")

        update_job(
            job_id,
            mode_used=mode_used,
            parse_info={
                "source": parsed.get("source"),
                "source_label": parsed.get("source_label"),
                "timed_count": parsed.get("timed_count", 0),
                "song_count": len(parsed.get("songs") or []),
                "sources": parsed.get("sources") or [],
                "comment_note": info.get("comment_note") or "",
            },
        )

        async def run_audio_phase() -> tuple[list[dict[str, Any]], str, list[str]]:
            strategy = choose_audio_strategy(video, requested_strategy)
            update_job(job_id, audio_strategy_used=strategy)
            # 多 P 视频按用户链接里的 ?p= 选择对应分 P 的音频，而不是永远取第 1 P。
            page = extract_page(job.get("input") or "")
            audio_target = info["bvid"] if page <= 1 else f"{info['bvid']}?p={page}"
            # 音频阶段只能用总任务预算里剩下的时间，避免 fetch+text+audio 叠加超过总超时被硬截断。
            remaining = max(45.0, JOB_TIMEOUT_SECONDS - (time.time() - started) - 12.0)
            if strategy == "single":
                audio_results, summary = await _timed(
                    build_audio_single_results(job_id, audio_target, video, platforms),
                    min(150.0, remaining),
                    "音频识别与匹配",
                )
                job["audio_summary"] = summary
                if audio_results:
                    audio_message = f"完成：已识别音频并检索 {platform_names} 候选曲目，请核对歌名/歌手"
                    audio_warnings = [
                        "音频识别会给出多个可能的版本，请优先核对歌名与歌手，确认无误后再保存。"
                    ]
                else:
                    audio_message = "完成：音频识别没有命中歌曲，未找到可匹配的候选"
                    audio_warnings = [
                        "音频指纹未命中（已尝试多个时间片段）；若视频是前奏、口播或纯音乐，可改用文字歌单，或手动粘贴歌单文字。"
                    ]
            else:
                duration = float(video.get("duration") or 0)
                scan = job.get("scan") or "quick"
                plan = plan_audio_coverage(
                    duration,
                    scan,
                    strategy,
                    requested_max_segments=job.get("max_segments"),
                )
                max_segments = int(plan["max_segments"])
                audio_timeout = min(AUDIO_PHASE_TIMEOUT_SECONDS, remaining)
                time_budget_seconds = max(10.0, audio_timeout - AUDIO_PHASE_SAFETY_MARGIN_SECONDS)
                audio_results = await _timed(
                    build_audio_tracklist_results(
                        job_id,
                        audio_target,
                        video,
                        max_segments,
                        platforms,
                        plan=plan,
                        time_budget_seconds=time_budget_seconds,
                    ),
                    audio_timeout,
                    "音频抽样扫描与匹配",
                )
                audio_message = f"完成：音频抽样命中 {len(audio_results)} 首歌，已匹配 {platform_names} 候选"
                audio_warnings = [
                    "音频仅在文字歌单为空时作为兜底；本次按全片均匀抽样，可能漏歌或把不同版本识别成同一首。"
                ]
                if plan.get("is_long"):
                    fingerprint_seconds = float(plan.get("fingerprint_window_seconds") or 12.0)
                    scan_key = str(plan.get("scan") or "quick")
                    if scan_key == "quick":
                        retry_hint = "可改用“标准”或“细致”抽样，或粘贴文字歌单"
                    elif scan_key == "standard":
                        retry_hint = "可改用“细致”抽样，或粘贴文字歌单"
                    else:
                        retry_hint = "可重试、增多识别次数，或粘贴文字歌单"
                    audio_warnings.append(
                        f"长视频已自适应抽样 {plan['segment_count']} 段"
                        f"（约每 {float(plan['step_seconds']):.0f} 秒取一段、每段约 {fingerprint_seconds:.0f} 秒）；"
                        f"若仍有漏歌，{retry_hint}。"
                    )
                elif duration > 0 and max_segments < 18:
                    audio_warnings.append(
                        f"本次只抽样 {plan['segment_count']} 段以减少等待；如果漏歌，"
                        "可改用“标准”或“完整”抽样，或粘贴文字歌单。"
                    )
            return audio_results, audio_message, audio_warnings

        if mode_used == "text":
            songs = parsed["songs"]
            parsed_label = parsed.get("source_label") or "视频文字"
            update_job(job_id, progress=12, stage="matching", message=f"从「{parsed_label}」解析到 {len(songs)} 首歌，正在匹配 {platform_names}…")
            budget_token = _TEXT_PHASE_BUDGET.set(140.0)
            try:
                # 文字匹配内部 140s 收尾保留已完成的歌，外层 150s 只是最后保险。
                results = await _timed(build_text_results(job_id, parsed, video, platforms), 150, "文字歌单匹配")
            finally:
                _TEXT_PHASE_BUDGET.reset(budget_token)
            done_message = f"完成：从「{parsed_label}」解析到 {len(results)} 首歌，已匹配 {platform_names} 候选"
            warnings = list(job.get("warnings") or [])
            missing_count = sum(1 for item in results if not item.get("candidates"))
            if requested_mode == "smart" and results and 0 < missing_count < len(results):
                warnings.append(
                    f"智能模式提示：文字歌单有 {missing_count}/{len(results)} 首未匹配到候选；已保留文字匹配结果，"
                    "可对未匹配歌曲点「搜其他版本」，或改用音频识别重试。"
                )
            # 智能模式兜底：文字歌单解析出来了却一首都没匹配到候选，自动改用音频识别，
            # 避免“输入 BV 后识别不到歌”只能靠用户手动切换音频模式。
            if requested_mode == "smart" and not any(item.get("candidates") for item in results):
                text_results = results
                warnings.append(
                    f"从「{parsed_label}」解析到 {len(results)} 首歌，但所选平台都没匹配到候选，已自动改用音频识别兜底。"
                )
                mode_used = "audio"
                update_job(
                    job_id,
                    mode_used="audio",
                    stage="recognizing",
                    progress=14,
                    message="文字歌单未匹配到候选，正在改用音频识别兜底…",
                )
                try:
                    results, done_message, audio_warnings = await run_audio_phase()
                    warnings.extend(audio_warnings)
                    for extra_warning in job.get("warnings") or []:
                        if extra_warning not in warnings:
                            warnings.append(extra_warning)
                except Exception as exc:
                    results = text_results
                    mode_used = "text"
                    update_job(job_id, mode_used="text")
                    done_message = f"完成：从「{parsed_label}」解析到 {len(results)} 首歌，已匹配 {platform_names} 候选"
                    warnings.append(f"音频兜底识别失败（{exc}），已保留文字歌单匹配结果。")
        else:
            results, done_message, audio_warnings = await run_audio_phase()
            warnings = list(job.get("warnings") or []) + audio_warnings

        if not results:
            warnings.append("未匹配到任何曲目。可尝试「重新匹配」、提高音频抽样强度，或确认视频中有可识别的歌曲。")

        elapsed = round(time.time() - started, 1)
        update_job(
            job_id,
            status="done",
            stage="done",
            progress=100,
            message=done_message,
            songs=results,
            platform_info=aggregate_platform_info(results, platforms),
            warnings=warnings,
            elapsed_seconds=elapsed,
            finished_at=now_text(),
        )
        save_history(job)
        print(f"[job {job_id}] done in {elapsed}s: {len(results)} songs; mode={mode_used}; platforms={platforms}")


async def _run_job(job_id: str) -> None:
    job = JOBS[job_id]
    started = time.time()
    update_job(job_id, message="排队中，等待空闲任务槽…")
    try:
        async with JOB_SEMAPHORE:
            # 任务总超时只计算真正开始执行后的时间，排队等待不挤占识别/匹配预算。
            started = time.time()
            await asyncio.wait_for(
                _execute_job(job_id, started, acquire_slot=False),
                timeout=JOB_TIMEOUT_SECONDS,
            )
    except asyncio.CancelledError:
        elapsed = round(time.time() - started, 1)
        update_job(
            job_id,
            status="cancelled",
            stage="cancelled",
            message="任务已取消",
            error=None,
            elapsed_seconds=elapsed,
            finished_at=now_text(),
        )
        save_history(job)
        print(f"[job {job_id}] cancelled after {elapsed}s")
        raise
    except asyncio.TimeoutError:
        elapsed = round(time.time() - started, 1)
        message = f"任务总时长超过 {JOB_TIMEOUT_SECONDS:.0f} 秒，已自动停止，请重试或改用文字歌单。"
        update_job(
            job_id,
            status="error",
            stage="error",
            error=message,
            message=message,
            elapsed_seconds=elapsed,
            finished_at=now_text(),
        )
        save_history(job)
        print(f"[job {job_id}] TIMEOUT after {elapsed}s")
    except Exception as exc:
        elapsed = round(time.time() - started, 1)
        raw_reason = str(exc).strip()
        reason = raw_reason or repr(exc)
        # 有些底层异常只带了阶段前缀（例如“下载音频失败：”）却没有原因，直接拼到
        # “识别失败：”后面会变成用户看不懂的空白冒号；补一句可操作的兜底说明。
        if raw_reason.endswith(("：", ":")):
            reason = raw_reason + "未返回具体原因，请检查网络后重试。"
        update_job(job_id, status="error", stage="error", error=reason, message=f"识别失败：{reason}", elapsed_seconds=elapsed, finished_at=now_text())
        save_history(job)
        print(f"[job {job_id}] ERROR: {exc}")
    finally:
        if job.get("status") in ("done", "error", "cancelled"):
            TASKS.pop(job_id, None)


# ---------------------------------------------------------------------------
# FastAPI
# ---------------------------------------------------------------------------
app = FastAPI(title=APP_NAME, version=APP_VERSION)
app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")


@app.get("/download/apk")
async def download_android_apk() -> FileResponse:
    """下载最新的安卓安装包。"""
    apk = latest_android_apk()
    if apk is None:
        raise HTTPException(status_code=404, detail="安卓安装包尚未构建")
    return FileResponse(
        apk,
        media_type="application/vnd.android.package-archive",
        filename=apk.name,
        headers={"Cache-Control": "no-store"},
    )


@app.middleware("http")
async def mobile_access_guard(request: Request, call_next):
    """局域网设备访问 API 需要手机访问码；电脑回环访问保持不变。"""
    path = request.url.path
    loopback = client_is_loopback(request)
    if not loopback and path in ("/docs", "/redoc", "/openapi.json"):
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    if path.startswith("/api/"):
        if path == "/api/health":
            return await call_next(request)
        if path.startswith("/api/mobile/"):
            if not loopback:
                return JSONResponse(status_code=403, content={"detail": "手机连接信息只能在电脑端查看"})
            return await call_next(request)
        if not loopback:
            supplied = (
                request.headers.get(MOBILE_HEADER_NAME)
                or request.cookies.get(MOBILE_COOKIE_NAME)
                or ""
            )
            if not mobile_key_matches(supplied):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "手机访问码无效或已过期，请在电脑端右上角打开「下载手机版」→「用手机浏览器打开电脑版」重新获取链接"},
                )
            response = await call_next(request)
            # 网页里 <img> 等请求无法自定义 Header，所以同时种一个 HttpOnly Cookie。
            if request.cookies.get(MOBILE_COOKIE_NAME) != mobile_access_key():
                set_mobile_cookie(response)
            return response
    return await call_next(request)


class AnalyzeRequest(BaseModel):
    input: str = Field(min_length=1, max_length=3000)
    mode: str = "smart"  # smart | text | audio
    scan: str = "quick"  # quick | standard | full
    audio_strategy: str = "auto"  # auto | single | tracklist
    # 上限放宽到音频覆盖计划的全局安全上限；长视频会在
    # plan_audio_coverage 内再按音频阶段耗时预算二次 clamp。
    max_segments: Optional[int] = Field(default=None, ge=1, le=AUDIO_COVERAGE_MAX_SEGMENTS)
    platforms: list[str] = Field(default_factory=lambda: list(PLATFORMS))


class CookieRequest(BaseModel):
    cookie: str = Field(min_length=1, max_length=10000)


class SearchRequest(BaseModel):
    q: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=5, ge=1, le=10)


class SaveRequest(BaseModel):
    platform: str = "netease"  # netease | qq | kugou
    track_ids: list[int | str] = Field(default_factory=list)
    tracks: list[dict[str, Any]] = Field(default_factory=list)
    playlist_id: Optional[int | str] = None
    new_playlist_name: Optional[str] = None
    cover_url: Optional[str] = None


@app.get("/")
async def index(request: Request) -> FileResponse:
    loopback = client_is_loopback(request)
    user_agent = request.headers.get("user-agent", "")
    if not loopback or MOBILE_UA_RE.search(user_agent):
        response = mobile_page_response()
        supplied_key = request.query_params.get("key", "")
        if not loopback and supplied_key and mobile_key_matches(supplied_key):
            set_mobile_cookie(response)
        return response
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/m")
async def mobile_page(request: Request) -> FileResponse:
    loopback = client_is_loopback(request)
    response = mobile_page_response()
    supplied_key = request.query_params.get("key", "")
    if not loopback and supplied_key and mobile_key_matches(supplied_key):
        set_mobile_cookie(response)
    return response


@app.get("/manifest.webmanifest")
async def web_app_manifest(request: Request) -> JSONResponse:
    """主屏幕启动时也带上访问码，避免 PWA 独立存储里没有 key 而 401。"""
    manifest = json.loads((ROOT / "static" / "manifest.webmanifest").read_text(encoding="utf-8"))
    supplied = request.query_params.get("key") or request.cookies.get(MOBILE_COOKIE_NAME) or ""
    if mobile_key_matches(supplied):
        manifest["start_url"] = f"/m?key={mobile_access_key()}"
    return JSONResponse(manifest, media_type="application/manifest+json", headers={"Cache-Control": "no-store"})


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "app": APP_NAME, "version": APP_VERSION, "time": now_text()}


@app.post("/api/session")
async def mobile_session() -> dict[str, Any]:
    return {"ok": True}


@app.get("/api/mobile/info")
async def mobile_info(request: Request) -> dict[str, Any]:
    key = mobile_access_key()
    port = request.url.port or 8765
    ips = get_lan_ips()
    if not ips:
        return {
            "ok": False,
            "message": "未检测到局域网地址，请确认电脑已连接 Wi-Fi 或网线",
            "ips": [],
            "port": port,
        }
    primary = ips[0]
    base_url = f"http://{primary}:{port}"
    url = f"{base_url}/m?key={key}"
    return {
        "ok": True,
        "url": url,
        "base_url": base_url,
        "port": port,
        "ips": ips,
        "qr": make_qr_data_url(url),
    }


@app.get("/api/mobile/apk")
async def mobile_apk_info(request: Request) -> dict[str, Any]:
    """返回最新手机版安装包信息，以及公网或局域网扫码下载二维码。"""
    info = latest_android_apk_info()
    if not info.get("ok"):
        return info
    port = request.url.port or 8765
    ips = get_lan_ips()
    local_url = f"http://{ips[0]}:{port}/download/apk" if ips else ""
    public_url = public_apk_url()
    download_url = public_url or local_url
    info.update({
        "ips": ips,
        "port": port,
        "local_url": local_url,
        "public_url": public_url,
        "download_url": download_url,
        "download_qr": "",
        "qr_mode": "public" if public_url else ("lan" if local_url else ""),
    })
    if download_url:
        try:
            info["download_qr"] = make_qr_data_url(download_url)
        except Exception:
            info["download_qr"] = ""
    return info


@app.post("/api/analyze")
async def analyze(req: AnalyzeRequest) -> dict[str, Any]:
    text = req.input.strip()
    if not text:
        raise HTTPException(status_code=400, detail="请输入 B 站视频链接或 BV 号")
    if req.mode not in ("smart", "text", "audio"):
        raise HTTPException(status_code=400, detail="mode 只能是 smart / text / audio")
    if req.scan not in ("quick", "standard", "full"):
        raise HTTPException(status_code=400, detail="scan 只能是 quick / standard / full")
    if req.audio_strategy not in ("auto", "single", "tracklist"):
        raise HTTPException(status_code=400, detail="audio_strategy 只能是 auto / single / tracklist")
    try:
        platforms = normalize_platforms(req.platforms)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        bvid = await extract_bvid(text)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    job_id = uuid.uuid4().hex[:12]
    job: dict[str, Any] = {
        "id": job_id,
        "created_at": now_text(),
        "input": text,
        "bvid": bvid,
        "mode": req.mode,
        "scan": req.scan,
        "audio_strategy": req.audio_strategy,
        "max_segments": req.max_segments,
        "platforms": platforms,
        "status": "queued",
        "stage": "queued",
        "progress": 0,
        "message": "已加入队列…",
        "video": None,
        "songs": [],
        "warnings": [],
        "error": None,
    }
    # 控制内存中的任务数量
    if len(JOBS) > 60:
        for old_id in sorted(JOBS, key=lambda k: JOBS[k].get("created_at", ""))[:20]:
            if JOBS[old_id].get("status") in ("done", "error", "cancelled"):
                JOBS.pop(old_id, None)
    JOBS[job_id] = job
    TASKS[job_id] = asyncio.create_task(_run_job(job_id))
    return {"job_id": job_id, "bvid": bvid}


def _job_history_path(job_id: str) -> Path:
    """只允许真实的任务 ID，并确保历史文件位于 HISTORY_DIR 内。"""
    if not re.fullmatch(r"[0-9A-Za-z_-]{1,64}", job_id):
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    try:
        history_root = HISTORY_DIR.resolve()
        history = (HISTORY_DIR / f"{job_id}.json").resolve()
    except (OSError, RuntimeError) as exc:
        raise HTTPException(status_code=404, detail="任务不存在或已过期") from exc
    if history.parent != history_root:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    return history


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str) -> dict[str, Any]:
    history = _job_history_path(job_id)
    job = JOBS.get(job_id)
    if job:
        return job_public_view(job)
    if history.is_file():
        return read_json(history, {})
    raise HTTPException(status_code=404, detail="任务不存在或已过期")


@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: str) -> dict[str, Any]:
    """取消排队或进行中的识别任务；已完成的任务原样返回。"""
    history = _job_history_path(job_id)
    job = JOBS.get(job_id)
    if not job:
        if history.is_file():
            return read_json(history, {})
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    if job.get("status") in ("done", "error", "cancelled"):
        return job_public_view(job)
    update_job(
        job_id,
        status="cancelled",
        stage="cancelled",
        message="任务已取消",
        error=None,
        finished_at=now_text(),
    )
    task = TASKS.get(job_id)
    if task and not task.done():
        task.cancel()
    save_history(job)
    return job_public_view(job)


@app.post("/api/parse-text")
async def parse_text(req: dict[str, Any]) -> dict[str, Any]:
    """手动粘贴歌单文字并匹配，适合评论区里没有解析到的歌单。"""
    text = str(req.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="请粘贴歌单文字，每行一首，可带时间戳")
    try:
        platforms = normalize_platforms(req.get("platforms"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    from backend.parser import parse_song_list
    songs = parse_song_list(text)
    if not songs:
        return {"songs": [], "warnings": [], "platforms": platforms}
    sem = asyncio.Semaphore(4)
    platform_errors: dict[str, str] = {}

    async def one(i: int, s: dict[str, Any]) -> dict[str, Any]:
        artist = "" if is_placeholder_artist(s.get("artist")) else (s.get("artist") or "")
        details: dict[str, dict[str, Any]] = {}
        async with sem:
            cands = await search_all_platforms(
                s["query"],
                platforms,
                limit=5,
                platform_errors=platform_errors,
                title=s["title"],
                artist=artist,
                platform_details=details,
                expand_queries=True,
            )
        return {
            "index": i + 1,
            "time": s.get("time"),
            "start_seconds": s.get("time_seconds"),
            "end_seconds": None,
            "query_title": s["title"],
            "query_artist": artist,
            "query": s.get("query") or s["title"],
            "recognized_by": "text",
            "confidence": "text_playlist",
            "evidence": "来自：手动粘贴的歌单文字",
            "candidates": cands,
            "default_track_id": cands[0]["id"] if cands else None,
            "default_key": cands[0]["key"] if cands else None,
            "platform_info": platform_info_for(cands, platforms, platform_errors, details),
            "occurrences": [s["time_seconds"]] if s.get("time_seconds") is not None else [],
        }

    matched_songs = list(await asyncio.gather(*[one(i, s) for i, s in enumerate(songs)]))
    return {
        "songs": matched_songs,
        "warnings": platform_warning(platform_errors, platforms),
        "platform_info": aggregate_platform_info(matched_songs, platforms),
        "platforms": platforms,
    }


@app.get("/api/search")
async def search_api(
    q: str = Query(min_length=1, max_length=200),
    limit: int = Query(default=5, ge=1, le=10),
    platform: str | None = Query(default=None),
    platforms: str | None = Query(default=None),
) -> dict[str, Any]:
    try:
        selected = normalize_platforms(platforms if platforms is not None else platform)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    platform_errors: dict[str, str] = {}
    results = await search_all_platforms(
        q,
        selected,
        limit=limit,
        platform_errors=platform_errors,
        expand_queries=True,
    )
    return {
        "results": results,
        "platforms": selected,
        "warnings": platform_warning(platform_errors, selected),
    }


@app.get("/api/netease/status")
async def netease_status() -> dict[str, Any]:
    status = await ncm_client.get_login_status()
    status.setdefault("platform", "netease")
    return status


@app.post("/api/netease/qr")
async def netease_qr() -> dict[str, Any]:
    try:
        return await ncm_client.create_qr_login()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/netease/qr/{unikey}")
async def netease_qr_check(unikey: str) -> dict[str, Any]:
    try:
        return await ncm_client.check_qr_login(unikey)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/netease/cookie")
async def netease_cookie(req: CookieRequest) -> dict[str, Any]:
    try:
        return await ncm_client.login_with_cookie(req.cookie)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/netease/logout")
async def netease_logout() -> dict[str, Any]:
    ncm_client.logout()
    return {"ok": True}


@app.get("/api/netease/playlists")
async def netease_playlists() -> dict[str, Any]:
    try:
        items = await ncm_client.list_user_playlists()
        return {"playlists": items}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/netease/save")
async def netease_save(req: SaveRequest) -> dict[str, Any]:
    ids: list[int] = []
    for value in req.track_ids:
        try:
            numeric = int(str(value).split(":")[-1])
        except (TypeError, ValueError):
            continue
        if numeric > 0 and numeric not in ids:
            ids.append(numeric)
    if not ids:
        raise HTTPException(status_code=400, detail="没有选中任何歌曲")
    if len(ids) > 500:
        raise HTTPException(status_code=400, detail="一次最多保存 500 首")

    async def do_save() -> dict[str, Any]:
        status = await ncm_client.get_login_status()
        if not status.get("logged_in"):
            raise RuntimeError("请先点击右上角「连接网易云」，扫码或填写 Cookie 登录")
        if req.playlist_id is not None:
            result = await ncm_client.add_tracks_to_playlist(int(req.playlist_id), ids)
            return result
        if not (req.new_playlist_name or "").strip():
            raise RuntimeError("请选择已有歌单，或填写新歌单名称")
        cover_bytes = None
        cover_content_type = ""
        if req.cover_url:
            try:
                cover_bytes, cover_content_type = await fetch_image_bytes(req.cover_url)
            except Exception as exc:
                print(f"[cover] 下载封面失败: {exc}")
        result = await ncm_client.create_playlist(
            req.new_playlist_name.strip(), ids, cover_bytes, cover_content_type
        )
        return result

    try:
        return await do_save()
    except HTTPException:
        raise
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=504, detail="保存到网易云超时，请检查网络或稍后重试") from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _save_tracks_payload(req: SaveRequest, expected_platform: str) -> list[dict[str, Any]]:
    tracks: list[dict[str, Any]] = []
    for item in req.tracks:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        item_platform = str(item.get("platform") or expected_platform).strip().lower()
        if item_platform != expected_platform:
            raise HTTPException(
                status_code=400,
                detail=f"选中的歌曲不是{PLATFORM_NAMES[expected_platform]}版本，请切换到对应平台后再保存",
            )
        if not str(item.get("track_id") or item.get("id") or "").strip():
            raise HTTPException(status_code=400, detail="选中的歌曲缺少平台 ID，请重新匹配后再保存")
        track: dict[str, Any] = {
            "name": name,
            "artists": str(item.get("artists") or "").strip(),
            "album": str(item.get("album") or "").strip(),
            "platform": expected_platform,
        }
        for field in (
            "id", "track_id", "type", "mid", "album_id", "hash", "mix_song_id",
            "filename", "duration_ms", "fee", "mv_id", "audio_id",
        ):
            if item.get(field) not in (None, ""):
                track[field] = item[field]
        tracks.append(track)
        if len(tracks) >= 500:
            break
    return tracks


def _save_request_options(req: SaveRequest) -> tuple[str | None, str | None]:
    playlist_id = str(req.playlist_id).strip() if req.playlist_id is not None else None
    new_name = (req.new_playlist_name or "").strip() or None
    if req.playlist_id is not None and playlist_id == "":
        playlist_id = None
    if not playlist_id and not new_name:
        raise HTTPException(status_code=400, detail="请选择已有歌单，或填写新歌单名称")
    return playlist_id, new_name


@app.get("/api/qq/status")
async def qq_status() -> dict[str, Any]:
    return qq_client.get_login_status()


@app.post("/api/qq/qr")
async def qq_qr() -> dict[str, Any]:
    try:
        return await qq_client.create_qr_login()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/qq/qr/{key}")
async def qq_qr_check(key: str) -> dict[str, Any]:
    try:
        return await qq_client.check_qr_login(key)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/qq/logout")
async def qq_logout() -> dict[str, Any]:
    qq_client.logout()
    return {"ok": True}


@app.get("/api/qq/playlists")
async def qq_playlists() -> dict[str, Any]:
    try:
        return {"playlists": await qq_client.list_playlists()}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/qq/save")
async def qq_save(req: SaveRequest) -> dict[str, Any]:
    tracks = _save_tracks_payload(req, "qq")
    if not tracks:
        raise HTTPException(status_code=400, detail="没有选中任何歌曲")
    playlist_id, new_name = _save_request_options(req)
    try:
        return await qq_client.save_tracks(tracks, playlist_id, new_name)
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=504, detail="保存到 QQ 音乐超时，请检查网络或稍后重试") from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/kugou/status")
async def kugou_status() -> dict[str, Any]:
    return kugou_client.get_login_status()


@app.post("/api/kugou/qr")
async def kugou_qr() -> dict[str, Any]:
    try:
        return await kugou_client.create_qr_login()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/kugou/qr/{key}")
async def kugou_qr_check(key: str) -> dict[str, Any]:
    try:
        return await kugou_client.check_qr_login()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/kugou/logout")
async def kugou_logout() -> dict[str, Any]:
    kugou_client.logout()
    return {"ok": True}


@app.get("/api/kugou/playlists")
async def kugou_playlists() -> dict[str, Any]:
    try:
        return {"playlists": await kugou_client.list_playlists()}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/kugou/save")
async def kugou_save(req: SaveRequest) -> dict[str, Any]:
    tracks = _save_tracks_payload(req, "kugou")
    if not tracks:
        raise HTTPException(status_code=400, detail="没有选中任何歌曲")
    playlist_id, new_name = _save_request_options(req)
    try:
        return await kugou_client.save_tracks(tracks, playlist_id, new_name)
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=504, detail="保存到酷狗概念版超时，请检查网络或稍后重试") from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _single_platform(value: Any) -> str:
    normalized = normalize_platforms([value])
    if len(normalized) != 1:
        raise ValueError("一次只能指定一个平台")
    return normalized[0]


@app.get("/api/history")
async def history_list(platform: str | None = Query(default=None)) -> dict[str, Any]:
    selected: str | None = None
    if platform:
        try:
            selected = _single_platform(platform)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    items: list[dict[str, Any]] = []
    files = sorted(HISTORY_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in files[:50]:
        job = read_json(path, None)
        if not isinstance(job, dict):
            continue
        video = job.get("video") or {}
        songs = job.get("songs") or []
        # 旧版任务只支持网易云；缺少平台字段时不能误算到另外两个平台。
        if job.get("platforms"):
            try:
                job_platforms = normalize_platforms(job.get("platforms"))
            except ValueError:
                job_platforms = ["netease"]
        else:
            job_platforms = ["netease"]
        if selected and selected not in job_platforms:
            continue
        items.append({
            "id": job.get("id") or path.stem,
            "created_at": job.get("created_at"),
            "finished_at": job.get("finished_at"),
            "status": job.get("status"),
            "bvid": job.get("bvid") or video.get("bvid"),
            "title": video.get("title") or "未获取到视频信息",
            "pic": video.get("pic") or "",
            "owner": video.get("owner") or "",
            "duration": video.get("duration") or 0,
            "count": len(songs),
            "mode_used": job.get("mode_used") or "",
            "platforms": job_platforms,
            "platform_names": [PLATFORM_NAMES[p] for p in job_platforms],
            "parse_source": (job.get("parse_info") or {}).get("source_label") or "",
            "error": job.get("error") or "",
            "songs_preview": [
                {"name": s.get("query_title") or "", "artists": s.get("query_artist") or ""}
                for s in songs[:3]
            ],
        })
    return {"items": items}


@app.get("/api/image")
async def image_proxy(url: str = Query(min_length=8, max_length=2000)) -> Response:
    try:
        content, content_type = await fetch_image_bytes(url)
        return Response(content=content, media_type=content_type or "image/jpeg", headers={"Cache-Control": "public, max-age=86400"})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"图片获取失败: {exc}") from exc


def pick_port(preferred: int = 8765) -> int:
    import socket
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("0.0.0.0", port))
                return s.getsockname()[1]
            except OSError:
                continue
    return preferred


def open_browser_later(url: str) -> None:
    def _open() -> None:
        time.sleep(1.0)
        try:
            webbrowser.open(url)
        except Exception:
            pass
    threading.Thread(target=_open, daemon=True).start()


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else pick_port(int(os.environ.get("BILISONG_PORT", "8765")))
    url = f"http://127.0.0.1:{port}"
    print("=" * 62)
    print(f"  {APP_NAME} v{APP_VERSION}")
    print(f"  访问地址：{url}")
    print("  手机访问：保持电脑和手机在同一 Wi-Fi，在电脑端右上角点「手机访问」扫码。")
    print("  关闭这个窗口即停止服务；首次打开建议用 Edge / Chrome。")
    print("=" * 62)
    if "--no-browser" not in sys.argv:
        open_browser_later(url)
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")


if __name__ == "__main__":
    main()
