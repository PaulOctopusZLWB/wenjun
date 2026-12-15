// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import Foundation
import Testing
@testable import ZhiJiCore

@Suite("QuickIdentifyModels Decoding")
struct QuickIdentifyModelsTests {
    @Test("Decodes quick queue payload with clips, candidates, and deep link")
    func decodesQuickQueue() throws {
        let json = """
        {
          "total_pending": 3,
          "returned": 1,
          "days": 14,
          "items": [
            {
              "group_id": "qg_abcd1234",
              "kind": "unknown",
              "meeting_id": "meeting_auto_01",
              "meeting_title": "周四评审会",
              "session_id": "ses_123",
              "date_label": "2026-12-03",
              "time_range": "14:00–15:30",
              "segment_ids": ["seg_1", "seg_2"],
              "segment_count": 2,
              "speech_seconds": 18.5,
              "suggested_person_id": null,
              "suggested_display_name": null,
              "clips": [
                {
                  "segment_id": "seg_1",
                  "text": "我们今天把接口规范确认一下",
                  "duration_ms": 3200,
                  "timestamp": "14:05",
                  "audio_url": "/api/audio/segments/seg_1"
                }
              ],
              "candidates": [
                {
                  "person_id": "per_zhk",
                  "display_name": "张浩琨",
                  "confidence": "high",
                  "confidence_label": "高度相似",
                  "is_session_prior": true
                }
              ],
              "has_mixed_risk": false,
              "mixed_people": [],
              "web_split_url": "http://127.0.0.1:8765/app/#tab=speakers&session=ses_123",
              "web_meeting_url": "http://127.0.0.1:8765/app/#tab=inbox"
            }
          ]
        }
        """
        let decoded = try JSONDecoder().decode(QuickIdentifyQueueResponse.self, from: Data(json.utf8))
        #expect(decoded.totalPending == 3)
        #expect(decoded.items.count == 1)
        let card = try #require(decoded.items.first)
        #expect(card.meetingTitle == "周四评审会")
        #expect(card.clips.first?.durationMs == 3200)
        #expect(card.candidates.first?.displayName == "张浩琨")
        #expect(card.candidates.first?.isSessionPrior == true)
        #expect(card.webSplitUrl.contains("#tab=speakers&session=ses_123"))
    }

    @Test("Decodes guarded warning response without writing")
    func decodesWarningResponse() throws {
        let json = """
        {
          "status": "warning",
          "warning": {
            "type": "stronger_other_candidate",
            "severity": "high",
            "title": "这段声音更像「张浩琨」",
            "message": "与库中「张浩琨」历史声纹高度一致，但与「范英杰」差异较大。",
            "recommended_person_id": "per_zhk",
            "recommended_display_name": "张浩琨",
            "mixed_people": []
          },
          "candidates": [],
          "mixed_risk": false
        }
        """
        let decoded = try JSONDecoder().decode(QuickLabelResponse.self, from: Data(json.utf8))
        #expect(decoded.status == "warning")
        #expect(decoded.warning?.type == "stronger_other_candidate")
        #expect(decoded.warning?.recommendedPersonId == "per_zhk")
        #expect(decoded.warning?.recommendedDisplayName == "张浩琨")
    }

    @Test("TrayStatusSnapshot decodes optional quick_pending_count and falls back cleanly")
    func decodesOptionalQuickPendingCount() throws {
        let withCount = """
        {
          "state": "idle",
          "headline": "闻君待命中",
          "subheadline": "等待录音",
          "progress": 0,
          "eta_confidence": "none",
          "worker_running": false,
          "device": {"connected": false, "unseen_audio_count": 0, "access_status": "disconnected", "safe_to_eject": false},
          "stages": [],
          "auto_ingest": {"enabled": true, "running": true, "phase": "idle"},
          "quick_pending_count": 4,
          "web_base_url": "http://127.0.0.1:8765/app/",
          "updated_at": "2026-12-04T06:00:00Z"
        }
        """
        let snap = try JSONDecoder().decode(TrayStatusSnapshot.self, from: Data(withCount.utf8))
        #expect(snap.quickPendingCount == 4)
        #expect(snap.pendingVoiceCount == 4)
    }
}
