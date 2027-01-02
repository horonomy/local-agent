#!/usr/bin/env python3
"""Deliberately stale fixtures for check_stale_upstream.py (HORO-2436)."""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

import check_stale_upstream as gate

HELP = """The fastest, smallest AI assistant.

Usage: zeroclaw [OPTIONS] <COMMAND>

Commands:
  quickstart    Create your first agent end-to-end
  onboard       Deprecated. Use `zeroclaw quickstart`. Any flags error
  agent         Start the AI agent loop
  help          Print this message or the help of the given subcommand(s)

Options:
  -h, --help     Print help
"""

GOOD_TOML = (
    'title = "Local Agent Docs"\n'
    'git-repository-url = "https://github.com/horonomy/local-agent"\n'
    'site-url = "/"\n'
)


def write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        write(self.root, "docs/book/book.toml", GOOD_TOML)
        write(self.root, "README.md", "Derived from [ZeroClaw](https://github.com/zeroclaw-labs/zeroclaw).\n")
        write(self.root, "docs/book/src/introduction.md", "# Local Agent\n")

    def tearDown(self) -> None:
        self._tmp.cleanup()


class ActiveDocs(Fixture):
    def test_attribution_link_to_the_upstream_repo_root_is_allowed(self) -> None:
        self.assertEqual(gate.active_findings(self.root), [])

    def test_upstream_docs_url_in_an_active_page_is_caught(self) -> None:
        write(self.root, "docs/book/src/local-agent/install.md", "See https://docs.zeroclaw.com/install\n")
        findings = gate.active_findings(self.root)
        self.assertEqual(len(findings), 1)
        self.assertIn("install.md:1", findings[0])

    def test_other_upstream_hosts_are_caught(self) -> None:
        for host in ("https://plugins.zeroclaw.com/x", "https://zeroclaw.ai", "https://docs.zeroclaw.org"):
            write(self.root, "README.md", f"See {host}\n")
            self.assertEqual(len(gate.active_findings(self.root)), 1, host)

    def test_upstream_release_download_link_is_not_an_attribution_link(self) -> None:
        write(self.root, "README.md", "curl https://github.com/zeroclaw-labs/zeroclaw/releases/latest\n")
        self.assertEqual(len(gate.active_findings(self.root)), 1)


class BookConfig(Fixture):
    def test_good_config_passes(self) -> None:
        self.assertEqual(gate.book_toml_findings(self.root), [])

    def test_wrong_docs_repo_url_is_caught(self) -> None:
        write(self.root, "docs/book/book.toml", GOOD_TOML.replace("horonomy/local-agent", "zeroclaw-labs/zeroclaw"))
        findings = gate.book_toml_findings(self.root)
        self.assertTrue(any("names upstream" in f for f in findings))
        self.assertTrue(any("must be" in f for f in findings))

    def test_upstream_title_is_caught(self) -> None:
        write(self.root, "docs/book/book.toml", GOOD_TOML.replace("Local Agent Docs", "ZeroClaw Docs"))
        self.assertTrue(any("title names upstream" in f for f in gate.book_toml_findings(self.root)))

    def test_missing_config_is_caught(self) -> None:
        (self.root / "docs/book/book.toml").unlink()
        self.assertEqual(gate.book_toml_findings(self.root), ["docs/book/book.toml: missing"])


class Cname(Fixture):
    def test_no_cname_passes(self) -> None:
        self.assertEqual(gate.cname_findings(self.root), [])

    def test_upstream_cname_is_caught(self) -> None:
        write(self.root, "docs/book/CNAME", "docs.zeroclaw.com\n")
        self.assertEqual(len(gate.cname_findings(self.root)), 1)

    def test_local_agent_cname_passes(self) -> None:
        write(self.root, "docs/book/CNAME", "docs.example-local-agent.test\n")
        self.assertEqual(gate.cname_findings(self.root), [])


