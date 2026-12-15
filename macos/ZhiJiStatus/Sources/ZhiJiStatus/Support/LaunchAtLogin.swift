// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import Foundation
import Observation
import ServiceManagement

/// Wraps `SMAppService.mainApp` so Login Item state always reflects real macOS registration.
@MainActor
@Observable
final class LaunchAtLogin {
    enum Status: Equatable {
        case enabled
        case disabled
        case requiresApproval
        case unavailable
    }

    private(set) var status: Status = .disabled
    private(set) var lastErrorFailed = false

    init() {
        refresh()
    }

    var isEnabled: Bool {
        status == .enabled || status == .requiresApproval
    }

    var isAvailable: Bool {
        status != .unavailable
    }

    func refresh() {
        let next: Status
        if Bundle.main.bundleURL.pathExtension != "app" {
            next = .unavailable
        } else {
            switch SMAppService.mainApp.status {
            case .enabled: next = .enabled
            case .requiresApproval: next = .requiresApproval
            case .notFound, .notRegistered: next = .disabled
            @unknown default: next = .disabled
            }
        }
        if next != status {
            status = next
        }
    }

    func setEnabled(_ enabled: Bool) {
        guard status != .unavailable else { return }
        do {
            if enabled {
                try SMAppService.mainApp.register()
            } else {
                try SMAppService.mainApp.unregister()
            }
            lastErrorFailed = false
        } catch {
            lastErrorFailed = true
        }
        refresh()
    }

    func toggle() {
        setEnabled(!isEnabled)
    }

    func openSystemSettings() {
        SMAppService.openSystemSettingsLoginItems()
    }
}
