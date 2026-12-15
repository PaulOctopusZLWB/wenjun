# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

from pathlib import Path

import pytest

from fastapi.testclient import TestClient

from personal_context_node.config import AppConfig
from personal_context_node.storage.sqlite import connect, initialize
from personal_context_node.web.app import create_app


@pytest.mark.parametrize("endpoint,payload", [
    ("/api/people/per_a/label-segments", {"segment_ids": ["seg_1"]}),
    ("/api/transcripts/segments/seg_1/person-override", {"person_id": "per_a"}),
])
def test_explicit_label_replaces_old_absence_and_matching_negative_only(tmp_path, endpoint, payload):
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _seed_api_identity_session(config.database_path)
    conn = connect(config.database_path)
    conn.execute("insert into sessions(session_id,date_key,started_at,ended_at,source,segment_count,active_speech_ms,first_segment_id,created_at,updated_at) values('ses_other','2087-05-10','start','end','test',0,0,'other_anchor','old','old')")
    conn.executemany("insert into session_participants values(?,'per_a','absent','manual',null,'old')", [('ses_1',), ('ses_other',)])
    conn.execute("insert into persons(person_id,display_name,person_type,is_self,created_at,updated_at) values('per_b','Bob','contact',0,'old','old')")
    conn.executemany("insert into segment_identity_negative_feedback values('seg_1',?,'ses_1','manual',null,'old')", [('per_a',), ('per_b',)])
    conn.commit(); conn.close()
    client = TestClient(create_app(config=config))
    response = client.post(endpoint, json=payload)
    assert response.status_code == 200, response.text
    conn = connect(config.database_path)
    assert conn.execute("select status from session_participants where session_id='ses_1' and person_id='per_a'").fetchone()[0] == 'present'
    assert conn.execute("select status from session_participants where session_id='ses_other' and person_id='per_a'").fetchone()[0] == 'absent'
    assert [r[0] for r in conn.execute('select person_id from segment_identity_negative_feedback')] == ['per_b']
    assert conn.execute("select source from segment_person_overrides where segment_id='seg_1'").fetchone()[0] == 'manual'
    conn.close()
    review = client.get('/api/sessions/ses_1/identity-review').json()
    assert review['participants'][0]['status'] == 'present'


@pytest.mark.parametrize('kind', ['unknown_voice', 'non_speaker'])
def test_placeholder_labels_do_not_confirm_person_attendance(tmp_path, kind):
    config = AppConfig(data_dir=tmp_path / 'data', obsidian_vault=tmp_path / 'vault')
    _seed_api_identity_session(config.database_path)
    conn = connect(config.database_path)
    conn.execute("update persons set person_type=? where person_id='per_a'", (kind,))
    conn.commit(); conn.close()
    response = TestClient(create_app(config=config)).post('/api/people/per_a/label-segments', json={'segment_ids': ['seg_1']})
    assert response.status_code == 200
    conn = connect(config.database_path)
    assert conn.execute('select count(*) from session_participants').fetchone()[0] == 0
    conn.close()


def test_machine_override_does_not_revoke_manual_absence(tmp_path):
    from personal_context_node.speaker_review import upsert_segment_person_override
    config = AppConfig(data_dir=tmp_path / 'data', obsidian_vault=tmp_path / 'vault')
    _seed_api_identity_session(config.database_path)
    conn = connect(config.database_path)
    conn.execute("delete from segment_person_overrides")
    conn.execute("insert into session_participants values('ses_1','per_a','absent','manual',null,'old')")
    upsert_segment_person_override(conn, segment_id='seg_1', person_id='per_a', person_label='Alice', now='later', source='voiceprint')
    conn.commit()
    assert conn.execute("select status from session_participants").fetchone()[0] == 'absent'
    conn.close()


