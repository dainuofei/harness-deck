"""Recognize native editor prompts without mistaking a draft for a hint."""
import re

from preview import SGR, _grid, _update, reverse_cursor


# Prompt padding is part of the UI. Extra spaces may be user input.
# Claude Code paints a non-breaking space after the chevron.
PROMPT = re.compile(r' *(?:[›»❯>❱] |❯\u00a0|[┃│] {2})')
RULE = re.compile(r'[─━═]+ *')


def chat_command(kind, text):
    if kind == 'codex' and text in ('/new', '/clear', '/fork'):
        return text
    if kind == 'opencode' and text == '/new':
        return text
    return ''


def _completion(kind, raw, y, text):
    """Only a highlighted native suggestion can expand an abbreviation."""
    if not text.startswith('/'):
        return text
    offered = False
    for line in reversed(raw.split('\n')[max(0, y-15):y]):
        plain = SGR.sub('', line)
        match = re.match(r' *[›»┃│] +(/\w+) +(\S+)', plain)
        if not match or not chat_command(kind, match[1]) or not match[1].startswith(text):
            continue
        offered = True
        cells = _grid(line)[0]
        if match.start(2) >= len(cells):
            return ''
        style = cells[match.start(1)][2]
        if kind == 'codex':
            attrs = {}
            _update(attrs, style[0])
            selected = '7' in attrs  # reverse video on the active row
        else:
            # OpenCode gives the selected command and its description
            # the same foreground and background, irrespective of theme.
            selected = style[1] and style == cells[match.start(2)][2]
        if selected:
            return match[1]
    return '' if offered else text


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


def submitted_line(kind, raw, y, visible):
    """Read a single editor row on Enter, never a slash command in the transcript."""
    if not visible:
        cursor = reverse_cursor(raw)
        if cursor is None:
            return ''
        _, y = cursor
    rows = SGR.sub('', raw).split('\n')
    if kind == 'agy' and 0 <= y < len(rows)-1 and rows[y].startswith('> '):
        # Current Agy hides the shortcuts as soon as the user types.
        if (rows[y+1].startswith('? for shortcuts') or
                (y and RULE.fullmatch(rows[y-1]) and RULE.fullmatch(rows[y+1]))):
            return '' if _placeholder(kind,raw,2,y,rows[y][2:]) else rows[y][2:].strip()
        return ''
    if not 0 < y < len(rows)-1:
        return ''
    row = rows[y].rstrip(' ')
    if kind == 'claude' and row.startswith(('❯ ', '❯\xa0')):
        if RULE.fullmatch(rows[y-1]) and RULE.fullmatch(rows[y+1]):
            return '' if _placeholder(kind,raw,2,y,row[2:]) else row[2:].strip()
    if kind == 'codex' and row.startswith(('› ', '» ')):
        if (RULE.fullmatch(rows[y-1]) and RULE.fullmatch(rows[y+1])) or _codex_field(raw, y) == (y, y):
            if _placeholder(kind,raw,2,y,row[2:]): return ''
            return _completion(kind, raw, y, row[2:].strip())
    if kind == 'opencode':
        match = re.match(r'( *[┃│]) +', row)
        if match and rows[y-1].rstrip() == rows[y+1].rstrip() == match[1]:
            if _placeholder(kind,raw,match.end(),y,row[match.end():]): return ''
            return _completion(kind, raw, y, row[match.end():].strip())
    return ''


def codex_history_picker(raw):
    """A selection and its preview have different Enter actions."""
    lines = SGR.sub('', raw).strip().splitlines()
    return (bool(lines) and lines[0].strip() == 'Resume a previous session'
            and any('enter resume' in s and 'esc exit' in s for s in lines[-4:]))


def _bold(style):
    attrs = {}
    _update(attrs, style)
    return '1' in attrs


def opencode_history_picker(raw, click=None):
    """The dot marks the current session. Selecting that row keeps the link."""
    if 'Sessions' not in raw:
        return False
    lines = raw.splitlines()
    start = None
    for y, line in enumerate(lines):
        plain = SGR.sub('', line)
        if start is None:
            title = re.search(r'Sessions for project +esc', plain)
            if title:
                start = y
        elif re.search(r'delete +ctrl\+d +rename +ctrl\+r', plain):
            if click is not None:
                col, row = click
                # Skip the search field, group heading, current row and padding.
                if not (start+4 < row < y and title.start() <= col < title.end()):
                    return False
                body = SGR.sub('', lines[row])
                return '●' not in body and bool(body[title.start():title.end()].strip())
            for entry in lines[start+1:y]:
                if '●' in entry and any(ch.strip() and _bold(style) for ch, _, (style, _) in _grid(entry)[0]):
                    return False
            return True
    return False


def opencode_tab(raw, x):
    """Classify a click on the native tab strip in terminal cell coordinates."""
    header = raw.partition('\n')[0]
    if '+' not in header or x < 0:
        return ''
    row = _grid(header)[0]
    plus = max((j for j, (ch, _, _) in enumerate(row) if ch == '+'), default=-1)
    if plus < 0:
        return ''
    active = {bg for ch, _, (style, bg) in row if ch.strip() and _bold(style)}
    if not active:
        return ''
    for index, (ch, width, style) in enumerate(row):
        x -= width
        if x >= 0:
            continue
        if abs(index-plus) <= 1 and style == row[plus][2] and not any(c.strip() for c, *_ in row[plus+1:]):
            return 'new'
        # Padding changes tabs too. The active tab has the same background
        # across its full width, but only the title itself is bold.
        # Closing the current tab changes the conversation. Closing a
        # background tab keeps the current one, even under hover styling.
        if index < plus:
            current = style[1] in active
            if ch == '✕':
                return 'select' if current else ''
            return '' if current else 'select'
        return ''
    return ''


def codex_queue_hint(raw, y):
    """Codex only advertises Tab after the follow-up has been pasted."""
    # Ignore the transcript and the pasted text itself. The shortcut is in
    # the footer below the editor's bottom border, even on narrow screens.
    below = SGR.sub('', raw).rstrip('\n').split('\n')[y+1:]
    return (len(below) >= 2
            and below[-1].strip().lower() in ('tab to queue', 'tab to queue message')
            and (any(RULE.fullmatch(row) for row in below[:-1]) or _codex_field(raw, y) is not None))


def claude_blank_cursor(raw):
    """Position in a single, apparently blank native Claude editor."""
    cursor = reverse_cursor(raw)
    if cursor is None:
        return None
    x, y = cursor
    rows = SGR.sub('', raw).split('\n')
    if (0 < y < len(rows)-1 and rows[y].rstrip(' ') == '❯\xa0'
            and RULE.fullmatch(rows[y-1]) and RULE.fullmatch(rows[y+1])):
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
