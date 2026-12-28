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
