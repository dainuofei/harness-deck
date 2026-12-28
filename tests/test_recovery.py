"""Recovery decisions against disposable, offline native history stores."""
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
import deck
import engine as e
import native
import tui


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.cwd = str(self.home / "project 中文")
        Path(self.cwd).mkdir()
        home = patch.object(native, "HOME", self.home)
        home.start()
        self.addCleanup(home.stop)

    def store(self, kind, schema):
        path = self.home / native.DB[kind]
        path.parent.mkdir(parents=True)
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.executescript(schema)
        return db

    def test_claude_filters_before_limit_and_reads_renames_after_first_turn(self):
        directory = native.project(self.cwd)
        directory.mkdir(parents=True)
        other = self.cwd.replace(" ", "_")
        self.assertEqual(directory, native.project(other))
        path = directory / "mine.jsonl"
        def user(cwd, content, **opts):
            return json.dumps(dict(type="user", cwd=cwd, message=dict(content=content), **opts)) + "\n"
        path.write_text(user(self.cwd, "meta", isMeta=True) +
                        user(self.cwd, [{"type": "text", "text": "周报"}]))
        for n in range(5):
            (directory / f"foreign{n}.jsonl").write_text(user(other, "other") if n else "")
        os.utime(path, (1, 1))
        self.assertEqual(native.history("claude", self.cwd, 1), [dict(id="mine", title="周报", updated=1)])
        with path.open("a") as f:
            f.write('{"type":"custom-title","customTitle":"旧名"}\n')
            f.write('{"type":"assistant"}\n' * 150)
            f.write('{"type":"custom-title","customTitle":"新名"}\n{"type":')
        self.assertEqual(native.history("claude", self.cwd, 1)[0]["title"], "新名")

    def item(self, kind, ident):
        return dict(kind=kind, native=ident, cwd=self.cwd, id="desk", title="original",
                    target="old", model="", state="ended")

    def test_automatic_claude_title_tracks_saved_conversation_without_saving_prompts(self):
        item = dict(self.item("claude", "mine"), title="desk", created=1)
        directory = native.project(self.cwd)
        directory.mkdir(parents=True)
        log = directory / "mine.jsonl"
        def append(**row):
            with log.open("a") as f:
                f.write(json.dumps(row)+"\n")
        def user(text, **opts):
            append(type="user", cwd=self.cwd, message=dict(content=text), **opts)
        with patch.object(e, "ROOT", self.home), patch.object(e, "panes", return_value={}):
            e.save(item)  # Legacy, ID-only registration.
            self.assertEqual(e.listing()[0]["title"], "desk")
            user("meta", isMeta=True)
            user("<command-name>/model</command-name>")
            user("private", isSidechain=True)
            user([dict(type="tool_result", content="internal")])
            self.assertEqual(e.listing()[0]["title"], "desk")
            user("你好呀")
            user("下一句")
            self.assertEqual(e.listing()[0]["title"], "你好呀")
            with patch.object(Path, "open", side_effect=AssertionError("reread unchanged log")):
                self.assertEqual(native.display_title(item), "你好呀")
            append(type="ai-title", aiTitle="修复\n会话标题\x07")
            self.assertEqual(e.listing()[0]["title"], "修复 会话标题")
            append(type="custom-title", customTitle="原生改名")
            append(type="ai-title", aiTitle="后来的自动标题")
            self.assertEqual(e.listing()[0]["title"], "原生改名")
            self.assertEqual(e.load("desk"), item)
            e.switch_conversation(item, "new")
            self.assertEqual(e.listing()[0]["title"], "desk")
            log = directory / "new.jsonl"
            user("新对话")
            self.assertEqual(e.listing()[0]["title"], "新对话")
            with patch.object(tui, "picker", return_value="desk"):
                tui.perform("rename", "desk")
            self.assertEqual(e.listing()[0]["title"], "desk")

    def test_title_refresh_reads_appends_and_rechecks_rewritten_logs(self):
        path = self.home / "log.jsonl"
        def prompt(text):
            return json.dumps(dict(type="user", cwd=self.cwd, message=dict(content=text)))+"\n"
        path.write_text(prompt("first") + '{"type":"ai-title","aiTitle":"inco')
        self.assertEqual(native.claude_title(path, self.cwd), "first")
        with path.open("a") as f:
            f.write('ming"}\n')
        with patch.object(native.json, "loads", wraps=json.loads) as loads:
            self.assertEqual(native.claude_title(path, self.cwd), "incoming")
            self.assertEqual(loads.call_count, 1)
        path.write_text(prompt("replacement") * 10)
        self.assertEqual(native.claude_title(path, self.cwd), "replacement")
        path.write_text(prompt("shorter"))
        self.assertEqual(native.claude_title(path, self.cwd), "shorter")

    def test_manual_title_survives_reopen_even_when_it_equals_the_id(self):
        with patch.object(e, "ROOT", self.home), patch.object(e, "tm"), \
             patch.object(e, "panes", return_value={}), \
             patch.object(native, "saved_record", return_value=("other", "原生标题", 1)):
            named = e.create("codex", "fixed", self.cwd, title="fixed")
            automatic = e.create("codex", "auto", self.cwd)
            self.assertEqual(native.display_title(tui.reopen(named, "other")), "fixed")
            self.assertEqual(native.display_title(tui.reopen(automatic, "other")), "原生标题")

    def test_first_enter_titles_only_after_an_exact_native_match(self):
        for kind, editor in [("codex", "────\n› 首条提交\n────"),
                             ("opencode", "  ┃\n  ┃  首条提交\n  ┃"),
                             ("agy", "intro\n> 首条提交\n? for shortcuts")]:
            with self.subTest(kind=kind), patch.object(e, "ROOT", self.home), \
                 patch.object(e, "tm", return_value="1 1\n"+editor), patch.object(e, "panes", return_value={}), \
                 patch.object(native, "prompt_events") as events, patch.object(native, "saved_record") as saved:
                item = dict(self.item(kind, ""), title="desk", created=1)
                e.save(item)
                with e.manual_submit(item):
                    pass
                fingerprint, submitted = e.load("desk")["probe"]
                self.assertEqual(fingerprint, e.revision("首条提交"))
                self.assertNotIn("首条提交", (e.workspace_dir() / "desk.json").read_text())
                browser = tui.Browser()
                events.return_value = [("mine", submitted*1000+5), ("ambiguous", submitted*1000+6)]
                browser.index()
                self.assertEqual(browser.shown[0]["title"], "desk")
                saved.assert_not_called()
                events.return_value = [("mine", submitted*1000+5)]
                saved.return_value = ("mine", "原生标题", 2)
                browser.index()
                self.assertEqual(browser.shown[0]["title"], "原生标题")
                saved.assert_called_once_with(kind, self.cwd, "mine")
                saved.side_effect = sqlite3.OperationalError("locked")
                self.assertEqual(e.listing()[0]["title"], "desk")

    def check(self, kind, saved, missing):
        self.assertEqual([i["id"] for i in native.history(kind, self.cwd, 1)], saved[:1])
        self.assertEqual([i["id"] for i in native.history(kind, self.cwd)], saved)
        for ident in saved + missing:
            with self.subTest(kind=kind, ident=ident):
                i = self.item(kind, ident)
                self.assertEqual(native.missing_history(i), ident in missing)
                with patch.object(e, "load", return_value=i), patch.object(e, "items", return_value=[i]), \
                     patch.object(e, "panes", return_value={}), \
                     patch.object(tui, "picker", return_value="new"), patch.object(tui, "confirm", return_value=True), \
                     patch.object(e, "create", return_value=i) as create:
                    self.assertEqual(tui.perform("open", "desk"), i)
                    create.assert_called_once_with(kind, key="desk", cwd=self.cwd, title="original",
                                                   resume=ident if ident in saved else "", model="", replace_target="old")
                args = deck.parser().parse_args(["new", kind, "--cwd", self.cwd, "--resume", ident])
                with patch.object(deck, "listing", return_value=[i]), patch.object(deck, "create", return_value=i) as create:
                    if ident in missing:
                        self.assertRaisesRegex(e.Problem, "记录已不可用", deck.execute, args)
                        create.assert_not_called()
                    else:
                        self.assertEqual(deck.execute(args)["id"], "desk")

    def test_codex_name_only_compressed_and_missing_rollout(self):
        db = self.store("codex", """CREATE TABLE threads(id, name, title, updated_at, rollout_path,
                        cwd, archived, agent_role, has_user_event, first_user_message)""")
        for ts, ident in enumerate(["old", "named", "archived", "other", "gone", "empty"]):
            path = self.home / (ident + ".jsonl")
            if ident != "gone":
                dest = Path(str(path) + ".zst") if ident == "old" else path
                dest.write_bytes(b"" if ident == "empty" else b"data")
            db.execute("INSERT INTO threads VALUES(?,?,?,?,?,?,?,NULL,0,?)",
                       (ident, "renamed" if ident == "named" else "", "chat", ts, str(path),
                        "/elsewhere" if ident == "other" else self.cwd, ident == "archived",
                        "" if ident == "named" else "hello"))
        db.commit()
        self.check("codex", ["named", "old"], ["archived", "other", "gone", "empty", "missing"])
        for ident, title in [("named", "renamed"), ("old", "chat"), ("other", "desk")]:
            self.assertEqual(native.display_title(dict(self.item("codex", ident), title="desk")), title)
        with db:
            db.execute("UPDATE threads SET title='' WHERE id='old'")
        self.assertEqual(native.display_title(dict(self.item("codex", "old"), title="desk")), "hello")

    def test_opencode_empty_archived_and_child_sessions(self):
        db = self.store("opencode", """CREATE TABLE session_v2(id, title, time_updated, directory,
                        parent_id, time_archived); CREATE TABLE session_message(session_id,type);""")
        for ident in ("valid", "child", "archived", "empty", "other"):
            db.execute("INSERT INTO session_v2 VALUES(?,?,1000,?,?,?)",
                       (ident, ident, "/elsewhere" if ident == "other" else self.cwd,
                        "parent" if ident == "child" else None, 42 if ident == "archived" else None))
            db.execute("INSERT INTO session_message VALUES(?,?)", (ident, "idle" if ident == "empty" else "user"))
        db.commit()
        self.check("opencode", ["valid"], ["child", "archived", "empty", "other", "missing"])

    def test_manual_exit_hint_requires_clean_exit_and_exact_project_record(self):
        banner = "\nPane is dead (status 0, test)"
        ident = str(uuid.uuid4())
        codex = self.store("codex", """CREATE TABLE threads(id, name, title, updated_at, rollout_path,
                           cwd, archived, agent_role, has_user_event, first_user_message)""")
        path = self.home / "rollout.jsonl"
        path.write_text("test")
        codex.execute("INSERT INTO threads VALUES(?, 'test', '', 1, ?, ?, 0, NULL, 0, '')",
                      (ident, str(path), self.cwd))
        codex.commit()
        opencode = self.store("opencode", """CREATE TABLE session_v2(id, title, time_updated, directory,
                              parent_id, time_archived); CREATE TABLE session_message(session_id,type);""")
        opencode.execute("INSERT INTO session_v2 VALUES('ses_test','',1000,?,NULL,NULL)", (self.cwd,))
        opencode.execute("INSERT INTO session_message VALUES('ses_test','shell')")
        opencode.commit()
        current = "To continue this session, run:\n  codex resume " + ident
        for kind, uid, hint in [("codex", ident, "To reconnect, run:\n  codex resume " + ident),
                                ("codex", ident, current),
                                ("codex", ident, current + "\nOr run codex resume --all and select HD offline test."),
                                ("opencode", "ses_test", "  Continue  opencode -s ses_test")]:
            item = self.item(kind, "")
            screen = "text\n" + hint + "\n" + banner
            self.assertEqual(native.recovery(item, screen), (uid, ""))
            self.assertFalse(native.recovery(dict(item, cwd="/other"), screen)[0])
            for invalid in (hint, hint + " extra" + banner, hint + "\nmore output" + banner,
                            screen.replace("status 0", "status 1"), screen.replace(uid, "ses_unknown")):
                self.assertFalse(native.recovery(item, invalid)[0])
            self.assertFalse(item["native"])
            with patch.object(e, "load", return_value=item), patch.object(e, "panes", return_value={"old": {"dead": True}}), \
                 patch.object(e, "capture", return_value=screen), patch.object(tui, "confirm", return_value=False) as confirm, \
                 patch.object(tui, "reopen") as reopen:
                self.assertIsNone(tui.perform("open", "desk"))
                confirm.assert_called_once_with("Resume original · " + uid + "?", "Resume")
                reopen.assert_not_called()
            other = dict(item, native=uid, id="live", target="second")
            with patch.object(e, "load", return_value=item), patch.object(e, "items", return_value=[item, other]), \
                 patch.object(e, "panes", return_value={"old": {"dead": True}, "second": {"dead": False}}), \
                 patch.object(e, "capture", return_value=screen), patch.object(tui, "confirm", return_value=True), \
                 patch.object(tui, "reopen") as reopen:
                self.assertEqual(tui.perform("open", "desk"), other)
                reopen.assert_not_called()

    def test_agy_workspace_uri_step_count_and_conversation_file(self):
        db = self.store("agy", """CREATE TABLE conversation_summaries(conversation_id, title,
                        workspace_uris, last_modified_time, app_data_dir, non_top_level, step_count)""")
        folder = self.home / ".gemini/antigravity-cli/conversations"
        folder.mkdir()
        for ident in ("valid", "child", "other", "empty", "gone"):
            uri = Path(self.cwd).as_uri() + ("/other" if ident == "other" else "/")
            db.execute("INSERT INTO conversation_summaries VALUES(?,?,?,?,?,?,?)",
                       (ident, ident, json.dumps([uri]), "2026-12-06 09:01:03.85716+00:00",
                        "antigravity-cli", ident == "child", int(ident != "empty")))
            if ident != "gone":
                (folder / (ident + ".db")).write_bytes(b"data")
        db.commit()
        self.check("agy", ["valid"], ["empty", "child", "other", "gone", "missing"])

    def test_unlinked_session_never_guesses_latest_and_can_reuse_slot(self):
        for kind in native.DB:
            item = self.item(kind, "")
            rows = [dict(id=x, title=x, updated=100) for x in ("latest", "chosen")]
            with self.subTest(kind=kind), patch.object(e, "load", return_value=item), \
                 patch.object(e, "panes", return_value={}), patch.object(e, "items", return_value=[item]), \
                 patch.object(native, "history", return_value=rows) as history, \
                 patch.object(tui, "picker", side_effect=["", "new", "history", "chosen"]), \
                 patch.object(tui, "reopen", return_value=item) as reopen:
                self.assertIsNone(tui.perform("open", "desk"))
                reopen.assert_not_called()
                self.assertEqual(tui.perform("open", "desk"), item)
                reopen.assert_called_once_with(item, "")
                history.assert_not_called()
                self.assertEqual(tui.perform("open", "desk"), item)
                history.assert_called_once_with(kind, self.cwd, 80)
                reopen.assert_called_with(item, "chosen")


if __name__ == "__main__":
    unittest.main()
