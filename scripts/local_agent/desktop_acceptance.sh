#!/usr/bin/env bash
# Real-window acceptance for `computer_use` and local capture (HORO-2572).
#
# Compiles the harmless fixture window and runs the ignored registry test
# against it. Needs a logged-in macOS desktop session where the process that
# launches this script holds Accessibility and Screen Recording permission.
# Nothing is requested or granted here; without them the test fails with the
# backend's PermissionMissing message.
#
# Usage: scripts/local_agent/desktop_acceptance.sh [cargo wrapper, default: cargo]
set -euo pipefail

root="$(cd "$(dirname "$0")/../.." && pwd)"
runner="${1:-cargo}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# A real app bundle, launched through LaunchServices by the test: an unbundled
# executable can raise its window but never becomes the active application, so
# keyboard input would go to whatever app the user had in front.
app="$work/LaGuiFixture.app"
mkdir -p "$app/Contents/MacOS"
# An explicit deployment target: the SDK default can be newer than the running
# OS, which makes LaunchServices refuse the bundle (error -10825).
swiftc -O -target "$(uname -m)-apple-macos13.0" -o "$app/Contents/MacOS/LaGuiFixture" "$root/scripts/local_agent/desktop_fixture/main.swift"
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>LaGuiFixture</string>
<key>CFBundleIdentifier</key><string>local.horonomy.la-gui-fixture</string>
<key>CFBundleName</key><string>LaGuiFixture</string>
<key>CFBundlePackageType</key><string>APPL</string>
</dict></plist>
PLIST
codesign --force --sign - "$app" >/dev/null 2>&1

cd "$root"
LA_GUI_FIXTURE="$app" LA_GUI_STATE="$work/state.txt" \
  "$runner" test -p zeroclaw-runtime --features local-desktop --lib \
  -- --ignored --exact tools::tests::computer_use_drives_a_real_window_through_the_registry --nocapture
