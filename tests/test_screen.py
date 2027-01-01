"""List navigation, native input routing and visible terminal cells."""
import os
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if "engine" not in sys.modules:
    os.environ["HDECK_INSTANCE"] = "test-" + uuid.uuid4().hex[:12]
sys.path.insert(0, str(ROOT / "core"))
import engine as e
from pane import input_start
from screen import Browser, Input, Paste, clip
from preview import SGR, live_lines, reverse_cursor, select_lines, view_lines, width



class TestScreen(unittest.TestCase):
    def test_input_switches_mid_read(self):
        focused = False
        events = Input(lambda: focused)
        stream = events.feed(b"\033[Cndq\x03\r\033[A\033[1;2D\033[Dd")
        self.assertEqual(next(stream), "right")
        focused = True
        self.assertEqual(next(stream), b"ndq\x03\r")
        self.assertEqual(next(stream), b"\033[A")
        self.assertEqual(next(stream), b"\033[1;2D")
        self.assertEqual(next(stream), "left")
        focused = False
        self.assertEqual(list(stream), ["d"])
        focused = True
        self.assertEqual(list(events.feed(b"\033[")), [])
        self.assertEqual(list(events.feed(b"D\033O")), ["left"])
        self.assertEqual(list(events.feed(b"D\033[20")), ["left"])
        self.assertEqual(list(events.feed(b"0~\033[D\n\x03\033[20")), [])
        data, = events.feed(b"1~")
        self.assertIsInstance(data, Paste)
        self.assertEqual(data, b"\033[D\n\x03")

    def test_prompt_boundaries(self):
        for prefix in ("› ", "❯ ", "> ", "  ┃  ", "           ┃  "):
            with self.subTest(prefix=prefix):
                self.assertTrue(input_start(prefix + "\n", len(prefix), 0, True))
                self.assertTrue(input_start(prefix + "草稿", len(prefix), 0, True))
                self.assertFalse(input_start(prefix + " a", len(prefix)+1, 0, True))
                self.assertFalse(input_start(prefix + "草稿", len(prefix)+2, 0, True))
        self.assertFalse(input_start("› first\n  second", 2, 1, True))
        self.assertFalse(input_start("› first\nsecond", 0, 1, True))
        self.assertFalse(input_start("┃  first\n┃  second", 3, 1, True))
        self.assertFalse(input_start("› choice\nEsc to cancel", 2, 0, True))
        self.assertFalse(input_start("Trust this folder?\n❯ Yes", 2, 1, True))
        self.assertFalse(input_start("unrecognized", 3, 0, True))
        self.assertFalse(input_start("› draft", 2, 0, False))
        self.assertTrue(input_start("❯ \033[7m中\033[27m文", 0, 0, False))
        self.assertFalse(input_start("❯ 中\033[7m文\033[27m", 0, 0, False))
        self.assertFalse(input_start("❯ \033[7mselected\033[27m", 0, 0, False))

    def test_ctrl_c_requires_two_consecutive_presses(self):
        browser = Browser()
        events = Input()
        def press(data):
            return [browser.event(key) for key in events.feed(data)]
        with patch("screen.time.monotonic") as clock:
            clock.return_value = 10
            self.assertEqual(press(b"\x03"), [None])
            clock.return_value = 12.1
            self.assertEqual(press(b"\x1b[99;5u"), [None])
            self.assertEqual(press(b"x\x03"), [None, None])
            clock.return_value = 13
            self.assertEqual(press(b"\x1b[27;5;99~"), ["quit"])
        # Start a new browser after quitting. The fake clock and the real
        # monotonic clock may have different origins on macOS.
        browser = Browser()
        self.assertEqual(press(b"\x1b[200~\x03\x03\x1b[201~"), [])
        self.assertEqual(press(b"\x03\x03"), [None, "quit"])

    def render(self, browser, cols=118, rows=34):
        with patch("screen.os.get_terminal_size", return_value=(cols, rows)), patch("screen.sys.stdout"):
            browser.draw()
        lines = [SGR.sub("", row) for row in browser.frame]
        self.assertEqual(len(lines), rows)
        self.assertTrue(all(sum(map(width, line)) <= cols for line in lines))
        return lines

    def session_browser(self):
        browser = Browser()
        item = dict(id="a", title="Sidebar", kind="codex", state="unknown", cwd="/tmp", target="hd-a")
        with patch.object(e, "listing", return_value=[item]):
            browser.index()
        with patch.object(e, "load", return_value=item), \
             patch.object(e, "capture", return_value="first 中文\n  second line"):
            self.render(browser)
        browser.next_frame = float("inf")
        return browser

    @patch("screen.subprocess.run")
    def test_focused_drag_consumes_mouse_only_for_selection(self, run):
        browser = self.session_browser()
        pane = browser.pane = Mock(mouse=True, left=2, top=1, item=browser.shown[0])
        def send(data):
            for key in Input(lambda: True).feed(data):
                self.assertIsNone(browser.event(key))
        send(b"\033[<0;36;5M\033[<32;12;4M\033[<0;12;4m")
        pane.write.assert_not_called()
        self.assertEqual(run.call_args.kwargs["input"].decode("utf-16le" if e.WINDOWS else "utf-8"), "first 中文\n  second")
        send(b"\033[<0;29;4M\033[<0;29;4m")
        pane.write.assert_called_once_with(b"\033[<0;3;2M\033[<0;3;2m", click=(2, 1))
        send(b"\033[<64;30;5M")
        pane.write.assert_called_with(b"\033[<64;4;3M")
        send(b"draft")
        pane.write.assert_called_with(b"draft", raw=True)
        self.assertIs(browser.pane, pane)
        run.assert_called_once()

    def test_launcher_clicks_and_filter(self):
        browser = Browser()
        with patch.object(e, "listing", return_value=[]):
            browser.index()
        def click(text):
            y, row = next((j, line) for j, line in enumerate(lines) if text in line)
            return browser.event((0, row.index(text) + 1, y + 1, b"M"))
        lines = self.render(browser)
        self.assertIsNone(click("Codex"))
        self.assertEqual(browser.selected, "+codex")
        lines = self.render(browser, 46, 9)
        self.assertEqual(click("→ start"), "open")
        self.assertEqual(click("h history"), "history")
        self.assertEqual(click("? more"), "actions")
        browser.event("/")
        browser.event("雪")
        lines = self.render(browser)
        self.assertIn("No matches", "\n".join(lines))
        self.assertNotIn("│", "".join(lines))
        self.assertIsNone(browser.event("right"))
        browser.event("esc")
        self.assertIn("h history", "\n".join(self.render(browser)))

    def test_columns(self):
        self.assertEqual(clip("任务Alpha", 6), "任务A…")
        lines = view_lines("  a\n\n\033[31m一二三\033[0m\n──────────\n  b", 5)
        self.assertEqual([SGR.sub("", row) for row in lines], ["  a", "", "一二", "三", "─────", "  b"])
        for line in view_lines("\x1b]52;c;nope\x07\n\x1b[2J", 30):
            self.assertNotIn("\x1b", SGR.sub("", line))


