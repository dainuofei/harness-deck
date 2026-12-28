"""Probe the public CLI on disposable tmux panes. No models or real histories."""
import concurrent.futures
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

CORE = Path(__file__).resolve().parents[1] / "core"
sys.path.insert(0, str(CORE))
if "engine" not in sys.modules:
    os.environ["HDECK_INSTANCE"] = "test-" + uuid.uuid4().hex[:12]
import controls
import engine as e
from prompt import operation_grid

TTY = r"""
import os, sys, tty
tty.setraw(0)
mode = sys.argv[1]
write = lambda s: os.write(1,s.encode())
write('\033[?2004h\033[?1002h\033[?1006h')
if mode == 'bytes':
    write('READY\r\n')
    while True:
        write(os.read(0,4096).hex()+'\r\n')
write('Chat\r\n› '+('second task' if mode=='draft' else ''))
while True:
    data=os.read(0,4096)
    if b'\033[200~' in data:
        if mode == 'modal':
            write('\033[H\033[2J\033[?25lPick one\r\n\033[7mCSV\033[0m\r\nPDF')
        elif mode != 'silent':
            os.write(1,data.replace(b'\033[200~',b'').replace(b'\033[201~',b''))
    if data == b'\r':
        write('\r\nENTER received')
    if data == b'\x1b[B':
        write('\033[H\033[7mChat\033[0m\033[2;3H')
"""


