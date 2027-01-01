"""Offline native event fixtures and a real isolated tmux with four fake TUIs."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

if "engine" not in sys.modules:
    os.environ["HDECK_INSTANCE"] = "test-" + uuid.uuid4().hex[:12]
CORE = Path(__file__).resolve().parents[1] / "core"
sys.path.insert(0, str(CORE))
import controls
import engine as e
import native
import surface


class Signals(unittest.TestCase):
    def test_codex_reconciles_native_calls_by_id_within_one_turn(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rollout"
            def check(kind, expected, **payload):
                with path.open("a") as f:
                    f.write(json.dumps(dict(type=kind, timestamp=123, payload=payload))+"\n")
                self.assertEqual(native.codex_replies(path, native.Replies()), expected)
            check("event_msg", "busy", type="task_started", turn_id="one")
            check("response_item", "busy", type="function_call", name="other", call_id="b",
                  arguments="request_user_input")
            check("response_item", "attention", type="function_call", name="request_user_input", call_id="a")
            check("response_item", "attention", type="function_call_output", call_id="b")
            check("response_item", "busy", type="function_call_output", call_id="a")
            check("response_item", "attention", type="function_call", name="request_user_input", call_id="c")
            check("event_msg", "idle", type="turn_aborted", turn_id="one")
            check("event_msg", "busy", type="task_started", turn_id="two")
            check("event_msg", "busy", type="user_message", message="format")
            check("event_msg", "attention", type="item_completed", item=dict(type="AgentMessage",id="q",questions=[{},{}]))
            check("response_item", "attention", type="function_call_output", call_id="q")
            for index,expected in enumerate(("attention","busy")):
                reply=json.dumps([dict(questionItemId=json.dumps(["request_user_input_async","q",index]))])
                text="<send_user_message_question_reply>"+reply+"</send_user_message_question_reply>"
                check("event_msg",expected,type="item_completed",item=dict(type="UserMessage",content=text))
            result=native.Replies()
            native.codex_replies(path,result)
            self.assertEqual(result.user_text,"format")

    def test_timer_drift_preserves_selection_but_not_a_different_question(self):
        def version(x, t, answer):
            raw=f"• Working ({t}s • esc to interrupt)\n  ? 1 question · {t}s\n    ⇧← to answer\n{answer}\n"
            return e.screen_revision(dict(kind="codex",target="a"),e.Screen(raw,f"{x} 0 0 %0 80"))
        self.assertEqual(version(1,8,"CSV"),version(9,10,"CSV"))
        self.assertNotEqual(version(1,8,"CSV"),version(9,10,"\033[7mCSV\033[0m"))
        def tab(spinner,title,suffix=""):
            raw=f"‹9  • One  {spinner} {title}  + {suffix}\n  ┃  draft\n"
            return e.screen_revision(dict(kind="opencode",target="a"),e.Screen(raw,"10 1 1 %0 80"))
        self.assertEqual(tab("⠼","Two"),tab("⠸","Two"))
        self.assertEqual(tab("⠼","Two","New session"),tab("⠸","Two","New session"))
        self.assertEqual(tab("\033[1m•\033[0m","Two"),tab(" ","Two"))
        self.assertNotEqual(tab("⠼","Two"),tab("⠼","Three"))

    def test_terminal_input_encodings(self):
        self.assertEqual(controls.key_bytes("?"),b"?")
        self.assertEqual(controls.key_bytes("S-Enter"),b"\033[13;2u")
        self.assertEqual(controls.key_name("F13"),"S-F1")
        info=dict(mouse=True,sgr_mouse=True,cols=80,rows=24)
        self.assertEqual(controls.pointer(info,"click",3,4),b"\033[<0;4;5M\033[<0;4;5m")
        frame=controls._render("See \033]8;;https://example.org\033\\Label\033]8;;\033\\ \033[7mPDF\033[0m")
        self.assertEqual(frame["styles"][0],[0,10,"7"])

    def test_opencode_probes_only_current_session_and_never_replies(self):
        due="⚠ Retry due · attempt 3 · Service temporarily busy"
        self.assertEqual(surface.problem(due,"busy"),("provider",due))
        self.assertEqual(surface.problem(due,"idle"),(None,""))
        self.assertEqual(surface.problem("⚠ Retrying in 6s · attempt 4 · ECONNRESET","busy")[0],"network")
        retry="✻ Connection refused (ECONNREFUSED) · retrying in 2s · attempt 5/10"
        self.assertEqual(surface.problem(retry,"busy"),("network",retry))
        self.assertEqual(surface.problem(retry,"idle"),(None,""))
        item = dict(kind="opencode", native="ses_one", cwd="/")
        def result(sid):
            data = json.dumps({"data":[dict(sessionID=sid,id="id")]})
            return subprocess.CompletedProcess([], 0, stdout=data)
        with patch.object(native.shutil, "which", return_value="/offline/opencode"), \
                patch.object(native.subprocess, "run", side_effect=[result("other"), result("ses_one"),
                                                                   result("ses_one")]) as call:
            self.assertEqual(native.opencode_pending(item, permission_first=True), ("form", ["id"]))
            self.assertEqual(native.opencode_pending(item, permission_first=True), ("permission", ["id"]))
        self.assertEqual([x.args[0][2] for x in call.call_args_list],
                         ["session.permission.list", "session.form.list", "session.permission.list"])

    def test_visible_text_form_wakes_waiter(self):
        i = dict(id="a", native="ses_one", kind="opencode", target="t", cwd="/", created=1)
        p = dict(dead=False, visible=True, paste=True)
        with patch.object(e, "panes", return_value={"t":p}), patch.object(e, "load", return_value=i), \
                patch.object(e, "refresh_session", return_value=i), patch.object(e, "classify", return_value=("busy","native")), \
                patch.object(e, "screen_pair", return_value=("","")), \
                patch.object(native, "opencode_pending", return_value=("form", ["x"])):
            result, = e.wait(["a"], timeout=0, until_idle=True)
        self.assertEqual((result["event"], result["state_source"]), ("attention", "native"))
        form=dict(kind="opencode", request="form", state="attention",
                  text="  ┃  Questions\n  ┃  城市\n  ┃  1. 杭州\n  ┃  2. Type your own answer\n  ┃  enter submit  esc close",
                  styles=[(2,5,"dim"), (2,8,"plain"), (3,5,"accent"), (3,8,"dim")],
                  cursor=dict(visible=True, x=8, y=3))
        self.assertEqual(surface.panel(form)["custom"],2)
        self.assertNotIn("custom",surface.panel(dict(form,_forms=[(2,False)])))
        self.assertEqual(surface.panel(form)["selected"],2)
        form["cursor"]["x"]+=1
        self.assertIsNone(surface.panel(form)["selected"])
        with patch.object(e,"classify",return_value=("busy","native")), \
             patch.object(native,"opencode_pending",side_effect=[("form",["x"]),None]):
            self.assertEqual(e.observed_state(i,p,form["text"]),("attention","native"))
            self.assertEqual(e.observed_state(i,p,form["text"]),("busy","native"))

    @patch.object(e, "WINDOWS", False)  # mocked tmux display-message frames
    def test_scope_and_permission_guards(self):
        i = dict(id="a", target="t", kind="opencode", native="ses_one", turn=["a",1])
        p = dict(pane="%7", dead=False)
        with contextlib.ExitStack() as stack:
            for name, val in (("load", i), ("getpane", p), ("refresh_session", i),
                              ("locked", contextlib.nullcontext()), ("classify", ("attention","native"))):
                stack.enter_context(patch.object(e, name, return_value=val))
            tm = stack.enter_context(patch.object(e, "tm", return_value="%7 0 80 24 3 4 1 1 1\ntext\n"))
            probe = stack.enter_context(patch.object(native, "opencode_pending", return_value=("permission",["p"])))
            r = controls.read("a")
            with self.assertRaisesRegex(e.Problem,"权限"):
                controls.act("a", r["rev"], keys=["Enter"])
            probe.return_value=("form",["f"])
            first = controls.read("a")
            rev = first["rev"]
            probe.return_value=("form",["other"])
            self.assertNotEqual(first["scope"], controls.read("a")["scope"])
            with self.assertRaises(e.Problem):
                controls.act("a", rev, keys=["Enter"])
            probe.return_value=("form",["f"])
            for change in [dict(turn=["a",2]), dict(conversation="switched"), dict(target="replacement")]:
                with patch.dict(i, change), self.assertRaises(e.Problem):
                    controls.act("a", rev, keys=["Enter"])
            tm.return_value="%7 0 80 24 4 4 1 1 1\ntext\n"
            with self.assertRaises(e.Problem):
                controls.act("a", rev, keys=["Down"])
            with patch.dict(i,kind="codex"), patch.dict(p,codex_turn="one",codex_questions=("q1",)):
                question=controls.read("a")
                p["codex_questions"]=("q2",)
                self.assertNotEqual(question["scope"],controls.read("a")["scope"])
                with self.assertRaises(e.Problem):
                    controls.act("a",question["rev"],keys=["Enter"])
            # Same pane, clock and pixels. Only native ownership changes.
            with patch.dict(i,kind="claude",turn=["b",2],recent_turns=[["a",1]]), \
                    patch.object(native,"replies") as history:
                i["followups"]={e.task_id(i):dict(mode="queue")}
                history.return_value.records=[native.Record((("a",1,"x"),),"pending",None)]
                old=controls.read("a")
                history.return_value.records.append(native.Record((("b",2,"y"),),"pending",None))
                moved=controls.read("a")
                self.assertNotEqual(old["scope"],moved["scope"])
                self.assertNotEqual(old["rev"],moved["rev"])
            self.assertTrue(all(c.args[0]=="display-message" for c in tm.call_args_list))


# A row changes colour but not text. A real CLI may also reorder its choices.
FAKE = r"""
import os, sys, tty
tty.setraw(0)
write=lambda s: os.write(1,s.encode())
write("\033[?1049h\033[?2004h\033[?25l")
def draw(n):
    write("\033[H\033[2J"+sys.argv[1]+"\r\n")
    form=sys.argv[1].startswith("Question ")
    for k,choice in enumerate(sys.argv[2:]):
        prefix=(("> " if k==n else "  ")+str(k+1)+". ") if form else ""
        write(("\033[7m" if k==n else "")+prefix+choice+"\033[0m\r\n")
    if form: write("↑/↓ Navigate · enter Select · esc Skip\r\n")
    write("\033[H")
