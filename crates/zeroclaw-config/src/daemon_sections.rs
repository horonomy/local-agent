//! The config sections that only a running daemon, gateway, relay or listener reads.
//!
//! One list serves both consumers that must agree on it: the minimal profile refuses a config
//! that switches one of these on, and its `doctor` does not report a malformed one, because a
//! build without those surfaces has nothing of theirs to repair. A section belongs here only if
//! no command a daemon-less build offers reads it; `heartbeat` (shown by `status`), `oidc`
//! (read by the local sign-in command) and `cron`/`scheduler` (read by the cron commands) are
//! deliberately absent. A section some of whose fields a still-available command does read
//! lists those fields in `read_locally`, and a diagnostic for them (or for the whole section,
//! which a malformed field resets) is never scoped out.

use crate::schema::Config;

/// A config section consumed only by daemon, gateway, relay or listener code.
#[derive(Debug, Clone, Copy)]
pub struct DaemonOnlySection {
    /// Dotted path from the config root, e.g. `a2a.server`.
    pub path: &'static str,
    /// What a config that turns the section on is refused as, if turning it on is refused.
    pub enabled_violation: fn(&Config) -> Option<String>,
    /// Dotted paths below the section that a command available without a daemon still reads.
    pub read_locally: &'static [&'static str],
    /// The commands (as `zeroclaw <command>`) that read `read_locally`; empty exactly when
    /// `read_locally` is. A test checks each is still available in the minimal profile.
    pub local_readers: &'static [&'static str],
}

/// Whether `path` is `root` or lies below it.
fn is_under(path: &str, root: &str) -> bool {
    path == root
        || path
            .strip_prefix(root)
            .is_some_and(|rest| rest.starts_with('.'))
}

impl DaemonOnlySection {
    /// Whether a diagnostic at `path` concerns only the daemon side of this section. A path
    /// that is, contains or lies below a locally read field is not covered: a malformed
    /// field resets its whole section, so a diagnostic for the section root affects it too.
    pub fn covers(&self, path: &str) -> bool {
        is_under(path, self.path)
            && !self
                .read_locally
                .iter()
                .any(|read| is_under(path, read) || is_under(read, path))
    }
}

fn never(_: &Config) -> Option<String> {
    None
}

/// The daemon-only sections, in the order violations are reported.
///
/// `a2a.server` is `[a2a.server]` inside the top-level `a2a` section, which also holds the
/// outbound `[a2a.client]`. The loader drops a malformed `[a2a.server]` as the whole `a2a` key,
/// so a doctor cannot tell that drop from a client problem (see `DoctorScope`).
// Locally read fields, by the available command that reads them:
// - `wss.client_auth` (`crl_path`): `security issue-client-cert`, `revoke-client-cert`,
//   `list-client-certs` locate the revoked-certificate list through it.
// - `relay.enabled`, `relay.url`, `relay.node_id`, `relay.relay_host`, `relay.relay_insecure`,
//   `relay.relay_ca_path`: `security issue-client-cert` prints relay guidance and the
//   `--relay-host/--relay-insecure/--relay-ca` flags from them.
// `acp` is not listed: it is dual-use (`agents rename|delete` read `acp.default_agent`
// offline), so a malformed `[acp]` is reported in every build.
pub const DAEMON_ONLY_SECTIONS: &[DaemonOnlySection] = &[
    DaemonOnlySection {
        path: "wss",
        enabled_violation: |c| c.wss.enabled.then(|| "[wss] enabled".to_string()),
        read_locally: &["wss.client_auth"],
        local_readers: &[
            "security issue-client-cert",
            "security revoke-client-cert",
            "security list-client-certs",
        ],
    },
    DaemonOnlySection {
        path: "relay",
        enabled_violation: |c| c.relay.enabled.then(|| "[relay] enabled".to_string()),
        read_locally: &[
            "relay.enabled",
            "relay.url",
            "relay.node_id",
            "relay.relay_host",
            "relay.relay_insecure",
            "relay.relay_ca_path",
        ],
        local_readers: &["security issue-client-cert"],
    },
    DaemonOnlySection {
        path: "enroll",
        enabled_violation: |c| c.enroll.enabled.then(|| "[enroll] enabled".to_string()),
        read_locally: &[],
        local_readers: &[],
    },
    DaemonOnlySection {
        path: "a2a.server",
        enabled_violation: |c| {
            c.a2a
                .server
                .enabled
                .then(|| "[a2a.server] enabled".to_string())
        },
        read_locally: &[],
        local_readers: &[],
    },
    DaemonOnlySection {
        path: "tunnel",
        enabled_violation: |c| {
            (c.tunnel.tunnel_provider != "none")
                .then(|| format!("[tunnel] provider {}", c.tunnel.tunnel_provider))
        },
        read_locally: &[],
        local_readers: &[],
    },
    // The local IPC listener's connection ceiling.
    DaemonOnlySection {
        path: "rpc",
        enabled_violation: never,
        read_locally: &[],
        local_readers: &[],
    },
    // Dynamic node discovery is a gateway endpoint (`/ws/nodes`).
    DaemonOnlySection {
        path: "nodes",
        enabled_violation: never,
        read_locally: &[],
        local_readers: &[],
    },
];

#[cfg(test)]
mod tests {
    use super::*;

    fn section(path: &str) -> &'static DaemonOnlySection {
        DAEMON_ONLY_SECTIONS
            .iter()
            .find(|section| section.path == path)
            .unwrap()
    }

    #[test]
    fn local_readers_are_declared_exactly_when_fields_are_read_locally() {
        for section in DAEMON_ONLY_SECTIONS {
            assert_eq!(
                section.read_locally.is_empty(),
                section.local_readers.is_empty(),
                "`{}`: declare the available command that reads each locally read field",
                section.path
            );
            for read in section.read_locally {
                assert!(
                    is_under(read, section.path),
                    "`{read}` must lie below `{}`",
                    section.path
                );
            }
        }
        assert!(DAEMON_ONLY_SECTIONS.iter().all(|s| s.path != "acp"));
    }

    #[test]
    fn locally_read_fields_and_their_section_roots_are_not_covered() {
        let wss = section("wss");
        assert!(
            !wss.covers("wss"),
            "a malformed field resets the whole root"
        );
        assert!(!wss.covers("wss.client_auth"));
        assert!(!wss.covers("wss.client_auth.crl_path"));
        assert!(wss.covers("wss.bind_port"));
        assert!(!wss.covers("channels"));
        assert!(section("relay").covers("relay.control_url"));
        assert!(!section("relay").covers("relay"));
        assert!(section("rpc").covers("rpc"));
        assert!(!section("a2a.server").covers("a2a"));
        assert!(section("a2a.server").covers("a2a.server.enabled"));
    }
}
