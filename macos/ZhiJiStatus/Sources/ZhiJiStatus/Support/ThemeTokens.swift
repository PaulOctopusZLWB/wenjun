// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import AppKit
import SwiftUI
import ZhiJiCore

enum ZhiJiTheme {
    struct Palette {
        let primary: Color
        let secondary: Color
        let glow: Color
        let nsPrimary: NSColor
    }

    static func palette(for state: TrayState, activeStageKey: String?) -> Palette {
        switch state {
        case .offline:
            return Palette(
                primary: Color(red: 0.56, green: 0.60, blue: 0.66),
                secondary: Color(red: 0.42, green: 0.46, blue: 0.52),
                glow: Color.clear,
                nsPrimary: NSColor.secondaryLabelColor
            )
        case .idle:
            return Palette(
                primary: Color(red: 0.48, green: 0.62, blue: 0.78),
                secondary: Color(red: 0.36, green: 0.48, blue: 0.64),
                glow: Color(red: 0.36, green: 0.58, blue: 0.85).opacity(0.18),
                nsPrimary: NSColor(calibratedRed: 0.45, green: 0.62, blue: 0.82, alpha: 1)
            )
        case .permissionBlocked:
            return Palette(
                primary: Color(red: 0.96, green: 0.36, blue: 0.34),
                secondary: Color(red: 0.96, green: 0.62, blue: 0.16),
                glow: Color(red: 0.96, green: 0.36, blue: 0.34).opacity(0.35),
                nsPrimary: NSColor(calibratedRed: 0.95, green: 0.35, blue: 0.32, alpha: 1)
            )
        case .importing:
            return Palette(
                primary: Color(red: 0.14, green: 0.82, blue: 0.92),
                secondary: Color(red: 0.06, green: 0.66, blue: 0.88),
                glow: Color(red: 0.14, green: 0.82, blue: 0.92).opacity(0.38),
                nsPrimary: NSColor(calibratedRed: 0.10, green: 0.76, blue: 0.88, alpha: 1)
            )
        case .processing:
            if activeStageKey == "features" {
                return Palette(
                    primary: Color(red: 0.70, green: 0.44, blue: 0.98),
                    secondary: Color(red: 0.52, green: 0.34, blue: 0.96),
                    glow: Color(red: 0.68, green: 0.42, blue: 0.98).opacity(0.38),
                    nsPrimary: NSColor(calibratedRed: 0.68, green: 0.42, blue: 0.96, alpha: 1)
                )
            }
            if activeStageKey == "sessions" {
                return Palette(
                    primary: Color(red: 0.42, green: 0.54, blue: 0.98),
                    secondary: Color(red: 0.24, green: 0.72, blue: 0.96),
                    glow: Color(red: 0.36, green: 0.58, blue: 0.98).opacity(0.35),
                    nsPrimary: NSColor(calibratedRed: 0.36, green: 0.58, blue: 0.96, alpha: 1)
                )
            }
            return Palette(
                primary: Color(red: 0.24, green: 0.68, blue: 0.99),
                secondary: Color(red: 0.20, green: 0.46, blue: 0.96),
                glow: Color(red: 0.24, green: 0.68, blue: 0.99).opacity(0.40),
                nsPrimary: NSColor(calibratedRed: 0.22, green: 0.62, blue: 0.98, alpha: 1)
            )
        case .recovering:
            return Palette(
                primary: Color(red: 0.98, green: 0.68, blue: 0.16),
                secondary: Color(red: 0.96, green: 0.46, blue: 0.14),
                glow: Color(red: 0.98, green: 0.64, blue: 0.16).opacity(0.40),
                nsPrimary: NSColor(calibratedRed: 0.96, green: 0.62, blue: 0.14, alpha: 1)
            )
        case .enriching:
            return Palette(
                primary: Color(red: 0.16, green: 0.82, blue: 0.60),
                secondary: Color(red: 0.08, green: 0.68, blue: 0.54),
                glow: Color(red: 0.16, green: 0.82, blue: 0.60).opacity(0.38),
                nsPrimary: NSColor(calibratedRed: 0.14, green: 0.76, blue: 0.56, alpha: 1)
            )
        case .needsAttention:
            return Palette(
                primary: Color(red: 0.99, green: 0.56, blue: 0.20),
                secondary: Color(red: 0.95, green: 0.38, blue: 0.18),
                glow: Color(red: 0.99, green: 0.54, blue: 0.18).opacity(0.44),
                nsPrimary: NSColor(calibratedRed: 0.96, green: 0.50, blue: 0.16, alpha: 1)
            )
        case .completed:
            return Palette(
                primary: Color(red: 0.20, green: 0.82, blue: 0.46),
                secondary: Color(red: 0.10, green: 0.68, blue: 0.42),
                glow: Color(red: 0.20, green: 0.82, blue: 0.46).opacity(0.38),
                nsPrimary: NSColor(calibratedRed: 0.18, green: 0.78, blue: 0.44, alpha: 1)
            )
        }
    }
}

