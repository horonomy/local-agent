#!/usr/bin/env python3
"""Fail when status text does not name the newest published MVP-x.y pre-release.

Runs in the Docs Style job of .github/workflows/ci.yml. Usage:
  scripts/ci/check_release_status.py [--tags MVP-1.0,MVP-4.0]
Without --tags the tags come from `gh release list`.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

FILES = ["README.md", "docs/book/src/introduction.md", "docs/book/src/local-agent/getting-started.md"]


def newest_tag(tags):
    versions = [tuple(map(int, m.groups())) for t in tags if (m := re.fullmatch(r"MVP-(\d+)\.(\d+)", t))]
    if not versions:
        sys.exit("no MVP-x.y tags found")
    return "MVP-%d.%d" % max(versions)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tags", help="comma-separated tag list (offline)")
    args = ap.parse_args()
    if args.tags:
        tags = args.tags.split(",")
    else:
        out = subprocess.run(
            ["gh", "release", "list", "--repo", "horonomy/local-agent", "--json", "tagName"],
            check=True, capture_output=True, text=True).stdout
        tags = [r["tagName"] for r in json.loads(out)]
    tag = newest_tag(tags)
    spaced = tag.replace("-", " ")
    bad = []
    for f in FILES:
        t = Path(f).read_text()
        if tag not in t and spaced not in t:
            print(f"{f}: does not name the newest release {tag}", file=sys.stderr)
            bad.append(f)
        elif re.search(re.escape(spaced) + r" is in development", t):
            print(f"{f}: says {spaced} is in development, but it is published", file=sys.stderr)
            bad.append(f)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
