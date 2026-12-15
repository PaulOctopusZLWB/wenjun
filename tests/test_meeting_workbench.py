# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from personal_context_node.config import AppConfig
from personal_context_node.logical_meetings import save_logical_meeting
from personal_context_node.meeting_workbench import (
    MeetingConflict, accept_unknown, confirm_meeting_scope, exclude_recording, finalize_meeting, finalize_ready_meetings, include_recording,
    label_meeting_segments, list_meetings, meeting_detail, meeting_scope_options, reject_meeting_candidate, replace_meeting_scope, set_meeting_participant,
)
from personal_context_node.speaker_review import upsert_segment_person_override
from personal_context_node.storage.sqlite import connect, initialize
from personal_context_node.web.app import create_app


def setup_meeting(tmp_path: Path):
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    conn = connect(config.database_path); initialize(conn)
    conn.execute("insert into persons(person_id,display_name,person_type,is_self,created_at,updated_at) values('p','Alice','contact',0,'now','now')")
    conn.execute("insert into persons(person_id,display_name,person_type,is_self,created_at,updated_at) values('q','Bob','contact',0,'now','now')")
    base = datetime.fromisoformat("2026-11-09T19:00:00+08:00")
    spans = []
    for n in range(3):
        start = base + timedelta(minutes=n * 30)
        conn.execute("""insert into audio_files(audio_file_id,source_device,source_path,local_raw_path,sha256,duration_ms,recorded_at,imported_at,status)
            values(?,?,?,?,?,?,?,?,?)""", (f"a{n}", "dji", f"/src/{n}", f"/raw/{n}", f"sha{n}", 1800000, start.isoformat(), "now", "imported"))
        count = 10 if n == 1 else 1
        conn.execute("""insert into sessions(session_id,date_key,started_at,ended_at,source,segment_count,active_speech_ms,first_segment_id,created_at,updated_at)
            values(?,?,?,?,?,?,?,?,?,?)""", (f"s{n}", "2026-11-09", start.isoformat(), (start + timedelta(minutes=30)).isoformat(),
                                               "test", count, count * 2000, f"{n}-0", "now", "now"))
        for i in range(count):
            at = start + timedelta(seconds=i * 3)
            conn.execute("""insert into transcript_segments(segment_id,audio_file_id,chunk_id,session_id,start_ms,end_ms,
                absolute_start_at,absolute_end_at,text,language,speaker,speaker_cluster_id,evidence_id)
                values(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (f"{n}-{i}", f"a{n}", f"c{n}-{i}", f"s{n}", i * 3000, i * 3000 + 2000,
                at.isoformat(), (at + timedelta(seconds=2)).isoformat(), f"发言内容 {n}-{i}", "zh", f"speaker{n}", f"speaker{n}", f"e{n}-{i}"))
        spans.append({"session_id": f"s{n}", "first_segment_id": f"{n}-0", "last_segment_id": f"{n}-{count - 1}"})
    upsert_segment_person_override(conn, segment_id="0-0", person_id="p", person_label="Alice", now="now", source="manual")
    upsert_segment_person_override(conn, segment_id="2-0", person_id="p", person_label="Alice", now="now", source="manual")
    conn.execute("insert into session_participants values('s0','p','present','manual',null,'now')")
    conn.execute("insert into session_participants values('s2','p','present','manual',null,'now')")
    conn.commit(); conn.close()
    meeting = save_logical_meeting(config=config, title="整场会议", spans=spans, reason="用户确认会议范围", state="accepted", decision_source="user")
    return config, meeting["meeting_id"]


def test_whole_meeting_review_and_export_without_middle_session_attendance(tmp_path):
    config, mid = setup_meeting(tmp_path)
    detail = meeting_detail(config=config, meeting_id=mid)
    assert detail["segment_count"] == 12 and len(detail["parts"]) == 3
    assert [p["display_name"] for p in detail["participants"]] == ["Alice"]
    assert not detail["can_finalize"] and len(detail["unknown_candidates"]) == 1
    unknown = detail["unknown_candidates"][0]["segment_ids"]
    detail = accept_unknown(config=config, meeting_id=mid, segment_ids=unknown, expected_revision=detail["revision"])
    assert detail["can_finalize"] and detail["gate"]["present_count"] == 1
    result = finalize_meeting(config=config, meeting_id=mid, expected_revision=detail["revision"])
    exported = json.loads(Path(result["export_json_path"]).read_text())
    assert len(exported["segments"]) == 12
    assert len({s["segment_id"] for s in exported["segments"]}) == 12
    assert [s["absolute_start_at"] for s in exported["segments"]] == sorted(s["absolute_start_at"] for s in exported["segments"])
    assert all(s["speaker_display"] == "未知声音" and s["person_id"] is None for s in exported["segments"][1:11])
    conn = connect(config.database_path)
    assert conn.execute("select count(*) from session_participants where session_id='s1'").fetchone()[0] == 0
    assert conn.execute("select count(*) from session_finalizations").fetchone()[0] == 0
    conn.close()
    assert meeting_detail(config=config, meeting_id=mid)["finalized"]["current"] is True
    client = TestClient(create_app(config=config))
    assert client.get(f"/api/meetings/{mid}/exports/markdown").status_code == 200
    assert len(client.get(f"/api/meetings/{mid}/exports/json").json()["segments"]) == 12


def test_partial_exclusion_and_reinclusion_preserve_every_source_segment(tmp_path):
    config, mid = setup_meeting(tmp_path)
    before = meeting_detail(config=config, meeting_id=mid)
    removed = exclude_recording(config=config, meeting_id=mid, session_id="s1", first_segment_id="1-2",
                                last_segment_id="1-5", expected_revision=before["revision"])
    current = removed["meeting"]
    separate = meeting_detail(config=config, meeting_id=removed["new_meeting_id"])
    original_ids = {s["segment_id"] for s in before["segments"]}
    current_ids = {s["segment_id"] for s in current["segments"]}
    moved_ids = {s["segment_id"] for s in separate["segments"]}
    assert not current_ids & moved_ids and current_ids | moved_ids == original_ids
    assert separate["state"] == "proposed" and separate["segment_count"] == 4
    separate = set_meeting_participant(config=config, meeting_id=separate["meeting_id"], person_id="q", status="present", expected_revision=separate["revision"])
    result = include_recording(config=config, meeting_id=mid, source_meeting_id=separate["meeting_id"], session_id="s1",
        first_segment_id="1-2", last_segment_id="1-5", expected_revision=current["revision"],
        source_expected_revision=separate["revision"])
    assert {s["segment_id"] for s in result["meeting"]["segments"]} == original_ids
    assert len(result["meeting"]["parts"]) == 3
    assert any(person["person_id"] == "q" and person["status"] == "present" for person in result["meeting"]["participants"])
    empty = meeting_detail(config=config, meeting_id=separate["meeting_id"])
    assert empty["segment_count"] == 0 and not empty["can_finalize"]
    conn = connect(config.database_path)
    assert conn.execute("select count(*) from transcript_segments where is_active=1").fetchone()[0] == 12
    conn.close()


def test_scope_edit_and_revert_still_requires_new_meeting_export(tmp_path):
    config, mid = setup_meeting(tmp_path)
    detail = meeting_detail(config=config, meeting_id=mid)
    detail = accept_unknown(config=config, meeting_id=mid, segment_ids=detail["unknown_candidates"][0]["segment_ids"], expected_revision=detail["revision"])
    old = finalize_meeting(config=config, meeting_id=mid, expected_revision=detail["revision"])
    detail = meeting_detail(config=config, meeting_id=mid)
    removed = exclude_recording(config=config, meeting_id=mid, session_id="s1", first_segment_id="1-2", last_segment_id="1-5", expected_revision=detail["revision"])
    draft = meeting_detail(config=config, meeting_id=removed["new_meeting_id"])
    restored = include_recording(config=config, meeting_id=mid, source_meeting_id=draft["meeting_id"], session_id="s1",
        first_segment_id="1-2", last_segment_id="1-5", expected_revision=removed["meeting"]["revision"], source_expected_revision=draft["revision"])["meeting"]
    assert restored["segment_count"] == 12 and not restored["finalized"]["current"]
    assert Path(old["export_md_path"]).exists()


def test_concurrent_revision_rejected_and_old_export_becomes_stale(tmp_path):
    config, mid = setup_meeting(tmp_path)
    initial = meeting_detail(config=config, meeting_id=mid)
    next_detail = set_meeting_participant(config=config, meeting_id=mid, person_id="q", status="present", expected_revision=initial["revision"])
    with pytest.raises(MeetingConflict):
        accept_unknown(config=config, meeting_id=mid, segment_ids=initial["unknown_candidates"][0]["segment_ids"], expected_revision=initial["revision"])
    next_detail = accept_unknown(config=config, meeting_id=mid, segment_ids=next_detail["unknown_candidates"][0]["segment_ids"], expected_revision=next_detail["revision"])
    exported = finalize_meeting(config=config, meeting_id=mid, expected_revision=next_detail["revision"])
    first_bytes = Path(exported["export_md_path"]).read_bytes()
    detail = meeting_detail(config=config, meeting_id=mid)
    set_meeting_participant(config=config, meeting_id=mid, person_id="q", status="absent", expected_revision=detail["revision"])
    changed = meeting_detail(config=config, meeting_id=mid)
    assert changed["finalized"]["current"] is False
    updated = finalize_meeting(config=config, meeting_id=mid, expected_revision=changed["revision"])
    assert updated["export_md_path"] != exported["export_md_path"]
    assert Path(exported["export_md_path"]).read_bytes() == first_bytes
    client = TestClient(create_app(config=config))
    history = client.get(f"/api/meetings/{mid}/export-history").json()["exports"]
    assert len(history) == 2 and sum(item["current"] for item in history) == 1
    old_version = next(item["version"] for item in history if not item["current"])
    assert client.get(f"/api/meetings/{mid}/exports/markdown", params={"version": old_version}).content == first_bytes


def test_missing_meeting_export_is_not_reported_as_current(tmp_path):
    config, mid = setup_meeting(tmp_path)
    detail = meeting_detail(config=config, meeting_id=mid)
    detail = accept_unknown(config=config, meeting_id=mid, segment_ids=detail["unknown_candidates"][0]["segment_ids"], expected_revision=detail["revision"])
    exported = finalize_meeting(config=config, meeting_id=mid, expected_revision=detail["revision"])
    Path(exported["export_json_path"]).unlink()
    status = meeting_detail(config=config, meeting_id=mid)["finalized"]
    assert not status["current"] and not status["files_verified"]
    assert TestClient(create_app(config=config)).get(f"/api/meetings/{mid}/exports/json").status_code == 404


def test_legacy_session_exports_remain_downloadable_only_for_whole_sources(tmp_path):
    from personal_context_node.session_finalize import finalize_session
    config, mid = setup_meeting(tmp_path)
    finalize_session(config=config, session_id="s0")
    detail = meeting_detail(config=config, meeting_id=mid)
    assert [row["session_id"] for row in detail["legacy_exports"]] == ["s0"]
    client = TestClient(create_app(config=config))
    assert client.get(f"/api/meetings/{mid}/legacy-exports/s0/markdown").status_code == 200
    assert client.get(f"/api/meetings/{mid}/legacy-exports/s1/markdown").status_code == 404


def test_failed_export_rolls_back_boundary_and_source_snapshots(tmp_path, monkeypatch):
    import personal_context_node.meeting_workbench as workbench
    config, mid = setup_meeting(tmp_path)
    detail = meeting_detail(config=config, meeting_id=mid)
    detail = accept_unknown(config=config, meeting_id=mid, segment_ids=detail["unknown_candidates"][0]["segment_ids"], expected_revision=detail["revision"])
    conn = connect(config.database_path)
    before_heads = [tuple(row) for row in conn.execute("select session_id,revision_id from session_evidence_heads order by session_id")]
    before_boundary = conn.execute("select current_revision_id from logical_meetings where meeting_id=?", (mid,)).fetchone()[0]
    conn.execute("update persons set display_name='Alice 新名' where person_id='p'"); conn.commit(); conn.close()
    detail = meeting_detail(config=config, meeting_id=mid)
    original_open = workbench.os.open
    def fail_export(path, flags, mode=0o777):
        if str(path).endswith('.md'):
            raise OSError('simulated export failure')
        return original_open(path, flags, mode)
    monkeypatch.setattr(workbench.os, 'open', fail_export)
    with pytest.raises(OSError, match='simulated'):
        finalize_meeting(config=config, meeting_id=mid, expected_revision=detail["revision"])
    conn = connect(config.database_path)
    assert [tuple(row) for row in conn.execute("select session_id,revision_id from session_evidence_heads order by session_id")] == before_heads
    assert conn.execute("select current_revision_id from logical_meetings where meeting_id=?", (mid,)).fetchone()[0] == before_boundary
    assert conn.execute("select count(*) from meeting_finalizations").fetchone()[0] == 0
    conn.close()


def test_last_recording_can_be_moved_and_rejoined_without_deleting_empty_meeting(tmp_path):
    config, mid = setup_meeting(tmp_path)
    detail = meeting_detail(config=config, meeting_id=mid)
    for part in list(detail["parts"]):
        result = exclude_recording(config=config, meeting_id=mid, session_id=part["session_id"],
            first_segment_id=part["first_segment_id"], last_segment_id=part["last_segment_id"], expected_revision=detail["revision"])
        detail = result["meeting"]
    assert detail["segment_count"] == 0 and detail["state"] == "proposed" and not detail["can_finalize"]
    separate = meeting_detail(config=config, meeting_id=result["new_meeting_id"])
    part = separate["parts"][0]
    restored = include_recording(config=config, meeting_id=mid, source_meeting_id=separate["meeting_id"],
        session_id=part["session_id"], first_segment_id=part["first_segment_id"], last_segment_id=part["last_segment_id"],
        expected_revision=detail["revision"], source_expected_revision=separate["revision"])["meeting"]
    assert restored["segment_count"] == 1


def test_content_change_requires_scope_confirmation_and_preserves_old_export(tmp_path):
    config, mid = setup_meeting(tmp_path)
    initial = meeting_detail(config=config, meeting_id=mid)
    ready = accept_unknown(config=config, meeting_id=mid, segment_ids=initial["unknown_candidates"][0]["segment_ids"], expected_revision=initial["revision"])
    old = finalize_meeting(config=config, meeting_id=mid, expected_revision=ready["revision"])
    old_bytes = Path(old["export_json_path"]).read_bytes()
    conn = connect(config.database_path)
    conn.execute("update transcript_segments set text='人工更正内容' where segment_id='1-0'")
    conn.commit(); conn.close()
    changed = meeting_detail(config=config, meeting_id=mid)
    assert changed["needs_scope_review"] and not changed["can_finalize"] and changed["can_confirm_scope"]
    assert changed["finalized"]["current"] is False
    reviewed = confirm_meeting_scope(config=config, meeting_id=mid, expected_revision=changed["revision"])
    assert not reviewed["needs_scope_review"]
    assert Path(old["export_json_path"]).read_bytes() == old_bytes


def test_changed_segment_boundaries_can_be_reselected_without_losing_sources(tmp_path):
    config, mid = setup_meeting(tmp_path)
    conn = connect(config.database_path)
    conn.execute("update transcript_segments set is_active=0 where segment_id='1-4'")
    conn.execute("""insert into transcript_segments(segment_id,audio_file_id,chunk_id,session_id,start_ms,end_ms,
        absolute_start_at,absolute_end_at,text,language,speaker,speaker_cluster_id,evidence_id)
        values('replacement','a1','replacement','s1',12000,14000,'2026-11-09T19:30:12+08:00',
        '2026-11-09T19:30:14+08:00','更新的发言','zh','speaker1','speaker1','replacement-e')""")
    conn.commit(); conn.close()
    detail = meeting_detail(config=config, meeting_id=mid)
    assert detail["needs_scope_review"] and not detail["can_confirm_scope"]
    options = meeting_scope_options(config=config, meeting_id=mid)
    spans = [{key: span[key] for key in ("session_id", "first_segment_id", "last_segment_id")} for span in options["spans"]]
    spans[1]["first_segment_id"] = "1-2"
    result = replace_meeting_scope(config=config, meeting_id=mid, expected_revision=options["revision"], spans=spans, source_versions=options["source_versions"])
    assert not result["meeting"]["needs_scope_review"]
    assert "replacement" in {segment["segment_id"] for segment in result["meeting"]["segments"]}
    draft = meeting_detail(config=config, meeting_id=result["new_meeting_ids"][0])
    assert {segment["segment_id"] for segment in draft["segments"]} == {"1-0", "1-1"}
    conn = connect(config.database_path)
    assert conn.execute("select is_active from transcript_segments where segment_id='1-4'").fetchone()[0] == 0
    conn.close()


def test_scope_reselection_rejects_source_changes_after_options_loaded(tmp_path):
    config, mid = setup_meeting(tmp_path)
    options = meeting_scope_options(config=config, meeting_id=mid)
    spans = [{key: span[key] for key in ("session_id", "first_segment_id", "last_segment_id")} for span in options["spans"]]
    conn = connect(config.database_path)
    conn.execute("update transcript_segments set text='并发更改' where segment_id='1-0'"); conn.commit(); conn.close()
    with pytest.raises(MeetingConflict):
        replace_meeting_scope(config=config, meeting_id=mid, expected_revision=options["revision"], spans=spans, source_versions=options["source_versions"])


def test_all_unknown_meeting_requires_real_participant_and_does_not_create_one(tmp_path):
    from test_attribution_skips import fixture
    config = fixture(tmp_path)
    meeting = save_logical_meeting(config=config, title="匿名会议", spans=[{"session_id": "s", "first_segment_id": "1", "last_segment_id": "8"}],
                                   reason="未标注", state="accepted", decision_source="user")
    detail = meeting_detail(config=config, meeting_id=meeting["meeting_id"])
    unknown = detail["unknown_candidates"][0]["segment_ids"]
    detail = accept_unknown(config=config, meeting_id=meeting["meeting_id"], segment_ids=unknown, expected_revision=detail["revision"])
    assert not detail["can_finalize"] and detail["gate"]["present_count"] == 0
    conn = connect(config.database_path)
    assert conn.execute("select count(*) from meeting_participants").fetchone()[0] == 0
    conn.close()


def test_automatic_session_attendance_does_not_count_as_human_confirmation(tmp_path):
    config, mid = setup_meeting(tmp_path)
    conn = connect(config.database_path)
    conn.execute("update session_participants set source='batch_auto'")
    conn.execute("update segment_person_overrides set source='voiceprint'")
    conn.commit(); conn.close()
    detail = meeting_detail(config=config, meeting_id=mid)
    assert detail["gate"]["present_count"] == 0 and not detail["can_finalize"]


def test_partial_meetings_do_not_inherit_entire_source_attendance(tmp_path):
    from test_attribution_skips import fixture
    config = fixture(tmp_path)
    meeting = save_logical_meeting(config=config, title="后半场", spans=[{"session_id": "s", "first_segment_id": "4", "last_segment_id": "8"}],
                                   reason="后半场", state="accepted", decision_source="user")
    detail = meeting_detail(config=config, meeting_id=meeting["meeting_id"])
    assert detail["participants"] == []
    assert not detail["can_finalize"]
    detail = set_meeting_participant(config=config, meeting_id=meeting["meeting_id"], person_id="p", status="present", expected_revision=detail["revision"])
    assert detail["gate"]["present_count"] == 1
    conn = connect(config.database_path)
    assert conn.execute("select count(*) from session_participants where session_id='s' and person_id='p'").fetchone()[0] == 1
    conn.close()
    assert len([row for row in list_meetings(config=config) if row["meeting_id"] == meeting["meeting_id"]]) == 1


def test_one_recording_can_show_three_nonoverlapping_meetings(tmp_path):
    from test_attribution_skips import fixture
    config = fixture(tmp_path)
    meeting_ids = []
    for name, first, last in [("第一场", "0", "2"), ("第二场", "3", "5"), ("第三场", "6", "8")]:
        saved = save_logical_meeting(config=config, title=name, spans=[{"session_id": "s", "first_segment_id": first, "last_segment_id": last}],
                                     reason="用户确认会议边界", state="accepted", decision_source="user")
        meeting_ids.append(saved["meeting_id"])
    rows = list_meetings(config=config)
    assert {row["meeting_id"] for row in rows} == set(meeting_ids)
    segments = [[row["segment_id"] for row in meeting_detail(config=config, meeting_id=mid)["segments"]] for mid in meeting_ids]
    assert segments == [["0", "1", "2"], ["3", "4", "5"], ["6", "7", "8"]]


def test_source_absence_is_respected_without_erasing_meeting_presence(tmp_path):
    config, mid = setup_meeting(tmp_path)
    conn = connect(config.database_path)
    conn.execute("update session_participants set status='absent' where session_id='s2' and person_id='p'")
    conn.execute("update segment_person_overrides set source='voiceprint' where segment_id='2-0'")
    conn.commit(); conn.close()
    detail = meeting_detail(config=config, meeting_id=mid)
    assert detail["gate"]["present_count"] == 1
    assert next(segment for segment in detail["segments"] if segment["segment_id"] == "2-0")["speaker_display"] == "未知声音"


def test_batch_exports_reviewed_meetings_as_meetings_not_source_sessions(tmp_path):
    config, mid = setup_meeting(tmp_path)
    detail = meeting_detail(config=config, meeting_id=mid)
    accept_unknown(config=config, meeting_id=mid, segment_ids=detail["unknown_candidates"][0]["segment_ids"], expected_revision=detail["revision"])
    result = finalize_ready_meetings(config=config)
    assert len(result["finalized"]) == 1 and result["finalized"][0]["meeting_id"] == mid
    conn = connect(config.database_path)
    assert conn.execute("select count(*) from meeting_finalizations").fetchone()[0] == 1
    assert conn.execute("select count(*) from session_finalizations").fetchone()[0] == 0
    conn.close()


def test_inferred_recordings_become_a_meeting_when_user_confirms_them(tmp_path):
    from test_session_groups import _seed
    config, conn = _seed(tmp_path)
    conn.execute("insert into persons(person_id,display_name,person_type,is_self,created_at,updated_at) values('p','Alice','contact',0,'now','now')")
    conn.commit(); conn.close()
    proposal = list_meetings(config=config)[0]
    assert proposal["virtual"] and proposal["recording_count"] == 3
    detail = meeting_detail(config=config, meeting_id=proposal["meeting_id"])
    detail = set_meeting_participant(config=config, meeting_id=proposal["meeting_id"], person_id="p", status="present", expected_revision=detail["revision"])
    assert detail["state"] == "proposed" and not detail["virtual"]
    detail = confirm_meeting_scope(config=config, meeting_id=proposal["meeting_id"], expected_revision=detail["revision"])
    assert detail["state"] == "accepted" and detail["can_finalize"]
    result = finalize_ready_meetings(config=config)
    assert [item["meeting_id"] for item in result["finalized"]] == [proposal["meeting_id"]]


def test_existing_skipped_attribution_remains_unknown_in_meeting_export(tmp_path):
    from test_attribution_skips import fixture
    from personal_context_node.attribution_skips import accept_attribution_skips
    config = fixture(tmp_path)
    accept_attribution_skips(config=config, session_id="s", segment_ids=[str(i) for i in range(1, 9)], reason="用户确认交接声音未知")
    meeting = save_logical_meeting(config=config, title="交接会议", spans=[{"session_id": "s", "first_segment_id": "0", "last_segment_id": "8"}],
                                   reason="整场", state="accepted", decision_source="user")
    detail = meeting_detail(config=config, meeting_id=meeting["meeting_id"])
    assert detail["can_finalize"]
    result = finalize_meeting(config=config, meeting_id=meeting["meeting_id"], expected_revision=detail["revision"])
    exported = json.loads(Path(result["export_json_path"]).read_text())
    skipped = [segment for segment in exported["segments"] if segment["identity_status"] == "skipped_attribution"]
    assert len(skipped) == 8 and all(segment["person_id"] is None and segment["exclude_from_person_memory"] for segment in skipped)


def test_http_conflict_does_not_change_person_verdict(tmp_path):
    config, mid = setup_meeting(tmp_path)
    client = TestClient(create_app(config=config))
    detail = client.get(f"/api/meetings/{mid}").json()
    body = {"person_id": "q", "status": "present", "expected_revision": detail["revision"]}
    assert client.post(f"/api/meetings/{mid}/participants", json=body).status_code == 200
    stale = client.post(f"/api/meetings/{mid}/participants", json={**body, "status": "absent"})
    assert stale.status_code == 409
    assert next(p for p in client.get(f"/api/meetings/{mid}").json()["participants"] if p["person_id"] == "q")["status"] == "present"


def test_parallel_browser_updates_accept_exactly_one_revision(tmp_path):
    config, mid = setup_meeting(tmp_path)
    client = TestClient(create_app(config=config))
    revision = client.get(f"/api/meetings/{mid}").json()["revision"]
    def update(status):
        return client.post(f"/api/meetings/{mid}/participants", json={"person_id": "q", "status": status, "expected_revision": revision}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(update, ["present", "absent"]))
    assert sorted(statuses) == [200, 409]


def test_create_person_and_assign_is_atomic_and_meeting_scoped(tmp_path):
    config, mid = setup_meeting(tmp_path)
    client = TestClient(create_app(config=config))
    detail = client.get(f"/api/meetings/{mid}").json()
    request = {"display_name": "Alice", "segment_ids": ["1-0"], "expected_revision": detail["revision"]}
    assert client.post(f"/api/meetings/{mid}/new-person", json=request).status_code == 400
    fresh = client.get(f"/api/meetings/{mid}").json()
    assert fresh["revision"] == detail["revision"]
    response = client.post(f"/api/meetings/{mid}/new-person", json={**request, "display_name": "Carol"})
    assert response.status_code == 200
    assert any(person["display_name"] == "Carol" and person["status"] == "present" for person in response.json()["participants"])
    conn = connect(config.database_path)
    assert conn.execute("select count(*) from session_participants where session_id='s1'").fetchone()[0] == 0
    conn.close()


def test_noise_category_is_created_transactionally_without_confirming_attendance(tmp_path):
    config, mid = setup_meeting(tmp_path)
    client = TestClient(create_app(config=config))
    detail = client.get(f"/api/meetings/{mid}").json()
    response = client.post(f"/api/meetings/{mid}/noise", json={"segment_ids": ["1-0"], "expected_revision": detail["revision"]})
    assert response.status_code == 200
    segment = next(segment for segment in response.json()["segments"] if segment["segment_id"] == "1-0")
    assert segment["meeting_identity"] == "noise"
    conn = connect(config.database_path)
    assert conn.execute("select count(*) from persons where display_name='噪音/多人' and person_type='non_speaker'").fetchone()[0] == 1
    assert conn.execute("select count(*) from meeting_participants").fetchone()[0] == 0
    conn.close()


def test_meeting_label_does_not_confirm_person_for_another_meeting_in_same_source(tmp_path):
    from test_attribution_skips import fixture
    config = fixture(tmp_path)
    conn = connect(config.database_path)
    conn.execute("insert into persons(person_id,display_name,person_type,is_self,created_at,updated_at) values('q','Bob','contact',0,'now','now')")
    conn.commit(); conn.close()
    first = save_logical_meeting(config=config, title="第一场", spans=[{"session_id":"s","first_segment_id":"0","last_segment_id":"3"}], reason="第一场", state="accepted", decision_source="user")
    second = save_logical_meeting(config=config, title="第二场", spans=[{"session_id":"s","first_segment_id":"4","last_segment_id":"8"}], reason="第二场", state="accepted", decision_source="user")
    detail = meeting_detail(config=config, meeting_id=second["meeting_id"])
    labeled = label_meeting_segments(config=config, meeting_id=second["meeting_id"], person_id="q", segment_ids=["4"], expected_revision=detail["revision"])
    assert any(p["person_id"] == "q" and p["status"] == "present" for p in labeled["participants"])
    assert not any(p["person_id"] == "q" for p in meeting_detail(config=config, meeting_id=first["meeting_id"])["participants"])
    conn = connect(config.database_path)
    assert conn.execute("select count(*) from session_participants where session_id='s' and person_id='q'").fetchone()[0] == 0
    conn.close()


def test_bulk_candidate_assignment_protects_prior_manual_labels(tmp_path):
    config, mid = setup_meeting(tmp_path)
    detail = meeting_detail(config=config, meeting_id=mid)
    with pytest.raises(ValueError, match="人工标注"):
        label_meeting_segments(config=config, meeting_id=mid, person_id="q", segment_ids=["0-0"], expected_revision=detail["revision"])
    unchanged = meeting_detail(config=config, meeting_id=mid)
    assert next(segment for segment in unchanged["segments"] if segment["segment_id"] == "0-0")["person_id"] == "p"
    updated = label_meeting_segments(config=config, meeting_id=mid, person_id="q", segment_ids=["0-0"],
                                     expected_revision=unchanged["revision"], allow_reassign=True)
    assert next(segment for segment in updated["segments"] if segment["segment_id"] == "0-0")["person_id"] == "q"


def test_user_confirmed_unknown_placeholder_exports_as_unknown(tmp_path):
    config, mid = setup_meeting(tmp_path)
    conn = connect(config.database_path)
    conn.execute("insert into persons(person_id,display_name,person_type,is_self,created_at,updated_at) values('unknown','未知声音','unknown_voice',0,'now','now')")
    for i in range(10):
        upsert_segment_person_override(conn, segment_id=f"1-{i}", person_id="unknown", person_label="未知声音", now="now", source="manual")
    conn.commit(); conn.close()
    detail = meeting_detail(config=config, meeting_id=mid)
    assert detail["can_finalize"]
    result = finalize_meeting(config=config, meeting_id=mid, expected_revision=detail["revision"])
    exported = json.loads(Path(result["export_json_path"]).read_text())
    unknown = [segment for segment in exported["segments"] if segment["session_id"] == "s1"]
    assert all(segment["person_id"] is None and segment["source_person_id"] == "unknown" and segment["identity_status"] == "unknown" for segment in unknown)


def test_marking_voiceprint_guess_unknown_does_not_rewrite_source_attribution(tmp_path):
    config, mid = setup_meeting(tmp_path)
    conn = connect(config.database_path)
    upsert_segment_person_override(conn, segment_id="1-0", person_id="p", person_label="Alice", now="now", source="voiceprint")
    conn.commit(); conn.close()
    detail = meeting_detail(config=config, meeting_id=mid)
    assert next(s for s in detail["segments"] if s["segment_id"] == "1-0")["speaker_display"] == "Alice"
    unknown_ids = [f"1-{i}" for i in range(10)]
    detail = accept_unknown(config=config, meeting_id=mid, segment_ids=unknown_ids, expected_revision=detail["revision"])
    assert detail["can_finalize"]
    result = finalize_meeting(config=config, meeting_id=mid, expected_revision=detail["revision"])
    exported = json.loads(Path(result["export_json_path"]).read_text())
    segment = next(s for s in exported["segments"] if s["segment_id"] == "1-0")
    assert segment["person_id"] is None and segment["source_person_id"] == "p" and segment["identity_status"] == "unknown"
    conn = connect(config.database_path)
    assert tuple(conn.execute("select person_id,source from segment_person_overrides where segment_id='1-0'").fetchone()) == ("p", "voiceprint")
    conn.close()


def test_rejecting_candidate_changes_only_selected_voiceprint_segments(tmp_path):
    config, mid = setup_meeting(tmp_path)
    conn = connect(config.database_path)
    for i in range(10):
        upsert_segment_person_override(conn, segment_id=f"1-{i}", person_id="q", person_label="Bob", now="now", source="voiceprint")
    conn.commit(); conn.close()
    detail = meeting_detail(config=config, meeting_id=mid)
    candidate = next(item for item in detail["candidates"] if item["person_id"] == "q")
    updated = reject_meeting_candidate(config=config, meeting_id=mid, person_id="q", segment_ids=candidate["segment_ids"], expected_revision=detail["revision"])
    assert len(updated["unknown_candidates"]) == 1
    conn = connect(config.database_path)
    assert conn.execute("select source from segment_person_overrides where segment_id='0-0'").fetchone()[0] == "manual"
    assert conn.execute("select count(*) from segment_identity_negative_feedback where person_id='q'").fetchone()[0] == 10
    conn.close()


def test_unknown_speaker_labels_are_scoped_to_recording_not_shared_session(tmp_path):
    from personal_context_node.meeting_workbench import _detail_conn
    config, _ = setup_meeting(tmp_path)
    conn = connect(config.database_path)
    conn.execute("""insert into audio_files(audio_file_id,source_device,source_path,local_raw_path,sha256,duration_ms,recorded_at,imported_at,status)
        values('extra','dji','/src/extra','/raw/extra','shaextra',1800000,'2026-11-09T19:45:00+08:00','now','imported')""")
    for i in range(10):
        at = f"2026-11-09T19:45:{i * 3:02}+08:00"
        conn.execute("""insert into transcript_segments(segment_id,audio_file_id,chunk_id,session_id,start_ms,end_ms,
            absolute_start_at,absolute_end_at,text,language,speaker,speaker_cluster_id,evidence_id)
            values(?,'extra',?,'s1',?,?,?,?,'不同录音的声音','zh','speaker1','speaker1',?)""",
            (f"x{i}", f"cx{i}", i * 3000, i * 3000 + 2000, at, at, f"ex{i}"))
    conn.commit()
    ids = [f"1-{i}" for i in range(10)] + [f"x{i}" for i in range(10)]
    detail = _detail_conn(conn, {"meeting_id": "virtual", "title": "会议", "state": "suggested", "virtual": True,
        "current_revision_id": None, "empty_context": None,
        "spans": [{"session_id": "s1", "first_segment_id": ids[0], "last_segment_id": ids[-1], "segment_ids": ids}]})
    assert sorted(candidate["segment_count"] for candidate in detail["unknown_candidates"]) == [10, 10]
    conn.close()


def test_merging_people_preserves_meeting_verdicts_and_surfaces_conflicts(tmp_path):
    config, mid = setup_meeting(tmp_path)
    detail = meeting_detail(config=config, meeting_id=mid)
    detail = set_meeting_participant(config=config, meeting_id=mid, person_id="p", status="absent", expected_revision=detail["revision"])
    set_meeting_participant(config=config, meeting_id=mid, person_id="q", status="present", expected_revision=detail["revision"])
    client = TestClient(create_app(config=config))
    assert client.post("/api/people/merge", json={"from_id": "q", "into_id": "p"}).status_code == 200
    detail = meeting_detail(config=config, meeting_id=mid)
    person = next(person for person in detail["participants"] if person["person_id"] == "p")
    assert person["status"] == "uncertain" and person["source"] == "merge_conflict"
    assert not detail["can_finalize"]


def test_meeting_owned_source_cannot_be_deleted_or_physically_merged(tmp_path):
    config, mid = setup_meeting(tmp_path)
    client = TestClient(create_app(config=config))
    response = client.delete("/api/transcripts/sessions/s1")
    assert response.status_code == 409
    response = client.post("/api/transcripts/sessions/merge", json={"session_ids": ["s0", "s1"], "reason": "test"})
    assert response.status_code == 409
    assert meeting_detail(config=config, meeting_id=mid)["segment_count"] == 12


def test_draft_meeting_sources_remain_protected_from_session_derivation(tmp_path):
    from personal_context_node.sessions import _referenced_session_ids
    config, mid = setup_meeting(tmp_path)
    detail = meeting_detail(config=config, meeting_id=mid)
    part = detail["parts"][1]
    exclude_recording(config=config, meeting_id=mid, session_id=part["session_id"], first_segment_id=part["first_segment_id"],
                      last_segment_id=part["last_segment_id"], expected_revision=detail["revision"])
    conn = connect(config.database_path)
    assert {"s0", "s1", "s2"}.issubset(_referenced_session_ids(conn))
    conn.close()
