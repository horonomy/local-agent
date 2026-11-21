//! Native macOS input backend for `computer_use` (HORO-2572).
//!
//! Window discovery uses `CGWindowListCopyWindowInfo` and input uses
//! `CGEventPost`. Both are plain CoreGraphics calls, so no helper process is
//! started and no AppKit or AppleScript is involved.
//!
//! Permission handling: posting events needs the Accessibility permission of
//! the responsible process (the terminal or app that launched the binary).
//! [`AXIsProcessTrusted`] only *reads* that state; this code never prompts for
//! it and never tries to obtain it by other means.
//!
//! Limits, stated plainly:
//! - the frontmost window is the front-most normal (layer 0) on-screen window
//!   owned by the application that reports itself active through the
//!   Accessibility API; if no window can be tied to an active application the
//!   query fails rather than guess;
//! - the bundle id is not reported (it would need AppKit), so allowlist
//!   entries given as bundle ids never match here and fail closed; use the app
//!   name;
//! - the window title is empty unless the process also holds Screen Recording
//!   permission, so a `App::Title` allowlist entry fails closed without it;
//! - typing re-checks that the same application is still active every few
//!   characters and stops if not; characters already sent stay sent;
//! - a click is refused unless the top-most window at that point (any layer)
//!   belongs to the active application;
//! - posted events carry no modifier flags, so keys the user physically holds
//!   do not combine with the agent's input;
//! - typed characters go out as Unicode key events with the key code fixed at
//!   0, so they do not depend on the keyboard layout; applications that read
//!   physical key codes instead of text will not see them as typing.

use crate::computer_use::{BackendError, Bounds, DesktopBackend, WindowInfo};
use async_trait::async_trait;
use core_foundation::ConcreteCFType;
use core_foundation::base::{CFType, CFTypeRef, TCFType};
use core_foundation::boolean::CFBoolean;
use core_foundation::dictionary::CFDictionary;
use core_foundation::number::CFNumber;
use core_foundation::string::CFString;
use core_foundation::string::CFStringRef;
use core_graphics::display::{CGDisplay, CGPoint, CGRect};
use core_graphics::event::{
    CGEvent, CGEventFlags, CGEventTapLocation, CGEventType, CGMouseButton, EventField,
};
use core_graphics::event_source::{CGEventSource, CGEventSourceStateID};
use core_graphics::window::{
    copy_window_info, kCGNullWindowID, kCGWindowAlpha, kCGWindowBounds, kCGWindowLayer,
    kCGWindowListExcludeDesktopElements, kCGWindowListOptionOnScreenOnly, kCGWindowName,
    kCGWindowOwnerName, kCGWindowOwnerPID,
};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

#[link(name = "ApplicationServices", kind = "framework")]
unsafe extern "C" {
    fn AXIsProcessTrusted() -> bool;
    fn AXUIElementCreateApplication(pid: i32) -> CFTypeRef;
    fn AXUIElementCopyAttributeValue(
        element: CFTypeRef,
        attribute: CFStringRef,
        value: *mut CFTypeRef,
    ) -> i32;
}

const PERMISSION_MESSAGE: &str = "Accessibility permission is not granted to the process that launched this binary; enable it in System Settings > Privacy & Security > Accessibility. ZeroClaw does not request or grant it";
const CLICK_HOLD: Duration = Duration::from_millis(30);
const KEY_GAP: Duration = Duration::from_millis(8);
const FOCUS_RECHECK_EVERY: usize = 8;

pub struct MacosBackend;

impl MacosBackend {
    pub fn new() -> Self {
        Self
    }
}

impl Default for MacosBackend {
    fn default() -> Self {
        Self::new()
    }
}

fn require_accessibility() -> Result<(), BackendError> {
    // SAFETY: argument-free read-only query of the process's TCC state.
    if unsafe { AXIsProcessTrusted() } {
        Ok(())
    } else {
        Err(BackendError::PermissionMissing(PERMISSION_MESSAGE.into()))
    }
}

fn event_source() -> Result<CGEventSource, BackendError> {
    CGEventSource::new(CGEventSourceStateID::HIDSystemState)
        .map_err(|()| BackendError::Failed("could not create a CoreGraphics event source".into()))
}

/// Sets the flag when dropped, so a cancelled or timed-out call stops a
/// blocking typing loop before its next event.
struct CancelOnDrop(Arc<AtomicBool>);

