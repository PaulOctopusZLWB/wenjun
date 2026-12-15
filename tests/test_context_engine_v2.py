# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Comprehensive tests for Context Engine v2 (M1–M3 backend upgrades)."""
from __future__ import annotations

import json
import math
import struct
import wave
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from personal_context_node.anonymous_voices import resolve_anonymous_voice, synchronize_anonymous_voices
from personal_context_node.asr_recovery import (
    audit_audio_coverage,
    classify_audio_signal,
    enqueue_missing_embeddings,
    transcribe_windowed_fallback,
)
from personal_context_node.config import AppConfig
from personal_context_node.context_engine import build_meeting_context_pack, context_coverage_overview
from personal_context_node.context_priors.dingtalk import match_priors_for_window, sync_dingtalk_calendar_priors
from personal_context_node.evidence_ledger import compact_evidence_revisions, read_evidence, snapshot_evidence
from personal_context_node.knowledge_results import _quote_grounded_in_source
from personal_context_node.meeting_workbench import (
    list_meetings,
    meeting_detail,
    split_meeting_at_segment,
    update_meeting_metadata,
)
from personal_context_node.session_finalize import finalize_session
from personal_context_node.speaker_embeddings import (
    auto_attribute_enrolled,
    clean_poisoned_voiceprints,
    enroll_person,
    ensure_person,
    label_segments_as_person,
)
from personal_context_node.storage.sqlite import CURRENT_SCHEMA_VERSION, connect, initialize
from personal_context_node.transcript_review import delete_session
from personal_context_node.transcription import prune_segment_audio_cache
from personal_context_node.web.app import create_app


