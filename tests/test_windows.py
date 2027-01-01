"""Native Windows integration. The only client is an offline echo program."""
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
sys.path.insert(0, str(CORE))


ECHO = r"""
import ctypes, os, sys
if "TEST_PID_FILE" in os.environ:
    with open(os.environ["TEST_PID_FILE"], "w") as f:
        f.write(str(os.getpid()))
kernel = ctypes.windll.kernel32
kernel.SetConsoleMode(kernel.GetStdHandle(-11), 7)
kernel.SetConsoleMode(kernel.GetStdHandle(-10), 0x280)
sys.stdin.reconfigure(newline="\n")
print('\x1b[?2004h\x1b[?25h\x1b[32mREADY\x1b[0m ' + os.path.basename(os.getcwd()), flush=True)
editor = os.environ.get("TEST_EDITOR")
if editor:
    print("› ", end="", flush=True)
while True:
    value = sys.stdin.read(1)
    if not value or value == '\x04': break
    if editor and value == '\x1b':
        assert sys.stdin.read(5) in ("[200~", "[201~")
        continue
    if editor and value in "\r\n":
        print("\nSUBMITTED", flush=True)
        continue
    sys.stdout.write({'\x1b': 'ESC', '\r': '\n'}.get(value, value))
    sys.stdout.flush()
"""


@unittest.skipUnless(os.name == "nt", "Windows ConPTY")
class Windows(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home 中文"
        self.home.mkdir()
        (self.home / "echo.py").write_text(ECHO, encoding="utf-8")
        (self.home / "codex.cmd").write_text(
            '@echo off\n"%TEST_PYTHON%" -B -X utf8 -u "%~dp0echo.py" %*\n',
            encoding="utf-8")
        self.suite = "test-" + uuid.uuid4().hex[:12]
        self.env = dict(os.environ, HDECK_INSTANCE=self.suite, LOCALAPPDATA=str(self.home),
                        USERPROFILE=str(self.home), HOME=str(self.home),
                        TEST_PYTHON=sys.executable, PATH=str(self.home) + os.pathsep + os.environ["PATH"])

    def hd(self, *args, error=False):
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", CORE/"deck.py", *args, "--json"],
                              capture_output=True, timeout=15, env=self.env, cwd=self.home)
        self.assertEqual(proc.returncode, 2 if error else 0, (proc.stdout, proc.stderr))
        return json.loads(proc.stdout)

    def start(self, key):
        self.assertEqual(Path(self.hd("doctor")["codex"]), self.home / "codex.cmd")
        self.hd("new", "codex", key, "--title", "中文 " + key)
        self.addCleanup(self.hd, "close", key, "--yes")
        return self.until(key, "READY home 中文")

    def until(self, key, text):
        deadline = time.monotonic() + 6
        while True:
            row = self.hd("read", key, "--screen")
            if text in row["text"]:
                return row
            if time.monotonic() >= deadline:
                self.fail(row)
            time.sleep(.03)

    def test_detach_route_and_guard(self):
        a = self.start("first")
        b = self.start("second")
        self.assertNotEqual(a["pane"], b["pane"])
        self.assertTrue(a["bracketed"])
        self.assertTrue(a["styles"])
        self.assertEqual(len(self.hd("list")), 2)
        self.hd("paste", "first", "你好 world", "--if-rev", a["rev"])
        current = self.until("first", "ESC[200~你好 worldESC[201~")
        self.assertNotIn("world", self.hd("read", "second")["text"])
        stale = self.hd("key", "first", "Enter", "--if-rev", a["rev"], error=True)
        self.assertIn("已变", stale["error"])
        self.hd("resize", "first", "80", "20", "--if-rev", current["rev"])
        after = self.hd("read", "first", "--screen")
        self.assertEqual((after["cols"], after["rows"]), (80, 20))
        self.assertEqual(self.hd("read", "second", "--screen")["cols"], 112)

    def test_verified_submission(self):
        self.env["TEST_EDITOR"] = "1"
        self.start("editor")
        sent = self.hd("send", "editor", "我的任务")
        self.assertTrue(sent["submitted"])
        self.until("editor", "SUBMITTED")

    def test_close_releases_child(self):
        import ctypes
        pid_file = self.home / "echo.pid"
        self.env["TEST_PID_FILE"] = str(pid_file)
        self.hd("new", "codex", "closing")
        try:
            self.until("closing", "READY")
            kernel = ctypes.windll.kernel32
            kernel.OpenProcess.restype = ctypes.c_void_p
            handle = ctypes.c_void_p(kernel.OpenProcess(0x100000, False, int(pid_file.read_text())))
            self.assertTrue(handle.value)
            self.addCleanup(kernel.CloseHandle, handle)
        finally:
            self.hd("close", "closing", "--yes")
        self.assertEqual(kernel.WaitForSingleObject(handle, 5000), 0)
        self.assertEqual(self.hd("list"), [])

    def test_faint_hint_is_not_a_draft(self):
        import pyte
        from win_host import Screen
        from prompt import has_draft
        screen = Screen(None)
        stream = pyte.Stream(screen)
        stream.feed("› \033[2mTry coding\033[22m")
        self.assertFalse(has_draft("codex", screen.frame()["raw"], 2, 0, True))
        stream.feed("\r› \033[38;2;2;2;2mTry coding")
        self.assertTrue(has_draft("codex", screen.frame()["raw"], 2, 0, True))

    def test_console_and_grid(self):
        from winpty import PTY, Backend
        self.start("first")
        self.start("second")
        outer = PTY(140, 38, backend=Backend.ConPTY)
        env = "\0".join(f"{k}={v}" for k, v in self.env.items()) + "\0"
        outer.spawn(sys.executable, cwd=str(self.home), env=env,
                    cmdline=" " + subprocess.list2cmdline(["-B", "-X", "utf8", str(CORE/"deck.py")]))
        def wait_for(needle):
            output = ""
            deadline = time.monotonic() + 7
            while needle not in output:
                if outer.iseof() or time.monotonic() > deadline:
                    self.fail((needle, output[-1500:]))
                output += outer.read(False)
                time.sleep(.01)
        try:
            wait_for("READY")
            outer.write("g")
            wait_for("INPUT")
            outer.write("alpha")
            wait_for("alpha")
            outer.write("\033OQ")
            time.sleep(.2)
            outer.write("beta")
            wait_for("beta")
            rows = [self.hd("read", key)["text"] for key in ("first", "second")]
            self.assertEqual(sum("alpha" in r for r in rows), 1)
            self.assertEqual(sum("beta" in r for r in rows), 1)
            self.assertFalse(any("alpha" in r and "beta" in r for r in rows))
        finally:
            outer.write("\x1c\x03\x03")
        deadline = time.monotonic() + 4
        while outer.isalive() and time.monotonic() < deadline:
            time.sleep(.04)
        self.assertFalse(outer.isalive())

    def test_modes_and_history(self):
        import pyte
        from win_host import Screen
        screen = Screen(None)
        screen.resize(3, 8)
        stream = pyte.Stream(screen)
        stream.feed("first\r\nsecond\r\nthird\r\nfourth")
        self.assertTrue(screen.frame(1)["plain"].startswith("first\nsecond"))
        stream.feed("\033[?1049h\033[?25l\033[?2004h中文")
        self.assertTrue(screen.enabled(2004))
        self.assertTrue(screen.cursor.hidden)
        self.assertEqual(screen.frame()["plain"], "中文")
        stream.feed("\033[?1049l")
        self.assertIn("fourth", screen.frame()["plain"])
