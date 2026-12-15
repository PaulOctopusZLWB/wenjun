// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import SwiftUI
import ZhiJiCore

struct QuickIdentifyView: View {
    let model: AppModel

    @Environment(\.colorScheme) private var colorScheme
    @State private var clipIndex: Int = 0
    @State private var searchQuery: String = ""
    @State private var showPicker: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let feedback = model.quickFeedback {
                HStack(spacing: 6) {
                    Image(systemName: "checkmark.circle.fill")
                        .font(.system(size: 11.5))
                        .foregroundStyle(.green)
                    Text(feedback)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                    Spacer(minLength: 0)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .background(Color.green.opacity(0.14), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
            }

            if let error = model.quickError {
                HStack(spacing: 6) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.system(size: 11.5))
                        .foregroundStyle(.red)
                    Text(error)
                        .font(.system(size: 11.5))
                        .foregroundStyle(.primary)
                        .lineLimit(2)
                    Spacer(minLength: 0)
                    Button("重试") {
                        model.refreshQuickQueue()
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)
                }
                .padding(9)
                .background(Color.red.opacity(0.12), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
            }

            if model.isLoadingQuickQueue && model.quickQueue.isEmpty {
                HStack(spacing: 8) {
                    ProgressView()
                        .controlSize(.small)
                    Text("正在读取待辨识声音…")
                        .font(.system(size: 12))
                        .foregroundStyle(.secondary)
                }
                .frame(maxWidth: .infinity, alignment: .center)
                .padding(.vertical, 32)
            } else if let card = model.currentQuickCard {
                cardContent(card)
            } else {
                emptyState
            }
        }
        .onChange(of: model.currentQuickCard?.groupId) { _, _ in
            clipIndex = 0
            searchQuery = ""
            showPicker = false
            model.audioPlayer.stop()
        }
    }

    private var emptyState: some View {
        VStack(spacing: 8) {
            Image(systemName: "checkmark.seal.fill")
                .font(.system(size: 28))
                .foregroundStyle(.green)
            Text("近期声音已全部辨识完成")
                .font(.system(size: 13.5, weight: .semibold))
            Text("新录音导入后，待确认的声音会自动出现在这里。")
                .font(.system(size: 11.5))
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
            HStack(spacing: 8) {
                Button("刷新队列") {
                    model.refreshQuickQueue()
                }
                .buttonStyle(.bordered)
                .controlSize(.small)

                Button("打开收件箱") {
                    model.openWeb(tab: "inbox")
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
            }
            .padding(.top, 4)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 24)
        .padding(.horizontal, 12)
        .background(cardSurface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    @ViewBuilder
    private func cardContent(_ card: QuickVoiceCard) -> some View {
        // 1. Stepper & Meeting Context
        HStack(spacing: 6) {
            Text("待辨识 \(model.quickIndex + 1) / \(model.quickQueue.count)")
                .font(.system(size: 11.5, weight: .semibold).monospacedDigit())
                .foregroundStyle(.secondary)

            if model.quickTotalPending > model.quickQueue.count {
                Text("(共 \(model.quickTotalPending) 组)")
                    .font(.system(size: 10.5).monospacedDigit())
                    .foregroundStyle(.tertiary)
            }

            Spacer(minLength: 4)

            Button {
                model.stepQuickCard(by: -1)
            } label: {
                Image(systemName: "chevron.left")
                    .font(.system(size: 11, weight: .semibold))
            }
            .buttonStyle(.bordered)
            .controlSize(.mini)
            .disabled(model.quickQueue.count <= 1 || model.isSubmittingQuickLabel)

            Button {
                model.stepQuickCard(by: 1)
            } label: {
                Image(systemName: "chevron.right")
                    .font(.system(size: 11, weight: .semibold))
            }
            .buttonStyle(.bordered)
            .controlSize(.mini)
            .disabled(model.quickQueue.count <= 1 || model.isSubmittingQuickLabel)

            Button {
                model.refreshQuickQueue()
            } label: {
                Image(systemName: "arrow.clockwise")
                    .font(.system(size: 11))
            }
            .buttonStyle(.plain)
            .disabled(model.isLoadingQuickQueue || model.isSubmittingQuickLabel)
            .help("刷新待辨识队列")
        }

        // 2. Meeting Header + Audition Clip Card
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 6) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(card.meetingTitle)
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                    Text(meetingMetaText(card))
                        .font(.system(size: 11).monospacedDigit())
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                Spacer(minLength: 4)
                if card.hasMixedRisk {
                    Label("可能含多人", systemImage: "person.2.wave.2")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(.orange)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Color.orange.opacity(0.16), in: Capsule())
                }
            }

            if let clip = activeClip(for: card) {
                VStack(alignment: .leading, spacing: 7) {
                    Text("「\(clip.text)」")
                        .font(.system(size: 12))
                        .foregroundStyle(.primary)
                        .lineLimit(3)
                        .fixedSize(horizontal: false, vertical: true)

                    HStack(spacing: 8) {
                        let isPlaying = model.audioPlayer.playingSegmentId == clip.segmentId
                        let isLoading = model.audioPlayer.loadingSegmentId == clip.segmentId
                        Button {
                            model.audioPlayer.togglePlay(segmentId: clip.segmentId, client: model.client)
                        } label: {
                            HStack(spacing: 5) {
                                if isLoading {
                                    ProgressView()
                                        .controlSize(.mini)
                                } else {
                                    Image(systemName: isPlaying ? "stop.fill" : "play.fill")
                                        .font(.system(size: 10.5))
                                }
                                Text(isPlaying ? "停止试听" : "试听原声 (\(formatSeconds(clip.durationMs)))")
                                    .font(.system(size: 11.5, weight: .semibold))
                            }
                            .padding(.horizontal, 9)
                            .padding(.vertical, 5)
                            .background(
                                (isPlaying ? Color.orange : Color.accentColor).opacity(0.16),
                                in: Capsule()
                            )
                            .foregroundStyle(isPlaying ? Color.orange : Color.accentColor)
                        }
                        .buttonStyle(.plain)

                        if card.clips.count > 1 {
                            Button("换一句 (\(clipIndex % card.clips.count + 1)/\(card.clips.count))") {
                                model.audioPlayer.stop()
                                clipIndex = (clipIndex + 1) % card.clips.count
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.mini)
                        }

                        Spacer(minLength: 0)

                        if !clip.timestamp.isEmpty {
                            Text(clip.timestamp)
                                .font(.system(size: 10.5).monospacedDigit())
                                .foregroundStyle(.tertiary)
                        }
                    }

                    if let audioErr = model.audioPlayer.errorMessage {
                        Text(audioErr)
                            .font(.system(size: 10.5))
                            .foregroundStyle(.red)
                    }
                }
                .padding(9)
                .background(
                    colorScheme == .dark ? Color.white.opacity(0.05) : Color.black.opacity(0.035),
                    in: RoundedRectangle(cornerRadius: 8, style: .continuous)
                )
            }
        }
        .padding(10)
        .background(cardSurface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))

        // 3. Explicit Mislabel / Duplicate / Mixed-Selection Warning Banner
        if let warning = model.pendingWarning {
            warningBanner(warning: warning, card: card)
        } else {
            // 4. Suggested Confirmation OR Top-3 Candidate One-Tap Buttons
            actionSection(for: card)
        }

        // 5. Secondary actions + Voiceprint Map deep link
        HStack(spacing: 6) {
            Button("保留匿名") {
                model.submitQuickAction(action: "keep_unknown", card: card)
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .disabled(model.isSubmittingQuickLabel)

            Button("非有效人声") {
                model.submitQuickAction(action: "mark_noise", card: card)
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .disabled(model.isSubmittingQuickLabel)

            Spacer(minLength: 4)

            Button {
                model.openURLString(card.webSplitUrl)
            } label: {
                HStack(spacing: 3) {
                    Image(systemName: "circle.hexagongrid")
                        .font(.system(size: 10.5))
                    Text("云图拆分 ↗")
                        .font(.system(size: 11.5, weight: .medium))
                }
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .tint(card.hasMixedRisk ? .orange : nil)
            .help("在浏览器打开 2D 声纹云图，用于手动框选拆分混声")
        }
    }

    @ViewBuilder
    private func actionSection(for card: QuickVoiceCard) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            if card.kind == "suggested",
               let pid = card.suggestedPersonId,
               let name = card.suggestedDisplayName,
               !name.isEmpty {
                HStack(spacing: 8) {
                    Button {
                        model.submitQuickAction(action: "confirm_suggested", card: card, personId: pid, displayName: name)
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "checkmark.circle.fill")
                                .font(.system(size: 12))
                            Text("确认是「\(name)」")
                                .font(.system(size: 12.5, weight: .semibold))
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 5)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(model.isSubmittingQuickLabel)

                    Button("不是TA") {
                        model.submitQuickAction(action: "reject_suggested", card: card, personId: pid, displayName: name)
                    }
                    .buttonStyle(.bordered)
                    .disabled(model.isSubmittingQuickLabel)
                }
            }

            if !card.candidates.isEmpty {
                VStack(alignment: .leading, spacing: 5) {
                    Text(card.kind == "suggested" ? "或直接改标为最像熟人" : "最像的熟人（点选即标注）")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.secondary)

                    VStack(spacing: 5) {
                        ForEach(card.candidates.prefix(3)) { cand in
                            Button {
                                model.submitQuickAction(
                                    action: "assign",
                                    card: card,
                                    personId: cand.personId,
                                    displayName: cand.displayName
                                )
                            } label: {
                                HStack(spacing: 6) {
                                    Text(cand.displayName)
                                        .font(.system(size: 12.5, weight: .semibold))
                                        .foregroundStyle(.primary)
                                    if cand.isSessionPrior {
                                        Text("本场日程")
                                            .font(.system(size: 9.5, weight: .medium))
                                            .foregroundStyle(.blue)
                                            .padding(.horizontal, 5)
                                            .padding(.vertical, 1)
                                            .background(Color.blue.opacity(0.12), in: Capsule())
                                    }
                                    Spacer(minLength: 4)
                                    Text(cand.confidenceLabel)
                                        .font(.system(size: 10.5, weight: .medium))
                                        .foregroundStyle(cand.confidence == "high" ? Color.green : Color.secondary)
                                }
                                .padding(.horizontal, 10)
                                .padding(.vertical, 7)
                                .background(
                                    cand.confidence == "high"
                                        ? Color.accentColor.opacity(0.11)
                                        : cardSurface,
                                    in: RoundedRectangle(cornerRadius: 8, style: .continuous)
                                )
                                .overlay(
                                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                                        .strokeBorder(
                                            cand.confidence == "high"
                                                ? Color.accentColor.opacity(0.32)
                                                : Color.secondary.opacity(0.14),
                                            lineWidth: 0.8
                                        )
                                )
                            }
                            .buttonStyle(.plain)
                            .disabled(model.isSubmittingQuickLabel)
                        }
                    }
                }
            }

            // Other person search / create new person
            VStack(alignment: .leading, spacing: 6) {
                Button {
                    withAnimation(.easeInOut(duration: 0.15)) {
                        showPicker.toggle()
                    }
                } label: {
                    HStack(spacing: 5) {
                        Image(systemName: showPicker ? "chevron.down" : "magnifyingglass")
                            .font(.system(size: 11))
                        Text(showPicker ? "收起人物搜索" : "选其他人 / 新建人物…")
                            .font(.system(size: 11.5, weight: .medium))
                        Spacer()
                    }
                    .foregroundStyle(.secondary)
                    .padding(.vertical, 3)
                }
                .buttonStyle(.plain)

                if showPicker || card.candidates.isEmpty {
                    TextField("输入姓名搜索或新建…", text: $searchQuery)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 12))
                        .disabled(model.isSubmittingQuickLabel)

                    let trimmed = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
                    let matches = filteredPeople(query: trimmed)

                    if !matches.isEmpty {
                        VStack(spacing: 3) {
                            ForEach(matches.prefix(5)) { person in
                                Button {
                                    model.submitQuickAction(
                                        action: "assign",
                                        card: card,
                                        personId: person.personId,
                                        displayName: person.displayName
                                    )
                                } label: {
                                    HStack {
                                        Text(person.displayName)
                                            .font(.system(size: 12, weight: .medium))
                                            .foregroundStyle(.primary)
                                        Spacer()
                                        Text("选择")
                                            .font(.system(size: 10.5))
                                            .foregroundStyle(.secondary)
                                    }
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 5)
                                    .background(cardSurface, in: RoundedRectangle(cornerRadius: 6, style: .continuous))
                                }
                                .buttonStyle(.plain)
                                .disabled(model.isSubmittingQuickLabel)
                            }
                        }
                    }

                    if !trimmed.isEmpty && !model.quickPeople.contains(where: { $0.displayName == trimmed }) {
                        Button {
                            model.submitQuickAction(
                                action: "create_person",
                                card: card,
                                displayName: trimmed
                            )
                        } label: {
                            HStack(spacing: 5) {
                                Image(systemName: "person.badge.plus")
                                    .font(.system(size: 11.5))
                                Text("新建「\(trimmed)」并标注")
                                    .font(.system(size: 12, weight: .semibold))
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 5)
                        }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.small)
                        .disabled(model.isSubmittingQuickLabel)
                    }
                }
            }
        }
    }

    private func warningBanner(warning: QuickWarning, card: QuickVoiceCard) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 6) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .font(.system(size: 13))
                    .foregroundStyle(.orange)
                VStack(alignment: .leading, spacing: 3) {
                    Text(warning.title)
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(.primary)
                    Text(warning.message)
                        .font(.system(size: 11.5))
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            VStack(spacing: 6) {
                if warning.type == "mixed_selection" {
                    Button {
                        model.openURLString(card.webSplitUrl)
                    } label: {
                        Text("去 2D 云图拆分混声 ↗")
                            .font(.system(size: 12, weight: .semibold))
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(.orange)
                    .controlSize(.small)
                } else if let recId = warning.recommendedPersonId, let recName = warning.recommendedDisplayName {
                    Button {
                        model.confirmWarningWithRecommended(personId: recId, displayName: recName, card: card)
                    } label: {
                        Text("改标为「\(recName)」")
                            .font(.system(size: 12, weight: .semibold))
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(.orange)
                    .controlSize(.small)
                    .disabled(model.isSubmittingQuickLabel)
                }

                HStack(spacing: 6) {
                    Button("仍按我选的保存") {
                        model.confirmWarningForce()
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(model.isSubmittingQuickLabel)

                    Button("取消") {
                        model.dismissWarning()
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(model.isSubmittingQuickLabel)
                }
            }
        }
        .padding(10)
        .background(Color.orange.opacity(0.13), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(Color.orange.opacity(0.40), lineWidth: 1)
        )
    }

    private func activeClip(for card: QuickVoiceCard) -> QuickAudioClip? {
        guard !card.clips.isEmpty else { return nil }
        return card.clips[clipIndex % card.clips.count]
    }

    private func filteredPeople(query: String) -> [QuickPersonOption] {
        if query.isEmpty {
            return Array(model.quickPeople.prefix(5))
        }
        let lower = query.lowercased()
        return model.quickPeople.filter { $0.displayName.lowercased().contains(lower) }
    }

    private func meetingMetaText(_ card: QuickVoiceCard) -> String {
        let durText: String
        if card.speechSeconds >= 60 {
            let mins = Int(card.speechSeconds) / 60
            let secs = Int(card.speechSeconds) % 60
            durText = secs > 0 ? "约 \(mins)分\(secs)秒" : "约 \(mins)分钟"
        } else {
            durText = "约 \(max(1, Int(card.speechSeconds.rounded()))) 秒"
        }
        let datePart = card.dateLabel.count >= 10 ? String(card.dateLabel.dropFirst(5)) : card.dateLabel
        let timePart = [datePart, card.timeRange].filter { !$0.isEmpty }.joined(separator: " ")
        return [timePart, durText, "\(card.segmentCount) 句"].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    private func formatSeconds(_ ms: Int) -> String {
        let secs = max(0.1, Double(ms) / 1000.0)
        return String(format: "%.1fs", secs)
    }

    private var cardSurface: Color {
        colorScheme == .dark ? Color.white.opacity(0.06) : Color.black.opacity(0.045)
    }
}
