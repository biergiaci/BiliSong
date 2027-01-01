"""酷狗音乐概念版（lite）网页接口的最小实现：扫码登录、搜索、歌单读取与写入。

歌单接口（/v7/get_all_list、/cloudlist.service/v5/add_list、
/cloudlist.service/v6/add_song、/v4/get_list_all_file_v3）走网关的 Android 明文签名协议：
JSON 明文请求体 + 查询参数 signature（概念版盐值），不使用云歌单的 RSA/AES 加密协议
（参考 KuGouMusicApi module/playlist_add.js、playlist_tracks_add.js、user_playlist.js、
playlist_track_all_new.js 与 util/request.js、util/helper.js）。
登录态保存在 data/kugou_session.json。
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import os
import random
import re
import string
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("BILISONG_DATA") or (ROOT / "data"))
SESSION_FILE = DATA_DIR / "kugou_session.json"

APPID = "3116"
CLIENTVER = "11440"
SRCAPPID = "2919"
QR_APPID = "1001"
ANDROID_SECRET = "LnT6xpN3khm36zse0QzvmgTZ3waWdRSA"
WEB_SECRET = "NVPh5oo715z5DIWAeQlhMDsWXXQV4hwt"
UA = "Android15-1070-11083-46-0-DiscoveryDRADProtocol-wifi"
LOGIN_BASE = "https://login-user.kugou.com"
GATEWAY = "https://gateway.kugou.com"
QR_TEXT_URL = "https://h5.kugou.com/apps/loginQRCode/html/index.html?appid=3116&"

CLOUDLIST_ROUTER = "cloudlist.service.kugou.com"

_PLAYLIST_ID_KEYS = ("listid", "list_id", "listid_str", "listidstr")
_PLAYLIST_NAME_KEYS = (
    "listname", "list_name", "playlist_name", "playlistname",
    "name", "title", "specialname",
)
_PLAYLIST_COUNT_KEYS = (
    "songcount", "song_count", "songnum", "song_num", "count", "total", "tracks_count",
)
_PLAYLIST_META_KEYS = (
    *_PLAYLIST_NAME_KEYS,
    *_PLAYLIST_COUNT_KEYS,
    "list_create_userid", "create_userid", "pic", "imgurl", "img_url",
)
_HASH_KEYS = ("hash", "filehash", "file_hash")
SEARCH_PAGE_SIZE = 20
_SEARCH_HIGHLIGHT_RE = re.compile(r"</?em(?:\s[^>]*)?>", re.IGNORECASE)


class KugouError(RuntimeError):
    pass


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _norm(name: str) -> str:
    return "".join(ch for ch in (name or "").lower() if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def _sign_web(params: dict[str, Any]) -> str:
    builder = "".join(f"{key}={params[key]}" for key in sorted(params))
    return _md5(WEB_SECRET + builder + WEB_SECRET)


def _js_value(value: Any) -> str:
    """模拟 JS 模板字符串 / JSON.stringify 对参数值的字符串化。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def _sign_android(params: dict[str, Any], data: str = "") -> str:
    """参考 util/helper.js signatureAndroidParams：MD5(盐 + 排序后的 k=v 串 + 请求体 + 盐)。"""
    builder = "".join(f"{key}={_js_value(params[key])}" for key in sorted(params))
    return _md5(ANDROID_SECRET + builder + data + ANDROID_SECRET)


def _to_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        try:
            return int(value)
        except Exception:
            return default
    text = str(value if value is not None else "").strip()
    if not text:
        return default
    try:
        return int(text)
    except ValueError:
        try:
            return int(float(text))
        except Exception:
            return default


def _track_timelen(item: dict[str, Any]) -> int:
    """歌曲时长（毫秒）：优先 timelen/duration_ms，其次旧接口的 duration（秒）。"""
    for key in ("timelen", "duration_ms"):
        value = _to_int(item.get(key))
        if value > 0:
            return value
    try:
        return int(float(item.get("duration") or 0) * 1000)
    except Exception:
        return 0


