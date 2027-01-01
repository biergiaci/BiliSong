"""独立 QA 审计：曲库搜索主流程（离线，不访问真实网络）。

本文件只新增测试，不改生产代码。全部为回归测试：

* 常规回归：验证当前已经正确的搜索、去重、排序放宽、平台错误隔离、音频结果组装行为。
* 缺陷回归：审计发现的 D1/D2/D3/D5/D6/D11 以及 D12（含交换方向被拒绝时的
  平台错误合并）均已由生产代码修复，相应测试已转为普通回归；若今后重现，
  这些测试断言的是“用户期望的正确行为”。
"""

from __future__ import annotations

import asyncio
import atexit
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 导入 app 会初始化 data 目录与登录态，测试使用独立临时目录，避免读写真实数据。
if "app" not in sys.modules:
    _TEMP_DATA = tempfile.mkdtemp(prefix="bilisong-search-audit-")
    os.environ.setdefault("BILISONG_DATA", _TEMP_DATA)
    atexit.register(shutil.rmtree, _TEMP_DATA, ignore_errors=True)

import app as app_module  # noqa: E402
from backend.parser import parse_song_list  # noqa: E402


def _raw(cid, name, artists="", **extra):
    item = {"id": cid, "name": name, "artists": artists, "album": "", "duration_ms": 0}
    item.update(extra)
    return item


def _record_stats(stats, raw_count):
    if stats is not None:
        stats["attempted"] = True
        stats["raw_count"] = int(stats.get("raw_count") or 0) + raw_count


def _fake_search_platform(raw_by_query, calls=None):
    """按“平台无关的查询词”返回原始候选，模拟 search_platform 的清洗与诊断统计。"""

    async def fake(platform, query, limit=5, platform_errors=None, stats=None):
        if calls is not None:
            calls.append((platform, query))
        raw = raw_by_query.get(query, [])
        _record_stats(stats, len(raw))
        return [app_module.clean_candidate(item, platform) for item in raw]

    return fake


