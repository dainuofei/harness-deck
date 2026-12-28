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
import os,sys,termios,tty
tty.setraw(0)
print('\x1b[?2004h\r\nREADY\r\n',end='',flush=True)
while True:
 x=os.read(0,4096)
 if x==b'\x1b': x=b'CANCELLED'
 if x==b'\x03': x=b'INTERRUPTED'
 x=x.replace(b'\x1b[200~',b'').replace(b'\x1b[201~',b'').replace(b'\r',b'\r\n')
 os.write(1,x)
"""

class Test(unittest.TestCase):
    def setUp(self):
        e.init()
        self.target="hd-"+uuid.uuid4().hex
        e.tm("new-session","-d","-s",self.target,"-x","112","-y","36",sys.executable,"-c",TEST)
        # Match create() even when the test HOME is under a symlink such as /tmp on macOS.
        self.i=dict(id="desk",target=self.target,kind="opencode",created=time.time()-4,title="test",cwd=str(e.ROOT.resolve()),model="",native="")
        e.save(self.i)
        self.assertEqual(e.wait(["desk"],timeout=3,until="READY")[0]["event"],"match")
    def tearDown(self):
        if (e.workspace_dir()/"desk.json").exists():
            e.remove("desk")
    def end_pane(self,command="exit 0"):
        e.tm("respawn-pane","-k","-t","="+self.target+":","/bin/sh","-c",command)
        deadline=time.monotonic()+3
        while not e.panes()[self.target]["dead"] and time.monotonic()<deadline:
            time.sleep(.05)
        self.assertTrue(e.panes()[self.target]["dead"])
    def test_ended_pane_stays_listed(self):
        # remain-on-exit can leave pane_pid empty after the process exits.
        self.end_pane()
        row=next(i for i in e.listing(True) if i["id"]=="desk")
        self.assertEqual((row["state"],row["exit"]),("ended","0"))

    def test_codex_private_title_is_only_an_id_and_text_cannot_override_events(self):
        self.i["kind"]="codex"
        e.save(self.i)
        prefix=str(uuid.uuid4())[:29]+"... | "
        with patch.object(native,"codex_identity",return_value=""), \
             patch.object(native,"lifecycle",return_value=("idle",100)):
            for label in ("Ready","Working ⠼","Working [ ! ] Action Required","任意"):
                e.tm("select-pane","-t","="+self.target+":","-T",prefix+label)
                self.assertEqual(e.listing(True)[0]["state"],"idle")
                read=e.read("desk")
                self.assertEqual((read["state"],read["state_source"]),("idle","native"))
                self.assertEqual(e.wait(["desk"],timeout=0,until_idle=True)[0]["event"],"idle")

    def test_invalid_instance_is_a_cli_error(self):
        for bad in ("Dev", "work_2", "", "x"*33):
            p=subprocess.run([ROOTDIR/"core/hdeck","list","--json"],text=True,capture_output=True,
                             env=dict(os.environ,HDECK_INSTANCE=bad))
            self.assertEqual((p.returncode,p.stderr),(2,""))
            self.assertIn("HDECK_INSTANCE",json.loads(p.stdout)["error"])

    def test_codex_reads_ghostty_colours_at_startup_on_an_existing_server(self):
        probe=r"""
import os, tty
tty.setraw(0)
for code in (b'10', b'11'):
    os.write(1, b'\033]' + code + b';?\033\\')
    print(repr(os.read(0, 128)), end='\r\n', flush=True)
