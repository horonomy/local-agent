# Service Management

> **Upstream documentation, not Local Agent behavior.** This page is kept as a historical record of upstream ZeroClaw. The surface it describes is not part of the `local-agent-minimal` profile, so Local Agent does not offer or support it; see [what is excluded](local-agent-minimal.md#what-is-excluded).

## Local Agent service names (read this first)

A Local Agent build never uses the shared upstream names `com.zeroclaw.daemon` (launchd), `zeroclaw.service` (systemd) or `ZeroClaw Daemon` (Task Scheduler). Those names are shared by every ZeroClaw-derived product on a machine, and by default every product also uses `~/.zeroclaw`, so a command that targets them can stop or remove **another product's** service. This page names them only because it documents upstream.

- The Local Agent service names are derived from the product and the config directory: `com.horonomy.local-agent.<hash>` (launchd), `local-agent-<hash>.service` (systemd) and `Local Agent <hash>` (Task Scheduler). `zeroclaw service status` prints the definition path, which contains the exact name.
- Control the service only through `zeroclaw service install|start|stop|restart|status|uninstall`. Those commands verify that the definition is the one Local Agent wrote before they load, start, replace or delete anything, and refuse otherwise.
- Do not run `launchctl unload`/`load`, `systemctl ... zeroclaw`, `rc-service zeroclaw` or `schtasks ... "ZeroClaw Daemon"` by hand against the upstream names.
- OpenRC is not supported: its service names are shared system-wide, so Local Agent refuses every OpenRC action.
- Homebrew is not a Local Agent distribution channel. `brew services` manages the upstream formula's service, not Local Agent's; do not use it for Local Agent.

### Upgrading from a build that used the shared names

An earlier build may have installed a definition under a shared upstream name. This build never touches it, because it cannot tell whether it belongs to Local Agent or to another product. `zeroclaw service install` prints a notice when it finds one. To clean it up yourself:

1. Inspect it: `plutil -p ~/Library/LaunchAgents/com.zeroclaw.daemon.plist` (macOS) or `systemctl --user cat zeroclaw.service` (Linux).
2. Only if `ProgramArguments` or `ExecStart` runs the Local Agent binary you installed, remove it with the label addressed explicitly:
   - macOS: `launchctl bootout gui/$(id -u)/com.zeroclaw.daemon && rm ~/Library/LaunchAgents/com.zeroclaw.daemon.plist`
   - Linux: `systemctl --user disable --now zeroclaw.service && rm ~/.config/systemd/user/zeroclaw.service`
3. If it runs anything else, leave it alone: it belongs to another product.

ZeroClaw ships with first-class service integration for systemd (Linux), launchctl (macOS), and Task Scheduler (Windows). All three are driven by one CLI surface:

<div class="os-tabs-src">

#### sh

```sh
zeroclaw service install     # register the service
zeroclaw service start       # start it
zeroclaw service stop        # stop it
zeroclaw service restart     # stop + start
zeroclaw service status      # running / stopped, last exit code
zeroclaw service uninstall   # remove it
```

</div>

The platform-specific backends are implemented in `crates/zeroclaw-runtime/src/service/`. You don't have to think about them, but knowing what they produce helps when debugging.

## Linux: systemd

`zeroclaw service install` writes a user-scoped unit at `~/.config/systemd/user/local-agent-<hash>.service`.

The unit:

- `Type=simple` with the agent process staying in the foreground
- `ExecStart="{exe}" --config-dir "{config-dir}" daemon`
- `Restart=always` with `RestartSec=3`
- `Environment=HOME=%h` and `PassEnvironment=DISPLAY XDG_RUNTIME_DIR` so headless browser tools can create profile/cache dirs and reach the user session
- `WantedBy=default.target`

### Manual control (systemd)

<div class="os-tabs-src">

#### sh

```sh
systemctl --user start local-agent-<hash>
systemctl --user stop local-agent-<hash>
systemctl --user status local-agent-<hash>
systemctl --user enable local-agent-<hash>     # start on login
```

</div>

### Logs

<div class="os-tabs-src">

#### sh

```sh
journalctl --user -u local-agent-<hash> -f        # follow
journalctl --user -u local-agent-<hash> --since "1h ago"
```

</div>

### Environment overrides (systemd)

Use a user-service override when the daemon needs environment variables that are not present in your interactive shell:

<div class="os-tabs-src">

#### sh

```sh
systemctl --user edit local-agent-<hash>.service
```

</div>

For example, a Bedrock profile that uses `credential_process` needs `AWS_PROFILE` in the service environment:

```ini
[Service]
Environment=AWS_PROFILE=zeroclaw-bedrock
```

After saving the override, reload and restart the user service:

<div class="os-tabs-src">

#### sh

```sh
systemctl --user daemon-reload
systemctl --user restart local-agent-<hash>
journalctl --user -u local-agent-<hash> -f
```

</div>

The generated user service sets `HOME=%h`, so provider code that reads files under the service user's home directory can resolve paths such as `~/.aws/config`. If an override references an executable, use an absolute path; systemd services often run with a smaller `PATH` than an interactive shell.

### Starting before user login

The CLI only ever writes a user-scoped unit (`systemctl --user`), which by default starts at login and stops at logout. To keep ZeroClaw running on a headless box without an active session, enable lingering for the service user:

<div class="os-tabs-src">

#### sh

```sh
sudo loginctl enable-linger $USER
systemctl --user enable --now local-agent-<hash>
```

</div>

If you need a true system-scope unit (root-owned, `/etc/systemd/system/`, dedicated service account, or hardware groups via `SupplementaryGroups`), the CLI does not generate one; adapt the system-level template at [`scripts/zeroclaw.service`](https://github.com/zeroclaw-labs/zeroclaw/blob/master/scripts/zeroclaw.service) and install it yourself.

## Linux: OpenRC

Not supported by Local Agent. OpenRC service names are shared system-wide, so a Local Agent service cannot be told apart from another product's; `zeroclaw service` refuses every action on an OpenRC host. Use systemd, or run the daemon directly.

## macOS: LaunchAgent

`zeroclaw service install` writes `~/Library/LaunchAgents/com.horonomy.local-agent.<hash>.plist` and loads it into your user domain (`gui/<uid>`). Control it with `zeroclaw service start|stop|restart|status|uninstall`; these refuse to run as root. To look at the loaded job directly, use the label from the plist file name:

<div class="os-tabs-src">

#### sh

```sh
launchctl print gui/$(id -u)/com.horonomy.local-agent.<hash>
```

</div>

Logs go to `<config-dir>/logs/` as `daemon.stdout.log` and `daemon.stderr.log` (for a default install, `~/.zeroclaw/logs/`). Each launchd capture file retains recent output within an 8 MiB bound. Reinstall and restart the service after upgrading so the generated LaunchAgent uses bounded capture. `zeroclaw service logs` tails whichever of the two files hold output, so a daemon that only writes to stdout still shows up; `--follow` watches both, so a failure written to `daemon.stderr.log` after startup still reaches a running viewer. When more than one file is shown, `tail` labels each block with a `==> path <==` header.

## Windows: Task Scheduler

`zeroclaw service install` creates a per-user scheduled task named **Local Agent `<hash>`**:

- Trigger: at logon (`/SC ONLOGON`)
- Run level: `LIMITED` (runs as the current user, not elevated)
- Action: runs `zeroclaw.exe --config-dir <config-dir> service run-windows-daemon` directly; the internal runner owns the daemon child and its output capture
- Window: Windows currently attaches an empty console window to this interactive scheduled task. Leave it open while the service runs; closing it may stop the runner and daemon. Background launch without that window is tracked in [#10991](https://github.com/zeroclaw-labs/zeroclaw/issues/10991).

Verify in Task Scheduler GUI (`taskschd.msc`) under Task Scheduler Library → Local Agent `<hash>`.

Logs go to `<config-dir>\logs\` as `daemon.stdout.log` and `daemon.stderr.log` (for a default install, `%USERPROFILE%\.zeroclaw\logs\`). Each file retains recent output within an 8 MiB bound. To replace an existing task, including an older `.cmd` wrapper or this direct runner, first run `schtasks /Change /TN "Local Agent <hash>" /Disable`, reboot Windows, then run `zeroclaw service install`. Installation refuses to replace a task in any state except Disabled because Task Scheduler's Ready state does not prove that its processes exited; `zeroclaw service stop` alone is insufficient. The installer checks that the task is Disabled but cannot verify that Windows rebooted, so complete that step before reinstalling. The old wrapper file may remain but is no longer used. The runner requires the config root and capture files to belong to the task account and rejects reparse-point paths while restricting their ACLs. Task Scheduler action paths containing literal `%` signs are not supported. `zeroclaw service logs` prints whichever of the two files hold output, and `--follow` shows the others first and then streams `daemon.stdout.log`, or `daemon.stderr.log` when only that file holds output, because `Get-Content -Wait` tracks a single path. To read one directly:

<div class="os-tabs-src">

#### cmd

```cmd
type %USERPROFILE%\.zeroclaw\logs\daemon.stdout.log
```

</div>

### Manual control (Task Scheduler)

The task is driven through `zeroclaw service start|stop|status`, which wrap `schtasks /Run`, `/End`, and `/Query` against the **Local Agent `<hash>`** task. You can also manage it directly:

<div class="os-tabs-src">

#### cmd

```cmd
schtasks /Run /TN "Local Agent <hash>"
schtasks /End /TN "Local Agent <hash>"
schtasks /Query /TN "Local Agent <hash>" /FO LIST
```

</div>

The CLI installs only a per-user ONLOGON task; it does not register a `LocalSystem` Windows Service. For a true system service, wrap the binary with a third-party supervisor (e.g. NSSM) yourself.

## Config path resolution

The service reads config from whichever directory resolved at install time. Precedence (first match wins):

1. `$ZEROCLAW_CONFIG_DIR` (config lives directly under `$ZEROCLAW_CONFIG_DIR`)
2. `$ZEROCLAW_DATA_DIR`
3. `$ZEROCLAW_WORKSPACE` (**deprecated**, prefer `ZEROCLAW_DATA_DIR`; resolves either `$ZEROCLAW_WORKSPACE` or the legacy sibling `.zeroclaw/`)
4. Default `~/.zeroclaw/` (Linux/macOS) or `%USERPROFILE%\.zeroclaw\` (Windows)

`ZEROCLAW_CONFIG_DIR` overrides everything; setting it alongside `ZEROCLAW_DATA_DIR` or `ZEROCLAW_WORKSPACE` logs a warning and ignores the others.

If your service seems to ignore config changes, check which path the daemon resolved against, `zeroclaw status` reports the active config file, and the runtime logs a resolution-source line at startup:

<div class="os-tabs-src">

#### sh

```sh
zeroclaw status
```

</div>

The output includes the config file path it resolved against.

## Auto-update

The service does **not** auto-update. That's deliberate; you pick when to take new code. Subscribe to the GitHub release feed or the Discord `#releases` channel (see [Contributing → Communication](../contributing/communication.md)).

## See also

- [Linux setup](./linux.md), [macOS setup](./macos.md), [Windows setup](./windows.md)
- [Operations → Logs & observability](../ops/observability.md)
- [Operations → Troubleshooting](../ops/troubleshooting.md)
