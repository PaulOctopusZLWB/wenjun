// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import Foundation

public enum TrayState: String, Codable, Sendable, Equatable {
    case offline
    case idle
    case permissionBlocked = "permission_blocked"
    case importing
    case processing
    case recovering
    case enriching
    case needsAttention = "needs_attention"
    case completed

    public var isWorking: Bool {
        switch self {
        case .importing, .processing, .recovering, .enriching:
            return true
        case .offline, .idle, .permissionBlocked, .needsAttention, .completed:
            return false
        }
    }
}

public struct TrayDeviceStatus: Codable, Sendable, Equatable {
    public let connected: Bool
    public let label: String?
    public let rootPath: String?
    public let unseenAudioCount: Int
    public let accessStatus: String
    public let accessHint: String?
    public let safeToEject: Bool

    public init(
        connected: Bool = false,
        label: String? = nil,
        rootPath: String? = nil,
        unseenAudioCount: Int = 0,
        accessStatus: String = "disconnected",
        accessHint: String? = nil,
        safeToEject: Bool = false
    ) {
        self.connected = connected
        self.label = label
        self.rootPath = rootPath
        self.unseenAudioCount = unseenAudioCount
        self.accessStatus = accessStatus
        self.accessHint = accessHint
        self.safeToEject = safeToEject
    }

    enum CodingKeys: String, CodingKey {
        case connected
        case label
        case rootPath = "root_path"
        case unseenAudioCount = "unseen_audio_count"
        case accessStatus = "access_status"
        case accessHint = "access_hint"
        case safeToEject = "safe_to_eject"
    }
}

public struct TrayCurrentItem: Codable, Sendable, Equatable {
    public let stageKey: String
    public let label: String
    public let durationMs: Int?
    public let detail: String?
    public let elapsedSeconds: Int?

    public init(
        stageKey: String,
        label: String,
        durationMs: Int? = nil,
        detail: String? = nil,
        elapsedSeconds: Int? = nil
    ) {
        self.stageKey = stageKey
        self.label = label
        self.durationMs = durationMs
        self.detail = detail
        self.elapsedSeconds = elapsedSeconds
    }

    enum CodingKeys: String, CodingKey {
        case stageKey = "stage_key"
        case label
        case durationMs = "duration_ms"
        case detail
        case elapsedSeconds = "elapsed_seconds"
    }
}

public struct TrayStage: Codable, Sendable, Equatable, Identifiable {
    public let key: String
    public let label: String
    public let status: String
    public let done: Int
    public let total: Int
    public let detail: String?

    public var id: String { key }

    public init(
        key: String,
        label: String,
        status: String,
        done: Int,
        total: Int,
        detail: String? = nil
    ) {
        self.key = key
        self.label = label
        self.status = status
        self.done = done
        self.total = total
        self.detail = detail
    }
}

public struct TrayBatchInfo: Codable, Sendable, Equatable {
    public let runId: String
    public let sourceLabel: String
    public let startedAt: String?
    public let detectedFiles: Int
    public let importedFiles: Int
    public let duplicateFiles: Int
    public let bytesDone: Int64
    public let bytesTotal: Int64
    public let failedInBatch: Int
    public let recoveredFiles: Int
    public let recoveringDone: Int
    public let recoveringTotal: Int

    public init(
        runId: String,
        sourceLabel: String,
        startedAt: String? = nil,
        detectedFiles: Int = 0,
        importedFiles: Int = 0,
        duplicateFiles: Int = 0,
        bytesDone: Int64 = 0,
        bytesTotal: Int64 = 0,
        failedInBatch: Int = 0,
        recoveredFiles: Int = 0,
        recoveringDone: Int = 0,
        recoveringTotal: Int = 0
    ) {
        self.runId = runId
        self.sourceLabel = sourceLabel
        self.startedAt = startedAt
        self.detectedFiles = detectedFiles
        self.importedFiles = importedFiles
        self.duplicateFiles = duplicateFiles
        self.bytesDone = bytesDone
        self.bytesTotal = bytesTotal
        self.failedInBatch = failedInBatch
        self.recoveredFiles = recoveredFiles
        self.recoveringDone = recoveringDone
        self.recoveringTotal = recoveringTotal
    }

