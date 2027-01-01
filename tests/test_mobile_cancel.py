"""桌面 ffmpeg 解码的可取消性离线测试。"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import mobile_recognizer as mr  # noqa: E402


class _FakeProc:
    def __init__(self, output_path: Path | None = None) -> None:
        self.returncode: int | None = None
        self.output_path = output_path
        self.started = asyncio.Event()
        self.terminate_calls = 0
        self.kill_calls = 0

    async def communicate(self) -> tuple[bytes, bytes]:
        self.started.set()
        if self.output_path is not None:
            self.output_path.write_bytes(b"\0" * 128)
            self.returncode = 0
            return b"", b""
        await asyncio.Event().wait()
        return b"", b""

    def terminate(self) -> None:
        self.terminate_calls += 1
        if self.returncode is None:
            self.returncode = -15

    def kill(self) -> None:
        self.kill_calls += 1
        if self.returncode is None:
            self.returncode = -9

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = -15
        return self.returncode


class MobileDecodeCancelTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_terminates_and_reaps_ffmpeg(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            src = work / "audio.m4a"
            src.write_bytes(b"fake")
            dst = work / "window.wav"
            proc = _FakeProc()

            async def fake_exec(*args, **kwargs):
                return proc

            with mock.patch.dict(os.environ, {"BILISONG_MOBILE": "0"}), \
                    mock.patch.object(mr, "_ffmpeg_executable", return_value="ffmpeg"), \
                    mock.patch.object(mr.asyncio, "create_subprocess_exec", side_effect=fake_exec):
                task = asyncio.create_task(mr._decode_window_cancellable(src, dst, 0.0, 12.0))
                await proc.started.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertEqual(proc.terminate_calls, 1)
            self.assertIsNotNone(proc.returncode)
            self.assertFalse(dst.exists())

    async def test_ffmpeg_success_still_validates_output(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            src = work / "audio.m4a"
            src.write_bytes(b"fake")
            dst = work / "window.wav"
            proc = _FakeProc(output_path=dst)

            async def fake_exec(*args, **kwargs):
                return proc

            with mock.patch.dict(os.environ, {"BILISONG_MOBILE": "0"}), \
                    mock.patch.object(mr, "_ffmpeg_executable", return_value="ffmpeg"), \
                    mock.patch.object(mr.asyncio, "create_subprocess_exec", side_effect=fake_exec):
                await mr._decode_window_cancellable(src, dst, 0.0, 12.0)
            self.assertTrue(dst.exists())
            self.assertGreater(dst.stat().st_size, 44)


if __name__ == "__main__":
    unittest.main()