def _write_wav(path: Path, *, duration_s: float = 1.0, rate: int = 16000, amplitude: int = 8000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(rate * duration_s)
    samples = [int(amplitude * math.sin(2 * math.pi * 440.0 * i / rate)) for i in range(n)]
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(struct.pack(f"<{n}h", *samples))
    return path


def _seed_basic_session(tmp_path: Path) -> tuple[AppConfig, str, list[str]]:
    cfg = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    wav_path = _write_wav(cfg.raw_audio_dir / "2026-11-20" / "sample.wav", duration_s=10.0)
    conn = connect(cfg.database_path)
    initialize(conn)
    now = "2026-11-20T10:00:00+08:00"
    conn.execute(
        """
        insert into audio_files (audio_file_id, source_device, source_path, source_size_bytes, source_mtime_ns,
          local_raw_path, sha256, duration_ms, recorded_at, imported_at, status)
        values ('aud_1', 'dji', ?, 320044, 1, ?, 'sha256:abc', 10000, ?, ?, 'imported')
        """,
        (str(wav_path), str(wav_path), now, now),
    )
    conn.execute(
        """
        insert into sessions (session_id, date_key, started_at, ended_at, source, segment_count, active_speech_ms,
          name, first_segment_id, exclude_from_memory, created_at, updated_at)
        values ('ses_1', '2026-11-20', '2026-11-20T10:00:00+08:00', '2026-11-20T10:00:10+08:00',
                'diarize', 4, 8000, '上午架构对齐', 'seg_1', 0, ?, ?)
        """,
        (now, now),
    )
    seg_ids = []
    texts = [
        ("2026-11-20T10:00:00+08:00", "2026-11-20T10:00:02+08:00", 0, 2000, "先对齐一下Atlas 2.5工作流边界。"),
        ("2026-11-20T10:00:02+08:00", "2026-11-20T10:00:04+08:00", 2000, 4000, "SyncCore作为唯一写生产出口不变。"),
        ("2026-11-20T10:00:05+08:00", "2026-11-20T10:00:07+08:00", 5000, 7000, "接下来换个主题聊下星河科技本体集成。"),
        ("2026-11-20T10:00:07+08:00", "2026-11-20T10:00:09+08:00", 7000, 9000, "我们下周二前完成PoC验收。"),
    ]
    for idx, (s_at, e_at, s_ms, e_ms, text) in enumerate(texts, start=1):
        sid = f"seg_{idx}"
        seg_ids.append(sid)
        conn.execute(
            """
            insert into transcript_segments (
              segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms, absolute_start_at, absolute_end_at,
              text, language, speaker, speaker_cluster_id, evidence_id, asr_backend, model_name, model_version,
              is_active, created_at
            ) values (?, 'aud_1', 'diarize_aud_1', 'ses_1', ?, ?, ?, ?, ?, 'zh', ?, ?, ?, 'diarize', 'paraformer', 'v2', 1, ?)
            """,
            (sid, s_ms, e_ms, s_at, e_at, text, f"spk_{idx % 2}", f"spk_{idx % 2}", f"ev_{idx}", now),
        )
    conn.commit()
    conn.close()
    return cfg, "ses_1", seg_ids


def test_schema_v2_indexes_and_compressed_evidence_roundtrip(tmp_path: Path) -> None:
    cfg, ses_id, _ = _seed_basic_session(tmp_path)
    conn = connect(cfg.database_path)
    try:
        ver = conn.execute("select max(version) from schema_migrations").fetchone()[0]
        assert ver == CURRENT_SCHEMA_VERSION
        indexes = {r[0] for r in conn.execute("select name from sqlite_master where type='index'").fetchall()}
        assert "idx_seg_overrides_person_source" in indexes
        assert "idx_segments_active" in indexes
        assert "idx_knowledge_jobs_session" in indexes
    finally:
        conn.close()

    snap = snapshot_evidence(config=cfg, session_id=ses_id)
    rev_id = snap["revisions"][0]["revision_id"]
    conn = connect(cfg.database_path)
    try:
        row = conn.execute("select payload_json, payload_zlib from evidence_revisions where revision_id=?", (rev_id,)).fetchone()
        assert row["payload_json"] == ""
        assert row["payload_zlib"] is not None and len(row["payload_zlib"]) > 0
        # Also test legacy uncompressed row compaction
        conn.execute(
            "insert into evidence_revisions (revision_id, session_id, schema_version, payload_json, created_at) values ('ev_orphan', ?, 'meeting_evidence.v1', '{\"hello\":\"world\"}', '2026-11-20T00:00:00Z')",
            (ses_id,),
        )
        conn.commit()
    finally:
        conn.close()

    loaded = read_evidence(config=cfg, revision_id=rev_id)
    assert loaded["session"]["session_id"] == ses_id
    assert len(loaded["segments"]) == 4

    compacted = compact_evidence_revisions(config=cfg, prune_unreferenced=True, vacuum=False)
    assert compacted["pruned"] == 1
    assert compacted["remaining"] == 1


def test_unknown_voice_cannot_poison_voiceprints_or_auto_attribute(tmp_path: Path) -> None:
    cfg, ses_id, seg_ids = _seed_basic_session(tmp_path)
    alice_id = ensure_person(config=cfg, display_name="Alice", person_type="contact")
    unknown_id = ensure_person(config=cfg, display_name="未知声音", person_type="unknown_voice")

    vec_a = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
    vec_u = np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32)
    conn = connect(cfg.database_path)
    for sid, vec in ((seg_ids[0], vec_a), (seg_ids[1], vec_u), (seg_ids[2], vec_u), (seg_ids[3], vec_a)):
        conn.execute(
            "insert into segment_embeddings (segment_id, dim, vector, model, created_at) values (?, 4, ?, 'cam++', '2026-11-20T10:00:00Z')",
            (sid, vec.tobytes()),
        )
    conn.commit()
    conn.close()

    label_segments_as_person(config=cfg, person_id=alice_id, segment_ids=[seg_ids[0]])
    label_segments_as_person(config=cfg, person_id=unknown_id, segment_ids=[seg_ids[1]])

    # Unknown voice must NOT be enrolled into person_voiceprints
    with pytest.raises(ValueError, match="unknown_voice"):
        enroll_person(config=cfg, person_id=unknown_id)

    res = auto_attribute_enrolled(config=cfg, session_id=ses_id, threshold=0.5)
    assert unknown_id not in res["per_person"]
    assert res["per_person"].get(alice_id, 0) == 1  # seg_4 matched Alice; seg_3 NOT poisoned by unknown_voice

    # Simulate legacy poisoned rows and verify clean_poisoned_voiceprints preserves manual labels
    conn = connect(cfg.database_path)
    conn.execute(
        "insert into person_voiceprints (person_id, dim, vector, n_segments, updated_at) values (?, 4, ?, 1, '2026-11-20T10:00:00Z')",
        (unknown_id, vec_u.tobytes()),
    )
    conn.execute(
        "insert into segment_person_overrides (segment_id, person_id, person_label, source, updated_at) values (?, ?, '未知声音', 'voiceprint', '2026-11-20T10:00:00Z')",
        (seg_ids[2], unknown_id),
    )
    conn.commit()
    conn.close()

    cleaned = clean_poisoned_voiceprints(config=cfg)
    assert cleaned["deleted_centroids"] == 1
    assert cleaned["deleted_voiceprint_overrides"] == 1

    # Manual label on seg_2 must still be preserved, and session_finalize marks it 'unknown' (NOT 'attributed')
    conn = connect(cfg.database_path)
    conn.execute(
        "insert or replace into session_participants values ('ses_1', ?, 'present', 'manual', '', '2026-11-20T10:00:00Z')",
        (alice_id,),
    )
    conn.commit()
    conn.close()
    fin = finalize_session(config=cfg, session_id=ses_id)
    exported = json.loads(Path(fin["export_json_path"]).read_text(encoding="utf-8"))
    seg2_exp = next(s for s in exported["segments"] if s["segment_id"] == seg_ids[1])
    assert seg2_exp["identity_status"] == "unknown"
    assert seg2_exp["person_id"] is None
    assert seg2_exp["exclude_from_person_memory"] is True


