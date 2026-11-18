#!/usr/bin/env bash
# Local Developer ID signing and notarization of the macOS release binary
# (HORO-2572 preparation). MVP releases do not use the inherited upstream
# Release Stable workflow, so this is the signing path for them.
#
#   sign_notarize_local.sh check
#       Read-only: reports whether a "Developer ID Application" identity and a
#       notarytool keychain profile exist. Writes nothing; with a profile it makes
#       one read-only `notarytool history` call to Apple. Exits non-zero naming
#       what is missing.
#   sign_notarize_local.sh sign <binary> <keychain-profile>
#       Signs <binary> in place (hardened runtime, secure timestamp), submits a
#       zip of it to Apple and waits, then verifies the signature.
#
# Credentials stay in the macOS keychain. Create the notary profile once with
#   xcrun notarytool store-credentials <profile> --apple-id <id> --team-id <team>
# which prompts for the app-specific password; it is never passed as an argument
# here. A bare executable cannot be stapled, so Gatekeeper checks the notarization
# ticket online on first launch.
set -euo pipefail

identity() {
  security find-identity -v -p codesigning | sed -n 's/.*"\(Developer ID Application: [^"]*\)".*/\1/p' | head -1
}

check() {
  local missing=0
  if [ -z "$(identity)" ]; then
    echo "missing: a 'Developer ID Application' signing identity in the keychain (an Apple Development identity cannot be notarized)" >&2
    missing=1
  fi
  if [ -n "${1:-}" ] && ! xcrun notarytool history --keychain-profile "$1" >/dev/null 2>&1; then
    echo "missing: a working notarytool keychain profile named '$1'" >&2
    missing=1
  fi
  [ "$missing" -eq 0 ] && echo "signing prerequisites present"
  return "$missing"
}

case "${1:-}" in
  check)
    check "${2:-}"
    ;;
  sign)
    binary="${2:?binary path}"
    profile="${3:?keychain profile}"
    check "$profile"
    id="$(identity)"
    work="$(mktemp -d)"
    trap 'rm -rf "$work"' EXIT
    codesign --force --options runtime --timestamp --sign "$id" "$binary"
    codesign --verify --strict --verbose=2 "$binary"
    ditto -c -k --keepParent "$binary" "$work/notarize.zip"
    result="$(xcrun notarytool submit "$work/notarize.zip" --keychain-profile "$profile" --wait --output-format json)"
    status="$(printf '%s' "$result" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("status",""))')"
    if [ "$status" != "Accepted" ]; then
      echo "notarization status: ${status:-unknown} (not Accepted)" >&2
      exit 1
    fi
    codesign -dv --verbose=2 "$binary" 2>&1 | grep -E 'Authority|TeamIdentifier|flags'
    ;;
  *)
    echo "usage: $0 check [profile] | sign <binary> <profile>" >&2
    exit 2
    ;;
esac
