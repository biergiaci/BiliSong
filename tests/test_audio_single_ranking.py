"""音频单曲识曲：按最可信的识曲目标对跨平台搜索结果重排。

回归背景：听歌识曲会用多轮提取词搜平台，先搜到的是弱线索（例如纯歌名）。
旧实现按平台返回顺序追加候选，导致同名翻唱可能排在原唱前并成为默认结果。
修复后按 winner / 网易云精确指纹给出的目标歌名歌手做稳定排序，不丢弃候选，
且已知的网易云精确指纹候选仍保持首位。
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

if "app" not in sys.modules:
    _TEMP_DATA = tempfile.mkdtemp(prefix="bilisong-audio-ranking-")
    os.environ.setdefault("BILISONG_DATA", _TEMP_DATA)
    atexit.register(shutil.rmtree, _TEMP_DATA, ignore_errors=True)

import app as app_module  # noqa: E402


def _raw(cid, name, artists="", **extra):
    item = {"id": cid, "name": name, "artists": artists, "album": "", "duration_ms": 0}
    item.update(extra)
    return item


def _record_stats(stats, raw_count):
    if stats is not None:
        stats["attempted"] = True
        stats["raw_count"] = int(stats.get("raw_count") or 0) + raw_count


class AudioSingleRankingTests(unittest.IsolatedAsyncioTestCase):
    def _register_job(self, job_id, platforms="qq"):
        job = {
            "id": job_id,
            "created_at": "2027-01-01 12:00:00",
            "input": "BV1rank",
            "bvid": "BV1rank",
            "mode": "audio",
            "scan": "quick",
            "audio_strategy": "single",
            "max_segments": 0,
            "platforms": list(platforms),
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

    async def test_winner_target_ranks_original_artist_before_earlier_cover(self):
        job_id = "audio-rank-cover"
        self._register_job(job_id)
        report = {
            "source": {"title": "视频", "uploader": "UP", "duration_seconds": 200, "tags": [], "bgm_tags": []},
            "clues": [],
            "fingerprint_candidates": [],
            "winner": {"candidate_title": "Earth", "candidate_artist": "Band"},
            "verdict": "VERIFIED_MASTER",
            "suggested_queries": [],
        }
        calls = []

        async def fake(platform, query, limit=5, platform_errors=None, stats=None):
            calls.append(query)
            if query == "Earth":
                raw = [_raw(1, "Earth", "Some Other"), _raw(2, "Earth", "Band")]
            else:
                raw = []
            _record_stats(stats, len(raw))
            return [app_module.clean_candidate(item, platform) for item in raw]

        with mock.patch.object(app_module, "recognize_single", new=mock.AsyncMock(return_value=report)), \
             mock.patch.object(app_module, "search_platform", side_effect=fake):
            results, _summary = await app_module.build_audio_single_results(
                job_id, "BV1rank", {"title": "视频", "duration": 200}, ["qq"]
            )

        self.assertEqual(calls, ["Earth", "Earth Band"])
        self.assertEqual([c["key"] for c in results[0]["candidates"]], ["qq:2", "qq:1"])
        self.assertEqual(results[0]["default_key"], "qq:2")

    async def test_unrelated_candidates_are_kept_after_relevant_ones(self):
        job_id = "audio-rank-no-loss"
        self._register_job(job_id)
        report = {
            "source": {"title": "视频", "uploader": "UP", "duration_seconds": 200, "tags": [], "bgm_tags": []},
            "clues": [],
            "fingerprint_candidates": [],
            "winner": {"candidate_title": "Earth", "candidate_artist": "Band"},
            "verdict": "VERIFIED_MASTER",
            "suggested_queries": [],
        }

        async def fake(platform, query, limit=5, platform_errors=None, stats=None):
            if query == "Earth":
                raw = [
                    _raw(3, "Moon", "Someone"),
                    _raw(1, "Earth", "Some Other"),
                    _raw(2, "Earth", "Band"),
                ]
            else:
                raw = []
            _record_stats(stats, len(raw))
            return [app_module.clean_candidate(item, platform) for item in raw]

        with mock.patch.object(app_module, "recognize_single", new=mock.AsyncMock(return_value=report)), \
             mock.patch.object(app_module, "search_platform", side_effect=fake):
            results, _summary = await app_module.build_audio_single_results(
                job_id, "BV1rank", {"title": "视频", "duration": 200}, ["qq"]
            )

        self.assertEqual([c["key"] for c in results[0]["candidates"]], ["qq:2", "qq:1", "qq:3"])
        self.assertEqual(results[0]["default_key"], "qq:2")

    async def test_exact_ncm_fingerprint_stays_first_above_sorted_platform_candidates(self):
        job_id = "audio-rank-exact-ncm"
        self._register_job(job_id, ["netease", "qq"])
        report = {
            "source": {"title": "视频", "uploader": "UP", "duration_seconds": 200, "tags": [], "bgm_tags": []},
            "clues": [],
            "fingerprint_candidates": [
                {"source": "ncm", "track_id": "9", "title": "Earth", "artist": "Band", "album": "", "duration_ms": 0}
            ],
            "winner": {"candidate_title": "Earth", "candidate_artist": "Band"},
            "verdict": "VERIFIED_MASTER",
            "suggested_queries": [],
        }

        async def fake(platform, query, limit=5, platform_errors=None, stats=None):
            if platform == "qq" and query == "Earth":
                raw = [_raw(1, "Earth", "Some Other"), _raw(2, "Earth", "Band")]
            else:
                raw = []
            _record_stats(stats, len(raw))
            return [app_module.clean_candidate(item, platform) for item in raw]

        with mock.patch.object(app_module, "recognize_single", new=mock.AsyncMock(return_value=report)), \
             mock.patch.object(app_module, "search_platform", side_effect=fake):
            results, _summary = await app_module.build_audio_single_results(
                job_id, "BV1rank", {"title": "视频", "duration": 200}, ["netease", "qq"]
            )

        self.assertEqual(
            [c["key"] for c in results[0]["candidates"]],
            ["netease:9", "qq:2", "qq:1"],
        )
        self.assertEqual(results[0]["default_key"], "netease:9")

    async def test_placeholder_winner_artist_uses_ncm_artist_for_ranking(self):
        job_id = "audio-rank-placeholder-winner"
        self._register_job(job_id)
        report = {
            "source": {"title": "视频", "uploader": "UP", "duration_seconds": 200, "tags": [], "bgm_tags": []},
            "clues": [],
            "fingerprint_candidates": [
                {"source": "ncm", "track_id": "9", "title": "Earth", "artist": "Band", "album": "", "duration_ms": 0}
            ],
            "winner": {"candidate_title": "Earth", "candidate_artist": "未知歌手"},
            "verdict": "VERIFIED_MASTER",
            "suggested_queries": [],
        }

        async def fake(platform, query, limit=5, platform_errors=None, stats=None):
            if platform == "qq" and query == "Earth":
                raw = [_raw(1, "Earth", "Some Other"), _raw(2, "Earth", "Band")]
            else:
                raw = []
            _record_stats(stats, len(raw))
            return [app_module.clean_candidate(item, platform) for item in raw]

        with mock.patch.object(app_module, "recognize_single", new=mock.AsyncMock(return_value=report)), \
             mock.patch.object(app_module, "search_platform", side_effect=fake):
            results, _summary = await app_module.build_audio_single_results(
                job_id, "BV1rank", {"title": "视频", "duration": 200}, ["netease", "qq"]
            )

        keys = [c["key"] for c in results[0]["candidates"]]
        self.assertLess(keys.index("qq:2"), keys.index("qq:1"))
        self.assertEqual(keys[0], "netease:9")


if __name__ == "__main__":
    unittest.main()
