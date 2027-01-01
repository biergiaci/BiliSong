"""桌面音频识别降级链路与网易云搜索风控的离线单元测试（不访问外网）。"""

from __future__ import annotations

import asyncio
import atexit
import builtins
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if "app" not in sys.modules:
    _TEMP_DATA = tempfile.mkdtemp(prefix="bilisong-audio-extra-")
    os.environ.setdefault("BILISONG_DATA", _TEMP_DATA)
    atexit.register(shutil.rmtree, _TEMP_DATA, ignore_errors=True)

import httpx  # noqa: E402
from backend import mobile_recognizer, netease, recognizer  # noqa: E402


class _Report:
    def __init__(self, data: dict) -> None:
        self._data = data

    def to_dict(self) -> dict:
        return dict(self._data)


def _resona_report(verdict: str = "UNIDENTIFIED", **overrides) -> dict:
    data = {
        "verdict": verdict,
        "winner": {},
        "source": {
            "title": "mock video",
            "uploader": "up",
            "duration_seconds": 600.0,
            "tags": [],
            "bgm_tags": [],
        },
        "clues": [],
        "fingerprint_candidates": [],
        "suggested_queries": [],
    }
    data.update(overrides)
    return data


def _ncm_match_report() -> dict:
    return {
        "verdict": "MATCH_FOUND",
        "winner": {
            "candidate_title": "晴天",
            "candidate_artist": "周杰伦",
            "candidate_url": "https://music.163.com/#/song?id=186016",
            "summary": "网易云音频指纹命中",
            "confidence": "ncm",
        },
        "source": {"title": "mock video", "uploader": "up", "duration_seconds": 600.0, "tags": [], "bgm_tags": []},
        "clues": [],
        "fingerprint_candidates": [
            {
                "source": "ncm",
                "title": "晴天",
                "artist": "周杰伦",
                "album": "",
                "track_id": "186016",
                "url": "https://music.163.com/#/song?id=186016",
                "plausibility_note": "网易云音频指纹",
            }
        ],
        "suggested_queries": ["晴天 周杰伦"],
        "windows_scanned": 1,
        "window_errors": [],
    }


def _ncm_mobile_tracklist() -> dict:
    return {
        "source": {"title": "mock video", "uploader": "up", "duration_seconds": 600.0, "tags": [], "bgm_tags": []},
        "entries": [
            {
                "start_seconds": 0.0,
                "end_seconds": 12.0,
                "title": "晴天",
                "artist": "周杰伦",
                "engine": "ncm",
                "url": "https://music.163.com/#/song?id=186016",
                "confidence": "single_hit",
            }
        ],
        "failed_segments": 0,
        "total_segments": 6,
        "scanned_segments": 6,
        "hit_segments": 1,
        "stopped_early": False,
        "rate_limited": False,
        "segment_errors": [],
    }


def _song(song_id: int = 186016, name: str = "晴天", artist: str = "周杰伦") -> dict:
    return {
        "id": song_id,
        "name": name,
        "ar": [{"name": artist}],
        "al": {"name": "叶惠美"},
        "dt": 269000,
        "fee": 1,
    }


class SingleRecognitionFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_uses_ncm_when_resona_has_no_match(self) -> None:
        run_pipeline = mock.AsyncMock(return_value=_Report(_resona_report()))
        ncm = mock.AsyncMock(return_value=_ncm_match_report())
        progress: list[str] = []
        with mock.patch.object(recognizer, "_load_resona", return_value=(run_pipeline, None)), \
             mock.patch("backend.mobile_recognizer.recognize_single", new=ncm):
            raw = await recognizer.recognize_single("BVtest", on_progress=progress.append)
        self.assertEqual(raw["verdict"], "MATCH_FOUND")
        self.assertEqual(raw["winner"]["candidate_title"], "晴天")
        run_pipeline.assert_awaited_once()
        ncm.assert_awaited_once()
        self.assertTrue(any("网易云音频指纹" in msg for msg in progress), progress)

    async def test_single_stops_after_strong_resona_match(self) -> None:
        confirmed = _resona_report(
            "VERIFIED_MASTER",
            winner={"candidate_title": "晴天", "candidate_artist": "周杰伦", "summary": "波形一致"},
        )
        run_pipeline = mock.AsyncMock(return_value=_Report(confirmed))
        ncm = mock.AsyncMock(return_value=_ncm_match_report())
        with mock.patch.object(recognizer, "_load_resona", return_value=(run_pipeline, None)), \
             mock.patch("backend.mobile_recognizer.recognize_single", new=ncm):
            raw = await recognizer.recognize_single("BVtest")
        self.assertEqual(raw["verdict"], "VERIFIED_MASTER")
        ncm.assert_not_awaited()

    async def test_single_retries_with_fallback_download_and_cleans_tempdir(self) -> None:
        temp_root = Path(tempfile.mkdtemp(prefix="bilisong-audio-test-"))
        workdir = temp_root / "work"
        workdir.mkdir()
        audio_path = workdir / "audio.m4a"
        audio_path.write_bytes(b"fake-audio")
        confirmed = _resona_report(
            "VERIFIED_MASTER",
            winner={"candidate_title": "晴天", "candidate_artist": "周杰伦"},
        )
        run_pipeline = mock.AsyncMock(side_effect=[RuntimeError("下载音频失败: CDN 超时"), _Report(confirmed)])
        download = mock.AsyncMock(return_value=(str(audio_path), str(workdir), {"title": "视频标题", "owner": "UP主", "duration": 600.0}))
        ncm = mock.AsyncMock(return_value=_ncm_match_report())
        progress: list[str] = []
        try:
            with mock.patch.object(recognizer, "_load_resona", return_value=(run_pipeline, None)), \
                 mock.patch.object(recognizer, "_download_audio_fallback", new=download), \
                 mock.patch("backend.mobile_recognizer.recognize_single", new=ncm):
                raw = await recognizer.recognize_single("BVtest", on_progress=progress.append)
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)
        self.assertEqual(raw["verdict"], "VERIFIED_MASTER")
        self.assertEqual(raw["source"]["title"], "视频标题")
        self.assertEqual(raw["source"]["uploader"], "UP主")
        self.assertEqual(run_pipeline.await_args_list[1].args[0], str(audio_path))
        self.assertFalse(workdir.exists())
        ncm.assert_not_awaited()
        self.assertTrue(any("备用下载链路" in msg for msg in progress), progress)

    async def test_single_falls_through_to_ncm_when_local_resona_stays_unidentified(self) -> None:
        temp_root = Path(tempfile.mkdtemp(prefix="bilisong-audio-test-"))
        workdir = temp_root / "work"
        workdir.mkdir()
        audio_path = workdir / "audio.m4a"
        audio_path.write_bytes(b"fake-audio")
        run_pipeline = mock.AsyncMock(
            side_effect=[RuntimeError("下载音频失败"), _Report(_resona_report("UNIDENTIFIED"))]
        )
        download = mock.AsyncMock(return_value=(str(audio_path), str(workdir), {"title": "视频标题", "owner": "UP主", "duration": 600.0}))
        ncm = mock.AsyncMock(return_value=_ncm_match_report())
        try:
            with mock.patch.object(recognizer, "_load_resona", return_value=(run_pipeline, None)), \
                 mock.patch.object(recognizer, "_download_audio_fallback", new=download), \
                 mock.patch("backend.mobile_recognizer.recognize_single", new=ncm):
                raw = await recognizer.recognize_single("BVtest")
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)
        self.assertEqual(raw["verdict"], "MATCH_FOUND")
        self.assertEqual(run_pipeline.await_count, 2)
        ncm.assert_awaited_once()
        self.assertFalse(workdir.exists())

    async def test_single_keeps_resona_clues_when_ncm_finds_nothing(self) -> None:
        weak = _resona_report(
            "CLUES_FOUND",
            fingerprint_candidates=[{"source": "shazam", "title": "七里香", "artist": "周杰伦"}],
            clues=[{"source": "弹幕", "text": "有人听出是七里香吗"}],
        )
        run_pipeline = mock.AsyncMock(return_value=_Report(weak))
        ncm = mock.AsyncMock(
            return_value={
                "verdict": "NO_MATCH",
                "winner": {},
                "source": {"title": "mock video", "uploader": "up", "duration_seconds": 600.0, "tags": [], "bgm_tags": []},
                "clues": [],
                "fingerprint_candidates": [],
                "suggested_queries": [],
                "windows_scanned": 4,
                "window_errors": [],
            }
        )
        with mock.patch.object(recognizer, "_load_resona", return_value=(run_pipeline, None)), \
             mock.patch("backend.mobile_recognizer.recognize_single", new=ncm):
            raw = await recognizer.recognize_single("BVtest")
        ncm.assert_awaited_once()
        self.assertEqual(raw["verdict"], "CLUES_FOUND")
        self.assertEqual(raw["fingerprint_candidates"][0]["title"], "七里香")

    async def test_single_keeps_resona_clues_when_ncm_is_rate_limited(self) -> None:
        weak = _resona_report("CLUES_FOUND", clues=[{"source": "弹幕", "text": "BGM 是七里香"}])
        run_pipeline = mock.AsyncMock(return_value=_Report(weak))
        ncm = mock.AsyncMock(
            return_value={
                "verdict": "NO_MATCH",
                "winner": {},
                "source": {"title": "mock video", "uploader": "up", "duration_seconds": 600.0, "tags": [], "bgm_tags": []},
                "clues": [],
                "fingerprint_candidates": [],
                "suggested_queries": [],
                "windows_scanned": 1,
                "window_errors": ["限流"],
                "rate_limited": True,
            }
        )
        progress: list[str] = []
        with mock.patch.object(recognizer, "_load_resona", return_value=(run_pipeline, None)), \
             mock.patch("backend.mobile_recognizer.recognize_single", new=ncm):
            raw = await recognizer.recognize_single("BVtest", on_progress=progress.append)
        self.assertEqual(raw["verdict"], "CLUES_FOUND")
        self.assertTrue(any("限流" in msg for msg in progress), progress)

    async def test_single_passes_through_rate_limited_flag_when_no_clues(self) -> None:
        run_pipeline = mock.AsyncMock(return_value=_Report(_resona_report("NO_MATCH")))
        ncm = mock.AsyncMock(
            return_value={
                "verdict": "NO_MATCH",
                "winner": {},
                "source": {"title": "mock video", "uploader": "up", "duration_seconds": 600.0, "tags": [], "bgm_tags": []},
                "clues": [],
                "fingerprint_candidates": [],
                "suggested_queries": [],
                "windows_scanned": 1,
                "window_errors": ["限流"],
                "rate_limited": True,
            }
        )
        with mock.patch.object(recognizer, "_load_resona", return_value=(run_pipeline, None)), \
             mock.patch("backend.mobile_recognizer.recognize_single", new=ncm):
            raw = await recognizer.recognize_single("BVtest")
        self.assertEqual(raw["verdict"], "NO_MATCH")
        self.assertTrue(raw["rate_limited"])

    async def test_single_keeps_weak_resona_report_when_ncm_raises(self) -> None:
        weak = _resona_report("CLUES_FOUND", clues=[{"source": "弹幕", "text": "BGM 是七里香"}])
        run_pipeline = mock.AsyncMock(return_value=_Report(weak))
        ncm = mock.AsyncMock(side_effect=RuntimeError("网易云指纹接口异常"))
        with mock.patch.object(recognizer, "_load_resona", return_value=(run_pipeline, None)), \
             mock.patch("backend.mobile_recognizer.recognize_single", new=ncm):
            raw = await recognizer.recognize_single("BVtest")
        self.assertEqual(raw["verdict"], "CLUES_FOUND")
        self.assertEqual(raw["clues"][0]["text"], "BGM 是七里香")

    async def test_single_error_message_distinguishes_each_stage(self) -> None:
        run_pipeline = mock.AsyncMock(side_effect=RuntimeError("官方下载失败"))
        download = mock.AsyncMock(side_effect=RuntimeError("备用节点不可达"))
        ncm = mock.AsyncMock(side_effect=RuntimeError("网易云指纹失败"))
        with mock.patch.object(recognizer, "_load_resona", return_value=(run_pipeline, None)), \
             mock.patch.object(recognizer, "_download_audio_fallback", new=download), \
             mock.patch("backend.mobile_recognizer.recognize_single", new=ncm):
            with self.assertRaises(RuntimeError) as caught:
                await recognizer.recognize_single("BVtest")
        message = str(caught.exception)
        self.assertIn("音频识别失败", message)
        self.assertIn("官方识曲链路失败", message)
        self.assertIn("备用下载失败", message)
        self.assertIn("网易云指纹兜底失败", message)
        self.assertNotIn("音频获取失败", message)

    async def test_single_reports_engine_load_failure_then_uses_ncm(self) -> None:
        ncm = mock.AsyncMock(return_value=_ncm_match_report())
        progress: list[str] = []
        with mock.patch.object(recognizer, "_load_resona", side_effect=ImportError("No module named 'resona'")), \
             mock.patch("backend.mobile_recognizer.recognize_single", new=ncm):
            raw = await recognizer.recognize_single("BVtest", on_progress=progress.append)
        self.assertEqual(raw["verdict"], "MATCH_FOUND")
        self.assertTrue(any("识曲引擎不可用" in msg for msg in progress), progress)

    async def test_single_cancellation_is_not_swallowed(self) -> None:
        run_pipeline = mock.AsyncMock(side_effect=asyncio.CancelledError())
        ncm = mock.AsyncMock(return_value=_ncm_match_report())
        with mock.patch.object(recognizer, "_load_resona", return_value=(run_pipeline, None)), \
             mock.patch("backend.mobile_recognizer.recognize_single", new=ncm):
            with self.assertRaises(asyncio.CancelledError):
                await recognizer.recognize_single("BVtest")
        ncm.assert_not_awaited()

    async def test_single_progress_callback_failure_does_not_abort_recognition(self) -> None:
        def broken_progress(_msg: str) -> None:
            raise RuntimeError("UI 已关闭")

        run_pipeline = mock.AsyncMock(return_value=_Report(_resona_report("NO_MATCH")))
        ncm = mock.AsyncMock(return_value=_ncm_match_report())
        with mock.patch.object(recognizer, "_load_resona", return_value=(run_pipeline, None)), \
             mock.patch("backend.mobile_recognizer.recognize_single", new=ncm):
            raw = await recognizer.recognize_single("BVtest", on_progress=broken_progress)
        self.assertEqual(raw["verdict"], "MATCH_FOUND")


class TracklistRecognitionFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_short_tracklist_uses_ncm_when_resona_has_no_entries(self) -> None:
        fake_build = mock.AsyncMock(return_value=({"title": "短视频", "duration": 600.0, "tags": []}, []))
        ncm_raw = _ncm_mobile_tracklist()
        ncm = mock.AsyncMock(return_value=ncm_raw)
        progress: list[str] = []
        with mock.patch.object(recognizer, "_load_resona", return_value=(None, fake_build)), \
             mock.patch("backend.mobile_recognizer.recognize_tracklist", new=ncm):
            raw = await recognizer.recognize_tracklist(
                "BVtest",
                max_segments=6,
                step_seconds=117.6,
                window_seconds=12.0,
                time_budget_seconds=120.0,
                on_progress=progress.append,
            )
        self.assertEqual(raw["entries"][0]["title"], "晴天")
        self.assertEqual(raw["scanned_segments"], 6)
        kwargs = ncm.await_args.kwargs
        self.assertEqual(kwargs["max_segments"], 6)
        self.assertEqual(kwargs["step_seconds"], 117.6)
        self.assertEqual(kwargs["window_seconds"], 12.0)
        self.assertIsNotNone(kwargs["time_budget_seconds"])
        self.assertGreater(kwargs["time_budget_seconds"], 115.0)
        self.assertLessEqual(kwargs["time_budget_seconds"], 120.0)
        self.assertTrue(any("网易云音频指纹兜底" in msg for msg in progress), progress)

    async def test_tracklist_entries_with_blank_titles_trigger_ncm(self) -> None:
        fake_build = mock.AsyncMock(return_value=({"title": "短视频", "duration": 600.0, "tags": []}, [{"title": "  ", "artist": "x"}]))
        ncm = mock.AsyncMock(return_value=_ncm_mobile_tracklist())
        with mock.patch.object(recognizer, "_load_resona", return_value=(None, fake_build)), \
             mock.patch("backend.mobile_recognizer.recognize_tracklist", new=ncm):
            raw = await recognizer.recognize_tracklist("BVtest", max_segments=6, step_seconds=117.6)
        self.assertEqual(raw["entries"][0]["title"], "晴天")
        ncm.assert_awaited_once()

    async def test_short_tracklist_retries_with_fallback_download_and_patches_source(self) -> None:
        temp_root = Path(tempfile.mkdtemp(prefix="bilisong-audio-test-"))
        workdir = temp_root / "work"
        workdir.mkdir()
        audio_path = workdir / "audio.m4a"
        audio_path.write_bytes(b"fake-audio")
        fake_build = mock.AsyncMock(
            side_effect=[
                RuntimeError("下载音频失败: CDN 超时"),
                (
                    {"title": "audio.m4a", "duration": 600.0, "tags": []},
                    [{"title": "晴天", "artist": "周杰伦", "start_seconds": 0.0, "end_seconds": 12.0}],
                ),
            ]
        )
        download = mock.AsyncMock(return_value=(str(audio_path), str(workdir), {"title": "视频标题", "owner": "UP主", "duration": 600.0}))
        ncm = mock.AsyncMock(return_value=_ncm_mobile_tracklist())
        try:
            with mock.patch.object(recognizer, "_load_resona", return_value=(None, fake_build)), \
                 mock.patch.object(recognizer, "_download_audio_fallback", new=download), \
                 mock.patch("backend.mobile_recognizer.recognize_tracklist", new=ncm):
                raw = await recognizer.recognize_tracklist("BVtest", max_segments=6, step_seconds=117.6)
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)
        self.assertEqual(raw["entries"][0]["title"], "晴天")
        self.assertEqual(raw["source"]["title"], "视频标题")
        self.assertEqual(fake_build.await_args_list[1].args[0], str(audio_path))
        self.assertFalse(workdir.exists())
        ncm.assert_not_awaited()

    async def test_tracklist_error_message_distinguishes_each_stage(self) -> None:
        temp_root = Path(tempfile.mkdtemp(prefix="bilisong-audio-test-"))
        workdir = temp_root / "work"
        workdir.mkdir()
        audio_path = workdir / "audio.m4a"
        audio_path.write_bytes(b"fake-audio")
        fake_build = mock.AsyncMock(side_effect=RuntimeError("官方下载失败"))
        download = mock.AsyncMock(return_value=(str(audio_path), str(workdir), {"title": "视频", "owner": "up", "duration": 600.0}))
        ncm = mock.AsyncMock(side_effect=RuntimeError("网易云指纹失败"))
        try:
            with mock.patch.object(recognizer, "_load_resona", return_value=(None, fake_build)), \
                 mock.patch.object(recognizer, "_download_audio_fallback", new=download), \
                 mock.patch("backend.mobile_recognizer.recognize_tracklist", new=ncm):
                with self.assertRaises(RuntimeError) as caught:
                    await recognizer.recognize_tracklist("BVtest", max_segments=6, step_seconds=117.6)
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)
        message = str(caught.exception)
        self.assertIn("音频识别失败", message)
        self.assertIn("官方识曲链路失败", message)
        self.assertIn("备用本地识曲失败", message)
        self.assertIn("网易云指纹兜底失败", message)
        self.assertNotIn("音频获取失败", message)
        self.assertFalse(workdir.exists())

    async def test_tracklist_skips_ncm_when_budget_is_exhausted(self) -> None:
        fake_build = mock.AsyncMock(return_value=({"title": "短视频", "duration": 600.0, "tags": []}, []))
        ncm = mock.AsyncMock(return_value=_ncm_mobile_tracklist())
        with mock.patch.object(recognizer, "_load_resona", return_value=(None, fake_build)), \
             mock.patch("backend.mobile_recognizer.recognize_tracklist", new=ncm):
            raw = await recognizer.recognize_tracklist(
                "BVtest", max_segments=6, step_seconds=117.6, time_budget_seconds=0.0
            )
        ncm.assert_not_awaited()
        self.assertEqual(raw["entries"], [])

    async def test_tracklist_passes_remaining_budget_to_fallback_download(self) -> None:
        temp_root = Path(tempfile.mkdtemp(prefix="bilisong-audio-test-"))
        workdir = temp_root / "work"
        workdir.mkdir()
        audio_path = workdir / "audio.m4a"
        audio_path.write_bytes(b"fake-audio")
        fake_build = mock.AsyncMock(
            side_effect=[
                RuntimeError("官方下载失败"),
                (
                    {"title": "audio.m4a", "duration": 600.0, "tags": []},
                    [{"title": "晴天", "artist": "周杰伦", "start_seconds": 0.0, "end_seconds": 12.0}],
                ),
            ]
        )
        download = mock.AsyncMock(return_value=(str(audio_path), str(workdir), {"title": "视频标题", "owner": "UP主", "duration": 600.0}))
        ncm = mock.AsyncMock(return_value=_ncm_mobile_tracklist())
        try:
            with mock.patch.object(recognizer, "_load_resona", return_value=(None, fake_build)), \
                 mock.patch.object(recognizer, "_download_audio_fallback", new=download), \
                 mock.patch("backend.mobile_recognizer.recognize_tracklist", new=ncm):
                raw = await recognizer.recognize_tracklist(
                    "BVtest",
                    max_segments=6,
                    step_seconds=117.6,
                    time_budget_seconds=120.0,
                )
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)
        self.assertEqual(raw["entries"][0]["title"], "晴天")
        budget = download.await_args.kwargs.get("time_budget_seconds")
        self.assertIsNotNone(budget)
        self.assertGreater(budget, 115.0)
        self.assertLessEqual(budget, 120.0)
        self.assertFalse(workdir.exists())


class DownloadFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_download_fallback_re_resolves_playurl_after_error(self) -> None:
        data_dir = tempfile.mkdtemp(prefix="bilisong-download-test-")
        first_meta = {"title": "old", "owner": "up", "duration": 600.0, "candidates": [{"url": "https://old.invalid/a.m4a"}]}
        second_meta = {"title": "new", "owner": "up", "duration": 600.0, "candidates": [{"url": "https://new.invalid/a.m4a"}]}
        resolve = mock.AsyncMock(side_effect=[first_meta, second_meta])
        download = mock.AsyncMock(side_effect=[RuntimeError("403 过期"), {"url": "https://new.invalid/a.m4a"}])
        progress: list[str] = []
        try:
            with mock.patch.dict(os.environ, {"BILISONG_DATA": data_dir}), \
                 mock.patch.object(mobile_recognizer, "_resolve_audio", new=resolve), \
                 mock.patch.object(mobile_recognizer, "_download_audio", new=download):
                audio_path, workdir, meta = await recognizer._download_audio_fallback(
                    "BVtest", progress.append
                )
            self.assertEqual(meta, second_meta)
            self.assertTrue(Path(audio_path).name == "audio.m4a")
            self.assertTrue(Path(workdir).is_dir())
            self.assertEqual(resolve.await_count, 2)
            self.assertEqual(download.await_args_list[1].args[0], second_meta["candidates"])
            self.assertTrue(any("正在用备用链路下载音频" in msg for msg in progress), progress)
        finally:
            shutil.rmtree(data_dir, ignore_errors=True)

    async def test_download_fallback_respects_zero_budget_without_downloading(self) -> None:
        data_dir = tempfile.mkdtemp(prefix="bilisong-download-test-")
        meta = {"title": "x", "owner": "up", "duration": 600.0, "candidates": [{"url": "https://x.invalid/a.m4a"}]}
        download = mock.AsyncMock(return_value={"url": "https://x.invalid/a.m4a"})
        resolve = mock.AsyncMock(return_value=meta)
        try:
            with mock.patch.dict(os.environ, {"BILISONG_DATA": data_dir}), \
                 mock.patch.object(mobile_recognizer, "_resolve_audio", new=resolve), \
                 mock.patch.object(mobile_recognizer, "_download_audio", new=download):
                with self.assertRaises(RuntimeError) as caught:
                    await recognizer._download_audio_fallback("BVtest", time_budget_seconds=0.0)
            self.assertIn("备用音频下载失败", str(caught.exception))
            self.assertIn("时间预算", str(caught.exception))
            resolve.assert_not_awaited()
            download.assert_not_awaited()
            self.assertEqual(os.listdir(data_dir), [])
        finally:
            shutil.rmtree(data_dir, ignore_errors=True)

    async def test_download_fallback_manual_retry_without_mobile_refresh_helper(self) -> None:
        data_dir = tempfile.mkdtemp(prefix="bilisong-download-test-")
        first_meta = {"title": "old", "owner": "up", "duration": 600.0, "candidates": [{"url": "https://old.invalid/a.m4a"}]}
        second_meta = {"title": "new", "owner": "up", "duration": 600.0, "candidates": [{"url": "https://new.invalid/a.m4a"}]}
        resolve = mock.AsyncMock(side_effect=[first_meta, second_meta])
        download = mock.AsyncMock(side_effect=[RuntimeError("403 过期"), {"url": "https://new.invalid/a.m4a"}])
        progress: list[str] = []
        try:
            with mock.patch.dict(os.environ, {"BILISONG_DATA": data_dir}), \
                 mock.patch.object(mobile_recognizer, "_download_audio_with_refresh", new=None), \
                 mock.patch.object(mobile_recognizer, "_resolve_audio", new=resolve), \
                 mock.patch.object(mobile_recognizer, "_download_audio", new=download):
                audio_path, workdir, meta = await recognizer._download_audio_fallback("BVtest", progress.append)
            self.assertEqual(meta, second_meta)
            self.assertTrue(Path(audio_path).name == "audio.m4a")
            self.assertEqual(resolve.await_count, 2)
            self.assertEqual(download.await_count, 2)
            self.assertTrue(any("重新解析播放地址" in msg for msg in progress), progress)
            shutil.rmtree(workdir, ignore_errors=True)
        finally:
            shutil.rmtree(data_dir, ignore_errors=True)

    async def test_download_fallback_cleans_tempdir_when_cancelled(self) -> None:
        data_dir = tempfile.mkdtemp(prefix="bilisong-download-test-")
        meta = {"title": "x", "owner": "up", "duration": 600.0, "candidates": [{"url": "https://x.invalid/a.m4a"}]}
        try:
            with mock.patch.dict(os.environ, {"BILISONG_DATA": data_dir}), \
                 mock.patch.object(mobile_recognizer, "_resolve_audio", new=mock.AsyncMock(return_value=meta)), \
                 mock.patch.object(mobile_recognizer, "_download_audio", new=mock.AsyncMock(side_effect=asyncio.CancelledError())):
                with self.assertRaises(asyncio.CancelledError):
                    await recognizer._download_audio_fallback("BVtest")
            self.assertEqual(os.listdir(data_dir), [])
        finally:
            shutil.rmtree(data_dir, ignore_errors=True)

    async def test_download_fallback_double_failure_mentions_both_errors(self) -> None:
        data_dir = tempfile.mkdtemp(prefix="bilisong-download-test-")
        meta = {"title": "x", "owner": "up", "duration": 600.0, "candidates": [{"url": "https://x.invalid/a.m4a"}]}
        try:
            with mock.patch.dict(os.environ, {"BILISONG_DATA": data_dir}), \
                 mock.patch.object(mobile_recognizer, "_resolve_audio", new=mock.AsyncMock(return_value=meta)), \
                 mock.patch.object(mobile_recognizer, "_download_audio", new=mock.AsyncMock(side_effect=[RuntimeError("首次失败"), RuntimeError("二次失败")])):
                with self.assertRaises(RuntimeError) as caught:
                    await recognizer._download_audio_fallback("BVtest")
            message = str(caught.exception)
            self.assertIn("备用音频下载失败", message)
            self.assertIn("首次失败", message)
            self.assertIn("二次失败", message)
            self.assertEqual(os.listdir(data_dir), [])
        finally:
            shutil.rmtree(data_dir, ignore_errors=True)


