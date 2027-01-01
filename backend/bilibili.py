"""Bilibili 公开接口：解析 BV、视频信息、置顶/热门评论、封面。"""
from __future__ import annotations

import asyncio
import html
import ipaddress
import re
import socket
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

BILI_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
}
BVID_RE = re.compile(r"(BV[0-9A-Za-z]{10})", re.IGNORECASE)
VIDEO_BVID_RE = re.compile(r"bilibili\.com/video/(BV[0-9A-Za-z]{10})", re.IGNORECASE)
SHORT_URL_RE = re.compile(r"(?:https?://)?(?:b23\.tv|bili2233\.cn)/[0-9A-Za-z]+", re.IGNORECASE)
PAGE_RE = re.compile(r"[?&]p=(\d+)", re.IGNORECASE)
REPLY_API_URL = "https://api.bilibili.com/x/v2/reply"
REPLY_REPLY_API_URL = "https://api.bilibili.com/x/v2/reply/reply"
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_HOST_LABEL_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
IMAGE_ALLOWED_DOMAINS = ("hdslb.com", "biliimg.com", "bilibili.com")
IMAGE_ALLOWED_CONTENT_TYPES = frozenset({
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/webp",
    "image/gif",
    "image/avif",
    "image/bmp",
})
IMAGE_MAX_BYTES = 10 * 1024 * 1024
IMAGE_MAX_REDIRECTS = 5
_IMAGE_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
# 歌单续帖的“行首时间轴”：0:00 / 2:07:46 / [01:02:03] / (1:02) 等。
_PLAYLIST_LINE_TS_RE = re.compile(
    r"^\s*[\[\(（【]?\s*(?:\d{1,2}:)?\d{1,2}:\d{2}(?:\.\d+)?(?!\d)"
)


def _decode_comment_text(text: Any) -> str:
    """解码评论正文：HTML 实体转回字符，``<br>`` 转成换行，并统一换行符/行尾空白。"""
    raw = str(text or "")
    raw = _BR_RE.sub("\n", raw)
    raw = html.unescape(raw)
    # 有些正文会把 <br> 再转义成 &lt;br&gt;，解码后再处理一次。
    raw = _BR_RE.sub("\n", raw)
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in raw.split("\n")).strip()


def _looks_like_playlist_continuation(text: str) -> bool:
    """仅当文本至少有 2 行“行首时间轴 + 非空内容”时才当作歌单续帖。

    不凭长度判断，因此 UP 的长篇闲聊/单句回复不会被拼进置顶歌单。
    """
    if not text:
        return False
    timestamp_lines = 0
    for line in str(text).splitlines():
        match = _PLAYLIST_LINE_TS_RE.match(line)
        if not match:
            continue
        rest = line[match.end():].strip(" \t[]()（）【】-—–~·.:：|、")
        if not rest:
            continue
        timestamp_lines += 1
        if timestamp_lines >= 2:
            return True
    return False


def _merge_pinned_comment(main: str, continuations: list[str]) -> str:
    """把续帖按接口顺序接在主评论之后，按行去重并保留首次出现的原文时间轴。"""
    lines: list[str] = []
    seen: set[str] = set()
    for text in [main, *continuations]:
        if not text:
            continue
        for line in str(text).splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            key = re.sub(r"\s+", " ", stripped)
            if key in seen:
                continue
            seen.add(key)
            lines.append(stripped)
    return "\n".join(lines)


