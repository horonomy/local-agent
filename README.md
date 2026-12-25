# Local Agent

**Give it a task. Come back and check the file.**

You have a folder of code and a dull job: find every `TODO` and `FIXME`, and say
why each one matters. Hand the job to Local Agent and go do something else. It
reads the files, writes `TODO-report.md` into the folder you gave it, and stops.

```sh
zeroclaw agent -a helper -m "Use file_read on src/billing.py and src/auth.py. \
  Then use file_write to create TODO-report.md listing each TODO or FIXME comment \
  you read: the file, the comment text, and why it matters. Quote the comments exactly."
```

What came back, from the shipped `MVP-4.0` tarball and a local Ollama model
(`mistral-nemo`), was `TODO-report.md` with all three comments quoted exactly. One of its three
entries:

```markdown
### FIXME: refunds over 30 days are silently ignored
- **File**: `src/billing.py`
- **Why it matters**: Refunds for transactions older than 30 days are currently
  being ignored, which could lead to incorrect balances and unhappy customers.
```

Check the file first: does it exist, and do its quotes match your source? Then
read the decision log at `<config dir>/data/policy-audit.jsonl`:

```text
file_read   fs_read   allow  local_allow
file_read   fs_read   allow  local_allow
file_write  fs_write  allow  local_allow
```

