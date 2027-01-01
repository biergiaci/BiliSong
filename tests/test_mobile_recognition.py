"""移动端识别统计与降级语义离线测试（不访问外网、不解码真实音频）。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import mobile_recognizer as mr  # noqa: E402


def _meta(duration: float = 100.0) -> dict:
    return {
        "duration": duration,
        "title": "mock video",
        "owner": "up",
        "urls": ["https://example.invalid/a.m4a"],
        "candidates": [{"url": "https://example.invalid/a.m4a", "tier": "dash", "expected_size": 0}],
    }


def _hit(title: str) -> dict:
    return {
        "title": title,
        "artist": "Artist X",
        "album": "",
        "track_id": "1",
        "url": "https://music.163.com/song?id=1",
        "source": "ncm",
    }


class _RecognizeTestBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        env = mock.patch.dict(os.environ, {"BILISONG_DATA": self._tmp.name})
        env.start()
        self.addCleanup(env.stop)


class MobileSingleRecognitionTests(_RecognizeTestBase):
    async def test_all_windows_decode_failure_raises_with_detail(self) -> None:
        with mock.patch.object(mr, "_resolve_audio", new=mock.AsyncMock(return_value=_meta(100.0))), mock.patch.object(
            mr, "_download_audio", new=mock.AsyncMock(return_value={})
        ), mock.patch.object(mr, "_decode_window", side_effect=RuntimeError("no decoder")) as decode, mock.patch.object(
            mr, "_read_wav_8k"
        ) as read_wav, mock.patch.object(mr, "_ncm_fingerprint_match", new=mock.AsyncMock()) as match:
            with self.assertRaises(RuntimeError) as ctx:
                await mr.recognize_single("BVtest")
        message = str(ctx.exception)
        self.assertTrue(message.startswith("音频识别失败："))
        self.assertIn("解码失败", message)
        self.assertIn("no decoder", message)
        self.assertEqual(decode.call_count, 5)
        read_wav.assert_not_called()
        match.assert_not_awaited()

    async def test_rate_limit_on_first_window_returns_no_match_with_flag(self) -> None:
        with mock.patch.object(mr, "_resolve_audio", new=mock.AsyncMock(return_value=_meta(100.0))), mock.patch.object(
            mr, "_download_audio", new=mock.AsyncMock(return_value={})
        ), mock.patch.object(mr, "_decode_window"), mock.patch.object(
            mr, "_read_wav_8k", return_value=np.zeros(8000, dtype=np.float32)
        ), mock.patch.object(
            mr, "_ncm_fingerprint_match", new=mock.AsyncMock(side_effect=mr.NcmRateLimitError("limited"))
        ) as match:
            result = await mr.recognize_single("BVtest")
        self.assertEqual(result["verdict"], "NO_MATCH")
        self.assertEqual(result["windows_scanned"], 1)
        self.assertTrue(result["rate_limited"])
        self.assertEqual(len(result["window_errors"]), 1)
        self.assertIn("指纹限流", result["window_errors"][0])
        self.assertIn("limited", result["window_errors"][0])
        self.assertEqual(match.await_count, 1)

    async def test_fingerprint_interface_failures_do_not_raise_as_all_decode_failed(self) -> None:
        with mock.patch.object(mr, "_resolve_audio", new=mock.AsyncMock(return_value=_meta(100.0))), mock.patch.object(
            mr, "_download_audio", new=mock.AsyncMock(return_value={})
        ), mock.patch.object(mr, "_decode_window"), mock.patch.object(
            mr, "_read_wav_8k", return_value=np.zeros(8000, dtype=np.float32)
        ), mock.patch.object(
            mr, "_ncm_fingerprint_match", new=mock.AsyncMock(side_effect=RuntimeError("fingerprint timeout"))
        ) as match:
            result = await mr.recognize_single("BVtest")
        self.assertEqual(result["verdict"], "NO_MATCH")
        self.assertEqual(result["windows_scanned"], 5)
        self.assertFalse(result["rate_limited"])
        self.assertEqual(len(result["window_errors"]), 5)
        self.assertTrue(all("指纹失败" in item for item in result["window_errors"]))
        self.assertTrue(all("fingerprint timeout" in item for item in result["window_errors"]))
        self.assertEqual(match.await_count, 5)

    async def test_decode_failure_does_not_count_as_scanned_and_later_window_can_match(self) -> None:
        with mock.patch.object(mr, "_resolve_audio", new=mock.AsyncMock(return_value=_meta(100.0))), mock.patch.object(
            mr, "_download_audio", new=mock.AsyncMock(return_value={})
        ), mock.patch.object(
            mr, "_decode_window", side_effect=[RuntimeError("bad window"), None, None, None, None]
        ), mock.patch.object(
            mr, "_read_wav_8k", return_value=np.zeros(8000, dtype=np.float32)
        ), mock.patch.object(
            mr, "_ncm_fingerprint_match", new=mock.AsyncMock(return_value=[_hit("Song A")])
        ) as match:
            result = await mr.recognize_single("BVtest")
        self.assertEqual(result["verdict"], "MATCH_FOUND")
        self.assertEqual(result["windows_scanned"], 1)
        self.assertFalse(result["rate_limited"])
        self.assertEqual(len(result["window_errors"]), 1)
        self.assertIn("解码失败", result["window_errors"][0])
        self.assertEqual(result["winner"]["candidate_title"], "Song A")
        self.assertEqual(match.await_count, 1)


class MobileTracklistRecognitionTests(_RecognizeTestBase):
    async def _run_tracklist(self, *, decode_side_effect=None, match=None, download=None):
        kwargs = {"max_segments": 5, "step_seconds": 120.0, "window_seconds": 12.0}
        with mock.patch.object(mr, "_resolve_audio", new=mock.AsyncMock(return_value=_meta(700.0))), mock.patch.object(
            mr,
            "_download_audio",
            new=download or mock.AsyncMock(return_value={}),
        ), mock.patch.object(mr, "_decode_window", side_effect=decode_side_effect) as decode, mock.patch.object(
            mr, "_read_wav_8k", return_value=np.zeros(8000, dtype=np.float32)
        ), mock.patch.object(
            mr, "_ncm_fingerprint_match", new=match or mock.AsyncMock(return_value=[])
        ):
            result = await mr.recognize_tracklist("BVtest", **kwargs)
        return result, decode

    async def test_all_segments_decode_failure_still_raises_with_decoder_detail(self) -> None:
        match = mock.AsyncMock()
        with self.assertRaises(RuntimeError) as ctx:
            await self._run_tracklist(decode_side_effect=RuntimeError("no decoder"), match=match)
        message = str(ctx.exception)
        self.assertIn("音频扫描失败：所有分段的解码或指纹都失败（", message)
        self.assertIn("解码失败", message)
        self.assertIn("no decoder", message)
        match.assert_not_awaited()

    async def test_all_segments_rate_limited_returns_partial_result_without_raising(self) -> None:
        match = mock.AsyncMock(side_effect=mr.NcmRateLimitError("limited"))
        result, _ = await self._run_tracklist(decode_side_effect=None, match=match)
        self.assertTrue(result["rate_limited"])
        self.assertEqual(result["total_segments"], 5)
        self.assertEqual(result["scanned_segments"], 1)
        self.assertEqual(result["failed_segments"], 1)
        self.assertEqual(result["hit_segments"], 0)
        self.assertEqual(result["entries"], [])
        self.assertEqual(len(result["segment_errors"]), 1)
        self.assertIn("指纹限流", result["segment_errors"][0])
        self.assertEqual(match.await_count, 1)

    async def test_all_segments_fingerprint_failure_raises_with_interface_detail(self) -> None:
        match = mock.AsyncMock(side_effect=RuntimeError("fingerprint timeout"))
        with self.assertRaises(RuntimeError) as ctx:
            await self._run_tracklist(decode_side_effect=None, match=match)
        message = str(ctx.exception)
        self.assertIn("音频扫描失败：所有分段的解码或指纹都失败（", message)
        self.assertIn("指纹失败", message)
        self.assertIn("fingerprint timeout", message)
        self.assertEqual(match.await_count, 5)

    async def test_decode_failures_do_not_inflate_scanned_segments(self) -> None:
        decode_side_effect = [RuntimeError("bad decode 1"), None, None, RuntimeError("bad decode 2"), None]
        match = mock.AsyncMock(
            side_effect=[[_hit("Song A")], RuntimeError("fingerprint timeout"), [_hit("Song B")]]
        )
        result, decode = await self._run_tracklist(decode_side_effect=decode_side_effect, match=match)
        self.assertEqual(decode.call_count, 5)
        self.assertEqual(result["total_segments"], 5)
        self.assertEqual(result["scanned_segments"], 3)
        self.assertEqual(result["failed_segments"], 3)
        self.assertEqual(result["hit_segments"], 2)
        self.assertFalse(result["rate_limited"])
        self.assertFalse(result["stopped_early"])
        self.assertEqual([e["title"] for e in result["entries"]], ["Song A", "Song B"])
        self.assertEqual(len(result["segment_errors"]), 3)
        self.assertTrue(any("bad decode 1" in item for item in result["segment_errors"]))
        self.assertTrue(any("指纹失败" in item for item in result["segment_errors"]))
        self.assertTrue(any("bad decode 2" in item for item in result["segment_errors"]))

    async def test_download_failure_surfaces_reason_and_retries_resolution(self) -> None:
        download = mock.AsyncMock(side_effect=RuntimeError("下载音频失败：节点不可达"))
        with self.assertRaises(RuntimeError) as ctx:
            await self._run_tracklist(decode_side_effect=None, download=download)
        message = str(ctx.exception)
        self.assertTrue(message.startswith("下载音频失败："))
        self.assertIn("重新解析播放地址后仍失败", message)
        self.assertIn("节点不可达", message)
        self.assertFalse(message.rstrip().endswith("："))
        self.assertEqual(download.await_count, 2)


if __name__ == "__main__":
    unittest.main()
