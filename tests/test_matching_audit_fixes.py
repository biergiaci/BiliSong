"""匹配模块的规范化与内嵌歌手回归测试。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.matching import candidate_relevance  # noqa: E402
from backend.qqmusic import (  # noqa: E402
    _search_hit_matches,
    _title_query_from_items,
)


class MatchingAuditFixTests(unittest.TestCase):
    def test_latin_accents_are_folded(self):
        score = candidate_relevance({"name": "Halo", "artists": "Beyoncé"}, "Halo", "Beyonce")
        self.assertIsNotNone(score)
        self.assertGreaterEqual(score, 3.5)

    def test_inline_artist_cannot_override_conflicting_candidate_artists(self):
        candidate = {"name": "嘉宾 - 张远", "artists": "梁静茹"}
        self.assertIsNone(candidate_relevance(candidate, "嘉宾", "张远"))

    def test_inline_artist_still_works_when_consistent(self):
        candidate = {"name": "嘉宾 - 张远", "artists": "张远"}
        score = candidate_relevance(candidate, "嘉宾", "张远")
        self.assertIsNotNone(score)
        self.assertGreaterEqual(score, 3.5)

    def test_qq_hit_matching_folds_accents_and_traditional_chinese(self):
        self.assertTrue(_search_hit_matches("Halo Beyonce", {"name": "Halo", "artists": "Beyoncé"}))
        self.assertTrue(
            _search_hit_matches("说好不哭 周杰伦", {"name": "說好不哭", "artists": "周杰倫"})
        )
        self.assertTrue(
            _search_hit_matches("小幸运 田馥甄", {"name": "小幸運", "artists": "田馥甄"})
        )
        self.assertFalse(_search_hit_matches("AI", {"name": "爱错", "artists": "王力宏"}))

    def test_qq_pure_title_query_works_for_traditional_and_accented_items(self):
        self.assertTrue(
            _title_query_from_items("说好不哭 周杰伦", [{"name": "說好不哭", "artists": "周杰倫"}])
        )
        self.assertEqual(
            _title_query_from_items("Halo Beyonce", [{"name": "Halo", "artists": "Beyoncé"}]),
            "Halo",
        )


if __name__ == "__main__":
    unittest.main()
