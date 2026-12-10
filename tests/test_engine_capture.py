"""Offline unit tests for dom_capture.js loading and MuseEngine chat enhancements."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import Config
import engine as eng_mod


class _FakePage:
    def __init__(self, responses: list[str | dict]):
        self.responses = list(responses)
        self.js_calls: list[str] = []
        self.sent: list[tuple[str, dict]] = []

    def js(self, expr: str, **kwargs):
        self.js_calls.append(expr)
        if "window.location.href" in expr:
            return "https://muse.ai/thread/abc123"
        if self.responses:
            val = self.responses.pop(0)
            return json.dumps(val) if isinstance(val, dict) else val
        return json.dumps({"cnt": 1, "total": 1, "txt": "", "md": "", "msgId": "", "stop": False, "pageIssue": ""})

    def send(self, method: str, params: dict | None = None):
        self.sent.append((method, params or {}))
        return {}


class EngineCaptureTests(unittest.TestCase):
    def test_dom_capture_js_loaded_and_poll_chat_rich_parses_fields(self):
        self.assertIn("nodeToMd", eng_mod._DOM_CAPTURE_JS)
        self.assertIn("pageIssue", eng_mod._DOM_CAPTURE_JS)

        e = eng_mod.MuseEngine(Config())
        e.page = _FakePage([{"cnt": 2, "total": 2, "txt": "hi", "md": "```python\nprint(1)\n```", "msgId": "m_2", "stop": False, "pageIssue": ""}])
        rich = e._poll_chat_rich()
        self.assertEqual(rich["cnt"], 2)
        self.assertEqual(rich["txt"], "```python\nprint(1)\n```")
        self.assertEqual(rich["msg_id"], "m_2")
        self.assertFalse(rich["stop"])
        self.assertEqual(rich["page_issue"], "")

    def test_12s_stuck_page_detection_raises_early(self):
        e = eng_mod.MuseEngine(Config())
        stuck = {"cnt": 0, "total": 0, "txt": "", "md": "", "msgId": "", "stop": True, "pageIssue": "still_sending"}
        page = _FakePage([stuck, stuck, stuck, stuck])
        e.page = page

        t = [100.0]

        def fake_time():
            t[0] += 6.5
            return t[0]

        with patch.object(e, "ensure_page", return_value=page):
            with patch.object(e, "reset_thread"):
                with patch.object(e, "_send"):
                    with patch("engine.time.time", side_effect=fake_time):
                        with patch("engine.time.sleep"):
                            with self.assertRaises(eng_mod.MuseGenerationError) as ctx:
                                list(e.chat_stream({"hatch_sess": "x"}, "hello", timeout=180))
        self.assertIn("Still sending", str(ctx.exception))

    def test_reuse_thread_url_ignores_previous_msg_id_and_followup_works(self):
        e = eng_mod.MuseEngine(Config())
        page = _FakePage(
            [
                # baseline poll before send
                {"cnt": 1, "total": 1, "txt": "old reply", "md": "old reply", "msgId": "m_old", "stop": False, "pageIssue": ""},
                # first poll still shows old msgId
                {"cnt": 1, "total": 1, "txt": "old reply", "md": "old reply", "msgId": "m_old", "stop": True, "pageIssue": ""},
                # new assistant message arrives
                {"cnt": 2, "total": 2, "txt": "new ", "md": "new ", "msgId": "m_new", "stop": True, "pageIssue": ""},
                *[{"cnt": 2, "total": 2, "txt": "new reply", "md": "new reply", "msgId": "m_new", "stop": False, "pageIssue": ""}] * 65,
            ]
        )
        e.page = page

        with patch.object(e, "ensure_page", return_value=page):
            with patch.object(e, "reset_thread") as mock_reset:
                with patch.object(e, "_navigate_thread") as mock_nav:
                    with patch.object(e, "_send") as mock_send:
                        with patch("engine.time.sleep"):
                            chunks = list(
                                e.chat_stream(
                                    {"hatch_sess": "x"},
                                    "follow up",
                                    timeout=60,
                                    reuse_thread_url="https://muse.ai/thread/abc123",
                                )
                            )
        mock_reset.assert_not_called()
        mock_nav.assert_called_once_with("https://muse.ai/thread/abc123")
        mock_send.assert_called_once_with("follow up")
        self.assertEqual("".join(chunks), "new reply")
        self.assertEqual(e.current_thread_url(), "https://muse.ai/thread/abc123")

        # Followup stream sends directly on open page
        page.responses = [
            {"cnt": 2, "total": 2, "txt": "new reply", "md": "new reply", "msgId": "m_new", "stop": False, "pageIssue": ""},
            *[{"cnt": 3, "total": 3, "txt": "repaired", "md": "repaired", "msgId": "m_fix", "stop": False, "pageIssue": ""}] * 65,
        ]
        with patch.object(e, "_send") as mock_send2:
            with patch("engine.time.sleep"):
                fixed = "".join(e.chat_followup_stream("repair prompt", timeout=30))
        mock_send2.assert_called_once_with("repair prompt")
        self.assertEqual(fixed, "repaired")

    def test_reuse_thread_waits_for_hydration_and_rejects_stale_bubble_above_new_user(self):
        e = eng_mod.MuseEngine(Config())
        page = _FakePage(
            [
                # _navigate_thread hydration polls: 1st empty, then 2 stable hydrated polls
                {"cnt": 0, "total": 0, "userCnt": 0, "afterLastUser": False, "txt": "", "md": "", "msgId": "", "stop": False, "pageIssue": ""},
                {"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": "Đã mở YouTube rồi nhé.", "md": "Đã mở YouTube rồi nhé.", "msgId": "m_old", "stop": False, "pageIssue": ""},
                {"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": "Đã mở YouTube rồi nhé.", "md": "Đã mở YouTube rồi nhé.", "msgId": "m_old", "stop": False, "pageIssue": ""},
                {"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": "Đã mở YouTube rồi nhé.", "md": "Đã mở YouTube rồi nhé.", "msgId": "m_old", "stop": False, "pageIssue": ""},
                # baseline poll in chat_stream
                {"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": "Đã mở YouTube rồi nhé.", "md": "Đã mở YouTube rồi nhé.", "msgId": "m_old", "stop": False, "pageIssue": ""},
                # poll right after send: new user bubble not landed yet (userCnt still 1) -> must reject stale m_old
                {"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": "Đã mở YouTube rồi nhé.", "md": "Đã mở YouTube rồi nhé.", "msgId": "", "stop": True, "pageIssue": ""},
                # new user bubble landed (userCnt=2), but assistant bubble still sits above it (afterLastUser=False) -> must reject
                {"cnt": 1, "total": 1, "userCnt": 2, "afterLastUser": False, "txt": "Đã mở YouTube rồi nhé.", "md": "Đã mở YouTube rồi nhé.", "msgId": "", "stop": True, "pageIssue": ""},
                # fresh assistant reply arrives below new user bubble
                *[{"cnt": 2, "total": 2, "userCnt": 2, "afterLastUser": True, "txt": "Fresh answer", "md": "Fresh answer", "msgId": "m_new", "stop": False, "pageIssue": ""}] * 65,
            ]
        )
        # Override _FakePage.js so window.location.href does not short-circuit _navigate_thread
        orig_js = page.js

        def fake_js(expr: str, **kwargs):
            if "window.location.href" in expr:
                return "https://muse.ai/thread/other"
            if "document.readyState === 'complete'" in expr:
                return True
            return orig_js(expr, **kwargs)

        page.js = fake_js
        e.page = page

        with patch.object(e, "ensure_page", return_value=page):
            with patch.object(e, "_wait_ws_ready"):
                with patch.object(e, "_send"):
                    with patch("engine.time.sleep"):
                        chunks = list(
                            e.chat_stream(
                                {"hatch_sess": "x"},
                                "next question",
                                timeout=60,
                                reuse_thread_url="https://muse.ai/thread/abc123",
                            )
                        )
        self.assertEqual("".join(chunks), "Fresh answer")

    def test_stream_after_send_handles_markdown_reformat_without_duplication(self):
        e = eng_mod.MuseEngine(Config())
        page = _FakePage(
            [
                # baseline
                {"cnt": 0, "total": 0, "userCnt": 0, "afterLastUser": False, "txt": "", "md": "", "msgId": "", "stop": False, "pageIssue": ""},
                # streaming with active stop button: prefix reformatted mid-stream (`TO` -> `TOOLS.md`)
                {"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": "Files:\n- `TO`TAILHOLD", "md": "Files:\n- `TO`TAILHOLD", "msgId": "m1", "stop": True, "pageIssue": ""},
                *[{"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": "Files:\n- `TOOLS.md`\n- `app.py`", "md": "Files:\n- `TOOLS.md`\n- `app.py`", "msgId": "m1", "stop": False, "pageIssue": ""}] * 25,
            ]
        )
        e.page = page
        with patch.object(e, "ensure_page", return_value=page):
            with patch.object(e, "reset_thread"):
                with patch.object(e, "_send"):
                    with patch("engine.time.sleep"):
                        out = "".join(e.chat_stream({"hatch_sess": "x"}, "list files", timeout=60))
        self.assertEqual(out.count("Files:"), 1)
        self.assertIn("`app.py`", out)

    def test_navigate_thread_still_hydrates_when_url_already_matches(self):
        e = eng_mod.MuseEngine(Config())
        page = _FakePage(
            [
                {"cnt": 0, "total": 0, "userCnt": 0, "afterLastUser": False, "txt": "", "md": "", "msgId": "", "stop": False, "pageIssue": ""},
                {"cnt": 2, "total": 2, "userCnt": 2, "afterLastUser": True, "txt": "old reply", "md": "old reply", "msgId": "m_old", "stop": False, "pageIssue": ""},
                {"cnt": 2, "total": 2, "userCnt": 2, "afterLastUser": True, "txt": "old reply", "md": "old reply", "msgId": "m_old", "stop": False, "pageIssue": ""},
                {"cnt": 2, "total": 2, "userCnt": 2, "afterLastUser": True, "txt": "old reply", "md": "old reply", "msgId": "m_old", "stop": False, "pageIssue": ""},
            ]
        )
        e.page = page
        with patch("engine.time.sleep"):
            e._navigate_thread("https://muse.ai/thread/abc123")
        self.assertEqual(page.sent, [])
        self.assertEqual(len(page.responses), 0)

    def test_navigate_thread_empty_hydration_raises_thread_reuse_error(self):
        e = eng_mod.MuseEngine(Config())
        empty = {"cnt": 0, "total": 0, "userCnt": 0, "afterLastUser": False, "txt": "", "md": "", "msgId": "", "stop": False, "pageIssue": ""}
        page = _FakePage([empty, empty, empty])
        e.page = page
        t = [100.0]

        def fake_time():
            t[0] += 2.6
            return t[0]

        with patch("engine.time.time", side_effect=fake_time):
            with patch("engine.time.sleep"):
                with self.assertRaises(eng_mod.MuseThreadReuseError):
                    e._navigate_thread("https://muse.ai/thread/abc123")

    def test_virtualized_list_same_user_cnt_accepts_new_reply_via_user_sig_and_msg_id(self):
        e = eng_mod.MuseEngine(Config())
        page = _FakePage(
            [
                # baseline poll: user_cnt=5, userMsgId=u_5, userSig=old
                {"cnt": 5, "total": 5, "userCnt": 5, "userMsgId": "u_5", "userSig": "3:old:old", "afterLastUser": True, "txt": "old reply", "md": "old reply", "msgId": "m_5", "stop": False, "pageIssue": ""},
                # after send: virtualized list dropped top user bubble so userCnt is STILL 5,
                # but userMsgId changed to u_6 and msgId changed to m_6
                *[{"cnt": 5, "total": 5, "userCnt": 5, "userMsgId": "u_6", "userSig": "10:new prompt:new prompt", "afterLastUser": True, "txt": "virtualized reply", "md": "virtualized reply", "msgId": "m_6", "stop": False, "pageIssue": ""}] * 65,
            ]
        )
        e.page = page
        with patch.object(e, "ensure_page", return_value=page):
            with patch.object(e, "_navigate_thread"):
                with patch.object(e, "_send", return_value="clicked"):
                    with patch("engine.time.sleep"):
                        out = "".join(
                            e.chat_stream(
                                {"hatch_sess": "x"},
                                "new prompt",
                                timeout=60,
                                reuse_thread_url="https://muse.ai/thread/abc123",
                            )
                        )
        self.assertEqual(out, "virtualized reply")

    def test_stream_does_not_cutoff_early_on_brief_pause_or_unclosed_fence(self):
        e = eng_mod.MuseEngine(Config())
        partial = {"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": "Opening —", "md": "Opening —", "msgId": "m_1", "stop": False, "pageIssue": ""}
        rest = {"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": "Opening — done!", "md": "Opening — done!", "msgId": "m_1", "stop": False, "pageIssue": ""}
        page = _FakePage(
            [
                {"cnt": 0, "total": 0, "userCnt": 0, "afterLastUser": False, "txt": "", "md": "", "msgId": "", "stop": False, "pageIssue": ""},
                # 5 identical polls (< _STREAM_SETTLE_UNCLOSED_POLLS=35 and < _STREAM_SETTLE_POLLS=10) before the rest arrives
                partial,
                partial,
                partial,
                partial,
                partial,
                *[rest] * 25,
            ]
        )
        e.page = page
        with patch.object(e, "ensure_page", return_value=page):
            with patch.object(e, "reset_thread"):
                with patch.object(e, "_send", return_value="clicked"):
                    with patch("engine.time.sleep"):
                        out = "".join(e.chat_stream({"hatch_sess": "x"}, "hi", timeout=60))
        self.assertEqual(out, "Opening — done!")

    def test_stream_does_not_cutoff_mid_sentence_on_pause_without_stop_button(self):
        e = eng_mod.MuseEngine(Config())
        partial_txt = (
            "UI (tự làm, dễ)\n  + WireGuard.dll\n= 1 app VPN hoàn chỉnh\n\n"
            "Bạn không cần, và không nên, làm đường"
        )
        full_txt = partial_txt + " truyền / giao thức gì hết."
        partial = {"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": partial_txt, "md": partial_txt, "msgId": "m_1", "stop": False, "pageIssue": ""}
        rest = {"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": full_txt, "md": full_txt, "msgId": "m_1", "stop": False, "pageIssue": ""}
        page = _FakePage(
            [
                {"cnt": 0, "total": 0, "userCnt": 0, "afterLastUser": False, "txt": "", "md": "", "msgId": "", "stop": False, "pageIssue": ""},
                # 25 identical polls (~1.5s pause) mid-sentence before the rest arrives
                *[partial] * 25,
                *[rest] * 70,
            ]
        )
        e.page = page
        with patch.object(e, "ensure_page", return_value=page):
            with patch.object(e, "reset_thread"):
                with patch.object(e, "_send", return_value="clicked"):
                    with patch("engine.time.sleep"):
                        out = "".join(e.chat_stream({"hatch_sess": "x"}, "hi", timeout=60))
        self.assertEqual(out, full_txt)

    def test_stream_continues_after_early_markdown_reformat_in_prefix(self):
        e = eng_mod.MuseEngine(Config())
        part1 = (
            "```\nUI (tự làm, dễ)\n  + Service glue\n```\n"
            + ("Đoạn giải thích chi tiết rất dài. " * 6)
            + "Bạn không cần, và không nên, làm đường"
        )
        # Earlier code block gains language tag `text` -> shifts prefix before len(sent)//2
        part2 = (
            "```text\nUI (tự làm, dễ)\n  + Service glue\n```\n"
            + ("Đoạn giải thích chi tiết rất dài. " * 6)
            + "Bạn không cần, và không nên, làm đường truyền / giao thức gì hết."
        )
        page = _FakePage(
            [
                {"cnt": 0, "total": 0, "userCnt": 0, "afterLastUser": False, "txt": "", "md": "", "msgId": "", "stop": False, "pageIssue": ""},
                {"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": part1, "md": part1, "msgId": "m_1", "stop": True, "pageIssue": ""},
                *[{"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": part2, "md": part2, "msgId": "m_1", "stop": False, "pageIssue": ""}] * 70,
            ]
        )
        e.page = page
        with patch.object(e, "ensure_page", return_value=page):
            with patch.object(e, "reset_thread"):
                with patch.object(e, "_send", return_value="clicked"):
                    with patch("engine.time.sleep"):
                        out = "".join(e.chat_stream({"hatch_sess": "x"}, "hi", timeout=60))
        self.assertTrue(out.endswith("Bạn không cần, và không nên, làm đường truyền / giao thức gì hết."))
        self.assertEqual(out.count("UI (tự làm, dễ)"), 1)

    def test_stream_does_not_duplicate_suffix_when_earlier_text_expands_then_shrinks(self):
        e = eng_mod.MuseEngine(Config())
        tail_block = (
            "\n\nLàm P0 trước: nới HealthWorker + backoff + last-good endpoint\n"
            "Thiết kế P2+P3: AmneziaWG + server riêng\n"
            "Viết plan này thành file kế hoạch chi tiết nhé?"
        )
        prefix_1 = ("Nội dung phân tích ban đầu. " * 20) + "Thứ tự mình đề xuất: P0 ngay, rồi P1, rồi server riêng,"
        prefix_2 = prefix_1 + " bước tiếp theo bạn muốn đi hướng"  # +33 chars above tail
        prefix_3 = prefix_2 + " nào trước tiên?"  # +16 chars above tail
        prefix_4 = prefix_1 + " chọn bước tiếp theo:"  # shrinks slightly on final render
        page = _FakePage(
            [
                {"cnt": 0, "total": 0, "userCnt": 0, "afterLastUser": False, "txt": "", "md": "", "msgId": "", "stop": False, "pageIssue": ""},
                {"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": prefix_1 + tail_block, "md": prefix_1 + tail_block, "msgId": "m_1", "stop": True, "pageIssue": ""},
                {"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": prefix_2 + tail_block, "md": prefix_2 + tail_block, "msgId": "m_1", "stop": True, "pageIssue": ""},
                {"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": prefix_3 + tail_block, "md": prefix_3 + tail_block, "msgId": "m_1", "stop": True, "pageIssue": ""},
                *[{"cnt": 1, "total": 1, "userCnt": 1, "afterLastUser": True, "txt": prefix_4 + tail_block, "md": prefix_4 + tail_block, "msgId": "m_1", "stop": False, "pageIssue": ""}] * 25,
            ]
        )
        e.page = page
        with patch.object(e, "ensure_page", return_value=page):
            with patch.object(e, "reset_thread"):
                with patch.object(e, "_send", return_value="clicked"):
                    with patch("engine.time.sleep"):
                        out = "".join(e.chat_stream({"hatch_sess": "x"}, "plan", timeout=60))
        self.assertEqual(out.count("kế hoạch chi ti"), 1)
        self.assertTrue(out.endswith("Viết plan này thành file kế hoạch chi tiết nhé?"))

    def test_dom_capture_js_filters_suggestion_chips_and_ui_buttons(self):
        self.assertIn("isIgnoredUiNode", eng_mod._DOM_CAPTURE_JS)
        self.assertIn("follow[-_]?up", eng_mod._DOM_CAPTURE_JS)
        self.assertIn("tabindex", eng_mod._DOM_CAPTURE_JS)


if __name__ == "__main__":
    unittest.main()
