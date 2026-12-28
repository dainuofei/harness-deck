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

    def test_manual_enter_only_saves_a_boundary_until_the_native_turn_arrives(self):
        for kind in e.KINDS:
            current=dict(self.item,kind=kind,title="renamed",relay={"token":"previous"})
            e.save(current)
            with patch.object(e,"tm",side_effect=AssertionError):
                with self.assertRaises(e.Problem), e.manual_submit(current):
                    raise e.Problem("send failed")
                self.assertEqual(e.load("desk"),current)
                with e.manual_submit(current): pass
            entered=e.load("desk")
            stamp=int(entered["entered"]*1000)
            self.assertEqual(entered,dict(current,entered=entered["entered"]))
            with patch.object(native,"lifecycle",return_value=("idle",stamp-2)):
                self.assertEqual(e.classify(entered,self.pane),("starting","submission"))
                self.assertEqual(e.refresh_session(entered,self.pane,under_lock=True),entered)
            with patch.object(native,"lifecycle",return_value=("busy",stamp+2)):
                observed=e.refresh_session(entered,self.pane,under_lock=True)
                self.assertEqual(observed["turn"],[None,stamp+2])
                self.assertNotIn("relay",observed)
                self.assertEqual(e.classify(observed,self.pane),("busy","native"))
            e.save(dict(current,target="two"))
            with self.assertRaises(e.Problem),e.manual_submit(current):
                self.fail("must not send to a replacement")

    def test_new_windows_use_private_ids_not_run_state_text(self):
        with patch.object(e,"tm") as tm,patch.object(e,"codex_window_style",return_value="default"):
            a=e.create("opencode","first")
            b=e.create("opencode","second")
            e.create("opencode","third",resume="ses_existing")
            e.create("codex","fourth")
        launches=[c.args for c in tm.call_args_list if c.args[0]=="new-session"]
        self.assertNotEqual(a["oc_reserved"],b["oc_reserved"])
        for cmd,uid in zip(launches,[a["oc_reserved"],b["oc_reserved"],"ses_existing"]):
            self.assertEqual(cmd[cmd.index("--session")+1],uid)
        self.assertIn('tui.terminal_title=["thread-id"]',launches[-1])

    def test_opencode_new_tab_never_reports_previous_idle_during_publication(self):
        path=e.HOME/native.DB["opencode"]
        path.parent.mkdir(parents=True)
        db=self.stack.enter_context(contextlib.closing(sqlite3.connect(path)))
        db.execute("CREATE TABLE session_v2(id,directory,title,parent_id,time_archived)")
        db.execute("CREATE TABLE session_message(session_id,type,time_created)")
        db.execute("INSERT INTO session_v2 VALUES(?,?,NULL,NULL,NULL)",(self.new,self.item["cwd"]))
        db.execute("INSERT INTO session_message VALUES(?,'user',1100)",(self.new,))
        db.commit()
        item=dict(self.item,kind="opencode",native="",entered=1.)
        pane=dict(self.pane,paste=True,visible=True,alternate=True,title="any")
        e.refresh_session(item,pane,under_lock=True)
        self.assertFalse(item["native"])
        with patch.object(e.time,"time",return_value=3.):
            self.assertEqual(e.classify(item,pane),("busy","submission"))
        self.assertEqual(e.classify(item,pane),("unknown","none"))
        self.assertFalse(e.input_candidate(item,pane,"unknown"))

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
        second=refresh()
        self.assertFalse(second["native"])
        self.assertNotEqual(e.destination(first),e.destination(second))
        pane["title"]="app | first long…"
        self.assertEqual(refresh()["native"],self.old)
        db.execute("INSERT INTO session_v2 VALUES(?,?,?,NULL,NULL)",(self.new,current["cwd"],"second"))
        db.commit()
        pane["title"]="app | second"
        self.assertEqual(refresh()["native"],self.new)

    def test_opencode_rejects_ambiguous_or_foreign_titles(self):
        path=e.HOME/native.DB["opencode"]
        path.parent.mkdir(parents=True)
        db=self.stack.enter_context(contextlib.closing(sqlite3.connect(path)))
        db.execute("CREATE TABLE session_v2(id,directory,title,parent_id,time_archived)")
        current=dict(self.item,kind="opencode",native="")
        pane=dict(self.pane,title="abc | title…")
        for j,folder in enumerate(("/elsewhere",current["cwd"],current["cwd"])):
            db.execute("INSERT INTO session_v2 VALUES(?,?,?,NULL,NULL)",(str(j),folder,"title"+str(j)))
            db.commit()
            self.assertEqual(native.opencode_identity(current,pane),"1" if j==1 else None)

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

    def test_empty_enter_or_paste_never_rewrites_the_current_conversation(self):
        item=dict(self.item,kind="codex")
        e.save(item)
        with patch.object(e,"getpane",return_value=self.pane), \
             patch.object(e,"screen_pair",return_value=("/new","/new")), \
             patch.object(e,"tm",return_value="") as tm:
            e.press("desk",["C-u","Enter"])
            self.assertTrue(all(x.args[0]=="send-keys" for x in tm.call_args_list))
        record=e.load("desk")
        self.assertGreater(record.pop("entered"),0)
        self.assertEqual(record,dict(item,screen_input=1))

    def test_paste_then_enter_never_reads_the_rendered_editor(self):
        for kind in e.KINDS:
            item=dict(self.item,kind=kind)
            e.save(item)
            with patch("pane.subprocess.Popen"),patch.object(e,"paste") as paste, \
                 patch.object(e,"tm",side_effect=AssertionError),patch.object(e,"getpane",return_value=self.pane):
                view=Pane(item,78,30)
                view.write(b"/new\nnot a command",raw=False)
                self.assertEqual(e.load("desk"),dict(item,screen_input=1,human_input=1))
                view.write(b"\r")
                self.assertEqual(paste.call_count,2)
                self.assertIn("entered",e.load("desk"))
                self.assertEqual(e.load("desk")["native"],self.old)
                view.close()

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
