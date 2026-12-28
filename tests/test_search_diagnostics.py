"""搜索诊断信息回归测试（离线，不访问外网）。

覆盖：平台返回了原始结果但全部被歌名/歌手过滤时，platform_details 与 platform_info
仍能报告“搜到 N 条但都不匹配”，而不是让前端只显示笼统的无候选提示；同时不能把
这种无匹配写进 platform_errors（否则会误触发平台熔断/受限警告）。
"""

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

# app 导入会创建 data 目录并加载登录态，测试与真实数据隔离。
if "app" not in sys.modules:
    _TEMP_DATA = tempfile.mkdtemp(prefix="bilisong-diag-regression-")
    os.environ.setdefault("BILISONG_DATA", _TEMP_DATA)
    atexit.register(shutil.rmtree, _TEMP_DATA, ignore_errors=True)

import app as app_module  # noqa: E402


NOISE_AI = [
    {"id": 1, "name": "爱错", "artists": "王力宏", "album": "", "duration_ms": 0},
    {"id": 2, "name": "爱在西元前", "artists": "周杰伦", "album": "", "duration_ms": 0},
    {"id": 3, "name": "爱你没差", "artists": "周杰伦", "album": "", "duration_ms": 0},
    {"id": 4, "name": "背对背拥抱", "artists": "林俊杰", "album": "", "duration_ms": 0},
]
HIT_AI = [
    {"id": 9, "name": "AI", "artists": "薛之谦", "album": "天外来物", "duration_ms": 220000},
]


def _fake_search_platform(raw_by_query: dict[str, list[dict]]):
    async def fake(platform, query, limit=5, platform_errors=None, stats=None):
        raw = raw_by_query.get(query, [])
        if stats is not None:
            stats["attempted"] = True
            stats["raw_count"] = int(stats.get("raw_count") or 0) + len(raw)
        return [app_module.clean_candidate(item, platform) for item in raw]

    return fake


class SearchDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_filtered_reports_raw_count_without_error(self):
        details: dict = {}
        errors: dict = {}
        fake = _fake_search_platform({"AI": NOISE_AI})
        with mock.patch.object(app_module, "search_platform", side_effect=fake):
            cands = await app_module.search_all_platforms(
                "AI",
                ["qq"],
                limit=5,
                platform_errors=errors,
                title="AI",
                artist="",
                platform_details=details,
            )
        self.assertEqual(cands, [])
        # 过滤为空不是平台故障：不能进入熔断/受限警告字典。
        self.assertEqual(errors, {})
        self.assertEqual(details["qq"], {"attempted": True, "raw_count": 4})
        info = app_module.platform_info_for(cands, ["qq"], errors, details)
        self.assertEqual(info["qq"]["count"], 0)
        self.assertEqual(info["qq"]["raw_count"], 4)
        self.assertTrue(info["qq"]["attempted"])
        self.assertIsNone(info["qq"]["error"])

    async def test_strict_hit_keeps_raw_count(self):
        details: dict = {}
        errors: dict = {}
        fake = _fake_search_platform({"AI": NOISE_AI + HIT_AI})
        with mock.patch.object(app_module, "search_platform", side_effect=fake):
            cands = await app_module.search_all_platforms(
                "AI",
                ["qq"],
                limit=5,
                platform_errors=errors,
                title="AI",
                artist="",
                platform_details=details,
            )
        self.assertEqual([c["name"] for c in cands], ["AI"])
        info = app_module.platform_info_for(cands, ["qq"], errors, details)
        self.assertEqual(info["qq"]["count"], 1)
        self.assertEqual(info["qq"]["raw_count"], 5)
        self.assertIsNone(info["qq"]["error"])

    async def test_platform_error_marks_attempted_and_error(self):
        details: dict = {}
        errors: dict = {}

        async def failing(platform, query, limit=5, platform_errors=None, stats=None):
            if stats is not None:
                stats["attempted"] = True
            if platform_errors is not None:
                platform_errors.setdefault(platform, "QQ 音乐：请求超时")
            return []

        with mock.patch.object(app_module, "search_platform", side_effect=failing):
            cands = await app_module.search_all_platforms(
                "AI",
                ["qq"],
                platform_errors=errors,
                title="AI",
                platform_details=details,
            )
        self.assertEqual(cands, [])
        info = app_module.platform_info_for(cands, ["qq"], errors, details)
        self.assertEqual(info["qq"]["raw_count"], 0)
        self.assertEqual(info["qq"]["error"], "QQ 音乐：请求超时")

    def test_aggregate_platform_info(self):
        songs = [
            {
                "platform_info": {
                    "qq": {"count": 1, "raw_count": 9, "attempted": True, "error": None},
                    "netease": {"count": 0, "raw_count": 4, "attempted": True, "error": None},
                }
            },
            {
                "platform_info": {
                    "qq": {"count": 0, "raw_count": 4, "attempted": True, "error": "QQ 音乐：请求超时"},
                    "netease": {"count": 2, "raw_count": 20, "attempted": True, "error": None},
                }
            },
        ]
        agg = app_module.aggregate_platform_info(songs, ["qq", "netease"])
        self.assertEqual(agg["qq"]["count"], 1)
        self.assertEqual(agg["qq"]["raw_count"], 13)
        self.assertEqual(agg["qq"]["error"], "QQ 音乐：请求超时")
        self.assertEqual(agg["netease"]["count"], 2)
        self.assertEqual(agg["netease"]["raw_count"], 24)
        self.assertIsNone(agg["netease"]["error"])

    def test_platform_warning_single_platform(self):
        warning = app_module.platform_warning({"qq": "QQ 音乐：请求超时"}, ["qq"])
        self.assertEqual(len(warning), 1)
        self.assertIn("搜索受限", warning[0])
        self.assertNotIn("其他平台", warning[0])
        multi = app_module.platform_warning({"qq": "QQ 音乐：请求超时"}, ["qq", "netease"])
        self.assertIn("其他平台", multi[0])

    async def test_one_song_timeout_does_not_poison_next_song(self):
        """共享 platform_errors 时，一首歌 QQ 超时后下一首仍要重新尝试并能匹配成功。"""
        errors: dict = {}
        attempts: list[str] = []

        async def fake(platform, query, limit=5, platform_errors=None, stats=None):
            attempts.append(query)
            if stats is not None:
                stats["attempted"] = True
                stats["raw_count"] = int(stats.get("raw_count") or 0)
            if query == "第一首":
                if platform_errors is not None:
                    platform_errors.setdefault(platform, "QQ 音乐：QQ 音乐搜索失败：请求超时")
                return []
            raw = [{"id": 2, "name": "第二首", "artists": "卢广仲", "album": "", "duration_ms": 0}]
            if stats is not None:
                stats["raw_count"] += len(raw)
            return [app_module.clean_candidate(item, platform) for item in raw]

        details1: dict = {}
        details2: dict = {}
        with mock.patch.object(app_module, "search_platform", side_effect=fake):
            cands1 = await app_module.search_all_platforms(
                "第一首", ["qq"], limit=5, platform_errors=errors, title="第一首", platform_details=details1
            )
            cands2 = await app_module.search_all_platforms(
                "第二首", ["qq"], limit=5, platform_errors=errors, title="第二首", platform_details=details2
            )
        self.assertEqual(attempts, ["第一首", "第二首"])
        self.assertEqual(cands1, [])
        self.assertEqual([c["name"] for c in cands2], ["第二首"])
        info1 = app_module.platform_info_for(cands1, ["qq"], errors, details1)
        info2 = app_module.platform_info_for(cands2, ["qq"], errors, details2)
        self.assertEqual(info1["qq"]["error"], "QQ 音乐：QQ 音乐搜索失败：请求超时")
        self.assertIsNone(info2["qq"]["error"])
        self.assertEqual(info2["qq"]["count"], 1)
        # 整体警告仍保留第一首的失败信息，便于提示。
        self.assertIn("qq", errors)

    async def test_no_match_after_other_song_error_does_not_show_foreign_error(self):
        errors: dict = {"qq": "QQ 音乐：请求超时"}

        async def fake(platform, query, limit=5, platform_errors=None, stats=None):
            if stats is not None:
                stats["attempted"] = True
                stats["raw_count"] = 4
            return []

        details: dict = {}
        with mock.patch.object(app_module, "search_platform", side_effect=fake):
            cands = await app_module.search_all_platforms(
                "第三首", ["qq"], limit=5, platform_errors=errors, title="第三首", platform_details=details
            )
        info = app_module.platform_info_for(cands, ["qq"], errors, details)
        self.assertEqual(info["qq"]["raw_count"], 4)
        self.assertIsNone(info["qq"]["error"])

    async def test_search_platform_still_attempts_when_errors_dict_has_stale_entry(self):
        stale = {"qq": "QQ 音乐：请求超时"}
        calls: list[str] = []

        async def fake_search(query, limit=5):
            calls.append(query)
            return [{"id": 1, "name": "晴天", "artists": "周杰伦", "album": "", "duration_ms": 0}]

        with mock.patch.object(app_module.qq_client, "search_song", side_effect=fake_search):
            raw = await app_module.search_platform("qq", "晴天 周杰伦", limit=5, platform_errors=stale)
        self.assertEqual(calls, ["晴天 周杰伦"])
        self.assertEqual([c["name"] for c in raw], ["晴天"])


if __name__ == "__main__":
    unittest.main()