class Operator(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        suite = "test-" + uuid.uuid4().hex[:12]
        self.env = dict(os.environ, HOME=str(self.home), HDECK_INSTANCE=suite)
        self.root = self.home / "Library/Application Support/Harness Deck" / suite
        self.tm = ["/opt/homebrew/bin/tmux","-u","-L","hdeck-v1-"+suite,"-f",CORE/"tmux.conf"]
        self.addCleanup(subprocess.run, [*self.tm,"kill-server"], env=self.env, capture_output=True)
        self.uid = str(uuid.uuid4())
        self.log = self.home / "turns.jsonl"
        (self.home / ".codex").mkdir()
        db = sqlite3.connect(self.home / ".codex/state_5.sqlite")
        db.execute("CREATE TABLE threads(id,cwd,rollout_path,archived,agent_role)")
        db.execute("INSERT INTO threads VALUES(?,?,?,0,NULL)",(self.uid,str(self.home),str(self.log)))
        db.commit()
        db.close()

    def command(self, *args):
        return subprocess.check_output([*self.tm,*args], text=True, env=self.env, cwd=self.home)

    def add(self, key="desk", mode="echo", linked=False):
        target = "hd-"+key
        self.command("new-session","-d","-s",target,"-x","100","-y","20",
                     sys.executable,"-B","-c",TTY,mode)
        row = dict(id=key, target=target, kind="codex" if linked else "claude",
                   created=time.time()-30, cwd=str(self.home), native=self.uid if linked else "")
        with patch.object(e,"ROOT",self.root), patch.object(e,"WORKSPACE",str(self.home)):
            e.save(row)
        for _ in range(70):
            if self.command("capture-pane","-pt","="+target+":").strip():
                return
            time.sleep(.02)
        self.fail("no test editor")

    def hd(self, *args, rc=0):
        result = subprocess.run([CORE/"hdeck",*args,"--json"], env=self.env, cwd=self.home,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode,rc,(args,result.stdout,result.stderr))
        return json.loads(result.stdout)

    def screen(self, key="desk"):
        return self.hd("read",key,"--screen")

    def act(self, op, *args, rc=0):
        return self.hd(op,"desk",*args,"--if-rev",self.screen()["rev"],rc=rc)

    def event(self, kind, **kw):
        category = "response_item" if kind.startswith("function_") else "event_msg"
        with self.log.open("a") as events:
            print(json.dumps(dict(timestamp=int(time.time()*1000)-10000, type=category,
                                  payload=dict(type=kind,**kw))),file=events)

    def test_focus_loss_and_missing_echo_never_get_enter(self):
        for key in ("modal","silent"):
            self.add(key,key)
            before=self.hd("read",key)
            result=self.hd("send",key,"hello","--if-rev",before["rev"],rc=2)
            self.assertTrue(result["pasted"])
            self.assertFalse(result["submitted"])
            self.assertNotIn("ENTER received",self.screen(key)["text"])

    def test_both_enter_paths_wait_for_publication(self):
        self.event("task_started",turn_id="old")
        self.event("task_complete",turn_id="old",last_agent_message="OLD")
        for full in (True,False):
            self.add(mode="draft",linked=True)
            r=self.screen() if full else self.hd("read","desk")
            self.hd("key","desk","Enter","--if-rev",r["rev"])
            self.assertIn("ENTER received",self.screen()["text"])
            self.hd("wait","desk","--until-idle","--timeout","0",rc=3)
            result=self.hd("result","desk")
            self.assertEqual((result["phase"],result["final"],result["text"]),("pending",False,""))
            self.assertEqual(self.hd("result","desk","--previous")["text"],"OLD")
            self.hd("close","desk","--yes")

    def test_new_call_with_identical_pixels_rejects_old_answer(self):
        self.event("task_started",turn_id="same")
        self.event("function_call",name="request_user_input",call_id="A")
        self.add(linked=True)
        first=self.screen()
        self.event("function_call_output",call_id="A")
        self.event("function_call",name="request_user_input",call_id="B")
        second=self.screen()
        self.assertEqual(first["text"],second["text"])
        self.assertNotEqual(first["scope"],second["scope"])
        self.hd("key","desk","Enter","--if-rev",first["rev"],rc=2)
        self.assertNotIn("ENTER received",self.screen()["text"])

    def test_async_question_survives_queue_ack_until_native_input(self):
        self.event("task_started",turn_id="one")
        self.event("function_call",name="request_user_input_async",call_id="q")
        self.event("item_completed",item=dict(type="AgentMessage",id="q",questions=[{}]))
        self.event("function_call_output",call_id="q",output='{"accepted":true}')
        self.add(linked=True)
        event,=self.hd("wait","desk","--until-idle","--timeout","0")
        self.assertEqual(event["event"],"attention")
        question=self.screen()
        self.assertEqual(question["request"],"form")
        self.event("item_completed",item=dict(type="UserMessage",id="reply"))
        self.assertEqual(self.screen()["state"],"busy")
        self.hd("key","desk","Enter","--if-rev",question["rev"],rc=2)

    def test_independent_versions_and_style_only_changes(self):
        self.add()
        self.add("other")
        old=self.hd("read","desk")
        other=self.screen("other")
        args=("wait","desk","other","--any","--changed","--timeout","0",
              "--after","desk="+old["rev"],"--after","other="+other["rev"])
        self.hd(*args,rc=3)
        self.command("send-keys","-t","=hd-desk:","Down")
        new=self.hd("read","desk")
        self.assertEqual(new["text"],old["text"])
        self.assertNotEqual(new["rev"],old["rev"])
        event,=self.hd(*args)
        self.assertEqual((event["event"],event["id"]),("changed","desk"))
        self.hd("key","desk","Enter","--if-rev",old["rev"],rc=2)
        self.hd("close","desk","--yes","--if-rev",old["rev"],rc=2)
        self.hd("close","desk","--yes","--if-rev",new["rev"])

    def test_slash_menu_does_not_create_a_model_turn(self):
        self.event("task_started",turn_id="old")
        self.event("task_complete",turn_id="old",last_agent_message="OLD")
        self.add(linked=True)
        self.hd("send","desk","/model")
        self.assertIn("ENTER received",self.screen()["text"])
        result,=self.hd("wait","desk","--until-idle","--timeout","3")
        self.assertEqual(result["event"],"idle")
        self.assertEqual(self.hd("result","desk")["text"],"OLD")

    def test_independent_locks_and_parallel_submission(self):
        keys=["p"+str(n) for n in range(6)]
        for k in keys:
            self.add(k)
        with patch.object(e,"ROOT",self.root), patch.object(e,"WORKSPACE",str(self.home)):
            with e.locked(keys[0]):
                # A held lock on one window cannot block reads/writes to the others.
                with concurrent.futures.ThreadPoolExecutor(5) as pool:
                    rows=list(pool.map(lambda k:self.hd("send",k,"message-"+k),keys[1:]))
            self.assertTrue(all("before" in r for r in rows))
        for row in self.hd("read",*keys[1:]):
            self.assertIn("message-"+row["id"],row["text"])
            self.assertIn("ENTER received",row["text"])

    def test_tty_bytes_multiline_mouse_resize_and_invalid_inputs(self):
        self.add(mode="bytes")
        for op, args, expected in [
            ("key", ["?"], b"?"), ("key", [";"], b";"), ("key", ["C-p"], b"\x10"),
            ("key", ["M-,"], b"\033,"), ("key", ["F4"], b"\033OS"),
            ("key", ["S-Left"], b"\033[1;2D"), ("key", ["S-Enter"], b"\033[13;2u"),
            ("type", ["中文;?"], "中文;?".encode()),
            ("paste", ["one\ntwo","--multiline"], b"\033[200~one\rtwo\033[201~"),
            ("mouse", ["click","3","4"], b"\033[<0;4;5M\033[<0;4;5m"),
            ("mouse", ["scroll-up","0","1","--count","2"], b"\033[<64;1;2M"*2),
            ("mouse", ["drag","0","1","--to","2","3"], b"\033[<0;1;2M\033[<32;3;4M\033[<0;3;4m"),
        ]:
            with self.subTest(op=op,args=args):
                self.act(op,*args)
                self.assertIn(expected.hex(),self.screen()["text"].replace("\n",""))
        for op,args in [("mouse",["click","100","0"]),("mouse",["drag","1","1"]),
                        ("type",["\n"]),("key",["F25"]),("key",["abc;"]),("paste",["bad\nline"]),
                        ("resize",["1","1"])]:
            self.act(op,*args,rc=2)
        self.act("resize","110","25")
        r=self.screen()
        self.assertEqual((r["cols"],r["rows"]),(110,25))
        self.act("resize","--auto")
        self.assertEqual(self.command("show-window-options","-v","-t","=hd-desk:","window-size").strip(),"")


class Frames(unittest.TestCase):
    def test_async_countdown_ignores_only_time_next_to_answer_hint(self):
        def guard(line, hint="⇧← to answer"):
            return operation_grid("codex",f"  ? {line}\n    {hint}\n» ",2,2,True)
        self.assertEqual(guard("1 question · 11s"),guard("1 question"))
        self.assertNotEqual(guard("1 question · 11s"),guard("2 questions · 11s"))
        self.assertNotEqual(guard("1 question · 11s","text"),guard("1 question","text"))

    def test_hidden_cursor_tracks_timer_but_selection_must_still_match(self):
        def rev(x, seconds, answer):
            raw=f"• Working (1m {seconds}s • esc to interrupt)\n\033[7m{answer}\033[0m\n"
            return e.screen_revision(dict(kind="codex",target="a"),e.Screen(raw,f"{x} 0 0 %0 80"))
        self.assertEqual(rev(1,21,"CSV"),rev(16,22,"CSV"))
        self.assertNotEqual(rev(1,21,"CSV"),rev(16,22,"JSON"))

    def test_only_decorations_can_drift(self):
        def guard(kind, row, editor="› ", footer=""):
            return operation_grid(kind,row+"\n"+editor+"\n─────\n"+footer,len(editor),1,True)
        for kind,old,new,editor,footer in [
            ("codex","• Working (8s • esc to interrupt) · 1 terminal",
             "• Working (10s • esc to interrupt) · 1 terminal","› ",""),
            ("agy","⣯ Working...","⣾ Working...","> ","esc to cancel"),
            ("claude","✢ Sautéing… (6s · ↓ 92 tokens)","✽ Sautéing… (7s · ↓ 92 tokens)","❯ ","esc to interrupt"),
        ]:
            self.assertEqual(guard(kind,old,editor,footer),guard(kind,new,editor,footer))
            self.assertNotEqual(guard(kind,old,editor,footer),guard(kind,"\033[7m"+old+"\033[0m",editor,footer))
        self.assertNotEqual(guard("codex","• Working (3s • esc to interrupt) · one"),
                            guard("codex","• Working (4s • esc to interrupt) · two"))

    def test_hyperlink_does_not_shift_following_selection(self):
        frame=controls._render("See \033]8;id=x;https://example.org\033\\Label\033]8;;\033\\ \033[7mPDF\033[0m\n")
        self.assertEqual(frame["text"],"See Label PDF")
        self.assertEqual(frame["styles"][0],[0,10,"7"])
