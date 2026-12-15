// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import AppKit
import Foundation
import Observation
import ZhiJiCore

enum DashboardTab: Equatable {
    case status
    case quickIdentify
}

@MainActor
protocol AppCommands: AnyObject {
    func toggleDashboard()
    func showDashboard()
    func closeDashboard()
    func resetHUDPosition()
    func quit()
}

@MainActor
@Observable
final class AppModel {
    let settings: AppSettings
    let launchAtLogin = LaunchAtLogin()
    let client: BackendClient
    let audioPlayer = SegmentAudioPlayer()

    weak var commands: AppCommands?

    private(set) var snapshot: TrayStatusSnapshot
    private(set) var isConnected: Bool = false
    private(set) var presentation: HUDPresentation
    private(set) var pulsePhase: Bool = false
    private(set) var isEjecting: Bool = false
    private(set) var ejectFeedback: String?
    private(set) var isBusyAction: Bool = false
    var isDashboardShown: Bool = false
    var selectedTab: DashboardTab = .status

    // Quick-Identify state
    private(set) var quickQueue: [QuickVoiceCard] = []
    private(set) var quickTotalPending: Int = 0
    private(set) var quickPeople: [QuickPersonOption] = []
    private(set) var quickIndex: Int = 0
    private(set) var isLoadingQuickQueue: Bool = false
    private(set) var isSubmittingQuickLabel: Bool = false
    private(set) var quickError: String?
    private(set) var quickFeedback: String?
    private(set) var pendingWarning: QuickWarning?
    private var pendingForceRequest: QuickLabelRequest?
    private var quickFeedbackTask: Task<Void, Never>?

    private var streamTask: Task<Void, Never>?
    private var pulseTask: Task<Void, Never>?
    private var autoHideTask: Task<Void, Never>?
    private var feedbackClearTask: Task<Void, Never>?
    private var volumeWatcher: VolumeMountWatcher?
    private let notifier = NativeNotifier()

    init(settings: AppSettings = AppSettings()) {
        self.settings = settings
        self.client = BackendClient(baseURL: settings.backendURL)
        let initial = TrayStatusSnapshot.offlineSnapshot(baseURL: settings.backendURL)
        self.snapshot = initial
        self.presentation = HUDVisibilityPolicy.resolve(
            mode: settings.hudDisplayMode,
            snapshot: initial,
            acknowledgedRunKey: settings.acknowledgedRunKey
        )
    }

    var effectiveState: TrayState { presentation.effectiveState }
    var shouldShowHUD: Bool { presentation.shouldShow }
    var currentQuickCard: QuickVoiceCard? {
        guard !quickQueue.isEmpty else { return nil }
        let idx = min(max(0, quickIndex), quickQueue.count - 1)
        return quickQueue[idx]
    }
    var effectivePendingCount: Int {
        max(snapshot.pendingVoiceCount, quickTotalPending)
    }

    func start() {
        notifier.install()

        let watcher = VolumeMountWatcher { [weak self] mounted, _ in
            guard let self else { return }
            Task { @MainActor in
                if mounted {
                    _ = await self.client.triggerScanNow()
                }
                await self.refreshNow()
            }
        }
        watcher.start()
        self.volumeWatcher = watcher

        Task { [weak self] in
            await self?.refreshNow()
        }

        streamTask = Task { [weak self] in
            guard let self else { return }
            await self.client.streamEvents(
                onSnapshot: { [weak self] snap in
                    Task { @MainActor in
                        self?.applySnapshot(snap, connected: true)
                    }
                },
                onConnectionChanged: { [weak self] connected in
                    Task { @MainActor in
                        self?.handleConnectionChange(connected)
                    }
                }
            )
        }
    }

    func stop() {
        streamTask?.cancel()
        streamTask = nil
        pulseTask?.cancel()
        pulseTask = nil
        autoHideTask?.cancel()
        autoHideTask = nil
        feedbackClearTask?.cancel()
        feedbackClearTask = nil
        quickFeedbackTask?.cancel()
        quickFeedbackTask = nil
        audioPlayer.stop()
        volumeWatcher?.stop()
        volumeWatcher = nil
    }

    func refreshNow() async {
        do {
            let snap = try await client.fetchStatus()
            applySnapshot(snap, connected: true)
        } catch {
            handleConnectionChange(false)
        }
    }

    private func handleConnectionChange(_ connected: Bool) {
        isConnected = connected
        if !connected {
            let offline = TrayStatusSnapshot.offlineSnapshot(baseURL: settings.backendURL)
            snapshot = offline
            recomputePresentation()
        }
    }

