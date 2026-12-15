// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import AppKit
import SwiftUI
import ZhiJiCore

/// Ensures SwiftUI buttons and drag gestures inside a non-activating panel respond on the very first click.
@MainActor
private final class FirstMouseHostingView<Content: View>: NSHostingView<Content> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override var mouseDownCanMoveWindow: Bool { false }
    override var needsPanelToBecomeKey: Bool { false }
}

/// Transparent container handling drag-to-move, soft edge snapping, double-click, and right-click menu.
@MainActor
private final class HUDContainerView: NSView {
    var onDragStart: ((NSPoint) -> Void)?
    var onDragMove: ((NSPoint) -> Void)?
    var onDragEnd: (() -> Void)?
    var onDoubleClick: (() -> Void)?
    var onRightClick: ((NSEvent) -> Void)?

    private var dragOriginScreen: NSPoint?

    override var isOpaque: Bool { false }
    override var mouseDownCanMoveWindow: Bool { false }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override var needsPanelToBecomeKey: Bool { false }

    override func mouseDown(with event: NSEvent) {
        if event.clickCount == 2 {
            onDoubleClick?()
            return
        }
        if event.modifierFlags.contains(.control) {
            onRightClick?(event)
            return
        }
        dragOriginScreen = NSEvent.mouseLocation
        onDragStart?(NSEvent.mouseLocation)
    }

    override func mouseDragged(with event: NSEvent) {
        guard dragOriginScreen != nil else { return }
        onDragMove?(NSEvent.mouseLocation)
    }

    override func mouseUp(with event: NSEvent) {
        if dragOriginScreen != nil {
            dragOriginScreen = nil
            onDragEnd?()
        }
    }

    override func rightMouseDown(with event: NSEvent) {
        onRightClick?(event)
    }
}

@MainActor
final class FloatingHUDController {
    private static let snapMargin: CGFloat = 16
    private static let snapThreshold: CGFloat = 22

    private let model: AppModel
    private let panel = FloatingHUDPanel()
    private let container = HUDContainerView()
    private let hostView: FirstMouseHostingView<FloatingHUDView>

    private var dragStartMouse: NSPoint = .zero
    private var dragStartFrameOrigin: NSPoint = .zero
    private var isVisible = false
    private var hasPlaced = false

    init(model: AppModel) {
        self.model = model
        self.hostView = FirstMouseHostingView(rootView: FloatingHUDView(model: model))
        setupViews()
    }

    private func setupViews() {
        container.wantsLayer = true
        container.layer?.backgroundColor = NSColor.clear.cgColor
        hostView.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(hostView)
        NSLayoutConstraint.activate([
            hostView.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            hostView.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            hostView.topAnchor.constraint(equalTo: container.topAnchor),
            hostView.bottomAnchor.constraint(equalTo: container.bottomAnchor),
        ])
        panel.contentView = container

        container.onDragStart = { [weak self] mouse in
            guard let self else { return }
            self.dragStartMouse = mouse
            self.dragStartFrameOrigin = self.panel.frame.origin
        }
        container.onDragMove = { [weak self] mouse in
            guard let self else { return }
            let dx = mouse.x - self.dragStartMouse.x
            let dy = mouse.y - self.dragStartMouse.y
            let next = NSPoint(x: self.dragStartFrameOrigin.x + dx, y: self.dragStartFrameOrigin.y + dy)
            self.panel.setFrameOrigin(next)
        }
        container.onDragEnd = { [weak self] in
            self?.snapAndPersistPosition()
        }
        container.onDoubleClick = { [weak self] in
            self?.model.commands?.showDashboard()
        }
        container.onRightClick = { [weak self] event in
            guard let self else { return }
            let menu = QuickMenuFactory.buildMenu(model: self.model)
            NSMenu.popUpContextMenu(menu, with: event, for: self.container)
        }
    }

    func update() {
        hostView.rootView = FloatingHUDView(model: model)
        resizePreservingTopEdge()

        let wantVisible = model.shouldShowHUD
        if wantVisible && !isVisible {
            show()
        } else if !wantVisible && isVisible {
            hide()
        }
    }

