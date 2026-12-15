// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import AppKit
import SwiftUI

/// Hosts DashboardView in a transient popover anchored below the status bar item (with macOS 26 appearance fix).
@MainActor
final class DashboardController: NSObject, NSPopoverDelegate {
    private static let screenMargin: CGFloat = 28

    private let model: AppModel
    private var popover: NSPopover?
    private var closedAt: TimeInterval = 0
    private var appearanceObservation: NSKeyValueObservation?
    var onVisibilityChange: ((Bool) -> Void)?

    init(model: AppModel) {
        self.model = model
    }

    var isShown: Bool { popover?.isShown ?? false }

    func toggle(relativeTo view: NSView) {
        if isShown {
            close()
        } else if ProcessInfo.processInfo.systemUptime - closedAt > 0.15 {
            show(relativeTo: view)
        }
    }

    func show(relativeTo view: NSView) {
        guard !isShown else { return }
        let pop = NSPopover()
        pop.behavior = .transient
        pop.animates = !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        pop.delegate = self

        let root = DashboardView(model: model, maxHeight: Self.maxHeight(below: view))
            .fixedSize(horizontal: false, vertical: true)
        let host = NSHostingController(rootView: root)
        host.sizingOptions = [.preferredContentSize]
        pop.contentViewController = host
        self.popover = pop

        applyAppearance()
        appearanceObservation = NSApp.observe(\.effectiveAppearance) { [weak self] _, _ in
            MainActor.assumeIsolated { self?.applyAppearance() }
        }

        NSApp.activate()
        pop.show(relativeTo: view.bounds, of: view, preferredEdge: .minY)
        pop.contentViewController?.view.window?.makeKey()
        onVisibilityChange?(true)
    }

    func close() {
        popover?.performClose(nil)
    }

    func popoverDidClose(_ notification: Notification) {
        model.audioPlayer.stop()
        appearanceObservation = nil
        closedAt = ProcessInfo.processInfo.systemUptime
        popover?.contentViewController = nil
        popover = nil
        onVisibilityChange?(false)
    }

    /// On macOS 26+, a menu-bar popover otherwise inherits the menu bar's wallpaper appearance rather than system Dark/Light mode.
    private func applyAppearance() {
        guard let popover else { return }
        if #available(macOS 26, *) {
            let dark = NSApp.effectiveAppearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
            let wanted = NSAppearance(named: dark ? .darkAqua : .aqua)
            if popover.appearance?.name != wanted?.name {
                popover.appearance = wanted
            }
        }
    }

    private static func maxHeight(below view: NSView) -> CGFloat? {
        guard let window = view.window, let screen = window.screen ?? NSScreen.main else { return nil }
        let anchor = window.convertToScreen(view.convert(view.bounds, to: nil))
        let available = anchor.minY - screen.visibleFrame.minY - screenMargin
        return available > 260 ? available : nil
    }
}