class QueryExtractionRobustnessTests(unittest.TestCase):
    def test_malformed_report_fields_do_not_crash(self) -> None:
        report = {
            "source": {"tags": "发现《晴天》", "bgm_tags": None},
            "clues": ["not-a-dict", {"source": "弹幕", "text": "bgm_tag 发现《七里香》", "extracted_queries": "七里香 周杰伦"}],
            "fingerprint_candidates": ["not-a-dict", {"title": "晴天", "artist": "周杰伦"}],
            "winner": "not-a-dict",
            "suggested_queries": "晴天",
        }
        queries, evidence = recognizer.extract_audio_queries(report)
        self.assertIn("晴天", queries)
        self.assertIn("七里香 周杰伦", queries)
        self.assertIn("晴天 周杰伦", queries)
        self.assertTrue(evidence)


class ResonaLoaderTests(unittest.TestCase):
    def test_load_resona_falls_back_to_bundled_source_path(self) -> None:
        real_import = builtins.__import__
        calls = {"n": 0}
        fake_run = object()
        fake_build = object()

        def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name in ("resona.pipeline", "resona.tracklist"):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise ModuleNotFoundError("No module named 'resona'", name="resona")
                if name.endswith("pipeline"):
                    return SimpleNamespace(run_pipeline=fake_run)
                return SimpleNamespace(build_tracklist=fake_build)
            return real_import(name, globals, locals, fromlist, level)

        bundled = str(ROOT / "third_party" / "resona" / "src")
        was_present = bundled in sys.path
        try:
            with mock.patch("builtins.__import__", side_effect=fake_import):
                run_pipeline, build_tracklist = recognizer._load_resona()
            self.assertIs(run_pipeline, fake_run)
            self.assertIs(build_tracklist, fake_build)
            self.assertIn(bundled, sys.path)
        finally:
            if not was_present:
                while bundled in sys.path:
                    sys.path.remove(bundled)

    def test_load_resona_does_not_swallow_unrelated_missing_dependency(self) -> None:
        real_import = builtins.__import__
        before = list(sys.path)

        def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name in ("resona.pipeline", "resona.tracklist"):
                raise ModuleNotFoundError("No module named 'librosa'", name="librosa")
            return real_import(name, globals, locals, fromlist, level)

        with mock.patch("builtins.__import__", side_effect=fake_import):
            with self.assertRaises(ModuleNotFoundError) as caught:
                recognizer._load_resona()
        self.assertEqual(caught.exception.name, "librosa")
        self.assertEqual(sys.path, before)


