"""One Windows pseudo console. Only the host owns the child and its VT state."""
from collections import deque, namedtuple
from functools import lru_cache
import json
from multiprocessing import AuthenticationError
from multiprocessing.connection import Listener
import os
from pathlib import Path
import sys
import threading
import time

import pyte
from pyte import graphics
from winpty import Backend, PTY

COLORS = {name: n for n, name in {**graphics.FG_ANSI, **graphics.FG_AIXTERM}.items()}
Cell = namedtuple("Cell", (*pyte.screens.Char._fields, "faint"))
DEFAULT_STYLE = pyte.screens.Char(" ")[1:]


@lru_cache(maxsize=512)
def sgr(fg, bg, *flags):
    codes = []
    for color, offset in ((fg, 0), (bg, 10)):
        if color == "default":
            continue
        if color in COLORS:
            codes.append(COLORS[color] + offset)
        elif len(color) == 6:
            codes.extend([38 + offset, 2, *bytes.fromhex(color)])
    codes.extend(n for n, enabled in zip((1, 3, 4, 9, 7, 5, 2), flags) if enabled)
    return "\033[0m" + ("\033[" + ";".join(map(str, codes)) + "m" if codes else "")


def render(line, columns):
    raw, plain, previous = [], [], None
    for x in range(columns):
        cell = line[x]
        style = cell[1:]
        if style != previous:
            if previous is not None or style != DEFAULT_STYLE:
                raw.append(sgr(*style))
            previous = style
        raw.append(cell.data)
        plain.append(cell.data)
    return "".join(raw) + "\033[0m", "".join(plain).rstrip(), getattr(line, "wrapped", False)


class Screen(pyte.Screen):
    """Retain styled physical rows and distinguish soft wraps from hard returns."""
    primary = None
    drawing = False

    def __init__(self, pty):
        self.pty = pty
        self.history = deque(maxlen=30000)
        super().__init__(112, 36)

    def write_process_input(self, data):
        self.pty.write(data)  # Answer device status / cursor queries.

    def enabled(self, mode):
        return mode << 5 in self.mode

    def select_graphic_rendition(self, *attrs):
        # pyte 0.8 omits SGR 2. The draft guard distinguishes faint hints
        # from typed text, even when the user types the hint verbatim.
        faint = getattr(self.cursor.attrs, "faint", False)
        super().select_graphic_rendition(*attrs)
        codes = iter(attrs or (0,))
        for code in codes:
            if code in (0, 2, 22):
                faint = code == 2
            elif code in (38, 48, 58):
                for _ in range(3 if next(codes, None) == 2 else 1):
                    next(codes, None)
        base = self.cursor.attrs[:len(pyte.screens.Char._fields)]
        self.cursor.attrs = Cell(*base, True) if faint else pyte.screens.Char(*base)

    def resize(self, lines=None, columns=None):
        # pyte normally drops *top* rows on shrink. ConPTY keeps the
        # origin until the cursor would fall outside the new viewport.
        if lines and lines < self.lines:
            keep = max(lines, self.cursor.y + 1)
            for y in range(keep, self.lines):
                self.buffer.pop(y, None)
            self.lines = keep
            self.cursor.y -= keep - lines
            self.margins = None
        super().resize(lines, columns)
        self.cursor.x = min(self.columns - 1, self.cursor.x)

    def set_mode(self, *modes, **kw):
        if kw.get("private") and 1049 in modes and self.primary is None:
            self.primary = self.buffer, self.cursor, self.margins, self.lines, self.columns
            self.buffer = pyte.Screen(self.columns, self.lines).buffer
            self.cursor = pyte.screens.Cursor(0, 0)
            self.margins = None
        super().set_mode(*modes, **kw)

    def reset_mode(self, *modes, **kw):
        if kw.get("private") and 1049 in modes and self.primary:
            size = self.lines, self.columns
            self.buffer, self.cursor, self.margins, self.lines, self.columns = self.primary
            self.primary = None
            self.resize(*size)
        super().reset_mode(*modes, **kw)

    def draw(self, data):
        self.drawing = True
        try:
            super().draw(data)
        finally:
            self.drawing = False

    def carriage_return(self):
        self.buffer[self.cursor.y].wrapped = self.drawing
        super().carriage_return()

    def index(self):
        if not self.primary and self.cursor.y == self.lines - 1 and not self.margins:
            self.history.append(render(self.buffer[0], self.columns))
        super().index()

    def frame(self, history=0, end=None):
        rows = list(self.history)[-history:] if history else []
        if end is not None:
            rows = rows[:len(rows) + end + 1]
        else:
            rows.extend(render(self.buffer[y], self.columns) for y in range(self.lines))
        return dict(raw="".join(row + "\n" for row, _, _ in rows),
                    plain="\n".join(text for _, text, _ in rows).rstrip("\n"),
                    joined="".join(text + ("" if wrap else "\n") for _, text, wrap in rows).rstrip("\n"))


