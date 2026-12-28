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

    def test_codex_undated_or_ambiguous_turns_stay_unlinked(self):
        db = self.index("codex", "CREATE TABLE threads(id,cwd,created_at,first_user_message,rollout_path)")
        file = native.HOME / "partial.jsonl"
        with db:
            db.execute("INSERT INTO threads VALUES(?,?,?,?,?)",
                       ("partial",self.item["cwd"],self.submitted,self.prompt,str(file)))
        file.write_text('{"type":"event_msg","payload":{"type":"task_started"}}\n')
        self.assertEqual(self.identify(), "")
        with patch.object(native, "prompt_events", return_value=[
                ("first",self.submitted*1000), ("second",self.submitted*1000+30)]):
            self.assertEqual(self.identify(), "")

    def test_codex_title_tracks_the_pane_before_and_after_publication(self):
        db=self.index("codex","CREATE TABLE threads(id,cwd,archived,agent_role)")
        del self.item["probe"],self.item["probe_end"]
        engine.save(self.item)
        first,other=str(uuid.uuid4()),str(uuid.uuid4())
        pane=dict(dead=False,paste=True,title=first[:29]+"... | Ready")
        def refresh():
            with patch.object(engine,"panes",return_value={"A":pane}):
                return engine.refresh_session(engine.load("desk"),pane)
        initial=refresh()
        self.assertFalse(initial["native"])
        self.assertEqual(engine.classify(initial,pane,"草稿"),("idle","native"))
        for uid in (other,first):
            db.execute("INSERT INTO threads VALUES(?,?,0,NULL)",(uid,self.item["cwd"]))
        db.commit()
        # No Enter or prompt fingerprint was observed. Thread publication must
        # preserve a waiter's rev, even if two windows share the same project.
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

    def test_opencode_ignores_older_followup_when_own_index_is_late(self):
        db = self.index("opencode", """CREATE TABLE session_v2(id,directory);
            CREATE TABLE session_message(session_id,type,data,time_created);""")
        for uid, delay, expected in (("previous", -2000, ""), ("mine", 60, "mine")):
            with db:
                db.execute("INSERT INTO session_v2 VALUES(?,?)", (uid,self.item["cwd"]))
                db.execute("INSERT INTO session_message VALUES(?,?,?,?)",
                           (uid,"user",json.dumps(dict(text=self.prompt)),self.submitted*1000+delay))
            self.assertEqual(self.identify(), expected)

    def test_agy_reopened_slot_does_not_resume_previous_conversation(self):
        self.item["kind"] = "agy"
        path = native.HOME / ".gemini/antigravity-cli/history.jsonl"
        path.parent.mkdir(parents=True)
        for uid, delay, expected in (("previous", -3750, ""), ("mine", 25, "mine")):
            with path.open("a") as f:
                f.write(json.dumps(dict(conversationId=uid, timestamp=self.submitted*1000+delay,
                                        display="/plan "+self.prompt, workspace=self.item["cwd"]))+"\n")
            self.assertEqual(self.identify(), expected)

    def test_unidentified_sibling_can_post_while_index_is_late(self):
        other = dict(self.item, id="other", target="B")
        del other["probe"]
        engine.save(other)
        with patch.object(native, "prompt_events", return_value=[("foreign",self.submitted*1000+125)]):
            self.assertEqual(self.identify(), "")
            self.item["probe_peers"] = ["B"]
            (engine.workspace_dir() / "other.json").unlink()
            self.assertEqual(self.identify(), "")

    def test_a_later_hd_followup_does_not_identify_a_manual_first_turn(self):
        # A follows up through hd. B types the same question by hand, then
        # submits a different follow-up through hd before either ID is known.
        other = dict(self.item, id="other", target="B",
                     probe=[engine.revision("补一句"), self.submitted+3])
        engine.save(other)
        self.item["probe_peers"] = ["B"]
        with patch.object(native, "prompt_events", return_value=[
                ("from_B", self.submitted*1000+326)]):
            self.assertEqual(self.identify(), "")
            # B's registration can disappear while a history read is pending.
            (engine.workspace_dir() / "other.json").unlink()
            self.assertEqual(self.identify(), "")

    def test_a_peer_with_a_probe_is_still_unlinked_until_its_id_is_known(self):
        other = dict(self.item, id="other", target="B",
                     probe=[engine.revision("另一项任务"), self.submitted-5])
        self.assertEqual(engine.unlinked_peers(self.item, [self.item, other]), {"B"})
        engine.save(other)
        with patch.object(native, "prompt_events", return_value=[
                ("possible", self.submitted*1000+326)]):
            self.assertEqual(self.identify(), "")
            engine.save(dict(other, native="different"))
            self.assertEqual(self.identify(), "possible")

    def test_query_after_two_independent_submissions_in_either_order(self):
        other = dict(self.item, id="other", target="B",
                     probe=[engine.revision("另一个问题"), self.submitted+3],
                     probe_end=self.submitted+3.005, probe_peers=["A"])
        self.item["probe_peers"] = ["B"]
        def events(row):
            return [(row["target"]+"-answer", row["probe"][1]*1000+25)]
        with patch.object(native, "prompt_events", side_effect=events):
            for first, second in ((self.item, other), (other, self.item)):
                engine.save(first)
                engine.save(second)
                for row in (first, second):
                    self.assertEqual(native.identify(row.copy())["native"], row["target"]+"-answer")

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

    def test_an_unused_welcome_screen_does_not_hide_the_other_reply(self):
        for kind,screen in (
            ("codex", ">_ OpenAI Codex\nTo get started, describe a task or try one of these commands:\n"
                      "› Ask Codex to do anything"),
            ("opencode", "   ▄\n  █▀▀█ █▀▀█\n  █  █\n  ▀▀▀▀\n   ┃  Ask anything…"),
            ("opencode", "  • Sample     + New session\n▄\n█▀▀█\n█  █\n▀▀▀▀\n┃  Ask anything…"),
        ):
            with self.subTest(kind=kind), patch.object(native, "prompt_events",
                                                       return_value=[("mine",self.submitted*1000+50)]):
                self.item.update(kind=kind, probe_peers=["B"])
                other = dict(self.item, id="other", target="B")
                del other["probe"]
                engine.save(other)
                self.screen.return_value = screen
                self.assertEqual(self.identify(), "mine")
                self.screen.return_value = "› 已提问\n"+screen
                self.assertEqual(self.identify(), "")
                self.screen.side_effect = engine.Problem("no longer available")
                self.assertEqual(self.identify(), "")
                self.screen.side_effect = None

    def test_recheck_old_automatic_link_but_never_change_explicit_resume(self):
        self.item["native"] = "earlier"
        del self.item["probe_end"]
        with patch.object(native, "prompt_events", return_value=[]):
            self.assertEqual(self.identify(), "earlier")
        with patch.object(native, "prompt_events", return_value=[("earlier",self.submitted*1000-2000)]):
            self.assertEqual(self.identify(), "")
            del self.item["probe"]
            self.assertEqual(self.identify(), "earlier")


if __name__ == "__main__":
    unittest.main()
