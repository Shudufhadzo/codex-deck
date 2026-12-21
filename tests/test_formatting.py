"""Formatting leaves terminal commands and preview destinations inert."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor"))

from rich.style import Style

from deck.formatting import _format, format_message


def styles(text, word):
    index = text.plain.index(word)
    return [
        Style.parse(span.style) for span in text.spans
        if span.start <= index < span.end
    ]


class FormattingTests(unittest.TestCase):
    def test_headings_lists_emphasis_and_inline_code(self):
        result = format_message(
            "## Release checks\n\n- **Install** the package\n  * Run \x60npm test\x60\n"
            "1. Check __output__\n2. Confirm \x60**literal**\x60"
        )
        self.assertEqual(
            result.plain,
            "Release checks\n\n• Install the package\n  • Run npm test\n"
            "1. Check output\n2. Confirm **literal**",
        )
        for word in ("Release", "Install", "output"):
            self.assertTrue(any(style.bold for style in styles(result, word)))
        self.assertTrue(any(style.bgcolor for style in styles(result, "npm test")))

    def test_fences_do_not_interpret_markdown_as_prose(self):
        code = 'def parse(value):\n    return "**text** # example", 42  # note'
        result = format_message("~~~python\n" + code + "\n~~~\n\n**Next**")
        self.assertEqual(result.plain, code + "\n\nNext")
        self.assertTrue(styles(result, "def")[-1].bold)
        self.assertTrue(styles(result, "# note")[-1].italic)
        self.assertNotEqual(styles(result, "text")[-1].color, styles(result, "42")[-1].color)
        self.assertTrue(styles(result, "Next")[-1].bold)
        diff = format_message("\x60\x60\x60diff\n+ valid\n- old\n\x60\x60\x60")
        self.assertEqual(diff.plain, "+ valid\n- old")
        self.assertNotEqual(styles(diff, "valid"), styles(diff, "old"))

    def test_file_and_web_destinations_are_visible_without_hyperlink_actions(self):
        path = "C:/Users/My Files/shot.png"
        url = "https://example.org/review/v1(test)?a=1"
        text = format_message(
            f"![Phone]({path}) [Docs]({url}) [Remove](javascript:run())\n"
            "\x1b]8;;https://example.org\x07raw\x1b]8;;\x07  [bold]literal[/bold]\x9d"
        )
        self.assertIn(f"Phone {path} Docs {url} Remove javascript:run()", text.plain)
        self.assertIn("[bold]literal[/bold]", text.plain)
        self.assertNotRegex(text.plain, r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
        self.assertTrue(all(Style.parse(span.style).link is None for span in text.spans))
        photo = format_message("![Sample](data:image/png;base64,AAEE)")
        self.assertIn("Ctrl+G", photo.plain)
        self.assertNotIn("AAEE", photo.plain)

    def test_partial_messages_and_unknown_fence_names(self):
        self.assertEqual(format_message("Wait for **res").plain, "Wait for **res")
        self.assertEqual(format_message("Wait for **result**").plain, "Wait for result")
        text = format_message("\x60\x60\x60../unknown.py:Lexer\n  # literal\n**partial**")
        self.assertEqual(text.plain, "  # literal\n**partial**")
        self.assertEqual(format_message("a__name__ = value").plain, "a__name__ = value")
        self.assertEqual(format_message("**Run \x60npm test\x60**").plain, "Run npm test")

    def test_malformed_and_dense_input_has_bounded_work_and_keeps_the_tail(self):
        for line in ("[a](", "**a", "\x60x\x60 ", "_[](", "a() + 42 "):
            with self.subTest(line=line):
                value = ("START " + line * 6000)[:16000] + " FINISH"
                result = format_message(value)
                self.assertTrue(result.plain.endswith(" FINISH"))
                self.assertNotIn("START", result.plain)
                self.assertLessEqual(len(result.spans), 515)

    def test_reuse_does_not_share_mutable_render_state(self):
        _format.cache_clear()
        first = format_message("**Version**")
        first.append(" bad")
        first.stylize("strike")
        second = format_message("**Version**")
        self.assertEqual(second.plain, "Version")
        self.assertFalse(any(style.strike for style in styles(second, "Version")))
        self.assertGreaterEqual(_format.cache_info().hits, 1)
        for i in range(100):
            format_message(f"Message {i}")
        self.assertLessEqual(_format.cache_info().currsize, 48)
