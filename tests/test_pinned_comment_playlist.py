"""置顶评论歌单续帖抓取与 HTML 实体解码回归测试（离线，不访问外网）。

真实案例：BV1sWDeBaEkH / aid=116363532174012。B 站把 UP 主置顶评论截断为 768 字符 33 行
（最后一行 ``2:03:17 I Feel It Coming``），完整歌单剩余 30 行由 UP 主发布在楼中楼；
楼中楼里同时存在普通用户复制的歌单、UP 主闲聊回复，必须只拼接 UP 本人的多行时间轴续帖。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import bilibili as bilibili_module  # noqa: E402
from backend.bilibili import (  # noqa: E402
    _decode_comment_text,
    _fetch_pinned_replies,
    _looks_like_playlist_continuation,
    _merge_pinned_comment,
    fetch_video_info,
)
from backend.parser import normalize_text, parse_from_video, parse_song_list  # noqa: E402

AID = 116363532174012
BVID = "BV1sWDeBaEkH"
ROOT_RPID = 298101065696
UPPER_MID = 478555625
CONT_RPID = 298101192352
VIEW_URL = "https://api.bilibili.com/x/web-interface/view"
REPLY_URL = bilibili_module.REPLY_API_URL
REPLY_REPLY_URL = bilibili_module.REPLY_REPLY_API_URL

# 真实接口返回的置顶主评论原文（已含 HTML 实体，被截断为 33 行 / 768 字符）。
MAIN_RAW = "\n".join([
    "0:00 Come Back To Me",
    "0:03:58 Mr.&#39;Broken Heart&#39; ",
    "0:07:36 Alive",
    "0:11:16 Creepin&#39; up on You",
    "0:16:09 Superstar",
    "0:19:45 Careless Whisper",
    "0:24:57 Call You Tonight",
    "0:29:07 Die For You",
    "0:33:26 Fallin&#39; Out",
    "0:37:53 Nothin&#39; on Me",
    "0:41:31 50 Feet (Explicit)",
    "0:44:36 If I Ain&#39;t Got You",
    "0:48:25 After Hours",
    "0:54:26 Is There Someone Else?",
    "0:57:45 Fatal Love",
    "1:00:56 So Sick",
    "1:04:23 Because Of You",
    "1:08:50 Dilemma (Explicit)",
    "1:13:39 Right Now",
    "1:17:40 Booty Music",
    "1:20:42 Apologize",
    "1:23:46 Insomnia",
    "1:27:14 I Wanted You",
    "1:31:07 Why Would I Ever",
    "1:34:30 Off The Hook",
    "1:38:23 First Love",
    "1:42:40 Wonderful U",
    "1:46:49 Bleeding Love",
    "1:49:20 thank u, next (Explicit)",
    "1:52:48 Come Around Me",
    "1:56:09 Peaches (Explicit)",
    "1:59:27 Starboy (Explicit)",
    "2:03:17 I Feel It Coming",
])

# 真实接口返回的 UP 主续帖原文（rpid=298101192352，30 行 / 744 字符）。
CONT_RAW = "\n".join([
    "2:07:46 We Don&#39;t Talk Anymore (Mr. Collipark Remix)",
    "2:12:01 The Way I Still Love You",
    "2:15:49 One Love",
    "2:19:14 Tonight (Best You Ever Had)",
    "2:23:13 I Stay In Love",
    "2:26:45 Bye Bye",
    "2:31:12 We Belong Together",
    "2:34:33 Love",
    "2:38:49 7 Years",
    "2:42:46 Only One",
    "2:46:23 Falling U",
    "2:49:53 FALLIN′",
    "2:53:26 글쎄 (I Don&#39;t Know) (或许吧)",
    "2:57:18 Watch Me Work (Explicit)",
    "3:01:47 Merry Christmas Mr. Lawrence - FYI",
    "3:05:36 Love you like I do",
    "3:09:30 I Hate Falling in Love",
    "3:13:11 You &amp; Me",
    "3:17:03 Better in Time",
    "3:20:57 Mad Sexy Cool",
    "3:24:56 Made For Me",
    "3:28:03 Mad",
    "3:32:18 Negative Things",
    "3:36:50 Deep Green (Explicit)",
    "3:40:13 California",
    "3:43:49 Family Affair",
    "3:48:15 Love Quotes",
    "3:51:30 Breathless",
    "3:55:17 Stay (Album Version)",
    "4:00:38 You Are Not Alone",
])


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self) -> None:
        return None


class _FakeAsyncClient:
    """按 URL 路由的假 httpx.AsyncClient（支持 async with 与记录请求参数）。"""

    def __init__(self, routes: dict):
        self.routes = routes
        self.calls: list[tuple[str, dict]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> bool:
        return False

    async def get(self, url: str, params=None, **kwargs):
        params = dict(params or {})
        self.calls.append((url, params))
        if url not in self.routes:
            raise AssertionError(f"unexpected request: {url} {params}")
        handler = self.routes[url]
        result = handler(params) if callable(handler) else handler
        if isinstance(result, BaseException):
            raise result
        return _FakeResponse(result)


def _reply(
    rpid,
    mid,
    message: str,
    *,
    like: int = 0,
    uname: str = "用户",
    parent: int = ROOT_RPID,
) -> dict:
    return {
        "rpid": rpid,
        "root": ROOT_RPID,
        "parent": parent,
        "like": like,
        "member": {"mid": mid, "uname": uname},
        "content": {"message": message},
    }


def _view_payload() -> dict:
    return {
        "code": 0,
        "data": {
            "aid": AID,
            "title": "4小时R&B精选歌单",
            "pic": "http://i0.hdslb.com/test.jpg",
            "desc": "",
            "owner": {"name": "忆南以北"},
            "duration": 15000,
            "pubdate": 1700000000,
            "tname": "音乐",
            "pages": [],
        },
    }


def _top_reply_payload(hot_message: str = "来啦 &#39;test&#39; &amp; more") -> dict:
    return {
        "code": 0,
        "data": {
            "upper": {
                "top": {
                    "rpid": ROOT_RPID,
                    "root": 0,
                    "parent": 0,
                    "rcount": 76,
                    "member": {"mid": UPPER_MID, "uname": "忆南以北"},
                    "content": {"message": MAIN_RAW},
                }
            },
            "replies": [
                _reply(9001, 111, hot_message, like=12, uname="热评用户"),
                _reply(9002, 112, "好听", like=3, uname="普通用户"),
            ],
        },
    }


def _replies_payload(
    replies: list,
    *,
    pn: int = 1,
    size: int = 20,
    count: int | None = None,
    cursor: dict | None = None,
) -> dict:
    page: dict = {"num": pn, "size": size}
    if count is not None:
        page["count"] = count
    data: dict = {"page": page, "replies": replies, "root": {"rpid": ROOT_RPID}}
    if cursor is not None:
        data["cursor"] = cursor
    return {"code": 0, "data": data}


class PinnedCommentPlaylistTests(unittest.IsolatedAsyncioTestCase):
    def test_fixture_matches_real_truncation(self) -> None:
        self.assertEqual(len(MAIN_RAW), 768)
        self.assertEqual(len(MAIN_RAW.splitlines()), 33)
        self.assertTrue(MAIN_RAW.endswith("2:03:17 I Feel It Coming"))
        self.assertEqual(len(CONT_RAW.splitlines()), 30)
        self.assertTrue(CONT_RAW.startswith("2:07:46 We Don&#39;t Talk Anymore"))
        self.assertTrue(CONT_RAW.endswith("4:00:38 You Are Not Alone"))

    async def test_fetch_video_info_merges_upper_continuation_and_parses_63_songs(self) -> None:
        page_replies = [
            _reply(CONT_RPID, UPPER_MID, CONT_RAW, parent=ROOT_RPID, uname="忆南以北"),
            # 普通用户原样复制 UP 续帖（真实接口第 4 页存在）：不能重复拼接。
            _reply(319491990673, 3546892346591365, CONT_RAW, uname="复制的普通用户"),
            # 普通用户自己贴的歌单：即使也是多行时间轴，也不能进入置顶歌单。
            _reply(
                298101193000,
                2140874455,
                "2:07:46 普通用户抄的A\n2:12:01 普通用户抄的B",
                uname="普通用户",
            ),
            # UP 本人的闲聊与单行时间轴长评论：都不是歌单续帖。
            _reply(300898757680, UPPER_MID, "回复 @下雨添与望- : 谢谢啦"),
            _reply(306075869440, UPPER_MID, "回复 @乌龟电车不乱追 :进度条只能加10个"),
            _reply(328277586384, UPPER_MID, "回复 @zaydenh :搜这个视频的标题或者我的B站id"),
            _reply(328277586385, UPPER_MID, "这是一条很长的 UP 闲聊" * 20),
            _reply(
                328277586386,
                UPPER_MID,
                "2:07:46 只有一行时间轴的长评论，不能算歌单" + "啊" * 80,
            ),
        ]
        routes = {
            VIEW_URL: _view_payload(),
            REPLY_URL: _top_reply_payload(),
            REPLY_REPLY_URL: lambda params: _replies_payload(page_replies, pn=params["pn"], count=76),
        }
        client = _FakeAsyncClient(routes)
        with mock.patch.object(bilibili_module.httpx, "AsyncClient", lambda *args, **kwargs: client):
            info = await fetch_video_info(f"https://www.bilibili.com/video/{BVID}/")

        self.assertEqual(info["bvid"], BVID)
        self.assertEqual(info["aid"], AID)
        self.assertEqual(info["title"], "4小时R&B精选歌单")
        self.assertEqual(info["pic"], "https://i0.hdslb.com/test.jpg")

        pinned = info["pinned_comment"]
        lines = pinned.splitlines()
        self.assertEqual(len(lines), 63)
        self.assertEqual(lines[0], "0:00 Come Back To Me")
        self.assertEqual(lines[1], "0:03:58 Mr.'Broken Heart'")
        self.assertEqual(lines[32], "2:03:17 I Feel It Coming")
        self.assertEqual(lines[33], "2:07:46 We Don't Talk Anymore (Mr. Collipark Remix)")
        self.assertEqual(lines[-1], "4:00:38 You Are Not Alone")
        self.assertNotIn("&#39;", pinned)
        self.assertNotIn("&amp;", pinned)
        self.assertEqual(pinned.count("We Don't Talk Anymore (Mr. Collipark Remix)"), 1)
        for forbidden in (
            "谢谢啦",
            "进度条只能加10个",
            "我的B站id",
            "普通用户抄的A",
            "普通用户抄的B",
            "不能算歌单",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, pinned)

        self.assertEqual(
            [c["message"] for c in info["hot_comments"]],
            ["来啦 'test' & more", "好听"],
        )
        self.assertEqual(info["comment_note"], "")

        parsed = parse_from_video(info)
        self.assertEqual(parsed["source"], "pinned_comment")
        self.assertEqual(parsed["source_label"], "UP主置顶评论")
        self.assertEqual(len(parsed["songs"]), 63)
        self.assertEqual(parsed["timed_count"], 63)
        titles = [song["title"] for song in parsed["songs"]]
        self.assertEqual(titles[0], "Come Back To Me")
        self.assertEqual(titles[1], "Mr.'Broken Heart")
        self.assertIn("You & Me", titles)
        self.assertEqual(parsed["songs"][-1]["raw"], "4:00:38 You Are Not Alone")
        for forbidden in ("谢谢啦", "进度条只能加10个", "我的B站id", "普通用户抄的A", "普通用户抄的B"):
            with self.subTest(forbidden_song=forbidden):
                self.assertNotIn(forbidden, titles)

        reply_calls = [params for url, params in client.calls if url == REPLY_REPLY_URL]
        self.assertEqual(len(reply_calls), 1)
        self.assertEqual(
            reply_calls[0],
            {"type": 1, "oid": AID, "root": ROOT_RPID, "pn": 1, "ps": 20, "sort": 2},
        )

    def test_decode_comment_text_and_parser_decode_html_entities(self) -> None:
        self.assertEqual(
            _decode_comment_text("0:00 A<br>0:10 B&#39;s Song &amp; More"),
            "0:00 A\n0:10 B's Song & More",
        )
        self.assertEqual(
            _decode_comment_text("0:00 A<br />0:10 B<BR/>0:20 C"),
            "0:00 A\n0:10 B\n0:20 C",
        )
        self.assertEqual(
            _decode_comment_text("0:00 A&lt;br&gt;0:10 B"),
            "0:00 A\n0:10 B",
        )
        self.assertEqual(
            normalize_text("Don&#39;t Stop &amp; &#x4E0D;&#x505C;"),
            "Don't Stop & 不停",
        )
        songs = parse_song_list("0:00 Don&#39;t Stop\n0:10 R&amp;B - 歌手")
        self.assertEqual(
            [(song["title"], song["artist"], song["time"]) for song in songs],
            [("Don't Stop", "", "00:00"), ("R&B", "歌手", "00:10")],
        )
        self.assertNotIn("&#39;", songs[0]["raw"])
        self.assertNotIn("&amp;", songs[1]["raw"])
        # 手动粘贴/其他来源直接进 parse_from_video 时也不能残留 HTML 实体。
        parsed = parse_from_video({
            "title": "t",
            "desc": "0:00 Don&#39;t Stop\n0:10 R&amp;B - 歌手",
        })
        self.assertEqual([song["title"] for song in parsed["songs"]], ["Don't Stop", "R&B"])

    def test_playlist_continuation_detection_requires_multiline_timeline(self) -> None:
        self.assertTrue(_looks_like_playlist_continuation("2:07:46 Song A\n2:12:01 Song B"))
        self.assertTrue(_looks_like_playlist_continuation("[00:10] Song A\n(1:02:03) Song B"))
        self.assertTrue(_looks_like_playlist_continuation("0:00 Song A\n闲聊？\n0:10 Song B"))
        self.assertFalse(_looks_like_playlist_continuation(""))
        self.assertFalse(_looks_like_playlist_continuation("谢谢啦"))
        self.assertFalse(_looks_like_playlist_continuation("进度条只能加10个"))
        self.assertFalse(_looks_like_playlist_continuation("长" * 200 + "\n" + "闲聊" * 100))
        self.assertFalse(
            _looks_like_playlist_continuation("2:07:46 只有一行时间轴\n" + "但这只是闲聊" * 30)
        )
        self.assertFalse(_looks_like_playlist_continuation("2:07:46 \n2:12:01 "))

    async def test_fetch_pinned_replies_filters_author_and_chat_and_dedupes(self) -> None:
        cont_a = "2:00:00 Upper Song A1<br>2:05:00 Upper Song A2"
        cont_b = "3:00:00 Upper&#39;s Song B1\n3:05:00 Upper &amp; Song B2"
        replies = [
            _reply(1000, UPPER_MID, cont_a),
            _reply(1001, 2140874455, "2:00:00 Upper Song A1\n2:05:00 Upper Song A2"),
            _reply(1002, 2140874455, "2:07:46 普通用户抄的A\n2:12:01 普通用户抄的B"),
            _reply(1003, UPPER_MID, "谢谢啦"),
            _reply(1004, UPPER_MID, "进度条只能加10个"),
            _reply(1005, UPPER_MID, "2:07:46 只有一行时间轴的长闲聊" + "啊" * 100),
            _reply(1006, UPPER_MID, "长闲聊" * 100 + "\n" + "没有时间轴" * 50),
            # 同一条续帖被 UP 以不同 rpid 重发，按正文去重。
            _reply(1007, UPPER_MID, cont_a),
            _reply(1008, str(UPPER_MID), cont_b),
        ]
        client = _FakeAsyncClient({REPLY_REPLY_URL: _replies_payload(replies, count=len(replies))})
        continuations, note = await _fetch_pinned_replies(client, AID, ROOT_RPID, UPPER_MID)

        self.assertEqual(note, "")
        self.assertEqual(
            continuations,
            [
                "2:00:00 Upper Song A1\n2:05:00 Upper Song A2",
                "3:00:00 Upper's Song B1\n3:05:00 Upper & Song B2",
            ],
        )
        self.assertEqual([params["pn"] for _, params in client.calls], [1])

    async def test_multi_page_continuations_keep_order_and_stop_on_short_page(self) -> None:
        cont_a = "2:00:00 续帖A1\n2:05:00 续帖A2"
        cont_b = "3:00:00 续帖B1\n3:05:00 续帖B2"
        cont_c = "4:00:00 续帖C1\n4:05:00 续帖C2"

        def page_handler(params: dict) -> dict:
            pn = int(params["pn"])
            if pn == 1:
                replies = [_reply(1000, UPPER_MID, cont_a)] + [
                    _reply(1001 + i, 2000 + i, f"普通评论{i}") for i in range(19)
                ]
            elif pn == 2:
                replies = [_reply(2000, UPPER_MID, cont_b)] + [
                    _reply(2001 + i, 3000 + i, f"普通评论{i}") for i in range(19)
                ]
            elif pn == 3:
                # 最后一页不足 20 条：这一页里的 UP 续帖仍要读取，然后停止，不应请求第 4 页。
                replies = [_reply(3000, UPPER_MID, cont_c), _reply(3001, 4001, "闲聊")]
            else:
                raise AssertionError(f"不应请求第 {pn} 页")
            return _replies_payload(replies, pn=pn, size=20, count=60)

        client = _FakeAsyncClient({REPLY_REPLY_URL: page_handler})
        continuations, note = await _fetch_pinned_replies(client, AID, ROOT_RPID, UPPER_MID)

        self.assertEqual(note, "")
        self.assertEqual(continuations, [cont_a, cont_b, cont_c])
        self.assertEqual([params["pn"] for _, params in client.calls], [1, 2, 3])

    async def test_stops_on_empty_page_and_duplicate_rpids(self) -> None:
        cont_a = "2:00:00 续帖A1\n2:05:00 续帖A2"
        full_first_page = [_reply(1000, UPPER_MID, cont_a)] + [
            _reply(1001 + i, 2000 + i, f"普通评论{i}") for i in range(19)
        ]

        with self.subTest(case="empty page"):
            def empty_handler(params: dict) -> dict:
                pn = int(params["pn"])
                if pn == 1:
                    return _replies_payload(full_first_page, pn=1, size=20, count=40)
                if pn == 2:
                    return _replies_payload([], pn=2, size=20, count=40)
                raise AssertionError(f"空页后不应继续请求第 {pn} 页")

            client = _FakeAsyncClient({REPLY_REPLY_URL: empty_handler})
            continuations, note = await _fetch_pinned_replies(client, AID, ROOT_RPID, UPPER_MID)
            self.assertEqual(continuations, ["2:00:00 续帖A1\n2:05:00 续帖A2"])
            self.assertEqual(note, "")
            self.assertEqual([params["pn"] for _, params in client.calls], [1, 2])

        with self.subTest(case="duplicate rpids"):
            def repeated_handler(params: dict) -> dict:
                pn = int(params["pn"])
                if pn in (1, 2):
                    # 第 2 页整页 rpid 与第 1 页重复（分页未前进），必须立即停止。
                    return _replies_payload(full_first_page, pn=pn, size=20, count=60)
                raise AssertionError(f"重复 rpid 后不应继续请求第 {pn} 页")

            client = _FakeAsyncClient({REPLY_REPLY_URL: repeated_handler})
            continuations, note = await _fetch_pinned_replies(client, AID, ROOT_RPID, UPPER_MID)
            self.assertEqual(continuations, ["2:00:00 续帖A1\n2:05:00 续帖A2"])
            self.assertEqual(note, "")
            self.assertEqual([params["pn"] for _, params in client.calls], [1, 2])

    async def test_max_pages_bound_and_note(self) -> None:
        def handler(params: dict) -> dict:
            pn = int(params["pn"])
            replies = [
                _reply(pn * 100, UPPER_MID, f"{pn}:00:00 续帖{pn}A\n{pn}:05:00 续帖{pn}B"),
                _reply(pn * 100 + 1, 9000 + pn, f"普通评论{pn}"),
            ]
            return _replies_payload(replies, pn=pn, size=2, count=100)

        client = _FakeAsyncClient({REPLY_REPLY_URL: handler})
        continuations, note = await _fetch_pinned_replies(
            client, AID, ROOT_RPID, UPPER_MID, page_size=2, max_pages=3
        )
        self.assertEqual(len(continuations), 3)
        self.assertIn("超过 3 页", note)
        self.assertEqual([params["pn"] for _, params in client.calls], [1, 2, 3])

    async def test_reply_interface_errors_are_graceful_and_keep_partial_results(self) -> None:
        cont_a = "2:00:00 续帖A1\n2:05:00 续帖A2"
        full_first_page = [_reply(1000, UPPER_MID, cont_a)] + [
            _reply(1001 + i, 2000 + i, f"普通评论{i}") for i in range(19)
        ]

        def raising_handler(params: dict) -> dict:
            raise RuntimeError("network down")

        with self.subTest(case="first page raises"):
            client = _FakeAsyncClient({REPLY_REPLY_URL: raising_handler})
            continuations, note = await _fetch_pinned_replies(client, AID, ROOT_RPID, UPPER_MID)
            self.assertEqual(continuations, [])
            self.assertIn("获取置顶评论续帖失败", note)
            self.assertIn("network down", note)

        with self.subTest(case="second page raises after first page success"):
            def page2_raises(params: dict) -> dict:
                if int(params["pn"]) == 1:
                    return _replies_payload(full_first_page, pn=1, size=20, count=40)
                raise RuntimeError("page2 down")

            client = _FakeAsyncClient({REPLY_REPLY_URL: page2_raises})
            continuations, note = await _fetch_pinned_replies(client, AID, ROOT_RPID, UPPER_MID)
            self.assertEqual(continuations, ["2:00:00 续帖A1\n2:05:00 续帖A2"])
            self.assertIn("page2 down", note)
            self.assertEqual([params["pn"] for _, params in client.calls], [1, 2])

        with self.subTest(case="api code nonzero"):
            client = _FakeAsyncClient({
                REPLY_REPLY_URL: {"code": 12002, "message": "评论区已关闭", "data": None},
            })
            continuations, note = await _fetch_pinned_replies(client, AID, ROOT_RPID, UPPER_MID)
            self.assertEqual(continuations, [])
            self.assertIn("接口受限", note)
            self.assertIn("12002", note)

        with self.subTest(case="malformed payload does not escape"):
            client = _FakeAsyncClient({REPLY_REPLY_URL: {"code": 0, "data": {"replies": ["bad", 1]}}})
            continuations, note = await _fetch_pinned_replies(client, AID, ROOT_RPID, UPPER_MID)
            self.assertEqual(continuations, [])
            self.assertEqual(note, "")

    async def test_fetch_video_info_keeps_main_comment_and_hot_comments_when_replies_fail(self) -> None:
        def fail_reply(params: dict) -> dict:
            raise RuntimeError("reply service down")

        routes = {
            VIEW_URL: _view_payload(),
            REPLY_URL: _top_reply_payload(),
            REPLY_REPLY_URL: fail_reply,
        }
        client = _FakeAsyncClient(routes)
        with mock.patch.object(bilibili_module.httpx, "AsyncClient", lambda *args, **kwargs: client):
            info = await fetch_video_info(BVID)

        self.assertEqual(info["title"], "4小时R&B精选歌单")
        self.assertEqual(info["aid"], AID)
        self.assertEqual(info["pinned_comment"], _decode_comment_text(MAIN_RAW))
        self.assertEqual(len(info["pinned_comment"].splitlines()), 33)
        self.assertNotIn("&#39;", info["pinned_comment"])
        self.assertEqual(
            [c["message"] for c in info["hot_comments"]],
            ["来啦 'test' & more", "好听"],
        )
        self.assertIn("置顶评论续帖", info["comment_note"])
        self.assertIn("reply service down", info["comment_note"])
        parsed = parse_from_video(info)
        self.assertEqual(parsed["source"], "pinned_comment")
        self.assertEqual(len(parsed["songs"]), 33)

    def test_merge_pinned_comment_dedupes_overlapping_lines_in_order(self) -> None:
        merged = _merge_pinned_comment(
            "0:00 A\n0:10 B",
            [
                "0:10 B\n0:20 C",
                "0:20  C\n0:30 D",
                "0:00 A\n0:40 E",
            ],
        )
        self.assertEqual(merged, "0:00 A\n0:10 B\n0:20 C\n0:30 D\n0:40 E")


if __name__ == "__main__":
    unittest.main()
