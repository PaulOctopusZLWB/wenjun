// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import Foundation

public struct QuickAudioClip: Codable, Sendable, Equatable, Identifiable {
    public let segmentId: String
    public let text: String
    public let durationMs: Int
    public let timestamp: String
    public let audioUrl: String

    public var id: String { segmentId }

    public init(
        segmentId: String,
        text: String,
        durationMs: Int,
        timestamp: String = "",
        audioUrl: String
    ) {
        self.segmentId = segmentId
        self.text = text
        self.durationMs = durationMs
        self.timestamp = timestamp
        self.audioUrl = audioUrl
    }

    enum CodingKeys: String, CodingKey {
        case segmentId = "segment_id"
        case text
        case durationMs = "duration_ms"
        case timestamp
        case audioUrl = "audio_url"
    }
}

public struct QuickCandidate: Codable, Sendable, Equatable, Identifiable {
    public let personId: String
    public let displayName: String
    public let confidence: String
    public let confidenceLabel: String
    public let isSessionPrior: Bool

    public var id: String { personId }

    public init(
        personId: String,
        displayName: String,
        confidence: String = "medium",
        confidenceLabel: String = "可能匹配",
        isSessionPrior: Bool = false
    ) {
        self.personId = personId
        self.displayName = displayName
        self.confidence = confidence
        self.confidenceLabel = confidenceLabel
        self.isSessionPrior = isSessionPrior
    }

    enum CodingKeys: String, CodingKey {
        case personId = "person_id"
        case displayName = "display_name"
        case confidence
        case confidenceLabel = "confidence_label"
        case isSessionPrior = "is_session_prior"
    }
}

public struct QuickMixedPerson: Codable, Sendable, Equatable, Identifiable {
    public let personId: String
    public let displayName: String

    public var id: String { personId }

    public init(personId: String, displayName: String) {
        self.personId = personId
        self.displayName = displayName
    }

    enum CodingKeys: String, CodingKey {
        case personId = "person_id"
        case displayName = "display_name"
    }
}

public struct QuickWarning: Codable, Sendable, Equatable {
    public let type: String
    public let severity: String
    public let title: String
    public let message: String
    public let recommendedPersonId: String?
    public let recommendedDisplayName: String?
    public let mixedPeople: [QuickMixedPerson]

    public init(
        type: String,
        severity: String = "high",
        title: String,
        message: String,
        recommendedPersonId: String? = nil,
        recommendedDisplayName: String? = nil,
        mixedPeople: [QuickMixedPerson] = []
    ) {
        self.type = type
        self.severity = severity
        self.title = title
        self.message = message
        self.recommendedPersonId = recommendedPersonId
        self.recommendedDisplayName = recommendedDisplayName
        self.mixedPeople = mixedPeople
    }

    enum CodingKeys: String, CodingKey {
        case type
        case severity
        case title
        case message
        case recommendedPersonId = "recommended_person_id"
        case recommendedDisplayName = "recommended_display_name"
        case mixedPeople = "mixed_people"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.type = try c.decode(String.self, forKey: .type)
        self.severity = try c.decodeIfPresent(String.self, forKey: .severity) ?? "high"
        self.title = try c.decode(String.self, forKey: .title)
        self.message = try c.decode(String.self, forKey: .message)
        self.recommendedPersonId = try c.decodeIfPresent(String.self, forKey: .recommendedPersonId)
        self.recommendedDisplayName = try c.decodeIfPresent(String.self, forKey: .recommendedDisplayName)
        self.mixedPeople = try c.decodeIfPresent([QuickMixedPerson].self, forKey: .mixedPeople) ?? []
    }
}

public struct QuickVoiceCard: Codable, Sendable, Equatable, Identifiable {
    public let groupId: String
    public let kind: String
    public let meetingId: String
    public let meetingTitle: String
    public let sessionId: String
    public let dateLabel: String
    public let timeRange: String
    public let segmentIds: [String]
    public let segmentCount: Int
    public let speechSeconds: Double
    public let suggestedPersonId: String?
    public let suggestedDisplayName: String?
    public let clips: [QuickAudioClip]
    public let candidates: [QuickCandidate]
    public let hasMixedRisk: Bool
    public let mixedPeople: [QuickMixedPerson]
    public let webSplitUrl: String
    public let webMeetingUrl: String

    public var id: String { groupId }

