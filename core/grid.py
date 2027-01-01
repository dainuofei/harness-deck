"""Interactive, user-ordered tiles over existing Harness Deck sessions."""
import json
import subprocess
import time
from typing import NamedTuple

import engine as e
from pane import Pane, read_frames
from preview import RESET
from viewport import ACCENT, NAMES, PALETTE, STATES, Viewport, clip, paint, text_width

MIN_WIDTH, MIN_HEIGHT = 38, 8  # including borders, plus one shared footer row
PANE_ERRORS = (e.Problem, OSError, ValueError, subprocess.SubprocessError)
# Ghostty disambiguates Ctrl+[ from Escape. A bare ESC belongs to the agent.
FOCUS_STEP = {b'\033[91;5u': -1, b'\033[27;5;91~': -1,
              b'\035': 1, b'\033[93;5u': 1, b'\033[27;5;93~': 1}
F_KEYS = {b'\033O' + bytes([80 + j]): j for j in range(4)}
F_KEYS.update({f'\033[{n}~'.encode(): j for j, n in enumerate((11, 12, 13, 14, 15, 17))})
F_KEYS.update({f'\033[{57364 + j}u'.encode(): j for j in range(6)})
SWAP_KEYS = {f'\033[1;2{letter}'.encode(): j for j, letter in enumerate('PQRS')}
SWAP_KEYS.update({f'\033[{n};2~'.encode(): j for j, n in enumerate((11, 12, 13, 14, 15, 17))})
SWAP_KEYS.update({f'\033[{57364 + j};2u'.encode(): j for j in range(6)})


class GridOrder:
    """Per-workspace terminal identities, never display names or reusable IDs."""
    def __init__(self):
        # The engine treats every *.json file here as a session registration.
        self.path = e.workspace_dir() / 'grid-order'
        self.marked = []
        self.automatic = []
        self.dirty = False
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            for key, targets in (('marked', self.marked), ('all', self.automatic)):
                saved = data.get(key)
                if isinstance(saved, list) and all(isinstance(t, str) for t in saved):
                    targets.extend(dict.fromkeys(saved))

    def prune(self, entries):
        live = {i['target'] for i in entries if i['state'] != 'ended'}
        for targets in (self.marked, self.automatic):
            targets[:] = [t for t in targets if t in live]

    def toggle(self, target):
        if target in self.marked:
            self.marked.remove(target)
        else:
            self.marked.append(target)
        self.dirty = True

    def arrange(self, entries):
        live = {i['target']: i for i in entries if i['state'] != 'ended'}
        ordered = [live.pop(t) for t in self.marked or self.automatic if t in live]
        if not self.marked:
            ordered.extend(live.values())
        return ordered

    def save(self):
        # Only explicit edits write. Closing another, older view must not
        # overwrite an arrangement just made in a different terminal.
        self.dirty = True
        try:
            with e.locked():
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                tmp = self.path.with_suffix('.tmp-order')
                tmp.write_text(json.dumps({'marked': self.marked, 'all': self.automatic}),
                               encoding='utf-8')
                tmp.replace(self.path)
        except OSError:
            return
        self.dirty = False


class Box(NamedTuple):
    x: int
    y: int
    width: int
    height: int

    def contains(self, x, y):
        return self.x <= x < self.x + self.width and self.y <= y < self.y + self.height


