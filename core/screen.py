"""Two-pane session browser. Only the focused pane receives keyboard input."""
import contextlib
import os
import re
import select
import subprocess
import sys
import termios
import time
import tty

import engine as e
import native
from pane import Pane
from preview import CONTROL, RESET, SGR, glyphs, select_lines, view_lines, width

NAMES = {"claude": "Claude Code", "codex": "Codex", "opencode": "OpenCode", "agy": "Antigravity"}
PALETTE = {"claude": 216, "opencode": 147, "codex": 115, "agy": 111}
STATES = {"attention": ("confirm", 215), "error": ("error", 203),
          "busy": ("busy", 114), "active": ("live", 115), "quiet": ("idle", 245),
          "starting": ("starting", 110), "ended": ("ended", 242), "inspect": ("check", 215)}
ACCENT = 115
LAUNCH_WIDTH = 30
RESOLVED_HOME = str(e.HOME.resolve())
QUIT_WINDOW = 2.0
EXIT_COMMANDS = (b'/exit', b'/quit', b'/q')
EXIT_WINDOW = 5.0
EXIT_KEYS = (b'\x03', b'\x04', b'\033[99;5u', b'\033[100;5u', b'\033[27;5;99~', b'\033[27;5;100~')
KEYS = {b'\x1b[A': 'up', b'\x1b[B': 'down', b'\x1b[C': 'right', b'\x1b[D': 'left',
        b'\x1bOA': 'up', b'\x1bOB': 'down', b'\x1bOC': 'right', b'\x1bOD': 'left',
        b'\x1b[1~': 'home', b'\x1b[4~': 'end',
        b'\x1b[5~': 'pgup', b'\x1b[6~': 'pgdn',
        b'\x1b[H': 'home', b'\x1b[F': 'end', b'\r': 'right', b'\n': 'right',
        b'\x03': 'ctrl-c', b'\x1b[99;5u': 'ctrl-c', b'\x1b[27;5;99~': 'ctrl-c',
        b'\x7f': 'erase', b'\x08': 'erase'}
MOUSE = re.compile(rb'\x1b\[<(\d+);(\d+);(\d+)([Mm])')


def safe(s):
    return CONTROL.sub(' ', str(s))


def paint(s, n=245, bold=False):
    return '\033[' + ('1;' if bold else '') + '38;5;' + str(n) + 'm' + safe(s) + RESET


def shortpath(path):
    # getcwd() resolves macOS aliases such as /var → /private/var.
    path = str(path)
    for home in (str(e.HOME), RESOLVED_HOME):
        if path == home or path.startswith(home + '/'):
            return safe('~' + path[len(home):])
    return safe(path)


def clip(text, cells):
    text = safe(text)
    if cells < 1:
        return ''
    if text.isascii():
        return text if len(text) <= cells else text[:cells-1] + '…'
    used = j = 0
    for glyph, w in glyphs(text):
        if used + w > cells or used + w == cells and j + len(glyph) < len(text):
            return text[:j] + '…'
        used += w
        j += len(glyph)
    return text


def text_width(text):
    return len(text) if text.isascii() else sum(n for _, n in glyphs(text))


def project_path(path):
    """Keep the project name visible when the parent directories don't fit."""
    path = shortpath(path)
    parent, sep, name = path.rpartition('/')
    prefix = parent + sep
    if text_width(path) > LAUNCH_WIDTH:
        prefix = '…/'
    return paint(prefix, 245) + paint(clip(name, LAUNCH_WIDTH - text_width(prefix)), 249)


@contextlib.contextmanager
def terminal():
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        sys.stdout.write('\033[22;0t\033[?1049h\033[?25l\033[?7l\033[?1002h\033[?1006h\033[?2004h\033[2J')
        sys.stdout.flush()
        yield fd
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        sys.stdout.write(RESET + '\033[?2004l\033[?1006l\033[?1002l\033[?7h\033[?25h\033[?1049l\033[23;0t')
        sys.stdout.flush()


class Paste(bytes):
    """A bracketed paste must never be interpreted as browser shortcuts."""