impl Drop for CancelOnDrop {
    fn drop(&mut self) {
        self.0.store(true, Ordering::SeqCst);
    }
}

fn dict_value<T: ConcreteCFType>(
    dict: &CFDictionary<CFString, CFType>,
    key: *const std::ffi::c_void,
) -> Option<T> {
    // SAFETY: `key` is one of the static kCGWindow* CFStrings; the value is
    // retained by the dictionary and wrapped under the get rule (retained again).
    let key = unsafe { CFString::wrap_under_get_rule(key as _) };
    dict.find(&key).and_then(|v| v.downcast::<T>())
}

/// Whether the application owning `pid` is the active one (receives keyboard
/// input), asked of that application's own accessibility element.
///
/// Window order alone is not enough: an application can own the front-most
/// window without being the active one, and keystrokes go to the active one.
/// This per-application query is used instead of the system-wide "focused
/// application" attribute, which fails for processes outside a full GUI login
/// session. Any failure counts as "not frontmost", so callers fail closed.
fn is_frontmost_app(pid: i64) -> bool {
    let Ok(pid) = i32::try_from(pid) else {
        return false;
    };
    // SAFETY: the element and the copied attribute follow the CF create/copy
    // rule, so each is wrapped (and later released) exactly once.
    unsafe {
        let app = AXUIElementCreateApplication(pid);
        if app.is_null() {
            return false;
        }
        let app = CFType::wrap_under_create_rule(app);
        let attribute = CFString::from_static_string("AXFrontmost");
        let mut value: CFTypeRef = std::ptr::null();
        let status = AXUIElementCopyAttributeValue(
            app.as_CFTypeRef(),
            attribute.as_concrete_TypeRef(),
            &mut value,
        );
        if status != 0 || value.is_null() {
            return false;
        }
        CFType::wrap_under_create_rule(value)
            .downcast_into::<CFBoolean>()
            .is_some_and(bool::from)
    }
}

/// The chosen window plus the pid of its owner, so callers can keep checking
/// that the same application stays active.
fn frontmost_with_pid() -> Result<(WindowInfo, i64), BackendError> {
    let mut asked: std::collections::HashMap<i64, bool> = std::collections::HashMap::new();
    let windows = copy_window_info(
        kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements,
        kCGNullWindowID,
    )
    .ok_or_else(|| BackendError::Failed("the window list is unavailable".into()))?;
    for item in windows.iter() {
        // SAFETY: each element of the window list is a CFDictionary.
        let dict: CFDictionary<CFString, CFType> =
            unsafe { CFDictionary::wrap_under_get_rule(*item as _) };
        let layer =
            dict_value::<CFNumber>(&dict, unsafe { kCGWindowLayer } as _).and_then(|n| n.to_i64());
        let alpha = dict_value::<CFNumber>(&dict, unsafe { kCGWindowAlpha } as _)
            .and_then(|n| n.to_f64())
            .unwrap_or(1.0);
        let owner = dict_value::<CFNumber>(&dict, unsafe { kCGWindowOwnerPID } as _)
            .and_then(|n| n.to_i64());
        if layer != Some(0) || alpha <= 0.0 {
            continue;
        }
        let Some(owner) = owner else {
            continue;
        };
        if !*asked
            .entry(owner)
            .or_insert_with(|| is_frontmost_app(owner))
        {
            continue;
        }
        let Some(bounds_dict) = dict_value::<CFDictionary>(&dict, unsafe { kCGWindowBounds } as _)
        else {
            continue;
        };
        let Some(rect) = CGRect::from_dict_representation(&bounds_dict) else {
            continue;
        };
        if rect.size.width < 1.0 || rect.size.height < 1.0 {
            continue;
        }
        let app_name = dict_value::<CFString>(&dict, unsafe { kCGWindowOwnerName } as _)
            .map(|s| s.to_string())
            .unwrap_or_default();
        if app_name.is_empty() {
            continue;
        }
        let title = dict_value::<CFString>(&dict, unsafe { kCGWindowName } as _)
            .map(|s| s.to_string())
            .unwrap_or_default();
        return Ok((
            WindowInfo {
                app_name,
                bundle_id: None,
                title,
                bounds: Bounds {
                    x: rect.origin.x.floor() as i64,
                    y: rect.origin.y.floor() as i64,
                    width: rect.size.width.floor() as i64,
                    height: rect.size.height.floor() as i64,
                },
            },
            owner,
        ));
    }
    Err(BackendError::Failed(
        "no on-screen application window".into(),
    ))
}

