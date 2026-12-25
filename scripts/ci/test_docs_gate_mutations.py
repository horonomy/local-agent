#!/usr/bin/env python3
"""Mutation tests for the docs gates (MVP6-D2, HORO-2436).

Each defect is injected alone into a copy of a clean synthetic docs tree, and the real
gate script is run as a subprocess. The gate must exit non-zero and name the defect; the
clean tree must exit 0. No network, no real docs tree.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CI = Path(__file__).resolve().parent
STALE = CI / "check_stale_upstream.py"
LINKS = CI / "check_internal_docs_links.py"
NAV = CI / "check_docs_navigation.py"

TOML = (
    'title = "Local Agent Docs"\n'
    'git-repository-url = "https://github.com/horonomy/local-agent"\n'
    'site-url = "/"\n'
)
HELP = "Usage: zeroclaw <COMMAND>\n\nCommands:\n  agent   Start the agent\n  help    Print help\n"
ATTRIBUTION = "Derived from [ZeroClaw](https://github.com/zeroclaw-labs/zeroclaw).\n"


def clean_tree() -> dict[str, str]:
    return {
        "README.md": ATTRIBUTION,
        "docs/book/book.toml": TOML,
        "docs/book/src/introduction.md": "# Local Agent\n",
        "docs/book/src/SUMMARY.md": "- [Start](./local-agent/start.md)\n- [Upstream](./local-agent/upstream.md)\n",
        "docs/book/src/local-agent/start.md": "# Start\n\nRun `zeroclaw agent`. See [upstream](upstream.md).\n",
        "docs/book/src/local-agent/upstream.md": "# Upstream (historical)\n\n" + ATTRIBUTION,
    }


class Mutation(unittest.TestCase):
    def setUp(self) -> None:
        # A fresh, uniquely named fixture tree that is kept after the run so a failure can be
        # inspected; nothing here removes it.
        self.root = Path(tempfile.mkdtemp(prefix="local-agent-docs-gate-"))
        self.files = clean_tree()

    def materialize(self) -> None:
        for name, text in self.files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def run_all(self) -> dict[str, subprocess.CompletedProcess[str]]:
        self.materialize()
        binary = self.root / "fake-zeroclaw"
        binary.write_text(f"#!/bin/sh\nprintf '%s' '{HELP}'\n", encoding="utf-8")
        binary.chmod(0o755)
        src = self.root / "docs/book/src"

        def run(*cmd: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, *cmd], capture_output=True, text=True, timeout=30, check=False)

        return {
            "stale": run(str(STALE), "--root", str(self.root), "--binary", str(binary)),
            "links": run(str(LINKS), "--root", str(src)),
            "nav": run(str(NAV), "--root", str(src)),
        }

    def assert_caught(self, gate: str, needle: str) -> None:
        results = self.run_all()
        caught = results[gate]
        self.assertEqual(caught.returncode, 1, caught.stdout + caught.stderr)
        self.assertIn(needle, caught.stdout + caught.stderr)
        for other, result in results.items():
            if other != gate:
                self.assertEqual(result.returncode, 0, f"{other}: {result.stdout}{result.stderr}")

    def test_clean_tree_passes_every_gate(self) -> None:
        for gate, result in self.run_all().items():
            self.assertEqual(result.returncode, 0, f"{gate}: {result.stdout}{result.stderr}")

    def test_stale_command_is_caught(self) -> None:
        self.files["docs/book/src/local-agent/start.md"] += "\n```sh\nzeroclaw onboard-wizard\n```\n"
        self.assert_caught("stale", "`zeroclaw onboard-wizard` is not a command")

    def test_dead_link_is_caught(self) -> None:
        self.files["docs/book/src/local-agent/start.md"] += "\nSee [gone](removed-page.md).\n"
        self.assert_caught("links", "removed-page.md")

    def test_wrong_docs_url_is_caught(self) -> None:
        self.files["docs/book/src/local-agent/start.md"] += "\nDocs: https://docs.zeroclaw.com/start\n"
        self.assert_caught("stale", "upstream reference outside attribution")

    def test_wrong_repository_url_in_book_toml_is_caught(self) -> None:
        self.files["docs/book/book.toml"] = TOML.replace("horonomy/local-agent", "zeroclaw-labs/zeroclaw")
        self.assert_caught("stale", "git-repository-url")

    def test_misconfigured_cname_is_caught(self) -> None:
        self.files["docs/book/CNAME"] = "docs.zeroclaw.com\n"
        self.assert_caught("stale", "CNAME names an upstream domain")

    def test_navigation_omission_is_caught(self) -> None:
        self.files["docs/book/src/local-agent/orphan.md"] = "# Orphan\n"
        self.assert_caught("nav", "local-agent/orphan.md: not linked from SUMMARY.md")

    def drop_active_pages(self) -> None:
        # Keep SUMMARY.md and the links gate consistent so only the navigation gate can notice.
        self.files["docs/book/src/SUMMARY.md"] = "- [Home](./introduction.md)\n"
        del self.files["docs/book/src/local-agent/start.md"]
        del self.files["docs/book/src/local-agent/upstream.md"]

    def test_missing_active_directory_is_caught(self) -> None:
        self.drop_active_pages()
        self.assert_caught("nav", "local-agent/: required active documentation directory is missing")

    def test_empty_active_directory_is_caught(self) -> None:
        self.drop_active_pages()
        self.files["docs/book/src/local-agent/.gitkeep"] = ""
        self.assert_caught("nav", "local-agent/: required active documentation directory is empty of pages")

    def test_directory_named_like_a_page_is_not_a_page(self) -> None:
        # SUMMARY.md links ./local-agent/archive.md, but archive.md is an empty directory and the
        # active scope holds no Markdown file, so the navigation gate must still fail.
        self.drop_active_pages()
        self.files["docs/book/src/SUMMARY.md"] = "- [Archive](./local-agent/archive.md)\n"
        self.materialize()
        (self.root / "docs/book/src/local-agent/archive.md").mkdir(parents=True)
        nav = subprocess.run(
            [sys.executable, str(NAV), "--root", str(self.root / "docs/book/src")],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(nav.returncode, 1, nav.stdout + nav.stderr)
        self.assertIn("empty of pages", nav.stdout + nav.stderr)

    def test_attribution_in_history_context_is_not_flagged(self) -> None:
        self.files["docs/book/src/local-agent/upstream.md"] += "\nHistory: forked from [ZeroClaw](https://github.com/zeroclaw-labs/zeroclaw) in 2026.\n"
        self.files["README.md"] = ATTRIBUTION + "Also see [upstream](https://github.com/zeroclaw-labs/zeroclaw).\n"
        for gate, result in self.run_all().items():
            self.assertEqual(result.returncode, 0, f"{gate}: {result.stdout}{result.stderr}")

    def test_attribution_exemption_does_not_cover_other_upstream_urls(self) -> None:
        self.files["docs/book/src/local-agent/upstream.md"] += "\nInstall: https://github.com/zeroclaw-labs/zeroclaw/releases\n"
        self.assert_caught("stale", "upstream reference outside attribution")


if __name__ == "__main__":
    unittest.main()
