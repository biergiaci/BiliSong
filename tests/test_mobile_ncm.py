"""网易云指纹客户端离线测试（不访问外网、不实际等待限流重试）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

import httpx
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import mobile_recognizer as mr  # noqa: E402


def _response(status: int = 200, **kwargs) -> httpx.Response:
    request = httpx.Request("POST", mr._NCM_ENDPOINT)
    return httpx.Response(status, request=request, **kwargs)


class MobileNcmTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_429_retries_then_reports_rate_limit(self) -> None:
        sleep = mock.AsyncMock()
        post = mock.AsyncMock(
            side_effect=[_response(429, text="slow down"), _response(429, text="slow down"), _response(429, text="slow down")]
        )
        with mock.patch.object(mr, "encode_fingerprint", return_value="raw"), mock.patch.object(
            mr, "_ncm_post_paced", new=post
        ), mock.patch.object(mr.asyncio, "sleep", new=sleep):
            with self.assertRaises(mr.NcmRateLimitError) as ctx:
                await mr._ncm_fingerprint_match(np.zeros(16000, dtype=np.float32), 12.0)
        self.assertEqual(post.await_count, 3)
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [2.0, 5.0])
        message = str(ctx.exception)
        self.assertIn("限流", message)
        self.assertIn("HTTP 429", message)

    async def test_http_429_then_success_returns_hits(self) -> None:
        sleep = mock.AsyncMock()
        success = _response(
            200,
            json={
                "code": 0,
                "data": {
                    "result": [{"song": {"name": "Song A", "artists": [{"name": "Artist X"}], "id": 1}}]
                },
            },
        )
        post = mock.AsyncMock(side_effect=[_response(429, text="slow down"), success])
        with mock.patch.object(mr, "encode_fingerprint", return_value="raw"), mock.patch.object(
            mr, "_ncm_post_paced", new=post
        ), mock.patch.object(mr.asyncio, "sleep", new=sleep):
            hits = await mr._ncm_fingerprint_match(np.zeros(16000, dtype=np.float32), 12.0)
        self.assertEqual(post.await_count, 2)
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [2.0])
        self.assertEqual([h["title"] for h in hits], ["Song A"])
        self.assertEqual(hits[0]["artist"], "Artist X")

    async def test_http_200_throttle_body_retries_and_raises_rate_limit(self) -> None:
        sleep = mock.AsyncMock()
        throttled = {"code": 405, "message": "操作频繁"}
        post = mock.AsyncMock(side_effect=[_response(200, json=throttled) for _ in range(3)])
        with mock.patch.object(mr, "encode_fingerprint", return_value="raw"), mock.patch.object(
            mr, "_ncm_post_paced", new=post
        ), mock.patch.object(mr.asyncio, "sleep", new=sleep):
            with self.assertRaises(mr.NcmRateLimitError):
                await mr._ncm_fingerprint_match(np.zeros(16000, dtype=np.float32), 12.0)
        self.assertEqual(post.await_count, 3)
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [2.0, 5.0])

    async def test_non_json_response_has_context_and_is_not_retried(self) -> None:
        post = mock.AsyncMock(
            return_value=_response(200, headers={"content-type": "text/html"}, content=b"<html>challenge</html>")
        )
        with mock.patch.object(mr, "encode_fingerprint", return_value="raw"), mock.patch.object(
            mr, "_ncm_post_paced", new=post
        ):
            with self.assertRaises(RuntimeError) as ctx:
                await mr._ncm_fingerprint_match(np.zeros(16000, dtype=np.float32), 12.0)
        message = str(ctx.exception)
        self.assertEqual(post.await_count, 1)
        self.assertIn("非 JSON", message)
        self.assertIn("HTTP 200", message)
        self.assertIn("<html>challenge</html>", message)

    async def test_http_error_body_is_surfaced(self) -> None:
        post = mock.AsyncMock(return_value=_response(502, text="upstream unavailable"))
        with mock.patch.object(mr, "encode_fingerprint", return_value="raw"), mock.patch.object(
            mr, "_ncm_post_paced", new=post
        ):
            with self.assertRaises(RuntimeError) as ctx:
                await mr._ncm_fingerprint_match(np.zeros(16000, dtype=np.float32), 12.0)
        message = str(ctx.exception)
        self.assertIn("HTTP 502", message)
        self.assertIn("upstream unavailable", message)

    async def test_malformed_payload_items_are_ignored(self) -> None:
        post = mock.AsyncMock(
            return_value=_response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "result": [
                            "not-a-dict",
                            {"song": "not-a-dict"},
                            {"song": {"name": "Song A", "artists": [{"name": "Artist X"}], "id": 1}},
                        ]
                    },
                },
            )
        )
        with mock.patch.object(mr, "encode_fingerprint", return_value="raw"), mock.patch.object(
            mr, "_ncm_post_paced", new=post
        ):
            hits = await mr._ncm_fingerprint_match(np.zeros(16000, dtype=np.float32), 12.0)
        self.assertEqual([h["title"] for h in hits], ["Song A"])

    async def test_public_wrapper_flattens_and_converts_input(self) -> None:
        inner = mock.AsyncMock(return_value=[{"title": "Song A"}])
        with mock.patch.object(mr, "_ncm_fingerprint_match", new=inner):
            pcm = np.array([[0.0, 0.5], [-0.5, 1.0]], dtype=np.float64)
            result = await mr.ncm_fingerprint_match(pcm, 12, timeout=7)
        self.assertEqual(result, [{"title": "Song A"}])
        inner.assert_awaited_once()
        args, kwargs = inner.await_args
        passed = args[0]
        self.assertIsInstance(passed, np.ndarray)
        self.assertEqual(passed.dtype, np.float32)
        self.assertEqual(passed.shape, (4,))
        self.assertEqual(args[1], 12.0)
        self.assertEqual(kwargs, {"timeout": 7.0})

    async def test_public_wrapper_rejects_empty_audio_without_calling_private(self) -> None:
        inner = mock.AsyncMock()
        with mock.patch.object(mr, "_ncm_fingerprint_match", new=inner):
            with self.assertRaises(ValueError):
                await mr.ncm_fingerprint_match(np.array([], dtype=np.float32), 12.0)
        inner.assert_not_awaited()

    async def test_public_wrapper_propagates_rate_limit(self) -> None:
        inner = mock.AsyncMock(side_effect=mr.NcmRateLimitError("limit"))
        with mock.patch.object(mr, "_ncm_fingerprint_match", new=inner):
            with self.assertRaises(mr.NcmRateLimitError):
                await mr.ncm_fingerprint_match(np.zeros(8000, dtype=np.float32), 12.0)


if __name__ == "__main__":
    unittest.main()
