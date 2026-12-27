"""Recognize native editor prompts without mistaking a draft for a hint."""
import re

from preview import SGR, _grid, _update, reverse_cursor


# Prompt padding is part of the UI. Extra spaces may be user input.
# Claude Code paints a non-breaking space after the chevron.
PROMPT = re.compile(r' *(?:[›❯>❱] |❯\u00a0|[┃│] {2})')
RULE = re.compile(r'[─━═]+ *')


def codex_queue_hint(screen, y):
    """Codex only advertises Tab after the follow-up has been pasted."""
    # Ignore the transcript and the pasted text itself. The shortcut is in
    # the footer below the editor's bottom border, even on narrow screens.
    below = screen.rstrip('\n').split('\n')[y+1:]
    return (len(below) >= 2
            and below[-1].strip().lower() in ('tab to queue', 'tab to queue message')
            and any(RULE.fullmatch(row) for row in below[:-1]))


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
        return False
    if kind not in ('codex', 'opencode', 'claude'):
        return False
    grid = _grid(raw)
    # Everything before x matched PROMPT, so each prefix cell is one column.
    styles = {style[0] for char, _, style in grid[y][x:] if char.strip()}
    for style in styles:
        attrs = {}
        _update(attrs, style)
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
            if prev.startswith(('›', '❯')):
                return True
    if row[x:]:
        return not _placeholder(kind, raw, x, y, row[x:])

    if (kind == 'claude' and row == '❯\xa0' and y and RULE.fullmatch(rows[y-1])
            and (y+1 == len(rows) or not RULE.fullmatch(rows[y+1]))):
        # The bottom border moves down even if the next row is all spaces.
        return True

    if (kind == 'codex' and row == '›' and y and RULE.fullmatch(rows[y-1])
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
                        and re.fullmatch(r' *╹▀+ *', rows[n+1])):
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
