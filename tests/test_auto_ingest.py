# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Tests for mounted-volume discovery alongside inbox + zero-touch AutoDeviceIngestWatcher."""
from __future__ import annotations

import wave
from pathlib import Path

from fastapi.testclient import TestClient

from personal_context_node.auto_ingest import AutoDeviceIngestWatcher
from personal_context_node.config import AppConfig, DeviceDiscoveryConfig
from personal_context_node.device_discovery import discover_import_sources
from personal_context_node.storage.sqlite import connect, initialize
from personal_context_node.web.app import create_app


def _wav(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16_000)
        wav.writeframes(b"\0\1" * 16)


class _StubWorker:
    def __init__(self, *, on_import=None, imported_files: int = 2) -> None:
        self.running = False
        self.started_dirs: list[str] = []
        self._on_import = on_import
        self._imported_files = imported_files

    def is_running(self) -> bool:
        return self.running

    def start_import(self, source_dir: str) -> bool:
        self.started_dirs.append(source_dir)
        if self._on_import is not None:
            self._on_import(source_dir)
        return True

    def import_state(self) -> dict[str, object]:
        return {"active": False, "imported_files": self._imported_files}


def test_discover_import_sources_finds_usb_volume_even_when_inbox_root_path_configured(tmp_path: Path) -> None:
    volumes = tmp_path / "Volumes"
    usb = volumes / "NO NAME"
    inbox = tmp_path / "inbox"
    _wav(usb / "TX01_MIC001_20261120_100000_orig.wav")
    _wav(inbox / "TX01_MIC002_20261117_090000_orig.wav")

    cfg = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        dji_mic_3=DeviceDiscoveryConfig(
            volume_root=volumes,
            root_path=inbox,
            volume_name_patterns=("NO NAME", "DJI*"),
        ),
    )

    sources = discover_import_sources(config=cfg)
    by_kind = {s["kind"]: s for s in sources}
    assert "device" in by_kind
    assert "known" in by_kind
    assert by_kind["device"]["root_path"] == str(usb)
    assert by_kind["device"]["audio_count"] == 1
    assert by_kind["device"]["access_status"] == "ok"
    assert by_kind["known"]["root_path"] == str(inbox)
    assert by_kind["known"]["audio_count"] == 1


def test_auto_ingest_completes_silently_when_no_new_unknown_voices(tmp_path: Path) -> None:
    cfg = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        dji_mic_3=DeviceDiscoveryConfig(enabled=True, auto_ingest=True, auto_notify=True),
    )
    conn = connect(cfg.database_path)
    initialize(conn)
    conn.close()

    worker = _StubWorker(imported_files=3)
    notifications: list[dict[str, str]] = []
    watcher = AutoDeviceIngestWatcher(
        config=cfg,
        worker=worker,
        discover_fn=lambda **_: [
            {
                "kind": "device",
                "device_id": "/Volumes/NO NAME",
                "label": "DJI Mic 3 (NO NAME)",
                "root_path": "/Volumes/NO NAME",
                "audio_count": 3,
                "access_status": "ok",
            }
        ],
        notifier=lambda **kw: (notifications.append(kw), True)[1],
        post_drain_fn=lambda _c: {"priors_synced": 5, "inventory_rebuilt": True},
    )

    res = watcher.poll_once()
    assert res is not None
    assert worker.started_dirs == ["/Volumes/NO NAME"]
    assert res["status"] == "auto_completed"
    assert res["needs_human_attention"] is False
    assert res["imported_files"] == 3
    assert res["priors_synced"] == 5
    assert len(notifications) == 1
    assert "全自动处理完成" in notifications[0]["title"]


def test_auto_ingest_escalates_only_when_new_unknown_voice_detected(tmp_path: Path) -> None:
    cfg = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        dji_mic_3=DeviceDiscoveryConfig(enabled=True, auto_ingest=True, auto_notify=True),
    )
    conn = connect(cfg.database_path)
    initialize(conn)
    conn.close()

    def _simulate_new_unknown_voice(_source_dir: str) -> None:
        c = connect(cfg.database_path)
        now = "2026-11-20T18:50:00+08:00"
        c.execute(
            """
            insert into anonymous_voice_entities (entity_id, display_number, state, current_revision_id, created_at, updated_at)
            values ('ent_new_1', 99, 'unresolved', 'rev_99', ?, ?)
            """,
            (now, now),
        )
        c.commit()
        c.close()

    worker = _StubWorker(on_import=_simulate_new_unknown_voice, imported_files=1)
    notifications: list[dict[str, str]] = []
    watcher = AutoDeviceIngestWatcher(
        config=cfg,
        worker=worker,
        discover_fn=lambda **_: [
            {
                "kind": "device",
                "device_id": "/Volumes/NO NAME",
                "label": "DJI Mic 3 (NO NAME)",
                "root_path": "/Volumes/NO NAME",
                "audio_count": 1,
                "access_status": "ok",
            }
        ],
        notifier=lambda **kw: (notifications.append(kw), True)[1],
        post_drain_fn=lambda _c: {"priors_synced": 0, "inventory_rebuilt": True},
    )

    res = watcher.poll_once()
    assert res is not None
    assert res["status"] == "needs_speaker_review"
    assert res["needs_human_attention"] is True
    assert res["new_unknown_voices"] == 1
    assert len(notifications) == 1
    assert "发现新声音" in notifications[0]["title"]


