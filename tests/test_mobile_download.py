"""移动端音频下载链路离线测试（不访问外网）。

覆盖空错误回归、探测并发上限、网页/JSON 伪 200 拒绝、字符串目标路径、
三条 playurl 线路与 audition 兜底，以及下载失败后的重新解析/硬超时。
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import mobile_recognizer as mr  # noqa: E402


class FakeResponse:
    def __init__(self, payload: dict | None = None, status: int = 200) -> None:
        self._payload = payload if payload is not None else {}
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("GET", "https://api.test/")
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}", request=request, response=httpx.Response(self.status_code)
            )

    def json(self) -> dict:
        return self._payload


class MobileDownloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_candidates_has_non_empty_reason(self) -> None:
        with self.assertRaises(RuntimeError) as ctx:
            await mr._download_audio([], Path("unused"))
        self.assertEqual(str(ctx.exception), "下载音频失败：未解析到可用的音频地址")

    async def test_probe_concurrency_is_capped_and_first_candidate_wins(self) -> None:
        candidates = [
            {"url": f"https://node{i}.test/audio.m4a", "tier": "dash", "expected_size": 100}
            for i in range(9)
        ]
        active = 0
        peak = 0
        probed: list[str] = []

        async def fake_probe(client, url):
            nonlocal active, peak
            probed.append(url)
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.02)
                return url, True, ""
            finally:
                active -= 1

        async def fake_fetch(client, url, dest):
            return 100, 100

        with mock.patch.object(mr, "_probe_url", side_effect=fake_probe), mock.patch.object(
            mr, "_fetch_to_file", side_effect=fake_fetch
        ):
            result = await mr._download_audio(candidates, Path("unused"))
        self.assertEqual(result["url"], candidates[0]["url"])
        self.assertEqual(result["size"], 100)
        self.assertEqual(probed, [c["url"] for c in candidates[: mr._PROBE_CONCURRENCY]])
        self.assertLessEqual(peak, mr._PROBE_CONCURRENCY, f"peak={peak}")
        self.assertGreaterEqual(peak, 1)

    async def test_failed_download_continues_probing_remaining_chunks(self) -> None:
        candidates = [
            {"url": f"https://node{i}.test/audio.m4a", "tier": "dash", "expected_size": 100}
            for i in range(6)
        ]
        probed: list[str] = []
        fetched: list[str] = []

        async def fake_probe(client, url):
            probed.append(url)
            return url, True, ""

        async def fake_fetch(client, url, dest):
            fetched.append(url)
            if len(fetched) <= mr._PROBE_CONCURRENCY:
                raise RuntimeError("first batch download failed")
            return 100, 100

        with mock.patch.object(mr, "_probe_url", side_effect=fake_probe), mock.patch.object(
            mr, "_fetch_to_file", side_effect=fake_fetch
        ):
            result = await mr._download_audio(candidates, Path("unused"))
        self.assertEqual(result["url"], candidates[mr._PROBE_CONCURRENCY]["url"])
        self.assertEqual(probed, [c["url"] for c in candidates])
        self.assertEqual(fetched, [c["url"] for c in candidates[: mr._PROBE_CONCURRENCY + 1]])

    async def test_all_probe_failures_and_download_failures_include_details(self) -> None:
        async def fail_probe(client, url):
            return url, False, f"HTTP 403 {mr._host_of(url)}"

        with mock.patch.object(mr, "_probe_url", side_effect=fail_probe):
            with self.assertRaises(RuntimeError) as ctx:
                await mr._download_audio(
                    [{"url": "https://a.test/x"}, {"url": "https://b.test/y"}], Path("unused")
                )
        message = str(ctx.exception)
        self.assertTrue(message.startswith("下载音频失败：已尝试 2 个节点均不可达（"))
        self.assertIn("HTTP 403", message)
        self.assertFalse(message.rstrip().endswith("："))

        async def ok_probe(client, url):
            return url, True, ""

        async def boom_fetch(client, url, dest):
            raise RuntimeError("socket reset")

        with mock.patch.object(mr, "_probe_url", side_effect=ok_probe), mock.patch.object(
            mr, "_fetch_to_file", side_effect=boom_fetch
        ):
            with self.assertRaises(RuntimeError) as ctx:
                await mr._download_audio([{"url": "https://a.test/x"}], Path("unused"))
        message = str(ctx.exception)
        self.assertTrue(message.startswith("下载音频失败："))
        self.assertIn("socket reset", message.removeprefix("下载音频失败："))
        self.assertFalse(message.rstrip().endswith("："))

        async def short_fetch(client, url, dest):
            return 10, 1000

        with mock.patch.object(mr, "_probe_url", side_effect=ok_probe), mock.patch.object(
            mr, "_fetch_to_file", side_effect=short_fetch
        ):
            with self.assertRaises(RuntimeError) as ctx:
                await mr._download_audio(
                    [{"url": "https://a.test/x", "expected_size": 1000}], Path("unused")
                )
        message = str(ctx.exception)
        self.assertTrue(message.startswith("下载音频失败："))
        self.assertIn("只收到 10 字节", message)
        self.assertFalse(message.rstrip().endswith("："))

    async def test_fetch_to_file_accepts_string_destination(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, headers={"content-length": "5"}, content=b"12345")

        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "audio.m4a"
            transport = httpx.MockTransport(handler)
            async with httpx.AsyncClient(transport=transport) as client:
                written, declared = await mr._fetch_to_file(client, "https://cdn.test/a.m4a", str(dest))
            self.assertEqual((written, declared), (5, 5))
            self.assertEqual(dest.read_bytes(), b"12345")

    async def test_probe_rejects_large_html_and_json_but_accepts_audio(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/html":
                return httpx.Response(
                    200,
                    headers={"content-type": "text/html; charset=utf-8"},
                    content=b"<html>" + b"x" * 4096,
                )
            if request.url.path == "/json":
                return httpx.Response(
                    200, headers={"content-type": "application/json"}, content=b'{"code":-412}' * 256
                )
            return httpx.Response(
                206, headers={"content-type": "audio/mp4"}, content=b"\x00\x00\x00\x20ftyp" + b"\x00" * 4096
            )

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            for path in ("/html", "/json"):
                url, ok, note = await mr._probe_url(client, f"https://cdn.test{path}")
                self.assertFalse(ok, path)
                self.assertIn("返回网页而非音频", note)
            url, ok, note = await mr._probe_url(client, "https://cdn.test/audio")
            self.assertTrue(ok, note)
            self.assertEqual(url, "https://cdn.test/audio")

    async def test_resolve_audio_requests_three_playurl_variants_and_keeps_audition_last(self) -> None:
        calls: list[tuple[str, dict]] = []
        view_payload = {
            "code": 0,
            "data": {
                "title": "测试视频",
                "owner": {"name": "UP"},
                "duration": 100,
                "cid": 123,
                "pages": [{"cid": 123, "duration": 100}],
            },
        }
        dash_payload = {
            "code": 0,
            "data": {
                "dash": {
                    "audio": [
                        {
                            "baseUrl": "https://dash.test/high.m4a",
                            "codecs": "mp4a.40.2",
                            "bandwidth": 128000,
                        },
                        {
                            "baseUrl": "https://dash.test/low.m4a",
                            "codecs": "mp4a.40.2",
                            "bandwidth": 64000,
                        },
                    ]
                },
                "audition": {"durl": [{"url": "https://audition.test/trial.m4a", "size": 4096}]},
            },
        }
        html5_payload = {
            "code": 0,
            "data": {
                "durl": [
                    {
                        "url": "https://upos-sz-estghw.bilivideo.com/x.mp4?sig=1",
                        "size": 2048,
                    }
                ]
            },
        }
        plain_payload = {
            "code": 0,
            "data": {
                "durl": [
                    {
                        "url": "https://upos-sz-mirrorhwo1.bilivideo.com/y.mp4?sig=2",
                        "size": 3072,
                    }
                ],
                "audition": {
                    "dash": {
                        "audio": [
                            {
                                "baseUrl": "https://audition-dash.test/trial.m4a",
                                "codecs": "mp4a",
                                "bandwidth": 32000,
                            }
                        ]
                    }
                },
            },
        }

        class FakeClient:
            def __init__(self, *args, **kwargs) -> None:
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url: str, params: dict | None = None) -> FakeResponse:
                calls.append((url, dict(params or {})))
                if "web-interface/view" in url:
                    return FakeResponse(view_payload)
                if params and params.get("platform") == "html5":
                    return FakeResponse(html5_payload)
                if params and params.get("fnval") == 16:
                    return FakeResponse(dash_payload)
                return FakeResponse(plain_payload)

        with mock.patch.object(mr, "httpx") as httpx_mock, mock.patch.object(
            mr, "extract_bvid", new=mock.AsyncMock(return_value="BV1test")
        ), mock.patch.object(mr, "extract_page", return_value=1):
            httpx_mock.AsyncClient.side_effect = FakeClient
            result = await mr._resolve_audio("https://www.bilibili.com/video/BV1test")

        playurl_calls = [params for url, params in calls if "player/playurl" in url]
        self.assertEqual(len(calls), 4, calls)
        self.assertEqual(len(playurl_calls), 3, playurl_calls)
        self.assertTrue(any(p.get("platform") == "html5" for p in playurl_calls))
        self.assertTrue(any(p.get("fnval") == 16 and p.get("try_look") == 1 for p in playurl_calls))
        self.assertTrue(any(p.get("fnval") == 0 and p.get("qn") == 16 for p in playurl_calls))

        candidates = result["candidates"]
        self.assertEqual(result["urls"], [c["url"] for c in candidates])
        self.assertEqual(len({c["url"] for c in candidates}), len(candidates))
        tiers = [c["tier"] for c in candidates]
        self.assertEqual(tiers[:2], ["dash", "dash"])
        self.assertTrue(candidates[0]["url"].endswith("low.m4a"), candidates[0])
        self.assertEqual(tiers[-1], "audition")
        self.assertTrue(any("mirrorhwo1" in url for url in result["urls"]))
        self.assertTrue(any("audition-dash.test" in url for url in result["urls"]))

    async def test_download_refreshes_playurl_once_after_failure(self) -> None:
        original = {"candidates": [{"url": "https://old.test/audio.m4a"}]}
        refreshed = {"candidates": [{"url": "https://new.test/audio.m4a"}]}
        attempted: list[list[str]] = []

        async def fake_download(candidates, dest):
            attempted.append([c["url"] for c in candidates])
            if len(attempted) == 1:
                raise RuntimeError("下载音频失败：旧地址 HTTP 403")
            return {"url": "https://new.test/audio.m4a"}

        resolve = mock.AsyncMock(return_value=refreshed)
        with mock.patch.object(mr, "_download_audio", side_effect=fake_download), mock.patch.object(
            mr, "_resolve_audio", new=resolve
        ):
            got = await mr._download_audio_with_refresh(
                "BV1test", original, Path("unused"), time.monotonic() + 30.0
            )
        self.assertIs(got, refreshed)
        self.assertEqual(attempted, [["https://old.test/audio.m4a"], ["https://new.test/audio.m4a"]])
        resolve.assert_awaited_once_with("BV1test")

    async def test_download_retry_failure_keeps_first_and_second_details(self) -> None:
        refreshed = {"candidates": [{"url": "https://new.test/audio.m4a"}]}
        download = mock.AsyncMock(side_effect=RuntimeError("下载音频失败：节点不可达"))
        with mock.patch.object(mr, "_download_audio", new=download), mock.patch.object(
            mr, "_resolve_audio", new=mock.AsyncMock(return_value=refreshed)
        ):
            with self.assertRaises(RuntimeError) as ctx:
                await mr._download_audio_with_refresh(
                    "BV1test", refreshed, Path("unused"), time.monotonic() + 30.0
                )
        self.assertEqual(download.await_count, 2)
        message = str(ctx.exception)
        self.assertTrue(message.startswith("下载音频失败："))
        self.assertIn("重新解析播放地址后仍失败", message)
        self.assertIn("节点不可达", message)
        self.assertFalse(message.rstrip().endswith("："))

    async def test_download_hard_timeout_reports_clear_error_without_retry(self) -> None:
        async def slow_download(candidates, dest):
            await asyncio.sleep(1.0)

        resolve = mock.AsyncMock()
        started = time.monotonic()
        with mock.patch.object(mr, "_download_audio", side_effect=slow_download), mock.patch.object(
            mr, "_resolve_audio", new=resolve
        ):
            with self.assertRaises(RuntimeError) as ctx:
                await mr._download_audio_with_refresh(
                    "BV1test", {"candidates": [{"url": "https://slow.test/a"}]}, Path("unused"), time.monotonic() + 0.05
                )
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.8)
        self.assertIn("下载音频失败：超过下载时限", str(ctx.exception))
        self.assertFalse(str(ctx.exception).rstrip().endswith("："))
        resolve.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
