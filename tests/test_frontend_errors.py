"""前端错误呈现、智能兜底状态与搜索提示的静态检查。

这些断言保护 app.js / index.html / mobile.html / style.css 里的关键交互契约，
避免再次出现“识别失败：下载音频失败：”这类空原因、无重试入口或兜底状态不清。
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"


class FrontendErrorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.script = (STATIC / "app.js").read_text(encoding="utf-8")
        cls.index = (STATIC / "index.html").read_text(encoding="utf-8")
        cls.mobile = (STATIC / "mobile.html").read_text(encoding="utf-8")
        cls.style = (STATIC / "style.css").read_text(encoding="utf-8")

    def test_error_reason_sources_and_fallbacks(self) -> None:
        script = self.script
        self.assertIn('for (const key of ["error", "reason", "detail", "message"])', script)
        self.assertIn("function extractJobError(source)", script)
        self.assertIn("const errorInfo = extractJobError(job);", script)
        self.assertIn("renderJobError(job);", script)
        self.assertIn('showToast("识别失败：" + trimText(errorInfo.reason, 48), true);', script)
        # 裸冒号必须被修复，而不是出现 “下载音频失败：”
        self.assertIn("function repairDanglingColons(text)", script)
        self.assertIn("，未返回具体原因", script)
        self.assertIn('if (!raw && stage && stage !== "error") {', script)
        self.assertIn('任务在「${STAGE_LABELS[stage] || stage}」阶段中断', script)
        self.assertIn("服务端未返回具体失败原因，请稍后重试。", script)
        self.assertNotIn('const errorText = job.message || job.error || "识别失败";', script)
        self.assertNotIn('const errorText = job.error || job.message || "识别失败";', script)
        self.assertNotIn('item.error || "未知错误"', script)
        # 历史列表/历史详情也复用同一套归因逻辑
        self.assertIn("const historyError = isError ? extractJobError(item).reason : \"\";", script)
        self.assertIn("trimText(extractJobError(job).reason, 72)", script)
        # 错误提示必须能给出下一步动作
        self.assertIn("function errorHintFor(reason, stage)", script)
        self.assertIn("音频没有下载成功", script)
        self.assertIn("改用「文字歌单」或提高抽样强度", script)
        self.assertIn("可以点「去登录」", script)
        self.assertIn("点「调整输入和设置」切换识别方式或匹配平台", script)

    def test_retry_and_mode_switch_actions(self) -> None:
        script = self.script
        self.assertIn('data-action="retry-analyze"', script)
        self.assertIn('data-action="retry-audio"', script)
        self.assertIn('data-action="retry-text"', script)
        self.assertIn('data-action="open-login"', script)
        self.assertIn('">重试</button>', script)
        self.assertIn('">改用音频识别重试</button>', script)
        self.assertIn('">改用文字歌单重试</button>', script)
        self.assertRegex(
            script,
            r'else if \(action === "retry-analyze"\) \{\s*startAnalyze\(\);',
        )
        self.assertRegex(
            script,
            r'else if \(action === "retry-audio"\) \{\s*applyMode\("audio"\);\s*startAnalyze\(\);',
        )
        self.assertRegex(
            script,
            r'else if \(action === "retry-text"\) \{\s*applyMode\("text"\);\s*startAnalyze\(\);',
        )
        self.assertRegex(
            script,
            r'else if \(action === "open-login"\) \{\s*const platform = el\.dataset\.platform;\s*openLoginModal\(PLATFORMS\[platform\] \? platform : null\);',
        )
        self.assertIn("function applyMode(mode)", script)
        self.assertIn("applyMode(btn.dataset.mode);", script)
        self.assertIn("const canRetry = options.canRetry !== false && !state.busy && !!String(input ? input.value : \"\").trim();", script)
        self.assertNotIn("请修改上方输入框；也可以调整识别方式后点击「重新匹配」或「开始识歌」重试。", script)
        self.assertIn('data-action="rematch-job">调整输入和设置</button>', script)

    def test_smart_fallback_state_copy(self) -> None:
        script = self.script
        hint = "没有文字歌单、或歌单文字在所选平台都匹配不到候选时，会自动改用音频识别兜底，长视频会自动加密。"
        self.assertIn(hint, script)
        for name, html in (("index.html", self.index), ("mobile.html", self.mobile)):
            with self.subTest(page=name):
                self.assertIn(hint, html)
                self.assertNotIn("没有文字时才用音频", html)
        self.assertNotIn("没有文字时才用音频", script)
        self.assertIn("function autoAudioFallbackNote(result)", script)
        self.assertIn("/自动改用音频(?:识别)?兜底/", script)
        self.assertIn("function audioFallbackFailedText(result)", script)
        self.assertIn("/音频兜底识别失败/", script)
        self.assertIn("function describeModeUsage(result)", script)
        self.assertIn('"音频识别（自动兜底）"', script)
        self.assertIn('"文字歌单（音频兜底失败）"', script)
        self.assertIn("const fallbackNote = autoAudioFallbackNote(job);", script)
        self.assertIn("已自动改用音频识别兜底", script)
        self.assertIn("文字歌单未匹配到候选，已自动改用音频识别兜底", script)
        self.assertIn("const fallbackNote = autoAudioFallbackNote(state.result);", script)
        self.assertIn("自动音频兜底也失败了（原因见上方提示）", script)

    def test_candidate_empty_and_platform_errors(self) -> None:
        script = self.script
        self.assertIn("function platformErrorReason(platform, item)", script)
        self.assertIn("if (names.some((name) => raw.startsWith(name))) return raw;", script)
        self.assertIn("搜索受限（未返回具体原因）", script)
        self.assertNotIn("${short}：搜索受限（${item.error}）", script)
        self.assertIn("if (item.error) return platformErrorReason(platform, item);", script)
        self.assertIn("本次未搜索（可点「搜其他版本」重试）", script)
        self.assertIn("所选平台暂未匹配到候选", script)
        self.assertIn("const noCandidateDetail = candidates.length ? \"\" : noCandidateReason(song);", script)
        self.assertIn("const canQuickRetryAudio = state.mode !== \"audio\";", script)
        # 搜索其他版本：明确只搜当前勾选平台，并把后端的平台受限原因展示出来
        for name, html in (("index.html", self.index), ("mobile.html", self.mobile)):
            with self.subTest(page=name):
                self.assertIn('id="searchPlatformsHint"', html)
        self.assertIn("function updateSearchPlatformsHint(platforms)", script)
        self.assertIn("本次只搜索：", script)
        self.assertIn("当前没有勾选匹配平台。请先关闭这个窗口", script)
        self.assertIn("updateSearchPlatformsHint(platforms);", script)
        self.assertIn("const warnings = (Array.isArray(data.warnings) ? data.warnings : [])", script)
        self.assertIn('class="warnings search-warnings"', script)
        self.assertIn("都没有搜到结果", script)

    def test_error_card_styles(self) -> None:
        for selector in (
            ".job-error-title",
            ".job-error-detail",
            ".job-error-actions",
            ".job-error.is-cancelled",
            ".rematch-actions",
            ".search-warnings",
        ):
            with self.subTest(selector=selector):
                self.assertIn(selector, self.style)


if __name__ == "__main__":
    unittest.main()
