"""酷狗搜索链路的离线回归测试（不依赖真实账号或外网）。"""
from __future__ import annotations

import asyncio
import json
import sys
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import kugou as kugou_module  # noqa: E402
from backend.kugou import KugouClient, KugouError  # noqa: E402


class _FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, bytes):
            self._body = payload
        else:
            self._body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _old_item(index: int, **overrides) -> dict:
    item = {
        "FileHash": f"{index:032X}",
        "SongName": f"歌曲{index}",
        "SingerName": "歌手",
        "AlbumName": "专辑",
        "AlbumID": str(100 + index),
        "MixSongID": str(200 + index),
        "Audioid": str(300 + index),
        "Duration": 235,
        "FileSize": 4096,
        "Bitrate": 320000,
    }
    item.update(overrides)
    return item


def _old_payload(items: list[dict], **overrides) -> dict:
    payload = {
        "status": 1,
        "error_code": 0,
        "data": {"total": len(items), "lists": items},
    }
    payload.update(overrides)
    return payload


def _mobile_item(index: int, **overrides) -> dict:
    item = {
        "hash": f"{index:032x}",
        "songname": f"移动歌曲{index}",
        "singername": "移动歌手",
        "album_name": "移动专辑",
        "album_id": str(400 + index),
        "audio_id": str(500 + index),
        "album_audio_id": str(600 + index),
        "duration": 241,
        "filesize": 8192,
        "bitrate": 128000,
    }
    item.update(overrides)
    return item


def _mobile_payload(items: list[dict], **overrides) -> dict:
    payload = {
        "status": 1,
        "errcode": 0,
        "data": {"total": len(items), "info": items},
    }
    payload.update(overrides)
    return payload


