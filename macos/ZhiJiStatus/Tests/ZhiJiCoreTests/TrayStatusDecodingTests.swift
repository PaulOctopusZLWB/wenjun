// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import Foundation
import Testing
@testable import ZhiJiCore

@Test func decodesPythonTraySnapshotPayload() throws {
    let json = """
    {
      "state": "processing",
      "headline": "转写与说话人分离",
      "subheadline": "第 2 / 11 份录音",
      "progress": 0.28,
      "eta_seconds": 612,
      "eta_confidence": "historical",
      "elapsed_seconds": 145,
      "worker_running": true,
      "device": {
        "connected": true,
        "label": "DJI Mic 3 (NO NAME)",
        "root_path": "/Volumes/NO NAME",
        "unseen_audio_count": 0,
        "access_status": "ok",
        "access_hint": null,
        "safe_to_eject": true
      },
      "current_item": {
        "stage_key": "transcribe",
        "label": "DJI_01_20261125_143022.WAV",
        "duration_ms": 2292000,
        "detail": "38分12秒",
        "elapsed_seconds": 42
      },
      "stages": [
        {"key": "import", "label": "导入拷贝", "status": "done", "done": 11, "total": 11, "detail": "3.65 GB"},
        {"key": "transcribe", "label": "转写分离", "status": "running", "done": 1, "total": 11, "detail": "1/11"},
        {"key": "features", "label": "声纹归属", "status": "pending", "done": 0, "total": 11, "detail": null},
        {"key": "sessions", "label": "会话切分", "status": "pending", "done": 0, "total": 1, "detail": null},
        {"key": "enrich", "label": "先验整理", "status": "pending", "done": 0, "total": 1, "detail": null}
      ],
      "batch": {
        "run_id": "run_abc123",
        "source_label": "DJI Mic 3 (NO NAME)",
        "started_at": "2026-11-25T11:30:20+00:00",
        "detected_files": 11,
        "imported_files": 11,
        "duplicate_files": 8,
        "bytes_done": 3646672856,
        "bytes_total": 3646672856,
        "failed_in_batch": 0,
        "recovered_files": 0,
        "recovering_done": 0,
        "recovering_total": 0
      },
      "auto_ingest": {
        "enabled": true,
        "running": true,
        "phase": "importing_and_processing",
        "last_scan_at": "2026-11-25T11:30:19+00:00"
      },
      "last_run": null,
      "web_base_url": "http://127.0.0.1:8765/app/",
      "updated_at": "2026-11-25T11:36:12+00:00"
    }
    """
    let snapshot = try JSONDecoder().decode(TrayStatusSnapshot.self, from: Data(json.utf8))
    #expect(snapshot.state == .processing)
    #expect(snapshot.device.safeToEject == true)
    #expect(snapshot.currentItem?.label == "DJI_01_20261125_143022.WAV")
    #expect(snapshot.stages.count == 5)
    #expect(snapshot.batch?.bytesTotal == 3_646_672_856)
}

@Test func sseLineParserHandlesEventsAndComments() {
    var parser = SSELineParser()
    #expect(parser.feed(line: ": keepalive") == nil)
    #expect(parser.feed(line: "") == nil)
    #expect(parser.feed(line: "event: tray.status") == nil)
    #expect(parser.feed(line: "data: {\"state\":\"idle\"}") == nil)
    let event = parser.feed(line: "")
    #expect(event == SSEEvent(name: "tray.status", data: "{\"state\":\"idle\"}"))
}
