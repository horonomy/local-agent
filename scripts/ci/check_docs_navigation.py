#!/usr/bin/env python3
"""Fail when an active Local Agent page is missing from the mdBook navigation (HORO-2436).

mdBook publishes only pages listed in SUMMARY.md, so an authored page under the active
scope that SUMMARY.md never links is silently unreachable. Inherited pages elsewhere in
docs/book/src are out of scope here; they are governed by the stale-upstream ratchet.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ACTIVE_DIRS = ("local-agent",)
SUMMARY_LINK = re.compile(r"\]\(\s*<?([^)>\s#]+)")


def linked_pages(src: Path) -> set[Path]:
    summary = src / "SUMMARY.md"
    pages = set()
    for target in SUMMARY_LINK.findall(summary.read_text(encoding="utf-8")):
        if "://" not in target:
            pages.add((src / target).resolve())
    return pages


def navigation_findings(src: Path) -> list[str]:
    if not (src / "SUMMARY.md").is_file():
        return [f"{src.as_posix()}/SUMMARY.md: missing"]
    linked = linked_pages(src)
    findings = []
    for directory in ACTIVE_DIRS:
        # A directory named like a page is not a page: count regular files only.
        pages = sorted(page for page in (src / directory).rglob("*.md") if page.is_file())
        if not pages:
            reason = "is empty of pages" if (src / directory).is_dir() else "is missing"
            findings.append(
                f"{directory}/: required active documentation directory {reason} under {src.as_posix()}; "
                "restore the Local Agent pages and link them from SUMMARY.md"
            )
        for page in pages:
            if page.resolve() not in linked:
                findings.append(f"{page.relative_to(src).as_posix()}: not linked from SUMMARY.md (navigation omission)")
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT / "docs/book/src")
    args = parser.parse_args()
    findings = navigation_findings(args.root)
    for finding in findings:
        print(finding, file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
