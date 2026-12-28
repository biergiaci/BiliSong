"""长视频置顶评论续帖验收测试（BV1sWDeBaEkH，完全离线）。

真实夹具：tests/fixtures/long_video_bv1sWDeBaEkH.json
- 视频：BV1sWDeBaEkH（aid=116363532174012，14784 秒，UP mid=478555625）。
- 置顶主评论（rpid=298101065696）：33 行，止于 2:03:17 I Feel It Coming。
- UP 续帖（rpid=298101192352，parent=root=置顶主评论）：30 行，
  2:07:46 We Don't Talk Anymore (Mr. Collipark Remix) → 4:00:38 You Are Not Alone。
- 楼中楼里另有普通用户完整复制的同一份 30 行歌单（rpid=319491990673，非 UP），
  以及 UP 的 3 条闲聊。最终链路必须只采用 UP 本人且像歌单的回复，共 63 首。

测试只读夹具、不访问网络；只通过公开入口 parse_song_list / parse_from_video /
fetch_video_info 验证最终行为，不依赖内部私有函数名或续帖字段名。
"""

from __future__ import annotations

import html
import json
import re
import sys
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import bilibili as bilibili_module  # noqa: E402
from backend import parser as parser_module  # noqa: E402
from backend import recognizer as recognizer_module  # noqa: E402

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "long_video_bv1sWDeBaEkH.json"

EXPECTED_BVID = "BV1sWDeBaEkH"
EXPECTED_AID = 116363532174012
EXPECTED_DURATION = 14784
EXPECTED_OWNER_MID = 478555625
EXPECTED_OWNER_NAME = "忆南以北"
EXPECTED_TITLE = "【R&B合集】“如果你也喜欢R&B”"
EXPECTED_TOP_RPID = 298101065696
EXPECTED_TOP_LEN = 768
EXPECTED_TOP_LINES = 33
EXPECTED_UP_REPLY_RPID = 298101192352
EXPECTED_UP_REPLY_LEN = 744
EXPECTED_UP_REPLY_LINES = 30
EXPECTED_COPY_RPID = 319491990673
EXPECTED_COPY_MID = 3546892346591365
EXPECTED_REPLY_COUNT = 76
EXPECTED_REPLY_PAGE_COUNTS = [20, 20, 20, 16]

# 主评论 33 首 + UP 续帖 30 首 = 63 首（HTML 实体解码后的准确歌单行）。
EXPECTED_SONGS: tuple[str, ...] = (
    # --- 置顶主评论（33）---
    "Come Back To Me",
    "Mr.'Broken Heart'",
    "Alive",
    "Creepin' up on You",
    "Superstar",
    "Careless Whisper",
    "Call You Tonight",
    "Die For You",
    "Fallin' Out",
    "Nothin' on Me",
    "50 Feet (Explicit)",
    "If I Ain't Got You",
    "After Hours",
    "Is There Someone Else?",
    "Fatal Love",
    "So Sick",
    "Because Of You",
    "Dilemma (Explicit)",
    "Right Now",
    "Booty Music",
    "Apologize",
    "Insomnia",
    "I Wanted You",
    "Why Would I Ever",
    "Off The Hook",
    "First Love",
    "Wonderful U",
    "Bleeding Love",
    "thank u, next (Explicit)",
    "Come Around Me",
    "Peaches (Explicit)",
    "Starboy (Explicit)",
    "I Feel It Coming",
    # --- UP 续帖（30）---
    "We Don't Talk Anymore (Mr. Collipark Remix)",
    "The Way I Still Love You",
    "One Love",
    "Tonight (Best You Ever Had)",
    "I Stay In Love",
    "Bye Bye",
    "We Belong Together",
    "Love",
    "7 Years",
    "Only One",
    "Falling U",
    "FALLIN′",
    "글쎄 (I Don't Know) (或许吧)",
    "Watch Me Work (Explicit)",
    "Merry Christmas Mr. Lawrence - FYI",
    "Love you like I do",
    "I Hate Falling in Love",
    "You & Me",
    "Better in Time",
    "Mad Sexy Cool",
    "Made For Me",
    "Mad",
    "Negative Things",
    "Deep Green (Explicit)",
    "California",
    "Family Affair",
    "Love Quotes",
    "Breathless",
    "Stay (Album Version)",
    "You Are Not Alone",
)

