"""离线安全回归：任务历史路径穿越、图片代理/封面 URL 校验。"""
from __future__ import annotations

import asyncio
import atexit
import json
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
    _security_data_dir = tempfile.mkdtemp(prefix="bilisong-security-test-")
    atexit.register(shutil.rmtree, _security_data_dir, ignore_errors=True)
    os.environ["BILISONG_DATA"] = _security_data_dir

import httpx
from fastapi.testclient import TestClient
from unittest.mock import AsyncMock

import app as app_module
from backend import bilibili


class _ChunkStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk


class JobHistorySecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.history_dir = root / "history"
        self.history_dir.mkdir()
        self.history_dir.joinpath("account.json").write_text(
            json.dumps({"MUSIC_U": "secret-cookie", "token": "secret-token"}),
            encoding="utf-8",
        )
        patcher = mock.patch.object(app_module, "HISTORY_DIR", self.history_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.job_id = "security-job-1"
        self.history_dir.joinpath(f"{self.job_id}.json").write_text(
            json.dumps({"job_id": self.job_id, "status": "done", "stage": "done"}),
            encoding="utf-8",
        )
        app_module.JOBS.pop(self.job_id, None)
        self.addCleanup(app_module.JOBS.pop, self.job_id, None)
        self.client = TestClient(app_module.app, client=("127.0.0.1", 50000))
        self.addCleanup(self.client.close)

    def test_legitimate_history_get_and_cancel_still_work(self) -> None:
        for method, path in (
            ("get", f"/api/jobs/{self.job_id}"),
            ("post", f"/api/jobs/{self.job_id}/cancel"),
        ):
            response = getattr(self.client, method)(path)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["job_id"], self.job_id)

    def test_traversal_cannot_read_other_data_files(self) -> None:
        responses = [
            self.client.get("/api/jobs/..%5Caccount"),
            self.client.post("/api/jobs/..%5Caccount/cancel"),
        ]
        for response in responses:
            self.assertEqual(response.status_code, 404, response.text)
            self.assertNotIn("secret-cookie", response.text)
            self.assertNotIn("secret-token", response.text)

    def test_non_whitelisted_id_is_rejected_even_when_file_exists(self) -> None:
        self.history_dir.joinpath("bad.id.json").write_text(
            json.dumps({"job_id": "bad.id"}), encoding="utf-8"
        )
        self.assertEqual(self.client.get("/api/jobs/bad.id").status_code, 404)
        self.assertEqual(self.client.post("/api/jobs/bad.id/cancel").status_code, 404)


class ImageUrlValidationTests(unittest.TestCase):
    def test_rejects_userinfo_ports_schemes_and_lookalike_hosts(self) -> None:
        bad_urls = (
            "https://hdslb.com:pass@127.0.0.1/a.jpg",
            "https://hdslb.com@evil.example/a.jpg",
            "https://user@hdslb.com/a.jpg",
            "https://@hdslb.com/a.jpg",
            "ftp://i0.hdslb.com/a.jpg",
            "file:///etc/passwd",
            "https://127.0.0.1/a.jpg",
            "https://localhost/a.jpg",
            "https://hdslb.com.evil.example/a.jpg",
            "https://evilbilibili.com/a.jpg",
            "https://i0.hdslb.com:8443/a.jpg",
            "https://i0.hdslb.com:0/a.jpg",
            "https://i0.hdslb.com:99999/a.jpg",
            "//evil.example/a.jpg",
        )
        for url in bad_urls:
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    bilibili._normalize_image_url(url)

    def test_accepts_bilibili_hosts_and_upgrades_http(self) -> None:
        cases = (
            ("https://i0.hdslb.com/bfs/a.jpg", "i0.hdslb.com", 443),
            ("//i0.hdslb.com/bfs/a.jpg", "i0.hdslb.com", 443),
            ("http://i0.hdslb.com/bfs/a.jpg", "i0.hdslb.com", 443),
            ("https://i0.hdslb.com:443/bfs/a.jpg", "i0.hdslb.com", 443),
            ("https://hdslb.com./bfs/a.jpg", "hdslb.com", 443),
            ("https://i0.biliimg.com/bfs/a.jpg", "i0.biliimg.com", 443),
            ("https://i0.bilibili.com/bfs/a.jpg", "i0.bilibili.com", 443),
        )
        for url, host, port in cases:
            with self.subTest(url=url):
                target, actual_host, actual_port = bilibili._normalize_image_url(url)
                self.assertEqual(actual_host, host)
                self.assertEqual(actual_port, port)
                self.assertTrue(target.startswith("https://"), target)

    def test_private_dns_answer_is_rejected(self) -> None:
        async def run() -> None:
            for address in ("127.0.0.1", "10.0.0.5", "::1", "169.254.169.254", "::ffff:127.0.0.1"):
                with self.subTest(address=address):
                    with mock.patch.object(
                        bilibili, "_resolve_image_host_ips", new=AsyncMock(return_value=[address])
                    ):
                        with self.assertRaises(ValueError):
                            await bilibili._validated_image_url("https://i0.hdslb.com/a.jpg")

        asyncio.run(run())

    def test_dns_failure_is_not_treated_as_public(self) -> None:
        async def run() -> None:
            with mock.patch.object(
                bilibili, "_resolve_image_host_ips", new=AsyncMock(side_effect=OSError("dns down"))
            ):
                with self.assertRaises(RuntimeError):
                    await bilibili._validated_image_url("https://i0.hdslb.com/a.jpg")
            with mock.patch.object(
                bilibili, "_resolve_image_host_ips", new=AsyncMock(return_value=[])
            ):
                with self.assertRaises(RuntimeError):
                    await bilibili._validated_image_url("https://i0.hdslb.com/a.jpg")

        asyncio.run(run())

    def test_fetch_entrypoint_shares_validation_before_any_request(self) -> None:
        with self.assertRaises(ValueError):
            asyncio.run(bilibili.fetch_image_bytes("https://hdslb.com:pass@127.0.0.1/a.jpg"))


