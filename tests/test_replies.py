"""Current-turn evidence, including delayed writes and older client formats."""
import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

if "engine" not in sys.modules:
    os.environ["HDECK_INSTANCE"]="test-"+uuid.uuid4().hex[:12]
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"core"))
import engine as e
import native
from prompt import has_draft, submitted_line


class ReplyContracts(unittest.TestCase):
    def setUp(self):
        stack=contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home=Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(patch.object(native,"HOME",self.home))
        stack.enter_context(patch.object(e,"ROOT",self.home))
        self.item=dict(id="desk",target="original",kind="codex",native="uid",cwd=str(self.home),created=1)
        self.log=self.home/"demo.jsonl"
        self.db=stack.enter_context(contextlib.closing(sqlite3.connect(":memory:")))
        stack.enter_context(patch.object(native,"database",lambda _:contextlib.nullcontext(self.db)))
        self.db.execute("CREATE TABLE threads(id,title,cwd,updated_at,archived,agent_role,has_user_event,first_user_message,rollout_path)")
        self.db.execute("INSERT INTO threads VALUES(?,?,?,1,0,NULL,1,'first',?)",
                        ("uid","Old title",str(self.home),str(self.log)))

    def append(self,t,kind,**data):
        stamp=datetime.fromtimestamp(t,timezone.utc).isoformat()
        row=dict(type="event_msg",timestamp=stamp,payload=dict(type=kind,**data))
        with self.log.open("a") as f: f.write(json.dumps(row)+"\n")

    def report(self,screen="Screen",state="quiet",limit=0,previous=False):
        return native.report(self.item,None,screen,state,limit,previous)

    def test_latest_input_invalidates_old_answer_even_with_same_words(self):
        for kind in ("task_started","user_message"):
            self.log.unlink(missing_ok=True)
            self.item.pop("turn",None)
            self.append(1,"user_message",message="继续")
            self.append(2,"task_complete",last_agent_message="Old")
            self.assertTrue(self.report()["final"])
            e.record_submission(self.item,"继续",3)
            for already_written in (False,True):
                if already_written: self.append(3,kind,message="继续")
                out=self.report("Old")
                self.assertEqual((out["phase"],out["text"],out["final"]),("pending","",False))
                self.assertEqual(self.report(previous=True)["text"],"Old")
            self.append(4,"task_complete",last_agent_message="New")
            self.assertEqual(self.report()["text"],"New")
            self.assertEqual(self.report(previous=True)["text"],"Old")
            self.assertFalse(self.report(state="busy")["final"])

    def test_new_message_without_start_and_no_hd_metadata(self):
        self.append(1,"task_complete",last_agent_message="Before")
        self.append(2,"user_message",message="Next")
        self.assertIsNone(native.result(self.item))
        self.append(3,"turn_aborted")
        self.assertEqual(self.report()["phase"],"aborted")

    def test_legacy_index_and_compressed_history(self):
        self.append(1,"task_started")
        self.append(2,"task_complete",last_agent_message="archived")
        plain=self.log.read_bytes()
        self.log.unlink()
        # A single uncompressed block in a valid Zstandard frame.
        frame=b"\x28\xb5\x2f\xfd\xa0"+len(plain).to_bytes(4,"little")
        archive=Path(str(self.log)+".zst")
        archive.write_bytes(frame+((len(plain)<<3)|1).to_bytes(3,"little")+plain)
        rows=list(native.saved_rows(self.db,"codex",str(self.home),None))
        self.assertEqual(rows,[("uid","Old title",1)])
        with patch.object(shutil,"which",return_value=None):
            out=self.report()
            self.assertEqual(out["source"],"screen")
            self.assertIn("zstd",out["note"])
        if shutil.which("zstd",path=e.ENV["PATH"]):
            self.assertEqual(self.report()["text"],"archived")
            self.assertEqual(native.codex_first_turn(str(self.log)),1000)
            archive.write_bytes(b"invalid")
            self.assertIn("解压",self.report()["note"])
        self.assertFalse(self.log.exists())

    def test_claude_tool_progress_is_not_a_final_answer(self):
        self.item["kind"]="claude"
        path=native.project(self.item["cwd"])/"uid.jsonl"
        path.parent.mkdir(parents=True)
        def write(role,blocks,stop=None):
            with path.open("a") as f:
                f.write(json.dumps(dict(type=role,message=dict(content=blocks,stop_reason=stop)))+"\n")
        write("user","question")
        write("assistant",[dict(type="text",text="checking"),dict(type="tool_use",input="excluded")],"tool_use")
        write("user",[dict(type="tool_result",content="hidden")])
        row=self.report()
        self.assertEqual((row["phase"],row["text"],row["final"]),("progress","checking",False))
        write("assistant","done","end_turn")
        self.assertTrue(self.report()["final"])

    def test_opencode_string_and_blocks_with_idle_marker(self):
        self.item["kind"]="opencode"
        self.db.execute("CREATE TABLE session_v2(id,directory)")
        self.db.execute("INSERT INTO session_v2 VALUES('uid',?)",(str(self.home),))
        self.db.execute("CREATE TABLE session_message(session_id,type,seq,time_created,data)")
        def add(seq,kind,**data):
            self.db.execute("INSERT INTO session_message VALUES('uid',?,?,?,?)",(kind,seq,seq,json.dumps(data)))
        add(1,"user",text="question")
        add(2,"assistant",content="plain")
        self.assertEqual(self.report()["text"],"plain")
        self.assertFalse(self.report()["final"])
        add(3,"assistant",content=[dict(type="reasoning",text="excluded"),dict(type="output_text",text="public")])
        add(4,"idle")
        out=self.report()
        self.assertEqual((out["text"],out["final"]),("public",True))

    def test_same_project_still_ambiguous_but_other_directories_do_not_interfere(self):
        item=dict(self.item,native="",probe=[e.revision("继续"),3],probe_end=3.1)
        other=dict(item,id="other",target="B")
        with patch.object(native,"prompt_events",return_value=[("mine",3020)]):
            e.save(item)
            e.save(other)
            self.assertEqual(native.identify(item)["native"],"")
            e.save(dict(other,cwd=str(self.home/"another")))
            self.assertEqual(native.identify(item)["native"],"mine")

    def test_screen_length_boundaries_and_clipping(self):
        self.item.update(kind="agy",native="")
        body="\n".join("line "+str(i) for i in range(35))
        screen="> old\nnot included\n> now\n"+body+"\n>\n? for shortcuts"
        result=self.report(screen)
        self.assertEqual(result["text"],body)
        self.assertFalse(result["final"] or result["ambiguous"] or result["truncated"])
        self.assertTrue(self.report(screen,limit=7)["truncated"])
        self.assertTrue(self.report("unknown")["ambiguous"])
        self.assertEqual(native.screen_reply("codex","› long\n  prompt\n• checking\n» draft"),"• checking")

    def test_new_codex_editor_and_draft_with_identical_placeholder(self):
        self.assertEqual(submitted_line("claude","────\n❯\xa0next\n────",1,True),"next")
        self.assertFalse(submitted_line("codex","────\n» \033[2mAsk Codex to do anything\n────",1,True))
        hint="Ask Codex to do anything"
        self.assertFalse(has_draft("codex","» \033[2m"+hint,2,0,True))
        self.assertTrue(has_draft("codex","» "+hint,2,0,True))
        self.assertTrue(has_draft("codex","» 草稿",2,0,True))
        self.assertEqual(submitted_line("codex","────\n» /new\n────",1,True),"/new")
