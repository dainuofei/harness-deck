"""Exercise real CLI processes and tmux on a disposable socket, with no model calls."""
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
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


class Workspaces(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        suite = "test-" + uuid.uuid4().hex[:12]
        self.env = dict(os.environ, HOME=str(self.home), HDECK_INSTANCE=suite)
        self.root = self.home / "Library/Application Support/Harness Deck" / suite
        self.tm = ["/opt/homebrew/bin/tmux", "-L", "hdeck-v1-" + suite]
        self.addCleanup(subprocess.run, [*self.tm, "kill-server"], capture_output=True)
        self.a, self.b, self.c = (self.home / x for x in ("one", "one/子目录", "材料 课题"))
        for folder in (self.a, self.b, self.c):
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
        folders = [self.a, self.b, self.c]
        with concurrent.futures.ThreadPoolExecutor(3) as pool:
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
        self.assertEqual(len(set(versions)), 3)
        self.assertFalse(self.hd(self.alias, "read", "review", "--delta", "--reader", "main")["changed"])
        self.assertIn("已使用", self.hd(self.alias, "new", "codex", "review", status=2)["error"])
        self.assertIn("已变", self.hd(self.b, "send", "review", "wrong", "--if-rev", versions[0], status=2)["error"])
        self.hd(self.alias, "send", "review", "one-only", "--if-rev", versions[0])
        self.assertIn("one-only", self.hd(self.a, "read", "review")["text"])
        self.hd(self.b, "interrupt", "review")
        self.assertIn("INTERRUPTED", self.hd(self.b, "read", "review")["text"])
        self.hd(self.a, "close", "review", "--yes")
        self.assertEqual(self.hd(self.alias, "list"), [])
        self.assertFalse(self.hd(self.c, "read", "review", "--delta", "--reader", "main")["changed"])
        event, = self.hd(self.b, "wait", "review", "--until", "one-only", "--timeout", "0", status=3)
        self.assertEqual(event["event"], "timeout")
        for args in (("read",), ("send", "wrong"), ("wait", "--timeout", "0"), ("result",),
                     ("key", "Enter"), ("interrupt",), ("close", "--yes")):
            result = self.hd(self.a, args[0], "review", *args[1:], status=2)
            self.assertIn("没有此会话", result["error"])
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

    def test_two_open_lists_keep_their_own_preview(self):
        outer = [self.tm[0], "-L", self.env["HDECK_INSTANCE"] + "-ui", "-f", "/dev/null"]
        self.addCleanup(subprocess.run, [*outer, "kill-server"], capture_output=True)
        def run(*args):
            return subprocess.check_output([*outer, *args], env=self.env, text=True)
        def wait(name, expected, excluded):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                screen = run("capture-pane", "-p", "-t", name)
                self.assertNotIn(excluded, screen)
                if expected in screen:
                    return
                time.sleep(.06)
            self.fail(screen)
        for name, folder in (("alpha", self.a), ("beta", self.b)):
            self.hd(folder, "new", "opencode", "review", "--title", name)
            run("new-session", "-d", "-s", name, "-c", folder, "-x", "115", "-y", "33",
                "env", "-u", "TMUX", "-u", "TMUX_PANE", "TERM=xterm-256color", CORE / "hdeck")
        wait("alpha", "READY one", "beta")
        wait("beta", "READY 子目录", "alpha")
        run("send-keys", "-t", "alpha", "d")
        wait("alpha", "End alpha?", "beta")
        run("send-keys", "-t", "alpha", "Down", "Enter")
        wait("alpha", "New session", "beta")
        wait("beta", "READY 子目录", "alpha")
        self.assertEqual(self.hd(self.a, "list"), [])
        self.assertEqual(self.hd(self.b, "list")[0]["title"], "beta")

    def test_old_live_session_stays_in_place_with_its_cache(self):
        self.hd(self.a, "new", "opencode", "review")
        self.hd(self.a, "wait", "review", "--until", "READY", "--timeout", "4")
        self.hd(self.a, "read", "review", "--delta")
        self.hd(self.a, "read", "review", "--delta", "--reader", "main")
        # Reproduce the old flat store without restarting the native process.
        path, = self.root.glob("workspaces/*/review.json")
        item = json.loads(path.read_text())
        del item["workspace"]
        path.write_text(json.dumps(item))
        for file in path.parent.glob("review.*"):
            file.rename(self.root / file.name)
        self.assertEqual(self.hd(self.b, "list"), [])
        self.hd(self.b, "close", "review", "--yes", status=2)
        self.hd(self.b, "new", "opencode", "review")
        self.hd(self.b, "wait", "review", "--until", "READY", "--timeout", "4")
        self.assertTrue(self.hd(self.b, "read", "review", "--delta")["changed"])
        self.assertFalse(self.hd(self.alias, "read", "review", "--delta")["changed"])
        self.assertFalse(self.hd(self.a, "read", "review", "--delta", "--reader", "main")["changed"])
        self.hd(self.a, "send", "review", "legacy")
        self.assertEqual(json.loads((self.root / "review.json").read_text())["target"], item["target"])
        self.assertIn("legacy", self.hd(self.a, "read", "review")["text"])
        self.hd(self.a, "close", "review", "--yes")
        self.assertFalse(list(self.root.glob("review.*")))
        self.assertFalse(self.hd(self.b, "read", "review", "--delta")["changed"])
