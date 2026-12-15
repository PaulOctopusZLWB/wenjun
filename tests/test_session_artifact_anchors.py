# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import json

from personal_context_node.config import AppConfig
from personal_context_node.sessions import derive_sessions_for_day
from personal_context_node.storage.sqlite import connect
from test_sessions import _insert_audio_and_segments, _insert_audio_record, _insert_segment, _session_rows


def test_rederive_keeps_optional_artifact_anchors_and_processes_new_segments(tmp_path):
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_audio_and_segments(config.database_path)
    derive_sessions_for_day(config=config, day="2087-05-10")
    before = _session_rows(config.database_path)
    anchor = before[0]["session_id"]
    with connect(config.database_path) as conn:
        conn.execute("""create table optional_review (
            session_id text references sessions(session_id), payload text)""")
        conn.execute("insert into optional_review values (?, 'reviewed evidence')", (anchor,))
    result = derive_sessions_for_day(config=config, day="2087-05-10")
    assert result.sessions_derived == 1
    assert _session_rows(config.database_path) == before
    with connect(config.database_path) as conn:
        assert tuple(conn.execute("select * from optional_review").fetchone()) == (anchor, "reviewed evidence")
        assert not conn.execute("pragma foreign_key_check").fetchall()


def test_rederive_preserves_accepted_cross_session_boundaries_when_gap_is_filled(tmp_path):
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_audio_record(config.database_path, audio_file_id="aud_before",
                         recorded_at="2087-05-10T08:00:00+08:00", duration_ms=1_800_000)
    _insert_segment(config.database_path, "seg_before_first", 0, 1000, audio_file_id="aud_before")
    _insert_segment(config.database_path, "seg_before_mid", 900_000, 901_000, audio_file_id="aud_before")
    _insert_segment(config.database_path, "seg_before_last", 1_799_000, 1_800_000, audio_file_id="aud_before")
    _insert_audio_record(config.database_path, audio_file_id="aud_after",
                         recorded_at="2087-05-10T09:00:00+08:00", duration_ms=60_000)
    _insert_segment(config.database_path, "seg_after", 0, 1000, audio_file_id="aud_after")
    derive_sessions_for_day(config=config, day="2087-05-10")
    before = _session_rows(config.database_path)
    assert len(before) == 2
    payload = json.dumps({"spans": [
        {"session_id": before[0]["session_id"], "first_segment_id": "seg_before_first", "last_segment_id": "seg_before_last"},
        {"session_id": before[1]["session_id"], "first_segment_id": "seg_after", "last_segment_id": "seg_after"},
    ]})
    with connect(config.database_path) as conn:
        conn.execute("""create table if not exists logical_meetings (
            meeting_id text primary key, title text not null, state text not null,
            current_revision_id text, superseded_by text, created_at text not null, updated_at text not null)""")
        conn.execute("""create table if not exists logical_meeting_revisions (
            revision_id text primary key, meeting_id text not null, payload_json text not null, created_at text not null)""")
        conn.execute("insert into logical_meetings values ('meeting', 'Reviewed meeting', 'accepted', 'revision', null, 'now', 'now')")
        conn.execute("insert into logical_meeting_revisions values ('revision', 'meeting', ?, 'now')", (payload,))
    _insert_audio_record(config.database_path, audio_file_id="aud_gap",
                         recorded_at="2087-05-10T08:30:00+08:00", duration_ms=1_800_000)
    _insert_segment(config.database_path, "seg_gap", 0, 1_800_000, audio_file_id="aud_gap")

    result = derive_sessions_for_day(config=config, day="2087-05-10")

    after = _session_rows(config.database_path)
    assert result.segments_assigned == 1
    assert [row for row in after if row["session_id"] in {old["session_id"] for old in before}] == before
    assert len(after) == 3
    with connect(config.database_path) as conn:
        gap = conn.execute("select session_id from transcript_segments where segment_id='seg_gap'").fetchone()
        assert gap[0] not in {old["session_id"] for old in before}
        assert conn.execute("select payload_json from logical_meeting_revisions where revision_id='revision'").fetchone()[0] == payload


def test_backfill_can_preserve_unreviewed_existing_sessions(tmp_path):
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_audio_record(config.database_path, audio_file_id="aud_original",
                         recorded_at="2087-05-10T08:00:00+08:00", duration_ms=60_000)
    _insert_segment(config.database_path, "seg_original", 0, 1000, audio_file_id="aud_original")
    derive_sessions_for_day(config=config, day="2087-05-10")
    before = _session_rows(config.database_path)
    _insert_audio_record(config.database_path, audio_file_id="aud_extra",
                         recorded_at="2087-05-10T08:01:00+08:00", duration_ms=60_000)
    _insert_segment(config.database_path, "seg_extra", 0, 1000, audio_file_id="aud_extra")

    result = derive_sessions_for_day(config=config, day="2087-05-10", preserve_existing=True)

    after = _session_rows(config.database_path)
    assert result.segments_assigned == 1
    assert [row for row in after if row["session_id"] == before[0]["session_id"]] == before
    assert len(after) == 2
