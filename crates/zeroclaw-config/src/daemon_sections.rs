//! The config sections that only a running daemon, gateway, relay or listener reads.
//!
//! One list serves both consumers that must agree on it: the minimal profile refuses a config
//! that switches one of these on, and its `doctor` does not report a malformed one, because a
//! build without those surfaces has nothing of theirs to repair. A section belongs here only if
//! no command a daemon-less build offers reads it; `heartbeat` (shown by `status`), `oidc`
//! (read by the local sign-in command) and `cron`/`scheduler` (read by the cron commands) are
//! deliberately absent.

use crate::schema::Config;

/// A config section consumed only by daemon, gateway, relay or listener code.
#[derive(Debug, Clone, Copy)]
pub struct DaemonOnlySection {
    /// Dotted path from the config root, e.g. `a2a.server`.
    pub path: &'static str,
    /// What a config that turns the section on is refused as, if turning it on is refused.
    pub enabled_violation: fn(&Config) -> Option<String>,
}

fn never(_: &Config) -> Option<String> {
    None
}

/// The daemon-only sections, in the order violations are reported.
///
/// `a2a.server` is `[a2a.server]` inside the top-level `a2a` section, which also holds the
/// outbound `[a2a.client]`. The loader drops a malformed `[a2a.server]` as the whole `a2a` key,
/// so a doctor cannot tell that drop from a client problem (see `DoctorScope`).
pub const DAEMON_ONLY_SECTIONS: &[DaemonOnlySection] = &[
    DaemonOnlySection {
        path: "wss",
        enabled_violation: |c| c.wss.enabled.then(|| "[wss] enabled".to_string()),
    },
    DaemonOnlySection {
        path: "relay",
        enabled_violation: |c| c.relay.enabled.then(|| "[relay] enabled".to_string()),
    },
    DaemonOnlySection {
        path: "enroll",
        enabled_violation: |c| c.enroll.enabled.then(|| "[enroll] enabled".to_string()),
    },
    DaemonOnlySection {
        path: "a2a.server",
        enabled_violation: |c| {
            c.a2a
                .server
                .enabled
                .then(|| "[a2a.server] enabled".to_string())
        },
    },
    DaemonOnlySection {
        path: "tunnel",
        enabled_violation: |c| {
            (c.tunnel.tunnel_provider != "none")
                .then(|| format!("[tunnel] provider {}", c.tunnel.tunnel_provider))
        },
    },
    // The local IPC listener's connection ceiling.
    DaemonOnlySection {
        path: "rpc",
        enabled_violation: never,
    },
    // Dynamic node discovery is a gateway endpoint (`/ws/nodes`).
    DaemonOnlySection {
        path: "nodes",
        enabled_violation: never,
    },
    // The ACP server only runs behind `zeroclaw acp` or the gateway.
    DaemonOnlySection {
        path: "acp",
        enabled_violation: never,
    },
];
