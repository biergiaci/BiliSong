"""Android 端无 FFmpeg / Resona 的识曲实现：B 站音轨 + 网易云音频指纹。

只依赖 numpy、httpx、cryptography 与标准库；Android 上的音频解码由
``com.bilisong.mobile.AudioDecoder``（MediaCodec）完成。桌面测试环境可退化为 ffmpeg。
"""
from __future__ import annotations

import asyncio
import base64
import inspect
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
import uuid
import wave
import zlib
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

import httpx
import numpy as np
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from backend.bilibili import BILI_HEADERS, extract_bvid, extract_page

LEGAL_NCM_DURATIONS: tuple[int, ...] = (2, 3, 4, 6, 9, 12, 15)
_NCM_VERSION = b"hyai_1.2.0_client_1.0.0"
_NCM_AES_KEY = b"4B97221F27F02907"
_NCM_ENDPOINT = "https://interface.music.163.com/api/music/audio/match"
_NCM_MIN_REQUEST_GAP_SECONDS = 1.0
_NCM_THROTTLE_RETRY_DELAYS: tuple[float, ...] = (2.0, 5.0)
_NCM_MAX_SONG_DURATION_MS = 20 * 60 * 1000
_NCM_VARIANT_MARKERS: tuple[str, ...] = (
    "cover",
    "翻唱",
    "remix",
    "混音",
    "dj版",
    "伴奏",
    "纯音乐",
    "变速",
    "mashup",
    "mixset",
    "bounce set",
    "串烧",
    "歌单",
    "合集",
    "推荐",
    "精选",
    "梗指南",
)
_NCM_ORIGIN_COVER_PENALTIES: dict[int, float] = {0: 0.4, 1: 0.0, 2: 1.0, 3: 1.6}
_NCM_SAMPLE_RATE = 8000
_FFT_SIZE = 2048
_HOP_SIZE = 160
_MIN_BIN = 25
_MAX_BIN = 1023
_UPOS_MIRRORS: tuple[str, ...] = (
    "upos-sz-mirrorali.bilivideo.com",
    "upos-sz-mirror08c.bilivideo.com",
    "upos-sz-mirrorcos.bilivideo.com",
    "upos-sz-mirrorhw.bilivideo.com",
)
_PROBE_RANGE_BYTES = 65536
_PROBE_CONCURRENCY = 4
_DOWNLOAD_HARD_TIMEOUT_SECONDS = 300.0
_DOWNLOAD_RETRY_MIN_REMAINING_SECONDS = 5.0

ROOT = Path(__file__).resolve().parent.parent


def choose_legal_duration(actual_seconds: float) -> tuple[int, float]:
    """选择网易云接受的时长档位与对应目标长度（秒）。"""
    clamped = max(1.5, min(float(actual_seconds), 15.5))
    best_legal = min(LEGAL_NCM_DURATIONS, key=lambda d: (abs(d - clamped), -d))
    if abs(clamped - best_legal) <= 0.8:
        return best_legal, clamped
    return best_legal, float(best_legal)


def _slice_axis(arr: np.ndarray, start: int, length: int, axis: int) -> np.ndarray:
    slices = [slice(None)] * arr.ndim
    slices[axis] = slice(start, start + length)
    return arr[tuple(slices)]


def _max_filter_axis(arr: np.ndarray, size: int, axis: int) -> np.ndarray:
    """按轴做 edge 填充的滑动最大值，等价于 scipy maximum_filter(mode='nearest') 的奇数窗口。"""
    pad = size // 2
    pad_width = [(0, 0)] * arr.ndim
    pad_width[axis] = (pad, pad)
    padded = np.pad(arr, pad_width, mode="edge")
    n = arr.shape[axis]
    out = _slice_axis(padded, 0, n, axis).copy()
    for shift in range(1, size):
        np.maximum(out, _slice_axis(padded, shift, n, axis), out=out)
    return out


def _mean_filter_axis(arr: np.ndarray, size: int, axis: int) -> np.ndarray:
    """按轴做 edge 填充的滑动平均，等价于 scipy uniform_filter(mode='nearest')。"""
    pad = size // 2
    pad_width = [(0, 0)] * arr.ndim
    pad_width[axis] = (pad, pad)
    padded = np.pad(arr.astype(np.float64, copy=False), pad_width, mode="edge")
    cs = np.cumsum(padded, axis=axis, dtype=np.float64)
    zeros_shape = list(cs.shape)
    zeros_shape[axis] = 1
    cs = np.concatenate([np.zeros(zeros_shape, dtype=np.float64), cs], axis=axis)
    n = arr.shape[axis]
    window_sum = _slice_axis(cs, size, n, axis) - _slice_axis(cs, 0, n, axis)
    return (window_sum / float(size)).astype(np.float32)


