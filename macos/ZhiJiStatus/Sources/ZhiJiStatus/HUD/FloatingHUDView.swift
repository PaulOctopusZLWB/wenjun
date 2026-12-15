// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import SwiftUI
import ZhiJiCore

struct FloatingHUDView: View {
    let model: AppModel
    @Environment(\.colorScheme) private var colorScheme

    var body: some View {
        let snap = model.snapshot
        let state = model.effectiveState
        let palette = ZhiJiTheme.palette(for: state, activeStageKey: snap.activeStageKey)
        let shortETA = ZhiJiFormatters.formatShortETA(seconds: snap.etaSeconds)

        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 12) {
                SegmentedGaugeRing(
                    progress: snap.progress,
                    state: state,
                    activeStageKey: snap.activeStageKey,
                    size: 54,
                    segmentCount: 28,
                    pulse: model.pulsePhase
                )

                VStack(alignment: .leading, spacing: 4) {
                    // Row 1: Stage title + short ETA or connection dot
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(compactTitle(snap: snap, state: state))
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(.primary)
                            .lineLimit(1)

                        Spacer(minLength: 4)

                        if let shortETA, state.isWorking {
                            Text("剩 \(shortETA)")
                                .font(.system(size: 11, weight: .medium).monospacedDigit())
                                .foregroundStyle(palette.primary)
                        } else if snap.device.connected && state == .idle {
                            HStack(spacing: 4) {
                                Circle()
                                    .fill(Color.green)
                                    .frame(width: 6, height: 6)
                                Text("已连接")
                                    .font(.system(size: 10.5, weight: .medium))
                                    .foregroundStyle(.secondary)
                            }
                        }
                    }

                    // Row 2: Active filename + duration OR concise subtitle
                    Text(compactDetail(snap: snap, state: state))
                        .font(.system(size: 11, weight: .regular))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)

                    // Row 3: 5-segment horizontal stage progress bar
                    HStack(spacing: 3) {
                        ForEach(snap.stages) { stage in
                            Capsule()
                                .fill(stageSegmentColor(stage: stage, activePalette: palette))
                                .frame(height: 3.5)
                        }
                    }
                    .padding(.top, 2)
                }
            }

            // Contextual bottom action pill (shown only when immediately actionable)
            contextualBar(snap: snap, state: state)
        }
        .padding(.horizontal, 13)
        .padding(.vertical, 11)
        .frame(width: 276, alignment: .leading)
        .background(
            ZStack {
                VisualEffectBackdrop(material: .hudWindow, cornerRadius: 20)
                RoundedRectangle(cornerRadius: 20, style: .continuous)
                    .fill(
                        colorScheme == .dark
                            ? Color.black.opacity(0.36)
                            : Color.white.opacity(0.45)
                    )
            }
        )
        .overlay(
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .strokeBorder(
                    LinearGradient(
                        colors: [
                            palette.primary.opacity(state.isWorking || state == .needsAttention ? 0.50 : 0.22),
                            colorScheme == .dark ? Color.white.opacity(0.10) : Color.black.opacity(0.08),
                        ],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    ),
                    lineWidth: 1
                )
        )
        .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
    }

    @ViewBuilder
    private func contextualBar(snap: TrayStatusSnapshot, state: TrayState) -> some View {
        if let feedback = model.ejectFeedback {
            HStack(spacing: 6) {
                Image(systemName: "checkmark.circle.fill")
                    .font(.system(size: 11))
                    .foregroundStyle(Color.green)
                Text(feedback)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 9)
            .padding(.vertical, 5)
            .background(Color.green.opacity(0.14), in: Capsule())
        } else if state == .needsAttention || (!state.isWorking && state != .permissionBlocked && snap.pendingVoiceCount > 0) {
            HStack(spacing: 6) {
                Image(systemName: "person.wave.2.fill")
                    .font(.system(size: 11))
                    .foregroundStyle(Color.orange)
                Text(attentionText(snap))
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                Spacer(minLength: 4)
                Button("快速辨识") {
                    model.openQuickIdentify()
                }
                .buttonStyle(.plain)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(.white)
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
                .background(Color.orange, in: Capsule())
            }
            .padding(.horizontal, 9)
            .padding(.vertical, 4)
            .background(Color.orange.opacity(0.16), in: Capsule())
        } else if state == .permissionBlocked {
            HStack(spacing: 6) {
                Image(systemName: "lock.shield.fill")
                    .font(.system(size: 11))
                    .foregroundStyle(Color.red)
                Text("等待宗卷读取授权")
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                Spacer(minLength: 4)
                Button("去授权") {
                    model.openPrivacySettings()
                }
                .buttonStyle(.plain)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(.white)
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
                .background(Color.red.opacity(0.85), in: Capsule())
            }
            .padding(.horizontal, 9)
            .padding(.vertical, 4)
            .background(Color.red.opacity(0.15), in: Capsule())
        } else if snap.device.connected && snap.device.safeToEject {
            HStack(spacing: 6) {
                Image(systemName: "checkmark.circle.fill")
                    .font(.system(size: 11))
                    .foregroundStyle(Color.green)
                Text(state.isWorking ? "拷贝完成，可安全弹出" : "无新录音，可安全弹出")
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                Spacer(minLength: 4)
                Button(model.isEjecting ? "弹出中" : "⏏ 弹出") {
                    model.ejectMic()
                }
                .disabled(model.isEjecting)
                .buttonStyle(.plain)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(.white)
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
                .background(Color.green.opacity(0.85), in: Capsule())
            }
            .padding(.horizontal, 9)
            .padding(.vertical, 4)
            .background(Color.green.opacity(0.14), in: Capsule())
        }
    }

    private func compactTitle(snap: TrayStatusSnapshot, state: TrayState) -> String {
        switch state {
        case .importing:
            if let stage = snap.stages.first(where: { $0.key == "import" }), stage.total > 0 {
                return "拷贝录音 \(min(stage.done + 1, stage.total))/\(stage.total)"
            }
            return snap.headline
        case .processing:
            if snap.activeStageKey == "transcribe",
               let t = snap.stages.first(where: { $0.key == "transcribe" }), t.total > 0 {
                return "转写分离 \(min(t.done + 1, t.total))/\(t.total)"
            }
            return snap.headline
        case .recovering:
            if let b = snap.batch, b.recoveringTotal > 0 {
                return "分段自愈 \(min(b.recoveringDone + 1, b.recoveringTotal))/\(b.recoveringTotal)"
            }
            return snap.headline
        default:
            return snap.headline
        }
    }

    private func compactDetail(snap: TrayStatusSnapshot, state: TrayState) -> String {
        if let item = snap.currentItem, state.isWorking {
            let name = ZhiJiFormatters.shortFilename(item.label, maxChars: 22)
            if let detail = item.detail, !detail.isEmpty {
                return "\(name) · \(detail)"
            }
            return name
        }
        if state == .idle && !snap.device.connected {
            return "插上 DJI Mic 自动导入处理"
        }
        return snap.subheadline
    }

    private func attentionText(_ snap: TrayStatusSnapshot) -> String {
        let pending = snap.pendingVoiceCount
        if pending > 0 {
            return "\(pending) 组声音待辨识"
        }
        return "有发言待确认归属"
    }

    private func stageSegmentColor(stage: TrayStage, activePalette: ZhiJiTheme.Palette) -> Color {
        switch stage.status {
        case "done":
            return Color.green.opacity(0.82)
        case "running":
            return activePalette.primary
        default:
            return colorScheme == .dark ? Color.white.opacity(0.14) : Color.black.opacity(0.10)
        }
    }
}
