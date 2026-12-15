// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import Testing
@testable import ZhiJiCore

@Test func formatsChineseETAAndDurations() {
    #expect(ZhiJiFormatters.formatETA(seconds: nil) == nil)
    #expect(ZhiJiFormatters.formatETA(seconds: 42) == "约 42 秒")
    #expect(ZhiJiFormatters.formatETA(seconds: 612) == "约 11 分钟")
    #expect(ZhiJiFormatters.formatETA(seconds: 4500) == "约 1 小时 15 分")
    #expect(ZhiJiFormatters.formatShortETA(seconds: 612) == "11m")
    #expect(ZhiJiFormatters.formatBytes(3_646_672_856) == "3.65 GB")
    #expect(ZhiJiFormatters.formatDurationMs(2_292_000) == "38分12秒")
    #expect(ZhiJiFormatters.formatElapsed(seconds: 125) == "02:05")
}

@Test func menuBarLabelsStayCompactPerState() {
    let transcribing = TrayStatusSnapshot(
        state: .processing,
        headline: "转写与说话人分离",
        subheadline: "第 3 / 11 份",
        progress: 0.31,
        stages: [
            TrayStage(key: "transcribe", label: "转写分离", status: "running", done: 2, total: 11)
        ]
    )
    #expect(ZhiJiFormatters.compactMenuBarLabel(snapshot: transcribing, effectiveState: .processing) == "转写 3/11")

    let idle = TrayStatusSnapshot(state: .idle, headline: "待命", subheadline: "", progress: 0)
    #expect(ZhiJiFormatters.compactMenuBarLabel(snapshot: idle, effectiveState: .idle) == nil)

    let attention = TrayStatusSnapshot(
        state: .needsAttention,
        headline: "发现新声音",
        subheadline: "",
        progress: 1.0,
        lastRun: TrayLastRun(status: "needs_speaker_review", importedFiles: 2, newUnknownVoices: 2, needsHumanAttention: true)
    )
    #expect(ZhiJiFormatters.compactMenuBarLabel(snapshot: attention, effectiveState: .needsAttention) == "!2声源")
}
