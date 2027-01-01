"""Focus, copy, and keyboard routing in shared tmux grids."""
import contextlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if 'engine' not in sys.modules:
    os.environ['HDECK_INSTANCE'] = 'test-' + uuid.uuid4().hex[:12]
sys.path.insert(0, str(ROOT / 'core'))
import engine as e
from screen import Browser, Paste


def item(j):
    return dict(id=f'agent{j}', title=f'任务 {j}', target=f'hd-{j}', kind='codex',
                cwd=str(ROOT), native='', model='', created=time.time()-5, state='unknown')


class GridTest(unittest.TestCase):
    def setUp(self):
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        root = patch.object(e, 'ROOT', Path(storage.name))
        root.start()
        self.addCleanup(root.stop)

    def browser(self, count=4, size=(119, 35)):
        if e.WINDOWS:
            mock = patch.object(e.win, 'request', return_value={'history_size': 0})
            mock.start()
            self.addCleanup(mock.stop)
        self.items = {i['id']: i for i in map(item, range(count))}
        for mock in (patch.object(e, 'listing', side_effect=lambda *a, **kw: list(self.items.values())),
                     patch.object(e, 'load', side_effect=lambda key: self.items[key]),
                     patch('pane.subprocess.Popen', side_effect=lambda *a, **kw: Mock()),
                     patch.object(e, 'locked', new=contextlib.nullcontext)):
            mock.start()
            self.addCleanup(mock.stop)
        self.paste = patch.object(e, 'paste')
        self.sent = self.paste.start()
        self.addCleanup(self.paste.stop)
        b = Browser()
        b.index()
        b.size = size
        self.addCleanup(b.close_grid)
        return b

    def test_removed_replaced_and_missing_slots_never_redirect_input(self):
        b = self.browser(3)
        b.event('g')
        b.event(b'1')
        self.items['agent0'] = dict(self.items['agent0'], conversation='other')
        b.event(b'2')
        b.event(b'\033[17~')
        b.event(b'3')
        self.assertEqual(self.sent.call_count, 1)
        b.event(b'\035')
        self.assertEqual(b.grid.active.item['id'], 'agent1')
        self.items['agent1'] = dict(self.items['agent1'], target='replacement')
        b.index()
        b.event(Paste(b'4'))
        self.assertEqual(self.sent.call_count, 1)
        b.event(b'\033OR')
        b.event(b'5')
        self.assertEqual(self.sent.call_args.args[0]['id'], 'agent2')
        del self.items['agent2']
        b.index()
        b.event(b'6')
        self.assertEqual(self.sent.call_count, 2)

    def test_history_and_drag_are_local_and_only_click_focuses(self):
        b = self.browser(2, (100, 17))
        b.event('g')
        first, second = b.grid.visible
        first.lines = ['left'] * 14
        second.lines = ['中文 right'] * 14
        second.pane.mouse = True
        with patch.object(e, 'tm', return_value='0'), patch('viewport.subprocess.run') as copy:
            b.event((0, 52, 2, b'M'))
            b.event((32, 55, 2, b'M'))
            b.event((0, 55, 2, b'm'))
            self.assertEqual(copy.call_args.kwargs['input'].decode('utf-16le' if e.WINDOWS else 'utf-8'), '中文')
            self.assertIs(b.grid.active, first)
            b.event((0, 52, 2, b'M'))
            b.event((0, 52, 2, b'm'))
            self.assertIs(b.grid.active, second)
            self.sent.assert_not_called()
            b.event((0, 53, 3, b'M'))
            b.event((0, 53, 3, b'm'))
            self.assertEqual(self.sent.call_args.args[1], b'\033[<0;2;2M\033[<0;2;2m')
            first.lines = [str(j) for j in range(20)]
            b.event((64, 5, 3, b'M'))
            first.lines = ['fresh']
            self.assertEqual(first.visible_lines()[-1], '16')
            self.assertIs(b.grid.active, second)
            self.assertIsNone(second.frozen)
            b.event((65, 5, 3, b'M'))
            self.assertEqual(first.visible_lines(), ['fresh'])

# A byte log lets the test distinguish routing errors from delayed redraws.
ECHO = r"""
import os,sys,tty
tty.setraw(0)
with open(sys.argv[1], 'ab', buffering=0) as f:
    os.write(1, b'\033[?2004h' + sys.argv[2].encode() + b'> ')
    while True:
        data = os.read(0, 4096)
        f.write(data)
        if b'\x04' in data: break
        os.write(1, data.replace(b'\r', b'\r\n'))
"""


