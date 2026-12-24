# Minimal runtime profile (`local-agent-minimal`)

The minimal profile builds the Local Agent runtime without any inbound surface:
the Agent Loop (plan, act, observe), memory, tools, MCP and CLI chat only. It is the
profile selected by Local Agent MVP 1.0 (HORO-2381) and the one ADR-0001 refers to
as the composed validation profile.

This page describes the `local-agent-minimal` feature, the base profile: no inbound surface.
It is not the name of what ships. The Local Agent distribution is this profile built together
with `local-browser` and `local-desktop` (the feature set of the MVP-4.0 and MVP-5.0 artifacts),
which add the opt-in `browser`, `computer_use` and `capture` tools and no inbound surface; see
[Browser, desktop control and capture](../local-agent/browser-computer-use.md). A statement on
this page that something is "not in this profile" means the base profile; check the pages named
above for the distribution. The archive and install-directory prefix `local-agent-minimal-` is the
name used since MVP 1.0 and is kept so upgrades and uninstalls keep working.

## Build and run

```sh
cargo build --release --locked --bin zeroclaw \
  --no-default-features --features local-agent-minimal
zeroclaw agent -a <alias> -m "hello"
```

`local-agent-minimal` is exactly `agent-core`: the standard runtime's dependencies
without `daemon-listeners`, the feature that carries the daemon's inbound servers.
The standard `agent-runtime` is `agent-core` plus `daemon-listeners`. The profile is a
marker feature: building it together with a listener, bundle or any `channel-*` feature
fails at compile time, so `--all-features` on the root crate intentionally does not build.

## What is excluded

| Surface | Behavior in this profile |
| --- | --- |
| `daemon-listeners`, `gateway`, `embedded-web`, `acp-bridge` | Not compiled in. Combining any of them with the profile is a `compile_error!`. The mTLS WebSocket server (`rpc::wss`) and the daemon and relay command bodies exist only with `daemon-listeners`. |
| Every `channel-*` feature and the bundles `default-channels`, `channels-full` | Not compiled in. Adding one by hand is a `compile_error!`; a feature-graph test fails if a new `channel-*` feature is missing from the guard. A config that names a channel the build does not compile is refused (see below). |
| `daemon`, `relay`, `gateway`, `acp`, `desktop` (the desktop companion application, not the `computer_use` tool), `channel start`, every `service` subcommand and `channel bind-telegram` | Refused at startup, before config is loaded or any state is written, and before any service manager is contacted: service-manager unit names are host-wide, so even `stop` or `uninstall` could act on another product's unit. `status` reports that the profile has no background service. |
| `security issue-client-cert`, `revoke-client-cert`, `list-client-certs`, `enroll-paircode`, `relay-rotate-node-id`; `sop pending`, `logs`, `approve`, `deny`; `config docs` | Refused with the same startup refusal. They only provision clients for, or send requests to, a relay, WSS listener, daemon or gateway that this profile does not include. `security status` and the local `sop` verbs (`list`, `validate`, `show`, `graph`, `delete`, `rename`) stay available. |
| `oidc login`, `oidc token` | Refused with the same startup refusal. They only obtain an access token for the RPC listener this profile does not include. Standard and other separately authorised builds keep them. |
| `config schema` | Refused with the same startup refusal. The schema dump is a docs-pipeline tool built with `schema-export`; use `config list` to see every setting. Standard builds keep it. |
| `hardware` (every subcommand), `peripheral flash`, `peripheral flash-nucleo`, `peripheral setup-uno-q` | Refused with the same startup refusal before any config is created. `hardware` is marked unavailable in the top-level `--help`; the `peripheral` verbs are hidden from nested help, and none of them is offered by shell completions. They need the `hardware` feature, which this profile does not include. Standard builds keep them. |
| `zeroclaw update` (including `--check`) | Refused in this profile; it never replaces this binary with a standard release archive, with or without `--standard`. |
| `[wss]`, `[relay]`, `[enroll]`, `[a2a.server]`, a tunnel provider | A config that enables one is refused instead of silently ignored. |

`config`, `doctor`, `status`, `self-test`, `auth`, `memory`, `skills` and `security`
remain available so a non-minimal config can be repaired.

## Provider approval and egress

For inference requests, `zeroclaw agent` contacts only a provider you configured:

- The agent runs only as a configured `[agents.<alias>]`, and its `model_provider` must
  resolve to `[providers.models.<family>.<alias>]`. An unresolved reference, or none, makes
  `zeroclaw agent` exit with an error before any network activity.
- `--model-provider` is accepted only when it names a configured `<family>.<alias>`, on
  `agent`, `models refresh`, `models list`, `doctor models` and
  `doctor update-context-windows`. A bare family or a URL is refused, and the refusal does
  not echo the value because a URL can carry a credential. Without this rule a `custom:` override naming a URL would
  send the request to an endpoint the config never approved.
- The minimal closure contains no WASM plugin host: no `zeroclaw-plugins`, no `wasmtime`
  and no `plugins-wasm*` runtime feature. `minimal_profile_artifact.sh tree` asserts this
  with a positive control from the `plugins-wasm-runtime-only` graph, and asserts that
  `plugins-wasm-runtime-only` carries no Cranelift compiler while `plugins-wasm-cranelift`
  does. The host is an explicit opt-in (`--features plugins-wasm-runtime-only` for
  precompiled `.cwasm`, `--features plugins-wasm-cranelift` for `.wasm`). It loads only
  components built for the pinned ABI described in `wit/VERSIONING.md` (Host ABI pin).
