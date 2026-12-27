"""Render the exact input grid or fit a preview without resizing the PTY."""
from collections import Counter
from itertools import groupby
import heapq
import re
import unicodedata

RESET = '\033[0m'
SGR = re.compile(r'\x1b\[([0-9;:]*)m')
CONTROL = re.compile(r'[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]')
RULES = set(' ━─═╌│┌┐└┘╭╮╰╯┃▀╹')
DEFAULT = ('', '')


def width(c):
    if ord(c) < 128:
        return 1
    if unicodedata.combining(c) or c in '\u200d\ufe0e\ufe0f':
        return 0
    return 2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1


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
    attrs, cursor = {}, None
    for y, line in enumerate(raw.split('\n')):
        x = 0
        for index, part in enumerate(SGR.split(line)):
            if index % 2:
                _update(attrs, part)
                continue
            if '7' in attrs:
                for c in part:
                    if width(c):
                        if cursor is not None:
                            return None
                        cursor = (x, y)
            x += sum(map(width, part))
    return cursor


def _grid(raw):
    # Each entry is (glyph, cell width, (SGR, background)). Escape codes other
    # than SGR never reach the viewer. Retain painted spaces, including blank rows.
    rows, attrs, style = [], {}, DEFAULT
    for line in raw.removesuffix('\n').split('\n'):
        cells = []
        for idx, part in enumerate(SGR.split(line)):
            if idx % 2:
                style = _update(attrs, part)
                continue
            for ch in CONTROL.sub('', part):
                w = width(ch)
                if w == 0 and cells:
                    prev, n, old = cells[-1]
                    cells[-1] = (prev + ch, n, old)
                else:
                    cells.append((ch, w, style))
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
            result.extend([[]] * next(keep))
        else:
            result.extend(cells)
    return result


def _render(cells, columns, base):
    parts, active, used = [], '', 0
    for text, n, (style, _) in cells:
        if style != active:
            parts.append('\033[0;' + style + 'm' if style else RESET)
            active = style
        parts.append(text)
        used += n
    if base and used < columns:
        parts.extend(('\033[0;' + base + 'm', ' ' * (columns - used)))
    return ''.join(parts) + RESET if parts else ''


def live_lines(raw, columns, height, left=0, top=0):
    """Keep the cursor and text aligned, even if another client has a larger grid."""
    lines = []
    for row in _grid(raw)[top:top + height]:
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


def view_lines(raw, columns, height=None):
    columns = max(1, columns)
    grid = _grid(raw)
    source = max(sum(c[1] for c in row) for row in grid)
    # A full-screen application can paint its own canvas. Infer it from the
    # edges, not the most recent style that happened to appear on a line.
    edges = Counter(row[0][2][1] if row and row[0][0] == ' ' else '' for row in grid)
    base, count = edges.most_common(1)[0]
    if count <= len(grid) // 2:
        base = ''
    rows = [line for row in grid for line in _fit_row(row, source, columns, base)]
    rows = _fit_height(rows, height)
    if base and height and len(rows) < height:
        rows.extend([[]] * (height - len(rows)))
    return [_render(row, columns, base) for row in rows]