print('DONE', flush=True)
os.read(0, 1)
"""
        real_tm=e.tm
        def offline(*args,**kwargs):
            if args[0]=="new-session":
                args=(*args[:args.index("/bin/zsh")],sys.executable,"-c",probe,*args[args.index(";"):])
            return real_tm(*args,**kwargs)
        config="background = #262427\nforeground = #fcfcfa\n"
        with patch.object(e,"tm",offline), patch.object(subprocess,"check_output",return_value=config):
            item=e.create("codex","colour")
        self.addCleanup(e.remove,"colour")
        self.assertEqual(e.wait(["colour"],timeout=3,until="DONE")[0]["event"],"match")
        raw=e.capture(item)
        self.assertIn("10;rgb:fcfc/fcfc/fafa",raw)
        self.assertIn("11;rgb:2626/2424/2727",raw)
        self.assertEqual(e.tm("display-message","-p","-t","="+self.target+":","#{pane_fg} #{pane_bg}").strip(),
                         "default default")

    def test_codex_colour_fallback(self):
        for config in ("", "foreground = #ffffff\nbackground = invalid\n",
                       "foreground = #000000\nbackground = #000000\n"):
            with patch.object(subprocess,"check_output",return_value=config):
                self.assertEqual(e.codex_window_style(),"fg=#ffffff,bg=#282c34")
        with patch.object(subprocess,"check_output",side_effect=FileNotFoundError):
            self.assertEqual(e.codex_window_style(),"fg=#ffffff,bg=#282c34")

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

    def test_legacy_fzf_records_use_tab_and_nul(self):
        data=subprocess.check_output([ROOTDIR/"core/hdeck","_rows"])
        self.assertEqual(data.split(b"\0"),[b"desk\ttest",*(f"+{k}\t+ {k}".encode() for k in e.KINDS),b""])

    def test_rename_rechecks_selection_before_and_after_picker(self):
        with patch.object(tui,"picker") as picker:
            with self.assertRaisesRegex(e.Problem,"已更换"):
                tui.perform("rename","desk",displayed_target="hd-old")
            picker.assert_not_called()
        def replace(*args):
            e.save(dict(self.i,target="hd-new",title="New"))
            return "Late"
        try:
            with patch.object(tui,"picker",replace), self.assertRaisesRegex(e.Problem,"已更换"):
                tui.perform("rename","desk")
            self.assertEqual(e.load("desk")["title"],"New")
        finally:
            e.save(self.i)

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

    def test_auto_cleanup_requires_exact_target_and_clean_exit(self):
        self.assertFalse(e.remove("desk",exited_target=self.target))
        self.end_pane("exit 1")
        self.assertFalse(e.remove("desk",exited_target=self.target))
        self.end_pane()
        self.assertFalse(e.remove("desk",exited_target="hd-old"))
        self.assertIn(self.target,e.panes())
        self.assertTrue(e.remove("desk",exited_target=self.target))
        self.assertFalse(e.remove("desk",exited_target=self.target))

    def test_wait_reports_end_after_concurrent_cleanup(self):
        args=deck.parser().parse_args(["wait","desk","--until","NEVER","--timeout","4"])
        capture=e.screen_pair
        def clean(item):
            screen=capture(item)
            self.end_pane()
            e.remove("desk",exited_target=self.target)
            return screen
        with patch.object(e,"screen_pair",side_effect=clean):
            result,=deck.execute(args)
        self.assertEqual((result["id"],result["event"]),("desk","ended"))
        self.assertEqual(result["cause"],"removed")
        self.assertRaises(e.Problem,deck.execute,args)

    def test_manual_codex_wrapped_exit_matches_resume_menu(self):
        ident=str(uuid.uuid4())
        self.i.update(kind="codex")
        e.save(self.i)
        e.tm("resize-window","-t","="+self.target+":","-x","41","-y","36")
        self.end_pane("echo 'To continue this session, run:'; echo '  codex resume "+ident+"'; "
                      "echo 'Or run codex resume --all and select HD offline test.'")
        self.assertNotIn(ident,e.capture(self.i))
        browser=tui.Browser("desk")
        browser.size=(74,36)
        browser.body_width=41
        browser.index()
        with patch.object(native,"saved_record",return_value=(ident,"test",1)), \
             patch.object(tui,"confirm",return_value=False) as confirm:
            browser.sample()
            self.assertEqual(browser.recovery_reason,"")
            self.assertIsNone(tui.perform("open","desk"))
            confirm.assert_called_once_with("Resume test · "+ident+"?","Resume")
        self.assertEqual(e.load("desk"),self.i)

    def test_ended_claude_shows_scrolled_error_and_offers_recovery(self):
        self.i.update(kind="claude",native=str(uuid.uuid4()))
        e.save(self.i)
        self.end_pane("echo 'READY No conversation found with session ID'; exit 1")
        self.assertIn("No conversation found",e.read("desk")["text"])
        result=deck.execute(deck.parser().parse_args(["result","desk"]))
        self.assertIn("No conversation found",result["text"])
        with self.browser("ended","take","desk") as (key,until):
            self.assertIn("No conversation found",until("→ Reopen"))
            key("Right")
            self.assertIn("Choose from project history",until("Start a new conversation here"))
            key("Escape")
            until("→ Reopen")
            self.assertEqual(e.items(),[self.i])
        args=deck.parser().parse_args(["new","claude","--cwd",self.i["cwd"],"--resume",self.i["native"]])
        with patch.object(deck,"create") as create, self.assertRaisesRegex(e.Problem,"未保存"):
            deck.execute(args)
        create.assert_not_called()

    def test_reopen_claude_with_and_without_saved_conversation(self):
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
        transcript.write_text('{"type":"mode"}\n')
        with patch.object(native,"project",return_value=e.ROOT), patch.object(e,"tm",offline_tm):
            other=dict(self.i,id="other",target="hd-other")
            with patch.object(tui,"picker",return_value="history"), patch.object(tui,"recall",return_value=other) as recall:
                self.assertEqual(tui.perform("open","desk"),other)
                recall.assert_called_once_with("claude",self.i["cwd"],replace=self.i)
            self.assertFalse(launches)
            transcript.write_text('{"type":"custom-title","customTitle":"Saved chat"}\n' +
                                  json.dumps(dict(type="user",cwd=self.i["cwd"],isMeta=True,
                                                  message=dict(content="metadata")))+"\n")
            self.assertEqual(native.history("claude",self.i["cwd"])[0]["title"],"Saved chat")
            e.read("desk",delta=True)
            with patch.object(tui,"confirm",return_value=True):
                self.assertEqual(tui.perform("open","desk"), e.load("desk"))
            self.assertEqual(launches,[("claude","--resume",self.i["native"],"--model","example")])
            self.assertNotIn(self.target,e.panes())
            self.assertFalse((e.workspace_dir()/"desk.last").exists())
            self.assertRaisesRegex(e.Problem,"已更换",tui.reopen,self.i,"")
            current=e.load("desk")
            self.assertRaisesRegex(e.Problem,"仍在运行",tui.reopen,current,"")
            self.target=current["target"]
            self.end_pane()
            transcript.unlink()
            def rename_then_reopen(*args):
                with patch.object(tui,"picker",return_value="Latest"):
                    tui.perform("rename","desk")
                return "new"
            with patch.object(tui,"picker",rename_then_reopen):
                self.assertEqual(tui.perform("open","desk"), e.load("desk"))
            item,=e.items()
            self.assertNotEqual(item["native"],self.i["native"])
            self.assertEqual(launches[1],("claude","--session-id",item["native"],"--model","example"))
            self.assertEqual((item["id"],item["title"],item["cwd"]),("desk","Latest",self.i["cwd"]))
            self.assertIn("Latest",e.tm("show-options","-v","-t",item["target"],"@deck-title"))
            self.assertEqual(set(e.panes()),{item["target"]})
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
        e.press("desk",["Escape"])
        self.assertIn("CANCELLED",e.read("desk")["text"])
        self.assertEqual(e.wait(["desk"],timeout=.2,until="NEVER")[0]["event"],"timeout")

    def test_a_screen_version_cannot_be_used_on_an_identical_replacement(self):
        old=e.read("desk")
        e.remove("desk")
        self.target="hd-"+uuid.uuid4().hex
        e.tm("new-session","-d","-s",self.target,"-x","112","-y","36",sys.executable,"-c",TEST)
        self.i=dict(self.i,target=self.target)
        e.save(self.i)
        event,=e.wait(["desk"],timeout=3,until="READY")
        current=e.read("desk")
        self.assertEqual(event["event"],"match")
        self.assertEqual(old["text"],current["text"])
        self.assertNotEqual(old["rev"],current["rev"])
        self.assertEqual(event["rev"],current["rev"])
        self.assertEqual(deck.execute(deck.parser().parse_args(["result","desk"]))["rev"],current["rev"])
        for op in (["send","desk","old"],["key","desk","Up"],["interrupt","desk"],["close","desk","--yes"]):
            with self.subTest(op=op), self.assertRaisesRegex(e.Problem,"画面已变"):
                deck.execute(deck.parser().parse_args([*op,"--if-rev",old["rev"]]))
        self.assertEqual(e.read("desk")["rev"],current["rev"])
        self.assertEqual(e.send("desk","new",expected=current["rev"]),current["rev"])

    def test_an_explicit_empty_or_legacy_screen_guard_never_sends(self):
        legacy=e.revision(e.capture(self.i))
        for value in ("",legacy):
            with self.subTest(value=value), self.assertRaisesRegex(e.Problem,"画面已变"):
                e.send("desk","old",expected=value)
            with self.subTest(value=value), self.assertRaisesRegex(e.Problem,"画面已变"):
                e.press("desk",["Enter"],expected=value)
        # A read-only wait can still recognize a pre-upgrade before value.
        self.assertEqual(e.wait(["desk"],timeout=0,until="READY",after=legacy)[0]["event"],"timeout")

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

    def test_queue_uses_current_codex_shortcut_only_after_paste(self):
        hint="› next\n─────────\n  tab to queue message\n"
        for kind,queue,footer,key in (
            ("codex",True,hint,"Tab"),
            ("codex",True,"› next\n─────────\n  ? for shortcuts\n","Enter"),
            ("codex",False,hint,"Enter"),
            ("opencode",True,hint,"Enter"),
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
                with patch.object(e,"tm",simulate), patch.object(e,"paste",lambda i,b:events.append(b)), \
                        patch.object(e,"screen_pair",return_value=(field, field)):
                    if key is None:
                        with self.assertRaises(e.Problem) as error:
                            e.send("desk","next")
                        self.assertEqual(error.exception.details,dict(pasted=True,submitted=False))
                        self.assertEqual(events,[b"next","check"])
                        continue
                    e.send("desk","next",queue=queue)
                self.assertEqual(events,[b"next","check",key])

    def test_claude_spaces_at_home_restore_cursor_and_prevent_submission(self):
        item = dict(self.i, kind="claude")
        def field(text):
            return "────────\n❯\xa0"+text+"\033[7m \033[0m\n────────\n"
        for spaces in ("", " ", "   "):
            with self.subTest(spaces=spaces):
                sent = []
                def display(cmd, *args):
                    if cmd=="display-message":
                        return "2 1 0\n"+field("")
                    if cmd=="capture-pane":
                        return field(spaces)
                    self.assertEqual(cmd, "send-keys")
                    sent.append(args[-1])
                    return ""
                with patch.object(e, "tm", display), patch.object(e.time, "sleep"):
                    self.assertEqual(e.draft(item), bool(spaces))
                self.assertEqual(sent, ["End","Home"] if spaces else ["End"])

    def test_claude_visible_draft_never_receives_a_cursor_probe(self):
        grid = "2 1 0\n────────\n❯\xa0\033[7m字\033[0m\n────────\n"
        with patch.object(e, "tm", return_value=grid) as send:
            self.assertTrue(e.draft(dict(self.i, kind="claude")))
        self.assertEqual(send.call_count, 1)

    def test_wrapped_busy_text_is_searchable_but_never_a_status(self):
        text="Processing sample 1 of 3 · Esc to interrupt"
        e.tm("resize-window","-t","="+self.target+":","-x","32","-y","12")
        e.tm("send-keys","-t","="+self.target+":","-l",text)
        self.assertEqual(e.wait(["desk"],timeout=2,until="interrupt")[0]["event"],"match")
        plain=e.read("desk")
        raw=e.read("desk",raw=True)
        self.assertIn("Esc t\no interrupt",plain["text"])
        self.assertIn(text,raw["text"])
        self.assertEqual(e.wait(["desk"],timeout=0,until=text)[0]["event"],"match")
        self.assertEqual(raw["rev"],e.screen_revision(self.i,e.screen_pair(self.i)[0]))
        self.assertEqual(plain["rev"],raw["rev"])
        result=deck.execute(deck.parser().parse_args(["result","desk"]))
        for row in (plain,raw,result,e.listing(True)[0]):
            self.assertEqual(row["state"],"unknown")
        self.assertEqual(e.wait(["desk"],idle=0,timeout=0)[0]["event"],"quiet")
        self.assertFalse(e.read("desk")["busy_seen"])

    def test_explicit_line_break_does_not_form_a_busy_hint(self):
        e.tm("send-keys","-t","="+self.target+":","-l","Esc t\ro interrupt")
        self.assertEqual(e.wait(["desk"],timeout=2,until="interrupt")[0]["event"],"match")
        self.assertIn("Esc t\no interrupt",e.read("desk",raw=True)["text"])
        self.assertEqual(e.wait(["desk"],timeout=0,until="Esc to interrupt")[0]["event"],"timeout")
        self.assertNotEqual(e.read("desk")["state"],"busy")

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

    def test_confirmed_close_with_viewer(self):
        with self.browser("viewer") as (view,seen), self.browser() as (key,until):
            view("Right")
            seen("← List")
            key("d")
            until("End test in all windows?")
            key("Down","Right")
            until("New session")
            seen("New session")
            self.assertNotIn(self.target,e.panes())

    def test_close_confirmation_is_bound_to_original_session(self):
        with self.assertRaisesRegex(e.Problem,"会话已更换"):
            e.remove("desk",confirmed_target="hd-previous")
        self.assertIn("READY",e.capture(self.i))

    def test_close_from_stale_list_or_actions_never_offers_the_replacement(self):
        for action in ("close","actions"):
            with self.subTest(action=action), patch.object(tui,"tty"), \
                 patch.object(tui,"Browser") as browser, \
                 patch.object(tui,"actions",side_effect=["close",""]), \
                 patch.object(tui,"confirm",return_value=False) as confirm:
                view=browser.return_value
                view.query,view.pos=None,0
                view.shown=[dict(self.i,target="hd-previous")]
                view.run.side_effect=[(action,"desk"),("quit","desk")]
                tui.menu("desk")
                confirm.assert_not_called()
                self.assertIn("会话已更换",browser.call_args.args[1])
                self.assertIn("READY",e.capture(self.i))

    def test_take_and_focus_input_pass_the_selected_target_to_the_next_view(self):
        for action in ("take", "actions"):
            with self.subTest(action=action), patch.object(tui,"tty"), \
                 patch.object(tui,"Browser") as browser, patch.object(tui,"actions",side_effect=["open",""]):
                view=browser.return_value
                view.query,view.pos=None,0
                view.shown=[self.i]
                view.run.side_effect=([("actions","desk")] if action=="actions" else [])+[("quit","desk")]
                tui.menu("desk",focus=action=="take")
                self.assertEqual(view.run.call_args.args,(self.target,))

    def test_focus_checks_the_displayed_terminal_not_just_the_id(self):
        self.assertNotIn("target",e.listing(True)[0])
        browser=tui.Browser("desk")
        browser.index()
        self.assertEqual(browser.shown[0]["target"],self.target)
        with self.assertRaisesRegex(e.Problem,"会话已更换"):
            tui.perform("open","desk",displayed_target="hd-previous")
        browser.size=(100,24)
        browser.body_width=70
        # Keep even the title, kind and directory identical.
        replacement=dict(self.i,target="hd-replacement")
        with patch.object(e,"load",return_value=replacement), \
             patch.object(e,"getpane") as getpane, patch("screen.Pane") as attach:
            with self.assertRaisesRegex(e.Problem,"会话已更换"):
                browser.focus()
            getpane.assert_not_called()
            attach.assert_not_called()
            with patch.object(e,"capture") as capture:
                browser.sample()
                capture.assert_not_called()
        # An unrelated title change does not prevent normal focus.
        e.save(dict(self.i,title="New title"))
        with patch("screen.Pane") as attach:
            browser.focus()
            self.assertEqual(attach.call_args.args[0]["target"],self.target)
            browser.blur()

    def test_create_respects_registration_volume_case_sensitivity(self):
        # Never launch a real client, including on a case-sensitive volume.
        alias=e.workspace_dir()/"Desk.json"
        with patch.object(e,"tm") as launch:
            if alias.exists():
                with self.assertRaisesRegex(e.Problem,"ID 已使用"):
                    e.create("codex","Desk")
                launch.assert_not_called()
            else:
                self.addCleanup(alias.unlink,missing_ok=True)
                new=e.create("codex","Desk")
                self.assertEqual(e.load("Desk"),new)
        self.assertEqual(e.load("desk"),self.i)
        self.assertEqual(set(e.panes()),{self.target})

    def test_legacy_manual_session(self):
        (e.workspace_dir()/"desk.json").write_text(json.dumps(dict(self.i,manual=True)))
        self.assertNotIn("manual",e.listing()[0])
        self.assertNotEqual(e.wait(["desk"],timeout=0)[0]["event"],"manual")
        e.send("desk","usable")
        self.assertNotIn("manual",e.load("desk"))
        self.assertIn("usable",e.capture(self.i))

    def test_shared_input(self):
        pid=e.getpane(self.i)["pid"]
        with self.browser() as (key,until):
            key("x","y","z","Right")
            self.assertIn("Sessions", until("← List"))
            self.assertNotIn("xyz",e.capture(self.i))
            e.send("desk","BOT")
            until("BOT")
            e.press("desk",["Escape"])
            until("CANCELLED")
            key("人工草稿")
            until("人工草稿")
            self.assertIn("人工草稿",e.read("desk")["text"])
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

    def test_one_character_draft(self):
        with self.browser() as (key,until):
            key("Right","字")
            until("字")
            key("C-\\")
            until("→ Input")
            with self.assertRaisesRegex(e.Problem,"草稿"):
                e.send("desk","oops")
            self.assertNotIn("oops",e.capture(self.i))

    def test_send_preserves_the_whole_draft_even_with_queue(self):
        # vared reads text into a variable. It never executes the draft.
        for text,home in (("明天",True),("!",False),("hello",True)):
            with self.subTest(text=text):
                target="="+self.target+":"
                e.tm("respawn-pane","-k","-t",target,"/bin/zsh","-dfc",
                     'bindkey -e; x=""; vared -p "› " x; print -r -- "RECEIVED $x"; exec /bin/sleep 10')
                self.assertEqual(e.wait(["desk"],timeout=2,until="›")[0]["event"],"match")
                e.tm("send-keys","-t",target,"-l",text)
                if home: e.tm("send-keys","-t",target,"C-a")
                deadline=time.monotonic()+2
                while time.monotonic()<deadline:
                    if text in e.capture(self.i) and e.getpane(self.i)["x"]==(2 if home else 3):
                        break
                    time.sleep(.01)
                else: self.fail("editor did not display the requested draft")
                before=e.capture(self.i)
                with self.assertRaisesRegex(e.Problem,"草稿"):
                    e.send("desk","BOT",queue=True)
                self.assertEqual(e.capture(self.i),before)
                self.assertNotIn("sent",e.load("desk"))
                e.tm("send-keys","-t",target,"Enter")
                self.assertEqual(e.wait(["desk"],timeout=2,until="RECEIVED "+text)[0]["event"],"match")

    def test_pending_send_cannot_follow_a_reused_id(self):
        starting=dict(self.i,created=time.time())
        replacement=dict(self.i,target="hd-replacement")
        with patch.object(e,"load",side_effect=[starting,replacement]), \
             patch.object(e.time,"sleep"), patch.object(e,"paste") as paste:
            with self.assertRaisesRegex(e.Problem,"会话已更换.*未发送"):
                e.send("desk","old task",queue=True)
            paste.assert_not_called()
        self.assertNotIn("sent",e.load("desk"))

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

    def test_agy_notice_above_empty_editor_allows_left(self):
        e.save(dict(self.i, kind="agy"))
        with self.browser() as (key,until):
            key("Right")
            until("← List")
            key("-l"," ┃ esc to dismiss   \r────────\r>   \r────────\r? for shortcuts\033[2A\033[3G")
            until("? for shortcuts")
            key("Left")
            until("→ Input")
            key("Right")
            until("← List")
            key("X")
            until("> X")
            key("Left")
            until("← List")
            key("Left")
            self.assertIn("> X",until("→ Input"))

    def test_menu_keeps_direction_keys(self):
        with self.browser() as (key,until):
            key("Right")
            until("← List")
            key("-l","Select model\rEnter to select\r› choice\r\033[1A\033[3G")
            until("Enter to select")
            key("Left","X")
            # The echo fixture renders Left as a cursor move within the menu.
            self.assertIn("›Xchoice",until("›Xchoice"))
            key("C-\\")
            until("→ Input")

    def test_concurrent_windows_and_cli(self):
        with self.browser("one","take","desk") as (first,seen), self.browser("two","view","desk") as (second,until):
            self.assertIn("Sessions",seen("← List"))
            until("→ Input")
            second("Right")
            until("← List")
            first("ONE")
            until("ONE")
            second("TWO")
            seen("ONETWO")
            e.press("desk",["Escape"])
            until("CANCELLED")
            first("C-\\")
            seen("→ Input")
            second("SECOND")
            seen("SECOND")
            result=subprocess.run([str(ROOTDIR/"core/hdeck"),"close","desk","--yes","--json"],
                                  text=True,capture_output=True,timeout=5)
            self.assertEqual(result.returncode,0,result.stdout)
            seen("New session")
            until("New session")

    def test_quoted_trust_is_not_a_modal_but_disabled_editor_blocks_input(self):
        e.tm("send-keys","-t","="+self.target+":","-l","Trust this folder?")
        time.sleep(.1)
        self.assertNotEqual(e.read("desk")["state"],"attention")
        e.tm("send-keys","-t","="+self.target+":","-l","\033[?1049h\033[?25l")
        time.sleep(.1)
        self.assertEqual(e.read("desk")["state"],"attention")
        self.assertRaises(e.Problem,e.send,"desk","no")
        self.assertRaises(e.Problem,e.press,"desk",["Enter"])

if __name__=="__main__":
    try: unittest.main(verbosity=2)
    finally:
        e.tm("kill-server",check=False)
        shutil.rmtree(e.ROOT)