class AudioPlanMobileAlignmentTests(unittest.TestCase):
    def test_planned_segments_equal_mobile_scanner_windows(self) -> None:
        cases = [
            (120.0, "quick", None),
            (300.0, "standard", None),
            (600.0, "full", None),
            (900.0, "quick", 12),
            (901.0, "quick", None),
            (1433.0, "full", None),
            (3600.0, "standard", None),
            (14784.0, "full", 999),
            (14784.0, "quick", 6),
            (28800.0, "full", None),
        ]
        for duration, scan, requested in cases:
            with self.subTest(duration=duration, scan=scan, requested=requested):
                plan = recognizer.plan_audio_coverage(duration, scan, "tracklist", requested)
                self.assertEqual(
                    plan["segments"],
                    mobile_recognizer._plan_segments(
                        duration,
                        plan["step_seconds"],
                        plan["window_seconds"],
                        plan["max_segments"],
                    ),
                )
                self.assertEqual(len(plan["segments"]), plan["segment_count"])


class NetEaseSearchGuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._saved = {
            "cache": dict(netease._SEARCH_CACHE),
            "endpoint": dict(netease._ENDPOINT_BLOCKED_UNTIL),
            "blocked": netease._SEARCH_BLOCKED_UNTIL,
            "last": netease._SEARCH_LAST_CALL,
            "lock": netease._SEARCH_LOCK,
            "lock_loop": netease._SEARCH_LOCK_LOOP,
        }
        netease._SEARCH_CACHE.clear()
        netease._ENDPOINT_BLOCKED_UNTIL.clear()
        netease._SEARCH_BLOCKED_UNTIL = 0.0
        netease._SEARCH_LAST_CALL = 0.0
        netease._SEARCH_LOCK = None
        netease._SEARCH_LOCK_LOOP = None
        self.client = netease.NetEaseClient()
        self._interval = mock.patch.object(netease, "_SEARCH_MIN_INTERVAL", 0.0)
        self._interval.start()

    def tearDown(self) -> None:
        self._interval.stop()
        netease._SEARCH_CACHE.clear()
        netease._SEARCH_CACHE.update(self._saved["cache"])
        netease._ENDPOINT_BLOCKED_UNTIL.clear()
        netease._ENDPOINT_BLOCKED_UNTIL.update(self._saved["endpoint"])
        netease._SEARCH_BLOCKED_UNTIL = self._saved["blocked"]
        netease._SEARCH_LAST_CALL = self._saved["last"]
        netease._SEARCH_LOCK = self._saved["lock"]
        netease._SEARCH_LOCK_LOOP = self._saved["lock_loop"]

    async def test_empty_result_is_cached_and_not_requested_again(self) -> None:
        calls = {"n": 0}

        async def endpoint():
            calls["n"] += 1
            return {"code": 200, "result": {"songs": [], "songCount": 0}}

        self.client._search_endpoints = lambda query, limit: [("weapi", endpoint)]
        self.assertEqual(await self.client.search_song("根本不存在的歌"), [])
        self.assertEqual(await self.client.search_song("根本不存在的歌"), [])
        self.assertEqual(calls["n"], 1)
        cache_key = ("根本不存在的歌", 5)
        self.assertIn(cache_key, netease._SEARCH_CACHE)
        self.assertLess(netease._SEARCH_EMPTY_CACHE_TTL, netease._SEARCH_CACHE_TTL)
        # 空结果 TTL 过期后应重新请求。
        netease._SEARCH_CACHE[cache_key] = (time.time() - netease._SEARCH_EMPTY_CACHE_TTL - 1.0, [])
        self.assertEqual(await self.client.search_song("根本不存在的歌"), [])
        self.assertEqual(calls["n"], 2)

    async def test_http_405_marks_endpoint_and_second_query_skips_it(self) -> None:
        calls = {"bad": 0, "good": 0}

        async def bad():
            calls["bad"] += 1
            response = httpx.Response(
                405,
                json={"code": 405, "message": "操作频繁"},
                request=httpx.Request("POST", "https://music.163.com/weapi/cloudsearch/get/web"),
            )
            response.raise_for_status()

        async def good():
            calls["good"] += 1
            return {"code": 200, "result": {"songs": [_song()]}}

        self.client._search_endpoints = lambda query, limit: [("weapi", bad), ("cloudsearch-pc", good)]
        songs = await self.client.search_song("周杰伦 晴天")
        self.assertEqual([item["name"] for item in songs], ["晴天"])
        self.assertEqual(calls, {"bad": 1, "good": 1})
        self.assertGreater(netease._ENDPOINT_BLOCKED_UNTIL.get("weapi", 0.0), time.monotonic())

        songs = await self.client.search_song("周杰伦 七里香")
        self.assertEqual([item["name"] for item in songs], ["晴天"])
        self.assertEqual(calls["bad"], 1)
        self.assertEqual(calls["good"], 2)

    async def test_http_429_marks_endpoint_blocked(self) -> None:
        calls = {"bad": 0, "good": 0}

        async def bad():
            calls["bad"] += 1
            response = httpx.Response(
                429,
                text="Too Many Requests",
                request=httpx.Request("POST", "https://music.163.com/api/cloudsearch/pc"),
            )
            response.raise_for_status()

        async def good():
            calls["good"] += 1
            return {"code": 200, "result": {"songs": [_song()]}}

        self.client._search_endpoints = lambda query, limit: [("cloudsearch-pc", bad), ("weapi", good)]
        self.assertEqual(len(await self.client.search_song("周杰伦 晴天")), 1)
        self.assertIn("cloudsearch-pc", netease._ENDPOINT_BLOCKED_UNTIL)
        self.assertEqual(len(await self.client.search_song("周杰伦 七里香")), 1)
        self.assertEqual(calls["bad"], 1)

    async def test_http_200_json_limit_code_marks_endpoint_blocked(self) -> None:
        calls = {"bad": 0, "good": 0}

        async def bad():
            calls["bad"] += 1
            return {"code": 50000005, "message": "操作频繁"}

        async def good():
            calls["good"] += 1
            return {"code": 200, "result": {"songs": [_song()]}}

        self.client._search_endpoints = lambda query, limit: [("weapi", bad), ("eapi", good)]
        self.assertEqual(len(await self.client.search_song("周杰伦 晴天")), 1)
        self.assertIn("weapi", netease._ENDPOINT_BLOCKED_UNTIL)
        self.assertEqual(len(await self.client.search_song("周杰伦 七里香")), 1)
        self.assertEqual(calls["bad"], 1)

    async def test_network_error_does_not_block_endpoint(self) -> None:
        calls = {"bad": 0, "good": 0}

        async def bad():
            calls["bad"] += 1
            raise httpx.ConnectError("连接被拒绝")

        async def good():
            calls["good"] += 1
            return {"code": 200, "result": {"songs": [_song()]}}

        self.client._search_endpoints = lambda query, limit: [("weapi", bad), ("eapi", good)]
        self.assertEqual(len(await self.client.search_song("周杰伦 晴天")), 1)
        self.assertNotIn("weapi", netease._ENDPOINT_BLOCKED_UNTIL)
        self.assertEqual(len(await self.client.search_song("周杰伦 七里香")), 1)
        self.assertEqual(calls["bad"], 2)

    async def test_malformed_endpoint_body_fails_over_instead_of_crashing(self) -> None:
        calls = {"bad": 0, "good": 0}

        async def bad():
            calls["bad"] += 1
            return ["not", "a", "dict"]

        async def good():
            calls["good"] += 1
            return {"code": 200, "result": {"songs": [_song()]}}

        self.client._search_endpoints = lambda query, limit: [("weapi", bad), ("eapi", good)]
        self.assertEqual(len(await self.client.search_song("周杰伦 晴天")), 1)
        self.assertEqual(calls, {"bad": 1, "good": 1})

    async def test_all_endpoints_limited_sets_global_wait_and_raises(self) -> None:
        calls = {"n": 0}

        async def limited():
            calls["n"] += 1
            return {"code": 405, "message": "操作频繁"}

        self.client._search_endpoints = lambda query, limit: [("weapi", limited), ("eapi", limited)]
        with self.assertRaises(RuntimeError) as caught:
            await self.client.search_song("周杰伦 晴天")
        self.assertIn("都被临时限流", str(caught.exception))
        self.assertGreater(netease._SEARCH_BLOCKED_UNTIL, time.monotonic())
        self.assertEqual(calls["n"], 2)
        with self.assertRaises(RuntimeError) as caught:
            await self.client.search_song("周杰伦 七里香")
        self.assertIn("都被临时限流", str(caught.exception))
        self.assertEqual(calls["n"], 2)

    async def test_search_lock_rebinds_to_current_event_loop(self) -> None:
        old_lock = asyncio.Lock()
        netease._SEARCH_LOCK = old_lock
        netease._SEARCH_LOCK_LOOP = object()
        lock = netease._get_search_lock()
        self.assertIsNot(lock, old_lock)
        self.assertIs(netease._get_search_lock(), lock)
        self.assertIs(netease._SEARCH_LOCK_LOOP, asyncio.get_running_loop())


if __name__ == "__main__":
    unittest.main()
