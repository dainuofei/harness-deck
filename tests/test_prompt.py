"""Offline input-field checks using the styles returned by tmux capture-pane."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
from prompt import codex_queue_hint, has_draft, pasted_in_editor


class QueueHintTest(unittest.TestCase):
    def test_codex_queue_hint_must_be_below_the_editor(self):
        padding = ' ' * 32
        colour = '\033[38;2;252;252;250m\033[48;2;64;62;64m'
        top = colour + padding + '\n\033[1m›\033[0m' + colour + ' '
        bottom = '\n' + padding + '\n\033[39m\033[49m  model\n  \033[1mtab\033[0m to queue message  \n'
        raw = top + 'hello' + bottom
        self.assertTrue(codex_queue_hint(raw, 1))
        self.assertTrue(has_draft('codex', raw, 2, 1, True))
        self.assertFalse(codex_queue_hint(raw.replace('to queue message', 'for help'), 1))
        multiline = top + '/new\n  details' + bottom
        self.assertTrue(codex_queue_hint(multiline, 2))
        exact = top + 'X'*29 + ' \n' + padding + bottom
        self.assertTrue(pasted_in_editor(('› ',2,0,True),(exact,2,2,True),'X'*29))
        short = exact.replace('X \n','  \n')
        self.assertFalse(pasted_in_editor(('› ',2,0,True),(short,2,2,True),'X'*28))
        self.assertFalse(codex_queue_hint(top + 'notes\n' + padding + '\n  tab to queue', 1))

        self.assertFalse(codex_queue_hint("tab to queue\n────\n› hello\n────\n", 2))
        self.assertFalse(codex_queue_hint("› notes\n────\n  tab to queue", 2))
        self.assertFalse(codex_queue_hint("› notes\n  tab to queue", 0))
        self.assertFalse(codex_queue_hint("› notes\n────\n  tab to queue later", 0))


class DraftTest(unittest.TestCase):
    def test_codex_painted_decoration_still_needs_a_faint_hint(self):
        margin = "\033[48;5;9;38;5;99m   \033[38;5;50m⠠  \033[0m"
        hint = "\033[2m示例\033[22m"
        dot = "\033[38;5;50m⠠"
        for text,expected in ((hint, False), ("示例", True)):
            row = "\033[48;5;9;38;5;99m» " + text + "   " + dot + "\033[0m"
            self.assertEqual(has_draft("codex", "\n".join((margin, row, margin)), 2, 1, True), expected)
        prefix = "\033[48;5;9;38;5;99m»" + dot
        for text,expected in ((hint + dot,False),("未提交",True)):
            raw = "\n".join((margin,prefix+text,margin))
            self.assertEqual(has_draft("codex", raw, 2, 1, True),expected)

    def test_empty_prompt_and_draft_to_either_side(self):
        for kind, prefix in (("claude", "❯ "), ("codex", "› "), ("agy", "> "),
                             ("opencode", "  ┃  "), ("opencode", " ┃ ")):
            x = len(prefix)
            with self.subTest(kind=kind, prefix=prefix):
                self.assertFalse(has_draft(kind, prefix.rstrip(), x, 0, True))
                for text in ("明天", "?"):
                    self.assertTrue(has_draft(kind, prefix + text, x, 0, True), text)
                    self.assertTrue(has_draft(kind, prefix + text, x + 1, 0, True), text)

    def test_placeholder_and_typed_text_with_identical_words(self):
        for kind, prefix, style, hint in (
            ("claude", "❯\xa0", "2", "Try a new task"),
            ("agy", "> ", "90", "Plan mode: research & plan only (shift+tab to cycle)"),
            ("opencode", "┃  ", "38;2;128;128;128", "Ask anything…"),
        ):
            with self.subTest(kind=kind):
                self.assertFalse(has_draft(kind, prefix + f"\033[{style}m{hint}", len(prefix), 0, True))
                self.assertTrue(has_draft(kind, prefix + hint, len(prefix), 0, True))

    def test_multiline_and_whitespace_drafts(self):
        before = ('› ', 2, 0, True)
        self.assertFalse(pasted_in_editor(before, ('» 甲乙丙丁', 10, 0, True), '甲乙\n丙丁'))
        after = ('» 甲乙\n    丙丁', 8, 1, True)
        self.assertTrue(pasted_in_editor(before, after, '甲乙\n  丙丁'))
        self.assertFalse(pasted_in_editor(before, after, '甲乙\n丙丁'))
        self.assertTrue(pasted_in_editor(before, ('» 甲乙\n  丙丁', 6, 1, True), '甲乙丙丁'))
        self.assertTrue(has_draft("codex", "›\n\n  continuation\n────────", 2, 0, True))
        self.assertTrue(has_draft("opencode", "┃\n┃\n┃  continuation", 3, 0, True))
        self.assertTrue(has_draft("opencode", "┃  draft\n┃\n┃", 3, 2, True))
        self.assertTrue(has_draft("codex", "› draft\n \n", 0, 1, True))
        self.assertFalse(has_draft("codex", "›\n────────\n  footer", 2, 0, True))
        self.assertFalse(has_draft("agy", "> \n? for shortcuts", 2, 0, True))
        self.assertFalse(has_draft("codex", "READY\n\n", 0, 1, True))
        # Codex removes its dim suggestion on the first keypress, including Space.
        self.assertTrue(has_draft("codex", "──────────\n\033[1m›\033[0m         \n──────────", 2, 1, True))
        # OpenCode paints typed spaces in the editor's text colour.
        raw = "  ┃  \033[38;2;238;238;238m   \033[39m    "
        self.assertTrue(has_draft("opencode", raw, 5, 0, True))

    def test_claude_native_nonbreaking_padding_with_hidden_cursor(self):
        def editor(body):
            grid = "────────\n\033[39m❯\xa0" + body + "\n────────\n"
            return has_draft("claude", grid, 2, 1, False)
        self.assertFalse(editor("\033[7m \033[0m"))
        self.assertTrue(editor("\033[7mu\033[0mnsent"))
        self.assertTrue(editor("unsent\033[7m \033[0m"))
        self.assertTrue(editor("\033[7m \033[0m\n  第二行"))
        self.assertTrue(editor("\033[7m \033[0m\n     "))


if __name__ == "__main__":
    unittest.main()
