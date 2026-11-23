// Harmless test window for the computer_use real-window acceptance (HORO-2572).
// One text field and one button. Every change is written to the state file given
// as argv[1] so the test can observe what actually reached the window:
//   ready pid=<pid> frame=<x>,<y>,<w>,<h>   (CoreGraphics top-left coordinates)
//   clicks=<n> text=<field contents>
import AppKit

let statePath = CommandLine.arguments[1]

final class Fixture: NSObject, NSApplicationDelegate, NSTextFieldDelegate {
  var window: NSWindow!
  var field: NSTextField!
  var clicks = 0

  func write(_ line: String) {
    try? line.write(toFile: statePath, atomically: true, encoding: .utf8)
  }

  func applicationDidFinishLaunching(_ note: Notification) {
    window = NSWindow(
      contentRect: NSRect(x: 200, y: 400, width: 360, height: 140),
      styleMask: [.titled], backing: .buffered, defer: false)
    window.title = "la-gui-fixture"
    field = NSTextField(frame: NSRect(x: 20, y: 80, width: 320, height: 24))
    field.delegate = self
    let button = NSButton(frame: NSRect(x: 20, y: 20, width: 120, height: 32))
    button.title = "Click me"
    button.target = self
    button.action = #selector(hit)
    window.contentView!.addSubview(field)
    window.contentView!.addSubview(button)
    // Never outlive a test that died before it could stop this window.
    DispatchQueue.main.asyncAfter(deadline: .now() + 180) { exit(0) }
    window.makeKeyAndOrderFront(nil)
    NSApp.activate(ignoringOtherApps: true)
    let screenHeight = NSScreen.screens[0].frame.height
    let f = window.frame
    write("ready pid=\(ProcessInfo.processInfo.processIdentifier) frame=\(Int(f.minX)),\(Int(screenHeight - f.maxY)),\(Int(f.width)),\(Int(f.height))")
  }

  @objc func hit() {
    clicks += 1
    write("clicks=\(clicks) text=\(field.stringValue)")
  }

  func controlTextDidChange(_ note: Notification) {
    write("clicks=\(clicks) text=\(field.stringValue)")
  }
}

let app = NSApplication.shared
let fixture = Fixture()
app.delegate = fixture
app.setActivationPolicy(.regular)
app.run()
