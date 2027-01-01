"""跨平台严格命中与放宽回退的合并顺序回归测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app as app_module  # noqa: E402


class CrossPlatformMergeOrderTests(unittest.IsolatedAsyncioTestCase):
    async def test_strict_hit_from_later_platform_beats_earlier_relaxed_fallback(self):
        async def fake_search(platform, query, limit=5, platform_errors=None, stats=None):
            if platform == "netease":
                return [app_module.clean_candidate({"id": 1, "name": "嘉宾", "artists": "梁静茹"}, "netease")]
            if platform == "qq":
                return [app_module.clean_candidate({"id": 2, "name": "嘉宾", "artists": "张远"}, "qq")]
            return []

        with mock.patch.object(app_module, "search_platform", side_effect=fake_search):
            found = await app_module.search_all_platforms(
                "嘉宾 张远", ["netease", "qq"], title="嘉宾", artist="张远"
            )

        self.assertEqual([c["key"] for c in found], ["qq:2", "netease:1"])
        self.assertFalse(found[0].get("relaxed_match"))
        self.assertTrue(found[1].get("relaxed_match"))

    async def test_strict_hits_sorted_by_relevance_but_equal_scores_keep_platform_order(self):
        async def fake_search(platform, query, limit=5, platform_errors=None, stats=None):
            if platform == "netease":
                return [app_module.clean_candidate({"id": 1, "name": "嘉宾", "artists": "张远"}, "netease")]
            if platform == "qq":
                return [app_module.clean_candidate({"id": 2, "name": "嘉宾", "artists": "张远"}, "qq")]
            return []

        with mock.patch.object(app_module, "search_platform", side_effect=fake_search):
            found = await app_module.search_all_platforms(
                "嘉宾 张远", ["netease", "qq"], title="嘉宾", artist="张远"
            )

        self.assertEqual([c["key"] for c in found], ["netease:1", "qq:2"])

    async def test_non_strict_manual_search_keeps_cross_platform_order(self):
        async def fake_search(platform, query, limit=5, platform_errors=None, stats=None):
            if platform == "netease":
                return [app_module.clean_candidate({"id": 1, "name": "晴天", "artists": "周杰伦"}, "netease")]
            if platform == "qq":
                return [app_module.clean_candidate({"id": 2, "name": "晴天", "artists": "周杰伦"}, "qq")]
            return []

        with mock.patch.object(app_module, "search_platform", side_effect=fake_search):
            found = await app_module.search_all_platforms("晴天", ["netease", "qq"])

        self.assertEqual([c["key"] for c in found], ["netease:1", "qq:2"])


if __name__ == "__main__":
    unittest.main()