class ImageFetchTests(unittest.TestCase):
    def _request_with_transport(self, handler, url: str):
        transport = httpx.MockTransport(handler)

        async def run():
            async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
                return await bilibili._fetch_image_with_client(client, url)

        return asyncio.run(run())

    def test_valid_jpeg_is_returned_and_http_is_upgraded(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return httpx.Response(
                200,
                headers={"content-type": "image/jpeg; charset=binary"},
                content=b"\xff\xd8\xff\xe0test-jpeg",
                request=request,
            )

        with mock.patch.object(
            bilibili, "_resolve_image_host_ips", new=AsyncMock(return_value=["203.0.114.10"])
        ):
            content, content_type = self._request_with_transport(handler, "http://i0.hdslb.com/a.jpg")
        self.assertEqual(content, b"\xff\xd8\xff\xe0test-jpeg")
        self.assertEqual(content_type, "image/jpeg")
        self.assertEqual(seen, ["https://i0.hdslb.com/a.jpg"])

    def test_redirect_to_private_dns_is_rejected_before_second_request(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return httpx.Response(
                302,
                headers={"location": "https://i1.hdslb.com/private.jpg"},
                content=b"",
                request=request,
            )

        async def resolve(host: str, port: int) -> list[str]:
            return ["203.0.114.10"] if host == "i0.hdslb.com" else ["127.0.0.1"]

        with mock.patch.object(bilibili, "_resolve_image_host_ips", side_effect=resolve):
            with self.assertRaises(ValueError):
                self._request_with_transport(handler, "https://i0.hdslb.com/redirect.jpg")
        self.assertEqual(seen, ["https://i0.hdslb.com/redirect.jpg"])

    def test_redirect_to_disallowed_host_is_rejected_before_second_request(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return httpx.Response(
                302,
                headers={"location": "https://evil.example/private.jpg"},
                content=b"",
                request=request,
            )

        with mock.patch.object(
            bilibili, "_resolve_image_host_ips", new=AsyncMock(return_value=["203.0.114.10"])
        ):
            with self.assertRaises(ValueError):
                self._request_with_transport(handler, "https://i0.hdslb.com/redirect.jpg")
        self.assertEqual(seen, ["https://i0.hdslb.com/redirect.jpg"])

    def test_html_content_type_is_rejected(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                content=b"<html>not an image</html>",
                request=request,
            )

        with mock.patch.object(
            bilibili, "_resolve_image_host_ips", new=AsyncMock(return_value=["203.0.114.10"])
        ):
            with self.assertRaises(RuntimeError):
                self._request_with_transport(handler, "https://i0.hdslb.com/a.jpg")

    def test_declared_and_streamed_size_limits_are_enforced(self) -> None:
        def declared_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "image/jpeg", "content-length": "9"},
                content=b"123456789",
                request=request,
            )

        def streamed_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "image/jpeg"},
                stream=_ChunkStream([b"1234", b"56789"]),
                request=request,
            )

        async def resolve(host: str, port: int) -> list[str]:
            return ["203.0.114.10"]

        for handler in (declared_handler, streamed_handler):
            with self.subTest(handler=handler.__name__):
                with mock.patch.object(bilibili, "IMAGE_MAX_BYTES", 8), mock.patch.object(
                    bilibili, "_resolve_image_host_ips", side_effect=resolve
                ):
                    with self.assertRaises(RuntimeError):
                        self._request_with_transport(handler, "https://i0.hdslb.com/a.jpg")


class ImageProxyRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app_module.app, client=("127.0.0.1", 50000))
        self.addCleanup(self.client.close)

    def test_invalid_url_returns_400_without_fetching(self) -> None:
        # 校验在 DNS 与网络请求之前完成；不合法的 URL 不会触发任何外连。
        response = self.client.get(
            "/api/image", params={"url": "https://hdslb.com:pass@127.0.0.1/a.jpg"}
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("无效的图片地址", response.json()["detail"])

    def test_value_error_from_fetch_maps_to_400(self) -> None:
        async def fail(url: str):
            raise ValueError("仅支持代理 B 站图片")

        with mock.patch.object(app_module, "fetch_image_bytes", side_effect=fail):
            response = self.client.get("/api/image", params={"url": "https://evil.example/a.jpg"})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("仅支持代理 B 站图片", response.json()["detail"])

    def test_success_preserves_content_type_and_cache_header(self) -> None:
        async def ok(url: str):
            return b"image-bytes", "image/png"

        with mock.patch.object(app_module, "fetch_image_bytes", side_effect=ok):
            response = self.client.get("/api/image", params={"url": "https://i0.hdslb.com/a.png"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.content, b"image-bytes")
        self.assertTrue(response.headers["content-type"].startswith("image/png"))
        self.assertEqual(response.headers["cache-control"], "public, max-age=86400")

    def test_unexpected_fetch_error_maps_to_404(self) -> None:
        async def fail(url: str):
            raise RuntimeError("upstream unavailable")

        with mock.patch.object(app_module, "fetch_image_bytes", side_effect=fail):
            response = self.client.get("/api/image", params={"url": "https://i0.hdslb.com/a.jpg"})
        self.assertEqual(response.status_code, 404, response.text)
        self.assertIn("图片获取失败", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
