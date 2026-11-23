#!/usr/bin/env bash
# Real-browser acceptance for the strict local `browser` profile (MVP4-N1,
# HORO-2403).
#
# Runs the ignored registry test against a real `agent-browser` CLI and Chrome,
# with loopback fixture pages served by the test itself. Nothing leaves the
# machine and no screenshot is taken. `agent-browser` must be on PATH (install
# with `npm install -g agent-browser`); the version used is printed first.
#
# Usage: scripts/local_agent/browser_acceptance.sh [cargo wrapper, default: cargo]
set -euo pipefail

root="$(cd "$(dirname "$0")/../.." && pwd)"
runner="${1:-cargo}"

command -v agent-browser >/dev/null || { echo "agent-browser is not on PATH" >&2; exit 2; }
agent-browser --version

cd "$root"
"$runner" test -p zeroclaw-runtime --features local-browser --lib \
  -- --ignored --exact tools::tests::browser_drives_a_real_agent_browser_through_the_registry --nocapture
