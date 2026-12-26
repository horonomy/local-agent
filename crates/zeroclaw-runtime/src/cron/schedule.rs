use crate::cron::Schedule;
use anyhow::{Context, Result};
use chrono::{DateTime, Duration as ChronoDuration, TimeZone, Utc};
use croner::parser::{CronParser, Seconds};
use jiff::tz::TimeZone as JiffTimeZone;
use jiff::{Timestamp, ZonedDateTime};

/// Parse a normalized (6- or 7-field, cron-crate weekday numbering) expression.
///
/// Quartz weekday mode matches the numbering `normalize_expression` produces
/// (1 = Sunday .. 7 = Saturday), and `dom_and_dow` keeps the cron crate's rule that a
/// day-of-month and a day-of-week field must both match.
pub fn parse_normalized_expression(normalized: &str) -> Result<croner::Cron> {
    CronParser::builder()
        .seconds(Seconds::Required)
        .dom_and_dow(true)
        .alternative_weekdays(true)
        // cron 0.15 accepted `0/15` (start at 0, step 15); keep stored expressions valid.
        .sloppy_ranges(true)
        .build()
        .parse(normalized)
        .map_err(anyhow::Error::from)
}

/// First occurrence strictly after `from`, evaluated in UTC (used by schedules that carry no zone).
pub fn next_occurrence_utc(cron: &croner::Cron, from: DateTime<Utc>) -> Option<DateTime<Utc>> {
    let nanos = from.timestamp_nanos_opt()?;
    let start = Timestamp::from_nanosecond(i128::from(nanos))
        .ok()?
        .to_zoned_datetime(JiffTimeZone::UTC);
    let next = cron.find_next_occurrence(&start, false).ok()?;
    let next_nanos = i64::try_from(next.timestamp().as_nanosecond()).ok()?;
    Some(Utc.timestamp_nanos(next_nanos))
}

/// RFC 3339 text of `at` shifted to the IANA zone `tz`, or `None` for an unknown zone.
/// jiff only supplies the zone's UTC offset at that instant; chrono formats the text so the
/// output stays byte-identical to the previous `with_timezone(..).to_rfc3339()`.
pub fn rfc3339_in_zone(tz: &str, at: DateTime<Utc>) -> Option<String> {
    let zone = JiffTimeZone::get(tz).ok()?;
    let nanos = at.timestamp_nanos_opt()?;
    let timestamp = Timestamp::from_nanosecond(i128::from(nanos)).ok()?;
    let offset = chrono::FixedOffset::east_opt(zone.to_offset(timestamp).seconds())?;
    Some(at.with_timezone(&offset).to_rfc3339())
}

fn next_cron_occurrence(
    expr: &str,
    normalized: &str,
    tz: Option<&str>,
    from: DateTime<Utc>,
) -> Result<DateTime<Utc>> {
    let cron = parse_normalized_expression(normalized)
        .with_context(|| format!("Invalid cron expression: {expr}"))?;
    let zone = match tz {
        Some(name) => JiffTimeZone::get(name)
            .map_err(anyhow::Error::from)
            .with_context(|| format!("Invalid IANA timezone: {name}"))?,
        // Default to OS local timezone so schedules match user
        // expectations instead of always using UTC.
        None => JiffTimeZone::system(),
    };
    let nanos = from
        .timestamp_nanos_opt()
        .context("schedule start is outside the supported time range")?;
    let start: ZonedDateTime = Timestamp::from_nanosecond(i128::from(nanos))
        .context("schedule start is outside the supported time range")?
        .to_zoned_datetime(zone);
    let next = cron.find_next_occurrence(&start, false).map_err(|_| {
        ::zeroclaw_log::record!(
            WARN,
            ::zeroclaw_log::Event::new(module_path!(), ::zeroclaw_log::Action::Fail)
                .with_outcome(::zeroclaw_log::EventOutcome::Failure)
                .with_attrs(::serde_json::json!({"expr": expr})),
            "cron schedule: no future occurrence for expression"
        );
        anyhow::Error::msg(format!("No future occurrence for expression: {expr}"))
    })?;
    let next_nanos = i64::try_from(next.timestamp().as_nanosecond())
        .context("next occurrence is outside the supported time range")?;
    Ok(Utc.timestamp_nanos(next_nanos))
}