async def _fetch_pinned_replies(
    client: Any,
    aid: Any,
    root_rpid: Any,
    upper_mid: Any,
    *,
    page_size: int = 20,
    max_pages: int = 30,
    time_budget: float | None = 8.0,
) -> tuple[list[str], str]:
    """分页读取置顶评论的楼中楼，只返回 UP 本人发布的“歌单续帖”。

    返回 ``(continuations, note)``：continuations 是已解码、按接口分页/条目顺序排列
    并按正文去重后的续帖文本；note 是失败/受限时的简短原因（成功时为空）。
    接口、网络或数据格式异常全部在内部吸收，不会拖垮视频信息返回。
    ``time_budget`` 给整个续帖抓取设总时限，避免多层分页耗尽调用方的整体超时预算。
    """
    if root_rpid in (None, "") or upper_mid in (None, ""):
        return [], ""
    if page_size <= 0 or max_pages <= 0:
        return [], ""
    upper_mid_key = str(upper_mid).strip()
    if not upper_mid_key:
        return [], ""

    continuations: list[str] = []
    seen_continuation_keys: set[str] = set()
    seen_reply_ids: set[str] = set()
    note = ""
    deadline = (
        time.monotonic() + time_budget
        if time_budget is not None and time_budget > 0
        else None
    )
    params_base = {"type": 1, "oid": aid, "root": root_rpid, "ps": page_size, "sort": 2}

    for pn in range(1, max_pages + 1):
        try:
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    note = "读取置顶评论续帖超时，已跳过剩余续帖"
                    break
                resp = await asyncio.wait_for(
                    client.get(REPLY_REPLY_API_URL, params={**params_base, "pn": pn}),
                    timeout=remaining,
                )
            else:
                resp = await client.get(REPLY_REPLY_API_URL, params={**params_base, "pn": pn})
            payload = resp.json()
        except Exception as exc:  # noqa: BLE001 - 续帖只是增强信息，不能让视频信息整体失败
            note = f"获取置顶评论续帖失败（{exc}），已跳过剩余续帖"
            break
        if not isinstance(payload, dict):
            note = "置顶评论续帖返回格式异常，已跳过剩余续帖"
            break
        if payload.get("code") != 0:
            note = f"置顶评论续帖接口受限（code={payload.get('code')}），已跳过剩余续帖"
            break
        data = payload.get("data")
        if not isinstance(data, dict):
            break
        replies = data.get("replies")
        if not isinstance(replies, list) or not replies:
            break
        page_info = data.get("page") if isinstance(data.get("page"), dict) else {}
        try:
            effective_size = int(page_info.get("size") or page_size)
        except (TypeError, ValueError):
            effective_size = page_size
        if effective_size <= 0:
            effective_size = page_size

        fresh_replies = 0
        for reply in replies:
            if not isinstance(reply, dict):
                continue
            rpid = reply.get("rpid")
            rpid_key = str(rpid).strip() if rpid not in (None, "") else ""
            if rpid_key:
                if rpid_key in seen_reply_ids:
                    continue
                seen_reply_ids.add(rpid_key)
            fresh_replies += 1

            member = reply.get("member")
            member_mid = member.get("mid") if isinstance(member, dict) else None
            if member_mid in (None, "") or str(member_mid).strip() != upper_mid_key:
                continue
            content = reply.get("content")
            message = content.get("message") if isinstance(content, dict) else ""
            decoded = _decode_comment_text(message)
            if not decoded or not _looks_like_playlist_continuation(decoded):
                continue
            text_key = re.sub(r"\s+", "", decoded)
            if text_key in seen_continuation_keys:
                continue
            seen_continuation_keys.add(text_key)
            continuations.append(decoded)

        if fresh_replies == 0:
            # 整页 rpid 都与之前重复，说明分页没有前进，立即停止以免重复请求/拼接。
            break
        try:
            total_count = int(page_info.get("count") or 0)
        except (TypeError, ValueError):
            total_count = 0
        if len(replies) < effective_size:
            break
        if total_count > 0 and pn * effective_size >= total_count:
            break
        cursor = data.get("cursor")
        if isinstance(cursor, dict) and cursor.get("is_end"):
            break
        if pn == max_pages:
            note = f"置顶评论续帖超过 {max_pages} 页，已停止读取"
    return continuations, note


def extract_page(url_or_text: str) -> int:
    """从链接或分享文案里取分P序号；没有指定时返回 0（按第 1 P 处理）。"""
    match = PAGE_RE.search(url_or_text or "")
    if not match:
        return 0
    try:
        return max(0, int(match.group(1)))
    except ValueError:
        return 0


def _normalize_bvid(match: re.Match[str]) -> str:
    # BV 前缀大小写不敏感（用户常手输小写 bv），后面的 10 位是大小写敏感的 base58 编号。
    return "BV" + match.group(1)[2:]


async def extract_bvid(url_or_text: str) -> str:
    text = (url_or_text or "").strip()
    if not text:
        raise ValueError("请输入 B 站视频链接、分享文案或 BV 号")
    # 分享文案里若先出现其它推荐视频的 BV，优先取“视频链接”路径里的 BV。
    match = VIDEO_BVID_RE.search(text) or BVID_RE.search(text)
    if match:
        return _normalize_bvid(match)
    short_match = SHORT_URL_RE.search(text)
    if short_match:
        short_url = short_match.group(0)
        if not short_url.lower().startswith("http"):
            short_url = "https://" + short_url
        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers=BILI_HEADERS, trust_env=False) as client:
                resp = await client.get(short_url)
                match = VIDEO_BVID_RE.search(str(resp.url)) or BVID_RE.search(str(resp.url))
                if match:
                    return _normalize_bvid(match)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(
                "短链解析失败（网络超时或短链服务不可用），请直接粘贴完整的 bilibili.com 视频链接或 BV 号"
            ) from exc
    raise ValueError("未能从输入中识别出有效的 B 站 BV 号或链接")


