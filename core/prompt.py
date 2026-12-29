"""Recognize native editor prompts without mistaking a draft for a hint."""
import re

from preview import SGR, _grid, _update, glyphs, reverse_cursor


# Prompt padding is part of the UI. Extra spaces may be user input.
# Claude Code paints a non-breaking space after the chevron.
PROMPT = re.compile(r' *(?:[›»❯>❱] |❯\u00a0|[┃│] {2})')
RULE = re.compile(r'[─━═]+ *')
AGY_ACTIVITY = re.compile(r'[\u2800-\u28ff] [\w ]+(?:\.\.\.|…) *')


def chat_command(kind, text):
    if kind == 'codex' and text in ('/new', '/clear', '/fork'):
        return text
    if kind == 'opencode' and text == '/new':
        return text
    return ''


def _codex_field(raw, y):
    """Bounds of the editor when Codex paints padding instead of horizontal rules."""
    grid = _grid(raw)
    if not 0 < y < len(grid)-1 or not grid[y]:
        return None
    bg = grid[y][0][2][1]
    if not bg:
        return None
    top = bottom = y
    while top and grid[top-1] and grid[top-1][0][2][1] == bg:
        top -= 1
    while bottom+1 < len(grid) and grid[bottom+1] and grid[bottom+1][0][2][1] == bg:
        bottom += 1
    if not top < y < bottom:
        return None
    if any(ch != ' ' or style[1] != bg for row in (grid[top], grid[bottom]) for ch, _, style in row):
        return None
    arrow, _, style = grid[top+1][0]
    if arrow in ('›', '»') and _bold(style[0]):
        return top+1, bottom-1
    return None


def _bold(style):
    attrs = {}
    _update(attrs, style)
    return '1' in attrs


def codex_queue_hint(raw, y):
    """Codex only advertises Tab after the follow-up has been pasted."""
    # Ignore the transcript and the pasted text itself. The shortcut is in
    # the footer below the editor's bottom border, even on narrow screens.
    below = SGR.sub('', raw).rstrip('\n').split('\n')[y+1:]
    return (len(below) >= 2
            and below[-1].strip().lower() in ('tab to queue', 'tab to queue message')
            and (any(RULE.fullmatch(row) for row in below[:-1]) or _codex_field(raw, y) is not None))


def blank_cursor(kind, raw, x, y, visible, *, after_probe=False):
    """Position in a single, apparently blank Claude or Agy editor."""
    if kind not in ('claude', 'agy'):
        return None
    if not visible:
        cursor = reverse_cursor(raw)
        if cursor is None:
            return None
        x, y = cursor
    rows = SGR.sub('', raw).split('\n')
    marker = '❯\xa0' if kind == 'claude' else '>'
    if 0 < y < len(rows)-1 and RULE.fullmatch(rows[y-1]) and RULE.fullmatch(rows[y+1]):
        row = rows[y].rstrip(' ')
        if row == marker:
            return x, y
        # Claude can publish a dim follow-up suggestion while End is
        # checking for invisible spaces. Plain user text still blocks.
        if (after_probe and kind == 'claude' and x == 2 and row.startswith(marker)
                and _placeholder(kind, raw, x, y, row[x:])):
            return x, y
    return None


def _placeholder(kind, raw, x, y, text):
    # A user can type the placeholder verbatim. Require the renderer's
    # secondary text style as well as the expected prompt and position.
    if kind == 'opencode' and not text.startswith(('Ask anything…', 'Ask anything...')):
        return False
    if kind == 'claude' and not text.startswith('Try '):
        # Follow-up suggestions are arbitrary dim text inside the native frame.
        rows = SGR.sub('', raw).split('\n')
        if not (0 < y < len(rows)-1 and rows[y].startswith('❯\xa0')
                and RULE.fullmatch(rows[y-1]) and RULE.fullmatch(rows[y+1])):
            return False
    if kind == 'agy' and text.rstrip() != 'Plan mode: research & plan only (shift+tab to cycle)':
        return False
    if kind not in ('codex', 'opencode', 'claude', 'agy'):
        return False
    grid = _grid(raw)
    # Everything before x matched PROMPT, so each prefix cell is one column.
    cells = grid[y][x:]
    if kind == 'codex' and cells and x and 0 < y < len(grid)-1:
        # On the empty composer the background animation extends across
        # both margins. Only ignore decorative dots after a faint hint.
        base = next((style for ch, _, style in grid[y-1] if ch == ' '), grid[y][x-1][2])
        attrs = {}
        _update(attrs, cells[0][2][0])
        if base[1] and '2' in attrs:
            def decoration(cell):
                ch, _, style = cell
                return ('\u2800' <= ch <= '\u28ff' and style[1] == base[1] and style != base)
            if any(decoration(c) for row in (grid[y-1], grid[y+1]) for c in row):
                cells = [c for c in cells if not decoration(c)]
    styles = {style[0] for char, _, style in cells if char.strip()}
    for style in styles:
        attrs = {}
        _update(attrs, style)
        if kind == 'agy' and '90' in attrs.values():
            continue
        if '2' in attrs:  # faint, distinct from a channel in an RGB colour
            continue
        if kind == 'opencode':
            # Match the muted separator in the model line. Compact mode
            # omits the separator but still uses the default hint grey.
            if attrs.get('38') == '38;2;128;128;128':
                continue
            if y+2 < len(grid) and any(ch == '·' and fmt[0] == style and style
                                      for ch, _, fmt in grid[y+2]):
                continue
        return False
    return bool(styles)


