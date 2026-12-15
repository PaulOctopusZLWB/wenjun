// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import AppKit
import Foundation
import UserNotifications
import ZhiJiCore

/// Native clickable macOS notifications (only active when launched as a bundled `.app`).
@MainActor
final class NativeNotifier: NSObject, UNUserNotificationCenterDelegate {
    private let isBundledApp: Bool
    private var notifiedRunKeys: Set<String> = []
    private var notifiedBlockedRoots: Set<String> = []
    private var seededInitialState = false

    override init() {
        self.isBundledApp = Bundle.main.bundleURL.pathExtension == "app"
        super.init()
    }

    func install() {
        guard isBundledApp else { return }
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        center.requestAuthorization(options: [.alert, .sound]) { _, _ in }
    }

    func handleSnapshot(_ snapshot: TrayStatusSnapshot, enabled: Bool) {
        // Seed initial state on first snapshot so launching the app does not replay old notifications.
        if !seededInitialState {
            seededInitialState = true
            if let key = snapshot.lastRun?.finishedAt ?? snapshot.lastRun?.runId {
                notifiedRunKeys.insert(key)
            }
            if snapshot.state == .permissionBlocked, let root = snapshot.device.rootPath {
                notifiedBlockedRoots.insert(root)
            }
            return
        }

        if snapshot.state != .permissionBlocked {
            notifiedBlockedRoots.removeAll()
        }

        guard isBundledApp, enabled else { return }

        if snapshot.state == .permissionBlocked, let root = snapshot.device.rootPath {
            guard !notifiedBlockedRoots.contains(root) else { return }
            notifiedBlockedRoots.insert(root)
            post(
                id: "zhiji.blocked.\(root.hashValue)",
                title: "闻君 · 检测到麦克风但等待授权",
                subtitle: snapshot.device.label ?? root,
                body: "macOS 尚未放行可移动宗卷读取权限，点击打开系统设置或放行后自动导入。",
                urlString: "x-apple.systempreferences:com.apple.preference.security?Privacy_FilesAndFolders"
            )
            return
        }

        guard let lastRun = snapshot.lastRun,
              let runKey = lastRun.finishedAt ?? lastRun.runId,
              !notifiedRunKeys.contains(runKey) else {
            return
        }

        if snapshot.state == .needsAttention {
            notifiedRunKeys.insert(runKey)
            let unk = lastRun.newUnknownVoices ?? 0
            let unattr = lastRun.newUnattributedSegments ?? 0
            let body = unk > 0
                ? "新增 \(unk) 组未知声源（\(unattr) 段未归属），点击打开全库整理试听确认。"
                : "新增 \(unattr) 段未归属发言，点击打开全库整理确认。"
            post(
                id: "zhiji.attention.\(runKey)",
                title: "闻君 · 发现新声音需要辨识",
                subtitle: "\(lastRun.sourceLabel ?? "DJI Mic") · 已处理 \(lastRun.importedFiles) 份录音",
                body: body,
                urlString: lastRun.reviewUrl ?? (snapshot.webBaseUrl + "#tab=batch")
            )
        } else if snapshot.state == .completed && lastRun.importedFiles > 0 {
            notifiedRunKeys.insert(runKey)
            let priors = lastRun.priorsSynced ?? 0
            post(
                id: "zhiji.completed.\(runKey)",
                title: "闻君 · 录音已全自动处理完成",
                subtitle: "\(lastRun.sourceLabel ?? "DJI Mic") · 已导入 \(lastRun.importedFiles) 份录音",
                body: priors > 0
                    ? "所有说话人已自动匹配，并同步 \(priors) 条日程/听记先验，无需人工介入。"
                    : "所有说话人已自动匹配，无需人工介入。",
                urlString: snapshot.webBaseUrl + "#tab=inbox"
            )
        }
    }

    private func post(id: String, title: String, subtitle: String, body: String, urlString: String) {
        let content = UNMutableNotificationContent()
        content.title = title
        content.subtitle = subtitle
        content.body = body
        content.sound = .default
        content.userInfo = ["url": urlString]
        let req = UNNotificationRequest(identifier: id, content: content, trigger: nil)
        UNUserNotificationCenter.current().add(req)
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .sound])
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let urlString = response.notification.request.content.userInfo["url"] as? String
        if let urlString, let url = URL(string: urlString) {
            Task { @MainActor in
                NSWorkspace.shared.open(url)
            }
        }
        completionHandler()
    }
}