    enum CodingKeys: String, CodingKey {
        case runId = "run_id"
        case sourceLabel = "source_label"
        case startedAt = "started_at"
        case detectedFiles = "detected_files"
        case importedFiles = "imported_files"
        case duplicateFiles = "duplicate_files"
        case bytesDone = "bytes_done"
        case bytesTotal = "bytes_total"
        case failedInBatch = "failed_in_batch"
        case recoveredFiles = "recovered_files"
        case recoveringDone = "recovering_done"
        case recoveringTotal = "recovering_total"
    }
}

public struct TrayAutoIngestStatus: Codable, Sendable, Equatable {
    public let enabled: Bool
    public let running: Bool
    public let phase: String
    public let lastScanAt: String?

    public init(
        enabled: Bool = false,
        running: Bool = false,
        phase: String = "idle",
        lastScanAt: String? = nil
    ) {
        self.enabled = enabled
        self.running = running
        self.phase = phase
        self.lastScanAt = lastScanAt
    }

    enum CodingKeys: String, CodingKey {
        case enabled
        case running
        case phase
        case lastScanAt = "last_scan_at"
    }
}

public struct TrayLastRun: Codable, Sendable, Equatable {
    public let runId: String?
    public let status: String
    public let sourceLabel: String?
    public let startedAt: String?
    public let finishedAt: String?
    public let detectedFiles: Int?
    public let importedFiles: Int
    public let windowedRecoveredFiles: Int?
    public let newSessions: Int?
    public let newUnknownVoices: Int?
    public let newUnattributedSegments: Int?
    public let priorsSynced: Int?
    public let needsHumanAttention: Bool
    public let reviewUrl: String?

    public init(
        runId: String? = nil,
        status: String,
        sourceLabel: String? = nil,
        startedAt: String? = nil,
        finishedAt: String? = nil,
        detectedFiles: Int? = nil,
        importedFiles: Int = 0,
        windowedRecoveredFiles: Int? = nil,
        newSessions: Int? = nil,
        newUnknownVoices: Int? = nil,
        newUnattributedSegments: Int? = nil,
        priorsSynced: Int? = nil,
        needsHumanAttention: Bool = false,
        reviewUrl: String? = nil
    ) {
        self.runId = runId
        self.status = status
        self.sourceLabel = sourceLabel
        self.startedAt = startedAt
        self.finishedAt = finishedAt
        self.detectedFiles = detectedFiles
        self.importedFiles = importedFiles
        self.windowedRecoveredFiles = windowedRecoveredFiles
        self.newSessions = newSessions
        self.newUnknownVoices = newUnknownVoices
        self.newUnattributedSegments = newUnattributedSegments
        self.priorsSynced = priorsSynced
        self.needsHumanAttention = needsHumanAttention
        self.reviewUrl = reviewUrl
    }

    enum CodingKeys: String, CodingKey {
        case runId = "run_id"
        case status
        case sourceLabel = "source_label"
        case startedAt = "started_at"
        case finishedAt = "finished_at"
        case detectedFiles = "detected_files"
        case importedFiles = "imported_files"
        case windowedRecoveredFiles = "windowed_recovered_files"
        case newSessions = "new_sessions"
        case newUnknownVoices = "new_unknown_voices"
        case newUnattributedSegments = "new_unattributed_segments"
        case priorsSynced = "priors_synced"
        case needsHumanAttention = "needs_human_attention"
        case reviewUrl = "review_url"
    }
}

public struct TrayStatusSnapshot: Codable, Sendable, Equatable {
    public let state: TrayState
    public let headline: String
    public let subheadline: String
    public let progress: Double
    public let etaSeconds: Int?
    public let etaConfidence: String
    public let elapsedSeconds: Int?
    public let workerRunning: Bool
    public let device: TrayDeviceStatus
    public let currentItem: TrayCurrentItem?
    public let stages: [TrayStage]
    public let batch: TrayBatchInfo?
    public let autoIngest: TrayAutoIngestStatus
    public let lastRun: TrayLastRun?
    public let quickPendingCount: Int?
    public let webBaseUrl: String
    public let updatedAt: String

