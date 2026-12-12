---
id: ADR-0002
title: Product-specific service identity, ownership checks and safe service-manager testing
date: 2026-12-04
status: accepted
relates-to:
  - HORO-2412
  - HORO-2375
  - docs/book/src/architecture/decisions/ADR-0001-upstream-foundation.md
  - crates/zeroclaw-runtime/src/service/mod.rs
---

# ADR-0002: Product-specific service identity, ownership checks and safe service-manager testing

- Ticket: HORO-2412; milestone: HORO-2375.
- Status: accepted by the founder on 2026-12-03. The minimal-profile refusal is in review (PR #152) and the standard-build identity scheme is staged; neither is on the integration branch at the time of writing (see Implementation status).

## Context

On 2026-12-03 a QA run of the Local Agent minimal binary, started with a temporary `HOME`, executed `service stop` and `service uninstall`. Both acted on the launchd label `com.zeroclaw.daemon`, which on that machine belonged to a different ZeroClaw-derived product. launchd restarted the unit, but another product's service had been stopped and unregistered by a Local Agent build.

The cause is inherited design. Every ZeroClaw-derived build names its service unit with the same product-agnostic identifiers (`com.zeroclaw.daemon`, `zeroclaw.service`, `/etc/init.d/zeroclaw`, the Windows task `ZeroClaw Daemon`; on Linux a named `zeroclaw-<suffix>` unit is derived from the config-directory name, but install stays default-only) and never checks who owns the unit it is about to stop, replace or remove.

## Decision

1. **The minimal profile has no service surface.** Every `service` subcommand, and `channel bind-telegram` (which restarts the managed daemon service), is refused before configuration is loaded and before any service manager is contacted. `status` reports "Service: none" for this profile and never queries the host. This supersedes the earlier choice to keep `service stop`, `uninstall`, `status` and `logs` reachable so a unit installed by a standard build could be removed with the minimal binary: that teardown path is exactly what acted on another product's unit.
2. **Standard builds use a product-specific identity.** The unit name is derived from a fixed product prefix and a short hash of the canonical config directory (macOS `com.horonomy.local-agent.<hash>`, systemd `local-agent-<hash>.service`, Windows `Local Agent <hash>`). The canonical path is resolved once, through symlinks, and the same string is written into the unit and used for every comparison. The same ownership checks and OpenRC refusal also cover every other code path that stops, restarts or reloads the managed service, notably the standard-build `channel bind-telegram` restart helper in `crates/zeroclaw-channels/src/orchestrator/mod.rs`, which today targets the shared label directly.
3. **Ownership is verified before any action that loads, starts, reloads, replaces or deletes a definition.** Both the loaded unit (`launchctl print gui/<uid>/<label>`, `systemctl --user show`, the Task Scheduler query) and the on-disk definition (LaunchAgent plist, unit file and drop-ins, scheduled-task definition) must be provably ours: the name is the derived name, it carries `--config-dir <canonical>` and it runs a service-runner subcommand. The check runs first, before the action and before any step that can itself launch or change the job (macOS plist load with `RunAtLoad`/`KeepAlive`, systemd `daemon-reload`); after loading, the build confirms the service manager holds the verified definition. This covers `start`, `stop`, `restart`, `uninstall` (including deletion of the on-disk file) and a replacing `install`, and applies whether or not a job is currently loaded. If a definition exists but is not provably ours, or the output cannot be parsed, the build refuses with a clear error and prints the manual command; it never falls back to "not found".
4. **Legacy names are never targeted.** `com.zeroclaw.daemon`, `zeroclaw.service`, `/etc/init.d/zeroclaw` and `ZeroClaw Daemon` may be read to print a notice ("exists, not managed by this build, may belong to another ZeroClaw-derived product") but are never stopped, unloaded, overwritten or deleted. There is no automatic adoption.
5. **OpenRC refuses every action** until it can be renamed per product: it uses system-wide paths shared by every derivative and the check above cannot tell products apart there. This is a capability gap and is reported as DEFERRED with an owner and trigger on HORO-2412, not as PASS.

## Why a temporary `HOME` is not isolation

A temporary `HOME` redirects files under the user's home directory. It does not redirect the service managers: the launchd `gui/<uid>` domain and the systemd user manager are per user, and OpenRC and Windows Task Scheduler are per machine. A command that talks to them acts on the real session whatever `HOME` is.

## Safe service-manager testing rules

- Tests of service code use an injected command runner (the `ServiceHost` seam planned for `crates/zeroclaw-runtime/src/service/host.rs` in PR 2; the file does not exist yet) that records commands and returns canned output. They never spawn `launchctl`, `systemctl`, `rc-service`, `schtasks` or PowerShell scheduled-task commands.
- Component tests that run a built binary put fake service managers, each writing a marker file, as the only executables on `PATH`, and assert that no marker exists after a refused command.
- A real service manager is exercised only in a disposable environment (a VM, a container with its own init, or a CI runner), never on a developer's or another product's session.
- QA briefs must not instruct a tester to run `service` subcommands against a host. A refusal check for the minimal profile uses the fake-manager test above, not the real host.
- Third-party services are never manipulated to test identity behaviour; use mocks or a disposable environment with a synthetic unit.

## Consequences

- After PR 3, units installed by older builds under the legacy names keep running untouched but are no longer managed by a new standard-build binary; until then a standard build still acts on those names. The PR 3 notice names the exact manual removal command.
- Once the staged work lands (PR #152 for the minimal profile, PR 3 for the standard build), a Local Agent build cannot stop, replace or remove another ZeroClaw-derived product's service, including the Engineering Supervisor. Until PR 3, a standard build still acts on the shared legacy names; only the minimal profile is protected, and only once #152 is merged.
- `launchctl print` output is not a stable interface. PR 3 refuses on a parse failure, which can block an operator on a future macOS; its error will print the manual command. Today's code uses `launchctl list`/`stop` on the shared label.
- The documented Local Agent archive uninstaller (`scripts/local_agent/install_archive.py`) by default removes the files and links its manifest lists, the manifest, the then-empty install directory and the launcher symlink it checked (with `--purge-config` and an explicit, validated `--config-dir` it also removes that configuration directory; validation requires a `config.toml` marker, rejects a symlink at that path, resolves symlinked parent components, and rejects directories containing the install prefix or bin directory); it does not manage service units. A legacy-named unit therefore stays loaded and may point at a removed executable until the operator removes it; the notice names the manual command.
- **Residual windows (stated, not closed).** Verification and action are separate service-manager calls, so a definition changed between them is not detected. The windows that remain after PR 3 are: the on-disk read to `launchctl bootstrap`, the on-disk read to `systemctl --user daemon-reload`, the destination re-check to the rename in `install`, and on Windows the ownership query to `schtasks /Delete` and to the forced re-registration. They require an attacker or another process already able to write to the user's own LaunchAgents or systemd user directory, which is the same trust boundary as the service itself; the build narrows them by re-reading the definition immediately before each action, by writing definitions through a temporary file and a rename (a symbolic link at the path is replaced, never followed or trusted), and by refusing a mismatch after loading without unloading anything. They are reported as DEFERRED (owner HORO-2412 engineering; trigger: a service-manager API that takes the definition content instead of a path, or a locked directory handle).
- **Windows is NOT_VERIFIED locally.** The classifier requires exactly one `Exec` action whose arguments equal ours and no other action type, but it does not yet compare the `Command` element with this build's executable, and `scripts/ci/windows_service_smoke.ps1` still exercises the shared task name; both are DEFERRED (owner HORO-2412 engineering; trigger: a Windows host or a reviewed CI-definition change).
- **Round 4 edges, now closed.** `uninstall` removes a definition only after the manager positively reports the service as not running (an unreadable state refuses); a loaded launchd job must run the executable the plist on disk names; drop-in directories are looked for under the exact and dash-truncated prefix names in every user unit search directory. Still DEFERRED: the Windows state query matches the English word `Running` (owner HORO-2412 engineering; trigger: a Windows host).
- **Round 5 edges, now closed.** `stop` succeeds only after the manager positively reports the service as not running (systemd `deactivating` and an unreadable or empty `launchctl list` answer count as still running or unknown, and refuse); `uninstall` also disables the systemd unit and surfaces a failed final reload; a loaded systemd unit with cached `ExecStartPre`, `ExecStartPost`, `ExecStop`, `ExecStopPost` or `ExecReload` hooks is not ours, because `stop` and `uninstall` would run them from a definition the file on disk no longer shows; `<unit>.wants`, `.requires` and `.upholds` directories next to a unit make it not ours, since they can pull another service into a `start`; drop-in and dependency directories are searched in `$XDG_RUNTIME_DIR`, `$XDG_DATA_HOME`, `$XDG_CONFIG_HOME` and `/etc/xdg` as well; a macOS reinstall from a different executable first stops the old job (and confirms it stopped) so the owner is never locked out; and a systemd install refuses an executable path its own parser could not read back (the ` ; ` separator).
- **Round 6 edges, now closed.** A hook-free unit is ours: `systemctl show` omits empty `Exec*` lines, so a missing hook line means empty and only a non-empty cached hook makes the unit foreign. `restart` on macOS and Windows confirms the old job is stopped before starting again. The Windows task state is read from its numeric `State` (Running and Queued are running, Ready is idle, anything else is unknown), and the macOS `launchctl list` answer must carry a `Label` header and a readable row. The systemd drop-in search also covers `XDG_CONFIG_DIRS`, `XDG_DATA_DIRS` and `/usr/share/systemd/user`, and a failed `disable` during uninstall is reported. Not closed, by design: the `XDG_*` environment reads, directory listings and init detection sit outside the `ServiceHost` seam (acceptance criterion D, Low; owner HORO-2412 engineering; trigger: a test that needs to fake them).
- **Loaded-only legacy jobs are not detected.** The legacy notice reads only the shared definition files; a legacy job that is loaded with no file on disk, and the shared Windows task, are not reported.

## Implementation status

| Part | Status |
| --- | --- |
| Minimal-profile refusal of every `service` subcommand and `channel bind-telegram`; `status` without a host service | In review (HORO-2412 PR 1, PR #152); the PATH-fake component tests land with it; the marker-based test is `#[cfg(unix)]`, so it does not run on Windows |
| Injectable service-manager seam and recording tests | Staged (PR 2) |
| Derived identity, ownership checks, legacy-name protection | Staged (PR 3) |
| OpenRC refuses every action | Staged (PR 3) |
| OpenRC per-product rename | DEFERRED: owner HORO-2412 engineering; trigger: before OpenRC service management is re-enabled |
