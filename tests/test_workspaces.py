"""Exercise real CLI processes and tmux on a disposable socket, with no model calls."""
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid

CORE = Path(__file__).resolve().parents[1] / "core"
# Only the native executable is substituted. Exercise the real parser, create lock,
# tmux -c, registration, screen and input paths from independent working directories.
ECHO = r"""
import os, tty
tty.setraw(0)
print('\x1b[?2004hREADY ' + os.path.basename(os.getcwd()) + '\r\n', end='', flush=True)
while True:
    data = os.read(0, 8192)
    if data == b'\x1b': data = b'INTERRUPTED'
    os.write(1, data.replace(b'\x1b[200~', b'').replace(b'\x1b[201~', b'').replace(b'\r', b'\r\n'))
"""
NEW = """
import runpy, sys
sys.path.insert(0, sys.argv.pop(1))
import engine
tm = engine.tm
def offline(*args, **kw):
    if args[0] == 'new-session':
        args = (*args[:args.index('/bin/zsh')], sys.executable, '-c', %r)
    return tm(*args, **kw)
engine.tm = offline
runpy.run_path(str(engine.BASE / 'deck.py'), run_name='__main__')
""" % ECHO


@unittest.skipIf(os.name == "nt", "requires tmux and zsh")
class Workspaces(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        suite = "test-" + uuid.uuid4().hex[:12]
        self.env = dict(os.environ, HOME=str(self.home), HDECK_INSTANCE=suite)
        self.tm = ["/opt/homebrew/bin/tmux", "-L", "hdeck-v1-" + suite]
        self.addCleanup(subprocess.run, [*self.tm, "kill-server"], capture_output=True)
        self.a, self.b = self.home / "one", self.home / "one/子目录"
        for folder in (self.a, self.b):
            folder.mkdir()
        self.alias = self.home / "alias"
        self.alias.symlink_to(self.a, target_is_directory=True)

    def hd(self, folder, *args, status=0):
        cmd = ([sys.executable, "-B", "-c", NEW, CORE] if args[0] == "new" else [CORE / "hdeck"])
        p = subprocess.run([*cmd, *args, "--json"], cwd=folder, env=self.env, capture_output=True,
                           text=True, timeout=25)
        self.assertEqual((p.returncode, p.stderr), (status, ""), (args, p.stdout, p.stderr))
        return json.loads(p.stdout)

    def test_parallel_directories_and_same_name(self):
        folders = [self.a, self.b]
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = pool.map(lambda d: self.hd(d, "new", "opencode", "review", "--title", d.name), folders)
            self.assertTrue(all(r["created"] for r in results))
        versions = []
        for d in folders:
            row, = self.hd(d, "list")
            self.assertEqual((row["id"], row["cwd"], row["title"]), ("review", str(d), d.name))
            event, = self.hd(d, "wait", "review", "--until", "READY", "--timeout", "4")
            self.assertEqual(event["event"], "match")
            first = self.hd(d, "read", "review", "--delta", "--reader", "main")
            self.assertIn("READY " + d.name, first["text"])
            versions.append(first["rev"])
        self.assertEqual(len(set(versions)), 2)
        self.assertFalse(self.hd(self.alias, "read", "review", "--delta", "--reader", "main")["changed"])
        self.assertIn("已使用", self.hd(self.alias, "new", "codex", "review", status=2)["error"])
        self.assertIn("已变", self.hd(self.b, "send", "review", "wrong", "--if-rev", versions[0], status=2)["error"])
        self.hd(self.alias, "send", "review", "one-only", "--if-rev", versions[0])
        self.assertIn("one-only", self.hd(self.a, "read", "review")["text"])
        feedback = self.hd(self.b, "key", "review", "Escape")
        self.assertEqual(feedback["feedback"], "redrawn")
        self.assertIn("INTERRUPTED", feedback["text"])
        self.hd(self.a, "close", "review", "--yes")
        self.assertEqual(self.hd(self.alias, "list"), [])
        event, = self.hd(self.b, "wait", "review", "--until", "one-only", "--timeout", "0", status=3)
        self.assertEqual(event["event"], "timeout")
        self.assertNotIn("wrong", self.hd(self.b, "read", "review")["text"])

    def test_worker_cwd_and_native_duplicate(self):
        self.hd(self.a, "new", "codex", "worker", "--cwd", self.b, "--resume", "native-id")
        self.assertEqual(self.hd(self.b, "list"), [])
        row, = self.hd(self.alias, "list")
        self.assertEqual((row["id"], row["cwd"]), ("worker", str(self.b)))
        event, = self.hd(self.a, "wait", "worker", "--until", "READY 子目录", "--timeout", "4")
        self.assertEqual(event["event"], "match")
        conflict = self.hd(self.b, "new", "codex", "local", "--resume", "native-id", status=2)
        self.assertIn("其他目录", conflict["error"])
        self.assertEqual(self.hd(self.b, "list"), [])
        self.hd(self.a, "close", "worker", "--yes")
        self.assertTrue(self.hd(self.b, "new", "codex", "local", "--resume", "native-id")["created"])