    public init(
        state: TrayState,
        headline: String,
        subheadline: String,
        progress: Double,
        etaSeconds: Int? = nil,
        etaConfidence: String = "none",
        elapsedSeconds: Int? = nil,
        workerRunning: Bool = false,
        device: TrayDeviceStatus = TrayDeviceStatus(),
        currentItem: TrayCurrentItem? = nil,
        stages: [TrayStage] = [],
        batch: TrayBatchInfo? = nil,
        autoIngest: TrayAutoIngestStatus = TrayAutoIngestStatus(),
        lastRun: TrayLastRun? = nil,
        quickPendingCount: Int? = nil,
        webBaseUrl: String = "http://127.0.0.1:8765/app/",
        updatedAt: String = ""
    ) {
        self.state = state
        self.headline = headline
        self.subheadline = subheadline
        self.progress = progress
        self.etaSeconds = etaSeconds
        self.etaConfidence = etaConfidence
        self.elapsedSeconds = elapsedSeconds
        self.workerRunning = workerRunning
        self.device = device
        self.currentItem = currentItem
        self.stages = stages
        self.batch = batch
        self.autoIngest = autoIngest
        self.lastRun = lastRun
        self.quickPendingCount = quickPendingCount
        self.webBaseUrl = webBaseUrl
        self.updatedAt = updatedAt
    }

    enum CodingKeys: String, CodingKey {
        case state
        case headline
        case subheadline
        case progress
        case etaSeconds = "eta_seconds"
        case etaConfidence = "eta_confidence"
        case elapsedSeconds = "elapsed_seconds"
        case workerRunning = "worker_running"
        case device
        case currentItem = "current_item"
        case stages
        case batch
        case autoIngest = "auto_ingest"
        case lastRun = "last_run"
        case quickPendingCount = "quick_pending_count"
        case webBaseUrl = "web_base_url"
        case updatedAt = "updated_at"
    }

    public static func offlineSnapshot(baseURL: URL) -> TrayStatusSnapshot {
        let webBase = baseURL.appendingPathComponent("app").absoluteString + "/"
        return TrayStatusSnapshot(
            state: .offline,
            headline: "闻君后台未连接",
            subheadline: "等待本地服务 127.0.0.1:8765 启动…",
            progress: 0,
            etaSeconds: nil,
            etaConfidence: "none",
            elapsedSeconds: nil,
            workerRunning: false,
            device: TrayDeviceStatus(),
            currentItem: nil,
            stages: [
                TrayStage(key: "import", label: "导入拷贝", status: "pending", done: 0, total: 0),
                TrayStage(key: "transcribe", label: "转写分离", status: "pending", done: 0, total: 0),
                TrayStage(key: "features", label: "声纹归属", status: "pending", done: 0, total: 0),
                TrayStage(key: "sessions", label: "会话切分", status: "pending", done: 0, total: 0),
                TrayStage(key: "enrich", label: "先验整理", status: "pending", done: 0, total: 1),
            ],
            batch: nil,
            autoIngest: TrayAutoIngestStatus(),
            lastRun: nil,
            webBaseUrl: webBase,
            updatedAt: ""
        )
    }

    public var activeStageKey: String? {
        if let item = currentItem { return item.stageKey }
        return stages.first(where: { $0.status == "running" })?.key
    }

    public var primaryActionURL: URL? {
        if state == .needsAttention, let review = lastRun?.reviewUrl, let url = URL(string: review) {
            return url
        }
        return URL(string: webBaseUrl + "#tab=inbox")
    }

    public var pendingVoiceCount: Int {
        if let quickPendingCount {
            return max(0, quickPendingCount)
        }
        return max(0, lastRun?.newUnknownVoices ?? 0)
    }

    public var primaryActionTitle: String {
        if state == .needsAttention {
            return "去辨识新声音"
        }
        return "打开闻君面板"
    }
}