# UP 的 3 条非歌单闲聊（原文中的 @ 对象可能变化，这里只取正文关键片段）。
UP_CHAT_SNIPPETS = (
    "谢谢啦",
    "进度条只能加10个",
    "搜这个视频的标题或者我的B站id",
)

# 其余普通用户回复里的代表性内容，用于确认没有被拼进置顶歌单。
OTHER_USER_SNIPPETS = (
    "老师老师我们喜欢你",
    "网易云搜月行墨",
    "兄弟，你搜月行墨",
    "仙品",
)

TS_LINE_RE = re.compile(r"^\s*((?:\d{1,2}:)?\d{1,2}:\d{2})\s+(.+?)\s*$")


def _load_fixture() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


FIXTURE = _load_fixture()


def _song_key(text: str) -> str:
    """把歌名/歌手压成只含字母数字的键：忽略空格、标点、引号与 “- 歌手” 的排版差异。"""
    normalized = unicodedata.normalize("NFKC", html.unescape(text or ""))
    return "".join(ch for ch in normalized.lower() if ch.isalnum())


EXPECTED_KEYS = [_song_key(name) for name in EXPECTED_SONGS]


def _timestamp_lines(message: str) -> list[tuple[str, str]]:
    """纯文本提取带时间戳的歌曲行，返回 [(时间戳, HTML 解码后的歌名)]。"""
    result: list[tuple[str, str]] = []
    for raw_line in (message or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = TS_LINE_RE.match(line)
        if match:
            result.append((match.group(1), html.unescape(match.group(2)).strip()))
    return result


def _up_replies(fixture: dict) -> list[dict]:
    # 真实接口里 view.owner.mid 是 int，而 reply 的 member.mid 是字符串，比较前统一成 int。
    up_mid = int(fixture["view"]["owner"]["mid"])
    return [r for r in fixture["replies"] if int(r["member"]["mid"]) == up_mid]


def _up_song_reply(fixture: dict) -> dict:
    for reply in _up_replies(fixture):
        if reply["rpid"] == EXPECTED_UP_REPLY_RPID:
            return reply
    raise AssertionError("夹具中缺少 UP 歌单续帖 rpid=298101192352")


def _decoded_full_pinned_text(fixture: dict) -> str:
    """主评论 + UP 续帖，按最终应有形态做 HTML 解码后以换行拼接。"""
    top = html.unescape(fixture["top"]["message"]).strip()
    up = html.unescape(_up_song_reply(fixture)["message"]).strip()
    return top + "\n" + up


def _fixture_video_info(fixture: dict) -> dict:
    view = fixture["view"]
    return {
        "bvid": view["bvid"],
        "aid": view["aid"],
        "title": view["title"],
        "desc": view["desc"],
        "owner": view["owner"]["name"],
        "duration": view["duration"],
        "pages": view["pages"],
        "pinned_comment": _decoded_full_pinned_text(fixture),
        "hot_comments": [],
        "comment_note": "",
    }


def _parsed_keys(songs: list[dict]) -> list[str]:
    """解析结果的规范键：title + artist（#48 无论是否把 “- FYI” 拆成歌手，键都一致）。"""
    return [_song_key(f"{song.get('title', '')} {song.get('artist', '')}") for song in songs]


def _assert_anchor_tracks(test: unittest.TestCase, songs: list[dict]) -> None:
    """确认 4 首关键曲目存在（首尾 + 主/续帖交界），且顺序正确。"""
    keys = _parsed_keys(songs)
    anchors = [
        "Come Back To Me",
        "I Feel It Coming",
        "We Don't Talk Anymore (Mr. Collipark Remix)",
        "You Are Not Alone",
    ]
    positions = []
    for anchor in anchors:
        anchor_key = _song_key(anchor)
        matched = [i for i, key in enumerate(keys) if anchor_key in key]
        test.assertEqual(len(matched), 1, f"关键曲目 {anchor!r} 应恰好出现 1 次，实际位置 {matched}")
        positions.append(matched[0])
    test.assertEqual(positions, sorted(positions), "关键曲目顺序应为 Come Back To Me → I Feel It Coming → We Don't Talk Anymore → You Are Not Alone")
    test.assertEqual(positions[0], 0)
    test.assertEqual(positions[-1], len(songs) - 1)


def _assert_no_chat_or_entities(test: unittest.TestCase, songs: list[dict]) -> None:
    for song in songs:
        joined = " ".join(
            str(song.get(field) or "") for field in ("title", "artist", "query", "raw")
        )
        for snippet in UP_CHAT_SNIPPETS + OTHER_USER_SNIPPETS:
            test.assertNotIn(snippet, joined, f"闲聊/普通用户回复不应成为歌曲：{joined!r}")
        test.assertNotIn("&#39;", joined, f"歌曲中存在未解码的 HTML 实体：{joined!r}")
        test.assertNotIn("&amp;", joined, f"歌曲中存在未解码的 HTML 实体：{joined!r}")
        test.assertNotIn("&quot;", joined, f"歌曲中存在未解码的 HTML 实体：{joined!r}")


class LongVideoFixtureTests(unittest.TestCase):
    """夹具自身的事实校验：证明测试输入就是真实接口抓到的 63 行与干扰回复。"""

    def test_fixture_view_and_pinned_comment_metadata(self) -> None:
        fx = FIXTURE
        meta = fx["_meta"]
        self.assertEqual(meta["bvid"], EXPECTED_BVID)
        self.assertTrue(str(meta.get("fetched_at_utc") or "").strip(), "夹具需记录抓取时间")
        self.assertEqual(meta["source_urls"]["view"], "https://api.bilibili.com/x/web-interface/view?bvid=BV1sWDeBaEkH")
        self.assertIn("type=1&oid=116363532174012&pn=1&ps=20&sort=2", meta["source_urls"]["top_comment"])
        self.assertIn("/x/v2/reply/reply", meta["source_urls"]["reply_replies"])
        self.assertIn("root=298101065696", meta["source_urls"]["reply_replies"])
        self.assertEqual(int(meta["up_mid"]), EXPECTED_OWNER_MID)

        view = fx["view"]
        self.assertEqual(view["bvid"], EXPECTED_BVID)
        self.assertEqual(view["aid"], EXPECTED_AID)
        self.assertEqual(view["duration"], EXPECTED_DURATION)
        self.assertEqual(view["title"], EXPECTED_TITLE)
        self.assertEqual(view["owner"]["mid"], EXPECTED_OWNER_MID)
        self.assertEqual(view["owner"]["name"], EXPECTED_OWNER_NAME)
        self.assertEqual(view["pages"][0]["duration"], EXPECTED_DURATION)
        self.assertEqual(view["desc"], "", "简介为空，63 首只能来自置顶评论 + UP 续帖")

        top = fx["top"]
        self.assertEqual(top["rpid"], EXPECTED_TOP_RPID)
        self.assertEqual(int(top["member"]["mid"]), EXPECTED_OWNER_MID)
        self.assertEqual(len(top["message"]), EXPECTED_TOP_LEN)
        self.assertEqual(len(top["message"].splitlines()), EXPECTED_TOP_LINES)
        self.assertTrue(top["message"].rstrip().endswith("I Feel It Coming"))
        self.assertNotIn("You Are Not Alone", top["message"])
        # 原始接口文本保留 HTML 实体，后续链路必须解码而非原样入库。
        self.assertIn("&#39;Broken Heart&#39;", top["message"])
        self.assertIn("Creepin&#39; up on You", top["message"])
        self.assertIn("If I Ain&#39;t Got You", top["message"])

    def test_fixture_replies_contain_one_up_playlist_one_user_copy_and_chats(self) -> None:
        fx = FIXTURE
        replies = fx["replies"]
        fetch_meta = fx["_meta"]["reply_fetch"]
        self.assertEqual(len(replies), EXPECTED_REPLY_COUNT)
        self.assertEqual(fetch_meta["pages_fetched"], len(EXPECTED_REPLY_PAGE_COUNTS))
        self.assertEqual([p["count"] for p in fetch_meta["pages"]], EXPECTED_REPLY_PAGE_COUNTS)
        self.assertEqual(sum(p["count"] for p in fetch_meta["pages"]), EXPECTED_REPLY_COUNT)
        self.assertTrue(all(int(p["code"]) == 0 for p in fetch_meta["pages"]))
        self.assertTrue(all(r["member"].get("mid") for r in replies))
        self.assertEqual(len({r["rpid"] for r in replies}), EXPECTED_REPLY_COUNT, "rpid 不应重复抓取")
        self.assertTrue(all(r["root"] == EXPECTED_TOP_RPID for r in replies))
        for reply in replies:
            self.assertIn("message", reply)
            self.assertIn("parent", reply)
            self.assertIn("root", reply)
            self.assertIn("member", reply)

        up_replies = _up_replies(fx)
        self.assertEqual(len(up_replies), 4, "UP 在楼中楼共 4 条：1 条歌单续帖 + 3 条闲聊")
        song_like = [r for r in up_replies if len(_timestamp_lines(r["message"])) >= 2]
        self.assertEqual([r["rpid"] for r in song_like], [EXPECTED_UP_REPLY_RPID])
        self.assertEqual([r["rpid"] for r in up_replies if r not in song_like].__len__(), 3)
        for reply in up_replies:
            if reply["rpid"] == EXPECTED_UP_REPLY_RPID:
                continue
            self.assertLessEqual(len(reply["message"].splitlines()), 1)
            self.assertEqual(_timestamp_lines(reply["message"]), [], "UP 闲聊不应带歌单时间戳")
            self.assertTrue(reply["message"].startswith("回复 @"), "UP 其余 3 条均为闲聊/回复")
            self.assertTrue(any(s in reply["message"] for s in UP_CHAT_SNIPPETS))

        up_song = _up_song_reply(fx)
        self.assertEqual(up_song["parent"], EXPECTED_TOP_RPID)
        self.assertEqual(up_song["root"], EXPECTED_TOP_RPID)
        self.assertEqual(len(up_song["message"]), EXPECTED_UP_REPLY_LEN)
        self.assertEqual(len(up_song["message"].splitlines()), EXPECTED_UP_REPLY_LINES)
        up_lines = _timestamp_lines(up_song["message"])
        self.assertEqual(len(up_lines), 30)
        self.assertEqual(up_lines[0], ("2:07:46", "We Don't Talk Anymore (Mr. Collipark Remix)"))
        self.assertEqual(up_lines[-1], ("4:00:38", "You Are Not Alone"))
        self.assertIn("You &amp; Me", up_song["message"], "原始续帖包含 &amp; 实体，需解码")

        copies = [
            r for r in replies
            if int(r["member"]["mid"]) != EXPECTED_OWNER_MID and r["message"] == up_song["message"]
        ]
        self.assertEqual(len(copies), 1, "普通用户楼中楼中存在 1 条与 UP 续帖完全相同的复制")
        self.assertEqual(copies[0]["rpid"], EXPECTED_COPY_RPID)
        self.assertEqual(int(copies[0]["member"]["mid"]), EXPECTED_COPY_MID)
        self.assertNotEqual(int(copies[0]["member"]["mid"]), EXPECTED_OWNER_MID)
        self.assertEqual(len(_timestamp_lines(copies[0]["message"])), 30)

        for snippet in OTHER_USER_SNIPPETS:
            self.assertTrue(
                any(snippet in r["message"] and int(r["member"]["mid"]) != EXPECTED_OWNER_MID for r in replies),
                f"夹具应保留普通用户干扰回复：{snippet}",
            )

    def test_pure_text_fixture_yields_exactly_63_song_lines_in_order(self) -> None:
        fx = FIXTURE
        top_lines = _timestamp_lines(fx["top"]["message"])
        up_lines = _timestamp_lines(_up_song_reply(fx)["message"])
        self.assertEqual(len(top_lines), 33)
        self.assertEqual(len(up_lines), 30)
        self.assertEqual([name for _, name in top_lines + up_lines], list(EXPECTED_SONGS))
        self.assertEqual(len(set(EXPECTED_KEYS)), 63, "63 首规范键应互不重复")
        # 时间轴首尾与交界处
        self.assertEqual(top_lines[0], ("0:00", "Come Back To Me"))
        self.assertEqual(top_lines[-1], ("2:03:17", "I Feel It Coming"))
        self.assertEqual(up_lines[0], ("2:07:46", "We Don't Talk Anymore (Mr. Collipark Remix)"))
        self.assertEqual(up_lines[-1], ("4:00:38", "You Are Not Alone"))
        # 普通用户复制若被误拼入，会变成 33 + 30 + 30 = 93 行：
        self.assertNotEqual(len(top_lines) + len(up_lines) * 2, 63)

    def test_fixture_contains_no_credentials(self) -> None:
        raw = FIXTURE_PATH.read_text(encoding="utf-8").lower()
        for marker in ("set-cookie", "sessdata", "bili_jct", "access_token", "refresh_token"):
            self.assertNotIn(marker, raw, f"夹具不应保存凭据字段：{marker}")


class LongVideoParserTests(unittest.TestCase):
    """公开解析入口的纯离线断言。"""

    def test_parse_song_list_on_decoded_fixture_text_yields_63_songs(self) -> None:
        songs = parser_module.parse_song_list(_decoded_full_pinned_text(FIXTURE))
        self.assertEqual(len(songs), 63)
        self.assertEqual(_parsed_keys(songs), EXPECTED_KEYS)
        self.assertEqual(len(set(_parsed_keys(songs))), 63, "解析结果不应有重复歌曲")
        self.assertEqual(sum(1 for s in songs if s.get("time_seconds") is not None), 63)
        self.assertEqual(songs[0]["time_seconds"], 0)
        self.assertEqual(songs[32]["time_seconds"], 2 * 3600 + 3 * 60 + 17)  # 2:03:17 I Feel It Coming
        self.assertEqual(songs[33]["time_seconds"], 2 * 3600 + 7 * 60 + 46)  # 2:07:46 We Don't Talk Anymore
        self.assertEqual(songs[62]["time_seconds"], 4 * 3600 + 38)  # 4:00:38 You Are Not Alone = 14438s
        _assert_anchor_tracks(self, songs)
        _assert_no_chat_or_entities(self, songs)
        titles = [s["title"] for s in songs]
        self.assertIn("Come Back To Me", titles)
        self.assertIn("I Feel It Coming", titles)
        self.assertIn("You Are Not Alone", titles)
        self.assertTrue(any("We Don't Talk Anymore (Mr. Collipark Remix)" in t for t in titles))
        self.assertIn("You & Me", titles)
        self.assertIn("Mr.'Broken Heart", titles)

    def test_parse_song_list_decodes_html_entities_from_raw_fixture_text(self) -> None:
        """直接传入原始评论原文（含 &#39; / &amp;）时，解析层也应解码实体。"""
        raw_text = FIXTURE["top"]["message"].strip() + "\n" + _up_song_reply(FIXTURE)["message"].strip()
        self.assertIn("&#39;", raw_text)
        self.assertIn("&amp;", raw_text)
        songs = parser_module.parse_song_list(raw_text)
        self.assertEqual(len(songs), 63)
        self.assertEqual(_parsed_keys(songs), EXPECTED_KEYS)
        _assert_anchor_tracks(self, songs)
        _assert_no_chat_or_entities(self, songs)
        titles = [s["title"] for s in songs]
        self.assertIn("You & Me", titles)
        self.assertIn("We Don't Talk Anymore (Mr. Collipark Remix)", titles)

    def test_parse_from_video_with_raw_fixture_comment_entities_decoded(self) -> None:
        video_info = _fixture_video_info(FIXTURE)
        video_info["pinned_comment"] = (
            FIXTURE["top"]["message"].strip() + "\n" + _up_song_reply(FIXTURE)["message"].strip()
        )
        parsed = parser_module.parse_from_video(video_info)
        self.assertEqual(len(parsed["songs"]), 63)
        self.assertEqual(_parsed_keys(parsed["songs"]), EXPECTED_KEYS)
        _assert_no_chat_or_entities(self, parsed["songs"])

    def test_parse_from_video_with_fixture_video_info_yields_63_songs(self) -> None:
        parsed = parser_module.parse_from_video(_fixture_video_info(FIXTURE))
        self.assertEqual(parsed["source"], "pinned_comment")
        self.assertEqual(len(parsed["songs"]), 63)
        self.assertEqual(parsed["timed_count"], 63)
        self.assertEqual(_parsed_keys(parsed["songs"]), EXPECTED_KEYS)
        _assert_anchor_tracks(self, parsed["songs"])
        _assert_no_chat_or_entities(self, parsed["songs"])
        raw_lines = [
            line.strip() for line in _decoded_full_pinned_text(FIXTURE).splitlines() if line.strip()
        ]
        self.assertEqual(len(raw_lines), 63)

    def test_parse_from_video_hot_comment_single_block_and_chats_do_not_add_songs(self) -> None:
        """若热评/楼中楼被当成 hot_comments 送进来，闲聊和普通用户复制不能污染 63 首结果。"""
        fx = FIXTURE
        video_info = _fixture_video_info(fx)
        # 普通用户复制的 30 行歌单，即使作为一条热评出现，也不应让最终歌单变长。
        video_info["hot_comments"] = [
            {"message": _up_song_reply(fx)["message"], "likes": 0, "author": "刘备的两个二弟"},
        ]
        parsed = parser_module.parse_from_video(video_info)
        self.assertEqual(len(parsed["songs"]), 63)
        self.assertEqual(_parsed_keys(parsed["songs"]), EXPECTED_KEYS)
        _assert_anchor_tracks(self, parsed["songs"])


def _api_reply(reply: dict, aid: int) -> dict:
    return {
        "rpid": reply["rpid"],
        "oid": aid,
        "type": 1,
        "parent": reply["parent"],
        "root": reply["root"],
        "dialog": reply.get("dialog", 0),
        "member": {
            "mid": reply["member"]["mid"],
            "uname": reply["member"].get("uname", ""),
        },
        "content": {"message": reply["message"]},
        "like": reply.get("like", 0),
        "ctime": reply.get("ctime"),
        "rcount": reply.get("rcount", 0),
        "state": reply.get("state", 0),
    }


class _FakeResponse:
    def __init__(self, payload: dict, url: str) -> None:
        self._payload = payload
        self.url = url
        self.status_code = 200
        self.headers = {"content-type": "application/json; charset=utf-8"}
        self.text = json.dumps(payload, ensure_ascii=False)
        self.content = self.text.encode("utf-8")

    def json(self) -> dict:
        return self._payload

    def raise_for_status(self) -> None:
        return None


class _FixtureApiTransport:
    """依据真实夹具返回 B 站公开接口的原始 JSON 形状（view / 置顶主评论 / 楼中楼分页）。"""

    def __init__(self, fixture: dict) -> None:
        self.fixture = fixture
        self.calls: list[tuple[str, dict]] = []
        view = dict(fixture["view"])
        view.setdefault("pic", "")
        self.aid = int(view["aid"])
        self.view_json = {"code": 0, "message": "OK", "data": view}
        top = _api_reply(fixture["top"], self.aid)
        top["replies"] = []  # 续帖通过 /x/v2/reply/reply 分页拉取，不在预览里给全
        self.main_json = {
            "code": 0,
            "message": "OK",
            "data": {
                "page": {"num": 1, "size": 20, "count": 0, "total": 0},
                "upper": {"top": top},
                "top": {"upper": top},
                "replies": [],
                "top_replies": [],
                "cursor": {"is_end": True, "all_count": 0},
            },
        }
        self.replies = fixture["replies"]
        self.count = len(self.replies)

    def handle(self, url: str, params: dict | None = None) -> _FakeResponse:
        query = {str(k): v for k, v in (params or {}).items()}
        self.calls.append((url, query))
        path = url.split("?", 1)[0].rstrip("/")

        if path.endswith("/x/web-interface/view"):
            return _FakeResponse(self.view_json, url)

        if path.endswith("/x/v2/reply/reply"):
            try:
                pn = max(1, int(query.get("pn") or 1))
                ps = int(query.get("ps") or 20)
            except (TypeError, ValueError):
                pn, ps = 1, 20
            if ps <= 0:
                ps = 20
            start = (pn - 1) * ps
            rows = self.replies[start:start + ps]
            payload = {
                "code": 0,
                "message": "OK",
                "data": {
                    "replies": [_api_reply(r, self.aid) for r in rows],
                    "page": {"num": pn, "size": ps, "count": self.count, "total": None},
                    "cursor": {"is_end": start + ps >= self.count, "all_count": self.count},
                },
            }
            return _FakeResponse(payload, url)

        if path.endswith("/x/v2/reply/main") or path.endswith("/x/v2/reply/wbi/main") or path.endswith("/x/v2/reply"):
            return _FakeResponse(self.main_json, url)

        if path.endswith("/x/v2/reply/hot"):
            return _FakeResponse({"code": 0, "message": "OK", "data": {"replies": [], "page": {"count": 0}}}, url)

        raise AssertionError(f"离线夹具未模拟的请求（请检查 fetch_video_info 是否访问了新接口）: {url} params={query}")


def _fake_async_client_class(transport: _FixtureApiTransport):
    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs) -> None:
            self.args = args
            self.kwargs = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> bool:
            return False

        async def aclose(self) -> None:
            return None

        async def get(self, url: str, **kwargs):
            return transport.handle(url, kwargs.get("params"))

        async def request(self, method: str, url: str, **kwargs):
            return transport.handle(url, kwargs.get("params"))

    return _FakeAsyncClient


