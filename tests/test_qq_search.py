"""QQ 音乐搜索链路的确定性回归测试（不依赖真实账号或外网）。

运行方式（在项目根目录）：
    .venv\\Scripts\\python.exe -m unittest tests.test_qq_search -v
    .venv\\Scripts\\python.exe tests\\test_qq_search.py -v
"""
from __future__ import annotations

import json
import sys
import time
import unittest
import asyncio
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from backend import qqmusic as qqmusic_module  # noqa: E402
from backend.qqmusic import QQMusicClient, _search_hit_matches  # noqa: E402

_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _desktop_payload(songs: list[dict]) -> dict:
    return {
        "code": 0,
        "req_0": {
            "code": 0,
            "data": {"body": {"song": {"list": songs}}},
        },
    }


def _song(song_id: int, name: str, artist: str) -> dict:
    return {
        "id": song_id,
        "mid": f"mid{song_id}",
        "type": 0,
        "title": name,
        "name": name,
        "singer": [{"name": artist}],
        "album": {"name": "专辑"},
        "interval": 240,
    }


_SMARTBOX_PAYLOAD = {
    "code": 0,
    "data": {
        "song": {
            "itemlist": [
                {"id": 9001, "mid": "m9001", "name": "爱错", "singer": [{"name": "王力宏"}], "album": "a", "interval": 200},
            ]
        }
    },
}

_JUNK_HOT_LIST = [
    _song(8001, "美丽的神话", "扎西尕尔"),
    _song(8002, "雨蝶", "微醺卡带"),
]


class QQSearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # 搜索缓存是模块级短时缓存，测试之间必须清空，避免相互影响。
        qqmusic_module._SEARCH_CACHE.clear()

    def _make_client(self) -> QQMusicClient:
        with mock.patch.object(QQMusicClient, "_load_credential", return_value=None):
            client = QQMusicClient()
        client._credential = None
        return client

    async def _run(
        self,
        client: QQMusicClient,
        handler,
        query: str,
        limit: int,
        *,
        smartbox_response: httpx.Response | None = None,
    ) -> tuple[list[dict], list[tuple]]:
        calls: list[tuple] = []

        async def wrapped(request: httpx.Request) -> httpx.Response:
            if "smartbox_new" in str(request.url):
                calls.append(("smartbox", dict(request.url.params), request.headers.get("cookie", "")))
                if smartbox_response is not None:
                    return smartbox_response
                return httpx.Response(200, json=_SMARTBOX_PAYLOAD)
            payload = json.loads(request.content)
            calls.append(("musicu", payload, request.headers.get("cookie", "")))
            return await handler(payload)

        transport = httpx.MockTransport(wrapped)

        def factory(*args, **kwargs):
            kwargs.pop("trust_env", None)
            return _REAL_ASYNC_CLIENT(transport=transport, timeout=kwargs.get("timeout", 8))

        with mock.patch.object(qqmusic_module.httpx, "AsyncClient", side_effect=factory):
            results = await client.search_song(query, limit=limit)
        return results, calls

    async def test_relevance_helper_avoids_short_latin_false_positive(self):
        self.assertTrue(_search_hit_matches("AI", {"name": "AI", "artists": "薛之谦"}))
        self.assertTrue(_search_hit_matches("AI 薛之谦", {"name": "AI", "artists": "薛之谦"}))
        self.assertTrue(_search_hit_matches("小尖尖", {"name": "小尖尖", "artists": "韩红 / 薛之谦"}))
        self.assertFalse(_search_hit_matches("AI", {"name": "Rain", "artists": "Aimer"}))
        self.assertFalse(_search_hit_matches("AI", {"name": "美丽的神话", "artists": "扎西尕尔"}))

    async def test_anonymous_ai_falls_back_to_suffix_query(self):
        client = self._make_client()

        async def handler(payload: dict) -> httpx.Response:
            query = payload["req_0"]["param"]["query"]
            if query == "AI":
                return httpx.Response(200, json=_desktop_payload(_JUNK_HOT_LIST))
            if query == "AI 歌曲":
                return httpx.Response(
                    200,
                    json=_desktop_payload([_song(1, "AI", "薛之谦"), _song(2, "AI", "黄子韬")]),
                )
            return httpx.Response(200, json=_desktop_payload([]))

        results, calls = await self._run(client, handler, "AI", 20)

        self.assertEqual([(r["name"], r["artists"]) for r in results[:2]], [("AI", "薛之谦"), ("AI", "黄子韬")])
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        # 纯 2 字母词直接走后缀查询，避免先拿到 4 条拼音联想再补搜。
        self.assertEqual([c[1]["req_0"]["param"]["query"] for c in musicu_calls], ["AI 歌曲"])
        for _, payload, cookie in musicu_calls:
            # 匿名 comm 必须严格只有 ct/cv/uin 三个字段，且不能带登录 cookie。
            self.assertEqual(payload["comm"], {"ct": "19", "cv": "1859", "uin": "0"})
            self.assertNotIn("qqmusic_key", cookie)
            self.assertNotIn("qm_keyst", cookie)
            self.assertEqual(
                payload["req_0"]["param"],
                {"grp": 1, "num_per_page": 20, "page_num": 1, "query": payload["req_0"]["param"]["query"], "search_type": 0},
            )

    async def test_anonymous_normal_query_stops_after_relevant_result(self):
        client = self._make_client()

        async def handler(payload: dict) -> httpx.Response:
            query = payload["req_0"]["param"]["query"]
            if query == "小尖尖":
                return httpx.Response(
                    200,
                    json=_desktop_payload([_song(1, "小尖尖", "韩红 / 薛之谦"), _song(2, "小尖尖", "翻唱")]),
                )
            return httpx.Response(200, json=_desktop_payload([]))

        results, calls = await self._run(client, handler, "小尖尖", 20)

        self.assertEqual(results[0]["artists"], "韩红 / 薛之谦")
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        self.assertEqual([c[1]["req_0"]["param"]["query"] for c in musicu_calls], ["小尖尖"])

    async def test_logged_in_uses_desktop_comm_and_falls_back_when_empty(self):
        client = self._make_client()
        client._credential = {"musicid": "12345", "str_musicid": "12345", "musickey": "testkey"}

        async def handler(payload: dict) -> httpx.Response:
            comm = payload["comm"]
            query = payload["req_0"]["param"]["query"]
            if comm.get("ct") == "24":
                # 模拟登录态桌面搜索返回空。
                return httpx.Response(200, json=_desktop_payload([]))
            if query == "小尖尖":
                return httpx.Response(200, json=_desktop_payload([_song(5, "小尖尖", "韩红 / 薛之谦")]))
            return httpx.Response(200, json=_desktop_payload([]))

        results, calls = await self._run(client, handler, "小尖尖", 20)

        self.assertEqual(results[0]["name"], "小尖尖")
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        self.assertEqual(len(musicu_calls), 2)
        first_comm = musicu_calls[0][1]["comm"]
        self.assertEqual(first_comm["uin"], "12345")
        self.assertEqual(first_comm["ct"], "24")
        self.assertEqual(musicu_calls[0][2].count("qm_keyst=testkey"), 1)
        self.assertEqual(musicu_calls[1][1]["comm"], {"ct": "19", "cv": "1859", "uin": "0"})
        self.assertEqual(musicu_calls[1][2], "")

    async def test_logged_in_relevant_result_skips_anonymous_fallback(self):
        client = self._make_client()
        client._credential = {"musicid": "12345", "str_musicid": "12345", "musickey": "testkey"}

        async def handler(payload: dict) -> httpx.Response:
            return httpx.Response(200, json=_desktop_payload([_song(6, "天外来物", "薛之谦")]))

        results, calls = await self._run(client, handler, "天外来物", 20)

        self.assertEqual(results[0]["name"], "天外来物")
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        self.assertEqual(len(musicu_calls), 1)
        self.assertEqual(musicu_calls[0][1]["comm"]["uin"], "12345")

    async def test_logged_in_irrelevant_primary_uses_credential_suffix(self):
        client = self._make_client()
        client._credential = {"musicid": "12345", "str_musicid": "12345", "musickey": "testkey"}

        async def handler(payload: dict) -> httpx.Response:
            query = payload["req_0"]["param"]["query"]
            if payload["comm"].get("ct") == "24" and query == "渡 The Crossing":
                return httpx.Response(200, json=_desktop_payload(_JUNK_HOT_LIST))
            if payload["comm"].get("ct") == "24" and query == "渡 The Crossing 歌曲":
                return httpx.Response(200, json=_desktop_payload([_song(1, "渡 The Crossing", "薛之谦")]))
            return httpx.Response(200, json=_desktop_payload([]))

        results, calls = await self._run(client, handler, "渡 The Crossing", 20)

        self.assertEqual([(r["name"], r["artists"]) for r in results[:1]], [("渡 The Crossing", "薛之谦")])
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        self.assertEqual(
            [c[1]["req_0"]["param"]["query"] for c in musicu_calls],
            ["渡 The Crossing", "渡 The Crossing 歌曲"],
        )
        for _, payload, cookie in musicu_calls:
            self.assertEqual(payload["comm"]["ct"], "24")
            self.assertEqual(payload["comm"]["uin"], "12345")
            self.assertIn("qm_keyst=testkey", cookie)

    async def test_logged_in_suffix_falls_back_to_anonymous(self):
        client = self._make_client()
        client._credential = {"musicid": "12345", "str_musicid": "12345", "musickey": "testkey"}

        async def handler(payload: dict) -> httpx.Response:
            comm = payload["comm"]
            query = payload["req_0"]["param"]["query"]
            if comm.get("ct") == "24":
                # 登录态桌面搜索全部返回空（模拟凭据失配）。
                return httpx.Response(200, json=_desktop_payload([]))
            if query == "AI":
                return httpx.Response(200, json=_desktop_payload(_JUNK_HOT_LIST))
            if query == "AI 歌曲":
                return httpx.Response(200, json=_desktop_payload([_song(1, "AI", "薛之谦")]))
            return httpx.Response(200, json=_desktop_payload([]))

        results, calls = await self._run(client, handler, "AI", 20)

        self.assertEqual(results[0]["artists"], "薛之谦")
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        self.assertEqual(
            [(c[1]["comm"].get("ct"), c[1]["req_0"]["param"]["query"]) for c in musicu_calls],
            [("24", "AI 歌曲"), ("19", "AI 歌曲")],
        )
        self.assertEqual(musicu_calls[-1][1]["comm"], {"ct": "19", "cv": "1859", "uin": "0"})
        self.assertEqual(musicu_calls[-1][2], "")

    async def test_retries_suffix_once_on_rate_limit(self):
        client = self._make_client()
        suffix_attempts = {"count": 0, "rounds": 0}

        async def handler(payload: dict) -> httpx.Response:
            suffix_attempts["count"] += 1
            if suffix_attempts["count"] <= len(qqmusic_module.SEARCH_MUSICU_URLS):
                # 第一轮：所有匿名兜底域名都返回 2001。
                return httpx.Response(200, json={"code": 0, "req_0": {"code": 2001, "data": {}}})
            return httpx.Response(200, json=_desktop_payload([_song(1, "AI", "薛之谦")]))

        with mock.patch("backend.qqmusic.asyncio.sleep", new=mock.AsyncMock()) as sleep:
            results, calls = await self._run(client, handler, "AI", 20)

        self.assertEqual(results[0]["artists"], "薛之谦")
        self.assertEqual(suffix_attempts["count"], len(qqmusic_module.SEARCH_MUSICU_URLS) + 1)
        self.assertEqual(sleep.await_count, 1)

    async def test_anonymous_host_fallback_on_rate_limit(self):
        client = self._make_client()
        attempts = {"count": 0}

        async def handler(payload: dict) -> httpx.Response:
            attempts["count"] += 1
            if attempts["count"] == 1:
                return httpx.Response(200, json={"code": 0, "req_0": {"code": 2001, "data": {}}})
            return httpx.Response(200, json=_desktop_payload([_song(1, "小尖尖", "薛之谦")]))

        results, calls = await self._run(client, handler, "小尖尖", 20)

        self.assertEqual(results[0]["name"], "小尖尖")
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        self.assertEqual(len(musicu_calls), 2)

    async def test_repeated_query_uses_short_lived_cache(self):
        client = self._make_client()
        attempts = {"count": 0}

        async def handler(payload: dict) -> httpx.Response:
            attempts["count"] += 1
            return httpx.Response(200, json=_desktop_payload([_song(1, "AI", "薛之谦")]))

        first, _ = await self._run(client, handler, "AI", 20)
        second, calls = await self._run(client, handler, "AI", 20)

        self.assertEqual([r["name"] for r in first][:1], ["AI"])
        self.assertEqual([r["name"] for r in second], [r["name"] for r in first])
        self.assertEqual([c for c in calls if c[0] == "musicu"], [])
        self.assertEqual(attempts["count"], 1)

    async def test_all_failed_raises_last_error(self):
        client = self._make_client()

        async def handler(payload: dict) -> httpx.Response:
            return httpx.Response(500, text="boom")

        with self.assertRaises(qqmusic_module.QQMusicError):
            await self._run(client, handler, "AI", 20, smartbox_response=httpx.Response(500, text="boom"))

    async def test_rate_limited_desktop_does_not_return_pinyin_smartbox_noise(self):
        """桌面搜索被 2001 风控时，smartbox 的拼音噪声不能冒充命中掩盖错误。"""
        client = self._make_client()

        async def handler(payload: dict) -> httpx.Response:
            return httpx.Response(
                200, json={"code": 0, "req_0": {"code": 2001, "msg": "操作过于频繁", "data": {}}}
            )

        with self.assertRaises(qqmusic_module.QQMusicError) as ctx:
            await self._run(client, handler, "AI", 20)
        self.assertIn("2001", str(ctx.exception))

    async def test_rate_limited_desktop_keeps_relevant_smartbox_hit(self):
        client = self._make_client()

        async def handler(payload: dict) -> httpx.Response:
            return httpx.Response(
                200, json={"code": 0, "req_0": {"code": 2001, "msg": "操作过于频繁", "data": {}}}
            )

        relevant = {
            "code": 0,
            "data": {
                "song": {
                    "itemlist": [
                        {"id": 9002, "mid": "m9002", "name": "小尖尖", "singer": [{"name": "韩红 / 薛之谦"}], "album": "a", "interval": 200},
                    ]
                }
            },
        }
        results, _ = await self._run(
            client, handler, "小尖尖", 20, smartbox_response=httpx.Response(200, json=relevant)
        )
        self.assertEqual([(r["name"], r["artists"]) for r in results], [("小尖尖", "韩红 / 薛之谦")])

    async def test_relevant_smartbox_hit_returns_fast_when_desktop_hangs(self):
        """手机网络下 musicu 卡住时，smartbox 已命中的结果不能被拖到整体超时。"""
        client = self._make_client()

        async def handler(payload: dict) -> httpx.Response:
            await asyncio.sleep(10)
            return httpx.Response(200, json=_desktop_payload([]))

        smartbox_hit = httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "song": {
                        "itemlist": [
                            {
                                "id": 9003,
                                "mid": "m9003",
                                "name": "大人中",
                                "singer": [{"name": "卢广仲"}],
                                "album": "a",
                                "interval": 200,
                            },
                        ]
                    }
                },
            },
        )
        started = time.monotonic()
        results, calls = await self._run(
            client, handler, "大人中 卢广仲", 20, smartbox_response=smartbox_hit
        )
        elapsed = time.monotonic() - started

        self.assertEqual([(r["name"], r["artists"]) for r in results], [("大人中", "卢广仲")])
        self.assertLess(elapsed, 4.0)

    async def test_logged_in_relevant_smartbox_hit_returns_fast_when_desktop_hangs(self):
        client = self._make_client()
        client._credential = {"musicid": "12345", "str_musicid": "12345", "musickey": "testkey"}

        async def handler(payload: dict) -> httpx.Response:
            await asyncio.sleep(10)
            return httpx.Response(200, json=_desktop_payload([]))

        relevant = {
            "code": 0,
            "data": {
                "song": {
                    "itemlist": [
                        {"id": 9004, "mid": "m9004", "name": "我爱你", "singer": [{"name": "卢广仲"}], "album": "a", "interval": 200},
                    ]
                }
            },
        }
        started = time.monotonic()
        results, _ = await self._run(
            client,
            handler,
            "我爱你 卢广仲",
            20,
            smartbox_response=httpx.Response(200, json=relevant),
        )
        elapsed = time.monotonic() - started

        self.assertEqual([(r["name"], r["artists"]) for r in results], [("我爱你", "卢广仲")])
        self.assertLess(elapsed, 4.0)


if __name__ == "__main__":
    unittest.main()