async def fetch_video_info(url_or_text: str, cookie: str | None = None) -> dict[str, Any]:
    bvid = await extract_bvid(url_or_text)
    headers = dict(BILI_HEADERS)
    if cookie and cookie.strip():
        headers["Cookie"] = cookie.strip()

    async with httpx.AsyncClient(timeout=15.0, headers=headers, trust_env=False) as client:
        view_resp = await client.get("https://api.bilibili.com/x/web-interface/view", params={"bvid": bvid})
        view_resp.raise_for_status()
        view_json = view_resp.json()
        if view_json.get("code") != 0:
            raw_message = str(view_json.get("message") or view_json.get("code") or "未知错误")
            hint = ""
            if "啥都木有" in raw_message or view_json.get("code") in (-400, 62002):
                hint = "（请确认视频未失效/未设私密；BV 号后 10 位区分大小写，手输或转写后请核对原始大小写）"
            raise RuntimeError(f"获取视频信息失败: {raw_message}{hint}")
        data = view_json.get("data") or {}
        aid = data.get("aid")
        pic = data.get("pic", "") or ""
        if pic.startswith("http://"):
            pic = "https://" + pic[len("http://"):]
        pages = [
            {"page": p.get("page"), "part": p.get("part", ""), "duration": p.get("duration")}
            for p in (data.get("pages") or [])
            if p.get("part")
        ]

        pinned_comment = ""
        pinned_main_comment = ""
        hot_comments: list[dict[str, Any]] = []
        comment_note = ""
        if aid:
            try:
                reply_resp = await client.get(
                    REPLY_API_URL,
                    params={"type": 1, "oid": aid, "pn": 1, "ps": 20, "sort": 2},
                )
                reply_json = reply_resp.json()
                if reply_json.get("code") == 0:
                    rdata = reply_json.get("data") or {}
                    top_upper = (rdata.get("upper") or {}).get("top")
                    if not top_upper:
                        top_upper = (rdata.get("top") or {}).get("upper")
                    if not top_upper:
                        top_upper = rdata.get("top")
                    if top_upper and isinstance(top_upper, dict):
                        top_content = top_upper.get("content")
                        pinned_main_comment = _decode_comment_text(
                            top_content.get("message") if isinstance(top_content, dict) else ""
                        )
                        pinned_comment = pinned_main_comment
                        top_rpid = top_upper.get("rpid")
                        top_member = top_upper.get("member")
                        top_mid = top_member.get("mid") if isinstance(top_member, dict) else None
                        if pinned_main_comment and top_rpid not in (None, "") and top_mid not in (None, ""):
                            continuations, reply_note = await _fetch_pinned_replies(
                                client, aid, top_rpid, top_mid
                            )
                            if continuations:
                                pinned_comment = _merge_pinned_comment(pinned_main_comment, continuations)
                            if reply_note:
                                comment_note = reply_note
                    for r in (rdata.get("replies") or [])[:8]:
                        if not isinstance(r, dict):
                            continue
                        content = r.get("content")
                        msg = _decode_comment_text(content.get("message") if isinstance(content, dict) else "")
                        if not msg:
                            continue
                        if msg == pinned_comment or msg == pinned_main_comment:
                            continue
                        member = r.get("member")
                        hot_comments.append({
                            "message": msg,
                            "likes": r.get("like", 0),
                            "author": ((member.get("uname") if isinstance(member, dict) else "") or ""),
                        })
                    if not pinned_comment and not hot_comments:
                        comment_note = "该视频暂无可用评论"
                else:
                    comment_note = f"评论区接口受限（code={reply_json.get('code')}），已跳过评论解析"
            except Exception as exc:
                comment_note = f"获取评论失败（{exc}），已跳过评论解析"

    return {
        "bvid": bvid,
        "aid": aid,
        "title": data.get("title", "") or "",
        "pic": pic,
        "desc": data.get("desc", "") or "",
        "owner": (data.get("owner") or {}).get("name", "") or "",
        "duration": data.get("duration") or 0,
        "pubdate": data.get("pubdate"),
        "tname": data.get("tname", "") or "",
        "pages": pages,
        "pinned_comment": pinned_comment,
        "hot_comments": hot_comments,
        "comment_note": comment_note,
    }


