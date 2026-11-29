# Getting Started

Local Agent MVP 5.0 is published only as a pre-release tarball (macOS aarch64, not code-signed or notarized) with no installer. MVP 6.0 is in development and is not released; it adds an archive install and uninstall script for local use, described under [Install from an archive](#install-from-an-archive-mvp-60-in-development). You can download it from the `MVP-5.0` GitHub release or build the `local-agent-minimal` profile from source and run the resulting `zeroclaw` executable (the executable and config directory still use upstream names).

## Build

```sh
cargo build --release --locked --bin zeroclaw \
  --no-default-features --features local-agent-minimal
```

The profile is `agent-core` under another name: the Agent Loop, memory, tools, MCP and CLI chat, with no inbound surface. [Minimal runtime profile](../setup/local-agent-minimal.md) is the authoritative description of what it contains and excludes.

## Configure an agent

`zeroclaw agent` runs only as a configured agent alias:

- the alias must exist as `[agents.<alias>]`
- its `model_provider` must resolve to `[providers.models.<family>.<alias>]`

If the reference is missing or unresolved, `zeroclaw agent` exits with an error before any network activity. Only a provider you configured is contacted for inference; see [Provider approval and egress](../setup/local-agent-minimal.md#provider-approval-and-egress).

Settings can be read and changed with `zeroclaw config list`, `get`, `set` and `init`, and `--config-dir` selects a config directory. For a complete configuration, see the inherited [Minimal working example](../providers/configuration.md#minimal-working-example). That page documents the standard build, so ignore its channel, gateway and daemon settings.

## Run

```sh
zeroclaw agent -a <alias>
zeroclaw agent -a <alias> -m "hello"
```

Without `-m` the agent starts an interactive chat session; with `-m` it answers one message and exits. You start every interaction yourself.

## Hand it a task and check the work

This is the first result worth getting: give the agent a chore, leave, and read what it did. It uses a local [Ollama](https://ollama.com) model, so inference stays on your machine. That is local, not offline: model catalog lookups, update checks, sign-in flows and some tools can still reach the network (see [what is not covered](../setup/local-agent-minimal.md)). Any provider you configure works the same way, and a hosted provider receives everything the agent reads.

Make a workspace folder with something to find:

```sh
mkdir -p ~/agent-work/src
printf 'def charge(card, cents):\n    # TODO: retry on network timeout, currently drops the charge\n    return gateway.post(card, cents)\n\ndef refund(txn):\n    # FIXME: refunds over 30 days are silently ignored\n    return gateway.refund(txn)\n' > ~/agent-work/src/billing.py
printf 'def login(user, pw):\n    # TODO: rate-limit failed attempts\n    return check(user, pw)\n' > ~/agent-work/src/auth.py
```

Write `~/.zeroclaw/config.toml` (or pass `--config-dir`). `quickstart` needs a terminal; this is the headless equivalent. Replace `/Users/you` with your home directory and the model with one you have pulled:

```toml
schema_version = 3

[providers.models.ollama.local]
uri = "http://127.0.0.1:11434"
model = "mistral-nemo:latest"
timeout_secs = 300

[agents.helper]
model_provider = "ollama.local"
risk_profile = "handoff"
runtime_profile = "handoff"

[agents.helper.workspace]
path = "/Users/you/agent-work"

[agents.helper.memory]
backend = "none"

[runtime_profiles.handoff]
agentic = true
max_tool_iterations = 12

[risk_profiles.handoff]
level = "supervised"
workspace_only = true
auto_approve = ["file_read", "file_list", "file_write", "glob_search", "content_search"]
```

`zeroclaw doctor` should report `model_provider "ollama.local" is valid`. Then hand over the job:

```sh
zeroclaw agent -a helper -m "Use file_read on src/billing.py and src/auth.py. Then use file_write to create TODO-report.md listing each TODO or FIXME comment you read: the file, the comment text, and why it matters. Quote the comments exactly."
```

When it finishes, check two things:

```sh
cat ~/agent-work/TODO-report.md
jq -c '{tool: .tool_name, capability, decision: .decision.effective, reason: .decision.reason}' ~/.zeroclaw/data/policy-audit.jsonl
```

Read the file first: it should exist and quote your source. The log is a decision log, not an execution log, so it cannot confirm the work happened: a run that failed before writing the report still logged `file_read`, `file_read` and `file_write` (all `allow` / `local_allow`). What the log can show is what the agent was permitted to touch. A report with no `file_read` decision behind it was not built from your files. A small local model is unreliable here (a hosted model was not tried): in five identical runs with `mistral-nemo` on the `MVP-4.0` tarball, one finished and four stopped with `The model provider returned an invalid semantic completion` and wrote nothing. 

The log is [digest-only](aasm-policy-ipc.md): tool, capability, decision and a hash of the arguments, not paths or contents. It does not record a refusal by the workspace boundary. Tools not in `auto_approve` ask first, and with no terminal the ask is denied.

## Check the setup

`zeroclaw doctor`, `zeroclaw status` and `zeroclaw self-test` are available in this profile (`zeroclaw self-test --quick` skips the network checks), as are `config`, `auth`, `memory`, `skills` and `security`, so a non-minimal config can be repaired.

## Install from an archive (MVP 6.0, in development)

This applies to a locally built MVP 6.0 release-candidate archive, not to the published `MVP-5.0` tarball. The archive holds seven files: `zeroclaw`, `LICENSE-APACHE`, `LICENSE-MIT`, `NOTICE`, `UPSTREAM.md`, `SBOM.cdx.json` and `THIRD_PARTY_LICENSES.md` (the last two cover the `local-agent-minimal` profile only), next to a `SHA256SUMS` file. `scripts/local_agent/install_archive.py` verifies the archive and its checksum before it writes anything:

```sh
python3 -I scripts/local_agent/install_archive.py install ARCHIVE --prefix ~/local-agent --bin-dir ~/local-agent/bin
python3 -I scripts/local_agent/install_archive.py uninstall --prefix ~/local-agent --bin-dir ~/local-agent/bin --name <archive name without .tar.gz>
```

Install refuses shared system locations and an existing install directory (pass `--replace` to replace one this installer wrote), never overwrites a file that is not its own link, and records what it wrote in `INSTALL_MANIFEST.json`; uninstall removes only what that manifest lists. Your configuration directory is kept unless you pass `--purge-config` with an explicit `--config-dir` that holds a `config.toml`. Nothing is uploaded and no root access is used.

## Platform

The profile has been exercised on macOS (`aarch64-apple-darwin`) only. Linux and Windows are not verified for it.

## Next

- [Core Capabilities](./core-capabilities.md)
- [MCP and Skills](./mcp-skills.md)
- [Security and Privacy](./security-privacy.md)