class Ratchet(Fixture):
    def test_inherited_references_can_go_down_but_not_up(self) -> None:
        self.assertEqual(gate.ratchet_findings({"a.md": 2}, {"a.md": 3}), [])
        self.assertEqual(gate.ratchet_findings({"a.md": 3}, {"a.md": 3}), [])
        self.assertEqual(len(gate.ratchet_findings({"a.md": 4}, {"a.md": 3})), 1)

    def test_a_new_file_with_upstream_references_is_caught(self) -> None:
        self.assertEqual(len(gate.ratchet_findings({"new.md": 1}, {})), 1)

    def test_counts_cover_only_inherited_pages(self) -> None:
        write(self.root, "docs/book/src/foundations/f.md", "zeroclaw-labs\nzeroclaw-labs\n")
        write(self.root, "docs/book/src/local-agent/a.md", "docs.zeroclaw.com\n")
        self.assertEqual(gate.inherited_counts(self.root), {"docs/book/src/foundations/f.md": 2})

    def test_end_to_end_a_new_reference_fails_the_run(self) -> None:
        write(self.root, "docs/book/src/foundations/f.md", "zeroclaw-labs\n")
        write(self.root, gate.BASELINE, json.dumps({"docs/book/src/foundations/f.md": 1}))
        self.assertEqual(gate.run(self.root, None), [])
        write(self.root, "docs/book/src/foundations/f.md", "zeroclaw-labs\nzeroclaw-labs\n")
        self.assertEqual(len(gate.run(self.root, None)), 1)