pub fn next_run_for_schedule(schedule: &Schedule, from: DateTime<Utc>) -> Result<DateTime<Utc>> {
    match schedule {
        Schedule::Cron { expr, tz } => {
            let normalized = normalize_expression(expr)?;
            next_cron_occurrence(expr, &normalized, tz.as_deref(), from)
        }
        Schedule::At { at } => Ok(*at),
        Schedule::Every { every_ms } => {
            if *every_ms == 0 {
                anyhow::bail!("Invalid schedule: every_ms must be > 0");
            }
            let ms = i64::try_from(*every_ms).context("every_ms is too large")?;
            let delta = ChronoDuration::milliseconds(ms);
            from.checked_add_signed(delta).ok_or_else(|| {
                ::zeroclaw_log::record!(
                    ERROR,
                    ::zeroclaw_log::Event::new(module_path!(), ::zeroclaw_log::Action::Fail)
                        .with_outcome(::zeroclaw_log::EventOutcome::Failure)
                        .with_attrs(::serde_json::json!({"every_ms": *every_ms})),
                    "cron schedule: every_ms overflowed DateTime arithmetic"
                );
                anyhow::Error::msg("every_ms overflowed DateTime")
            })
        }
    }
}

pub fn validate_schedule(schedule: &Schedule, now: DateTime<Utc>) -> Result<()> {
    match schedule {
        Schedule::Cron { expr, .. } => {
            let _ = normalize_expression(expr)?;
            let _ = next_run_for_schedule(schedule, now)?;
            Ok(())
        }
        Schedule::At { at } => {
            if *at <= now {
                anyhow::bail!(
                    "Invalid schedule: 'at' must be in the future \
                     (now_utc={}, now_local={}, at_utc={}, at_local={}, delta_seconds={})",
                    now.to_rfc3339(),
                    now.with_timezone(&chrono::Local).to_rfc3339(),
                    at.to_rfc3339(),
                    at.with_timezone(&chrono::Local).to_rfc3339(),
                    (*at - now).num_seconds()
                );
            }
            Ok(())
        }
        Schedule::Every { every_ms } => {
            if *every_ms == 0 {
                anyhow::bail!("Invalid schedule: every_ms must be > 0");
            }
            Ok(())
        }
    }
}

pub fn schedule_cron_expression(schedule: &Schedule) -> Option<String> {
    match schedule {
        Schedule::Cron { expr, .. } => Some(expr.clone()),
        _ => None,
    }
}

pub fn normalize_expression(expression: &str) -> Result<String> {
    let expression = expression.trim();
    let field_count = expression.split_whitespace().count();

    match field_count {
        // standard crontab syntax: minute hour day month weekday
        // Normalize weekday field from standard crontab semantics (0/7=Sun, 1=Mon, …, 6=Sat)
        // to cron-crate semantics (1=Sun, 2=Mon, …, 7=Sat).
        5 => {
            let mut fields: Vec<&str> = expression.split_whitespace().collect();
            let weekday = fields[4];
            let normalized_weekday = normalize_weekday_field(weekday)?;
            fields[4] = &normalized_weekday;
            Ok(format!(
                "0 {} {} {} {} {}",
                fields[0], fields[1], fields[2], fields[3], fields[4]
            ))
        }
        // crate-native syntax includes seconds (+ optional year)
        6 | 7 => Ok(expression.to_string()),
        _ => anyhow::bail!(
            "Invalid cron expression: {expression} (expected 5, 6, or 7 fields, got {field_count})"
        ),
    }
}

/// Translate a single numeric weekday value from standard crontab semantics
/// (0 or 7 = Sunday, 1 = Monday, …, 6 = Saturday) to cron-crate semantics
/// (1 = Sunday, 2 = Monday, …, 7 = Saturday).
fn translate_weekday_value(val: u8) -> Result<u8> {
    match val {
        0 | 7 => Ok(1), // Sunday
        1..=6 => Ok(val + 1),
        _ => anyhow::bail!("Invalid weekday value: {val} (expected 0-7)"),
    }
}

