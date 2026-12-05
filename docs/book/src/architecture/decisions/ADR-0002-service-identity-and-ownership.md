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
3. **Ownership is read from the service manager, not inferred from files under `HOME`.** Before `start`, `stop`, `restart`, `uninstall` or a replacing `install`, the build verifies the definition the service manager will actually use. For `stop` and `uninstall` that is the loaded unit; for `start` and `restart`, which load or reload a definition first (systemd `daemon-reload`, macOS plist load), the on-disk definition is verified after that reload step and before the action proceeds, and a loaded job that predates a changed file is never accepted as proof. The build asks the service manager (`launchctl print gui/<uid>/<label>`, `systemctl --user show`, the Task Scheduler query) for the unit's arguments. A unit is ours only if its name is the derived name, it carries `--config-dir <canonical>` and it runs a service-runner subcommand. If a unit exists but is not provably ours, or the output cannot be parsed, the build refuses with a clear error and prints the manual command; it never falls back to "not found". A replacing `install` also refuses when a definition already exists at the destination (a LaunchAgent plist, a unit file, a scheduled-task definition) and cannot be verified as ours, even when the service manager reports no loaded job for it.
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
- The documented Local Agent archive uninstaller (`scripts/local_agent/install_archive.py`) by default removes only the files and links its manifest lists (with `--purge-config` and an explicit, validated `--config-dir` it also removes that configuration directory; validation requires a `config.toml` marker and rejects symlinks and directories containing the install prefix or bin directory); it does not manage service units. A legacy-named unit therefore stays loaded and may point at a removed executable until the operator removes it; the notice names the manual command.

## Implementation status

| Part | Status |
| --- | --- |
| Minimal-profile refusal of every `service` subcommand and `channel bind-telegram`; `status` without a host service | In review (HORO-2412 PR 1, PR #152); the PATH-fake component tests land with it; the marker-based test is `#[cfg(unix)]`, so it does not run on Windows |
| Injectable service-manager seam and recording tests | Staged (PR 2) |
| Derived identity, ownership checks, legacy-name protection | Staged (PR 3) |
| OpenRC refuses every action | Staged (PR 3) |
| OpenRC per-product rename | DEFERRED: owner HORO-2412 engineering; trigger: before OpenRC service management is re-enabled |
