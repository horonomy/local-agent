"""Harness tests for first_use_journey.py: the helpers that read the checklist and the
verdict shape. No packaged binary or terminal is needed; the binary is exercised by running
the journey itself against an installed archive."""

from __future__ import annotations

import unittest

import first_use_journey as journey

CHECKLIST = """? Open a selector (Enter), or pick Create. Esc to quit.
  [✓] Model provider     — Ollama (alias: default, model: m)
> [✓] Risk profile       — preset: locked_down
  [ ] Memory             — not yet chosen
  ── Create agent (locked — fill every selector first)
"""


class CursorRowTests(unittest.TestCase):
    def test_reports_the_row_under_the_cursor(self) -> None:
        self.assertEqual(journey.cursor_row(CHECKLIST), "Risk profile")

    def test_uses_the_last_rendered_checklist(self) -> None:
        later = CHECKLIST.replace("> [✓] Risk profile", "  [✓] Risk profile").replace(
            "  [ ] Memory", "> [ ] Memory"
        )
        self.assertEqual(journey.cursor_row(CHECKLIST + later), "Memory")

    def test_no_cursor_row_is_none(self) -> None:
        self.assertIsNone(journey.cursor_row("Provider type |\n> OpenRouter\n"))


class AnsiTests(unittest.TestCase):
    def test_escape_sequences_are_removed_before_matching(self) -> None:
        raw = b"\x1b[1;1H> [\x1b[32m\xe2\x9c\x93\x1b[0m] Memory"
        self.assertEqual(
            journey.ANSI.sub(b"", raw).decode("utf8"), "> [✓] Memory"
        )


class VerdictTests(unittest.TestCase):
    def test_a_missing_binary_fails_instead_of_passing(self) -> None:
        with self.assertRaises(FileNotFoundError):
            journey.run_journey("/nonexistent/zeroclaw", 2.0)


if __name__ == "__main__":
    unittest.main()
