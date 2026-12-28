"""长视频音频自适应抽样覆盖（离线单元测试，不访问外网）。

覆盖：
- 4 小时视频 quick/standard/full 的段数、间隔、首尾覆盖与平均 4 分钟歌曲的采样保证；
- 短/中视频（<=900 秒）仍保持 6/12/18 上限与原有步长；
- 窗口不越过总时长；长视频及时长预算的安全 clamp；
- API/scan 到计划参数的映射、Pydantic max_segments 安全上限；
- 音频阶段/任务总超时预算充足；
- 连续同曲合并 multi_hit、单段失败隔离、阶段时间预算提前收尾；
- app.py 去重/occurrences、覆盖率 warning 与平台报错 warning 共存；
- 桌面 recognizer 对长计划走移动端 NCM 扫描、短计划保留 resona。
"""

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
    _TEMP_DATA = tempfile.mkdtemp(prefix="bilisong-long-audio-")
    os.environ.setdefault("BILISONG_DATA", _TEMP_DATA)
    atexit.register(shutil.rmtree, _TEMP_DATA, ignore_errors=True)

import app as app_module  # noqa: E402
from backend import mobile_recognizer, recognizer  # noqa: E402


FOUR_HOURS = 14784.0
EXPECTED_LONG = {
    "quick": {"count": 68, "step": 220.477612, "interval": 36.0},
    "standard": {"count": 90, "step": 165.977528, "interval": 24.0},
    "full": {"count": 113, "step": 131.892857, "interval": 12.0},
}


