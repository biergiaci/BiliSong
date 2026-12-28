"""Bilibili metadata, anthology (ugc_season) cross-episode danmaku, and clue extraction."""

from __future__ import annotations

import gzip
import json
import re
import time
import xml.etree.ElementTree as ET
import zlib
from typing import Any, Callable

import httpx

from resona.models import ClueItem

_INITIAL_STATE_RE = re.compile(r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\});\s*\(function")
_BVID_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
_BOOK_TITLE_RE = re.compile(r"[《「『\"']([^《》「」『』\"']{2,60})[》」』\"']")
_ANSWER_PREFIX_RE = re.compile(
    r"(?:bgm|op|片头曲?|开头曲|配乐|音乐|曲名|原声|主题曲)\s*(?:是|为|叫|:|：|-|—)\s*([^\s，。！？,!?]{2,40})",
    re.IGNORECASE,
)

# Common game / soundtrack Chinese-to-English search expansions used frequently by Bilibili creators
_TERM_EXPANSIONS: list[tuple[str, str]] = [
    ("帝国时代2", "Age of Empires 2"),
    ("帝国时代ii", "Age of Empires 2"),
    ("帝国时代4", "Age of Empires 4"),
    ("帝国时代3", "Age of Empires 3"),
    ("帝国时代", "Age of Empires"),
    ("决定版", "Definitive Edition"),
    ("最后的可汗", "The Last Khans"),
    ("西方霸主", "Lords of the West"),
    ("欧陆风云4", "Europa Universalis IV"),
    ("eu4", "Europa Universalis IV"),
    ("十字军之王3", "Crusader Kings 3"),
    ("ck3", "Crusader Kings 3"),
    ("钢铁雄心4", "Hearts of Iron IV"),
    ("维多利亚3", "Victoria 3"),
    ("全面战争", "Total War"),
    ("全战", "Total War"),
    ("文明6", "Civilization VI"),
    ("骑马与砍杀", "Mount and Blade"),
    ("骑砍", "Mount and Blade"),
    ("巫师3", "The Witcher 3"),
    ("荒野大镖客", "Red Dead Redemption"),
    ("刺客信条", "Assassin's Creed"),
    ("指环王", "Lord of the Rings"),
    ("权力的游戏", "Game of Thrones"),
    ("汉斯季默", "Hans Zimmer"),
    ("雨季黎明", "Monsoon Dawn"),
    ("主题曲", "theme"),
    ("宣传片", "trailer"),
]

_MUSIC_KEYWORDS = (
    "bgm",
    "op",
    "ost",
    "片头",
    "开头曲",
    "主题曲",
    "原声",
    "配乐",
    "音乐包",
    "歌名",
    "曲名",
    "帝国时代",
    "欧陆风云",
    "eu4",
    "可汗",
    "全战",
    "文明",
)

_QUESTION_ONLY_PATTERNS = (
    "是什么",
    "叫什么",
    "啥歌",
    "求bgm",
    "求片头",
    "求歌名",
    "求曲名",
    "音乐名字",
    "片头曲名字",
    "片头真好看",
    "片头过瘾",
    "新片头",
    "片头变了",
    "片头有点",
    "片头不长",
    "传统片头",
)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.bilibili.com/",
}


