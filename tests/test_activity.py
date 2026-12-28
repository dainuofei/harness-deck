"""Native lifecycle observations. Only disposable session files and databases."""
import contextlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

if "engine" not in sys.modules:
    os.environ["HDECK_INSTANCE"]="test-"+uuid.uuid4().hex[:12]
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"core"))
import engine as e
import native
from prompt import has_draft


class Activity(unittest.TestCase):
    def setUp(self):
        stack=contextlib.ExitStack()
        self.addCleanup(stack.close)
        home=Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        for mod in (e,native):
            stack.enter_context(patch.object(mod,"HOME",home))
        stack.enter_context(patch.object(e,"ROOT",home))
        self.db=stack.enter_context(contextlib.closing(sqlite3.connect(":memory:")))
        stack.enter_context(patch.object(native,"database",lambda _:contextlib.nullcontext(self.db)))
        self.uid=str(uuid.uuid4())
        self.i=dict(id="desk",title="desk",target="one",kind="codex",model="",native=self.uid,
                    cwd=str(home),created=1,turn=["fingerprint",5000])
        self.p=dict(pid=52,dead=False,activity=0,paste=True,x=2,code="")
        self.log=home/"log"
        self.db.execute("CREATE TABLE threads(id,cwd,rollout_path)")
        self.db.execute("INSERT INTO threads VALUES(?,?,?)",(self.uid,str(home),str(self.log)))

    def state(self,screen=""):
        if not screen: return e.classify(self.i,self.p)
        with patch.object(e,"observe_draft",return_value=True), patch.object(e,"save"):
            row=e.observe(self.i.copy(),self.p,screen)
            return row["state"],row["state_source"]

    def append(self,stamp,kind,tid="A"):
        with self.log.open("a") as f:
            f.write(json.dumps(dict(timestamp=stamp,type="event_msg",payload=dict(type=kind,turn_id=tid)))+"\n")

    def test_codex_turn_id_stale_completion_and_abort(self):
        self.append(4100,"task_started")
        self.append(5100,"task_complete")
        self.assertEqual(self.state(),("unknown","none"))
        self.append(5300,"task_started","B")
        self.append(5400,"task_complete")
        self.assertEqual(self.state(),("busy","native"))
        self.assertEqual(self.state("Trust this folder?"),("busy","native"))
        self.append(5500,"turn_aborted","B")
        self.p["activity"]=time.time()
        self.assertEqual(self.state(),("idle","native"))
        self.assertEqual(self.state("› Explain esc to interrupt\n• Esc to interrupt"),("idle","native"))
        self.assertEqual(self.state("• Working (3s • esc to interrupt)"),("idle","native"))
        self.i["cwd"]="/other"
        self.assertEqual(self.state(),("unknown","none"))

    def test_codex_input_wait_ends_only_for_the_matching_call_or_new_turn(self):
        def record(**payload):
            with self.log.open("a") as f:
                f.write(json.dumps(dict(type="response_item",payload=payload))+"\n")
        self.append(5100,"task_started")
        record(type="function_call",name="request_user_input",call_id="one")
        record(type="function_call_output",call_id="other")
        self.assertEqual(self.state(),("attention","native"))
        record(type="function_call_output",call_id="one")
        self.assertEqual(self.state(),("busy","native"))
        record(type="function_call",name="request_user_input",call_id="two")
        self.i["turn"]=["new",5800]
        self.assertNotEqual(self.state()[0],"attention")
        self.append(5900,"task_started","B")
        self.assertEqual(self.state(),("busy","native"))

    def test_codex_identity_ignores_all_labels_and_requires_native_events(self):
        for label in ("Ready","Working ⠸","Thinking","Action Required","中文",""):
            self.p["title"]=self.uid[:29]+"... | "+label
            self.assertEqual(native.codex_thread(self.i,self.p),self.uid[:29])
            self.assertEqual(self.state("API Error: 401"),("unknown","none"))
        self.append(5100,"task_started")
        self.p["title"]=self.uid
        self.assertEqual(self.state(),("busy","native"))
        self.append(5200,"task_complete")
        for title in ("Ready","project | Ready","[ . ] Action Required | project",""):
            self.p["title"]=title
            self.assertFalse(native.codex_thread(self.i,self.p))
            self.assertEqual(self.state("Trust this folder?"),("idle","native"))

    def test_empty_editor_is_independent_of_language_and_draft(self):
        for kind in ("codex","opencode","agy"):
            item=dict(self.i,kind=kind,native="")
            del item["turn"]
            pane=dict(self.p,unpublished=True,visible=True,alternate=kind!="agy")
            with patch.object(e,"observe_draft",return_value=True),patch.object(e,"save") as save:
                for text in ("任意草稿","esc to interrupt","Trust this folder?","API Error: 401"):
                    row=e.observe(item,pane,text)
                    self.assertEqual((row["state"],row["draft"],row["ready"],row["busy_seen"]),
                                     ("idle",True,False,False))
                save.assert_not_called()
            self.assertEqual(e.classify(item,dict(pane,unpublished=False)),("unknown","none"))

    def test_codex_splash_can_enable_paste_before_the_first_title(self):
        del self.i["turn"]
        self.i.update(native="",created=time.time()-3)
        self.assertEqual(self.state("splash"),("starting","process"))
        self.p.update(title=self.uid,visible=True,alternate=True,unpublished=True)
        self.assertEqual(self.state("splash"),("idle","native"))
        del self.p["unpublished"]
        self.i["created"]-=20
        self.assertEqual(self.state("splash"),("unknown","none"))

    def test_codex_title_does_not_complete_an_unpublished_turn(self):
        self.p["title"]=self.uid[:29]+"... | Ready"
        self.append(4100,"task_started")
        self.append(4200,"task_complete")
        self.assertEqual(self.state(),("unknown","none"))
        self.i["turn"][1]=int(time.time()*1000)
        self.assertEqual(self.state(),("busy","submission"))
        self.append(self.i["turn"][1]+1,"task_started","B")
        self.assertEqual(self.state(),("busy","native"))
        self.append(self.i["turn"][1]+2,"task_complete","B")
        self.assertEqual(self.state(),("idle","native"))
        self.p["title"]=self.uid+" | Working ⠋"
        self.assertEqual(self.state(),("idle","native"))

    def test_codex_wait_checks_for_a_change_during_capture(self):
        del self.i["turn"]
        self.i["codex_thread"]=self.uid[:29]
        self.p["title"]=self.uid[:29]+"... | Ready"
        e.save(self.i)
        for uid,event in ((self.uid,"attention"),(str(uuid.uuid4()),"ended")):
            after=dict(self.p,title=uid[:29]+"...",visible=False,alternate=True)
            panes=[{"one":self.p},{"one":after},{"one":after}]
            with patch.object(e,"panes",side_effect=panes), \
                 patch.object(e,"screen_pair",return_value=("same","same")):
                got,=e.wait(["desk"],until_idle=True,timeout=0)
            self.assertEqual(got["event"],event)
            if event=="ended": self.assertEqual(got["cause"],"replaced")

    def test_codex_large_turn_keeps_start_id_across_blocks(self):
        self.append(5100,"task_started","B")
        with self.log.open("a") as f:
            f.write(json.dumps(dict(type="response_item",payload="x"*(4*1024*1024)))+"\n")
        self.append(5300,"task_complete","A")
        self.assertEqual(self.state(),("busy","native"))
        self.append(5400,"task_complete","B")
        self.assertEqual(self.state(),("idle","native"))
        self.assertTrue(native.replies(self.i).fresh(self.i))

    def test_screen_never_establishes_idle_or_overrides_native_claude(self):
        del self.i["turn"]
        self.i.update(native="")
        self.assertEqual(self.state(">_ OpenAI Codex\nTo get started, describe a task\n» 草稿"),("unknown","none"))
        self.i.update(kind="claude",native=self.uid)
        with patch.object(native,"claude_record",return_value=dict(sessionId=self.uid,status="idle")):
            self.assertEqual(self.state("❯\xa0Trust this folder? API Error: 401 esc to interrupt"),("idle","native"))

    def test_claude_pid_session_and_both_clocks(self):
        self.i["kind"]="claude"
        path=e.HOME/".claude/sessions/52.json"
        path.parent.mkdir(parents=True)
        row=dict(sessionId=self.uid,pid=52,cwd=str(e.HOME),status="idle",promptedAt=4000,statusUpdatedAt=5100)
        for changes,want in [({},"unknown"),({"promptedAt":5200},"unknown"),
                             ({"status":"busy"},"busy"),({"status":"idle","statusUpdatedAt":5500},"idle"),
                             ({"sessionId":str(uuid.uuid4())},"unknown")]:
            row.update(changes)
            path.write_text(json.dumps(row))
            self.assertEqual(self.state()[0],want)

    def test_opencode_modal_checks_only_this_sessions_native_requests(self):
        self.i.update(kind="opencode")
        self.p.update(alternate=True,visible=False)
        with patch.object(native,"lifecycle",return_value=("busy",5100)),patch.object(native,"opencode_requests") as api:
            api.side_effect=[[dict(sessionID="other")],[dict(sessionID=self.uid)]]
            self.assertEqual(self.state(),("attention","native"))
            self.assertEqual([c.kwargs["resource"] for c in api.call_args_list],["form","permission"])
            api.side_effect=e.Problem("not available")
            self.assertEqual(self.state(),("attention","process"))
            self.p.update(visible=True)
            self.assertEqual(self.state(),("busy","native"))

    def test_opencode_previous_idle_survives_during_tool_use(self):
        self.i["kind"]="opencode"
        self.db.execute("CREATE TABLE session_v2(id,directory,time_busy,time_idle,idle_outcome)")
        self.db.execute("INSERT INTO session_v2 VALUES(?,?,NULL,4100,'succeeded')",(self.uid,str(e.HOME)))
        self.db.execute("CREATE TABLE session_message(session_id,seq,type,time_created,data)")
        def add(seq,kind,data=None):
            self.db.execute("INSERT INTO session_message VALUES(?,?,?,?,?)",
                            (self.uid,seq,kind,seq*1000,json.dumps(data or {})))
        add(3,"user")
        add(4,"idle")
        self.assertEqual(self.state()[0],"unknown")
        add(5,"user")
        add(6,"assistant",{"content":"progress"})
        self.assertEqual(self.state(),("busy","native"))
        add(7,"idle",{"outcome":"interrupted"})
        self.db.execute("UPDATE session_v2 SET time_idle=7000,idle_outcome='interrupted'")
        self.assertEqual(self.state(),("idle","native"))
        self.assertEqual(native.replies(self.i).phase,"aborted")
        self.db.execute("UPDATE session_v2 SET idle_outcome='failed'")
        self.assertEqual(self.state(),("error","native"))
        add(8,"user")
        add(9,"assistant",{"finish":"error","error":{"type":"aborted"}})
        self.assertEqual(self.state(),("busy","native"))
        add(10,"assistant",{"finish":"error","time":{"completed":10000},"error":{"type":"aborted"}})
        self.assertEqual(self.state(),("idle","native"))
        self.assertEqual(native.replies(self.i).phase,"aborted")
        add(11,"user")
        self.assertEqual(self.state(),("busy","native"))
        add(12,"assistant",{"finish":"error","time":{"completed":12000},"error":{"type":"provider"}})
        self.assertEqual(self.state(),("error","native"))
        self.assertEqual(native.replies(self.i).phase,"error")

    def test_new_lock_before_summary_preserves_submission_without_using_old_idle(self):
        self.i["kind"]="agy"
        self.i["turn"][1]=int(time.time()*1000)
        self.p.update(unresolved=True)
        with patch.object(native,"lifecycle",return_value=("idle",self.i["turn"][1])) as life:
            self.assertEqual(self.state(),("busy","submission"))
            self.i["turn"][1]-=6000
            self.assertEqual(self.state(),("unknown","none"))
            life.assert_not_called()
        with patch.object(native,"agy_presence",return_value=""):
            old=self.i.copy()
            self.assertEqual(e.refresh_session(self.i,self.p,under_lock=True),old)
            self.assertTrue(self.p["unresolved"])

    def test_agy_running_before_input_timestamp_is_published(self):
        self.i["kind"]="agy"
        self.db.execute("""CREATE TABLE conversation_summaries(conversation_id,workspace_uris,
            non_top_level,status,not_fully_idle,has_waiting_steps,killed,last_user_input_time)""")
        self.db.execute("""INSERT INTO conversation_summaries VALUES(?,?,0,
            'CASCADE_RUN_STATUS_IDLE',0,0,0,'1970-01-01 00:00:04+00:00')""",
            (self.uid,json.dumps([e.HOME.as_uri()])))
        self.assertEqual(self.state()[0],"unknown")
        self.db.execute("UPDATE conversation_summaries SET status='CASCADE_RUN_STATUS_RUNNING',not_fully_idle=1")
        self.assertEqual(self.state(),("busy","native"))
        self.db.execute("UPDATE conversation_summaries SET has_waiting_steps=1")
        self.assertEqual(self.state("esc to cancel"),("attention","native"))
        self.db.execute("""UPDATE conversation_summaries SET status='CASCADE_RUN_STATUS_IDLE',
            not_fully_idle=0,has_waiting_steps=0,last_user_input_time='1970-01-01 00:00:05.12345+00:00'""")
        self.assertEqual(self.state(),("idle","native"))
        self.i["cwd"]="/other"
        self.assertEqual(self.state()[0],"unknown")

    def test_missing_native_data_never_ages_into_idle(self):
        self.i["turn"][1]=int(time.time()*1000)
        self.assertEqual(self.state(),("busy","submission"))
        self.i["turn"][1]-=100000
        for activity in (0,time.time()):
            self.p["activity"]=activity
            self.assertEqual(self.state("› Ask Codex to do anything\n← for agents · ? for shortcuts")[0],"unknown")
            self.assertEqual(self.state("esc to interrupt"),("unknown","none"))
        self.p["dead"]=True
        self.assertEqual(self.state("esc to interrupt"),("ended","process"))

    def test_wait_idle_is_distinct_from_quiet_and_checks_input_again(self):
        e.save(self.i)
        with patch.object(e,"panes",return_value={"one":self.p}), \
             patch.object(e,"screen_pair",return_value=("same","same")):
            def event(**kwargs):
                return e.wait(["desk"],timeout=0,idle=0,**kwargs)[0]["event"]
            self.assertEqual(event(),"quiet")
            self.assertEqual(event(until_idle=True),"timeout")
            self.append(5000,"task_started")
            with self.assertRaisesRegex(e.Problem,"正在生成"):
                e.send("desk","second")
            self.append(6000,"task_complete")
            self.assertEqual(event(until_idle=True),"idle")
            self.assertEqual(event(until_idle=True,after=e.screen_revision(self.i,"same")),"timeout")
            with patch.object(e,"screen_pair",side_effect=lambda i:(e.save(dict(i,turn=["new",8000])) or "same","same")):
                self.assertEqual(event(until_idle=True),"timeout")

    def test_agy_needs_verified_empty_presence(self):
        self.i.update(kind="agy",native="")
        screen="Antigravity CLI 1.6.4\n>\n? for shortcuts"
        self.assertEqual(self.state(screen)[0],"unknown")
        del self.i["turn"]
        self.assertEqual(self.state(screen),("unknown","none"))
        self.p.update(unpublished=True,visible=True,alternate=False)
        self.assertEqual(self.state("任意文字"),("idle","native"))
        self.i.update(busy_seen=True)
        with patch.object(e,"observe_draft",return_value=False), patch.object(e,"save") as save:
            row=e.observe(self.i,self.p,"any")
            self.assertFalse(row["busy_seen"])
            self.assertEqual(row["state"],"idle")
            save.assert_called_once()

    def test_idle_wait_returns_attention_and_failure_before_idle(self):
        e.save(self.i)
        with patch.object(e,"panes",return_value={"one":self.p}), \
             patch.object(e,"screen_pair",return_value=("same","same")) as screen:
            self.append(5000,"task_started")
            def poll():
                return e.wait(["desk"],timeout=0,until_idle=True)[0]["event"]
            self.assertEqual(poll(),"timeout")
            screen.return_value=("Trust this folder?",)*2
            self.assertEqual(poll(),"timeout")
            self.p.update(alternate=True,visible=False)
            self.assertEqual(poll(),"attention")
            self.p.update(visible=True)
            screen.return_value=("same",)*2
            self.append(6000,"error")
            self.assertEqual(poll(),"error")

    def test_interactive_placeholders_and_real_text(self):
        for kind,prompt,style,hint in (("agy","> ","90","Plan mode: research & plan only (shift+tab to cycle)"),
                                       ("claude","❯\xa0","2","再运行一次 sleep 6")):
            template="─────\n"+prompt+"{}\n─────\n"
            raw=template.format("\033["+style+"m"+hint+"\033[0m")
            self.assertFalse(has_draft(kind,raw,2,1,True))
            self.assertTrue(has_draft(kind,template.format(hint),2,1,True))
        raw="  ┃\n  ┃\n  ┃\n  ┃  Build · model\n  \n  ctrl+p commands"
        self.assertFalse(has_draft("opencode",raw,5,1,True))
        self.assertTrue(has_draft("opencode",raw.replace("Build · model","second line"),5,1,True))