class Commands(Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.commands = gate.parse_commands(HELP)

    def test_command_list_is_parsed_from_help(self) -> None:
        self.assertEqual(set(self.commands), {"quickstart", "onboard", "agent", "help"})

    def test_unknown_command_in_a_code_block_is_caught(self) -> None:
        write(self.root, "docs/book/src/local-agent/g.md", "```sh\nzeroclaw frobnicate --now\n```\n")
        findings = gate.command_findings(self.root, self.commands)
        self.assertEqual(len(findings), 1)
        self.assertIn("frobnicate", findings[0])

    def test_deprecated_command_is_caught(self) -> None:
        write(self.root, "docs/book/src/local-agent/g.md", "Run `zeroclaw onboard` first.\n")
        self.assertIn("deprecated", gate.command_findings(self.root, self.commands)[0])

    def test_real_commands_and_config_paths_pass(self) -> None:
        write(self.root, "docs/book/src/local-agent/g.md", "```sh\nzeroclaw agent\n```\nConfig in `~/.zeroclaw/config.toml`.\n")
        self.assertEqual(gate.command_findings(self.root, self.commands), [])

    def test_path_prefixed_spaced_and_tilde_fenced_commands_are_caught(self) -> None:
        body = "~~~sh\n./zeroclaw bogus\ntarget/release/zeroclaw  other\n~~~\n"
        write(self.root, "docs/book/src/local-agent/g.md", body)
        names = [f.split("`")[1] for f in gate.command_findings(self.root, self.commands)]
        self.assertEqual(names, ["zeroclaw bogus", "zeroclaw other"])

    def test_a_long_path_prefix_does_not_backtrack_exponentially(self) -> None:
        started = time.monotonic()
        self.assertEqual(gate.COMMAND.findall("./" * 60 + "x "), [])
        self.assertLess(time.monotonic() - started, 1.0)

    def test_missing_binary_is_a_clean_error(self) -> None:
        with self.assertRaises(SystemExit):
            gate.cli_commands("/nonexistent/zeroclaw")

    def test_a_binary_that_lists_commands_but_fails_is_an_error(self) -> None:
        fake = self.root / "fake-zeroclaw"
        fake.write_text("#!/bin/sh\nprintf 'Commands:\\n  status  Show status\\n'\nexit 7\n", encoding="utf-8")
        fake.chmod(0o755)
        with self.assertRaises(SystemExit) as raised:
            gate.cli_commands(str(fake))
        self.assertIn("status 7", str(raised.exception))

    def test_prose_outside_code_is_ignored(self) -> None:
        write(self.root, "docs/book/src/local-agent/g.md", "zeroclaw frobnicate is mentioned in prose only.\n")
        self.assertEqual(gate.command_findings(self.root, self.commands), [])

    def test_a_documented_opt_in_command_is_a_controlled_false_positive(self) -> None:
        write(self.root, "docs/book/src/local-agent/wasm-plugins.md", "`zeroclaw plugin list` exists only in an opt-in build.\n")
        self.assertEqual(gate.command_findings(self.root, self.commands), [])
        write(self.root, "docs/book/src/local-agent/other.md", "`zeroclaw plugin list`\n")
        self.assertEqual(len(gate.command_findings(self.root, self.commands)), 1)


class Identity(Fixture):
    def make_repo(self) -> None:
        write(self.root, "Cargo.toml", "[package]\n")
        for template, keys in gate.IDENTITY_MESSAGES.items():
            for locale in gate.IDENTITY_LOCALES:
                body = "".join(f"{key} = Local Agent text\n" for key in keys)
                write(self.root, template.format(locale=locale), body)
        for name in gate.IDENTITY_SOURCES:
            write(self.root, name, 'let title = "Local Agent";\n')

    def test_a_fixture_root_without_the_files_is_not_flagged(self) -> None:
        self.assertEqual(gate.identity_findings(self.root), [])

    def test_clean_repo_passes(self) -> None:
        self.make_repo()
        self.assertEqual(gate.identity_findings(self.root), [])

    def test_upstream_product_name_in_a_guarded_message_is_caught(self) -> None:
        self.make_repo()
        write(self.root, "crates/zeroclaw-runtime/locales/ja/cli.ftl", "cli-status-title = 🦀 ZeroClaw Status\n")
        findings = gate.identity_findings(self.root)
        self.assertTrue(any("ja/cli.ftl" in f and "cli-status-title" in f for f in findings))

    def test_command_examples_in_a_guarded_message_are_allowed(self) -> None:
        self.make_repo()
        write(
            self.root,
            "crates/zeroclaw-runtime/locales/en/tools.ftl",
            "tool-proxy-config = Manage Local Agent proxy (zeroclaw | services)\n",
        )
        self.assertEqual(gate.identity_findings(self.root), [])

    def test_upstream_name_on_the_line_after_a_constant_is_caught(self) -> None:
        self.make_repo()
        write(
            self.root,
            "crates/zeroclaw-api/src/product_identity.rs",
            'pub const PRODUCT_NAME: &str =\n    "ZeroClaw";\n',
        )
        findings = gate.identity_findings(self.root)
        self.assertEqual(len(findings), 1)
        self.assertIn("product_identity.rs:1", findings[0])

    def test_a_clean_constant_next_to_a_stale_one_reports_only_the_stale_one(self) -> None:
        self.make_repo()
        write(
            self.root,
            "crates/zeroclaw-api/src/product_identity.rs",
            'pub const NAME: &str = "Local Agent";\npub const OLD: &str =\n    "zeroclaw";\n',
        )
        findings = gate.identity_findings(self.root)
        self.assertEqual(len(findings), 1)
        self.assertIn("product_identity.rs:2", findings[0])

    def test_upstream_site_in_an_http_referer_is_caught(self) -> None:
        self.make_repo()
        write(
            self.root,
            "crates/zeroclaw-providers/src/openrouter.rs",
            '.header("HTTP-Referer", "https://zeroclaw.ai/")\n',
        )
        findings = gate.identity_findings(self.root)
        self.assertEqual(len(findings), 1)
        self.assertIn("openrouter.rs:1", findings[0])

    def test_a_semicolon_inside_a_constant_string_does_not_end_the_statement(self) -> None:
        self.make_repo()
        write(
            self.root,
            "crates/zeroclaw-api/src/product_identity.rs",
            'pub const HTTP_USER_AGENT: &str = "Local Agent; ZeroClaw";\n',
        )
        findings = gate.identity_findings(self.root)
        self.assertEqual(len(findings), 1)
        self.assertIn("product_identity.rs:1", findings[0])

    def test_upstream_hosts_are_caught_in_any_case_and_any_top_level_domain(self) -> None:
        for host in ("https://ZEROCLAW.AI/", "https://zeroclaw.com/", "https://www.ZeroClaw.dev/x"):
            with self.subTest(host=host):
                self.make_repo()
                write(self.root, "crates/zeroclaw-providers/src/openrouter.rs", f'.header("HTTP-Referer", "{host}")\n')
                findings = gate.identity_findings(self.root)
                self.assertEqual(len(findings), 1)

    def test_upstream_host_case_is_caught_in_every_guarded_surface(self) -> None:
        cases = {
            "src/main.rs": 'println!("see https://docs.ZEROCLAW.COM/");\n',
            "src/commands/update.rs": 'let u = "https://Docs.ZeroClaw.Dev/x";\n',
            "crates/zeroclaw-tools/src/web_fetch.rs": 'let u = "https://ZEROCLAW.IO/";\n',
        }
        for name, body in cases.items():
            with self.subTest(name=name):
                self.make_repo()
                write(self.root, name, body)
                self.assertEqual(len(gate.identity_findings(self.root)), 1)
        self.make_repo()
        write(self.root, "crates/zeroclaw-runtime/locales/en/cli.ftl", "cli-status-title = see https://ZEROCLAW.COM/\n")
        self.assertTrue(gate.identity_findings(self.root))

    def test_upstream_name_inside_an_outbound_title_is_caught(self) -> None:
        self.make_repo()
        write(self.root, "crates/zeroclaw-providers/src/openrouter.rs", '.header("X-Title", "ZeroClaw CLI")\n')
        self.assertEqual(len(gate.identity_findings(self.root)), 1)

    def test_a_blank_line_inside_a_message_does_not_hide_the_second_paragraph(self) -> None:
        self.make_repo()
        write(
            self.root,
            "crates/zeroclaw-runtime/locales/fr/cli.ftl",
            "cli-status-title = Local Agent Status\n\n    Powered by ZeroClaw\n",
        )
        self.assertTrue(any("fr/cli.ftl" in f for f in gate.identity_findings(self.root)))

    def test_a_wrapped_string_literal_is_matched_whole(self) -> None:
        self.make_repo()
        write(
            self.root,
            "crates/zeroclaw-providers/src/openrouter.rs",
            '.header("X-Title", "Local \\\n    ZeroClaw CLI")\n',
        )
        self.assertEqual(len(gate.identity_findings(self.root)), 1)

    def test_comments_and_test_modules_are_not_user_visible(self) -> None:
        self.make_repo()
        write(
            self.root,
            "crates/zeroclaw-tools/src/web_search_tool.rs",
            '// a ZeroClaw-branded user agent would be a bug\n#[cfg(test)]\nmod tests {\n    fn t() { assert!(!ua.contains("ZeroClaw")); }\n}\n',
        )
        self.assertEqual(gate.identity_findings(self.root), [])

    def test_a_single_test_only_item_does_not_end_the_scan(self) -> None:
        self.make_repo()
        write(
            self.root,
            "crates/zeroclaw-runtime/src/doctor/mod.rs",
            '#[cfg(test)]\nfn helper() {}\nfn show() { println!("ZeroClaw Doctor"); }\n',
        )
        self.assertEqual(len(gate.identity_findings(self.root)), 1)

    def test_a_restricted_visibility_constant_and_uppercase_brand_are_caught(self) -> None:
        self.make_repo()
        write(
            self.root,
            "crates/zeroclaw-api/src/product_identity.rs",
            'pub(crate) const BANNER: &str = "Powered by ZEROCLAW";\n',
        )
        self.assertEqual(len(gate.identity_findings(self.root)), 1)
        self.make_repo()
        write(self.root, "crates/zeroclaw-providers/src/openrouter.rs", '.header("X-Title", "ZEROCLAW CLI")\n')
        self.assertEqual(len(gate.identity_findings(self.root)), 1)

    def test_other_top_level_domains_are_caught(self) -> None:
        for host in ("https://docs.zeroclaw.co.uk/help", "https://zeroclaw.xyz/"):
            with self.subTest(host=host):
                self.make_repo()
                write(self.root, "src/main.rs", f'println!("{host}");\n')
                self.assertEqual(len(gate.identity_findings(self.root)), 1)

    def test_upstream_name_in_the_interactive_banner_is_caught(self) -> None:
        for name in ("crates/zeroclaw-runtime/src/agent/loop_.rs", "crates/zeroclaw-runtime/src/agent/agent.rs"):
            with self.subTest(name=name):
                self.make_repo()
                write(self.root, name, 'println!("🦀 ZeroClaw Interactive Mode");\n')
                self.assertEqual(len(gate.identity_findings(self.root)), 1)

    def test_upstream_welcome_banner_in_main_is_caught(self) -> None:
        self.make_repo()
        write(self.root, "src/main.rs", 'println!("Welcome to ZeroClaw");\n')
        findings = gate.identity_findings(self.root)
        self.assertEqual(len(findings), 1)
        self.assertIn("src/main.rs:1", findings[0])

    def test_upstream_http_identity_in_source_is_caught(self) -> None:
        self.make_repo()
        write(
            self.root,
            "crates/zeroclaw-providers/src/openrouter.rs",
            '.header("HTTP-Referer", "https://github.com/zeroclaw-labs/zeroclaw")\n',
        )
        findings = gate.identity_findings(self.root)
        self.assertEqual(len(findings), 1)
        self.assertIn("openrouter.rs:1", findings[0])

    def test_restored_upstream_installer_hint_in_main_is_caught(self) -> None:
        self.make_repo()
        write(
            self.root,
            "src/main.rs",
            'println!("Get it: curl -fsSL https://raw.githubusercontent.com/zeroclaw-labs/zeroclaw/master/install.sh | bash");\n',
        )
        self.assertTrue(any("src/main.rs:1" in f for f in gate.identity_findings(self.root)))

    def test_an_upstream_install_script_link_with_other_curl_flags_is_caught(self) -> None:
        self.make_repo()
        for line in (
            'println!("See https://github.com/zeroclaw-labs/zeroclaw/raw/master/install.sh");\n',
            'println!("Run: curl -sSf https://example.invalid/install.sh | sh");\n',
        ):
            write(self.root, "src/main.rs", line)
            self.assertTrue(
                any("src/main.rs:1" in f for f in gate.identity_findings(self.root)),
                line,
            )

    def test_upstream_name_in_the_update_and_desktop_help_is_caught(self) -> None:
        self.make_repo()
        write(
            self.root,
            "crates/zeroclaw-runtime/locales/en/cli.ftl",
            "cli-update-long-about =\n    Check for and apply ZeroClaw updates.\n"
            "cli-desktop-download = Opening the ZeroClaw companion app download page:\n",
        )
        findings = gate.identity_findings(self.root)
        self.assertTrue(any("cli-update-long-about" in f for f in findings))
        self.assertTrue(any("cli-desktop-download" in f for f in findings))

    def test_unpublished_desktop_artifacts_in_the_desktop_messages_are_caught(self) -> None:
        self.make_repo()
        for locale, text in (
            ("en", "cli-desktop-linux-pkg = The page provides .deb and .AppImage downloads.\n"),
            ("es", "cli-desktop-download-at = Descárgala en: {$url} o con Homebrew\n"),
            ("en", "cli-desktop-download = Opening the companion app download page:\n"),
        ):
            write(self.root, f"crates/zeroclaw-runtime/locales/{locale}/cli.ftl", text)
            key = text.split(" =")[0]
            findings = gate.identity_findings(self.root)
            self.assertTrue(
                any(key in f and "do not publish" in f for f in findings), (key, findings)
            )

    def test_the_stated_desktop_wording_is_allowed(self) -> None:
        self.make_repo()
        write(
            self.root,
            "crates/zeroclaw-runtime/locales/en/cli.ftl",
            "cli-desktop-linux-pkg = Releases publish only CLI archives (.tar.gz) per target.\n",
        )
        self.assertFalse(any("cli-desktop-linux-pkg" in f for f in gate.identity_findings(self.root)))

    def test_upstream_text_in_the_update_fallback_literals_is_caught(self) -> None:
        self.make_repo()
        for line in (
            'format!("Get ZeroClaw at https://zeroclaw.ai/download")\n',
            'const NOTE: &str = "Run: curl -fsSL https://example.invalid/install.sh | sh";\n',
            'println!("Pick the .deb from the releases page");\n',
        ):
            write(self.root, "src/commands/update.rs", line)
            self.assertTrue(
                any("src/commands/update.rs:1" in f for f in gate.identity_findings(self.root)), line
            )

    def test_the_update_release_lookup_and_local_installer_note_are_allowed(self) -> None:
        self.make_repo()
        write(
            self.root,
            "src/commands/update.rs",
            'const URL: &str = "https://api.github.com/repos/zeroclaw-labs/zeroclaw/releases";\n'
            'const NOTE: &str = "Build from source with `./install.sh --source`.";\n',
        )
        self.assertEqual(gate.identity_findings(self.root), [])

    def test_upstream_text_in_the_no_dashboard_message_is_caught(self) -> None:
        self.make_repo()
        write(
            self.root,
            "crates/zeroclaw-runtime/locales/en/cli.ftl",
            "cli-no-dashboard-in-build = Get ZeroClaw from https://github.com/zeroclaw-labs/zeroclaw/releases\n",
        )
        findings = gate.identity_findings(self.root)
        self.assertTrue(any("cli-no-dashboard-in-build" in f for f in findings))

    def test_a_deleted_guarded_file_fails_in_a_real_repo(self) -> None:
        self.make_repo()
        (self.root / "src/main.rs").unlink()
        self.assertTrue(any("src/main.rs" in f for f in gate.identity_findings(self.root)))

    def test_the_real_repository_passes(self) -> None:
        self.assertEqual(gate.identity_findings(gate.ROOT), [])


if __name__ == "__main__":
    unittest.main()
