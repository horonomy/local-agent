# Core Capabilities

What the MVP 6.0 Local Agent distribution contains: the `local-agent-minimal` profile (A). The rows for browser automation, scoped desktop input and screenshot and recording describe the deferred B feature set (`local-browser`, `local-desktop`) and are not in MVP 6.0. Each item is backed by [Minimal runtime profile](../setup/local-agent-minimal.md) or by the source it names.

| Capability | What you get |
| --- | --- |
| Agent Loop | Plan, act, observe, through `zeroclaw agent`, interactive or single-message (`-m`). |
| Tools | Tools run under the agent's configured autonomy and risk profile. The levels are `readonly`, `supervised` and `full`; `supervised` is the default. |
| Memory | Agent memory, inspected with `zeroclaw memory` (`list`, `get`, `stats`, `clear`, `reindex`). |
| Providers | Inference goes only to a provider you configured as `[providers.models.<family>.<alias>]` and referenced from the agent. |
| MCP | MCP servers over stdio, granted per agent. See [MCP and Skills](./mcp-skills.md). |
| Skills | Managed with `zeroclaw skills`. See [MCP and Skills](./mcp-skills.md). |
| Browser automation | The `browser` tool. Off until configured and granted. See [Browser, desktop control and capture](./browser-computer-use.md). |
| Scoped desktop input | The `computer_use` tool. Off until configured and granted, and every call asks. See [Browser, desktop control and capture](./browser-computer-use.md). |
| Screenshot and recording | The `capture` tool. Off until configured and granted. See [Browser, desktop control and capture](./browser-computer-use.md). |
| Diagnostics | `config`, `doctor`, `status`, `self-test`, `auth` and `security`. |

## Not in the distribution

No gateway, ACP bridge, messaging channel, daemon listener, relay or enrollment, embedded web UI, voice wake, tunnel, or `service` command that installs or starts a unit. The desktop companion application (`zeroclaw desktop`) needs the gateway and is refused; it is not the desktop interaction above. An optional, opt-in [AASM](./aasm.md) governance mode exists only in builds with the `aasm-managed` feature and is not part of the distribution.

## Inherited reference pages

These pages are inherited from upstream ZeroClaw and describe the standard build. Where they differ from the minimal profile page, the profile page wins.

- [Agents](../agents/overview.md)
- [Model Providers](../providers/overview.md)
- [Tools overview](../tools/overview.md)
