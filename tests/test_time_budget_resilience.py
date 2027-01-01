"""时间预算与保存端点的离线回归测试。"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app as app_module  # noqa: E402


def _audio_job(job_id: str) -> dict:
    return {
        "id": job_id,
        "status": "running",
        "stage": "queued",
        "progress": 0,
        "message": "",
        "warnings": [],
    }


class AudioMatchBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_matching_budget_preserves_completed_and_marks_unfinished(self) -> None:
        job_id = "test-audio-match-budget"
        app_module.JOBS[job_id] = _audio_job(job_id)
        raw = {
            "entries": [
                {"title": "Song A", "artist": "Artist X", "engine": "ncm", "url": "https://music.163.com/song?id=1", "start_seconds": 0.0, "end_seconds": 12.0, "confidence": "single_hit"},
                {"title": "Song B", "artist": "Artist Y", "engine": "ncm", "url": "https://music.163.com/song?id=2", "start_seconds": 30.0, "end_seconds": 42.0, "confidence": "single_hit"},
            ],
            "failed_segments": 0,
            "total_segments": 2,
            "scanned_segments": 2,
            "hit_segments": 2,
            "stopped_early": False,
        }
        plan = {
            "max_segments": 2,
            "segment_count": 2,
            "step_seconds": 35.0,
            "window_seconds": 12.0,
            "fingerprint_window_seconds": 12.0,
            "is_long": False,
        }

        async def fake_search(query, platforms, limit=4, **kwargs):
            if query.startswith("Song A"):
                return [{
                    "platform": "qq",
                    "key": "qq:101",
                    "track_id": "101",
                    "id": "101",
                    "name": "Song A",
                    "title": "Song A",
                    "artists": "Artist X",
                }]
            await asyncio.sleep(30)
            return []

        try:
            with mock.patch.object(app_module, "recognize_tracklist", new=mock.AsyncMock(return_value=raw)), \
                    mock.patch.object(app_module, "search_all_platforms", side_effect=fake_search):
                results = await app_module.build_audio_tracklist_results(
                    job_id,
                    "BVtest",
                    {"duration": 70.0},
                    2,
                    ["qq"],
                    plan=plan,
                    time_budget_seconds=0.2,
                )
            job = app_module.JOBS.pop(job_id)
        finally:
            app_module.JOBS.pop(job_id, None)

        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["query_title"], "Song A")
        self.assertEqual(len(results[0]["candidates"]), 1)
        self.assertEqual(results[0]["default_key"], "qq:101")
        pending = results[1]
        self.assertEqual(pending["query_title"], "Song B")
        self.assertEqual(pending["candidates"], [])
        self.assertIsNone(pending["default_key"])
        self.assertEqual(pending["recognized_by"], "audio_tracklist")
        self.assertIn("时间上限", pending["platform_info"]["qq"]["error"])
        self.assertTrue(any("音频匹配达到" in note for note in job["warnings"]), job["warnings"])
        self.assertTrue(any("1 首" in note for note in job["warnings"]), job["warnings"])


class SaveNoTotalTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_netease_save_is_not_wrapped_in_total_timeout(self) -> None:
        req = app_module.SaveRequest(
            platform="netease", track_ids=["1"], new_playlist_name="测试歌单"
        )

        async def fake_status():
            return {"logged_in": True}

        async def fake_create(name, ids, cover_bytes, cover_type):
            return {"playlist_id": 123, "url": "https://music.163.com/#/playlist?id=123", "added_count": 1}

        async def forbidden_wait_for(*args, **kwargs):
            raise AssertionError("保存端点不应再使用总超时包裹整个不可幂等写流程")

        with mock.patch.object(app_module.ncm_client, "get_login_status", side_effect=fake_status), \
                mock.patch.object(app_module.ncm_client, "create_playlist", side_effect=fake_create), \
                mock.patch.object(app_module.asyncio, "wait_for", side_effect=forbidden_wait_for):
            result = await app_module.netease_save(req)
        self.assertEqual(result["playlist_id"], 123)

    async def test_qq_and_kugou_save_are_not_wrapped_in_total_timeout(self) -> None:
        async def forbidden_wait_for(*args, **kwargs):
            raise AssertionError("保存端点不应再使用总超时包裹整个不可幂等写流程")

        qq_req = app_module.SaveRequest(
            platform="qq",
            tracks=[{"platform": "qq", "name": "Song", "artists": "A", "track_id": "101"}],
            new_playlist_name="测试歌单",
        )
        qq_result = {
            "platform": "qq",
            "playlist_id": "123",
            "playlist_name": "测试歌单",
            "added_count": 1,
            "matched_count": 1,
            "unmatched": [],
            "add_error": None,
            "url": "https://y.qq.com/n/ryqq/playlist/123",
            "verified": True,
        }
        with mock.patch.object(app_module.qq_client, "save_tracks", new=mock.AsyncMock(return_value=qq_result)) as qq_mock, \
                mock.patch.object(app_module.asyncio, "wait_for", side_effect=forbidden_wait_for):
            self.assertEqual(await app_module.qq_save(qq_req), qq_result)
        qq_mock.assert_awaited_once()

        kg_req = app_module.SaveRequest(
            platform="kugou",
            tracks=[{"platform": "kugou", "name": "Song", "artists": "A", "track_id": "a" * 32}],
            new_playlist_name="测试歌单",
        )
        kg_result = {
            "platform": "kugou",
            "playlist_id": "456",
            "playlist_name": "测试歌单",
            "added_count": 1,
            "matched_count": 1,
            "unmatched": [],
            "add_error": None,
            "url": None,
        }
        with mock.patch.object(app_module.kugou_client, "save_tracks", new=mock.AsyncMock(return_value=kg_result)) as kg_mock, \
                mock.patch.object(app_module.asyncio, "wait_for", side_effect=forbidden_wait_for):
            self.assertEqual(await app_module.kugou_save(kg_req), kg_result)
        kg_mock.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
