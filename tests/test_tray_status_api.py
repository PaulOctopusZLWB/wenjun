# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Tests for batch-scoped /api/tray/status, /api/tray/events, and notification dedup."""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from personal_context_node.auto_ingest import AutoDeviceIngestWatcher
from personal_context_node.config import AppConfig, DeviceDiscoveryConfig
from personal_context_node.storage.sqlite import connect, initialize
from personal_context_node.tray_status import build_tray_status
from personal_context_node.web.app import create_app


class _FakeWorker:
    def __init__(
        self,
        *,
        running: bool = False,
        import_state: dict[str, object] | None = None,
        import_meta: dict[str, object] | None = None,
    ) -> None:
        self._running = running
        self._import_state = import_state
        self._import_meta = import_meta

    def is_running(self) -> bool:
        return self._running

    def import_state(self) -> dict[str, object] | None:
        return dict(self._import_state) if self._import_state is not None else None

    def import_meta(self) -> dict[str, object] | None:
        return dict(self._import_meta) if self._import_meta is not None else None


class _FakeAutoIngest:
    def __init__(
        self,
        *,
        status: dict[str, object] | None = None,
        last_sources: list[dict[str, object]] | None = None,
        active_batch: dict[str, object] | None = None,
    ) -> None:
        self._status = status or {
            "enabled": True,
            "running": True,
            "phase": "idle",
            "active_source": None,
            "last_scan_at": "2026-11-25T11:30:00+00:00",
            "blocked_sources": [],
            "last_run": None,
        }
        self._last_sources = last_sources or []
        self._active_batch = active_batch

    def status(self) -> dict[str, object]:
        return dict(self._status)

    def last_sources(self) -> list[dict[str, object]]:
        return [dict(s) for s in self._last_sources]

    def active_batch(self) -> dict[str, object] | None:
        return dict(self._active_batch) if self._active_batch is not None else None