def _http_error_detail(exc: Exception) -> str:
    """从 HTTPError 等异常响应体里提取酷狗平台错误码与消息。"""
    body: Any = None
    try:
        reader = getattr(exc, "read", None)
        if callable(reader):
            body = reader()
    except Exception:
        body = None
    if isinstance(body, bytes):
        body = body.decode("utf-8", "replace")
    if isinstance(body, str) and body.strip():
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = None
        if isinstance(parsed, dict):
            code = parsed.get("error_code") or parsed.get("errcode") or parsed.get("code")
            message = parsed.get("msg") or parsed.get("error") or parsed.get("errmsg") or parsed.get("message")
            parts: list[str] = []
            if code not in (None, "", 0, "0"):
                parts.append(f"错误码 {code}")
            if message:
                parts.append(str(message))
            if parts:
                return "；".join(parts)
        text = body.strip()
        if text:
            return text[:200]
    return ""


def _request_error(prefix: str, exc: Exception) -> str:
    detail = _http_error_detail(exc)
    base = str(exc) or exc.__class__.__name__
    return f"{prefix}（{base}；{detail}）" if detail else f"{prefix}（{base}）"


def _gateway_failure(answer: Any) -> str:
    """参考 util/request.js:234：status===0 或 error_code 非 0 即失败。"""
    if not isinstance(answer, dict):
        return ""
    status = answer.get("status")
    error_code = answer.get("error_code")
    status_failed = status is not None and str(status).strip() in ("0", "False", "false")
    code_failed = error_code not in (None, "", 0, "0", "False", "false")
    if not status_failed and not code_failed:
        return ""
    message = (
        answer.get("msg")
        or answer.get("error")
        or answer.get("errmsg")
        or answer.get("message")
        or "请求失败"
    )
    if code_failed:
        return f"错误码 {error_code}：{message}"
    return f"status={status}：{message}"


def _search_text(value: Any) -> str:
    """清理搜索高亮标签并还原 HTML 实体（如 &amp;），避免污染歌名/歌手名。"""
    text = _SEARCH_HIGHLIGHT_RE.sub("", str(value or ""))
    return html.unescape(text).strip()


def _search_failure(answer: Any) -> str:
    """识别网页/移动搜索接口的业务失败响应。"""
    if not isinstance(answer, dict):
        return "响应不是 JSON 对象"
    failure = _gateway_failure(answer)
    if failure:
        return failure
    errcode = answer.get("errcode")
    if errcode not in (None, "", 0, "0", "False", "false"):
        message = (
            answer.get("errmsg")
            or answer.get("error")
            or answer.get("msg")
            or "请求失败"
        )
        return f"错误码 {errcode}：{message}"
    return ""


def _parse_search_tracks(answer: Any, *, mobile: bool = False) -> list[dict[str, Any]]:
    """解析 song_search_v2 / api/v3/search/song 的歌曲条目为统一候选结构。"""
    if not isinstance(answer, dict):
        return []
    data = answer.get("data")
    if not isinstance(data, dict):
        return []
    items = data.get("info" if mobile else "lists")
    if not isinstance(items, list):
        return []

    results: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if mobile:
            file_hash = _search_text(item.get("hash")).lower()
            name = _search_text(item.get("songname"))
            artists = _search_text(item.get("singername"))
            album = _search_text(item.get("album_name"))
            album_id = _search_text(item.get("album_id"))
            audio_id = str(item.get("audio_id") or "")
            mix_song_id = str(item.get("album_audio_id") or audio_id or "")
            duration = item.get("duration") or 0
            file_size = _to_int(item.get("filesize"))
            bitrate = _to_int(item.get("bitrate"))
        else:
            file_hash = _search_text(item.get("FileHash")).lower()
            name = _search_text(item.get("SongName"))
            artists = _search_text(item.get("SingerName"))
            album = _search_text(item.get("AlbumName"))
            album_id = _search_text(item.get("AlbumID"))
            audio_id = str(item.get("Audioid") or item.get("AudioId") or "")
            mix_song_id = str(item.get("MixSongID") or item.get("AlbumAudioID") or "")
            duration = item.get("Duration") or 0
            file_size = _to_int(item.get("FileSize"))
            bitrate = _to_int(item.get("Bitrate"))
        if not file_hash:
            continue
        results.append({
            "id": file_hash,
            "name": name,
            "artists": artists,
            "album": album,
            "hash": file_hash,
            "album_id": album_id,
            "mix_song_id": mix_song_id,
            "album_audio_id": mix_song_id,
            "audio_id": audio_id,
            "duration": duration,
            "timelen": _track_timelen({"duration": duration}),
            "file_size": file_size,
            "bitrate": bitrate,
        })
    return results


