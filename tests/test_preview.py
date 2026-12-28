"""Screen geometry regressions for full-width native TUIs."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
from preview import SGR, _grid, live_lines, reverse_cursor, select_lines, view_lines, width


def plain(lines):
    return [SGR.sub('', line) for line in lines]


class PreviewTest(unittest.TestCase):
    def test_only_legacy_black_codex_working_falls_back_to_terminal_colours(self):
        black = '\033[38;2;0;0;0m'
        raw = ('\033[1m' + black + '•\033[0m ' + black + 'Working\033[39m \033[2m(34s • '
               '\033[0;1m\033[38;2;117;117;117mesc\033[0;2m to interrupt)\033[0m')
        for render in (view_lines, live_lines):
            with self.subTest(render=render.__name__):
                line, = render(raw, 80, 1, kind='codex')
                self.assertEqual(plain([line]), plain([raw]))
                self.assertNotIn('38;2;0;0;0', line)
                self.assertIn('38;2;117;117;117mesc', line)
                self.assertIn('38;2;0;0;0', render(raw, 80, 1, kind='claude')[0])
                for original in (raw.replace('Working', 'Output'), '\033[47m' + raw,
                                 raw.replace(black, '\033[38;2;145;144;144m')):
                    self.assertEqual(render(original, 80, 1, kind='codex'), render(original, 80, 1))

    def test_emoji_cell_boundaries_match_copy_crop_wrap_and_cursor(self):
        for glyph in ("👩‍💻", "👍🏽", "❤️", "🧑🏾‍🔧", "🇨🇳", "1️⃣"):
            with self.subTest(glyph=glyph):
                text = "中" + glyph + "ZQ"
                lines = view_lines(text, 6)
                self.assertEqual(plain(lines), [text])
                self.assertEqual(select_lines(lines, 6, (0, 5), (0, 4))[1], "ZQ")
                self.assertEqual(select_lines(lines, 6, (0, 3), (0, 3))[1], glyph)
                self.assertEqual(plain(live_lines(text, 2, 1, left=4)), ["ZQ"])
                wrapped = view_lines(text, 3)
                self.assertEqual(plain(wrapped), ["中", glyph+"Z", "Q"])
                self.assertEqual(select_lines(wrapped, 3, (2, 0), (0, 0))[1], text)
                self.assertEqual(reverse_cursor(glyph + "\033[7mZ\033[0m"), (2, 0))
                self.assertEqual(reverse_cursor("中\033[7m" + glyph + "\033[0m"), (2, 0))

    def test_composed_glyph_across_colour_changes(self):
        line = view_lines("\033[31m👩‍\033[32m💻Z", 3)
        self.assertEqual(plain(line), ["👩‍💻Z"])
        self.assertEqual(select_lines(line, 3, (0, 2), (0, 2))[1], "Z")

    def test_select_wide_and_combining_characters_across_styles(self):
        lines = live_lines('x\033[31m中文\033[0me\u0301  \n\n  下一行', 12, 3)
        before = lines.copy()
        for start, end in [((0, 2), (2, 4)), ((2, 4), (0, 2))]:
            marked, text = select_lines(lines, 12, start, end)
            self.assertEqual(text, '中文e\u0301\n\n  下一')
            self.assertEqual(plain(marked), plain(lines))
            self.assertIn('48;5;115m中文e\u0301', marked[0])
            self.assertEqual(lines, before)

    def test_copy_rejoins_only_preview_wraps(self):
        lines = view_lines('abc def中文\nnext', 4)
        self.assertEqual(plain(lines), ['abc ', 'def', '中文', 'next'])
        self.assertEqual(select_lines(lines, 4, (0, 1), (3, 1))[1], 'bc def中文\nne')
        self.assertEqual(select_lines(lines[1:], 4, (0, 1), (1, 1))[1], 'ef中')
        padded = view_lines('\033[48;5;80m abcdefg中文\n  ', 4)
        self.assertEqual(select_lines(padded, 4, (0, 0), (2, 3))[1], 'abcdefg中文')

    def test_input_grid_preserves_cursor_alignment(self):
        raw = 'header\n\033[31m  一二三\n  \n\033[0m   > abc\n'
        self.assertEqual(plain(live_lines(raw, 8, 4)), ['header', '  一二三', '  ', '   > abc'])
        self.assertEqual(plain(live_lines(raw, 5, 3, left=3, top=1)), [' 二三', '', '> abc'])
        self.assertEqual(plain(live_lines('ab中文\n123456', 3, 2)), ['ab', '123'])

    def test_painted_grid_at_multiple_sizes(self):
        # tmux carries SGR state across lines. The logo and box use different
        # margins. The first logo row contains a single pixel near the right.
        canvas = '\033[48;2;10;10;10m'
        box = '\033[48;2;30;30;30m'
        rows = [' ' * 175 for _ in range(43)]
        rows[0] = canvas + rows[0]
        rows[15] = ' ' * 101 + '▄' + ' ' * 73
        rows[16] = ' ' * 68 + '█' * 39 + ' ' * 68
        for n in range(22, 26):
            text = '  Prompt' if n == 23 else ''
            rows[n] = ' ' * 50 + '┃' + box + text.ljust(74) + canvas + ' ' * 50
        rows[26] = ' ' * 50 + '╹' + '▀' * 74 + ' ' * 50
        rows[27] = ' ' * 50 + 'Working dir' + ' ' * 53 + 'Preferences' + ' ' * 50
        rows[41] = ' ' * 167 + 'v1.2.3  '
        raw = '\n'.join(rows) + '\n'
        for cols, height in [(142, 41), (88, 30), (64, 21), (180, 50)]:
            with self.subTest(cols=cols, height=height):
                out = view_lines(raw, cols, height)
                grid = _grid('\n'.join(out) + '\n')
                self.assertEqual(len(grid), height)
                for line in grid:
                    self.assertEqual(sum(c[1] for c in line), cols)
                    self.assertTrue(all(c[2][1] for c in line))
                text = plain(out)
                self.assertEqual(text[-2], 'v1.2.3  '.rjust(cols))
                logo = next(n for n, line in enumerate(text) if '█' in line)
                self.assertLessEqual(abs(text[logo].index('█') * 2 + 39 - cols), 1)
                self.assertEqual(text[logo - 1].index('▄') - text[logo].index('█'), 33)
                start = next(n for n, line in enumerate(text) if '┃' in line)
                edge = text[start].index('┃')
                for j in range(start, start + 4):
                    self.assertEqual(text[j].index('┃'), edge)
                    self.assertEqual(sum(c[2][1] == '48;2;30;30;30' for c in grid[j]), min(74, cols - 1))
                self.assertEqual(text[start + 4].index('╹'), edge)
                self.assertIn('Preferences', text[start + 5])

    def test_header_and_footer_survive_shorter_viewport(self):
        rows = [''] * 43
        rows[1:4] = ['  Header 1', '  Header 2', '  Header 3']
        rows[-4:] = ['─' * 175, '❯ Prompt', '─' * 175, '  status']
        for cols, height in [(142, 41), (60, 18), (140, 54)]:
            with self.subTest(cols=cols, height=height):
                result = plain(view_lines('\n'.join(rows) + '\n', cols, height))
                self.assertEqual(len(result), height)
                self.assertEqual(result[:4], rows[:4])
                self.assertEqual(result[-4:], ['─' * cols, '❯ Prompt', '─' * cols, '  status'])

    def test_colour_resets_and_wide_glyphs(self):
        out = view_lines('\033[1;48;5;33m A中文B\033[0m\n  C', 5)
        self.assertTrue(all(sum(map(width, line)) <= 5 for line in plain(out)))
        self.assertIn('中文', ''.join(plain(out)))
        grid = _grid('\n'.join(out))
        self.assertEqual(grid[-1][-1][2][1], '')

    def test_dense_output_remains_scrollable(self):
        rows = ['item ' + str(n) for n in range(52)]
        self.assertEqual(plain(view_lines('\n'.join(rows), 35, 20)), rows)


if __name__ == '__main__':
    unittest.main()