def _compute_log_spectrogram(pcm_8k: np.ndarray) -> np.ndarray:
    if pcm_8k.size < _FFT_SIZE:
        pcm_8k = np.pad(pcm_8k, (0, _FFT_SIZE - pcm_8k.size))
    n_frames = 1 + (pcm_8k.size - _FFT_SIZE) // _HOP_SIZE
    if n_frames <= 0:
        return np.empty((0, _FFT_SIZE // 2 + 1), dtype=np.float32)

    n = np.arange(_FFT_SIZE, dtype=np.float32)
    window = (0.54 - 0.46 * np.cos(2.0 * np.pi * n / (_FFT_SIZE - 1))).astype(np.float32)
    stride = pcm_8k.strides[0]
    frames = np.lib.stride_tricks.as_strided(
        pcm_8k,
        shape=(n_frames, _FFT_SIZE),
        strides=(_HOP_SIZE * stride, stride),
    )
    windowed = frames * window[None, :]
    spec = np.fft.rfft(windowed, n=_FFT_SIZE, axis=1)
    mag = np.sqrt(np.maximum(spec.real.astype(np.float32) ** 2 + spec.imag.astype(np.float32) ** 2, 1e-24))
    log_spec = np.log(mag).astype(np.float32)
    log_spec -= float(np.mean(log_spec))
    return log_spec


def _extract_peaks(log_spec: np.ndarray) -> list[tuple[int, int, float]]:
    n_frames, n_bins = log_spec.shape
    if n_frames == 0 or n_bins <= _MAX_BIN:
        return []

    local_max = _max_filter_axis(_max_filter_axis(log_spec, 3, 0), 3, 1)
    is_local_max = (log_spec == local_max) & (log_spec > 0.0)
    bin_mask = np.zeros(n_bins, dtype=bool)
    bin_mask[_MIN_BIN : _MAX_BIN + 1] = True
    is_local_max &= bin_mask[None, :]

    neigh_mean = _mean_filter_axis(_mean_filter_axis(log_spec, 11, 0), 21, 1)
    passes_interference = (neigh_mean > 2.0) | ((log_spec - neigh_mean) > 1.0)

    rival_max = _max_filter_axis(_max_filter_axis(log_spec, 17, 0), 61, 1)
    survives_rival = log_spec >= rival_max
    candidate_mask = is_local_max & passes_interference & survives_rival

    peaks: list[tuple[int, int, float]] = []
    skip_next = False
    for frame_idx in range(n_frames):
        if skip_next:
            skip_next = False
            continue
        bins = np.flatnonzero(candidate_mask[frame_idx])
        if bins.size > 0:
            for bin_idx in bins:
                peaks.append((int(bin_idx), int(frame_idx), float(log_spec[frame_idx, bin_idx])))
            skip_next = True
    return peaks


def encode_fingerprint(pcm_8k: np.ndarray, duration_seconds: float) -> str:
    log_spec = _compute_log_spectrogram(pcm_8k.astype(np.float32, copy=False))
    peaks = _extract_peaks(log_spec)
    chunks: list[bytes] = [
        struct.pack("<I", len(_NCM_VERSION)),
        _NCM_VERSION,
        struct.pack("<Iff", 0, 0.0, float(duration_seconds)),
        b"FPVER",
        struct.pack("<I", len(_NCM_VERSION)),
        _NCM_VERSION,
        b"Peak",
        struct.pack("<I", len(peaks)),
    ]
    for bin_idx, frame_idx, val in peaks:
        chunks.append(struct.pack("<iif", bin_idx, frame_idx, val))
    raw_payload = b"".join(chunks)
    compressed = zlib.compress(raw_payload, level=6)
    padder = padding.PKCS7(128).padder()
    padded = padder.update(compressed) + padder.finalize()
    encryptor = Cipher(algorithms.AES(_NCM_AES_KEY), modes.ECB()).encryptor()
    encrypted = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(encrypted).decode("ascii")


def _resample_to_8k(pcm: np.ndarray, sample_rate: int) -> np.ndarray:
    pcm = np.asarray(pcm, dtype=np.float32)
    if sample_rate == _NCM_SAMPLE_RATE or pcm.size == 0:
        return pcm
    n_in = pcm.size
    n_out = max(1, int(round(n_in * _NCM_SAMPLE_RATE / float(sample_rate))))
    spectrum = np.fft.rfft(pcm)
    keep = min(spectrum.size, n_out // 2 + 1)
    resized = np.zeros(n_out // 2 + 1, dtype=spectrum.dtype)
    resized[:keep] = spectrum[:keep]
    out = np.fft.irfft(resized, n=n_out)
    return (out * (float(n_out) / float(n_in))).astype(np.float32)


def _read_wav_8k(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        sample_rate = wf.getframerate()
        channels = wf.getnchannels()
        sample_width = wf.getsampwidth()
        frames = wf.getnframes()
        raw = wf.readframes(frames)
    if sample_width == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sample_width == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sample_width == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        ints = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        ints = np.where(ints & 0x800000, ints - 0x1000000, ints)
        data = ints.astype(np.float32) / 8388608.0
    elif sample_width == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise RuntimeError(f"不支持的音频位深: {sample_width}")
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return _resample_to_8k(data, sample_rate)


def _ffmpeg_executable() -> str | None:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _ffmpeg_decode_command(
    exe: str, input_path: Path, output_path: Path, start_seconds: float, duration_seconds: float
) -> list[str]:
    return [
        exe,
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, float(start_seconds)):.3f}",
        "-t",
        f"{max(1.0, float(duration_seconds)):.3f}",
        "-i",
        str(input_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(_NCM_SAMPLE_RATE),
        "-sample_fmt",
        "s16",
        "-f",
        "wav",
        "-y",
        str(output_path),
    ]


def _decode_window(input_path: Path, output_path: Path, start_seconds: float, duration_seconds: float) -> None:
    """把压缩音频的指定窗口解码为 16-bit WAV；Android 走 MediaCodec，桌面走 ffmpeg。"""
    # Chaquopy 下 sys.platform 可能是 linux，用 Java 类是否可导入判断 Android。
    java_error = ""
    if os.environ.get("BILISONG_MOBILE") == "1":
        try:
            from com.bilisong.mobile import AudioDecoder  # type: ignore

            ok = AudioDecoder.decodeWindow(str(input_path), str(output_path), float(start_seconds), float(duration_seconds))
            if ok:
                return
            java_error = "解码器返回失败"
        except Exception as exc:  # noqa: BLE001
            java_error = f"{type(exc).__name__}: {str(exc).strip()[:120]}"
    exe = _ffmpeg_executable()
    if not exe:
        raise RuntimeError(f"手机音频解码器不可用，无法解码音轨（{java_error or '文件可能不是有效音频'}）")
    cmd = _ffmpeg_decode_command(exe, input_path, output_path, start_seconds, duration_seconds)
    proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()[:200]
        raise RuntimeError(f"ffmpeg 解码失败（{java_error + '；' if java_error else ''}{detail or proc.returncode}）")
    if not output_path.exists() or output_path.stat().st_size <= 44:
        raise RuntimeError(f"解码结果为空（{java_error or 'ffmpeg 未输出音频'}）")


_ORIGINAL_DECODE_WINDOW = _decode_window


async def _decode_window_cancellable(
    input_path: Path, output_path: Path, start_seconds: float, duration_seconds: float
) -> None:
    """桌面 ffmpeg 走可取消子进程；取消时 terminate/kill 并回收，避免临时目录被占用。"""
    if _decode_window is not _ORIGINAL_DECODE_WINDOW:
        # 测试或其他调用方替换了解码器，保持可 monkeypatch。
        result = _decode_window(input_path, output_path, start_seconds, duration_seconds)
        if inspect.isawaitable(result):
            await result
        return
    if os.environ.get("BILISONG_MOBILE") == "1":
        # Chaquopy 下没有 asyncio 子进程支持，Java MediaCodec 调用保持兼容路径。
        await asyncio.to_thread(_decode_window, input_path, output_path, start_seconds, duration_seconds)
        return
    exe = _ffmpeg_executable()
    if not exe:
        raise RuntimeError("手机音频解码器不可用，无法解码音轨（ffmpeg 未找到）")
    cmd = _ffmpeg_decode_command(exe, input_path, output_path, start_seconds, duration_seconds)
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await proc.communicate()
    except BaseException:
        if proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
        raise
    if proc.returncode != 0:
        detail = (stderr or b"").decode("utf-8", "replace").strip()[:200]
        raise RuntimeError(f"ffmpeg 解码失败（{detail or proc.returncode}）")
    if not output_path.exists() or output_path.stat().st_size <= 44:
        raise RuntimeError("解码结果为空（ffmpeg 未输出音频）")


def _short_exc(exc: Exception) -> str:
    name = type(exc).__name__
    if isinstance(exc, httpx.ConnectTimeout):
        return "连接超时"
    if isinstance(exc, httpx.ReadTimeout):
        return "读取超时"
    if isinstance(exc, httpx.ConnectError):
        return "连接被拒绝或网络不可达"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    text = str(exc).strip()
    return f"{name}: {text[:80]}" if text else name


def _host_of(url: str) -> str:
    return urlsplit(url).netloc or url[:40]


def _swap_host(url: str, host: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment))


def _add_unique(out: list[str], seen: set[str], url: Any) -> None:
    if not url or not isinstance(url, str):
        return
    if url not in seen:
        seen.add(url)
        out.append(url)


def _dash_audio_urls(dash: dict[str, Any]) -> list[str]:
    """第一梯队：DASH 纯音频流（体积最小），AAC 低码率优先，每条流带 baseUrl + backupUrl。"""
    audios = [a for a in (dash.get("audio") or []) if isinstance(a, dict)]

    def sort_key(a: dict[str, Any]) -> tuple[int, int]:
        codec = str(a.get("codecs") or a.get("code_type") or "")
        return (0 if codec.startswith("mp4a") else 1, int(a.get("bandwidth") or 0))

    urls: list[str] = []
    seen: set[str] = set()
    for audio in sorted(audios, key=sort_key):
        _add_unique(urls, seen, audio.get("baseUrl") or audio.get("base_url"))
        for backup in audio.get("backupUrl") or audio.get("backup_url") or []:
            _add_unique(urls, seen, backup)
    return urls


def _durl_urls(play_data: dict[str, Any]) -> tuple[list[str], int]:
    """第二梯队：html5 durl（含音轨的整段 MP4），原地址 + backup_url + upos 镜像换主机变体。

    DASH 音频常落在 mcdn:8082 / mountaintoys:4483 这类 P2P-CDN 非标端口，手机运营商网络
    经常封掉；html5 的 durl 走标准 443 端口的 upos 镜像，签名不绑主机，可换到其他 upos 镜像。
    """
    urls: list[str] = []
    seen: set[str] = set()
    size = 0
    for item in play_data.get("durl") or []:
        if not isinstance(item, dict):
            continue
        try:
            size += int(item.get("size") or 0)
        except (TypeError, ValueError):
            pass
        _add_unique(urls, seen, item.get("url"))
        for backup in item.get("backup_url") or item.get("backupUrl") or []:
            _add_unique(urls, seen, backup)
    for url in list(urls):
        host = (urlsplit(url).hostname or "").lower()
        if not host:
            continue
        for mirror in _UPOS_MIRRORS:
            if mirror != host:
                _add_unique(urls, seen, _swap_host(url, mirror))
    return urls, size


def _audition_tiers(play_data: dict[str, Any]) -> list[tuple[str, list[str], int]]:
    """尽量从 playurl 的 audition（试听片段）中提取音频地址。

    普通 UGC 通常没有 audition 字段，只有部分版权/付费音频会带试听片段；其结构可能是
    durl，也可能在 audition 内嵌 dash。这里只做防御性解析，字段缺失或类型不符时忽略，
    由调用方放到正常音频线路之后作为最后兜底。
    """
    dash = play_data.get("dash") if isinstance(play_data.get("dash"), dict) else {}
    holders: list[dict[str, Any]] = []
    for raw in (play_data.get("audition"), dash.get("audition")):
        if isinstance(raw, dict):
            holders.append(raw)
        elif isinstance(raw, list):
            holders.extend(item for item in raw if isinstance(item, dict))
    tiers: list[tuple[str, list[str], int]] = []
    seen_holders: set[int] = set()
    for holder in holders:
        if id(holder) in seen_holders:
            continue
        seen_holders.add(id(holder))
        inner_dash = holder.get("dash") if isinstance(holder.get("dash"), dict) else None
        dash_source = inner_dash if inner_dash is not None else (holder if holder.get("audio") else None)
        if dash_source:
            dash_urls = _dash_audio_urls(dash_source)
            if dash_urls:
                tiers.append(("audition", dash_urls, 0))
        durl_urls, size = _durl_urls(holder)
        if durl_urls:
            tiers.append(("audition", durl_urls, size))
    return tiers


async def _resolve_audio(target: str) -> dict[str, Any]:
    """解析 BV/URL 的 B 站音频流与基础信息。

    同时请求 DASH（纯音频，最小）、html5（标准端口 upos 整段 MP4）与普通 durl
    三条线路（后两条经常落在不同 upos 镜像上），返回按优先级排列的候选 URL 列表：
    DASH 在前，durl 兜底在后，audition 试听片段作为最后兜底。
    """
    bvid = await extract_bvid(target)
    page = extract_page(target)
    headers = dict(BILI_HEADERS)
    async with httpx.AsyncClient(timeout=25.0, headers=headers, trust_env=False) as client:
        view_resp = await client.get("https://api.bilibili.com/x/web-interface/view", params={"bvid": bvid})
        view_resp.raise_for_status()
        view_json = view_resp.json()
        if view_json.get("code") != 0:
            raise RuntimeError(f"获取视频信息失败: {view_json.get('message') or view_json.get('code')}")
        data = view_json.get("data") or {}
        pages = data.get("pages") or []
        page_duration = float(data.get("duration") or 0)
        cid = data.get("cid")
        if page > 1:
            if page > len(pages):
                raise RuntimeError(f"该视频没有第 {page} P（共 {len(pages)} P）")
            chosen_page = pages[page - 1]
            cid = chosen_page.get("cid") or cid
            page_duration = float(chosen_page.get("duration") or page_duration)
        if not cid:
            cid = pages[0].get("cid") if pages else None
        if not cid:
            raise RuntimeError("未找到视频播放分P信息")
        playurl = "https://api.bilibili.com/x/player/playurl"
        responses = await asyncio.gather(
            client.get(
                playurl,
                params={"bvid": bvid, "cid": cid, "fnval": 16, "fnver": 0, "fourk": 0, "qn": 80, "try_look": 1},
            ),
            client.get(playurl, params={"bvid": bvid, "cid": cid, "platform": "html5"}),
            client.get(
                playurl,
                params={"bvid": bvid, "cid": cid, "qn": 16, "fnval": 0, "fnver": 0, "fourk": 0},
            ),
            return_exceptions=True,
        )
    problems: list[str] = []
    candidates: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for label, resp in zip(("DASH", "html5", "durl"), responses):
        if isinstance(resp, Exception):
            problems.append(f"{label} {_short_exc(resp)}")
            continue
        try:
            resp.raise_for_status()
            play_json = resp.json()
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{label} {_short_exc(exc)}")
            continue
        if not isinstance(play_json, dict):
            problems.append(f"{label} 返回数据格式异常")
            continue
        if play_json.get("code") != 0:
            problems.append(f"{label} {play_json.get('message') or play_json.get('code')}")
            continue
        play_data = play_json.get("data") or {}
        dash_urls = _dash_audio_urls(play_data.get("dash") or {})
        fallback_urls, size = _durl_urls(play_data)
        tiers = [("dash", dash_urls, 0), ("durl", fallback_urls, size)]
        tiers.extend(_audition_tiers(play_data))
        if not any(tier_urls for _, tier_urls, _ in tiers):
            problems.append(f"{label} 未返回音频地址")
            continue
        for tier, tier_urls, tier_size in tiers:
            for url in tier_urls:
                if url not in seen_urls:
                    seen_urls.add(url)
                    candidates.append({"url": url, "tier": tier, "expected_size": tier_size})
    if not candidates:
        raise RuntimeError("该视频没有可用的音频流" + (f"（{'；'.join(problems)}）" if problems else ""))
    return {
        "bvid": bvid,
        "title": data.get("title") or "",
        "owner": (data.get("owner") or {}).get("name") or "",
        "duration": page_duration,
        "cid": cid,
        "urls": [c["url"] for c in candidates],
        "candidates": candidates,
    }


async def _probe_url(client: httpx.AsyncClient, url: str) -> tuple[str, bool, str]:
    """用 Range 小读探测节点是否真的能出数据；返回 (url, 是否可用, 失败说明)。"""
    try:
        async with client.stream("GET", url, headers={"Range": f"bytes=0-{_PROBE_RANGE_BYTES - 1}"}) as resp:
            if resp.status_code >= 400:
                await resp.aread()
                return url, False, f"HTTP {resp.status_code} {_host_of(url)}"
            content_type = (resp.headers.get("content-type") or "").lower()
            if "text/html" in content_type or "application/json" in content_type or "text/json" in content_type:
                return url, False, f"返回网页而非音频({_host_of(url)})"
            read = 0
            async for chunk in resp.aiter_bytes(65536):
                read += len(chunk)
                if read >= 2048:
                    break
            if read < 2048 and ("text" in content_type or "json" in content_type):
                return url, False, f"返回网页而非音频({_host_of(url)})"
            return url, True, ""
    except Exception as exc:  # noqa: BLE001
        return url, False, f"{_host_of(url)} {_short_exc(exc)}"


async def _fetch_to_file(client: httpx.AsyncClient, url: str, dest: Path) -> tuple[int, int]:
    """完整下载到文件，返回 (实际字节数, 服务端声明长度)。"""
    dest = Path(dest)
    written = 0
    async with client.stream("GET", url) as resp:
        resp.raise_for_status()
        declared = int(resp.headers.get("content-length") or 0)
        with dest.open("wb") as fh:
            async for chunk in resp.aiter_bytes(65536):
                fh.write(chunk)
                written += len(chunk)
    return written, declared


async def _download_audio(candidates: list[Any], dest: Path) -> dict[str, Any]:
    """并行探测所有候选节点，再从可用节点按优先级顺序完整下载。

    ``candidates`` 元素可为 URL 字符串或 ``{"url", "tier", "expected_size"}`` 字典。
    失败时把每个节点的具体原因（HTTP 状态 / 连接超时 / 被拒绝）汇总进错误信息，
    便于在手机上直接看出是端口被运营商封了还是 CDN 返回 403。
    """
    items = [c if isinstance(c, dict) else {"url": str(c), "tier": "", "expected_size": 0} for c in candidates]
    if not items:
        raise RuntimeError("下载音频失败：未解析到可用的音频地址")
    by_url = {item["url"]: item for item in items}
    headers = dict(BILI_HEADERS)
    probe_gate = asyncio.Semaphore(_PROBE_CONCURRENCY)
    remaining = list(items)
    reachable: list[str] = []
    failures: list[str] = []
    errors: list[str] = []
    ever_reachable = False

    async def probe_one(client: httpx.AsyncClient, item: dict[str, Any]) -> tuple[str, bool, str]:
        async with probe_gate:
            return await _probe_url(client, item["url"])

    # 手机上同时探测十几个节点会争抢无线链路，且被运营商封锁的 P2P-CDN 节点要等到连接超时。
    # 因此分块探测（每块最多 _PROBE_CONCURRENCY 个），一旦块内出现可用节点就立即开始下载；
    # 只有当已发现节点全部下载失败时，才继续探测剩余候选，兼顾首字节延迟和兜底完整性。
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(15.0, connect=8.0), follow_redirects=True, headers=headers, trust_env=False
    ) as probe_client, httpx.AsyncClient(
        timeout=httpx.Timeout(120.0, connect=10.0, read=60.0), follow_redirects=True, headers=headers, trust_env=False
    ) as download_client:
        while True:
            while remaining and not reachable:
                chunk = remaining[:_PROBE_CONCURRENCY]
                del remaining[: len(chunk)]
                probes = await asyncio.gather(*(probe_one(probe_client, item) for item in chunk))
                for url, ok, note in probes:
                    if ok:
                        reachable.append(url)
                        ever_reachable = True
                    else:
                        failures.append(note)
                        errors.append(note)
            if not reachable:
                if not remaining and not ever_reachable:
                    summary = "；".join(dict.fromkeys(failures)) or "所有节点均未返回可用数据"
                    raise RuntimeError(f"下载音频失败：已尝试 {len(items)} 个节点均不可达（{summary}）")
                break
            while reachable:
                url = reachable.pop(0)
                expected_size = int((by_url.get(url) or {}).get("expected_size") or 0)
                try:
                    written, declared = await _fetch_to_file(download_client, url, dest)
                    minimum = int(declared * 0.9) if declared else 1024
                    if expected_size:
                        minimum = max(minimum, int(expected_size * 0.9))
                    if written < minimum:
                        errors.append(f"{_host_of(url)} 只收到 {written} 字节（预期约 {max(declared, expected_size) or '未知'}）")
                        continue
                    return {
                        "url": url,
                        "host": _host_of(url),
                        "size": written,
                        "tier": (by_url.get(url) or {}).get("tier") or "",
                    }
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{_host_of(url)} {_short_exc(exc)}")
            if not remaining:
                break
    detail = "；".join(dict.fromkeys(errors)) or "所有候选节点均未返回可用的音频数据"
    raise RuntimeError("下载音频失败：" + detail)


async def _download_once(candidates: list[Any], dest: Path, *, timeout_seconds: float) -> None:
    """在剩余时限内执行一次下载；超时转换为可展示且带前缀的错误。"""
    if timeout_seconds <= 0:
        raise RuntimeError("下载音频失败：已超过音频阶段时间预算")
    try:
        await asyncio.wait_for(_download_audio(candidates, dest), timeout=timeout_seconds)
    except asyncio.TimeoutError as exc:
        raise RuntimeError(
            f"下载音频失败：超过下载时限（等待 {timeout_seconds:.0f} 秒），请检查移动网络或稍后重试"
        ) from exc


async def _download_audio_with_refresh(
    target: str,
    meta: dict[str, Any],
    dest: Path,
    deadline: float,
) -> dict[str, Any]:
    """在总下载时限内下载音频；失败后重新解析一次 playurl 再试。

    移动网络切换 Wi-Fi/蜂窝或签名过期时，第一次 playurl 的 CDN 地址会整体不可用。
    重新解析能拿到新签名/新主机，且不改变 ``_download_audio(candidates, dest)`` 的
    兼容签名（单测会直接替换该函数）。
    """
    remaining = deadline - time.monotonic()
    try:
        await _download_once(meta.get("candidates") or [], dest, timeout_seconds=remaining)
        return meta
    except RuntimeError as first_error:
        remaining = deadline - time.monotonic()
        if remaining < _DOWNLOAD_RETRY_MIN_REMAINING_SECONDS:
            raise
        try:
            refreshed = await asyncio.wait_for(_resolve_audio(target), timeout=min(20.0, remaining))
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"{first_error}；重新解析播放地址失败：{_short_exc(exc)}") from exc
        candidates = refreshed.get("candidates") or []
        if not candidates:
            raise RuntimeError(f"{first_error}；重新解析播放地址后仍未获得可用音频")
        remaining = deadline - time.monotonic()
        try:
            await _download_once(candidates, dest, timeout_seconds=remaining)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"{first_error}；重新解析播放地址后仍失败：{exc}") from exc
        return refreshed


