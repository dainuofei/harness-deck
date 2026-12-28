"""Offline operator contracts. Never touch existing registrations or user links."""
import io, json, os, subprocess, sys, tempfile, time, unittest, uuid
from pathlib import Path
from unittest.mock import patch

if "engine" not in sys.modules:
    os.environ["HDECK_INSTANCE"]="test-"+uuid.uuid4().hex[:12]
repo=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(repo/"core"))
import deck, engine as e

class Control(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home=Path(temp.name)
        root=patch.object(e,"ROOT",self.home)
        root.start()
        self.addCleanup(root.stop)
        self.i=dict(id="desk",target="desk",kind="codex",native="",created=0)
        self.p=dict(paste=True,activity=0,dead=False,x=2)
        e.save(self.i)

    def test_preflight_checks_even_the_last_link_before_copying(self):
        home=self.home
        dest=home/".local/share/harness-deck"
        (dest/"core").mkdir(parents=True)
        (dest/".hdeck").touch()
        marker=dest/"core/deck.py"
        marker.write_text("previous")
        sym=home/".gemini/config/skills/harness-deck"
        sym.parent.mkdir(parents=True)
        sym.write_text("mine")
        p=subprocess.run([repo/"install.sh"],env=dict(os.environ,HOME=str(home)),capture_output=True,text=True)
        self.assertNotEqual(p.returncode,0)
        self.assertIn(str(sym),p.stderr)
        self.assertEqual((sym.read_text(),marker.read_text()),("mine","previous"))
        self.assertFalse(os.path.lexists(home/".local/bin/hd"))

    def test_pipe_keeps_extra_newlines_and_rejects_over_size(self):
        for raw,keep,body in [("a\r\n",False,"a"),("a\n\n",False,"a\n"),("a\n\n",True,"a\n\n")]:
            with patch.object(sys,"stdin",io.StringIO(raw)):
                self.assertEqual(deck.message("-",keep),body)
        with patch.object(sys,"stdin",io.StringIO("a"*100000+"\n\n")),self.assertRaises(e.Problem):
            e.clean(deck.message("-"))

    def test_explicit_empty_task_rejected_before_launch(self):
        with patch.object(deck,"create") as create:
            for msg in ("","  ","-"):
                with patch.object(sys,"stdin",io.StringIO("")), self.assertRaises(e.Problem):
                    deck.execute(deck.parser().parse_args(["new","codex","--task",msg]))
            create.assert_not_called()

    def test_created_is_independent_of_readiness_and_submission(self):
        with patch.object(deck,"create",return_value=self.i),patch.object(deck,"panes",return_value={"desk":self.p}), \
             patch.object(deck,"capture",return_value="› "),patch.object(deck,"observe_draft",return_value=False):
            new=deck.parser().parse_args(["new","codex"])
            self.assertTrue(deck.execute(new)["ready"])
            self.p["dead"]=True
            row=deck.execute(new)
            self.assertEqual((row["state"],row["ready"],row["submitted"]),("ended",False,False))
            self.p["dead"]=False
            new.task="hello"
            self.p.update(alternate=True,visible=False)
            with patch.object(deck,"capture",return_value="Please log in to start"), \
                 patch.object(deck,"send",side_effect=e.Problem("blocked")),self.assertRaises(e.Problem) as caught:
                deck.execute(new)
            self.assertEqual(caught.exception.details["state"],"attention")
            with patch.object(deck,"send",return_value="v1"):
                self.assertTrue(deck.execute(new)["submitted"])

    def read(self,screen,draft=False,**kw):
        with patch.object(e,"getpane",return_value=self.p),patch.object(e,"screen_pair",return_value=(screen,screen)), \
             patch.object(e,"observe_draft",return_value=draft):
            return e.read("desk",**kw)

    def test_incremental_deletion_truncation_and_independent_observers(self):
        self.assertTrue(self.read("1\n2\n3",delta=True,reader="a",lines=1)["truncated"])
        row=self.read("1\n3",delta=True,reader="a")
        self.assertEqual((row["deleted"],row["changed"],row["text"]),(1,True,""))
        self.assertEqual(self.read("1\n3",delta=True,reader="b")["text"],"1\n3")
        self.assertFalse(self.read("1\n3",delta=True,reader="a")["changed"])
        e.switch_conversation(self.i)
        self.assertFalse(list(e.workspace_dir().glob("*.last*")))

    def test_draft_can_hide_busy_without_a_completion(self):
        self.assertEqual(self.read("Esc to interrupt")["generation"],"unknown")
        with patch("native.lifecycle",return_value=("busy",100)):
            self.assertEqual(self.read("arbitrary")["generation"],"busy")
        row=self.read("› draft",draft=True)
        self.assertTrue(row["busy_seen"] and row["draft"])
        self.assertEqual((row["generation"],row["ready"],row["active"]),("unknown",False,False))