**What the log is, and is not.** It records each gated tool decision: the tool,
the capability, allow or deny, and a SHA-256 of the arguments, never the
arguments or file contents. It is a decision log, not an execution log. A run
that failed before writing the report logged the same three decisions. It cannot
confirm the work happened, but a report with no `file_read` decision behind it was
not built from your files. It does not cover every path (see [Status](#status)).

**What we measured** (one machine, macOS aarch64, the configuration above):

- Five identical runs: one finished. The other four stopped with `The model
  provider returned an invalid semantic completion` and wrote nothing. A small
  local model is unreliable here; a hosted model was not tried.
- Tools you list in `auto_approve` run without asking. Any other medium-risk tool
  asks, and with no terminal attached the ask is a denial. In one such run the
  model then wrote a confident report of files it never read. The log showed no
  `file_read`.
- With `workspace_only = true`, a request to write `~/handoff-escape-test.txt` was
  refused and the file was not created. That refusal is not in the decision log.

A complete, copyable config and the full walkthrough:
[Getting Started](docs/book/src/local-agent/getting-started.md#hand-it-a-task-and-check-the-work).

Local Agent is a local-first agent in a single Rust binary, an independent
derivative of [ZeroClaw](https://github.com/zeroclaw-labs/zeroclaw) and not an
official ZeroClaw distribution
([provenance](#provenance-and-attribution)). Pre-release, macOS aarch64, not
code-signed.

## Status

> **MVP 5.0 is the latest release, published as an unsigned pre-release.**
> The `MVP-5.0` tag is a GitHub pre-release with a macOS aarch64 tarball and
> checksums (`MVP-1.0` to `MVP-4.0` remain available).
> The tarball is not code-signed or notarized. There is no installer or
> package-manager distribution for it. MVP 6.0 is in development and is not
> released; it adds a local archive install and uninstall script (see
> [Getting Started](docs/book/src/local-agent/getting-started.md)), but nothing
> about it is published. The product brand is undecided; "Local Agent" is
> a working name, and the executable, crates and config directory still use
> upstream names (`zeroclaw`, `~/.zeroclaw`). Only what is listed under
> [What works](#what-works) is claimed; MVP 2.0 added MCP
> stdio environment hardening, a Skills trust boundary and a compatibility
> matrix; MVP 3.0 adds a capability policy gate on most agent tool calls (Allow,
> Ask, Deny; the strictest outcome wins and unknown capabilities are denied) and a
> digest-only local policy audit. The gate has documented gaps: scheduled cron
> shell jobs and hardware dispatch are outside it, pipeline steps are Allow-only and
> provider-side tools were not reviewed (see the release notes). The optional AASM
> managed adapter is not part of the published artifact and has never been run
> against a live AASM runtime ([AASM page](docs/book/src/local-agent/aasm.md));
> the WASM plugin host is not included in this artifact.
>
> MVP 4.0 added opt-in browser, desktop-control and capture tools. They are part of the Local
> Agent distribution: the MVP-4.0 and MVP-5.0 artifacts and the MVP-6.0 B candidates (RC7
> onward; RC11 onward are B only, the earlier A candidates stay as recorded) are built with
> `local-agent-minimal,local-browser,local-desktop`. Their config switches default to off
> and they need a grant in the agent's risk profile. `local-agent-minimal` alone is the base
> profile without any inbound surface, not the name of what ships. What the tools do, their
> limits and what has not been verified on real hardware: [Browser, desktop control and capture](docs/book/src/local-agent/browser-computer-use.md).

## North star

You run the agent on your machine, against a model provider you chose. It plans,
acts through governed tools, observes the result and remembers. You start every
interaction yourself from the command line. This project does not offer, document
or promise an inbound endpoint, a chat-platform listener or remote control.

## What works

The Local Agent distribution is the `local-agent-minimal` base profile
([profile page](docs/book/src/setup/local-agent-minimal.md)) built together with the
`local-browser` and `local-desktop` features. It contains:

- the Agent Loop (plan, act, observe) through `zeroclaw agent`, interactive or
  single-message
- tools under the configured autonomy and risk profile (default `supervised`)
- agent memory, managed with `zeroclaw memory`
- MCP servers over stdio, granted per agent
- Skills (`zeroclaw skills`)
- opt-in browser automation (`browser`), scoped desktop input (`computer_use`) and
  screenshot and recording (`capture`), off until configured and granted
  ([details](docs/book/src/local-agent/browser-computer-use.md))
- diagnostics and configuration commands (`config`, `doctor`, `status`,
  `self-test`, `auth`, `security`)

It is standalone and nothing here depends on AASM. An optional, opt-in managed
governance mode exists in the source behind the `aasm-managed` build feature; it
is not part of this profile or the published artifacts. See the
[AASM page](docs/book/src/local-agent/aasm.md).

### Not available in this profile

The gateway, ACP bridge, messaging channels, the daemon and its listeners, relay
and enrollment, the embedded web UI, voice wake, tunnels, and the `service`
commands that install or start a unit are not compiled in or are refused at
startup. There are **no install or quickstart instructions for them here**, by
design. The exact list and behavior is in the
[minimal profile page](docs/book/src/setup/local-agent-minimal.md#what-is-excluded).

Leaving out inbound services does not leave out agent capabilities. The `zeroclaw desktop`
command, the desktop companion application, needs the gateway and is refused. It is a
different thing from desktop interaction (`computer_use`, `capture`), which the agent drives
locally and which is part of the distribution.

## User journeys

1. **Chat with a model you configured.** Run `zeroclaw agent -a <alias>`
   (interactive) or add `-m "<message>"` (one message). The alias must exist as
   `[agents.<alias>]` and its `model_provider` must resolve to a configured
   `[providers.models.<family>.<alias>]`; otherwise the command exits before any
   network activity.
2. **Let the agent use tools under your approval policy.** The default
   `supervised` level runs low-risk tools, asks before medium-risk ones and
   blocks high-risk ones. See [Autonomy levels](docs/book/src/security/autonomy.md).
3. **Grant an MCP tool server.** An agent with no `mcp_bundles` connects to no
   MCP server. See [Set up a stdio MCP server](docs/book/src/local-agent/mcp-stdio-setup.md)
   and [MCP](docs/book/src/tools/mcp.md).
4. **Check the claims yourself, offline.** The golden-journey runner drives a
   built binary against a loopback-only scripted provider and a stdio MCP
   fixture, with no real model or credential. See
   [golden-journeys-runner.md](docs/local-agent/golden-journeys-runner.md).

## Supported platforms, providers and build

- **Build:** from source with Rust 1.96.0 or newer (edition 2024), or the
  MVP-5.0 pre-release tarball (macOS aarch64).
- **OS:** exercised on macOS (`aarch64-apple-darwin`) only. The golden-journey
  runner is POSIX-only and the egress probe uses macOS `sandbox-exec`. Linux and
  Windows are **not verified** for this profile.
- **Providers:** `zeroclaw quickstart` offers Anthropic, OpenAI, OpenRouter and
  Ollama, and OpenAI-compatible endpoints can be configured. `zeroclaw providers
  list` lists the provider aliases you have configured, not what the binary
  supports. Which providers were exercised end to end for MVP 1.0 is **not
  established**: the verified journeys use a synthetic local provider, and
  provider sign-in flows (OAuth) are not covered by the egress evidence.

## Install and first run

Build the distribution from a checkout:

```sh
cargo build --release --locked --bin zeroclaw \
  --no-default-features --features local-agent-minimal,local-browser,local-desktop
```

`--features local-agent-minimal` alone builds the base profile without the browser, desktop
and capture tools. It is the verification baseline, not a Local Agent distribution.

The binary is `zeroclaw` in your Cargo target directory. Then:

```sh
zeroclaw quickstart                  # interactive, needs a terminal; writes a provider and an agent
zeroclaw agent -a <alias> -m "hello"
```

Configuration lives in `~/.zeroclaw/config.toml` unless you pass `--config-dir`;
`zeroclaw config set <path> <value>` configures headlessly. A plain
`cargo build --release` builds the **standard** profile, which includes the
surfaces excluded above, and the upstream installer scripts target upstream
releases. Neither is a Local Agent install path.

## Security and data egress

- Inference requests go only to a provider you configured. `--model-provider`
  accepts only a configured `<family>.<alias>`, never a bare family or a URL.
- Everything the model is sent, including tool results and recalled memory, goes
  to that provider. Use a local provider such as Ollama if that is not acceptable.
- Tools act on your machine with your privileges, within the workspace and
  command policy of the agent's risk profile. Read the
  [security overview](docs/book/src/security/overview.md) before raising autonomy.
- The egress evidence is a sandboxed probe on macOS with loopback recorders; see
  [Provider approval and egress](docs/book/src/setup/local-agent-minimal.md#provider-approval-and-egress).
  It is not proof that no byte ever leaves the machine.

## Known limits

Details are in the
[minimal profile page](docs/book/src/setup/local-agent-minimal.md#limits-of-the-claim).

- Not covered by the egress claim: model-catalog lookups, provider OAuth sign-in
  (a short-lived loopback callback listener that is not gated), update checks,
  the tool sandbox's DNS allowance, and approval-gated network tools such as
  `web_fetch`.
- Provider adapters, and some relay and enrollment source, are still in the source
  tree; the minimal binary is checked not to link the relay and enrollment entry
  points.
- Distribution license review is not complete (see [UPSTREAM.md](UPSTREAM.md)).
  The inherited [SECURITY.md](SECURITY.md) describes upstream's reporting
  channels; no Local Agent vulnerability-reporting channel is established yet.
- The journey evidence is one synthetic-provider run on macOS, not release
  validation.

## Provenance and attribution

Local Agent is derived from [ZeroClaw](https://github.com/zeroclaw-labs/zeroclaw),
created by its own community and maintainers. This repository keeps the upstream
license terms and attribution, and claims no upstream trademark rights or
endorsement.

- Pinned baseline: upstream `master` at commit
  `9dbb57231f48e26fee56243de4f7845924ce4f04` (workspace version `0.8.7`).
  Verification commands and the divergence ledger are in [UPSTREAM.md](UPSTREAM.md).
- License: [MIT](LICENSE-MIT) OR [Apache 2.0](LICENSE-APACHE); attribution in
  [NOTICE](NOTICE). Dependencies need their own license review.
- The ZeroClaw name and logo belong to upstream. Upstream documentation, ADRs and
  RFCs elsewhere in this repository are kept as historical record and may describe
  ZeroClaw channels and features that Local Agent excludes.
- Decision record for this derivative:
  [ADR-0001](docs/book/src/architecture/decisions/ADR-0001-upstream-foundation.md).

## Documentation and contributing

- Documentation source: [`docs/book/src`](docs/book/src/introduction.md)
- Compatibility guides: [stdio MCP setup](docs/book/src/local-agent/mcp-stdio-setup.md),
  [skill origins and trust](docs/book/src/local-agent/skills-trust.md),
  [optional WASM plugin host](docs/book/src/local-agent/wasm-plugins.md) and the
  [compatibility matrix](docs/book/src/local-agent/compatibility-matrix.md)
- Contributor workflow: [AGENTS.md](AGENTS.md) and the
  [engineering lifecycle](docs/local-agent/engineering-lifecycle.md)
- Baseline measurement method: [baseline-method.md](docs/local-agent/baseline-method.md)
- Source export review aid: [export-policy.md](docs/local-agent/export-policy.md)

## Support Development

This project is free and open source. If it is useful to you and you would like to, you can voluntarily support its development on [Ko-fi](https://ko-fi.com/chisanan232). Horonom is not yet an incorporated company: contributions go to the individual maintainer's personal Ko-fi account, not to a registered company. Support is optional, is not a charitable donation, and does not come with priority support or other benefits.
