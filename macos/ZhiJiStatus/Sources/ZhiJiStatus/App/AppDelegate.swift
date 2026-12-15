// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import AppKit
import Observation

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, AppCommands {
    private var model: AppModel?
    private var statusItem: StatusItemController?
    private var dashboard: DashboardController?
    private var floatingHUD: FloatingHUDController?
    private var isObserving = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        let model = AppModel()
        model.commands = self
        self.model = model

        let dashboard = DashboardController(model: model)
        self.dashboard = dashboard

        let statusItem = StatusItemController(model: model)
        self.statusItem = statusItem

        let hud = FloatingHUDController(model: model)
        self.floatingHUD = hud

        dashboard.onVisibilityChange = { [weak statusItem, weak model] shown in
            statusItem?.setHighlighted(shown)
            if model?.isDashboardShown != shown {
                model?.isDashboardShown = shown
            }
        }

        isObserving = true
        observeModel()
        model.start()
    }

    func applicationWillTerminate(_ notification: Notification) {
        isObserving = false
        floatingHUD?.shutdown()
        model?.stop()
    }

    private func observeModel() {
        guard isObserving, let model else { return }
        withObservationTracking {
            _ = model.snapshot
            _ = model.presentation
            _ = model.pulsePhase
            _ = model.isEjecting
            _ = model.ejectFeedback
            _ = model.isBusyAction
            _ = model.settings.hudDisplayMode
        } onChange: { [weak self] in
            Task { @MainActor in
                guard let self, self.isObserving else { return }
                self.statusItem?.update()
                self.floatingHUD?.update()
                self.observeModel()
            }
        }
        statusItem?.update()
        floatingHUD?.update()
    }

    // MARK: AppCommands

    func toggleDashboard() {
        guard let anchor = statusItem?.anchorView else { return }
        dashboard?.toggle(relativeTo: anchor)
    }

    func showDashboard() {
        guard let anchor = statusItem?.anchorView else { return }
        dashboard?.show(relativeTo: anchor)
    }

    func closeDashboard() {
        dashboard?.close()
    }

    func resetHUDPosition() {
        floatingHUD?.resetPosition()
    }

    func quit() {
        NSApp.terminate(nil)
    }
}