def test_delete_session_cascades_all_new_fk_tables(tmp_path: Path) -> None:
    cfg, ses_id, seg_ids = _seed_basic_session(tmp_path)
    alice_id = ensure_person(config=cfg, display_name="Alice", person_type="contact")
    conn = connect(cfg.database_path)
    conn.execute(
        "insert into session_participants values (?, ?, 'present', 'manual', '', '2026-11-20T10:00:00Z')",
        (ses_id, alice_id),
    )
    conn.execute(
        "insert into segment_identity_negative_feedback values (?, ?, ?, 'manual', '', '2026-11-20T10:00:00Z')",
        (seg_ids[0], alice_id, ses_id),
    )
    conn.commit()
    conn.close()
    out = delete_session(config=cfg, session_id=ses_id)
    assert out["deleted"] is True
    assert out["segments"] == 4


def test_windowed_asr_fallback_and_audio_coverage_and_cache_lru(tmp_path: Path) -> None:
    cfg = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    wav_speech = _write_wav(cfg.raw_audio_dir / "2026-11-20" / "speech.wav", duration_s=8.0, amplitude=9000)
    wav_silent = _write_wav(cfg.raw_audio_dir / "2026-11-20" / "silent.wav", duration_s=4.0, amplitude=0)
    assert classify_audio_signal(wav_speech)["signal_class"] == "speech_candidate"
    assert classify_audio_signal(wav_silent)["signal_class"] == "digital_silence"

    conn = connect(cfg.database_path)
    initialize(conn)
    now = "2026-11-20T10:00:00+08:00"
    for af_id, path, dur in (("aud_sp", wav_speech, 8000), ("aud_si", wav_silent, 4000)):
        conn.execute(
            """
            insert into audio_files (audio_file_id, source_device, source_path, source_size_bytes, source_mtime_ns,
              local_raw_path, sha256, duration_ms, recorded_at, imported_at, status)
            values (?, 'dji', ?, 1000, 1, ?, ?, ?, ?, ?, 'imported')
            """,
            (af_id, str(path), str(path), f"sha256:{af_id}", dur, now, now),
        )
    conn.commit()
    conn.close()

    audit = audit_audio_coverage(config=cfg)
    assert audit["counts"]["digital_silence"] == 1
    assert audit["counts"]["asr_failed"] == 1

    # Mock windowed ASR recovery
    def fake_win(w: Path) -> dict:
        return {
            "model_name": "paraformer-diarize",
            "model_version": "test-v1",
            "device": "cpu",
            "segments": [
                {"start_ms": 200, "end_ms": 1800, "text": "窗口测试内容", "speaker": "spk_0", "language": "zh"}
            ],
        }

    rec = transcribe_windowed_fallback(
        config=cfg, audio_file_id="aud_sp", window_ms=4000, overlap_ms=500, transcribe_window_fn=fake_win
    )
    assert rec["status"] == "recovered"
    assert rec["segments_created"] == 2

    missing = enqueue_missing_embeddings(config=cfg)
    assert missing["enqueued_files"] == 1
    assert missing["total_missing_embeddings"] == 2

    # Segment cache LRU pruning
    seg_dir = cfg.data_dir / "audio" / "segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    for i in range(5):
        (seg_dir / f"seg_{i}.wav").write_bytes(b"0" * 1024)
    pruned = prune_segment_audio_cache(config=cfg, max_bytes=2048)
    assert pruned["files_deleted"] >= 3


