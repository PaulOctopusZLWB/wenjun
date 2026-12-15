// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import Foundation
import Testing
@testable import ZhiJiCore

@Test func smartAutoShowsDuringWorkAndHidesAfter12sCompletionHold() {
    let finishedAt = "2026-11-25T12:00:00Z"
    let completed = TrayStatusSnapshot(
        state: .completed,
        headline: "完成",
        subheadline: "",
        progress: 1.0,
        lastRun: TrayLastRun(status: "auto_completed", finishedAt: finishedAt, importedFiles: 3, needsHumanAttention: false)
    )

    let tPlus5 = HUDVisibilityPolicy.parseISO8601("2026-11-25T12:00:05Z")!
    let p5 = HUDVisibilityPolicy.resolve(mode: .smartAuto, snapshot: completed, acknowledgedRunKey: nil, now: tPlus5)
    #expect(p5.shouldShow == true)
    #expect(p5.effectiveState == .completed)
    #expect((p5.autoHideAfterSeconds ?? 0) > 6.5)

    let tPlus15 = HUDVisibilityPolicy.parseISO8601("2026-11-25T12:00:15Z")!
    let p15 = HUDVisibilityPolicy.resolve(mode: .smartAuto, snapshot: completed, acknowledgedRunKey: nil, now: tPlus15)
    #expect(p15.shouldShow == false)
    #expect(p15.effectiveState == .idle)

    // Acknowledging early immediately dismisses completed / needsAttention states.
    let acked = HUDVisibilityPolicy.resolve(mode: .smartAuto, snapshot: completed, acknowledgedRunKey: finishedAt, now: tPlus5)
    #expect(acked.shouldShow == false)
    #expect(acked.effectiveState == .idle)
}

@Test func alwaysOnAndHiddenModesOverrideSmartAutoVisibility() {
    let idle = TrayStatusSnapshot(state: .idle, headline: "待命", subheadline: "", progress: 0)
    let always = HUDVisibilityPolicy.resolve(mode: .alwaysOn, snapshot: idle, acknowledgedRunKey: nil)
    #expect(always.shouldShow == true)

    let processing = TrayStatusSnapshot(state: .processing, headline: "转写", subheadline: "", progress: 0.4)
    let hidden = HUDVisibilityPolicy.resolve(mode: .hidden, snapshot: processing, acknowledgedRunKey: nil)
    #expect(hidden.shouldShow == false)
}
