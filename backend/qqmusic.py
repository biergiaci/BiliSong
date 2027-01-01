"""QQ 音乐接口的独立实现：扫码登录、搜索、歌单读取与写入。

不再依赖 qqmusic-api-python；直接调用 QQ 音乐公开网页接口与登录接口，
登录凭据保存在 BILISONG_DATA（缺省为 data/qq_cookies.json）。
"""
from __future__ import annotations

import asyncio
import base64
import json
import math
import os
import random
import re
import time
import unicodedata
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

import httpx

from backend.matching import normalize_search_text

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("BILISONG_DATA") or (ROOT / "data"))
COOKIE_FILE = DATA_DIR / "qq_cookies.json"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": UA,
    "Referer": "https://y.qq.com/",
    "Accept": "application/json, text/plain, */*",
}
MUSICU_URL = "https://u.y.qq.com/cgi-bin/musicu.fcg"
# 匿名搜索被 u.y.qq.com 按 IP 风控返回 2001 时，官方 Lite/旧客户端域名可作兜底。
SEARCH_MUSICU_URLS = (
    MUSICU_URL,
    "https://lite.y.qq.com/cgi-bin/musicu.fcg",
    "https://shu6.y.qq.com/cgi-bin/musicu.fcg",
    "https://u6.y.qq.com/cgi-bin/musicu.fcg",
)
SEARCH_URL = "https://c.y.qq.com/soso/fcgi-bin/client_search_cp"
SEARCH_SUGGEST_URL = "https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg"

# 短时缓存完整搜索结果：连续重复搜索同一首歌（或同一页面重试）时不再请求 QQ，
# 也避免匿名 IP 配额被重复测试迅速耗尽。仅缓存含相关命中的结果，不缓存拼音噪声兜底。
SEARCH_CACHE_TTL = 120.0
_SEARCH_CACHE: dict[tuple[str, str, int], tuple[float, list[dict[str, Any]]]] = {}
_SEARCH_CACHE_MAX = 128

# 一次搜索的总预算与桌面完整曲库搜索的分页参数。QQ 桌面搜索单页可以接受
# num_per_page=50（实测 50 条），旧代码硬编码 20 会把 21~50 条候选直接丢掉。
SEARCH_BUDGET_SECONDS = 7.5
SMARTBOX_TIMEOUT_SECONDS = 2.5
SMARTBOX_HIT_DESKTOP_GRACE_SECONDS = 2.5
DESKTOP_PAGE_SIZE = 50
DESKTOP_MAX_RESULTS = 100
DESKTOP_MAX_PAGES = 4
SEARCH_RATE_LIMIT_RETRY_SECONDS = 0.6

_QQ_STATUS_RE = re.compile(r"ptuiCB\((.*?)\)")
_QQ_ARGS_RE = re.compile(r"'((?:\\.|[^'])*)'")
_QQ_SIGX_RE = re.compile(r"(?:\?|&)ptsigx=(.+?)&s_url")
_QQ_UIN_RE = re.compile(r"(?:\?|&)uin=(.+?)&service")

_LOGIN_ERRORS = {
    1000: "授权已失效，请重新扫码",
    104400: "授权已过期，请重新扫码",
    104401: "授权已过期，请重新扫码",
    20261: "登录参数错误",
    20271: "验证码错误",
    20272: "账号绑定异常",
    20274: "账号绑定缺失",
    20277: "账号受限制",
    20278: "账号受限制",
    20279: "登录设备数量超限",
    20450: "账号已被封禁",
    104604: "操作过于频繁，请稍后再试",
}

# QQ 音乐官方前端错误码：80081=歌单重名，4=名称过长，12=名称非法。
# 旧版 Android 输入框上限为 40，后端按 40 做防御性截断；桌面前端自己的 20 字限制
# 只是 UI 约束，后端不能把 21-40 字的正常歌单名截短导致与用户输入不一致。
PLAYLIST_NAME_MAX = 40
PLAYLIST_FALLBACK_NAME = "B站收藏歌单"


class QQMusicError(RuntimeError):
    pass


def _hash33(text: str, seed: int = 0) -> int:
    value = seed
    for char in text:
        value = ((value << 5) + value + ord(char)) & 0xFFFFFFFF
    return value & 2147483647


def _norm(name: str) -> str:
    return "".join(
        ch for ch in normalize_search_text(name)
        if ch.isalnum() or "\u4e00" <= ch <= "\u9fff"
    )


def _search_terms(text: str) -> list[str]:
    """把搜索词拆成用于覆盖判断的词元。

    歌名/歌手之间的空格、斜杠、连字符、顿号等都是分隔符，不能像旧实现那样先
    按空白切一次，再把 "韩红/薛之谦" 合成 "韩红薛之谦" 去整串匹配——候选的
    artists 字段是 "韩红 / 薛之谦"，这样会把本来正确的命中判成不相关。
    """
    normalized = normalize_search_text(text)
    # 拉丁字母/数字成段，其余文字（中文、日文、带音标字符等）按连续段保留。
    return re.findall(r"[a-z0-9]+|[^\W_]+", normalized)


def _query_key(text: str) -> str:
    return re.sub(
        r"\s+",
        " ",
        unicodedata.normalize("NFKC", str(text or "")).strip().casefold(),
    )


def _search_title_query(keyword: str) -> str:
    """从 "歌名 - 歌手/歌手" 这类写法里保守提取纯歌名查询。"""
    text = str(keyword or "").strip()
    match = re.match(r"^(.*?)\s+[-–—|｜]\s+(.+)$", text)
    if not match:
        return ""
    candidate = match.group(1).strip()
    if not candidate or _query_key(candidate) == _query_key(text):
        return ""
    return candidate


def _title_query_from_items(keyword: str, items: list[dict[str, Any]]) -> str:
    """用 smartbox 返回的歌曲名作为纯歌名补搜词（前提是它确实来自原查询）。"""
    key = _query_key(keyword)
    compact_keyword = _norm(keyword)
    for item in items:
        if not _search_hit_matches(keyword, item):
            continue
        name = str(item.get("name") or "").strip()
        if not name or _query_key(name) == key:
            continue
        compact_name = _norm(name)
        if compact_name and compact_name in compact_keyword:
            return name
    return ""


