"""Render the exact input grid or fit a preview without resizing the PTY."""
from collections import Counter
from itertools import groupby
import heapq
import re
import unicodedata

RESET = '\033[0m'
# capture-pane -e emits OSC 8 hyperlinks as well as SGR changes.
LINK = re.compile(r'\x1b\]8;[^\x1b\x07]*(?:\x1b\\|\x07)')
SGR = re.compile(r'\x1b\[([0-9;:]*)m')
CONTROL = re.compile(r'[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]')
RULES = set(' ━─═╌│┌┐└┘╭╮╰╯┃▀╹')
DEFAULT = ('', '')
HIGHLIGHT = ('30;48;5;115', '48;5;115')


class WrappedLine(str):
    """This row continues on the next one. Exclude any painted margin at the wrap."""
    def __new__(cls, cells, columns, base):
        line = super().__new__(cls, _render(cells, columns, base))
        line.content_width = sum(n for _, n, _ in cells)
        return line


def width(c):
    if ord(c) < 128:
        return 1
    if unicodedata.combining(c) or c in '\u200d\ufe0e\ufe0f\u20e3':
        return 0
    return 2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1


def _append_text(cells, text, style):
    """Keep a composed tmux glyph in one cell entry, including across SGR changes."""
    for ch in text:
        if ch.isascii():
            cells.append((ch, 1, style))
            continue
        w = width(ch)
        if cells:
            prev, n, old = cells[-1]
            # Flags pair two regional indicators. Joining only a single
            # indicator also keeps adjacent flags separate.
            flag = ('🇦' <= ch <= '🇿' and len(prev) == 1 and '🇦' <= prev <= '🇿')
            if flag or prev.endswith('\u200d') or '🏻' <= ch <= '🏿' or ch == '\ufe0f':
                cells[-1] = (prev + ch, 2, old)
                continue
            if w == 0:
                cells[-1] = (prev + ch, n, old)
                continue
        cells.append((ch, w, style))


def glyphs(text):
    """Plain text and terminal captures share the same cell boundaries."""
    cells = []
    _append_text(cells, text, DEFAULT)
    return [(glyph, n) for glyph, n, _ in cells]


def _update(attrs, sequence):
    """tmux emits attribute changes across line boundaries, including RGB tuples."""
    params = sequence.split(';')
    index = 0
    while index < len(params):
        code = params[index]
        index += 1
        tag = code.partition(':')[0] or '0'
        if tag == '0':
            attrs.clear()
        elif tag in ('38', '48', '58'):
            if ':' not in code and index < len(params):
                n = 4 if params[index] == '2' else 2
                code = ';'.join([code] + params[index:index + n])
                index += n
            attrs[tag] = code
        elif tag in ('39', '49', '59'):
            attrs.pop(str(int(tag) - 1), None)
        elif 30 <= int(tag) <= 37 or 90 <= int(tag) <= 97:
            attrs['38'] = code
        elif 40 <= int(tag) <= 47 or 100 <= int(tag) <= 107:
            attrs['48'] = code
        elif tag in ('22', '23', '24', '25', '27', '28', '29', '55'):
            for attr in {'22': ('1', '2'), '55': ('53',)}.get(tag, (str(int(tag) - 20),)):
                attrs.pop(attr, None)
        else:
            attrs[tag] = code
    return (';'.join(attrs.values()), attrs.get('48', ''))


def reverse_cursor(raw):
    """Locate a single reverse-video glyph. Larger highlights are ambiguous."""
    previous, inverted, cursor = '', False, None
    for y, row in enumerate(_grid(raw)):
        x = 0
        for _, n, (style, _) in row:
            if style != previous:
                attrs = {}
                _update(attrs, style)
                previous, inverted = style, '7' in attrs
            if inverted and n:
                if cursor is not None:
                    return None
                cursor = (x, y)
            x += n
    return cursor


def _grid(raw, *, kind=None):
    # Each entry is (glyph, cell width, (SGR, background)). Escape codes other
    # than SGR never reach the viewer. Retain painted spaces, including blank rows.
    rows, attrs, style = [], {}, DEFAULT
    for line in LINK.sub('', raw).removesuffix('\n').split('\n'):
        cells = []
        for idx, part in enumerate(SGR.split(line)):
            if idx % 2:
                style = _update(attrs, part)
                continue
            _append_text(cells, CONTROL.sub('', part), style)
        # Older Codex processes cached a black-on-black palette. Use the
        # terminal's bold/dim pair only for that exact unpainted status.
        if (kind == 'codex' and 'Working' in line and SGR.sub('', line).startswith('• Working (')
                and cells[0][2] == ('1;38;2;0;0;0', '')
                and all(c[2] == ('38;2;0;0;0', '') for c in cells[2:9])):
            cells[0] = ('•', 1, ('1', ''))
            cells[2:9] = [(ch, n, ('2', '')) for ch, n, _ in cells[2:9]]
        rows.append(cells)
    return rows