def capacity(cols, rows):
    return min(3, cols // MIN_WIDTH) * min(2, max(0, rows - 1) // MIN_HEIGHT)


def layout(cols, rows, count):
    """Divide the available cells exactly, distributing any remainder."""
    height = rows - 1
    across = min(cols // MIN_WIDTH, 3)
    if count == 3 and across >= 2 and height >= 2 * MIN_HEIGHT:
        x, y = cols // 2, height // 2
        return [Box(0, 0, x, height), Box(x, 0, cols-x, y), Box(x, y, cols-x, height-y)]
    # Two equal columns for four sessions, three over two for five.
    first = count if count <= across else (count + 1) // 2
    bands = [first] if first == count else [first, count - first]
    boxes = []
    for row, n in enumerate(bands):
        y = row * height // len(bands)
        bottom = (row + 1) * height // len(bands)
        for j in range(n):
            x = j * cols // n
            boxes.append(Box(x, y, (j+1) * cols // n - x, bottom-y))
    return boxes


class Tile(Viewport):
    def __init__(self, item):
        super().__init__()
        self.item = item
        self.pane = self.box = None
        self.previous = None
        self.last_frame = self.next_frame = 0
        self.notice = self.stopped = ''

    def displayed_item(self):
        item = e.load(self.item['id'])
        e.check_destination(item, e.destination(self.item))
        return item

    def detach(self):
        if self.pane:
            self.pane.close()
            self.pane = None
            self.previous = None

    def stop(self, reason):
        self.detach()
        self.stopped = reason
        self.follow()

    def place(self, box):
        resized = not self.box or self.box.width != box.width or self.box.height != box.height
        self.box = box
        if not resized and self.pane:
            return  # A move between equal cells preserves scrollback and the PTY.
        self.body_width, self.body_height = box.width - 2, box.height - 2
        if resized:
            self.follow()
            self.lines = []
            self.previous = None
        if self.stopped:
            return
        try:
            if not self.pane:
                self.pane = Pane(self.displayed_item(), self.body_width, self.body_height)
            elif resized:
                self.pane.resize(self.body_width, self.body_height)
            self.next_frame = 0
        except PANE_ERRORS:
            self.stop('Unavailable')

    def write(self, data, **options):
        if not self.pane:
            return False
        try:
            self.pane.write(data, guard=True, **options)
            if e.destination(self.pane.item) != e.destination(self.item):
                self.item = dict(self.item, conversation=self.pane.item['conversation'])
                self.follow()
            return True
        except PANE_ERRORS:
            self.stop('Check session')
            return False

    def native_mouse(self, button, row, col):
        cx, cy = col + self.pane.left, row + self.pane.top
        seq = f'\033[<{button};{cx+1};{cy+1}'.encode()
        if button == 0:
            self.write(seq + b'M' + seq + b'm', click=(cx, cy))
        else:
            self.write(seq + b'M')

    def sample(self, frame, now):
        if frame is None:
            self.stop('Ended')
            return
        if frame != self.previous:
            self.lines = self.pane.snapshot(self.body_width, self.body_height, frame)
            self.previous = frame
        self.last_frame = now
        self.next_frame = now + (.08 if e.WINDOWS else 1.2)  # ConPTY polls, tmux also signals changes.

    def changed(self, focused):
        try:
            if self.pane.changed():
                # Coalesce bursts independently. An idle tile need not be polled
                # just because its neighbour is streaming.
                due = max(time.monotonic() + .008, self.last_frame + (.024 if focused else .065))
                self.next_frame = min(self.next_frame, due)
                return
        except OSError:
            pass
        self.stop('Disconnected')

    def draw(self, frame, number, focused, drop=False):
        x, y, w, h = self.box
        item = self.item
        kind = item['kind']
        status, color = STATES[item['state']]
        if self.stopped:
            status, color = self.stopped, 203
        elif self.notice:
            status, color = self.notice, 215
        elif time.monotonic() < self.copied_until:
            status, color = 'Copied', ACCENT
        elif self.scroll:
            status, color = '↑ History', 222
        border = 222 if drop else ACCENT if focused else color if color in (203, 215) else 240
        tl, line, tr, side, bl, br = '╔═╗║╚╝' if focused else '╭─╮│╰╯'
        label = f' F{number} '
        badge = (' INPUT · ' if focused else ' ') + status + ' '
        room = w - 2 - len(label) - text_width(badge)
        title = item['title']
        # Keep the task name visible in the narrowest tile. The footer
        # always has the selected ID on a normal multi-column terminal.
        if room >= len(NAMES[kind]) + 5 + min(10, text_width(title)):
            title = NAMES[kind] + ' · ' + title
        if item['title'] != item['id'] and text_width(title) + len(item['id']) + 5 <= room:
            title += ' · ' + item['id']
        title = clip(title, room - 2) + ' '
        frame[y] += (paint(tl, border) + paint(label, ACCENT if focused else PALETTE[kind], True)
                     + paint(title, 255 if focused else 250, focused)
                     + paint(line * (room - text_width(title)), border)
                     + paint(badge, color if not focused or color in (203, 215) else ACCENT, focused)
                     + paint(tr, border))
        edge = paint(side, border)
        lines = self.visible_lines()
        for j in range(h - 2):
            body = lines[j] if j < len(lines) else ''
            frame[y+1+j] += edge + body + RESET + f'\033[{x+w}G' + edge
        frame[y+h-1] += paint(bl + line * (w-2) + br, border)


class Grid:
    """Only explicit focus commands may change the keyboard destination."""
    def __init__(self, items, selected, size, order):
        self.order = order
        self.tiles = [Tile(i) for i in items]
        self.active = next((t for t in self.tiles if t.item['id'] == selected), self.tiles[0])
        self.visible = []
        self.dragging = None
        self.moving = self.drop = None
        self.paused = ''
        self.resize(size)

    def close(self):
        for tile in self.visible:
            tile.detach()

    def sync(self, entries):
        by_id = {i['id']: i for i in entries}
        for tile in self.tiles:
            if tile.stopped:
                continue
            item = by_id.get(tile.item['id'])
            if not item or item['state'] == 'ended':
                tile.stop('Ended')
            elif e.destination(item) != e.destination(tile.item):
                tile.stop('Replaced')
            else:
                tile.item = item
        if (self.dragging and self.dragging.stopped) or (self.moving and self.moving.stopped):
            self.cancel_drag()

    def resize(self, size):
        self.cancel_drag()
        self.size = size
        step = capacity(*size)
        start = self.tiles.index(self.active) // step * step if step else 0
        page = self.tiles[start:start+step]
        for tile in self.visible:
            if tile not in page:
                tile.detach()
        self.visible = page
        if page:
            self.page = start // step + 1
            self.pages = (len(self.tiles) + step - 1) // step
            for tile, box in zip(page, layout(*size, len(page))):
                tile.place(box)

    def focus(self, tile):
        self.paused = ''
        self.active = tile
        if tile not in self.visible:
            self.resize(self.size)
        if tile.pane:
            tile.pane.first_input = True

    def swap(self, source, target):
        if source is target or not source.pane or not target.pane:
            return
        # Keep the active terminal and its input state attached to the same
        # object. Only positions change, including for a page after page one.
        for tiles in (self.visible, self.tiles):
            a, b = tiles.index(source), tiles.index(target)
            tiles[a], tiles[b] = target, source
        left, right = source.box, target.box
        source.place(right)
        target.place(left)
        targets = self.order.marked if self.order.marked else self.order.automatic
        targets[:] = [t.item['target'] for t in self.tiles if not t.stopped]
        self.order.save()

    def readers(self):
        return [t for t in self.visible if t.pane]

    def sample(self):
        now = time.monotonic()
        due = [t for t in self.readers() if t.next_frame <= now]
        if not due:
            return
        try:
            frames = read_frames([t.pane for t in due])
        except PANE_ERRORS:
            # A session may be removed between select() and capture. Isolate it.
            frames = {}
            for tile in due:
                try:
                    frames.update(read_frames([tile.pane]))
                except PANE_ERRORS:
                    pass
        for tile in due:
            tile.sample(frames.get(tile.pane), now)

    def draw(self):
        cols, rows = self.size
        frame = [''] * rows
        if not self.visible:
            if frame:
                frame[0] = paint(clip(r'Resize to 38 x 9  Ctrl+\ List', cols), 215)
            return frame, None
        self.sample()
        cursor = None
        for number, tile in enumerate(self.visible, 1):
            focused = tile is self.active and tile.pane is not None and not self.paused
            tile.draw(frame, number, focused, tile is self.drop)
            if focused and tile.frozen is None and tile.pane.cursor is not None:
                x, y = tile.pane.cursor
                cursor = tile.box.x + 1 + x, tile.box.y + 1 + y
        count = len(self.visible)
        keys = f'F1–F{count}' if count > 1 else 'F1'
        page = f'  {self.page}/{self.pages}' if self.pages > 1 else ''
        if self.moving:
            label = f'Move F{self.visible.index(self.moving)+1}'
            if self.drop:
                label += f' ↔ F{self.visible.index(self.drop)+1}'
            frame[-1] = paint(clip(label + '   Release to swap   Esc cancel', cols), 222, True)
        elif self.paused or not self.active.pane:
            hint = (self.paused or self.active.stopped) + r'  Ctrl+[  Ctrl+]  Ctrl+\ List'
            frame[-1] = paint(clip(hint, cols), 215, True)
        elif self.order.dirty:
            frame[-1] = paint(clip(r'Order not saved  Ctrl+\ List', cols), 215)
        else:
            tail = r'  Ctrl+[ Prev  Ctrl+] Next  Ctrl+\ List' + page
            if len(keys + tail) + 1 > cols:
                tail = r'  Ctrl+[  Ctrl+]  Ctrl+\ List' + page
            hint = keys + tail
            for extra in (' Focus  Shift+F# Swap', '  ⇧F# Swap', ' Focus'):
                if text_width(hint + extra) + 1 <= cols:
                    hint = keys + extra + tail
                    break
            frame[-1] = paint(clip(' ' + hint, cols), 248)
            room = cols - text_width(hint) - 5
            if room >= 6:
                item = self.active.item
                name = item['id']
                if len(name) + len(NAMES[item['kind']]) + 3 <= room:
                    name = NAMES[item['kind']] + ' · ' + name
                name = clip(name, room)
                frame[-1] += ' ' * (room + 3 - text_width(name)) + paint(name, ACCENT, True)
        return frame, cursor

    def handle(self, key, *, paste=False):
        if not self.visible:
            return
        if isinstance(key, tuple):
            self.mouse(*key)
            return
        if self.dragging or self.moving:
            pending = self.dragging or self.moving
            click = (self.moving and not self.drop) or (pending.drag and pending.drag[1] is None)
            self.cancel_drag()
            if not paste and key == b'\033':
                return
            if click and (paste or (key not in FOCUS_STEP and key not in F_KEYS and key not in SWAP_KEYS)):
                # Text can arrive between mouse-down and mouse-up.
                self.focus(pending)
        if not paste and key in FOCUS_STEP:
            start = self.tiles.index(self.active)
            step = FOCUS_STEP[key]
            for offset in range(1, len(self.tiles)+1):
                tile = self.tiles[(start + step * offset) % len(self.tiles)]
                if not tile.stopped:
                    self.focus(tile)
                    break
        elif not paste and key in SWAP_KEYS:
            index = SWAP_KEYS[key]
            if not self.paused and index < len(self.visible):
                self.swap(self.active, self.visible[index])
        elif not paste and key in F_KEYS:
            index = F_KEYS[key]
            if index < len(self.visible):
                self.focus(self.visible[index])
            else:
                # Do not send immediately following text to the old selection.
                self.paused = 'No such tile'
        elif not self.paused and self.active.pane:
            tile = self.active
            tile.follow()
            tile.notice = ''
            if tile.write(key, raw=not paste):
                return tile.item['target']

    def cancel_drag(self):
        self.moving = self.drop = None
        tile, self.dragging = self.dragging, None
        if tile:
            tile.drag = None
            if not tile.scroll:
                tile.follow()

    def mouse(self, button, x, y, action):
        x, y = x - 1, y - 1
        if (button == 0 and action == b'M') or (self.dragging and not self.dragging.drag):
            self.cancel_drag()
        hit = next((t for t in self.visible if t.box.contains(x, y)), None)
        if self.moving:
            source = self.moving
            if button == 32:
                self.drop = hit if hit and hit is not source and hit.pane else None
            elif button == 0 and action == b'm':
                self.cancel_drag()
                if hit is source:
                    self.focus(source)
                elif hit:
                    self.swap(source, hit)
            return
        if button == 0 and action == b'M' and hit and y == hit.box.y and hit.pane:
            self.moving = hit
            return
        tile = self.dragging or hit
        if not tile:
            return
        row, col = y - tile.box.y - 1, x - tile.box.x - 1
        point = (max(0, min(row, tile.body_height - 1)), max(0, min(col, tile.body_width - 1)))
        if button in (64, 65) and action == b'M' and tile.pane:
            if tile.pane.mouse and not tile.drag and not tile.scroll and (row, col) == point:
                # Full-screen CLIs often keep their own scrollback.
                tile.native_mouse(button, row, col)
                return
            tile.scroll_by(3 if button == 64 else -3)
            if tile.drag:
                tile.drag = tile.drag[0], tile.point(point)
        elif button == 32 and tile.drag:
            tile.drag = tile.drag[0], tile.point(point)
        elif button == 0 and action == b'M':
            if (row, col) != point or not tile.pane:
                self.focus(tile)
                return
            tile.freeze()
            tile.drag = tile.point(point), None
            self.dragging = tile
        elif button == 0 and action == b'm' and tile.drag:
            start, moved = tile.drag
            end = tile.point(point)
            if moved is not None or start != end or hit is not tile or (row, col) != point:
                tile.copy(start, end)
            elif tile is not self.active or self.paused:
                self.focus(tile)
            elif tile.pane and tile.pane.mouse and not tile.scroll:
                # Consume the first click solely for focus, never for approval.
                tile.native_mouse(0, row, col)
            self.cancel_drag()