def has_draft(kind, raw, x, y, visible):
    """Only allow submission at the start of an empty input field."""
    rows = SGR.sub('', raw).removesuffix('\n').split('\n')
    if not visible:
        cursor = reverse_cursor(raw)
        if cursor is None:
            return True
        x, y = cursor
    if y >= len(rows):
        return True
    row = rows[y].rstrip(' ')
    if (kind == 'codex' and x == 2 and len(row) > 2 and row[0] in ('›','»')
            and '\u2800' <= row[1] <= '\u28ff'):
        # The animation can also cover the one cell of prompt padding.
        return not _placeholder(kind, raw, x, y, row[x:])
    match = PROMPT.match(row.ljust(x))
    if not match and kind == 'opencode':
        # Compact layouts have a single cell of padding after the border.
        match = re.match(r' *[┃│] ', row.ljust(x))
    if not match:
        # Plain line editors can have an empty row without a painted prompt.
        # A blank continuation after a visible draft is still inside it.
        if row or x:
            return True
        for prev in reversed(rows[:y]):
            if RULE.fullmatch(prev):
                break
            if PROMPT.match(prev):
                return True
        return False
    if x != match.end():
        return True
    if kind in ('codex', 'claude') and row.startswith(' '):
        # These editors indent continuation lines. A Markdown quote or a box
        # character there is part of the text, not a second input prompt.
        for prev in reversed(rows[:y]):
            if RULE.fullmatch(prev):
                break
            if prev.startswith(('›', '»', '❯')):
                return True
    if row[x:]:
        return not _placeholder(kind, raw, x, y, row[x:])

    if (kind == 'claude' and row == '❯\xa0' and y and RULE.fullmatch(rows[y-1])
            and (y+1 == len(rows) or not RULE.fullmatch(rows[y+1]))):
        # The bottom border moves down even if the next row is all spaces.
        return True

    if (kind == 'codex' and row in ('›','»') and y and RULE.fullmatch(rows[y-1])
            and '\033[1m' in raw.split('\n')[y]):
        # The framed native editor replaces its hint with plain spaces
        # for a whitespace-only draft. Don't submit an ambiguous field.
        return True

    # Ctrl+A / Home can land on an empty first row of a multiline draft.
    prefix = match.group().rstrip()
    if prefix.strip() in ('┃', '│'):
        if kind == 'opencode':
            cells = _grid(raw)[y]
            if x < len(cells) and cells[x][2] != cells[x-1][2]:
                return True  # typed spaces use a different style from padding
        # OpenCode draws a border on every editor row. More than one
        # adjacent blank row can hide other lines of an unsent draft.
        for step in (-1, 1):
            n = y + step
            while 0 <= n < len(rows) and rows[n].startswith(prefix):
                # In an existing OpenCode conversation the empty field has
                # no hint. Its padding and model footer share the same edge.
                if (kind == 'opencode' and n == y+2 and n+1 < len(rows)
                        and (re.fullmatch(r' *╹▀+ *', rows[n+1])
                             or (not rows[n+1].strip() and n+2 < len(rows)
                                 and 'ctrl+p commands' in rows[n+2]
                                 and re.match(r'  \S+ · ', rows[n][len(prefix):])))):
                    break
                if rows[n][len(prefix):].strip():
                    return True
                n += step
    else:
        for other in rows[y+1:]:
            if RULE.fullmatch(other) or (kind == 'agy' and other.startswith('? for shortcuts')):
                break
            if other.strip():
                return True
    return False