def extract_search_queries_from_text(text: str) -> list[str]:
    """Derive clean YouTube/music search queries from a Chinese/English clue line."""
    queries: list[str] = []
    lower = text.lower()

    # 1. Quoted/book-titled song names (e.g. 发现《The Hunt》 or 《Sogno di Volare》)
    for m in _BOOK_TITLE_RE.finditer(text):
        title = m.group(1).strip()
        if title and title not in queries:
            queries.append(title)

    # 2. Explicit answer pattern (e.g. "BGM是欧陆风云4游戏的内置BGM:狩猎" or "bgm-雨季黎明")
    for m in _ANSWER_PREFIX_RE.finditer(text):
        ans = m.group(1).strip()
        if ans and len(ans) >= 2 and not any(q in ans.lower() for q in ("什么", "啥", "哪首")):
            if ans not in queries:
                queries.append(ans)

    # 3. Domain term bilingual expansion (e.g. "帝国时代2决定版被弃用的最后的可汗版BGM")
    matched_en: list[str] = []
    for zh, en in _TERM_EXPANSIONS:
        if zh in lower and en not in matched_en:
            # Avoid adding broad term if specific term already matched
            if zh == "帝国时代" and any(e.startswith("Age of Empires ") for e in matched_en):
                continue
            if zh == "全战" and "Total War" in matched_en:
                continue
            if zh == "骑砍" and "Mount and Blade" in matched_en:
                continue
            matched_en.append(en)

    if len(matched_en) >= 2:
        base = " ".join(matched_en)
        if "theme" not in base.lower() and "trailer" not in base.lower():
            queries.append(f"{base} theme")
            queries.append(f"{base} extended")
        else:
            queries.append(base)
    elif len(matched_en) == 1 and any(k in lower for k in ("bgm", "主题曲", "原声", "片头", "音乐")):
        queries.append(f"{matched_en[0]} theme")

    # Deduplicate preserving order
    seen: set[str] = set()
    deduped: list[str] = []
    for q in queries:
        qn = q.strip()
        if qn and qn.lower() not in seen:
            seen.add(qn.lower())
            deduped.append(qn)
    return deduped


def score_danmaku_clue(text: str, timestamp: float, max_time: float = 65.0) -> float:
    """Score how likely a danmaku line names a piece of music rather than just asking or chatting."""
    if timestamp > max_time:
        return 0.0
    t = text.strip()
    if len(t) < 4 or len(t) > 120:
        return 0.0
    lower = t.lower()

    # Reject pure questions / praise without factual naming
    if any(p in lower for p in _QUESTION_ONLY_PATTERNS):
        # Unless it also carries a concrete title or expansion term
        if not extract_search_queries_from_text(t):
            return 0.0

    score = 0.0
    if any(k in lower for k in _MUSIC_KEYWORDS):
        score += 2.0
    queries = extract_search_queries_from_text(t)
    if queries:
        score += 3.0 + min(2.0, 0.5 * len(queries))
    if any(sep in t for sep in ("《", "》", ":", "：", "-")):
        score += 0.8
    if "?" in t or "？" in t:
        score -= 2.5
    if timestamp <= 48.0:
        score += 0.5
    return round(score, 2)


def _fetch_video_state(client: httpx.Client, bvid: str) -> dict[str, Any] | None:
    resp = client.get(f"https://www.bilibili.com/video/{bvid}/", headers=_HEADERS)
    if resp.status_code != 200:
        return None
    m = _INITIAL_STATE_RE.search(resp.text)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


def _fetch_danmaku_list(client: httpx.Client, cid: int) -> list[tuple[float, str]]:
    resp = client.get(f"https://comment.bilibili.com/{cid}.xml", headers=_HEADERS)
    if resp.status_code != 200:
        return []
    raw = resp.content
    xml_text = ""
    for decode_fn in (
        lambda b: zlib.decompress(b, -zlib.MAX_WBITS).decode("utf-8", errors="ignore"),
        lambda b: gzip.decompress(b).decode("utf-8", errors="ignore"),
        lambda b: b.decode("utf-8", errors="ignore"),
    ):
        try:
            candidate = decode_fn(raw)
            if "<i" in candidate:
                xml_text = candidate
                break
        except Exception:
            continue
    if not xml_text:
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    out: list[tuple[float, str]] = []
    for elem in root.findall("d"):
        p_attr = elem.attrib.get("p", "")
        try:
            ts = float(p_attr.split(",")[0]) if p_attr else 0.0
        except ValueError:
            ts = 0.0
        txt = (elem.text or "").strip()
        if txt:
            out.append((ts, txt))
    return out


