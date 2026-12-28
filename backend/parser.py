"""B站歌单文字解析：从简介、置顶评论、热评、分P标题中提取“时间 + 歌名 + 歌手”。"""
from __future__ import annotations

import html
import re
import unicodedata
from typing import Any

URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
TS_TOKEN_RE = re.compile(r"(?<!\d)(?:\d{1,2}:)?\d{1,2}:\d{2}(?:\.\d+)?(?!\d)")
LEADING_TS_RE = re.compile(
    r"^\s*[\[\(（【]?\s*((?:\d{1,2}:)?\d{1,2}:\d{2}(?:\.\d+)?)\s*[\]\)）】]?\s*[-–—~·.:：|、]*\s*"
)
TRAILING_TS_RE = re.compile(r"\s*[\[\(（【]?\s*(?:\d{1,2}:)?\d{1,2}:\d{2}(?:\.\d+)?\s*[\]\)）】]?\s*$")
LEADING_NUM_RE = re.compile(
    r"^\s*(?:[Pp]\d{1,3}\s*[-–—.:：、)\s]+|\(?\d{1,3}\)?\s*[.、:：\)\]-]\s*|[①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳]\s*)"
)
GUILLEMET_RE = re.compile(r"《([^》]+)》")
SEPARATOR_RE = re.compile(
    r"\s+(?:feat\.?|ft\.?|featuring)\s*|\s+(?:-|—|–|/|／|by)\s+|\s*[-—–]\s*",
    re.IGNORECASE,
)
# 评论区/简介里的“句子”常以这些词开头；歌单与分P标题里它们同样可能是真实歌名的开头
# （如“你还要我怎样”“第几个100天”“如果当时”“终于等到你”），所以只在严格的评论模式下启用。
_PROSE_PREFIXES = (
    "@", "回复", "UP主", "up主", "第", "这", "你", "我", "大家", "如果",
    "有没有", "求", "请问", "终于", "居然",
)
_ALWAYS_NOISE_PREFIXES = ("@", "回复", "UP主", "up主")

NOISE_KEYWORDS = (
    "三连", "一键三连", "关注", "投币", "点赞", "收藏", "转发", "求个",
    "感谢", "侵权", "仅供", "侵删", "目录", "时间轴", "列表", "网易云",
    "qq音乐", "酷狗", "qq群", "粉丝群", "公众号", "置顶", "评论区", "私信",
)
PROMO_KEYWORDS = ("三连", "一键三连", "投币", "求个", "私信", "粉丝群", "公众号", "商务")


def normalize_text(text: str) -> str:
    # 评论区/简介接口与手动粘贴的文本可能带 &#39;、&amp; 等 HTML 实体，先解码再规范化。
    decoded = html.unescape(str(text or ""))
    normalized = unicodedata.normalize("NFKC", decoded)
    return "".join(c for c in normalized if ord(c) <= 0xFFFF and c not in ("\ufe0f", "\u200d"))


def parse_timestamp(token: str) -> float | None:
    try:
        parts = [float(p) for p in token.split(":")]
    except Exception:
        return None
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return None


