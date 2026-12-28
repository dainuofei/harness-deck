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

    def test_claude_filters_before_limit_and_excludes_other_projects(self):
        directory = native.project(self.cwd)
        directory.mkdir(parents=True)
        other = self.cwd.replace(" ", "_")
        self.assertEqual(directory, native.project(other))
        path = directory / "mine.jsonl"
        def user(cwd, content, **opts):
            return json.dumps(dict(type="user", cwd=cwd, message=dict(content=content), **opts)) + "\n"
        path.write_text(user(self.cwd, "meta", isMeta=True) +
                        user(self.cwd, [{"type": "text", "text": "周报"}]))
        (directory / "foreign.jsonl").write_text(user(other, "other"))
        os.utime(path, (1, 1))
        self.assertEqual(native.history("claude", self.cwd, 1), [dict(id="mine", title="周报", updated=1)])

    def item(self, kind, ident):
        return dict(kind=kind, native=ident, cwd=self.cwd, id="desk", title="original",
                    target="old", model="", state="ended")

    def check(self, kind, saved, missing):
        self.assertEqual([i["id"] for i in native.history(kind, self.cwd, 1)], saved[:1])
        self.assertEqual([i["id"] for i in native.history(kind, self.cwd)], saved)
        for ident in saved + missing:
            with self.subTest(kind=kind, ident=ident):
                i = self.item(kind, ident)
                self.assertEqual(native.missing_history(i), ident in missing)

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