def _select_series_episodes(state: dict[str, Any], target_bvid: str, max_series_eps: int = 5) -> list[tuple[str, str]]:
    """Pick representative early episodes from a Bilibili ugc_season anthology.

    WHY: In long-running series (e.g., episode 16 of 65), viewers stop asking about the recurring
    intro music. The earliest episodes (Ep 1, Ep 2) and episodes shortly before the target
    almost always hold the danmaku/comments where viewers identified the theme song.
    """
    vd = state.get("videoData") or {}
    season = vd.get("ugc_season")
    if not isinstance(season, dict):
        return []
    all_eps: list[tuple[str, str]] = []
    for sec in season.get("sections") or []:
        for ep in sec.get("episodes") or []:
            bv = ep.get("bvid")
            title = ep.get("title") or ""
            if bv:
                all_eps.append((bv, title))
    if not all_eps:
        return []

    target_idx = next((i for i, (bv, _) in enumerate(all_eps) if bv == target_bvid), None)
    picked_indices: list[int] = []
    # Always inspect episode 1 and 2 first
    for idx in (0, 1):
        if idx < len(all_eps) and idx != target_idx:
            picked_indices.append(idx)
    # Also inspect a few episodes leading up to target_idx (to catch mid-series intro changes)
    if target_idx is not None and target_idx > 2:
        step = max(1, (target_idx - 2) // max(1, max_series_eps - len(picked_indices)))
        for idx in range(target_idx - 1, 1, -step):
            if idx not in picked_indices:
                picked_indices.append(idx)
            if len(picked_indices) >= max_series_eps:
                break

    return [all_eps[i] for i in picked_indices[:max_series_eps]]


def _fetch_top_comments(bvid: str, max_comments: int = 30) -> list[dict[str, Any]]:
    """Fetch top/pinned Bilibili comments via yt-dlp (best-effort, fails silently on rate-limit)."""
    try:
        import yt_dlp

        class _Quiet:
            def debug(self, msg: str) -> None:
                pass

            def warning(self, msg: str) -> None:
                pass

            def error(self, msg: str) -> None:
                pass

        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "getcomments": True,
            "logger": _Quiet(),
            "extractor_args": {"bilibili": {"max_comments": [str(max_comments), "all", str(max_comments)]}},
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"https://www.bilibili.com/video/{bvid}/", download=False)
        return list((info or {}).get("comments") or [])
    except Exception:
        return []


