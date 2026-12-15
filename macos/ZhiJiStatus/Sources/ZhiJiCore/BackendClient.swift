// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import Foundation

public struct SSEEvent: Equatable, Sendable {
    public let name: String
    public let data: String

    public init(name: String, data: String) {
        self.name = name
        self.data = data
    }
}

public struct SSELineParser: Sendable {
    private var currentEvent: String = "message"
    private var dataLines: [String] = []

    public init() {}

    public mutating func feed(line rawLine: String) -> SSEEvent? {
        let line = rawLine.hasSuffix("\r") ? String(rawLine.dropLast()) : rawLine
        if line.isEmpty {
            guard !dataLines.isEmpty else {
                currentEvent = "message"
                return nil
            }
            let event = SSEEvent(name: currentEvent, data: dataLines.joined(separator: "\n"))
            currentEvent = "message"
            dataLines.removeAll(keepingCapacity: true)
            return event
        }
        if line.hasPrefix(":") {
            return nil
        }
        if line.hasPrefix("event:") {
            currentEvent = line.dropFirst(6).trimmingCharacters(in: .whitespaces)
            return nil
        }
        if line.hasPrefix("data:") {
            var payload = String(line.dropFirst(5))
            if payload.hasPrefix(" ") {
                payload.removeFirst()
            }
            dataLines.append(payload)
            return nil
        }
        return nil
    }
}

public final class BackendClient: Sendable {
    public let baseURL: URL
    private let restSession: URLSession
    private let sseSession: URLSession

    public init(baseURL: URL = URL(string: "http://127.0.0.1:8765")!) {
        self.baseURL = baseURL

        let restConfig = URLSessionConfiguration.ephemeral
        restConfig.timeoutIntervalForRequest = 6
        restConfig.timeoutIntervalForResource = 12
        restConfig.waitsForConnectivity = false
        self.restSession = URLSession(configuration: restConfig)

        let sseConfig = URLSessionConfiguration.ephemeral
        sseConfig.timeoutIntervalForRequest = 60
        sseConfig.timeoutIntervalForResource = 60 * 60 * 24
        sseConfig.waitsForConnectivity = false
        self.sseSession = URLSession(configuration: sseConfig)
    }

    public func fetchStatus() async throws -> TrayStatusSnapshot {
        let url = baseURL.appendingPathComponent("api/tray/status")
        var request = URLRequest(url: url)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        let (data, response) = try await restSession.data(for: request)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw URLError(.badServerResponse)
        }
        return try JSONDecoder().decode(TrayStatusSnapshot.self, from: data)
    }

    public func fetchQuickQueue(days: Int = 14, limit: Int = 20) async throws -> QuickIdentifyQueueResponse {
        var components = URLComponents(url: baseURL.appendingPathComponent("api/tray/quick-queue"), resolvingAgainstBaseURL: false)
        components?.queryItems = [
            URLQueryItem(name: "days", value: "\(days)"),
            URLQueryItem(name: "limit", value: "\(limit)"),
        ]
        guard let url = components?.url else {
            throw URLError(.badURL)
        }
        var request = URLRequest(url: url)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.timeoutInterval = 15
        let (data, response) = try await restSession.data(for: request)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw URLError(.badServerResponse)
        }
        return try JSONDecoder().decode(QuickIdentifyQueueResponse.self, from: data)
    }

    public func fetchQuickPeople() async throws -> [QuickPersonOption] {
        let url = baseURL.appendingPathComponent("api/tray/people")
        var request = URLRequest(url: url)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        let (data, response) = try await restSession.data(for: request)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw URLError(.badServerResponse)
        }
        return try JSONDecoder().decode(QuickPeopleResponse.self, from: data).people
    }

    public func submitQuickLabel(_ payload: QuickLabelRequest) async throws -> QuickLabelResponse {
        let url = baseURL.appendingPathComponent("api/tray/quick-label")
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 20
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder().encode(payload)
        let (data, response) = try await restSession.data(for: request)
        guard let http = response as? HTTPURLResponse else {
            throw URLError(.badServerResponse)
        }
        guard (200..<300).contains(http.statusCode) else {
            if let dict = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let detail = dict["detail"] as? String, !detail.isEmpty {
                throw NSError(domain: "ZhiJiBackend", code: http.statusCode, userInfo: [NSLocalizedDescriptionKey: detail])
            }
            throw URLError(.badServerResponse)
        }
        return try JSONDecoder().decode(QuickLabelResponse.self, from: data)
    }

    public func fetchSegmentAudioData(segmentId: String) async throws -> Data {
        let encoded = segmentId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? segmentId
        let url = baseURL.appendingPathComponent("api/audio/segments/\(encoded)")
        var request = URLRequest(url: url)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.timeoutInterval = 12
        let (data, response) = try await restSession.data(for: request)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw URLError(.badServerResponse)
        }
        return data
    }

    @discardableResult
    public func triggerScanNow() async -> Bool {
        await postJSON(path: "api/devices/auto-ingest/scan-now", body: nil)
    }

    @discardableResult
    public func setAutoIngest(enabled: Bool) async -> Bool {
        let payload = try? JSONSerialization.data(withJSONObject: ["enabled": enabled])
        return await postJSON(path: "api/devices/auto-ingest", body: payload)
    }

    @discardableResult
    public func stopPipeline() async -> Bool {
        await postJSON(path: "api/pipeline/stop", body: nil)
    }

    private func postJSON(path: String, body: Data?) async -> Bool {
        let url = baseURL.appendingPathComponent(path)
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        if let body {
            request.httpBody = body
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        do {
            let (_, response) = try await restSession.data(for: request)
            guard let http = response as? HTTPURLResponse else { return false }
            return (200..<300).contains(http.statusCode)
        } catch {
            return false
        }
    }

    public func streamEvents(
        onSnapshot: @escaping @Sendable (TrayStatusSnapshot) -> Void,
        onConnectionChanged: @escaping @Sendable (Bool) -> Void
    ) async {
        let decoder = JSONDecoder()
        var backoffSeconds: Double = 1.0

        while !Task.isCancelled {
            let url = baseURL.appendingPathComponent("api/tray/events")
            var request = URLRequest(url: url)
            request.setValue("text/event-stream", forHTTPHeaderField: "Accept")
            request.cachePolicy = .reloadIgnoringLocalCacheData

            do {
                let (bytes, response) = try await sseSession.bytes(for: request)
                guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
                    throw URLError(.badServerResponse)
                }
                backoffSeconds = 1.0
                onConnectionChanged(true)

                var parser = SSELineParser()
                var buffer = Data()
                for try await byte in bytes {
                    if Task.isCancelled { break }
                    if byte == 0x0A { // '\n'
                        let line = String(data: buffer, encoding: .utf8) ?? ""
                        buffer.removeAll(keepingCapacity: true)
                        if let event = parser.feed(line: line), event.name == "tray.status",
                           let payloadData = event.data.data(using: .utf8),
                           let snapshot = try? decoder.decode(TrayStatusSnapshot.self, from: payloadData) {
                            onSnapshot(snapshot)
                        }
                    } else {
                        buffer.append(byte)
                    }
                }
            } catch {
                if Task.isCancelled { break }
            }

            onConnectionChanged(false)
            let delayNs = UInt64(backoffSeconds * 1_000_000_000)
            try? await Task.sleep(nanoseconds: delayNs)
            backoffSeconds = min(5.0, backoffSeconds * 1.7)
        }
    }
}