class NcmRateLimitError(RuntimeError):
    """网易云音频指纹接口触发临时限流。"""


_NCM_REQUEST_LOCK: asyncio.Lock | None = None
_NCM_REQUEST_LOCK_LOOP: asyncio.AbstractEventLoop | None = None
_NCM_LAST_REQUEST_FINISHED_AT = 0.0


def _ncm_request_lock() -> asyncio.Lock:
    """取当前事件循环对应的请求锁；切换测试事件循环时自动重建。"""
    global _NCM_REQUEST_LOCK, _NCM_REQUEST_LOCK_LOOP, _NCM_LAST_REQUEST_FINISHED_AT
    loop = asyncio.get_running_loop()
    if _NCM_REQUEST_LOCK is None or _NCM_REQUEST_LOCK_LOOP is not loop:
        _NCM_REQUEST_LOCK = asyncio.Lock()
        _NCM_REQUEST_LOCK_LOOP = loop
        _NCM_LAST_REQUEST_FINISHED_AT = 0.0
    return _NCM_REQUEST_LOCK


async def _ncm_post_paced(
    client: httpx.AsyncClient,
    url: str,
    *,
    data: dict[str, str],
    headers: dict[str, str],
) -> httpx.Response:
    """串行化并限制网易云指纹请求频率：任意两次请求之间至少空闲 1 秒。

    实测 0.3 秒间隔连续请求约 60 次后会被网易云限流数分钟；按 1 秒空闲节流后
    连续 96 个窗口零错误。所有指纹请求（单曲、多段、不同任务）共用同一节奏。
    """
    global _NCM_LAST_REQUEST_FINISHED_AT
    lock = _ncm_request_lock()
    async with lock:
        loop = asyncio.get_running_loop()
        wait = _NCM_LAST_REQUEST_FINISHED_AT + _NCM_MIN_REQUEST_GAP_SECONDS - loop.time()
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            return await client.post(url, data=data, headers=headers)
        finally:
            _NCM_LAST_REQUEST_FINISHED_AT = loop.time()