fn frontmost() -> Result<WindowInfo, BackendError> {
    frontmost_with_pid().map(|(window, _)| window)
}

/// System processes that keep one transparent window per display, exactly the
/// display's size, above everything. The Dock does it to catch desktop clicks;
/// Notification Center does it to host banners and widgets. Neither draws
/// anything over the target, so neither may count as covering it. A banner or
/// the Dock bar itself is smaller than the display and still does.
///
/// The owner name is only a label any app can choose, so the owning process
/// must also run from the sealed system volume under `/System/`, which System
/// Integrity Protection keeps unwritable. `/System/Volumes/` is excluded: it
/// mounts the writable Data volume, so a path there proves nothing. A look-alike
/// window from another app still counts as covering.
const SYSTEM_DISPLAY_OVERLAY_OWNERS: [&str; 2] = ["Dock", "Notification Center"];

fn is_system_executable_path(path: &str) -> bool {
    path.starts_with("/System/") && !path.starts_with("/System/Volumes/") && !path.contains("/../")
}

fn executable_path(pid: i64) -> Option<String> {
    let pid = i32::try_from(pid).ok().filter(|p| *p > 0)?;
    let mut buf = vec![0u8; 4096];
    // SAFETY: the buffer is valid for the stated length; proc_pidpath writes at most that many bytes.
    let len = unsafe { libc::proc_pidpath(pid, buf.as_mut_ptr().cast(), buf.len() as u32) };
    if len <= 0 {
        return None;
    }
    buf.truncate(len as usize);
    String::from_utf8(buf).ok()
}

fn is_system_display_overlay(owner_name: &str, layer: Option<i64>, rect: &CGRect) -> bool {
    SYSTEM_DISPLAY_OVERLAY_OWNERS.contains(&owner_name)
        && layer.is_some_and(|l| l > 0)
        && CGDisplay::active_displays().is_ok_and(|ids| {
            ids.into_iter().any(|id| {
                let b = CGDisplay::new(id).bounds();
                b.origin.x == rect.origin.x
                    && b.origin.y == rect.origin.y
                    && b.size.width == rect.size.width
                    && b.size.height == rect.size.height
            })
        })
}

/// Pid of the top-most on-screen window (any layer: alerts, panels, menus)
/// that contains the point. A click is only sent when this is the active
/// application, so a window drawn over the target cannot receive it.
fn owner_at_point(point: CGPoint) -> Option<i64> {
    let windows = copy_window_info(
        kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements,
        kCGNullWindowID,
    )?;
    for item in windows.iter() {
        // SAFETY: each element of the window list is a CFDictionary.
        let dict: CFDictionary<CFString, CFType> =
            unsafe { CFDictionary::wrap_under_get_rule(*item as _) };
        let alpha = dict_value::<CFNumber>(&dict, unsafe { kCGWindowAlpha } as _)
            .and_then(|n| n.to_f64())
            .unwrap_or(1.0);
        let rect = dict_value::<CFDictionary>(&dict, unsafe { kCGWindowBounds } as _)
            .and_then(|b| CGRect::from_dict_representation(&b));
        let Some(rect) = rect else {
            continue;
        };
        if alpha <= 0.0 || rect.size.width < 1.0 || rect.size.height < 1.0 || !rect.contains(&point)
        {
            continue;
        }
        let layer =
            dict_value::<CFNumber>(&dict, unsafe { kCGWindowLayer } as _).and_then(|n| n.to_i64());
        let owner_name = dict_value::<CFString>(&dict, unsafe { kCGWindowOwnerName } as _)
            .map(|n| n.to_string())
            .unwrap_or_default();
        let pid = dict_value::<CFNumber>(&dict, unsafe { kCGWindowOwnerPID } as _)
            .and_then(|n| n.to_i64());
        if is_system_display_overlay(&owner_name, layer, &rect)
            && pid
                .and_then(executable_path)
                .is_some_and(|p| is_system_executable_path(&p))
        {
            continue;
        }
        return pid;
    }
    None
}

