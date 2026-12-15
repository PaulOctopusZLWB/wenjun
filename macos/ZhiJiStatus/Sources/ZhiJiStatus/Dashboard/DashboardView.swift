// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import SwiftUI
import ZhiJiCore

struct DashboardView: View {
    let model: AppModel
    let maxHeight: CGFloat?

    @Environment(\.colorScheme) private var colorScheme

    var body: some View {
        let snap = model.snapshot
        let state = model.effectiveState
        let palette = ZhiJiTheme.palette(for: state, activeStageKey: snap.activeStageKey)

        VStack(alignment: .leading, spacing: 12) {
            // 0. Mode Switcher (Status vs Native Quick Identify)
            modeSwitcherBar

            if model.selectedTab == .quickIdentify {
                QuickIdentifyView(model: model)
            } else {
                // 1. Hero status header (Agent Speed-inspired LED dial + headline)
                HStack(spacing: 14) {
                    SegmentedGaugeRing(
                        progress: snap.progress,
                        state: state,
                        activeStageKey: snap.activeStageKey,
                        size: 72,
                        segmentCount: 32,
                        pulse: model.pulsePhase
                    )

                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 6) {
                            Text(snap.headline)
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundStyle(.primary)
                                .lineLimit(1)
                            Spacer(minLength: 0)
                        }

                        Text(snap.subheadline)
                            .font(.system(size: 12))
                            .foregroundStyle(.secondary)
                            .lineLimit(2)

                        HStack(spacing: 8) {
                            if let eta = ZhiJiFormatters.formatETA(seconds: snap.etaSeconds), state.isWorking {
                                Label(eta, systemImage: "clock")
                                    .font(.system(size: 11, weight: .medium).monospacedDigit())
                                    .foregroundStyle(palette.primary)
                            }
                            if let elapsed = ZhiJiFormatters.formatElapsed(seconds: snap.elapsedSeconds), state.isWorking {
                                Text("已用 \(elapsed)")
                                    .font(.system(size: 11).monospacedDigit())
                                    .foregroundStyle(.secondary)
                            }
                            if let batch = snap.batch, batch.failedInBatch > 0 {
                                Text("本批失败 \(batch.failedInBatch)")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundStyle(.orange)
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 2)
                                    .background(Color.orange.opacity(0.16), in: Capsule())
                            }
                        }
                        .padding(.top, 2)
                    }
                }

                // 2. Physical Device & Safe-to-Eject Strip
                deviceBanner(snap: snap)

                // 3. Current active file / item detail (only when working)
                if let item = snap.currentItem, state.isWorking {
                    currentItemCard(item: item, palette: palette)
                }

                // 4. 5-Stage Batch Pipeline Checklist
                stageListCard(snap: snap, palette: palette)