def plain(lines):
    return [SGR.sub('', line) for line in lines]


class PreviewTest(unittest.TestCase):
    def test_emoji_cell_boundaries_match_copy_crop_wrap_and_cursor(self):
        for glyph in ("👩‍💻", "🇨🇳"):
            with self.subTest(glyph=glyph):
                text = "中" + glyph + "ZQ"
                lines = view_lines(text, 6)
                self.assertEqual(plain(lines), [text])
                self.assertEqual(select_lines(lines, 6, (0, 5), (0, 4))[1], "ZQ")
                self.assertEqual(select_lines(lines, 6, (0, 3), (0, 3))[1], glyph)
                self.assertEqual(plain(live_lines(text, 2, 1, left=4)), ["ZQ"])
                wrapped = view_lines(text, 3)
                self.assertEqual(plain(wrapped), ["中", glyph+"Z", "Q"])
                self.assertEqual(select_lines(wrapped, 3, (2, 0), (0, 0))[1], text)
                self.assertEqual(reverse_cursor(glyph + "\033[7mZ\033[0m"), (2, 0))
                self.assertEqual(reverse_cursor("中\033[7m" + glyph + "\033[0m"), (2, 0))

    def test_copy_rejoins_only_preview_wraps(self):
        lines = view_lines('abc def中文\nnext', 4)
        self.assertEqual(plain(lines), ['abc ', 'def', '中文', 'next'])
        self.assertEqual(select_lines(lines, 4, (0, 1), (3, 1))[1], 'bc def中文\nne')
        self.assertEqual(select_lines(lines[1:], 4, (0, 1), (1, 1))[1], 'ef中')
        padded = view_lines('\033[48;5;80m abcdefg中文\n  ', 4)
        self.assertEqual(select_lines(padded, 4, (0, 0), (2, 3))[1], 'abcdefg中文')