n=0
draw(n)
while True:
    data=os.read(0,8192)
    if not data: break
    if data.endswith(b"B"):
        n=1-n
        draw(n)
    elif data == b" ":
        write("\033[6;1H*")
    elif data == b"\r":
        write("\033[7;1Hok "+sys.argv[2+n])
    elif data.startswith(b"\033[200~"):
        write("\033[5;1H"+data[6:-6].decode())
"""


@unittest.skipIf(os.name == "nt", "requires tmux")
class Terminals(unittest.TestCase):
    def test_four_native_terminals_one_decision_no_special_child_tools(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = Path(folder.name).resolve()
        suite = "test-"+uuid.uuid4().hex[:12]
        env = dict(os.environ, HOME=str(home), HDECK_INSTANCE=suite)
        args = ["/opt/homebrew/bin/tmux","-u","-L","hdeck-v1-"+suite,"-f",str(CORE/"tmux.conf")]
        self.addCleanup(subprocess.run, [*args,"kill-server"], env=env, capture_output=True)
        def tm(*params):
            return subprocess.check_output([*args,*params],env=env,cwd=home,text=True)
        def hd(*params, fail=False):
            out=subprocess.run([CORE/"hdeck",*params,"--json"],cwd=home,env=env,capture_output=True,
                               text=True,timeout=12)
            self.assertEqual(out.returncode, 3 if fail=="timeout" else 2 if fail else 0, (params,out.stdout,out.stderr))
            return json.loads(out.stdout)
        def read(k):
            return hd("read",k,"--screen")
        root=home/"Library/Application Support/Harness Deck"/suite
        with patch.object(e,"ROOT",root), patch.object(e,"WORKSPACE",str(home)):
            for j,kind in enumerate(e.KINDS):
                target="hd-"+kind
                labels=["PDF","CSV"] if j%2 else ["CSV","PDF"]
                question=["形式を選ぶ","Welche Datei","选择格式","Formato"][j]
                if kind=="agy": question,labels="Question 1/1: Formato",["CSV","Other cities","Write-in..."]
                tm("new-session","-d","-s",target,"-x","80","-y","20",
                   sys.executable,"-c",FAKE,question,*labels)
                item=dict(id=kind,kind=kind,target=target,created=time.time()-10,cwd=str(home),native="")
                if kind=="claude":
                    pid=int(tm("display-message","-pt",target,"#{pane_pid}"))
                    ident=str(uuid.uuid4())
                    sessions=home/".claude/sessions"
                    sessions.mkdir(parents=True)
                    (sessions/f"{pid}.json").write_text(json.dumps(dict(pid=pid,cwd=str(home),
                                                         sessionId=ident,status="needs_input")))
                    item["native"]=ident
                e.save(item)
        events=hd("wait",*e.KINDS,"--until-idle","--timeout","3")
        self.assertEqual([r["event"] for r in events],["attention"]*4)
        screens=hd("read",*e.KINDS,"--screen")
        # One negative example per guard suffices. Use all four clients to
        # verify that the same choice can require different navigation.
        first=screens[0]
        k, rev=first["id"], first["rev"]
        hd("key",k,"Enter",fail=True)
        batch=hd("wait","--any","--timeout","0")
        self.assertEqual({r["id"] for r in batch},set(e.KINDS))
        self.assertEqual({r["event"] for r in batch},{"attention","question"})
        self.assertEqual(hd("wait","--any","--timeout","0",fail="timeout"),[{"event":"timeout"}])
        hd("key",k,"Down","Enter","--if-rev",rev,fail=True)
        hd("paste",k,"not\nsafe","--if-rev",rev,fail=True)
        hd("key",k,"Tab","--if-rev",rev)
        hd("key",k,"Enter","--if-rev",rev,fail=True)
        rev=read(k)["rev"]
        tm("send-keys","-t",first["pane"],"Down")
        changed=read(k)
        self.assertEqual(first["text"],changed["text"])
        self.assertNotEqual(first["styles"],changed["styles"])
        hd("key",k,"Enter",fail=True)  # another operator changed the highlight
        hd("key",k,"Enter","--if-rev",rev,fail=True)
        hd("key",k,"Space","--if-rev",changed["rev"])
        after_space=read(k)
        self.assertIn("*",after_space["text"])
        hd("paste",k,"中文 /more","--if-rev",after_space["rev"])
        screens[0]=read(k)
        self.assertIn("中文 /more",screens[0]["text"])
        self.assertNotIn("ok ",screens[0]["text"])
        for row in screens:
            k=row["id"]
            self.assertFalse(row["cursor"]["visible"])
            if k=="agy":
                form=next(r for r in hd("inspect") if r["id"]==k)
                self.assertEqual((form["custom"],form["options"][1]),(3,"Other cities"))
                self.assertIn("ok Other cities",hd("choose",k,"Other cities")["text"])
                continue
            selected=next(y for y, _, sgr in row["styles"] if sgr=="7")
            if row["text"].splitlines()[selected]!="PDF":
                hd("key",k,"Down","--if-rev",row["rev"])
                row=read(k)
            hd("key",k,"Enter","--if-rev",row["rev"])
            self.assertIn("ok PDF",read(k)["text"])