/// Enumerate the standard-crontab weekday values covered by `start-end`.
fn standard_weekday_range_values(start: u8, end: u8) -> Vec<u8> {
    // Enumerate the standard weekday values covered by the range, wrapping
    // around the week (Sun=0..=6=Sat) when `end < start` (e.g. `5-0`).
    let mut standard_days: Vec<u8> = Vec::new();
    let mut day = start;
    loop {
        standard_days.push(day);
        if day == end {
            break;
        }
        // Step through the 0..=7 numbering used by standard crontab, treating 7
        // as the Sunday alias so that a `…-7` endpoint terminates the loop.
        day = if day >= 7 { 0 } else { day + 1 };
    }

    standard_days
}

fn translated_weekday_list(mut standard_days: Vec<u8>) -> Result<String> {
    let mut translated: Vec<u8> = standard_days
        .drain(..)
        .map(translate_weekday_value)
        .collect::<Result<Vec<u8>>>()?;
    translated.sort_unstable();
    translated.dedup();

    Ok(translated
        .into_iter()
        .map(|v| v.to_string())
        .collect::<Vec<_>>()
        .join(","))
}

fn expand_weekday_range(start: u8, end: u8) -> Result<String> {
    translated_weekday_list(standard_weekday_range_values(start, end))
}

fn expand_stepped_weekday_range(start: u8, end: u8, step: u8) -> Result<String> {
    if step == 0 {
        anyhow::bail!("Invalid weekday step: 0");
    }

    let standard_days = standard_weekday_range_values(start, end)
        .into_iter()
        .step_by(step as usize)
        .collect();

    translated_weekday_list(standard_days)
}