def _dedupe_song_results(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[Any] = set()
    merged: list[dict[str, Any]] = []
    for item in items:
        song_id = item.get("id")
        if song_id in seen:
            continue
        seen.add(song_id)
        merged.append(item)
    return merged


def _search_hit_matches(keyword: str, item: dict[str, Any]) -> bool:
    """候选的歌名/歌手是否覆盖查询词的全部词元，用于识别搜索接口跑偏（如 "AI" 被当拼音）。"""
    tokens = _search_terms(keyword)
    if not tokens:
        return False
    haystack = normalize_search_text(
        f"{item.get('name') or ''} {item.get('artists') or ''}"
    )
    for token in tokens:
        if token.isascii():
            # 短拉丁词按词边界匹配，避免 "AI" 误命中 "Rain"/"Aimer" 这类歌名/歌手。
            if re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", haystack) is None:
                return False
        elif token not in haystack:
            return False
    return True


def _prefer_search_suffix(keyword: str) -> bool:
    """单个 2 字母以内的纯拉丁词（如 "AI"）会被 QQ 搜索当拼音联想，直接走后缀查询。"""
    text = str(keyword or "").strip()
    if not text or not text.isascii() or not text.isalpha():
        return False
    return len(text) <= 2


def _positive_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _credential_expires_at(credential: dict[str, Any] | None) -> float | None:
    """按本地扫码凭据的创建时间 + 有效期估算过期时间戳（秒）。

    QQ 不同登录链路返回的 musickeyCreateTime/keyExpiresIn 可能是秒或毫秒。
    创建时间大于 1e12 时按毫秒处理且有效期同单位换算；创建时间为秒时，
    有效期大于 1e8 也按毫秒兼容（秒级有效期通常不会长达三年，而毫秒级的
    三天有效期是 2.592e8）。字段缺失或非法时返回 None，保留旧凭据可用的
    兼容行为。
    """
    if not isinstance(credential, dict):
        return None
    created = _positive_number(credential.get("musickeyCreateTime"))
    lifetime = _positive_number(credential.get("keyExpiresIn"))
    if created is None or lifetime is None:
        return None
    created_is_ms = created >= 1_000_000_000_000
    if created_is_ms:
        created /= 1000.0
        lifetime /= 1000.0
    elif lifetime >= 100_000_000:
        lifetime /= 1000.0
    return created + lifetime


def _credential_expired(
    credential: dict[str, Any] | None, now: float | None = None
) -> bool:
    """本地凭据是否已到期；恰好到达过期时刻也视为过期。"""
    expires_at = _credential_expires_at(credential)
    if expires_at is None:
        return False
    return (time.time() if now is None else now) >= expires_at


def _write_type(song_type: int) -> int:
    if song_type in (0, 1):
        return 0
    if song_type in (5, 111, 112, 113):
        return song_type
    return 1


def _safe_playlist_name(name: str) -> str:
    """把用户输入的歌单名清洗成安全名字.

    QQ 音乐对歌单名的限制是：过长返回 4、非法字符返回 12、重名返回 80081（重名由
    _create_playlist 自动加后缀重试处理）。这里只做防御性清洗：去掉 emoji、引号、
    控制符/零宽字符、间隔号等符号，保留中英文/数字/空格/_/-，长度上限 40；不会把
    20-40 字的正常名字截短，避免与用户原始歌单名错配。
    """
    raw = str(name or "")
    try:
        raw = raw.encode("utf-8", "ignore").decode("utf-8")
    except Exception:
        raw = str(name or "")
    text = unicodedata.normalize("NFKC", raw)
    chars: list[str] = []
    for char in text:
        code = ord(char)
        if code < 0x20 or 0x7F <= code <= 0x9F:
            chars.append(" ")
        elif (
            0x200B <= code <= 0x200F
            or 0x2028 <= code <= 0x202E
            or 0x2060 <= code <= 0x206F
            or 0xFE00 <= code <= 0xFE0F
            or code == 0xFEFF
        ):
            continue
        elif char in "\"'`“”‘’＂＇":
            continue
        elif char.isalnum() or char in " _-":
            chars.append(char)
        else:
            chars.append(" ")
    cleaned = re.sub(r"[\s_]+", " ", "".join(chars)).strip(" _-")
    cleaned = "".join(list(cleaned)[:PLAYLIST_NAME_MAX]).strip(" _-")
    return cleaned or PLAYLIST_FALLBACK_NAME


def _login_type_of(credential: dict[str, Any]) -> int:
    """推断 QQ 音乐登录类型：1=微信，2=QQ。"""
    raw = credential.get("loginType") or credential.get("tmeLoginType")
    try:
        value = int(raw)
        if value in (1, 2):
            return value
    except (TypeError, ValueError):
        pass
    return 1 if str(credential.get("musickey") or "").startswith("W_X") else 2


class QQMusicClient:
    def __init__(self) -> None:
        self._session_expired = False
        self.last_search_diagnostics: dict[str, Any] = {}
        self._credential: dict[str, Any] | None = self._load_credential()
        self._pending: dict[str, dict[str, Any]] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._lock = asyncio.Lock()

    # ---------- 凭据管理 ----------

    def _load_credential(self) -> dict[str, Any] | None:
        try:
            raw = json.loads(COOKIE_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("musicid") and raw.get("musickey"):
                if _credential_expired(raw):
                    # 过期凭据不能继续作为登录态使用，也不能继续留在磁盘上让后续
                    # 进程误判已登录；refresh_token 等字段同样不再可信。
                    self._session_expired = True
                    try:
                        COOKIE_FILE.unlink()
                    except OSError:
                        pass
                    return None
                self._session_expired = False
                return raw
        except Exception:
            pass
        return None

    def _save_credential(self, credential: dict[str, Any]) -> None:
        COOKIE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = COOKIE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(credential, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(COOKIE_FILE)
        self._credential = credential
        self._session_expired = False

    def _clear_credential(self) -> None:
        self._credential = None
        try:
            COOKIE_FILE.unlink()
        except FileNotFoundError:
            pass

    def _active_credential(self) -> dict[str, Any] | None:
        """返回仍在有效期内的登录凭据；发现过期时立即清理并返回 None。"""
        credential = self._credential
        if credential is not None and _credential_expired(credential):
            self._session_expired = True
            self._clear_credential()
            return None
        return credential

    @staticmethod
    def _uid_of(credential: dict[str, Any] | None) -> str:
        if not credential:
            return ""
        return str(credential.get("str_musicid") or credential.get("musicid") or "").strip()

    def get_login_status(self) -> dict[str, Any]:
        credential = self._credential
        if credential is not None and _credential_expired(credential):
            self._session_expired = True
            self._clear_credential()
            credential = None
        logged = bool(credential and self._uid_of(credential) not in ("", "0") and credential.get("musickey"))
        uid = self._uid_of(credential) if logged and credential else None
        nickname = None
        if logged and credential:
            nickname = str(credential.get("nick") or credential.get("nickname") or f"QQ 音乐用户 {uid}")
        expires_at = _credential_expires_at(credential) if credential else None
        needs_relogin = bool(self._session_expired and not logged)
        return {
            "logged_in": logged,
            "platform": "qq",
            "user_id": uid,
            "nickname": nickname,
            "avatar": str((credential or {}).get("headurl") or (credential or {}).get("avatar") or ""),
            "expired": needs_relogin,
            "needs_relogin": needs_relogin,
            "expires_at": expires_at,
        }

    async def refresh_profile(self) -> dict[str, Any]:
        """补全扫码登录返回中可能缺失的昵称和头像。"""
        credential = self._require_login()
        if credential.get("nick") or credential.get("nickname"):
            return credential
        try:
            async with httpx.AsyncClient(timeout=6, headers=HEADERS) as http:
                _, data, _ = await self._cgi(
                    http,
                    "music.UserInfo.userInfoServer",
                    "GetLoginUserInfo",
                    {},
                    credential=credential,
                    raise_error=False,
                )
            profile = data.get("data") if isinstance(data.get("data"), dict) else data
            nick = str(profile.get("nick") or profile.get("nickname") or profile.get("name") or "")
            avatar = str(profile.get("headurl") or profile.get("avatar") or "")
            if nick or avatar:
                updated = dict(credential)
                if nick:
                    updated["nick"] = nick
                if avatar:
                    updated["headurl"] = avatar
                self._save_credential(updated)
        except Exception:
            # 昵称只是展示信息，不能影响登录结果或歌单操作。
            pass
        return self._credential or credential

    def logout(self) -> None:
        self._clear_credential()
        self._session_expired = False
        for task in self._tasks.values():
            task.cancel()
        self._tasks.clear()
        self._pending.clear()

    def _require_login(self) -> dict[str, Any]:
        credential = self._active_credential()
        if not credential or self._uid_of(credential) in ("", "0") or not credential.get("musickey"):
            if self._session_expired:
                raise QQMusicError("QQ 音乐登录已过期，请重新登录")
            raise QQMusicError("请先登录 QQ 音乐")
        return credential

    # ---------- 通用请求 ----------

    async def _cgi(
        self,
        http: httpx.AsyncClient,
        module: str,
        method: str,
        param: dict[str, Any],
        *,
        credential: dict[str, Any] | None = None,
        comm_extra: dict[str, Any] | None = None,
        raise_error: bool = True,
        android: bool = False,
        url: str | None = None,
    ) -> tuple[int, dict[str, Any], str]:
        credential = credential or {}
        uid = self._uid_of(credential) or "0"
        key = str(credential.get("musickey") or "")
        android = bool(android and key and uid and uid != "0")
        if android:
            # 写操作（新建歌单/加歌）走 Android 客户端协议：ct=11 + authst/qq/tmeLoginType。
            # 桌面版网页 comm（ct=24）没有 authst，实测新建歌单会被拒绝（80081）。
            comm: dict[str, Any] = {
                "ct": "11",
                "cv": "14090008",
                "v": "14090008",
                "chid": "10003505",
                "tmeAppID": "qqmusic",
                "qq": uid,
                "authst": key,
                "tmeLoginType": _login_type_of(credential),
            }
        else:
            g_tk = _hash33(key, 5381) if key else 5381
            comm = {
                "ct": "24",
                "cv": "4747474",
                "platform": "yqq.json",
                "chid": "0",
                "uin": uid,
                "g_tk": str(g_tk),
                "g_tk_new_20200303": str(g_tk),
                "format": "json",
                "inCharset": "utf-8",
                "outCharset": "utf-8",
                "notice": "0",
                "need_new_code": "1",
            }
        for name, value in (comm_extra or {}).items():
            if value is None or value == "":
                comm.pop(name, None)
            else:
                comm[str(name)] = str(value)
        payload = {
            "comm": comm,
            "req_0": {"module": module, "method": method, "param": param},
        }
        cookies: dict[str, str] = {}
        if uid and uid != "0":
            cookies["uin"] = uid
            cookies["qqmusic_uin"] = uid
        if key:
            cookies["qm_keyst"] = key
            cookies["qqmusic_key"] = key
        headers = {**HEADERS, "User-Agent": "QQMusic 14090008(android 10)"} if android else HEADERS
        try:
            response = await http.post(url or MUSICU_URL, json=payload, headers=headers, cookies=cookies)
            response.raise_for_status()
            body = response.json()
        except Exception as exc:
            raise QQMusicError(f"QQ 音乐网络请求失败：{exc}") from exc
        if not isinstance(body, dict):
            raise QQMusicError("QQ 音乐返回格式异常")
        if int(body.get("code", 0) or 0) != 0:
            top_message = str(body.get("msg") or body.get("errMsg") or "")
            raise QQMusicError(
                f"QQ 音乐接口错误（{body.get('code')}）{('：' + top_message) if top_message else ''}"
            )
        req = body.get("req_0") or {}
        code = int(req.get("code", 0) or 0)
        data = req.get("data") if isinstance(req.get("data"), dict) else {}
        message = str(req.get("msg") or data.get("errMsg") or "")
        if code != 0 and raise_error:
            raise QQMusicError(f"QQ 音乐接口错误（{code}）{('：' + message) if message else ''}")
        return code, data, message

    # ---------- 扫码登录 ----------

    async def create_qr_login(self) -> dict[str, Any]:
        async with self._lock:
            now = time.time()
            # 清理长期没人领取的旧会话，避免内存持续增大。
            for old_key in [k for k, v in self._pending.items() if now - float(v.get("created_at") or 0) > 600]:
                self._pending.pop(old_key, None)
                old_task = self._tasks.pop(old_key, None)
                if old_task and not old_task.done():
                    old_task.cancel()
            key = uuid.uuid4().hex
            params = {
                "appid": "716027609",
                "e": "2",
                "l": "M",
                "s": "3",
                "d": "72",
                "v": "4",
                "t": str(random.random()),
                "daid": "383",
                "pt_3rd_aid": "100497308",
            }
            headers = {"Referer": "https://xui.ptlogin2.qq.com/", "User-Agent": UA}
            try:
                async with httpx.AsyncClient(timeout=15, follow_redirects=False, headers=headers) as http:
                    response = await http.get("https://ssl.ptlogin2.qq.com/ptqrshow", params=params)
                    response.raise_for_status()
                    qrsig = response.cookies.get("qrsig") or ""
                    image = response.content
            except Exception as exc:
                raise QQMusicError(f"获取 QQ 音乐二维码失败：{exc}") from exc
            if not qrsig or not image:
                raise QQMusicError("获取 QQ 音乐二维码失败：登录接口未返回有效二维码")
            qr_b64 = "data:image/png;base64," + base64.b64encode(image).decode("ascii")
            self._pending[key] = {
                "status": "waiting",
                "message": "请使用手机 QQ 扫码登录 QQ 音乐",
                "qr_base64": qr_b64,
                "created_at": now,
                "nickname": "",
            }
            self._tasks[key] = asyncio.create_task(self._watch_qr(key, qrsig))
            return {"key": key, "qr_base64": qr_b64, "message": self._pending[key]["message"]}

    async def _poll_qr(self, http: httpx.AsyncClient, qrsig: str) -> tuple[int, list[str]]:
        params = {
            "u1": "https://graph.qq.com/oauth2.0/login_jump",
            "ptqrtoken": str(_hash33(qrsig)),
            "ptredirect": "0",
            "h": "1",
            "t": "1",
            "g": "1",
            "from_ui": "1",
            "ptlang": "2052",
            "action": f"0-0-{int(time.time() * 1000)}",
            "js_ver": "20102616",
            "js_type": "1",
            "pt_uistyle": "40",
            "aid": "716027609",
            "daid": "383",
            "pt_3rd_aid": "100497308",
            "has_onekey": "1",
        }
        response = await http.get(
            "https://ssl.ptlogin2.qq.com/ptqrlogin",
            params=params,
            headers={"Referer": "https://xui.ptlogin2.qq.com/", "User-Agent": UA},
            cookies={"qrsig": qrsig},
        )
        response.raise_for_status()
        match = _QQ_STATUS_RE.search(response.text)
        if not match:
            raise QQMusicError("获取 QQ 音乐二维码状态失败：无法解析响应")
        args = _QQ_ARGS_RE.findall(match.group(1))
        if not args or not args[0].isdigit():
            raise QQMusicError("获取 QQ 音乐二维码状态失败：无效状态码")
        return int(args[0]), args

    async def _watch_qr(self, key: str, qrsig: str) -> None:
        entry = self._pending.get(key)
        if entry is None:
            return
        deadline = float(entry.get("created_at") or time.time()) + 180.0
        try:
            async with httpx.AsyncClient(timeout=20, follow_redirects=False) as http:
                while time.time() < deadline:
                    status, args = await self._poll_qr(http, qrsig)
                    if status in (66, 408):
                        entry.update({"status": "waiting", "message": "请使用手机 QQ 扫码登录 QQ 音乐"})
                    elif status in (67, 404):
                        entry.update({"status": "scanned", "message": "已扫码，请在手机 QQ 上确认登录"})
                    elif status in (65, 402):
                        entry.update({"status": "expired", "message": "QQ 音乐二维码已过期，请刷新"})
                        return
                    elif status in (68, 403):
                        entry.update({"status": "refused", "message": "已取消 QQ 音乐登录"})
                        return
                    elif status in (0, 405):
                        if len(args) < 3:
                            raise QQMusicError("QQ 音乐登录失败：缺少授权参数")
                        sigx_match = _QQ_SIGX_RE.findall(args[2])
                        uin_match = _QQ_UIN_RE.findall(args[2])
                        if not sigx_match or not uin_match:
                            raise QQMusicError("QQ 音乐登录失败：无法解析授权参数")
                        credential = await self._authorize_qq(http, uin_match[0], sigx_match[0])
                        self._save_credential(credential)
                        try:
                            credential = await self.refresh_profile()
                        except Exception:
                            pass
                        nickname = str(credential.get("nick") or credential.get("nickname") or "")
                        entry.update({
                            "status": "confirmed",
                            "message": "QQ 音乐登录成功",
                            "nickname": nickname,
                        })
                        return
                    else:
                        raise QQMusicError(f"QQ 音乐二维码状态异常（{status}）")
                    await asyncio.sleep(1.5)
            entry.update({"status": "expired", "message": "QQ 音乐二维码已过期，请刷新"})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            entry.update({"status": "error", "message": f"QQ 音乐扫码登录失败：{exc}"})

    async def _authorize_qq(self, http: httpx.AsyncClient, uin: str, sigx: str) -> dict[str, Any]:
        params = {
            "uin": uin,
            "pttype": "1",
            "service": "ptqrlogin",
            "nodirect": "0",
            "ptsigx": sigx,
            "s_url": "https://graph.qq.com/oauth2.0/login_jump",
            "ptlang": "2052",
            "ptredirect": "100",
            "aid": "716027609",
            "daid": "383",
            "j_later": "0",
            "low_login_hour": "0",
            "regmaster": "0",
            "pt_login_type": "3",
            "pt_aid": "0",
            "pt_aaid": "16",
            "pt_light": "0",
            "pt_3rd_aid": "100497308",
        }
        headers = {"Referer": "https://xui.ptlogin2.qq.com/", "User-Agent": UA}
        try:
            sig_resp = await http.get(
                "https://ssl.ptlogin2.graph.qq.com/check_sig",
                params=params,
                headers=headers,
                cookies={},
            )
        except Exception as exc:
            raise QQMusicError(f"QQ 授权请求失败：{exc}") from exc
        p_skey = sig_resp.cookies.get("p_skey") or ""
        if not p_skey:
            # 个别 httpx 版本对域名 Cookie 的处理不同，兜底解析响应头。
            for raw_cookie in sig_resp.headers.get_list("set-cookie"):
                match = re.search(r"(?:^|[;,]\s*)p_skey=([^;]+)", raw_cookie)
                if match:
                    p_skey = match.group(1)
                    break
        if not p_skey:
            raise QQMusicError("获取 p_skey 失败")
        cookies = dict(sig_resp.cookies)
        cookies.setdefault("p_skey", p_skey)
        auth_data = {
            "response_type": "code",
            "client_id": "100497308",
            "redirect_uri": "https://y.qq.com/portal/wx_redirect.html?login_type=1&surl=https://y.qq.com/",
            "scope": "get_user_info,get_app_friends",
            "state": "state",
            "switch": "",
            "from_ptlogin": "1",
            "src": "1",
            "update_auth": "1",
            "openapi": "1010_1030",
            "g_tk": str(_hash33(p_skey, 5381)),
            "auth_time": str(int(time.time()) * 1000),
            "ui": str(uuid.uuid4()),
        }
        try:
            auth_resp = await http.post(
                "https://graph.qq.com/oauth2.0/authorize",
                data=auth_data,
                cookies=cookies,
                headers=headers,
            )
        except Exception as exc:
            raise QQMusicError(f"QQ 授权请求失败：{exc}") from exc
        location = auth_resp.headers.get("location", "") or auth_resp.headers.get("Location", "")
        code_match = re.search(r"(?:^|[?&])code=([^&]+)", location)
        if not code_match:
            raise QQMusicError("获取 QQ 授权 code 失败")
        code = urllib.parse.unquote(code_match.group(1))
        req_code, data, message = await self._cgi(
            http,
            "QQConnectLogin.LoginServer",
            "QQLogin",
            {"code": code},
            comm_extra={"tmeLoginType": 2},
            raise_error=False,
        )
        if req_code != 0:
            reason = _LOGIN_ERRORS.get(req_code) or message or "登录失败"
            raise QQMusicError(f"{reason}（{req_code}）")
        uid = str(data.get("musicid") or "").strip()
        key = str(data.get("musickey") or "").strip()
        if uid in ("", "0") or not key:
            raise QQMusicError("QQ 音乐登录结果缺少凭据")
        return data

    async def check_qr_login(self, key: str) -> dict[str, Any]:
        entry = self._pending.get(key)
        if entry is None:
            raise QQMusicError("QQ 音乐二维码已失效，请刷新后重试")
        result = {
            "status": entry["status"],
            "message": entry["message"],
            "nickname": entry.get("nickname", ""),
        }
        if entry.get("status") == "confirmed":
            self._pending.pop(key, None)
        return result

    # ---------- 搜索 ----------

    async def _search_smartbox(self, http: httpx.AsyncClient, keyword: str, limit: int) -> list[dict[str, Any]]:
        """使用网页搜索建议接口，当前未登录搜索比 musicu 更稳定。"""
        try:
            response = await http.get(
                SEARCH_SUGGEST_URL,
                params={"key": keyword, "format": "json", "inCharset": "utf-8", "outCharset": "utf-8"},
            )
            response.raise_for_status()
            body = response.json()
        except Exception as exc:
            raise QQMusicError(f"QQ 音乐搜索失败：{exc}") from exc
        if not isinstance(body, dict) or int(body.get("code", 0) or 0) != 0:
            raise QQMusicError("QQ 音乐搜索失败：搜索接口返回异常")
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        songs = ((data.get("song") or {}).get("itemlist") or []) if isinstance(data.get("song"), dict) else []
        results: list[dict[str, Any]] = []
        for song in songs:
            if not isinstance(song, dict):
                continue
            try:
                song_id = int(song.get("id") or song.get("docid") or 0)
            except (TypeError, ValueError):
                continue
            if song_id <= 0:
                continue
            singers = song.get("singer") or ""
            if isinstance(singers, list):
                artists = " / ".join(str(item.get("name") or "") for item in singers if isinstance(item, dict) and item.get("name"))
            else:
                artists = str(singers or "").replace("/", " / ")
            item: dict[str, Any] = {
                "id": song_id,
                "mid": str(song.get("mid") or ""),
                "type": 0,
                "name": str(song.get("name") or song.get("title") or ""),
                "artists": artists,
            }
            album = song.get("album")
            if isinstance(album, dict):
                album = album.get("name") or album.get("title") or ""
            album_text = str(album or "").strip()
            if album_text:
                item["album"] = album_text
            interval = _positive_number(song.get("interval"))
            if interval is not None:
                item["duration_ms"] = int(round(interval * 1000))
            results.append(item)
            if len(results) >= limit:
                break
        return results

    async def _search_desktop(
        self,
        http: httpx.AsyncClient,
        keyword: str,
        limit: int,
        credential: dict[str, Any] | None = None,
        *,
        anonymous: bool | None = None,
        deadline: float | None = None,
    ) -> list[dict[str, Any]]:
        """musicu 完整曲库搜索（按页取回，单页最多 50 条、总计最多 100 条）。

        登录态使用桌面 comm（ct=24，带 uin/g_tk）；匿名时改用旧客户端 comm
        （ct=19 / cv=1859 / uin=0），该组合匿名可返回完整曲库结果。匿名 comm
        对多余字段敏感（会返回空），因此必须用 comm_extra 去掉其余键。

        不能继续硬截 20 条：实测 num_per_page=50 会稳定返回 50 条，page_num=2
        也有下一批结果。调用方（search_song 的 pool）要多少就尽量分页取多少。
        未显式指定 anonymous 时：没有凭据即匿名搜索。
        """
        target = max(1, min(int(limit), DESKTOP_MAX_RESULTS))
        page_size = min(target, DESKTOP_PAGE_SIZE)
        max_pages = max(1, min(DESKTOP_MAX_PAGES, (target + page_size - 1) // page_size))
        if anonymous is None:
            anonymous = not credential
        comm_extra: dict[str, Any] | None = None
        if anonymous:
            credential = None
            comm_extra = {
                "ct": "19",
                "cv": "1859",
                "uin": "0",
                "platform": None,
                "chid": None,
                "g_tk": None,
                "g_tk_new_20200303": None,
                "format": None,
                "inCharset": None,
                "outCharset": None,
                "notice": None,
                "need_new_code": None,
            }
        hosts = SEARCH_MUSICU_URLS if anonymous else (MUSICU_URL,)
        results: list[dict[str, Any]] = []
        last_error: QQMusicError | None = None
        answered = False
        for host in hosts:
            host_results: list[dict[str, Any]] = []
            host_answered = False
            page = 1
            while page <= max_pages and len(host_results) < target:
                attempt_timeout: float | None = None
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0.25:
                        last_error = QQMusicError("QQ 音乐搜索失败：请求超时")
                        break
                    attempt_timeout = min(remaining, 4.0)
                try:
                    coro = self._cgi(
                        http,
                        "music.search.SearchCgiService",
                        "DoSearchForQQMusicDesktop",
                        {
                            "grp": 1,
                            "num_per_page": page_size,
                            "page_num": page,
                            "query": keyword,
                            "search_type": 0,
                        },
                        credential=credential,
                        comm_extra=comm_extra,
                        raise_error=True,
                        url=host,
                    )
                    if attempt_timeout is not None:
                        _, data, _ = await asyncio.wait_for(coro, timeout=attempt_timeout)
                    else:
                        _, data, _ = await coro
                except QQMusicError as exc:
                    last_error = QQMusicError(f"QQ 音乐搜索失败：{exc}")
                    break
                except (asyncio.TimeoutError, TimeoutError):
                    last_error = QQMusicError("QQ 音乐搜索失败：请求超时")
                    break
                except Exception as exc:
                    last_error = QQMusicError(f"QQ 音乐搜索失败：{exc}")
                    break
                host_answered = True
                body = data.get("body") if isinstance(data.get("body"), dict) else {}
                songs = ((body.get("song") or {}).get("list") or []) if isinstance(body.get("song"), dict) else []
                if not songs:
                    break
                parsed: list[dict[str, Any]] = []
                for song in songs:
                    if not isinstance(song, dict):
                        continue
                    song_id = song.get("id") or song.get("songid") or 0
                    try:
                        song_id = int(song_id)
                    except (TypeError, ValueError):
                        continue
                    if song_id <= 0:
                        continue
                    singers = song.get("singer") or []
                    if isinstance(singers, list):
                        artists = " / ".join(
                            str(item.get("name") or "")
                            for item in singers
                            if isinstance(item, dict) and item.get("name")
                        )
                    else:
                        artists = str(singers or "")
                    album = song.get("album") if isinstance(song.get("album"), dict) else {}
                    parsed.append({
                        "id": song_id,
                        "mid": str(song.get("mid") or song.get("songmid") or ""),
                        "type": int(song.get("type") or 0),
                        "name": str(song.get("title") or song.get("name") or song.get("songname") or ""),
                        "artists": artists,
                        "album": str(album.get("name") or album.get("title") or song.get("albumname") or ""),
                        "duration_ms": int(song.get("interval") or 0) * 1000,
                    })
                if not parsed:
                    break
                host_results.extend(parsed)
                # 返回不足一页说明已到最后一页；否则继续取下一页。
                if len(songs) < page_size:
                    break
                page += 1
            if host_results:
                results = host_results[:target]
                break
            if host_answered:
                answered = True
                break
            if not anonymous:
                break
        if not results and last_error is not None and not answered:
            raise last_error
        return results[:target]

    async def search_song(self, keyword: str, limit: int = 5) -> list[dict[str, Any]]:
        """搜索歌曲。

        召回顺序：
        - smartbox 建议接口匿名可用、通常 0.2~0.4 秒返回。“歌名 歌手”通常只给 1 条，
          纯歌名能给 4 条；因此先用原查询命中，再从命中的歌名补查一次纯歌名，保留原查询
          的精确结果在前、纯歌名扩展候选在后。
        - 桌面完整曲库搜索始终保留：匿名旧 comm（ct=19）实测可用，登录桌面 comm（ct=24）
          当前返回 0 条，所以固定匿名优先，仅在匿名为空/报错时才用登录态兜底。
        - smartbox 有命中时最多再等桌面 2.5 秒补候选；桌面无命中时用完整预算继续尝试
          纯歌名查询和后缀查询。桌面按页取回（单页 50，总上限 100），不再硬截 20 条。
        - 整个搜索共享 7.5 秒预算；只有桌面搜索确实返回了相关候选才写缓存，避免把
          smartbox 的 1~4 条不完整结果缓存 120 秒，导致后面的请求再也拿不到桌面候选。
        """
        keyword = str(keyword or "").strip()
        requested_limit = max(1, int(limit))
        pool = max(requested_limit, 20)
        self.last_search_diagnostics = {
            "platform": "qq",
            "query": keyword,
            "source": "none",
            "cached": False,
            "smartbox_hit": False,
            "smartbox_count": 0,
            "desktop_count": 0,
            "desktop_relevant": False,
            "anonymous_rate_limited": False,
            "login_fallback_attempted": False,
            "login_empty": False,
            "login_used": False,
            "credential_expired": False,
            "degraded": [],
            "error": None,
        }
        diag = self.last_search_diagnostics
        credential = self._active_credential()
        if self._session_expired and credential is None:
            diag["credential_expired"] = True
            diag["degraded"].append("credential_expired")
        logged_in = bool(
            credential
            and self._uid_of(credential) not in ("", "0")
            and credential.get("musickey")
        )
        identity = str(self._uid_of(credential) or "") if logged_in else "anon"
        cache_key = (keyword, identity, pool)
        cached = _SEARCH_CACHE.get(cache_key)
        now = time.monotonic()
        if cached is not None:
            if now - cached[0] <= SEARCH_CACHE_TTL:
                diag["cached"] = True
                diag["source"] = "cache"
                return [dict(item) for item in cached[1][:requested_limit]]
            _SEARCH_CACHE.pop(cache_key, None)
        if not keyword:
            return []
        async with httpx.AsyncClient(timeout=8, headers=HEADERS, trust_env=False) as http:
            deadline = time.monotonic() + SEARCH_BUDGET_SECONDS
            last_error: QQMusicError | None = None
            desktop_ok = False
            desktop_relevant = False
            title_query = ""

            def degrade(code: str) -> None:
                if code not in diag["degraded"]:
                    diag["degraded"].append(code)

            async def desktop(
                query: str,
                *,
                credential: dict[str, Any] | None = None,
                retry_on_limit: bool = True,
            ) -> list[dict[str, Any]]:
                nonlocal last_error, desktop_ok
                attempts = 2 if retry_on_limit else 1
                for attempt in range(attempts):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0.2:
                        if last_error is None:
                            last_error = QQMusicError("QQ 音乐搜索失败：请求超时")
                        return []
                    try:
                        results = await asyncio.wait_for(
                            self._search_desktop(
                                http, query, pool, credential=credential, deadline=deadline
                            ),
                            timeout=remaining,
                        )
                    except QQMusicError as exc:
                        last_error = exc
                        if credential is None and "（2001）" in str(exc):
                            diag["anonymous_rate_limited"] = True
                            degrade("anonymous_rate_limited")
                        if (
                            attempt + 1 < attempts
                            and "（2001）" in str(exc)
                            and deadline - time.monotonic() > 1.2
                        ):
                            await asyncio.sleep(SEARCH_RATE_LIMIT_RETRY_SECONDS)
                            continue
                        return []
                    except (asyncio.TimeoutError, TimeoutError):
                        last_error = QQMusicError("QQ 音乐搜索失败：请求超时")
                        return []
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        last_error = QQMusicError(f"QQ 音乐搜索失败：{exc}")
                        return []
                    desktop_ok = True
                    if results:
                        last_error = None
                        if credential is not None:
                            diag["login_used"] = True
                    elif credential is not None:
                        diag["login_empty"] = True
                        degrade("login_empty")
                    return results
                return []

            def has_hit(items: list[dict[str, Any]], query: str = keyword) -> bool:
                return any(_search_hit_matches(query, item) for item in items)

            def has_title_hit(items: list[dict[str, Any]]) -> bool:
                return bool(title_query) and any(
                    _search_hit_matches(title_query, item) for item in items
                )

            def rate_limited() -> bool:
                # 匿名接口的 2001 是 IP 级短时限流，所有兜底域名会同时失败；
                # 继续换关键词连发只会延长限流，所以本次搜索直接收手保留已有候选。
                return last_error is not None and "（2001）" in str(last_error)

            def desktop_query(query: str) -> str:
                text = str(query or "").strip()
                if not text:
                    return ""
                if _prefer_search_suffix(text) and not text.lower().endswith("歌曲"):
                    return f"{text} 歌曲"
                return text

            async def try_query(
                query: str, *, retry_on_limit: bool = True
            ) -> list[dict[str, Any]]:
                text = desktop_query(query)
                if not text:
                    return []
                # 登录态桌面搜索实测恒为空；匿名优先能省 0.1~0.7 秒，也避免登录态非空
                # 的旧结果挡住匿名完整曲库。仅当匿名失败或为空时才回退登录态。
                anonymous_results = await desktop(
                    text, credential=None, retry_on_limit=retry_on_limit
                )
                if anonymous_results:
                    return anonymous_results
                if logged_in:
                    diag["login_fallback_attempted"] = True
                    login_results = await desktop(
                        text, credential=credential, retry_on_limit=False
                    )
                    if login_results:
                        return login_results
                return []

            def finalize(
                desktop_results: list[dict[str, Any]],
                smartbox_exact: list[dict[str, Any]],
                smartbox_extra: list[dict[str, Any]],
                error: QQMusicError | None,
                *,
                cache_allowed: bool,
            ) -> list[dict[str, Any]]:
                # 原查询的精确 smartbox 命中排最前，随后是桌面候选，最后才是纯歌名扩展。
                # smartbox 响应通常没有专辑/时长；同 id 的桌面候选有完整字段时回填，
                # 不把缺失值伪装成 0 秒或空专辑覆盖掉完整记录。
                desktop_meta = {
                    item.get("id"): item
                    for item in desktop_results
                    if item.get("id") is not None
                }

                def with_desktop_meta(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
                    enriched_items: list[dict[str, Any]] = []
                    for item in items:
                        extra = desktop_meta.get(item.get("id"))
                        if extra:
                            enriched = dict(item)
                            if not enriched.get("album") and extra.get("album"):
                                enriched["album"] = extra["album"]
                            if not enriched.get("duration_ms") and extra.get("duration_ms"):
                                enriched["duration_ms"] = extra["duration_ms"]
                            if not enriched.get("mid") and extra.get("mid"):
                                enriched["mid"] = extra["mid"]
                            item = enriched
                        enriched_items.append(item)
                    return enriched_items

                merged = _dedupe_song_results(
                    with_desktop_meta(smartbox_exact)
                    + desktop_results
                    + with_desktop_meta(smartbox_extra)
                )
                if merged:
                    if smartbox_hit and desktop_relevant:
                        diag["source"] = "smartbox+desktop"
                    elif smartbox_hit:
                        diag["source"] = "smartbox_only"
                        degrade("smartbox_only")
                    elif desktop_relevant:
                        diag["source"] = "desktop"
                    else:
                        diag["source"] = "desktop_unverified"
                diag["smartbox_hit"] = smartbox_hit
                diag["desktop_relevant"] = desktop_relevant
                diag["desktop_count"] = len(desktop_results) if desktop_relevant else 0
                diagnostic_error = error or last_error
                diag["error"] = str(diagnostic_error) if diagnostic_error else None
                if merged:
                    pool_results = merged[:pool]
                    if cache_allowed and (
                        has_hit(pool_results) or has_title_hit(pool_results)
                    ):
                        _SEARCH_CACHE[cache_key] = (
                            time.monotonic(),
                            [dict(item) for item in pool_results],
                        )
                        if len(_SEARCH_CACHE) > _SEARCH_CACHE_MAX:
                            oldest = min(
                                _SEARCH_CACHE, key=lambda k: _SEARCH_CACHE[k][0]
                            )
                            _SEARCH_CACHE.pop(oldest, None)
                    return merged[:requested_limit]
                if error is not None:
                    raise error
                return []

            async def run_desktop(*, quick: bool = False) -> list[dict[str, Any]]:
                nonlocal desktop_relevant
                desktop_results: list[dict[str, Any]] = []
                if not keyword:
                    return desktop_results
                if quick:
                    # smartbox 已命中时只补桌面最相关的查询，不再连发 full/title/后缀
                    # 多轮请求；2001 时也不在宽限期内反复重试。普通歌名仍优先纯歌名，
                    # 但 "AI" 这类短拉丁标题会退化成拼音联想，因此保留 "歌名 歌手"
                    # 原查询和 "歌名 歌曲" 两个后备，避免纯歌名 smartbox 的跑偏结果
                    # 让桌面完全不验证歌手。
                    if (
                        title_query
                        and _prefer_search_suffix(title_query)
                        and _query_key(title_query) != _query_key(keyword)
                    ):
                        quick_queries = [keyword, title_query]
                    else:
                        quick_queries = [title_query or keyword]
                    seen_queries: set[str] = set()
                    for raw_query in quick_queries:
                        query_text = desktop_query(raw_query)
                        query_key = _query_key(query_text)
                        if not query_text or query_key in seen_queries:
                            continue
                        seen_queries.add(query_key)
                        query_results = await try_query(
                            raw_query, retry_on_limit=False
                        )
                        if query_results:
                            is_title_query = (
                                bool(title_query)
                                and _query_key(raw_query) == _query_key(title_query)
                            )
                            relevant = has_hit(query_results) or (
                                is_title_query and has_title_hit(query_results)
                            )
                            if relevant:
                                desktop_results = _dedupe_song_results(
                                    query_results + desktop_results
                                )
                                desktop_relevant = True
                                return desktop_results
                            desktop_results = _dedupe_song_results(
                                desktop_results + query_results
                            )
                        if rate_limited():
                            break
                    desktop_relevant = has_hit(desktop_results) or has_title_hit(
                        desktop_results
                    )
                    return _dedupe_song_results(desktop_results)
                desktop_results = await try_query(keyword)
                if has_hit(desktop_results):
                    desktop_relevant = True
                    return _dedupe_song_results(desktop_results)
                if rate_limited():
                    return _dedupe_song_results(desktop_results)

                # 完整查询（含 " - " 歌手后缀等）未命中时，用纯歌名再搜一次。
                if (
                    title_query
                    and _query_key(desktop_query(title_query))
                    != _query_key(desktop_query(keyword))
                    and deadline - time.monotonic() > 0.3
                ):
                    title_results = await try_query(title_query)
                    if title_results:
                        desktop_results = _dedupe_song_results(
                            title_results + desktop_results
                        )
                        if has_hit(title_results) or has_title_hit(title_results):
                            desktop_relevant = True
                            return desktop_results
                    if rate_limited():
                        return _dedupe_song_results(desktop_results)

                # 服务端把纯短拉丁词当拼音/热词时，追加通用词恢复按歌名搜索
                # （"AI 歌曲" 可稳定返回 薛之谦《AI》）。
                if (
                    not _prefer_search_suffix(keyword)
                    and not keyword.lower().endswith("歌曲")
                    and not has_hit(desktop_results)
                    and deadline - time.monotonic() > 0.3
                ):
                    alt_results = await try_query(f"{keyword} 歌曲")
                    if alt_results and has_hit(alt_results):
                        desktop_results = _dedupe_song_results(
                            alt_results + desktop_results
                        )
                        desktop_relevant = True
                        return desktop_results
                    if alt_results and not desktop_results:
                        desktop_results = alt_results
                    if rate_limited():
                        return _dedupe_song_results(desktop_results)

                # 纯歌名查询没有直接命中时，再试 "纯歌名 歌曲"。
                if (
                    title_query
                    and not has_title_hit(desktop_results)
                    and not rate_limited()
                    and not _prefer_search_suffix(title_query)
                    and not title_query.lower().endswith("歌曲")
                    and deadline - time.monotonic() > 0.3
                ):
                    alt_title = f"{title_query} 歌曲"
                    if _query_key(desktop_query(alt_title)) != _query_key(
                        desktop_query(keyword)
                    ):
                        alt_title_results = await try_query(alt_title)
                        if alt_title_results and has_title_hit(alt_title_results):
                            desktop_results = _dedupe_song_results(
                                alt_title_results + desktop_results
                            )
                            desktop_relevant = True
                            return desktop_results
                        if alt_title_results and not desktop_results:
                            desktop_results = alt_title_results

                desktop_relevant = has_hit(desktop_results) or has_title_hit(
                    desktop_results
                )
                return _dedupe_song_results(desktop_results)

            async def stop_task(task: asyncio.Task[Any]) -> None:
                if not task.done():
                    task.cancel()
                    try:
                        await task
                    except BaseException:
                        pass
                elif not task.cancelled():
                    try:
                        task.exception()
                    except BaseException:
                        pass

            # 1) 先等 smartbox（短超时）。
            smartbox_task = asyncio.create_task(
                self._search_smartbox(http, keyword, max(requested_limit, 4))
            )
            smartbox_raw: list[dict[str, Any]] = []
            smartbox_error: QQMusicError | None = None
            try:
                smartbox_raw = await asyncio.wait_for(
                    smartbox_task,
                    timeout=min(
                        SMARTBOX_TIMEOUT_SECONDS,
                        max(0.1, deadline - time.monotonic()),
                    ),
                )
            except QQMusicError as exc:
                smartbox_error = exc
            except (asyncio.TimeoutError, TimeoutError):
                smartbox_error = QQMusicError("QQ 音乐搜索失败：请求超时")
                await stop_task(smartbox_task)
            except asyncio.CancelledError:
                await stop_task(smartbox_task)
                raise

            # smartbox 对短拉丁词会按拼音联想返回与查询无关的热门歌（"AI" → 爱错/爱在西元前…）。
            # 只保留真正命中查询词元的建议结果，避免把噪声当成搜索命中。
            smartbox_exact = [
                item for item in smartbox_raw if _search_hit_matches(keyword, item)
            ]
            title_query = (
                _title_query_from_items(keyword, smartbox_exact)
                or _search_title_query(keyword)
            )
            if title_query and _query_key(title_query) == _query_key(keyword):
                title_query = ""

            # 2) “歌名 歌手” smartbox 通常只给 1 条；用纯歌名再查一次拿到 4 条相关版本。
            # 额外建议失败不影响主结果，也不占太多预算。
            smartbox_extra: list[dict[str, Any]] = []
            if (
                title_query
                and _query_key(title_query) != _query_key(keyword)
                and deadline - time.monotonic() > 0.3
            ):
                extra_task = asyncio.create_task(
                    self._search_smartbox(
                        http, title_query, max(requested_limit, 4)
                    )
                )
                try:
                    extra_raw = await asyncio.wait_for(
                        extra_task,
                        timeout=min(
                            1.5,
                            max(0.1, deadline - time.monotonic()),
                        ),
                    )
                    smartbox_extra = [
                        item
                        for item in extra_raw
                        if _search_hit_matches(title_query, item)
                    ]
                except (QQMusicError, asyncio.TimeoutError, TimeoutError):
                    smartbox_extra = []
                except asyncio.CancelledError:
                    await stop_task(extra_task)
                    raise
                await stop_task(extra_task)
            if smartbox_extra:
                known_ids = {item.get("id") for item in smartbox_exact}
                smartbox_extra = [
                    item
                    for item in _dedupe_song_results(smartbox_extra)
                    if item.get("id") not in known_ids
                ]
            smartbox_hit = bool(smartbox_exact or smartbox_extra)
            diag["smartbox_hit"] = smartbox_hit
            diag["smartbox_count"] = len(smartbox_exact) + len(smartbox_extra)

            if smartbox_hit:
                # 3a) smartbox 已命中：只补一次桌面查询并最多等 2.5 秒宽限，超时立即取消。
                desktop_task = asyncio.create_task(run_desktop(quick=True))
                desktop_results: list[dict[str, Any]] = []
                try:
                    desktop_results = await asyncio.wait_for(
                        asyncio.shield(desktop_task),
                        timeout=min(
                            SMARTBOX_HIT_DESKTOP_GRACE_SECONDS,
                            max(0.1, deadline - time.monotonic()),
                        ),
                    )
                except (asyncio.TimeoutError, TimeoutError, QQMusicError):
                    desktop_results = []
                except asyncio.CancelledError:
                    await stop_task(desktop_task)
                    raise
                except Exception:
                    desktop_results = []
                await stop_task(desktop_task)
                if not desktop_relevant:
                    # 超时被取消或只返回不相关候选时，绝不用它污染 smartbox 命中。
                    desktop_results = []
                return finalize(
                    desktop_results,
                    smartbox_exact,
                    smartbox_extra,
                    None,
                    cache_allowed=desktop_relevant,
                )

            # 3b) smartbox 没有相关命中：走桌面完整曲库搜索（匿名优先/登录兜底/纯歌名/后缀）。
            desktop_task = asyncio.create_task(run_desktop(quick=False))
            try:
                desktop_results = await desktop_task
            except QQMusicError as exc:
                desktop_results = []
                last_error = exc
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                desktop_results = []
                last_error = QQMusicError(f"QQ 音乐搜索失败：{exc}")
            error = last_error if last_error is not None else (
                None if desktop_ok else smartbox_error
            )
            return finalize(
                desktop_results,
                smartbox_exact,
                smartbox_extra,
                error,
                cache_allowed=desktop_relevant,
            )

    def _pick_result(self, track: dict[str, Any], results: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not results:
            return None
        target = _norm(str(track.get("name") or ""))
        target_artists = _norm(str(track.get("artists") or ""))

        def score(item: dict[str, Any]) -> tuple[int, int]:
            name = _norm(str(item.get("name") or ""))
            artists = _norm(str(item.get("artists") or ""))
            if target and name == target:
                title_score = 3
            elif target and (name in target or target in name):
                title_score = 2
            elif target and (name[:4] in target or target[:4] in name):
                title_score = 1
            else:
                title_score = 0
            artist_score = 1 if target_artists and (artists in target_artists or target_artists in artists) else 0
            return title_score, artist_score

        best = max(results, key=score)
        if score(best)[0] == 0:
            return None
        return best

    # ---------- 歌单 ----------

    async def _fetch_playlists(
        self, http: httpx.AsyncClient, credential: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """读取用户自建歌单：优先现有网页 comm，失败时回退 Android comm。"""
        uid = self._uid_of(credential)
        try:
            _, data, _ = await self._cgi(
                http,
                "music.musicasset.PlaylistBaseRead",
                "GetPlaylistByUin",
                {"uin": uid},
                credential=credential,
            )
        except QQMusicError:
            _, data, _ = await self._cgi(
                http,
                "music.musicasset.PlaylistBaseRead",
                "GetPlaylistByUin",
                {"uin": uid},
                credential=credential,
                android=True,
            )
        playlists: list[dict[str, Any]] = []
        for item in data.get("v_playlist") or []:
            if not isinstance(item, dict):
                continue
            playlist_id = item.get("dirid") or item.get("dirId") or item.get("id")
            if not playlist_id:
                continue
            tid = item.get("tid") or item.get("id") or 0
            try:
                song_count = int(item.get("songnum") or item.get("songNum") or item.get("song_cnt") or 0)
            except (TypeError, ValueError):
                song_count = 0
            playlists.append({
                "id": str(playlist_id),
                "tid": str(tid),
                "name": str(item.get("title") or item.get("name") or item.get("dirName") or "QQ 音乐歌单"),
                "track_count": song_count,
                "subscribed": False,
            })
        return playlists

    async def list_playlists(self) -> list[dict[str, Any]]:
        credential = self._require_login()
        async with httpx.AsyncClient(timeout=20, headers=HEADERS) as http:
            try:
                return await self._fetch_playlists(http, credential)
            except QQMusicError as exc:
                raise QQMusicError(f"读取 QQ 音乐歌单失败：{exc}") from exc

    async def _get_playlist_info(
        self, http: httpx.AsyncClient, dirid: str, credential: dict[str, Any]
    ) -> dict[str, Any] | None:
        try:
            playlists = await self._fetch_playlists(http, credential)
        except QQMusicError:
            return None
        for item in playlists:
            if item["id"] == str(dirid):
                return item
        return None

    async def _existing_playlist_names(
        self, http: httpx.AsyncClient, credential: dict[str, Any]
    ) -> set[str]:
        """尽力读取现有歌单名（用于新建时避开重名）；读取失败返回空集合。"""
        try:
            playlists = await self._fetch_playlists(http, credential)
        except QQMusicError:
            return set()
        return {
            str(item.get("name") or "").strip().casefold()
            for item in playlists
            if str(item.get("name") or "").strip()
        }

    @staticmethod
    def _playlist_name_candidates(base: str, taken: set[str]) -> list[str]:
        """生成候选歌单名：原名/加 (2)(3) 后缀 → 20 字短名 → 兜底名；未被占用的优先。"""
        def add_variants(prefix: str, limit: int) -> list[str]:
            variants: list[str] = []
            stem = prefix[:limit].rstrip(" _-") or prefix[:limit]
            if not stem:
                return variants
            variants.append(stem)
            for index in range(2, 10):
                suffix = f"({index})"
                short_stem = stem[: max(1, limit - len(suffix))].rstrip(" _-") or stem[:1]
                variants.append(f"{short_stem}{suffix}")
            return variants

        ordered: list[str] = []
        pools = [add_variants(base, PLAYLIST_NAME_MAX)]
        if len(base) > 20:
            pools.append(add_variants(base, 20))
        pools.append(add_variants(PLAYLIST_FALLBACK_NAME, PLAYLIST_NAME_MAX))
        for pool in pools:
            for variant in pool:
                if variant and variant not in ordered:
                    ordered.append(variant)
        free = [variant for variant in ordered if variant.casefold() not in taken]
        used = [variant for variant in ordered if variant.casefold() in taken]
        return free + used

    async def _create_playlist(
        self,
        http: httpx.AsyncClient,
        name: str,
        credential: dict[str, Any],
        existing_names: set[str] | None = None,
    ) -> tuple[str, int, str]:
        """新建歌单，自动避开重名。

        QQ 音乐官方前端错误码：80081=歌单名称与其他歌单重复，4=名称过长，12=名称非法。
        因此遇到 80081 时自动换用带 (2)/(3) 后缀的候选名重试；遇到 4 改用 20 字短名；
        遇到 12 改用兜底安全名；最终返回服务端实际创建的歌单名。
        """
        base = _safe_playlist_name(name)
        candidates = self._playlist_name_candidates(base, existing_names or set())
        short_index = next((i for i, c in enumerate(candidates) if len(c) <= 20), len(candidates))
        fallback_index = next(
            (i for i, c in enumerate(candidates) if c.startswith(PLAYLIST_FALLBACK_NAME)),
            len(candidates),
        )
        index = 0
        attempts = 0
        last_code = 0
        last_ret = 0
        last_message = ""
        last_shown = ""
        last_candidate = base
        while index < len(candidates) and attempts < 6:
            candidate = candidates[index]
            attempts += 1
            last_candidate = candidate
            code, data, message = await self._cgi(
                http,
                "music.musicasset.PlaylistBaseWrite",
                "AddPlaylist",
                {"dirName": candidate},
                credential=credential,
                raise_error=False,
                android=True,
            )
            ret = int(data.get("retCode", 0) or 0)
            result = data.get("result") if isinstance(data.get("result"), dict) else {}
            dirid = str(result.get("dirId") or result.get("dirid") or result.get("id") or "").strip()
            try:
                tid = int(result.get("tid") or 0)
            except (TypeError, ValueError):
                tid = 0
            actual_name = str(result.get("dirName") or candidate).strip() or candidate
            if code == 0 and ret == 0 and dirid:
                return dirid, tid, actual_name
            last_code, last_ret, last_message = code, ret, message
            detail = message or str(data.get("errMsg") or "").strip()
            last_shown = detail if detail and detail != str(code) else (
                str(code) if code else (str(ret) if ret else (detail or "未返回歌单 ID"))
            )
            effective = code or ret
            if effective == 80081:
                index += 1  # 重名：换下一个不重名候选（通常就是 base(2)）
                continue
            if effective == 4:
                index = max(index + 1, short_index)  # 名称过长：改用 <=20 字短名
                continue
            if effective == 12:
                index = max(index + 1, fallback_index)  # 名称非法：改用兜底安全名
                continue
            break  # 其他错误（登录失效等）直接报错
        codes = []
        if last_code:
            codes.append(f"code={last_code}")
        if last_ret:
            codes.append(f"retCode={last_ret}")
        suffix = f"（{'，'.join(codes)}）" if codes else ""
        effective = last_code or last_ret
        hint = ""
        if effective in (1000, 104400, 104401):
            hint = "；登录授权可能已失效，请重新扫码登录 QQ 音乐"
        elif effective == 80081:
            hint = f"；歌单名称与其他歌单重复（已自动尝试 {attempts} 个不重名候选，如「{last_candidate}」），请修改歌单名后重试"
        elif effective == 4:
            hint = "；歌单名称过长，请缩短后重试"
        elif effective == 12:
            hint = "；歌单名称不合法（可能包含 QQ 音乐不允许的字符），请修改后重试"
        raise QQMusicError(f"QQ 音乐新建歌单失败：{last_shown or last_candidate}{suffix}{hint}")

    async def _confirm_added(
        self,
        http: httpx.AsyncClient,
        dirid: str,
        credential: dict[str, Any],
        *,
        before_count: int,
        before_known: bool,
        new_playlist: bool,
    ) -> tuple[bool | None, dict[str, Any] | None]:
        """AddSonglist 后回读歌单列表做尽力校验：True=确认成功，False=明确未生效，None=无法确认。"""
        expect_growth = new_playlist or (before_known and before_count == 0)
        info: dict[str, Any] | None = None
        for attempt in range(4):
            info = await self._get_playlist_info(http, dirid, credential)
            if info is not None:
                count = int(info.get("track_count") or 0)
                if expect_growth:
                    if count >= 1:
                        return True, info
                elif before_known:
                    if count > before_count:
                        return True, info
                    if count < before_count:
                        return False, info
                else:
                    return True, info
            if attempt < 3:
                await asyncio.sleep(0.3 * (attempt + 1))
        if info is None:
            return None, None
        return False, info

    async def _add_songs(
        self,
        http: httpx.AsyncClient,
        dirid: str,
        tid: int,
        matched: list[dict[str, Any]],
        credential: dict[str, Any],
    ) -> bool:
        dirid_value: int | str = int(dirid) if dirid.isdigit() else dirid
        param = {
            "dirId": dirid_value,
            "tid": int(tid or 0),
            "bFmtUtf8": True,
            "v_songInfo": [
                {"songId": int(item["id"]), "songType": _write_type(int(item.get("type", 0) or 0))}
                for item in matched
            ],
        }
        code, data, message = await self._cgi(
            http,
            "music.musicasset.PlaylistDetailWrite",
            "AddSonglist",
            param,
            credential=credential,
            raise_error=False,
            android=True,
        )
        if code == 80092:
            return False
        if code != 0:
            raise QQMusicError(f"写入 QQ 音乐歌单失败：{message or code}（code={code}）")
        ret = int(data.get("retCode", 0) or 0)
        if ret == 80092:
            return False
        if ret != 0:
            detail = message or str(data.get("errMsg") or "").strip()
            raise QQMusicError(f"写入 QQ 音乐歌单失败：{detail or ret}（retCode={ret}）")
        return True

    async def save_tracks(
        self,
        tracks: list[dict[str, Any]],
        playlist_id: str | None = None,
        new_playlist_name: str | None = None,
    ) -> dict[str, Any]:
        credential = self._require_login()
        if not tracks:
            raise QQMusicError("没有需要保存的歌曲")
        matched: list[dict[str, Any]] = []
        unmatched: list[dict[str, str]] = []
        for track in tracks[:500]:
            name = str(track.get("name") or "").strip()
            artists = str(track.get("artists") or "").strip()
            if not name:
                continue
            raw_id = track.get("track_id") or track.get("platform_track_id") or track.get("id")
            try:
                direct_id = int(raw_id)
            except (TypeError, ValueError):
                direct_id = 0
            if direct_id > 0:
                # 用户已在界面选定版本，直接保存该版本，绝不再搜索替换成另一首。
                matched.append({
                    "id": direct_id,
                    "type": int(track.get("type") or 0),
                    "name": name,
                    "artists": artists,
                })
                continue
            query = f"{name} {artists.split('/')[0].strip()}".strip()
            try:
                async with httpx.AsyncClient(timeout=8, headers=HEADERS) as search_http:
                    results = await self._search_desktop(search_http, query, 5)
            except QQMusicError:
                results = []
            picked = self._pick_result(track, results)
            if picked:
                matched.append(picked)
            else:
                unmatched.append({"name": name, "artists": artists})
        if not matched:
            raise QQMusicError("QQ 音乐没有搜索到任何一首匹配的歌曲，请稍后重试")

        async with self._lock:
            dirid = str(playlist_id or "").strip()
            playlist_name = (new_playlist_name or "").strip()
            tid = 0
            before_count = 0
            before_known = False
            new_playlist = not dirid
            actual_name = playlist_name
            verified: bool | None = None
            ok = False
            add_error: str | None = None
            async with httpx.AsyncClient(timeout=15, headers=HEADERS) as http:
                try:
                    if new_playlist:
                        if not playlist_name:
                            raise QQMusicError("请选择已有歌单，或填写新歌单名称")
                        existing_names = await self._existing_playlist_names(http, credential)
                        dirid, tid, actual_name = await self._create_playlist(
                            http, playlist_name, credential, existing_names=existing_names
                        )
                    else:
                        info = await self._get_playlist_info(http, dirid, credential)
                        if info:
                            before_known = True
                            before_count = int(info.get("track_count") or 0)
                            tid = int(info.get("tid") or 0)
                            actual_name = str(info.get("name") or playlist_name or "已有歌单")
                        else:
                            actual_name = playlist_name or "已有歌单"
                except QQMusicError:
                    raise
                except Exception as exc:
                    raise QQMusicError(f"写入 QQ 音乐歌单失败：{exc}") from exc
                # 新歌单已经创建成功。加歌或核对失败时仍返回歌单信息，
                # 让用户能直接打开歌单、看到剩余歌曲并重试。
                try:
                    ok = await self._add_songs(http, dirid, tid, matched, credential)
                    if ok:
                        verified, info = await self._confirm_added(
                            http,
                            dirid,
                            credential,
                            before_count=before_count,
                            before_known=before_known,
                            new_playlist=new_playlist,
                        )
                        if info:
                            tid = int(info.get("tid") or tid or 0)
                            actual_name = str(info.get("name") or actual_name)
                        if verified is False:
                            ok = False
                except QQMusicError as exc:
                    add_error = str(exc)
                except Exception as exc:
                    add_error = f"写入 QQ 音乐歌单失败：{exc}"

        playlist_url = f"https://y.qq.com/n/ryqq/playlist/{tid or dirid}"
        if not ok:
            if add_error:
                add_error = add_error or "QQ 音乐加歌失败"
            elif verified is False:
                add_error = "QQ 音乐返回成功但校验未通过：未能在歌单列表中确认新增歌曲（歌曲可能已在歌单中，或操作未生效）"
            else:
                add_error = "QQ 音乐未确认添加成功（错误码 80092：歌曲可能已在该歌单中，或操作未生效）"
            return {
                "platform": "qq",
                "playlist_id": dirid,
                "playlist_name": actual_name or "已有歌单",
                "added_count": 0,
                "matched_count": len(matched),
                "unmatched": unmatched,
                "add_error": add_error,
                "url": playlist_url,
                "verified": verified,
            }
        return {
            "platform": "qq",
            "playlist_id": dirid,
            "playlist_name": actual_name or "已有歌单",
            "added_count": len(matched),
            "matched_count": len(matched),
            "unmatched": unmatched,
            "add_error": None,
            "url": playlist_url,
            "verified": verified,
        }


qq_client = QQMusicClient()