    func resetPosition() {
        model.settings.clearSavedHUDOrigins()
        hasPlaced = false
        placeOnScreen()
    }

    func shutdown() {
        panel.orderOut(nil)
        isVisible = false
    }

    private func show() {
        if !hasPlaced {
            placeOnScreen()
        }
        isVisible = true
        let reduceMotion = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        if reduceMotion {
            panel.alphaValue = 1
            panel.orderFrontRegardless()
        } else {
            panel.alphaValue = 0
            panel.orderFrontRegardless()
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.22
                panel.animator().alphaValue = 1
            }
        }
    }

    private func hide() {
        isVisible = false
        let reduceMotion = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        if reduceMotion {
            panel.orderOut(nil)
        } else {
            NSAnimationContext.runAnimationGroup({ ctx in
                ctx.duration = 0.25
                panel.animator().alphaValue = 0
            }, completionHandler: { [weak self] in
                Task { @MainActor in
                    guard let self, !self.isVisible else { return }
                    self.panel.orderOut(nil)
                }
            })
        }
    }

    private func resizePreservingTopEdge() {
        let fitting = hostView.fittingSize
        guard fitting.width > 10, fitting.height > 10 else { return }
        var frame = panel.frame
        let oldTop = frame.maxY
        if abs(frame.size.width - fitting.width) > 0.5 || abs(frame.size.height - fitting.height) > 0.5 {
            frame.size = fitting
            if hasPlaced {
                frame.origin.y = oldTop - fitting.height
            }
            panel.setFrame(frame, display: true)
        }
    }

    private func placeOnScreen() {
        let screen = NSScreen.main ?? NSScreen.screens.first
        guard let screen else { return }
        resizePreservingTopEdge()
        let size = panel.frame.size
        let key = screenIdentifier(screen)
        let visible = screen.visibleFrame

        let origin: CGPoint
        if let saved = model.settings.savedHUDOrigin(for: key) {
            origin = clamp(origin: saved, size: size, within: visible)
        } else {
            origin = CGPoint(
                x: visible.maxX - size.width - Self.snapMargin,
                y: visible.maxY - size.height - Self.snapMargin
            )
        }
        panel.setFrameOrigin(origin)
        hasPlaced = true
    }

    private func snapAndPersistPosition() {
        let center = NSPoint(x: panel.frame.midX, y: panel.frame.midY)
        let screen = NSScreen.screens.first(where: { $0.frame.contains(center) }) ?? NSScreen.main
        guard let screen else { return }
        let visible = screen.visibleFrame
        let size = panel.frame.size
        var origin = clamp(origin: panel.frame.origin, size: size, within: visible)

        let leftEdge = visible.minX + Self.snapMargin
        let rightEdge = visible.maxX - size.width - Self.snapMargin
        let bottomEdge = visible.minY + Self.snapMargin
        let topEdge = visible.maxY - size.height - Self.snapMargin

        if abs(origin.x - leftEdge) < Self.snapThreshold { origin.x = leftEdge }
        if abs(origin.x - rightEdge) < Self.snapThreshold { origin.x = rightEdge }
        if abs(origin.y - bottomEdge) < Self.snapThreshold { origin.y = bottomEdge }
        if abs(origin.y - topEdge) < Self.snapThreshold { origin.y = topEdge }

        panel.setFrameOrigin(origin)
        model.settings.saveHUDOrigin(origin, for: screenIdentifier(screen))
    }

    private func clamp(origin: CGPoint, size: CGSize, within visible: NSRect) -> CGPoint {
        let minX = visible.minX + 8
        let maxX = max(minX, visible.maxX - size.width - 8)
        let minY = visible.minY + 8
        let maxY = max(minY, visible.maxY - size.height - 8)
        return CGPoint(
            x: min(max(origin.x, minX), maxX),
            y: min(max(origin.y, minY), maxY)
        )
    }

    private func screenIdentifier(_ screen: NSScreen) -> String {
        if let num = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber {
            return "display-\(num.uint32Value)"
        }
        return "display-default"
    }
}
