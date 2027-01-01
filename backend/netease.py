import asyncio
import base64
import hashlib
import io
import json
import math
import os
import random
import re
import string
import time
import unicodedata
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .qr_utils import make_qr_svg_data_uri

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("BILISONG_DATA") or (ROOT / "data"))
COOKIE_FILE = DATA_DIR / "ncm_cookies.json"

PRESET_KEY = b"0CoJUm6Qyw8W8jud"
IV = b"0102030405060708"
MODULUS = int(
    "00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b725"
    "152b3ab17a876aea8a5aa76d2e417629ec4ee341f56135fccf695280104e0312"
    "ecbda92557c93870114af6c9d05c4f7f0c3685b7a46bee255932575cce10b424"
    "d813cfe4875d3e82047b97ddef52741d546b8e289dc6935b3ece0462db0a22b8e7",
    16,
)
PUBKEY = 0x10001
BASE62 = string.ascii_letters + string.digits

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

EAPI_KEY = b"e82ckenh8dichen8"
EAPI_BASE = "https://interfacepc.music.163.com"
EAPI_USER_AGENT = "NeteaseMusic 9.0.90/5038 (iPhone; iOS 16.2; zh_CN)"
_WEB_OS = {
    "os": "pc",
    "appver": "3.1.17.204416",
    "osver": "Microsoft-Windows-10-Professional-build-19045-64bit",
    "channel": "netease",
}

# 网易云搜索接口在短时间内请求过多会返回 405 / “操作频繁”。
# 实测：匿名连续约 8 次搜索后触发限流，封禁持续约 10 分钟；不同端点（weapi / 明文 / eapi）
# 各自独立计数。这里做四件事：成功结果短期缓存、全局限速、多端点轮换、按端点记录封禁时间。
_SEARCH_CACHE: dict[tuple[str, int], tuple[float, list[dict[str, Any]]]] = {}
_SEARCH_LOCK: asyncio.Lock | None = None
_SEARCH_LOCK_LOOP: asyncio.AbstractEventLoop | None = None
_SEARCH_LAST_CALL = 0.0
_SEARCH_BLOCKED_UNTIL = 0.0
_ENDPOINT_BLOCKED_UNTIL: dict[str, float] = {}
_ENDPOINT_BLOCK_SECONDS = 600.0
_LIMIT_CODES = {405, -462, 50000005}
_SEARCH_BLOCK_HTTP_STATUSES = {403, 405, 429}
_SEARCH_MIN_INTERVAL = 1.2
_SEARCH_CACHE_TTL = 600.0
_SEARCH_EMPTY_CACHE_TTL = 120.0


def _get_search_lock() -> asyncio.Lock:
    """取当前事件循环对应的搜索锁（测试/重启切换事件循环时自动重建）。"""
    global _SEARCH_LOCK, _SEARCH_LOCK_LOOP
    loop = asyncio.get_running_loop()
    if _SEARCH_LOCK is None or _SEARCH_LOCK_LOOP is not loop:
        _SEARCH_LOCK = asyncio.Lock()
        _SEARCH_LOCK_LOOP = loop
    return _SEARCH_LOCK


def _get_search_cache(cache_key: tuple[str, int]) -> list[dict[str, Any]] | None:
    """命中缓存（含空结果）时返回副本；空结果用较短 TTL，避免反复打接口。"""
    cached = _SEARCH_CACHE.get(cache_key)
    if not cached:
        return None
    ttl = _SEARCH_CACHE_TTL if cached[1] else _SEARCH_EMPTY_CACHE_TTL
    if time.time() - cached[0] >= ttl:
        return None
    return [dict(item) for item in cached[1]]


def _prune_search_cache() -> None:
    if len(_SEARCH_CACHE) <= 300:
        return
    now = time.time()
    for key, (timestamp, items) in list(_SEARCH_CACHE.items()):
        ttl = _SEARCH_CACHE_TTL if items else _SEARCH_EMPTY_CACHE_TTL
        if now - timestamp >= ttl:
            _SEARCH_CACHE.pop(key, None)


def normalize_text(text: str) -> str:
    """Normalize fancy Unicode letters (e.g. mathematical bold italic) and strip non-BMP emoji."""
    normalized = unicodedata.normalize("NFKC", text or "")
    filtered = "".join(c for c in normalized if ord(c) <= 0xFFFF and c not in ("\ufe0f", "\u200d"))
    return re.sub(r"\s+", " ", filtered).strip()


