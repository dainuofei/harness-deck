"""Offline integration test against a fresh, isolated tty. No inference or user project."""
import contextlib, os, sys, time, uuid, unittest, subprocess, shutil
from pathlib import Path
if "engine" not in sys.modules:
    os.environ["HDECK_INSTANCE"] = "test-" + uuid.uuid4().hex[:12]
ROOTDIR=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOTDIR/"core"))
import engine as e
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
        self.i=dict(id="desk",target=self.target,kind="opencode",created=time.time()-4,manual=False,title="test",cwd=str(e.ROOT),model="",native="")
        e.save(self.i)
        self.assertEqual(e.wait(["desk"],timeout=3,until="READY")[0]["event"],"match")
    def tearDown(self):
        e.tm("kill-session","-t","="+self.target,check=False)
        (e.ROOT/"desk.json").unlink(missing_ok=True)
    def test_ended_pane_stays_listed(self):
        # remain-on-exit can leave pane_pid empty after the process exits.
        e.tm("respawn-pane","-k","-t","="+self.target+":","/bin/sh","-c","exit 0")
        deadline=time.monotonic()+3
        while not e.panes()[self.target]["dead"] and time.monotonic()<deadline:
            time.sleep(.05)
        row=next(i for i in e.listing(True) if i["id"]=="desk")
        self.assertEqual((row["state"],row["exit"]),("ended","0"))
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
    @contextlib.contextmanager
    def browser(self, name="tty"):
        outer=["/opt/homebrew/bin/tmux","-L",e.SUITE+"-"+name,"-f","/dev/null"]
        def run(*args):
            return subprocess.check_output(outer+list(args),text=True)
        def key(*keys): run("send-keys","-t","screen",*keys)
        def until(needle):
            end=time.monotonic()+5
            while time.monotonic()<end:
                s=run("capture-pane","-t","screen","-p")
                if needle in s: return
                time.sleep(.1)
            self.fail(f"{needle} not visible. {s}")
        try:
            run("new-session","-d","-s","screen","-x","119","-y","34","env","-u","TMUX","-u","TMUX_PANE","TERM=xterm-256color",str(ROOTDIR/"core/hdeck"))
            run("set-option","-g","status","off")
            until("READY")
            yield key,until
        finally:
            subprocess.run(outer+["kill-server"],capture_output=True)

    def assert_close_blocked(self):
        result=subprocess.run([str(ROOTDIR/"core/hdeck"),"close","desk","--yes","--json"],
                              text=True,capture_output=True,timeout=5)
        self.assertEqual(result.returncode,2)
        self.assertIn("查看或接管中",result.stdout)
        self.assertIn(self.target,e.panes())

    def test_manual_delete_from_list(self):
        e.handoff("desk",True)
        e.read("desk",delta=True)
        with self.browser() as (key,until):
            key("d")
            until("End test?")
            self.assert_close_blocked()
            key("Enter")  # Cancel is the default.
            until("Sessions")
            self.assertTrue(e.load("desk")["manual"])
            self.assertIn("READY",e.capture(self.i))
            key("d")
            until("End test?")
            key("Down","Enter")
            until("New session")
            self.assertNotIn(self.target,e.panes())
            self.assertFalse((e.ROOT/"desk.json").exists())
            self.assertFalse((e.ROOT/"desk.last").exists())
            key("C-c","C-c")

    def test_confirmed_close_with_viewer(self):
        with self.browser("viewer") as (view,seen), self.browser() as (key,until):
            view("Right")
            seen("Ctrl+]  take")
            self.assertFalse(e.load("desk")["manual"])
            self.assert_close_blocked()
            key("d")
            until("End test in all windows?")
            key("Down","Right")
            until("New session")
            seen("New session")
            self.assertNotIn(self.target,e.panes())

    def test_close_confirmation_is_bound_to_original_session(self):
        e.handoff("desk",True)
        with self.assertRaisesRegex(e.Problem,"会话已更换"):
            e.remove("desk",confirmed_target="hd-previous")
        self.assertTrue(e.load("desk")["manual"])
        self.assertIn("READY",e.capture(self.i))

    def test_takeover(self):
        pid=e.getpane(self.i)["pid"]
        with self.browser() as (key,until):
            key("Right")
            until("Ctrl+]  take")
            key("x","y","z")
            e.send("desk","BOT")
            time.sleep(.2)
            self.assertNotIn("xyz",e.capture(self.i))
            self.assertIn("BOT\n",e.capture(self.i)+"\n")
            e.press("desk",["Escape"])
            until("CANCELLED")
            key("C-]")
            until("Ctrl+[  release")
            self.assertRaises(e.Problem,e.send,"desk","block")
            self.assertRaises(e.Problem,e.press,"desk",["Enter"])
            self.assertRaises(e.Problem,e.remove,"desk")
            key("C-]")  # taking control again must not release it
            key("人工草稿")
            until("人工草稿")
            self.assertIn("人工草稿",e.read("desk")["text"])
            key("Escape")
            until("人工草稿CANCELLED")
            key("C-c")
            until("INTERRUPTED")
            self.assertTrue(e.load("desk")["manual"])
            key("-l", "\x1b[91;5u")
            until("Ctrl+]  take")
            self.assertFalse(e.load("desk")["manual"])
            key("-l", "\x1b[91;5u")
            time.sleep(.25)
            until("Ctrl+]  take")
            self.assertFalse(e.load("desk")["manual"])
            key("Left")
            until("Sessions")
            key("C-]")
            until("Ctrl+[  release")
            key("C-\\")
            until("Sessions")
            self.assertEqual(e.wait(["desk"],timeout=0)[0]["event"],"manual")
            key("-l", "\x1b[91;5u")
            until("idle")
            self.assertFalse(e.load("desk")["manual"])
            key("C-]")
            until("Ctrl+[  release")
            key("C-\\")
            until("Sessions")
            key("Right")
            until("Ctrl+]  take")
            key("-l", "\x1b[91;5u")
            time.sleep(.25)
            until("Ctrl+]  take")
            self.assertFalse(e.load("desk")["manual"])
            key("F2")
            until("Ctrl+[  release")
            key("F2")
            until("Ctrl+]  take")
            self.assertFalse(e.load("desk")["manual"])
            self.assertEqual(e.getpane(self.i)["pid"],pid)
            key("Left")
            until("Sessions")
            key("C-c","C-c")
    def test_trust(self):
        e.tm("send-keys","-t","="+self.target+":","-l","Trust this folder?")
        time.sleep(.1)
        self.assertEqual(e.read("desk")["state"],"attention")
        self.assertRaises(e.Problem,e.send,"desk","no")
        self.assertRaises(e.Problem,e.press,"desk",["Enter"])

if __name__=="__main__":
    try: unittest.main(verbosity=2)
    finally:
        e.tm("kill-server",check=False)
        shutil.rmtree(e.ROOT)
