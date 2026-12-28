"""Offline input-field checks using the styles returned by tmux capture-pane."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
from prompt import codex_queue_hint, has_draft, submitted_line


class QueueHintTest(unittest.TestCase):
    def test_codex_with_theme_colours_paints_the_editor_instead_of_rules(self):
        padding = ' ' * 32
        colour = '\033[38;2;252;252;250m\033[48;2;64;62;64m'
        top = colour + padding + '\n\033[1m›\033[0m' + colour + ' '
        bottom = '\n' + padding + '\n\033[39m\033[49m  model\n  \033[1mtab\033[0m to queue message  \n'
        raw = top + 'hello' + bottom
        self.assertEqual(submitted_line('codex', raw, 1, True), 'hello')
        self.assertTrue(codex_queue_hint(raw, 1))
        self.assertTrue(has_draft('codex', raw, 2, 1, True))
        self.assertFalse(codex_queue_hint(raw.replace('to queue message', 'for help'), 1))
        multiline = top + '/new\n  details' + bottom
        self.assertFalse(submitted_line('codex', multiline, 1, True))
        self.assertTrue(codex_queue_hint(multiline, 2))
        self.assertFalse(codex_queue_hint(top + 'notes\n' + padding + '\n  tab to queue', 1))
        self.assertFalse(submitted_line('codex', top + 'hello\n\033[0m' + padding, 1, True))

    def test_full_and_compact_shortcut_below_editor(self):
        grid = "• Working\n──────────\n› 继续\n──────────\n  model\n  "
        for hint in ("tab to queue message", "tab to queue"):
            self.assertTrue(codex_queue_hint(grid + hint + "\n", 2))
        self.assertFalse(codex_queue_hint(grid + "? for shortcuts", 2))

    def test_hint_in_transcript_or_pasted_text_is_not_a_shortcut(self):
        self.assertFalse(codex_queue_hint("tab to queue\n────\n› hello\n────\n", 2))
        self.assertFalse(codex_queue_hint("› notes\n────\n  tab to queue", 2))
        self.assertFalse(codex_queue_hint("› notes\n  tab to queue", 0))
        self.assertFalse(codex_queue_hint("› notes\n────\n  tab to queue later", 0))


class DraftTest(unittest.TestCase):
    def test_codex_painted_decoration_still_needs_a_faint_hint(self):
        margin = "\033[48;5;9;38;5;99m   \033[38;5;50m⠠  \033[0m"
        hint = "\033[2m示例\033[22m"
        dot = "\033[38;5;50m⠠"
        def draft(content, border=margin):
            row = "\033[48;5;9;38;5;99m» " + content + "\033[0m"
            return has_draft("codex", "\n".join((border, row, border)), 2, 1, True)
        self.assertFalse(draft(hint + "   " + dot))
        self.assertTrue(draft("示例   " + dot))
        self.assertTrue(draft(dot))
        self.assertTrue(draft(hint + "⠠"))
        self.assertTrue(draft(hint + "   " + dot, ""))
        self.assertTrue(draft(hint + "   " + dot + "!"))
        prefix = "\033[48;5;9;38;5;99m»" + dot
        for text,expected in ((hint + dot,False),("未提交",True)):
            raw = "\n".join((margin,prefix+text,margin))
            self.assertEqual(has_draft("codex", raw, 2, 1, True),expected)

    def test_empty_enter_does_not_claim_the_first_title_from_a_hint(self):
        for kind, border, prefix, hint in (("codex", "────", "› ", "Ask Codex to do anything"),
                                            ("opencode", "  ┃", "  ┃  ", "Ask anything…")):
            grid = border+"\n"+prefix+"{}\n"+border
            self.assertEqual(submitted_line(kind, grid.format("\033[2m"+hint+"\033[0m"), 1, True), "")
            self.assertEqual(submitted_line(kind, grid.format(hint), 1, True), hint)
        self.assertEqual(submitted_line("agy", "header\n> draft\n  more\n? for shortcuts", 1, True), "")

    def test_empty_prompt_and_draft_to_either_side(self):
        for kind, prefix in (("claude", "❯ "), ("codex", "› "), ("agy", "> "),
                             ("opencode", "  ┃  "), ("opencode", " ┃ ")):
            x = len(prefix)
            with self.subTest(kind=kind, prefix=prefix):
                self.assertFalse(has_draft(kind, prefix.rstrip(), x, 0, True))
                for text in ("明天", "N", "?", "。", "🙂", "👩‍💻", "Ask anything"):
                    self.assertTrue(has_draft(kind, prefix + text, x, 0, True), text)
                    self.assertTrue(has_draft(kind, prefix + text, x + 1, 0, True), text)

    def test_dim_codex_hint_and_same_words_in_a_draft(self):
        prefix = "\033[1m›\033[0m "
        text = "Ask Codex to do anything"
        self.assertFalse(has_draft("codex", prefix + "\033[2m" + text, 2, 0, True))
        for style in ("", "\033[38;2;238;238;238m"):
            self.assertTrue(has_draft("codex", prefix + style + text, 2, 0, True))
        self.assertTrue(has_draft("codex", prefix + "\033[2mhint\033[0m!", 2, 0, True))

    def test_opencode_uses_style_and_position_as_well_as_hint_text(self):
        hint = "Ask anything… \"Fix broken tests\""
        for prefix in (" " * 17 + "┃  ", " ┃ "):
            x = len(prefix)
            for colour, draft in (("128;128;128", False), ("238;238;238", True)):
                row = prefix + "\033[38;2;" + colour + "m" + hint
                self.assertEqual(has_draft("opencode", row, x, 0, True), draft)
                self.assertTrue(has_draft("opencode", row, x + 1, 0, True))
        custom = "┃  \033[38;5;65m" + hint + "\033[0m\n┃\n┃  Build \033[38;5;65m·\033[0m Model"
        self.assertFalse(has_draft("opencode", custom, 3, 0, True))

    def test_empty_first_rows_and_empty_continuation(self):
        self.assertTrue(has_draft("codex", "›\n\n  continuation\n────────", 2, 0, True))
        self.assertTrue(has_draft("opencode", "┃\n┃\n┃  continuation", 3, 0, True))
        self.assertTrue(has_draft("opencode", "┃  draft\n┃\n┃", 3, 2, True))
        self.assertTrue(has_draft("codex", "› draft\n \n", 0, 1, True))
        self.assertFalse(has_draft("codex", "›\n────────\n  footer", 2, 0, True))
        self.assertFalse(has_draft("agy", "> \n? for shortcuts", 2, 0, True))
        self.assertFalse(has_draft("codex", "READY\n\n", 0, 1, True))

    def test_opencode_resumed_editor_keeps_the_model_footer(self):
        footer = "\n  ┃\n  ┃  Build · Fixture\n  ╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀"
        empty = "  ┃\n  ┃"
        self.assertFalse(has_draft("opencode", empty + footer, 5, 1, True))
        for more in ("  ?", "\n  ┃  draft", "\n  ┃\n  ┃  draft", "\n  ┃"):
            self.assertTrue(has_draft("opencode", empty + more + footer, 5, 1, True))

    def test_multiline_body_can_look_like_terminal_chrome(self):
        for text in ("? for shortcuts", "──────", "> ", "┃  "):
            body = f"──────────\n›\n  {text}\n──────────"
            self.assertTrue(has_draft("codex", body, 2, 1, True), text)
            body = f"──────────\n› previous\n  {text}\n──────────"
            self.assertTrue(has_draft("codex", body, 2+len(text), 2, True), text)

    def test_native_whitespace_drafts_with_cursor_at_start(self):
        # Codex removes its dim suggestion on the first keypress, including Space.
        self.assertTrue(has_draft("codex", "──────────\n\033[1m›\033[0m         \n──────────", 2, 1, True))
        # OpenCode paints typed spaces in the editor's text colour.
        raw = "  ┃  \033[38;2;238;238;238m   \033[39m    "
        self.assertTrue(has_draft("opencode", raw, 5, 0, True))

    def test_inverse_cursor(self):
        self.assertFalse(has_draft("claude", "❯ \033[7m \033[27m", 0, 0, False))
        self.assertTrue(has_draft("claude", "❯ \033[7m字\033[27m", 0, 0, False))
        self.assertTrue(has_draft("claude", "❯ \033[7mselected\033[27m", 0, 0, False))

    def test_claude_native_nonbreaking_padding_with_hidden_cursor(self):
        def editor(body):
            grid = "────────\n\033[39m❯\xa0" + body + "\n────────\n"
            return has_draft("claude", grid, 2, 1, False)
        self.assertFalse(editor("\033[7m \033[0m"))
        self.assertTrue(editor("\033[7mu\033[0mnsent"))
        self.assertTrue(editor("unsent\033[7m \033[0m"))
        self.assertTrue(editor("\033[7m \033[0m\n  第二行"))
        self.assertTrue(editor("\033[7m \033[0m\n"))
        self.assertTrue(editor("\033[7m \033[0m\n     "))
        for prefix in ("> ", "❯ ", "❯\xa0", "│  "):
            self.assertTrue(editor("正文\n  "+prefix+"\033[7m \033[0m"), prefix)


if __name__ == "__main__":
    unittest.main()