    enum CodingKeys: String, CodingKey {
        case groupId = "group_id"
        case kind
        case meetingId = "meeting_id"
        case meetingTitle = "meeting_title"
        case sessionId = "session_id"
        case dateLabel = "date_label"
        case timeRange = "time_range"
        case segmentIds = "segment_ids"
        case segmentCount = "segment_count"
        case speechSeconds = "speech_seconds"
        case suggestedPersonId = "suggested_person_id"
        case suggestedDisplayName = "suggested_display_name"
        case clips
        case candidates
        case hasMixedRisk = "has_mixed_risk"
        case mixedPeople = "mixed_people"
        case webSplitUrl = "web_split_url"
        case webMeetingUrl = "web_meeting_url"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.groupId = try c.decode(String.self, forKey: .groupId)
        self.kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? "unknown"
        self.meetingId = try c.decode(String.self, forKey: .meetingId)
        self.meetingTitle = try c.decodeIfPresent(String.self, forKey: .meetingTitle) ?? "未命名会议"
        self.sessionId = try c.decodeIfPresent(String.self, forKey: .sessionId) ?? ""
        self.dateLabel = try c.decodeIfPresent(String.self, forKey: .dateLabel) ?? ""
        self.timeRange = try c.decodeIfPresent(String.self, forKey: .timeRange) ?? ""
        self.segmentIds = try c.decodeIfPresent([String].self, forKey: .segmentIds) ?? []
        self.segmentCount = try c.decodeIfPresent(Int.self, forKey: .segmentCount) ?? self.segmentIds.count
        self.speechSeconds = try c.decodeIfPresent(Double.self, forKey: .speechSeconds) ?? 0
        self.suggestedPersonId = try c.decodeIfPresent(String.self, forKey: .suggestedPersonId)
        self.suggestedDisplayName = try c.decodeIfPresent(String.self, forKey: .suggestedDisplayName)
        self.clips = try c.decodeIfPresent([QuickAudioClip].self, forKey: .clips) ?? []
        self.candidates = try c.decodeIfPresent([QuickCandidate].self, forKey: .candidates) ?? []
        self.hasMixedRisk = try c.decodeIfPresent(Bool.self, forKey: .hasMixedRisk) ?? false
        self.mixedPeople = try c.decodeIfPresent([QuickMixedPerson].self, forKey: .mixedPeople) ?? []
        self.webSplitUrl = try c.decodeIfPresent(String.self, forKey: .webSplitUrl) ?? "http://127.0.0.1:8765/app/#tab=speakers"
        self.webMeetingUrl = try c.decodeIfPresent(String.self, forKey: .webMeetingUrl) ?? "http://127.0.0.1:8765/app/#tab=inbox"
    }
}

public struct QuickIdentifyQueueResponse: Codable, Sendable, Equatable {
    public let totalPending: Int
    public let returned: Int
    public let days: Int
    public let items: [QuickVoiceCard]

    public init(totalPending: Int = 0, returned: Int = 0, days: Int = 14, items: [QuickVoiceCard] = []) {
        self.totalPending = totalPending
        self.returned = returned
        self.days = days
        self.items = items
    }

    enum CodingKeys: String, CodingKey {
        case totalPending = "total_pending"
        case returned
        case days
        case items
    }
}

public struct QuickPersonOption: Codable, Sendable, Equatable, Identifiable {
    public let personId: String
    public let displayName: String
    public let personType: String
    public let isSelf: Bool

    public var id: String { personId }

    public init(personId: String, displayName: String, personType: String = "contact", isSelf: Bool = false) {
        self.personId = personId
        self.displayName = displayName
        self.personType = personType
        self.isSelf = isSelf
    }

    enum CodingKeys: String, CodingKey {
        case personId = "person_id"
        case displayName = "display_name"
        case personType = "person_type"
        case isSelf = "is_self"
    }
}

public struct QuickPeopleResponse: Codable, Sendable, Equatable {
    public let people: [QuickPersonOption]
}

public struct QuickLabelRequest: Codable, Sendable, Equatable {
    public let action: String
    public let meetingId: String
    public let sessionId: String?
    public let segmentIds: [String]
    public let personId: String?
    public let displayName: String?
    public let force: Bool

    public init(
        action: String,
        meetingId: String,
        sessionId: String?,
        segmentIds: [String],
        personId: String? = nil,
        displayName: String? = nil,
        force: Bool = false
    ) {
        self.action = action
        self.meetingId = meetingId
        self.sessionId = sessionId
        self.segmentIds = segmentIds
        self.personId = personId
        self.displayName = displayName
        self.force = force
    }

    enum CodingKeys: String, CodingKey {
        case action
        case meetingId = "meeting_id"
        case sessionId = "session_id"
        case segmentIds = "segment_ids"
        case personId = "person_id"
        case displayName = "display_name"
        case force
    }
}

public struct QuickLabelResponse: Codable, Sendable, Equatable {
    public let status: String
    public let action: String?
    public let labeledCount: Int?
    public let propagatedCount: Int?
    public let personId: String?
    public let displayName: String?
    public let remainingPending: Int?
    public let warning: QuickWarning?
    public let candidates: [QuickCandidate]?
    public let mixedRisk: Bool?

    enum CodingKeys: String, CodingKey {
        case status
        case action
        case labeledCount = "labeled_count"
        case propagatedCount = "propagated_count"
        case personId = "person_id"
        case displayName = "display_name"
        case remainingPending = "remaining_pending"
        case warning
        case candidates
        case mixedRisk = "mixed_risk"
    }
}
