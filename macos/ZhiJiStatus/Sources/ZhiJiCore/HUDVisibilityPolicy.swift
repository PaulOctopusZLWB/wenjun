// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import Foundation

public enum HUDDisplayMode: String, Codable, CaseIterable, Sendable {
    case smartAuto = "smart_auto"
    case alwaysOn = "always_on"
    case hidden = "hidden"

    public var displayName: String {
        switch self {
        case .smartAuto: return "智能自动"
        case .alwaysOn: return "常驻桌面"
        case .hidden: return "仅顶端栏"
        }
    }

    public var next: HUDDisplayMode {
        switch self {
        case .smartAuto: return .alwaysOn
        case .alwaysOn: return .hidden
        case .hidden: return .smartAuto
        }
    }
}

public struct HUDPresentation: Equatable, Sendable {
    public let shouldShow: Bool
    public let effectiveState: TrayState
    public let autoHideAfterSeconds: TimeInterval?

    public init(
        shouldShow: Bool,
        effectiveState: TrayState,
        autoHideAfterSeconds: TimeInterval? = nil
    ) {
        self.shouldShow = shouldShow
        self.effectiveState = effectiveState
        self.autoHideAfterSeconds = autoHideAfterSeconds
    }
}

public enum HUDVisibilityPolicy {
    public static let completedHoldSeconds: TimeInterval = 12.0

    public static func parseISO8601(_ value: String?) -> Date? {
        guard let value, !value.isEmpty else { return nil }
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = fractional.date(from: value) {
            return date
        }
        let plain = ISO8601DateFormatter()
        plain.formatOptions = [.withInternetDateTime]
        return plain.date(from: value)
    }

    public static func resolve(
        mode: HUDDisplayMode,
        snapshot: TrayStatusSnapshot,
        acknowledgedRunKey: String?,
        now: Date = Date()
    ) -> HUDPresentation {
        let runKey = snapshot.lastRun?.finishedAt ?? snapshot.lastRun?.runId
        var effectiveState = snapshot.state
        var remainingHold: TimeInterval?

        switch snapshot.state {
        case .completed:
            if let runKey, runKey == acknowledgedRunKey {
                effectiveState = .idle
            } else if let finished = parseISO8601(snapshot.lastRun?.finishedAt) {
                let age = now.timeIntervalSince(finished)
                if age >= completedHoldSeconds {
                    effectiveState = .idle
                } else {
                    remainingHold = max(0.2, completedHoldSeconds - max(0, age))
                }
            } else {
                effectiveState = .idle
            }
        case .needsAttention:
            if let runKey, runKey == acknowledgedRunKey {
                effectiveState = .idle
            }
        default:
            break
        }

        switch mode {
        case .hidden:
            return HUDPresentation(shouldShow: false, effectiveState: effectiveState, autoHideAfterSeconds: nil)
        case .alwaysOn:
            return HUDPresentation(shouldShow: true, effectiveState: effectiveState, autoHideAfterSeconds: remainingHold)
        case .smartAuto:
            let activeShow: Bool
            switch effectiveState {
            case .permissionBlocked, .importing, .processing, .recovering, .enriching, .needsAttention, .completed:
                activeShow = true
            case .idle, .offline:
                activeShow = false
            }
            return HUDPresentation(shouldShow: activeShow, effectiveState: effectiveState, autoHideAfterSeconds: remainingHold)
        }
    }
}
