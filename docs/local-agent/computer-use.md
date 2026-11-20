# Scoped desktop control (`computer_use`)

Status: guards, policy and config are tested with a fake backend. A native
macOS backend (CoreGraphics window query and event posting) is built under
`local-desktop` and was driven through the tool registry against a real window
on one machine (macOS 27.0.1, Apple silicon): activation, click, typing, a
refused non-allowlisted app and a local capture. Windows and Linux have no
backend: the tool answers with an explicit error and performs no input.

## What it is

A separate tool, `computer_use`, for click, type and key actions in one
allowlisted window. It is built only with the `local-desktop` feature and
registered only when `[computer_use] enabled = true` and `[tools].optional`
includes `computer_use` or `*`.

It is **not** the `browser` tool. The `browser` tool's legacy `computer_use`
backend (an HTTP sidecar on 127.0.0.1:8787 that is not in this repository) is
still refused by the strict local browser profile; this tool is the only
desktop-input surface for the local profile.

## Guards (enforced in-process, before any backend call)

- Empty `window_allowlist` denies every action.
- Each call names the target `app` (name or bundle id). The frontmost window
  must be that app and match an allowlist entry; a title substring is optional
  (`"Notes"`, `"com.apple.Notes"`, `"Notes::Meeting"`). `*` is rejected and a title part needs at least 3 characters. Prefer bundle ids: an app name or short title substring can match more windows than intended.
- Click coordinates must be inside that window's bounds.
- `max_actions_per_session` and `max_actions_per_minute` limit dispatches;
  each action has an `action_timeout_ms` deadline. A timeout or a cancelled
  call drops the backend future, which a backend must turn into killing any
  helper it started.
- Only a letter/digit, F1-F12 and a short list of named keys are accepted (no modifiers, chords or system keys); typed text
  is limited to 500 characters, rejects control, private-use, invisible
  formatting and noncharacter code points (other unassigned code points are not
  screened), and never appears in results, errors or debug
  output.
- Screenshots are out of scope here and answer "use the capture tool".

## Policy

Capability `Desktop`: `computer_use` needs its own entry in `allowed_tools`; a
wildcard or a listed `browser` grants nothing. The policy gate treats it as an
Ask on **every** call regardless of `always_ask`, and the approval ticket is
bound to that call's arguments and is single use. Read-only autonomy denies it.

## Config

```toml
[computer_use]
enabled = false            # default
window_allowlist = []      # empty = deny everything
max_actions_per_session = 20
max_actions_per_minute = 10
action_timeout_ms = 5000
```

## Known limits

- The session and rate budgets live in the tool instance; every tool-registry
  rebuild (each agent build and each channel turn) starts a fresh budget.
- Typed text is kept out of this tool's results and errors, of turn-loop and
  approval-gate argument logs, of observer events (channel notices, OTel) and
  of SOP step records; the `text` argument is replaced by `[redacted]`. It is
  still part of the call arguments themselves, which approval prompts and
  transcripts may carry, and other logging paths were not checked
  exhaustively.

- The window check and the dispatch are separate backend calls. The macOS
  backend re-checks, just before a click, that the application that was active
  is still active and that the top-most window at the click point belongs to it.
  While typing it re-checks every few characters and stops if the active
  application changed. These re-checks compare with the application that was
  active when the action began, not with the allowlist entry. `press_key` has no
  check at dispatch, and a click that times out may still be delivered.
  Characters already typed cannot be recalled, and other platforms do not
  re-check.
- Posted events carry no modifier flags, so a key the user holds does not
  combine with the agent's input.
- The Ask is enforced by the local policy engine. A remote policy authority is
  not verified to preserve it.

## Owner-only actions

- macOS needs Accessibility consent (System Settings, Privacy & Security) for
  the process that launches the binary. ZeroClaw only reads that state
  (`AXIsProcessTrusted`); it never requests, grants or scripts it, and without
  it every action fails with a permission message and sends no event.
- The macOS backend reports no bundle id, so allowlist entries given as bundle
  ids never match; use the app name. The window title is empty without Screen
  Recording consent, so an `App::Title` entry then fails closed.
- The window to act on is the front-most window of the application that
  reports itself active through the Accessibility API. If none does, the call
  fails instead of guessing.
- Run the real-window check with `scripts/local_agent/desktop_acceptance.sh`
  in a logged-in desktop session. It is an ignored test, not part of CI.
- Windows and Linux have no backend and report "unsupported on this OS".