class LongVideoAudioPlanTests(unittest.TestCase):
    """4:06:24 长视频的纯函数采样计划：quick/standard/full 都应从 0s 铺到片尾。"""

    TARGET_INTERVALS = {"quick": 36.0, "standard": 24.0, "full": 12.0}

    def test_long_video_plans_cover_whole_duration_in_all_scans(self) -> None:
        counts: dict[str, int] = {}
        for scan, target_interval in self.TARGET_INTERVALS.items():
            with self.subTest(scan=scan):
                plan = recognizer_module.plan_audio_coverage(EXPECTED_DURATION, scan=scan)
                self.assertEqual(plan["scan"], scan)
                self.assertEqual(plan["strategy"], "auto")
                self.assertAlmostEqual(float(plan["duration_seconds"]), float(EXPECTED_DURATION))
                self.assertTrue(plan["is_long"], "14784 秒 > 900 秒，必须走长视频自适应计划")
                segments = [(float(start), float(end)) for start, end in plan["segments"]]
                self.assertEqual(plan["segment_count"], len(segments))
                self.assertLessEqual(len(segments), plan["max_segments"])
                self.assertLessEqual(plan["max_segments"], 200, "段数应受 AUDIO_COVERAGE_MAX_SEGMENTS=200 约束")
                self.assertGreater(len(segments), 18, "4 小时视频的计划段数应明显高于旧的 18 段上限")
                self.assertTrue(segments)
                self.assertEqual(segments[0][0], 0.0, "首窗必须从 0s 开始")
                self.assertEqual(segments[-1][1], float(EXPECTED_DURATION), "末窗必须到达片尾")
                for start, end in segments:
                    self.assertLess(start, end)
                    self.assertGreaterEqual(start, 0.0)
                    self.assertLessEqual(end, float(EXPECTED_DURATION))
                    self.assertLessEqual(end - start, float(plan["window_seconds"]) + 1e-6)
                max_start_gap = max(
                    (segments[i + 1][0] - segments[i][0] for i in range(len(segments) - 1)),
                    default=0.0,
                )
                # 4 小时视频受音频阶段耗时预算限制，实际步长可能大于目标间隔；
                # 无论是否触顶，窗口起点间隔都不能超过计划步长（含 0.01s 取整误差）。
                self.assertLessEqual(
                    max_start_gap, float(plan["step_seconds"]) + 0.05,
                    f"{scan} 最大采样间隔 {max_start_gap:.2f}s 超过计划步长 {plan['step_seconds']}s",
                )
                if float(plan["step_seconds"]) <= target_interval + 1e-6:
                    self.assertLessEqual(max_start_gap, target_interval + 0.05)
                counts[scan] = len(segments)

        # 密度应随抽样档位递增，且不超过硬上限 200。
        self.assertLess(counts["quick"], counts["standard"])
        self.assertLess(counts["standard"], counts["full"])
        self.assertLessEqual(counts["full"], 200)

    def test_audio_phase_budget_matches_app_and_plan_estimate_fits_budget(self) -> None:
        """阶段预算从生产常量动态读取（不写死秒数），app 与 recognizer 必须一致。"""
        import app as app_module

        phase_timeout = float(recognizer_module.AUDIO_PHASE_TIMEOUT_SECONDS)
        safety_margin = float(recognizer_module.AUDIO_SCAN_SAFETY_MARGIN_SECONDS)
        self.assertGreater(phase_timeout, safety_margin)
        self.assertEqual(float(app_module.AUDIO_PHASE_TIMEOUT_SECONDS), phase_timeout)
        self.assertGreater(float(app_module.JOB_TIMEOUT_SECONDS), phase_timeout)
        scan_budget = phase_timeout - safety_margin
        for scan in ("quick", "standard", "full"):
            with self.subTest(scan=scan):
                plan = recognizer_module.plan_audio_coverage(
                    EXPECTED_DURATION, scan=scan, strategy="auto", requested_max_segments=None
                )
                self.assertIn("estimated_seconds", plan)
                self.assertLessEqual(
                    float(plan["estimated_seconds"]),
                    scan_budget,
                    f"{scan} 保守估算耗时超过扫描预算 {scan_budget:.1f}s",
                )


