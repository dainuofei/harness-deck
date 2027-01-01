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
        for record in ("{", json.dumps(dict(current, cwd="/elsewhere")),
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
            with self.assertRaisesRegex(e.Problem, "会话已更换"):
                e.send("desk", "late stdin",target=e.destination(self.item))
            self.assertFalse(last.exists())
            now = e.read("desk")["rev"]
            self.assertNotEqual(now, before)
            with self.assertRaisesRegex(e.Problem, "画面已变"):
                e.send("desk","late stdin",expected=before)
            tm.assert_not_called()

    def test_first_input_cannot_cross_a_switch_after_attach(self):
        if e.WINDOWS:
            self.stack.enter_context(patch.object(e.win, "request"))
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

    def test_manual_enter_only_saves_a_boundary_until_the_native_turn_arrives(self):
        with e.manual_submit(self.item):
            pass
        entered=e.load("desk")
        stamp=int(entered["entered"]*1000)
        with patch.object(native,"lifecycle",return_value=("idle",stamp-2)):
            self.assertEqual(e.classify(entered,self.pane),("starting","submission"))
            self.assertEqual(e.refresh_session(entered,self.pane,under_lock=True),entered)
        with patch.object(native,"lifecycle",return_value=("busy",stamp+2)):
            observed=e.refresh_session(entered,self.pane,under_lock=True)
            self.assertEqual(observed["turn"],[None,stamp])
            self.assertNotIn("entered",observed)

    def test_opencode_follows_native_tabs_and_ignores_title_lag(self):
        folder=e.HOME/native.DB["opencode"]
        folder.parent.mkdir(parents=True)
        db=self.stack.enter_context(contextlib.closing(sqlite3.connect(folder)))
        db.execute("CREATE TABLE session_v2(id,directory,title,parent_id,time_archived)")
        current=dict(self.item,kind="opencode",native="",oc_reserved=self.old)
        pane=dict(self.pane,paste=True,visible=True,alternate=True,title="任意启动标题")
        def refresh():
            return e.refresh_session(e.load("desk"),pane.copy(),under_lock=True)
        e.save(current)
        self.assertIn("oc_home",refresh())
        db.execute("INSERT INTO session_v2 VALUES(?,?,?,NULL,NULL)",(self.old,current["cwd"],"first long title"))
        db.commit()
        first=refresh()
        self.assertEqual(first["native"],self.old)
        self.assertEqual(refresh(),first)  # OSC title has not been emitted yet
        pane["title"]="app | first long…"
        self.assertTrue(refresh()["oc_bound"])
        pane["title"]="任意启动标题"
        unbound=refresh()
        self.assertFalse(unbound["native"])
        self.assertNotEqual(e.destination(first),e.destination(unbound))
        pane["title"]="app | first long…"
        self.assertEqual(refresh()["native"],self.old)
        db.execute("INSERT INTO session_v2 VALUES(?,?,?,NULL,NULL)",(self.new,current["cwd"],"second"))
        db.commit()
        pane["title"]="app | second"
        self.assertEqual(refresh()["native"],self.new)

        db.execute("INSERT INTO session_v2 VALUES('duplicate',?,'second',NULL,NULL)",(current["cwd"],))
        db.commit()
        self.assertIsNone(native.opencode_identity(unbound,pane))
        db.execute("CREATE TABLE session_message(session_id,type,data,time_created)")
        db.execute("INSERT INTO session_v2 VALUES('child',?,'hidden','parent',NULL),('past',?,'old',NULL,1)",
                   (current['cwd'],current['cwd']))
        db.execute("""INSERT INTO session_message SELECT id,'user','{"text":"go"}',1010
                      FROM session_v2 WHERE id IN ('child','past',?)""",(self.new,))
        db.commit()
        probe=dict(unbound,probe=[e.revision("go"),1])
        self.assertEqual(list(native.prompt_events(probe)),[(self.new,1010)])

    def test_agy_binds_the_pane_process_only_and_validates_workspace(self):
        path=e.HOME/native.DB["agy"]
        path.parent.mkdir(parents=True)
        db=self.stack.enter_context(contextlib.closing(sqlite3.connect(path)))
        db.execute("CREATE TABLE conversation_summaries(conversation_id,workspace_uris,non_top_level)")
        db.execute("INSERT INTO conversation_summaries VALUES(?,?,0)",(self.new,json.dumps([e.HOME.as_uri()])))
        db.commit()
        current=dict(self.item,kind="agy",native="")
        directory=e.HOME/".gemini/antigravity-cli/presence"
        def lookup(*paths):
            output="p52\n"+"".join(f"n{path}\n" for path in paths)
            with patch.object(native.subprocess,"run") as run:
                run.return_value.returncode=0
                run.return_value.stdout=output.encode()
                ident=native.agy_presence(current,self.pane)
                self.assertIn("52",run.call_args.args[0])
                return ident
        lock=directory/(self.new+".lock")
        self.assertIsNone(lookup())
        self.assertEqual(lookup(directory),"")
        self.assertEqual(lookup(directory,lock),self.new)
        self.assertIsNone(lookup(directory,lock,directory/(self.old+".lock")))
        current["cwd"]="/elsewhere"
        self.assertIsNone(lookup(directory,lock))

    def test_commands_are_specific_to_the_client_and_exact_editor_text(self):
        for command in ("/new", "/clear", "/fork"):
            self.assertEqual(prompt.chat_command("codex", command), command)
            self.assertFalse(prompt.chat_command("codex", command+"\ndescription"))
            self.assertFalse(prompt.chat_command("agy", command))
        self.assertFalse(prompt.chat_command("opencode", "/clear"))
        self.assertFalse(prompt.chat_command("codex", "/ne"))
        item=dict(self.item,kind="opencode")
        e.record_submission(item,"/models",1.2)
        self.assertNotIn("turn",e.load("desk"))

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
