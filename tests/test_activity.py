"""Native lifecycle and public replies. Only disposable session files and databases."""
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
import pilot
import tasks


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

    def append(self,stamp,kind,tid="A",**data):
        with self.log.open("a") as f:
            f.write(json.dumps(dict(timestamp=stamp,type="event_msg",payload=dict(type=kind,turn_id=tid,**data)))+"\n")

    def test_codex_turn_id_stale_completion_and_abort(self):
        self.p["title"]=self.uid+" | Ready"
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
        self.assertEqual(native.replies(self.i).phase,"aborted")
        self.i["cwd"]="/other"
        self.assertEqual(self.state(),("unknown","none"))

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
        prompt="Trust this folder?\n❯ Yes, I trust this folder\nNo, exit\nEnter to confirm"
        for visible,screen,want in [(False,prompt,"approval"),(True,prompt,None),(False,"Trust this folder?",None)]:
            self.assertEqual(e.interface(dict(item,kind="claude"),dict(pane,visible=visible),screen),want)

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

    def test_opencode_ignores_old_idle_and_tracks_public_reply_and_errors(self):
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
        self.assertFalse(self.report(state="busy")["final"])
        add(7,"assistant",{"content":[dict(type="reasoning",text="hidden"), dict(type="output_text",text="done")]})
        add(8,"idle")
        self.db.execute("UPDATE session_v2 SET time_idle=8000")
        answer=self.report()
        self.assertEqual((answer["final"],answer["text"]),(True,"done"))
        add(9,"user")
        add(10,"idle",{"outcome":"interrupted"})
        self.db.execute("UPDATE session_v2 SET time_idle=10000,idle_outcome='interrupted'")
        self.assertEqual(self.state(),("idle","native"))
        self.assertEqual(native.replies(self.i).phase,"aborted")
        add(11,"user")
        self.assertEqual(self.state(),("busy","native"))
        add(12,"assistant",{"finish":"error","time":{"completed":12000},"error":{"type":"provider"}})
        self.db.execute("UPDATE session_v2 SET time_busy=11000")
        self.assertEqual((self.state()[0],native.replies(self.i).phase),("busy","pending"))
        self.db.execute("UPDATE session_v2 SET time_idle=12000")
        self.assertEqual(self.state(),("error","native"))
        self.assertEqual(native.replies(self.i).phase,"error")
        add(13,"user")
        add(14,"assistant",{"finish":"tool-calls","content":"checking"})
        add(15,"assistant",{"finish":"stop","content":[]})
        add(16,"idle",{"outcome":"succeeded"})
        self.assertIsNone(native.replies(self.i).last)
        self.db.execute("ALTER TABLE session_message ADD COLUMN id")
        self.db.execute("CREATE TABLE session_part(session_id,message_id,ordinal,type,data)")
        self.db.execute("UPDATE session_message SET id=seq,data=? WHERE seq=7",(json.dumps({"content":[]}),))
        self.db.execute("DELETE FROM session_message WHERE seq>8")
        for sid,mid,ordinal,kind,body in [(self.uid,7,2,"text","B"),(self.uid,7,1,"text","A"),
                ("other",7,3,"text","wrong"),(self.uid,6,1,"text","old"),(self.uid,7,4,"reasoning","private")]:
            self.db.execute("INSERT INTO session_part VALUES(?,?,?,?,?)",
                            (sid,mid,ordinal,kind,json.dumps(dict(type=kind,text=body))))
        self.assertEqual(native.replies(self.i).last,("assistant","A\nB"))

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
            self.p.update(alternate=True,visible=False)
            self.assertEqual(event(until_idle=True),"attention")
            self.p.update(visible=True)
            self.append(5500,"error")
            self.assertEqual(event(until_idle=True),"error")
            self.append(5800,"task_started","B")
            self.append(6000,"task_complete","B")
            self.assertEqual(event(until_idle=True),"idle")
            self.assertEqual(event(until_idle=True,after=e.screen_revision(self.i,"same")),"timeout")
            with patch.object(e,"screen_pair",side_effect=lambda i:(e.save(dict(i,turn=["new",8000])) or "same","same")):
                self.assertEqual(event(until_idle=True),"timeout")

    def report(self,screen="Screen",state="idle",limit=0,previous=False):
        return native.report(self.i,None,screen,state,limit,previous)

    def test_latest_input_invalidates_old_answer_even_with_same_words(self):
        for kind in ("task_started","user_message"):
            self.log.unlink(missing_ok=True)
            self.i.pop("turn",None)
            self.append(1000,"user_message",message="继续")
            self.append(2000,"task_complete",last_agent_message="Old")
            self.assertTrue(self.report()["final"])
            e.record_submission(self.i,"继续",3)
            for already_written in (False,True):
                if already_written: self.append(3000,kind,message="继续")
                out=self.report("Old",state="unknown")
                self.assertEqual((out["phase"],out["text"],out["final"]),("pending","",False))
                self.assertEqual(self.report(previous=True)["text"],"Old")
            self.append(4000,"task_complete",last_agent_message="New")
            self.assertEqual(self.report()["text"],"New")
            self.assertEqual(self.report(previous=True)["text"],"Old")
            self.assertFalse(self.report(state="busy")["final"])
        prior=e.task_id(self.i)
        e.record_submission(self.i,"继续",5)
        self.append(5020,"user_message",message="继续")
        self.append(5100,"task_complete",last_agent_message="Latest")
        self.assertNotEqual(e.task_id(self.i),prior)
        group=tasks.Batch(self.i,"idle",task=prior)
        self.assertEqual(group.report(prior,0)["text"],"New")
        e.switch_conversation(self.i)
        with self.assertRaises(e.Problem): e.task_group(self.i,prior)

    def test_claude_progress_and_cancel_do_not_inherit_the_next_answer(self):
        self.i.update(kind="claude",native="uid")
        self.i.pop("turn")
        path=native.project(self.i["cwd"])/"uid.jsonl"
        path.parent.mkdir(parents=True)
        def write(role,blocks,stop=None,**meta):
            with path.open("a") as f:
                f.write(json.dumps(dict(type=role,message=dict(content=blocks,stop_reason=stop),**meta))+"\n")
        write("user","question",timestamp=1)
        write("assistant",[dict(type="text",text="checking"),dict(type="tool_use",input="excluded")],"tool_use")
        write("user",[dict(type="tool_result",content="hidden")])
        row=self.report()
        self.assertEqual((row["phase"],row["text"],row["final"]),("progress","checking",False))
        for stamp,why in [(2,dict(interruptedMessageId="id")),(4,dict(interruptedByCancel=True))]:
            write("user","[Request interrupted by user]",timestamp=stamp,rowSource="harness",**why)
            write("user","question",timestamp=stamp+1)
        write("assistant","done","end_turn")
        self.assertTrue(self.report()["final"])
        records=native.replies(self.i,1).records
        self.assertEqual([(r.phase,len(r.inputs)) for r in records],
                         [("aborted",1),("aborted",1),("final",1)])

    def test_confirmed_native_turn_keeps_all_public_finals_across_a_manual_repeat(self):
        self.i.pop("turn")
        e.record_submission(self.i,"same",1)
        first=e.task_id(self.i)
        self.append(1010,"task_started")
        self.append(1020,"user_message",message="same")
        e.record_submission(self.i,"more",2,follow="steer")
        def message(phase,text):
            payload=dict(type="message",role="assistant",phase=phase,content=[dict(type="output_text",text=text)])
            with self.log.open("a") as f:
                f.write(json.dumps(dict(type="response_item",payload=payload))+"\n")
        message("commentary","not an answer")
        message("final_answer","first")
        self.append(2100,"item_completed",item=dict(type="UserMessage",content="more"))
        message("final_answer","second")
        self.assertFalse(tasks.Batch(self.i,"busy").finished)
        self.append(2200,"task_complete",last_agent_message="second")
        completed=tasks.Batch(self.i,"idle")
        completed.remember(self.i)
        self.append(3000,"user_message","B",message="same")
        self.append(3100,"task_complete","B",last_agent_message="manual")
        self.assertTrue(tasks.Batch(dict(self.i,bindings={}),"idle").report(first,0)["ambiguous"])
        e.record_submission(self.i,"next",4)
        reply=tasks.Batch(self.i,"busy",task=first).report(first,0)
        self.assertEqual((reply["text"],reply["tasks"]),("first\n\nsecond",list(completed.group)))

    def test_delayed_queue_keeps_the_question_and_each_repeated_answer(self):
        self.i.pop("turn")
        ids=[]
        for n,body in enumerate(("first","same","same"),1):
            e.record_submission(self.i,body,n,follow="queue" if ids else None)
            ids.append(e.task_id(self.i))
        waiting=(self.i["recent_turns"][0],1)
        for tid in ids[1:]: self.i["followups"][tid]["confirmed"]=True
        self.assertTrue(e.queue_advanced(dict(self.i,screen_input=3),waiting))
        self.assertFalse(e.queue_advanced(dict(self.i,screen_input=4),waiting))  # intervening key
        self.i["followups"][ids[1]].pop("confirmed")
        self.assertFalse(e.queue_advanced(dict(self.i,screen_input=3),waiting))
        self.append(1010,"task_started")
        self.append(3500,"item_completed",item=dict(type="UserMessage",content="first"))
        self.append(3600,"item_completed",item=dict(type="AgentMessage",id="q",questions=[{}]))
        self.assertEqual(self.state(),("attention","native"))
        frame=dict(id="desk",kind="codex",_item=self.i,_paint="a",state="attention",
                   scope="A",rev="screen-a",view="question",text="?",draft=None)
        question=pilot.event(dict(frame),0,"read",task=ids[-1])
        pilot.event(dict(frame),0,"late")
        self.assertEqual((question["task"],question["waiting_for"]),(ids[0],ids[-1]))
        self.assertIsNone(pilot.event(dict(frame,state="idle",view="terminal"),0,"read"))
        self.append(4000,"task_complete",last_agent_message="A")
        for n,tid in enumerate("BC",5):
            self.append(n*1000,"task_started",tid)
            self.append(n*1000+10,"user_message",tid,message="same")
            self.append(n*1000+20,"task_complete",tid,last_agent_message=tid)
        frame.update(state="idle",view="terminal")
        results=pilot.event(dict(frame),0,"read")
        self.assertEqual([(r["task"],r["text"]) for r in results],list(zip(ids,"ABC")))
        self.assertIsNone(pilot.event(dict(frame),0,"read"))
        self.assertEqual(pilot.event(dict(frame),0,"read",task=ids[1])[0]["text"],"B")
        e.record_submission(self.i,"same",8)
        self.assertEqual(tasks.Batch(self.i,"busy",task=ids[1]).report(ids[1],0)["text"],"B")
        next_frame=dict(frame,state="busy")
        self.assertEqual([x["task"] for x in pilot.event(dict(next_frame),0,"late")],ids)
        self.assertIsNone(pilot.event(dict(next_frame),0,"late"))
        self.assertIsNone(pilot.event(dict(next_frame),0,"new"))
        # An identical later steer can overtake Tab and join the first turn.
        turns,_=e.task_group(self.i,ids[0])
        links=self.i["followups"]
        links[ids[2]]=dict(mode="steer",steer_turn="A")
        records=[native.Record(((turns[ids[0]][0],1010,"A"),(turns[ids[2]][0],3500,"A")),"final",None),
                 native.Record(((turns[ids[1]][0],5000,"B"),),"final",None)]
        self.assertEqual([group for group,_ in tasks.assign(turns,links,records,None)],
                         [(ids[0],ids[2]),(ids[1],)])
        links["again"]=dict(mode="steer",steer_turn="A")
        double=records[0]._replace(inputs=records[0].inputs+(records[0].inputs[-1],))
        self.assertEqual(tasks.assign(dict(turns,again=turns[ids[2]]),links,[double,records[1]],None)[0][0],
                         (ids[0],ids[2],"again"))
        del links[ids[2]]["steer_turn"]
        self.assertFalse(tasks.assign(turns,links,records,None))
        # A manual Enter can overtake a same-text Tab. It never owns
        # the queue ticket, even before the queued turn is published.
        pair={tid:turns[tid] for tid in ids[:2]}
        self.assertFalse(tasks.assign(pair,links,records[:1],None,codex=True))
        self.assertEqual(tasks.assign(pair,links,records,None,codex=True),[((ids[1],),records[1])])

    def test_restored_queue_keeps_abort_and_reconciles_one_native_retry(self):
        self.i.update(kind="agy",turn=[e.revision("b"),1000])
        ids=[e.task_id(self.i)]
        for j,body in enumerate("bb",2):
            e.record_submission(self.i,body,j,follow="queue")
            ids.append(e.task_id(self.i))
            self.i["followups"][ids[-1]]["confirmed"]=True
        history=[(j*1000+1,"/plan ","b") for j in range(1,4)]
        screen="> /plan b\n\n  partial\n"
        with patch.object(native,"agy_inputs",return_value=history), \
                patch.object(e,"capture") as capture, \
                patch.object(e,"focused_lines",return_value=(">",["/plan b","  /plan b"])):
            capture.return_value=("> /plan b\n⣟ Generating...\n▸ /plan b\n▸ /plan b (alt+m to send immediately)"
                                  "\n──────\n>\n──────\n  Press up to edit queued messages")
            live=tasks.Batch(self.i,"busy")
            self.assertEqual(live.active,(ids[0],))
            self.i.update(screen_input=5,interrupted_at=5,interrupt_pending=live.pending)
            capture.return_value=screen+"  "+native.AGY_STOP[:38]+"\n>"
            with patch.object(e,"focused_lines",return_value=(">",["/plan b"])):
                self.assertFalse(tasks.restored_inputs(self.i,live.group,("raw",2,3,True))[0])
            batch=tasks.Batch(self.i,"idle",field=("raw",2,3,True))
            self.assertEqual(batch.restored,ids[1:])
            self.assertEqual(batch.report(ids[1],0)["phase"],"restored")
            batch.remember(self.i)
            self.i["followups"][ids[-1]]["resume"]=dict(tasks=batch.restored,fp=batch.restored_fp,at=4000)
            history.append((4001,"/plan ","b\n/plan b"))
            capture.return_value=screen+"> /plan b\n  /plan b\n\n  both\n>"
            after=tasks.Batch(self.i,"idle")
            self.assertEqual(after.report(ids[0],0)["phase"],"aborted")
            self.assertEqual(after.report(ids[2],0)["tasks"],ids[1:])
            self.assertEqual(after.report(ids[1],0)["text"],"both")

        history=[(j,"/plan ",body) for j,body in enumerate("bbabb",1)]
        screen="> /plan\n  b\n\n  one\n> /plan b\n\n  two\n> /plan a\n\n  ask\n> /plan /plan b\n  b\n\n  pair\n>"
        with patch.object(native,"agy_inputs",return_value=history):
            records=native.agy_records({},screen,idle=True)
        self.assertEqual([(len(r.inputs),r.answer[1]) for r in records],[(1,"one"),(1,"two"),(1,"ask"),(2,"pair")])
        with patch.object(native,"agy_inputs",return_value=history[:2]):
            item={"bindings":{"first":[1,None,0,e.revision("one")]}}
            first=native.agy_records(item,"> /plan b\n\n  one\n>",idle=True)[0]
            self.assertEqual(first.inputs[0][1],1)

    def test_steer_keeps_native_answer_and_late_final_survives_draft(self):
        self.i.update(kind="claude",native="uid",turn=[e.revision("adjust"),3000])
        e.save(self.i)
        path=native.project(self.i["cwd"])/"uid.jsonl"
        path.parent.mkdir(parents=True)
        rows=[dict(timestamp=1000,type="user",message=dict(content="first")),
              dict(timestamp=2000,type="assistant",message=dict(content="old",stop_reason="end_turn")),
              dict(timestamp=3010,type="queue-operation",operation="enqueue",content="adjust")]
        path.write_text("".join(json.dumps(row)+"\n" for row in rows))
        self.assertEqual(native.busy_receipt(self.i,"adjust"),"queued")
        self.assertIsNone(native.busy_receipt(dict(self.i,turn=[None,3011]),"adjust"))
        frame=dict(id="desk",_item=self.i,kind="claude",_paint="a",state="idle",scope="turn",
                   rev="screen-a",view="terminal",draft=True,text="❯ next")
        self.assertEqual(pilot.event(dict(frame),0,"lead")["event"],"unconfirmed")
        self.assertIsNone(pilot.event(dict(frame),0,"lead"))
        with path.open("a") as f:
            for row in [dict(timestamp=3020,type="attachment",attachment=dict(type="queued_command",
                             humanTurn=True,commandMode="prompt",prompt="adjust")),
                        dict(timestamp=3030,type="assistant",message=dict(content="new",stop_reason="end_turn")),
                        dict(timestamp=3040,type="attachment",attachment=dict(type="queued_command",
                             commandMode="task-notification",prompt="background")),
                        dict(timestamp=3100,type="user",rowSource="local",message=dict(content="cancelled")),
                        dict(timestamp=3200,type="user",promptSource="system",message=dict(content="background"))]:
                f.write(json.dumps(row)+"\n")
        self.i.update(screen_input=1,human_input=1)
        e.save(self.i)
        notice=pilot.event(dict(frame),0,"lead")
        self.assertEqual((notice["event"],notice["final"]),("human",False))
        self.assertNotIn("new",notice["text"])
        result=pilot.event(dict(frame),0,"lead")
        self.assertEqual(native.busy_receipt(self.i,"adjust"),"accepted")
        self.assertEqual((result["event"],result["text"],result["draft"]),("final","new",True))
        self.assertIsNone(pilot.event(dict(frame,draft=False),0,"lead"))
        self.assertEqual(self.report(previous=True)["text"],"old")

    def test_screen_length_boundaries_and_clipping(self):
        self.i.update(kind="agy",native="")
        self.i.pop("turn")
        body="\n".join("line "+str(i) for i in range(35))
        screen="> old\nnot included\n> now\n"+body+"\n>\n? for shortcuts"
        result=self.report(screen)
        self.assertEqual(result["text"],body)
        self.assertFalse(result["final"] or result["ambiguous"] or result["truncated"])
        self.assertTrue(self.report(screen,limit=7)["truncated"])
        self.assertTrue(self.report("unknown")["ambiguous"])
        menus="> now\nanswer\n> /model\n  ⎿  Exited /model command\n> draft\n? for shortcuts"
        self.assertEqual(self.report(menus)["text"],"answer")
        path=e.HOME/".gemini/antigravity-cli/history.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(workspace=self.i["cwd"],conversationId="live",timestamp=3050,display="/plan now"))+"\n")
        self.i.update(native="live",turn=[e.revision("now"),3000])
        answer=self.report("> /plan now\n\n? Format\n> CSV\n▸ Thought for 1s\n\n  Done\n>\n? for shortcuts")
        self.assertEqual((answer["phase"],answer["final"],answer["text"]),("observed",False,"Done"))
        with path.open("a") as stream:
            stream.write(json.dumps(dict(workspace=self.i["cwd"],conversationId="live",
                                         timestamp=4050,display="/plan next"))+"\n")
        prior=e.task_id(self.i)
        e.record_submission(self.i,"next",4,follow="queue")
        with patch.object(e,"capture",return_value="> /plan /plan now\n   next\n\n  Both\n>"):
            answer=tasks.Batch(self.i,"idle").report(prior,0)
        self.assertEqual((answer["tasks"],answer["phase"],answer["text"]),
                         ([prior,e.task_id(self.i)],"observed","Both"))