def sanitize_playlist_name(name: str) -> str:
    return normalize_text(name)[:40] or "B站导入歌单"


def _aes_cbc_base64(plaintext: bytes, key: bytes) -> str:
    padder = sym_padding.PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(IV)).encryptor()
    encrypted = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(encrypted).decode("utf-8")


def _detect_cover_upload_format(
    cover_bytes: bytes, cover_content_type: str = ""
) -> tuple[str, str] | None:
    """识别可原样上传的封面格式，返回 (文件扩展名, Content-Type)。"""
    if not cover_bytes:
        return None
    formats = {
        "image/jpeg": ("jpg", "image/jpeg"),
        "image/jpg": ("jpg", "image/jpeg"),
        "image/png": ("png", "image/png"),
        "image/webp": ("webp", "image/webp"),
    }
    declared = (cover_content_type or "").split(";")[0].strip().lower()
    if declared in formats:
        return formats[declared]
    if cover_bytes.startswith(b"\xff\xd8\xff"):
        return formats["image/jpeg"]
    if cover_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return formats["image/png"]
    if cover_bytes[:4] == b"RIFF" and cover_bytes[8:12] == b"WEBP":
        return formats["image/webp"]
    return None


def weapi_encrypt(payload: dict[str, Any]) -> dict[str, str]:
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    secret_key = "".join(random.choice(BASE62) for _ in range(16))
    first_pass = _aes_cbc_base64(text, PRESET_KEY).encode("utf-8")
    params = _aes_cbc_base64(first_pass, secret_key.encode("utf-8"))
    reversed_key_int = int.from_bytes(secret_key[::-1].encode("utf-8"), "big")
    enc_sec_key = f"{pow(reversed_key_int, PUBKEY, MODULUS):0256x}"
    return {"params": params, "encSecKey": enc_sec_key}


def eapi_encrypt(uri: str, payload: dict[str, Any]) -> dict[str, str]:
    """eapi 加密：AES-128-ECB + MD5 完整性校验，输出大写十六进制 params。"""
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    message = f"nobody{uri}use{text}md5forencrypt"
    digest = hashlib.md5(message.encode("utf-8")).hexdigest()
    data = f"{uri}-36cd479b6b5-{text}-36cd479b6b5-{digest}"
    padder = sym_padding.PKCS7(128).padder()
    padded = padder.update(data.encode("utf-8")) + padder.finalize()
    encryptor = Cipher(algorithms.AES(EAPI_KEY), modes.ECB()).encryptor()
    encrypted = encryptor.update(padded) + encryptor.finalize()
    return {"params": encrypted.hex().upper()}


def _build_web_cookie_defaults() -> dict[str, str]:
    """生成 NeteaseCloudMusicApi 在 weapi 请求中默认携带的 Cookie。"""
    now_ms = str(int(time.time() * 1000))
    nuid = os.urandom(32).hex()
    wncmcid = (
        "".join(random.choice(string.ascii_lowercase) for _ in range(6))
        + f".{now_ms}.01.0"
    )
    device_id = "".join(random.choice("0123456789ABCDEF") for _ in range(52))
    return {
        "__remember_me": "true",
        "ntes_kaola_ad": "1",
        "_ntes_nuid": nuid,
        "_ntes_nnid": f"{nuid},{now_ms}",
        "WNMCID": wncmcid,
        "WEVNSM": "1.0.0",
        **_WEB_OS,
        "deviceId": device_id,
    }


def _response_code(res: Any) -> int | None:
    if not isinstance(res, dict):
        return None
    code = res.get("code")
    body = res.get("body")
    if code is None and isinstance(body, dict):
        code = body.get("code")
    try:
        return int(code)
    except (TypeError, ValueError):
        return None


def _response_message(res: Any) -> str:
    if not isinstance(res, dict):
        return "未知错误"
    body = res.get("body") if isinstance(res.get("body"), dict) else {}
    message = (
        res.get("message")
        or res.get("msg")
        or body.get("message")
        or body.get("msg")
    )
    return str(message) if message else "未知错误"