def _lower_map(node: dict[str, Any]) -> dict[str, Any]:
    return {str(key).lower(): value for key, value in node.items()}


def _first_present(mapping: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value not in (None, ""):
            return value
    return None


def _looks_like_playlist(node: Any) -> bool:
    if not isinstance(node, dict):
        return False
    lowered = _lower_map(node)
    if _first_present(lowered, _PLAYLIST_ID_KEYS) in (None, "", 0, "0"):
        return False
    return any(lowered.get(key) not in (None, "") for key in _PLAYLIST_META_KEYS)


def _iter_playlist_dicts(node: Any, depth: int = 0) -> list[dict[str, Any]]:
    """递归收集歌单对象，兼容 data.info / data.info.list / data.lists / data 等嵌套结构。"""
    found: list[dict[str, Any]] = []
    if depth > 10:
        return found
    if isinstance(node, dict):
        if _looks_like_playlist(node):
            found.append(node)
        for value in node.values():
            if isinstance(value, (dict, list)):
                found.extend(_iter_playlist_dicts(value, depth + 1))
    elif isinstance(node, list):
        for item in node:
            found.extend(_iter_playlist_dicts(item, depth + 1))
    return found


def _parse_playlists(answer: Any, own_userid: str) -> list[dict[str, Any]]:
    playlists: list[dict[str, Any]] = []
    seen: set[str] = set()
    for node in _iter_playlist_dicts(answer):
        lowered = _lower_map(node)
        listid = _first_present(lowered, _PLAYLIST_ID_KEYS)
        if listid in (None, "", 0, "0"):
            continue
        listid_text = str(listid)
        if listid_text in seen:
            continue
        seen.add(listid_text)
        raw_name = _first_present(lowered, _PLAYLIST_NAME_KEYS)
        raw_count = _first_present(lowered, _PLAYLIST_COUNT_KEYS)
        creator = _first_present(lowered, ("list_create_userid", "create_userid", "userid"))
        list_type = _to_int(lowered.get("type"))
        subscribed = list_type == 1 and str(creator or "") != str(own_userid or "")
        playlists.append({
            "id": listid_text,
            "name": str(raw_name or "酷狗歌单"),
            "track_count": _to_int(raw_count),
            "subscribed": subscribed,
        })
    return playlists


def _find_listid(node: Any, depth: int = 0) -> str:
    """从 add_list 响应中递归提取新歌单 ID（不匹配 list_create_listid）。"""
    if depth > 10:
        return ""
    if isinstance(node, dict):
        for key, value in node.items():
            if str(key).lower() in _PLAYLIST_ID_KEYS and value not in (None, "", 0, "0"):
                return str(value)
        for value in node.values():
            if isinstance(value, (dict, list)):
                found = _find_listid(value, depth + 1)
                if found:
                    return found
    elif isinstance(node, list):
        for item in node:
            found = _find_listid(item, depth + 1)
            if found:
                return found
    return ""


def _collect_hashes(node: Any, depth: int = 0) -> set[str]:
    """递归收集歌单详情响应中的所有 32 位十六进制歌曲 hash。"""
    found: set[str] = set()
    if depth > 12:
        return found
    if isinstance(node, dict):
        for key, value in node.items():
            if str(key).lower() in _HASH_KEYS and isinstance(value, str):
                candidate = value.strip().lower()
                if len(candidate) == 32 and all(ch in "0123456789abcdef" for ch in candidate):
                    found.add(candidate)
            elif isinstance(value, (dict, list)):
                found.update(_collect_hashes(value, depth + 1))
    elif isinstance(node, list):
        for item in node:
            found.update(_collect_hashes(item, depth + 1))
    return found


def _http_json(url: str, *, headers: dict[str, str] | None = None, timeout: int = 20) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "kg-rc": "1",
        "kg-thash": "5d816a0",
        "kg-rec": "1",
        "kg-rf": "B9EDA08A64250DEFFBCADDEE00F8F25F",
        **(headers or {}),
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except Exception as exc:
        raise KugouError(f"酷狗接口请求失败：{exc}") from exc
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except Exception as exc:
        raise KugouError(f"酷狗接口返回异常：{raw[:200]!r}") from exc


class KugouClient:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._qr_key = ""
        self._state = self._load()
        self._known_listids: set[str] = set()

    def _load(self) -> dict[str, Any]:
        try:
            state = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
            if isinstance(state, dict):
                return state
        except Exception:
            pass
        return {}

    def _save(self) -> None:
        SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = SESSION_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(SESSION_FILE)

    def _device(self) -> dict[str, Any]:
        device = self._state.setdefault("device", {})
        if not device.get("guid"):
            device["guid"] = _md5(str(uuid.uuid4()))
        if not device.get("mid"):
            device["mid"] = str(int(_md5(device["guid"]), 16))
        if not device.get("dev"):
            device["dev"] = "".join(random.choices(string.ascii_uppercase + string.digits, k=10))
        device.setdefault("mac", "02:00:00:00:00:00")
        device.setdefault("dfid", "-")
        return device

    def _query(self, include_auth: bool = True) -> dict[str, Any]:
        device = self._device()
        params: dict[str, Any] = {
            "dfid": device.get("dfid", "-"),
            "mid": device.get("mid", ""),
            "uuid": "-",
            "appid": APPID,
            "clientver": CLIENTVER,
            "clienttime": str(int(time.time())),
        }
        if include_auth:
            if self._state.get("token"):
                params["token"] = self._state["token"]
            if self._state.get("userid"):
                params["userid"] = self._state["userid"]
        return params

    def _require_login(self) -> None:
        if not (self._state.get("token") and self._state.get("userid")):
            raise KugouError("请先登录酷狗概念版")

    def get_login_status(self) -> dict[str, Any]:
        logged = bool(self._state.get("token") and self._state.get("userid"))
        return {
            "logged_in": logged,
            "platform": "kugou",
            "user_id": str(self._state.get("userid") or "") or None,
            "nickname": (self._state.get("nickname") or "酷狗概念版用户") if logged else None,
            "avatar": "",
        }

    def logout(self) -> None:
        self._state.pop("token", None)
        self._state.pop("userid", None)
        self._state.pop("nickname", None)
        self._state.pop("login_time", None)
        self._qr_key = ""
        self._known_listids.clear()
        self._save()

    async def create_qr_login(self) -> dict[str, Any]:
        async with self._lock:
            return await asyncio.to_thread(self._create_qr_sync)

    def _create_qr_sync(self) -> dict[str, Any]:
        query = self._query(include_auth=True)
        query.update({
            "appid": QR_APPID,
            "type": "1",
            "plat": "4",
            "qrcode_txt": QR_TEXT_URL,
            "srcappid": SRCAPPID,
        })
        query["signature"] = _sign_web(query)
        url = f"{LOGIN_BASE}/v2/qrcode?{urllib.parse.urlencode(query)}"
        answer = _http_json(url)
        qr_key = str((answer.get("data") or {}).get("qrcode") or "").strip()
        if not qr_key:
            raise KugouError(f"获取酷狗二维码失败：{answer.get('msg') or answer.get('error') or '二维码为空'}")
        qr_url = f"https://h5.kugou.com/apps/loginQRCode/html/index.html?qrcode={urllib.parse.quote(qr_key)}"
        from .qr_utils import make_qr_svg_data_uri
        qr_b64 = make_qr_svg_data_uri(qr_url)
        self._qr_key = qr_key
        self._state["qr_key"] = qr_key
        self._save()
        return {
            "key": "current",
            "qr_base64": qr_b64,
            "message": "请使用酷狗概念版 App 扫码登录",
        }

    async def check_qr_login(self) -> dict[str, Any]:
        async with self._lock:
            return await asyncio.to_thread(self._check_qr_sync)

    def _check_qr_sync(self) -> dict[str, Any]:
        qr_key = self._qr_key or str(self._state.get("qr_key") or "").strip()
        if not qr_key:
            raise KugouError("当前没有待扫码的酷狗二维码，请刷新二维码")
        query = self._query(include_auth=True)
        query.update({"plat": "4", "appid": APPID, "srcappid": SRCAPPID, "qrcode": qr_key})
        query["signature"] = _sign_web(query)
        url = f"{LOGIN_BASE}/v2/get_userinfo_qrcode?{urllib.parse.urlencode(query)}"
        answer = _http_json(url)
        data = answer.get("data") or {}
        status = data.get("status", 0)
        nickname = str(data.get("nickname") or "").strip()
        if status == 4:
            token = str(data.get("token") or "").strip()
            userid = str(data.get("userid") or "").strip()
            if not token or not userid:
                raise KugouError("酷狗登录成功但未返回 token/userid，请刷新二维码重试")
            self._state["token"] = token
            self._state["userid"] = userid
            if nickname:
                self._state["nickname"] = nickname
            self._state["login_time"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            self._state["qr_key"] = ""
            self._qr_key = ""
            self._save()
            return {"status": "confirmed", "message": "酷狗概念版登录成功", "nickname": nickname}
        if status == 0:
            self._qr_key = ""
            self._state["qr_key"] = ""
            self._save()
            return {"status": "expired", "message": "二维码已过期，请刷新"}
        if status == 2:
            return {"status": "waiting", "message": "已扫码，请在酷狗概念版 App 里确认登录"}
        return {"status": "waiting", "message": "请使用酷狗概念版 App 扫码登录"}

    def _search(self, keyword: str, limit: int = 5) -> list[dict[str, Any]]:
        keyword = " ".join(str(keyword or "").split())
        if not keyword:
            return []
        limit = max(_to_int(limit, 5), 1)
        # 搜索排序可能把原唱/正式版排在高热度翻唱之后；至少抓取一页完整候选，
        # 再由调用方按 limit 截断或交给匹配层排序，避免只拿前几条造成漏召回。
        page_size = max(limit, SEARCH_PAGE_SIZE)
        params = urllib.parse.urlencode({
            "keyword": keyword,
            "platform": "WebFilter",
            "format": "json",
            "page": "1",
            "pagesize": str(page_size),
        })
        url = f"https://songsearch.kugou.com/song_search_v2?{params}"
        headers = {"User-Agent": "Mozilla/5.0 (Linux; Android 10; SM-G981B) AppleWebKit/537.36"}
        errors: list[str] = []
        web_ok = False
        try:
            answer = self._fetch_search_answer(url, headers)
            failure = _search_failure(answer)
            if failure:
                raise KugouError(failure)
            results = _parse_search_tracks(answer)
            web_ok = True
        except Exception as exc:
            results = []
            errors.append(f"网页搜索接口：{exc}")
        if results:
            return results[:limit]

        # 旧网页接口偶发限流/返回空列表，或响应 status/error_code 异常。
        # 移动搜索接口是独立的匿名只读接口，仅在主接口失败或无结果时兜底。
        mobile_params = urllib.parse.urlencode({
            "format": "json",
            "keyword": keyword,
            "page": "1",
            "pagesize": str(page_size),
            "showtype": "1",
        })
        mobile_url = f"https://mobiles.kugou.com/api/v3/search/song?{mobile_params}"
        try:
            answer = self._fetch_search_answer(mobile_url, headers)
            failure = _search_failure(answer)
            if failure:
                raise KugouError(failure)
            results = _parse_search_tracks(answer, mobile=True)
        except Exception as exc:
            results = []
            errors.append(f"移动搜索接口：{exc}")
        if results:
            return results[:limit]
        if web_ok:
            # 主接口正常返回且确实没有结果：无需把兜底接口的偶发异常上报为搜索失败。
            return []
        raise KugouError("酷狗搜索失败：" + "；".join(errors))

    def _fetch_search_answer(self, url: str, headers: dict[str, str]) -> dict[str, Any]:
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read()
        except Exception as exc:
            raise KugouError(f"请求失败：{exc}") from exc
        try:
            answer = json.loads(raw.decode("utf-8", "replace"))
        except Exception as exc:
            raise KugouError("返回内容不是合法 JSON") from exc
        if not isinstance(answer, dict):
            raise KugouError("响应不是 JSON 对象")
        return answer

    async def search_song(self, keyword: str, limit: int = 5) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._search, keyword, limit)

    def _pick_result(self, track: dict[str, Any], results: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not results:
            return None
        target = _norm(str(track.get("name") or ""))
        raw_artists = str(track.get("artists") or "")
        target_artists = _norm(raw_artists)

        def score(item: dict[str, Any]) -> tuple[int, int]:
            name = _norm(str(item.get("name") or ""))
            artists = _norm(str(item.get("artists") or ""))
            title_score = 3 if target and name == target else 2 if target and (name in target or target in name) else 1 if target and (name[:4] in target or target[:4] in name) else 0
            artist_score = 1 if target_artists and (artists in target_artists or target_artists in artists or any(part and part in artists for part in raw_artists.replace("/", " ").replace("、", " ").replace(",", " ").split())) else 0
            return title_score, artist_score

        best = max(results, key=score)
        return best if score(best)[0] > 0 else None

    def _gateway_request(
        self,
        url: str,
        data: dict[str, Any],
        *,
        params: dict[str, Any] | None = None,
        router: str | None = None,
        clienttime: int | None = None,
    ) -> Any:
        """Android 明文签名网关请求：JSON 明文 + query signature（概念版盐值/appid/clientver）。"""
        device = self._device()
        now = int(clienttime if clienttime is not None else time.time())
        token = str(self._state.get("token") or "")
        userid = self._state.get("userid")
        merged: dict[str, Any] = {
            "dfid": str(device.get("dfid") or "-"),
            "mid": str(device.get("mid") or ""),
            "uuid": "-",
            "appid": APPID,
            "clientver": CLIENTVER,
            "clienttime": now,
        }
        if token:
            merged["token"] = token
        if userid not in (None, "", 0, "0"):
            merged["userid"] = str(userid)
        if params:
            merged.update(params)

        body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        merged["signature"] = _sign_android(merged, body)
        query = urllib.parse.urlencode({key: _js_value(value) for key, value in merged.items()})
        headers = {
            "User-Agent": UA,
            "Content-Type": "application/json;charset=utf-8",
            "dfid": str(device.get("dfid") or "-"),
            "clienttime": str(now),
            "mid": str(device.get("mid") or ""),
            "kg-rc": "1",
            "kg-thash": "5d816a0",
            "kg-rec": "1",
            "kg-rf": "B9EDA08A64250DEFFBCADDEE00F8F25F",
        }
        if router:
            headers["x-router"] = router
        req = urllib.request.Request(f"{GATEWAY}{url}?{query}", data=body.encode("utf-8"), method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read()
        except Exception as exc:
            raise KugouError(_request_error("酷狗接口请求失败", exc)) from exc
        try:
            answer = json.loads(raw.decode("utf-8", "replace"))
        except Exception as exc:
            raise KugouError(f"酷狗接口返回异常：{raw[:200]!r}") from exc
        failure = _gateway_failure(answer)
        if failure:
            raise KugouError(f"酷狗接口返回失败（{failure}）")
        return answer

    def _list_playlists_sync(self) -> list[dict[str, Any]]:
        userid = str(self._state.get("userid") or "")
        token = str(self._state.get("token") or "")
        now = int(time.time())
        answer = self._gateway_request(
            "/v7/get_all_list",
            {
                "userid": userid,
                "token": token,
                "total_ver": 979,
                "type": 2,
                "page": 1,
                "pagesize": 30,
            },
            params={
                "plat": 1,
                "userid": _to_int(userid, 0),
                "token": token,
            },
            router=CLOUDLIST_ROUTER,
            clienttime=now,
        )
        playlists = _parse_playlists(answer, userid)
        self._known_listids = {item["id"] for item in playlists}
        return playlists

    def _create_playlist_sync(self, name: str) -> str:
        userid = str(self._state.get("userid") or "")
        token = str(self._state.get("token") or "")
        now = int(time.time())
        known = set(self._known_listids)
        answer = self._gateway_request(
            "/cloudlist.service/v5/add_list",
            {
                "userid": userid,
                "token": token,
                "total_ver": 0,
                "name": name,
                "type": 0,
                "source": 1,
                "is_pri": 0,
                "list_create_userid": userid,
                "list_create_listid": "0",
                "list_create_gid": "",
                "from_shupinmv": 0,
            },
            params={
                "last_time": now,
                "last_area": "gztx",
                "userid": userid,
                "token": token,
            },
            clienttime=now,
        )
        listid = _find_listid(answer)
        if listid:
            return listid
        # 少数响应不携带 listid 时，回读一次歌单列表按名称确认刚创建的歌单。
        try:
            playlists = self._list_playlists_sync()
        except Exception as exc:
            raise KugouError(f"酷狗歌单创建成功，但未返回歌单 ID，且回读歌单列表失败：{exc}") from exc
        matches = [item for item in playlists if item["name"] == name and item["id"] not in known]
        if not matches:
            matches = [item for item in playlists if item["name"] == name]
        if matches:
            return matches[0]["id"]
        raise KugouError(f"酷狗歌单创建成功，但未返回歌单 ID：{str(answer)[:160]}")

    def _add_songs_sync(self, listid: str, resources: list[dict[str, Any]]) -> Any:
        userid = str(self._state.get("userid") or "")
        token = str(self._state.get("token") or "")
        now = int(time.time())
        return self._gateway_request(
            "/cloudlist.service/v6/add_song",
            {
                "userid": userid,
                "token": token,
                "listid": listid,
                "list_ver": 0,
                "type": 0,
                "slow_upload": 1,
                "scene": "false;null",
                "data": resources,
            },
            params={
                "last_time": now,
                "last_area": "gztx",
                "userid": userid,
                "token": token,
            },
            clienttime=now,
        )

    def _verify_tracks_sync(self, listid: str, hashes: list[str]) -> tuple[int, list[str]]:
        userid = str(self._state.get("userid") or "")
        token = str(self._state.get("token") or "")
        now = int(time.time())
        answer = self._gateway_request(
            "/v4/get_list_all_file_v3",
            {
                "listid": listid,
                "userid": userid,
                "type": 0,
                "page": 1,
                "pagesize": 300,
                "area_code": 1,
                "allplatform": 1,
                "show_cover": 1,
                "token": token,
            },
            router=CLOUDLIST_ROUTER,
            clienttime=now,
        )
        found = _collect_hashes(answer)
        present = sum(1 for item_hash in hashes if item_hash in found)
        missing = [item_hash for item_hash in hashes if item_hash not in found]
        return present, missing

    def _confirm_added_sync(self, listid: str, resources: list[dict[str, Any]]) -> tuple[int, str | None]:
        """加歌响应含糊（缺少明确的 status=1）时回读歌单核对实际写入的 hash。"""
        hashes = [str(item.get("hash") or "").strip().lower() for item in resources if item.get("hash")]
        if not hashes:
            return 0, "酷狗未返回明确的添加结果，且没有可用于校验的歌曲 hash"
        try:
            present, missing = self._verify_tracks_sync(listid, hashes)
        except KugouError as exc:
            return 0, f"酷狗未返回明确的添加结果，回读歌单校验失败：{exc}"
        if not missing:
            return len(resources), None
        if present > 0:
            return present, f"酷狗回读歌单仅找到 {present}/{len(hashes)} 首，其余歌曲未确认添加成功"
        return 0, f"酷狗未确认添加成功：回读歌单未找到本次提交的 {len(hashes)} 首歌曲"

    async def list_playlists(self) -> list[dict[str, Any]]:
        self._require_login()
        async with self._lock:
            return await asyncio.to_thread(self._list_playlists_sync)

    async def create_playlist(self, name: str) -> str:
        self._require_login()
        clean_name = str(name or "").strip()
        if not clean_name:
            raise KugouError("歌单名称不能为空")
        async with self._lock:
            return await asyncio.to_thread(self._create_playlist_sync, clean_name)

    async def save_tracks(self, tracks: list[dict[str, Any]], playlist_id: str | None = None, new_playlist_name: str | None = None) -> dict[str, Any]:
        self._require_login()
        if not tracks:
            raise KugouError("没有需要保存的歌曲")
        matched: list[dict[str, Any]] = []
        unmatched: list[dict[str, str]] = []
        for track in tracks[:500]:
            name = str(track.get("name") or "").strip()
            artists = str(track.get("artists") or "").strip()
            if not name:
                continue
            direct_hash = str(track.get("hash") or track.get("track_id") or "").strip().lower()
            if len(direct_hash) == 32 and all(ch in "0123456789abcdef" for ch in direct_hash):
                # 界面中已选定的版本按 hash 直接写入，避免再次搜索选中另一版本或卡住。
                matched.append({
                    "id": direct_hash,
                    "hash": direct_hash,
                    "name": name,
                    "artists": artists,
                    "album": str(track.get("album") or ""),
                    "album_id": str(track.get("album_id") or ""),
                    "mix_song_id": str(track.get("mix_song_id") or track.get("album_audio_id") or ""),
                    "audio_id": str(track.get("audio_id") or ""),
                    "file_size": str(track.get("file_size") or track.get("size") or ""),
                    "bitrate": str(track.get("bitrate") or ""),
                    "timelen": _track_timelen(track),
                })
                continue
            query = f"{name} {artists.split('/')[0].strip()}".strip()
            # 与在线搜索保持一致的候选池；带歌手词无命中时退回纯歌名再试一次。
            search_queries = [query]
            if name not in search_queries:
                search_queries.append(name)
            picked = None
            for search_query in search_queries:
                try:
                    results = await asyncio.to_thread(self._search, search_query, SEARCH_PAGE_SIZE)
                except KugouError:
                    results = []
                picked = self._pick_result(track, results)
                if picked:
                    break
            if picked:
                matched.append(picked)
            else:
                unmatched.append({"name": name, "artists": artists})
            await asyncio.sleep(0.08)
        if not matched:
            raise KugouError("酷狗没有搜索到任何一首匹配的歌曲，请稍后重试")
        async with self._lock:
            listid = str(playlist_id).strip() if playlist_id not in (None, "") else ""
            if not listid:
                name = (new_playlist_name or "").strip()
                if not name:
                    raise KugouError("请选择已有歌单，或填写新歌单名称")
                listid = await asyncio.to_thread(self._create_playlist_sync, name)
            resources: list[dict[str, Any]] = []
            for item in matched:
                hash_value = str(item.get("hash") or "").strip().lower()
                if not hash_value:
                    continue
                mix_song_id = _to_int(item.get("mix_song_id") or item.get("album_audio_id"))
                audio_id = _to_int(item.get("audio_id"))
                resource: dict[str, Any] = {
                    "number": 1,
                    "name": str(item.get("name") or ""),
                    "hash": hash_value,
                    "size": _to_int(item.get("file_size") or item.get("size")),
                    "sort": 0,
                    "timelen": _track_timelen(item),
                    "bitrate": _to_int(item.get("bitrate")),
                    "album_id": _to_int(item.get("album_id")),
                    "mixsongid": mix_song_id,
                }
                # 参考实现只提交以上字段；搜索/界面能提供真实 audio 标识时补充，
                # 两者均为可选，缺失时酷狗仍可按 hash 写入。
                if audio_id:
                    resource["audio_id"] = audio_id
                if mix_song_id:
                    resource["album_audio_id"] = mix_song_id
                resources.append(resource)
            if not resources:
                raise KugouError("没有可写入酷狗歌单的歌曲 hash")
            added_count = 0
            add_error: str | None = None
            try:
                answer = await asyncio.to_thread(self._add_songs_sync, listid, resources)
                if isinstance(answer, dict) and str(answer.get("status")).strip() in ("1", "True", "true"):
                    # 明确的 status=1 视为成功，不再追加一次回读请求。
                    added_count = len(resources)
                elif isinstance(answer, dict):
                    # 响应含糊（没有报错但缺少 status=1）：回读歌单确认实际写入结果。
                    added_count, add_error = await asyncio.to_thread(self._confirm_added_sync, listid, resources)
                else:
                    add_error = f"酷狗返回了无法识别的响应：{str(answer)[:160]}"
            except KugouError as exc:
                added_count = 0
                add_error = str(exc)
        return {
            "platform": "kugou",
            "playlist_id": str(listid),
            "playlist_name": (new_playlist_name or "").strip() or "已有歌单",
            "added_count": added_count,
            "matched_count": len(matched),
            "unmatched": unmatched,
            "add_error": add_error,
            "url": None,
        }


kugou_client = KugouClient()
