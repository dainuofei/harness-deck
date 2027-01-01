"""Windows client for one detached ConPTY host per private session."""
import contextlib
import ctypes
import json
import msvcrt
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import engine as e


def executable(name):
    # Don't let a repository-local codex.exe shadow the configured CLI.
    for folder in os.get_exec_path():
        if Path(folder).is_absolute():
            for ext in (".exe", ".cmd", ".bat"):
                path = Path(folder) / (name + ext)
                if path.is_file():
                    return str(path)
    return None


def command(argv):
    exe = executable(argv[0])
    if not exe:
        raise e.Problem("在 PATH 中找不到 " + argv[0])
    if exe.lower().endswith(".exe"):
        return exe, " " + subprocess.list2cmdline(argv[1:])
    # npm shims require cmd.exe. Only startup options reach it, never input.
    # cmd expands %VAR% even in double quotes. Reject shell syntax in models.
    if ("%" in exe or any(re.search(r'[%!&|<>^\r\n"]', arg) and
            arg != 'tui.terminal_title=["thread-id"]' for arg in argv[1:])):
        raise e.Problem("批处理启动参数含特殊字符，请在客户端内选择模型")
    args = subprocess.list2cmdline(argv[1:])
    return str(Path(os.environ["SystemRoot"]) / "System32/cmd.exe"), f' /d /v:off /s /c ""{exe}" {args}"'


def start(target, cwd, argv):
    exe, args = command(argv)
    key = e.ROOT / (target + ".key")
    proc = subprocess.Popen(
        [sys.executable, "-B", "-E", "-X", "utf8", str(e.BASE / "win_host.py"), str(key)],
        cwd=e.BASE, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    try:
        with proc.stdin:
            proc.stdin.write(json.dumps([exe, args, cwd]).encode())
        deadline = time.monotonic() + 10
        while not key.exists():
            if proc.poll() is not None:
                reason = proc.stderr.read().decode(errors="replace").strip().splitlines()
                raise e.Problem(reason[-1] if reason else "ConPTY 启动失败")
            if time.monotonic() >= deadline:
                raise e.Problem("ConPTY 启动超时")
            time.sleep(.02)
    except BaseException:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        key.unlink(missing_ok=True)
        raise
    finally:
        proc.stderr.close()


def request(target, op, **args):
    if not re.fullmatch(r"hd-[0-9a-f]{32}", target):
        raise e.Problem("无效的终端标识")
    key = e.ROOT / (target + ".key")
    try:
        with Client(r"\\.\pipe\hdeck-" + target, family="AF_PIPE", authkey=key.read_bytes()) as pipe:
            pipe.send_bytes(json.dumps([op, args], ensure_ascii=False).encode())
            if not pipe.poll(8):
                raise e.Problem("终端服务无响应")
            reply = json.loads(pipe.recv_bytes())
    except (FileNotFoundError, EOFError, BrokenPipeError, AuthenticationError) as exc:
        raise e.MissingSession("终端已断开") from exc
    if "error" in reply:
        raise e.Problem(reply["error"])
    return reply


def panes():
    result = {}
    for key in e.ROOT.glob("hd-*.key"):
        try:
            result[key.stem] = request(key.stem, "info")
        except e.MissingSession:
            continue
    return result


def frame(item, history=0):
    return request(item["target"], "frame", history=max(0, min(30000, int(history))))


def key_sequence(key, appkeys):
    mods = set()
    while len(key) > 2 and key[:2] in ("C-", "M-", "S-"):
        mods.add(key[0])
        key = key[2:]
    mod = 1 + sum({"S": 1, "M": 2, "C": 4}[m] for m in mods)
    letters = dict(Up="A", Down="B", Right="C", Left="D", Home="H", End="F",
                   F1="P", F2="Q", F3="R", F4="S")
    numbers = dict(IC=2, DC=3, PageUp=5, PPage=5, PageDown=6, NPage=6,
                   F5=15, F6=17, F7=18, F8=19, F9=20, F10=21, F11=23, F12=24)
    if key in letters:
        start = "O" if appkeys or key.startswith("F") else "["
        return "\033" + (f"[1;{mod}" if mods else start) + letters[key]
    if key in numbers:
        return f"\033[{numbers[key]}" + (f";{mod}" if mods else "") + "~"
    value = dict(Enter="\r", Space=" ", Tab="\t", BTab="\033[Z",
                 Escape="\033", BSpace="\x7f").get(key, key)
    if len(value) != 1 and key != "BTab":
        raise e.Problem("不支持的按键")
    if "C" in mods:
        if value == " ":
            value = "\0"
        elif len(value) == 1 and "@" <= value.upper() <= "_":
            value = chr(ord(value.upper()) & 31)
        else:
            raise e.Problem("不支持的 Ctrl 组合键")
    return ("\033" if "M" in mods else "") + value


@contextlib.contextmanager
def console(fd):
    kernel = ctypes.windll.kernel32
    saved = []
    try:
        for stream in (fd, sys.stdout.fileno()):
            handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream))
            old = ctypes.c_ulong()
            if not kernel.GetConsoleMode(handle, ctypes.byref(old)):
                raise ctypes.WinError()
            # VT input, no processed Ctrl+C, echo, line editing or Quick Edit.
            mode = 0x0200 | 0x0080 if stream == fd else old.value | 0x0005
            if not kernel.SetConsoleMode(handle, mode):
                raise ctypes.WinError()
            saved.append((handle, old))
        yield
    finally:
        for handle, old in reversed(saved):
            kernel.SetConsoleMode(handle, old)


def read_input(deadline):
    while not msvcrt.kbhit():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        time.sleep(min(.008, remaining))
    # _WindowsConsoleIO uses ReadConsoleW and returns UTF-8 without
    # temporarily resetting VT input (as the CRT getwch() does).
    return sys.stdin.buffer.read1(4096)
