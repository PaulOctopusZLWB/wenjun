// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import AppKit
import ZhiJiCore

@MainActor
final class QuickMenuTarget: NSObject {
    private let actionBlock: () -> Void

    init(_ actionBlock: @escaping () -> Void) {
        self.actionBlock = actionBlock
    }

    @objc func invoke(_ sender: Any?) {
        actionBlock()
    }
}

@MainActor
enum QuickMenuFactory {
    private static var retainedTargets: [QuickMenuTarget] = []

    static func buildMenu(model: AppModel) -> NSMenu {
        retainedTargets.removeAll()
        let menu = NSMenu()
        menu.autoenablesItems = false

        func addItem(_ title: String, key: String = "", enabled: Bool = true, checked: Bool = false, action: @escaping () -> Void) {
            let target = QuickMenuTarget(action)
            retainedTargets.append(target)
            let item = NSMenuItem(title: title, action: #selector(QuickMenuTarget.invoke(_:)), keyEquivalent: key)
            item.target = target
            item.isEnabled = enabled
            item.state = checked ? .on : .off
            menu.addItem(item)
        }

        let snap = model.snapshot

        // Primary contextual action
        if model.effectiveState == .needsAttention || model.effectivePendingCount > 0 {
            let n = model.effectivePendingCount
            addItem(n > 0 ? "快速辨识声音（\(n) 组）…" : "快速辨识声音…") { model.openQuickIdentify() }
        }
        addItem("打开闻君面板") { model.openWeb(tab: "inbox") }

        if snap.device.connected && snap.device.safeToEject {
            let label = snap.device.label ?? "麦克风"
            addItem("安全弹出 \(label)") { model.ejectMic() }
        } else if snap.device.connected && snap.device.accessStatus != "ok" {
            addItem("打开隐私与安全性设置…") { model.openPrivacySettings() }
        }

        menu.addItem(.separator())

        addItem("立即扫描设备", enabled: model.isConnected && !model.isBusyAction) {
            model.scanNow()
        }
        addItem(
            "连接麦克风自动导入",
            enabled: model.isConnected && !model.isBusyAction,
            checked: snap.autoIngest.enabled
        ) {
            model.toggleAutoIngest()
        }
        if snap.workerRunning {
            addItem("停止当前处理队列", enabled: !model.isBusyAction) {
                model.stopPipeline()
            }
        }

        menu.addItem(.separator())

        // Floating HUD mode submenu
        let hudParent = NSMenuItem(title: "桌面悬浮窗（\(model.settings.hudDisplayMode.displayName)）", action: nil, keyEquivalent: "")
        let hudSub = NSMenu()
        hudSub.autoenablesItems = false
        for mode in HUDDisplayMode.allCases {
            let target = QuickMenuTarget { model.setHUDMode(mode) }
            retainedTargets.append(target)
            let item = NSMenuItem(title: mode.displayName, action: #selector(QuickMenuTarget.invoke(_:)), keyEquivalent: "")
            item.target = target
            item.state = model.settings.hudDisplayMode == mode ? .on : .off
            hudSub.addItem(item)
        }
        hudSub.addItem(.separator())
        let resetTarget = QuickMenuTarget { model.commands?.resetHUDPosition() }
        retainedTargets.append(resetTarget)
        let resetItem = NSMenuItem(title: "重置悬浮窗位置", action: #selector(QuickMenuTarget.invoke(_:)), keyEquivalent: "")
        resetItem.target = resetTarget
        hudSub.addItem(resetItem)
        hudParent.submenu = hudSub
        menu.addItem(hudParent)

        addItem("系统通知提醒", checked: model.settings.notificationsEnabled) {
            model.settings.notificationsEnabled.toggle()
        }

        model.launchAtLogin.refresh()
        addItem(
            "登录时自动启动",
            enabled: model.launchAtLogin.isAvailable,
            checked: model.launchAtLogin.isEnabled
        ) {
            model.launchAtLogin.toggle()
        }

        menu.addItem(.separator())

        addItem("退出闻君状态", key: "q") {
            model.commands?.quit()
        }

        return menu
    }
}
