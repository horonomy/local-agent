//! Outbound product identity (F1, HORO-2412).
//!
//! The shipped product is Local Agent, so third-party services must see Local
//! Agent rather than the upstream ZeroClaw distribution, and never an
//! upstream-owned contact URL. Internal identifiers (binary and crate names,
//! `ZEROCLAW_*` variables) are intentionally unaffected.

/// Product name sent as an application title (e.g. OpenRouter `X-Title`).
pub const PRODUCT_NAME: &str = "Local Agent";

/// Project page sent as an application referer (e.g. OpenRouter `HTTP-Referer`).
pub const PRODUCT_REFERER: &str = "https://github.com/horonomy/local-agent";

/// Base `User-Agent` token for outbound HTTP; carries no contact URL.
pub const USER_AGENT: &str = concat!("LocalAgent/", env!("CARGO_PKG_VERSION"));

/// `User-Agent` for a named feature, e.g. `LocalAgent/1.2.3 (web_fetch)`.
pub fn user_agent_for(feature: &str) -> String {
    format!("{USER_AGENT} ({feature})")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn identity_is_local_agent_with_no_upstream_references() {
        for value in [PRODUCT_NAME, PRODUCT_REFERER, USER_AGENT] {
            let lower = value.to_ascii_lowercase();
            assert!(!lower.contains("zeroclaw"), "{value}");
        }
        assert!(USER_AGENT.starts_with("LocalAgent/"));
        assert!(!USER_AGENT.contains("http"));
    }

    #[test]
    fn feature_user_agent_extends_base() {
        assert_eq!(
            user_agent_for("web_fetch"),
            format!("{USER_AGENT} (web_fetch)")
        );
    }
}