def test_meeting_rename_route_split_priors_anonymous_resolve_and_api(tmp_path: Path) -> None:
    cfg, ses_id, seg_ids = _seed_basic_session(tmp_path)
    alice_id = ensure_person(config=cfg, display_name="许言", person_type="contact")

    # Sync DingTalk prior via injected fake fetcher
    sync_res = sync_dingtalk_calendar_priors(
        config=cfg,
        start_date="2026-11-20T00:00:00+08:00",
        end_date="2026-11-20T23:59:59+08:00",
        fetcher=lambda s, e: [
            {
                "id": "dt_ev_1",
                "summary": "Atlas 2.5 架构评审",
                "start": {"dateTime": "2026-11-20T09:55:00+08:00"},
                "end": {"dateTime": "2026-11-20T10:30:00+08:00"},
                "attendees": [{"displayName": "许言"}, {"displayName": "苏杭"}],
            }
        ],
    )
    assert sync_res["upserted"] == 1

    meetings = list_meetings(config=cfg)
    assert len(meetings) == 1
    mid = meetings[0]["meeting_id"]

    # Update title & context route
    updated = update_meeting_metadata(
        config=cfg, meeting_id=mid, title="Atlas 2.5 架构评审", context_route="work_internal", note="核心路线确认"
    )
    assert updated["title"] == "Atlas 2.5 架构评审"
    assert updated["context_route"] == "work_internal"
    assert len(updated["dingtalk_priors"]) == 1
    assert updated["dingtalk_priors"][0]["matched_person_candidates"][0]["person_id"] == alice_id

    # Split meeting at seg_3 into two independent logical meetings
    split = split_meeting_at_segment(
        config=cfg,
        meeting_id=mid,
        segment_id=seg_ids[2],
        expected_revision=updated["revision"],
        new_title="星河科技本体集成讨论",
    )
    assert split["meeting"]["segment_count"] == 2
    assert split["new_meeting"]["segment_count"] == 2
    assert split["new_meeting"]["title"] == "星河科技本体集成讨论"

    # Cross-meeting anonymous voice entity resolution
    groups = synchronize_anonymous_voices(
        config=cfg,
        groups=[{"group_id": "g1", "session_count": 1, "speech_ms": 4000, "voices": []}],
        members={"g1": [seg_ids[2], seg_ids[3]]},
    )
    entity_id = groups[0]["entity_id"]
    resolved = resolve_anonymous_voice(
        config=cfg, entity_id=entity_id, action="new_person", display_name="苏杭"
    )
    assert resolved["state"] == "resolved"
    assert resolved["labeled_segments"] == 2

    # Quote verification tolerance for spoken punctuation
    assert _quote_grounded_in_source("SyncCore作为唯一写生产出口", "SyncCore，作为唯一写生产出口不变。")

    # FastAPI endpoints + CSRF guard + Context Pack
    app = create_app(config=cfg)
    client = TestClient(app)
    assert client.get("/api/context/coverage").status_code == 200
    pack_resp = client.get(f"/api/context/meetings/{mid}/pack")
    assert pack_resp.status_code == 200
    pack = pack_resp.json()
    assert pack["schema_version"] == "pcn_context_pack.v2"
    assert pack["meeting"]["context_route"] == "work_internal"
    assert len(pack["dingtalk_priors"]) == 1

    # Cross-site origin rejected by CSRF guard
    csrf_resp = client.post(
        "/api/context/maintenance/prune-cache",
        headers={"Origin": "https://evil.example"},
    )
    assert csrf_resp.status_code == 403
    ok_resp = client.post(
        "/api/context/maintenance/prune-cache",
        headers={"Origin": "http://127.0.0.1:8765"},
    )
    assert ok_resp.status_code == 200
