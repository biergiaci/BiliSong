"""BV 号输入 → /api/analyze → 轮询 /api/jobs/{id} 的回归测试（离线，不访问外网）。

覆盖：小写 bv 前缀输入、带分享文案/链接输入、b23 短链跳转、纯 BV 号完整任务流程、
错误场景下 error/message 字段可读，以及非法输入/不存在任务的可读错误信息。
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

# app 导入会创建 data 目录并加载登录态，测试与真实数据隔离。
if "app" not in sys.modules:
    _TEMP_DATA = tempfile.mkdtemp(prefix="bilisong-bv-flow-")
    os.environ.setdefault("BILISONG_DATA", _TEMP_DATA)
    atexit.register(shutil.rmtree, _TEMP_DATA, ignore_errors=True)

import app as app_module  # noqa: E402
from backend import bilibili as bilibili_module  # noqa: E402


def _fake_video_info(bvid: str = "BV1wZG8zuETq") -> dict:
    return {
        "bvid": bvid,
        "aid": 1,
        "title": "test video",
        "pic": "",
        "desc": "小尖尖 - 韩红",
        "owner": "up",
        "duration": 200,
        "tname": "",
        "pages": [],
        "pinned_comment": "",
        "hot_comments": [],
        "comment_note": "",
    }


class BvExtractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_lowercase_bv_prefix_is_normalized(self) -> None:
        self.assertEqual(await app_module.extract_bvid("bv1wZG8zuETq"), "BV1wZG8zuETq")
        self.assertEqual(await app_module.extract_bvid("  bv1jJUDzGEbo  "), "BV1jJUDzGEbo")

    async def test_suffix_case_is_preserved(self) -> None:
        """只有 BV 前缀大小写不敏感；后 10 位 base58 大小写敏感，必须原样保留。"""
        self.assertEqual(await app_module.extract_bvid("bv1wzg8zuetq"), "BV1wzg8zuetq")
        self.assertEqual(await app_module.extract_bvid("BV1WZG8ZUETQ"), "BV1WZG8ZUETQ")

    async def test_share_text_with_full_link(self) -> None:
        text = "【盘点2025上半年爆火の小曲-哔哩哔哩】 https://www.bilibili.com/video/bv1wZG8zuETq/?share_source=copy_web 快来"
        self.assertEqual(await app_module.extract_bvid(text), "BV1wZG8zuETq")

    async def test_share_text_with_direct_bv_number(self) -> None:
        text = "【标题】 复制打开哔哩哔哩 BV1x6kezwEVA 看视频"
        self.assertEqual(await app_module.extract_bvid(text), "BV1x6kezwEVA")

    async def test_b23_short_link_follows_redirect(self) -> None:
        requested: list[str] = []

        class _FakeResp:
            def __init__(self, url: str) -> None:
                self.url = url

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs) -> None:
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args) -> bool:
                return False

            async def get(self, url: str, **kwargs):
                requested.append(url)
                return _FakeResp("https://www.bilibili.com/video/BV1x6kezwEVA/?share_source=copy_web")

        with mock.patch.object(bilibili_module.httpx, "AsyncClient", _FakeAsyncClient):
            bvid = await app_module.extract_bvid("【标题】 https://b23.tv/AbCd123 快来")
        self.assertEqual(bvid, "BV1x6kezwEVA")
        self.assertEqual(requested, ["https://b23.tv/AbCd123"])

    async def test_invalid_input_raises_readable_value_error(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            await app_module.extract_bvid("这不是 B 站链接")
        self.assertIn("未能从输入中识别出有效的 B 站 BV 号或链接", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            await app_module.extract_bvid("   ")
        self.assertIn("请输入 B 站视频链接", str(ctx.exception))


class BvApiFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._jobs_before = set(app_module.JOBS)

    def tearDown(self) -> None:
        for job_id in set(app_module.JOBS) - self._jobs_before:
            app_module.JOBS.pop(job_id, None)
            app_module.TASKS.pop(job_id, None)

    async def _client(self):
        import httpx

        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_module.app),
            base_url="http://testserver",
        )

    async def _wait_job(self, client, job_id: str, timeout: float = 8.0) -> dict:
        deadline = time.monotonic() + timeout
        last: dict = {}
        while time.monotonic() < deadline:
            resp = await client.get(f"/api/jobs/{job_id}")
            self.assertEqual(resp.status_code, 200, resp.text)
            last = resp.json()
            if last.get("status") in ("done", "error", "cancelled"):
                return last
            await asyncio.sleep(0.02)
        self.fail(f"任务 {job_id} 未在 {timeout}s 内进入终态，最后状态：{last}")

    async def test_pure_bv_number_full_api_flow(self) -> None:
        seen_inputs: list[str] = []

        async def fake_fetch(url_or_text, cookie=None):
            seen_inputs.append(url_or_text)
            return _fake_video_info()

        async def fake_text(job_id, parsed, video, platforms=None):
            self.assertEqual([s["title"] for s in parsed["songs"]], ["小尖尖"])
            return [
                {
                    "index": 1,
                    "query_title": "小尖尖",
                    "query_artist": "韩红",
                    "recognized_by": "text",
                    "candidates": [
                        app_module.clean_candidate(
                            {"id": 22, "name": "小尖尖", "artists": "韩红/薛之谦", "album": "", "duration_ms": 0},
                            "qq",
                        )
                    ],
                }
            ]

        async def fail_audio(*args, **kwargs):
            raise AssertionError("文字候选可用时不应调用音频识别")

        async with await self._client() as client:
            with mock.patch.object(app_module, "fetch_video_info", side_effect=fake_fetch), \
                 mock.patch.object(app_module, "build_text_results", side_effect=fake_text), \
                 mock.patch.object(app_module, "build_audio_single_results", side_effect=fail_audio), \
                 mock.patch.object(app_module, "build_audio_tracklist_results", side_effect=fail_audio), \
                 mock.patch.object(app_module, "save_history"):
                resp = await client.post(
                    "/api/analyze",
                    json={"input": "BV1wZG8zuETq", "mode": "smart", "platforms": ["qq"]},
                )
                self.assertEqual(resp.status_code, 200, resp.text)
                payload = resp.json()
                self.assertEqual(payload["bvid"], "BV1wZG8zuETq")
                job_id = payload["job_id"]
                self.assertTrue(job_id)
                job = await self._wait_job(client, job_id)

        self.assertEqual(seen_inputs, ["BV1wZG8zuETq"])
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(job["mode_used"], "text")
        self.assertEqual(len(job["songs"]), 1)
        self.assertEqual(job["songs"][0]["query_title"], "小尖尖")
        self.assertTrue(job["songs"][0]["candidates"])
        self.assertIn("解析到 1 首歌", job["message"])
        self.assertIn("QQ 音乐", job["message"])
        self.assertIsNone(job["error"])

    async def test_share_text_and_lowercase_prefix_via_api(self) -> None:
        async def fake_fetch(url_or_text, cookie=None):
            return _fake_video_info("BV1x6kezwEVA")

        async def fake_text(job_id, parsed, video, platforms=None):
            return [
                {
                    "index": 1,
                    "query_title": "发如雪",
                    "query_artist": "",
                    "recognized_by": "text",
                    "candidates": [
                        app_module.clean_candidate(
                            {"id": 7, "name": "发如雪", "artists": "周杰伦", "album": "", "duration_ms": 0}, "qq"
                        )
                    ],
                }
            ]

        async with await self._client() as client:
            with mock.patch.object(app_module, "fetch_video_info", side_effect=fake_fetch), \
                 mock.patch.object(app_module, "build_text_results", side_effect=fake_text), \
                 mock.patch.object(app_module, "save_history"):
                resp = await client.post(
                    "/api/analyze",
                    json={
                        "input": "【45分钟热门音乐合集-哔哩哔哩】 https://www.bilibili.com/video/bv1x6kezwEVA/ 快来",
                        "mode": "smart",
                        "platforms": ["qq"],
                    },
                )
                self.assertEqual(resp.status_code, 200, resp.text)
                payload = resp.json()
                self.assertEqual(payload["bvid"], "BV1x6kezwEVA")
                job = await self._wait_job(client, payload["job_id"])

        self.assertEqual(job["status"], "done", job)
        self.assertEqual(job["bvid"], "BV1x6kezwEVA")
        self.assertEqual(len(job["songs"]), 1)

    async def test_job_error_exposes_readable_error_and_message(self) -> None:
        async def failing_fetch(url_or_text, cookie=None):
            raise RuntimeError("获取视频信息失败: 啥都木有")

        async with await self._client() as client:
            with mock.patch.object(app_module, "fetch_video_info", side_effect=failing_fetch), \
                 mock.patch.object(app_module, "save_history"):
                resp = await client.post(
                    "/api/analyze",
                    json={"input": "BV1wzg8zuetq", "mode": "smart", "platforms": ["qq"]},
                )
                self.assertEqual(resp.status_code, 200, resp.text)
                payload = resp.json()
                self.assertEqual(payload["bvid"], "BV1wzg8zuetq")
                job = await self._wait_job(client, payload["job_id"])

        self.assertEqual(job["status"], "error")
        self.assertEqual(job["stage"], "error")
        self.assertEqual(job["error"], "获取视频信息失败: 啥都木有")
        self.assertEqual(job["message"], "识别失败：获取视频信息失败: 啥都木有")
        self.assertIn("啥都木有", job["message"])
        self.assertTrue(job["error"].strip())
        self.assertTrue(job["message"].strip())

    async def test_analyze_rejects_unrecognized_input_with_readable_detail(self) -> None:
        async with await self._client() as client:
            resp = await client.post("/api/analyze", json={"input": "这不是 B 站链接", "platforms": ["qq"]})
            self.assertEqual(resp.status_code, 400)
            self.assertIn("未能从输入中识别出有效的 B 站 BV 号或链接", resp.json()["detail"])
            resp = await client.post("/api/analyze", json={"input": "   ", "platforms": ["qq"]})
            self.assertEqual(resp.status_code, 400)
            self.assertIn("请输入 B 站视频链接或 BV 号", resp.json()["detail"])

    async def test_unknown_job_returns_readable_404(self) -> None:
        async with await self._client() as client:
            resp = await client.get("/api/jobs/does-not-exist")
        self.assertEqual(resp.status_code, 404)
        self.assertIn("任务不存在或已过期", resp.json()["detail"])


if __name__ == "__main__":
    unittest.main()
