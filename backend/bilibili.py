"""Bilibili 公开接口：解析 BV、视频信息、置顶/热门评论、封面。"""
from __future__ import annotations

import re
from typing import Any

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
        hot_comments: list[dict[str, Any]] = []
        comment_note = ""
        if aid:
            try:
                reply_resp = await client.get(
                    "https://api.bilibili.com/x/v2/reply",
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
                        pinned_comment = ((top_upper.get("content") or {}).get("message") or "").strip()
                    for r in (rdata.get("replies") or [])[:8]:
                        msg = ((r.get("content") or {}).get("message") or "").strip()
                        if not msg:
                            continue
                        if msg == pinned_comment:
                            continue
                        hot_comments.append({
                            "message": msg,
                            "likes": r.get("like", 0),
                            "author": ((r.get("member") or {}).get("uname") or ""),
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


async def fetch_image_bytes(url: str) -> tuple[bytes, str]:
    target = (url or "").strip()
    if target.startswith("//"):
        target = "https:" + target
    elif target.startswith("http://"):
        target = "https://" + target[len("http://"):]
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, headers=BILI_HEADERS, trust_env=False) as client:
        resp = await client.get(target)
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "image/jpeg").split(";")[0].strip()
        return resp.content, content_type
