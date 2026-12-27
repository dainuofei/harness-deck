"""Read-only session browser. Rendering and keystrokes stay on the local tty."""
import contextlib
import os
import re
import select
import sys
import termios
import time
import tty
import unicodedata

import engine as e

NAMES = {"claude": "Claude Code", "codex": "Codex", "opencode": "OpenCode", "agy": "Antigravity"}
PALETTE = {"claude": 216, "opencode": 147, "codex": 115, "agy": 111}
STATES = {"manual": ("manual", 222), "attention": ("confirm", 215), "error": ("error", 203),
          "busy": ("busy", 114), "active": ("live", 115), "quiet": ("idle", 245),
          "starting": ("starting", 110), "ended": ("ended", 242), "inspect": ("check", 215)}
RESET = "\033[0m"
ACCENT = 115
SGR = re.compile(r'\x1b\[[0-9;:]*m')
CONTROL = re.compile(r'[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]')
KEYS = {b'\x1b[A': 'up', b'\x1b[B': 'down', b'\x1b[C': 'right', b'\x1b[D': 'left',
        b'\x1bOA': 'up', b'\x1bOB': 'down', b'\x1bOC': 'right', b'\x1bOD': 'left',
        b'\x1bOQ': 'take', b'\x1b[12~': 'take', b'\x1b[5~': 'pgup', b'\x1b[6~': 'pgdn',
        b'\x1b[H': 'home', b'\x1b[F': 'end', b'\r': 'right', b'\n': 'right',
        b'\x03': 'quit', b'\x04': 'quit', b'\x7f': 'erase', b'\x08': 'erase'}
MOUSE = re.compile(rb'\x1b\[<(\d+);(\d+);(\d+)([Mm])')


def safe(s):
    return CONTROL.sub(' ', str(s))


def paint(s, n=245, bold=False):
    return '\033[' + ('1;' if bold else '') + '38;5;' + str(n) + 'm' + safe(s) + RESET


def shortpath(path):
    return safe(path).replace(str(e.HOME) + '/', '~/')


def width(c):
    if ord(c) < 128:
        return 1
    if unicodedata.combining(c) or c in '\u200d\ufe0e\ufe0f':
        return 0
    return 2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1


def clip(text, cells):
    text = safe(text)
    if cells < 1:
        return ''
    used = 0
    for j, c in enumerate(text):
        w = width(c)
        if used + w > cells or used + w == cells and j + 1 < len(text):
            return text[:j] + '…'
        used += w
    return text


def view_lines(raw, columns):
    """Preserve line layout and SGR. No escape sequences from the pane are executed."""
    columns = max(1, columns)
    lines = []
    style = ''
    for row in raw.rstrip('\n').split('\n'):
        # Some TUIs paint the entire width, even after the final character.
        parts = re.split(r'(\x1b\[[0-9;:]*m)', row)
        plain = ''.join(parts[::2]).rstrip()
        remaining = len(plain)
        rule = bool(re.fullmatch(r'[ ━─═╌│┌┐└┘╭╮╰╯┃▀╹]+', plain))
        line, used = style, 0
        for idx, part in enumerate(parts):
            if idx % 2:
                style = '' if part in ('\033[0m', '\033[m') else (style + part)[-256:]
                if not style.startswith('\033'):
                    style = ''
                line += part
                continue
            visible = part[:remaining]
            remaining -= len(visible)
            chunk = CONTROL.sub('', visible)
            for char in chunk:
                w = width(char)
                if used + w > columns:
                    if rule:
                        break
                    lines.append(line + RESET)
                    line, used = style, 0
                line += char
                used += w
        lines.append((line + RESET) if used else '')
    return lines


@contextlib.contextmanager
def terminal():
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        sys.stdout.write('\033[?1049h\033[?25l\033[?7l\033[?1000h\033[?1006h\033[?2004h\033[2J')
        sys.stdout.flush()
        yield fd
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        sys.stdout.write(RESET + '\033[?2004l\033[?1006l\033[?1000l\033[?7h\033[?25h\033[?1049l')
        sys.stdout.flush()