class SearchPipelineRegressionTests(unittest.IsolatedAsyncioTestCase):
    def _register_job(self, job_id, platforms=None):
        job = {
            "id": job_id,
            "created_at": "2027-01-01 12:00:00",
            "input": "BV1audit",
            "bvid": "BV1audit",
            "mode": "audio",
            "scan": "quick",
            "audio_strategy": "single",
            "max_segments": 0,
            "platforms": list(platforms or ["qq"]),
            "status": "running",
            "stage": "queued",
            "progress": 0,
            "message": "",
            "video": None,
            "songs": [],
            "warnings": [],
            "error": None,
        }
        app_module.JOBS[job_id] = job
        self.addCleanup(app_module.JOBS.pop, job_id, None)
        return job

    # ------------------------------------------------------------------
    # search_platform / search_all_platforms
    # ------------------------------------------------------------------
    async def test_search_platform_deduplicates_and_skips_missing_ids(self):
        raw = [
            _raw(1, "晴天", "周杰伦"),
            _raw(1, "晴天（重复）", "周杰伦"),
            {"name": "没有 id 的脏数据", "artists": "某人"},
            _raw(2, "七里香", "周杰伦"),
        ]
        calls = []

        async def fake_qq(query, limit=5):
            calls.append((query, limit))
            return raw

        stats: dict = {}
        errors: dict = {}
        with mock.patch.object(app_module.qq_client, "search_song", side_effect=fake_qq):
            found = await app_module.search_platform(
                "qq", "晴天", limit=5, platform_errors=errors, stats=stats
            )

        self.assertEqual(calls, [("晴天", 5)])
        self.assertEqual([c["key"] for c in found], ["qq:1", "qq:2"])
        self.assertEqual(stats, {"attempted": True, "raw_count": 2})
        self.assertEqual(errors, {})

    async def test_search_platform_client_exception_becomes_platform_error(self):
        async def boom(query, limit=5):
            raise RuntimeError("接口风控")

        stats: dict = {}
        errors: dict = {}
        with mock.patch.object(app_module.qq_client, "search_song", side_effect=boom):
            found = await app_module.search_platform(
                "qq", "晴天", limit=5, platform_errors=errors, stats=stats
            )

        self.assertEqual(found, [])
        self.assertEqual(errors, {"qq": "QQ 音乐：接口风控"})
        self.assertTrue(stats["attempted"])
        self.assertEqual(stats["raw_count"], 0)

    async def test_search_timeout_on_one_platform_keeps_other_platform_results(self):
        async def slow_qq(query, limit=5):
            await asyncio.sleep(0.05)
            return [_raw(1, "晴天", "周杰伦")]

        async def fast_kugou(query, limit=5):
            return [_raw("kg-1", "晴天", "周杰伦", duration=230)]

        errors: dict = {}
        with mock.patch.object(app_module, "SEARCH_TIMEOUT_SECONDS", 0.01), \
             mock.patch.object(app_module.qq_client, "search_song", side_effect=slow_qq), \
             mock.patch.object(app_module.kugou_client, "search_song", side_effect=fast_kugou):
            found = await app_module.search_all_platforms(
                "晴天 周杰伦",
                ["qq", "kugou"],
                limit=5,
                platform_errors=errors,
                title="晴天",
                artist="周杰伦",
            )

        self.assertEqual([c["key"] for c in found], ["kugou:kg-1"])
        self.assertIn("qq", errors)
        self.assertIn("搜索超时", errors["qq"])
        self.assertNotIn("kugou", errors)

    async def test_strict_search_tries_second_query_after_first_round_is_filtered(self):
        calls = []

        async def fake(platform, query, limit=5, platform_errors=None, stats=None):
            calls.append(query)
            if query == "晴天 周杰伦":
                raw = [_raw(1, "七里香", "周杰伦")]
            elif query == "晴天":
                raw = [_raw(2, "晴天", "周杰伦")]
            else:
                raw = []
            _record_stats(stats, len(raw))
            return [app_module.clean_candidate(item, platform) for item in raw]

        details: dict = {}
        errors: dict = {}
        with mock.patch.object(app_module, "search_platform", side_effect=fake):
            found = await app_module.search_all_platforms(
                "晴天 周杰伦",
                ["qq"],
                limit=5,
                platform_errors=errors,
                title="晴天",
                artist="周杰伦",
                platform_details=details,
            )

        self.assertEqual(calls, ["晴天 周杰伦", "晴天"])
        self.assertEqual([c["key"] for c in found], ["qq:2"])
        self.assertEqual(found[0]["searched_query"], "晴天")
        self.assertFalse(found[0].get("relaxed_match"))
        self.assertEqual(details["qq"], {"attempted": True, "raw_count": 2})
        self.assertEqual(errors, {})

    async def test_all_queries_miss_strict_returns_relaxed_candidates_with_flag(self):
        calls = []

        async def fake(platform, query, limit=5, platform_errors=None, stats=None):
            calls.append(query)
            raw = [_raw(1, "晴天", "某翻唱", album="翻唱合集")]
            _record_stats(stats, len(raw))
            return [app_module.clean_candidate(item, platform) for item in raw]

        details: dict = {}
        errors: dict = {}
        with mock.patch.object(app_module, "search_platform", side_effect=fake):
            found = await app_module.search_all_platforms(
                "晴天 周杰伦",
                ["qq"],
                limit=5,
                platform_errors=errors,
                title="晴天",
                artist="周杰伦",
                platform_details=details,
            )

        self.assertEqual(calls, ["晴天 周杰伦", "晴天"])
        self.assertEqual([c["key"] for c in found], ["qq:1"])
        self.assertTrue(found[0]["relaxed_match"])
        # 两个查询词返回同一首，放宽后仍需按 key 去重；raw_count 应累计两轮结果。
        self.assertEqual(found[0]["searched_query"], "晴天 周杰伦")
        self.assertEqual(details["qq"], {"attempted": True, "raw_count": 2})
        self.assertEqual(errors, {})

    async def test_cross_platform_merge_keeps_same_numeric_id_on_different_platforms(self):
        async def fake(platform, query, limit=5, platform_errors=None, stats=None):
            raw = [_raw(100, "晴天", "周杰伦")]
            _record_stats(stats, len(raw))
            return [app_module.clean_candidate(item, platform) for item in raw]

        details: dict = {}
        with mock.patch.object(app_module, "search_platform", side_effect=fake):
            found = await app_module.search_all_platforms(
                "晴天 周杰伦",
                ["netease", "qq"],
                limit=5,
                platform_errors={},
                title="晴天",
                artist="周杰伦",
                platform_details=details,
            )

        self.assertEqual([c["key"] for c in found], ["netease:100", "qq:100"])
        info = app_module.platform_info_for(found, ["netease", "qq"], {}, details)
        self.assertEqual(info["netease"]["count"], 1)
        self.assertEqual(info["qq"]["count"], 1)
        self.assertEqual(info["netease"]["raw_count"], 1)
        self.assertEqual(info["qq"]["raw_count"], 1)

    def test_candidate_presence_suppresses_platform_error_in_song_info(self):
        candidate = app_module.clean_candidate(_raw(1, "晴天", "周杰伦"), "qq")
        errors = {"qq": "QQ 音乐：接口风控"}
        details = {"qq": {"attempted": True, "raw_count": 1, "error": "QQ 音乐：接口风控"}}

        with_candidate = app_module.platform_info_for([candidate], ["qq"], errors, details)
        without_candidate = app_module.platform_info_for([], ["qq"], errors, {})

        self.assertEqual(with_candidate["qq"]["count"], 1)
        self.assertIsNone(with_candidate["qq"]["error"])
        self.assertEqual(without_candidate["qq"]["error"], "QQ 音乐：接口风控")

    # ------------------------------------------------------------------
    # 查询词生成 / 音频结果组装
    # ------------------------------------------------------------------
    def test_build_search_queries_generates_manual_search_cleanup_variants(self):
        queries = app_module.build_search_queries("像风一样（Live）", "", "像风一样（Live）")
        self.assertEqual(
            queries,
            ["像风一样(Live)", "像风一样"],
        )

    def test_extract_audio_queries_keeps_priority_and_caps_at_six(self):
        report = {
            "source": {
                "tags": ["发现《TagSong》"],
                "bgm_tags": [{"title": "ObjSong"}],
            },
            "clues": [
                {
                    "source": "评论",
                    "text": "有人提到一首歌",
                    "extracted_queries": ["ClueOne", "歌单 音乐"],
                }
            ],
            "fingerprint_candidates": [
                {"source": "ncm", "title": "FpOne", "artist": "FpArtist"},
                {"source": "ncm", "title": "FpTwo", "artist": "Unknown Artist"},
            ],
            "winner": {"candidate_title": "TagSong", "candidate_artist": "WArtist"},
            "suggested_queries": ["SugOne"],
        }

        queries, evidence = app_module.extract_audio_queries(report)

        self.assertEqual(
            queries,
            ["TagSong", "ObjSong", "FpOne", "FpOne FpArtist", "FpTwo", "TagSong WArtist"],
        )
        self.assertNotIn("歌单 音乐", queries)
        self.assertTrue(any("FpOne" in line for line in evidence))

    async def test_audio_single_without_any_evidence_returns_no_fabricated_song(self):
        job_id = "qa-audio-empty"
        self._register_job(job_id, ["netease"])
        report = {
            "source": {"title": "视频标题", "uploader": "UP", "duration_seconds": 200, "tags": [], "bgm_tags": []},
            "clues": [],
            "fingerprint_candidates": [],
            "winner": {},
            "verdict": "",
            "suggested_queries": [],
        }
        with mock.patch.object(app_module, "recognize_single", new=mock.AsyncMock(return_value=report)), \
             mock.patch.object(app_module, "search_platform", side_effect=AssertionError("不应发起搜索")):
            results, summary = await app_module.build_audio_single_results(
                job_id, "BV1audit", {"title": "视频标题", "duration": 200}, ["netease"]
            )

        self.assertEqual(results, [])
        self.assertEqual(summary["queries"], [])
        self.assertEqual(summary["fingerprint_count"], 0)

    async def test_audio_single_uses_ncm_fingerprint_fallback_when_search_empty(self):
        job_id = "qa-audio-ncm-fallback"
        self._register_job(job_id, ["netease"])
        report = {
            "source": {
                "title": "视频标题",
                "uploader": "UP",
                "duration_seconds": 200,
                "tags": ["发现《晴天》"],
                "bgm_tags": [],
            },
            "clues": [],
            "fingerprint_candidates": [
                {"source": "ncm", "track_id": "186016", "title": "晴天", "artist": "周杰伦", "album": "叶惠美"}
            ],
            "winner": {"candidate_title": "晴天", "candidate_artist": "周杰伦"},
            "verdict": "VERIFIED_MASTER",
            "suggested_queries": [],
        }

        async def empty_search(platform, query, limit=5, platform_errors=None, stats=None):
            _record_stats(stats, 0)
            return []

        with mock.patch.object(app_module, "recognize_single", new=mock.AsyncMock(return_value=report)), \
             mock.patch.object(app_module, "search_platform", side_effect=empty_search):
            results, summary = await app_module.build_audio_single_results(
                job_id, "BV1audit", {"title": "视频标题", "duration": 200}, ["netease"]
            )

        self.assertEqual(len(results), 1)
        item = results[0]
        self.assertEqual([c["key"] for c in item["candidates"]], ["netease:186016"])
        self.assertEqual(item["default_key"], "netease:186016")
        self.assertEqual(item["candidates"][0]["name"], "晴天")
        self.assertEqual(item["candidates"][0]["artists"], "周杰伦")
        self.assertEqual(item["platform_info"]["netease"]["count"], 1)
        self.assertIn("晴天", summary["queries"])

    async def test_audio_tracklist_merges_duplicate_entries_and_keeps_ncm_exact_first(self):
        job_id = "qa-tracklist"
        self._register_job(job_id, ["netease", "qq"])
        report = {
            "entries": [
                {
                    "title": " 晴天 ",
                    "artist": "周杰伦",
                    "engine": "ncm",
                    "start_seconds": 10.0,
                    "end_seconds": 20.0,
                    "url": "https://music.163.com/song?id=186016",
                    "confidence": "single_hit",
                },
                {
                    "title": "晴天",
                    "artist": "周杰伦",
                    "engine": "ncm",
                    "start_seconds": 30.0,
                    "end_seconds": 40.0,
                    "url": "https://music.163.com/song?id=186016",
                    "confidence": "multi_hit",
                },
            ],
            "failed_segments": 0,
            "total_segments": 1,
            "scanned_segments": 1,
            "hit_segments": 1,
        }

        async def fake_search(query, platforms, limit=5, platform_errors=None, *, title="", artist="", platform_details=None):
            if platform_details is not None:
                for platform in platforms:
                    platform_details[platform] = {"attempted": True, "raw_count": 1}
            return [app_module.clean_candidate(_raw(9, "晴天", "周杰伦"), "qq")]

        plan = {
            "max_segments": 1,
            "segment_count": 1,
            "step_seconds": 35,
            "window_seconds": 11,
            "fingerprint_window_seconds": 12,
        }
        with mock.patch.object(app_module, "recognize_tracklist", new=mock.AsyncMock(return_value=report)), \
             mock.patch.object(app_module, "search_all_platforms", side_effect=fake_search):
            results = await app_module.build_audio_tracklist_results(
                job_id,
                "BV1audit",
                {"title": "视频标题", "duration": 200},
                max_segments=1,
                platforms=["netease", "qq"],
                plan=plan,
            )

        self.assertEqual(len(results), 1)
        item = results[0]
        self.assertEqual(item["query_title"], "晴天")
        self.assertEqual(item["query_artist"], "周杰伦")
        self.assertEqual(item["occurrences"], [10.0, 30.0])
        self.assertEqual(item["confidence"], "multi_hit")
        self.assertEqual([c["key"] for c in item["candidates"]], ["netease:186016", "qq:9"])
        self.assertEqual(item["default_key"], "netease:186016")
        self.assertEqual(item["platform_info"]["netease"]["count"], 1)
        self.assertEqual(item["platform_info"]["qq"]["count"], 1)
        job = app_module.JOBS[job_id]
        self.assertTrue(any("去重后识别出 1 首歌" in w for w in job["warnings"]))

    # ------------------------------------------------------------------
    # 审计缺陷回归（D1/D2/D3/D5/D6/D11 均已修复；原 expectedFailure 已移除）
    # ------------------------------------------------------------------
    async def test_audio_single_searches_fifth_and_sixth_extracted_queries(self):
        """缺陷 D1：extract_audio_queries 最多给出 6 个词，build_audio_single_results 只用前 4 个。"""
        job_id = "qa-audio-six-queries"
        self._register_job(job_id, ["qq"])
        report = {
            "source": {"title": "视频标题", "uploader": "UP", "duration_seconds": 200, "tags": [], "bgm_tags": []},
            "clues": [],
            "fingerprint_candidates": [
                {"source": "other", "track_id": "1", "title": "Star", "artist": ""},
                {"source": "other", "track_id": "2", "title": "Moon", "artist": "Singer"},
            ],
            "winner": {"candidate_title": "Earth", "candidate_artist": "Band"},
            "verdict": "VERIFIED_MASTER",
            "suggested_queries": [],
        }
        # extract_audio_queries(report) == ["Star", "Moon", "Moon Singer", "Earth", "Earth Band"]
        calls = []

        async def fake(platform, query, limit=5, platform_errors=None, stats=None):
            calls.append(query)
            if query != "Earth Band":
                _record_stats(stats, 0)
                return []
            raw = [_raw(7, "Earth", "Band")]
            _record_stats(stats, len(raw))
            return [app_module.clean_candidate(item, platform) for item in raw]

        with mock.patch.object(app_module, "recognize_single", new=mock.AsyncMock(return_value=report)), \
             mock.patch.object(app_module, "search_platform", side_effect=fake):
            results, _summary = await app_module.build_audio_single_results(
                job_id, "BV1audit", {"title": "视频标题", "duration": 200}, ["qq"]
            )

        self.assertIn("Earth Band", calls)
        self.assertEqual([c["key"] for c in results[0]["candidates"]], ["qq:7"])

    async def test_manual_search_uses_cleaned_fallback_query(self):
        """缺陷 D2：非严格模式 queries[:1] 丢弃手动搜索专用的去括号/清理备选词。"""
        calls = []
        fake = _fake_search_platform(
            {"像风一样": [_raw(3, "像风一样", "薛之谦")]},
            calls=calls,
        )
        with mock.patch.object(app_module, "search_platform", side_effect=fake):
            response = await app_module.search_api(
                q="像风一样（Live）", limit=8, platforms="qq"
            )

        self.assertIn("像风一样", [query for _platform, query in calls])
        self.assertEqual([c["key"] for c in response["results"]], ["qq:3"])

    async def test_audio_single_keeps_platform_error_from_earlier_query_round(self):
        """缺陷 D3：外层多轮查询复用 details，后一轮成功但 0 候选会覆盖前一轮的平台报错。"""
        job_id = "qa-audio-error-overwrite"
        self._register_job(job_id, ["qq"])
        report = {
            "source": {
                "title": "视频标题",
                "uploader": "UP",
                "duration_seconds": 200,
                "tags": ["发现《第一词》"],
                "bgm_tags": [],
            },
            "clues": [{"source": "评论", "text": "提到第二词", "extracted_queries": ["第二词"]}],
            "fingerprint_candidates": [],
            "winner": {},
            "verdict": "",
            "suggested_queries": [],
        }
        calls = []

        async def fake_qq(query, limit=5):
            calls.append(query)
            if query == "第一词":
                raise RuntimeError("接口风控")
            return []

        with mock.patch.object(app_module, "recognize_single", new=mock.AsyncMock(return_value=report)), \
             mock.patch.object(app_module.qq_client, "search_song", side_effect=fake_qq):
            results, _summary = await app_module.build_audio_single_results(
                job_id, "BV1audit", {"title": "视频标题", "duration": 200}, ["qq"]
            )

        self.assertEqual(calls, ["第一词", "第二词"])
        item = results[0]
        self.assertEqual(item["candidates"], [])
        # 任务级 warnings 仍会提示平台受限，但逐歌 platform_info 应同样保留错误原因，
        # 否则前端 noCandidateReason 会把“搜索受限”误报成“没有搜到结果”。
        self.assertIsNotNone(item["platform_info"]["qq"]["error"])
        self.assertIn("接口风控", item["platform_info"]["qq"]["error"])

    async def test_audio_single_adds_known_ncm_fingerprint_even_when_other_platform_has_hits(self):
        """缺陷 D5：精确网易云指纹只在候选完全为空时才兜底，有其他平台候选时被丢弃。"""
        job_id = "qa-audio-ncm-with-other-hits"
        self._register_job(job_id, ["netease", "qq"])
        report = {
            "source": {
                "title": "视频标题",
                "uploader": "UP",
                "duration_seconds": 200,
                "tags": ["发现《Star》"],
                "bgm_tags": [],
            },
            "clues": [],
            "fingerprint_candidates": [
                {
                    "source": "ncm",
                    "track_id": "186016",
                    "title": "Star",
                    "artist": "Singer",
                    "album": "Album",
                }
            ],
            "winner": {},
            "verdict": "VERIFIED_MASTER",
            "suggested_queries": [],
        }

        async def fake(platform, query, limit=5, platform_errors=None, stats=None):
            if platform == "qq":
                raw = [_raw(5, "Star", "Singer")]
                _record_stats(stats, len(raw))
                return [app_module.clean_candidate(item, platform) for item in raw]
            _record_stats(stats, 0)
            return []

        with mock.patch.object(app_module, "recognize_single", new=mock.AsyncMock(return_value=report)), \
             mock.patch.object(app_module, "search_platform", side_effect=fake):
            results, _summary = await app_module.build_audio_single_results(
                job_id, "BV1audit", {"title": "视频标题", "duration": 200}, ["netease", "qq"]
            )

        keys = [c["key"] for c in results[0]["candidates"]]
        self.assertIn("qq:5", keys)
        self.assertIn("netease:186016", keys)

    async def test_audio_single_searched_query_matches_platform_attempt(self):
        """缺陷 D6：外层写入原始 q，覆盖了 search_all_platforms 记录的实际清洗后查询词。"""
        job_id = "qa-audio-searched-query"
        self._register_job(job_id, ["qq"])
        report = {
            "source": {
                "title": "视频标题",
                "uploader": "UP",
                "duration_seconds": 200,
                "tags": ["发现《Stars_live》"],
                "bgm_tags": [],
            },
            "clues": [],
            "fingerprint_candidates": [],
            "winner": {},
            "verdict": "",
            "suggested_queries": [],
        }
        calls = []

        async def fake(platform, query, limit=5, platform_errors=None, stats=None):
            calls.append(query)
            raw = [_raw(1, "Stars Live", "Singer")]
            _record_stats(stats, len(raw))
            return [app_module.clean_candidate(item, platform) for item in raw]

        with mock.patch.object(app_module, "recognize_single", new=mock.AsyncMock(return_value=report)), \
             mock.patch.object(app_module, "search_platform", side_effect=fake):
            results, _summary = await app_module.build_audio_single_results(
                job_id, "BV1audit", {"title": "视频标题", "duration": 200}, ["qq"]
            )

        self.assertTrue(calls)
        candidate = results[0]["candidates"][0]
        self.assertEqual(candidate["searched_query"], calls[0])

    async def test_malformed_kugou_candidate_does_not_cancel_other_platforms(self):
        """缺陷 D11：clean_candidate 的数值解析在 try 之外，单平台脏数据会击穿 gather。"""
        async def bad_kugou(query, limit=5):
            return [
                {
                    "id": "kg-1",
                    "name": "晴天",
                    "artists": "周杰伦",
                    "album": "",
                    "duration": "03:45",  # 非纯秒数字符串
                    "hash": "kg-1",
                }
            ]

        async def good_qq(query, limit=5):
            return [_raw("qq-1", "晴天", "周杰伦", duration_ms=230000)]

        errors: dict = {}
        with mock.patch.object(app_module.kugou_client, "search_song", side_effect=bad_kugou), \
             mock.patch.object(app_module.qq_client, "search_song", side_effect=good_qq):
            found = await app_module.search_all_platforms(
                "晴天 周杰伦",
                ["kugou", "qq"],
                limit=5,
                platform_errors=errors,
                title="晴天",
                artist="周杰伦",
            )

        self.assertIn("qq:qq-1", [c["key"] for c in found])

    # ------------------------------------------------------------------
    # 后续修复复核（D8/D9/D10/D12/D13）
    # ------------------------------------------------------------------
    async def test_text_swap_adoption_merges_platform_stats_and_errors(self):
        """D12：交换方向被采纳后，默认方向的平台错误与统计仍应保留。"""
        calls = []

        async def fake_search(
            query, platforms, limit=5, platform_errors=None, *,
            title="", artist="", platform_details=None
        ):
            calls.append((title, artist))
            details = platform_details if platform_details is not None else {}
            if title == "卢广仲":
                # 默认方向：QQ 受限，网易云正常但无结果。
                details["qq"] = {"attempted": True, "raw_count": 0, "error": "QQ 音乐：接口风控"}
                details["netease"] = {"attempted": True, "raw_count": 0}
                if platform_errors is not None:
                    platform_errors["qq"] = "QQ 音乐：接口风控"
                return []
            # 交换方向：网易云命中精确候选，QQ 无结果。
            details["qq"] = {"attempted": True, "raw_count": 0}
            details["netease"] = {"attempted": True, "raw_count": 1}
            return [
                app_module.clean_candidate(
                    {"id": 99, "name": "刻在我心底的名字", "artists": "卢广仲", "album": "", "duration_ms": 0},
                    "netease",
                )
            ]

        parsed = {
            "source_label": "视频简介",
            "songs": parse_song_list("[00:00:00]001.卢广仲-刻在我心底的名字"),
        }
        with mock.patch.object(app_module, "search_all_platforms", side_effect=fake_search):
            results = await app_module.build_text_results(
                "qa-d12-merge", parsed, {"title": "t"}, ["qq", "netease"]
            )

        self.assertEqual(
            calls,
            [("卢广仲", "刻在我心底的名字"), ("刻在我心底的名字", "卢广仲")],
        )
        item = results[0]
        self.assertEqual((item["query_title"], item["query_artist"]), ("刻在我心底的名字", "卢广仲"))
        self.assertEqual([c["key"] for c in item["candidates"]], ["netease:99"])
        self.assertEqual(item["platform_info"]["netease"]["raw_count"], 1)
        self.assertIn("接口风控", item["platform_info"]["qq"]["error"] or "")

    async def test_text_rejected_swap_keeps_error_from_retry_direction(self):
        """D12 回归：交换方向未被采纳时，该方向真实发生的平台错误也不应被丢弃。

        默认方向正常返回空列表、交换方向遇到接口风控，最终 platform_info
        仍须显示 QQ 的错误；修复前只在“采纳交换方向”的分支合并 details/errors，
        会把 QQ 误显示成“尝试过但无错误、0 条结果”。
        """
        calls = []

        async def fake_search(
            query, platforms, limit=5, platform_errors=None, *,
            title="", artist="", platform_details=None
        ):
            calls.append((title, artist))
            details = platform_details if platform_details is not None else {}
            if title == "卢广仲":
                details["qq"] = {"attempted": True, "raw_count": 0}
                return []
            details["qq"] = {"attempted": True, "raw_count": 0, "error": "QQ 音乐：接口风控"}
            if platform_errors is not None:
                platform_errors["qq"] = "QQ 音乐：接口风控"
            return []

        parsed = {
            "source_label": "视频简介",
            "songs": parse_song_list("[00:00:00]001.卢广仲-刻在我心底的名字"),
        }
        with mock.patch.object(app_module, "search_all_platforms", side_effect=fake_search):
            results = await app_module.build_text_results(
                "qa-d12-rejected", parsed, {"title": "t"}, ["qq"]
            )

        self.assertEqual(
            calls,
            [("卢广仲", "刻在我心底的名字"), ("刻在我心底的名字", "卢广仲")],
        )
        self.assertEqual(results[0]["candidates"], [])
        self.assertIn("接口风控", results[0]["platform_info"]["qq"]["error"] or "")

    async def test_text_adopted_swap_does_not_report_other_direction_candidate_platform_limited(self):
        """D12 边界回归：另一方向已有平台候选时，该平台不应在最终结果里被误标为受限。

        默认方向 QQ 返回了候选；交换方向 QQ 遇到接口风控、网易云命中并被采纳。
        found_platforms 已按两方向候选并集过滤，因此任务级 warnings 没有 QQ 受限；
        修复前最终 platform_info 只统计被采纳方向的候选，又直接采用合并 details 中
        的 error，导致 QQ 被显示成“0 首、接口风控”；修复后 matched platforms 的
        details.error 会被清除，platform_info 与聚合结果均报告 QQ 无错误。
        """
        calls = []

        async def fake_search(
            query, platforms, limit=5, platform_errors=None, *,
            title="", artist="", platform_details=None
        ):
            calls.append((title, artist))
            details = platform_details if platform_details is not None else {}
            if title == "卢广仲":
                details["qq"] = {"attempted": True, "raw_count": 1}
                return [
                    app_module.clean_candidate(
                        {"id": 7, "name": "刻在我心底的名字", "artists": "卢广仲",
                         "album": "", "duration_ms": 0},
                        "qq",
                    )
                ]
            details["qq"] = {"attempted": True, "raw_count": 0, "error": "QQ 音乐：接口风控"}
            details["netease"] = {"attempted": True, "raw_count": 1}
            if platform_errors is not None:
                platform_errors["qq"] = "QQ 音乐：接口风控"
            return [
                app_module.clean_candidate(
                    {"id": 99, "name": "刻在我心底的名字", "artists": "卢广仲",
                     "album": "", "duration_ms": 0},
                    "netease",
                )
            ]

        parsed = {
            "source_label": "视频简介",
            "songs": parse_song_list("[00:00:00]001.卢广仲-刻在我心底的名字"),
        }
        job_id = "qa-d12-union"
        self._register_job(job_id, ["qq", "netease"])
        with mock.patch.object(app_module, "search_all_platforms", side_effect=fake_search):
            results = await app_module.build_text_results(
                job_id, parsed, {"title": "t"}, ["qq", "netease"]
            )

        self.assertEqual(
            calls,
            [("卢广仲", "刻在我心底的名字"), ("刻在我心底的名字", "卢广仲")],
        )
        self.assertEqual([c["key"] for c in results[0]["candidates"]], ["netease:99"])
        # 任务级 warnings 已经正确：QQ 在默认方向有候选，不应报“平台受限”。
        self.assertFalse(any("接口风控" in w for w in app_module.JOBS[job_id]["warnings"]))
        # 但每首歌的 platform_info 仍把 QQ 标成受限，并被聚合进接口结果。
        self.assertIsNone(results[0]["platform_info"]["qq"]["error"])
        aggregated = app_module.aggregate_platform_info(results, ["qq", "netease"])
        self.assertIsNone(aggregated["qq"]["error"])

    async def test_smart_mode_partial_text_results_warns_without_audio_fallback(self):
        """D8：smart 部分歌曲无候选时保留文字结果并提示，不自动重跑音频。"""

        async def fake_fetch(url_or_text, cookie=None):
            return {
                "bvid": "BV1audit", "aid": 1, "title": "test", "pic": "",
                "desc": "小尖尖 - 韩红\n晴天 - 周杰伦", "owner": "up", "duration": 200,
                "tname": "", "pages": [], "pinned_comment": "", "hot_comments": [],
                "comment_note": "",
            }

        matched = app_module.clean_candidate(
            {"id": 11, "name": "小尖尖", "artists": "韩红", "album": "", "duration_ms": 0}, "qq"
        )

        async def fake_text(job_id, parsed, video, platforms=None):
            self.assertEqual(len(parsed["songs"]), 2)
            return [
                {"index": 1, "query_title": "小尖尖", "query_artist": "韩红", "candidates": [matched]},
                {"index": 2, "query_title": "晴天", "query_artist": "周杰伦", "candidates": []},
            ]

        async def fail_audio(*args, **kwargs):
            raise AssertionError("部分缺候选时不应自动改用音频识别")

        job_id = "qa-d8-partial-smart"
        job = self._register_job(job_id, ["qq"])
        job.update(mode="smart", audio_strategy="auto", status="queued", stage="queued")
        with mock.patch.object(app_module, "fetch_video_info", side_effect=fake_fetch), \
             mock.patch.object(app_module, "build_text_results", side_effect=fake_text), \
             mock.patch.object(app_module, "build_audio_single_results", side_effect=fail_audio), \
             mock.patch.object(app_module, "choose_audio_strategy", side_effect=AssertionError), \
             mock.patch.object(app_module, "save_history"):
            await app_module._execute_job(job_id, time.time(), acquire_slot=False)

        job = app_module.JOBS[job_id]
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["mode_used"], "text")
        self.assertEqual(len(job["songs"]), 2)
        self.assertTrue(
            any("智能模式提示：文字歌单有 1/2 首未匹配到候选" in w for w in job["warnings"]),
            job["warnings"],
        )

    async def test_run_job_queue_wait_does_not_consume_job_timeout(self):
        """D9：任务在信号量排队的时间不计入 480 秒执行超时。"""
        job_id = "qa-d9-queue-timeout"
        job = self._register_job(job_id, ["qq"])
        job.update(status="queued", stage="queued")
        slot = asyncio.Semaphore(1)
        await slot.acquire()
        observed = {}

        async def fake_execute(job_id_arg, started, acquire_slot=True):
            observed["acquire_slot"] = acquire_slot
            observed["wait_after_start"] = time.time() - started
            await asyncio.sleep(0.02)
            app_module.update_job(job_id_arg, status="done", stage="done")

        with mock.patch.object(app_module, "JOB_SEMAPHORE", slot), \
             mock.patch.object(app_module, "JOB_TIMEOUT_SECONDS", 0.1), \
             mock.patch.object(app_module, "_execute_job", side_effect=fake_execute), \
             mock.patch.object(app_module, "save_history"):
            task = asyncio.create_task(app_module._run_job(job_id))
            try:
                await asyncio.sleep(0.2)
                self.assertFalse(task.done(), "排队等待不应触发任务执行超时")
            finally:
                slot.release()
            await task

        self.assertEqual(app_module.JOBS[job_id]["status"], "done")
        self.assertIs(observed.get("acquire_slot"), False)
        self.assertLess(observed.get("wait_after_start", 99.0), 0.08)

    async def test_text_phase_returns_completed_songs_when_inner_budget_expires(self):
        """D10：文字匹配内部预算到期时保留已完成歌曲，未完成项有占位与告警。"""
        job_id = "qa-d10-text-budget"
        self._register_job(job_id, ["qq"])
        parsed = {
            "source_label": "测试歌单",
            "songs": [
                {"title": "小尖尖", "artist": "韩红", "query": "小尖尖 韩红", "time": "00:00", "time_seconds": 0},
                {"title": "晴天", "artist": "周杰伦", "query": "晴天 周杰伦", "time": "00:01", "time_seconds": 1},
            ],
        }

        async def fake_search(
            query, platforms, limit=5, platform_errors=None, *,
            title="", artist="", platform_details=None, **kwargs
        ):
            if title == "小尖尖":
                return [
                    app_module.clean_candidate(
                        {"id": 1, "name": "小尖尖", "artists": "韩红", "album": "", "duration_ms": 0}, "qq"
                    )
                ]
            await asyncio.sleep(2)
            return []

        with mock.patch.object(app_module, "search_all_platforms", side_effect=fake_search):
            results = await app_module.build_text_results(
                job_id, parsed, {"title": "t"}, ["qq"], time_budget_seconds=0.1
            )

        self.assertEqual(len(results), 2)
        self.assertEqual([c["key"] for c in results[0]["candidates"]], ["qq:1"])
        self.assertEqual(results[1]["candidates"], [])
        self.assertIn("超时", results[1]["platform_info"]["qq"]["error"] or "")
        self.assertTrue(
            any("文字歌单匹配达到" in w for w in app_module.JOBS[job_id]["warnings"]),
            app_module.JOBS[job_id]["warnings"],
        )

    async def test_audio_single_continues_after_first_query_fills_many_candidates(self):
        """D13：首个查询词凑满 15 个跨平台候选后仍继续尝试后续指纹/赢家词。"""
        job_id = "qa-d13-no-early-break"
        self._register_job(job_id, ["qq", "netease", "kugou"])
        report = {
            "source": {
                "title": "视频标题",
                "uploader": "UP",
                "duration_seconds": 200,
                "tags": ["发现《第一词》"],
                "bgm_tags": [],
            },
            "clues": [{"source": "评论", "text": "提到第二词", "extracted_queries": ["第二词"]}],
            "fingerprint_candidates": [],
            "winner": {},
            "verdict": "",
            "suggested_queries": [],
        }
        calls = []

        async def fake(platform, query, limit=5, platform_errors=None, stats=None):
            calls.append((platform, query))
            if query == "第一词":
                raw = [_raw(i, f"第一词版本{i}", "翻唱歌手") for i in range(1, 16)]
            elif query == "第二词":
                raw = [_raw(99, "第二词", "原唱歌手")]
            else:
                raw = []
            _record_stats(stats, len(raw))
            return [app_module.clean_candidate(item, platform) for item in raw]

        with mock.patch.object(app_module, "recognize_single", new=mock.AsyncMock(return_value=report)), \
             mock.patch.object(app_module, "search_platform", side_effect=fake):
            results, _summary = await app_module.build_audio_single_results(
                job_id, "BV1audit", {"title": "视频标题", "duration": 200},
                ["qq", "netease", "kugou"],
            )

        self.assertIn(("qq", "第二词"), calls)
        self.assertIn("qq:99", [c["key"] for c in results[0]["candidates"]])


if __name__ == "__main__":
    unittest.main()
