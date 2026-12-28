"""Native attribution must survive delayed writes and repeated prompts."""
import contextlib
from datetime import datetime, timezone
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
import engine
import native


class Linking(unittest.TestCase):
    submitted = 1767000000
    prompt = "继续"

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(patch.object(native, "HOME", home))
        stack.enter_context(patch.object(engine, "ROOT", home / "registration"))
        self.screen = stack.enter_context(patch.object(native, "capture", return_value=""))
        engine.ROOT.mkdir()
        self.item = dict(id="desk", kind="codex", native="", cwd=str(home), target="A",
                         created=self.submitted-60, probe_end=self.submitted+.005,
                         probe=[engine.revision(self.prompt), self.submitted])

    def index(self, kind, schema):
        self.item["kind"] = kind
        file = native.HOME / native.DB[kind]
        file.parent.mkdir(parents=True)
        db = sqlite3.connect(file)
        self.addCleanup(db.close)
        db.executescript(schema)
        return db

    def identify(self):
        engine.save(self.item)
        result = native.identify(self.item.copy())
        self.assertEqual(result, engine.load("desk"))
        return result["native"]

    def test_codex_first_turn_not_thread_creation_or_latest_question(self):
        db = self.index("codex", "CREATE TABLE threads(id,cwd,created_at,first_user_message,rollout_path)")
        def add(uid, *times):
            transcript = native.HOME / (uid+".jsonl")
            with transcript.open("w") as f:
                for offset in times:
                    stamp = datetime.fromtimestamp(self.submitted+offset, timezone.utc)
                    f.write(json.dumps(dict(type="event_msg", timestamp=stamp.isoformat(),
                                            payload=dict(type="task_started")))+"\n")
            with db:
                db.execute("INSERT INTO threads VALUES(?,?,?,?,?)",
                           (uid,self.item["cwd"],self.submitted-30,self.prompt,str(transcript)))
        add("other", -8, 0)
        self.assertEqual(self.identify(), "")
        add("mine", .018)
        self.assertEqual(self.identify(), "mine")

    def test_codex_title_tracks_the_pane_before_and_after_publication(self):
        db=self.index("codex","CREATE TABLE threads(id,cwd,archived,agent_role)")
        del self.item["probe"],self.item["probe_end"]
        engine.save(self.item)
        first,other=str(uuid.uuid4()),str(uuid.uuid4())
        pane=dict(dead=False,paste=True,visible=True,alternate=True,title=first[:29]+"... | Ready")
        def refresh():
            with patch.object(engine,"panes",return_value={"A":pane}):
                return engine.refresh_session(engine.load("desk"),pane)
        initial=refresh()
        self.assertFalse(initial["native"])
        self.assertEqual(engine.classify(initial,pane),("idle","native"))
        for uid in (other,first):
            db.execute("INSERT INTO threads VALUES(?,?,0,NULL)",(uid,self.item["cwd"]))
        db.commit()
        # No Enter or prompt fingerprint was observed. Thread publication must
        # preserve a waiter's destination, even if two windows share the same project.
        linked=refresh()
        self.assertEqual(linked["native"],first)
        self.assertEqual(engine.destination(linked),engine.destination(initial))
        engine.record_submission(linked,"same question",self.submitted)
        pane["title"]=other+" | Working ⠸"
        switched=refresh()
        self.assertEqual(switched["native"],other)
        self.assertNotIn("turn",switched)
        self.assertNotEqual(engine.destination(switched),engine.destination(linked))
        engine.switch_conversation(switched)
        self.assertFalse(refresh()["native"])  # old title still visible after /new
        pane["title"]=first[:29]+"... | Ready"
        self.assertEqual(refresh()["native"],first)

    def test_codex_title_rejects_a_collision_and_a_different_project(self):
        db=self.index("codex","CREATE TABLE threads(id,cwd,archived,agent_role)")
        uid=str(uuid.uuid4())
        prefix=uid[:29]
        db.execute("INSERT INTO threads VALUES(?,?,0,NULL)",(uid,"/another"))
        db.commit()
        self.assertFalse(native.codex_identity(self.item,prefix))
        other=prefix+("0"*7 if not uid.endswith("0"*7) else "1"*7)
        db.execute("INSERT INTO threads VALUES(?,?,0,NULL)",(other,self.item["cwd"]))
        db.commit()
        self.assertFalse(native.codex_identity(self.item,prefix))
        self.assertEqual(native.codex_identity(self.item,other),other)

    def test_each_pending_peer_needs_its_own_distinct_candidate(self):
        for key in ("B", "C"):
            engine.save(dict(self.item, id=key, target=key,
                             probe=[engine.revision(key), self.submitted]))
        stamp = self.submitted*1000+60
        for events in ([], [("a", stamp)], [("b", stamp)], [("c", stamp), ("d", stamp)],
                       [("c", stamp+2000)]):
            with self.subTest(events=events), patch.object(native, "prompt_events",
                    side_effect=lambda row: {"A":[("a", stamp)], "B":[("b", stamp)],
                                             "C":events}[row["target"]]):
                self.assertEqual(self.identify(), "")
        with patch.object(native, "prompt_events", side_effect=lambda row: [
                (row["target"].lower(), stamp)]):
            self.assertEqual(self.identify(), "a")

    def test_shared_worker_directory_does_not_allow_reading_another_projects_pane(self):
        self.item["workspace"] = engine.WORKSPACE
        other = dict(self.item, target="B", workspace=str(native.HOME / "other"))
        del other["probe"]
        with patch.object(engine, "WORKSPACE", other["workspace"]):
            engine.save(other)
        for delay in (1, 50):
            with patch.object(native, "prompt_events", return_value=[("ambiguous", self.submitted*1000+delay)]):
                self.assertEqual(self.identify(), "")
                self.screen.assert_not_called()
        self.assertEqual(engine.items(), [self.item])
        other["probe"] = [engine.revision("另一个问题"), self.submitted]
        with patch.object(engine, "WORKSPACE", other["workspace"]):
            engine.save(other)
        with patch.object(native, "prompt_events", side_effect=lambda row: [
                (row["target"]+"-answer", self.submitted*1000+50)]):
            self.assertEqual(self.identify(), "A-answer")
            self.screen.assert_not_called()

if __name__ == "__main__":
    unittest.main()
