# Local Agent

Local Agent is a local-first personal AI agent that runs from a single Rust binary on your own machine. It is an independent derivative of ZeroClaw and is not an official ZeroClaw distribution (see [Provenance and attribution](#provenance-and-attribution)).

MVP 5.0 is the latest release, published as an unsigned pre-release. The `MVP-5.0` tag is a GitHub pre-release with a macOS aarch64 tarball and checksums (`MVP-1.0` to `MVP-4.0` remain available). MVP 6.0 (release-candidate work: an archive install and uninstall script, a software bill of materials and a third-party licence bundle) is in development and is not released; nothing about it is published. The published artifact has no installer, the product brand is undecided, and the executable and config directory still use upstream names (`zeroclaw`, `~/.zeroclaw`).

## North star

You run the agent on your machine, against a model provider you chose. It plans, acts through governed tools, observes the result and remembers. You start every interaction yourself from the command line. This project does not offer, document or promise an inbound endpoint, a chat-platform listener or remote control.

## What works

The MVP 6.0 Local Agent distribution is the [minimal runtime profile](./setup/local-agent-minimal.md) (`local-agent-minimal`), profile A. The `local-browser` and `local-desktop` features (B) are deferred to a later release. It contains:

- the Agent Loop through `zeroclaw agent`, interactive or single-message
- tools under the configured autonomy and risk profile, `supervised` by default
- agent memory, MCP servers over stdio granted per agent, and Skills
- opt-in browser automation, scoped desktop input and screenshot and recording, off until configured and granted ([details](./local-agent/browser-computer-use.md))
- diagnostics and configuration commands

It is standalone and does not require AASM. An optional, opt-in managed governance mode exists in the `release/mvp-3.0` source behind the `aasm-managed` build feature; it is not in this profile, not in any published artifact (`MVP-1.0` to `MVP-5.0`; their release notes do not list it), and not verified against a live AASM runtime. See [AASM (optional)](./local-agent/aasm.md).

The gateway, ACP bridge, messaging channels, the daemon and its listeners, relay and enrollment, the embedded web UI, voice wake, tunnels and the `service` commands that install or start a unit are not part of this profile. This site has no install or quickstart instructions for them as Local Agent features; see [what is excluded](./setup/local-agent-minimal.md#what-is-excluded). The desktop companion application (`zeroclaw desktop`) needs the gateway and is refused; it is not desktop interaction, which the agent drives locally.

## Where to start

- Building and running the profile: [Getting Started](./local-agent/getting-started.md) and [Minimal runtime profile](./setup/local-agent-minimal.md)
- What the profile contains: [Core Capabilities](./local-agent/core-capabilities.md)
- Granting an MCP tool server or managing Skills: [MCP and Skills](./local-agent/mcp-skills.md)
- Where data can leave the machine and what the agent may do: [Security and Privacy](./local-agent/security-privacy.md)
- How the profile is composed: [Architecture](./local-agent/architecture.md) and [ADR-0001](./architecture/decisions/ADR-0001-upstream-foundation.md)
- Opt-in tools in the distribution, off until configured: [Browser, desktop control and capture](./local-agent/browser-computer-use.md)
- Optional AASM governance, its lifecycle, setup and threat model: [AASM (optional)](./local-agent/aasm.md)

Supported platform: the profile has been exercised on macOS (`aarch64-apple-darwin`) only. Linux and Windows are not verified for it.

## Provenance and attribution

Local Agent is derived from [ZeroClaw](https://github.com/zeroclaw-labs/zeroclaw), created by its own community and maintainers. The repository keeps the upstream license terms (MIT OR Apache 2.0) and attribution, and claims no upstream trademark rights or endorsement. The pinned baseline commit, verification steps and divergence ledger are in `UPSTREAM.md` at the repository root.

The book is organized around Local Agent first; the last section, [Upstream (historical, not Local Agent behavior)](./local-agent/upstream.md), holds inherited upstream ZeroClaw documentation kept as historical record. Inherited pages elsewhere in the navigation describe the standard build, and their commands, installers and links refer to upstream ZeroClaw. Treat the minimal runtime profile page as authoritative for what Local Agent includes.

`Reference → CLI` and `Reference → Config` are generated from the code at build time, so they list every command of the standard build, including those the minimal profile refuses.
