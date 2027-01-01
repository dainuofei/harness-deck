"""A tmux control client per visible interactive terminal."""
import contextlib
import os
import re
import subprocess
import time
import uuid

import engine as e
from preview import SGR, live_lines, reverse_cursor
from prompt import PROMPT, RULE


MENU = re.compile(r'trust this folder|esc(?:ape)? (?:to )?(?:cancel|back|close|dismiss)|'
                  r'(?:enter|return|tab) (?:to )?(?:select|accept|confirm|choose|complete)|'
                  r'^\s*(?:select|choose) (?:an? )?(?:model|option|permission)\b|'
                  r'↑[/\s]*↓\s*(?:to )?(?:navigate|select|move)|选择模型|选择一个选项', re.I | re.M)


def input_start(raw, x, y, visible, kind=None):
    """Recognize the first editable cell, in native (uncropped) coordinates."""
    rows = SGR.sub('', raw).removesuffix('\n').split('\n')
    if not visible:
        # Some editors hide the hardware cursor and invert the current glyph.
        cursor = reverse_cursor(raw)
        if cursor is None:
            return False
        x, y = cursor
    if y >= len(rows):
        return False
    # Antigravity leaves a dismissible notice above the active editor.
    # Ignore just its footer so a nearby menu or approval still owns Left.
    if (kind == 'agy' and y >= 2 and rows[y].startswith('>') and RULE.fullmatch(rows[y-1])
            and rows[y-2].strip() == '┃ esc to dismiss'):
        rows[y-2] = ''
    tail = '\n'.join(line for line in rows[max(0, y - 4):] if line.strip())
    if MENU.search(tail):
        return False
    # A renderer can position the cursor past a prompt without painting
    # the trailing padding in the tmux grid.
    match = PROMPT.match(rows[y].ljust(x))
    if match:
        prefix = match.group()
        if x != len(prefix):
            return False
        # A box border can repeat on every line of a multiline draft.
        if prefix.strip() in ('┃', '│'):
            border = prefix.rstrip()
            if y and rows[y-1].startswith(border):
                # OpenCode has one row of top padding inside its frame.
                # A further blank row belongs to the draft, even at Home.
                if rows[y-1].strip() != border.strip() or (y > 1 and rows[y-2].startswith(border)):
                    return False
                end = y + 1
                while end < len(rows) and rows[end].startswith(border):
                    end += 1
                return end < len(rows) and bool(re.fullmatch(r' *╹▀+ *', rows[end]))
        elif prefix.startswith(' '):
            # Indented quotes and prompt-shaped text can follow blank lines.
            for prev in reversed(rows[:y]):
                if RULE.fullmatch(prev):
                    break
                if PROMPT.match(prev + ' ') and not prev.startswith(' '):
                    return False
        return True
    # Plain terminals have no prompt. A continuation of a marked prompt
    # still belongs to the editor, including at column zero.
    return visible and x == 0 and not any(PROMPT.match(line) for line in rows[:y])


def read_frames(panes):
    """Capture matching cursor metadata and physical rows in one tmux round trip."""
    if e.WINDOWS:
        frames = {}
        for pane in panes:
            frame = e.win.frame(pane.item)
            p = frame["info"]
            if not p["dead"]:
                frames[pane] = (p["x"], p["y"], p["visible"], p["appkeys"], p["mouse"], frame["raw"])
        return frames
    args = []
    for pane in panes:
        target = pane.target + ':'
        args.extend(('display-message', '-p', '-t', target,
                     '#{pane_height} #{pane_dead} #{cursor_x} #{cursor_y} '
                     '#{cursor_flag} #{keypad_cursor_flag} #{mouse_any_flag}',
                     ';', 'capture-pane', '-p', '-e', '-N', '-t', target, ';'))
    # The height comes from the same tmux command queue. Never split on a
    # sentinel that a program inside the terminal could print.
    data = e.tm(*args[:-1])
    frames = {}
    for pane in panes:
        meta, _, data = data.partition('\n')
        height, dead, x, y, visible, appkeys, mouse = map(int, meta.split())
        rows = data.split('\n', height)
        if len(rows) != height + 1:
            raise e.Problem('终端画面不完整')
        data = rows.pop()
        if not dead:
            frames[pane] = (x, y, visible, appkeys, mouse, '\n'.join(rows) + '\n')
    return frames


