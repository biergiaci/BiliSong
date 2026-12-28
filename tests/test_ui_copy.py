"""前端识别文案检查：确保扫描强度/长视频自动加密的说明一致，旧文案不再出现。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"


class UiCopyTests(unittest.TestCase):
    def test_html_scan_and_strategy_options(self) -> None:
        expected_options = (
            "快速抽样 · 短/中视频最多 6 段；长视频自动加密",
            "标准抽样 · 短/中视频最多 12 段；长视频自动加密",
            "细致抽样 · 短/中视频最多 18 段；长视频全程加密",
            "自动（短曲单曲识别；长视频多段均匀抽样并自动加密）",
            "多段均匀抽样（按时间分段，长视频自动加密）",
        )
        for name in ("index.html", "mobile.html"):
            html = (STATIC / name).read_text(encoding="utf-8")
            with self.subTest(page=name):
                for text in expected_options:
                    self.assertIn(text, html)
                for value in ('value="quick"', 'value="standard"', 'value="full"',
                              'value="auto"', 'value="single"', 'value="tracklist"'):
                    self.assertIn(value, html)
                note_match = re.search(r'<div class="adv-note">(.*?)</div>', html, re.S)
                self.assertIsNotNone(note_match)
                note = note_match.group(0)
                self.assertIn("短/中视频按所选强度最多抽样 6/12/18 段", note)
                self.assertIn("长视频会按视频时长自动增加段数、尽量覆盖整段歌单", note)
                self.assertIn("可随时取消", note)
                self.assertIn("超时会自动停止", note)
                self.assertNotIn("5 分钟", note)
                self.assertNotIn("300 秒", note)

    def test_static_has_no_stale_audio_scan_copy(self) -> None:
        stale_phrases = (
            "不做密集扫描",
            "长视频仅做少量音频兜底",
            "少量音频兜底",
            "少量音频抽样",
            "只做少量均匀抽样",
            "最多均匀抽样 18 段",
            "（最多 18 段）",
            "全片均匀取点",
            "默认最多 6 段",
            "识别任务等待超时（超过 5 分钟）",
            "超过 5 分钟",
        )
        for path in sorted(STATIC.glob("*.html")) + sorted(STATIC.glob("*.js")):
            text = path.read_text(encoding="utf-8")
            for phrase in stale_phrases:
                with self.subTest(file=path.name, phrase=phrase):
                    self.assertNotIn(phrase, text)

    def test_app_js_mode_and_progress_hints(self) -> None:
        script = (STATIC / "app.js").read_text(encoding="utf-8")
        self.assertIn("长视频会自动加密", script)
        self.assertIn("短/中视频最多 6/12/18 段", script)
        self.assertIn("音频兜底会分段均匀抽样，长视频会自动加密", script)
        self.assertNotIn("5 分钟", script)
        self.assertNotIn("最多 18 段）", script)

    def test_readme_documents_adaptive_scanning_and_changelog(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("音频扫描强度与长视频自动加密", readme)
        self.assertIn("长视频会按视频时长自动增加段数", readme)
        self.assertIn("短/中视频分别最多抽样 6/12/18 段", readme)
        self.assertIn("2.5.7", readme)
        self.assertIn("2.5.6", readme)
        self.assertIn("_multiarray_tests", readme)
        self.assertIn("长视频音频识别自适应加密抽样", readme)
        self.assertIn("长视频置顶歌单续帖解析更完整", readme)
        self.assertNotIn("默认最多 6 段", readme)
        self.assertNotIn("不做密集扫描", readme)


if __name__ == "__main__":
    unittest.main()