def _normalize_image_url(url: str) -> tuple[str, str, int]:
    target = str(url or "").strip()
    if target.startswith("//"):
        target = "https:" + target
    if not target:
        raise ValueError("无效的图片地址")
    try:
        raw = urlsplit(target)
    except ValueError as exc:
        raise ValueError("无效的图片地址") from exc
    if raw.scheme.lower() not in ("http", "https"):
        raise ValueError("无效的图片地址")
    if raw.username is not None or raw.password is not None or "@" in raw.netloc:
        raise ValueError("无效的图片地址")
    try:
        parsed = httpx.URL(target)
    except (httpx.InvalidURL, ValueError) as exc:
        raise ValueError("无效的图片地址") from exc
    if parsed.scheme not in ("http", "https") or parsed.userinfo:
        raise ValueError("无效的图片地址")
    try:
        port = parsed.port
    except (httpx.InvalidURL, ValueError) as exc:
        raise ValueError("图片地址端口无效") from exc
    if port is not None and (not 1 <= port <= 65535 or port not in (80, 443)):
        raise ValueError("图片地址端口无效")
    host = (parsed.host or "").strip().lower()
    if host.endswith("."):
        host = host[:-1]
    if not host or len(host) > 253:
        raise ValueError("无效的图片地址")
    if any(not _HOST_LABEL_RE.fullmatch(label) for label in host.split(".")):
        raise ValueError("无效的图片地址")
    if not any(host == domain or host.endswith("." + domain) for domain in IMAGE_ALLOWED_DOMAINS):
        raise ValueError("仅支持代理 B 站图片")
    if parsed.scheme == "http":
        parsed = parsed.copy_with(scheme="https")
        host = (parsed.host or "").strip().lower().rstrip(".")
        if not host:
            raise ValueError("无效的图片地址")
    return str(parsed), host, parsed.port or 443


async def _resolve_image_host_ips(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for info in infos:
        try:
            address = str(info[4][0])
        except (IndexError, TypeError, ValueError):
            continue
        if address and address not in addresses:
            addresses.append(address)
    return addresses


def _is_public_image_ip(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_global
        and not (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        )
    )


async def _validated_image_url(url: str) -> str:
    target, host, port = _normalize_image_url(url)
    try:
        addresses = await _resolve_image_host_ips(host, port)
    except (OSError, socket.gaierror) as exc:
        raise RuntimeError(f"图片域名解析失败：{host}") from exc
    if not addresses:
        raise RuntimeError(f"图片域名解析失败：{host}")
    if not all(_is_public_image_ip(address) for address in addresses):
        raise ValueError("图片地址不允许访问本机或内网")
    return target


async def _fetch_image_with_client(client: httpx.AsyncClient, url: str) -> tuple[bytes, str]:
    current = url
    for hop in range(IMAGE_MAX_REDIRECTS + 1):
        current = await _validated_image_url(current)
        async with client.stream("GET", current, follow_redirects=False) as resp:
            if resp.status_code in _IMAGE_REDIRECT_STATUSES:
                if hop >= IMAGE_MAX_REDIRECTS:
                    raise RuntimeError("图片重定向次数过多")
                location = resp.headers.get("location")
                if not location:
                    raise RuntimeError("图片重定向缺少目标地址")
                current = str(resp.url.join(location))
                continue
            resp.raise_for_status()
            content_type = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
            if content_type not in IMAGE_ALLOWED_CONTENT_TYPES:
                raise RuntimeError(f"图片响应类型不受支持：{content_type or '未声明'}")
            try:
                declared = int(resp.headers.get("content-length") or 0)
            except (TypeError, ValueError):
                declared = 0
            if declared > IMAGE_MAX_BYTES:
                raise RuntimeError(f"图片大小超过限制（{IMAGE_MAX_BYTES} 字节）")
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes():
                total += len(chunk)
                if total > IMAGE_MAX_BYTES:
                    raise RuntimeError(f"图片大小超过限制（{IMAGE_MAX_BYTES} 字节）")
                chunks.append(chunk)
            return b"".join(chunks), content_type
    raise RuntimeError("图片重定向次数过多")


async def fetch_image_bytes(url: str) -> tuple[bytes, str]:
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=False, headers=BILI_HEADERS, trust_env=False) as client:
        return await _fetch_image_with_client(client, url)
