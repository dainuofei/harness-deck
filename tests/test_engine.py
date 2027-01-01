"""Offline integration test against a fresh, isolated tty. No inference or user project."""
import contextlib, json, os, sys, time, uuid, unittest, subprocess, shutil
from pathlib import Path
from unittest.mock import patch
if "engine" not in sys.modules:
    os.environ["HDECK_INSTANCE"] = "test-" + uuid.uuid4().hex[:12]
ROOTDIR=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOTDIR/"core"))
import engine as e
import deck, native, tui
if not e.SUITE.startswith("test-"):
    raise RuntimeError("Expected a disposable tmux server")
TEST=r"""
import os,tty
tty.setraw(0)
print('\x1b[?2004h\r\nREADY\r\n',end='',flush=True)
while True:
 x=os.read(0,4096)
 if x==b'\x1b': x=b'CANCELLED'
 if x==b'\x03': x=b'INTERRUPTED'
 x=x.replace(b'\x1b[200~',b'').replace(b'\x1b[201~',b'').replace(b'\r',b'\r\n')
 os.write(1,x)
"""

@unittest.skipIf(os.name == "nt", "tmux integration; see test_windows for ConPTY")
class Test(unittest.TestCase):
    def setUp(self):
        e.init()
        self.addCleanup(self.close_desk)
        self.open_desk()

    def open_desk(self):
        self.target="hd-"+uuid.uuid4().hex
        e.tm("new-session","-d","-s",self.target,"-x","112","-y","36",sys.executable,"-c",TEST)
        # Match create() even when the test HOME is under a symlink such as /tmp on macOS.
        self.i=dict(id="desk",target=self.target,kind="opencode",created=time.time()-4,title="test",cwd=str(e.ROOT.resolve()),model="",native="")
        e.save(self.i)
        # Wait for the terminal's first paint without a full polling interval per test.
        deadline = time.monotonic() + 3
        while "READY" not in e.capture(self.i):
            if time.monotonic() >= deadline:
                self.fail("echo terminal did not start")
            time.sleep(.02)

    def close_desk(self):
        if (e.workspace_dir()/"desk.json").exists():
            e.remove("desk")

    def end_pane(self):
        e.tm("respawn-pane","-k","-t","="+self.target+":","/bin/sh","-c","exit 0")
        deadline=time.monotonic()+3
        while not e.panes()[self.target]["dead"] and time.monotonic()<deadline:
            time.sleep(.05)
        self.assertTrue(e.panes()[self.target]["dead"])

    def test_read_several_keeps_order_and_partial_results(self):
        hd=[ROOTDIR/"core/hdeck","read"]
        single=json.loads(subprocess.check_output([*hd,"desk","--json"]))
        self.assertEqual(single["id"],"desk")
        p=subprocess.run([*hd,"missing","desk","desk","--delta","-n","1","--json"],
                         capture_output=True,text=True)
        self.assertEqual((p.returncode,p.stderr),(2,""))
        missing,desk=json.loads(p.stdout)
        self.assertIn("没有此会话",missing["error"])
        self.assertEqual(missing["id"],"missing")
        self.assertEqual((desk["id"],desk["text"],desk["rev"]),("desk","READY",single["rev"]))
        self.assertEqual(e.read("desk",delta=True)["text"],"")

    def test_manual_clean_exit_removes_pane_and_registration(self):
        script="import os,tty; tty.setraw(0); print('READY EXIT',flush=True); assert os.read(0,1)==b'\\x04'"
        e.tm("respawn-pane","-k","-t","="+self.target+":",sys.executable,"-c",script)
        self.assertEqual(e.wait(["desk"],timeout=3,until="READY EXIT")[0]["event"],"match")
        e.read("desk",delta=True)
        with self.browser("manual-exit","take","desk") as (key,until):
            until("List   desk")
            key("C-d")
            until("New session")
            self.assertNotIn(self.target,e.panes())
            self.assertFalse((e.workspace_dir()/"desk.json").exists())
            self.assertFalse((e.workspace_dir()/"desk.last").exists())

    def test_reopen_saved_conversation_replaces_only_the_ended_terminal(self):
        self.i.update(kind="claude",native=str(uuid.uuid4()),model="example")
        e.save(self.i)
        self.end_pane()
        real_tm=e.tm
        launches=[]
        def offline_tm(*args,**kwargs):
            if args[0]=="new-session":
                # Exercise registration and cleanup with a real terminal, never run a provider.
                launches.append(args[args.index("hdeck")+1:])
                args=(*args[:args.index("/bin/zsh")],sys.executable,"-c",TEST)
            return real_tm(*args,**kwargs)
        transcript=e.ROOT/(self.i["native"]+".jsonl")
        self.addCleanup(transcript.unlink,missing_ok=True)
        transcript.write_text(json.dumps(dict(type="user",cwd=self.i["cwd"],message=dict(content="hello"))))
        with patch.object(native,"project",return_value=e.ROOT), patch.object(e,"tm",offline_tm):
            e.read("desk",delta=True)
            with patch.object(tui,"confirm",return_value=True):
                self.assertEqual(tui.perform("open","desk"), e.load("desk"))
            self.assertEqual(launches,[("claude","--resume",self.i["native"],"--model","example")])
            self.assertNotIn(self.target,e.panes())
            self.assertFalse((e.workspace_dir()/"desk.last").exists())
            self.assertRaisesRegex(e.Problem,"已更换",tui.reopen,self.i,"")
            current=e.load("desk")
            self.assertRaisesRegex(e.Problem,"仍在运行",tui.reopen,current,"")

    def test_send(self):
        rev=e.read("desk",delta=True)["rev"]
        e.send("desk","中文 A\n第二行 $(echo xyz) ; ' ",expected=rev)
        delta=e.read("desk",delta=True)["text"]
        self.assertIn("中文 A",delta)
        self.assertIn("$(echo xyz)",delta)
        self.assertNotIn("READY",delta)
        self.assertFalse(e.read("desk",delta=True)["text"])
        self.assertRaises(e.Problem,e.send,"desk","oops",expected=rev)
        self.assertRaises(e.Problem,e.send,"desk","X\x1b[201~X")
        self.assertRaises(e.Problem,e.load,"../x")
        deck.controls.act("desk",deck.controls.read("desk")["rev"],keys=["Escape"])
        self.assertIn("CANCELLED",e.read("desk")["text"])

    def test_long_task_and_attachment_paths(self):
        attachment=e.ROOT/"输入 图片.png"
        attachment.write_bytes(b"fixture")
        self.addCleanup(attachment.unlink)
        task="abc\n"*300
        msg,meta=deck.messages.prepare(task,[str(attachment)],kind="opencode")
        path=Path(meta["message_file"])
        self.addCleanup(shutil.rmtree,path.parent)
        self.assertEqual(path.read_text(),task)
        self.assertEqual(path.parent.stat().st_mode & 0o077,0)
        self.assertIn(str(path),msg)
        self.assertIn(str(attachment),msg if not meta.get("file_list") else Path(meta["file_list"]).read_text())
        self.assertLessEqual(len(msg.encode("utf-16-le")),300)
        # The extra ASCII character crosses OpenCode's paste limit even
        # though this prompt still fits in the byte budget.
        edge="x"*124+"🌸"*13
        self.assertEqual(deck.messages.prepare(edge,[],kind="opencode"),(edge,{}))
        staged=e.ROOT/"pending"
        staged.mkdir()
        self.addCleanup(shutil.rmtree,staged,ignore_errors=True)
        with patch.object(deck.messages.tempfile,"mkdtemp",return_value=str(staged)), \
             patch.object(deck,"create",side_effect=e.Problem("unavailable")):
            with self.assertRaisesRegex(e.Problem,"unavailable"):
                deck.execute(deck.parser().parse_args(["new","opencode","--task",edge+"x"]))
        self.assertFalse(staged.exists())
        # Transferring two IDs from one merged answer stages it once.
        args=deck.parser().parse_args(["queue","desk","check","--from","src","a","--from","src","b"])
        def result(key,task):
            return dict(id=key,task=task,tasks=["a","b"],merged=True,phase="final",
                        text="combined",ambiguous=False)
        with patch.object(deck,"read_result",result):
            text,meta=deck.prepare(args,args.text,"codex")
        self.addCleanup(deck.messages.discard,meta)
        copy,=meta["files"]
        self.assertEqual(Path(copy).read_text(),"combined")
        self.assertEqual(meta["sources"][0]["positions"],[1,2])
        self.assertIn(copy,text)
        with patch.object(e,"send",side_effect=OSError("offline")),self.assertRaises(OSError) as failed:
            deck.pilot.send("desk",text,initial=self.i,intent="queue",meta=meta)
        self.assertFalse(failed.exception.details["submitted"])
        self.assertNotIn("delivery",failed.exception.details)
        self.assertFalse(Path(copy).exists())

    def test_a_screen_version_cannot_be_used_on_an_identical_replacement(self):
        old=e.read("desk")
        e.remove("desk")
        self.open_desk()
        current=e.read("desk")
        self.assertEqual(old["text"],current["text"])
        self.assertNotEqual(old["rev"],current["rev"])
        self.assertEqual(deck.execute(deck.parser().parse_args(["result","desk"]))["rev"],current["rev"])
        for op in (["send","desk","old"],["key","desk","Up"],["interrupt","desk"],["close","desk","--yes"]):
            with self.subTest(op=op), self.assertRaisesRegex(e.Problem,"画面已变"):
                deck.execute(deck.parser().parse_args([*op,"--if-rev",old["rev"]]))
        self.assertEqual(e.read("desk")["rev"],current["rev"])
        self.assertEqual(e.send("desk","new",expected=current["rev"]),current["rev"])

    def test_enter_hides_previous_reply_until_the_new_turn_is_published(self):
        old=native.Replies()
        old.answer("complete","OLD","final")
        for screen in (False,True):
            e.save(self.i)
            line="› second" if screen else "› first"
            e.paste(self.i,line.encode(),raw=True)
            self.assertEqual(e.wait(["desk"],timeout=2,until=line)[0]["event"],"match")
            rev=(deck.controls.read if screen else e.read)("desk")["rev"]
            deck.execute(deck.parser().parse_args(["key","desk","Enter","--if-rev",rev]))
            current=e.load("desk")
            with patch.object(native,"replies",return_value=old):
                result=native.report(current,None,"","busy",0)
                self.assertEqual((result["phase"],result["text"]),("pending",""))
                self.assertEqual(native.report(current,None,"","busy",0,previous=True)["text"],"OLD")

    def test_submit_only_after_checking_the_live_editor_and_queue_hint(self):
        queue="▸ /plan same (alt+m to send immediately)\nPress up to edit queued messages"
        self.assertIsNone(e.queue_preview("agy",queue,"same",True,queue))
        self.assertEqual(e.queue_preview("agy",queue,"same",False,""),"queue_line")
        # The submission grace may expire before a cold client links.
        # Wait without pasting until native busy is actually confirmed.
        e.save(dict(self.i,turn=["first",1],sent=time.time()-6))
        states=[("busy","submission"),("unknown","none"),("busy","native")]
        with patch.object(e,"classify",side_effect=states) as classify, patch.object(e.time,"sleep"), \
                patch.object(e,"draft",return_value=True),patch.object(e,"paste") as paste:
            with self.assertRaisesRegex(e.Problem,"草稿"): e.send("desk","next",intent="queue")
            self.assertEqual(classify.call_count,3)
            paste.assert_not_called()
        hint="› next\n─────────\n  tab to queue message\n"
        for kind,queue,footer,key in (
            ("codex",True,hint,"Tab"),
            ("codex",False,hint,"Enter"),
            ("codex",False,hint.replace("›","»"),"Enter"),
            ("codex",False,hint.replace("›","❯"),None),
            ("codex",False,"Pick a format\n\033[7mCSV\033[0m\nPDF\n",None),
        ):
            with self.subTest(kind=kind,queue=queue,key=key):
                e.save(dict(self.i,kind=kind))
                events=[]
                real_tm=e.tm
                def simulate(*args,**kwargs):
                    if args[0]=="display-message" and "#{cursor_x} #{cursor_y} #{cursor_flag}" in args and events:
                        events.append("check")
                        return "6 0 1\n"+footer
                    if args[0]=="send-keys":
                        events.append(args[-1])
                        return ""
                    return real_tm(*args,**kwargs)
                field=e.Screen("› \n","2 0 1")
                with patch.object(e.time,"sleep"), patch.object(e,"tm",simulate), \
                        patch.object(e,"paste",lambda i,b:events.append(b)), \
                        patch.object(e,"screen_pair",return_value=(field, field)):
                    if key is None:
                        with self.assertRaises(e.Problem) as error:
                            e.send("desk","next")
                        self.assertEqual(error.exception.details,dict(pasted=True,submitted=False))
                        self.assertEqual(events,[b"next","check"])
                        continue
                    e.send("desk","next",queue=queue)
                self.assertEqual(events,[b"next","check",key])

    def test_spaces_at_home_restore_cursor_and_prevent_submission(self):
        for kind,marker,visible in (("claude","❯\xa0",False),("claude","❯\xa0",True),("agy","> ",True)):
            def field(spaces, offset=0):
                caret="" if visible else "\033[7m \033[0m"
                return "\n"*offset+"────────\n"+marker+spaces+caret+"\n────────\n",2+len(spaces),1+offset,visible
            for spaces in ("", "   "):
                with patch.object(e,"editor",side_effect=[field(""),field(spaces, int(kind=="agy"))]), \
                        patch.object(e,"tm") as tm, patch.object(e.time,"sleep"):
                    self.assertEqual(e.draft(dict(self.i,kind=kind)),bool(spaces))
                    self.assertEqual([c.args[-1] for c in tm.call_args_list],["End","Home"] if spaces else ["End"])
            if kind=="claude" and visible:
                for hint,blocked in [("\033[2mnext\033[0m",False),("next",True)]:
                    raw,x,y,v=field("")
                    shown=(raw.replace(marker,marker+hint),x,y,v)
                    with patch.object(e,"editor",side_effect=[field(""),shown]), \
                            patch.object(e,"tm"), patch.object(e.time,"sleep"):
                        self.assertEqual(e.draft(dict(self.i,kind=kind)),blocked)

    def test_wrapped_busy_text_is_searchable_but_never_a_status(self):
        text="Processing sample 1 of 3 · Esc to interrupt"
        for op in (["resize","desk","32","12"],["type","desk",text]):
            rev=deck.controls.read("desk")["rev"]
            deck.execute(deck.parser().parse_args([*op,"--if-rev",rev]))
        self.assertEqual(e.wait(["desk"],timeout=2,until="interrupt")[0]["event"],"match")
        plain=e.read("desk")
        raw=e.read("desk",raw=True)
        self.assertIn("Esc t\no interrupt",plain["text"])
        self.assertIn(text,raw["text"])
        self.assertEqual(e.wait(["desk"],timeout=0,until=text)[0]["event"],"match")
        self.assertEqual(plain["rev"],raw["rev"])
        self.assertEqual(plain["state"],"unknown")
        self.assertFalse(plain["busy_seen"])

    @contextlib.contextmanager
    def browser(self, name="tty", *args):
        outer=["/opt/homebrew/bin/tmux","-L",e.SUITE+"-"+name,"-f","/dev/null"]
        def run(*args):
            return subprocess.check_output(outer+list(args),text=True)
        def key(*keys): run("send-keys","-t","screen",*keys)
        def until(needle):
            end=time.monotonic()+5
            while time.monotonic()<end:
                s=run("capture-pane","-t","screen","-p")
                if needle in s: return s
                time.sleep(.1)
            self.fail(f"{needle} not visible. {s}")
        try:
            run("new-session","-d","-s","screen","-x","119","-y","34","env","-u","TMUX","-u","TMUX_PANE","TERM=xterm-256color",str(ROOTDIR/"core/hdeck"),*args)
            run("set-option","-g","status","off")
            until("READY")
            yield key,until
        finally:
            subprocess.run(outer+["kill-server"],capture_output=True)

    def test_delete_from_list(self):
        e.read("desk",delta=True)
        with self.browser() as (key,until):
            key("d")
            until("End test?")
            key("Enter")  # Cancel is the default.
            until("Sessions")
            self.assertIn("READY",e.capture(self.i))
            key("d")
            until("End test?")
            key("Down","Enter")
            until("New session")
            self.assertNotIn(self.target,e.panes())
            self.assertFalse((e.workspace_dir()/"desk.json").exists())
            self.assertFalse((e.workspace_dir()/"desk.last").exists())
            key("C-c","C-c")

    def test_shared_input(self):
        pid=e.getpane(self.i)["pid"]
        with self.browser() as (key,until):
            key("x","y","z","Right")
            self.assertIn("Sessions", until("← List"))
            self.assertNotIn("xyz",e.capture(self.i))
            e.send("desk","BOT")
            until("BOT")
            deck.controls.act("desk",deck.controls.read("desk")["rev"],keys=["Escape"])
            until("CANCELLED")
            scope=deck.controls.read("desk")["scope"]
            key("人工草稿")
            until("人工草稿")
            self.assertNotEqual(scope,deck.controls.read("desk")["scope"])
            with self.assertRaisesRegex(e.Problem,"草稿"):
                e.send("desk","oops",queue=True)
            key("C-\\")
            self.assertIn("人工草稿",until("→ Input"))
            self.assertEqual(e.getpane(self.i)["attached"],0)
            key("Right","续写")
            until("人工草稿续写")
            key("Escape")
            until("续写CANCELLED")
            key("C-c")
            until("INTERRUPTED")
            self.assertEqual(e.getpane(self.i)["pid"],pid)
            key("-l","\x1b[200~粘贴\n第二行\x1b[201~")
            until("第二行")
            key("C-\\","C-c","C-c")

    def test_initial_task_and_stdin_bind_before_sending(self):
        old=dict(self.i,target="hd-old")
        for op,argv in (("create",["new","codex","desk","--task","first"]),
                        ("load",["send","desk","-"])):
            with self.subTest(op=op), patch.object(deck,op,return_value=old), \
                 patch.object(deck,"message",return_value="old task"), patch.object(e,"paste") as paste:
                with self.assertRaisesRegex(e.Problem,"会话已更换.*未发送"):
                    deck.execute(deck.parser().parse_args(argv))
                paste.assert_not_called()
        self.assertNotIn("sent",e.load("desk"))

    def test_left_crosses_lines_before_leaving_the_editor(self):
        # Use a real line editor with a two-cell prompt and no startup files.
        # The draft is never submitted.
        e.tm("respawn-pane","-k","-t","="+self.target+":","/usr/bin/env",
             "PS1=READY\n› ","HISTFILE=/dev/null","/bin/zsh","-dfi")
        with self.browser() as (key,until):
            key("Right")
            until("← List")
            key("Left")
            until("→ Input")
            key("-l","\033[C\033[200~中\nA\033[201~\033[D\033[D")
            until(r"Ctrl+\ List")
            deadline=time.monotonic()+3
            while time.monotonic()<deadline:
                pane=e.getpane(self.i)
                if pane["x"]==4 and pane["y"]==1:
                    break
                time.sleep(.03)
            else:
                self.fail(f"Left did not cross the line break: {pane}")
            key("Left")
            until("← List")
            self.assertEqual(e.getpane(self.i)["x"],2)
            self.assertEqual(e.getpane(self.i)["attached"],1)
            key("Left")
            until("→ Input")
            self.assertIn("› 中\nA",e.capture(self.i))
            key("Right","X")
            until("› X中")
            key("C-\\")
            until("→ Input")

if __name__=="__main__":
    try: unittest.main(verbosity=2)
    finally:
        e.tm("kill-server",check=False)
        shutil.rmtree(e.ROOT)