def mine_bilibili_clues(
    url_or_bvid: str,
    max_time: float = 65.0,
    scan_series: bool = True,
    max_series_eps: int = 5,
    scan_comments: bool = True,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[list[ClueItem], list[dict[str, Any]], list[str]]:
    """Mine Bilibili BGM tags, description, comments, and current + anthology early-episode danmaku.

    Returns (clues, bgm_tags, prioritized_search_queries).
    """
    m = _BVID_RE.search(url_or_bvid)
    if not m:
        return [], [], []
    target_bvid = m.group(1)

    clues: list[ClueItem] = []
    bgm_tags: list[dict[str, Any]] = []

    with httpx.Client(timeout=12.0, follow_redirects=True) as client:
        state = _fetch_video_state(client, target_bvid)
        if not state:
            return [], [], []

        vd = state.get("videoData") or {}
        target_cid = vd.get("cid")
        target_title = vd.get("title") or target_bvid

        # 1. Official Bilibili BGM tags on target video
        for tag in state.get("tags") or []:
            if tag.get("tag_type") == "bgm":
                tag_name = tag.get("tag_name") or ""
                music_id = tag.get("music_id") or ""
                bgm_tags.append({"tag_name": tag_name, "music_id": music_id})
                qs = extract_search_queries_from_text(tag_name)
                clues.append(
                    ClueItem(
                        source="bgm_tag",
                        episode=target_bvid,
                        timestamp_seconds=None,
                        text=f"B站识别标签: {tag_name} ({music_id})",
                        extracted_queries=qs,
                        score=2.5,  # Lower than specific intro danmaku because B站 tag often hits mid-video BGM
                    )
                )

        # 2. Video description hints
        desc = vd.get("desc") or ""
        for line in desc.splitlines():
            line_clean = line.strip()
            if not line_clean:
                continue
            if any(k in line_clean.lower() for k in ("bgm", "片头", "配乐", "音乐", "ost", "op")):
                qs = extract_search_queries_from_text(line_clean)
                clues.append(
                    ClueItem(
                        source="description",
                        episode=target_bvid,
                        timestamp_seconds=None,
                        text=line_clean[:140],
                        extracted_queries=qs,
                        score=5.0 if qs else 2.0,
                    )
                )

        # 3. Top/pinned comments on target episode
        if scan_comments:
            if on_progress:
                on_progress(f"检查本集高赞/置顶评论线索 ({target_bvid})...")
            for c in _fetch_top_comments(target_bvid, max_comments=25):
                txt = str(c.get("text") or "").strip()
                if not txt:
                    continue
                sc = score_danmaku_clue(txt, 0.0, max_time=max_time)
                if sc >= 3.0:
                    author = c.get("author") or "评论"
                    clues.append(
                        ClueItem(
                            source="comment",
                            episode=f"{target_bvid} (@{author})",
                            timestamp_seconds=None,
                            text=txt[:160],
                            extracted_queries=extract_search_queries_from_text(txt),
                            score=sc + (1.5 if c.get("is_pinned") else 0.5),
                        )
                    )

        # 4. Current episode danmaku
        if target_cid:
            if on_progress:
                on_progress(f"扫描本集弹幕线索 ({target_bvid})...")
            for ts, txt in _fetch_danmaku_list(client, int(target_cid)):
                sc = score_danmaku_clue(txt, ts, max_time=max_time)
                if sc >= 3.0:
                    clues.append(
                        ClueItem(
                            source="danmaku",
                            episode=f"{target_bvid} ({target_title[:20]})",
                            timestamp_seconds=round(ts, 1),
                            text=txt,
                            extracted_queries=extract_search_queries_from_text(txt),
                            score=sc + 1.0,
                        )
                    )

        # 5. Anthology early episodes danmaku
        if scan_series:
            series_eps = _select_series_episodes(state, target_bvid, max_series_eps=max_series_eps)
            if series_eps and on_progress:
                on_progress(f"顺着合集扫描早期分集弹幕 ({len(series_eps)} 集)...")
            for bv, ep_title in series_eps:
                time.sleep(0.25)
                ep_state = _fetch_video_state(client, bv)
                if not ep_state:
                    continue
                ep_cid = (ep_state.get("videoData") or {}).get("cid")
                if not ep_cid:
                    continue
                for ts, txt in _fetch_danmaku_list(client, int(ep_cid)):
                    sc = score_danmaku_clue(txt, ts, max_time=max_time)
                    if sc >= 3.0:
                        clues.append(
                            ClueItem(
                                source="series_danmaku",
                                episode=f"{bv} ({ep_title[:22]})",
                                timestamp_seconds=round(ts, 1),
                                text=txt,
                                extracted_queries=extract_search_queries_from_text(txt),
                                score=sc,
                            )
                        )

    clues.sort(key=lambda c: (-c.score, c.timestamp_seconds if c.timestamp_seconds is not None else 999.0))

    # Build prioritized deduplicated YouTube search queries from highest-scoring clues
    query_scores: dict[str, float] = {}
    for c in clues:
        for q in c.extracted_queries:
            key = q.strip()
            if not key:
                continue
            query_scores[key] = max(query_scores.get(key, 0.0), c.score)
            # Slight bonus when multiple clues mention the same query
            if key in query_scores:
                query_scores[key] += 0.25

    ranked_queries = [
        q for q, _ in sorted(query_scores.items(), key=lambda kv: (-kv[1], len(kv[0])))
    ]
    return clues, bgm_tags, ranked_queries