                // 5. Last Run Result & Primary CTA
                if let lastRun = snap.lastRun, !state.isWorking {
                    lastRunCard(lastRun: lastRun, state: state)
                } else {
                    HStack(spacing: 8) {
                        if model.effectivePendingCount > 0 {
                            Button {
                                model.selectDashboardTab(.quickIdentify)
                            } label: {
                                HStack(spacing: 5) {
                                    Image(systemName: "person.wave.2.fill")
                                        .font(.system(size: 11.5))
                                    Text("快速辨识 (\(model.effectivePendingCount))")
                                        .font(.system(size: 12.5, weight: .semibold))
                                }
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 6)
                            }
                            .buttonStyle(.borderedProminent)
                            .tint(.orange)
                        }

                        Button {
                            model.openWeb(tab: "inbox")
                        } label: {
                            HStack(spacing: 6) {
                                Image(systemName: "arrow.up.right.square")
                                    .font(.system(size: 12, weight: .medium))
                                Text("打开闻君面板")
                                    .font(.system(size: 12.5, weight: .medium))
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 7)
                        }
                        .buttonStyle(.bordered)
                    }
                }
            }

            Divider()
                .opacity(0.45)

            // 6. Footer controls (matching Agent Speed's bottom bar)
            footerBar(snap: snap)
        }
        .padding(14)
        .frame(width: model.selectedTab == .quickIdentify ? 376 : 344, alignment: .leading)
        .frame(maxHeight: maxHeight)
    }

    private var modeSwitcherBar: some View {
        let pending = model.effectivePendingCount
        return HStack(spacing: 6) {
            tabPill(title: "状态", icon: "waveform.path.ecg", selected: model.selectedTab == .status, badge: 0) {
                model.selectDashboardTab(.status)
            }
            tabPill(title: "快速辨识", icon: "person.wave.2", selected: model.selectedTab == .quickIdentify, badge: pending) {
                model.selectDashboardTab(.quickIdentify)
            }
        }
        .padding(3)
        .background(cardSurface, in: RoundedRectangle(cornerRadius: 9, style: .continuous))
    }

    private func tabPill(title: String, icon: String, selected: Bool, badge: Int, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 5) {
                Image(systemName: icon)
                    .font(.system(size: 11, weight: .semibold))
                Text(title)
                    .font(.system(size: 12, weight: selected ? .semibold : .medium))
                if badge > 0 {
                    Text("\(badge)")
                        .font(.system(size: 10, weight: .bold).monospacedDigit())
                        .foregroundStyle(.white)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(Color.orange, in: Capsule())
                }
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 5)
            .background(
                selected
                    ? (colorScheme == .dark ? Color.white.opacity(0.14) : Color.white.opacity(0.88))
                    : Color.clear,
                in: RoundedRectangle(cornerRadius: 7, style: .continuous)
            )
            .foregroundStyle(selected ? .primary : .secondary)
        }
        .buttonStyle(.plain)
    }

    @ViewBuilder
    private func deviceBanner(snap: TrayStatusSnapshot) -> some View {
        let dev = snap.device
        HStack(spacing: 8) {
            Circle()
                .fill(deviceDotColor(dev: dev, isImporting: snap.state == .importing))
                .frame(width: 7, height: 7)

            VStack(alignment: .leading, spacing: 1) {
                Text(dev.connected ? (dev.label ?? "DJI Mic 3") : "未连接麦克风")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(.primary)
                    .lineLimit(1)

                if let feedback = model.ejectFeedback {
                    Text(feedback)
                        .font(.system(size: 11))
                        .foregroundStyle(.green)
                } else if dev.connected && dev.accessStatus != "ok" {
                    Text("macOS 等待可移动宗卷读取授权")
                        .font(.system(size: 11))
                        .foregroundStyle(.red)
                } else if dev.connected && snap.state == .importing {
                    Text("正在读取拷贝，请勿拔出麦克风")
                        .font(.system(size: 11))
                        .foregroundStyle(.cyan)
                } else if dev.connected && dev.safeToEject {
                    Text(snap.state.isWorking ? "拷贝已完成，可安全弹出（后台继续转写）" : "所有录音已入库，可安全弹出")
                        .font(.system(size: 11))
                        .foregroundStyle(.green)
                } else {
                    Text(snap.autoIngest.enabled ? "自动导入已开启 · 插入即处理" : "自动导入已暂停")
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                }
            }

            Spacer(minLength: 4)

            if dev.connected && dev.accessStatus != "ok" {
                Button("去授权") {
                    model.openPrivacySettings()
                }
                .buttonStyle(.borderedProminent)
                .tint(.red)
                .controlSize(.small)
            } else if dev.connected && dev.safeToEject {
                Button(model.isEjecting ? "弹出中…" : "⏏ 弹出") {
                    model.ejectMic()
                }
                .disabled(model.isEjecting)
                .buttonStyle(.borderedProminent)
                .tint(.green)
                .controlSize(.small)
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(cardSurface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    private func currentItemCard(item: TrayCurrentItem, palette: ZhiJiTheme.Palette) -> some View {
        HStack(spacing: 8) {
            Image(systemName: "waveform.circle.fill")
                .font(.system(size: 15))
                .foregroundStyle(palette.primary)
            VStack(alignment: .leading, spacing: 2) {
                Text(item.label)
                    .font(.system(size: 12, weight: .medium))
                    .lineLimit(1)
                    .truncationMode(.middle)
                HStack(spacing: 6) {
                    if let detail = item.detail, !detail.isEmpty {
                        Text(detail)
                            .font(.system(size: 11))
                            .foregroundStyle(.secondary)
                    }
                    if let elapsed = ZhiJiFormatters.formatElapsed(seconds: item.elapsedSeconds) {
                        Text("· 当前耗时 \(elapsed)")
                            .font(.system(size: 11).monospacedDigit())
                            .foregroundStyle(.secondary)
                    }
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .background(palette.primary.opacity(0.10), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(palette.primary.opacity(0.24), lineWidth: 0.8)
        )
    }

    private func stageListCard(snap: TrayStatusSnapshot, palette: ZhiJiTheme.Palette) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text("本批次流水线")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.secondary)
                Spacer()
                if let b = snap.batch, b.importedFiles > 0 {
                    Text("新增 \(b.importedFiles) 份\(b.duplicateFiles > 0 ? " · 跳过重复 \(b.duplicateFiles)" : "")")
                        .font(.system(size: 10.5).monospacedDigit())
                        .foregroundStyle(.secondary)
                }
            }

            ForEach(snap.stages) { stage in
                HStack(spacing: 8) {
                    stageIcon(stage: stage, palette: palette)
                        .frame(width: 14)

                    Text(stage.label)
                        .font(.system(size: 12, weight: stage.status == "running" ? .semibold : .regular))
                        .foregroundStyle(stage.status == "pending" ? .secondary : .primary)

                    Spacer(minLength: 6)

                    if let detail = stage.detail, !detail.isEmpty {
                        Text(detail)
                            .font(.system(size: 11).monospacedDigit())
                            .foregroundStyle(stage.status == "running" ? palette.primary : .secondary)
                    } else if stage.total > 0 {
                        Text("\(stage.done)/\(stage.total)")
                            .font(.system(size: 11).monospacedDigit())
                            .foregroundStyle(.secondary)
                    } else {
                        Text("—")
                            .font(.system(size: 11))
                            .foregroundStyle(.tertiary)
                    }
                }
                .padding(.vertical, 1)
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(cardSurface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    private func lastRunCard(lastRun: TrayLastRun, state: TrayState) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("最近一次处理结果")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.secondary)
                Spacer()
                if let label = lastRun.sourceLabel {
                    Text(label)
                        .font(.system(size: 10.5))
                        .foregroundStyle(.secondary)
                }
            }

            HStack(spacing: 10) {
                metricPill(title: "导入录音", value: "\(lastRun.importedFiles)")
                metricPill(title: "新增会话", value: "\(lastRun.newSessions ?? 0)")
                metricPill(title: "钉钉先验", value: "\(lastRun.priorsSynced ?? 0)")
                metricPill(
                    title: "新声音",
                    value: "\(lastRun.newUnknownVoices ?? 0)",
                    highlight: (lastRun.newUnknownVoices ?? 0) > 0
                )
            }

            HStack(spacing: 8) {
                Button {
                    model.openPrimaryAction()
                } label: {
                    Text(state == .needsAttention ? "去辨识新声音" : "打开闻君面板")
                        .font(.system(size: 12.5, weight: .semibold))
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 5)
                }
                .buttonStyle(.borderedProminent)
                .tint(state == .needsAttention ? .orange : .accentColor)

                if state == .needsAttention {
                    Button("忽略") {
                        model.acknowledgeCurrentRun()
                    }
                    .buttonStyle(.bordered)
                }
            }
        }
        .padding(10)
        .background(cardSurface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    private func metricPill(title: String, value: String, highlight: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(value)
                .font(.system(size: 14, weight: .bold, design: .rounded).monospacedDigit())
                .foregroundStyle(highlight ? Color.orange : Color.primary)
            Text(title)
                .font(.system(size: 10))
                .foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func footerBar(snap: TrayStatusSnapshot) -> some View {
        HStack(spacing: 8) {
            // Left: Floating HUD mode switcher (mirroring Agent Speed's bottom-left orb toggle)
            Button {
                model.cycleHUDMode()
            } label: {
                HStack(spacing: 5) {
                    Circle()
                        .fill(model.settings.hudDisplayMode == .hidden ? Color.secondary.opacity(0.4) : Color.accentColor)
                        .frame(width: 7, height: 7)
                    Text("悬浮窗 · \(model.settings.hudDisplayMode.displayName)")
                        .font(.system(size: 11.5, weight: .medium))
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 4)
                .background(cardSurface, in: Capsule())
            }
            .buttonStyle(.plain)
            .help("点击切换悬浮窗模式：智能自动 / 常驻桌面 / 仅顶端栏")

            Spacer(minLength: 4)

            // Right utility icons
            Button {
                model.scanNow()
            } label: {
                Image(systemName: "arrow.clockwise")
                    .font(.system(size: 12.5))
            }
            .buttonStyle(.plain)
            .disabled(!model.isConnected || model.isBusyAction)
            .help("立即扫描设备")

            Button {
                model.toggleAutoIngest()
            } label: {
                Image(systemName: snap.autoIngest.enabled ? "bolt.fill" : "bolt.slash")
                    .font(.system(size: 12.5))
                    .foregroundStyle(snap.autoIngest.enabled ? Color.accentColor : Color.secondary)
            }
            .buttonStyle(.plain)
            .disabled(!model.isConnected || model.isBusyAction)
            .help(snap.autoIngest.enabled ? "自动导入：已开启（点击暂停）" : "自动导入：已暂停（点击开启）")

            if snap.workerRunning {
                Button {
                    model.stopPipeline()
                } label: {
                    Image(systemName: "stop.circle")
                        .font(.system(size: 12.5))
                        .foregroundStyle(.red)
                }
                .buttonStyle(.plain)
                .help("停止当前队列")
            }

            if model.launchAtLogin.isAvailable {
                Button {
                    model.launchAtLogin.toggle()
                } label: {
                    Image(systemName: model.launchAtLogin.isEnabled ? "checkmark.shield.fill" : "shield")
                        .font(.system(size: 12.5))
                        .foregroundStyle(model.launchAtLogin.isEnabled ? Color.green : Color.secondary)
                }
                .buttonStyle(.plain)
                .help(model.launchAtLogin.isEnabled ? "开机自启：已开启（点击关闭）" : "开机自启：未开启（点击开启）")
            }

            Button {
                model.commands?.quit()
            } label: {
                Image(systemName: "power")
                    .font(.system(size: 12.5))
                    .foregroundStyle(.secondary)
            }
            .buttonStyle(.plain)
            .help("退出闻君状态")
        }
    }

    @ViewBuilder
    private func stageIcon(stage: TrayStage, palette: ZhiJiTheme.Palette) -> some View {
        switch stage.status {
        case "done":
            Image(systemName: "checkmark.circle.fill")
                .font(.system(size: 12))
                .foregroundStyle(.green)
        case "running":
            Image(systemName: "circle.inset.filled")
                .font(.system(size: 12))
                .foregroundStyle(palette.primary)
        default:
            Image(systemName: "circle")
                .font(.system(size: 11))
                .foregroundStyle(.tertiary)
        }
    }

    private func deviceDotColor(dev: TrayDeviceStatus, isImporting: Bool) -> Color {
        if !dev.connected { return Color.secondary.opacity(0.45) }
        if dev.accessStatus != "ok" { return Color.red }
        if isImporting { return Color.cyan }
        return Color.green
    }

    private var cardSurface: Color {
        colorScheme == .dark ? Color.white.opacity(0.06) : Color.black.opacity(0.045)
    }
}
