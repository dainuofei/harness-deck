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
from prompt import has_draft, submitted_line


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
        return e.classify(self.i,self.p,screen)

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
        self.assertEqual(self.state("Trust this folder?"),("attention","screen"))
        self.append(5500,"turn_aborted","B")
        self.p["activity"]=time.time()
        self.assertEqual(self.state(),("idle","native"))
        self.assertEqual(self.state("› Explain esc to interrupt\n• Esc to interrupt"),("idle","native"))
        self.assertEqual(self.state("• Working (3s • esc to interrupt)"),("busy","screen"))
        self.i["cwd"]="/other"
        self.assertEqual(self.state(),("unknown","none"))

    def test_codex_native_title_is_independent_of_draft_and_screen_copy(self):
        del self.i["turn"]
        self.i["native"]=""
        self.p["title"]=self.uid[:29]+"... | Ready"
        with patch.object(native,"welcome",side_effect=AssertionError), \
             patch.object(e,"observe_draft",return_value=True):
            out=e.observe(self.i,self.p,"输入的草稿里提到了 esc to interrupt")
            self.assertEqual((out["state"],out["state_source"],out["draft"],out["ready"]),
                             ("idle","native",True,False))
        for label,want in (("Starting ⠋","starting"),("Working ⠸","busy"),("Thinking","busy"),
                           ("Working [ ! ] Action Required","attention")):
            self.p["title"]=self.uid+" | "+label
            self.assertEqual(self.state("unrelated content"),(want,"native"))
        self.p["title"]="[ . ] Action Required | project"
        self.assertEqual(self.state("Working (2s • esc to interrupt)"),("attention","native"))
        for title in ("Ready","project | Ready","bad-id | Ready",self.uid+" | unfamiliar"):
            self.p["title"]=title
            self.assertEqual(self.state("draft"),("unknown","none"))
        self.p["title"]=self.uid+" | Ready"
        self.assertEqual(self.state("Trust this folder?"),("attention","screen"))
        self.i["kind"]="claude"
        self.assertEqual(self.state("draft"),("unknown","none"))

    def test_codex_splash_can_enable_paste_before_the_first_title(self):
        del self.i["turn"]
        self.i.update(native="",created=time.time()-3)
        self.assertEqual(self.state("splash"),("starting","process"))
        self.p["title"]=self.uid+" | Ready"
        self.assertEqual(self.state("splash"),("idle","native"))
        del self.p["title"]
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
        self.assertEqual(self.state(),("busy","native"))

    def test_codex_wait_checks_for_a_change_during_capture(self):
        del self.i["turn"]
        self.i["codex_thread"]=self.uid[:29]
        self.p["title"]=self.uid[:29]+"... | Ready"
        e.save(self.i)
        for uid,event in ((self.uid,"timeout"),(str(uuid.uuid4()),"ended")):
            after=dict(self.p,title=uid[:29]+"... | Working ⠼")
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

    def test_codex_legacy_welcome_with_draft_is_not_peer_identity_evidence(self):
        del self.i["turn"]
        self.i["native"]=""
        screen="  >_ OpenAI Codex (v0.180)\n  To get started, describe a task\n  Local\n» 还没提交\n  model · project"
        self.assertEqual(self.state(screen),("idle","welcome"))
        self.assertFalse(native.welcome("codex",screen,peer=True))
        for more in ("\n• answer","\n› previous"):
            self.assertEqual(self.state(screen+more),("unknown","none"))
        self.i["busy_seen"]=True
        self.assertEqual(self.state(screen),("unknown","none"))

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
            self.assertEqual(self.state("esc to interrupt"),("busy","screen"))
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

    def test_welcome_needs_an_unused_session(self):
        self.i.update(kind="agy",native="")
        screen="Antigravity CLI 1.6.4\n>\n? for shortcuts"
        self.assertEqual(self.state(screen)[0],"unknown")
        del self.i["turn"]
        self.assertEqual(self.state(screen),("idle","welcome"))
        self.assertEqual(self.state("Antigravity CLI 1.6.4\n> task\n>\n? for shortcuts")[0],"unknown")

    def test_idle_wait_returns_attention_and_failure_before_idle(self):
        e.save(self.i)
        with patch.object(e,"panes",return_value={"one":self.p}), \
             patch.object(e,"screen_pair",return_value=("same","same")) as screen:
            self.append(5000,"task_started")
            def poll():
                return e.wait(["desk"],timeout=0,until_idle=True)[0]["event"]
            self.assertEqual(poll(),"timeout")
            screen.return_value=("Trust this folder?",)*2
            self.assertEqual(poll(),"attention")
            screen.return_value=("same",)*2
            self.append(6000,"error")
            self.assertEqual(poll(),"error")

    def test_interactive_placeholders_and_real_text(self):
        for kind,prompt,style,hint in (("agy","> ","90","Plan mode: research & plan only (shift+tab to cycle)"),
                                       ("claude","❯\xa0","2","再运行一次 sleep 6")):
            template="─────\n"+prompt+"{}\n─────\n"
            raw=template.format("\033["+style+"m"+hint+"\033[0m")
            self.assertFalse(has_draft(kind,raw,2,1,True))
            self.assertFalse(submitted_line(kind,raw,1,True))
            self.assertTrue(has_draft(kind,template.format(hint),2,1,True))
            self.assertEqual(submitted_line(kind,template.format(hint),1,True),hint)
        raw="  ┃\n  ┃\n  ┃\n  ┃  Build · model\n  \n  ctrl+p commands"
        self.assertFalse(has_draft("opencode",raw,5,1,True))
        self.assertTrue(has_draft("opencode",raw.replace("Build · model","second line"),5,1,True))