def focused_lines(raw, x, y, visible):
    """Return the field ending at the cursor, without prompt padding."""
    if not visible:
        cursor = reverse_cursor(raw)
        if cursor is None:
            return None
        x, y = cursor
    rows = SGR.sub('', raw).removesuffix('\n').split('\n')
    if not 0 <= y < len(rows):
        return None
    for start in range(y, -1, -1):
        line = rows[start]
        if start == y and x == 2 and re.match(r'^[›»][\u2800-\u28ff]', line):
            line = line[0] + ' ' + line[2:]
        if RULE.fullmatch(line):
            break
        match = PROMPT.match(line) or re.match(r' *[┃│] ', line)
        if match:
            marker = match.group().strip()
            if marker in ('┃', '│'):
                # OpenCode repeats the left edge on every line.
                while start and rows[start-1].startswith(match.group()) and rows[start-1].strip() != marker:
                    start -= 1
            return marker, [r[match.end():] if r.startswith(match.group()) else r
                            for r in rows[start:y+1]], x, rows[y]
    return None


def chat_enter(raw, x, y, visible):
    """Only an actual chat draft needs a lasting publication barrier."""
    field = focused_lines(raw, x, y, visible)
    if field is None:
        return False
    marker, lines, _, _ = field
    body = '\n'.join(lines).strip()
    return bool(body and not body.startswith('/') and marker in ('›', '»', '❯', '>', '┃', '│'))


def pasted_in_editor(before, after, text):
    """Require a visible echo in the original editor. Never guess on a modal."""
    old = focused_lines(*before)
    new = focused_lines(*after)
    raw, x, y, visible = after
    if old is None:
        # A plain line editor has no prompt. Check the entire new echo.
        if not visible or not before[3] or before[1] or new is not None:
            return False
        lines = SGR.sub('', raw).split('\n')[before[2]:y+1]
    else:
        # Codex switches its composer chevron when startup finishes. The
        # two glyphs label the same editor, including across that redraw.
        if new is None or (old[0] != new[0] and {old[0], new[0]} != {'›', '»'}):
            return False
        _, lines, x, row = new
        # The cursor must still be at the right edge of the draft.
        if x < sum(width for _, width in glyphs(row.rstrip(' '))):
            return False
        # Codex reserves the rightmost cell. An exact fill puts the
        # caret at the start of an otherwise empty continuation row.
        if (new[0] in ('›', '»') and x == 2 and len(lines) > 1 and not row.strip(' ')
                and not text.endswith(('\n', ' ')) and _codex_field(raw, y)
                and sum(w for _, w in glyphs(SGR.sub('', raw.split('\n')[y-1]).rstrip(' '))) == len(row)-1):
            lines = lines[:-1]
    # A logical line may occupy multiple terminal rows. Never concatenate
    # two logical lines, or discard their indentation, to manufacture a match.
    expected = [s.rstrip(' ') for s in text.split('\n')]
    index = offset = 0
    for row, line in enumerate(lines):
        if index >= len(expected):
            return False
        if row and new and new[0] in ('›', '»', '❯', '>'):
            line = line.removeprefix('  ')  # native continuation gutter
        piece = line.rstrip(' ')
        target = expected[index]
        if offset:
            # A soft wrap can replace a separating space.
            piece = piece.lstrip(' ')
            while offset < len(target) and target[offset] == ' ':
                offset += 1
        if (not piece and target) or not target.startswith(piece, offset):
            return False
        offset += len(piece)
        if offset == len(target):
            index += 1
            offset = 0
    return index == len(expected)


