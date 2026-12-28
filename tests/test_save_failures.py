"""三平台保存链路的确定性回归测试（不依赖真实账号或外网）。

运行方式（在项目根目录）：
    .venv\\Scripts\\python.exe -m unittest tests.test_save_failures -v
    .venv\\Scripts\\python.exe tests\\test_save_failures.py -v

测试通过真实的 FastAPI 路由和 backend 模块逻辑驱动保存流程：
* QQ：用 httpx.MockTransport 替换真实 HTTP transport，驱动真实的 _cgi/_create_playlist/_add_songs/save_tracks。
* 网易云：替换 weapi_post 这一 HTTP 边界，驱动真实的 create_playlist/add_tracks_to_playlist。
* 酷狗：替换 urllib.request.urlopen 这一 HTTP 边界，驱动真实的 _cloud_request/save_tracks。
"""

from __future__ import annotations

import atexit
import contextlib
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# app 导入时会创建 data 目录并加载本地登录态；测试必须与真实用户数据隔离。
_TEMP_DATA = tempfile.mkdtemp(prefix="bilisong-save-regression-")
os.environ["BILISONG_DATA"] = _TEMP_DATA
atexit.register(shutil.rmtree, _TEMP_DATA, ignore_errors=True)

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app as app_module  # noqa: E402
from backend import kugou as kugou_module  # noqa: E402
from backend import qqmusic as qqmusic_module  # noqa: E402
from backend.kugou import kugou_client  # noqa: E402
from backend.netease import ncm_client  # noqa: E402
from backend.qqmusic import qq_client  # noqa: E402


# ---------------------------------------------------------------------------
# 测试数据与传输层替身
# ---------------------------------------------------------------------------


def _qq_cgi_response(code: int = 0, *, msg: str = "", data: dict | None = None) -> dict:
    """构造 QQ 音乐明文 CGI 响应；req_0.code 是业务错误码。"""
    req: dict = {"code": code, "data": data if data is not None else {}}
    if msg:
        req["msg"] = msg
    return {"code": 0, "req_0": req}


QQ_CREATE_OK = _qq_cgi_response(
    0, data={"retCode": 0, "result": {"dirId": "123456", "tid": 7}}
)
QQ_ADD_OK = _qq_cgi_response(0, data={"retCode": 0})


def _qq_tracks(count: int = 1) -> list[dict]:
    return [
        {
            "name": f"QQ歌曲{index}",
            "artists": "测试歌手",
            "track_id": 1000 + index,
            "type": 0,
        }
        for index in range(count)
    ]


@contextlib.contextmanager
def _qq_transport(create_response, add_response):
    """用真实 httpx.AsyncClient + MockTransport 驱动 QQ 客户端。"""
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        req = payload.get("req_0") or {}
        method = req.get("method")
        param = req.get("param") or {}
        requests.append({"module": req.get("module"), "method": method, "param": param})
        if method == "GetPlaylistByUin":
            response = _qq_cgi_response(0, data={"v_playlist": []})
        elif method == "AddPlaylist":
            response = create_response
        elif method == "AddSonglist":
            response = add_response
        else:
            raise AssertionError(f"未预期的 QQ 接口: {method}")
        if callable(response):
            response = response(param)
        if isinstance(response, Exception):
            raise response
        return httpx.Response(200, json=response)

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    fake_httpx = types.SimpleNamespace(AsyncClient=factory)
    with (
        mock.patch.object(qqmusic_module, "httpx", fake_httpx),
        mock.patch.object(
            qq_client,
            "_credential",
            {"musicid": "10001", "musickey": "test-musickey"},
        ),
    ):
        yield requests


def _netease_tracks(count: int = 1) -> list[int]:
    return list(range(1, count + 1))


