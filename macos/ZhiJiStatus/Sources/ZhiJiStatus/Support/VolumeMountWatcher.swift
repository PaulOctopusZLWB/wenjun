// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import AppKit
import Foundation

/// Listens to macOS mount/unmount notifications for zero-latency mic detection and handles safe ejection.
@MainActor
final class VolumeMountWatcher {
    private var mountObserver: NSObjectProtocol?
    private var unmountObserver: NSObjectProtocol?
    private let onMicVolumeEvent: (Bool, URL) -> Void

    init(onMicVolumeEvent: @escaping (Bool, URL) -> Void) {
        self.onMicVolumeEvent = onMicVolumeEvent
    }

    func start() {
        let nc = NSWorkspace.shared.notificationCenter
        mountObserver = nc.addObserver(
            forName: NSWorkspace.didMountNotification,
            object: nil,
            queue: .main
        ) { [weak self] note in
            guard let url = note.userInfo?[NSWorkspace.volumeURLUserInfoKey] as? URL else { return }
            MainActor.assumeIsolated {
                self?.handleVolumeEvent(mounted: true, url: url)
            }
        }
        unmountObserver = nc.addObserver(
            forName: NSWorkspace.didUnmountNotification,
            object: nil,
            queue: .main
        ) { [weak self] note in
            guard let url = note.userInfo?[NSWorkspace.volumeURLUserInfoKey] as? URL else { return }
            MainActor.assumeIsolated {
                self?.handleVolumeEvent(mounted: false, url: url)
            }
        }
    }

    func stop() {
        let nc = NSWorkspace.shared.notificationCenter
        if let mountObserver { nc.removeObserver(mountObserver) }
        if let unmountObserver { nc.removeObserver(unmountObserver) }
        mountObserver = nil
        unmountObserver = nil
    }

    private func handleVolumeEvent(mounted: Bool, url: URL) {
        guard Self.matchesRecorderVolume(url.lastPathComponent) else { return }
        onMicVolumeEvent(mounted, url)
    }

    static func matchesRecorderVolume(_ name: String) -> Bool {
        let upper = name.uppercased()
        return upper == "NO NAME" || upper.hasPrefix("DJI") || upper.hasPrefix("MIC")
    }

    static func ejectVolume(atPath path: String) async -> (Bool, String?) {
        let url = URL(fileURLWithPath: path)
        return await withCheckedContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async {
                do {
                    try NSWorkspace.shared.unmountAndEjectDevice(at: url)
                    continuation.resume(returning: (true, nil))
                } catch {
                    continuation.resume(returning: (false, error.localizedDescription))
                }
            }
        }
    }
}
