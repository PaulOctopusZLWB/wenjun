// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import AVFoundation
import Foundation
import Observation
import ZhiJiCore

@MainActor
@Observable
final class SegmentAudioPlayer: NSObject, AVAudioPlayerDelegate {
    private(set) var playingSegmentId: String?
    private(set) var loadingSegmentId: String?
    private(set) var errorMessage: String?

    private var player: AVAudioPlayer?
    private var activePlayerID: ObjectIdentifier?
    private var fetchTask: Task<Void, Never>?

    func togglePlay(segmentId: String, client: BackendClient) {
        if playingSegmentId == segmentId {
            stop()
            return
        }
        stop()
        errorMessage = nil
        loadingSegmentId = segmentId
        fetchTask = Task { [weak self] in
            do {
                let data = try await client.fetchSegmentAudioData(segmentId: segmentId)
                guard !Task.isCancelled, let self else { return }
                let audioPlayer = try AVAudioPlayer(data: data)
                audioPlayer.delegate = self
                audioPlayer.prepareToPlay()
                if audioPlayer.play() {
                    self.player = audioPlayer
                    self.activePlayerID = ObjectIdentifier(audioPlayer)
                    self.playingSegmentId = segmentId
                    self.loadingSegmentId = nil
                } else {
                    self.loadingSegmentId = nil
                    self.errorMessage = "无法启动音频播放"
                }
            } catch {
                guard !Task.isCancelled, let self else { return }
                self.loadingSegmentId = nil
                self.playingSegmentId = nil
                self.errorMessage = "音频片段暂时无法播放"
            }
        }
    }

    func stop() {
        fetchTask?.cancel()
        fetchTask = nil
        player?.stop()
        player = nil
        activePlayerID = nil
        playingSegmentId = nil
        loadingSegmentId = nil
    }

    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        let finishedID = ObjectIdentifier(player)
        Task { @MainActor [weak self] in
            guard let self, self.activePlayerID == finishedID else { return }
            self.player = nil
            self.activePlayerID = nil
            self.playingSegmentId = nil
        }
    }

    nonisolated func audioPlayerDecodeErrorDidOccur(_ player: AVAudioPlayer, error: (any Error)?) {
        let failedID = ObjectIdentifier(player)
        Task { @MainActor [weak self] in
            guard let self, self.activePlayerID == failedID else { return }
            self.player = nil
            self.activePlayerID = nil
            self.playingSegmentId = nil
            self.errorMessage = "音频解码失败"
        }
    }
}