class _NetEaseTransport:
    """替换网易云 HTTP 加密边界，记录真实业务层发出的请求。"""

    def __init__(self, create_response=None, add_handler=None):
        self.create_response = create_response
        self.add_handler = add_handler
        self.calls: list[tuple[str, dict, dict]] = []
        self.add_calls: list[dict] = []

    async def weapi_post(self, path, data=None, extra_cookies=None):
        payload = dict(data or {})
        self.calls.append((path, payload, dict(extra_cookies or {})))
        if path == "/weapi/w/nuser/account/get":
            return {"code": 200, "profile": {"userId": 42, "nickname": "测试用户"}}
        if path == "/weapi/playlist/create":
            if isinstance(self.create_response, Exception):
                raise self.create_response
            return self.create_response
        if path == "/weapi/playlist/manipulate/tracks":
            index = len(self.add_calls)
            self.add_calls.append(payload)
            if self.add_handler is None:
                return {"code": 200}
            return self.add_handler(payload, index)
        raise AssertionError(f"未预期的网易云接口: {path}")

    async def eapi_post(self, path, data=None):
        payload = dict(data or {})
        self.calls.append((path, payload, {}))
        if path in ("/api/playlist/manipulate/tracks", "/weapi/playlist/manipulate/tracks"):
            index = len(self.add_calls)
            self.add_calls.append(payload)
            if self.add_handler is None:
                return {"code": 200}
            return self.add_handler(payload, index)
        raise AssertionError(f"未预期的网易云 eapi 接口: {path}")


@contextlib.contextmanager
def _netease_transport(create_response, add_handler=None):
    transport = _NetEaseTransport(create_response, add_handler)
    with (
        mock.patch.object(ncm_client, "weapi_post", transport.weapi_post),
        mock.patch.object(ncm_client, "eapi_post", transport.eapi_post),
        mock.patch.object(
            ncm_client,
            "cookies",
            {"MUSIC_U": "test-music-u", "__csrf": "test-csrf"},
        ),
    ):
        yield transport


class _FakeUrlopenResponse:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def _kugou_plain_json(value) -> bytes:
    """返回酷狗云接口的明文 JSON 响应。

    _cloud_request 会先尝试 AES 解密，解密失败才回退明文。把长度控制为
    非 16 字节对齐，确保它稳定走回退分支，避免随机填充导致测试抖动。
    """
    raw = json.dumps(value, ensure_ascii=False).encode("utf-8")
    if len(raw) % 16 == 0:
        raw += b"   "
    return raw