@unittest.skipIf(os.name == "nt", "requires tmux")
class GridTerminal(unittest.TestCase):
    def setUp(self):
        self.assertTrue(e.SUITE.startswith('test-'))
        e.init()
        self.outer = [e.TM[0], '-L', e.SUITE + '-grid', '-f', '/dev/null']
        self.addCleanup(self.clean)
        self.items = []
        for j in range(6):
            i = item(j)
            i.update(target='hd-' + uuid.uuid4().hex, created=time.time()-5-j)
            self.items.append(i)
            e.tm('new-session', '-d', '-s', i['target'], '-x', '112', '-y', '30',
                 sys.executable, '-u', '-c', ECHO, str(e.ROOT / i['id']), f'READY{j}')
            e.save(i)
        self.launch = ['env', '-u', 'TMUX', '-u', 'TMUX_PANE', 'TERM=xterm-256color',
                       str(ROOT / 'core/hdeck')]
        self.run_ui('new-session', '-d', '-s', 'ui', '-x', '150', '-y', '39', *self.launch)
        self.run_ui('set-option', '-g', 'status', 'off')
        self.wait('g grid')

    def run_ui(self, *args):
        return subprocess.check_output(self.outer + list(args), text=True)

    def key(self, *keys):
        self.run_ui('send-keys', '-t', 'ui', *keys)

    def wait(self, *matches, absent='never-match'):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            view = self.run_ui('capture-pane', '-p', '-t', 'ui')
            if all(m in view for m in matches) and absent not in view:
                return view
            time.sleep(.04)
        self.fail(f'Expected {matches!r} without {absent!r}:\n{view}')

    def log(self, j):
        return (e.ROOT / self.items[j]['id']).read_bytes()

    def clean(self):
        subprocess.run(self.outer + ['kill-server'], capture_output=True)
        e.tm('kill-server', check=False)
        shutil.rmtree(e.ROOT, ignore_errors=True)

    def test_six_live_terminals(self):
        self.key('g')
        view = self.wait(*(f'READY{j}' for j in range(6)), 'INPUT')
        self.assertEqual(view.count('INPUT'), 1)
        self.assertEqual(view.count('READY'), 6)
        self.assertTrue(all(e.getpane(i)['attached'] == 1 for i in self.items))
        self.key('-l', '一\035二\033OR三\033OS四\033[15~五\033[17~六')
        self.wait('一', '二', '三', '四', '五', '六')
        self.key('F2', 'Tab', 'Left', 'C-c', 'Enter')
        self.key('-l', '\033[200~粘贴\035\033OP\033[201~')
        self.key('F4', 'z')
        self.wait('四z')
        # tmux quotes embedded controls in a bracketed paste. Both belong to F2.
        self.assertEqual([self.log(j) for j in range(6)], [
            '一'.encode(), '二\t\033[D\003\r\033[200~粘贴^]^[OP\033[201~'.encode(),
            '三'.encode(), '四z'.encode(), '五'.encode(), '六'.encode()])
        self.run_ui('resize-window', '-t', 'ui', '-x', '92', '-y', '25')
        self.wait('1/2', '四z', absent='READY4')
        self.key('C-]', 'x')
        self.wait('2/2', '五x', '六')
        self.key('C-\\')
        self.wait('Sessions', 'g grid', absent='INPUT')
        self.assertTrue(all(e.getpane(i)['attached'] == 0 for i in self.items))
        self.key('Home', 'Space', 'Down', 'Space', 'g')
        self.wait('READY0', 'READY1', absent='READY2')
        self.key('C-d')
        self.wait('Ended')
        self.key('-l', 'DO_NOT_SEND')
        self.key('F1', 'q')
        self.wait('一q')
        self.assertTrue(all(b'DO_NOT_SEND' not in self.log(j) for j in range(6)))
        self.key('C-\\')
        self.wait('Sessions', absent='INPUT')

    def test_custom_order_swaps_and_restart(self):
        self.key('Down', 'Down', 'Space', 'Home', 'Space', 'Down', 'Down', 'Down', 'Space',
                 'Up', 'Up', 'Space', 'g')
        def check(order, *matches):
            view = self.wait(*(f'F{n} Codex · 任务 {j}' for n, j in enumerate(order, 1)), *matches)
            self.assertEqual(view.count('INPUT'), 1)
            self.assertNotIn('READY4', view)
            self.assertNotIn('READY5', view)
        check([2, 0, 3, 1], 'Shift+F')
        self.key('C-g', 'S-F1', 'a')
        check([1, 0, 3, 2], 'READY1> a')
        self.assertEqual(self.log(1), b'\x07a')
        self.key('-l', '\033[<0;14;1M\033[<32;91;8M')
        self.wait('Move F1 ↔ F2')
        self.key('-l', '\033[<0;91;8mb')
        check([0, 1, 3, 2], 'READY1> ab')
        self.key('F1', 'c', 'C-]', 'd')
        self.wait('READY0> c', 'READY1> abd')
        self.assertEqual([self.log(j) for j in range(6)], [b'c', b'\x07abd', b'', b'', b'', b''])
        self.key('C-\\')
        self.wait('g grid (4)', '1 任务 0', '2 任务 1')
        self.run_ui('respawn-pane', '-k', '-t', 'ui', *self.launch)
        self.wait('g grid (4)', '3 任务 3', '4 任务 2')
        self.key('g')
        check([0, 1, 3, 2], 'READY1> abd')