class Pane:
    def __init__(self, item, columns, rows):
        self.item = item
        self.first_input = True
        self.target = '=' + item['target']
        self.cursor = None
        self.left = self.top = 0
        self.mouse = self.appkeys = False
        self.at_start = False
        self.position = self.before_write = None
        self.redraw_until = 0
        if e.WINDOWS:
            self.view = uuid.uuid4().hex
            self.resize(columns, rows)
            return
        # Control mode supplies sizing and redraw notifications. The browser
        # owns the outer tty and only renders the sanitized pane grid.
        self.client = subprocess.Popen(
            e.TM + ['-C', 'attach-session', '-E', '-t', self.target, ';',
                    'refresh-client', '-C', f'{columns}x{rows}'],
            env=e.ENV, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def resize(self, columns, rows):
        if e.WINDOWS:
            e.win.request(self.item["target"], "resize", view=self.view, size=(columns, rows))
            return
        self.client.stdin.write(f'refresh-client -C {columns}x{rows}\n'.encode())
        self.client.stdin.flush()

    def close(self):
        if e.WINDOWS:
            with contextlib.suppress(e.Problem, OSError):
                e.win.request(self.item["target"], "resize", view=self.view, size=None)
            return
        try:
            self.client.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            self.client.kill()
            self.client.communicate()

    def fileno(self):
        return self.client.stdout.fileno()

    def changed(self):
        # A burst of output needs only one snapshot. Never replay control-mode
        # output directly into the user's terminal.
        return bool(os.read(self.fileno(), 65536))

    def _read(self, frame=None):
        single = frame is None
        if single:
            frame = read_frames([self]).get(self)
        if frame is None:
            raise e.Problem('会话已结束')
        x, y, visible, appkeys, mouse, raw = frame
        self.appkeys, self.mouse = bool(appkeys), bool(mouse)
        # Left is always native in a grid. Only the single view needs a probe.
        self.at_start = single and input_start(raw, x, y, visible, self.item['kind'])
        self.position = (x, y, visible, self.at_start)
        return x, y, visible, raw

    def snapshot(self, columns, rows, frame=None):
        x, y, visible, raw = self._read(frame)
        self.left, self.top = max(0, x - columns + 1), max(0, y - rows + 1)
        self.cursor = (x - self.left, y - self.top) if visible else None
        return live_lines(raw, columns, rows, self.left, self.top, kind=self.item['kind'])

    def handle_left(self):
        """Return True only when focus should move to the session list."""
        # A previous edit can be in the same tty read. Allow its redraw before
        # testing the boundary, independently of the browser's cached frame.
        self._read()
        delay = self.redraw_until - time.monotonic()
        if delay > 0 and self.before_write in (None, self.position):
            time.sleep(delay)
            self._read()
        if self.at_start:
            return True
        self.write(b'\033[D')
        return False

    def write(self, data, *, raw=True, click=None, guard=False):
        if self.appkeys and raw and data in (b'\x1b[A', b'\x1b[B', b'\x1b[C', b'\x1b[D'):
            data = b'\x1bO' + data[-1:]
        # Serialize just this write with hd send's paste + Enter. Focus never
        # owns the session. Keep targeting the original terminal if an ID is reused.
        observe = raw and data == b'\r'
        with e.locked(self.item["id"]):
            # A second view can switch conversations after attach, before
            # the input already queued for this selection reaches the tty.
            if self.first_input or guard:
                current = e.load(self.item['id'])
                expected = e.destination(self.item)
                e.check_destination(current, expected)
                if self.first_input and (current['kind'] in ('claude', 'agy', 'opencode') or current.get('codex_thread')):
                    current = e.refresh_session(current, e.getpane(current), under_lock=True)
                    e.check_destination(current, expected)
                self.first_input = False
            e.invalidate_input(self.item, human=True)
            with e.manual_submit(self.item) if observe else contextlib.nullcontext():
                e.paste(self.item, data, raw=raw)
            if guard and (observe or click is not None):
                # Follow only a switch already published during this input.
                current = e.load(self.item['id'])
                if current['target'] == self.item['target']:
                    self.item = e.refresh_session(current, e.getpane(current), under_lock=True)
        self.before_write, self.position = self.position, None
        self.redraw_until = time.monotonic() + .035