def operation_grid(kind, raw, x, y, visible):
    """Keep the full frame except for known status animations.

    This is only an input guard. State and visible content never come from
    these filters. Keep the draft, focus and all unrelated cells in the guard.
    """
    rows = raw.removesuffix('\n').split('\n')
    plain = [SGR.sub('', row) for row in rows]
    focused = (visible and 0 <= y < len(rows) and
               (PROMPT.match(plain[y].ljust(x)) or
                kind == 'codex' and re.match(r'^[›»][\u2800-\u28ff]', plain[y])))
    if not focused and kind not in ('codex','opencode'):
        return raw
    grid = None

    def decorated(n):
        # SGR is stateful across physical rows. Check actual attributes,
        # not a byte pattern (e.g. RGB colours can contain the number 7).
        nonlocal grid
        if grid is None:
            grid = _grid(raw)
        for style, bg in {fmt for _, _, fmt in grid[n]}:
            attrs = {}
            _update(attrs, style)
            if bg or '7' in attrs:
                return True
        return False

    if kind == 'codex':
        if (focused and x == 2 and 0 < y < len(rows)-1 and plain[y].startswith(('›', '»'))
                and all(re.fullmatch(r'[ \u2800-\u28ff]*', plain[n]) for n in (y-1, y+1))
                and not has_draft(kind, raw, x, y, visible)):
            # Braille particles may cover prompt padding. Only normalize
            # after the painted hint has been distinguished from a draft.
            grid = _grid(raw)
            for n in (y-1, y, y+1):
                rows[n] = repr([(' ', width, fmt[1]) if '\u2800' <= ch <= '\u28ff' or ch == ' '
                                else (ch, width, fmt) for ch, width, fmt in grid[n]])
        # A queued asynchronous question moves the cursor onto the timer
        # and hides it. Keep the selection rows strict in both layouts.
        stop = y if focused else len(rows)
        for n in range(max(0, stop-20), stop):
            match = re.fullmatch(r'• Working \((?:\d+[hm] )*\d+s • esc to interrupt\)(.*)', plain[n])
            if match and not decorated(n):
                rows[n] = '• Working (… • esc to interrupt)' + match[1].rstrip()
            elif n+1 < stop and plain[n+1].strip() == '⇧← to answer':
                pending = re.fullmatch(r'( *\? \d+ questions?)(?: · (?:\d+m )?\d+s)? *', plain[n])
                if pending and not decorated(n):
                    rows[n] = pending[1]
    elif kind == 'opencode':
        # Tab activity continues after idle. The indicator fades from a
        # spinner to a dot and finally to padding. Preserve the titles,
        # their position and active emphasis, even with overflow counters.
        tabs = (re.search(r' \+(?: New session)? *$', plain[0])
                and re.match(r' *(?:‹\d+|[•\u2800-\u28ff]) | {3,}\S', plain[0]))
        if tabs:
            tab = []
            cells = _grid(rows[0])[0]
            for j, (ch, width, fmt) in enumerate(cells):
                if ch == ' ' or ((ch == '•' or '\u2800' <= ch <= '\u28ff')
                                 and (not j or cells[j-1][0] == ' ')
                                 and j+1 < len(cells) and cells[j+1][0] == ' '):
                    tab.append((' ', width, []))
                    continue
                attrs = {}
                _update(attrs, fmt[0])
                attrs.pop('48', None)
                tab.append((ch, width, sorted(attrs.items())))
            rows[0] = repr(tab)
        if not focused:
            return '\n'.join(rows)
        for n in range(y+1, len(rows)):
            bar = re.match(r' *[⬝■]{8} (?=esc interrupt)', plain[n])
            if bar and not decorated(n):
                rows[n] = plain[n][bar.end():]
                if not tabs and re.match(r' *[\u2800-\u28ff] ', plain[0]):
                    # The active tab has a moving background. Preserve the
                    # tab text and location of its spinner.
                    rows[0] = re.sub(r'[\u2800-\u28ff]', '•', plain[0], count=1)
    elif kind == 'agy' and any('esc to cancel' in row for row in plain[y+1:]):
        for n in range(max(0, y-5), y):
            if AGY_ACTIVITY.fullmatch(plain[n]) and not decorated(n):
                rows[n] = plain[n][1:]
    elif kind == 'claude' and any('esc to interrupt' in row for row in plain[y+1:]):
        for n in range(max(0, y-14), y):
            line = plain[n].rstrip()
            if re.fullmatch(r'[·✢✳✶✻✽*] [\w -]+…(?: \([\d\w ↑↓·,.]+\))?', line) and not decorated(n):
                rows[n] = line[1:].split('…')[0]
            elif (n+1 < y and plain[n+1].startswith('  ⎿  $ ')
                  and re.match(r'^[⏺ ] ', line) and not decorated(n)):
                rows[n] = re.sub(r' · (?:\d+m )?\d+s$', '', line[2:])
            elif line.startswith('  ⎿  $ ') and not decorated(n):
                rows[n] = re.sub(r' \((?:\d+m )?\d+s\)$', '', line)
    return '\n'.join(rows)


def operation_cursor(kind, grid, x, y, visible):
    """A hidden hardware cursor on the animated timer tracks paint, not focus."""
    if kind == 'codex' and not visible:
        lines = grid.split('\n')
        if 0 <= y < len(lines) and lines[y].startswith('• Working (… • esc to interrupt)'):
            x = None
    return x, y, bool(visible)
