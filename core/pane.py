"""A tmux control client for one focused terminal in the session browser."""
import os
import subprocess

import engine as e
from preview import live_lines


class Pane:
    def __init__(self, item, columns, rows):
        self.item = item
        self.target = '=' + item['target']
        self.cursor = None
        self.left = self.top = 0
        self.mouse = self.appkeys = False
        # Control mode supplies sizing and redraw notifications. The browser
        # owns the outer tty and only renders the sanitized pane grid.
        self.client = subprocess.Popen(
            e.TM + ['-C', 'attach-session', '-E', '-t', self.target, ';',
                    'refresh-client', '-C', f'{columns}x{rows}'],
            env=e.ENV, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def resize(self, columns, rows):
        self.client.stdin.write(f'refresh-client -C {columns}x{rows}\n'.encode())
        self.client.stdin.flush()

    def close(self):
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

    def snapshot(self, columns, rows):
        target = self.target + ':'
        meta, _, raw = e.tm(
            'display-message', '-p', '-t', target,
            '#{pane_dead} #{cursor_x} #{cursor_y} #{cursor_flag} #{keypad_cursor_flag} #{mouse_any_flag}',
            ';', 'capture-pane', '-p', '-e', '-N', '-t', target).partition('\n')
        dead, x, y, visible, appkeys, mouse = map(int, meta.split())
        if dead:
            raise e.Problem('会话已结束')
        self.appkeys, self.mouse = bool(appkeys), bool(mouse)
        self.left, self.top = max(0, x - columns + 1), max(0, y - rows + 1)
        self.cursor = (x - self.left, y - self.top) if visible else None
        return live_lines(raw, columns, rows, self.left, self.top)

    def write(self, data, *, raw=True):
        if self.appkeys and raw and data in (b'\x1b[A', b'\x1b[B', b'\x1b[C', b'\x1b[D'):
            data = b'\x1bO' + data[-1:]
        # Serialize just this write with hd send's paste + Enter. Focus never
        # owns the session. Keep targeting the original terminal if an ID is reused.
        with e.locked():
            e.paste(self.item, data, raw=raw)