def format_timestamp(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    total = int(round(float(seconds)))
    return f"{total // 60:02d}:{total % 60:02d}"


def _split_inline_items(text: str) -> list[str]:
    """把“0:00 歌A / 4:22 歌B”拆成多行；普通歌曲名中的连字符不会被当作时间戳。"""
    matches = list(TS_TOKEN_RE.finditer(text))
    if len(matches) < 2 or matches[0].start() > 6:
        return [text]
    pieces: list[str] = []
    start = 0
    for m in matches[1:]:
        piece = re.sub(r"[\s/|｜;；,，、~\-–—]+$", "", text[start:m.start()]).strip()
        if piece:
            pieces.append(piece)
        start = m.start()
    tail = text[start:].strip()
    if tail:
        pieces.append(tail)
    return pieces or [text]


def _strip_prefixes(line: str) -> tuple[str, float | None]:
    cur = line.strip()
    timestamp: float | None = None
    m = LEADING_TS_RE.match(cur)
    if m:
        timestamp = parse_timestamp(m.group(1))
        cur = cur[m.end():].strip()
    prev = None
    while cur != prev:
        prev = cur
        cur = LEADING_NUM_RE.sub("", cur).strip()
    tm = TRAILING_TS_RE.search(cur)
    if tm and timestamp is None:
        timestamp = parse_timestamp(tm.group(0).strip(" []()（）【】"))
    cur = TRAILING_TS_RE.sub("", cur).strip()
    return cur, timestamp


def _split_title_artist(text: str) -> tuple[str, str, bool]:
    """拆分“歌名 + 歌手”。

    返回 ``(title, artist, order_ambiguous)``。中文歌单里既常见
    ``歌名 - 歌手``（如 ``AI - 薛之谦``），也常见 ``歌手-歌名``
    （如 ``卢广仲-刻在我心底的名字``）。连字符/斜杠无法单靠字面区分，
    因此标记为可交换顺序，由后续带平台检索的匹配流程选择更可信的一侧。
    """
    g_match = GUILLEMET_RE.search(text)
    if g_match:
        song = g_match.group(1).strip()
        rest = (text[: g_match.start()] + " " + text[g_match.end():]).strip()
        # 注意：这里不能用字符类包含 b/y，否则会把英文歌手（如 Beyond）的首尾字母剥掉。
        rest = re.sub(r"^[-—–/|:：\s]+|[-—–/|:：\s]+$", "", rest).strip()
        rest = re.sub(r"^by\s+", "", rest, flags=re.IGNORECASE).strip()
        rest = re.sub(r"\s+by$", "", rest, flags=re.IGNORECASE).strip()
        rest = re.sub(r"^(?:发现|来自|音乐|歌曲|BGM)[:：\s]*", "", rest, flags=re.IGNORECASE).strip()
        if song:
            return song, rest, False
    sep_match = SEPARATOR_RE.search(text)
    parts = SEPARATOR_RE.split(text, maxsplit=1)
    if len(parts) == 2:
        left = parts[0].strip("《》「」『』\"' ")
        right = parts[1].strip("《》「」『』\"' ")
        if left and right and len(left) <= 60 and len(right) <= 40:
            separator = (sep_match.group(0) if sep_match else "").lower()
            explicit_title_first = bool(
                re.search(r"feat\.?|featuring|\bft\.?|\bby\b", separator)
            )
            return left, right, not explicit_title_first
    return text.strip("《》「」『』\"' "), "", False


def _is_noise_line(raw: str, cleaned: str, has_time: bool, *, prose_noise: bool = False) -> bool:
    if not cleaned:
        return True
    # 单字歌名（“7”“爱”“渡”）是合法的；只有在解析评论句子时才把单字符行当噪声。
    if prose_noise and len(cleaned) <= 1:
        return True
    if URL_RE.fullmatch(raw.strip()):
        return True
    lower = cleaned.lower()
    if cleaned.endswith((":", "：")) and len(cleaned) < 30:
        return True
    if re.match(r"^(?:歌曲|歌名|曲名|曲目|音乐|BGM|本期歌单|歌单)\s*[:：]", cleaned, re.IGNORECASE):
        return True
    if has_time:
        promo_hits = sum(1 for kw in PROMO_KEYWORDS if kw in cleaned)
        if promo_hits >= 1 and len(cleaned) > 24:
            return True
        if len(cleaned) > 80:
            return True
        return False
    has_separator = bool(SEPARATOR_RE.search(cleaned) or GUILLEMET_RE.search(cleaned))
    if not has_separator:
        for kw in NOISE_KEYWORDS:
            if kw in lower:
                return True
    if len(cleaned) > 48:
        return True
    if cleaned.startswith(_ALWAYS_NOISE_PREFIXES):
        return True
    if prose_noise and cleaned.startswith(_PROSE_PREFIXES):
        return True
    return False


def parse_song_list(text: str, *, prose_noise: bool = False) -> list[dict[str, Any]]:
    """解析歌单文本。

    ``prose_noise`` 仅用于热评这类自由文本：启用“句子”前缀与单字符噪声过滤。
    简介、置顶评论、分P标题和手动粘贴的歌单默认关闭，避免误杀真实歌名。
    """
    if not text or not text.strip():
        return []
    songs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in normalize_text(text).splitlines():
        raw_line = raw.strip()
        if not raw_line:
            continue
        for piece in _split_inline_items(raw_line):
            piece = piece.strip()
            if not piece or URL_RE.fullmatch(piece):
                continue
            cleaned, timestamp = _strip_prefixes(piece)
            cleaned = URL_RE.sub("", cleaned).strip()
            if _is_noise_line(piece, cleaned, timestamp is not None, prose_noise=prose_noise):
                continue
            title, artist, order_ambiguous = _split_title_artist(cleaned)
            title = title.strip(" -–—~·.:：|、")
            if not title or len(title) < 1:
                continue
            if prose_noise and timestamp is None and len(title) < 2:
                continue
            # 去掉偶尔混入的纯符号或只有“歌名：”的行
            if not re.search(r"[\w\u4e00-\u9fff]", title):
                continue
            query = f"{title} {artist}".strip() if artist else title
            key = f"{title.lower()}::{artist.lower()}"
            if key in seen:
                continue
            seen.add(key)
            songs.append({
                "title": title,
                "artist": artist,
                "order_ambiguous": order_ambiguous,
                "query": query,
                "raw": piece,
                "time_seconds": timestamp,
                "time": format_timestamp(timestamp),
            })
    return songs


def parse_from_video(video_info: dict[str, Any]) -> dict[str, Any]:
    candidates: list[dict[str, Any]] = []
    video_title_key = re.sub(r"[\s\W_]+", "", str(video_info.get("title") or "")).lower()

    def add(source: str, label: str, text: str, *, prose_noise: bool = False) -> None:
        text_key = re.sub(r"[\s\W_]+", "", str(text or "")).lower()
        # 很多 UP 主把简介直接填成标题；把整段“简介”当成一首歌是假歌单，会让智能模式
        # 错误地走文字链路。整段文本与视频标题相同（忽略标点空格）时直接跳过。
        if source != "pages" and video_title_key and text_key == video_title_key:
            return
        songs = parse_song_list(text, prose_noise=prose_noise)
        if songs:
            candidates.append({"source": source, "label": label, "text": text, "songs": songs})

    if video_info.get("pinned_comment"):
        add("pinned_comment", "UP主置顶评论", video_info["pinned_comment"])
    if video_info.get("desc"):
        add("desc", "视频简介", video_info["desc"])
    pages = video_info.get("pages") or []
    parts = [str(p.get("part") or "") for p in pages if p.get("part")]
    if len(parts) > 1:
        add("pages", "分P标题", "\n".join(parts))
    for i, c in enumerate(video_info.get("hot_comments") or []):
        message = c.get("message", "")
        hot_songs = parse_song_list(message, prose_noise=True)
        # 热评是自由文本（如“上班每天烟酒加身，辞职准备开始健身了\n一个赞十俯卧撑”），
        # 没有时间轴、没有歌手、也没有《》书名的多行口语很容易被误当歌单。
        # 只有出现结构化信号（时间轴/歌手/《》）时才采信热评，否则宁可不解析，让智能模式走音频识别。
        has_timeline = any(s.get("time_seconds") is not None for s in hot_songs)
        has_artist = any(s.get("artist") for s in hot_songs)
        if hot_songs and not (has_timeline or has_artist or "《" in message):
            continue
        add("hot_comment", f"热门评论#{i + 1}", message, prose_noise=True)

    def score(c: dict[str, Any]) -> float:
        songs = c["songs"]
        timed = sum(1 for s in songs if s.get("time_seconds") is not None)
        base = {"pinned_comment": 4, "desc": 2, "hot_comment": 1, "pages": 1}.get(c["source"], 0)
        return len(songs) * 10 + timed * 3 + base

    candidates.sort(key=score, reverse=True)
    best = None
    # 分P是“一P一首歌”的结构化一手数据，比简介/热评里数出来的行数可靠。
    # 当分P标题能解析出至少两首且覆盖至少一半分P时，优先用分P，避免简介里附带
    # 专辑曲目或热评多写几行就把真正的视频歌单挤掉。
    if len(parts) > 1:
        for c in candidates:
            if (
                c["source"] == "pages"
                and len(c["songs"]) >= 2
                and len(c["songs"]) * 2 >= len(parts)
            ):
                best = c
                break
    if best is None:
        best = candidates[0] if candidates else None
    songs = best["songs"] if best else []
    return {
        "source": best["source"] if best else None,
        "source_label": best["label"] if best else None,
        "songs": songs,
        "timed_count": sum(1 for s in songs if s.get("time_seconds") is not None),
        "sources": [
            {"source": c["source"], "label": c["label"], "song_count": len(c["songs"])}
            for c in candidates
        ],
    }