    private func applySnapshot(_ newSnapshot: TrayStatusSnapshot, connected: Bool) {
        isConnected = connected
        snapshot = newSnapshot
        notifier.handleSnapshot(newSnapshot, enabled: settings.notificationsEnabled)
        recomputePresentation()
    }

    func recomputePresentation(now: Date = Date()) {
        let next = HUDVisibilityPolicy.resolve(
            mode: settings.hudDisplayMode,
            snapshot: snapshot,
            acknowledgedRunKey: settings.acknowledgedRunKey,
            now: now
        )
        if next != presentation {
            presentation = next
        }
        updatePulseLoop()
        scheduleAutoHideIfNeeded(next.autoHideAfterSeconds)
    }

    private func updatePulseLoop() {
        let shouldPulse = effectiveState.isWorking && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        if shouldPulse && pulseTask == nil {
            pulseTask = Task { [weak self] in
                while !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: 900_000_000)
                    guard let self, !Task.isCancelled else { break }
                    self.pulsePhase.toggle()
                }
            }
        } else if !shouldPulse {
            pulseTask?.cancel()
            pulseTask = nil
            pulsePhase = false
        }
    }

    private func scheduleAutoHideIfNeeded(_ seconds: TimeInterval?) {
        autoHideTask?.cancel()
        autoHideTask = nil
        guard let seconds, seconds > 0 else { return }
        autoHideTask = Task { [weak self] in
            let ns = UInt64((seconds + 0.15) * 1_000_000_000)
            try? await Task.sleep(nanoseconds: ns)
            guard let self, !Task.isCancelled else { return }
            self.recomputePresentation()
        }
    }

    // MARK: User Actions

    func setHUDMode(_ mode: HUDDisplayMode) {
        settings.hudDisplayMode = mode
        recomputePresentation()
    }

    func cycleHUDMode() {
        setHUDMode(settings.hudDisplayMode.next)
    }

    func acknowledgeCurrentRun() {
        if let key = snapshot.lastRun?.finishedAt ?? snapshot.lastRun?.runId {
            settings.acknowledgedRunKey = key
            recomputePresentation()
        }
    }

    func scanNow() {
        isBusyAction = true
        Task {
            _ = await client.triggerScanNow()
            await refreshNow()
            isBusyAction = false
        }
    }

    func toggleAutoIngest() {
        let target = !snapshot.autoIngest.enabled
        isBusyAction = true
        Task {
            _ = await client.setAutoIngest(enabled: target)
            await refreshNow()
            isBusyAction = false
        }
    }

    func stopPipeline() {
        isBusyAction = true
        Task {
            _ = await client.stopPipeline()
            await refreshNow()
            isBusyAction = false
        }
    }

    func ejectMic() {
        guard snapshot.device.safeToEject, let path = snapshot.device.rootPath, !isEjecting else { return }
        isEjecting = true
        ejectFeedback = nil
        Task {
            let (ok, errorText) = await VolumeMountWatcher.ejectVolume(atPath: path)
            isEjecting = false
            if ok {
                showEjectFeedback("已安全弹出麦克风")
                await refreshNow()
            } else {
                showEjectFeedback(errorText ?? "弹出失败，请检查是否有程序占用")
            }
        }
    }

    private func showEjectFeedback(_ message: String) {
        ejectFeedback = message
        feedbackClearTask?.cancel()
        feedbackClearTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 4_000_000_000)
            guard let self, !Task.isCancelled else { return }
            self.ejectFeedback = nil
        }
    }

    func openWeb(tab: String? = nil) {
        audioPlayer.stop()
        let suffix = tab.map { "#tab=\($0)" } ?? ""
        if let url = URL(string: snapshot.webBaseUrl + suffix) {
            NSWorkspace.shared.open(url)
        }
        commands?.closeDashboard()
    }

    func openURLString(_ urlString: String) {
        audioPlayer.stop()
        if let url = URL(string: urlString) {
            NSWorkspace.shared.open(url)
        }
        commands?.closeDashboard()
    }

    func openQuickIdentify() {
        selectedTab = .quickIdentify
        commands?.showDashboard()
        refreshQuickQueue()
    }

    func selectDashboardTab(_ tab: DashboardTab) {
        if tab != selectedTab {
            audioPlayer.stop()
            dismissWarning()
            selectedTab = tab
        }
        if tab == .quickIdentify {
            refreshQuickQueue()
        }
    }

    func refreshQuickQueue() {
        guard isConnected || !isLoadingQuickQueue else { return }
        isLoadingQuickQueue = true
        quickError = nil
        Task {
            do {
                async let queueReq = client.fetchQuickQueue(days: 14, limit: 20)
                async let peopleReq = client.fetchQuickPeople()
                let (queueRes, peopleRes) = try await (queueReq, peopleReq)
                self.quickQueue = queueRes.items
                self.quickTotalPending = queueRes.totalPending
                self.quickPeople = peopleRes
                if self.quickIndex >= self.quickQueue.count {
                    self.quickIndex = max(0, self.quickQueue.count - 1)
                }
                self.pendingWarning = nil
                self.pendingForceRequest = nil
            } catch {
                self.quickError = "无法读取待辨识声音队列"
            }
            self.isLoadingQuickQueue = false
        }
    }

    func stepQuickCard(by delta: Int) {
        guard !quickQueue.isEmpty else { return }
        audioPlayer.stop()
        dismissWarning()
        let count = quickQueue.count
        quickIndex = (quickIndex + delta % count + count) % count
    }

    func submitQuickAction(
        action: String,
        card: QuickVoiceCard,
        personId: String? = nil,
        displayName: String? = nil,
        force: Bool = false
    ) {
        guard !isSubmittingQuickLabel else { return }
        audioPlayer.stop()
        isSubmittingQuickLabel = true
        quickError = nil
        let request = QuickLabelRequest(
            action: action,
            meetingId: card.meetingId,
            sessionId: card.sessionId.isEmpty ? nil : card.sessionId,
            segmentIds: card.segmentIds,
            personId: personId,
            displayName: displayName,
            force: force
        )
        Task {
            do {
                let res = try await client.submitQuickLabel(request)
                if res.status == "warning", let warn = res.warning {
                    self.pendingWarning = warn
                    self.pendingForceRequest = QuickLabelRequest(
                        action: request.action,
                        meetingId: request.meetingId,
                        sessionId: request.sessionId,
                        segmentIds: request.segmentIds,
                        personId: request.personId,
                        displayName: request.displayName,
                        force: true
                    )
                } else {
                    self.pendingWarning = nil
                    self.pendingForceRequest = nil
                    let labelMsg = Self.feedbackMessage(action: action, displayName: res.displayName ?? displayName, propagated: res.propagatedCount ?? 0)
                    self.showQuickFeedback(labelMsg)
                    self.quickQueue.removeAll { $0.groupId == card.groupId }
                    if let rem = res.remainingPending {
                        self.quickTotalPending = rem
                    } else {
                        self.quickTotalPending = max(0, self.quickTotalPending - 1)
                    }
                    if self.quickIndex >= self.quickQueue.count {
                        self.quickIndex = max(0, self.quickQueue.count - 1)
                    }
                    await self.refreshNow()
                    if self.quickQueue.isEmpty && self.quickTotalPending > 0 {
                        self.refreshQuickQueue()
                    }
                }
            } catch {
                self.quickError = error.localizedDescription
            }
            self.isSubmittingQuickLabel = false
        }
    }

    func confirmWarningWithRecommended(personId: String, displayName: String, card: QuickVoiceCard) {
        pendingWarning = nil
        pendingForceRequest = nil
        submitQuickAction(action: "assign", card: card, personId: personId, displayName: displayName, force: true)
    }

    func confirmWarningForce() {
        guard let req = pendingForceRequest, let card = currentQuickCard else { return }
        pendingWarning = nil
        pendingForceRequest = nil
        submitQuickAction(
            action: req.action,
            card: card,
            personId: req.personId,
            displayName: req.displayName,
            force: true
        )
    }

    func dismissWarning() {
        pendingWarning = nil
        pendingForceRequest = nil
    }

    private func showQuickFeedback(_ message: String) {
        quickFeedback = message
        quickFeedbackTask?.cancel()
        quickFeedbackTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 3_500_000_000)
            guard let self, !Task.isCancelled else { return }
            self.quickFeedback = nil
        }
    }

    private static func feedbackMessage(action: String, displayName: String?, propagated: Int) -> String {
        switch action {
        case "confirm_suggested":
            return displayName.map { "已确认出席：\($0)" } ?? "已确认出席"
        case "reject_suggested":
            return "已移除该候选建议"
        case "assign", "create_person":
            let base = displayName.map { "已标为「\($0)」" } ?? "标注已保存"
            return propagated > 0 ? "\(base) · 联动补齐 \(propagated) 句" : base
        case "keep_unknown":
            return "已保留匿名"
        case "mark_noise":
            return "已标为非有效人声"
        default:
            return "已保存"
        }
    }

    func openPrimaryAction() {
        if effectiveState == .needsAttention || effectivePendingCount > 0 {
            openQuickIdentify()
            return
        }
        if let url = snapshot.primaryActionURL {
            NSWorkspace.shared.open(url)
        }
        commands?.closeDashboard()
    }

    func openPrivacySettings() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_FilesAndFolders") {
            NSWorkspace.shared.open(url)
        }
        commands?.closeDashboard()
    }
}