def _audio_job(job_id: str, scan: str = "quick", max_segments: int | None = None) -> dict:
    return {
        "id": job_id,
        "created_at": "2026-12-28 21:00:00",
        "input": "BV1sWDeBaEkH",
        "bvid": "BV1sWDeBaEkH",
        "mode": "audio",
        "scan": scan,
        "audio_strategy": "auto",
        "max_segments": max_segments,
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


def _video_info(duration: float = FOUR_HOURS) -> dict:
    return {
        "bvid": "BV1sWDeBaEkH",
        "aid": 1,
        "title": "4小时R&B合集",
        "pic": "",
        "desc": "",
        "owner": "up",
        "duration": duration,
        "tname": "",
        "pages": [],
        "pinned_comment": "",
        "hot_comments": [],
        "comment_note": "",
    }


class AudioPlanTests(unittest.TestCase):
    def test_four_hour_plans_cover_full_duration(self) -> None:
        for scan, expected in EXPECTED_LONG.items():
            with self.subTest(scan=scan):
                plan = recognizer.plan_audio_coverage(FOUR_HOURS, scan, "tracklist")
                self.assertTrue(plan["is_long"])
                self.assertEqual(plan["scan"], scan)
                self.assertEqual(plan["max_segments"], expected["count"])
                self.assertEqual(plan["segment_count"], expected["count"])
                self.assertAlmostEqual(plan["step_seconds"], expected["step"], places=5)
                self.assertEqual(len(plan["segments"]), expected["count"])
                self.assertEqual(plan["window_seconds"], 12.0)
                self.assertEqual(plan["fingerprint_window_seconds"], 12.0)
                self.assertAlmostEqual(plan["segments"][0][0], 0.0)
                self.assertAlmostEqual(plan["segments"][-1][1], FOUR_HOURS, places=2)
                # 预算：最重的 full 也在音频阶段上限内（保守预算常量见 recognizer.py）。
                self.assertLessEqual(
                    plan["estimated_seconds"],
                    recognizer.AUDIO_PHASE_TIMEOUT_SECONDS,
                )

    def test_four_hour_gaps_and_window_bounds(self) -> None:
        for scan, expected in EXPECTED_LONG.items():
            with self.subTest(scan=scan):
                plan = recognizer.plan_audio_coverage(FOUR_HOURS, scan, "tracklist")
                segments = plan["segments"]
                starts = [seg[0] for seg in segments]
                gaps = [b - a for a, b in zip(starts, starts[1:])]
                self.assertTrue(gaps)
                # 窗口起点按 0.01s 取整，最多比理论步长多 0.01s。
                self.assertLessEqual(max(gaps), expected["step"] + 0.011)
                for start, end in segments:
                    self.assertGreaterEqual(start, 0.0)
                    self.assertLessEqual(end, FOUR_HOURS + 1e-6)
                    self.assertGreaterEqual(end - start, 3.5)  # 末尾窗口可短于 12 秒
                    self.assertLessEqual(end - start, 12.000001)

    def test_average_four_minute_song_gets_a_full_twelve_second_sample(self) -> None:
        """任意 4 分钟歌曲（任意相位）至少有一个 12 秒窗口完整落在歌曲内。"""
        for scan in EXPECTED_LONG:
            plan = recognizer.plan_audio_coverage(FOUR_HOURS, scan, "tracklist")
            for song_start in (100.0, 5000.0, 9000.0, 12000.0, 14500.0):
                for offset in range(0, 232, 8):
                    start = song_start + offset
                    end = start + 240.0
                    sampled = any(
                        seg_s >= start and seg_s + 12.0 <= end
                        for seg_s, _seg_e in plan["segments"]
                    )
                    self.assertTrue(sampled, f"{scan} 漏掉歌曲 [{start}, {end}]")

    def test_short_and_medium_keep_legacy_segments_and_step(self) -> None:
        for duration in (120.0, 300.0, 600.0, 900.0):
            for scan, base in (("quick", 6), ("standard", 12), ("full", 18)):
                with self.subTest(duration=duration, scan=scan):
                    plan = recognizer.plan_audio_coverage(duration, scan, "tracklist")
                    self.assertFalse(plan["is_long"])
                    self.assertEqual(plan["max_segments"], base)
                    legacy_step = (
                        max(35.0, (duration - 12.0) / max(1, base - 1))
                        if base > 1 and duration > 12.0
                        else 35.0
                    )
                    self.assertAlmostEqual(plan["step_seconds"], round(legacy_step, 6), places=6)
                    self.assertLessEqual(len(plan["segments"]), base)

    def test_explicit_requested_max_segments_compat(self) -> None:
        # 短/中视频：显式 max_segments 覆盖 scan 档位，并保持旧 clamp 18。
        self.assertEqual(recognizer.plan_audio_coverage(600, "quick", "tracklist", 12)["max_segments"], 12)
        self.assertEqual(recognizer.plan_audio_coverage(600, "full", "tracklist", 6)["max_segments"], 6)
        self.assertEqual(recognizer.plan_audio_coverage(600, "quick", "tracklist", 99)["max_segments"], 18)
        # 长视频：显式小值被尊重，大值放宽但不能突破 200 与耗时预算（4h 预算允许 113）。
        self.assertEqual(recognizer.plan_audio_coverage(FOUR_HOURS, "quick", "tracklist", 6)["max_segments"], 6)
        self.assertEqual(
            recognizer.plan_audio_coverage(FOUR_HOURS, "quick", "tracklist", 6)["step_seconds"],
            round((FOUR_HOURS - 12.0) / 5, 6),
        )
        relaxed = recognizer.plan_audio_coverage(FOUR_HOURS, "full", "tracklist", 999)
        self.assertLessEqual(relaxed["max_segments"], recognizer.AUDIO_COVERAGE_MAX_SEGMENTS)
        self.assertEqual(relaxed["max_segments"], 113)
        self.assertLessEqual(relaxed["estimated_seconds"], recognizer.AUDIO_PHASE_TIMEOUT_SECONDS)

    def test_just_over_900_seconds_never_sparser_than_legacy(self) -> None:
        duration = 901.0
        for scan, expected in (("quick", 26), ("standard", 39), ("full", 76)):
            with self.subTest(scan=scan):
                plan = recognizer.plan_audio_coverage(duration, scan, "tracklist")
                self.assertTrue(plan["is_long"])
                self.assertEqual(plan["max_segments"], expected)
                self.assertEqual(plan["segment_count"], expected)
                self.assertAlmostEqual(plan["segments"][0][0], 0.0)
                self.assertAlmostEqual(plan["segments"][-1][1], duration, places=2)

    def test_windows_never_exceed_duration_and_cover_tail(self) -> None:
        for duration in (10.0, 40.0, 120.0, 300.0, 600.0, 900.0, 901.0, 1800.0, 3600.0, 10000.0, FOUR_HOURS, 21600.0, 28800.0):
            for scan in ("quick", "standard", "full"):
                with self.subTest(duration=duration, scan=scan):
                    plan = recognizer.plan_audio_coverage(duration, scan, "tracklist")
                    segments = plan["segments"]
                    self.assertTrue(segments)
                    self.assertEqual(len(segments), plan["segment_count"])
                    self.assertAlmostEqual(segments[0][0], 0.0)
                    for start, end in segments:
                        self.assertGreaterEqual(start, 0.0)
                        self.assertLessEqual(end, duration + 1e-6)
                        self.assertGreaterEqual(end - start, 3.5 - 1e-6)
                        self.assertLessEqual(end - start, 12.000001)
                    for (a_s, _a_e), (b_s, _b_e) in zip(segments, segments[1:]):
                        self.assertLess(a_s, b_s)
                    if duration >= 900.0:
                        self.assertAlmostEqual(segments[-1][1], duration, places=2)
                    if duration > 900.0:
                        self.assertEqual(plan["segment_count"], plan["max_segments"])

    def test_long_video_segment_cap_stays_inside_budget(self) -> None:
        for duration in (21600.0, 28800.0):
            for scan in ("quick", "standard", "full"):
                with self.subTest(duration=duration, scan=scan):
                    plan = recognizer.plan_audio_coverage(duration, scan, "tracklist")
                    self.assertTrue(plan["is_long"])
                    self.assertLessEqual(plan["max_segments"], recognizer.AUDIO_COVERAGE_MAX_SEGMENTS)
                    self.assertEqual(plan["segment_count"], plan["max_segments"])
                    self.assertLessEqual(
                        plan["estimated_seconds"],
                        recognizer.AUDIO_PHASE_TIMEOUT_SECONDS + 0.01,
                    )
                    self.assertAlmostEqual(plan["segments"][-1][1], duration, places=2)

    def test_invalid_scan_strategy_and_single(self) -> None:
        short = recognizer.plan_audio_coverage(600, "bogus", "tracklist")
        self.assertEqual(short["scan"], "standard")
        self.assertEqual(short["max_segments"], 12)
        long_scan = recognizer.plan_audio_coverage(FOUR_HOURS, " FULL ", "tracklist")
        self.assertEqual(long_scan["scan"], "full")
        self.assertEqual(long_scan["segment_count"], 113)
        single = recognizer.plan_audio_coverage(FOUR_HOURS, "quick", "single")
        self.assertEqual(single["max_segments"], 1)
        self.assertEqual(single["segment_count"], 1)
        self.assertFalse(single["is_long"])
        self.assertEqual(single["segments"][0], (0.0, 12.0))
        # auto 与 tracklist 走同一套覆盖计划。
        auto = recognizer.plan_audio_coverage(FOUR_HOURS, "quick", "auto")
        self.assertEqual(auto["segment_count"], 68)
        # requested=0 视为未指定。
        self.assertEqual(recognizer.plan_audio_coverage(600, "quick", "tracklist", 0)["max_segments"], 6)

    def test_timeout_and_phase_budget_constants(self) -> None:
        self.assertEqual(app_module.AUDIO_PHASE_TIMEOUT_SECONDS, recognizer.AUDIO_PHASE_TIMEOUT_SECONDS)
        self.assertEqual(recognizer.AUDIO_PHASE_TIMEOUT_SECONDS, 390.0)
        self.assertEqual(app_module.JOB_TIMEOUT_SECONDS, 480.0)
        self.assertEqual(app_module.AUDIO_PHASE_SAFETY_MARGIN_SECONDS, recognizer.AUDIO_SCAN_SAFETY_MARGIN_SECONDS)
        self.assertGreaterEqual(
            app_module.JOB_TIMEOUT_SECONDS - app_module.AUDIO_PHASE_TIMEOUT_SECONDS,
            app_module.AUDIO_MATCH_RESERVE_SECONDS,
        )
        self.assertEqual(recognizer.AUDIO_SCAN_SAFETY_MARGIN_SECONDS, 15.0)
        self.assertEqual(recognizer.AUDIO_SCAN_MATCH_RESERVE_SECONDS, 45.0)
        # 实测基准（2026-12-28）：下载 94.4s、单段 0.8–0.95s；预算常量应覆盖且留有余量。
        full = recognizer.plan_audio_coverage(FOUR_HOURS, "full", "tracklist")
        scan_budget = recognizer.AUDIO_PHASE_TIMEOUT_SECONDS - recognizer.AUDIO_SCAN_SAFETY_MARGIN_SECONDS
        self.assertLessEqual(full["estimated_seconds"], scan_budget)
        self.assertLessEqual(
            full["estimated_seconds"] + recognizer.AUDIO_SCAN_MATCH_RESERVE_SECONDS,
            recognizer.AUDIO_PHASE_TIMEOUT_SECONDS,
        )
        self.assertAlmostEqual(full["estimated_seconds"], recognizer.estimate_audio_scan_seconds(FOUR_HOURS, 113), places=6)
        self.assertGreaterEqual(recognizer.AUDIO_SEGMENT_BUDGET_SECONDS, 1.0)
        self.assertGreaterEqual(recognizer.AUDIO_DOWNLOAD_SECONDS_PER_MEDIA_SECOND, 94.4 / FOUR_HOURS)
        self.assertEqual(app_module.AUDIO_PHASE_SAFETY_MARGIN_SECONDS, 15.0)


class AnalyzeRequestTests(unittest.TestCase):
    def test_scan_defaults_and_max_segments_bounds(self) -> None:
        default_req = app_module.AnalyzeRequest(input="BV1sWDeBaEkH")
        self.assertEqual(default_req.scan, "quick")
        self.assertEqual(default_req.audio_strategy, "auto")
        self.assertIsNone(default_req.max_segments)
        for scan in ("quick", "standard", "full"):
            req = app_module.AnalyzeRequest(input="BV1sWDeBaEkH", mode="audio", scan=scan)
            self.assertEqual(req.scan, scan)
        req = app_module.AnalyzeRequest(input="BV1sWDeBaEkH", mode="audio", scan="full", max_segments=200)
        self.assertEqual(req.max_segments, 200)
        with self.assertRaises(Exception):
            app_module.AnalyzeRequest(input="BV1sWDeBaEkH", max_segments=201)
        with self.assertRaises(Exception):
            app_module.AnalyzeRequest(input="BV1sWDeBaEkH", max_segments=0)


class AudioJobMappingTests(unittest.IsolatedAsyncioTestCase):
    async def test_audio_job_maps_scan_and_budget_to_adaptive_plan(self) -> None:
        cases = [
            ("quick", None, 68),
            ("standard", None, 90),
            ("full", None, 113),
            ("full", 200, 113),  # API 放宽后的 200 会按 4h 音频阶段预算 clamp 到 113
            ("quick", 6, 6),  # 显式小值仍被尊重，但长视频仍走自适应/移动端扫描路径
        ]
        for idx, (scan, requested, expected_count) in enumerate(cases):
            with self.subTest(scan=scan, requested=requested):
                job_id = f"longcoverage{idx}"
                app_module.JOBS[job_id] = _audio_job(job_id, scan, requested)
                captured: dict = {}
                timed_calls: list[tuple[str, float]] = []
                progress_messages: list[str] = []
                real_update_job = app_module.update_job

                def capture_update(job_id_arg, **fields):
                    if fields.get("message"):
                        progress_messages.append(str(fields["message"]))
                    return real_update_job(job_id_arg, **fields)

                async def fake_fetch(url_or_text, cookie=None):
                    return _video_info()

                real_build = app_module.build_audio_tracklist_results

                async def capture_build(*args, **kwargs):
                    captured.update(
                        job_id_arg=args[0],
                        target=args[1],
                        video=args[2],
                        max_segments=args[3],
                        platforms=args[4],
                        **kwargs,
                    )
                    return await real_build(*args, **kwargs)

                async def fake_recognize(target, **kwargs):
                    count = kwargs["max_segments"]
                    return {
                        "entries": [],
                        "total_segments": count,
                        "scanned_segments": count,
                        "hit_segments": 0,
                        "failed_segments": 0,
                        "stopped_early": False,
                        "segment_errors": [],
                    }

                async def fake_search(*args, **kwargs):
                    return []

                real_timed = app_module._timed

                async def capture_timed(awaitable, seconds, label):
                    timed_calls.append((label, seconds))
                    return await real_timed(awaitable, seconds, label)

                try:
                    with mock.patch.object(app_module, "fetch_video_info", side_effect=fake_fetch), \
                         mock.patch.object(app_module, "build_audio_tracklist_results", side_effect=capture_build), \
                         mock.patch.object(app_module, "recognize_tracklist", side_effect=fake_recognize), \
                         mock.patch.object(app_module, "search_all_platforms", side_effect=fake_search), \
                         mock.patch.object(app_module, "choose_audio_strategy", return_value="tracklist"), \
                         mock.patch.object(app_module, "_timed", side_effect=capture_timed), \
                         mock.patch.object(app_module, "update_job", side_effect=capture_update), \
                         mock.patch.object(app_module, "save_history"):
                        await app_module._execute_job(job_id, time.time())
                    job = app_module.JOBS.pop(job_id)
                finally:
                    app_module.JOBS.pop(job_id, None)
                self.assertEqual(job["status"], "done")
                self.assertEqual(captured["target"], "BV1sWDeBaEkH")
                self.assertEqual(captured["max_segments"], expected_count)
                self.assertEqual(captured["platforms"], ["qq"])
                plan = captured["plan"]
                self.assertEqual(plan["scan"], scan)
                self.assertEqual(plan["strategy"], "tracklist")
                self.assertTrue(plan["is_long"])
                self.assertEqual(plan["max_segments"], expected_count)
                self.assertEqual(plan["segment_count"], expected_count)
                self.assertEqual(len(plan["segments"]), expected_count)
                self.assertEqual(plan["step_seconds"], recognizer.plan_audio_coverage(FOUR_HOURS, scan, "tracklist", requested)["step_seconds"])
                self.assertEqual(captured["time_budget_seconds"], 390.0 - 15.0)
                audio_timed = [seconds for label, seconds in timed_calls if label == "音频抽样扫描与匹配"]
                self.assertEqual(audio_timed, [390.0])
                self.assertTrue(
                    any(f"长视频已自适应抽样 {expected_count} 段" in warning for warning in job["warnings"]),
                    job["warnings"],
                )
                # 进度文案应显示计划总段数（不是写死 18/最多 18）。
                self.assertTrue(
                    any(f"计划 {expected_count} 段" in msg for msg in progress_messages),
                    progress_messages,
                )


class AudioTracklistResultTests(unittest.IsolatedAsyncioTestCase):
    async def test_dedup_occurrences_and_coverage_warnings(self) -> None:
        job_id = "longaudioresults"
        app_module.JOBS[job_id] = _audio_job(job_id, "standard", 12)
        video = {"duration": 600.0, "bvid": "BVtest"}
        plan = recognizer.plan_audio_coverage(600.0, "standard", "tracklist", 12)
        raw = {
            "entries": [
                {"title": "Song A", "artist": "Artist X", "engine": "ncm", "url": "https://music.163.com/song?id=101", "start_seconds": 0.0, "end_seconds": 12.0, "confidence": "multi_hit"},
                {"title": "Song A", "artist": "Artist X", "engine": "ncm", "url": "https://music.163.com/song?id=101", "start_seconds": 100.0, "end_seconds": 112.0, "confidence": "single_hit"},
                {"title": "Song B", "artist": "Artist Y", "engine": "ncm", "url": "https://music.163.com/song?id=202", "start_seconds": 200.0, "end_seconds": 212.0, "confidence": "single_hit"},
            ],
            "failed_segments": 1,
            "total_segments": 12,
            "scanned_segments": 12,
            "hit_segments": 5,
            "stopped_early": False,
            "segment_errors": ["200s timeout"],
        }

        async def fake_search(query, platforms, limit=4, platform_errors=None, title="", artist="", platform_details=None):
            platform_errors["qq"] = "搜索受限"
            return []

        try:
            with mock.patch.object(app_module, "recognize_tracklist", new=mock.AsyncMock(return_value=raw)) as rec_mock, \
                 mock.patch.object(app_module, "search_all_platforms", side_effect=fake_search):
                results = await app_module.build_audio_tracklist_results(
                    job_id, "BVtest", video, 12, ["qq"], plan=plan, time_budget_seconds=123.0,
                )
            job = app_module.JOBS.pop(job_id)
        finally:
            app_module.JOBS.pop(job_id, None)
        self.assertEqual([item["query_title"] for item in results], ["Song A", "Song B"])
        a, b = results
        self.assertEqual(a["occurrences"], [0.0, 100.0])
        self.assertEqual(a["start_seconds"], 0.0)
        self.assertEqual(a["end_seconds"], 12.0)
        self.assertEqual(a["confidence"], "multi_hit")
        self.assertIn("共出现 2 次", a["evidence"])
        self.assertEqual(b["occurrences"], [200.0])
        self.assertEqual(b["confidence"], "single_hit")
        self.assertEqual(job["audio_scan_stats"], {
            "planned_segments": 12,
            "total_segments": 12,
            "scanned_segments": 12,
            "hit_segments": 5,
            "failed_segments": 1,
            "stopped_early": False,
            "distinct_entries": 3,
            "rate_limited": False,
            "songs": 2,
        })
        self.assertEqual(job["scan_segments_used"], 12)
        warnings = job["warnings"]
        self.assertTrue(any("音频抽样有 1/12 段" in w for w in warnings), warnings)
        self.assertTrue(any("音频共抽样扫描 12/12 段，命中 5 段，去重后识别出 2 首歌" in w for w in warnings), warnings)
        self.assertTrue(any("音频有 7/12 段未命中指纹" in w for w in warnings), warnings)
        # 平台报错 warning 只能追加，不能覆盖覆盖率/失败分段 warning。
        self.assertTrue(any("搜索受限" in w for w in warnings), warnings)
        self.assertGreaterEqual(len(warnings), 4)
        call_kwargs = rec_mock.await_args.kwargs
        self.assertEqual(call_kwargs["max_segments"], 12)
        self.assertEqual(call_kwargs["step_seconds"], plan["step_seconds"])
        self.assertEqual(call_kwargs["window_seconds"], 12.0)
        self.assertFalse(call_kwargs["use_mobile_scanner"])
        self.assertEqual(call_kwargs["time_budget_seconds"], 123.0)

    async def test_stopped_early_warning_uses_actual_scanned_and_hit_counts(self) -> None:
        job_id = "longaudioearlystop"
        app_module.JOBS[job_id] = _audio_job(job_id, "quick")
        video = {"duration": FOUR_HOURS, "bvid": "BVtest"}
        plan = recognizer.plan_audio_coverage(FOUR_HOURS, "quick", "tracklist")
        raw = {
            "entries": [
                {"title": "Song A", "artist": "Artist X", "engine": "ncm", "url": "https://music.163.com/song?id=1", "start_seconds": 0.0, "end_seconds": 12.0, "confidence": "single_hit"},
            ],
            "failed_segments": 0,
            "total_segments": 84,
            "scanned_segments": 30,
            "hit_segments": 20,
            "stopped_early": True,
            "segment_errors": [],
        }

        async def fake_search(*args, **kwargs):
            return []

        try:
            with mock.patch.object(app_module, "recognize_tracklist", new=mock.AsyncMock(return_value=raw)) as rec_mock, \
                 mock.patch.object(app_module, "search_all_platforms", side_effect=fake_search):
                results = await app_module.build_audio_tracklist_results(
                    job_id, "BVtest", video, plan["max_segments"], ["qq"], plan=plan, time_budget_seconds=200.0,
                )
            job = app_module.JOBS.pop(job_id)
        finally:
            app_module.JOBS.pop(job_id, None)
        self.assertEqual(len(results), 1)
        self.assertTrue(rec_mock.await_args.kwargs["use_mobile_scanner"])
        warnings = job["warnings"]
        self.assertTrue(any("音频共抽样扫描 30/84 段，命中 20 段" in w for w in warnings), warnings)
        self.assertTrue(any("音频阶段达到时间上限，已扫描 30/84 段（命中 20 段）" in w for w in warnings), warnings)
        self.assertEqual(job["audio_scan_stats"]["scanned_segments"], 30)
        self.assertEqual(job["audio_scan_stats"]["hit_segments"], 20)
        self.assertTrue(job["audio_scan_stats"]["stopped_early"])
        self.assertEqual(job["scan_segments_used"], 30)


class MobileTracklistTests(unittest.IsolatedAsyncioTestCase):
    async def test_consecutive_merge_multi_hit_and_failed_segment_isolation(self) -> None:
        # 6 段，步长 120s：0,120,240,360,480,600。第 3 段(idx2)模拟指纹失败。
        pattern = ["A", "A", "FAIL", "B", "A", "A"]
        calls = {"n": 0}
        progress: list[str] = []

        async def fake_resolve(target):
            return {
                "duration": 700.0,
                "title": "mock long video",
                "owner": "up",
                "urls": ["https://example.invalid/video"],
                "candidates": [{"url": "https://example.invalid/audio.m4a", "quality": "mock"}],
                "thumbnail": "",
            }

        async def fake_download(candidates, dest):
            return {"url": "https://example.invalid/audio.m4a"}

        def fake_decode(input_path, output_path, start_seconds, duration_seconds):
            return None

        def fake_read_wav(path):
            return b"fake-pcm"

        async def fake_match(pcm, duration_seconds, timeout=10.0):
            idx = calls["n"]
            calls["n"] += 1
            name = pattern[idx]
            if name == "FAIL":
                raise RuntimeError("fingerprint timeout")
            if name == "A":
                return [{"title": "Song A", "artist": "Artist X", "album": "", "track_id": "1", "url": "https://music.163.com/song?id=1", "source": "ncm"}]
            return [{"title": "Song B", "artist": "Artist Y", "album": "", "track_id": "2", "url": "https://music.163.com/song?id=2", "source": "ncm"}]

        with mock.patch.object(mobile_recognizer, "_resolve_audio", side_effect=fake_resolve), \
             mock.patch.object(mobile_recognizer, "_download_audio", side_effect=fake_download), \
             mock.patch.object(mobile_recognizer, "_decode_window", side_effect=fake_decode), \
             mock.patch.object(mobile_recognizer, "_read_wav_8k", side_effect=fake_read_wav), \
             mock.patch.object(mobile_recognizer, "_ncm_fingerprint_match", side_effect=fake_match):
            raw = await mobile_recognizer.recognize_tracklist(
                "BVtest",
                max_segments=6,
                step_seconds=120.0,
                window_seconds=12.0,
                on_progress=progress.append,
            )
        self.assertEqual(calls["n"], 6)
        self.assertEqual(raw["total_segments"], 6)
        self.assertEqual(raw["scanned_segments"], 6)
        self.assertEqual(raw["hit_segments"], 5)
        self.assertEqual(raw["failed_segments"], 1)
        self.assertEqual(len(raw["segment_errors"]), 1)
        self.assertIn("fingerprint timeout", raw["segment_errors"][0])
        self.assertFalse(raw["stopped_early"])
        entries = raw["entries"]
        self.assertEqual([(e["title"], e["start_seconds"], e["end_seconds"], e["confidence"]) for e in entries], [
            ("Song A", 0.0, 132.0, "multi_hit"),
            ("Song B", 360.0, 372.0, "single_hit"),
            ("Song A", 480.0, 612.0, "multi_hit"),
        ])
        self.assertEqual(len([e for e in entries if e["title"] == "Song A"]), 2)
        # 真实进度分母是 6，不是写死的 18。
        self.assertTrue(any("[6/6]" in msg for msg in progress), progress)
        self.assertTrue(any("[5/6]" in msg for msg in progress), progress)

    async def test_time_budget_stops_gracefully_before_first_segment(self) -> None:
        progress: list[str] = []

        async def fake_resolve(target):
            return {
                "duration": 700.0,
                "title": "mock long video",
                "owner": "up",
                "urls": ["https://example.invalid/video"],
                "candidates": [{"url": "https://example.invalid/audio.m4a", "quality": "mock"}],
                "thumbnail": "",
            }

        async def fake_download(candidates, dest):
            return {}

        async def must_not_match(*args, **kwargs):
            raise AssertionError("预算为 0 时不应再发指纹请求")

        with mock.patch.object(mobile_recognizer, "_resolve_audio", side_effect=fake_resolve), \
             mock.patch.object(mobile_recognizer, "_download_audio", side_effect=fake_download), \
             mock.patch.object(mobile_recognizer, "_ncm_fingerprint_match", side_effect=must_not_match):
            raw = await mobile_recognizer.recognize_tracklist(
                "BVtest",
                max_segments=5,
                step_seconds=120.0,
                window_seconds=12.0,
                time_budget_seconds=0.0,
                on_progress=progress.append,
            )
        self.assertTrue(raw["stopped_early"])
        self.assertEqual(raw["total_segments"], 5)
        self.assertEqual(raw["scanned_segments"], 0)
        self.assertEqual(raw["hit_segments"], 0)
        self.assertEqual(raw["failed_segments"], 0)
        self.assertEqual(raw["entries"], [])
        self.assertTrue(any("提前结束扫描（已扫描 0/5 段）" in msg for msg in progress), progress)


class RecognizerRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_long_plan_routes_desktop_to_mobile_scanner(self) -> None:
        mobile_mock = mock.AsyncMock(return_value={"entries": []})
        with mock.patch.object(recognizer, "_mobile_mode", return_value=False), \
             mock.patch("backend.mobile_recognizer.recognize_tracklist", new=mobile_mock):
            await recognizer.recognize_tracklist(
                "BVtest",
                max_segments=84,
                step_seconds=177.975904,
                window_seconds=12.0,
                use_mobile_scanner=True,
                time_budget_seconds=300.0,
            )
        mobile_mock.assert_awaited_once()
        kwargs = mobile_mock.await_args.kwargs
        self.assertEqual(kwargs["max_segments"], 84)
        self.assertEqual(kwargs["step_seconds"], 177.975904)
        self.assertEqual(kwargs["window_seconds"], 12.0)
        self.assertEqual(kwargs["time_budget_seconds"], 300.0)
        # >18 段即使没显式传 use_mobile_scanner 也不会再被 clamp 回 18。
        mobile_mock.reset_mock()
        with mock.patch.object(recognizer, "_mobile_mode", return_value=False), \
             mock.patch("backend.mobile_recognizer.recognize_tracklist", new=mobile_mock):
            await recognizer.recognize_tracklist("BVtest", max_segments=24)
        self.assertEqual(mobile_mock.await_args.kwargs["max_segments"], 24)
        # 超过全局安全上限时 clamp 到 200。
        mobile_mock.reset_mock()
        with mock.patch.object(recognizer, "_mobile_mode", return_value=False), \
             mock.patch("backend.mobile_recognizer.recognize_tracklist", new=mobile_mock):
            await recognizer.recognize_tracklist("BVtest", max_segments=999, use_mobile_scanner=True)
        self.assertEqual(mobile_mock.await_args.kwargs["max_segments"], 200)

    async def test_short_plan_keeps_resona_path_on_desktop(self) -> None:
        calls: dict = {}

        async def fake_build(target, **kwargs):
            calls["target"] = target
            calls.update(kwargs)
            return (
                {"title": "mock video", "duration": 600.0, "tags": []},
                [{"title": "A", "artist": "X", "start_seconds": 0.0, "end_seconds": 12.0}],
            )

        with mock.patch.object(recognizer, "_mobile_mode", return_value=False), \
             mock.patch.object(recognizer, "_load_resona", return_value=(None, fake_build)), \
             mock.patch("backend.mobile_recognizer.recognize_tracklist") as mobile_mock:
            raw = await recognizer.recognize_tracklist(
                "BVtest",
                max_segments=6,
                step_seconds=117.6,
                window_seconds=12.0,
                use_mobile_scanner=False,
            )
        mobile_mock.assert_not_called()
        self.assertEqual(calls["max_segments"], 6)
        self.assertEqual(calls["step_seconds"], 117.6)
        self.assertEqual(calls["window_seconds"], 12.0)
        self.assertEqual(calls["engines"], ["shazam", "ncm"])
        self.assertEqual(raw["source"]["title"], "mock video")
        self.assertEqual(raw["source"]["duration"], 600.0)
        self.assertEqual(len(raw["entries"]), 1)


class NcmFingerprintRankingTests(unittest.TestCase):
    def test_original_song_beats_cover_mixset_and_tilde_variant(self) -> None:
        penalty = mobile_recognizer._ncm_song_penalty
        # 1275s：倒影~1-胡森 vs 倒影-周杰伦
        variant = penalty("倒影~1", "胡森", duration_ms=240000, popularity=15, origin_cover_type=0)
        original = penalty("倒影", "周杰伦", duration_ms=240000, popularity=5, origin_cover_type=0)
        self.assertLess(original, variant)
        # 1185s：1 小时 Bounce MixSet vs 最伟大的作品
        mixset = penalty("《B站宝藏歌单》11.11 Bounce MixSet", "CHENYU", duration_ms=3_567_412, popularity=15, origin_cover_type=2)
        song = penalty("最伟大的作品", "周杰伦", duration_ms=284000, popularity=5, origin_cover_type=1)
        self.assertLess(song, mixset)
        # 1350s：Cover/AI cover vs 原唱
        cover = penalty("那天下雨了(Cover 史蒂芬毛er)", "史蒂芬毛er", duration_ms=240000, popularity=30, origin_cover_type=3)
        self.assertLess(original, cover)
        self.assertTrue(mobile_recognizer._is_ncm_throttle(405, ""))
        self.assertTrue(mobile_recognizer._is_ncm_throttle(50000005, "操作频繁"))
        self.assertFalse(mobile_recognizer._is_ncm_throttle(400, "参数错误"))

    def test_rate_limit_error_is_a_runtime_error(self) -> None:
        self.assertTrue(issubclass(mobile_recognizer.NcmRateLimitError, RuntimeError))


class MobileTracklistPacingTests(unittest.IsolatedAsyncioTestCase):
    async def test_rate_limit_stops_scan_and_marks_result_incomplete(self) -> None:
        progress: list[str] = []
        calls = {"n": 0}
        durations: list[float] = []

        async def fake_resolve(target):
            return {"duration": 700.0, "title": "mock", "owner": "up", "urls": [], "candidates": [{"url": "https://example.invalid/a.m4a"}], "thumbnail": ""}

        async def fake_download(candidates, dest):
            return {}

        def fake_decode(*args, **kwargs):
            return None

        def fake_read_wav(path):
            return b"pcm"

        async def fake_match(pcm, duration_seconds, timeout=10.0):
            calls["n"] += 1
            durations.append(float(duration_seconds))
            if calls["n"] == 1:
                return [{"title": "Song A", "artist": "Artist X", "album": "", "track_id": "1", "url": "https://music.163.com/song?id=1", "source": "ncm"}]
            raise mobile_recognizer.NcmRateLimitError("网易云音频指纹接口限流（操作频繁）")

        with mock.patch.object(mobile_recognizer, "_resolve_audio", side_effect=fake_resolve), \
             mock.patch.object(mobile_recognizer, "_download_audio", side_effect=fake_download), \
             mock.patch.object(mobile_recognizer, "_decode_window", side_effect=fake_decode), \
             mock.patch.object(mobile_recognizer, "_read_wav_8k", side_effect=fake_read_wav), \
             mock.patch.object(mobile_recognizer, "_ncm_fingerprint_match", side_effect=fake_match):
            raw = await mobile_recognizer.recognize_tracklist(
                "BVtest", max_segments=6, step_seconds=120.0, window_seconds=15.0, on_progress=progress.append,
            )
        self.assertEqual(calls["n"], 2)
        self.assertEqual(durations, [15.0, 15.0])
        self.assertTrue(raw["rate_limited"])
        self.assertEqual(raw["scanned_segments"], 2)
        self.assertEqual(raw["failed_segments"], 1)
        self.assertEqual(raw["hit_segments"], 1)
        self.assertEqual(len(raw["entries"]), 1)
        self.assertTrue(any("限流" in msg for msg in progress), progress)


if __name__ == "__main__":
    unittest.main()