class Input:
    """Handle coalesced arrows, split escape sequences and UTF-8 search text."""
    def __init__(self):
        self.buf = b''
        self.paste = False

    def feed(self, raw):
        self.buf += raw
        while self.buf:
            b = self.buf
            if self.paste:
                pos = b.find(b'\033[201~')
                if pos < 0:
                    self.buf = b[-5:]
                    return
                self.buf = b[pos + 6:]
                self.paste = False
                continue
            if b.startswith(b'\033[200~'):
                self.paste = True
                self.buf = b[6:]
                continue
            m = MOUSE.match(b)
            if m:
                self.buf = b[m.end():]
                if m[4] == b'M':
                    yield tuple(map(int, m.group(1, 2, 3)))
                continue
            seq = next((k for k in KEYS if b.startswith(k)), None)
            if seq:
                self.buf = b[len(seq):]
                yield KEYS[seq]
            elif b.startswith(b'\x1b'):
                if raw and len(b) < 40 and (any(k.startswith(b) for k in KEYS) or
                                            re.fullmatch(rb'\x1b\[[0-9;<]*', b)):
                    return
                unknown = re.match(rb'\x1b\[[0-9;<]*[A-Za-z~]', b)
                self.buf = b[unknown.end():] if unknown else b[1:]
                if not unknown:
                    yield 'esc'
            else:
                size = 1 if b[0] < 192 else 2 if b[0] < 224 else 3 if b[0] < 240 else 4
                if len(b) < size and raw:
                    return
                self.buf = b[size:]
                yield b[:size].decode('utf-8', 'ignore')