def test_auto_ingest_reports_blocked_volume_once_without_spam(tmp_path: Path) -> None:
    cfg = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        dji_mic_3=DeviceDiscoveryConfig(enabled=True, auto_ingest=True, auto_notify=True),
    )
    worker = _StubWorker()
    notifications: list[dict[str, str]] = []
    watcher = AutoDeviceIngestWatcher(
        config=cfg,
        worker=worker,
        discover_fn=lambda **_: [
            {
                "kind": "device",
                "device_id": "/Volumes/NO NAME",
                "label": "DJI Mic 3 (NO NAME)",
                "root_path": "/Volumes/NO NAME",
                "audio_count": 0,
                "access_status": "permission_required",
                "access_hint": "需要授权",
            }
        ],
        notifier=lambda **kw: (notifications.append(kw), True)[1],
    )

    assert watcher.poll_once() is None
    assert watcher.poll_once() is None
    assert worker.started_dirs == []
    assert len(notifications) == 1
    assert len(watcher.status()["blocked_sources"]) == 1


def test_auto_ingest_http_endpoints(tmp_path: Path) -> None:
    cfg = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        dji_mic_3=DeviceDiscoveryConfig(enabled=True, auto_ingest=False, volume_root=tmp_path / "empty_vols"),
    )
    app = create_app(config=cfg)
    client = TestClient(app)
    r = client.get("/api/devices/auto-ingest")
    assert r.status_code == 200
    assert r.json()["enabled"] is False

    r2 = client.post("/api/devices/auto-ingest", json={"enabled": True})
    assert r2.status_code == 200
    assert r2.json()["enabled"] is True
    app.state.auto_ingest.stop()


def test_import_audio_files_reads_nested_dji_subfolders_and_skips_hidden_dirs(tmp_path: Path) -> None:
    from personal_context_node.ingest import import_audio_files

    usb = tmp_path / "NO NAME"
    _wav(usb / "TX_MIC001_20261120_140023" / "TX01_MIC001_20261120_140023_orig.wav")
    _wav(usb / ".Spotlight-V100" / "ignored.wav")
    _wav(usb / ".Trashes" / "deleted.wav")
    cfg = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
    )

    res = import_audio_files(config=cfg, source_dir=usb)
    assert res.scanned_files == 1
    assert res.imported_files == 1


def test_auto_ingest_self_heals_failed_whole_file_asr_with_windowed_fallback(tmp_path: Path) -> None:
    cfg = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        dji_mic_3=DeviceDiscoveryConfig(enabled=True, auto_ingest=True, auto_notify=False),
    )
    conn = connect(cfg.database_path)
    initialize(conn)
    conn.close()

    def _simulate_failed_asr(_source_dir: str) -> None:
        c = connect(cfg.database_path)
        now = "2026-11-21T09:00:00+08:00"
        c.execute(
            """
            insert into audio_files (audio_file_id, source_device, source_path, local_raw_path, sha256, duration_ms, recorded_at, imported_at, status)
            values ('aud_fail_1', 'DJI Mic 3', '/Volumes/NO NAME/a.wav', '/tmp/a.wav', 'sha1', 1800000, ?, ?, 'imported')
            """,
            (now, now),
        )
        c.execute(
            """
            insert into tasks (task_id, task_type, target_type, target_id, status, retry_count, max_retries, created_at, updated_at)
            values ('t_fail_1', 'transcribe_diarize', 'audio_file', 'aud_fail_1', 'failed_retryable', 3, 3, ?, ?)
            """,
            (now, now),
        )
        c.commit()
        c.close()

    recovered: list[str] = []
    worker = _StubWorker(on_import=_simulate_failed_asr, imported_files=1)
    watcher = AutoDeviceIngestWatcher(
        config=cfg,
        worker=worker,
        discover_fn=lambda **_: [
            {
                "kind": "device",
                "device_id": "/Volumes/NO NAME",
                "label": "DJI Mic 3 (NO NAME)",
                "root_path": "/Volumes/NO NAME",
                "audio_count": 1,
                "access_status": "ok",
            }
        ],
        post_drain_fn=lambda _c: {"priors_synced": 0, "inventory_rebuilt": True},
        recover_audio_fn=lambda _c, af_id: (recovered.append(af_id), {"status": "recovered", "segments_created": 42})[1],
    )

    res = watcher.poll_once()
    assert res is not None
    assert recovered == ["aud_fail_1"]
    assert res["windowed_recovered_files"] == 1