fn mouse(kind: CGEventType, point: CGPoint) -> Result<CGEvent, BackendError> {
    let event = CGEvent::new_mouse_event(event_source()?, kind, point, CGMouseButton::Left)
        .map_err(|()| BackendError::Failed("could not create a mouse event".into()))?;
    // A click-state of 0 is ignored by AppKit for activation and button
    // actions; a single click is state 1.
    event.set_integer_value_field(EventField::MOUSE_EVENT_CLICK_STATE, 1);
    // Events inherit the modifiers the user is physically holding; clear them
    // so a held Cmd or Ctrl cannot turn the agent's input into a shortcut.
    event.set_flags(CGEventFlags::CGEventFlagNull);
    Ok(event)
}

/// macOS virtual key codes (ANSI layout) for the keys the tool's guard allows.
fn key_code(key: &str) -> Option<u16> {
    Some(match key.to_ascii_lowercase().as_str() {
        "enter" | "return" => 36,
        "tab" => 48,
        "space" => 49,
        "backspace" => 51,
        "escape" => 53,
        "delete" => 117,
        "home" => 115,
        "end" => 119,
        "pageup" => 116,
        "pagedown" => 121,
        "left" => 123,
        "right" => 124,
        "down" => 125,
        "up" => 126,
        "f1" => 122,
        "f2" => 120,
        "f3" => 99,
        "f4" => 118,
        "f5" => 96,
        "f6" => 97,
        "f7" => 98,
        "f8" => 100,
        "f9" => 101,
        "f10" => 109,
        "f11" => 103,
        "f12" => 111,
        "a" => 0,
        "s" => 1,
        "d" => 2,
        "f" => 3,
        "h" => 4,
        "g" => 5,
        "z" => 6,
        "x" => 7,
        "c" => 8,
        "v" => 9,
        "b" => 11,
        "q" => 12,
        "w" => 13,
        "e" => 14,
        "r" => 15,
        "y" => 16,
        "t" => 17,
        "1" => 18,
        "2" => 19,
        "3" => 20,
        "4" => 21,
        "6" => 22,
        "5" => 23,
        "9" => 25,
        "7" => 26,
        "8" => 28,
        "0" => 29,
        "o" => 31,
        "u" => 32,
        "i" => 34,
        "p" => 35,
        "l" => 37,
        "j" => 38,
        "k" => 40,
        "n" => 45,
        "m" => 46,
        _ => return None,
    })
}

fn post_key(code: u16, text: Option<&str>) -> Result<(), BackendError> {
    for down in [true, false] {
        let event = CGEvent::new_keyboard_event(event_source()?, code, down)
            .map_err(|()| BackendError::Failed("could not create a key event".into()))?;
        event.set_flags(CGEventFlags::CGEventFlagNull);
        if let Some(text) = text {
            event.set_string(text);
        }
        event.post(CGEventTapLocation::HID);
    }
    Ok(())
}

#[async_trait]
impl DesktopBackend for MacosBackend {
    async fn frontmost_window(&self) -> Result<WindowInfo, BackendError> {
        require_accessibility()?;
        tokio::task::spawn_blocking(frontmost)
            .await
            .map_err(|e| BackendError::Failed(format!("window query task failed: {e}")))?
    }

    async fn click(&self, x: i64, y: i64) -> Result<(), BackendError> {
        require_accessibility()?;
        // Down and up run on a blocking thread, which a timeout cannot cancel
        // half way: dropping this future between them would leave the user's
        // button logically held down.
        tokio::task::spawn_blocking(move || {
            let point = CGPoint::new(x as f64, y as f64);
            let (_, active) = frontmost_with_pid()?;
            if owner_at_point(point) != Some(active) {
                return Err(BackendError::Failed(
                    "the point is covered by another window or application".into(),
                ));
            }
            let (moved, down, up) = (
                mouse(CGEventType::MouseMoved, point)?,
                mouse(CGEventType::LeftMouseDown, point)?,
                mouse(CGEventType::LeftMouseUp, point)?,
            );
            moved.post(CGEventTapLocation::HID);
            std::thread::sleep(CLICK_HOLD);
            down.post(CGEventTapLocation::HID);
            std::thread::sleep(CLICK_HOLD);
            up.post(CGEventTapLocation::HID);
            Ok(())
        })
        .await
        .map_err(|e| BackendError::Failed(format!("click task failed: {e}")))?
    }

