"""智能模式：文字歌单未匹配到候选时自动改用音频识别兜底（离线，不访问外网）。"""

from __future__ import annotations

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

if "app" not in sys.modules:
    _TEMP_DATA = tempfile.mkdtemp(prefix="bilisong-smart-fallback-")
    os.environ.setdefault("BILISONG_DATA", _TEMP_DATA)
    atexit.register(shutil.rmtree, _TEMP_DATA, ignore_errors=True)

import app as app_module  # noqa: E402


def _new_job(job_id: str) -> dict:
    return {
        "id": job_id,
        "created_at": "2026-12-28 20:00:00",
        "input": "BV1wZG8zuETq",
        "bvid": "BV1wZG8zuETq",
        "mode": "smart",
        "scan": "quick",
        "audio_strategy": "auto",
        "max_segments": 0,
        "platforms": ["qq"],
        "status": "queued",
        "stage": "queued",
        "progress": 0,
        "message": "",
        "video": None,
        "songs": [],
        "warnings": [],
        "error": None,
    }


class SmartFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_smart_mode_falls_back_to_audio_when_text_has_no_candidates(self) -> None:
        async def fake_fetch(url_or_text, cookie=None):
            return {
                "bvid": "BV1wZG8zuETq", "aid": 1, "title": "test", "pic": "", "desc": "小尖尖 - 韩红",
                "owner": "up", "duration": 200, "tname": "", "pages": [], "pinned_comment": "",
                "hot_comments": [], "comment_note": "",
            }

        async def fake_text(job_id, parsed, video, platforms=None):
            return [{"index": 1, "query_title": "小尖尖", "query_artist": "韩红", "candidates": []}]

        audio_item = {
            "index": 1, "query_title": "小尖尖", "query_artist": "韩红",
            "recognized_by": "audio_single",
            "candidates": [app_module.clean_candidate({"id": 22, "name": "小尖尖", "artists": "韩红/薛之谦", "album": "", "duration_ms": 0}, "qq")],
        }

        async def fake_audio(job_id, target, video, platforms=None):
            return [audio_item], {"verdict": "", "winner": {}, "queries": ["小尖尖"], "evidence": [], "source": {}}

        job_id = "smartfallback1"
        app_module.JOBS[job_id] = _new_job(job_id)
        with mock.patch.object(app_module, "fetch_video_info", side_effect=fake_fetch), \
             mock.patch.object(app_module, "build_text_results", side_effect=fake_text), \
             mock.patch.object(app_module, "build_audio_single_results", side_effect=fake_audio), \
             mock.patch.object(app_module, "choose_audio_strategy", return_value="single"), \
             mock.patch.object(app_module, "save_history"):
            await app_module._execute_job(job_id, time.time())
        job = app_module.JOBS.pop(job_id)
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["mode_used"], "audio")
        self.assertEqual(job["songs"], [audio_item])
        self.assertTrue(any("自动改用音频识别兜底" in w for w in job["warnings"]))

    async def test_text_mode_without_candidates_does_not_run_audio(self) -> None:
        async def fake_fetch(url_or_text, cookie=None):
            return {
                "bvid": "BV1wZG8zuETq", "aid": 1, "title": "test", "pic": "", "desc": "小尖尖 - 韩红",
                "owner": "up", "duration": 200, "tname": "", "pages": [], "pinned_comment": "",
                "hot_comments": [], "comment_note": "",
            }

        async def fake_text(job_id, parsed, video, platforms=None):
            return [{"index": 1, "query_title": "小尖尖", "query_artist": "韩红", "candidates": []}]

        async def fail_audio(*args, **kwargs):
            raise AssertionError("text 模式不应自动调用音频识别")

        job_id = "textnofallback"
        job = _new_job(job_id)
        job["mode"] = "text"
        app_module.JOBS[job_id] = job
        with mock.patch.object(app_module, "fetch_video_info", side_effect=fake_fetch), \
             mock.patch.object(app_module, "build_text_results", side_effect=fake_text), \
             mock.patch.object(app_module, "build_audio_single_results", side_effect=fail_audio), \
             mock.patch.object(app_module, "save_history"):
            await app_module._execute_job(job_id, time.time())
        job = app_module.JOBS.pop(job_id)
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["mode_used"], "text")

    async def test_smart_mode_keeps_text_results_when_audio_fallback_fails(self) -> None:
        async def fake_fetch(url_or_text, cookie=None):
            return {
                "bvid": "BV1wZG8zuETq", "aid": 1, "title": "test", "pic": "", "desc": "小尖尖 - 韩红",
                "owner": "up", "duration": 200, "tname": "", "pages": [], "pinned_comment": "",
                "hot_comments": [], "comment_note": "",
            }

        text_items = [{"index": 1, "query_title": "小尖尖", "query_artist": "韩红", "candidates": []}]

        async def fake_text(job_id, parsed, video, platforms=None):
            return list(text_items)

        async def fail_audio(job_id, target, video, platforms=None):
            raise RuntimeError("下载音频失败: 模拟网络错误")

        job_id = "smartfallbackfail"
        app_module.JOBS[job_id] = _new_job(job_id)
        with mock.patch.object(app_module, "fetch_video_info", side_effect=fake_fetch), \
             mock.patch.object(app_module, "build_text_results", side_effect=fake_text), \
             mock.patch.object(app_module, "build_audio_single_results", side_effect=fail_audio), \
             mock.patch.object(app_module, "choose_audio_strategy", return_value="single"), \
             mock.patch.object(app_module, "save_history"):
            await app_module._execute_job(job_id, time.time())
        job = app_module.JOBS.pop(job_id)
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["mode_used"], "text")
        self.assertEqual(job["songs"], text_items)
        self.assertTrue(any("音频兜底识别失败" in w for w in job["warnings"]))


if __name__ == "__main__":
    unittest.main()