class LongVideoFetchIntegrationTests(unittest.IsolatedAsyncioTestCase):
    """最终 fetch_video_info（网络层用夹具 mock）→ parse_from_video 的端到端离线验收。"""

    async def test_fetch_video_info_mocked_then_parse_from_video_yields_63_songs(self) -> None:
        transport = _FixtureApiTransport(FIXTURE)
        with mock.patch.object(bilibili_module.httpx, "AsyncClient", _fake_async_client_class(transport)):
            info = await bilibili_module.fetch_video_info(EXPECTED_BVID)
            parsed = parser_module.parse_from_video(info)

        self.assertIn("/x/web-interface/view", " ".join(url for url, _ in transport.calls))
        self.assertIn("/x/v2/reply", " ".join(url for url, _ in transport.calls))
        self.assertIn("/x/v2/reply/reply", " ".join(url for url, _ in transport.calls),
                      "置顶主评论只有 33 行，应通过楼中楼接口拿 30 行 UP 续帖；若最终实现改用其它公开接口请更新此断言")

        # --- fetch_video_info 自身字段 ---
        self.assertEqual(info["bvid"], EXPECTED_BVID)
        self.assertEqual(info["aid"], EXPECTED_AID)
        self.assertEqual(info["duration"], EXPECTED_DURATION)
        self.assertEqual(info["title"], EXPECTED_TITLE)
        self.assertEqual(info["owner"], EXPECTED_OWNER_NAME)
        pinned = info.get("pinned_comment") or ""
        self.assertTrue(pinned.strip(), "最终 pinned_comment 不应为空")

        pinned_lines = _timestamp_lines(pinned)
        pinned_names = [name for _, name in pinned_lines]
        self.assertEqual(len(pinned_lines), 63, "pinned_comment 应恰好包含主评论 33 行 + UP 续帖 30 行")
        self.assertEqual([_song_key(name) for name in pinned_names], EXPECTED_KEYS)
        self.assertEqual(pinned_lines[0], ("0:00", "Come Back To Me"))
        self.assertEqual(pinned_lines[32], ("2:03:17", "I Feel It Coming"))
        self.assertEqual(pinned_lines[33], ("2:07:46", "We Don't Talk Anymore (Mr. Collipark Remix)"))
        self.assertEqual(pinned_lines[-1], ("4:00:38", "You Are Not Alone"))
        for snippet in UP_CHAT_SNIPPETS:
            self.assertNotIn(snippet, pinned, f"UP 闲聊不应拼进 pinned_comment：{snippet}")
        for snippet in OTHER_USER_SNIPPETS:
            self.assertNotIn(snippet, pinned, f"普通用户回复不应拼进 pinned_comment：{snippet}")
        # 普通用户的同文复制若被误拼入，会多出 30 行：
        self.assertEqual(pinned.count("4:00:38 You Are Not Alone"), 1)
        self.assertEqual(len([n for n in pinned_names if _song_key(n) == _song_key("You Are Not Alone")]), 1)
        # HTML 实体应在 fetch 结果或解析结果中被解码；解析结果见下，pinned_comment 也应为可读文本。
        self.assertNotIn("&#39;", pinned)
        self.assertNotIn("&amp;", pinned)

        # --- parse_from_video 最终结果 ---
        self.assertEqual(parsed["source"], "pinned_comment")
        self.assertEqual(len(parsed["songs"]), 63, "最终应解析出 63 首歌")
        self.assertEqual(parsed["timed_count"], 63)
        self.assertEqual(_parsed_keys(parsed["songs"]), EXPECTED_KEYS)
        self.assertEqual(len(set(_parsed_keys(parsed["songs"]))), 63, "不得包含重复歌曲")
        _assert_anchor_tracks(self, parsed["songs"])
        _assert_no_chat_or_entities(self, parsed["songs"])
        raw_songs = " ".join(
            " ".join(str(s.get(f) or "") for f in ("title", "artist", "query", "raw"))
            for s in parsed["songs"]
        )
        for snippet in UP_CHAT_SNIPPETS + OTHER_USER_SNIPPETS:
            self.assertNotIn(snippet, raw_songs)

        first, last = parsed["songs"][0], parsed["songs"][-1]
        self.assertEqual(first["title"], "Come Back To Me")
        self.assertEqual(first["time_seconds"], 0)
        self.assertEqual(last["title"], "You Are Not Alone")
        self.assertEqual(last["time_seconds"], 14438)
        self.assertEqual(last["time"], "240:38")


if __name__ == "__main__":
    unittest.main()