class NetEaseClient:
    def __init__(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()
        self.cookies: dict[str, str] = {}
        self._default_cookies = _build_web_cookie_defaults()
        self._load_cookies()

    def _load_cookies(self) -> None:
        if COOKIE_FILE.exists():
            try:
                data = json.loads(COOKIE_FILE.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self.cookies = {str(k): str(v) for k, v in data.items()}
            except Exception:
                self.cookies = {}

    def _save_cookies(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        COOKIE_FILE.write_text(
            json.dumps(self.cookies, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _merge_set_cookies(self, response: httpx.Response) -> bool:
        changed = False
        for header_val in response.headers.get_list("set-cookie"):
            parsed = SimpleCookie()
            parsed.load(header_val)
            for name, morsel in parsed.items():
                if morsel.value != self.cookies.get(name):
                    self.cookies[name] = morsel.value
                    changed = True
        for name, value in response.cookies.items():
            if value != self.cookies.get(name):
                self.cookies[name] = value
                changed = True
        if changed:
            self._save_cookies()
        return changed

    async def weapi_post(
        self,
        path: str,
        data: dict[str, Any] | None = None,
        extra_cookies: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        payload = dict(data or {})
        csrf = self.cookies.get("__csrf", "")
        # 参考实现：csrf_token 始终放在加密 payload 中（没有 __csrf 时为空串），
        # e_r 固定为 false，服务端直接返回 JSON。
        payload["csrf_token"] = csrf
        payload["e_r"] = False

        encrypted = weapi_encrypt(payload)
        url = f"https://music.163.com{path}"

        headers = {
            "User-Agent": USER_AGENT,
            "Referer": "https://music.163.com/",
            "Origin": "https://music.163.com",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        req_cookies = {
            **self._default_cookies,
            **self.cookies,
            **(extra_cookies or {}),
        }

        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, trust_env=False) as client:
            resp = await client.post(url, data=encrypted, headers=headers, cookies=req_cookies)
            self._merge_set_cookies(resp)
            resp.raise_for_status()
            return resp.json()

    async def eapi_post(
        self,
        path: str,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """eapi 请求（当前用于歌单加歌）；登录态通过 header Cookie 传递。"""
        if path.startswith("/api/"):
            uri = path
        elif path.startswith("/eapi/"):
            uri = f"/api/{path[len('/eapi/'):]}"
        else:
            uri = f"/api/{path.lstrip('/')}"

        payload = dict(data or {})
        payload["e_r"] = False
        cookie = {**self._default_cookies, **self.cookies}
        now_ms = int(time.time() * 1000)
        header: dict[str, Any] = {
            "osver": cookie.get("osver") or _WEB_OS["osver"],
            "deviceId": cookie.get("deviceId") or self._default_cookies["deviceId"],
            "os": cookie.get("os") or _WEB_OS["os"],
            "appver": cookie.get("appver") or _WEB_OS["appver"],
            "versioncode": cookie.get("versioncode") or "140",
            "mobilename": cookie.get("mobilename") or "",
            "buildver": cookie.get("buildver") or str(now_ms)[:10],
            "resolution": cookie.get("resolution") or "1920x1080",
            "__csrf": cookie.get("__csrf") or "",
            "channel": cookie.get("channel") or _WEB_OS["channel"],
            "requestId": f"{now_ms}_{random.randrange(1000):04d}",
        }
        for name in ("MUSIC_U", "MUSIC_A", "NMTID"):
            if cookie.get(name):
                header[name] = cookie[name]
        payload["header"] = header

        encrypted = eapi_encrypt(uri, payload)
        url = f"{EAPI_BASE}/eapi/{uri[len('/api/'):]}"
        # 与参考实现一致：Cookie 名和值都按 encodeURIComponent 规则编码。
        cookie_safe = "!~*'()"
        cookie_header = "; ".join(
            f"{quote(str(name), safe=cookie_safe)}={quote(str(value), safe=cookie_safe)}"
            for name, value in header.items()
        )
        headers = {
            "User-Agent": EAPI_USER_AGENT,
            "Cookie": cookie_header,
            "Content-Type": "application/x-www-form-urlencoded",
        }
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, trust_env=False) as client:
            resp = await client.post(url, data=encrypted, headers=headers)
            self._merge_set_cookies(resp)
            resp.raise_for_status()
            return resp.json()

    async def get_login_status(self) -> dict[str, Any]:
        if not self.cookies.get("MUSIC_U"):
            return {"logged_in": False, "user_id": None, "nickname": None, "avatar": None}
        try:
            res = await self.weapi_post("/weapi/w/nuser/account/get", {})
            profile = res.get("profile")
            account = res.get("account")
            if res.get("code") == 200 and profile:
                return {
                    "logged_in": True,
                    "user_id": profile.get("userId") or (account or {}).get("id"),
                    "nickname": profile.get("nickname") or "网易云用户",
                    "avatar": profile.get("avatarUrl") or "",
                }
        except Exception:
            pass
        return {"logged_in": False, "user_id": None, "nickname": None, "avatar": None}

    async def create_qr_login(self) -> dict[str, str]:
        res = await self.weapi_post("/weapi/login/qrcode/unikey", {"type": 1})
        if res.get("code") == -462:
            raise RuntimeError(
                "当前网络触发了网易云风控（-462），可关闭代理后重试，或切换到「Cookie 登录」"
            )
        unikey = res.get("unikey")
        if not unikey:
            raise RuntimeError(f"获取登录二维码失败: {res}")

        qr_url = f"https://music.163.com/login?codekey={unikey}"
        return {"unikey": unikey, "qr_base64": make_qr_svg_data_uri(qr_url)}

    async def check_qr_login(self, unikey: str) -> dict[str, Any]:
        res = await self.weapi_post("/weapi/login/qrcode/client/login", {"type": 1, "key": unikey})
        code = res.get("code")
        if code == 800:
            return {"status": "expired", "code": code, "message": "二维码已过期，请刷新"}
        if code == 801:
            return {"status": "waiting", "code": code, "message": "请使用网易云音乐 App 扫码"}
        if code == 802:
            return {
                "status": "scanned",
                "code": code,
                "message": "已扫码，请在手机上确认登录",
                "nickname": res.get("nickname", ""),
                "avatar": res.get("avatarUrl", ""),
            }
        if code == 803:
            self._save_cookies()
            user = await self.get_login_status()
            return {"status": "confirmed", "code": code, "message": "登录成功", "user": user}
        return {"status": "unknown", "code": code, "message": res.get("message") or "未知状态"}

    def logout(self) -> None:
        self.cookies = {}
        if COOKIE_FILE.exists():
            COOKIE_FILE.unlink()

    async def login_with_cookie(self, cookie_str: str) -> dict[str, Any]:
        raw = (cookie_str or "").strip()
        if not raw:
            raise ValueError("请输入 Cookie 或 MUSIC_U")

        parsed: dict[str, str] = {}
        if "=" in raw:
            for part in raw.split(";"):
                if "=" in part:
                    k, v = part.split("=", 1)
                    k = k.strip()
                    v = v.strip()
                    if k:
                        parsed[k] = v
        else:
            parsed["MUSIC_U"] = raw

        if not parsed.get("MUSIC_U"):
            raise ValueError("未检测到 MUSIC_U 字段，请检查输入的 Cookie 是否完整")

        self.cookies.update(parsed)
        self._save_cookies()
        status = await self.get_login_status()
        if not status.get("logged_in"):
            self.logout()
            raise ValueError("Cookie 无效或已过期，请检查 MUSIC_U 是否完整")
        return status

    async def search_song(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        global _SEARCH_LAST_CALL, _SEARCH_BLOCKED_UNTIL
        clean_query = normalize_text(query)
        if not clean_query:
            return []
        cache_key = (clean_query.lower(), int(limit))
        cached = _get_search_cache(cache_key)
        if cached is not None:
            return cached
        if time.monotonic() < _SEARCH_BLOCKED_UNTIL:
            wait_minutes = max(1, math.ceil((_SEARCH_BLOCKED_UNTIL - time.monotonic()) / 60.0))
            raise RuntimeError(
                f"网易云搜索接口都被临时限流，约 {wait_minutes} 分钟后恢复；可先使用其他平台或登录网易云账号"
            )

        async with _get_search_lock():
            cached = _get_search_cache(cache_key)
            if cached is not None:
                return cached
            songs = await self._search_with_rotation(clean_query, limit)

            results: list[dict[str, Any]] = []
            for s in songs[:limit]:
                artist_list = s.get("ar") or s.get("artists") or []
                artists = ", ".join(a.get("name", "") for a in artist_list if a.get("name"))
                album = (s.get("al") or s.get("album") or {}).get("name", "")
                results.append(
                    {
                        "id": s.get("id"),
                        "name": s.get("name", ""),
                        "artists": artists,
                        "album": album,
                        "duration_ms": s.get("dt") or s.get("duration") or 0,
                        "fee": s.get("fee", 0),
                    }
                )
            # 空结果同样缓存：接口正常但无歌时反复请求只会更快触发风控。
            _SEARCH_CACHE[cache_key] = (time.time(), [dict(item) for item in results])
            _SEARCH_BLOCKED_UNTIL = 0.0
            _prune_search_cache()
            return results

    def _search_endpoints(self, query: str, limit: int) -> list[tuple[str, Any]]:
        """网易云搜索端点（web 加密 / 明文老接口 / eapi）。限流按端点独立计数，轮换使用可延长可用时间。"""
        plain_headers = {"User-Agent": USER_AGENT, "Referer": "https://music.163.com/"}

        async def _plain(path: str) -> dict[str, Any]:
            async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
                resp = await client.post(
                    f"https://music.163.com{path}",
                    data={"s": query, "type": 1, "limit": limit, "offset": 0},
                    headers=plain_headers,
                )
            resp.raise_for_status()
            return resp.json()

        async def _weapi() -> dict[str, Any]:
            return await self.weapi_post(
                "/weapi/cloudsearch/get/web",
                {"s": query, "type": 1, "limit": limit, "offset": 0, "total": True},
            )

        async def _eapi() -> dict[str, Any]:
            return await self.eapi_post(
                "/api/cloudsearch/pc",
                {"s": query, "type": 1, "limit": limit, "offset": 0, "total": True},
            )

        return [
            ("weapi", _weapi),
            ("cloudsearch-pc", lambda: _plain("/api/cloudsearch/pc")),
            ("search-web", lambda: _plain("/api/search/get/web")),
            ("search-get", lambda: _plain("/api/search/get")),
            ("eapi", _eapi),
        ]

    async def _search_with_rotation(self, query: str, limit: int) -> list[dict[str, Any]]:
        global _SEARCH_LAST_CALL, _SEARCH_BLOCKED_UNTIL
        endpoints = self._search_endpoints(query, limit)
        last_error: Exception | None = None
        for name, call in endpoints:
            if time.monotonic() < _ENDPOINT_BLOCKED_UNTIL.get(name, 0.0):
                continue
            wait = _SEARCH_MIN_INTERVAL - (time.monotonic() - _SEARCH_LAST_CALL)
            if wait > 0:
                await asyncio.sleep(wait)
            _SEARCH_LAST_CALL = time.monotonic()
            try:
                body = await call()
            except httpx.HTTPStatusError as exc:
                # 搜索端点限流通常直接返回 HTTP 429/405（raise_for_status 在解析 JSON
                # 之前就抛错），必须从响应体里识别并标记该端点，否则下次会立刻再打。
                status = exc.response.status_code
                body: Any = None
                try:
                    body = exc.response.json()
                except Exception:
                    body = None
                code = _response_code(body)
                msg = ""
                if isinstance(body, dict):
                    msg = str(body.get("message") or body.get("msg") or "")
                else:
                    try:
                        msg = str(exc.response.text or "")[:120]
                    except Exception:
                        msg = ""
                if status in _SEARCH_BLOCK_HTTP_STATUSES or code in _LIMIT_CODES or "频繁" in msg:
                    _ENDPOINT_BLOCKED_UNTIL[name] = time.monotonic() + _ENDPOINT_BLOCK_SECONDS
                    last_error = RuntimeError(
                        f"网易云搜索被限流（{name}: HTTP {status} {msg or code}），已切换其他接口"
                    )
                    continue
                last_error = RuntimeError(
                    f"网易云搜索接口 {name} HTTP {status} 请求失败：{msg or code or status}"
                )
                continue
            except Exception as exc:
                last_error = RuntimeError(f"网易云搜索接口 {name} 请求失败：{exc}")
                continue
            if not isinstance(body, dict):
                last_error = RuntimeError(f"网易云搜索接口 {name} 返回了无法识别的响应")
                continue
            code = _response_code(body)
            result = body.get("result")
            songs = (result.get("songs") or []) if isinstance(result, dict) else []
            if songs:
                return songs
            msg = str(body.get("message") or body.get("msg") or "")
            if code in _LIMIT_CODES or "频繁" in msg:
                _ENDPOINT_BLOCKED_UNTIL[name] = time.monotonic() + _ENDPOINT_BLOCK_SECONDS
                last_error = RuntimeError(f"网易云搜索被限流（{name}: {msg or code}），已切换其他接口")
                continue
            if code == 200:
                # 接口正常但确实没有结果。
                return []
            last_error = RuntimeError(f"网易云搜索接口 {name} 返回异常（code={code} {msg}）".strip())

        unblocked = [n for n, _ in endpoints if time.monotonic() >= _ENDPOINT_BLOCKED_UNTIL.get(n, 0.0)]
        if unblocked:
            if last_error is not None:
                raise last_error
            return []
        earliest = min(_ENDPOINT_BLOCKED_UNTIL.get(n, 0.0) for n, _ in endpoints)
        _SEARCH_BLOCKED_UNTIL = earliest
        wait_minutes = max(1, math.ceil((earliest - time.monotonic()) / 60.0))
        raise RuntimeError(
            f"网易云搜索接口都被临时限流，约 {wait_minutes} 分钟后恢复；可先使用其他平台或登录网易云账号"
        )

    async def _upload_playlist_cover(
        self,
        playlist_id: int,
        cover_bytes: bytes,
        cover_content_type: str = "",
    ) -> bool:
        # 直接上传 B 站原始封面，避免在本地内置图片缩放库导致安装包膨胀。
        upload_format = _detect_cover_upload_format(cover_bytes, cover_content_type)
        if upload_format is None:
            return False
        ext, upload_type = upload_format

        token_res = await self.weapi_post(
            "/weapi/nos/token/alloc",
            {
                "bucket": "yyimgs",
                "ext": ext,
                "filename": f"cover.{ext}",
                "local": False,
                "nos_product": 0,
                "return_body": '{"code":200,"size":"$(ObjectSize)"}',
                "type": "other",
            },
        )
        result = token_res.get("result") or {}
        object_key = result.get("objectKey")
        token = result.get("token")
        doc_id = result.get("docId")
        if not (object_key and token and doc_id):
            return False

        upload_url = (
            f"https://nosup-hz1.127.net/yyimgs/{object_key}"
            "?offset=0&complete=true&version=1.0"
        )
        headers = {
            "x-nos-token": token,
            "Content-Type": upload_type,
            "User-Agent": USER_AGENT,
        }
        async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
            up_resp = await client.post(upload_url, content=cover_bytes, headers=headers)
            if up_resp.status_code >= 400:
                return False

        update_res = await self.weapi_post(
            "/weapi/playlist/cover/update",
            {"id": playlist_id, "coverImgId": doc_id},
        )
        return update_res.get("code") == 200

    async def _playlist_track_ids(self, playlist_id: int) -> list[int] | None:
        """读取歌单当前全部曲目 ID；失败返回 None（用于 best-effort 核对）。"""
        try:
            res = await self.weapi_post(
                "/weapi/v6/playlist/detail",
                {"id": int(playlist_id), "n": 100000, "s": 8},
            )
            if _response_code(res) != 200:
                return None
            playlist = res.get("playlist")
            if not isinstance(playlist, dict):
                return None
            raw_ids = playlist.get("trackIds")
            if not isinstance(raw_ids, list) or not raw_ids:
                tracks = playlist.get("tracks")
                if isinstance(tracks, list) and tracks:
                    raw_ids = tracks
            if not isinstance(raw_ids, list):
                return None
            ids: list[int] = []
            for item in raw_ids:
                try:
                    ids.append(int(item.get("id") if isinstance(item, dict) else item))
                except (TypeError, ValueError, AttributeError):
                    continue
            return ids
        except Exception:
            return None

    async def _add_track_chunk(self, playlist_id: int, chunk: list[int]) -> dict[str, Any]:
        """通过 eapi 把一批曲目加入歌单。"""
        str_ids = [str(x) for x in chunk]
        data = {
            "op": "add",
            "pid": str(playlist_id),
            "trackIds": json.dumps(str_ids),
            "imme": "true",
        }
        res = await self.eapi_post("/api/playlist/manipulate/tracks", data)
        if _response_code(res) == 512:
            # 参考实现：512 时把 trackIds 重复一遍再请求。
            res = await self.eapi_post(
                "/api/playlist/manipulate/tracks",
                {**data, "trackIds": json.dumps(str_ids + str_ids)},
            )
        return res

    async def _verify_added_tracks(
        self,
        playlist_id: int,
        requested_ids: list[int],
        fallback_count: int,
        add_errors: list[str],
    ) -> int:
        """best-effort 读回歌单核对；读回失败时退回接口响应统计，不误报失败。"""
        try:
            final_ids = await self._playlist_track_ids(playlist_id)
            if final_ids is None:
                return fallback_count
            present = set(final_ids)
            missing = [tid for tid in requested_ids if tid not in present]
            if missing:
                # 写后立即读回可能有短暂延迟，稍等后再核对一次。
                await asyncio.sleep(0.4)
                retry_ids = await self._playlist_track_ids(playlist_id)
                if retry_ids is not None:
                    present = set(retry_ids)
                    missing = [tid for tid in requested_ids if tid not in present]
        except Exception:
            return fallback_count
        if missing:
            add_errors.append(
                f"未确认添加 {len(missing)} 首歌曲（歌单中未找到，可能受版权或地区限制）"
            )
        else:
            # 读回确认全部歌曲都在歌单里，之前的分片报错不再代表失败。
            add_errors.clear()
        return len(requested_ids) - len(missing)

    async def create_playlist(
        self,
        name: str,
        track_ids: list[int],
        cover_bytes: bytes | None = None,
        cover_content_type: str = "",
    ) -> dict[str, Any]:
        async with self._lock:
            return await self._create_playlist_locked(
                name, track_ids, cover_bytes, cover_content_type
            )

    async def _create_playlist_locked(
        self,
        name: str,
        track_ids: list[int],
        cover_bytes: bytes | None = None,
        cover_content_type: str = "",
    ) -> dict[str, Any]:
        clean_name = sanitize_playlist_name(name)
        create_res = await self.weapi_post(
            "/weapi/playlist/create",
            {"name": clean_name, "privacy": "0", "type": "NORMAL"},
        )
        if _response_code(create_res) != 200:
            msg = _response_message(create_res)
            raise RuntimeError(f"创建歌单失败: {msg}")

        playlist = create_res.get("playlist")
        playlist_id = (
            create_res.get("id")
            or create_res.get("playlistId")
            or (playlist.get("id") if isinstance(playlist, dict) else None)
        )
        if not playlist_id:
            raise RuntimeError(f"未获取到新歌单 ID: {create_res}")

        ids = list(dict.fromkeys(int(tid) for tid in track_ids if tid))
        added_count = 0
        add_errors: list[str] = []
        response_ok_count = 0
        # NetEase prepends added tracks; reversing preserves display order.
        ordered_ids = list(reversed(ids))
        chunk_size = 100
        # Upload tail chunks first so head tracks end up at the top.
        chunks = [ordered_ids[i : i + chunk_size] for i in range(0, len(ordered_ids), chunk_size)]
        for chunk in chunks:
            try:
                add_res = await self._add_track_chunk(int(playlist_id), chunk)
            except Exception as exc:
                # 歌单已经创建成功，加歌异常必须保留 playlist_id 并转为 add_error。
                add_errors.append(f"加歌请求异常: {exc}")
                continue
            code = _response_code(add_res)
            if code == 200:
                response_ok_count += len(chunk)
            else:
                add_errors.append(f"code={code}, message={_response_message(add_res)}")

        if ids:
            try:
                added_count = await self._verify_added_tracks(
                    int(playlist_id), ids, response_ok_count, add_errors
                )
            except Exception:
                # 读回核对只是增强项，任何异常都不能把已成功的加歌变成失败。
                added_count = response_ok_count

        add_error = "；".join(add_errors)

        cover_uploaded = False
        cover_message = ""
        if cover_bytes:
            try:
                cover_uploaded = await self._upload_playlist_cover(
                    int(playlist_id), cover_bytes, cover_content_type
                )
                if not cover_uploaded:
                    cover_message = "歌单已创建，但封面上传未成功，可在网易云内手动修改"
            except Exception as exc:
                cover_uploaded = False
                cover_message = f"歌单已创建，但封面上传失败: {exc}"

        return {
            "playlist_id": int(playlist_id),
            "url": f"https://music.163.com/#/playlist?id={playlist_id}",
            "added_count": added_count,
            "add_error": add_error,
            "cover_uploaded": cover_uploaded,
            "cover_message": cover_message,
        }


    async def list_user_playlists(self, user_id: int | str | None = None) -> list[dict[str, Any]]:
        """返回用户创建和收藏的歌单，供“保存到已有歌单”选择。"""
        if user_id is None:
            status = await self.get_login_status()
            if not status.get("logged_in"):
                raise RuntimeError("请先扫码或填写 Cookie 登录网易云音乐")
            user_id = status.get("user_id")
        res = await self.weapi_post(
            "/weapi/user/playlist",
            {"uid": user_id, "offset": 0, "limit": 100, "includeVideo": True},
        )
        if res.get("code") != 200:
            raise RuntimeError(f"获取歌单列表失败: {res.get('message') or res.get('msg') or res.get('code')}")
        playlists: list[dict[str, Any]] = []
        for p in res.get("playlist") or []:
            try:
                playlists.append({
                    "id": int(p.get("id")),
                    "name": p.get("name") or "未命名歌单",
                    "track_count": p.get("trackCount") or 0,
                    "cover": p.get("coverImgUrl") or "",
                    "creator_id": (p.get("creator") or {}).get("userId"),
                    "special_type": p.get("specialType") or 0,
                    "subscribed": bool(p.get("subscribed")),
                })
            except Exception:
                continue
        # 创建的歌单排在前面
        playlists.sort(key=lambda x: (x["creator_id"] != int(user_id) if str(x["creator_id"]).isdigit() and str(user_id).isdigit() else False,))
        return playlists

    async def add_tracks_to_playlist(self, playlist_id: int | str, track_ids: list[int]) -> dict[str, Any]:
        """把曲目添加到已经存在的歌单（保持传入顺序）。"""
        async with self._lock:
            return await self._add_tracks_to_playlist_locked(playlist_id, track_ids)

    async def _add_tracks_to_playlist_locked(
        self, playlist_id: int | str, track_ids: list[int]
    ) -> dict[str, Any]:
        status = await self.get_login_status()
        if not status.get("logged_in"):
            raise RuntimeError("请先扫码或填写 Cookie 登录网易云音乐")
        ids = list(dict.fromkeys(int(tid) for tid in track_ids if tid))
        if not ids:
            raise ValueError("没有可添加的歌曲")
        pid = int(playlist_id)

        existing_ids = await self._playlist_track_ids(pid)
        if existing_ids is not None:
            existing = set(existing_ids)
            new_ids = [tid for tid in ids if tid not in existing]
        else:
            new_ids = list(ids)

        added_count = len(ids) - len(new_ids)
        add_errors: list[str] = []
        response_ok_count = 0
        ordered_ids = list(reversed(new_ids))
        chunk_size = 100
        chunks = [ordered_ids[i:i + chunk_size] for i in range(0, len(ordered_ids), chunk_size)]
        for chunk in chunks:
            try:
                add_res = await self._add_track_chunk(pid, chunk)
            except Exception as exc:
                add_errors.append(f"加歌请求异常: {exc}")
                continue
            code = _response_code(add_res)
            if code == 200:
                response_ok_count += len(chunk)
            else:
                add_errors.append(f"code={code}, message={_response_message(add_res)}")

        if ids:
            try:
                added_count = await self._verify_added_tracks(
                    pid,
                    ids,
                    added_count + response_ok_count,
                    add_errors,
                )
            except Exception:
                added_count = len(ids) - len(new_ids) + response_ok_count
        return {
            "playlist_id": pid,
            "url": f"https://music.163.com/#/playlist?id={pid}",
            "added_count": added_count,
            "requested_count": len(ids),
            "add_error": "；".join(add_errors),
        }


ncm_client = NetEaseClient()
