"""Shared terminal styling, scrollback and mouse selection for a single viewport."""
import subprocess
import time
from pathlib import Path

import engine as e
from preview import CONTROL, RESET, SGR, glyphs, select_lines, view_lines


def history_size(target):
    if e.WINDOWS:
        return e.win.request(target.strip("=:"), "info")["history_size"]
    return int(e.tm('display-message', '-p', '-t', target, '#{history_size}'))


def history_page(target, start, end):
    if e.WINDOWS:
        page = e.win.request(target.strip("=:"), "frame", history=-start, end=end)
        return page["info"]["history_size"], page["raw"]
    current, _, raw = e.tm('display-message', '-p', '-t', target, '#{history_size}', ';',
                           'capture-pane', '-p', '-e', '-N', '-S', str(start),
                           '-E', str(end), '-t', target).partition('\n')
    return int(current), raw

NAMES = {"claude": "Claude Code", "codex": "Codex", "opencode": "OpenCode", "agy": "Antigravity"}
PALETTE = {"claude": 216, "opencode": 147, "codex": 115, "agy": 111}
STATES = {"attention": ("waiting", 215), "error": ("error", 203),
          "busy": ("working", 114), "idle": ("idle", 245), "unknown": ("unknown", 249),
          "starting": ("starting", 110), "ended": ("ended", 242)}
ACCENT = 115


def safe(s):
    return CONTROL.sub(' ', str(s))


def paint(s, n=245, bold=False):
    return '\033[' + ('1;' if bold else '') + '38;5;' + str(n) + 'm' + safe(s) + RESET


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


class Viewport:
    """Coordinates are relative to this pane. Freeze only its own history."""
    def __init__(self):
        self.lines = []
        self.visible = []
        self.copied_until = 0
        self.follow()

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
            self.frozen_target = e.destination(self.item)

            try:
                item = self.displayed_item()
                target = '=' + item['target'] + ':'
                self.history_end = history_size(target)
                if self.item['state'] == 'ended':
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
            count = min(self.history_end, max(64, self.body_height))
            overlap = int(self.history_anchor is not None)
            for _ in range(3):
                size = history_size(target)
                offset = size - self.history_end
                if offset < overlap:
                    break
                current, raw = history_page(target, -offset-count, -offset-1+overlap)
                if current != size:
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
        if not self.item or not self.item.get('target'):
            return
        self.freeze()
        height = self.body_height
        want = self.scroll + amount
        while want > 0 and want + height > len(self.frozen) and self.earlier():
            pass
        self.scroll = max(0, min(len(self.frozen) - height, want))
        if not self.scroll and not self.drag:
            self.follow()

    def visible_lines(self):
        height = self.body_height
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
        return lines

    def point(self, point):
        height = min(self.body_height, len(self.frozen))
        return point[0] - height - self.scroll, point[1]

    def copy(self, start, end):
        source = self.frozen
        _, text = select_lines(source, self.body_width, (len(source)+start[0], start[1]),
                               (len(source)+end[0], end[1]))
        if not text.strip():
            return
        try:
            tool = Path(e.ENV["SYSTEMROOT"])/"System32/clip.exe" if e.WINDOWS else '/usr/bin/pbcopy'
            subprocess.run([tool], input=text.encode("utf-16le" if e.WINDOWS else "utf-8"), env=e.ENV,
                           stderr=subprocess.DEVNULL, timeout=2, check=True)
        except (OSError, subprocess.SubprocessError):
            self.notice = 'Copy failed'
        else:
            self.copied_until = time.monotonic() + 1.2
