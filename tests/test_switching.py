"""One native terminal can hold more than one conversation."""
import contextlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

if "engine" not in sys.modules:
    os.environ["HDECK_INSTANCE"] = "test-" + uuid.uuid4().hex[:12]
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
import engine as e
import native
import prompt
import tui
from pane import Pane


class Switching(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        home = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        for module in (e, native):
            self.stack.enter_context(patch.object(module, "HOME", home))
        self.stack.enter_context(patch.object(e, "ROOT", home / "registry"))
        e.ROOT.mkdir()
        self.old, self.new = str(uuid.uuid4()), str(uuid.uuid4())
        self.item = dict(id="desk", target="one", title="Shared", created=1,
                         cwd=str(home), kind="claude", native=self.old, model="")
        self.pane = dict(pid=52, dead=False, activity=0, code="")
        e.save(self.item)

    def test_claude_requires_the_live_process_project_and_complete_record(self):
        file = e.HOME / ".claude/sessions/52.json"
        file.parent.mkdir(parents=True)
        current = dict(pid=52, cwd=str(e.HOME), sessionId=self.new)
        for record in ("{", "null", "[]", "{}", json.dumps(dict(current, cwd="/elsewhere")),
                       json.dumps(dict(current, pid=51)), json.dumps(dict(current, sessionId="bad"))):
            file.write_text(record)
            self.assertEqual(e.refresh_session(self.item, self.pane), self.item)
            self.assertEqual(e.load("desk")["native"], self.old)
        file.write_text(json.dumps(current))
        self.assertFalse(e.claude_session(self.item, dict(self.pane, dead=True)))
        self.assertFalse(e.claude_session(dict(self.item, created=file.stat().st_mtime+1), self.pane))
        with patch.object(e, "panes", return_value={"one": self.pane}):
            self.assertEqual(e.refresh_session(self.item, self.pane)["native"], self.new)
        self.assertEqual(e.load("desk")["native"], self.new)

    def test_same_welcome_after_clear_rejects_stale_input_and_clears_old_delta(self):
        before = e.screen_revision(self.item, "Welcome")
        last = e.workspace_dir() / "desk.last"
        last.write_text("old transcript")
        with patch.object(e, "panes", return_value={"one": self.pane}), \
             patch.object(e, "claude_session", return_value=self.new), \
             patch.object(e, "screen_pair", return_value=("Welcome", "Welcome")), \
             patch.object(e, "status", return_value="quiet"), patch.object(e, "tm") as tm:
            with self.assertRaisesRegex(e.Problem, "画面已变"):
                e.press("desk", ["Enter"], before)
            self.assertFalse(last.exists())
            now = e.read("desk")["rev"]
            self.assertNotEqual(now, before)
            with self.assertRaisesRegex(e.Problem, "会话已更换"):
                e.send("desk", "late stdin", target=e.destination(self.item))
            tm.assert_not_called()
            e.press("desk", ["Enter"], now)
            tm.assert_called_once()

    def test_displayed_conversation_is_private_and_checked_when_focusing(self):
        browser = tui.Browser("desk")
        browser.size, browser.body_width = (100, 24), 70
        with patch.object(e, "panes", return_value={"one": self.pane}), \
             patch.object(e, "capture", return_value="Welcome"), \
             patch.object(e, "status", return_value="quiet"), patch("screen.Pane") as attach:
            e.switch_conversation(e.load("desk"), self.new)
            browser.index()
            shown = browser.shown[0]
            self.assertEqual(e.destination(shown), e.destination(e.load("desk")))
            self.assertFalse({"target", "conversation"}.intersection(e.listing()[0]))
            # A switch back to the original native ID is another generation.
            e.switch_conversation(e.load("desk"), self.old)
            e.switch_conversation(e.load("desk"), self.new)
            with self.assertRaisesRegex(e.Problem, "会话已更换"):
                browser.focus()
            attach.assert_not_called()
            browser.index()
            browser.focus()
            attach.assert_called_once()
            browser.blur()

    def test_history_rechecks_the_live_conversation_before_reusing_a_session(self):
        with patch.object(e, "panes", return_value={"one": self.pane}), \
             patch.object(e, "claude_session", return_value=self.new):
            self.assertEqual(tui.matching_session("claude", self.item["cwd"], self.old), (None, None))
            active, ended = tui.matching_session("claude", self.item["cwd"], self.new)
            self.assertIsNone(ended)
            self.assertEqual(active["id"], "desk")
            self.assertEqual(active["native"], self.new)
            self.assertEqual(e.destination(active), e.destination(e.load("desk")))

    def test_first_input_cannot_cross_a_switch_after_attach(self):
        for kind in ("claude", "codex", "opencode"):
            with self.subTest(kind=kind), patch("pane.subprocess.Popen"), patch.object(e, "paste") as paste:
                item = dict(self.item, kind=kind)
                e.save(item)
                pane = Pane(item, 78, 30)
                e.switch_conversation(e.load("desk"), self.new)
                with self.assertRaisesRegex(e.Problem, "会话已更换"):
                    pane.write(b"old paste", raw=False)
                paste.assert_not_called()
                pane.close()

    def test_first_input_checks_claude_even_without_an_intermediate_list(self):
        with patch("pane.subprocess.Popen"), patch.object(e, "getpane", return_value=self.pane), \
             patch.object(e, "paste") as paste, patch.object(e, "claude_session", return_value=self.new):
            pane = Pane(self.item, 78, 30)
            with self.assertRaisesRegex(e.Problem, "会话已更换"):
                pane.write(b"\r")
            paste.assert_not_called()
            self.assertEqual(e.load("desk")["native"], self.new)
            pane.close()

    def test_pending_close_never_ends_the_next_conversation(self):
        def switch(*args):
            e.switch_conversation(e.load("desk"), self.new)
            return True
        with patch.object(e, "panes", return_value={"one": dict(self.pane, attached=0)}), \
             patch.object(tui, "confirm", side_effect=switch), patch.object(e, "tm") as tm:
            with self.assertRaisesRegex(e.Problem, "会话已更换"):
                tui.perform("close", "desk", displayed_target=e.destination(self.item))
            tm.assert_not_called()
            self.assertEqual(e.load("desk")["native"], self.new)
            with self.assertRaisesRegex(e.Problem, "会话已更换"):
                tui.perform("open", "desk", displayed_target=e.destination(self.item))

    def test_new_uses_fresh_registration_and_never_carries_the_old_probe(self):
        original = dict(self.item, kind="codex")
        current = dict(original, title="renamed", before="old", sent=4, probe=["xyz", 3],
                       probe_end=3.1, probe_peers=["two"])
        e.save(current)
        with patch.object(e, "tm", return_value="1 1\n──────\n› /new\n──────\n"):
            with self.assertRaises(e.Problem), e.manual_submit(original):
                raise e.Problem("send failed")
            self.assertEqual(e.load("desk"), current)
            with e.manual_submit(original):
                pass
        switched = e.load("desk")
        self.assertEqual((switched["native"], switched["title"]), ("", "renamed"))
        self.assertFalse(set(switched) & {"probe", "probe_end", "probe_peers", "sent", "before"})
        with patch.object(e, "tm", return_value="1 1\n──────\n› 新问题\n──────\n"), \
             e.manual_submit(original):
            pass
        self.assertEqual(e.load("desk")["probe"][0], e.revision("新问题"))
        self.assertNotIn("新问题", (e.workspace_dir() / "desk.json").read_text())
        e.save(dict(current, target="two"))
        with self.assertRaises(e.Problem), e.manual_submit(original):
            self.fail("must not send to a replacement")

    def test_only_editor_submissions_and_confirmed_selections_can_switch(self):
        self.assertFalse(prompt.submitted_line("codex", "› /new\n────\n› note\n────", 0, 1))
        self.assertFalse(prompt.submitted_line("codex", "────\n› /new\n  details\n────", 1, 1))
        self.assertEqual(prompt.submitted_line("opencode", "  ┃\n  ┃  /new\n  ┃", 1, 1), "/new")
        self.assertFalse(prompt.submitted_line("opencode", "  ┃\n  ┃ /new\n  ┃ more", 1, 1))
        self.assertTrue(prompt.codex_history_picker("Resume a previous session\nenter resume  esc exit"))
        self.assertFalse(prompt.codex_history_picker("T R A N S C R I P T\nq close"))
        tabs = "  \033[1;44m同名\033[22m   \033[0m  同名  +\n"
        self.assertFalse(prompt.opencode_tab(tabs, 5))
        self.assertFalse(prompt.opencode_tab(tabs, 8))
        self.assertEqual(prompt.opencode_tab(tabs, 9), "select")
        self.assertEqual(prompt.opencode_tab(tabs, 14), "select")
        self.assertEqual(prompt.opencode_tab(tabs, 17), "new")
        self.assertFalse(prompt.opencode_tab(tabs, 19))

    def test_menu_shortcuts_respect_the_highlight(self):
        cx = "\033[1;7m› /new  start a new chat\033[0m\n────\n› /ne\n────"
        self.assertEqual(prompt.submitted_line("codex", cx, 2, 1), "/new")
        self.assertFalse(prompt.submitted_line("codex", cx.replace("1;7m", "1m"), 2, 1))
        oc = "  ┃\033[44m /new   New session\033[0m\n  ┃\n  ┃  /ne\n  ┃"
        self.assertEqual(prompt.submitted_line("opencode", oc, 2, 1), "/new")
        self.assertFalse(prompt.submitted_line("opencode", oc.replace("   New", "   \033[33mNew"), 2, 1))

    def test_new_session_shortcut_needs_the_actual_welcome_in_the_same_pane(self):
        view = Pane.__new__(Pane)
        view.first_input = True
        view.item = dict(self.item, kind="opencode")
        view.appkeys = view.opencode_leader = False
        view.pending_paste = None
        view.position = None
        e.save(view.item)
        welcome = "  Old  + New session\n  ┃  Ask anything…"
        with patch.object(e, "paste"), patch.object(e, "capture") as capture:
            view.write(b"\x18")
            view.write(b"\x1b")
            view.write(b"n")
            view.write(b"\x18n", raw=False)
            capture.assert_not_called()
            capture.return_value = "  Old\n  ┃  Ask anything…"
            with patch("pane.time.monotonic", side_effect=[0., .1, .4, .5]):
                view.write(b"\x18n")
            self.assertEqual(e.load("desk"), view.item)
            capture.side_effect = ["  Old  + New session\n  ┃  Current draft", welcome]
            view.write(b"\x18")
            view.write(b"n")
            self.assertEqual(e.load("desk")["native"], "")
            self.assertNotEqual(e.destination(e.load("desk")), e.destination(view.item))
            other = dict(view.item, target="new")
            e.save(other)
            capture.side_effect = None
            capture.return_value = welcome
            view.write(b"\x18n")
            self.assertEqual(e.load("desk"), other)

    def test_commands_are_specific_to_the_client_and_exact_editor_text(self):
        for command in ("/new", "/clear", "/fork"):
            self.assertEqual(prompt.chat_command("codex", command), command)
            self.assertFalse(prompt.chat_command("codex", command+"\ndescription"))
            self.assertFalse(prompt.chat_command("agy", command))
        self.assertFalse(prompt.chat_command("opencode", "/clear"))
        self.assertFalse(prompt.chat_command("codex", "/ne"))

    def test_batch_observes_the_editor_after_keys_before_enter(self):
        item = dict(self.item, kind="codex")
        e.save(item)
        edited = False
        def dispatch(*args):
            nonlocal edited
            if args[0] == "send-keys":
                edited |= "C-u" in args
                return ""
            return "1 1\n────\n› "+("" if edited else "/new")+"\n────\n"
        with patch.object(e, "getpane", return_value=self.pane), \
             patch.object(e, "screen_pair", return_value=("/new", "/new")), \
             patch.object(e, "status", return_value="quiet"), \
             patch.object(e, "tm", side_effect=dispatch):
            e.press("desk", ["C-u", "Enter"])
        self.assertTrue(edited)
        self.assertEqual(e.load("desk"), item)

    def test_paste_then_enter_waits_for_the_editor_without_trusting_the_paste(self):
        view = Pane.__new__(Pane)
        view.first_input = True
        view.item = dict(self.item, kind="opencode")
        view.appkeys = view.opencode_leader = False
        view.pending_paste = view.position = None
        e.save(view.item)
        with patch.object(e, "paste") as paste, patch.object(e, "submission_view") as screen:
            view.write(b"/new", raw=False)
            self.assertEqual(e.load("desk"), view.item)
            self.assertEqual(view.pending_paste[0], e.revision("/new"))
            screen.side_effect = [("", "Ask anything…"), ("", "/new")]
            view.write(b"\r")
            self.assertEqual(screen.call_count, 2)
            self.assertIsNone(view.pending_paste)
            self.assertFalse(e.load("desk")["native"])
            self.assertEqual(paste.call_count, 2)
            e.save(view.item)
            screen.side_effect = None
            screen.return_value = ("", "other text")
            view.write(b"/new", raw=False)
            view.write(b"\x15")
            view.write(b"\r")
            record=e.load("desk")
            self.assertEqual(record.pop("turn")[0],e.revision("other text"))
            self.assertFalse(record.pop("busy_seen"))
            self.assertEqual(record,view.item)
            with patch("pane.time.monotonic", return_value=100):
                view.write(b"/new", raw=False)
            with patch("pane.time.monotonic", return_value=101):
                view.write(b"\r")
            record=e.load("desk")
            self.assertEqual(record.pop("turn")[0],e.revision("other text"))
            self.assertFalse(record.pop("busy_seen"))
            self.assertEqual(record,view.item)
            self.assertEqual(screen.call_count, 4)

    def test_opencode_picker_and_close_depend_on_the_active_row(self):
        menu = ("Sessions for project     esc\nSearch\n"
                "● Project\n  \033[1mProject\033[0m\ndelete ctrl+d  rename ctrl+r")
        self.assertTrue(prompt.opencode_history_picker(menu))
        self.assertFalse(prompt.opencode_history_picker(menu.replace("● Project", "● \033[1mProject\033[0m")))
        self.assertFalse(prompt.opencode_history_picker("● Project\n  Project"))
        dialog = ("    \033[1mSessions\033[0m for project     esc\n\n    Search\n\n    Today\n"
                  "  ● Project\n    Project\n\n    delete ctrl+d  rename ctrl+r")
        self.assertTrue(prompt.opencode_history_picker(dialog, (8, 6)))
        for click in ((8, 2), (8, 4), (8, 5), (8, 7), (1, 6), (8, 8)):
            self.assertFalse(prompt.opencode_history_picker(dialog, click))
        bar = "\033[44m A ✕ \033[45m\033[1m B\033[22m ✕ \033[0m +"
        self.assertFalse(prompt.opencode_tab(bar, 3))
        self.assertEqual(prompt.opencode_tab(bar, 8), "select")

    def test_fork_needs_a_unique_child_of_this_parent_at_the_submit_time(self):
        dbpath = e.HOME / native.DB["codex"]
        dbpath.parent.mkdir(parents=True)
        db = self.stack.enter_context(contextlib.closing(sqlite3.connect(dbpath)))
        db.execute("CREATE TABLE threads(id,cwd,created_at,agent_role,archived,rollout_path)")
        item = dict(self.item, kind="codex")
        e.record_submission(item, "/fork", 1.2)
        def add(uid, parent, timestamp):
            path = e.HOME / (uid+".jsonl")
            path.write_text(json.dumps(dict(type="session_meta",
                payload=dict(id=uid, forked_from_id=parent, timestamp=timestamp))))
            db.execute("INSERT INTO threads VALUES (?,?,1,NULL,0,?)", (uid, item["cwd"], str(path)))
            db.commit()
        add("other", self.new, "1970-01-01T00:00:01.350Z")
        add("earlier", self.old, "1970-01-01T00:00:01.100Z")
        self.assertEqual(native.codex_fork(item), "")
        add(self.new, self.old, "1970-01-01T00:00:01.250Z")
        self.assertEqual(native.codex_fork(item), self.new)
        add("another", self.old, "1970-01-01T00:00:01.310Z")
        self.assertEqual(native.codex_fork(item), "")

    def test_identical_titles_need_unique_question_and_matching_reply(self):
        dbpath = e.HOME / native.DB["codex"]
        dbpath.parent.mkdir(parents=True)
        db = self.stack.enter_context(contextlib.closing(sqlite3.connect(dbpath)))
        db.execute("CREATE TABLE threads(id,cwd,first_user_message,agent_role,archived,rollout_path)")
        item = dict(self.item, kind="codex", selecting=self.old, native="", conversation="next")
        e.save(item)
        rollout = e.HOME / "test.jsonl"
        rollout.write_text(json.dumps(dict(type="event_msg",
            payload=dict(type="task_complete", last_agent_message="Answer"))))
        def add(uid):
            db.execute("INSERT INTO threads VALUES (?,?,?,NULL,0,?)", (uid, item["cwd"], "Question", str(rollout)))
            db.commit()
        add(self.new)
        text = "  >_ OpenAI Codex\n› Question\n\n• Answer\n\n› Ask Codex to do anything"
        self.assertEqual(native.selected_history(item, text), self.new)
        self.assertFalse(native.selected_history(item, "T R A N S C R I P T\n"+text))
        self.assertFalse(native.selected_history(item, text.replace("Answer", "Other")))
        followup = text.replace("› Question", "› Actual first turn\n• Earlier\n› Question")
        self.assertFalse(native.selected_history(item, followup))
        self.assertFalse(native.selected_history(item, text.replace("› Question", "• Thread forked from A\n› Question")))
        add(self.old)
        self.assertFalse(native.selected_history(item, text))

    def test_clean_exit_must_not_restore_an_earlier_conversation(self):
        directory = native.project(self.item["cwd"])
        directory.mkdir(parents=True)
        for ident in (self.old, self.new):
            (directory/(ident+".jsonl")).write_text(json.dumps(
                dict(type="user", cwd=self.item["cwd"], sessionId=ident)))
        screen = f"Resume this session with:\nclaude --resume {self.new}\nPane is dead (status 0, test)"
        self.assertEqual(native.recovery(self.item, screen), (self.new, ""))
        self.assertEqual(native.recovery(self.item, screen.replace("status 0", "status 1")), (self.old, ""))
        dead = dict(self.pane, dead=True, code="0")
        with patch.object(native, "capture", return_value=screen) as capture, \
             patch.object(e, "panes", return_value={"one": dead}):
            self.assertEqual(e.refresh_session(self.item, dict(dead, code="1"))["native"], self.old)
            capture.assert_not_called()
            self.assertEqual(e.listing()[0]["native"], self.new)
            self.assertEqual(e.load("desk")["native"], self.new)
            self.assertEqual(e.listing(), e.listing())
            self.assertEqual(capture.call_count, 2)
        (directory/(self.new+".jsonl")).unlink()
        self.assertFalse(native.recovery(self.item, screen)[0])