class _KugouTransport:
    """替换 urllib.request.urlopen，模拟酷狗云歌单接口的明文 JSON 响应。"""

    def __init__(self, add_list, add_song):
        self._responses = {
            "/cloudlist.service/v5/add_list": add_list,
            "/cloudlist.service/v6/add_song": add_song,
        }
        self.urls: list[str] = []

    def urlopen(self, req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        self.urls.append(url)
        for path, response in self._responses.items():
            if path in url:
                if isinstance(response, Exception):
                    raise response
                if callable(response):
                    response = response(req)
                return _FakeUrlopenResponse(_kugou_plain_json(response))
        raise AssertionError(f"未预期的酷狗请求地址: {url}")


@contextlib.contextmanager
def _kugou_transport(add_list, add_song):
    transport = _KugouTransport(add_list, add_song)
    fake_urllib = types.SimpleNamespace(
        parse=urllib.parse,
        request=types.SimpleNamespace(
            Request=urllib.request.Request,
            urlopen=transport.urlopen,
        ),
    )
    with (
        mock.patch.object(kugou_module, "urllib", fake_urllib),
        mock.patch.object(
            kugou_client,
            "_state",
            {"token": "test-token", "userid": "10001"},
        ),
    ):
        yield transport


def _kugou_tracks(count: int = 1) -> list[dict]:
    tracks = []
    for index in range(count):
        # 32 位十六进制 hash 会走直写路径，避免触发真实搜索请求。
        digest = f"{index + 1:032x}"
        tracks.append(
            {
                "name": f"酷狗歌曲{index}",
                "artists": "测试歌手",
                "hash": digest,
                "track_id": digest,
                "album_id": "1",
                "mix_song_id": "2",
            }
        )
    return tracks


# ---------------------------------------------------------------------------
# 回归测试
# ---------------------------------------------------------------------------


class SaveFailureRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app_module.app, client=("127.0.0.1", 50000))
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)

    def _post(self, path: str, payload: dict):
        return self.client.post(path, json=payload)

    # ---------- QQ ----------

    def test_qq_create_80081_returns_explicit_failure_without_adding(self):
        """QQ 新建歌单返回 80081 时 API 必须明确失败且不能继续加歌。"""
        payload = {
            "platform": "qq",
            "tracks": _qq_tracks(1),
            "new_playlist_name": "新建歌单",
        }
        with _qq_transport(
            _qq_cgi_response(80081, msg="歌单数量已达上限"),
            QQ_ADD_OK,
        ) as requests:
            response = self._post("/api/qq/save", payload)

        self.assertEqual(response.status_code, 400)
        body = response.json()
        self.assertNotIn("playlist_id", body)
        detail = body["detail"]
        self.assertIn("QQ 音乐新建歌单失败", detail)
        self.assertIn("歌单数量已达上限", detail)
        add_playlist_calls = [item for item in requests if item["method"] == "AddPlaylist"]
        self.assertEqual(len(add_playlist_calls), 6)

    def test_qq_create_80081_error_detail_preserves_platform_code(self):
        """QQ 新建歌单失败的错误详情应保留平台错误码 80081 与消息。"""
        payload = {
            "platform": "qq",
            "tracks": _qq_tracks(1),
            "new_playlist_name": "新建歌单",
        }
        with _qq_transport(
            _qq_cgi_response(80081, msg="歌单数量已达上限"),
            QQ_ADD_OK,
        ):
            response = self._post("/api/qq/save", payload)

        self.assertEqual(response.status_code, 400)
        detail = response.json()["detail"]
        self.assertIn(
            "80081", detail, f"平台错误码被丢弃，实际 detail: {detail!r}"
        )
        self.assertIn("歌单数量已达上限", detail)

    def test_qq_new_playlist_then_add_80092_reports_playlist_and_add_error(self):
        """QQ 新建成功但加歌返回 80092 时应保留歌单并报告 0 首与 add_error。"""
        payload = {
            "platform": "qq",
            "tracks": _qq_tracks(2),
            "new_playlist_name": "新建歌单",
        }
        with _qq_transport(
            QQ_CREATE_OK,
            _qq_cgi_response(80092, msg="操作失败"),
        ) as requests:
            response = self._post("/api/qq/save", payload)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["playlist_id"], "123456")
        self.assertEqual(body["playlist_name"], "新建歌单")
        self.assertEqual(body["added_count"], 0)
        self.assertEqual(body["matched_count"], 2)
        self.assertIn(
            "80092",
            body["add_error"],
            f"80092 平台错误码被吞，实际 add_error: {body['add_error']!r}",
        )
        self.assertEqual(
            body["url"], "https://y.qq.com/n/ryqq/playlist/7"
        )
        add_song_calls = [item for item in requests if item["method"] == "AddSonglist"]
        self.assertEqual(len(add_song_calls), 1)
        self.assertEqual(len(add_song_calls[0]["param"]["v_songInfo"]), 2)

    def test_qq_new_playlist_then_add_platform_error_preserves_playlist_id(self):
        """QQ 新建成功但加歌返回其他平台错误时应保留 playlist_id 并报告 add_error。"""
        payload = {
            "platform": "qq",
            "tracks": _qq_tracks(1),
            "new_playlist_name": "新建歌单",
        }
        with _qq_transport(
            QQ_CREATE_OK,
            _qq_cgi_response(80095, msg="歌单不存在"),
        ):
            response = self._post("/api/qq/save", payload)

        self.assertEqual(
            response.status_code,
            200,
            "新建歌单成功后加歌返回平台错误不应让整个保存请求变成 400，"
            f"实际响应: {response.status_code} {response.text}",
        )
        body = response.json()
        self.assertEqual(body["playlist_id"], "123456")
        self.assertEqual(body["added_count"], 0)
        self.assertEqual(body["matched_count"], 1)
        add_error = body["add_error"]
        self.assertTrue(add_error)
        self.assertIn("80095", add_error)
        self.assertIn("歌单不存在", add_error)

    def test_qq_new_playlist_then_add_network_error_preserves_playlist_id(self):
        """QQ 新建成功但加歌发生网络异常时应保留 playlist_id 并报告 add_error。"""
        payload = {
            "platform": "qq",
            "tracks": _qq_tracks(1),
            "new_playlist_name": "新建歌单",
        }
        with _qq_transport(
            QQ_CREATE_OK,
            httpx.ConnectError("模拟网络中断"),
        ):
            response = self._post("/api/qq/save", payload)

        self.assertEqual(
            response.status_code,
            200,
            "新建歌单成功后加歌网络异常不应让整个保存请求变成 400，"
            f"实际响应: {response.status_code} {response.text}",
        )
        body = response.json()
        self.assertEqual(body["playlist_id"], "123456")
        self.assertEqual(body["added_count"], 0)
        self.assertEqual(body["matched_count"], 1)
        self.assertIn("模拟网络中断", body["add_error"])

    def test_qq_add_retcode_failure_reports_platform_detail_and_zero_added(self):
        """QQ 加歌返回非 0 retCode 时应报告 0 首并保留平台错误详情。"""
        payload = {
            "platform": "qq",
            "tracks": _qq_tracks(1),
            "new_playlist_name": "新建歌单",
        }
        with _qq_transport(
            QQ_CREATE_OK,
            _qq_cgi_response(0, data={"retCode": 1001, "errMsg": "歌单已满"}),
        ):
            response = self._post("/api/qq/save", payload)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["playlist_id"], "123456")
        self.assertEqual(body["added_count"], 0)
        add_error = body["add_error"]
        self.assertTrue(add_error)
        self.assertIn(
            "1001",
            add_error,
            f"平台 retCode/errMsg 被吞，实际 add_error: {add_error!r}",
        )
        self.assertIn("歌单已满", add_error)

    def test_qq_success_adds_each_matched_track_once(self):
        """QQ 保存成功时只调用一次加歌接口且每首歌只提交一次。"""
        payload = {
            "platform": "qq",
            "tracks": _qq_tracks(2),
            "new_playlist_name": "新建歌单",
        }
        with _qq_transport(QQ_CREATE_OK, QQ_ADD_OK) as requests:
            response = self._post("/api/qq/save", payload)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["playlist_id"], "123456")
        self.assertEqual(body["added_count"], 2)
        self.assertEqual(body["matched_count"], 2)
        self.assertIsNone(body["add_error"])
        add_calls = [item for item in requests if item["method"] == "AddSonglist"]
        self.assertEqual(len(add_calls), 1)
        song_ids = [
            entry["songId"] for entry in add_calls[0]["param"]["v_songInfo"]
        ]
        self.assertEqual(song_ids, [1000, 1001])

    # ---------- 网易云 ----------

    def test_netease_success_adds_each_track_once(self):
        """网易云保存成功时每首歌只提交一次且不报告 add_error。"""
        payload = {
            "track_ids": [11, 12],
            "new_playlist_name": "新建歌单",
        }
        with _netease_transport({"code": 200, "id": 98765}, None) as transport:
            response = self._post("/api/netease/save", payload)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["playlist_id"], 98765)
        self.assertEqual(body["added_count"], 2)
        self.assertFalse(body["add_error"])
        self.assertEqual(len(transport.add_calls), 1)
        self.assertEqual(transport.add_calls[0]["op"], "add")
        self.assertEqual(transport.add_calls[0]["pid"], "98765")
        sent_ids = json.loads(transport.add_calls[0]["trackIds"])
        self.assertEqual(sorted(sent_ids), ["11", "12"])

    def test_netease_new_playlist_partial_failure_reports_added_and_add_error(self):
        """网易云新建成功但第二个分片失败时应准确报告部分 added 与 add_error。"""
        payload = {
            "track_ids": _netease_tracks(101),
            "new_playlist_name": "新建歌单",
        }

        def add_handler(data, index):
            ids = json.loads(data["trackIds"])
            if len(ids) == 100:
                return {"code": 200}
            return {"code": 400, "message": "歌曲不存在"}

        with _netease_transport(
            {"code": 200, "id": 98765}, add_handler
        ) as transport:
            response = self._post("/api/netease/save", payload)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["playlist_id"], 98765)
        self.assertEqual(body["added_count"], 100)
        self.assertIn("code=400", body["add_error"])
        self.assertIn("歌曲不存在", body["add_error"])
        self.assertEqual(len(transport.add_calls), 2)
        for call in transport.add_calls:
            self.assertEqual(call["op"], "add")
            self.assertEqual(call["pid"], "98765")
            sent_ids = json.loads(call["trackIds"])
            self.assertEqual(len(sent_ids), len(set(sent_ids)))
        sent_all = [
            track_id
            for call in transport.add_calls
            for track_id in json.loads(call["trackIds"])
        ]
        self.assertEqual(sorted(map(int, sent_all)), _netease_tracks(101))

    def test_netease_new_playlist_add_exception_preserves_playlist_and_added(self):
        """网易云新建成功但加歌抛异常时应保留 playlist_id 与已成功 added_count。"""
        payload = {
            "track_ids": _netease_tracks(101),
            "new_playlist_name": "新建歌单",
        }

        def add_handler(data, index):
            ids = json.loads(data["trackIds"])
            if len(ids) == 100:
                return {"code": 200}
            raise RuntimeError("模拟网络中断")

        with _netease_transport(
            {"code": 200, "id": 98765}, add_handler
        ):
            response = self._post("/api/netease/save", payload)

        self.assertEqual(
            response.status_code,
            200,
            "新建歌单成功后加歌抛异常不应让整个保存请求变成 400，"
            f"实际响应: {response.status_code} {response.text}",
        )
        body = response.json()
        self.assertEqual(body["playlist_id"], 98765)
        self.assertEqual(body["added_count"], 100)
        self.assertIn("模拟网络中断", body["add_error"])

    def test_netease_512_retry_never_sends_duplicate_track_ids(self):
        """网易云加歌遇到 512 重试时，重试请求不得把同一首歌发送两次。"""
        for mode in ("new_playlist", "existing_playlist"):
            with self.subTest(mode=mode):
                payload = {"track_ids": [11, 12]}
                if mode == "new_playlist":
                    payload["new_playlist_name"] = "新建歌单"
                else:
                    payload["playlist_id"] = 555

                responses = iter(
                    [
                        {"code": 512, "message": "操作失败"},
                        {"code": 200},
                    ]
                )

                def add_handler(data, index):
                    return next(responses)

                with _netease_transport(
                    {"code": 200, "id": 98765}, add_handler
                ) as transport:
                    response = self._post("/api/netease/save", payload)

                self.assertEqual(response.status_code, 200)
                body = response.json()
                expected_pid = 98765 if mode == "new_playlist" else 555
                self.assertEqual(body["playlist_id"], expected_pid)
                self.assertEqual(body["added_count"], 2)
                self.assertEqual(len(transport.add_calls), 2)
                first_ids = json.loads(transport.add_calls[0]["trackIds"])
                retry_ids = json.loads(transport.add_calls[1]["trackIds"])
                self.assertEqual(sorted(first_ids), ["11", "12"])
                # 参考实现遇到 512 时会把同一批 ID 重复一次再重试。
                self.assertEqual(retry_ids, first_ids + first_ids)

    def test_netease_existing_playlist_partial_failure_reports_added_and_add_error(self):
        """网易云保存到已有歌单时部分分片失败也应准确报告 added 与 add_error。"""
        payload = {
            "track_ids": _netease_tracks(101),
            "playlist_id": 555,
        }

        def add_handler(data, index):
            ids = json.loads(data["trackIds"])
            if len(ids) == 100:
                return {"code": 200}
            return {"code": 400, "message": "歌曲不存在"}

        with _netease_transport(None, add_handler) as transport:
            response = self._post("/api/netease/save", payload)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["playlist_id"], 555)
        self.assertEqual(body["added_count"], 100)
        self.assertEqual(body["requested_count"], 101)
        self.assertIn("code=400", body["add_error"])
        self.assertIn("歌曲不存在", body["add_error"])
        self.assertEqual(len(transport.add_calls), 2)
        self.assertTrue(all(call["pid"] == "555" for call in transport.add_calls))
        self.assertEqual(
            [path for path, _data, _extra in transport.calls].count(
                "/weapi/playlist/create"
            ),
            0,
        )

    def test_netease_create_failure_returns_400_without_adding(self):
        """网易云新建歌单失败时 API 返回明确失败且不调用加歌接口。"""
        payload = {
            "track_ids": _netease_tracks(2),
            "new_playlist_name": "新建歌单",
        }
        with _netease_transport(
            {"code": 400, "message": "歌单创建失败"}, None
        ) as transport:
            response = self._post("/api/netease/save", payload)

        self.assertEqual(response.status_code, 400)
        self.assertIn("创建歌单失败", response.json()["detail"])
        self.assertEqual(transport.add_calls, [])

    # ---------- 酷狗 ----------

    def test_kugou_new_playlist_then_add_failure_preserves_playlist_id(self):
        """酷狗新建成功但加歌返回失败时应保留 playlist_id 并报告 0 首与 add_error。"""
        payload = {
            "platform": "kugou",
            "tracks": _kugou_tracks(2),
            "new_playlist_name": "新建歌单",
        }
        with _kugou_transport(
            {"status": 1, "data": {"listid": "778899"}},
            {"status": 0, "error_code": 20010, "msg": "歌曲不存在"},
        ) as transport:
            response = self._post("/api/kugou/save", payload)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["playlist_id"], "778899")
        self.assertEqual(body["playlist_name"], "新建歌单")
        self.assertEqual(body["added_count"], 0)
        self.assertEqual(body["matched_count"], 2)
        self.assertIn("歌曲不存在", body["add_error"])
        self.assertEqual(len(transport.urls), 2)
        self.assertIn("/cloudlist.service/v5/add_list", transport.urls[0])
        self.assertIn("/cloudlist.service/v6/add_song", transport.urls[1])

    def test_kugou_add_failure_detail_preserves_platform_error_code(self):
        """酷狗加歌失败时 add_error 应保留平台错误码 20010 与消息。"""
        payload = {
            "platform": "kugou",
            "tracks": _kugou_tracks(1),
            "new_playlist_name": "新建歌单",
        }
        with _kugou_transport(
            {"status": 1, "data": {"listid": "778899"}},
            {"status": 0, "error_code": 20010, "msg": "歌曲不存在"},
        ):
            response = self._post("/api/kugou/save", payload)

        self.assertEqual(response.status_code, 200)
        add_error = response.json()["add_error"]
        self.assertIn(
            "20010",
            add_error,
            f"平台 error_code 被吞，实际 add_error: {add_error!r}",
        )
        self.assertIn("歌曲不存在", add_error)

    def test_kugou_add_non_dict_response_preserves_playlist_id(self):
        """酷狗加歌返回非对象 JSON 时应保留 playlist_id 并报告 add_error。"""
        payload = {
            "platform": "kugou",
            "tracks": _kugou_tracks(1),
            "new_playlist_name": "新建歌单",
        }
        with _kugou_transport(
            {"status": 1, "data": {"listid": "778899"}},
            [],
        ):
            response = self._post("/api/kugou/save", payload)

        self.assertEqual(
            response.status_code,
            200,
            "加歌返回非对象 JSON 时不应让整个保存请求变成 400，"
            f"实际响应: {response.status_code} {response.text}",
        )
        body = response.json()
        self.assertEqual(body["playlist_id"], "778899")
        self.assertEqual(body["added_count"], 0)
        self.assertTrue(body["add_error"])

    def test_kugou_add_network_exception_preserves_playlist_id_and_reports_error(self):
        """酷狗新建成功但加歌网络异常时应保留 playlist_id 并报告 add_error。"""
        payload = {
            "platform": "kugou",
            "tracks": _kugou_tracks(1),
            "new_playlist_name": "新建歌单",
        }
        with _kugou_transport(
            {"status": 1, "data": {"listid": "778899"}},
            OSError("模拟网络中断"),
        ):
            response = self._post("/api/kugou/save", payload)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["playlist_id"], "778899")
        self.assertEqual(body["added_count"], 0)
        self.assertIn("模拟网络中断", body["add_error"])

    def test_kugou_create_failure_returns_400_and_skips_add(self):
        """酷狗新建歌单失败时 API 返回明确失败且不调用加歌接口。"""
        payload = {
            "platform": "kugou",
            "tracks": _kugou_tracks(1),
            "new_playlist_name": "新建歌单",
        }
        with _kugou_transport(
            {"status": 0, "msg": "歌单数量已达上限"},
            {"status": 1},
        ) as transport:
            response = self._post("/api/kugou/save", payload)

        self.assertEqual(response.status_code, 400)
        self.assertIn("歌单数量已达上限", response.json()["detail"])
        self.assertEqual(len(transport.urls), 1)
        self.assertIn("/cloudlist.service/v5/add_list", transport.urls[0])

    def test_kugou_success_adds_each_track_once(self):
        """酷狗保存成功时只调用一次加歌接口并报告全部 added。"""
        payload = {
            "platform": "kugou",
            "tracks": _kugou_tracks(2),
            "new_playlist_name": "新建歌单",
        }
        with _kugou_transport(
            {"status": 1, "data": {"listid": "778899"}},
            {"status": 1},
        ) as transport:
            response = self._post("/api/kugou/save", payload)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["playlist_id"], "778899")
        self.assertEqual(body["added_count"], 2)
        self.assertEqual(body["matched_count"], 2)
        self.assertIsNone(body["add_error"])
        add_song_urls = [
            url for url in transport.urls if "/cloudlist.service/v6/add_song" in url
        ]
        self.assertEqual(len(add_song_urls), 1)
        self.assertEqual(len(transport.urls), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
