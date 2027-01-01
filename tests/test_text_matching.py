"""文本解析与候选相关性匹配的回归测试（不联网、不依赖 app.py）。"""
from __future__ import annotations

import unittest

from backend.matching import (
    build_search_queries,
    candidate_relevance,
    is_placeholder_artist,
    rank_candidates,
    title_keys,
    _artist_parts,
    _artist_score,
)
from backend.parser import parse_from_video, parse_song_list


def _pairs(text: str) -> list[tuple[str, str]]:
    return [(song["title"], song["artist"]) for song in parse_song_list(text)]


def _titles(text: str) -> list[str]:
    return [song["title"] for song in parse_song_list(text)]


class ParserSongTitleTests(unittest.TestCase):
    def test_single_titles_without_artist_are_kept(self) -> None:
        cases = [
            "小尖尖", "AI", "高尚", "天外来物", "渡 The Crossing",
            "像风一样（Live）", "7", "爱",
        ]
        expected = [
            "小尖尖", "AI", "高尚", "天外来物", "渡 The Crossing",
            "像风一样(Live)", "7", "爱",
        ]
        for raw, title in zip(cases, expected):
            with self.subTest(raw=raw):
                self.assertEqual(_pairs(raw), [(title, "")])

    def test_formatted_titles(self) -> None:
        cases = {
            "P1 AI": [("AI", "")],
            "1. AI": [("AI", "")],
            "《AI》薛之谦": [("AI", "薛之谦")],
            "AI - 薛之谦": [("AI", "薛之谦")],
            "小尖尖-韩红/薛之谦": [("小尖尖", "韩红/薛之谦")],
            "AI-AI": [("AI", "AI")],
            "小尖尖（天外来物）": [("小尖尖(天外来物)", "")],
            "07. 高尚 薛之谦": [("高尚 薛之谦", "")],
            "高尚 — 薛之谦": [("高尚", "薛之谦")],
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(_pairs(raw), expected)

    def test_feat_is_separator_but_slash_in_song_is_kept(self) -> None:
        self.assertEqual(_pairs("AI feat. 薛之谦"), [("AI", "薛之谦")])
        self.assertEqual(_pairs("AI ft. 薛之谦"), [("AI", "薛之谦")])
        self.assertEqual(_pairs("AI feat.薛之谦"), [("AI", "薛之谦")])
        self.assertEqual(_pairs("A/B"), [("A/B", "")])
        # 歌名里的斜杠不能被拆成歌手：AI 仍是歌名，后面整串才是歌手。
        self.assertEqual(_pairs("小尖尖-韩红/薛之谦"), [("小尖尖", "韩红/薛之谦")])

    def test_guillemet_rest_cleanup_does_not_eat_english_letters(self) -> None:
        self.assertEqual(_pairs("《AI》Beyond"), [("AI", "Beyond")])
        self.assertEqual(_pairs("《AI》 by 薛之谦"), [("AI", "薛之谦")])

    def test_real_titles_starting_with_pronoun_or_conjunction_are_kept(self) -> None:
        titles = [
            "你还要我怎样", "我好像在哪见过你", "第几个100天", "第一个清晨",
            "这，就是爱", "求佛", "终于等到你", "如果当时", "这么久没见",
        ]
        for raw in titles:
            with self.subTest(raw=raw):
                parsed = _titles(raw)
                self.assertEqual(len(parsed), 1, parsed)

    def test_noise_lines_are_still_filtered_in_song_lists(self) -> None:
        for raw in ("关注我", "求个资源", "歌词列表", "歌曲：本期好听", "https://example.com/x"):
            with self.subTest(raw=raw):
                self.assertEqual(parse_song_list(raw), [])

    def test_hot_comment_prose_mode_filters_sentences_but_keeps_short_ascii_title(self) -> None:
        text = "你还要我怎样\n7\nAI\n关注我"
        songs = parse_song_list(text, prose_noise=True)
        self.assertEqual([s["title"] for s in songs], ["AI"])

    def test_inline_timed_list_still_splits(self) -> None:
        songs = parse_song_list("0:00 小尖尖 / 0:20 AI")
        self.assertEqual([(s["title"], s["time"]) for s in songs], [("小尖尖", "00:00"), ("AI", "00:20")])

    def test_dedupe_keeps_different_versions(self) -> None:
        text = "小尖尖（Live）\n小尖尖\nAI (Live)\nAI\n小尖尖(Live)\nAI (Live)"
        self.assertEqual(_titles(text), ["小尖尖(Live)", "小尖尖", "AI (Live)", "AI"])

    def test_same_title_different_artist_is_not_deduped(self) -> None:
        self.assertEqual(
            _pairs("AI - 薛之谦\nAI - Kc"),
            [("AI", "薛之谦"), ("AI", "Kc")],
        )

    def test_artist_first_lines_are_marked_ambiguous(self) -> None:
        songs = parse_song_list("[00:00:00]001.卢广仲-刻在我心底的名字")
        self.assertEqual(
            [(s["title"], s["artist"], s["order_ambiguous"]) for s in songs],
            [("卢广仲", "刻在我心底的名字", True)],
        )
        # 书名号与 feat 是明确的“歌名在前”，不需要交换顺序重试。
        self.assertFalse(parse_song_list("《AI》薛之谦")[0]["order_ambiguous"])
        self.assertFalse(parse_song_list("AI feat. 薛之谦")[0]["order_ambiguous"])


class ArtistParsingTests(unittest.TestCase):
    def test_placeholders_are_recognized(self) -> None:
        for raw in ("Unknown Artist", "unknown", "Various Artists", "N/A", "n/a", "V.A.", "未知歌手", ""):
            with self.subTest(raw=raw):
                self.assertTrue(is_placeholder_artist(raw), raw)

    def test_real_artists_are_not_placeholders(self) -> None:
        for raw in ("薛之谦", "AI", "Kc", "薛之谦 / 韩红"):
            with self.subTest(raw=raw):
                self.assertFalse(is_placeholder_artist(raw), raw)

    def test_artist_split_and_traditional_conversion(self) -> None:
        self.assertEqual(_artist_parts("薛之谦 / 韩红"), ["薛之谦", "韩红"])
        self.assertEqual(_artist_parts("梁静茹_卢广仲"), ["梁静茹", "卢广仲"])
        self.assertEqual(_artist_parts("薛之謙"), ["薛之谦"])
        self.assertEqual(_artist_parts("Unknown Artist / 薛之谦"), ["薛之谦"])
        self.assertEqual(_artist_parts("N/A / 薛之谦"), ["薛之谦"])

    def test_artist_score_tolerates_collaboration_but_not_wrong_singer(self) -> None:
        self.assertEqual(_artist_score("薛之谦", "薛之谦", "AI"), 1.0)
        self.assertEqual(_artist_score("薛之谦", "薛之谦 / 韩红", "AI"), 1.0)
        self.assertEqual(_artist_score("薛之谦", "薛之謙", "AI"), 1.0)
        self.assertEqual(_artist_score("薛之谦", "薛之谦 (Joker Xue)", "AI"), 1.0)
        self.assertLess(_artist_score("薛之谦", "薛之谦翻唱", "AI"), 1.0)
        self.assertGreater(_artist_score("薛之谦", "薛之谦翻唱", "AI"), 0.0)
        self.assertEqual(_artist_score("薛之谦", "Kc", "AI"), 0.0)
        # 2 字母歌手名只能精确匹配，不能靠子串乱命中。
        self.assertEqual(_artist_score("AI", "Rain", ""), 0.0)
        self.assertEqual(_artist_score("AI", "AI", ""), 1.0)
        self.assertEqual(_artist_score("AI", "A.I", ""), 1.0)

    def test_missing_or_placeholder_candidate_artist_is_neither_match_nor_conflict(self) -> None:
        for raw in ("", "Unknown Artist", "Various Artists", "N/A"):
            with self.subTest(raw=raw):
                self.assertEqual(_artist_score("薛之谦", raw, "AI"), 0.5)

    def test_artist_alias_in_parentheses_matches_as_independent_form(self) -> None:
        # 原名 / 去括号名 / 括号内别名 / 合并写法都能命中。
        self.assertEqual(_artist_score("冯沁苑", "冯沁苑(买辣椒也用券)", "起风了"), 1.0)
        self.assertEqual(_artist_score("买辣椒也用券", "冯沁苑(买辣椒也用券)", "起风了"), 1.0)
        self.assertEqual(_artist_score("冯沁苑 买辣椒也用券", "冯沁苑(买辣椒也用券)", "起风了"), 1.0)
        self.assertEqual(_artist_score("冯沁苑(买辣椒也用券)", "买辣椒也用券", "起风了") > 0, True)
        self.assertEqual(_artist_score("冯沁苑(买辣椒也用券)", "冯沁苑", "起风了") > 0, True)

    def test_inline_credit_forms_can_be_disabled_for_orientation_scoring(self) -> None:
        cover = {"name": "不是我不明白 - 梁静茹 _ 卢广仲", "artists": "影克"}
        self.assertIsNotNone(candidate_relevance(cover, "梁静茹_卢广仲", "不是我不明白"))
        clean_cover = candidate_relevance(cover, "梁静茹_卢广仲", "不是我不明白", allow_inline_credit=False)
        self.assertIsNotNone(clean_cover)
        self.assertLess(clean_cover, 3.5)
        official = {"name": "不是我不明白", "artists": "梁静茹 / 卢广仲"}
        self.assertEqual(candidate_relevance(official, "不是我不明白", "梁静茹_卢广仲"), 4.0)
        self.assertEqual(candidate_relevance(official, "不是我不明白", "梁静茹_卢广仲", allow_inline_credit=False), 4.0)
        self.assertEqual(candidate_relevance(
            {"name": "起风了", "artists": "冯沁苑(买辣椒也用券)"}, "起风了", "买辣椒也用券"
        ), 4.0)

    def test_version_or_cover_bracket_is_not_artist_alias(self) -> None:
        for raw in ("冯沁苑(Cover 周杰伦)", "冯沁苑(翻唱 周杰伦)", "冯沁苑(伴奏 周杰伦)", "冯沁苑(Live 周杰伦)"):
            with self.subTest(raw=raw):
                self.assertEqual(_artist_score("周杰伦", raw, "起风了"), 0.0)
                self.assertIsNone(candidate_relevance({"name": "起风了", "artists": raw}, "起风了", "周杰伦"))
        # 普通括号别名仍可匹配，但无关歌手仍按歌手不符处理。
        self.assertEqual(_artist_score("冯沁苑", "冯沁苑(Cover 周杰伦)", "起风了"), 1.0)
        self.assertEqual(_artist_score("薛之谦", "冯沁苑(买辣椒也用券)", "起风了"), 0.0)

    def test_version_annotation_does_not_count_as_singer(self) -> None:
        # 歌名括号里的“(Cover 周杰伦)”只说明原作，不能替候选歌手冯沁苑洗成周杰伦。
        self.assertEqual(_artist_score("周杰伦", "冯沁苑", "起风了 (Cover 周杰伦)"), 0.0)
        cover = {"name": "起风了 (Cover 周杰伦)", "artists": "冯沁苑"}
        original = {"name": "起风了", "artists": "周杰伦"}
        self.assertEqual(candidate_relevance(original, "起风了", "周杰伦"), 4.0)
        self.assertLess(candidate_relevance(cover, "起风了", "周杰伦"), 3.0)
        # 普通括号仍保留为歌手线索，避免修翻唱标注时误伤内嵌歌手写法。
        self.assertGreater(_artist_score("梁静茹", "影克", "不是我不明白（梁静茹 / 卢广仲）"), 0.0)


class CandidateRelevanceTests(unittest.TestCase):
    def test_short_title_ai_matches_exact_titles_only(self) -> None:
        candidates = [
            {"name": "AI", "artists": "薛之谦"},
            {"name": "AI (Live)", "artists": "薛之谦"},
            {"name": "A.I", "artists": "梅卡德尔乐队"},
            {"name": "AI", "artists": "Kc"},
            {"name": "AI (DJ 阿乐版)", "artists": "薛之谦"},
        ]
        for candidate in candidates:
            with self.subTest(candidate=candidate):
                self.assertIsNotNone(candidate_relevance(candidate, "AI", ""))
        for candidate in (
            {"name": "爱错", "artists": "王力宏"},
            {"name": "Rain", "artists": ""},
            {"name": "Wait", "artists": ""},
            {"name": "Al", "artists": ""},
        ):
            with self.subTest(candidate=candidate):
                self.assertIsNone(candidate_relevance(candidate, "AI", ""))

    def test_title_keys_compact_punctuation_and_case(self) -> None:
        self.assertEqual(title_keys("A.I"), title_keys("AI"))
        self.assertEqual(title_keys("AI"), ["ai"])
        self.assertEqual(title_keys("Rain"), ["rain"])
        self.assertNotIn("ai", title_keys("Rain"))

    def test_artist_field_with_target_artist(self) -> None:
        target = {"title": "AI", "artist": "薛之谦"}
        exact = {"name": "AI", "artists": "薛之谦"}
        high = candidate_relevance(exact, **target)
        self.assertEqual(high, 4.0)
        self.assertEqual(candidate_relevance({"name": "AI", "artists": "薛之谦 / 韩红"}, **target), 4.0)
        self.assertEqual(candidate_relevance({"name": "AI", "artists": "韩红 / 薛之谦"}, **target), 4.0)
        self.assertEqual(candidate_relevance({"name": "AI", "artists": "薛之謙"}, **target), 4.0)
        self.assertEqual(candidate_relevance({"name": "AI", "artists": "薛之谦 (Joker Xue)"}, **target), 4.0)

        # 同名但歌手对不上：严格模式过滤；放宽模式保留但排在后面。
        wrong = {"name": "AI", "artists": "Kc"}
        self.assertIsNone(candidate_relevance(wrong, **target))
        self.assertIsNotNone(candidate_relevance(wrong, **target, relaxed=True))
        self.assertLess(candidate_relevance(wrong, **target, relaxed=True), high)

    def test_placeholder_candidate_artist_does_not_get_filtered(self) -> None:
        for raw in ("", "Unknown Artist", "Various Artists", "N/A"):
            with self.subTest(raw=raw):
                candidate = {"name": "AI", "artists": raw}
                self.assertIsNotNone(candidate_relevance(candidate, "AI", "薛之谦"))

    def test_real_playlist_titles_artists_and_album_brackets(self) -> None:
        cases = [
            ({"name": "小尖尖", "artists": "韩红 / 薛之谦"}, "小尖尖", "韩红 / 薛之谦（天外来物）"),
            ({"name": "高尚", "artists": "薛之谦"}, "高尚", "薛之谦（渡 The Crossing）"),
            ({"name": "刻在我心底的名字", "artists": "卢广仲"}, "刻在我心底的名字", "卢广仲"),
            ({"name": "几分之几", "artists": "卢广仲"}, "几分之几", "卢广仲"),
            ({"name": "不是我不明白", "artists": "卢广仲 / 梁静茹"}, "不是我不明白", "梁静茹 / 卢广仲"),
            ({"name": "AI", "artists": "薛之谦"}, "AI", "薛之谦"),
        ]
        for candidate, title, artist in cases:
            with self.subTest(title=title, artist=artist):
                self.assertEqual(candidate_relevance(candidate, title, artist), 4.0)

    def test_ost_subtitles_feat_and_ampersand_artists(self) -> None:
        cases = [
            (
                {"name": "光年之外 - 电影《太空旅客》中国区主题曲", "artists": "G.E.M. 邓紫棋"},
                "光年之外",
                "邓紫棋",
            ),
            (
                {"name": "刻在我心底的名字（电影《刻在你心底的名字》主题曲）", "artists": "卢广仲"},
                "刻在我心底的名字",
                "卢广仲",
            ),
            ({"name": "小尖尖（feat. 韩红）", "artists": "薛之谦"}, "小尖尖", "薛之谦"),
            ({"name": "小尖尖", "artists": "薛之谦 feat. 韩红"}, "小尖尖", "韩红 / 薛之谦"),
            ({"name": "不是我不明白", "artists": "卢广仲 & 梁静茹"}, "不是我不明白", "梁静茹 / 卢广仲"),
        ]
        for candidate, title, artist in cases:
            with self.subTest(title=title, artist=artist):
                self.assertEqual(candidate_relevance(candidate, title, artist), 4.0)

    def test_traditional_titles_and_artists_convert_before_comparing(self) -> None:
        self.assertEqual(title_keys("幾分之幾"), ["几分之几"])
        self.assertEqual(title_keys("後來的我們"), ["后来的我们"])
        self.assertEqual(_artist_parts("盧廣仲"), ["卢广仲"])
        traditional = {"name": "幾分之幾", "artists": "盧廣仲"}
        simplified = {"name": "几分之几", "artists": "卢广仲"}
        self.assertEqual(candidate_relevance(traditional, "几分之几", "卢广仲"), 4.0)
        self.assertEqual(candidate_relevance(simplified, "幾分之幾", "盧廣仲"), 4.0)
        # 繁体归一化不能把多字的错误歌名近似匹配成另一首歌。
        self.assertIsNone(candidate_relevance(simplified, "幾分幾之幾", "盧廣仲"))

    def test_collaboration_requires_the_named_artist_order_independent(self) -> None:
        title, artist = "不是我不明白", "梁静茹 / 卢广仲"
        official = {"name": "不是我不明白", "artists": "卢广仲 & 梁静茹"}
        partial = {"name": "不是我不明白", "artists": "梁静茹 / 张杰"}
        wrong = {"name": "不是我不明白", "artists": "影克"}
        self.assertEqual(candidate_relevance(official, title, artist), 4.0)
        self.assertLess(candidate_relevance(partial, title, artist), 4.0)
        self.assertIsNone(candidate_relevance(wrong, title, artist))
        self.assertIsNotNone(candidate_relevance(wrong, title, artist, relaxed=True))

    def test_candidate_name_with_embedded_artist(self) -> None:
        self.assertEqual(
            candidate_relevance({"name": "AI - 薛之谦", "artists": "薛之谦"}, "AI", "薛之谦"),
            4.0,
        )
        self.assertEqual(
            candidate_relevance({"name": "小尖尖 - 韩红/薛之谦", "artists": "韩红/薛之谦"}, "小尖尖", ""),
            3.25,
        )
        # 反过来的顺序也能还原。
        self.assertEqual(
            candidate_relevance({"name": "AI - 薛之谦", "artists": "薛之谦"}, "薛之谦", "AI"),
            4.0,
        )

    def test_target_title_with_trailing_artist_token(self) -> None:
        # parser 把「07. 高尚 薛之谦」整体当歌名时，仍应接上候选的真实歌名/歌手。
        self.assertIsNotNone(candidate_relevance({"name": "高尚", "artists": "薛之谦"}, "高尚 薛之谦", ""))
        self.assertIsNotNone(candidate_relevance({"name": "高尚", "artists": "薛之谦 / 韩红"}, "高尚 薛之谦", ""))
        self.assertIsNone(candidate_relevance({"name": "高尚", "artists": "韩红"}, "高尚 薛之谦", ""))

    def test_target_title_with_embedded_artist_and_album_bracket(self) -> None:
        candidate = {"name": "小尖尖", "artists": "韩红 / 薛之谦"}
        for title in ("小尖尖 薛之谦（天外来物）", "小尖尖 - 韩红 / 薛之谦（天外来物）"):
            with self.subTest(title=title):
                self.assertEqual(candidate_relevance(candidate, title, ""), 3.25)
        self.assertIsNone(candidate_relevance({"name": "高尚", "artists": "薛之谦"}, "小尖尖 薛之谦（天外来物）", ""))

    def test_cjk_title_with_latin_subtitle_matches_base_title(self) -> None:
        # 曲库只登记「渡」；目标写法是「渡 The Crossing」时不能把正确候选过滤掉。
        cand = {"name": "渡", "artists": "薛之谦"}
        self.assertEqual(candidate_relevance(cand, "渡 The Crossing", "薛之谦"), 4.0)
        self.assertEqual(candidate_relevance(cand, "渡 - The Crossing", "薛之谦"), 4.0)
        # 其他歌名仍不会因为任何拉丁副标题被放宽。
        self.assertIsNone(candidate_relevance({"name": "像风一样", "artists": "薛之谦"}, "渡 The Crossing", "薛之谦"))
        self.assertTrue(all("渡 The Crossing" not in key for key in ["渡thecrossing"]))

    def test_rank_candidates_filters_and_orders(self) -> None:
        candidates = [
            {"name": "AI", "artists": "Kc"},
            {"name": "AI", "artists": "Unknown Artist"},
            {"name": "AI", "artists": "薛之谦"},
            {"name": "爱错", "artists": "王力宏"},
        ]
        strict = rank_candidates(candidates, "AI", "薛之谦")
        self.assertEqual(strict[0]["artists"], "薛之谦")
        self.assertEqual([c["artists"] for c in strict], ["薛之谦", "Unknown Artist"])
        relaxed = rank_candidates(candidates, "AI", "薛之谦", relaxed=True)
        self.assertEqual(relaxed[0]["artists"], "薛之谦")
        self.assertEqual(relaxed[-1]["artists"], "Kc")
        self.assertNotIn("爱错", [c["name"] for c in relaxed])

    def test_rank_candidates_original_alias_beats_remix(self) -> None:
        candidates = [
            {"name": "起风了 (Remix)", "artists": "DJ阿乐"},
            {"name": "起风了", "artists": "冯沁苑(买辣椒也用券)"},
        ]
        ranked = rank_candidates(candidates, "起风了", "买辣椒也用券")
        self.assertEqual([c["name"] for c in ranked], ["起风了", "起风了 (Remix)"])
        self.assertEqual(candidate_relevance(candidates[1], "起风了", "买辣椒也用券"), 4.0)
        self.assertLess(candidate_relevance(candidates[0], "起风了", "买辣椒也用券"), 4.0)

    def test_original_outranks_version_variants_and_wrong_artist_cover(self) -> None:
        candidates = [
            {"name": "小尖尖 (AI版)", "artists": "韩红 / 薛之谦"},
            {"name": "小尖尖 (翻唱)", "artists": "韩红 / 薛之谦"},
            {"name": "小尖尖", "artists": "Kc"},
            {"name": "小尖尖 (Cover 薛之谦)", "artists": "Kc"},
            {"name": "小尖尖", "artists": "韩红 / 薛之谦"},
            {"name": "小尖尖 (伴奏)", "artists": "韩红 / 薛之谦"},
        ]
        original = candidates[4]
        ranked = rank_candidates(candidates, "小尖尖", "韩红 / 薛之谦")
        self.assertEqual(ranked[0], original)
        self.assertEqual(ranked[-1], candidates[3])
        self.assertNotIn(candidates[2], ranked)
        for variant in (candidates[0], candidates[1], candidates[5]):
            with self.subTest(variant=variant["name"]):
                self.assertLess(candidate_relevance(variant, "小尖尖", "韩红 / 薛之谦"), 4.0)
        self.assertLess(candidate_relevance(candidates[3], "小尖尖", "韩红 / 薛之谦"), 3.0)

    def test_requested_live_version_outranks_studio_recording(self) -> None:
        candidates = [
            {"name": "像风一样", "artists": "薛之谦"},
            {"name": "像风一样 (Live)", "artists": "Kc"},
            {"name": "像风一样 (Live)", "artists": "薛之谦"},
        ]
        title, artist = "像风一样（Live）", "薛之谦"
        ranked = rank_candidates(candidates, title, artist)
        self.assertEqual(ranked[0], candidates[2])
        self.assertLess(candidate_relevance(candidates[0], title, artist), 4.0)
        self.assertLess(candidate_relevance(candidates[1], title, artist), 4.0)

    def test_build_search_queries(self) -> None:
        self.assertEqual(build_search_queries("AI", ""), ["AI"])
        self.assertEqual(build_search_queries("小尖尖", "薛之谦")[0], "小尖尖 薛之谦")
        queries = build_search_queries("像风一样（Live）", "", "像风一样（Live）")
        self.assertEqual(len(queries), len({q.lower() for q in queries}))

    def test_real_tracklist_search_queries_put_clean_fallback_second(self) -> None:
        cases = [
            ("小尖尖", "韩红 / 薛之谦（天外来物）", "小尖尖 - 韩红 / 薛之谦（天外来物）", ["小尖尖 韩红 薛之谦", "小尖尖"]),
            ("高尚", "薛之谦（渡 The Crossing）", "高尚 - 薛之谦（渡 The Crossing）", ["高尚 薛之谦", "高尚"]),
            ("刻在我心底的名字", "卢广仲", "刻在我心底的名字 - 卢广仲", ["刻在我心底的名字 卢广仲", "刻在我心底的名字"]),
            ("几分之几", "卢广仲", "几分之几 - 卢广仲", ["几分之几 卢广仲", "几分之几"]),
            ("不是我不明白", "梁静茹 / 卢广仲", "不是我不明白 - 梁静茹 / 卢广仲", ["不是我不明白 梁静茹 卢广仲", "不是我不明白"]),
            ("AI", "薛之谦", "AI - 薛之谦", ["AI 薛之谦", "AI"]),
        ]
        for title, artist, raw, expected in cases:
            with self.subTest(title=title):
                queries = build_search_queries(title, artist, raw)
                self.assertEqual(queries[:2], expected)
                self.assertEqual(len(queries), len({q.lower() for q in queries}))
        live_queries = build_search_queries("小尖尖（Live）", "薛之谦", "")
        self.assertEqual(live_queries[0], "小尖尖(Live) 薛之谦")
        self.assertIn("小尖尖", live_queries)

    def test_search_queries_remove_artist_roles_placeholders_and_ost_credits(self) -> None:
        cases = {
            "歌手：薛之谦": "小尖尖 薛之谦",
            "演唱：韩红 / 薛之谦": "小尖尖 韩红 薛之谦",
            "Unknown Artist / 薛之谦": "小尖尖 薛之谦",
            "卢广仲 电影主题曲": "小尖尖 卢广仲",
            "卢广仲（电影《刻在我心底的名字》主题曲）": "小尖尖 卢广仲",
            "电影主题曲 / 卢广仲": "小尖尖 卢广仲",
        }
        for artist, expected in cases.items():
            with self.subTest(artist=artist):
                self.assertEqual(build_search_queries("小尖尖", artist), [expected, "小尖尖"])


class ParseFromVideoTests(unittest.TestCase):
    PAGES = [{"part": "小尖尖"}, {"part": "AI"}, {"part": "高尚"}]

    def test_pages_win_over_longer_noisy_desc(self) -> None:
        video = {
            "title": "t",
            "pages": self.PAGES,
            "desc": "小尖尖\nAI\n高尚\n爱错\n七里香\n晴天\n稻香",
        }
        result = parse_from_video(video)
        self.assertEqual(result["source"], "pages")
        self.assertEqual(result["source_label"], "分P标题")
        self.assertEqual([s["title"] for s in result["songs"]], ["小尖尖", "AI", "高尚"])
        self.assertEqual({s["source"] for s in result["sources"]}, {"pages", "desc"})

    def test_pages_win_over_hot_and_pinned_comments(self) -> None:
        for key in ("hot_comments", "pinned_comment"):
            with self.subTest(key=key):
                value = [{"message": "小尖尖\nAI\n高尚\n爱错"}] if key == "hot_comments" else "小尖尖\nAI\n高尚\n爱错\n七里香"
                video = {"title": "t", "pages": self.PAGES, key: value}
                result = parse_from_video(video)
                self.assertEqual(result["source"], "pages")
                self.assertEqual([s["title"] for s in result["songs"]], ["小尖尖", "AI", "高尚"])

    def test_pages_with_real_pronoun_titles_are_not_lost(self) -> None:
        video = {
            "title": "t",
            "pages": [{"part": "你还要我怎样"}, {"part": "我好像在哪见过你"}, {"part": "第几个100天"}],
        }
        result = parse_from_video(video)
        self.assertEqual(result["source"], "pages")
        self.assertEqual(
            [s["title"] for s in result["songs"]],
            ["你还要我怎样", "我好像在哪见过你", "第几个100天"],
        )

    def test_single_page_is_not_treated_as_playlist(self) -> None:
        result = parse_from_video({"title": "t", "pages": [{"part": "小尖尖"}]})
        self.assertIsNone(result["source"])
        self.assertEqual(result["songs"], [])

    def test_prefixed_pages_are_parsed(self) -> None:
        video = {
            "title": "t",
            "pages": [{"part": "P1 小尖尖"}, {"part": "P2 AI"}, {"part": "P3 高尚"}],
        }
        result = parse_from_video(video)
        self.assertEqual(result["source"], "pages")
        self.assertEqual([s["title"] for s in result["songs"]], ["小尖尖", "AI", "高尚"])

    def test_pages_full_of_noise_fall_back_to_desc(self) -> None:
        video = {
            "title": "t",
            "pages": [{"part": "歌曲：本期好听"}, {"part": "关注我"}, {"part": "歌曲：下期再见"}],
            "desc": "小尖尖\nAI",
        }
        result = parse_from_video(video)
        self.assertEqual(result["source"], "desc")
        self.assertEqual([s["title"] for s in result["songs"]], ["小尖尖", "AI"])

    def test_single_unstructured_hot_comment_is_not_treated_as_playlist(self) -> None:
        """热评只解析出一个不带时间轴、不带歌手的短词（如“神作”），不能当歌单。"""
        for raw in ("神作", "好听", "泪目"):
            with self.subTest(raw=raw):
                result = parse_from_video({"title": "t", "hot_comments": [{"message": raw}]})
                self.assertEqual(result["songs"], [])
                self.assertIsNone(result["source"])

    def test_structured_hot_comments_are_still_kept(self) -> None:
        result = parse_from_video({
            "title": "t",
            "hot_comments": [{"message": "0:00 小尖尖 - 韩红\n0:20 高尚 - 薛之谦"}],
        })
        self.assertEqual(result["source"], "hot_comment")
        self.assertEqual([s["title"] for s in result["songs"]], ["小尖尖", "高尚"])
        self.assertEqual(result["songs"][0]["artist"], "韩红")

    def test_prose_multiline_hot_comment_is_not_treated_as_playlist(self) -> None:
        """热评里的多行口语（无时间轴/歌手/书名号）不能当歌单，避免智能模式误走文字链路。"""
        result = parse_from_video({
            "title": "t",
            "hot_comments": [{"message": "上班每天烟酒加身，辞职准备开始健身了\n一个赞十俯卧撑"}],
        })
        self.assertEqual(result["songs"], [])
        self.assertIsNone(result["source"])

    def test_plain_hot_comment_list_without_structure_is_ignored(self) -> None:
        result = parse_from_video({
            "title": "t",
            "hot_comments": [{"message": "小尖尖\n幸福\n爱错"}],
        })
        self.assertEqual(result["songs"], [])


class ExtractPageTests(unittest.TestCase):
    def test_page_number_is_parsed_from_link_or_text(self) -> None:
        from backend.bilibili import extract_page

        self.assertEqual(extract_page("https://www.bilibili.com/video/BV1wZG8zuETq/?p=2"), 2)
        self.assertEqual(extract_page("BV1wZG8zuETq?p=3"), 3)
        self.assertEqual(extract_page("https://www.bilibili.com/video/BV1wZG8zuETq/"), 0)
        self.assertEqual(extract_page("分享视频 BV1wZG8zuETq"), 0)


class ExtractBvidTests(unittest.IsolatedAsyncioTestCase):
    async def test_lowercase_prefix_is_accepted_and_body_case_is_preserved(self) -> None:
        from backend.bilibili import extract_bvid

        self.assertEqual(await extract_bvid("bv1wZG8zuETq"), "BV1wZG8zuETq")
        self.assertEqual(
            await extract_bvid("https://www.bilibili.com/video/bv1wZG8zuETq/?p=2"),
            "BV1wZG8zuETq",
        )
        self.assertEqual(await extract_bvid("【测试】BV1jJUDzGEbo 分享"), "BV1jJUDzGEbo")


if __name__ == "__main__":
    unittest.main()