class Input:
    """Handle coalesced arrows, split escape sequences and UTF-8 search text."""
    def __init__(self, focused=lambda: False):
        self.focused = focused
        self.buf = b''
        self.paste = None
        self.deadline = 0

    def feed(self, raw):
        # Output from the session may wake select() while an escape sequence
        # is still arriving. Only a timeout since the last key flushes it.
        self.deadline = time.monotonic() + .04
        self.buf += raw
        while self.buf:
            b = self.buf
            if self.paste is not None:
                pos = b.find(b'\033[201~')
                if pos < 0:
                    if self.focused():
                        self.paste.extend(b[:-5])
                    self.buf = b[-5:]
                    return
                if self.focused():
                    self.paste.extend(b[:pos])
                self.buf = b[pos + 6:]
                data, self.paste = self.paste, None
                if self.focused() and data:
                    yield Paste(data)
                continue
            if b.startswith(b'\033[200~'):
                self.paste = bytearray()
                self.buf = b[6:]
                continue
            m = MOUSE.match(b)
            if m:
                self.buf = b[m.end():]
                yield (*map(int, m.group(1, 2, 3)), m[4])
                continue
            # Recheck after each yield: one tty read can contain Right, text,
            # Left and a list shortcut. Preserve native keys and UTF-8 bytes.
            if self.focused():
                if b.startswith(b'\x1c'):
                    self.buf = b[1:]
                    yield 'list'
                    continue
                if raw and len(b) < 48 and (b in (b'\033', b'\033O') or
                                           re.fullmatch(rb'\033\[[0-9:;<]*', b)):
                    return
                seq = re.match(rb'\033(?:\[[0-9:;<]*[A-Za-z~]|O[A-Z])', b)
                if seq:
                    n = seq.end()
                else:
                    boundary = re.search(rb'[\033\034]', b[1:])
                    n = boundary.start() + 1 if boundary else len(b)
                key, self.buf = b[:n], b[n:]
                if key in (b'\033[D', b'\033OD'):
                    yield 'left'
                elif key in (b'\033[92;5u', b'\033[27;5;92~'):
                    yield 'list'
                else:
                    yield key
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
    def __init__(self, last='', note='', query=None, *, picker=''):
        self.picker = picker
        self.selected = last
        self.notice = note
        self.quit_until = 0
        self.query = query
        self.entries = []
        self.shown = []
        self.first = 0
        self.follow()
        self.frame = []
        self.cache = None
        self.recovery_reason = ''
        self.lines = []
        self.visible = []
        self.drag = None
        self.copied_until = 0
        self.next_frame = self.next_index = 0
        self.click = (0, -1)
        self.size = None
        self.title = None
        self.pane = None
        self.cursor = None
        self.exit_prefix = b''
        self.exiting = {}

    def manual_key(self, target, key):
        # Only retain a possible quit command, never the user's draft. A paste
        # still needs an explicit Enter. Ctrl+C can also just interrupt work.
        enter = not isinstance(key, Paste) and key.endswith(b'\r')
        chunk = key[:-1] if enter else key
        prefix = self.exit_prefix + chunk if len(chunk) <= 5 else b''
        self.exit_prefix = prefix if any(cmd.startswith(prefix) for cmd in EXIT_COMMANDS) else b''
        shortcut = not isinstance(key, Paste) and key.endswith(EXIT_KEYS)
        if shortcut or (enter and self.exit_prefix in EXIT_COMMANDS):
            self.exiting[target] = time.monotonic() + EXIT_WINDOW
        else:
            self.exiting.pop(target, None)
        if enter:
            self.exit_prefix = b''

    def index(self):
        # A modal picker stays open even if sessions appear in another window.
        entries = [] if self.picker else e.listing(True, targets=True)
        if self.exiting:
            now = time.monotonic()
            self.exiting = {t: until for t, until in self.exiting.items() if until > now}
            removed = False
            for item in entries:
                target = item['target']
                if target in self.exiting and item['state'] == 'ended':
                    del self.exiting[target]
                    if str(item['exit']) == '0' and e.remove(item['id'], exited_target=target):
                        removed = True
            if removed:
                entries = e.listing(True, targets=True)
                if not entries:
                    self.query = None
        if self.frozen is not None and not any(
                i['id'] == self.selected and e.destination(i) == self.frozen_target for i in entries):
            self.follow()
            self.cache = None
            self.next_frame = 0
        self.empty = not entries
        self.entries = entries or [dict(id='+' + k, title=NAMES[k], kind=k, cwd=os.getcwd(),
                                       state='new') for k in NAMES]
        self.filter()
        if self.shown and self.shown[self.pos]['state'] == 'ended':
            # A transcript can arrive or disappear without changing the dead
            # pane. Recheck on the slower list refresh, not on every frame.
            self.cache = None
            self.next_frame = 0
        self.next_index = float('inf') if self.picker else time.monotonic() + 1.5

    def filter(self):
        q = (self.query or '').casefold()
        # A generated title can replace the matching first line mid-keystroke.
        # Keep that terminal focused until the user returns to the list.
        self.shown = [i for i in self.entries
                      if (self.pane and i.get('target') == self.pane.item['target']) or
                      q in ' '.join((i['id'], i['title'], i['cwd'], i['kind'], NAMES[i['kind']])).casefold()]
        self.pos = next((j for j, i in enumerate(self.shown) if i['id'] == self.selected), 0)
        self.choose(self.pos)

    def choose(self, pos):
        self.pos = pos % len(self.shown) if self.shown else 0
        key = self.shown[self.pos]['id'] if self.shown else ''
        if key != self.selected:
            self.blur()
            self.scroll = 0
            self.next_frame = 0
            self.cache = None
            self.selected = key

    def displayed_item(self):
        # A public ID can be reused between drawing the sidebar and Right.
        # Never mix the old label with the replacement's preview or input.
        item = e.load(self.selected)
        if e.destination(item) != e.destination(self.shown[self.pos]):
            self.next_index = 0
            raise e.Problem('会话已更换，请重新确认')
        return item

    def focus(self):
        if self.size[0] < 46 or self.size[1] < 8:
            return
        item = self.displayed_item()
        current = e.refresh_session(item, e.getpane(item))
        e.check_destination(current, e.destination(item))
        self.pane = Pane(current, self.body_width, self.size[1] - 3)
        self.click = (0, -1)
        self.follow()
        self.next_frame = self.quit_until = 0
        self.notice = ''

    def blur(self):
        self.exit_prefix = b''
        self.follow()
        self.copied_until = 0
        if self.pane:
            self.pane.close()
            self.pane = self.cache = None
            self.next_frame = self.next_index = 0

    def follow(self):
        self.drag = self.frozen = self.frozen_target = None
        self.history_end = 0
        self.history_anchor = None
        self.scroll = 0

    def freeze(self):
        # Lines are replaced, not edited, by the renderer. Keep a private
        # sequence for prepending history, independent of live redraws.
        if self.frozen is None:
            self.frozen = self.lines.copy()
            self.frozen_target = e.destination(self.shown[self.pos])

            try:
                item = self.displayed_item()
                target = '=' + item['target'] + ':'
                self.history_end = int(e.tm('display-message', '-p', '-t', target, '#{history_size}'))
                if self.shown[self.pos]['state'] == 'ended':
                    self.history_end = max(0, self.history_end - e.EXIT_HISTORY)
            except (e.Problem, OSError, ValueError):
                self.history_end = 0

    def earlier(self):
        # Read one older page without including the live grid. Anchor to
        # the captured history index so appended rows do not shift the page.
        if not self.history_end:
            return False
        try:
            item = self.displayed_item()
            e.check_destination(item, self.frozen_target)
            target = '=' + item['target'] + ':'
            count = min(self.history_end, max(64, self.size[1]))
            overlap = int(self.history_anchor is not None)
            for _ in range(3):
                size = int(e.tm('display-message', '-p', '-t', target, '#{history_size}'))
                offset = size - self.history_end
                if offset < overlap:
                    break
                current, _, raw = e.tm('display-message', '-p', '-t', target, '#{history_size}', ';',
                                       'capture-pane', '-p', '-e', '-N', '-S', str(-offset-count),
                                       '-E', str(-offset-1+overlap), '-t', target).partition('\n')
                if int(current) != size:
                    continue
                chunk = raw.removesuffix('\n').split('\n')
                if len(chunk) != count + overlap:
                    break
                if overlap and SGR.sub('', chunk.pop()) != self.history_anchor:
                    break  # The buffer has rolled over. Never splice unrelated text.
                self.history_anchor = SGR.sub('', chunk[0])
                self.history_end -= count
                self.frozen[:0] = view_lines('\n'.join(chunk)+'\n', self.body_width)
                return True
        except (e.Problem, OSError, ValueError):
            pass
        self.notice = 'History changed'
        return False

    def scroll_by(self, amount):
        if self.empty or not self.selected:
            return
        self.freeze()
        height = self.size[1] - 3
        want = self.scroll + amount
        while want > 0 and want + height > len(self.frozen) and self.earlier():
            pass
        self.scroll = max(0, min(len(self.frozen) - height, want))
        if not self.scroll and not self.drag:
            self.follow()

    def sample(self):
        if self.pane:
            try:
                self.lines = self.pane.snapshot(self.body_width, self.size[1] - 3)
                self.next_frame = time.monotonic() + .35
                return
            except (e.Problem, OSError):
                self.blur()
        self.next_frame = time.monotonic() + .16
        if not self.selected or self.selected.startswith('+'):
            self.lines = []
            return
        selected = self.shown[self.pos]
        ended = selected['state'] == 'ended'
        item = selected
        try:
            item = self.displayed_item()
            # Match the recovery menu's logical lines even when a narrow pane wraps the ID.
            raw = e.capture(item, history=e.EXIT_HISTORY if ended else 0, color=True, join=ended)
        except (e.Problem, OSError):
            raw = ''
        height = max(1, self.size[1] - 3)
        mark = (self.selected, e.destination(item), item.get('native'), ended, self.body_width, height, raw)
        if self.cache != mark:
            self.recovery_reason = ''
            if ended:
                if item.get('probe'):
                    item = native.identify(item)
                _, self.recovery_reason = native.recovery(item, SGR.sub('', raw))
                # The exit banner sits at the bottom of a mostly empty grid.
                # Keep the actual error next to it, even in a short terminal.
                lines = view_lines(raw, self.body_width)
                self.lines = [line for line in lines if SGR.sub('', line).strip()]
                if self.recovery_reason:
                    note = self.recovery_reason + ' · → New or history'
                    self.lines.append(paint(clip(note, self.body_width), 215))
            else:
                self.lines = view_lines(raw, self.body_width, height)
            self.cache = mark
        else:
            self.next_frame += .14

    def launcher_hints(self, left, y):
        if self.picker:
            links = [('/ search', 'find'), ('esc back', 'back')]
        else:
            links = [('h history', 'history'), ('? more', 'actions')]
        line = paint('↑↓', 251) + paint(' select', 246)
        used = len('↑↓ select')
        for i, (label, op) in enumerate(links):
            start = used + 3 if i == 0 else LAUNCH_WIDTH - len(label)
            key, text = label.split(' ', 1)
            line += ' ' * (start - used) + paint(key, 251) + paint(' ' + text, 246)
            used = start + len(label)
            for x in range(start, used):
                self.shortcuts[left + x, y] = op
        return line

    def launcher_frame(self, footer):
        """The welcome screen and the explicit picker share a single column."""
        cols, rows = self.size
        frame = [''] * rows
        left = (cols - LAUNCH_WIDTH) // 2
        pad = ' ' * left
        # Keep the header and controls stationary while filtering.
        gap = int(rows >= len(NAMES) + 6)
        top = (rows - len(NAMES) - 3 - 2 * gap) // 2
        first = top + 2 + gap
        bottom = first + len(NAMES) + gap
        heading, action = ('History', '→ browse') if self.picker == 'history' else ('New session', '→ start')
        mark = ''.join(paint('▰', PALETTE[k]) for k in NAMES)
        frame[top] = pad + paint(heading.ljust(LAUNCH_WIDTH - len(NAMES)), 255, True) + mark
        frame[top + 1] = pad + project_path(self.entries[0]['cwd'])
        self.launch_columns = range(left - 2, left + LAUNCH_WIDTH)
        for j, item in enumerate(self.shown):
            color = PALETTE[item['kind']]
            name = item['title']
            focus = j == self.pos
            row = pad[:-2] + paint('▎ ', color) if focus else pad
            row += paint(name, color, focus)
            if focus:
                row += paint(action.rjust(LAUNCH_WIDTH - len(name)), color)
                for x in range(left + LAUNCH_WIDTH - len(action), left + LAUNCH_WIDTH):
                    self.shortcuts[x, first + j] = 'open'
            frame[first + j] = row
            self.targets[first + j] = j
        if not self.shown:
            frame[first] = pad + paint('No matches', 246)
        frame[bottom] = pad + (footer or self.launcher_hints(left, bottom))
        if self.notice:
            note = clip(self.notice, cols - 2)
            indent = min(left, (cols - text_width(note)) // 2)
            frame[min(bottom + 2, rows - 1)] = ' ' * indent + paint(note, 215)
        return frame

    def session_frame(self, footer):
        rows = self.size[1]
        height = rows - 3
        stride = 3 if rows >= 20 else 2 if rows >= 12 else 1
        count = max(1, (rows - 5) // stride)
        self.first = max(0, min(self.first, len(self.shown) - count, self.pos))
        self.first = max(self.first, self.pos - count + 1)
        left, right = {}, {}
        left[1] = '  ' + paint('Sessions', 245 if self.pane else ACCENT, True)
        left[1] += paint('  ' + str(len(self.entries)), 244)
        for j in range(self.first, min(len(self.shown), self.first + count)):
            item = self.shown[j]
            k = item['kind']
            y = 3 + (j - self.first) * stride
            focus = j == self.pos
            mark = paint('▎ ', 244 if self.pane else ACCENT, True) if focus else '  '
            title = clip(item['title'], self.side - 4)
            left[y] = mark + paint(title, 255 if focus else 249, focus)
            self.targets[y] = j
            if stride > 1:
                state, color = STATES[item['state']]
                tag = NAMES[k] if len(NAMES[k]) + len(state) + 5 <= self.side else k
                caption = paint('  ' + state, color) if len(tag) + len(state) + 4 < self.side else paint(' ●', color)
                left[y + 1] = '  ' + paint(tag, PALETTE[k]) + caption
                self.targets[y + 1] = j
        if not footer and not self.pane:
            gap = '  ' if self.side < 15 else '   '
            labels = []
            start = 2
            for label, op in (('+ new', 'new'), ('/', 'find'), ('?', 'actions')):
                for x in range(start, start + len(label)):
                    self.shortcuts[x, rows - 2] = op
                labels.append(label)
                start += len(label) + len(gap)
            footer = paint(gap.join(labels), 245)
        left[rows - 2] = '  ' + footer
        if not self.shown:
            right[1] = paint('No matches', 246)
        else:
            i = self.shown[self.pos]
            k = i['kind']
            if time.monotonic() < self.copied_until:
                hint_key = 'Copied'
            elif self.scroll:
                hint_key = '↑ History'
            elif self.pane:
                hint_key = '← List' if self.pane.at_start else r'Ctrl+\ List'
            elif self.recovery_reason:
                hint_key = '→ Reopen'
            else:
                hint_key = '→ Input' if i['state'] != 'ended' else '→ Resume'
            head = clip(i['id'], max(5, self.body_width // 2))
            path = clip(shortpath(i['cwd']), self.body_width - len(head) - len(hint_key) - 5)
            right[1] = (paint(hint_key, ACCENT if self.pane else 249, bool(self.pane)) +
                        paint('   ' + head, PALETTE[k], True) + paint('  ' + path, 244))
            source = self.frozen if self.frozen is not None else self.lines
            finish = len(source) - self.scroll
            self.visible = source[max(0, finish - height):finish]
            lines = self.visible
            if self.drag and self.drag[1] is not None and lines:
                # Selection coordinates are relative to the document bottom.
                # Highlight only the viewport, even for a long selection.
                (top, x), (bottom, y) = sorted(self.drag)
                offset = len(lines) + self.scroll
                start = (top + offset, x) if top + offset >= 0 else (0, 0)
                end = (bottom + offset, y) if bottom + offset < len(lines) else (len(lines)-1, self.body_width-1)
                if start <= end:
                    lines, _ = select_lines(lines, self.body_width, start, end)
            for y, line in enumerate(lines, 3):
                right[y] = line
            if i['state'] == 'ended' and not lines:
                right[3] = paint('Ended  ·  h history', 245)
        if self.notice:
            right[1] = paint(clip(self.notice, self.body_width), 215)
        divider = RESET + f'\033[{self.side + 1}G' + paint('│', ACCENT if self.pane else 238) + '  '
        return [left.get(y, '') + divider + right.get(y, '') + RESET for y in range(rows)]

    def draw(self):
        cols, rows = os.get_terminal_size()
        if self.size != (cols, rows):
            self.follow()
            if self.notice.startswith('Resize to '):
                self.notice = ''
            self.visible = []
            self.size = cols, rows
            self.frame = []
            self.next_frame = 0
            self.side = max(14, min(28, cols // 5 + 2))
            self.body_width = max(1, cols - self.side - 5)
            if self.pane:
                if cols < 46 or rows < 8:
                    self.blur()
                else:
                    self.pane.resize(self.body_width, rows - 3)
        self.targets = {}
        self.shortcuts = {}
        self.launch_columns = range(0)
        pending = time.monotonic() < self.quit_until
        hint = 'Ctrl+C again to exit' if self.empty or self.side >= 23 else 'Ctrl+C again'
        footer = ''
        if pending:
            footer = paint(hint, 222)
        elif self.query is not None:
            limit = LAUNCH_WIDTH - 3 if self.empty else self.side - 6
            footer = paint('/ ', ACCENT) + clip(self.query, limit) + paint('▏', ACCENT)
        self.too_small = cols < (LAUNCH_WIDTH + 4 if self.empty else 46) or rows < 8
        if self.too_small:
            message = hint if pending else '  Resize terminal to 46 x 8'
            frame = [paint(clip(message, cols), 245) if y == min(1, rows - 1) else '' for y in range(rows)]
        elif self.empty:
            frame = self.launcher_frame(footer)
        else:
            if time.monotonic() >= self.next_frame:
                self.sample()
            frame = self.session_frame(footer)
        changes = [f'\033[{y+1};1H\033[2K' + row for y, row in enumerate(frame)
                   if y >= len(self.frame) or row != self.frame[y]]
        title = 'hd' if self.empty or not self.selected else 'hd · ' + safe(self.selected)
        if self.title != title:
            changes.insert(0, '\033]2;' + title + '\007')
            self.title = title
        cursor = self.pane.cursor if self.pane and not self.drag else None
        if changes or cursor != self.cursor:
            self.cursor = cursor
            if cursor is not None:
                x, y = cursor
                changes.append(f'\033[{y+4};{x+self.side+4}H\033[?25h')
            sys.stdout.write('\033[?2026h\033[?25l' + ''.join(changes) + '\033[?2026l')
            sys.stdout.flush()
        self.frame = frame

    def copy(self, start, end):
        source = self.frozen
        _, text = select_lines(source, self.body_width, (len(source)+start[0], start[1]),
                               (len(source)+end[0], end[1]))
        if not text.strip():
            return
        try:
            subprocess.run(['/usr/bin/pbcopy'], input=text.encode(), env=e.ENV,
                           stderr=subprocess.DEVNULL, timeout=2, check=True)
        except (OSError, subprocess.SubprocessError):
            self.notice = 'Copy failed'
        else:
            self.copied_until = time.monotonic() + 1.2

    def pane_mouse(self, button, row, col, *actions):
        if self.pane.mouse and 0 <= col < self.body_width and 0 <= row < self.size[1] - 3:
            x, y = col + self.pane.left + 1, row + self.pane.top + 1
            seq = f'\033[<{button};{x};{y}'.encode()
            data = b''.join(seq + action for action in actions)
            if button == 0:
                self.pane.write(data, click=(x - 1, y - 1))
            else:
                self.pane.write(data)

    def point(self, point):
        height = min(self.size[1] - 3, len(self.frozen))
        return point[0] - height - self.scroll, point[1]

    def mouse(self, button, x, y, action):
        if self.too_small:
            return
        self.quit_until = 0
        row, col = y - 4, x - self.side - 4
        point = (max(0, min(row, self.size[1] - 4)), max(0, min(col, self.body_width - 1)))
        if self.drag and button in (64, 65):
            if action == b'M':
                self.scroll_by(3 if button == 64 else -3)
                self.drag = self.drag[0], self.point(point)
            return
        if button & 32:  # Button motion, including drags that leave the pane.
            if self.drag and (button & 3) == 0:
                self.drag = self.drag[0], self.point(point)
            return
        if self.drag and action == b'm' and (button & 3) == 0:
            start, moved = self.drag
            self.drag = None
            end = self.point(point)
            if moved is not None or end != start:
                self.copy(start, end)
                if self.pane or not self.scroll:
                    self.follow()
                return
            self.follow()
            if not self.pane:
                return 'open'
            # Only a click goes through to the native app. Send both halves
            # together so selecting text can never activate a control.
            self.pane_mouse(0, row, col, b'M', b'm')
            return
        if button == 0 and action == b'm':
            return
        self.drag = None
        if button == 0 and not self.empty and self.selected and x > self.side + 1 and row >= 0:
            self.freeze()
            self.drag = self.point(point), None
            return
        if self.pane:
            if x > self.side:
                self.pane_mouse(button, row, col, action)
                return
            if button != 0 or action != b'M':
                return
            self.blur()
            if y - 1 not in self.targets:
                return
        if action != b'M':
            return
        if button in (64, 65):
            if not self.empty and x > self.side:
                self.scroll_by(3 if button == 64 else -3)
            else:
                self.choose(self.pos + (-1 if button == 64 else 1))
        elif button == 0:
            if (x - 1, y - 1) in self.shortcuts:
                return self.shortcuts[x - 1, y - 1]
            if self.empty:
                if x - 1 not in self.launch_columns:
                    return
            elif x > self.side:
                return 'open' if self.selected else None
            if y - 1 in self.targets:
                j = self.targets[y - 1]
                if j >= len(self.shown):
                    return
                self.choose(j)
                item = self.shown[j]
                target = self.selected if self.empty else e.destination(item)
                then, old = self.click
                self.click = time.monotonic(), (j, target)
                if old == self.click[1] and self.click[0] - then < .4:
                    return 'open'

    def event(self, key):
        op = self.handle(key)
        if op in ('open', 'new', 'history', 'actions') and self.size and (self.size[0] < 46 or self.size[1] < 8):
            self.notice = 'Resize to 46 x 8 to continue'
            return
        return op

    def handle(self, key):
        self.notice = ''
        self.copied_until = 0
        if isinstance(key, tuple):
            return self.mouse(*key)
        if self.drag:
            self.drag = None
            if self.pane or not self.scroll:
                self.follow()
            if key in ('esc', b'\033'):
                return
        if self.picker and (key == 'ctrl-c' or self.query is None and key in ('esc', 'left')):
            return 'back'
        if self.pane:
            if key in ('list', 'left'):
                if key == 'list' or self.pane.handle_left():
                    self.blur()
            elif isinstance(key, bytes):
                self.pane.write(key, raw=not isinstance(key, Paste))
                self.manual_key(self.pane.item['target'], key)
            return
        if key == 'ctrl-c':
            now = time.monotonic()
            if now < self.quit_until:
                return 'quit'
            self.quit_until = now + QUIT_WINDOW
            return
        self.quit_until = 0
        if key in ('up', 'down'):
            self.choose(self.pos + (1 if key == 'down' else -1))
        elif key in ('home', 'end'):
            self.choose(0 if key == 'home' else -1)
        elif key in ('pgup', 'pgdn'):
            self.scroll_by((self.size[1] - 5) * (1 if key == 'pgup' else -1))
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
        elif not self.picker:
            return {'n': 'new', '+': 'new', 'h': 'history',
                    'e': 'rename', 'd': 'close',
                    '?': 'actions'}.get(key)

    def run(self, focus_target=None):
        events = Input(lambda: self.pane is not None)
        with terminal() as fd, contextlib.ExitStack() as cleanup:
            cleanup.callback(self.blur)
            if focus_target:
                selected = self.selected
                self.index()
                # A picker or take chose a particular terminal before this
                # refresh. Keep pending input away from any replacement.
                if (self.selected != selected or not self.shown or
                        e.destination(self.shown[self.pos]) != focus_target):
                    raise e.Problem('会话已更换，请重新确认')
                self.draw()
                if self.shown[self.pos]['state'] != 'ended':
                    self.focus()
            while True:
                if time.monotonic() >= self.next_index:
                    self.index()
                self.draw()
                pending = bool(events.buf) and events.paste is None
                deadline = events.deadline if pending else time.monotonic() + .12
                readers = [fd]
                if self.pane:
                    readers.append(self.pane)
                    deadline = min(deadline, self.next_frame)
                ready = select.select(readers, [], [], max(0, deadline - time.monotonic()))[0]
                if self.pane in ready:
                    if self.pane.changed():
                        self.next_frame = min(self.next_frame, time.monotonic() + .012)
                    else:
                        self.blur()
                        continue
                if fd in ready:
                    raw = os.read(fd, 4096)
                    if not raw:
                        return 'quit', self.selected
                elif pending and time.monotonic() >= events.deadline:
                    raw = b''
                else:
                    continue
                for key in events.feed(raw):
                    op = self.event(key)
                    if op == 'find':
                        self.query = ''
                    elif op == 'open' and self.shown[self.pos]['state'] not in ('new', 'ended'):
                        self.focus()
                    elif op:
                        return op, self.selected