    async fn type_text(&self, text: &str) -> Result<(), BackendError> {
        require_accessibility()?;
        let cancelled = Arc::new(AtomicBool::new(false));
        let _stop = CancelOnDrop(cancelled.clone());
        let text = text.to_owned();
        tokio::task::spawn_blocking(move || {
            let (_, active) = frontmost_with_pid()?;
            for (i, ch) in text.chars().enumerate() {
                if cancelled.load(Ordering::SeqCst) {
                    return Err(BackendError::Failed("typing was cancelled".into()));
                }
                // Typing takes seconds; stop if the user switched applications.
                if i % FOCUS_RECHECK_EVERY == 0 && !is_frontmost_app(active) {
                    return Err(BackendError::Failed(
                        "the target application is no longer active; typing stopped".into(),
                    ));
                }
                let mut buf = [0u8; 4];
                post_key(0, Some(ch.encode_utf8(&mut buf)))?;
                std::thread::sleep(KEY_GAP);
            }
            Ok(())
        })
        .await
        .map_err(|e| BackendError::Failed(format!("typing task failed: {e}")))?
    }

    async fn press_key(&self, key: &str) -> Result<(), BackendError> {
        require_accessibility()?;
        let code = key_code(key)
            .ok_or_else(|| BackendError::Unsupported("no key code for that key".into()))?;
        post_key(code, None)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_key_the_guard_allows_has_a_key_code() {
        let mut keys: Vec<String> = ('a'..='z').chain('0'..='9').map(String::from).collect();
        keys.extend((1..=12).map(|n| format!("f{n}")));
        keys.extend(
            [
                "enter",
                "return",
                "tab",
                "escape",
                "space",
                "backspace",
                "delete",
                "up",
                "down",
                "left",
                "right",
                "home",
                "end",
                "pageup",
                "pagedown",
            ]
            .map(String::from),
        );
        for key in keys {
            assert!(key_code(&key).is_some(), "{key}");
            assert!(key_code(&key.to_uppercase()).is_some(), "{key}");
        }
        assert!(key_code("cmd").is_none());
    }

    #[test]
    fn only_a_display_sized_system_window_is_ignored_by_the_cover_check() {
        use core_graphics::display::CGSize;
        let main = CGDisplay::main().bounds();
        let small = CGRect::new(&CGPoint::new(0.0, 0.0), &CGSize::new(40.0, 40.0));
        assert!(is_system_display_overlay("Dock", Some(20), &main));
        assert!(is_system_display_overlay(
            "Notification Center",
            Some(21),
            &main
        ));
        assert!(!is_system_display_overlay("Dock", Some(20), &small));
        assert!(!is_system_display_overlay(
            "Notification Center",
            Some(21),
            &small
        ));
        assert!(!is_system_display_overlay("Safari", Some(20), &main));
        assert!(!is_system_display_overlay("Dock", Some(0), &main));
        assert!(!is_system_display_overlay(
            "Notification Center",
            Some(0),
            &main
        ));
    }

    #[test]
    fn only_a_sip_protected_executable_counts_as_a_system_overlay() {
        assert!(is_system_executable_path(
            "/System/Library/CoreServices/Dock.app/Contents/MacOS/Dock"
        ));
        assert!(!is_system_executable_path(
            "/Applications/Evil.app/Contents/MacOS/Dock"
        ));
        assert!(!is_system_executable_path("/tmp/System/Dock"));
        assert!(!is_system_executable_path("/System/../tmp/evil"));
        assert!(!is_system_executable_path(
            "/System/Volumes/Data/Users/x/Dock"
        ));
        assert_eq!(executable_path(-1), None);
        assert_eq!(executable_path(0), None);
        assert_eq!(executable_path(i64::MAX), None);
        assert_eq!(executable_path(i64::from(i32::MAX)), None);
        assert!(
            executable_path(i64::from(std::process::id()))
                .is_some_and(|p| !is_system_executable_path(&p))
        );
    }

    #[test]
    fn key_codes_are_unique_per_key() {
        let mut seen = std::collections::HashSet::new();
        for key in ('a'..='z').chain('0'..='9') {
            assert!(seen.insert(key_code(&key.to_string()).unwrap()), "{key}");
        }
    }
}