/// Smoked-glass visual effect surface matching macOS HUD / Agent Speed translucency.
struct VisualEffectBackdrop: NSViewRepresentable {
    let material: NSVisualEffectView.Material
    let cornerRadius: CGFloat

    func makeNSView(context: Context) -> NSVisualEffectView {
        let view = NSVisualEffectView()
        view.material = material
        view.blendingMode = .behindWindow
        view.state = .active
        view.wantsLayer = true
        view.layer?.cornerRadius = cornerRadius
        view.layer?.masksToBounds = true
        return view
    }

    func updateNSView(_ nsView: NSVisualEffectView, context: Context) {
        nsView.material = material
        nsView.layer?.cornerRadius = cornerRadius
    }
}

/// Agent Speed-inspired segmented LED circular gauge with subtle stage glow.
struct SegmentedGaugeRing: View {
    let progress: Double
    let state: TrayState
    let activeStageKey: String?
    let size: CGFloat
    let segmentCount: Int
    let pulse: Bool

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.colorScheme) private var colorScheme

    var body: some View {
        let palette = ZhiJiTheme.palette(for: state, activeStageKey: activeStageKey)
        let clamped = min(1.0, max(0.0, progress))
        let litCount: Int = {
            switch state {
            case .completed, .needsAttention:
                return segmentCount
            case .idle, .offline, .permissionBlocked:
                return 0
            default:
                return max(1, Int((clamped * Double(segmentCount)).rounded()))
            }
        }()

        ZStack {
            // Subtle smoked dial face
            Circle()
                .fill(
                    colorScheme == .dark
                        ? Color.black.opacity(0.42)
                        : Color.white.opacity(0.72)
                )
                .overlay(
                    Circle()
                        .strokeBorder(
                            colorScheme == .dark ? Color.white.opacity(0.12) : Color.black.opacity(0.08),
                            lineWidth: 1
                        )
                )
                .shadow(color: palette.glow, radius: state.isWorking ? 10 : 6)

            // Segmented LED ticks
            Canvas { context, canvasSize in
                let center = CGPoint(x: canvasSize.width / 2, y: canvasSize.height / 2)
                let radius = min(canvasSize.width, canvasSize.height) * 0.40
                let tickLen = max(3.5, size * 0.105)
                let tickWidth = max(1.6, size * 0.036)
                let inactiveColor = colorScheme == .dark
                    ? Color.white.opacity(0.13)
                    : Color.black.opacity(0.11)

                for i in 0..<segmentCount {
                    let fraction = Double(i) / Double(segmentCount)
                    let angle = (fraction * 2.0 * .pi) - (.pi / 2.0)
                    let innerR = radius - tickLen * 0.5
                    let outerR = radius + tickLen * 0.5
                    let start = CGPoint(
                        x: center.x + cos(angle) * innerR,
                        y: center.y + sin(angle) * innerR
                    )
                    let end = CGPoint(
                        x: center.x + cos(angle) * outerR,
                        y: center.y + sin(angle) * outerR
                    )
                    var path = Path()
                    path.move(to: start)
                    path.addLine(to: end)

                    let isLit = i < litCount
                    let isLeading = state.isWorking && i == max(0, litCount - 1)
                    let tickColor: Color
                    if isLit {
                        tickColor = isLeading && pulse && !reduceMotion
                            ? Color.white
                            : (i % 2 == 0 ? palette.primary : palette.secondary)
                    } else {
                        tickColor = inactiveColor
                    }

                    context.stroke(
                        path,
                        with: .color(tickColor),
                        style: StrokeStyle(lineWidth: tickWidth, lineCap: .round)
                    )
                }
            }

            // Center readout
            centerGlyph(palette: palette)
        }
        .frame(width: size, height: size)
    }

    @ViewBuilder
    private func centerGlyph(palette: ZhiJiTheme.Palette) -> some View {
        switch state {
        case .offline:
            Image(systemName: "bolt.horizontal.circle")
                .font(.system(size: size * 0.30, weight: .medium))
                .foregroundStyle(.secondary)
        case .idle:
            Image(systemName: "waveform")
                .font(.system(size: size * 0.28, weight: .semibold))
                .foregroundStyle(palette.primary)
        case .permissionBlocked:
            Image(systemName: "lock.shield.fill")
                .font(.system(size: size * 0.30, weight: .semibold))
                .foregroundStyle(palette.primary)
        case .needsAttention:
            Image(systemName: "person.wave.2.fill")
                .font(.system(size: size * 0.28, weight: .semibold))
                .foregroundStyle(palette.primary)
        case .completed:
            Image(systemName: "checkmark")
                .font(.system(size: size * 0.30, weight: .bold))
                .foregroundStyle(palette.primary)
        case .importing, .processing, .recovering, .enriching:
            VStack(spacing: 0) {
                Text("\(ZhiJiFormatters.progressPercent(progress))")
                    .font(.system(size: size * 0.27, weight: .bold, design: .rounded).monospacedDigit())
                    .foregroundStyle(.primary)
                Text("%")
                    .font(.system(size: max(8, size * 0.13), weight: .medium, design: .rounded))
                    .foregroundStyle(.secondary)
            }
        }
    }
}
