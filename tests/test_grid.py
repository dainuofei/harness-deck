"""Grid geometry, safe keyboard routing and real interactive tmux sessions."""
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
from grid import GridOrder, capacity, layout
from screen import Browser, Input, Paste, SGR, text_width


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

    def test_geometry(self):
        for w in (37, 38, 64, 75, 76, 80, 113, 114, 151, 200):
            for h in (8, 9, 15, 16, 17, 24, 35, 60):
                cap = capacity(w, h)
                self.assertLessEqual(cap, 6)
                for n in range(1, cap + 1):
                    boxes = layout(w, h, n)
                    self.assertEqual(len(boxes), n)
                    self.assertEqual(sum(b.width * b.height for b in boxes), w * (h-1))
                    for j, b in enumerate(boxes):
                        self.assertGreaterEqual(b.width, 38)
                        self.assertGreaterEqual(b.height, 8)
                        self.assertLessEqual(b.x + b.width, w)
                        self.assertLessEqual(b.y + b.height, h-1)
                        for other in boxes[:j]:
                            self.assertTrue(b.x >= other.x + other.width or b.y >= other.y + other.height)
        self.assertEqual(layout(130, 31, 3)[0].height, 30)
        self.assertEqual(layout(70, 31, 2)[1].y, 15)

    def browser(self, count=4, size=(119, 35)):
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

    def test_mixed_input_switching_and_literal_paste(self):
        b = self.browser(6)
        events = Input(lambda: bool(b.grid), lambda: bool(b.grid))
        literal = b'\035\034\033OP\033[17~\r'
        for part in (b'gA\035B\033O', b'RC\033[14~D\033[15~E\033[17~F\033[',
                     b'200~' + literal + b'\033[20', b'1~\033[93;5u' + '中文'.encode(),
                     b'\033[D\033[27;5;93~\t\003\033[11~g'):
            for key in events.feed(part):
                b.event(key)
        calls = [(c.args[0]['id'], c.args[1]) for c in self.sent.call_args_list]
        self.assertEqual(calls, [(f'agent{i}', bytes([65+i])) for i in range(6)] + [
            ('agent5', literal), ('agent0', '中文'.encode()), ('agent0', b'\033[D'),
            ('agent1', b'\t\003'), ('agent0', b'g')])
        self.assertFalse(self.sent.call_args_list[6].kwargs['raw'])
        self.assertIsInstance(calls[6][1], Paste)
        self.assertTrue(all(c.kwargs['raw'] for c in self.sent.call_args_list[:6]))
        for key in events.feed(b'\034\033[B'):
            b.event(key)
        self.assertIsNone(b.grid)
        self.assertEqual(b.selected, 'agent1')

    def test_previous_and_next_follow_grid_order_across_pages(self):
        b = self.browser(6, (80, 24))
        b.event('g')
        b.event(b'\033[1;2R')  # Swap F1 and F3 without changing the active agent.
        b.grid.tiles[1].stop('Ended')
        b.grid.tiles[5].stop('Disconnected')
        for key, ident, page in ((b'\033[91;5u', 'agent2', 1),
                                 (b'\033[27;5;91~', 'agent4', 2),
                                 (b'\033[91;5u', 'agent3', 1),
                                 (b'\035', 'agent4', 2),
                                 (b'\033[93;5u', 'agent2', 1),
                                 (b'\033[27;5;93~', 'agent0', 1)):
            b.event(key)
            self.assertEqual((b.grid.active.item['id'], b.grid.page), (ident, page))
        self.sent.assert_not_called()

    def test_split_previous_key_native_escape_and_bracketed_paste(self):
        b = self.browser(3)
        events = Input(lambda: bool(b.grid), lambda: bool(b.grid))
        for part in (b'gfirst\033[9', b'1;5uend\035back', b'\033', b'',
                     b'\033[200~\033[91;5u\033[201~', b'\x07'):
            for key in events.feed(part):
                b.event(key)
        self.assertEqual([(c.args[0]['id'], c.args[1]) for c in self.sent.call_args_list],
                         [('agent0', b'first'), ('agent2', b'end'), ('agent0', b'back'),
                          ('agent0', b'\033'), ('agent0', b'\033[91;5u'), ('agent0', b'\x07')])
        self.assertFalse(self.sent.call_args_list[-2].kwargs['raw'])

    def test_filter_marks_paging_and_resize(self):
        b = self.browser(6, (80, 22))
        for k in ('/', 'g', ' '):
            b.event(k)
        self.assertEqual(b.query, 'g ')
        self.assertFalse(b.grid or b.marked)
        for k in ('esc', ' ', 'down', 'down', ' ', 'g'):
            b.event(k)
        self.assertEqual([t.item['id'] for t in b.grid.visible], ['agent0', 'agent2'])
        b.event(b'one')
        self.assertEqual(self.sent.call_args.args[0]['id'], 'agent2')
        b.event('list')
        self.assertEqual(b.selected, 'agent2')
        self.assertEqual(b.marked, ['hd-0', 'hd-2'])
        for k in (' ', 'home', ' ', 'g'):
            b.event(k)
        self.assertEqual(len(b.grid.visible), 4)
        b.event(b'\033OS')
        b.event(b'\035')
        self.assertEqual((b.grid.page, len(b.grid.visible)), (2, 2))
        self.assertEqual(b.grid.active.item['id'], 'agent4')
        b.grid.resize((27, 7))
        b.event(b'ignored')
        self.assertEqual(self.sent.call_count, 1)
        b.grid.resize((141, 36))
        self.assertEqual(len(b.grid.visible), 6)
        b.event(b'back')
        self.assertEqual(self.sent.call_args.args[0]['id'], 'agent4')

    def test_selection_numbers_recheck_order_and_per_project_restore(self):
        b = self.browser(5)
        for pos in (2, 0, 3, 1, 3, 3):
            b.choose(pos)
            b.event(' ')
        self.assertEqual(b.marked, ['hd-2', 'hd-0', 'hd-1', 'hd-3'])
        b.size = None
        with patch('screen.os.get_terminal_size', return_value=(120, 35)), \
             patch('screen.sys.stdout'), patch.object(b, 'sample'):
            b.draw()
        for j, n in enumerate([2, 3, 1, 4]):
            self.assertIn(f'{n} 任务 {j}', SGR.sub('', b.frame[3 + 3*j]))
        b.event('g')
        self.assertEqual([t.item['target'] for t in b.grid.tiles], b.marked)
        b.event(b'\033[1;2Q')
        expected = ['hd-2', 'hd-3', 'hd-1', 'hd-0']
        self.assertEqual(b.marked, expected)
        self.assertEqual(e.items(), [])  # The saved order isn't a registration.
        self.assertEqual(GridOrder().marked, expected)
        with patch.object(e, 'WORKSPACE', '/other-project'):
            self.assertEqual(GridOrder().marked, [])
        self.items['agent0']['title'] = 'new name'
        self.items['agent1'] = dict(self.items['agent1'], target='new-terminal')
        self.items['agent2']['state'] = 'ended'
        restored = Browser()
        self.addCleanup(restored.close_grid)
        restored.index()
        restored.size = b.size
        restored.event('g')
        self.assertEqual([t.item['target'] for t in restored.grid.tiles], ['hd-3', 'hd-0'])

    def test_keyboard_swap_keeps_focus_and_passes_ctrl_g(self):
        b = self.browser(6, (150, 39))
        events = Input(lambda: bool(b.grid), lambda: bool(b.grid))
        b.event('g')
        original = b.grid.active
        pane = original.pane
        for chunk in (b'\x07\033[1;', b'2Rafter\033[15;2~\x07\033[17;2~last',
                      b'\033[200~\033[1;2P\033[201~'):
            for key in events.feed(chunk):
                b.event(key)
        self.assertIs(b.grid.active, original)
        self.assertIs(b.grid.visible[5], original)
        self.assertIs(original.pane, pane)
        pane.client.stdin.write.assert_not_called()
        self.assertEqual([c.args[1] for c in self.sent.call_args_list],
                         [b'\x07', b'after', b'\x07', b'last', b'\033[1;2P'])
        self.assertTrue(all(c.args[0]['id'] == 'agent0' for c in self.sent.call_args_list))
        b.event(b'\033OP')
        self.assertEqual(b.grid.active.item['id'], 'agent2')
        b.event(b'\035')
        self.assertEqual(b.grid.active.item['id'], 'agent1')

    def test_page_swap_remembered_without_pinning_all_sessions(self):
        b = self.browser(6, (80, 24))
        b.choose(4)
        b.event('g')
        b.event(b'\033[1;2Q')
        self.assertEqual(b.grid.page, 2)
        self.assertEqual([t.item['id'] for t in b.grid.visible], ['agent5', 'agent4'])
        self.assertEqual(GridOrder().automatic, ['hd-0','hd-1','hd-2','hd-3','hd-5','hd-4'])
        b.event('list')
        self.assertFalse(b.marked)
        self.items = {'agent6': item(6), **self.items}
        b.index()
        b.event('g')
        self.assertEqual([t.item['id'] for t in b.grid.tiles][-3:], ['agent5', 'agent4', 'agent6'])
        b.event(b'\033[17;2~')  # No sixth slot on page two.
        self.assertEqual(b.grid.active.item['id'], 'agent4')
        self.sent.assert_not_called()

    def test_title_drag_resize_cancel_and_body_is_not_a_drag_handle(self):
        b = self.browser(3, (120, 35))
        b.event('g')
        first, second, third = b.grid.visible
        for t in b.grid.visible:
            t.next_frame = float('inf')
            t.pane.mouse = True
        with patch('viewport.subprocess.run') as copy:
            b.event((0, 65, 1, b'M'))
            b.event((32, 4, 8, b'M'))
            frame, _ = b.grid.draw()
            self.assertIn('Move F2 ↔ F1', frame[-1])
            b.event((0, 4, 8, b'm'))
            self.assertEqual(b.grid.visible, [second, first, third])
            self.assertIs(b.grid.active, first)
            first.pane.client.stdin.write.assert_called_once_with(b'refresh-client -C 58x15\n')
            second.pane.client.stdin.write.assert_called_once_with(b'refresh-client -C 58x32\n')
            b.event((0, 4, 1, b'M'))
            b.event((32, 75, 28, b'M'))
            b.event(b'\033')
            b.event((0, 75, 28, b'm'))
            self.assertEqual(b.grid.visible, [second, first, third])
            b.event((0, 4, 1, b'M'))
            b.event((0, 4, 1, b'm'))
            self.assertIs(b.grid.active, second)
            copy.assert_not_called()
            self.sent.assert_not_called()
        b.event((0, 5, 1, b'M'))
        b.grid.resize((80, 24))
        b.event((0, 60, 3, b'm'))
        self.assertEqual(b.grid.visible, [second, first, third])

    def test_bad_order_file_and_failed_save_leave_grid_usable(self):
        b = self.browser(3)
        path = b.order.path
        path.parent.mkdir(parents=True)
        path.write_text('{"all": ["hd-0", "hd-0", "missing"], "marked": [1]}')
        saved = GridOrder()
        self.assertEqual([i['id'] for i in saved.arrange(b.entries)], list(self.items))
        path.write_text('{broken')
        self.assertFalse(GridOrder().marked)
        with patch.object(Path, 'write_text', side_effect=OSError('disk full')):
            b.event(' ')
            b.event('g')
        self.assertTrue(b.order.dirty)
        b.event(b'still here')
        self.assertEqual(self.sent.call_args.args[0]['id'], 'agent0')
        b.event('list')
        b.event('g')
        self.assertEqual(GridOrder().marked, ['hd-0'])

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
            self.assertEqual(copy.call_args.kwargs['input'].decode(), '中文')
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

    def test_fast_click_typing_and_native_scroll_target(self):
        b = self.browser(2, (100, 17))
        b.event('g')
        first, second = b.grid.visible
        first.pane.mouse = second.pane.mouse = True
        with patch.object(e, 'tm', return_value='0'):
            b.event((0, 55, 2, b'M'))
            b.event(b'typing before mouse up')
            b.event((0, 55, 2, b'm'))
        self.assertIs(b.grid.active, second)
        self.sent.assert_called_once_with(second.pane.item, b'typing before mouse up', raw=True)
        b.event((64, 5, 3, b'M'))
        self.assertEqual(self.sent.call_args.args, (first.pane.item, b'\033[<64;4;2M'))
        self.assertIs(b.grid.active, second)

    def test_exit_detection_never_combines_drafts(self):
        b = self.browser(2)
        b.event('g')
        with patch.object(e, 'save'), patch.object(e, 'getpane', return_value=dict(dead=False)):
            for key in (b'/ex', b'\035', b'it', b'\r'):
                b.event(key)
            self.assertFalse(b.exiting)
            for key in (b'\035', b'it', b'\r'):
                b.event(key)
            self.assertEqual(list(b.exiting), ['hd-0'])

    def test_grid_follows_its_own_native_switch_only(self):
        b = self.browser(2)
        b.event('g')
        def refresh(i,p,**kwargs):
            i['conversation']='new'
            return i
        with patch.object(e,'getpane',return_value={}),patch.object(e,'save'), \
             patch.object(e,'refresh_session',side_effect=refresh):
            self.items['agent0']=self.items['agent0'].copy()
            b.event(b'\r')
        b.index()
        b.event(b'after')
        self.assertEqual(self.sent.call_args.args[1], b'after')
        self.items['agent0'] = dict(self.items['agent0'], conversation='external')
        b.event(b'blocked')
        self.assertEqual(self.sent.call_count, 2)

    def test_frame_color_and_width(self):
        b = self.browser(6, (115, 19))
        b.event('g')
        for tile in b.grid.visible:
            tile.item['title'] = '超长标题 👩‍💻' * 15 + '\033[2J'
            tile.next_frame = float('inf')
        b.grid.tiles[1].item['state'] = 'attention'
        b.grid.tiles[2].item['state'] = 'error'
        frame, _ = b.grid.draw()
        self.assertIn('waiting', frame[0])
        self.assertIn('error', frame[0])
        b.grid.tiles[1].item['state_source'] = 'question'
        frame, _ = b.grid.draw()
        self.assertIn('question', frame[0])
        self.assertEqual(text_width(SGR.sub('', frame[0])), 115)
        self.assertNotIn('\033[2J', ''.join(frame))
        self.assertEqual(sum('INPUT' in row for row in frame), 1)

    def test_sidebar_mouse_shortcuts_and_batched_refresh(self):
        b = self.browser(3)
        b.size = None
        with patch('screen.os.get_terminal_size', return_value=(142, 36)), \
             patch('screen.sys.stdout'), patch.object(b, 'sample'):
            b.draw()
            b.event((0, 12, 36, b'M'))
            b.event('down')
            b.draw()
            b.event((0, 16, 36, b'M'))
            self.assertEqual(b.marked, ['hd-0', 'hd-1'])
            b.event((0, 3, 36, b'M'))
        a, c = b.grid.visible
        frame = (0, 0, 1, 0, 0, 'hello\n')
        with patch('grid.read_frames', return_value={a.pane: frame, c.pane: frame}) as capture:
            b.grid.sample()
            capture.assert_called_once_with([a.pane, c.pane])
            b.grid.sample()
            self.assertEqual(capture.call_count, 1)
        a.next_frame = c.next_frame = 0
        with patch('grid.read_frames', side_effect=[e.Problem('gone'), e.Problem('gone'), {c.pane: frame}]):
            b.grid.sample()
        self.assertIsNone(a.pane)
        self.assertIsNotNone(c.pane)
        b.event(b'only here')
        self.assertEqual(self.sent.call_args.args[0]['id'], 'agent1')

    def test_status_capture_is_limited_to_visible_targets(self):
        items = [item(0), item(1)]
        live = {i['target']: dict(dead=False, activity=0, code=None) for i in items}
        with patch.object(e, 'items', return_value=items), patch.object(e, 'panes', return_value=live), \
             patch.object(e, 'capture', side_effect=AssertionError) as capture, \
             patch.object(e, 'classify', return_value=('busy','native')) as classify:
            entries = e.listing(True, targets=True, detail_targets={'hd-1'})
        capture.assert_not_called()
        classify.assert_called_once_with(items[1],live['hd-1'])
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[1]['state'], 'busy')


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
        self.assertEqual(self.run_ui('display-message', '-p', '-t', 'ui',
                                     '#{cursor_x} #{cursor_y} #{cursor_flag}').strip(), '12 20 1')
        self.run_ui('resize-window', '-t', 'ui', '-x', '92', '-y', '25')
        self.wait('1/2', '四z', absent='READY4')
        self.key('C-]', 'x')
        self.wait('2/2', '五x', '六')
        self.key('C-\\')
        self.wait('Sessions', 'g grid', absent='INPUT')
        self.assertTrue(all(e.getpane(i)['attached'] == 0 for i in self.items))
        self.key('Home', 'Space', 'Down', 'Space', 'g')
        self.wait('F1', 'F2', 'READY0', 'READY1', absent='F3')
        self.key('C-\\', 'Down', 'Space', 'g')
        self.wait('F3', 'READY2', absent='F4')
        self.key('C-\\', 'Down', 'Space', 'g')
        self.wait('F4', 'READY3', absent='F5')
        self.key('C-d')
        self.wait('Ended')
        self.key('-l', 'DO_NOT_SEND')
        self.key('F1', 'q')
        self.wait('一q')
        self.assertTrue(all(b'DO_NOT_SEND' not in self.log(j) for j in range(6)))
        self.key('C-\\')
        self.wait('Sessions', absent='任务 3')

    def test_scrollback_mouse_and_continuous_updates(self):
        self.key('Space', 'Down', 'Space', 'g')
        self.wait('READY0', 'READY1', 'INPUT')
        data = ''.join(f'row-{i:03}\r' for i in range(90))
        e.tm('send-keys', '-t', self.items[0]['target'], '-l', data)
        self.wait('row-089')
        self.key('-l', '\033[<64;12;5M')
        frozen = self.wait('↑ History', absent='row-089')
        e.tm('send-keys', '-t', self.items[0]['target'], '-l', 'FRESH')
        self.key('-l', 'OTHER')
        updated = self.wait('OTHER', absent='FRESH')
        self.assertEqual([r[:75] for r in frozen.splitlines()[:38]],
                         [r[:75] for r in updated.splitlines()[:38]])
        self.key('-l', '\033[<65;12;5M\033[<0;14;7M\033[<0;14;7m-FOCUSED')
        self.wait('FRESH-FOCUSED', absent='History')
        self.assertTrue(self.log(0).endswith(b'FRESH-FOCUSED'))
        self.assertEqual(self.log(1), b'OTHER')

    def test_rapid_cycles_and_batch_capture_failure(self):
        self.key('g')
        self.wait('READY5')
        # Burst of 72 switches. Each native editor retains its own draft.
        self.key('-l', ''.join(f'{n:02}\035' for n in range(72)))
        self.wait('051117232935414753596571')
        for j in range(6):
            self.assertEqual(self.log(j), ''.join(f'{n:02}' for n in range(j, 72, 6)).encode())
        e.tm('kill-session', '-t', self.items[0]['target'])
        self.key('-l', 'NOT-FOR-OTHERS\035-IN-SECOND')
        self.wait('IN-SECOND')
        self.assertTrue(self.log(1).endswith(b'-IN-SECOND'))
        self.assertTrue(all(b'NOT-FOR-OTHERS' not in self.log(j) for j in range(1, 6)))

    def test_bidirectional_focus_keeps_escape_native(self):
        self.key('g')
        self.wait('Ctrl+[ Prev', 'Ctrl+] Next', 'READY5')
        self.key('-l', '\033[91;5uL\033[27;5;91~M\035N\033[93;5uR')
        self.wait('READY5> LN', 'READY4> M', 'READY0> R')
        self.key('Escape')
        end = time.monotonic() + 2
        while time.monotonic() < end and not self.log(0).endswith(b'\033'):
            time.sleep(.02)
        self.assertEqual([self.log(j) for j in range(6)], [b'R\033', b'', b'', b'', b'M', b'LN'])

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