- The minimal closure contains no Prometheus exporter
  (`minimal_profile_artifact.sh tree` asserts it is absent, with a positive control from
  the default graph). That is the only metrics or telemetry crate the check looks for.

Evidence, none of which reaches a public network (the component tests use unsandboxed loopback recorders):

```sh
cargo test --locked -p zeroclaw --no-default-features --features local-agent-minimal \
  --test component -- minimal_profile_provider_policy
python3.13 scripts/local_agent/egress_probe.py --binary target/debug/zeroclaw --mode approved
python3.13 scripts/local_agent/egress_probe.py --binary target/debug/zeroclaw --mode unapproved-alias
python3.13 scripts/local_agent/egress_probe.py --binary target/debug/zeroclaw --mode keyed-baseline
python3.13 scripts/local_agent/egress_probe.py --binary target/debug/zeroclaw --mode override-custom
python3.13 scripts/local_agent/egress_probe.py --binary target/debug/zeroclaw --mode override-models-refresh
```

`egress_probe.py` runs the agent under macOS `sandbox-exec` with every non-loopback
outbound connection denied, and two loopback recorders for the approved and an
unapproved endpoint. `keyed-baseline` is its control: a keyed provider with no `uri` must
visibly reach for its public endpoint and be blocked, otherwise the probe fails instead of
passing. A sandbox denial is not observable from outside, so an attempt is inferred from
the recorders and the error text. The system resolver stays reachable under this profile,
so a hostname lookup can still happen; no connection to a non-loopback address can succeed.

Not covered here: the model catalog lookups (the `openai` family's `list_models()` always
fetches models.dev, and `models refresh --all` is not probed), `auth login`, `auth paste-redirect` and
`auth refresh` (public OAuth endpoints, ungated), the tool
sandbox's own DNS allowance, LLM-invoked network tools such as `web_fetch`
(policy-gated: denied unless the agent's `allowed_tools` names it; once named it runs
without a prompt under the default `auto_approve` list), the `model_switch` catalog fallback and the open-skills
environment override. Those are tracked as open decisions for HORO-2385.

## Limits of the claim

- Provider adapters are still compiled in. A single OpenAI-compatible endpoint is a
  configuration choice protected by the existing default-deny approval, not a feature gate.
- The relay bridge, enrollment server and local RPC listener are compiled out of this
  profile: their source in the runtime crate sits behind `daemon-listeners`, so the
  compiler, not the linker, keeps it out. The client helpers other commands use
  (`call_local`, `ensure_node_id`, `request_new_paircode` and friends) stay compiled in.
  `scripts/ci/minimal_profile_artifact.sh binary` still asserts the listener entry points
  are absent from an unstripped build, with positive controls, as a second line of
  defence against a gate being lost. `tokio-tungstenite` and `tungstenite`, which only
  those listeners and the gateway used, are no longer in this profile's dependency graph
  (`scripts/ci/minimal_profile_artifact.sh tree` asserts they are absent and that the
  default graph still has them). Other dependencies the listeners use, such as `rustls`,
  remain because the client helpers need them.
- Proxy environment variables are honored. The HTTP clients for provider requests are
  built with `reqwest` (version 0.12) and the code never calls `no_proxy()` on them, so
  `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` and `NO_PROXY` from the process environment apply
  to the approved provider as they do to any other request; the `[proxy]` config section
  adds explicit proxies on top of this. A proxy therefore sees the approved
  provider's traffic (and, for plain `http` endpoints, its content); the approval policy
  limits which endpoint is contacted, not the network path to it. Leave these variables
  unset, or list the provider host in `NO_PROXY`, when that path is not acceptable. The
  egress probe does not set proxy variables, so it does not cover this path.
- Provider OAuth sign-in (for example the Gemini and OpenAI flows) uses a short-lived,
  user-initiated loopback callback listener. It is not gated, and `listener_probe.py`
  does not exercise it.
- `zeroclaw` installer `--minimal` and the xtask `Minimal` selection mean the kernel
  build, whose `agent` command is a plain chat loop without tools or memory. That is a
  different profile and must not be reported as this one.

## Verification

```sh
F="--no-default-features --features local-agent-minimal"
cargo test --locked -p zeroclaw $F --test component -- minimal_profile
cargo test --locked -p zeroclaw $F --test integration -- agent:: memory_loop_continuity:: memory_restart::
scripts/ci/minimal_profile_artifact.sh tree
cargo build --locked -p zeroclaw --bin zeroclaw $F
scripts/ci/minimal_profile_artifact.sh binary target/debug/zeroclaw
python3.13 scripts/local_agent/listener_probe.py --binary target/debug/zeroclaw
```

`minimal_profile_artifact.sh tree` fails if the minimal feature closure contains the
gateway, `daemon-listeners` or any channel feature, and fails with exit 2 if the default
graph does not show those markers (so it cannot pass vacuously). `listener_probe.py`
runs the agent against a stalling local provider and asserts that no process in its
`pgrep -P` descendant tree holds a listening TCP or Unix socket, after confirming that
`lsof` sees a synthetic listener. It covers the idle agent only; the `daemon`, `relay`
and `gateway` commands are covered by the refusal tests, and a standard build's `agent`
would pass the probe too, so it is evidence about this artifact's behavior, not by itself
proof that listener code is absent (the symbol and feature-closure checks are). The cumulative Golden Journey is run with the minimal binary as described in
`docs/local-agent/golden-journeys-runner.md` in the repository. Use an unstripped (dev)
binary for the symbol check; release builds strip symbols.