def test_identity_review_api_records_participants_and_not_person_feedback(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _seed_api_identity_session(config.database_path)
    client = TestClient(create_app(config=config))

    participant = client.post("/api/sessions/ses_1/participants", json={"person_id": "per_a", "status": "present"})
    not_person = client.post("/api/identity/not-person", json={"session_id": "ses_1", "segment_ids": ["seg_1"], "person_id": "per_a"})
    review = client.get("/api/sessions/ses_1/identity-review")

    assert participant.status_code == 200, participant.text
    assert not_person.status_code == 200, not_person.text
    assert review.status_code == 200, review.text
    body = review.json()
    assert body["participants"] == [{"person_id": "per_a", "display_name": "Alice", "status": "present"}]
    assert body["negative_feedback_count"] == 1
    assert body["can_summarize"] is True


def test_not_person_feedback_clears_the_contradicted_attribution(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _seed_api_identity_session(config.database_path)
    client = TestClient(create_app(config=config))

    response = client.post(
        "/api/identity/not-person",
        json={"session_id": "ses_1", "segment_ids": ["seg_1"], "person_id": "per_a"},
    )

    assert response.status_code == 200, response.text
    conn = connect(config.database_path)
    try:
        override = conn.execute("select 1 from segment_person_overrides where segment_id = 'seg_1'").fetchone()
        feedback = conn.execute("select 1 from segment_identity_negative_feedback where segment_id = 'seg_1' and person_id = 'per_a'").fetchone()
    finally:
        conn.close()
    assert override is None  # "不是 Alice" removed the contradicted attribution
    assert feedback is not None  # ...and the negative pair keeps auto-attribute from re-adding it


def test_absent_participant_cascades_and_identify_endpoint_reruns(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _seed_api_identity_session(config.database_path)
    conn = connect(config.database_path)
    try:
        # A second person with an INFERRED attribution in the session — the absent-cascade target.
        conn.execute("insert into persons (person_id, display_name, person_type, is_self, created_at, updated_at) values ('per_b', 'Bob', 'contact', 0, 'now', 'now')")
        conn.execute("insert into transcript_segments (segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms, text, language, speaker, speaker_cluster_id, evidence_id, is_active) values ('seg_2', 'aud_1', 'chk_2', 'ses_1', 1000, 2000, 'hi', 'zh', 'spk_02', 'spk_02', 'ev_2', 1)")
        conn.execute("insert into segment_person_overrides (segment_id, person_label, updated_at, person_id, source) values ('seg_2', 'Bob', 'now', 'per_b', 'voiceprint')")
        conn.execute("insert into segment_embeddings (segment_id, model, dim, vector, created_at) values ('seg_2', 'cam++', 3, x'0000803F0000000000000000', 'now')")
        conn.commit()
    finally:
        conn.close()
    client = TestClient(create_app(config=config))

    absent = client.post("/api/sessions/ses_1/participants", json={"person_id": "per_b", "status": "absent"})
    assert absent.status_code == 200, absent.text
    body = absent.json()
    assert body["cascade"]["cascade"] == "absent"
    assert body["cascade"]["cleared"] == 1
    conn = connect(config.database_path)
    try:
        assert conn.execute("select 1 from segment_person_overrides where segment_id = 'seg_2'").fetchone() is None
    finally:
        conn.close()

    rerun = client.post("/api/sessions/ses_1/identify")
    assert rerun.status_code == 200, rerun.text
    stats = rerun.json()
    assert stats["session_id"] == "ses_1"
    assert stats["excluded_absent"] == ["per_b"]  # review constraints honoured on re-trigger


def test_finalize_writes_the_export_artifact_pair(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _seed_api_identity_session(config.database_path)
    client = TestClient(create_app(config=config))

    # 400 before anyone is confirmed present — attendance IS the finalization criterion.
    blocked = client.post("/api/sessions/ses_1/finalize")
    assert blocked.status_code == 400

    present = client.post("/api/sessions/ses_1/participants", json={"person_id": "per_a", "status": "present"})
    assert present.status_code == 200, present.text
    # Confirming attendance runs nothing LLM-shaped anymore (codex owns synthesis).
    conn = connect(config.database_path)
    try:
        assert conn.execute("select 1 from tasks where task_type = 'summarize_session'").fetchone() is None
    finally:
        conn.close()

    finalized = client.post("/api/sessions/ses_1/finalize")
    assert finalized.status_code == 200, finalized.text
    body = finalized.json()
    md = Path(body["export_md_path"])
    js = Path(body["export_json_path"])
    assert md.exists() and js.exists()
    # Exports live with the project data dir, per date, per session.
    assert str(md).startswith(str(tmp_path / "data")) and "exports/sessions/2087-05-10" in str(md)

    text = md.read_text(encoding="utf-8")
    assert "Alice(出现)" in text
    assert "hello" in text  # FULL transcript in the md
    assert "spk_01" not in text  # machine vocabulary never reaches the artifact

    import json as _json

    payload = _json.loads(js.read_text(encoding="utf-8"))
    assert payload["attendance"]["present"][0]["display_name"] == "Alice"
    assert payload["segments"][0]["audio_url"] == "/api/audio/segments/seg_1"
    assert payload["segments"][0]["speaker_display"] == "Alice"

    # The review payload reflects the finalized state; re-finalizing is idempotent.
    review = client.get("/api/sessions/ses_1/identity-review").json()
    assert review["can_finalize"] is True
    assert review["finalized"]["export_md_path"] == str(md)
    assert client.post("/api/sessions/ses_1/finalize").status_code == 200


def test_finalize_labels_unidentified_voices_without_machine_ids(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _seed_api_identity_session(config.database_path)
    conn = connect(config.database_path)
    try:
        # An unattributed second voice: must surface as 声音A, never as its spk_02/vp label.
        conn.execute("insert into transcript_segments (segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms, text, language, speaker, speaker_cluster_id, evidence_id, is_active) values ('seg_2', 'aud_1', 'chk_2', 'ses_1', 1000, 2000, '第二个声音', 'zh', 'spk_02', 'vp_007', 'ev_2', 1)")
        conn.commit()
    finally:
        conn.close()
    client = TestClient(create_app(config=config))
    client.post("/api/sessions/ses_1/participants", json={"person_id": "per_a", "status": "present"})

    body = client.post("/api/sessions/ses_1/finalize").json()

    assert body["unidentified_voices"] == [{"label": "声音A", "segment_count": 1}]
    text = Path(body["export_md_path"]).read_text(encoding="utf-8")
    assert "声音A" in text and "第二个声音" in text
    assert "vp_007" not in text and "spk_02" not in text


def test_sparse_voice_is_incidental_but_substantial_voice_blocks_until_assigned(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _seed_api_identity_session(config.database_path)
    conn = connect(config.database_path)
    try:
        # One fragment is preserved but filtered from the person queue.
        conn.execute(
            "insert into transcript_segments (segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms, text, language, speaker, speaker_cluster_id, evidence_id, is_active) "
            "values ('seg_sparse', 'aud_1', 'chk_sparse', 'ses_1', 1000, 1800, '嗯', 'zh', 'spk_sparse', 'vp_sparse', 'ev_sparse', 1)"
        )
        # Eight content-bearing fragments are a real identity-review candidate.
        for index in range(8):
            conn.execute(
                "insert into transcript_segments (segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms, text, language, speaker, speaker_cluster_id, evidence_id, is_active) "
                "values (?, 'aud_1', ?, 'ses_1', ?, ?, ?, 'zh', 'spk_guest', 'vp_guest', ?, 1)",
                (
                    f"seg_guest_{index}",
                    f"chk_guest_{index}",
                    2_000 + index * 2_000,
                    4_000 + index * 2_000,
                    "这是一段有效的会议发言",
                    f"ev_guest_{index}",
                ),
            )
        conn.commit()
    finally:
        conn.close()
    client = TestClient(create_app(config=config))
    client.post("/api/sessions/ses_1/participants", json={"person_id": "per_a", "status": "present"})

    review = client.get("/api/sessions/ses_1/identity-review").json()
    assert review["can_finalize"] is False
    assert review["gate"]["unresolved_candidate_count"] == 1
    assert review["gate"]["incidental_candidate_count"] == 1
    candidate = review["new_person_candidates"][0]
    assert candidate["segment_count"] == 8
    assert review["incidental_candidates"][0]["segment_count"] == 1

    assigned = client.post(
        "/api/identity/confirm-candidate",
        json={
            "session_id": "ses_1",
            "action": "new_person",
            "display_name": "Guest",
            "segment_ids": candidate["segment_ids"],
        },
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["labeled"] == 8
    after = client.get("/api/sessions/ses_1/identity-review").json()
    assert after["can_finalize"] is True
    assert {person["display_name"] for person in after["participants"] if person["status"] == "present"} == {
        "Alice",
        "Guest",
    }


def test_batch_finalize_exports_ready_meetings(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _seed_api_identity_session(config.database_path)
    client = TestClient(create_app(config=config))
    client.post("/api/sessions/ses_1/participants", json={"person_id": "per_a", "status": "present"})
    from personal_context_node.logical_meetings import save_logical_meeting
    meeting = save_logical_meeting(config=config, title="单场会议", state="accepted", decision_source="user", reason="范围已确认",
        spans=[{"session_id": "ses_1", "first_segment_id": "seg_1", "last_segment_id": "seg_1"}])

    result = client.post("/api/inbox/finalize-ready")

    assert result.status_code == 200, result.text
    body = result.json()
    assert [item["meeting_id"] for item in body["finalized"]] == [meeting["meeting_id"]]
    assert body["skipped"] == []
    assert Path(body["finalized"][0]["export_md_path"]).exists()


def _seed_api_identity_session(database_path: Path) -> None:
    conn = connect(database_path)
    try:
        initialize(conn)
        conn.execute("insert into persons (person_id, display_name, person_type, is_self, created_at, updated_at) values ('per_a', 'Alice', 'contact', 0, 'now', 'now')")
        conn.execute("insert into audio_files (audio_file_id, source_device, source_path, local_raw_path, sha256, duration_ms, recorded_at, imported_at, status) values ('aud_1', 'dev', '/tmp/a.wav', '/tmp/a.wav', 'sha', 1000, '2087-05-10T08:00:00+08:00', 'now', 'imported')")
        conn.execute("insert into sessions (session_id, date_key, started_at, ended_at, source, segment_count, active_speech_ms, first_segment_id, created_at, updated_at) values ('ses_1', '2087-05-10', '2087-05-10T08:00:00+08:00', '2087-05-10T08:01:00+08:00', 'derived', 1, 1000, 'seg_1', 'now', 'now')")
        conn.execute("insert into transcript_segments (segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms, text, language, speaker, speaker_cluster_id, evidence_id, is_active) values ('seg_1', 'aud_1', 'chk_1', 'ses_1', 0, 1000, 'hello', 'zh', 'spk_01', 'spk_01', 'ev_1', 1)")
        conn.execute("insert into segment_person_overrides (segment_id, person_label, updated_at, person_id, source) values ('seg_1', 'Alice', 'now', 'per_a', 'manual')")
        conn.commit()
    finally:
        conn.close()
