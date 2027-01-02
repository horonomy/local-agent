# Browser, desktop control and capture

These are opt-in Local Agent capabilities, shipped since MVP 4.0 in the B feature set `local-agent-minimal,local-browser,local-desktop` (the MVP-4.0 and MVP-5.0 artifacts and the MVP-6.0 B candidates RC7 to RC10). For MVP 6.0 they are deferred: the shipped distribution is profile A (`local-agent-minimal`, RC11-A) and does not include them, and B can still be built from source. They are separate Cargo features from the `local-agent-minimal` base profile and are not in the upstream default build. They are disabled until configured and granted. Only `computer_use` and `capture` on macOS have been exercised against a real window; nothing has been run against a real browser session (see [Not verified](#not-verified)).

| Capability | Tool | Build feature | Config section |
|---|---|---|---|
| Browser automation | `browser` | `local-browser` | `[browser]` |
| Scoped desktop input | `computer_use` | `local-desktop` | `[computer_use]` |
| Screenshot and recording | `capture` | `local-desktop` | `[capture]` |

`local-browser` and `local-desktop` are Cargo features, not runtime switches. They are not part of `default` or `local-agent-minimal` themselves; the distribution is built with both added to `local-agent-minimal`. They compile only their own tool, not the `tools-external` egress adapters.

## Enable a tool

Three independent gates must all open. A missing one leaves the tool unregistered or denied.

1. Build feature (above).
2. Config switch and tool selection:
   - `browser`: `[browser] automation_enabled = true` and `browser` selected by `[tools] optional` (`"*"`, the default, or an explicit `"browser"`).
   - `computer_use`: `[computer_use] enabled = true` and `computer_use` in `[tools] optional`.
   - `capture`: `[capture] enabled = true` and `capture` in `[tools] optional`.
3. A grant in the agent's risk profile. `browser`, `computer_use` and `capture` each need their own name in `allowed_tools`. A `"*"` entry or an empty list never grants them.

```toml
[tools]
optional = ["browser", "computer_use", "capture"]

[browser]
automation_enabled = true
allowed_domains = ["docs.example.org"]

[computer_use]
enabled = true
window_allowlist = ["com.apple.Notes"]

[capture]
enabled = true

[agents.assistant]
risk_profile = "assistant"

[risk_profiles.assistant]
level = "supervised"
allowed_tools = ["browser", "computer_use", "capture"]
```

`[browser] enabled` is a different switch: it gates only the separate `browser_open` tool, which is not compiled by `local-browser`. `automation_enabled` is what registers `browser`, and it defaults to false.

The `browser` tool is not in the default auto-approve list, so its calls reach the approval gate unless a risk profile lists it in `auto_approve`.

## Browser: isolated profile and URL guard

When the build has `local-browser` and not `tools-external`, `browser` runs under the strict local profile:

- **Agent-owned profile.** The browser profile lives at `<data_dir>/browser-profile/<agent>`, created with mode 0700. No config key selects another directory. Paths that are relative, contain `..`, are a symlink, or sit inside a well-known browser profile directory (Chrome, Chromium, Brave, Edge, Firefox, Vivaldi, Opera and similar) are refused, so the tool cannot use your own cookies or logged-in sessions.
- **Scrubbed child environment.** The `agent-browser` child receives only an allowlist of environment variables (for example `PATH`, `HOME`, `LANG`), a per-profile session name and an empty agent-browser config.
- **Domain allowlist.** `[browser] allowed_domains` must name hosts (exact or subdomain match). `*` grants nothing, so an empty list denies every `open`. Only `http://` and `https://` URLs are accepted; `file://` and URLs with a username or password are refused.
- **Private and loopback hosts.** A private or local host is reachable only if it is listed in `allowed_private_hosts`, and under the local profile a bare host entry is not enough: pin each port with a `host:port` entry such as `127.0.0.1:8080`. A URL-form entry fails closed.
- **No production sign-in pages.** Hosts and paths that look like identity-provider sign-in pages (for example `login`, `sso`, `oauth` labels or `/signin` paths) are refused even if allow-listed. Private and local hosts (loopback and private-network addresses) are exempt from this check; they are governed by `allowed_private_hosts` instead.
- **No password entry.** `fill` and `type` against a selector that contains `password`, `passwd` or `passcode` are refused.
- **Backend.** Only `backend = "agent_browser"` works. `computer_use` and `auto` are refused, and the browser's own legacy `computer_use` sidecar is not reachable. The `agent-browser` CLI must be installed separately (`npm install -g agent-browser`).
- **Page URL re-check.** Before and after every action the tool reads the page URL (`get url`) and applies the same rules as `open`. A page outside the allowed set is replaced with `about:blank` and the model gets a denial that names only the host. If the reset cannot be confirmed, the browser is closed and the session refuses everything except an allowed `open`. One guarded action runs at a time, with a 90 second overall deadline and a 60 second per-command timeout.
- **Screenshots are path-only.** No image is attached to the model request unless `[capture] attach_images_to_provider = true` (see below). The saved file is written under the workspace, which may be git-tracked.

### Residual limits

- The URL guard never resolves DNS. An allow-listed public name that resolves or is rebound to a loopback or private address is not caught.
- The guard checks the top-level page URL around each action. A page can load subresources from other hosts, and a navigation is detected only after the action finishes. No request-level filtering was found in the code.
- The login-page and password checks are heuristics on host labels, paths and selector text. They do not see what a page's fields really are.
- Allow-listing a domain trusts everything that domain serves, including content that tries to instruct the agent.
- The rust-native WebDriver backend is not built (the `browser-native` feature and its `fantoccini` dependency were removed, HORO-3177); `browser.backend = "rust_native"` reports it is unavailable.
- If a build enables both `local-browser` and `tools-external`, the strict profile is off.

## computer_use: scoped desktop input

`computer_use` clicks, types and presses keys in one allowlisted window. Guards run in-process before any backend call:

- `window_allowlist` entries are `"App"`, `"bundle.id"` or `"App::title"`. An empty list denies every action; `*` is rejected and a title part needs at least 3 characters. Prefer bundle ids.
- Each call names the target app; the frontmost window must match an allowlist entry and click coordinates must be inside it.
- Keys: one letter or digit, F1 to F12, or `enter`, `return`, `tab`, `escape`, `space`, `backspace`, `delete`, the arrow keys, `home`, `end`, `pageup`, `pagedown`. No modifiers, chords or system keys.
- Typed text is limited to 500 characters and is replaced by `[redacted]` in this tool's results, errors and the logs the code redacts.
- Limits: `max_actions_per_session` (default 20, 1 to 1000), `max_actions_per_minute` (default 10, 1 to 600), `action_timeout_ms` (default 5000, 100 to 60000).
- **Every call is an Ask**, even under Full autonomy and with an empty `always_ask`. The approval is bound to that call's arguments and single use. Config cannot remove this for `computer_use` or `capture`.

**macOS has a native backend; other systems do not.** On macOS the backend uses CoreGraphics for window discovery and input. It needs Accessibility consent for the process that launches the binary; without it every action fails with a permission message and sends no event. Elsewhere the tool returns an explicit error and performs no input. The backend reports no bundle id (use the app name in the allowlist), and the window title is empty without Screen Recording consent.

Owner actions, never performed by the agent: macOS Accessibility consent (System Settings, Privacy & Security). Local Agent only reads that state and never requests, grants or scripts it.

## capture: screenshots and recordings

`capture` takes one screenshot or short recording of one window (numeric `window_id`) or region (`"x,y,width,height"`). There is no full-screen capture. Recording runs the OS `screencapture` command on demand.

```toml
[capture]
enabled = true
retention_ttl_secs = 3600
max_recording_secs = 60
max_total_bytes = 536870912
delete_on_session_end = false
attach_images_to_provider = false
```

- **Local only.** Files are stored under `<data_dir>/captures/` (directory 0700, files 0600, never a symlink) and never in the workspace. The tool refuses to start if the directory would sit inside or contain the workspace. There is no directory key, and unknown `[capture]` keys are rejected.
- **No content in output.** Results carry opaque ids and sizes, not paths or pixels.
- **Retention.** Captures older than `retention_ttl_secs` and the oldest captures beyond `max_total_bytes` are purged on `screenshot`, `record_start`, `record_stop`, `status` and `list`. `max_recording_secs` must be 1 to 300 and `max_total_bytes` at most 8 GiB.
- **Session end.** `delete_on_session_end` defaults to false. The tool registry is rebuilt per agent build and per channel turn, so turning it on can delete captures every turn.
- **Forced Ask.** Every `capture` action prompts the operator. A non-interactive session does not run an unapproved call.
- **No image attachment by default.** Screenshots from `capture`, `browser` and the legacy `screenshot` tool are attached to provider requests only when `attach_images_to_provider = true`. Recordings are never attached. Enabling it can send screen pixels to a remote provider; leave it off for remote providers unless you have decided otherwise.
- **No redaction.** The tool cannot blur anything. Do not select a window that shows secrets.
- **Other tools can read captures.** Under Full autonomy `shell`, `file_read` or `http_request` can still read or send files in the captures directory.

To delete everything, stop the agent and remove `<data_dir>/captures`, or `list` and `delete` ids. Time Machine local snapshots can keep deleted blocks until they thin out.

Owner actions: grant Screen Recording to the host binary (System Settings, Privacy & Security). macOS ties the consent to the binary's code signature, so a rebuilt or re-signed binary must be granted again. The tool checks consent without prompting and never grants it.

## Platform boundaries

| Capability | macOS (Apple silicon) | macOS (Intel) | Windows | Linux |
|---|---|---|---|---|
| `browser` (agent-browser) | Code paths exist; not run against a real browser here | Same | Code references `agent-browser.cmd`; not run | Not run |
| `computer_use` | Native backend; click, typing and refusal driven through the registry against a real window on one machine (macOS 27.0.1) | Same code; not run | No backend, reports unsupported | No backend, reports unsupported |
| `capture` | Uses `screencapture` and a Screen Recording preflight; tested with argv and fake backends only | Same code; not separately checked | Registers when enabled; preflight always reports not supported | Registers when enabled; preflight always reports not supported |

Apart from `computer_use` and a region screenshot on that one Apple-silicon machine, no capability in this table has been run against real hardware by these docs' authors. For everything else, "code exists and fake-backend tests pass" is the strongest claim the code supports.

## Not verified

- No real display capture: the `screencapture` flags (`-l`, `-R`, `-v`, `-V`), the Screen Recording preflight and the recording stop sequence are covered by argv and fake-backend tests, not by a real capture.
- No real browser run: the strict profile is tested with a fake `agent-browser` binary. A real `agent-browser` and Chrome session, the profile isolation they actually achieve, and the real output format of `get url` were not observed. The code accepts a plain string, `{"url": ...}` or `{"output": ...}`, and treats anything unreadable as a denial.
- Real desktop input was verified on one machine only, with Accessibility and Screen Recording already granted. The consent prompts themselves, other macOS versions, Intel, multiple displays and applications other than the test fixture were not exercised.
- The approval prompt UX for forced Asks was not exercised end to end; the policy decision is unit tested.
- A remote policy authority is not verified to preserve the forced Ask.
- Windows and Linux behavior is stated from code and has not been run.
- Redaction of typed text covers the paths named in the code; other logging paths were not checked exhaustively.
