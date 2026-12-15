// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import Foundation

public enum ZhiJiFormatters {
    public static func formatETA(seconds: Int?) -> String? {
        guard let seconds, seconds > 0 else { return nil }
        if seconds < 60 {
            return "约 \(seconds) 秒"
        }
        let minutes = Int(ceil(Double(seconds) / 60.0))
        if minutes < 60 {
            return "约 \(minutes) 分钟"
        }
        let hours = minutes / 60
        let remMin = minutes % 60
        if remMin == 0 {
            return "约 \(hours) 小时"
        }
        return "约 \(hours) 小时 \(remMin) 分"
    }

    public static func formatShortETA(seconds: Int?) -> String? {
        guard let seconds, seconds > 0 else { return nil }
        if seconds < 60 {
            return "\(seconds)s"
        }
        let minutes = Int(ceil(Double(seconds) / 60.0))
        if minutes < 60 {
            return "\(minutes)m"
        }
        let hours = minutes / 60
        let remMin = minutes % 60
        return remMin == 0 ? "\(hours)h" : "\(hours)h\(remMin)m"
    }

    public static func formatElapsed(seconds: Int?) -> String? {
        guard let seconds, seconds >= 0 else { return nil }
        let hrs = seconds / 3600
        let mins = (seconds % 3600) / 60
        let secs = seconds % 60
        if hrs > 0 {
            return String(format: "%d:%02d:%02d", hrs, mins, secs)
        }
        return String(format: "%02d:%02d", mins, secs)
    }

    public static func formatBytes(_ bytes: Int64) -> String {
        guard bytes > 0 else { return "0 B" }
        let d = Double(bytes)
        if bytes >= 1_000_000_000 {
            return String(format: "%.2f GB", d / 1_000_000_000.0)
        }
        if bytes >= 1_000_000 {
            return String(format: "%.0f MB", d / 1_000_000.0)
        }
        if bytes >= 1_000 {
            return String(format: "%.0f KB", d / 1_000.0)
        }
        return "\(bytes) B"
    }

    public static func formatDurationMs(_ durationMs: Int?) -> String? {
        guard let durationMs, durationMs > 0 else { return nil }
        let totalSec = max(1, Int((Double(durationMs) / 1000.0).rounded()))
        let hrs = totalSec / 3600
        let mins = (totalSec % 3600) / 60
        let secs = totalSec % 60
        if hrs > 0 {
            return String(format: "%d小时%02d分", hrs, mins)
        }
        if mins > 0 {
            return String(format: "%d分%02d秒", mins, secs)
        }
        return "\(secs)秒"
    }

    public static func progressPercent(_ progress: Double) -> Int {
        let clamped = min(1.0, max(0.0, progress))
        return Int((clamped * 100.0).rounded())
    }

    public static func compactMenuBarLabel(
        snapshot: TrayStatusSnapshot,
        effectiveState: TrayState
    ) -> String? {
        switch effectiveState {
        case .offline, .idle:
            return nil
        case .permissionBlocked:
            return "需授权"
        case .importing:
            if let batch = snapshot.batch, batch.bytesTotal > 0 {
                let pct = progressPercent(Double(batch.bytesDone) / Double(batch.bytesTotal))
                return "拷贝 \(pct)%"
            }
            if let stage = snapshot.stages.first(where: { $0.key == "import" }), stage.total > 0 {
                return "拷贝 \(min(stage.done + 1, stage.total))/\(stage.total)"
            }
            return "扫描中"
        case .recovering:
            if let batch = snapshot.batch, batch.recoveringTotal > 0 {
                return "自愈 \(min(batch.recoveringDone + 1, batch.recoveringTotal))/\(batch.recoveringTotal)"
            }
            return "自愈中"
        case .enriching:
            return "同步…"
        case .processing:
            let stageKey = snapshot.activeStageKey
            if stageKey == "features" {
                let pct = progressPercent(snapshot.progress)
                return "声纹 \(pct)%"
            }
            if stageKey == "sessions" {
                return "切分…"
            }
            if let tStage = snapshot.stages.first(where: { $0.key == "transcribe" }), tStage.total > 0 {
                return "转写 \(min(tStage.done + 1, tStage.total))/\(tStage.total)"
            }
            return "\(progressPercent(snapshot.progress))%"
        case .needsAttention:
            let unk = snapshot.lastRun?.newUnknownVoices ?? 0
            return unk > 0 ? "!\(unk)声源" : "!待辨识"
        case .completed:
            return "已完成"
        }
    }

    public static func shortFilename(_ name: String, maxChars: Int = 26) -> String {
        guard name.count > maxChars, maxChars > 8 else { return name }
        let head = name.prefix(maxChars - 9)
        let tail = name.suffix(8)
        return "\(head)…\(tail)"
    }
}