def _ncm_song_penalty(
    title: str,
    artist: str,
    *,
    duration_ms: Any = None,
    popularity: Any = None,
    origin_cover_type: Any = None,
) -> float:
    """给网易云返回的候选曲目打“越可能是原曲/主版本越低”的惩罚分。

    指纹接口会把翻唱、AI 翻唱、DJ 混音甚至一小时串烧排在原曲前面；
    直接取第一条会导致搜索词写成翻唱歌手，进而在 QQ/酷狗找不到原曲。
    """
    penalty = 0.0
    try:
        song_duration = float(duration_ms)
    except (TypeError, ValueError):
        song_duration = 0.0
    if song_duration > _NCM_MAX_SONG_DURATION_MS:
        # 超过 20 分钟的“单曲”通常是串烧/MixSet，不能当作识别出的歌曲。
        penalty += 5.0
    lower = f"{title} {artist}".casefold()
    if any(marker in lower for marker in _NCM_VARIANT_MARKERS):
        penalty += 1.0
    if "~" in title or "～" in title:
        penalty += 0.35
    try:
        cover_type = int(origin_cover_type) if origin_cover_type is not None else 0
    except (TypeError, ValueError):
        cover_type = 0
    penalty += _NCM_ORIGIN_COVER_PENALTIES.get(cover_type, 0.4)
    try:
        pop = float(popularity)
    except (TypeError, ValueError):
        pop = 0.0
    pop = max(0.0, min(100.0, pop))
    penalty += (100.0 - pop) * 0.003
    return penalty


