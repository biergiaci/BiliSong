"""QQ 音乐搜索链路的确定性回归测试（不依赖真实账号或外网）。

运行方式（在项目根目录）：
    .venv\\Scripts\\python.exe -m unittest tests.test_qq_search -v
    .venv\\Scripts\\python.exe tests\\test_qq_search.py -v
"""
from __future__ import annotations

import json
import sys
import tempfile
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
from backend.qqmusic import (  # noqa: E402
    QQMusicClient,
    QQMusicError,
    _credential_expired,
    _credential_expires_at,
    _search_hit_matches,
)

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


def _smartbox_song(song_id: int, name: str, artist: str) -> dict:
    return {
        "id": song_id,
        "mid": f"m{song_id}",
        "name": name,
        "singer": artist,
        "album": "a",
        "interval": 200,
    }


def _smartbox_payload(songs: list[dict]) -> dict:
    return {"code": 0, "data": {"song": {"itemlist": songs}}}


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
        smartbox_handler=None,
    ) -> tuple[list[dict], list[tuple]]:
        calls: list[tuple] = []

        async def wrapped(request: httpx.Request) -> httpx.Response:
            if "smartbox_new" in str(request.url):
                calls.append(("smartbox", dict(request.url.params), request.headers.get("cookie", "")))
                if smartbox_handler is not None:
                    return await smartbox_handler(str(request.url.params.get("key") or ""))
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

    async def test_logged_in_prefers_anonymous_and_skips_login(self):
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
        # 登录态桌面搜索实测恒为空，不能先浪费一次请求；匿名命中后直接返回。
        self.assertEqual(len(musicu_calls), 1)
        self.assertEqual(musicu_calls[0][1]["comm"], {"ct": "19", "cv": "1859", "uin": "0"})
        self.assertEqual(musicu_calls[0][1]["req_0"]["param"]["query"], "小尖尖")
        self.assertEqual(musicu_calls[0][2], "")

    async def test_logged_in_falls_back_to_login_when_anonymous_empty(self):
        client = self._make_client()
        client._credential = {"musicid": "12345", "str_musicid": "12345", "musickey": "testkey"}

        async def handler(payload: dict) -> httpx.Response:
            query = payload["req_0"]["param"]["query"]
            if payload["comm"].get("ct") == "24" and query == "小尖尖":
                return httpx.Response(200, json=_desktop_payload([_song(6, "小尖尖", "韩红 / 薛之谦")]))
            return httpx.Response(200, json=_desktop_payload([]))

        results, calls = await self._run(client, handler, "小尖尖", 20)

        self.assertEqual(results[0]["name"], "小尖尖")
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        self.assertEqual(len(musicu_calls), 2)
        self.assertEqual(musicu_calls[0][1]["comm"], {"ct": "19", "cv": "1859", "uin": "0"})
        self.assertEqual(musicu_calls[0][2], "")
        self.assertEqual(musicu_calls[1][1]["comm"]["ct"], "24")
        self.assertEqual(musicu_calls[1][1]["comm"]["uin"], "12345")
        self.assertEqual(musicu_calls[1][2].count("qm_keyst=testkey"), 1)
        self.assertEqual(
            [c[1]["req_0"]["param"]["query"] for c in musicu_calls],
            ["小尖尖", "小尖尖"],
        )
        diag = client.last_search_diagnostics
        self.assertEqual(diag["source"], "desktop")
        self.assertTrue(diag["login_fallback_attempted"])
        self.assertTrue(diag["login_used"])
        self.assertFalse(diag["login_empty"])
        self.assertEqual(diag["degraded"], [])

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
            [
                (c[1]["comm"]["ct"], c[1]["req_0"]["param"]["query"])
                for c in musicu_calls
            ],
            [
                ("19", "渡 The Crossing"),
                ("24", "渡 The Crossing"),
                ("19", "渡 The Crossing 歌曲"),
                ("24", "渡 The Crossing 歌曲"),
            ],
        )
        for _, payload, cookie in musicu_calls:
            if payload["comm"]["ct"] == "24":
                self.assertEqual(payload["comm"]["uin"], "12345")
                self.assertIn("qm_keyst=testkey", cookie)
            else:
                self.assertEqual(payload["comm"], {"ct": "19", "cv": "1859", "uin": "0"})
                self.assertEqual(cookie, "")

    async def test_logged_in_anonymous_rate_limit_falls_back_to_login(self):
        client = self._make_client()
        client._credential = {"musicid": "12345", "str_musicid": "12345", "musickey": "testkey"}

        async def handler(payload: dict) -> httpx.Response:
            comm = payload["comm"]
            query = payload["req_0"]["param"]["query"]
            if comm.get("ct") == "19":
                return httpx.Response(200, json={"code": 0, "req_0": {"code": 2001, "data": {}}})
            if comm.get("ct") == "24" and query == "AI 歌曲":
                return httpx.Response(200, json=_desktop_payload([_song(7, "AI", "薛之谦")]))
            return httpx.Response(200, json=_desktop_payload([]))

        with mock.patch("backend.qqmusic.asyncio.sleep", new=mock.AsyncMock()) as sleep:
            results, calls = await self._run(client, handler, "AI", 20)

        self.assertEqual(results[0]["artists"], "薛之谦")
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        self.assertEqual(
            len(musicu_calls),
            len(qqmusic_module.SEARCH_MUSICU_URLS) * 2 + 1,
        )
        self.assertEqual(
            {c[1]["req_0"]["param"]["query"] for c in musicu_calls},
            {"AI 歌曲"},
        )
        self.assertTrue(all(c[1]["comm"].get("ct") == "19" for c in musicu_calls[:-1]))
        self.assertEqual(musicu_calls[-1][1]["comm"]["ct"], "24")
        self.assertEqual(musicu_calls[-1][1]["comm"]["uin"], "12345")
        self.assertEqual(musicu_calls[-1][2].count("qm_keyst=testkey"), 1)
        self.assertEqual(sleep.await_count, 1)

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
        results, calls = await self._run(
            client, handler, "小尖尖", 20, smartbox_response=httpx.Response(200, json=relevant)
        )
        self.assertEqual([(r["name"], r["artists"]) for r in results], [("小尖尖", "韩红 / 薛之谦")])
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        # smartbox 已命中时只补一次桌面查询，2001 不做 0.6s 重试，避免继续扩大限流。
        self.assertEqual(len(musicu_calls), len(qqmusic_module.SEARCH_MUSICU_URLS))
        self.assertTrue(
            all(c[1]["req_0"]["param"]["query"] == "小尖尖" for c in musicu_calls)
        )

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

    async def test_relevance_helper_splits_slash_and_dash_artists(self):
        self.assertTrue(
            _search_hit_matches(
                "小尖尖 - 韩红/薛之谦",
                {"name": "小尖尖", "artists": "韩红 / 薛之谦"},
            )
        )
        self.assertTrue(
            _search_hit_matches(
                "不是我不明白 - 梁静茹/卢广仲",
                {"name": "不是我不明白", "artists": "梁静茹 / 卢广仲"},
            )
        )
        self.assertFalse(
            _search_hit_matches(
                "小尖尖 - 韩红/薛之谦",
                {"name": "小尖尖", "artists": "韩红"},
            )
        )
        self.assertFalse(
            _search_hit_matches(
                "小尖尖 - 韩红/薛之谦",
                {"name": "小尖尖", "artists": "薛之谦"},
            )
        )

    async def test_smartbox_exact_then_pure_title_expansion_keeps_exact_first(self):
        client = self._make_client()
        exact_query = "刻在我心底的名字 卢广仲"
        title = "刻在我心底的名字"

        async def smartbox_handler(key: str) -> httpx.Response:
            if key == exact_query:
                return httpx.Response(
                    200,
                    json=_smartbox_payload([_smartbox_song(100, title, "卢广仲")]),
                )
            if key == title:
                return httpx.Response(
                    200,
                    json=_smartbox_payload([
                        _smartbox_song(100, title, "卢广仲"),
                        _smartbox_song(101, title, "五月天"),
                        _smartbox_song(102, title, "蘇光光"),
                        _smartbox_song(103, title, "蔡依林/田馥甄"),
                    ]),
                )
            return httpx.Response(200, json=_smartbox_payload([]))

        async def handler(payload: dict) -> httpx.Response:
            return httpx.Response(200, json=_desktop_payload([]))

        results, calls = await self._run(
            client,
            handler,
            exact_query,
            5,
            smartbox_handler=smartbox_handler,
        )

        self.assertEqual(
            [(r["id"], r["artists"]) for r in results],
            [
                (100, "卢广仲"),
                (101, "五月天"),
                (102, "蘇光光"),
                (103, "蔡依林 / 田馥甄"),
            ],
        )
        smartbox_calls = [c[1]["key"] for c in calls if c[0] == "smartbox"]
        self.assertEqual(smartbox_calls, [exact_query, title])

    async def test_separator_heuristic_recovers_pure_title_when_smartbox_misses(self):
        client = self._make_client()
        exact_query = "小尖尖 - 韩红/薛之谦"
        title = "小尖尖"

        async def smartbox_handler(key: str) -> httpx.Response:
            if key == exact_query:
                # 模拟原查询被歌手后缀带偏，返回无关热词；纯歌名仍可拿到 4 条。
                return httpx.Response(
                    200,
                    json=_smartbox_payload([_smartbox_song(9001, "爱错", "王力宏")]),
                )
            if key == title:
                return httpx.Response(
                    200,
                    json=_smartbox_payload([
                        _smartbox_song(200, title, "韩红/薛之谦"),
                        _smartbox_song(201, title, "贺子轩"),
                        _smartbox_song(202, title, "翻唱甲"),
                        _smartbox_song(203, title, "翻唱乙"),
                    ]),
                )
            return httpx.Response(200, json=_smartbox_payload([]))

        async def handler(payload: dict) -> httpx.Response:
            return httpx.Response(200, json=_desktop_payload([]))

        results, calls = await self._run(
            client,
            handler,
            exact_query,
            5,
            smartbox_handler=smartbox_handler,
        )

        self.assertEqual(
            [(r["id"], r["artists"]) for r in results],
            [
                (200, "韩红 / 薛之谦"),
                (201, "贺子轩"),
                (202, "翻唱甲"),
                (203, "翻唱乙"),
            ],
        )
        smartbox_calls = [c[1]["key"] for c in calls if c[0] == "smartbox"]
        self.assertEqual(smartbox_calls, [exact_query, title])

    async def test_smartbox_hit_waits_for_slow_desktop_and_keeps_twenty_candidates(self):
        client = self._make_client()
        title = "小尖尖"

        async def smartbox_handler(key: str) -> httpx.Response:
            if key == title:
                return httpx.Response(
                    200,
                    json=_smartbox_payload([
                        _smartbox_song(9001, title, "韩红/薛之谦"),
                        _smartbox_song(9002, title, "贺子轩"),
                        _smartbox_song(9003, title, "翻唱A"),
                        _smartbox_song(9004, title, "翻唱B"),
                    ]),
                )
            return httpx.Response(200, json=_smartbox_payload([]))

        async def handler(payload: dict) -> httpx.Response:
            # 旧实现只等 1.5 秒会取消并只留下 4 条 smartbox 候选；新实现等 2.5 秒。
            await asyncio.sleep(1.8)
            songs = [_song(i, title, f"翻唱{i}") for i in range(1, 21)]
            return httpx.Response(200, json=_desktop_payload(songs))

        started = time.monotonic()
        results, calls = await self._run(
            client,
            handler,
            title,
            20,
            smartbox_handler=smartbox_handler,
        )
        elapsed = time.monotonic() - started

        self.assertEqual(len(results), 20)
        self.assertEqual([r["id"] for r in results[:4]], [9001, 9002, 9003, 9004])
        self.assertEqual([r["id"] for r in results[4:]], list(range(1, 17)))
        self.assertEqual(results[0]["artists"], "韩红 / 薛之谦")
        self.assertLess(elapsed, 4.0)

    async def test_smartbox_hit_desktop_uses_title_only_and_returns_twenty(self):
        client = self._make_client()
        exact_query = "小尖尖 - 韩红/薛之谦"
        title = "小尖尖"

        async def smartbox_handler(key: str) -> httpx.Response:
            if key == exact_query:
                return httpx.Response(
                    200,
                    json=_smartbox_payload([_smartbox_song(9002, title, "韩红/薛之谦")]),
                )
            if key == title:
                return httpx.Response(
                    200,
                    json=_smartbox_payload([
                        _smartbox_song(9002, title, "韩红/薛之谦"),
                        _smartbox_song(101, title, "贺子轩"),
                        _smartbox_song(102, title, "翻唱甲"),
                        _smartbox_song(103, title, "翻唱乙"),
                    ]),
                )
            return httpx.Response(200, json=_smartbox_payload([]))

        async def handler(payload: dict) -> httpx.Response:
            query = payload["req_0"]["param"]["query"]
            if query == title:
                songs = [_song(9002, title, "韩红 / 薛之谦")] + [
                    _song(i, title, f"翻唱{i}") for i in range(1, 20)
                ]
                return httpx.Response(200, json=_desktop_payload(songs))
            return httpx.Response(200, json=_desktop_payload([]))

        results, calls = await self._run(
            client,
            handler,
            exact_query,
            20,
            smartbox_handler=smartbox_handler,
        )

        self.assertEqual(len(results), 20)
        self.assertEqual(len({r["id"] for r in results}), 20)
        self.assertEqual(results[0]["id"], 9002)
        self.assertEqual(results[0]["artists"], "韩红 / 薛之谦")
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        self.assertEqual(
            [c[1]["req_0"]["param"]["query"] for c in musicu_calls],
            [title],
        )
        diag = client.last_search_diagnostics
        self.assertEqual(diag["source"], "smartbox+desktop")
        self.assertEqual(diag["desktop_count"], 20)
        self.assertEqual(diag["degraded"], [])

    async def test_desktop_falls_back_to_title_query_when_smartbox_empty(self):
        client = self._make_client()
        exact_query = "小尖尖 - 韩红/薛之谦"
        title = "小尖尖"

        async def smartbox_handler(key: str) -> httpx.Response:
            return httpx.Response(200, json=_smartbox_payload([]))

        async def handler(payload: dict) -> httpx.Response:
            query = payload["req_0"]["param"]["query"]
            if query == title:
                songs = [_song(9002, title, "韩红 / 薛之谦")] + [
                    _song(i, title, f"翻唱{i}") for i in range(1, 20)
                ]
                return httpx.Response(200, json=_desktop_payload(songs))
            return httpx.Response(200, json=_desktop_payload([]))

        results, calls = await self._run(
            client,
            handler,
            exact_query,
            20,
            smartbox_handler=smartbox_handler,
        )

        self.assertEqual(len(results), 20)
        self.assertEqual(results[0]["id"], 9002)
        self.assertEqual(results[0]["artists"], "韩红 / 薛之谦")
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        self.assertEqual(
            [c[1]["req_0"]["param"]["query"] for c in musicu_calls],
            [exact_query, title],
        )

    async def test_desktop_pagination_returns_more_than_twenty(self):
        client = self._make_client()
        all_songs = [_song(i, f"长列表 {i}", "歌手") for i in range(1, 101)]

        async def handler(payload: dict) -> httpx.Response:
            param = payload["req_0"]["param"]
            page = int(param["page_num"])
            num = int(param["num_per_page"])
            start = (page - 1) * num
            return httpx.Response(
                200,
                json=_desktop_payload(all_songs[start : start + num]),
            )

        results, calls = await self._run(client, handler, "长列表", 60)

        self.assertEqual(len(results), 60)
        self.assertEqual(results[0]["name"], "长列表 1")
        self.assertEqual(results[-1]["name"], "长列表 60")
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        self.assertEqual(
            [
                (
                    c[1]["req_0"]["param"]["num_per_page"],
                    c[1]["req_0"]["param"]["page_num"],
                )
                for c in musicu_calls
            ],
            [(50, 1), (50, 2)],
        )
        for _, payload, cookie in musicu_calls:
            self.assertEqual(payload["comm"], {"ct": "19", "cv": "1859", "uin": "0"})
            self.assertEqual(cookie, "")

    async def test_cache_key_separates_pool_and_reuses_smaller_limit(self):
        client = self._make_client()
        attempts = {"count": 0}
        all_songs = [_song(i, f"长列表 {i}", "歌手") for i in range(1, 101)]

        async def handler(payload: dict) -> httpx.Response:
            attempts["count"] += 1
            param = payload["req_0"]["param"]
            page = int(param["page_num"])
            num = int(param["num_per_page"])
            start = (page - 1) * num
            return httpx.Response(
                200,
                json=_desktop_payload(all_songs[start : start + num]),
            )

        first, _ = await self._run(client, handler, "长列表", 20)
        second, second_calls = await self._run(client, handler, "长列表", 5)
        third, _ = await self._run(client, handler, "长列表", 60)

        self.assertEqual(len(first), 20)
        self.assertEqual(len(second), 5)
        self.assertEqual(len(third), 60)
        self.assertEqual([c for c in second_calls if c[0] == "musicu"], [])
        self.assertEqual(attempts["count"], 3)

    async def test_smartbox_only_result_is_not_cached_so_desktop_can_recover(self):
        client = self._make_client()
        title = "小尖尖"
        stage = {"recovered": False}

        async def smartbox_handler(key: str) -> httpx.Response:
            if key == title:
                return httpx.Response(
                    200,
                    json=_smartbox_payload([_smartbox_song(9002, title, "韩红/薛之谦")]),
                )
            return httpx.Response(200, json=_smartbox_payload([]))

        async def handler(payload: dict) -> httpx.Response:
            if not stage["recovered"]:
                return httpx.Response(200, json=_desktop_payload([]))
            songs = [_song(9002, title, "韩红 / 薛之谦")] + [
                _song(i, title, f"翻唱{i}") for i in range(1, 20)
            ]
            return httpx.Response(200, json=_desktop_payload(songs))

        first, _ = await self._run(
            client,
            handler,
            title,
            20,
            smartbox_handler=smartbox_handler,
        )
        self.assertEqual([r["id"] for r in first], [9002])

        stage["recovered"] = True
        second, second_calls = await self._run(
            client,
            handler,
            title,
            20,
            smartbox_handler=smartbox_handler,
        )

        self.assertEqual(len(second), 20)
        self.assertEqual(second[0]["id"], 9002)
        self.assertTrue([c for c in second_calls if c[0] == "musicu"])

    async def test_rate_limited_desktop_stops_followup_title_and_suffix_queries(self):
        client = self._make_client()
        query = "小尖尖 - 韩红/薛之谦"
        desktop_queries: list[str] = []

        async def smartbox_handler(key: str) -> httpx.Response:
            return httpx.Response(200, json=_smartbox_payload([]))

        async def handler(payload: dict) -> httpx.Response:
            desktop_queries.append(payload["req_0"]["param"]["query"])
            return httpx.Response(
                200,
                json={"code": 0, "req_0": {"code": 2001, "msg": "操作过于频繁", "data": {}}},
            )

        with mock.patch.object(
            qqmusic_module.asyncio, "sleep", new=mock.AsyncMock()
        ) as sleep_mock:
            with self.assertRaises(RuntimeError) as ctx:
                await self._run(
                    client,
                    handler,
                    query,
                    20,
                    smartbox_handler=smartbox_handler,
                )

        self.assertIn("2001", str(ctx.exception))
        self.assertEqual(sleep_mock.await_count, 1)
        # 匿名 2001 是 IP 级限流：主查询重试一轮仍失败后不再尝试标题/后缀。
        self.assertEqual(
            len(desktop_queries), 2 * len(qqmusic_module.SEARCH_MUSICU_URLS)
        )
        self.assertEqual(set(desktop_queries), {query})

    def test_credential_expiry_helper_handles_seconds_milliseconds_and_boundary(self):
        base = 1_700_000_000
        seconds = {"musickeyCreateTime": base, "keyExpiresIn": 3600}
        millis = {"musickeyCreateTime": base * 1000, "keyExpiresIn": 3_600_000}
        strings = {"musickeyCreateTime": str(base), "keyExpiresIn": "3600"}

        self.assertEqual(_credential_expires_at(seconds), base + 3600)
        self.assertEqual(_credential_expires_at(millis), base + 3600)
        self.assertEqual(_credential_expires_at(strings), base + 3600)
        self.assertFalse(_credential_expired(seconds, now=base + 3599.999))
        self.assertTrue(_credential_expired(seconds, now=base + 3600))
        self.assertTrue(_credential_expired(millis, now=base + 3600))
        # 旧扫码结果可能没有有效期字段，保持可用兼容性。
        self.assertIsNone(
            _credential_expires_at({"musicid": "1", "musickey": "legacy"})
        )
        self.assertFalse(
            _credential_expired({"musicid": "1", "musickey": "legacy"}, now=base)
        )

    def test_expired_cookie_is_removed_and_login_status_requires_relogin(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            cookie = Path(tmp) / "qq_cookies.json"
            cookie.write_text(
                json.dumps(
                    {
                        "musicid": "12345",
                        "str_musicid": "12345",
                        "musickey": "expired-key",
                        "nick": "过期用户",
                        "musickeyCreateTime": now - 100,
                        "keyExpiresIn": 50,
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(qqmusic_module, "COOKIE_FILE", cookie):
                client = QQMusicClient()
                self.assertIsNone(client._credential)
                self.assertFalse(cookie.exists())
                status = client.get_login_status()

        self.assertFalse(status["logged_in"])
        self.assertTrue(status["needs_relogin"])
        self.assertTrue(status["expired"])
        with self.assertRaises(QQMusicError) as ctx:
            client._require_login()
        self.assertIn("重新登录", str(ctx.exception))

    def test_valid_cookie_stays_logged_in_with_expiry_metadata(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            cookie = Path(tmp) / "qq_cookies.json"
            cookie.write_text(
                json.dumps(
                    {
                        "musicid": "12345",
                        "str_musicid": "12345",
                        "musickey": "valid-key",
                        "nick": "有效用户",
                        "headurl": "https://example.invalid/avatar.jpg",
                        "musickeyCreateTime": now,
                        "keyExpiresIn": 3600,
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(qqmusic_module, "COOKIE_FILE", cookie):
                client = QQMusicClient()
                status = client.get_login_status()
                self.assertTrue(cookie.exists())

        self.assertTrue(status["logged_in"])
        self.assertFalse(status["needs_relogin"])
        self.assertFalse(status["expired"])
        self.assertEqual(status["nickname"], "有效用户")
        self.assertAlmostEqual(status["expires_at"], now + 3600, places=3)

    async def test_search_song_with_expired_cookie_stays_anonymous(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            cookie = Path(tmp) / "qq_cookies.json"
            cookie.write_text(
                json.dumps(
                    {
                        "musicid": "12345",
                        "str_musicid": "12345",
                        "musickey": "expired-key",
                        "musickeyCreateTime": now - 100,
                        "keyExpiresIn": 50,
                    }
                ),
                encoding="utf-8",
            )

            async def handler(payload: dict) -> httpx.Response:
                query = payload["req_0"]["param"]["query"]
                if query == "小尖尖":
                    return httpx.Response(
                        200,
                        json=_desktop_payload([_song(5, "小尖尖", "韩红 / 薛之谦")]),
                    )
                return httpx.Response(200, json=_desktop_payload([]))

            with mock.patch.object(qqmusic_module, "COOKIE_FILE", cookie):
                client = QQMusicClient()
                self.assertFalse(cookie.exists())
                results, calls = await self._run(
                    client, handler, "小尖尖", 20
                )

        self.assertEqual([r["id"] for r in results], [5])
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        self.assertTrue(musicu_calls)
        for _, payload, cookie_header in musicu_calls:
            self.assertEqual(payload["comm"], {"ct": "19", "cv": "1859", "uin": "0"})
            self.assertEqual(cookie_header, "")
        diag = client.last_search_diagnostics
        self.assertTrue(diag["credential_expired"])
        self.assertIn("credential_expired", diag["degraded"])
        self.assertFalse(diag["login_fallback_attempted"])
        self.assertFalse(diag["login_used"])

    async def test_short_title_smartbox_hit_keeps_artist_and_suffix_fallbacks(self):
        client = self._make_client()
        query = "AI 薛之谦"

        async def smartbox_handler(key: str) -> httpx.Response:
            if key == query:
                return httpx.Response(
                    200,
                    json=_smartbox_payload([
                        _smartbox_song(9005, "AI", "薛之谦"),
                    ]),
                )
            if key == "AI":
                return httpx.Response(
                    200,
                    json=_smartbox_payload([
                        _smartbox_song(9100, "爱错", "王力宏"),
                        _smartbox_song(9101, "我还想她", "林俊杰"),
                        _smartbox_song(9005, "AI", "薛之谦"),
                    ]),
                )
            return httpx.Response(200, json=_smartbox_payload([]))

        async def handler(payload: dict) -> httpx.Response:
            query_text = payload["req_0"]["param"]["query"]
            if query_text == query:
                return httpx.Response(200, json=_desktop_payload([]))
            if query_text == "AI 歌曲":
                return httpx.Response(
                    200,
                    json=_desktop_payload([
                        _song(1, "AI", "薛之谦"),
                        _song(2, "AI", "黄子韬"),
                    ]),
                )
            return httpx.Response(200, json=_desktop_payload([]))

        results, calls = await self._run(
            client, handler, query, 20, smartbox_handler=smartbox_handler
        )

        self.assertEqual([r["id"] for r in results[:3]], [9005, 1, 2])
        self.assertTrue(all(r["name"] == "AI" for r in results))
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        self.assertEqual(
            [c[1]["req_0"]["param"]["query"] for c in musicu_calls],
            [query, "AI 歌曲"],
        )
        self.assertEqual(
            [c[1]["key"] for c in calls if c[0] == "smartbox"], [query, "AI"]
        )
        diag = client.last_search_diagnostics
        self.assertEqual(diag["source"], "smartbox+desktop")
        self.assertEqual(diag["degraded"], [])

    async def test_short_title_smartbox_pinyin_noise_is_filtered_before_suffix(self):
        client = self._make_client()

        async def smartbox_handler(key: str) -> httpx.Response:
            return httpx.Response(
                200,
                json=_smartbox_payload([
                    _smartbox_song(9100, "爱错", "王力宏"),
                    _smartbox_song(9101, "我还想她", "林俊杰"),
                ]),
            )

        async def handler(payload: dict) -> httpx.Response:
            query = payload["req_0"]["param"]["query"]
            if query == "AI 歌曲":
                return httpx.Response(
                    200,
                    json=_desktop_payload([
                        _song(1, "AI", "薛之谦"),
                        _song(2, "AI", "黄子韬"),
                    ]),
                )
            return httpx.Response(200, json=_desktop_payload([]))

        results, calls = await self._run(
            client, handler, "AI", 20, smartbox_handler=smartbox_handler
        )

        self.assertEqual(
            [(r["name"], r["artists"]) for r in results[:2]],
            [("AI", "薛之谦"), ("AI", "黄子韬")],
        )
        self.assertTrue(all(r["name"] == "AI" for r in results))
        self.assertTrue(all(_search_hit_matches("AI", r) for r in results))
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        self.assertEqual(
            [c[1]["req_0"]["param"]["query"] for c in musicu_calls],
            ["AI 歌曲"],
        )
        diag = client.last_search_diagnostics
        self.assertFalse(diag["smartbox_hit"])
        self.assertEqual(diag["source"], "desktop")

    async def test_smartbox_only_diagnostics_report_rate_limit_and_empty_login(self):
        client = self._make_client()
        client._credential = {
            "musicid": "12345",
            "str_musicid": "12345",
            "musickey": "testkey",
        }

        async def smartbox_handler(key: str) -> httpx.Response:
            return httpx.Response(
                200,
                json=_smartbox_payload([
                    _smartbox_song(9002, "小尖尖", "韩红/薛之谦"),
                    _smartbox_song(101, "小尖尖", "贺子轩"),
                    _smartbox_song(102, "小尖尖", "翻唱甲"),
                    _smartbox_song(103, "小尖尖", "翻唱乙"),
                ]),
            )

        async def handler(payload: dict) -> httpx.Response:
            if payload["comm"].get("ct") == "24":
                return httpx.Response(200, json=_desktop_payload([]))
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "req_0": {"code": 2001, "msg": "操作过于频繁", "data": {}},
                },
            )

        results, calls = await self._run(
            client, handler, "小尖尖", 20, smartbox_handler=smartbox_handler
        )

        self.assertEqual(len(results), 4)
        self.assertEqual([r["id"] for r in results], [9002, 101, 102, 103])
        musicu_calls = [c for c in calls if c[0] == "musicu"]
        anonymous_calls = [
            c for c in musicu_calls if c[1]["comm"]["ct"] == "19"
        ]
        login_calls = [c for c in musicu_calls if c[1]["comm"]["ct"] == "24"]
        self.assertEqual(len(anonymous_calls), len(qqmusic_module.SEARCH_MUSICU_URLS))
        self.assertEqual(len(login_calls), 1)
        self.assertTrue(all(c[2] == "" for c in anonymous_calls))
        self.assertIn("qm_keyst=testkey", login_calls[0][2])
        diag = client.last_search_diagnostics
        self.assertEqual(diag["source"], "smartbox_only")
        self.assertTrue(diag["smartbox_hit"])
        self.assertEqual(diag["smartbox_count"], 4)
        self.assertEqual(diag["desktop_count"], 0)
        self.assertTrue(diag["anonymous_rate_limited"])
        self.assertTrue(diag["login_fallback_attempted"])
        self.assertTrue(diag["login_empty"])
        self.assertFalse(diag["login_used"])
        self.assertIn("anonymous_rate_limited", diag["degraded"])
        self.assertIn("login_empty", diag["degraded"])
        self.assertIn("smartbox_only", diag["degraded"])
        self.assertIn("2001", diag["error"])

    async def test_smartbox_omits_missing_metadata_instead_of_faking_zero(self):
        client = self._make_client()

        async def smartbox_handler(key: str) -> httpx.Response:
            return httpx.Response(
                200,
                json=_smartbox_payload([
                    {"id": 100, "mid": "m100", "name": "小尖尖", "singer": "韩红/薛之谦"},
                ]),
            )

        async def handler(payload: dict) -> httpx.Response:
            return httpx.Response(200, json=_desktop_payload([]))

        results, _ = await self._run(
            client, handler, "小尖尖 韩红 薛之谦", 5, smartbox_handler=smartbox_handler
        )

        self.assertEqual(len(results), 1)
        self.assertNotIn("album", results[0])
        self.assertNotIn("duration_ms", results[0])

    async def test_smartbox_missing_metadata_is_backfilled_from_matching_desktop_id(self):
        client = self._make_client()

        async def smartbox_handler(key: str) -> httpx.Response:
            return httpx.Response(
                200,
                json=_smartbox_payload([
                    {"id": 100, "mid": "m100", "name": "小尖尖", "singer": "韩红/薛之谦"},
                ]),
            )

        async def handler(payload: dict) -> httpx.Response:
            return httpx.Response(200, json=_desktop_payload([
                _song(100, "小尖尖", "韩红/薛之谦"),
            ]))

        results, _ = await self._run(
            client, handler, "小尖尖 韩红 薛之谦", 5, smartbox_handler=smartbox_handler
        )

        self.assertEqual(results[0]["id"], 100)
        self.assertEqual(results[0]["album"], "专辑")
        self.assertEqual(results[0]["duration_ms"], 240000)

    async def test_smartbox_accented_artist_hit_is_not_discarded(self):
        client = self._make_client()

        async def smartbox_handler(key: str) -> httpx.Response:
            return httpx.Response(
                200,
                json=_smartbox_payload([
                    {"id": 770, "mid": "m770", "name": "Halo", "singer": "Beyoncé"},
                ]),
            )

        async def handler(payload: dict) -> httpx.Response:
            return httpx.Response(200, json=_desktop_payload([]))

        results, _ = await self._run(
            client, handler, "Halo Beyonce", 5, smartbox_handler=smartbox_handler
        )

        self.assertEqual(results[0]["id"], 770)
        self.assertTrue(client.last_search_diagnostics["smartbox_hit"])


if __name__ == "__main__":
    unittest.main()