class Host:
    def __init__(self, target, exe, args, cwd):
        self.target = target
        self.pty = PTY(112, 36, backend=Backend.ConPTY)
        self.screen = Screen(self.pty)
        self.stream = pyte.Stream(self.screen)
        self.lock = threading.Lock()
        self.activity = time.time()
        self.dead = False
        self.views = {}
        self.fixed = None
        self.pty.spawn(exe, cwd=cwd, cmdline=args)

    def read(self):
        try:
            while not self.pty.iseof():
                data = self.pty.read(blocking=True)
                if data:
                    with self.lock:
                        self.stream.feed(data)
                        self.activity = time.time()
        finally:
            self.dead = True
            # Keep the final diagnostics briefly for recovery, never log them.
            time.sleep(300)
            shutdown()

    def info(self):
        s = self.screen
        return dict(pane=self.target, pid=self.pty.pid, dead=self.dead,
                    code=str(self.pty.get_exitstatus()) if self.dead else "",
                    activity=int(self.activity), attached=len(self.views),
                    x=min(s.cursor.x, s.columns - 1), y=s.cursor.y, visible=not s.cursor.hidden,
                    cols=s.columns, rows=s.lines, title=s.title, history_size=len(s.history),
                    paste=s.enabled(2004), alternate=s.primary is not None, appkeys=s.enabled(1),
                    mouse=any(s.enabled(m) for m in (1000, 1002, 1003)), sgr_mouse=s.enabled(1006))

    def handle(self, op, args):
        if op == "write":
            text = args["text"]
            if not args["raw"]:
                with self.lock:
                    if not self.screen.enabled(2004):
                        raise ValueError("当前终端未启用受保护的粘贴模式")
                text = "\033[200~" + text + "\033[201~"
            # ConPTY may need its output drained before a large write returns.
            if self.dead:
                raise ValueError("会话已结束")
            self.pty.write(text)
            return {}
        with self.lock:
            if op == "info":
                return self.info()
            if op == "frame":
                return dict(info=self.info(), **self.screen.frame(**args))
            if op == "resize":
                size = args["size"]
                if "view" in args:
                    view = args["view"]
                    self.views.pop(view, None)
                    if size:
                        self.views[view] = size
                else:
                    self.fixed = size
                cols, rows = self.fixed or next(reversed(self.views.values()), (112, 36))
                if not self.dead and (cols, rows) != (self.screen.columns, self.screen.lines):
                    self.pty.set_size(cols, rows)
                    self.screen.resize(rows, cols)
                return {}
        raise ValueError("未知的终端操作")


def shutdown():
    try:
        key.unlink(missing_ok=True)
    finally:
        # Close all ConPTY handles, including any pending blocking read.
        os._exit(0)


def serve(key):
    auth = os.urandom(32)
    with Listener(r"\\.\pipe\hdeck-" + key.stem, family="AF_PIPE", authkey=auth) as listener:
        host = Host(key.stem, *json.load(sys.stdin))
        threading.Thread(target=host.read, daemon=True).start()
        pending = key.with_suffix(".pending")
        pending.write_bytes(auth)
        pending.replace(key)
        while True:
            try:
                with listener.accept() as pipe:
                    if not pipe.poll(8):
                        continue
                    op, args = json.loads(pipe.recv_bytes())
                    if op == "close":
                        pipe.send_bytes(b"{}")
                        break
                    try:
                        reply = host.handle(op, args)
                    except (OSError, RuntimeError, ValueError) as exc:
                        reply = {"error": str(exc)}
                    pipe.send_bytes(json.dumps(reply, ensure_ascii=False).encode())
            except (EOFError, BrokenPipeError, AuthenticationError):
                continue


if __name__ == "__main__":
    key = Path(sys.argv[1])
    serve(key)
    shutdown()