/// Normalize the weekday field of a 5-field cron expression from standard
/// crontab numbering to cron-crate numbering. Passes through `*`, named days
/// (e.g. `MON`, `MON-FRI`), and already-valid tokens unchanged.
fn normalize_weekday_field(field: &str) -> Result<String> {
    // Asterisk and wildcard variants pass through unchanged.
    if field == "*" || field == "?" {
        return Ok(field.to_string());
    }

    // If the field contains any alphabetic character it uses named days
    // (e.g. MON-FRI) which the cron crate handles natively.
    if field.chars().any(|c| c.is_ascii_alphabetic()) {
        return Ok(field.to_string());
    }

    // The field may be a comma-separated list of items, where each item is
    // either a single value, a range (start-end), or a range/value with a
    // step (/N).
    let parts: Vec<&str> = field.split(',').collect();
    let mut result_parts = Vec::with_capacity(parts.len());

    for part in parts {
        // Split off optional step suffix first (e.g. "1-5/2" → "1-5" + "2").
        let (range_part, step) = if let Some((r, s)) = part.split_once('/') {
            (r, Some(s))
        } else {
            (part, None)
        };

        let (translated, expanded_step_applied) =
            if let Some((start_s, end_s)) = range_part.split_once('-') {
                let start: u8 = start_s
                    .parse()
                    .with_context(|| format!("Invalid weekday in range: {start_s}"))?;
                let end: u8 = end_s
                    .parse()
                    .with_context(|| format!("Invalid weekday in range: {end_s}"))?;
                let new_start = translate_weekday_value(start)?;
                let new_end = translate_weekday_value(end)?;
                if new_start < new_end || (new_start == new_end && start == end) {
                    (format!("{new_start}-{new_end}"), false)
                } else {
                    if let Some(s) = step {
                        let step: u8 = s
                            .parse()
                            .with_context(|| format!("Invalid weekday step: {s}"))?;
                        (expand_stepped_weekday_range(start, end, step)?, true)
                    } else {
                        (expand_weekday_range(start, end)?, false)
                    }
                }
            } else if range_part == "*" {
                ("*".to_string(), false)
            } else {
                let val: u8 = range_part
                    .parse()
                    .with_context(|| format!("Invalid weekday value: {range_part}"))?;
                (translate_weekday_value(val)?.to_string(), false)
            };

        if let Some(s) = step.filter(|_| !expanded_step_applied) {
            result_parts.push(format!("{translated}/{s}"));
        } else {
            result_parts.push(translated);
        }
    }

    Ok(result_parts.join(","))
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::{Datelike, Offset, TimeZone};

    #[test]
    fn next_run_for_schedule_supports_every_and_at() {
        let now = Utc::now();
        let every = Schedule::Every { every_ms: 60_000 };
        let next = next_run_for_schedule(&every, now).unwrap();
        assert!(next > now);

        let at = now + ChronoDuration::minutes(10);
        let at_schedule = Schedule::At { at };
        let next_at = next_run_for_schedule(&at_schedule, now).unwrap();
        assert_eq!(next_at, at);
    }

    #[test]
    fn next_run_for_schedule_supports_timezone() {
        let from = Utc.with_ymd_and_hms(2026, 2, 16, 0, 0, 0).unwrap();
        let schedule = Schedule::Cron {
            expr: "0 9 * * *".into(),
            tz: Some("America/Los_Angeles".into()),
        };

        let next = next_run_for_schedule(&schedule, from).unwrap();
        assert_eq!(next, Utc.with_ymd_and_hms(2026, 2, 16, 17, 0, 0).unwrap());
    }

    #[test]
    fn normalize_weekday_field_translates_standard_crontab_values() {
        // Single values: standard crontab → cron crate
        assert_eq!(normalize_weekday_field("0").unwrap(), "1"); // Sun
        assert_eq!(normalize_weekday_field("1").unwrap(), "2"); // Mon
        assert_eq!(normalize_weekday_field("5").unwrap(), "6"); // Fri
        assert_eq!(normalize_weekday_field("6").unwrap(), "7"); // Sat
        assert_eq!(normalize_weekday_field("7").unwrap(), "1"); // Sun (alias)
    }

    #[test]
    fn normalize_weekday_field_translates_ranges() {
        // 1-5 (Mon-Fri) → 2-6
        assert_eq!(normalize_weekday_field("1-5").unwrap(), "2-6");
        // 0-6 (Sun-Sat) → 1-7
        assert_eq!(normalize_weekday_field("0-6").unwrap(), "1-7");
    }

    #[test]
    fn normalize_weekday_field_handles_sunday_alias_in_range() {
        // 0-7 (Sun..Sun = the full week) → every cron-crate weekday.
        assert_eq!(normalize_weekday_field("0-7").unwrap(), "1,2,3,4,5,6,7");
        // 6-7 (Sat,Sun) → cron-crate 7 (Sat) + 1 (Sun).
        assert_eq!(normalize_weekday_field("6-7").unwrap(), "1,7");
        // 5-7 (Fri,Sat,Sun) → cron-crate 6,7,1.
        assert_eq!(normalize_weekday_field("5-7").unwrap(), "1,6,7");
        // 5-0 (Fri,Sat,Sun, wrapping through Sunday) → cron-crate 6,7,1.
        assert_eq!(normalize_weekday_field("5-0").unwrap(), "1,6,7");

        // Ascending ranges that do not touch a Sunday alias keep the compact
        // range form (regression guard for the unchanged path).
        assert_eq!(normalize_weekday_field("1-5").unwrap(), "2-6");
        assert_eq!(normalize_weekday_field("0-6").unwrap(), "1-7");
    }

    #[test]
    fn normalize_weekday_field_applies_steps_to_expanded_sunday_alias_ranges() {
        // The step belongs to the original standard-crontab range. Once we
        // expand Sunday-alias ranges into comma-separated values, the step must
        // be consumed before joining; otherwise `0-7/2` becomes the invalid
        // `1,2,3,4,5,6,7/2` shape where `/2` applies only to the final item.
        assert_eq!(normalize_weekday_field("0-7/2").unwrap(), "1,3,5,7");
        assert_eq!(normalize_weekday_field("6-7/2").unwrap(), "7");
        assert_eq!(normalize_weekday_field("5-7/2").unwrap(), "1,6");

        // Compact translated ranges still keep cron-crate's native step form.
        assert_eq!(normalize_weekday_field("1-5/2").unwrap(), "2-6/2");
        assert_eq!(normalize_weekday_field("0-6/2").unwrap(), "1-7/2");

        assert!(normalize_weekday_field("6-7/0").is_err());
    }

    #[test]
    fn normalize_weekday_field_translates_lists() {
        // 0,6 (Sun,Sat) → 1,7
        assert_eq!(normalize_weekday_field("0,6").unwrap(), "1,7");
        // 1,3,5 (Mon,Wed,Fri) → 2,4,6
        assert_eq!(normalize_weekday_field("1,3,5").unwrap(), "2,4,6");
    }

    #[test]
    fn normalize_weekday_field_translates_steps() {
        // 1-5/2 (Mon-Fri every other) → 2-6/2
        assert_eq!(normalize_weekday_field("1-5/2").unwrap(), "2-6/2");
        // */2 (every other day) → */2
        assert_eq!(normalize_weekday_field("*/2").unwrap(), "*/2");
    }

    #[test]
    fn normalize_weekday_field_passes_through_wildcards_and_names() {
        assert_eq!(normalize_weekday_field("*").unwrap(), "*");
        assert_eq!(normalize_weekday_field("?").unwrap(), "?");
        assert_eq!(normalize_weekday_field("MON-FRI").unwrap(), "MON-FRI");
        assert_eq!(
            normalize_weekday_field("MON,WED,FRI").unwrap(),
            "MON,WED,FRI"
        );
    }

    #[test]
    fn normalize_expression_applies_weekday_fix_to_5_field() {
        // "0 9 * * 1-5" should become "0 0 9 * * 2-6"
        let result = normalize_expression("0 9 * * 1-5").unwrap();
        assert_eq!(result, "0 0 9 * * 2-6");
    }

    #[test]
    fn normalize_expression_does_not_modify_6_field() {
        // 6-field expressions already use cron-crate semantics
        let result = normalize_expression("0 0 9 * * 1-5").unwrap();
        assert_eq!(result, "0 0 9 * * 1-5");
    }

    #[test]
    fn weekday_1_5_schedules_monday_through_friday() {
        // 2026-02-16 is a Monday. With "0 9 * * 1-5" (Mon-Fri at 09:00 UTC),
        // the next run from Sunday 2026-02-15 should be Monday 2026-02-16.
        let sunday = Utc.with_ymd_and_hms(2026, 2, 15, 0, 0, 0).unwrap();
        let schedule = Schedule::Cron {
            expr: "0 9 * * 1-5".into(),
            tz: Some("UTC".into()),
        };
        let next = next_run_for_schedule(&schedule, sunday).unwrap();
        // Should be Monday 2026-02-16 at 09:00 UTC (weekday = Mon)
        assert_eq!(next, Utc.with_ymd_and_hms(2026, 2, 16, 9, 0, 0).unwrap());
        assert_eq!(next.weekday(), chrono::Weekday::Mon);
    }

    #[test]
    fn weekday_1_5_does_not_fire_on_saturday_or_sunday() {
        // From Friday evening, next run should skip Sat/Sun → Monday
        let friday_evening = Utc.with_ymd_and_hms(2026, 2, 20, 18, 0, 0).unwrap();
        let schedule = Schedule::Cron {
            expr: "0 9 * * 1-5".into(),
            tz: Some("UTC".into()),
        };
        let next = next_run_for_schedule(&schedule, friday_evening).unwrap();
        // Should be Monday 2026-02-23 at 09:00 UTC
        assert_eq!(next, Utc.with_ymd_and_hms(2026, 2, 23, 9, 0, 0).unwrap());
        assert_eq!(next.weekday(), chrono::Weekday::Mon);
    }

    #[test]
    fn weekday_0_means_sunday() {
        // "0 10 * * 0" should fire on Sunday only
        let monday = Utc.with_ymd_and_hms(2026, 2, 16, 0, 0, 0).unwrap();
        let schedule = Schedule::Cron {
            expr: "0 10 * * 0".into(),
            tz: Some("UTC".into()),
        };
        let next = next_run_for_schedule(&schedule, monday).unwrap();
        assert_eq!(next.weekday(), chrono::Weekday::Sun);
    }

    #[test]
    fn weekday_7_means_sunday() {
        // "0 10 * * 7" should also fire on Sunday (alias)
        let monday = Utc.with_ymd_and_hms(2026, 2, 16, 0, 0, 0).unwrap();
        let schedule = Schedule::Cron {
            expr: "0 10 * * 7".into(),
            tz: Some("UTC".into()),
        };
        let next = next_run_for_schedule(&schedule, monday).unwrap();
        assert_eq!(next.weekday(), chrono::Weekday::Sun);
    }

    #[test]
    fn weekend_range_6_7_fires_sat_and_sun() {
        // `6-7` is the standard-crontab weekend range (Sat,Sun). Before the
        // Sunday-alias fix it normalized to the non-ascending `7-1`, which
        // cron 0.15 rejects, so this would have errored (and the `.unwrap()`
        // below would panic) instead of producing the next weekend run.
        let monday = Utc.with_ymd_and_hms(2026, 2, 16, 0, 0, 0).unwrap();
        let schedule = Schedule::Cron {
            expr: "0 10 * * 6-7".into(),
            tz: Some("UTC".into()),
        };

        // First run is Saturday 2026-02-21 at 10:00 UTC.
        let saturday = next_run_for_schedule(&schedule, monday).unwrap();
        assert_eq!(
            saturday,
            Utc.with_ymd_and_hms(2026, 2, 21, 10, 0, 0).unwrap()
        );
        assert_eq!(saturday.weekday(), chrono::Weekday::Sat);

        // The following run is the very next day, Sunday 2026-02-22.
        let sunday = next_run_for_schedule(&schedule, saturday).unwrap();
        assert_eq!(sunday, Utc.with_ymd_and_hms(2026, 2, 22, 10, 0, 0).unwrap());
        assert_eq!(sunday.weekday(), chrono::Weekday::Sun);
    }

    #[test]
    fn stepped_full_week_sunday_alias_range_fires_every_other_day() {
        let monday = Utc.with_ymd_and_hms(2026, 2, 16, 0, 0, 0).unwrap();
        let schedule = Schedule::Cron {
            expr: "0 10 * * 0-7/2".into(),
            tz: Some("UTC".into()),
        };

        let next = next_run_for_schedule(&schedule, monday).unwrap();
        assert_eq!(next, Utc.with_ymd_and_hms(2026, 2, 17, 10, 0, 0).unwrap());
        assert_eq!(next.weekday(), chrono::Weekday::Tue);
    }

    #[test]
    fn no_tz_defaults_to_local_timezone() {
        let from = Utc.with_ymd_and_hms(2026, 6, 15, 12, 0, 0).unwrap();
        let schedule_no_tz = Schedule::Cron {
            expr: "0 9 * * *".into(),
            tz: None,
        };
        let schedule_utc = Schedule::Cron {
            expr: "0 9 * * *".into(),
            tz: Some("UTC".into()),
        };
        let next_local = next_run_for_schedule(&schedule_no_tz, from).unwrap();
        let next_utc = next_run_for_schedule(&schedule_utc, from).unwrap();
        assert!(next_local > from);
        assert!(next_utc > from);
        let local_offset = chrono::Local::now().offset().fix().local_minus_utc();
        if local_offset == 0 {
            assert_eq!(next_local, next_utc);
        } else {
            assert_ne!(next_local, next_utc);
        }
    }
    /// Frozen next-run vectors captured from the `cron` 0.15 + `chrono-tz` implementation.
    /// They pin schedule semantics (weekday numbering, DOM+DOW AND, DST gap/overlap, strictly
    /// after `from`) so that replacing the cron library keeps behavior. Named zones only: the
    /// system-local zone would make them host-dependent.
    #[test]
    fn golden_next_run_vectors() {
        let vectors: &[(&str, &str, &str, &str)] = &[
            (
                "0 9 * * 1-5",
                "America/New_York",
                "2026-02-16T14:00:00Z",
                "2026-02-17T14:00:00Z",
            ),
            (
                "0 9 * * 1-5",
                "America/New_York",
                "2026-02-16T13:59:59Z",
                "2026-02-16T14:00:00Z",
            ),
            // DST gap (02:30 does not exist on 2026-03-08). The cron crate skipped the whole
            // day; croner runs a fixed-time job once, at the end of the gap (03:00 EDT).
            (
                "30 2 * * *",
                "America/New_York",
                "2026-03-07T12:00:00Z",
                "2026-03-08T07:00:00Z",
            ),
            (
                "30 1 * * *",
                "America/New_York",
                "2026-10-31T12:00:00Z",
                "2026-11-01T05:30:00Z",
            ),
            (
                "30 1 * * *",
                "America/New_York",
                "2026-11-01T05:30:00Z",
                "2026-11-02T06:30:00Z",
            ),
            (
                "0 0 13 * 5",
                "America/New_York",
                "2026-02-01T00:00:00Z",
                "2026-02-13T05:00:00Z",
            ),
            (
                "0 0 1 * 0",
                "America/New_York",
                "2026-02-01T00:00:00Z",
                "2026-02-01T05:00:00Z",
            ),
            (
                "0 0 0 * * 1",
                "America/New_York",
                "2026-02-01T00:00:00Z",
                "2026-02-01T05:00:00Z",
            ),
            (
                "0 0 0 * * 7",
                "America/New_York",
                "2026-02-01T00:00:00Z",
                "2026-02-07T05:00:00Z",
            ),
            (
                "0 0 0 * * 1-7",
                "America/New_York",
                "2026-02-01T00:00:00Z",
                "2026-02-01T05:00:00Z",
            ),
            (
                "0 0 9 1 6 * 2028",
                "America/New_York",
                "2026-02-01T00:00:00Z",
                "2028-06-01T13:00:00Z",
            ),
            (
                "0 0 9 29 2 * 2028",
                "America/New_York",
                "2026-02-01T00:00:00Z",
                "2028-02-29T14:00:00Z",
            ),
            (
                "*/15 * * * *",
                "America/New_York",
                "2026-02-16T14:07:00Z",
                "2026-02-16T14:15:00Z",
            ),
            (
                "0 */6 * * *",
                "America/New_York",
                "2026-02-16T14:00:00Z",
                "2026-02-16T17:00:00Z",
            ),
            (
                "0 0 9 ? * MON-FRI",
                "America/New_York",
                "2026-02-14T00:00:00Z",
                "2026-02-16T14:00:00Z",
            ),
            (
                "0 9 * * mon,wed,fri",
                "America/New_York",
                "2026-02-16T15:00:00Z",
                "2026-02-18T14:00:00Z",
            ),
            (
                "0 9 * * 5-0",
                "America/New_York",
                "2026-02-16T15:00:00Z",
                "2026-02-20T14:00:00Z",
            ),
            (
                "0 0 1 1 *",
                "America/New_York",
                "2026-12-31T12:00:00Z",
                "2027-01-01T05:00:00Z",
            ),
            (
                "*/10 * * * * *",
                "America/New_York",
                "2026-02-16T14:00:05Z",
                "2026-02-16T14:00:10Z",
            ),
            (
                "0 9 * * *",
                "Asia/Kolkata",
                "2026-02-16T00:00:00Z",
                "2026-02-16T03:30:00Z",
            ),
            (
                "0 0 31 * *",
                "UTC",
                "2026-04-01T00:00:00Z",
                "2026-05-31T00:00:00Z",
            ),
            // Single-value steps (`start/step`) keep their cron 0.15 meaning.
            (
                "0/15 * * * *",
                "America/New_York",
                "2026-02-16T14:07:00Z",
                "2026-02-16T14:15:00Z",
            ),
            (
                "0 0/5 * * * *",
                "America/New_York",
                "2026-02-16T14:07:00Z",
                "2026-02-16T14:10:00Z",
            ),
        ];
        let mut mismatches = Vec::new();
        for (expr, tz, from, expected) in vectors {
            let from: DateTime<Utc> = from.parse().unwrap();
            let schedule = Schedule::Cron {
                expr: (*expr).into(),
                tz: Some((*tz).into()),
            };
            let next = next_run_for_schedule(&schedule, from).unwrap();
            let expected: DateTime<Utc> = expected.parse().unwrap();
            if next != expected {
                mismatches.push(format!(
                    "expr {expr:?} tz {tz} from {from}: got {next}, expected {expected}"
                ));
            }
        }
        assert!(mismatches.is_empty(), "{}", mismatches.join("\n"));
    }
}