class Browser:
    def __init__(self, last='', note=''):
        self.selected = last
        self.notice = note
        self.query = None
        self.entries = []
        self.shown = []
        self.first = 0
        self.scroll = 0
        self.frame = []
        self.cache = None
        self.lines = []
        self.next_frame = self.next_index = 0
        self.click = (0, -1)
        self.size = None

    def index(self):
        # Only the selected terminal is sampled at the interactive frame rate.
        entries = e.listing(True)
        self.entries = entries or [dict(id='+' + k, title=NAMES[k], kind=k, cwd=os.getcwd(),
                                       state='new') for k in NAMES]
        self.filter()
        self.next_index = time.monotonic() + 1.5

    def filter(self):
        q = (self.query or '').casefold()
        self.shown = [i for i in self.entries if q in ' '.join(
            (i['id'], i['title'], i['cwd'], i['kind'], NAMES[i['kind']])).casefold()]
        self.pos = next((j for j, i in enumerate(self.shown) if i['id'] == self.selected), 0)
        self.choose(self.pos)

    def choose(self, pos):
        self.pos = pos % len(self.shown) if self.shown else 0
        key = self.shown[self.pos]['id'] if self.shown else ''
        if key != self.selected:
            self.scroll = 0
            self.next_frame = 0
            self.cache = None
            self.selected = key

    def sample(self):
        self.next_frame = time.monotonic() + .16
        if not self.selected or self.selected.startswith('+'):
            self.lines = []
            return
        try:
            i = e.load(self.selected)
            raw = e.capture(i, color=True)
        except (e.Problem, OSError):
            raw = ''
        mark = (self.selected, self.body_width, raw)
        if self.cache != mark:
            self.lines = view_lines(raw, self.body_width)
            self.cache = mark
        else:
            self.next_frame += .14

    def draw(self):
        cols, rows = os.get_terminal_size()
        if self.size != (cols, rows):
            self.size = cols, rows
            self.frame = []
            self.next_frame = 0
            self.side = max(14, min(28, cols // 5 + 2))
            self.body_width = max(1, cols - self.side - 5)
        if time.monotonic() >= self.next_frame:
            self.sample()
        height = max(1, rows - 3)
        stride = 3 if rows >= 20 else 2 if rows >= 12 else 1
        count = max(1, (rows - 5) // stride)
        self.first = max(0, min(self.first, len(self.shown) - count, self.pos))
        self.first = max(self.first, self.pos - count + 1)
        left, right = {}, {}
        self.targets = {}
        empty = self.entries[0]['state'] == 'new'
        left[1] = '  ' + paint('New session' if empty else 'Sessions', 253, True)
        if not empty:
            left[1] += paint('  ' + str(len(self.entries)), 244)
        for j in range(self.first, min(len(self.shown), self.first + count)):
            item = self.shown[j]
            k = item['kind']
            y = 3 + (j - self.first) * stride
            focus = j == self.pos
            mark = paint('▎ ', ACCENT, True) if focus else '  '
            title = clip(item['title'], self.side - 4)
            left[y] = mark + paint(title, PALETTE[k] if empty and focus else 255 if focus else 249, focus)
            self.targets[y] = j
            if stride > 1 and not empty:
                state, color = STATES[item['state']]
                tag = NAMES[k] if len(NAMES[k]) + len(state) + 5 <= self.side else k
                caption = paint('  ' + state, color) if len(tag) + len(state) + 4 < self.side else paint(' ●', color)
                left[y + 1] = '  ' + paint(tag, PALETTE[k]) + caption
                self.targets[y + 1] = j
        if self.query is not None:
            left[rows - 2] = '  ' + paint('/ ', ACCENT) + clip(self.query, self.side - 6) + paint('▏', ACCENT)
        else:
            left[rows - 2] = '  ' + paint('+ new   /   ?', 245)
        if not self.shown:
            right[1] = paint('No matches', 246)
        elif not empty:
            i = self.shown[self.pos]
            k = i['kind']
            head = i['id']
            head = clip(head, max(5, self.body_width // 2))
            right[1] = paint(head, PALETTE[k], True) + paint('   ' + clip(shortpath(i['cwd']),
                                  self.body_width - len(head) - 3), 244)
            self.scroll = max(0, min(len(self.lines) - height, self.scroll))
            finish = len(self.lines) - self.scroll
            for y, line in enumerate(self.lines[max(0, finish - height):finish], 3):
                right[y] = line
            if i['state'] == 'ended' and not self.lines:
                right[3] = paint('Ended  ·  h history', 245)
        if self.notice:
            right[1] = paint(clip(self.notice, self.body_width), 215)
        self.empty = empty and bool(self.shown)
        if self.empty:
            left_pad = max(0, (cols - 28) // 2)
            offset = max(0, (rows - 4 * stride - 6) // 2)
            self.targets = {y + offset: pos for y, pos in self.targets.items()}
        frame = []
        for y in range(rows):
            if cols < 46 or rows < 8:
                row = paint('  Resize terminal', 245) if y == 1 else ''
            elif self.empty:
                # One compact launcher at startup, without an empty preview pane.
                row = ' ' * left_pad + left.get(y - offset, '') + RESET
                if y == offset + 2:
                    row = ' ' * (left_pad + 2) + paint(clip(shortpath(os.getcwd()), 26), 244)
                if y == rows - 2:
                    row = ' ' * left_pad + (left[y] if self.query is not None else paint('  h history    ?', 245))
                if self.notice and y == rows - 1:
                    row = paint(clip(self.notice, cols - 1), 215)
            else:
                row = (left.get(y, '') + RESET + '\033[' + str(self.side + 1) + 'G' +
                       paint('│', 238) + '  ' + right.get(y, '') + RESET)
            frame.append(row)
        changes = [f'\033[{y+1};1H\033[2K' + row for y, row in enumerate(frame)
                   if y >= len(self.frame) or row != self.frame[y]]
        if changes:
            sys.stdout.write('\033[?2026h' + ''.join(changes) + '\033[?2026l')
            sys.stdout.flush()
        self.frame = frame

    def event(self, key):
        self.notice = ''
        if isinstance(key, tuple):
            button, x, y = key
            if self.empty:
                x = max(1, x - max(0, (self.size[0] - 28) // 2))
                if y == self.size[1] - 1 and button == 0:
                    return 'history' if x < 14 else 'actions'
            if button in (64, 65):
                if x > self.side:
                    self.scroll += 3 if button == 64 else -3
                    return
                key = 'up' if button == 64 else 'down'
            elif button == 0 and x <= self.side:
                if y - 1 in self.targets:
                    j = self.targets[y - 1]
                    self.choose(j)
                    then, old = self.click
                    self.click = time.monotonic(), j
                    if old == j and self.click[0] - then < .4:
                        return 'open'
                elif y == self.size[1] - 1:
                    return 'new' if x < 10 else 'find' if x < 14 else 'actions'
                return
            else:
                return
        if key == 'quit':
            return 'quit'
        if key in ('up', 'down'):
            self.choose(self.pos + (1 if key == 'down' else -1))
        elif key in ('home', 'end'):
            self.choose(0 if key == 'home' else -1)
        elif key in ('pgup', 'pgdn'):
            self.scroll += (self.size[1] - 5) * (1 if key == 'pgup' else -1)
        elif key == 'right' and self.selected:
            return 'open'
        elif self.query is not None:
            if key in ('esc', 'left'):
                self.query = None
            elif key == 'erase':
                self.query = self.query[:-1]
            elif len(key) == 1 and key.isprintable():
                self.query += key
            self.filter()
        elif key == '/':
            self.query = ''
        elif key in ('j', 'k'):
            self.choose(self.pos + (1 if key == 'j' else -1))
        else:
            return {'q': 'quit', 'esc': 'quit', 'n': 'new', '+': 'new', 'h': 'history',
                    't': 'take', 'take': 'take', 'r': 'release', 'e': 'rename', 'd': 'close',
                    '?': 'actions'}.get(key)

    def run(self):
        events = Input()
        with terminal() as fd:
            while True:
                if time.monotonic() >= self.next_index:
                    self.index()
                self.draw()
                wait = .04 if events.buf and not events.paste else .12
                if select.select([fd], [], [], wait)[0]:
                    raw = os.read(fd, 4096)
                    if not raw:
                        return 'quit', self.selected
                elif events.buf and not events.paste:
                    raw = b''
                else:
                    continue
                for key in events.feed(raw):
                    op = self.event(key)
                    if op == 'find':
                        self.query = ''
                    elif op:
                        return op, self.selected