def _fit_row(row, source, columns, base):
    # Treat the outer screen colour as a margin, but not the background of
    # a prompt box. Trim both sides by the same amount for centred layouts.
    def margin(cell):
        return cell[0] == ' ' and cell[2][1] == base

    left = next((j for j, c in enumerate(row) if not margin(c)), len(row))
    if left == len(row):
        return [[]]
    end = next(j + 1 for j in range(len(row) - 1, -1, -1) if not margin(row[j]))
    body = row[left:end]
    size = sum(c[1] for c in body)
    right = source - left - size
    delta = source - columns
    # Small indents are content. Large margins belong to screen layouts.
    if left >= 8 and left > source // 2 and right < 5:
        left = max(0, columns - size - right)
    elif left >= max(8, source // 6) and right >= 5:
        left = max(0, left - delta // 2)
    left = min(left, max(0, columns - size))
    # A coloured input field often has padding up to its right edge. This
    # padding must stay painted but never wrap to a second line by itself.
    while size > columns and body and body[-1][0] == ' ':
        size -= body.pop()[1]
    if size > columns and all(c[0] in RULES for c in body):
        return [body[:columns]]
    # Narrow wide gaps between left and right status text before wrapping.
    if size > columns:
        gaps = []
        start = 0
        for blank, cells in groupby(body, margin):
            n = sum(1 for _ in cells)
            if blank and n >= 6:
                gaps.append((start, n))
            start += n
        for start, n in reversed(gaps):
            trim = min(n - 2, size - columns)
            del body[start:start + trim]
            size -= trim
            if size <= columns:
                break
    if size <= columns:
        padding = [(' ', 1, (base, base))] * left
        return [padding + body]
    # A real long line can wrap. Do not split a wide character between rows.
    result, current, used = [], [], 0
    for cell in body:
        if used + cell[1] > columns and current:
            result.append(current)
            current, used = [], 0
        current.append(cell)
        used += cell[1]
    return result + [current]


def _fit_height(rows, height):
    """Reclaim whitespace first. The caller can scroll any remaining overflow."""
    if not height or len(rows) == height:
        return rows
    gaps = []
    for blank, cells in groupby(rows, lambda row: not row):
        n = sum(1 for _ in cells)
        if blank:
            gaps.append(n)
    extra = len(rows) - height
    if not gaps or extra > sum(gaps):
        # Dense output needs scrolling. Keep original paragraph spacing.
        return rows
    if extra < 0:
        # When a viewport grows, stretch the whitespace between anchored
        # elements, not the line spacing of ordinary output.
        largest = max(gaps)
        if largest < 4:
            return rows
        elastic = [j for j, n in enumerate(gaps) if n >= max(4, largest - 3)]
        for j in range(-extra):
            gaps[elastic[j % len(elastic)]] += 1
    # Remove from the largest gaps first, balancing top and bottom margins.
    spare = [(-n, j) for j, n in enumerate(gaps)]
    heapq.heapify(spare)
    for _ in range(extra):
        n, j = heapq.heappop(spare)
        gaps[j] -= 1
        heapq.heappush(spare, (n + 1, j))
    result = []
    keep = iter(gaps)
    for blank, cells in groupby(rows, lambda row: not row):
        if blank:
            result.extend([''] * next(keep))
        else:
            result.extend(cells)
    return result


def _render(cells, columns, base):
    parts, active, used = [], '', 0
    for text, n, (style, _) in cells:
        if used + n > columns:
            break  # Another viewer may have resized this PTY beyond our right edge.
        if style != active:
            parts.append('\033[0;' + style + 'm' if style else RESET)
            active = style
        parts.append(text)
        used += n
    if base and used < columns:
        parts.extend(('\033[0;' + base + 'm', ' ' * (columns - used)))
    return ''.join(parts) + RESET if parts else ''


def select_lines(lines, columns, start, end):
    """Highlight and copy the same inclusive (row, column) range of the visible grid."""
    (top, left), (bottom, right) = sorted((start, end))
    marked, parts = lines.copy(), []
    for y in range(top, min(bottom + 1, len(lines))):
        lo = left if y == top else 0
        hi = right if y == bottom else columns - 1
        if isinstance(lines[y], WrappedLine):
            hi = min(hi, lines[y].content_width - 1)
        row, = _grid(lines[y])
        selected = []
        x = 0
        for j, (glyph, n, _) in enumerate(row):
            if x > hi or x + n > columns:
                break
            # Either half of a wide glyph selects the entire character.
            if x + n > lo:
                selected.append(glyph)
                row[j] = (glyph, n, HIGHLIGHT)
            x += n
        marked[y] = _render(row, columns, '')
        if parts and isinstance(lines[y - 1], WrappedLine):
            parts[-1] += ''.join(selected)
        else:
            parts.append(''.join(selected))
    return marked, '\n'.join(s.rstrip(' ') for s in parts).strip('\n')


def live_lines(raw, columns, height, left=0, top=0, *, kind=None):
    """Keep the cursor and text aligned, even if another client has a larger grid."""
    lines = []
    for row in _grid(raw, kind=kind)[top:top + height]:
        if left:
            x = 0
            for index, (_, n, _) in enumerate(row):
                x += n
                if x >= left:
                    row = [(' ', 1, DEFAULT)] * (x - left) + row[index + 1:]
                    break
            else:
                row = []
        lines.append(_render(row, columns, ''))
    return lines


def view_lines(raw, columns, height=None, *, kind=None):
    columns = max(1, columns)
    grid = _grid(raw, kind=kind)
    source = max(sum(c[1] for c in row) for row in grid)
    # A full-screen application can paint its own canvas. Infer it from the
    # edges, not the most recent style that happened to appear on a line.
    edges = Counter(row[0][2][1] if row and row[0][0] == ' ' else '' for row in grid)
    base, count = edges.most_common(1)[0]
    if count <= len(grid) // 2:
        base = ''
    rows = []
    for row in grid:
        fitted = _fit_row(row, source, columns, base)
        rows.extend(WrappedLine(cells, columns, base) for cells in fitted[:-1])
        rows.append(_render(fitted[-1], columns, base) if fitted[-1] else '')
    rows = _fit_height(rows, height)
    if base:
        blank = _render([], columns, base)
        rows = [line or blank for line in rows]
        if height and len(rows) < height:
            rows.extend([blank] * (height - len(rows)))
    return rows
