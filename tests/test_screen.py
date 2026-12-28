"""Arrow navigation and live redrawing, verified in disposable terminal sessions."""
import os
import shutil
import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if "engine" not in sys.modules:
    os.environ["HDECK_INSTANCE"] = "test-" + uuid.uuid4().hex[:12]
sys.path.insert(0, str(ROOT / "core"))
import engine as e
import tui
from pane import input_start
from screen import Browser, Input, NAMES, PALETTE, Paste, SGR, clip, paint, view_lines, width

class TestScreen(unittest.TestCase):
    def test_exit_keys_only_remove_recent_clean_manual_exits(self):
        for kind in NAMES:
            for keys in ([b'\x03'], [b'\x04'], [b'\033[99;5u'], [b'/quit\r'],
                         [b'/', b'ex', b'it', b'\r'], [Paste(b'/exit'), b'\r']):
                with self.subTest(kind=kind, keys=keys):
                    browser = Browser()
                    row = dict(kind=kind, id='desk', target='hd-a', state='ended', exit='0')
                    for key in keys:
                        browser.manual_key('hd-a', key)
                    with patch.object(e, 'listing', side_effect=[[row], []]), patch.object(e, 'remove') as remove:
                        browser.index()
                        remove.assert_called_once_with('desk', exited_target='hd-a')
                        self.assertTrue(browser.empty)

    def test_no_cleanup_for_drafts_interrupt_then_typing_or_expired_request(self):
        for keys in ([], [Paste(b'/quit\r')], [b'/quit'], [b'\x03', b'new text'], [b'hello\r']):
            browser = Browser()
            for key in keys:
                browser.manual_key('hd-a', key)
            self.assertFalse(browser.exiting)
        browser.manual_key('hd-a', b'\x03')
        browser.exiting['hd-a'] = time.monotonic() - 1
        row = dict(kind='agy', id='desk', target='hd-a', state='ended', exit='0', title='Desk', cwd='/tmp')
        with patch.object(e, 'listing', return_value=[row]), patch.object(e, 'remove') as remove:
            browser.index()
            remove.assert_not_called()
            self.assertFalse(browser.empty)

    def test_input(self):
        events = Input()
        self.assertEqual(list(events.feed(b"\033[")), [])
        self.assertEqual(list(events.feed(b"B\033[A\033[C\033[D")), ["down","up","right","left"])
        self.assertEqual(list(events.feed(b"\033[200~tdq\r\033[201~")), [])
        self.assertEqual(list(events.feed("中文".encode())), ["中", "文"])
        self.assertEqual(list(events.feed(b"\x1b")), [])
        self.assertEqual(list(events.feed(b"")), ["esc"])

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

    def test_focus_shortcut_and_modifiers(self):
        events = Input(lambda: True)
        self.assertEqual(list(events.feed(b"draft\034\033[92;5u\033[27;5;92~")),
                         [b"draft", "list", "list", "list"])
        self.assertEqual(list(events.feed(b"\033[1;2D\033[1;3D\033[1;5D")),
                         [b"\033[1;2D", b"\033[1;3D", b"\033[1;5D"])
        pasted, = events.feed(b"\033[200~\034\033[D\033[201~")
        self.assertIsInstance(pasted, Paste)
        self.assertEqual(pasted, b"\034\033[D")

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

    def test_only_agy_notice_footer_is_ignored(self):
        frame = " ┃ \033[90mesc to dismiss\033[39m   \n─────\n> \n─────\n? for shortcuts"
        self.assertTrue(input_start(frame, 2, 2, True, "agy"))
        self.assertFalse(input_start(frame, 2, 2, True, "codex"))
        for menu in ("Enter to select", "Trust this folder?"):
            self.assertFalse(input_start(menu + "\n" + frame, 2, 3, True, "agy"))
        self.assertFalse(input_start("> \n ┃ esc to dismiss", 2, 0, True, "agy"))

    def test_blank_border_rows_and_quoted_text_are_continuations(self):
        for border in ("┃", "│"):
            for blank in ("", "  ", "    "):
                self.assertFalse(input_start(border + blank + "\n" + border + "  乙", 3, 1, True))
        frame = "  ┃\n  ┃  prompt\n  ┃\n  ┃  Build · Model\n  ╹▀▀▀▀▀"
        self.assertTrue(input_start(frame, 5, 1, True))
        self.assertFalse(input_start("  ┃\n" + frame, 5, 2, True))
        for quote in (">", "›", "❯"):
            self.assertFalse(input_start("› first\n\n  " + quote + " 乙", 4, 2, True))
        self.assertTrue(input_start("› first\n─────\n  > second", 4, 2, True))

    def test_clip_never_splits_a_composed_character(self):
        self.assertEqual(clip("👩‍💻乙", 3), "👩‍💻…")
        self.assertEqual(clip("A❤️", 3), "A❤️")
        self.assertEqual(clip("A👍🏽", 2), "A…")

    def test_automatic_focus_rejects_replacement_before_accepting_pending_text(self):
        row = dict(id="desk", kind="claude", title="Same", cwd="/project", state="unknown", target="new")
        for entries in ([row], [], [dict(row, id="elsewhere")]):
            browser = Browser("desk")
            with self.subTest(rows=entries), patch("screen.terminal"), \
                 patch.object(e, "listing", return_value=entries), patch.object(browser, "focus") as focus, \
                 patch("screen.os.read") as read:
                with self.assertRaisesRegex(e.Problem, "会话已更换"):
                    browser.run("original")
                focus.assert_not_called()
                read.assert_not_called()

    def test_automatic_focus_allows_renaming_the_same_terminal(self):
        row = dict(id="desk", kind="claude", title="Updated", cwd="/project", state="unknown", target="original")
        browser = Browser("desk")
        with patch("screen.terminal") as terminal, patch.object(e, "listing", return_value=[row]), \
             patch.object(browser, "draw"), patch.object(browser, "focus") as focus, \
             patch("screen.select.select", return_value=([5], [], [])), patch("screen.os.read", return_value=b""):
            terminal.return_value.__enter__.return_value = 5
            self.assertEqual(browser.run("original"), ("quit", "desk"))
            focus.assert_called_once_with()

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

    def test_escape_only_goes_back(self):
        browser = Browser()
        for key in ("q", "esc", *Input().feed(b"\x04")):
            self.assertIsNone(browser.event("ctrl-c"))
            self.assertIsNone(browser.event(key))
            self.assertEqual(browser.quit_until, 0)
        browser.event("/")
        browser.event("q")
        self.assertEqual(browser.query, "q")
        self.assertIsNone(browser.event("esc"))
        self.assertIsNone(browser.query)
        self.assertIsNone(browser.event("esc"))

    def test_cancel_history_returns_to_kind_picker(self):
        with patch.object(tui, "choose_kind", side_effect=["codex", ""]) as kinds, \
             patch.object(tui, "recall", return_value=None) as records:
            self.assertIsNone(tui.perform("history", "a"))
            self.assertEqual(kinds.call_count, 2)
            records.assert_called_once_with("codex", os.getcwd())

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

    def test_title_can_change_while_typing_in_a_filtered_session(self):
        key = "claude-8cb962"
        item = dict(id=key, title="修复会话列表在窄窗口下的中文标题", kind="claude",
                    state="idle", cwd="/project", target="hd-a")
        browser = Browser(query="中文标题")
        with patch.object(e, "listing", return_value=[item]) as listing, patch.object(browser, "sample"):
            browser.index()
            lines = self.render(browser, 82, 24)
            self.assertIn("修复会话列表…", lines[3])
            self.assertIn("claude  idle", lines[4])
            self.assertIn(key, lines[1])
            browser.pane = Mock(item=item, cursor=None)
            listing.return_value = [dict(item, title="自动改名")]
            browser.index()
            self.assertIn("自动改名", self.render(browser, 82, 24)[3])
            browser.pane.close.assert_not_called()
            browser.blur()
            browser.index()
            self.assertEqual(browser.shown, [])
            browser.query = "8cb962"
            browser.filter()
            self.assertEqual(browser.selected, key)

    def test_only_visible_footer_controls_are_clickable(self):
        b = self.session_browser()
        with patch.object(e, "load", return_value=b.shown[0]), patch.object(e, "capture", return_value=""):
            for width in (46, 64, 65, 98):
                footer = self.render(b, width, 8)[-2].partition("\033")[0]
                for label, op in (("+ new", "new"), ("/", "find"), ("?", "actions")):
                    self.assertLess(footer.index(label), b.side)
                    self.assertEqual(b.mouse(0, footer.index(label)+1, 7, b"M"), op)
            b.event("/")
            self.render(b, 98, 8)
            self.assertIsNone(b.mouse(0, 6, 7, b"M"))
            b.event("esc")
            b.event("ctrl-c")
            self.render(b, 98, 8)
            self.assertIsNone(b.mouse(0, 6, 7, b"M"))
            self.render(b, 45, 8)
            self.assertIsNone(b.mouse(0, 6, 7, b"M"))
            self.assertIsNone(b.mouse(0, 40, 4, b"M"))
            self.assertIsNone(b.drag)
        with patch.object(tui, "picker", return_value="") as picker:
            tui.actions("")
            self.assertEqual([v.split("\t")[0] for v in picker.call_args.args[0]], ["new", "history"])

    def test_double_click_requires_same_destination(self):
        b = self.session_browser()
        with patch("screen.time.monotonic", return_value=10):
            for replacement in (dict(id="b", target="hd-b"), dict(target="hd-new"), dict(conversation="new")):
                self.assertIsNone(b.mouse(0, 5, 4, b"M"))
                b.shown[0].update(replacement)
                self.assertIsNone(b.mouse(0, 5, 4, b"M"))
                self.assertEqual(b.mouse(0, 5, 4, b"M"), "open")
                b.click = (0, -1)

    def test_only_shorten_home_at_path_boundary(self):
        with patch.object(e, "HOME", Path("/tmp/home")), patch("screen.RESOLVED_HOME", "/private/tmp/home"):
            self.assertEqual(tui.shortpath("/private/tmp/home/项目"), "~/项目")
            self.assertEqual(tui.shortpath("/tmp/home/项目"), "~/项目")
            self.assertEqual(tui.shortpath("/else/tmp/home/项目"), "/else/tmp/home/项目")
            self.assertEqual(tui.shortpath("/tmp/home2"), "/tmp/home2")

    def test_ended_preview_rechecks_history_on_list_refresh(self):
        b = self.session_browser()
        item = dict(b.shown[0], state="ended", native="record")
        with patch.object(e, "listing", return_value=[item]), patch.object(e, "load", return_value=item), \
             patch.object(e, "capture", return_value="unchanged"), \
             patch("native.missing_history", side_effect=[True, False, True]) as missing:
            for hint in ("Reopen", "Resume", "Reopen"):
                b.index()
                self.assertIn(hint, self.render(b)[1])
                b.sample()
            self.assertEqual(missing.call_count, 3)

    @patch("screen.subprocess.run")
    def test_drag_in_preview_freezes_rows_and_preserves_focus(self, run):
        browser = self.session_browser()
        events = Input()
        # Body begins at column 29. Split one mouse report between reads.
        for chunk in (b"\033[<0;35;4M\033[<32;3", b"6;5M"):
            for key in events.feed(chunk):
                self.assertIsNone(browser.event(key))
        browser.lines = ["new output"]
        self.assertIn("first 中文", self.render(browser)[3])
        self.assertIn("48;5;115m中文", browser.frame[3])
        run.assert_not_called()
        for key in events.feed(b"\033[<0;36;5m"):
            self.assertIsNone(browser.event(key))
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["/usr/bin/pbcopy"])
        self.assertEqual(run.call_args.kwargs["input"].decode(), "中文\n  second")
        result = self.render(browser)
        self.assertIn("Copied", result[1])
        self.assertIn("new output", result[3])
        self.assertIsNone(browser.pane)
        self.assertIsNone(browser.event((0, 29, 4, b"M")))
        self.assertEqual(browser.event((0, 29, 4, b"m")), "open")
        run.assert_called_once()

    @patch("screen.subprocess.run")
    def test_focused_drag_consumes_mouse_only_for_selection(self, run):
        browser = self.session_browser()
        pane = browser.pane = Mock(mouse=True, left=2, top=1, item=browser.shown[0])
        def send(data):
            for key in Input(lambda: True).feed(data):
                self.assertIsNone(browser.event(key))
        send(b"\033[<0;36;5M\033[<32;12;4M\033[<0;12;4m")
        pane.write.assert_not_called()
        self.assertEqual(run.call_args.kwargs["input"].decode(), "first 中文\n  second")
        send(b"\033[<0;29;4M\033[<0;29;4m")
        pane.write.assert_called_once_with(b"\033[<0;3;2M\033[<0;3;2m", click=(2, 1))
        send(b"\033[<64;30;5M")
        pane.write.assert_called_with(b"\033[<64;4;3M")
        send(b"draft")
        pane.write.assert_called_with(b"draft", raw=True)
        self.assertIs(browser.pane, pane)
        run.assert_called_once()

    @patch("screen.subprocess.run")
    def test_scrolled_selection_cancellation_and_copy_failure(self, run):
        browser = self.session_browser()
        browser.lines = [f"line {n}" for n in range(36)]
        browser.event((64, 29, 4, b"M"))
        self.assertIn("line 2", self.render(browser)[3])
        browser.event((0, 29, 4, b"M"))
        browser.event("esc")
        self.assertIsNone(browser.event((0, 35, 4, b"m")))
        browser.event((0, 50, 4, b"M"))
        browser.event((0, 60, 4, b"m"))
        run.assert_not_called()
        run.side_effect = OSError("no clipboard")
        browser.event((0, 29, 4, b"M"))
        browser.event((0, 34, 4, b"m"))
        self.assertEqual(run.call_args.kwargs["input"], b"line 2")
        self.assertIn("Copy failed", self.render(browser)[1])

    def test_welcome_and_new_share_the_same_compact_list(self):
        welcome, picker = Browser(), Browser(picker="new")
        with patch.object(e, "listing", return_value=[]) as listing, \
             patch("screen.os.getcwd", return_value="/very/long/parent/directory/研究项目"):
            welcome.index()
            picker.index()
            listing.assert_called_once_with(True, targets=True)
        for cols, rows in [(118, 34), (34, 8), (79, 19)]:
            lines = self.render(welcome, cols, rows)
            self.render(picker, cols, rows)
            self.assertEqual(sum(a != b for a, b in zip(welcome.frame, picker.frame)), 1)
            self.assertIn("…/研究项目", "\n".join(lines))
            first = next(j for j, row in enumerate(lines) if "Claude Code" in row)
            for j, (kind, name) in enumerate(NAMES.items()):
                self.assertIn(paint(name, PALETTE[kind], j == 0), welcome.frame[first + j])
            self.assertIn("→ start", lines[first])
            footer = next(j for j, row in enumerate(lines) if "h history" in row)
            self.assertIn(footer - first - len(NAMES), (0, 1))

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

    def test_home_end_variants_and_small_launcher(self):
        for pair in (b"\033[H\033[F", b"\033[1~\033[4~"):
            self.assertEqual(list(Input().feed(pair)), ["home", "end"])
            self.assertEqual(b"".join(Input(lambda: True).feed(pair)), pair)
        b = Browser(picker="new")
        b.index()
        self.render(b, 34, 8)
        b.event("end")
        self.assertIsNone(b.event("right"))
        self.assertIn("46 x 8", "".join(self.render(b, 34, 8)))
        self.render(b, 46, 8)
        self.assertEqual((b.selected,b.event("right")), ("+agy","open"))

    @patch("screen.subprocess.run")
    def test_drag_across_pages_preserves_output_and_never_writes_to_pane(self, run):
        b = self.session_browser()
        b.lines = ["line %02d" % i for i in range(60)]
        self.render(b)
        b.pane = Mock(mouse=True, item=b.shown[0])
        b.event((0,35,34,b"M"))
        for _ in range(5):
            b.event((64,29,4,b"M"))
        b.lines = ["new output"]
        b.pane.cursor = None
        b.pane.at_start = True
        self.assertIn("line 14", self.render(b)[3])
        b.event((0,29,4,b"m"))
        self.assertEqual(run.call_args.kwargs["input"].decode().splitlines(),
                         ["line %02d" % i for i in range(14,60)])
        self.assertEqual(b.scroll, 0)
        b.pane.write.assert_not_called()
        b.event((0,35,34,b"M"))
        b.event((64,29,4,b"M"))
        b.event(b"\033")
        b.event((0,29,4,b"m"))
        run.assert_called_once()
        b.pane.write.assert_not_called()

    def test_scroll_uses_real_tmux_history_and_tracks_live_bottom(self):
        e.init()
        target = "hd-" + uuid.uuid4().hex
        item = dict(id="backlog", target=target, kind="codex", title="log", native="", model="",
                    cwd=str(e.ROOT), created=time.time()-5)
        cmd = "import time; print(''.join(f'row-{n:03d}\\n' for n in range(180)),end='',flush=True); time.sleep(12)"
        e.tm("new-session","-d","-s",target,"-x","80","-y","12",sys.executable,"-c",cmd)
        e.save(item)
        self.addCleanup(e.remove,"backlog")
        self.assertEqual(e.wait(["backlog"],timeout=3,until="row-179")[0]["event"],"match")
        b = Browser("backlog")
        b.index()
        self.render(b, 118, 15)
        self.assertLessEqual(len(b.lines),12)
        b.event("pgup")
        shown = self.render(b, 118, 15)
        self.assertIn("row-159",shown[3])
        b.lines = ["later output"]
        self.assertEqual(shown[3], self.render(b,118,15)[3])
        for _ in range(20):
            b.event("pgup")
        self.assertIn("row-000",self.render(b,118,15)[3])
        for _ in range(20):
            b.event("pgdn")
        self.assertIn("later output",self.render(b,118,15)[3])

    def test_columns(self):
        self.assertEqual(clip("任务Alpha", 6), "任务A…")
        lines = view_lines("  a\n\n\033[31m一二三\033[0m\n──────────\n  b", 5)
        self.assertEqual([SGR.sub("", row) for row in lines], ["  a", "", "一二", "三", "─────", "  b"])
        for line in view_lines("\x1b]52;c;nope\x07\n\x1b[2J", 30):
            self.assertNotIn("\x1b", SGR.sub("", line))

    def test_live_selection(self):
        self.assertTrue(e.SUITE.startswith("test-"))
        e.init()
        outer = [e.TM[0], "-L", e.SUITE + "-view", "-f", "/dev/null"]
        def run(*args):
            return subprocess.check_output(outer + list(args), text=True)
        def key(*keys):
            run("send-keys", "-t", "ui", *keys)
        def check_grid(item, width, height, offset):
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                pane = e.getpane(item)
                pos = run("display-message","-p","-t","ui","#{cursor_x} #{cursor_y} #{cursor_flag}")
                if (pane["cols"], pane["rows"]) == (width, height) and \
                        pos.strip() == f'{pane["x"] + offset} {pane["y"] + 3} 1':
                    return
                time.sleep(.04)
            self.fail(f"Grid or cursor mismatch: {pane} vs {pos}")
        def wait(want, absent="not-present"):
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                screen = run("capture-pane", "-t", "ui", "-p")
                if want in screen and absent not in screen:
                    return screen
                time.sleep(.04)
            self.fail(f"{want!r} missing or {absent!r} still visible:\n{screen}")
        def session(k,title,text):
            target = "hd-" + uuid.uuid4().hex
            e.tm("new-session","-d","-s",target,"-x","142","-y","37",
                 sys.executable,"-u","-c",
                 "import sys,tty;tty.setraw(0);print('\\033[?2004h'+sys.argv[1]);exec('while True: print(sys.stdin.read(1),end=\"\")')", text)
            i = dict(kind="codex",cwd=str(e.ROOT),title=title,target=target,id=k,
                     model="",native="",created=time.time())
            e.save(i)
            e.label(i)
            return i
        try:
            run("new-session","-d","-s","ui","-x","118","-y","34","env","-u","TMUX","-u","TMUX_PANE",
                "TERM=xterm-256color",str(ROOT/"core/hdeck"))
            run("set-option","-g","status","off")
            run("set-option","-t","ui","remain-on-exit","on")
            wait("New session")
            key("n")
            wait("esc back", "h history")
            key("Down")
            wait("▎ Codex")
            key("Left")
            wait("h history", "esc back")
            key("Escape")
            key("q","C-d")
            key("C-c")
            wait("Ctrl+C again to exit")
            wait("h history","Ctrl+C again")
            a = session("a","任务 A","FIRST_PREVIEW")
            b = session("b","任务 B","SECOND_PREVIEW")
            wait("SECOND_PREVIEW","FIRST_PREVIEW")
            key("Down")
            wait("FIRST_PREVIEW","SECOND_PREVIEW")
            key("Up","Down","Up")
            wait("SECOND_PREVIEW","FIRST_PREVIEW")
            e.tm("send-keys","-t",b["target"],"-l","LIVE_UPDATE")
            wait("LIVE_UPDATE")
            for item in (a,b):
                p = e.getpane(item)
                self.assertEqual((p["cols"],p["rows"],p["attached"]), (142,37,0))
                self.assertNotIn("manual", e.load(item["id"]))
            run("resize-window","-t","ui","-x","82","-y","18")
            wait("任务 B")
            key("Right", "x")
            self.assertIn("Sessions",wait("LIVE_UPDATEx"))
            self.assertIn("任务 A",wait(r"Ctrl+\ List"))
            key("n","?","d")
            wait("LIVE_UPDATExn?d")
            check_grid(b, 59, 15, 21)
            self.assertNotIn("xn?d",e.capture(a))
            run("resize-window","-t","ui","-x","118","-y","34")
            wait(r"Ctrl+\ List")
            check_grid(b, 88, 31, 28)
            key("C-\\","Down")
            wait("FIRST_PREVIEW","SECOND_PREVIEW")
            key("Up")
            wait("LIVE_UPDATExn?d","FIRST_PREVIEW")
            wait("→ Input")
            key("-l", "\033[C-B\034\033[B\033[C-A\034")
            wait("-A",r"Ctrl+\ List")
            self.assertTrue(e.capture(a).endswith("-A"))
            self.assertTrue(e.capture(b).endswith("-B"))
            key("Up")
            wait("LIVE_UPDATExn?d-B")
            key("q","C-d","Escape")
            key("?")
            wait("Actions","Quit")
            key("Enter")
            wait("New session")
            key("Escape")
            wait("Actions")
            key("Escape")
            wait("Sessions")
            key("/","任务 A")
            wait("FIRST_PREVIEW","SECOND_PREVIEW")
            key("Right")
            wait(r"Ctrl+\ List","任务 B")
            key("C-\\")
            wait("→ Input")
            wait("/ 任务 A","任务 B")
            key("C-c")
            wait("Ctrl+C again","SECOND_PREVIEW")
            key("Escape")
            wait("任务 B","Ctrl+C again")
            key("d")
            wait("End 任务 A?")
            key("Escape")
            wait("Sessions")
            self.assertIn(a["target"], e.panes())
            key("e")
            wait("任务 A  →")
            key("q","Escape")
            wait("Sessions")
            self.assertEqual(e.load("a")["title"], "任务 A")
            key("e")
            wait("任务 A  →")
            key("quick","Enter")
            wait("quick")
            self.assertEqual(e.load("a")["title"], "quick")
            key("C-c")
            wait("Ctrl+C again")
            key("C-c")
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if run("display-message","-p","-t","ui","#{pane_dead}:#{pane_dead_status}").strip() == "1:0":
                    break
                time.sleep(.05)
            else:
                self.fail("Second Ctrl+C did not exit hd cleanly")
            for item in (a,b):
                self.assertFalse(e.getpane(item)["dead"])
        finally:
            subprocess.run(outer + ["kill-server"],capture_output=True)
            e.tm("kill-server",check=False)
            shutil.rmtree(e.ROOT,ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