def _seed_audio_and_task(
    conn,
    *,
    audio_id: str,
    filename: str,
    duration_ms: int,
    imported_at: str,
    recorded_at: str,
    task_id: str,
    task_type: str,
    task_status: str,
    retry_count: int = 0,
    max_retries: int = 3,
    started_at: str | None = None,
) -> None:
    conn.execute(
        """
        insert into audio_files (
          audio_file_id, source_device, source_path, source_size_bytes, source_mtime_ns,
          local_raw_path, sha256, duration_ms, recorded_at, imported_at, status
        ) values (?, 'DJI Mic 3', ?, 1024, 1, ?, ?, ?, ?, ?, 'imported')
        """,
        (audio_id, f"/Volumes/NO NAME/{filename}", f"/raw/{filename}", f"sha:{audio_id}", duration_ms, recorded_at, imported_at),
    )
    conn.execute(
        """
        insert into tasks (
          task_id, task_type, target_type, target_id, status, retry_count, max_retries,
          started_at, available_at, created_at, updated_at
        ) values (?, ?, 'audio_file', ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            task_id,
            task_type,
            audio_id,
            task_status,
            retry_count,
            max_retries,
            started_at,
            imported_at,
            imported_at,
            imported_at,
        ),
    )


def test_tray_status_scopes_progress_to_current_batch_ignoring_historical_tasks(tmp_path: Path) -> None:
    usb = tmp_path / "Volumes" / "NO NAME"
    usb.mkdir(parents=True)
    cfg = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        pipeline_auto_extract_features=True,
        dji_mic_3=DeviceDiscoveryConfig(enabled=True, volume_root=tmp_path / "Volumes"),
    )
    conn = connect(cfg.database_path)
    try:
        initialize(conn)
        # Seed 20 historical succeeded tasks + 5 historical failed_terminal tasks.
        for idx in range(20):
            _seed_audio_and_task(
                conn,
                audio_id=f"aud_old_ok_{idx}",
                filename=f"OLD_{idx}.WAV",
                duration_ms=600_000,
                imported_at="2026-11-01T10:00:00+00:00",
                recorded_at="2026-11-01T10:00:00+00:00",
                task_id=f"t_old_ok_{idx}",
                task_type="transcribe_diarize",
                task_status="succeeded",
            )
        for idx in range(5):
            _seed_audio_and_task(
                conn,
                audio_id=f"aud_old_fail_{idx}",
                filename=f"OLD_FAIL_{idx}.WAV",
                duration_ms=600_000,
                imported_at="2026-11-01T11:00:00+00:00",
                recorded_at="2026-11-01T11:00:00+00:00",
                task_id=f"t_old_fail_{idx}",
                task_type="transcribe_diarize",
                task_status="failed_terminal",
            )
        # Seed 2 brand-new files in the current batch: 0 done, 1 running, 1 pending.
        _seed_audio_and_task(
            conn,
            audio_id="aud_new_1",
            filename="DJI_01_20261125_143022.WAV",
            duration_ms=2_292_000,
            imported_at="2026-11-25T11:30:25+00:00",
            recorded_at="2026-11-25T06:30:22+00:00",
            task_id="t_new_1",
            task_type="transcribe_diarize",
            task_status="running",
            started_at="2026-11-25T11:31:00+00:00",
        )
        _seed_audio_and_task(
            conn,
            audio_id="aud_new_2",
            filename="DJI_02_20261125_151000.WAV",
            duration_ms=1_200_000,
            imported_at="2026-11-25T11:30:26+00:00",
            recorded_at="2026-11-25T07:10:00+00:00",
            task_id="t_new_2",
            task_type="transcribe_diarize",
            task_status="pending",
        )
        conn.commit()
    finally:
        conn.close()

    before_ids = frozenset([*(f"aud_old_ok_{i}" for i in range(20)), *(f"aud_old_fail_{i}" for i in range(5))])
    worker = _FakeWorker(
        running=True,
        import_state={
            "active": False,
            "phase": "complete",
            "done": 2,
            "total": 2,
            "imported_files": 2,
            "duplicate_files": 4,
            "bytes_done": 1_500_000_000,
            "bytes_total": 1_500_000_000,
            "current": "",
            "eta_seconds": None,
        },
    )
    auto_ingest = _FakeAutoIngest(
        status={
            "enabled": True,
            "running": True,
            "phase": "importing_and_processing",
            "active_source": str(usb),
            "last_scan_at": "2026-11-25T11:30:20+00:00",
            "blocked_sources": [],
            "last_run": None,
        },
        last_sources=[
            {
                "kind": "device",
                "label": "DJI Mic 3 (NO NAME)",
                "root_path": str(usb),
                "audio_count": 2,
                "access_status": "ok",
            }
        ],
        active_batch={
            "run_id": "run_test123",
            "source_label": "DJI Mic 3 (NO NAME)",
            "source_root": str(usb),
            "started_at": "2026-11-25T11:30:21+00:00",
            "detected_files": 2,
            "before_audio_ids": before_ids,
            "audio_ids": None,
            "recovering_done": 0,
            "recovering_total": 0,
            "recovering_current_audio_id": None,
            "recovered_files": 0,
        },
    )

    snap = build_tray_status(config=cfg, worker=worker, auto_ingest=auto_ingest)

    assert snap["state"] == "processing"
    # Progress is 0.10 (import done) + 0.0 (0/2 transcribe done), NOT 25/27 = 93%!
    assert snap["progress"] == 0.1
    assert snap["batch"]["failed_in_batch"] == 0
    stages = {s["key"]: s for s in snap["stages"]}
    assert stages["import"]["status"] == "done"
    assert stages["transcribe"]["done"] == 0
    assert stages["transcribe"]["total"] == 2
    assert stages["features"]["total"] == 2
    # Current item is resolved to human-readable filename + duration, not aud_new_1.
    assert snap["current_item"]["label"] == "DJI_01_20261125_143022.WAV"
    assert snap["current_item"]["duration_ms"] == 2_292_000
    assert snap["current_item"]["detail"] == "38分12秒"
    # Copy finished and volume is still mounted -> safe to eject!
    assert snap["device"]["connected"] is True
    assert snap["device"]["safe_to_eject"] is True


def test_tray_status_not_safe_to_eject_while_importing_or_permission_blocked(tmp_path: Path) -> None:
    usb = tmp_path / "Volumes" / "NO NAME"
    usb.mkdir(parents=True)
    cfg = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        dji_mic_3=DeviceDiscoveryConfig(enabled=True, volume_root=tmp_path / "Volumes"),
    )

    # 1) Importing -> safe_to_eject MUST be False
    importing_worker = _FakeWorker(
        running=True,
        import_state={
            "active": True,
            "phase": "importing",
            "done": 1,
            "total": 4,
            "imported_files": 1,
            "duplicate_files": 0,
            "bytes_done": 500_000_000,
            "bytes_total": 2_000_000_000,
            "current": "DJI_02.WAV",
            "eta_seconds": 18,
        },
    )
    ai = _FakeAutoIngest(
        status={
            "enabled": True,
            "running": True,
            "phase": "importing_and_processing",
            "active_source": str(usb),
            "last_scan_at": None,
            "blocked_sources": [],
            "last_run": None,
        },
        last_sources=[{"kind": "device", "label": "DJI Mic 3 (NO NAME)", "root_path": str(usb), "audio_count": 4, "access_status": "ok"}],
    )
    snap = build_tray_status(config=cfg, worker=importing_worker, auto_ingest=ai)
    assert snap["state"] == "importing"
    assert snap["device"]["safe_to_eject"] is False
    assert snap["current_item"]["label"] == "DJI_02.WAV"
    assert snap["progress"] == 0.025  # 0.10 * (500MB / 2000MB)

    # 2) Permission blocked -> state is permission_blocked & safe_to_eject False
    blocked_ai = _FakeAutoIngest(
        status={
            "enabled": True,
            "running": True,
            "phase": "idle",
            "active_source": None,
            "last_scan_at": None,
            "blocked_sources": [
                {
                    "kind": "device",
                    "label": "DJI Mic 3 (NO NAME)",
                    "root_path": str(usb),
                    "audio_count": 0,
                    "access_status": "permission_required",
                    "access_hint": "请放行权限",
                }
            ],
            "last_run": None,
        },
    )
    blocked_snap = build_tray_status(config=cfg, worker=_FakeWorker(running=False), auto_ingest=blocked_ai)
    assert blocked_snap["state"] == "permission_blocked"
    assert blocked_snap["device"]["connected"] is True
    assert blocked_snap["device"]["safe_to_eject"] is False
    assert blocked_snap["device"]["access_hint"] == "请放行权限"


def test_tray_status_recovering_enriching_and_completion_states(tmp_path: Path) -> None:
    cfg = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        dji_mic_3=DeviceDiscoveryConfig(enabled=True, volume_root=tmp_path / "empty_vols"),
    )
    conn = connect(cfg.database_path)
    try:
        initialize(conn)
        _seed_audio_and_task(
            conn,
            audio_id="aud_long_1",
            filename="LONG_MEETING.WAV",
            duration_ms=4_200_000,
            imported_at="2026-11-25T11:30:00+00:00",
            recorded_at="2026-11-25T10:00:00+00:00",
            task_id="t_long_1",
            task_type="transcribe_diarize",
            task_status="failed_terminal",
        )
        conn.commit()
    finally:
        conn.close()

    rec_ai = _FakeAutoIngest(
        status={"enabled": True, "running": True, "phase": "recovering_windowed_asr", "active_source": None, "last_scan_at": None, "blocked_sources": [], "last_run": None},
        active_batch={
            "run_id": "run_rec",
            "source_label": "DJI Mic 3",
            "source_root": "/Volumes/NO NAME",
            "started_at": "2026-11-25T11:30:00+00:00",
            "detected_files": 1,
            "audio_ids": frozenset({"aud_long_1"}),
            "recovering_done": 0,
            "recovering_total": 2,
            "recovering_current_audio_id": "aud_long_1",
            "recovered_files": 0,
        },
    )
    rec_snap = build_tray_status(config=cfg, worker=_FakeWorker(running=False), auto_ingest=rec_ai)
    assert rec_snap["state"] == "recovering"
    assert rec_snap["current_item"]["label"] == "LONG_MEETING.WAV"
    assert "分段兜底 1/2" in rec_snap["current_item"]["detail"]

    enr_ai = _FakeAutoIngest(
        status={"enabled": True, "running": True, "phase": "enriching", "active_source": None, "last_scan_at": None, "blocked_sources": [], "last_run": None},
    )
    enr_snap = build_tray_status(config=cfg, worker=_FakeWorker(running=False), auto_ingest=enr_ai)
    assert enr_snap["state"] == "enriching"
    assert enr_snap["progress"] == 0.92

    attn_ai = _FakeAutoIngest(
        status={
            "enabled": True,
            "running": True,
            "phase": "idle",
            "active_source": None,
            "last_scan_at": None,
            "blocked_sources": [],
            "last_run": {
                "run_id": "run_done",
                "status": "needs_speaker_review",
                "imported_files": 3,
                "new_sessions": 2,
                "new_unknown_voices": 2,
                "new_unattributed_segments": 15,
                "priors_synced": 4,
                "needs_human_attention": True,
                "review_url": "http://127.0.0.1:8765/app/#tab=batch",
                "finished_at": "2026-11-25T11:45:00+00:00",
            },
        }
    )
    attn_snap = build_tray_status(config=cfg, worker=_FakeWorker(running=False), auto_ingest=attn_ai)
    assert attn_snap["state"] == "needs_attention"
    assert "2 组新声音" in attn_snap["headline"]
    assert attn_snap["progress"] == 1.0


def test_tray_http_and_sse_endpoints_plus_notification_suppression(tmp_path: Path) -> None:
    cfg = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        dji_mic_3=DeviceDiscoveryConfig(enabled=True, auto_ingest=False, auto_notify=True, volume_root=tmp_path / "empty_vols"),
    )
    app = create_app(config=cfg)
    client = TestClient(app)

    r = client.get("/api/tray/status")
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "idle"
    assert len(body["stages"]) == 5

    sse = client.get("/api/tray/events?once=true")
    assert sse.status_code == 200
    assert "event: tray.status" in sse.text
    data_line = next(line for line in sse.text.splitlines() if line.startswith("data: "))
    parsed = json.loads(data_line[len("data: "):])
    assert parsed["state"] == "idle"
    # Subscriber tracker cleanly decrements after SSE closes.
    assert app.state.tray_subscribers.count() == 0

    # Verify AutoDeviceIngestWatcher suppresses osascript when a native tray client is attached.
    notifications: list[dict[str, str]] = []
    watcher = AutoDeviceIngestWatcher(
        config=cfg,
        worker=_FakeWorker(running=False),
        discover_fn=lambda **_: [
            {
                "kind": "device",
                "device_id": "/Volumes/NO NAME",
                "label": "DJI Mic 3 (NO NAME)",
                "root_path": "/Volumes/NO NAME",
                "audio_count": 0,
                "access_status": "permission_required",
            }
        ],
        notifier=lambda **kw: (notifications.append(kw), True)[1],
        suppress_osascript_fn=lambda: True,
    )
    watcher._enabled = True
    watcher.poll_once()
    assert notifications == []


def test_tray_status_feature_progress_respects_disabled_emotion(tmp_path: Path) -> None:
    cfg = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        enable_emotion_extraction=False,
        dji_mic_3=DeviceDiscoveryConfig(enabled=True, volume_root=tmp_path / "empty_vols"),
    )
    conn = connect(cfg.database_path)
    try:
        initialize(conn)
        _seed_audio_and_task(
            conn,
            audio_id="aud_feat_1",
            filename="TX01_MIC042.wav",
            duration_ms=600_000,
            imported_at="2026-11-25T11:30:00+00:00",
            recorded_at="2026-11-25T10:00:00+00:00",
            task_id="t_feat_1",
            task_type="extract_features",
            task_status="running",
            started_at="2026-11-25T12:00:00+00:00",
        )
        for i in range(4):
            conn.execute(
                """
                insert into transcript_segments (
                  segment_id, audio_file_id, chunk_id, start_ms, end_ms,
                  text, language, speaker, evidence_id, is_active
                ) values (?, 'aud_feat_1', 'chk_1', ?, ?, '你好', 'zh', 'spk_0', ?, 1)
                """,
                (f"seg_{i}", i * 1000, (i + 1) * 1000, f"ev_{i}"),
            )
        for i in range(2):
            conn.execute(
                """
                insert into segment_embeddings (segment_id, model, dim, vector, created_at)
                values (?, 'cam++', 4, ?, '2026-11-25T12:00:05+00:00')
                """,
                (f"seg_{i}", b"\x00" * 16),
            )
        conn.commit()
    finally:
        conn.close()

    snap = build_tray_status(config=cfg, worker=_FakeWorker(running=True), auto_ingest=_FakeAutoIngest())
    assert snap["current_item"]["detail"] == "声纹段落 2/4 (50%)"
    features_stage = next(s for s in snap["stages"] if s["key"] == "features")
    assert features_stage["detail"] == "2/4 段"


def test_tray_quick_identify_queue_guard_and_commit_flow(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone
    import numpy as np
    from personal_context_node.speaker_embeddings import clear_projection_cache, put_embeddings_bulk

    clear_projection_cache()
    cfg = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        dji_mic_3=DeviceDiscoveryConfig(enabled=True, volume_root=tmp_path / "empty_vols"),
    )
    tz_cn = timezone(timedelta(hours=8))
    today = datetime.now(tz_cn).strftime("%Y-%m-%d")
    yesterday = (datetime.now(tz_cn) - timedelta(days=1)).strftime("%Y-%m-%d")

    def _axis(idx: int, noise: float = 0.02) -> list[float]:
        v = np.zeros(192, dtype=np.float64)
        v[idx] = 1.0
        v[(idx + 1) % 192] = noise
        return v.tolist()

    conn = connect(cfg.database_path)
    try:
        initialize(conn)
        # Seed 6 enrolled people in historical session (enough for Cohort Z-Score).
        conn.execute(
            "insert into audio_files (audio_file_id, source_device, source_path, source_size_bytes, source_mtime_ns, local_raw_path, sha256, duration_ms, recorded_at, imported_at, status) "
            "values ('aud_h', 'DJI Mic 3', '/s/h.wav', 1, 1, '/r/h.wav', 'sha_h', 60000, ?, ?, 'imported')",
            (f"{yesterday}T09:00:00+08:00", f"{yesterday}T09:10:00+08:00"),
        )
        conn.execute(
            "insert into sessions (session_id, date_key, name, started_at, ended_at, source, segment_count, active_speech_ms, first_segment_id, created_at, updated_at) "
            "values ('ses_h', ?, '历史会', ?, ?, 'derived_from_segments', 24, 60000, 'h_0_0', ?, ?)",
            (yesterday, f"{yesterday}T09:00:00+08:00", f"{yesterday}T09:10:00+08:00", f"{yesterday}T09:10:00+08:00", f"{yesterday}T09:10:00+08:00"),
        )
        for p in range(6):
            conn.execute(
                "insert into persons (person_id, display_name, person_type, is_self, created_at, updated_at) values (?, ?, 'contact', 0, ?, ?)",
                (f"per_{p}", f"同事{p}", f"{yesterday}T09:00:00+08:00", f"{yesterday}T09:00:00+08:00"),
            )
            for k in range(4):
                sid = f"h_{p}_{k}"
                conn.execute(
                    "insert into transcript_segments (segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms, absolute_start_at, absolute_end_at, text, language, speaker, speaker_cluster_id, evidence_id, is_active) "
                    "values (?, 'aud_h', ?, 'ses_h', ?, ?, ?, ?, ?, 'zh', ?, ?, ?, 1)",
                    (sid, f"chk_{sid}", k * 3000, (k + 1) * 3000, f"{yesterday}T09:00:{k:02d}+08:00", f"{yesterday}T09:00:{k+2:02d}+08:00", "这是一段清晰的历史发言样本", f"spk_{p}", f"spk_{p}", f"ev_{sid}"),
                )
                conn.execute(
                    "insert into segment_person_overrides (segment_id, person_id, person_label, source, updated_at) values (?, ?, ?, 'manual', ?)",
                    (sid, f"per_{p}", f"同事{p}", f"{yesterday}T09:15:00+08:00"),
                )

        # Seed today's unfinalized session with an unidentified 10-segment voice matching per_0 (同事0).
        conn.execute(
            "insert into audio_files (audio_file_id, source_device, source_path, source_size_bytes, source_mtime_ns, local_raw_path, sha256, duration_ms, recorded_at, imported_at, status) "
            "values ('aud_t', 'DJI Mic 3', '/s/t.wav', 1, 1, '/r/t.wav', 'sha_t', 60000, ?, ?, 'imported')",
            (f"{today}T10:00:00+08:00", f"{today}T10:10:00+08:00"),
        )
        conn.execute(
            "insert into sessions (session_id, date_key, name, started_at, ended_at, source, segment_count, active_speech_ms, first_segment_id, created_at, updated_at) "
            "values ('ses_t', ?, '周四评审会', ?, ?, 'derived_from_segments', 10, 30000, 't_00', ?, ?)",
            (today, f"{today}T10:00:00+08:00", f"{today}T10:10:00+08:00", f"{today}T10:10:00+08:00", f"{today}T10:10:00+08:00"),
        )
        for i in range(10):
            sid = f"t_{i:02d}"
            conn.execute(
                "insert into transcript_segments (segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms, absolute_start_at, absolute_end_at, text, language, speaker, speaker_cluster_id, evidence_id, is_active) "
                "values (?, 'aud_t', ?, 'ses_t', ?, ?, ?, ?, ?, 'zh', 'spk_01', 'vp_test_001', ?, 1)",
                (sid, f"chk_{sid}", i * 3000, i * 3000 + 2800, f"{today}T10:01:{i:02d}+08:00", f"{today}T10:01:{i+2:02d}+08:00", f"我们今天讨论一下第{i}个模块的设计方案", f"ev_{sid}"),
            )
        conn.commit()
    finally:
        conn.close()

    put_embeddings_bulk(
        config=cfg,
        items=[(f"h_{p}_{k}", _axis(p * 15, 0.01 + 0.005 * k)) for p in range(6) for k in range(4)]
        + [(f"t_{i:02d}", _axis(0, 0.015 + 0.002 * i)) for i in range(10)],
    )

    app = create_app(config=cfg)
    client = TestClient(app)

    # 1. Tray status exposes live quick_pending_count >= 1
    st = client.get("/api/tray/status").json()
    assert st["quick_pending_count"] == 1

    # 2. Quick queue returns 1 clean card with Top-3 candidates (per_0 top-1) & 3 clips & split URL
    q = client.get("/api/tray/quick-queue").json()
    assert q["total_pending"] == 1
    assert len(q["items"]) == 1
    card = q["items"][0]
    assert card["session_id"] == "ses_t"
    assert len(card["clips"]) == 3
    assert card["candidates"][0]["person_id"] == "per_0"
    assert card["candidates"][0]["confidence"] == "high"
    assert "#tab=speakers&session=ses_t" in card["web_split_url"]

    # 3. Quick people endpoint lists the 6 contacts
    ppl = client.get("/api/tray/people").json()
    assert len(ppl["people"]) == 6

    # 4. Suggest-for-segments API flags mislabeling to per_3 (同事3)
    sugg = client.post(
        "/api/speakers/suggest-for-segments",
        json={"segment_ids": card["segment_ids"], "target_person_id": "per_3", "session_id": "ses_t"},
    ).json()
    assert sugg["warning"]["type"] == "stronger_other_candidate"
    assert sugg["warning"]["recommended_person_id"] == "per_0"

    # 5. Submitting wrong person without force returns soft warning & does NOT write DB
    warn_resp = client.post(
        "/api/tray/quick-label",
        json={
            "action": "assign",
            "meeting_id": card["meeting_id"],
            "session_id": "ses_t",
            "segment_ids": card["segment_ids"],
            "person_id": "per_3",
            "force": False,
        },
    ).json()
    assert warn_resp["status"] == "warning"
    assert warn_resp["warning"]["recommended_person_id"] == "per_0"
    assert client.get("/api/tray/status").json()["quick_pending_count"] == 1

    # 6. Submitting duplicate new person without force also warns
    dup_resp = client.post(
        "/api/tray/quick-label",
        json={
            "action": "create_person",
            "meeting_id": card["meeting_id"],
            "session_id": "ses_t",
            "segment_ids": card["segment_ids"],
            "display_name": "重复新人",
            "force": False,
        },
    ).json()
    assert dup_resp["status"] == "warning"
    assert dup_resp["warning"]["type"] == "looks_like_existing_person"

    # 7. Accepting recommended person commits cleanly & drops quick_pending_count to 0
    ok_resp = client.post(
        "/api/tray/quick-label",
        json={
            "action": "assign",
            "meeting_id": card["meeting_id"],
            "session_id": "ses_t",
            "segment_ids": card["segment_ids"],
            "person_id": "per_0",
            "force": False,
        },
    ).json()
    assert ok_resp["status"] == "ok"
    assert ok_resp["remaining_pending"] == 0
    assert client.get("/api/tray/status").json()["quick_pending_count"] == 0


def test_tray_events_preflight_returns_500_before_sending_200_stream_headers(tmp_path: Path, monkeypatch) -> None:
    import sqlite3
    from personal_context_node.web import routes_tray

    cfg = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        dji_mic_3=DeviceDiscoveryConfig(enabled=True, auto_ingest=False, volume_root=tmp_path / "empty_vols"),
    )
    app = create_app(config=cfg)
    client = TestClient(app, raise_server_exceptions=False)

    def _boom(**_kwargs):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(routes_tray, "build_tray_status", _boom)
    resp = client.get("/api/tray/events")
    assert resp.status_code == 500
    assert app.state.tray_subscribers.count() == 0

