// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import AppKit
import Foundation

// Single-instance guard so launching `/Applications/闻君.app` twice never duplicates the menu bar icon.
if let bundleId = Bundle.main.bundleIdentifier {
    let others = NSRunningApplication.runningApplications(withBundleIdentifier: bundleId)
        .filter { $0.processIdentifier != ProcessInfo.processInfo.processIdentifier }
    if !others.isEmpty {
        exit(0)
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = AppDelegate()
app.delegate = delegate
app.run()
