"""严格搜索结果的自适应重试回归测试（离线）。"""

from __future__ import annotations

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
    _TEMP_DATA = tempfile.mkdtemp(prefix="bilisong-adaptive-search-")
    os.environ.setdefault("BILISONG_DATA", _TEMP_DATA)
    atexit.register(shutil.rmtree, _TEMP_DATA, ignore_errors=True)

import app as app_module  # noqa: E402


def _raw(cid, name, artists=""):
    return {
        "id": cid,
        "name": name,
        "artists": artists,
        "album": "",
        "duration_ms": 0,
    }


class AdaptiveStrictSearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_weak_strict_candidate_triggers_followup_until_confident(self):
        calls = []
        raw_by_query = {
            "晴天(Live) 周杰伦 费玉清": [
                _raw(1, "晴天（Live）", "周杰伦"),
            ],
            "晴天 周杰伦 费玉清": [
                _raw(2, "晴天(Live)", "周杰伦/费玉清"),
            ],
        }

        async def fake_search_platform(
            platform, query, limit=5, platform_errors=None, stats=None
        ):
            calls.append((platform, query))
            return [
                app_module.clean_candidate(item, platform)
                for item in raw_by_query.get(query, [])
            ]

        with mock.patch.object(
            app_module, "search_platform", side_effect=fake_search_platform
        ):
            found = await app_module.search_all_platforms(
                "晴天（Live） 周杰伦 费玉清",
                ["qq"],
                limit=1,
                title="晴天（Live）",
                artist="周杰伦 费玉清",
            )

        self.assertEqual(
            calls,
            [
                ("qq", "晴天(Live) 周杰伦 费玉清"),
                ("qq", "晴天 周杰伦 费玉清"),
            ],
        )
        self.assertEqual([c["key"] for c in found], ["qq:2"])
        self.assertEqual(found[0]["searched_query"], "晴天 周杰伦 费玉清")
        self.assertFalse(found[0].get("relaxed_match"))

    async def test_confident_first_candidate_stops_without_extra_requests(self):
        calls = []

        async def fake_search_platform(
            platform, query, limit=5, platform_errors=None, stats=None
        ):
            calls.append((platform, query))
            return [
                app_module.clean_candidate(
                    _raw(1, "晴天", "周杰伦"), platform
                )
            ]

        with mock.patch.object(
            app_module, "search_platform", side_effect=fake_search_platform
        ):
            found = await app_module.search_all_platforms(
                "晴天 周杰伦",
                ["qq"],
                limit=1,
                title="晴天",
                artist="周杰伦",
            )

        self.assertEqual(calls, [("qq", "晴天 周杰伦")])
        self.assertEqual([c["key"] for c in found], ["qq:1"])
        self.assertFalse(found[0].get("relaxed_match"))

    async def test_weak_candidate_kept_when_followup_queries_are_empty(self):
        calls = []
        raw_by_query = {
            "晴天(Live) 周杰伦 费玉清": [
                _raw(1, "晴天（Live）", "周杰伦"),
            ],
        }

        async def fake_search_platform(
            platform, query, limit=5, platform_errors=None, stats=None
        ):
            calls.append((platform, query))
            return [
                app_module.clean_candidate(item, platform)
                for item in raw_by_query.get(query, [])
            ]

        with mock.patch.object(
            app_module, "search_platform", side_effect=fake_search_platform
        ):
            found = await app_module.search_all_platforms(
                "晴天（Live） 周杰伦 费玉清",
                ["qq"],
                limit=1,
                title="晴天（Live）",
                artist="周杰伦 费玉清",
            )

        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0], ("qq", "晴天(Live) 周杰伦 费玉清"))
        self.assertEqual([c["key"] for c in found], ["qq:1"])
        self.assertEqual(found[0]["searched_query"], "晴天(Live) 周杰伦 费玉清")
        self.assertFalse(found[0].get("relaxed_match"))

    async def test_title_only_exact_candidate_stops_without_extra_requests(self):
        calls = []

        async def fake_search_platform(
            platform, query, limit=5, platform_errors=None, stats=None
        ):
            calls.append((platform, query))
            return [
                app_module.clean_candidate(
                    _raw(1, "晴天(Live)", "周杰伦"), platform
                )
            ]

        with mock.patch.object(
            app_module, "search_platform", side_effect=fake_search_platform
        ):
            found = await app_module.search_all_platforms(
                "晴天（Live）",
                ["qq"],
                limit=1,
                title="晴天（Live）",
                artist="",
            )

        self.assertEqual(calls, [("qq", "晴天(Live)")])
        self.assertEqual([c["key"] for c in found], ["qq:1"])
        self.assertFalse(found[0].get("relaxed_match"))


if __name__ == "__main__":
    unittest.main()
