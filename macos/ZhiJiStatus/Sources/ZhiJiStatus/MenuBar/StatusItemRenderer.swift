// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import AppKit
import ZhiJiCore

/// Renders a crisp, zero-jitter status bar image (mini progress ring or waveform glyph + tabular text).
@MainActor
enum StatusItemRenderer {
    static func render(
        snapshot: TrayStatusSnapshot,
        effectiveState: TrayState,
        appearance: NSAppearance
    ) -> NSImage {
        let label = ZhiJiFormatters.compactMenuBarLabel(snapshot: snapshot, effectiveState: effectiveState)
        let isTemplateMode = (effectiveState == .idle || effectiveState == .offline) && label == nil

        let iconSize: CGFloat = 16
        let height: CGFloat = 22
        let gap: CGFloat = label == nil ? 0 : 5
        let horizontalPad: CGFloat = 3

        let isDarkBar = appearance.bestMatch(from: [.darkAqua, .vibrantDark, .aqua, .vibrantLight])
            .map { $0 == .darkAqua || $0 == .vibrantDark } ?? true
        let fgColor: NSColor = isDarkBar
            ? NSColor.white.withAlphaComponent(0.95)
            : NSColor.black.withAlphaComponent(0.88)

        let font = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .medium)
        let attrs: [NSAttributedString.Key: Any] = [
            .font: font,
            .foregroundColor: fgColor,
        ]
        let textSize = label.map { ($0 as NSString).size(withAttributes: attrs) } ?? .zero
        let totalWidth = ceil(horizontalPad * 2 + iconSize + gap + textSize.width)

        let image = NSImage(size: NSSize(width: totalWidth, height: height), flipped: false) { _ in
            let iconRect = NSRect(
                x: horizontalPad,
                y: (height - iconSize) / 2.0,
                width: iconSize,
                height: iconSize
            )

            if isTemplateMode {
                let symbolName = effectiveState == .offline ? "waveform.slash" : "waveform"
                let config = NSImage.SymbolConfiguration(pointSize: 13, weight: .medium)
                if let sym = NSImage(systemSymbolName: symbolName, accessibilityDescription: "闻君")?
                    .withSymbolConfiguration(config) {
                    let symSize = sym.size
                    let drawRect = NSRect(
                        x: iconRect.midX - symSize.width / 2,
                        y: iconRect.midY - symSize.height / 2,
                        width: symSize.width,
                        height: symSize.height
                    )
                    sym.draw(in: drawRect)
                }
                return true
            }

            let palette = ZhiJiTheme.palette(for: effectiveState, activeStageKey: snapshot.activeStageKey)
            let accent = palette.nsPrimary
            let center = NSPoint(x: iconRect.midX, y: iconRect.midY)
            let radius: CGFloat = 6.2

            // Track ring
            let track = NSBezierPath()
            track.appendArc(withCenter: center, radius: radius, startAngle: 0, endAngle: 360)
            track.lineWidth = 2.0
            fgColor.withAlphaComponent(0.22).setStroke()
            track.stroke()

            // Active progress arc (clockwise from 12 o'clock)
            let clamped: CGFloat = switch effectiveState {
            case .completed, .needsAttention, .permissionBlocked: 1.0
            default: max(0.08, min(1.0, CGFloat(snapshot.progress)))
            }
            let arc = NSBezierPath()
            arc.appendArc(
                withCenter: center,
                radius: radius,
                startAngle: 90,
                endAngle: 90 - 360 * clamped,
                clockwise: true
            )
            arc.lineWidth = 2.1
            arc.lineCapStyle = .round
            accent.setStroke()
            arc.stroke()

            // Center dot / badge
            let dotRect = NSRect(x: center.x - 2.1, y: center.y - 2.1, width: 4.2, height: 4.2)
            let dot = NSBezierPath(ovalIn: dotRect)
            accent.setFill()
            dot.fill()

            // Compact tabular label
            if let label {
                let textRect = NSRect(
                    x: iconRect.maxX + gap,
                    y: (height - textSize.height) / 2.0 - 0.5,
                    width: ceil(textSize.width) + 1,
                    height: ceil(textSize.height)
                )
                (label as NSString).draw(in: textRect, withAttributes: attrs)
            }
            return true
        }

        image.isTemplate = isTemplateMode
        return image
    }
}
