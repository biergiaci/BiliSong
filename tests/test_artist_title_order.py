"""文字匹配兼容“歌手-歌名”格式：默认顺序没有精确命中时交换顺序重试。"""
from __future__ import annotations

import asyncio
import atexit
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if "app" not in sys.modules:
    _TEMP_DATA = tempfile.mkdtemp(prefix="bilisong-order-swap-")
    os.environ.setdefault("BILISONG_DATA", _TEMP_DATA)
    atexit.register(shutil.rmtree, _TEMP_DATA, ignore_errors=True)

import app as app_module  # noqa: E402
from backend.parser import parse_song_list  # noqa: E402


class ArtistTitleOrderTests(unittest.IsolatedAsyncioTestCase):
    async def test_swaps_order_when_default_has_no_candidate(self) -> None:
        calls: list[tuple[str, str]] = []

        async def fake_search(query, platforms, limit=5, platform_errors=None, *, title="", artist="", platform_details=None):
            calls.append((title, artist))
            if title == "刻在我心底的名字" and artist == "卢广仲":
                return [
                    app_module.clean_candidate(
                        {"id": 123, "name": "刻在我心底的名字", "artists": "卢广仲", "album": "", "duration_ms": 0},
                        "qq",
                    )
                ]
            return []

        parsed = {"source_label": "视频简介", "songs": parse_song_list("[00:00:00]001.卢广仲-刻在我心底的名字")}
        with mock.patch.object(app_module, "search_all_platforms", side_effect=fake_search):
            results = await app_module.build_text_results("job-swap-1", parsed, {"title": "t"}, ["qq"])

        self.assertEqual(calls, [("卢广仲", "刻在我心底的名字"), ("刻在我心底的名字", "卢广仲")])
        self.assertEqual(len(results), 1)
        item = results[0]
        self.assertEqual((item["query_title"], item["query_artist"]), ("刻在我心底的名字", "卢广仲"))
        self.assertEqual([c["name"] for c in item["candidates"]], ["刻在我心底的名字"])
        self.assertEqual(item["default_track_id"], 123)

    async def test_keeps_title_first_order_when_default_is_exact(self) -> None:
        calls: list[tuple[str, str]] = []

        async def fake_search(query, platforms, limit=5, platform_errors=None, *, title="", artist="", platform_details=None):
            calls.append((title, artist))
            return [
                app_module.clean_candidate(
                    {"id": 9, "name": "小尖尖", "artists": "韩红 / 薛之谦", "album": "", "duration_ms": 0},
                    "qq",
                )
            ]

        parsed = {"source_label": "视频简介", "songs": parse_song_list("小尖尖 - 韩红")}
        with mock.patch.object(app_module, "search_all_platforms", side_effect=fake_search):
            results = await app_module.build_text_results("job-swap-2", parsed, {"title": "t"}, ["qq"])

        self.assertEqual(calls, [("小尖尖", "韩红")])
        self.assertEqual((results[0]["query_title"], results[0]["query_artist"]), ("小尖尖", "韩红"))

    async def test_prefers_exact_swapped_candidate_over_weak_default_candidate(self) -> None:
        async def fake_search(query, platforms, limit=5, platform_errors=None, *, title="", artist="", platform_details=None):
            if title == "梁静茹_卢广仲":
                return [
                    app_module.clean_candidate(
                        {"id": 1, "name": "不是我不明白 - 梁静茹 _ 卢广仲", "artists": "影克", "album": "", "duration_ms": 0},
                        "qq",
                    )
                ]
            if title == "不是我不明白":
                return [
                    app_module.clean_candidate(
                        {"id": 2, "name": "不是我不明白", "artists": "梁静茹 / 卢广仲", "album": "", "duration_ms": 0},
                        "qq",
                    )
                ]
            return []

        parsed = {"source_label": "视频简介", "songs": parse_song_list("009.梁静茹_卢广仲-不是我不明白")}
        with mock.patch.object(app_module, "search_all_platforms", side_effect=fake_search):
            results = await app_module.build_text_results("job-swap-3", parsed, {"title": "t"}, ["qq"])

        self.assertEqual((results[0]["query_title"], results[0]["query_artist"]), ("不是我不明白", "梁静茹_卢广仲"))
        self.assertEqual(results[0]["default_track_id"], 2)


if __name__ == "__main__":
    unittest.main()
