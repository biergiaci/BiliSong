"""识别结果的搜索词清洗与候选相关性排序。

B 站分 P / 简介里的歌名常混入文件名后缀、括号译名或连写前缀，直接拿去搜索
会出现“音乐 App 里明明有歌，但三平台候选都是空”或跑偏到其他歌。本模块只做
纯文本处理和排序，不发起网络请求，方便单元测试与三平台复用。
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any


_FILE_EXT_RE = re.compile(
    r"\.(?:lrc|srt|txt|mp3|flac|wav|m4a|aac|ogg|ape|wma|ncm|qmc\d*|krc)(?=\s*$)",
    re.IGNORECASE,
)
_BRACKET_RE = re.compile(r"[\(\[（【][^\)\]）】]*[\)\]）】]")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_ARTIST_SPLIT_RE = re.compile(r"[/／、,，&＆;；|｜_]+|\s+(?:feat\.?|ft\.?|with|x)\s+", re.IGNORECASE)
_INLINE_CREDIT_RE = re.compile(r"^\s*(.+?)\s*[-—–]\s*(.+?)\s*$")
# 「渡 The Crossing」这类“中文歌名 + 拉丁副标题”：平台曲库通常只登记中文主标题。
_CJK_LATIN_SUBTITLE_RE = re.compile(
    r"^(.*?[\u3400-\u9fff\u3040-\u30ff]+)\s*(?:[-–—:：~～]\s*)?[A-Za-z][A-Za-z0-9'&.,:;\- ]*$"
)
_GENERIC_LATIN = {
    "file", "files", "music", "audio", "video", "song", "track", "lyrics", "lyric",
    "mp3", "lrc", "flac", "wav", "m4a", "aac", "ogg", "ape", "txt",
}
_VERSION_WORDS = (
    "cover", "remix", "live", "instrumental", "karaoke", "acoustic", "version",
    "翻唱", "伴奏", "现场", "纯音乐", "钢琴版", "吉他版", "女声版", "男声版", "dj版",
)
# 括号里出现这些词时是版本/角色说明（如 "(Cover 周杰伦)"、"（翻唱）"），
# 不能把括号里的名字当成歌手别名。
_ALIAS_BLOCK_WORDS = _VERSION_WORDS + (
    "翻自", "原唱", "原版", "改编", "演奏", "合唱", "乐队", "组合",
    "词曲", "作词", "作曲", "编曲", "制作", "演唱", "歌手",
)
# 指纹/识别结果里常见的“没有歌手信息”占位写法；它们不是真正的歌手名，不能拿来过滤候选。
_PLACEHOLDER_ARTISTS = {
    "unknown", "unknown artist", "unknown artists", "unknown singer", "unknown artist(s)",
    "various artists", "various", "va", "v.a.", "n/a", "na", "none", "null", "artist",
    "未知", "未知歌手", "未知艺术家", "未知艺人", "佚名", "无名", "群星", "未知作者",
}

# 三平台曲库常用繁简/异体写法不同。只用于比较，不改展示给用户的原文。
_TRAD_TO_SIMP = str.maketrans({
    "師": "师", "學": "学", "業": "业", "樂": "乐", "聲": "声", "雲": "云",
    "夢": "梦", "愛": "爱", "風": "风", "飛": "飞", "鳥": "鸟", "龍": "龙",
    "韓": "韩", "國": "国", "語": "语", "說": "说", "話": "话", "聽": "听",
    "見": "见", "覺": "觉", "親": "亲", "後": "后", "裡": "里", "裏": "里",
    "髮": "发", "發": "发", "時": "时", "間": "间", "門": "门", "問": "问",
    "開": "开", "關": "关", "長": "长", "頭": "头", "總": "总", "東": "东",
    "車": "车", "馬": "马", "魚": "鱼", "島": "岛", "灣": "湾", "緣": "缘",
    "這": "这", "麼": "么", "為": "为", "與": "与", "無": "无", "過": "过",
    "還": "还", "讓": "让", "對": "对", "號": "号", "紅": "红", "線": "线",
    "絆": "绊", "戀": "恋", "傷": "伤", "殺": "杀", "戰": "战", "鬥": "斗",
    "劍": "剑", "貓": "猫", "貝": "贝", "顏": "颜", "願": "愿", "靜": "静",
    "輕": "轻", "轉": "转", "櫻": "樱", "葉": "叶", "螢": "萤", "黃": "黄",
    "張": "张", "陳": "陈", "劉": "刘", "楊": "杨", "鄧": "邓", "謝": "谢",
    "鄭": "郑", "羅": "罗", "蘇": "苏", "許": "许", "吳": "吴", "孫": "孙",
    "趙": "赵", "鍾": "钟", "蕭": "萧", "藝": "艺", "華": "华", "傑": "杰",
    "偉": "伟", "網": "网", "體": "体", "現": "现", "個": "个", "處": "处",
    "謙": "谦", "澤": "泽", "潔": "洁", "倫": "伦", "瀟": "潇", "灑": "洒",
    "鳴": "鸣", "凱": "凯", "鵬": "鹏", "遠": "远", "邊": "边", "詩": "诗",
    "韻": "韵", "麗": "丽", "彈": "弹", "憶": "忆", "駿": "骏", "瑋": "玮",
})


def _nfkc(text: Any) -> str:
    return unicodedata.normalize("NFKC", str(text or ""))


def clean_field(text: Any, *, strip_brackets: bool = False) -> str:
    """清掉首尾文件后缀、下划线和多余空白；可选去掉括号注释。"""
    value = _nfkc(text).replace("_", " ").strip()
    previous = None
    while value != previous:
        previous = value
        value = _FILE_EXT_RE.sub("", value).strip()
    if strip_brackets:
        value = _BRACKET_RE.sub(" ", value)
    return re.sub(r"\s+", " ", value).strip(" -–—·|")


def camel_split(text: Any) -> str:
    """把 ``fileEPlazma`` 这类连写拆为 ``file E Plazma`` 供备选搜索词使用。"""
    return re.sub(r"\s+", " ", _CAMEL_RE.sub(" ", _nfkc(text)).replace("_", " ")).strip()


def simplify_title(title: Any) -> str:
    """去括号副标题、常见文件词和孤立的单字母前缀，保留真正歌名。"""
    value = camel_split(clean_field(title, strip_brackets=True))
    tokens = re.findall(r"[A-Za-z0-9]+|[\u3400-\u9fff\u3040-\u30ff]+", value)
    meaningful = [
        token for token in tokens
        if not (token.isascii() and token.lower() in _GENERIC_LATIN)
        and not (token.isascii() and len(token) == 1)
    ]
    return " ".join(meaningful) or value.strip()


def _compact(text: Any, *, strip_brackets: bool = False) -> str:
    value = clean_field(text, strip_brackets=strip_brackets).translate(_TRAD_TO_SIMP).lower()
    return "".join(ch for ch in value if ch.isalnum())


def _is_version_text(text: Any) -> bool:
    """判断括号/说明文字是否属于翻唱、伴奏、版本或制作角色信息。"""
    lowered = _nfkc(text).translate(_TRAD_TO_SIMP).lower()
    for word in _ALIAS_BLOCK_WORDS:
        if word.isascii():
            if re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", lowered):
                return True
        elif word in lowered:
            return True
    return False


def title_keys(title: Any) -> list[str]:
    """返回原歌名与清洗后歌名的比较键，用于容忍括号注释和 fileE 前缀。"""
    raw = clean_field(title)
    keys: list[str] = []
    for value in (
        _compact(raw, strip_brackets=True),
        _compact(simplify_title(raw), strip_brackets=True),
        _compact(raw),
    ):
        if value and value not in keys:
            keys.append(value)
    return keys


def _title_aliases(title: Any) -> list[str]:
    """给“中文主标题 + 拉丁副标题”补一个只含中文主标题的比较键。"""
    raw = clean_field(title)
    match = _CJK_LATIN_SUBTITLE_RE.match(raw)
    if not match:
        return []
    key = _compact(match.group(1))
    return [key] if key else []


def _title_score(target_keys: list[str], candidate_title: Any) -> float:
    candidate_keys = title_keys(candidate_title)
    if not target_keys or not candidate_keys:
        return 0.0
    best = 0.0
    for target in target_keys:
        for candidate in candidate_keys:
            if target == candidate:
                best = max(best, 1.0)
                continue
            shorter = min(len(target), len(candidate))
            if shorter >= 3 and (target in candidate or candidate in target):
                best = max(best, 0.86)
                continue
            # 拉丁字母歌名允许一个字母的拼写偏差（如 PLASMA / Plazma）。
            if target.isascii() and candidate.isascii() and shorter >= 4:
                ratio = SequenceMatcher(None, target, candidate).ratio()
                if ratio >= 0.80:
                    best = max(best, 0.62 + 0.2 * ratio)
    return best


def _artist_parts(artist: Any) -> list[str]:
    raw = _nfkc(artist).translate(_TRAD_TO_SIMP).lower()
    base = _BRACKET_RE.sub(" ", raw)
    placeholders = {_compact(item) for item in _PLACEHOLDER_ARTISTS}

    def _split_parts(text: str) -> list[str]:
        # "N/A" 会被斜杠分词拆成 n / a，先在整串层面识别并清掉。
        text = re.sub(r"(?<![a-z0-9])n\s*/\s*a(?![a-z0-9])", " ", text, flags=re.IGNORECASE)
        # 占位歌手既可能是带空格的 "Unknown Artist"，也可能是 "N/A"、"V.A." 这类被
        # _compact 去掉了标点的写法；统一在 compact 后比较，避免它们被当成真实歌手。
        parts: list[str] = []
        for piece in _ARTIST_SPLIT_RE.split(text):
            compact = _compact(piece)
            if compact and compact not in placeholders:
                parts.append(compact)
        return parts

    parts = _split_parts(base)
    alias_chunks: list[str] = []
    blocked_bracket = False
    for group in _BRACKET_RE.findall(raw):
        inner = group[1:-1].strip()
        if not inner:
            continue
        if _is_version_text(inner):
            blocked_bracket = True
            continue
        inner_parts = _split_parts(inner)
        if inner_parts:
            alias_chunks.append(inner)
            for part in inner_parts:
                if part not in parts:
                    parts.append(part)
        else:
            blocked_bracket = True

    # 同时保留完整写法（原名 compact，如 "冯沁苑买辣椒也用券"），兼容目标歌手
    # 直接写成 "冯沁苑 买辣椒也用券" 的情况。若括号是版本/翻唱说明则不做合并，
    # 避免把 "某歌手(Cover 周杰伦)" 合并后误把周杰伦当别名命中。
    if alias_chunks and not blocked_bracket:
        combined = _compact(raw)
        if combined and combined not in placeholders and combined not in parts:
            parts.append(combined)
    return parts


def is_placeholder_artist(artist: Any) -> bool:
    """歌手字段为空或是 Unknown Artist 之类的占位写法。"""
    return not _artist_parts(artist)


def _artist_part_match(target: str, candidate: str) -> bool:
    """歌手片段比较：2 字母缩写只接受精确相等，较长名字才允许包含／别名写法。"""
    if not target or not candidate:
        return False
    if target == candidate:
        return True
    if min(len(target), len(candidate)) < 3:
        return False
    return target in candidate or candidate in target


def _artist_score(target_artist: Any, candidate_artist: Any, candidate_title: Any = "") -> float:
    targets = _artist_parts(target_artist)
    if not targets:
        return 0.5
    candidates = _artist_parts(candidate_artist)
    title_compact = _compact(candidate_title)
    if not candidates:
        # 候选没有可靠歌手信息（空字段或 Unknown Artist 等占位）：既不能确认也不能
        # 否认，给中性分而不是拿去过滤候选。
        return 0.5
    matched = 0.0
    for target in targets:
        qualities = [
            1.0 if target == candidate else 0.72
            for candidate in candidates
            if _artist_part_match(target, candidate)
        ]
        if qualities:
            matched += max(qualities)
    if matched > 0:
        # 目标歌手全部命中得 1.0；只命中部分（如“薛之谦/韩红”只查到韩红）按比例给分。
        return 0.55 + 0.45 * matched / len(targets)
    if any(_artist_part_match(target, title_compact) for target in targets):
        return 0.55
    return 0.0


def _embedded_artist_keys(title: Any, target_artist: Any, candidate_artist: Any) -> list[str]:
    """目标歌名末尾粘了候选歌手名（如“高尚 薛之谦”）时，补一个剥离歌手后的歌名键。"""
    if _artist_parts(target_artist):
        return []
    candidate_parts = _artist_parts(candidate_artist)
    if not candidate_parts:
        return []
    text = _nfkc(title).translate(_TRAD_TO_SIMP)
    tokens = re.findall(r"[A-Za-z0-9]+|[\u3400-\u9fff\u3040-\u30ff]+", text)
    if len(tokens) < 2:
        return []
    tail = tokens[-1].lower()
    if not any(tail == candidate for candidate in candidate_parts):
        return []
    key = _compact(" ".join(tokens[:-1]))
    return [key] if key else []


def _candidate_forms(candidate: dict[str, Any], title: Any, artist: Any) -> list[tuple[str, str]]:
    """候选名里内嵌“歌手 - 歌名”时，补充拆分后的 (title, artist) 组合。

    平台候选的 ``name`` 偶尔自带歌手（如 ``AI - 薛之谦``），只按整串歌名比较会被
    当成长标题，导致正确候选被过滤。原始 form 始终保留，拆分 form 只用于补救。
    """
    name = candidate.get("name") or ""
    artists = candidate.get("artists") or ""
    forms: list[tuple[str, str]] = [(name, artists)]
    match = _INLINE_CREDIT_RE.match(clean_field(name))
    if not match:
        return forms
    left, right = match.group(1).strip(), match.group(2).strip()
    targets = _artist_parts(artist)
    candidate_parts = _artist_parts(artists)
    left_parts = _artist_parts(left)
    right_parts = _artist_parts(right)

    def _is_artist_side(parts: list[str]) -> bool:
        if not parts:
            return False
        if targets and any(_artist_part_match(t, p) for t in targets for p in parts):
            return True
        return bool(candidate_parts and any(_artist_part_match(c, p) for c in candidate_parts for p in parts))

    # 歌名 - 歌手 的正常顺序：右半能对上目标歌手或候选自身歌手字段。
    if _is_artist_side(right_parts):
        forms.append((left, right))
    # 歌手 - 歌名 的反向顺序：左半对得上目标歌手，右半就是歌名。
    if targets and left_parts and any(_artist_part_match(t, l) for t in targets for l in left_parts):
        if _title_score(title_keys(title), right) > 0:
            forms.append((right, left))
    # 歌名 - 歌手（或歌名 - 副标题）：左半已经对上目标歌名时，右半可当歌手；
    # 若候选自带 artists 字段则优先以字段为准，避免把副标题误当歌手。
    if left and _title_score(title_keys(title), left) > 0:
        forms.append((left, artists if _artist_parts(artists) else right))
    # 去重
    unique: list[tuple[str, str]] = []
    for form in forms:
        if form not in unique:
            unique.append(form)
    return unique


def candidate_relevance(
    candidate: dict[str, Any],
    title: Any,
    artist: Any = "",
    *,
    relaxed: bool = False,
    allow_inline_credit: bool = True,
) -> float | None:
    """候选与目标歌曲的相关度；0 表示跑偏，None 表示不应展示。

    ``allow_inline_credit=False`` 时只看候选自带的 name/artists 字段，
    不从“歌名 - 歌手”这类内嵌写法的 name 里反推新的切分组合；
    用于比较“歌名/歌手”两种顺序哪一个与平台返回字段更直接吻合。
    """
    has_artist = bool(_artist_parts(artist))
    target_base = title_keys(title)
    for alias in _title_aliases(title):
        if alias not in target_base:
            target_base.append(alias)
    best: float | None = None
    forms = (
        _candidate_forms(candidate, title, artist)
        if allow_inline_credit
        else [(candidate.get("name") or "", candidate.get("artists") or "")]
    )
    for candidate_name, candidate_artist in forms:
        target_keys = list(target_base)
        for key in _embedded_artist_keys(title, artist, candidate_artist):
            if key not in target_keys:
                target_keys.append(key)
        title_score = _title_score(target_keys, candidate_name)
        if title_score <= 0:
            continue
        artist_score = _artist_score(artist, candidate_artist, candidate_name)
        if has_artist and artist_score <= 0:
            # 同名不同歌手只在明确标注翻唱/伴奏等版本时保留，避免同名异曲被当原曲。
            lowered = _nfkc(candidate_name).lower()
            if title_score < 0.95 or not any(word in lowered for word in _VERSION_WORDS):
                if not relaxed:
                    continue
                # 放宽模式（严格筛选后该平台没有任何候选时才启用）：保留同名但歌手对不上的候选，
                # 排在歌手吻合的候选项后面，让用户自己核对。
                artist_score = 0.05
            else:
                artist_score = 0.25
        score = round(2.5 * title_score + 1.5 * artist_score, 3)
        if best is None or score > best:
            best = score
    return best


def rank_candidates(
    candidates: list[dict[str, Any]],
    title: Any,
    artist: Any = "",
    *,
    relaxed: bool = False,
) -> list[dict[str, Any]]:
    """过滤跑偏结果，并把歌名、歌手都吻合的版本排在前面。"""
    scored: list[tuple[float, int, dict[str, Any]]] = []
    for index, candidate in enumerate(candidates):
        score = candidate_relevance(candidate, title, artist, relaxed=relaxed)
        if score is not None:
            scored.append((score, -index, candidate))
    scored.sort(key=lambda part: (part[0], part[1]), reverse=True)
    return [candidate for _, _, candidate in scored]


def build_search_queries(title: Any, artist: Any = "", fallback_query: Any = "") -> list[str]:
    """生成按优先级排列的有限搜索词，全部做去重。"""
    raw_title = clean_field(title)
    raw_artist = clean_field(artist)
    raw_query = clean_field(fallback_query)

    queries: list[str] = []

    def add(text: str) -> None:
        value = re.sub(r"\s+", " ", str(text or "")).strip()
        if value and value.lower() not in {item.lower() for item in queries}:
            queries.append(value)

    if raw_title:
        add(f"{raw_title} {raw_artist}")
    if raw_query:
        add(raw_query)

    short_title = clean_field(raw_title, strip_brackets=True)
    short_artist = clean_field(raw_artist, strip_brackets=True)
    if short_title:
        add(f"{short_title} {short_artist}")

    simple_title = simplify_title(raw_title)
    if simple_title:
        add(f"{simple_title} {short_artist}")
    # 最后再试一次纯歌名：QQ 建议接口对“歌名 歌手”往往只返回 1 条，纯歌名反而能带回更多候选。
    if simple_title:
        add(simple_title)
    elif raw_title:
        add(raw_title)

    # 如果没有歌名/歌手（手动搜索），仍尝试清理括号与拆 camelCase 的版本。
    if not raw_title and raw_query:
        add(clean_field(camel_split(clean_field(raw_query, strip_brackets=True))))
        add(camel_split(raw_query))

    return queries[:5]