def _is_ncm_throttle(code: Any, detail: str) -> bool:
    text = str(detail or "")
    return (
        "操作频繁" in text
        or "频繁" in text
        or str(code) in ("405", "-462", "50000005")
    )


async def _ncm_fingerprint_match(pcm_8k: np.ndarray, duration_seconds: float, timeout: float = 20.0) -> list[dict[str, Any]]:
    actual = pcm_8k.size / float(_NCM_SAMPLE_RATE)
    form_duration, target_dur = choose_legal_duration(actual)
    target_samples = int(round(target_dur * _NCM_SAMPLE_RATE))
    if pcm_8k.size < target_samples:
        pcm_8k = np.pad(pcm_8k, (0, target_samples - pcm_8k.size))
    elif pcm_8k.size > target_samples:
        pcm_8k = pcm_8k[:target_samples]
    encoded = encode_fingerprint(pcm_8k, target_dur)
    params = {
        "sessionId": str(uuid.uuid4()),
        "algorithmCode": "shazam_v2",
        "duration": str(form_duration),
        "rawdata": encoded,
        "times": "2",
        "decrypt": "1",
    }
    headers = {
        "accept": "*/*",
        "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
        "user-agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
    }
    payload: dict[str, Any] = {}
    for attempt in range(len(_NCM_THROTTLE_RETRY_DELAYS) + 1):
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            resp = await _ncm_post_paced(
                client,
                _NCM_ENDPOINT,
                data=params,
                headers=headers,
            )
        if resp.status_code == 429:
            detail = (resp.text or "").strip().replace("\n", " ")[:80]
            if attempt < len(_NCM_THROTTLE_RETRY_DELAYS):
                await asyncio.sleep(_NCM_THROTTLE_RETRY_DELAYS[attempt])
                continue
            raise NcmRateLimitError(
                f"网易云音频指纹接口限流（HTTP 429{f'：{detail}' if detail else ''}），请稍后重试或降低抽样强度"
            )
        if resp.status_code >= 400:
            detail = (resp.text or "").strip().replace("\n", " ")[:120]
            raise RuntimeError(
                f"网易云音频指纹接口 HTTP {resp.status_code}" + (f"：{detail}" if detail else "")
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            snippet = (resp.text or "").strip().replace("\n", " ")[:80]
            raise RuntimeError(
                f"网易云音频指纹接口返回非 JSON 内容（HTTP {resp.status_code}"
                + (f"：{snippet}" if snippet else "")
                + "）"
            ) from exc
        if not isinstance(payload, dict):
            raise RuntimeError("网易云音频指纹接口返回的 JSON 结构异常")
        code = payload.get("code")
        if code in (None, 0, 200):
            break
        detail = payload.get("message") or payload.get("msg") or f"返回码 {code}"
        if _is_ncm_throttle(code, detail):
            if attempt < len(_NCM_THROTTLE_RETRY_DELAYS):
                await asyncio.sleep(_NCM_THROTTLE_RETRY_DELAYS[attempt])
                continue
            raise NcmRateLimitError(
                f"网易云音频指纹接口限流（{detail}），请稍后重试或降低抽样强度"
            )
        raise RuntimeError(f"网易云音频指纹接口异常：{detail}")
    code = payload.get("code")
    if code not in (None, 0, 200):
        detail = payload.get("message") or payload.get("msg") or f"返回码 {code}"
        if _is_ncm_throttle(code, detail):
            raise NcmRateLimitError(
                f"网易云音频指纹接口限流（{detail}），请稍后重试或降低抽样强度"
            )
            raise RuntimeError(f"网易云音频指纹接口异常：{detail}")
    data_payload = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    results = data_payload.get("result") or []
    if not isinstance(results, list):
        results = []
    ranked: list[tuple[float, int, dict[str, Any]]] = []
    for index, item in enumerate(results):
        if not isinstance(item, dict):
            continue
        song = item.get("song") if isinstance(item.get("song"), dict) else {}
        title = (song.get("name") or "").strip()
        if not title:
            continue
        artists = [str(a.get("name") or "").strip() for a in (song.get("artists") or []) if a.get("name")]
        artist = " / ".join(artists) or "Unknown Artist"
        if artist in ("", "Unknown Artist", "ㅤ", "未知") and "-" in title:
            left, _, right = title.partition("-")
            if left.strip() and right.strip() and len(left.strip()) <= 20:
                artist = left.strip()
                title = right.strip()
        if artist in ("Unknown Artist", "ㅤ", "未知"):
            # 网易云未给出歌手时留空，避免 "Unknown Artist" 混进搜索词拉低匹配。
            artist = ""
        album = (song.get("album") or {}).get("name") or ""
        song_id = song.get("id")
        penalty = _ncm_song_penalty(
            title,
            artist,
            duration_ms=song.get("duration"),
            popularity=song.get("popularity"),
            origin_cover_type=song.get("originCoverType"),
        )
        ranked.append(
            (
                penalty + index * 0.0001,
                index,
                {
                "title": title,
                "artist": artist,
                "album": album,
                "track_id": str(song_id) if song_id is not None else None,
                "url": f"https://music.163.com/#/song?id={song_id}" if song_id else None,
                "source": "ncm",
                },
            )
        )
    ranked.sort(key=lambda row: (row[0], row[1]))
    hits: list[dict[str, Any]] = [row[2] for row in ranked]
    return hits


async def ncm_fingerprint_match(
    pcm_8k: np.ndarray,
    duration_seconds: float,
    timeout: float = 20.0,
) -> list[dict[str, Any]]:
    """公开的网易云音频指纹匹配入口（供桌面端降级识别等调用方使用）。

    输入为 8kHz 单声道 PCM，返回按原曲可信度排序的候选曲目。只依赖 numpy/httpx，
    不依赖 Android 解码桥或临时文件；HTTP 429、网易云限流（含重试耗尽）统一抛
    ``NcmRateLimitError``，非 JSON/其他 HTTP 错误抛带上下文的 ``RuntimeError``。
    """
    audio = np.asarray(pcm_8k, dtype=np.float32).reshape(-1)
    if audio.size == 0:
        raise ValueError("音频片段为空，无法提取网易云指纹")
    return await _ncm_fingerprint_match(audio, float(duration_seconds), timeout=float(timeout))


def _plan_segments(total_duration: float, step_seconds: float, window_seconds: float, max_segments: int) -> list[tuple[float, float]]:
    if total_duration <= 2.0:
        return []
    segments: list[tuple[float, float]] = []
    cur = 0.0
    while cur + 4.0 < total_duration and len(segments) < max(1, max_segments):
        seg_end = min(total_duration, cur + window_seconds)
        if seg_end - cur >= 3.5:
            segments.append((round(cur, 2), round(seg_end, 2)))
        cur += step_seconds
    return segments


def _source_payload(meta: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": meta.get("title") or "",
        "uploader": meta.get("owner") or "",
        "duration_seconds": meta.get("duration") or None,
        "tags": [],
        "bgm_tags": [],
        "url_timestamp_seconds": None,
    }


def _single_windows(duration: float) -> list[tuple[float, float]]:
    """单曲识别的时间窗口：开头 15 秒为主，未命中时再扫中段/尾部，避免前奏过长就判无歌。"""
    total = float(duration or 0.0)
    if total <= 20.0:
        return [(0.0, min(15.0, total) if total > 3.5 else 15.0)]
    candidates: list[tuple[float, float]] = [(0.0, 15.0)]
    for start, win in (
        (max(0.0, total * 0.25 - 6.0), 12.0),
        (max(0.0, total * 0.5 - 6.0), 12.0),
        (max(0.0, total * 0.75 - 6.0), 12.0),
        (max(0.0, total - 15.0), 15.0),
    ):
        start = round(min(start, max(0.0, total - win)), 2)
        if all(abs(start - s) >= 6.0 for s, _ in candidates):
            candidates.append((start, win))
    return candidates[:5]


async def recognize_single(target: str, *, on_progress: Callable[[str], None] | None = None) -> dict[str, Any]:
    if on_progress:
        on_progress("正在获取 B 站视频音频信息…")
    meta = await _resolve_audio(target)
    data_dir = Path(os.environ.get("BILISONG_DATA") or (ROOT / "data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bilisong_audio_", dir=str(data_dir), ignore_cleanup_errors=True) as td:
        work = Path(td)
        audio_path = work / "audio.m4a"
        download_deadline = time.monotonic() + _DOWNLOAD_HARD_TIMEOUT_SECONDS
        meta = await _download_audio_with_refresh(target, meta, audio_path, download_deadline)
        windows = _single_windows(float(meta.get("duration") or 0.0))
        hits: list[dict[str, Any]] = []
        errors: list[str] = []
        scanned = 0
        rate_limited = False
        for idx, (start, win) in enumerate(windows):
            if on_progress:
                on_progress(
                    f"正在解码音频片段 [{idx + 1}/{len(windows)}]（{start:.0f}s 起）并提取网易云指纹…"
                )
            wav_path = work / f"window_{idx}.wav"
            try:
                await _decode_window_cancellable(audio_path, wav_path, start, win)
                pcm = _read_wav_8k(wav_path)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{start:.0f}s 解码失败：{_short_exc(exc)}")
                hits = []
                continue
            # 解码成功即说明该窗口确实参与过扫描（即使指纹请求失败/被限流），
            # 这样“全部窗口解码失败”才报错，限流或接口临时失败不会被误报为解码失败。
            scanned += 1
            try:
                hits = await _ncm_fingerprint_match(pcm, win, timeout=12.0)
            except NcmRateLimitError as exc:
                rate_limited = True
                errors.append(f"{start:.0f}s 指纹限流：{_short_exc(exc)}")
                hits = []
                break
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{start:.0f}s 指纹失败：{_short_exc(exc)}")
                hits = []
                continue
            if hits:
                break
        if not hits and scanned == 0 and not rate_limited:
            detail = "；".join(dict.fromkeys(errors)) or "所有窗口均未能解码或提取指纹"
            raise RuntimeError("音频识别失败：" + detail)
    winner: dict[str, Any] = {}
    candidates: list[dict[str, Any]] = []
    if hits:
        top = hits[0]
        winner = {
            "candidate_title": top["title"],
            "candidate_artist": top["artist"],
            "candidate_url": top.get("url"),
            "summary": "网易云音频指纹命中",
            "confidence": "ncm",
        }
        for h in hits[:8]:
            candidates.append(
                {
                    "source": "ncm",
                    "title": h["title"],
                    "artist": h["artist"],
                    "album": h.get("album") or "",
                    "track_id": h.get("track_id"),
                    "url": h.get("url"),
                    "plausibility_note": "网易云音频指纹",
                }
            )
    return {
        "verdict": "MATCH_FOUND" if hits else "NO_MATCH",
        "winner": winner,
        "source": _source_payload(meta),
        "clues": [],
        "fingerprint_candidates": candidates,
        "suggested_queries": [f"{h['title']} {h['artist']}" for h in hits[:3]],
        "fingerprint_count": len(candidates),
        "windows_scanned": scanned,
        "window_errors": errors,
        "rate_limited": rate_limited,
    }


async def recognize_tracklist(
    target: str,
    *,
    max_segments: int = 18,
    step_seconds: float = 35.0,
    window_seconds: float = 12.0,
    time_budget_seconds: float | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    started_at = time.monotonic()
    meta = await _resolve_audio(target)
    segments = _plan_segments(float(meta.get("duration") or 0), step_seconds, window_seconds, max_segments)
    entries: list[dict[str, Any]] = []
    if not segments:
        return {
            "source": _source_payload(meta),
            "entries": entries,
            "failed_segments": 0,
            "total_segments": 0,
            "scanned_segments": 0,
            "hit_segments": 0,
            "stopped_early": False,
            "rate_limited": False,
            "segment_errors": [],
        }
    download_deadline = started_at + _DOWNLOAD_HARD_TIMEOUT_SECONDS
    if time_budget_seconds is not None:
        download_deadline = min(download_deadline, started_at + float(time_budget_seconds))
    if download_deadline - time.monotonic() <= 0:
        stopped_early = True
        if on_progress:
            on_progress(f"已达音频阶段时间预算，提前结束扫描（已扫描 0/{len(segments)} 段）")
        return {
            "source": _source_payload(meta),
            "entries": entries,
            "failed_segments": 0,
            "total_segments": len(segments),
            "scanned_segments": 0,
            "hit_segments": 0,
            "stopped_early": stopped_early,
            "rate_limited": False,
            "segment_errors": [],
        }
    data_dir = Path(os.environ.get("BILISONG_DATA") or (ROOT / "data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    failed_segments = 0
    hit_segments = 0
    scanned_segments = 0
    stopped_early = False
    rate_limited = False
    segment_errors: list[str] = []
    with tempfile.TemporaryDirectory(prefix="bilisong_audio_", dir=str(data_dir), ignore_cleanup_errors=True) as td:
        work = Path(td)
        audio_path = work / "audio.m4a"
        if on_progress:
            on_progress("正在下载音频并准备分段扫描…")
        meta = await _download_audio_with_refresh(target, meta, audio_path, download_deadline)
        for i, (seg_s, seg_e) in enumerate(segments):
            if time_budget_seconds is not None and (time.monotonic() - started_at) >= time_budget_seconds:
                stopped_early = True
                if on_progress:
                    on_progress(f"已达音频阶段时间预算，提前结束扫描（已扫描 {scanned_segments}/{len(segments)} 段）")
                break
            if on_progress:
                on_progress(f"扫描分段 [{i + 1}/{len(segments)}] {seg_s:.1f}s–{seg_e:.1f}s ...")
            wav_path = work / f"seg_{i:03d}.wav"
            # 网易云指纹支持 2/3/4/6/9/12/15 秒档位；用满窗口时长比只看前 9 秒
            # 能覆盖更多主歌/副歌，也避免 12 秒窗口尾部 3 秒被白白丢掉。
            dur = min(15.0, seg_e - seg_s)
            try:
                await _decode_window_cancellable(audio_path, wav_path, seg_s, dur)
                pcm = _read_wav_8k(wav_path)
            except Exception as exc:  # noqa: BLE001
                failed_segments += 1
                segment_errors.append(f"{seg_s:.0f}s 解码失败：{_short_exc(exc)}")
                if on_progress:
                    on_progress(f"分段 [{i + 1}/{len(segments)}] 音频解码失败：{_short_exc(exc)}")
                continue
            scanned_segments += 1
            try:
                hits = await _ncm_fingerprint_match(pcm, dur, timeout=10.0)
            except NcmRateLimitError as exc:
                failed_segments += 1
                rate_limited = True
                segment_errors.append(f"{seg_s:.0f}s 指纹限流：{_short_exc(exc)}")
                if on_progress:
                    on_progress(f"分段 [{i + 1}/{len(segments)}] 网易云指纹限流，提前结束扫描：{_short_exc(exc)}")
                hits = []
                break
            except Exception as exc:  # noqa: BLE001
                failed_segments += 1
                segment_errors.append(f"{seg_s:.0f}s 指纹失败：{_short_exc(exc)}")
                if on_progress:
                    on_progress(f"分段 [{i + 1}/{len(segments)}] 网易云指纹失败：{_short_exc(exc)}")
                hits = []
            if hits:
                hit_segments += 1
                top = hits[0]
                entries.append(
                    {
                        "start_seconds": seg_s,
                        "end_seconds": seg_e,
                        "title": top["title"],
                        "artist": top["artist"],
                        "engine": "ncm",
                        "url": top.get("url"),
                        "confidence": "single_hit",
                    }
                )
            # 请求节奏由 _ncm_post_paced 统一控制（两次请求之间至少空闲 1 秒）。
    if segments and not rate_limited and failed_segments >= len(segments):
        detail = "；".join(segment_errors[:3]) or "所有分段均未能完成解码或指纹匹配"
        raise RuntimeError("音频扫描失败：所有分段的解码或指纹都失败（" + detail + "）")
    merged: list[dict[str, Any]] = []
    for cur in entries:
        if merged:
            prev = merged[-1]
            same = prev["title"].strip().lower() == cur["title"].strip().lower() and prev["artist"].strip().lower() == cur["artist"].strip().lower()
            if same and (cur["start_seconds"] - prev["end_seconds"]) <= step_seconds * 1.4:
                prev["end_seconds"] = max(prev["end_seconds"], cur["end_seconds"])
                if prev.get("confidence") == "single_hit":
                    prev["confidence"] = "multi_hit"
                continue
        merged.append(cur)
    return {
        "source": _source_payload(meta),
        "entries": merged,
        "failed_segments": failed_segments,
        "total_segments": len(segments),
        "scanned_segments": scanned_segments,
        "hit_segments": hit_segments,
        "stopped_early": stopped_early,
        "rate_limited": rate_limited,
        "segment_errors": segment_errors,
    }
