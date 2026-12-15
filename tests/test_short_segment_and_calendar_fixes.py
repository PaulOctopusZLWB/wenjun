# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Regression tests for cancelled DingTalk calendar filtering, short-segment resolution,
and unified voiceprint cluster candidates in meeting_workbench."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from personal_context_node.config import AppConfig
from personal_context_node.context_priors.dingtalk import match_priors_for_window, sync_dingtalk_calendar_priors
from personal_context_node.meeting_workbench import meeting_detail
from personal_context_node.speaker_embeddings import (
    put_embeddings_bulk,
    resolve_short_unidentified_segments,
)
from personal_context_node.storage.sqlite import connect, initialize


def _cfg(tmp_path: Path) -> AppConfig:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return AppConfig(
        inbox_dir=tmp_path / "inbox",
        data_dir=data_dir,
        obsidian_vault=tmp_path / "vault",
    )


def test_dingtalk_calendar_skips_and_prunes_cancelled_events(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    initial_events = [
        {
            "id": "ev_cancelled",
            "summary": "液态任务进展汇报",
            "status": "cancelled",
            "start": {"dateTime": "2026-11-20T13:30:00+08:00"},
            "end": {"dateTime": "2026-11-20T17:30:00+08:00"},
            "attendees": [{"displayName": "吴玉成", "responseStatus": "accepted"}],
        },
        {
            "id": "ev_confirmed",
            "summary": "丁培轩预定的会议",
            "status": "confirmed",
            "start": {"dateTime": "2026-11-20T14:00:00+08:00"},
            "end": {"dateTime": "2026-11-20T15:00:00+08:00"},
            "attendees": [{"displayName": "丁培轩", "responseStatus": "accepted"}],
        },
    ]
    res = sync_dingtalk_calendar_priors(config=cfg, fetcher=lambda _s, _e: initial_events)
    assert res["upserted"] == 1
    assert res["skipped_cancelled"] == 1

    # Also test defensive filtering if a stale cancelled row already exists in SQLite.
    conn = connect(cfg.database_path)
    try:
        conn.execute(
            """insert into external_context_priors (
                prior_id, source, external_id, date_key, title, started_at, ended_at,
                attendees_json, transcript_json, metadata_json, synced_at
            ) values ('p_old', 'dingtalk_calendar', 'ev_stale', '2026-11-20', '已取消的旧会',
                      '2026-11-20T16:00:00+08:00', '2026-11-20T18:00:00+08:00', '[]', null, ?, 'now')""",
            (json.dumps({"status": "cancelled"}),),
        )
        conn.commit()
        matches = match_priors_for_window(
            conn,
            started_at="2026-11-20T14:00:00+08:00",
            ended_at="2026-11-20T18:00:00+08:00",
        )
        assert [m["title"] for m in matches] == ["丁培轩预定的会议"]
    finally:
        conn.close()

    # Subsequent sync carrying ev_stale as cancelled prunes it from SQLite.
    sync_dingtalk_calendar_priors(
        config=cfg,
        fetcher=lambda _s, _e: [{"id": "ev_stale", "status": "cancelled"}],
    )
    conn = connect(cfg.database_path)
    try:
        remaining = conn.execute("select external_id from external_context_priors").fetchall()
        assert [r[0] for r in remaining] == ["ev_confirmed"]
    finally:
        conn.close()


def test_resolve_short_unidentified_segments_inherits_pure_channel_and_preserves_new_speakers(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    conn = connect(cfg.database_path)
    initialize(conn)
    conn.execute(
        "insert into persons(person_id,display_name,person_type,is_self,created_at,updated_at) "
        "values('p_self','我','self',1,'now','now')"
    )
    conn.execute(
        "insert into audio_files(audio_file_id,source_device,source_path,local_raw_path,sha256,duration_ms,recorded_at,imported_at,status) "
        "values('a1','dji','/s/a1.wav','/r/a1.wav','sha1',600000,'2026-11-20T14:00:00+08:00','now','imported')"
    )
    conn.execute(
        "insert into sessions(session_id,date_key,started_at,ended_at,source,segment_count,active_speech_ms,first_segment_id,created_at,updated_at) "
        "values('s1','2026-11-20','2026-11-20T14:00:00+08:00','2026-11-20T14:10:00+08:00','dji',19,35000,'m0','now','now')"
    )

    # Channel spk_01: 6 already-identified segments of '我' + 2 short unassigned ("嗯，", "对吧？")
    for i in range(6):
        conn.execute(
            "insert into transcript_segments(segment_id,audio_file_id,chunk_id,session_id,start_ms,end_ms,"
            "absolute_start_at,absolute_end_at,text,language,speaker,evidence_id) "
            "values(?,'a1',?,'s1',?,?,?,?,'我讲一段正常的话','zh','spk_01',?)",
            (f"m{i}", f"c{i}", i * 3000, i * 3000 + 2200, "2026-11-20T14:00:00+08:00", "2026-11-20T14:00:02+08:00", f"em{i}"),
        )
        conn.execute(
            "insert into segment_person_overrides(segment_id,person_id,person_label,source,updated_at) "
            "values(?,'p_self','我','voiceprint','now')",
            (f"m{i}",),
        )
    conn.execute(
        "insert into transcript_segments(segment_id,audio_file_id,chunk_id,session_id,start_ms,end_ms,"
        "absolute_start_at,absolute_end_at,text,language,speaker,evidence_id) "
        "values('s_en','a1','c_en','s1',20000,20260,'2026-11-20T14:00:20+08:00','2026-11-20T14:00:20+08:00','嗯，','zh','spk_01','e_en')"
    )
    conn.execute(
        "insert into transcript_segments(segment_id,audio_file_id,chunk_id,session_id,start_ms,end_ms,"
        "absolute_start_at,absolute_end_at,text,language,speaker,evidence_id) "
        "values('s_dui','a1','c_dui','s1',21000,21350,'2026-11-20T14:00:21+08:00','2026-11-20T14:00:21+08:00','对吧？','zh','spk_01','e_dui')"
    )
    # Channel spk_noise: only 1 pure filler "嗯，" with no substantive speaker -> routes to 噪音/多人
    conn.execute(
        "insert into transcript_segments(segment_id,audio_file_id,chunk_id,session_id,start_ms,end_ms,"
        "absolute_start_at,absolute_end_at,text,language,speaker,evidence_id) "
        "values('s_filler','a1','c_f','s1',25000,25250,'2026-11-20T14:00:25+08:00','2026-11-20T14:00:25+08:00','嗯，','zh','spk_noise','e_f')"
    )
    # Channel spk_guest: 9 substantive unidentified segments + 1 short "yeah" -> MUST NOT be stolen to noise!
    for i in range(9):
        conn.execute(
            "insert into transcript_segments(segment_id,audio_file_id,chunk_id,session_id,start_ms,end_ms,"
            "absolute_start_at,absolute_end_at,text,language,speaker,evidence_id) "
            "values(?,'a1',?,'s1',?,?,?,?,'we want to test this plant use case','en','spk_guest',?)",
            (f"g{i}", f"cg{i}", 30000 + i * 3000, 30000 + i * 3000 + 2500, "2026-11-20T14:00:30+08:00", "2026-11-20T14:00:32+08:00", f"eg{i}"),
        )
    conn.execute(
        "insert into transcript_segments(segment_id,audio_file_id,chunk_id,session_id,start_ms,end_ms,"
        "absolute_start_at,absolute_end_at,text,language,speaker,evidence_id) "
        "values('g_short','a1','cg_s','s1',60000,60250,'2026-11-20T14:01:00+08:00','2026-11-20T14:01:00+08:00','yeah','en','spk_guest','eg_s')"
    )
    conn.commit()
    conn.close()

    # Save embeddings: '我' along [1, 0, ...], short spk_01 clips slightly noisy around [0.4, 0.9, ...], guest orthogonal [0, 0, 1, ...]
    v_self = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
    v_short_self = np.array([0.4, 0.9, 0.0, 0.0], dtype=np.float32)  # cosine ~0.406 to v_self
    v_guest = np.array([0.0, 0.0, 1.0, 0.0], dtype=np.float32)
    embs = {f"m{i}": v_self for i in range(6)}
    embs["s_en"] = v_short_self
    embs["s_dui"] = v_short_self
    embs["s_filler"] = np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32)
    for i in range(9):
        embs[f"g{i}"] = v_guest
    embs["g_short"] = v_guest
    put_embeddings_bulk(config=cfg, items=[(k, v.tolist()) for k, v in embs.items()], model="test-cam")

    res = resolve_short_unidentified_segments(config=cfg, session_id="s1")
    assert res["inherited"] == 2
    assert res["marked_noise"] == 1
    assert res["resolved"] == 3

    conn = connect(cfg.database_path)
    try:
        rows = {
            r[0]: (r[1], r[2])
            for r in conn.execute("select segment_id, person_label, source from segment_person_overrides")
        }
        assert rows["s_en"] == ("我", "voiceprint")
        assert rows["s_dui"] == ("我", "voiceprint")
        assert rows["s_filler"] == ("噪音/多人", "voiceprint")
        # Unlabeled substantive guest's short "yeah" is preserved unassigned!
        assert "g_short" not in rows
    finally:
        conn.close()


def test_meeting_workbench_unifies_vp_clusters_and_skips_short_filler_dust(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    conn = connect(cfg.database_path)
    initialize(conn)
    for af in ("a1", "a2"):
        conn.execute(
            "insert into audio_files(audio_file_id,source_device,source_path,local_raw_path,sha256,duration_ms,recorded_at,imported_at,status) "
            "values(?,'dji',?,?,?,600000,'2026-11-20T16:00:00+08:00','now','imported')",
            (af, f"/s/{af}.wav", f"/r/{af}.wav", f"sha_{af}"),
        )
    conn.execute(
        "insert into sessions(session_id,date_key,started_at,ended_at,source,segment_count,active_speech_ms,first_segment_id,created_at,updated_at) "
        "values('s1','2026-11-20','2026-11-20T16:00:00+08:00','2026-11-20T16:30:00+08:00','dji',80,37500,'u0','now','now')"
    )
    # 10 segments of same vp_cluster split across a1 (5) and a2 (5) -> unified into ONE unknown candidate!
    for idx, af in enumerate(["a1"] * 5 + ["a2"] * 5):
        conn.execute(
            "insert into transcript_segments(segment_id,audio_file_id,chunk_id,session_id,start_ms,end_ms,"
            "absolute_start_at,absolute_end_at,text,language,speaker,speaker_cluster_id,evidence_id) "
            "values(?,?,?,'s1',?,?,?,?,'substantive guest speech here','en','spk_1','vp_sess_007',?)",
            (f"u{idx}", af, f"cu{idx}", idx * 3000, idx * 3000 + 2000,
             f"2026-11-20T16:00:{idx*3:02d}+08:00", f"2026-11-20T16:00:{idx*3+2:02d}+08:00", f"eu{idx}"),
        )
    # 70 segments of 250ms "嗯，" (total 17.5s >= 15s, avg 250ms, 0 substantive) -> MUST NOT become an unknown blocker!
    for idx in range(70):
        conn.execute(
            "insert into transcript_segments(segment_id,audio_file_id,chunk_id,session_id,start_ms,end_ms,"
            "absolute_start_at,absolute_end_at,text,language,speaker,speaker_cluster_id,evidence_id) "
            "values(?,'a1',?,'s1',?,?,?,?,'嗯，','zh','spk_2','vp_sess_004',?)",
            (f"f{idx}", f"cf{idx}", 100000 + idx * 500, 100000 + idx * 500 + 250,
             "2026-11-20T16:05:00+08:00", "2026-11-20T16:05:01+08:00", f"ef{idx}"),
        )
    conn.commit()
    conn.close()

    from personal_context_node.meeting_workbench import list_meetings

    meetings = list_meetings(config=cfg, limit=5)
    assert len(meetings) == 1
    detail = meeting_detail(config=cfg, meeting_id=meetings[0]["meeting_id"])
    # Only the 1 unified vp_sess_007 guest candidate appears; the 70x250ms "嗯，" dust does not!
    assert len(detail["unknown_candidates"]) == 1
    assert detail["unknown_candidates"][0]["segment_count"] == 10
