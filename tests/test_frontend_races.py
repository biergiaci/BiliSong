"""前端异步竞态与基础无障碍契约的回归测试。

竞态部分调用 tests/frontend_races.cjs，在 Node vm 中直接加载 static/app.js
的真实函数，用假 DOM / 定时器 / 网络响应重放慢响应与乱序响应。
需要 Node；找不到 Node 时只跳过这一条，静态契约检查仍会执行。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
HARNESS = ROOT / "tests" / "frontend_races.cjs"


def _find_node() -> str | None:
    override = os.environ.get("BILISONG_NODE")
    candidates = [override] if override else []
    candidates.append(shutil.which("node"))
    home = Path.home()
    for pattern in (
        ".dsh/dsh-runtimes/*/dependencies/node/bin/node.exe",
        ".dsh/dsh-runtimes/*/dependencies/node/bin/node",
    ):
        candidates.extend(str(path) for path in home.glob(pattern))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(candidate)
    return None


class FrontendAccessibilityContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.script = (STATIC / "app.js").read_text(encoding="utf-8")
        cls.index = (STATIC / "index.html").read_text(encoding="utf-8")
        cls.mobile = (STATIC / "mobile.html").read_text(encoding="utf-8")
        cls.style = (STATIC / "style.css").read_text(encoding="utf-8")
        cls.mobile_style = (STATIC / "mobile.css").read_text(encoding="utf-8")

    def test_modal_close_buttons_have_accessible_name(self) -> None:
        for name, html, expected in (
            ("index.html", self.index, 5),
            ("mobile.html", self.mobile, 4),
        ):
            with self.subTest(page=name):
                buttons = re.findall(r"<button\b[^>]*\bmodal-close\b[^>]*>", html)
                self.assertEqual(len(buttons), expected)
                for tag in buttons:
                    self.assertIn('aria-label="关闭"', tag)

    def test_modal_focus_trap_and_restore(self) -> None:
        self.assertIn("modal._returnFocus = opener;", self.script)
        self.assertIn("modal.setAttribute(\"tabindex\", \"-1\");", self.script)
        self.assertIn('const opened = Array.from(document.querySelectorAll(".modal-backdrop.open"));', self.script)
        self.assertIn('if (event.key === "Tab" && opened.length) {', self.script)
        self.assertIn("if (event.key !== \"Escape\") return;", self.script)
        self.assertIn('if (opened.length) closeModal(opened[opened.length - 1].id);', self.script)
        for selector in ("button:focus-visible", "a:focus-visible", "summary:focus-visible"):
            self.assertIn(selector, self.style)

    def test_mobile_bottom_nav_matches_two_tabs(self) -> None:
        nav = re.search(r'<nav class="m-bottom-nav"[^>]*>(.*?)</nav>', self.mobile, re.S)
        self.assertIsNotNone(nav)
        tabs = re.findall(r"<button\b[^>]*\bclass=\"tab\b[^\"]*\"", nav.group(1))
        self.assertEqual(len(tabs), 2)
        block = re.search(r"\.m-bottom-nav\s*\{(.*?)\}", self.mobile_style, re.S)
        self.assertIsNotNone(block)
        self.assertRegex(
            block.group(1),
            r"grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\)",
        )


class FrontendRaceTests(unittest.TestCase):
    def test_node_race_harness(self) -> None:
        node = _find_node()
        if not node:
            self.skipTest("未找到 Node.js；设置 BILISONG_NODE 后重跑")
        self.assertTrue(HARNESS.is_file(), f"缺少 {HARNESS}")
        result = subprocess.run(
            [node, str(HARNESS)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        output = (result.stdout or "") + (result.stderr or "")
        self.assertEqual(result.returncode, 0, output)
        self.assertNotIn("FAIL ", output)


if __name__ == "__main__":
    unittest.main()