def _params(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


class KugouSearchTests(unittest.TestCase):
    def setUp(self):
        with mock.patch.object(KugouClient, "_load", return_value={}):
            self.client = KugouClient()

    def _patch_transport(self, responder):
        calls: list[str] = []

        def fake_urlopen(request, timeout=None):
            url = request.full_url
            calls.append(url)
            payload = responder(url, len(calls))
            if isinstance(payload, BaseException):
                raise payload
            return _FakeResponse(payload)

        patcher = mock.patch.object(
            kugou_module.urllib.request, "urlopen", side_effect=fake_urlopen
        )
        return patcher, calls

    def test_search_requests_full_candidate_pool_and_cleans_fields(self):
        items = [_old_item(index) for index in range(1, 26)]
        items[0].update({
            "FileHash": "ABCDEF0123456789ABCDEF0123456789",
            "SongName": '<em class="keyword">小尖尖</em> &amp; 试听',
            "SingerName": "韩红、<em>薛之谦</em>",
            "AlbumName": "天外来物 &amp; Live",
        })
        patcher, calls = self._patch_transport(
            lambda url, _count: _old_payload(items)
        )
        with patcher:
            results = self.client._search("  小尖尖\u3000韩红/薛之谦 \n", 5)

        self.assertEqual(len(results), 5)
        self.assertEqual(len(calls), 1)
        parsed = urllib.parse.urlsplit(calls[0])
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.hostname, "songsearch.kugou.com")
        self.assertEqual(parsed.path, "/song_search_v2")
        params = _params(calls[0])
        self.assertEqual(params["keyword"], ["小尖尖 韩红/薛之谦"])
        self.assertEqual(params["page"], ["1"])
        # 即使调用方只要 5 条，也先取满一页 20 条，供上层匹配排序。
        self.assertEqual(params["pagesize"], ["20"])

        first = results[0]
        self.assertEqual(first["name"], "小尖尖 & 试听")
        self.assertEqual(first["artists"], "韩红、薛之谦")
        self.assertEqual(first["album"], "天外来物 & Live")
        self.assertEqual(first["hash"], "abcdef0123456789abcdef0123456789")
        self.assertEqual(first["id"], first["hash"])
        self.assertEqual(first["album_id"], "101")
        self.assertEqual(first["mix_song_id"], "201")
        self.assertEqual(first["album_audio_id"], "201")
        self.assertEqual(first["audio_id"], "301")
        self.assertEqual(first["duration"], 235)
        self.assertEqual(first["timelen"], 235000)
        self.assertEqual(first["file_size"], 4096)
        self.assertEqual(first["bitrate"], 320000)

    def test_empty_keyword_does_not_issue_request(self):
        patcher, calls = self._patch_transport(
            lambda url, _count: self.fail("空关键词不应该请求网络")
        )
        with patcher:
            self.assertEqual(self.client._search(" \t\n\u3000 "), [])
        self.assertEqual(calls, [])

    def test_primary_network_failure_falls_back_to_mobile_endpoint(self):
        mobile = [
            _mobile_item(1, songname="<em>AI</em>", singername="薛之谦"),
            _mobile_item(2),
        ]

        def responder(url, count):
            if count == 1:
                return OSError("connection reset")
            return _mobile_payload(mobile)

        patcher, calls = self._patch_transport(responder)
        with patcher:
            results = self.client._search(" AI  薛之谦 ", 5)

        self.assertEqual(len(calls), 2)
        mobile_url = calls[1]
        parsed = urllib.parse.urlsplit(mobile_url)
        self.assertEqual(parsed.hostname, "mobiles.kugou.com")
        self.assertEqual(parsed.path, "/api/v3/search/song")
        params = _params(mobile_url)
        self.assertEqual(params["keyword"], ["AI 薛之谦"])
        self.assertEqual(params["page"], ["1"])
        self.assertEqual(params["pagesize"], ["20"])
        self.assertEqual(params["format"], ["json"])

        self.assertEqual([item["name"] for item in results], ["AI", "移动歌曲2"])
        first = results[0]
        self.assertEqual(first["artists"], "薛之谦")
        self.assertEqual(first["album"], "移动专辑")
        self.assertEqual(first["hash"], f"{1:032x}")
        self.assertEqual(first["album_id"], "401")
        self.assertEqual(first["mix_song_id"], "601")
        self.assertEqual(first["album_audio_id"], "601")
        self.assertEqual(first["audio_id"], "501")
        self.assertEqual(first["duration"], 241)
        self.assertEqual(first["timelen"], 241000)
        self.assertEqual(first["file_size"], 8192)
        self.assertEqual(first["bitrate"], 128000)

    def test_primary_business_error_falls_back_to_mobile(self):
        mobile = [_mobile_item(7, songname="几分之几", singername="卢广仲")]

        def responder(url, count):
            if count == 1:
                return _old_payload([], status=0, error_code=20010, msg="limited")
            return _mobile_payload(mobile)

        patcher, calls = self._patch_transport(responder)
        with patcher:
            results = self.client._search("几分之几 卢广仲", 5)

        self.assertEqual(len(calls), 2)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["name"], "几分之几")

    def test_primary_empty_result_falls_back_to_mobile(self):
        mobile = [_mobile_item(8, songname="刻在我心底的名字", singername="卢广仲")]

        def responder(url, count):
            if count == 1:
                return _old_payload([])
            return _mobile_payload(mobile)

        patcher, calls = self._patch_transport(responder)
        with patcher:
            results = self.client._search("刻在我心底的名字 卢广仲", 5)

        self.assertEqual(len(calls), 2)
        self.assertEqual(
            [(item["name"], item["artists"]) for item in results],
            [("刻在我心底的名字", "卢广仲")],
        )

    def test_primary_skips_items_without_hash(self):
        items = [
            _old_item(1, FileHash=""),
            _old_item(2, SongName="高尚", SingerName="薛之谦"),
        ]
        patcher, calls = self._patch_transport(
            lambda url, _count: _old_payload(items)
        )
        with patcher:
            results = self.client._search("高尚 薛之谦", 5)

        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["name"], "高尚")

    def test_both_endpoints_failing_raises_error_with_both_reasons(self):
        def responder(url, count):
            if count == 1:
                return b"<html>not json</html>"
            return _mobile_payload([], status=0, errcode=500, errmsg="busy")

        patcher, calls = self._patch_transport(responder)
        with patcher:
            with self.assertRaises(KugouError) as raised:
                self.client._search("小尖尖 韩红", 5)

        self.assertEqual(len(calls), 2)
        message = str(raised.exception)
        self.assertIn("酷狗搜索失败", message)
        self.assertIn("网页搜索接口", message)
        self.assertIn("移动搜索接口", message)

    def test_primary_empty_and_fallback_failure_returns_empty_list(self):
        def responder(url, count):
            if count == 1:
                return _old_payload([])
            return OSError("temporary outage")

        patcher, calls = self._patch_transport(responder)
        with patcher:
            self.assertEqual(self.client._search("不存在的歌曲", 5), [])
        self.assertEqual(len(calls), 2)

    def test_async_search_wrapper_uses_blocking_search(self):
        candidate = [{"hash": "a" * 32, "name": "AI", "artists": "薛之谦"}]
        with mock.patch.object(self.client, "_search", return_value=candidate) as search:
            results = asyncio.run(self.client.search_song("AI 薛之谦", limit=5))
        self.assertEqual(results, candidate)
        search.assert_called_once_with("AI 薛之谦", 5)


class KugouSaveSearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_save_tracks_uses_full_pool_then_name_only_fallback(self):
        with mock.patch.object(KugouClient, "_load", return_value={}):
            client = KugouClient()
        client._state = {"token": "token", "userid": "1"}
        wrong = {
            "hash": "1" * 32,
            "name": "别的歌曲",
            "artists": "翻唱歌手",
        }
        right = {
            "hash": "2" * 32,
            "name": "小尖尖",
            "artists": "韩红、薛之谦",
            "mix_song_id": "123",
            "audio_id": "456",
            "file_size": 1024,
            "bitrate": 320000,
            "timelen": 235000,
        }
        add_mock = mock.Mock(return_value={"status": 1})
        with mock.patch.object(
            client, "_search", side_effect=[[wrong], [right]]
        ) as search, mock.patch.object(client, "_add_songs_sync", add_mock):
            result = await client.save_tracks(
                [{"name": "小尖尖", "artists": "韩红/薛之谦"}],
                playlist_id="100",
            )

        self.assertEqual(
            search.call_args_list,
            [
                mock.call("小尖尖 韩红", kugou_module.SEARCH_PAGE_SIZE),
                mock.call("小尖尖", kugou_module.SEARCH_PAGE_SIZE),
            ],
        )
        self.assertEqual(result["matched_count"], 1)
        self.assertEqual(result["added_count"], 1)
        self.assertEqual(result["unmatched"], [])
        add_mock.assert_called_once()
        resources = add_mock.call_args.args[1]
        self.assertEqual(resources[0]["hash"], "2" * 32)
        self.assertEqual(resources[0]["name"], "小尖尖")


if __name__ == "__main__":
    unittest.main()
