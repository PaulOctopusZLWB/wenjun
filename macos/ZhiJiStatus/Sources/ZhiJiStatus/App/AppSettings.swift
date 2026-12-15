// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import AppKit
import Foundation
import Observation
import ZhiJiCore

@MainActor
@Observable
final class AppSettings {
    private enum Keys {
        static let hudDisplayMode = "zhiji.hudDisplayMode"
        static let notificationsEnabled = "zhiji.notificationsEnabled"
        static let acknowledgedRunKey = "zhiji.acknowledgedRunKey"
        static let hudOrigins = "zhiji.hudOrigins"
        static let backendURL = "zhiji.backendURL"
    }

    private let defaults: UserDefaults

    var hudDisplayMode: HUDDisplayMode {
        didSet { defaults.set(hudDisplayMode.rawValue, forKey: Keys.hudDisplayMode) }
    }

    var notificationsEnabled: Bool {
        didSet { defaults.set(notificationsEnabled, forKey: Keys.notificationsEnabled) }
    }

    var acknowledgedRunKey: String? {
        didSet {
            if let acknowledgedRunKey {
                defaults.set(acknowledgedRunKey, forKey: Keys.acknowledgedRunKey)
            } else {
                defaults.removeObject(forKey: Keys.acknowledgedRunKey)
            }
        }
    }

    let backendURL: URL

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        let rawMode = defaults.string(forKey: Keys.hudDisplayMode) ?? HUDDisplayMode.smartAuto.rawValue
        self.hudDisplayMode = HUDDisplayMode(rawValue: rawMode) ?? .smartAuto
        if defaults.object(forKey: Keys.notificationsEnabled) == nil {
            self.notificationsEnabled = true
        } else {
            self.notificationsEnabled = defaults.bool(forKey: Keys.notificationsEnabled)
        }
        self.acknowledgedRunKey = defaults.string(forKey: Keys.acknowledgedRunKey)
        let rawURL = ProcessInfo.processInfo.environment["ZHIJI_BACKEND_URL"]
            ?? defaults.string(forKey: Keys.backendURL)
            ?? "http://127.0.0.1:8765"
        self.backendURL = URL(string: rawURL) ?? URL(string: "http://127.0.0.1:8765")!
    }

    func savedHUDOrigin(for screenKey: String) -> CGPoint? {
        guard let map = defaults.dictionary(forKey: Keys.hudOrigins) as? [String: [Double]],
              let pair = map[screenKey],
              pair.count == 2 else {
            return nil
        }
        return CGPoint(x: pair[0], y: pair[1])
    }

    func saveHUDOrigin(_ point: CGPoint, for screenKey: String) {
        var map = (defaults.dictionary(forKey: Keys.hudOrigins) as? [String: [Double]]) ?? [:]
        map[screenKey] = [Double(point.x), Double(point.y)]
        defaults.set(map, forKey: Keys.hudOrigins)
    }

    func clearSavedHUDOrigins() {
        defaults.removeObject(forKey: Keys.hudOrigins)
    }
}
