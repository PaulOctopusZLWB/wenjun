// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import AppKit
import ZhiJiCore

/// Owns the macOS menu bar status item: left-click toggles Dashboard popover, right/ctrl/opt-click opens QuickMenu.
@MainActor
final class StatusItemController: NSObject, NSMenuDelegate {
    private static let autosaveName = "ZhiJiStatusMenuBarItem"

    private let model: AppModel
    private let item: NSStatusItem
    private var isHighlighted = false
    private var isMenuScheduled = false
    private var appearanceObservation: NSKeyValueObservation?

    init(model: AppModel) {
        self.model = model
        self.item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        super.init()
        item.autosaveName = Self.autosaveName
        item.isVisible = true
        if let button = item.button {
            configure(button)
        }
        update()
    }

    var anchorView: NSView? { item.button }

    func setHighlighted(_ highlighted: Bool) {
        isHighlighted = highlighted
        applyHighlight()
        reapplyHighlightAfterTracking()
    }

    func update() {
        guard let button = item.button else { return }
        let appearance = button.effectiveAppearance
        let image = StatusItemRenderer.render(
            snapshot: model.snapshot,
            effectiveState: model.effectiveState,
            appearance: appearance
        )
        button.image = image
        button.toolTip = "闻君 · \(model.snapshot.headline)"
    }

    private func configure(_ button: NSStatusBarButton) {
        button.title = ""
        button.imageScaling = .scaleNone
        button.imagePosition = .imageOnly
        button.focusRingType = .none
        button.target = self
        button.action = #selector(handleClick(_:))
        button.sendAction(on: [.leftMouseDown, .rightMouseDown])
        button.setAccessibilityLabel("闻君状态")

        appearanceObservation = button.observe(\.effectiveAppearance) { [weak self] _, _ in
            MainActor.assumeIsolated { self?.update() }
        }
    }

    @objc private func handleClick(_ sender: NSStatusBarButton) {
        guard item.menu == nil else { return }
        let event = NSApp.currentEvent
        let isSecondary = event?.type == .rightMouseDown
            || event?.type == .rightMouseUp
            || !(event?.modifierFlags.intersection([.option, .control]).isEmpty ?? true)
        if isSecondary {
            scheduleQuickMenu()
        } else {
            model.commands?.toggleDashboard()
            reapplyHighlightAfterTracking()
        }
    }

    private func scheduleQuickMenu() {
        guard !isMenuScheduled else { return }
        isMenuScheduled = true
        RunLoop.main.perform(inModes: [.default]) { [weak self] in
            MainActor.assumeIsolated { self?.showQuickMenu() }
        }
    }

    private func showQuickMenu() {
        isMenuScheduled = false
        guard let button = item.button, item.menu == nil else { return }
        let menu = QuickMenuFactory.buildMenu(model: model)
        menu.delegate = self
        item.menu = menu
        button.performClick(nil)
    }

    func menuDidClose(_ menu: NSMenu) {
        guard item.menu === menu else { return }
        item.menu = nil
        reapplyHighlightAfterTracking()
    }

    private func applyHighlight() {
        guard let button = item.button, item.menu == nil, button.isHighlighted != isHighlighted else { return }
        button.highlight(isHighlighted)
    }

    private func reapplyHighlightAfterTracking() {
        RunLoop.main.perform(inModes: [.default]) { [weak self] in
            MainActor.assumeIsolated { self?.applyHighlight() }
        }
    }
}
