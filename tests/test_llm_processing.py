# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import json
from pathlib import Path

from personal_context_node.adapters.llm.rule_based import RuleBasedLLMAdapter
from personal_context_node.config import AppConfig
from personal_context_node.core.ports.llm import DailyContext, MemoryCandidateDraft
from personal_context_node.llm_processing import generate_daily_context
from personal_context_node.storage.sqlite import connect, fetch_all, initialize


class RecordingLLM:
    def __init__(self) -> None:
        self.received_segments: list[dict[str, str]] = []

    def generate_daily_context(self, *, day: str, transcript_segments: list[dict[str, str]]) -> DailyContext:
        self.received_segments = transcript_segments
        return DailyContext(
            day=day,
            summary="今天讨论了本地上下文系统。",
            todos=["音频和转写处理保持本地"],
            facts=["系统需要保持音频本地处理"],
            inferences=["用户关注可追溯证据链"],
            memory_candidates=[
                MemoryCandidateDraft(
                    candidate_claim="用户要求音频和转写处理保持本地。",
                    claim_type="requirement",
                    confidence=0.91,
                    evidence_source_ids=[transcript_segments[0]["evidence_id"]],
                )
            ],
        )


class EvidenceIdLLM:
    def generate_daily_context(self, *, day: str, transcript_segments: list[dict[str, str]]) -> DailyContext:
        return DailyContext(
            day=day,
            summary="summary",
            todos=[],
            facts=[],
            inferences=[],
            memory_candidates=[
                MemoryCandidateDraft(
                    candidate_claim="用户要求音频和转写处理保持本地。",
                    claim_type="requirement",
                    confidence=0.91,
                    evidence_source_ids=[transcript_segments[0]["evidence_id"]],
                )
            ],
        )


class DecisionEvidenceIdLLM:
    def generate_daily_context(self, *, day: str, transcript_segments: list[dict[str, str]]) -> DailyContext:
        return DailyContext(
            day=day,
            summary="summary",
            todos=[],
            facts=[],
            inferences=[],
            memory_candidates=[
                MemoryCandidateDraft(
                    candidate_claim="系统采用本地优先的音频处理边界。",
                    claim_type="decision",
                    confidence=0.91,
                    evidence_source_ids=[transcript_segments[0]["evidence_id"]],
                )
            ],
        )


class UnknownEvidenceLLM:
    def generate_daily_context(self, *, day: str, transcript_segments: list[dict[str, str]]) -> DailyContext:
        return DailyContext(
            day=day,
            summary="summary",
            todos=[],
            facts=[],
            inferences=[],
            memory_candidates=[
                MemoryCandidateDraft(
                    candidate_claim="用户要求音频和转写处理保持本地。",
                    claim_type="requirement",
                    confidence=0.91,
                    evidence_source_ids=["ev_missing"],
                )
            ],
        )


class SegmentIdRefLLM:
    def generate_daily_context(self, *, day: str, transcript_segments: list[dict[str, str]]) -> DailyContext:
        return DailyContext(
            day=day,
            summary="summary",
            todos=[],
            facts=[],
            inferences=[],
            memory_candidates=[
                MemoryCandidateDraft(
                    candidate_claim="用户要求音频和转写处理保持本地。",
                    claim_type="requirement",
                    confidence=0.91,
                    evidence_source_ids=[transcript_segments[0]["segment_id"]],
                )
            ],
        )


class MissingInferenceConfidenceLLM:
    def generate_daily_context(self, *, day: str, transcript_segments: list[dict[str, str]]) -> DailyContext:
        return DailyContext(
            day=day,
            summary="summary",
            todos=[],
            facts=[],
            inferences=[{"type": "inference", "text": "用户关注证据链"}],
            memory_candidates=[],
        )


class NonInferenceTypeLLM:
    def generate_daily_context(self, *, day: str, transcript_segments: list[dict[str, str]]) -> DailyContext:
        return DailyContext(
            day=day,
            summary="summary",
            todos=[],
            facts=[],
            inferences=[{"type": "fact", "text": "用户关注证据链", "confidence": 0.72}],
            memory_candidates=[],
        )


class SummaryOnlyLLM:
    def generate_daily_context(self, *, day: str, transcript_segments: list[dict[str, str]]) -> DailyContext:
        return DailyContext(
            day=day,
            summary="summary",
            todos=[],
            facts=["系统需要保持音频本地处理"],
            inferences=[],
            memory_candidates=[],
        )


class UnmatchedTodoLLM:
    def generate_daily_context(self, *, day: str, transcript_segments: list[dict[str, str]]) -> DailyContext:
        return DailyContext(
            day=day,
            summary="summary",
            todos=["这个待办没有对应的转写证据"],
            facts=[],
            inferences=[],
            memory_candidates=[],
        )


class DuplicateDailyCandidateLLM:
    def generate_daily_context(self, *, day: str, transcript_segments: list[dict[str, str]]) -> DailyContext:
        return DailyContext(
            day=day,
            summary="summary",
            todos=[],
            facts=[],
            inferences=[],
            memory_candidates=[
                MemoryCandidateDraft(
                    candidate_claim="用户要求音频和转写处理保持本地。",
                    claim_type="requirement",
                    confidence=0.7,
                    evidence_source_ids=[transcript_segments[0]["evidence_id"]],
                ),
                MemoryCandidateDraft(
                    candidate_claim=" 用户要求音频和转写处理保持本地。 ",
                    claim_type="requirement",
                    confidence=0.9,
                    evidence_source_ids=[transcript_segments[1]["evidence_id"]],
                ),
            ],
        )


class SameClaimDifferentSubjectLLM:
    def generate_daily_context(self, *, day: str, transcript_segments: list[dict[str, str]]) -> DailyContext:
        return DailyContext(
            day=day,
            summary="summary",
            todos=[],
            facts=[],
            inferences=[],
            memory_candidates=[
                MemoryCandidateDraft(
                    candidate_claim="必须保持音频本地处理。",
                    claim_type="requirement",
                    confidence=0.8,
                    evidence_source_ids=[transcript_segments[0]["evidence_id"]],
                    subject={"type": "project", "id": "project_alpha", "label": "Project Alpha"},
                ),
                MemoryCandidateDraft(
                    candidate_claim="必须保持音频本地处理。",
                    claim_type="requirement",
                    confidence=0.9,
                    evidence_source_ids=[transcript_segments[1]["evidence_id"]],
                    subject={"type": "project", "id": "project_beta", "label": "Project Beta"},
                ),
            ],
        )


def test_generate_daily_context_sends_text_only_and_persists_candidates(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute(
            """
            insert into audio_files (
              audio_file_id, source_device, source_path, local_raw_path, sha256,
              duration_ms, recorded_at, imported_at, status
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "aud_test",
                "DJI Mic 3",
                "/Volumes/DJI/TX02_MIC001_20250610_173550_orig.wav",
                "/private/raw/TX02_MIC001_20250610_173550_orig.wav",
                "sha256:test",
                1000,
                "2087-05-10T00:00:00+08:00",
                "2087-05-10T00:10:00+08:00",
                "imported",
            ),
        )
        conn.execute(
            """
            insert into sessions (
              session_id, date_key, started_at, ended_at, source,
              segment_count, active_speech_ms, first_segment_id,
              exclude_from_memory, created_at, updated_at
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "ses_test",
                "2087-05-10",
                "2087-05-10T00:00:00+08:00",
                "2087-05-10T00:00:01+08:00",
                "derived_from_segments",
                1,
                1000,
                "seg_test",
                0,
                "2087-05-10T00:10:00+08:00",
                "2087-05-10T00:10:00+08:00",
            ),
        )
        conn.execute(
            """
            insert into transcript_segments (
              segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms, text,
              language, speaker, evidence_id, confidence, asr_backend, model_name, model_version
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "seg_test",
                "aud_test",
                "chk_test",
                "ses_test",
                0,
                1000,
                "我要求音频和转写处理保持本地。",
                "zh",
                "self",
                "ev_test",
                0.99,
                "MockASRAdapter",
                "mock-asr",
                "test",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    llm = RecordingLLM()
    result = generate_daily_context(config=config, day="2087-05-10", llm=llm)

    assert result.summaries_created == 1
    assert result.memory_candidates_created == 1
    assert llm.received_segments == [
        {
            "segment_id": "seg_test",
            "speaker": "self",
            "start_ms": 0,
            "end_ms": 1000,
            "text": "我要求音频和转写处理保持本地。",
            "evidence_id": "ev_test",
        }
    ]
    assert "wav" not in str(llm.received_segments).lower()

    conn = connect(config.database_path)
    try:
        summaries = fetch_all(conn, "select day, summary, todos_json, facts_json, inferences_json from daily_summaries")
        formal_summaries = fetch_all(
            conn,
            """
            select summary_type, target_type, target_id, prompt_version, content_json
            from summaries
            where summary_type = 'daily'
            """,
        )
        candidates = fetch_all(
            conn,
            """
            select candidate_claim, claim_type, source_type, prompt_version,
                   evidence_refs_json, status, created_at, updated_at
            from memory_candidates
            """,
        )
        evidence_refs = fetch_all(
            conn,
            "select evidence_id, source_type, source_id, source_ref, owner_id, summary, quote, created_at from evidence_refs",
        )
    finally:
        conn.close()

    assert summaries[0]["day"] == "2087-05-10"
    assert "本地上下文系统" in summaries[0]["summary"]
    assert json.loads(summaries[0]["inferences_json"]) == [
        {
            "type": "inference",
            "text": "用户关注可追溯证据链",
            "confidence": 0.5,
        }
    ]
    assert formal_summaries[0]["target_type"] == "date_key"
    assert formal_summaries[0]["target_id"] == "2087-05-10"
    assert formal_summaries[0]["prompt_version"] == "llm_port.daily_summary.v1"
    content = json.loads(str(formal_summaries[0]["content_json"]))
    assert content["schema_version"] == "daily_summary.v1"
    assert content["date_key"] == "2087-05-10"
    assert content["headline"] == "今天讨论了本地上下文系统。"
    assert content["todos_rollup"] == [
        {"text": "音频和转写处理保持本地", "owner": "self", "session_id": "ses_test", "evidence_refs": ["ev_test"]}
    ]
    assert candidates[0]["claim_type"] == "requirement"
    assert candidates[0]["source_type"] == "llm_daily_context"
    assert candidates[0]["prompt_version"] == "llm_port.candidate_extraction.v1"
    assert candidates[0]["status"] == "pending_review"
    assert candidates[0]["created_at"]
    assert candidates[0]["updated_at"]
    assert "ev_test" in candidates[0]["evidence_refs_json"]
    assert evidence_refs == [
        {
            "evidence_id": "ev_test",
            "source_type": "transcript_segment",
            "source_id": "seg_test",
            "source_ref": "seg_test",
            "owner_id": "did:key:local-owner",
            "summary": None,
            "quote": "我要求音频和转写处理保持本地。",
            "created_at": evidence_refs[0]["created_at"],
        }
    ]
    assert evidence_refs[0]["created_at"]


def test_generate_daily_context_accepts_llm_evidence_id_refs(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_transcript(config.database_path)

    result = generate_daily_context(config=config, day="2087-05-10", llm=EvidenceIdLLM())

    assert result.memory_candidates_created == 1
    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select evidence_refs_json from memory_candidates")
    finally:
        conn.close()
    assert json.loads(candidates[0]["evidence_refs_json"]) == ["ev_test"]


def test_generate_daily_context_accepts_evidence_id_refs_in_decision_rollup(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_transcript(config.database_path)

    generate_daily_context(config=config, day="2087-05-10", llm=DecisionEvidenceIdLLM())

    conn = connect(config.database_path)
    try:
        summaries = fetch_all(
            conn,
            """
            select content_json
            from summaries
            where summary_type = 'daily'
            """,
        )
    finally:
        conn.close()

    content = json.loads(str(summaries[0]["content_json"]))
    assert content["decisions_rollup"] == [
        {
            "text": "系统采用本地优先的音频处理边界。",
            "session_id": "ses_test",
            "evidence_refs": ["ev_test"],
        }
    ]


def test_generate_daily_context_omits_speaker_labels_when_disabled(tmp_path: Path) -> None:
    config = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        send_speaker_labels=False,
    )
    _insert_transcript(config.database_path)

    llm = RecordingLLM()
    generate_daily_context(config=config, day="2087-05-10", llm=llm)

    assert llm.received_segments == [
        {
            "segment_id": "seg_test",
            "start_ms": 0,
            "end_ms": 1000,
            "text": "我要求音频和转写处理保持本地。",
            "evidence_id": "ev_test",
        }
    ]


def test_generate_daily_context_skips_sessions_excluded_from_memory(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_excluded_session_transcript(config.database_path)

    llm = RecordingLLM()
    result = generate_daily_context(config=config, day="2087-05-10", llm=llm)

    assert result.summaries_created == 0
    assert result.memory_candidates_created == 0
    assert llm.received_segments == []


def test_generate_daily_context_selects_segments_by_session_date_key(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_audio_and_transcript(
        config.database_path,
        audio_file_id="aud_cross_midnight",
        segment_id="seg_cross_midnight",
        evidence_id="ev_cross_midnight",
        recorded_at="2087-05-09T23:50:00+08:00",
        text="跨午夜会话应该归入会话自己的日期。",
        session_id="ses_cross_midnight",
        session_date_key="2087-05-10",
    )

    result = generate_daily_context(config=config, day="2087-05-10", llm=EvidenceIdLLM())

    assert result.summaries_created == 1
    assert result.memory_candidates_created == 1
    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select date_key, evidence_refs_json from memory_candidates")
    finally:
        conn.close()
    assert candidates[0]["date_key"] == "2087-05-10"
    assert json.loads(candidates[0]["evidence_refs_json"])[0] == "ev_cross_midnight"


def test_generate_daily_context_rejects_unknown_llm_evidence_refs_without_side_effects(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_transcript(config.database_path)

    try:
        generate_daily_context(config=config, day="2087-05-10", llm=UnknownEvidenceLLM())
    except ValueError as exc:
        assert "unknown evidence_id: ev_missing" in str(exc)
    else:
        raise AssertionError("unknown LLM evidence reference was accepted")

    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select candidate_id from memory_candidates")
        summaries = fetch_all(conn, "select summary_id from summaries")
        legacy_summaries = fetch_all(conn, "select day from daily_summaries")
    finally:
        conn.close()
    assert candidates == []
    assert summaries == []
    assert legacy_summaries == []


def test_generate_daily_context_rejects_segment_id_llm_refs_without_side_effects(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_transcript(config.database_path)

    try:
        generate_daily_context(config=config, day="2087-05-10", llm=SegmentIdRefLLM())
    except ValueError as exc:
        assert "unknown evidence_id: seg_test" in str(exc)
    else:
        raise AssertionError("segment_id LLM reference was accepted")

    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select candidate_id from memory_candidates")
        summaries = fetch_all(conn, "select summary_id from summaries")
        legacy_summaries = fetch_all(conn, "select day from daily_summaries")
    finally:
        conn.close()
    assert candidates == []
    assert summaries == []
    assert legacy_summaries == []


def test_generate_daily_context_rejects_structured_inference_without_confidence(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_transcript(config.database_path)

    try:
        generate_daily_context(config=config, day="2087-05-10", llm=MissingInferenceConfidenceLLM())
    except ValueError as exc:
        assert "LLM inference missing confidence" in str(exc)
    else:
        raise AssertionError("structured inference without confidence was accepted")

    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select candidate_id from memory_candidates")
        summaries = fetch_all(conn, "select summary_id from summaries")
        legacy_summaries = fetch_all(conn, "select day from daily_summaries")
    finally:
        conn.close()
    assert candidates == []
    assert summaries == []
    assert legacy_summaries == []


def test_generate_daily_context_rejects_non_inference_structured_inference(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_transcript(config.database_path)

    try:
        generate_daily_context(config=config, day="2087-05-10", llm=NonInferenceTypeLLM())
    except ValueError as exc:
        assert "LLM inference type" in str(exc)
    else:
        raise AssertionError("structured inference with non-inference type was accepted")

    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select candidate_id from memory_candidates")
        summaries = fetch_all(conn, "select summary_id from summaries")
        legacy_summaries = fetch_all(conn, "select day from daily_summaries")
    finally:
        conn.close()
    assert candidates == []
    assert summaries == []
    assert legacy_summaries == []


def test_generate_daily_context_mints_evidence_refs_before_candidate_extraction(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_transcript(config.database_path)

    result = generate_daily_context(config=config, day="2087-05-10", llm=SummaryOnlyLLM())

    assert result.summaries_created == 1
    assert result.memory_candidates_created == 0
    conn = connect(config.database_path)
    try:
        evidence_refs = fetch_all(
            conn,
            """
            select evidence_id, source_type, source_id, source_ref, owner_id, quote
            from evidence_refs
            """,
        )
    finally:
        conn.close()
    assert evidence_refs == [
        {
            "evidence_id": "ev_test",
            "source_type": "transcript_segment",
            "source_id": "seg_test",
            "source_ref": "seg_test",
            "owner_id": "did:key:local-owner",
            "quote": "我要求音频和转写处理保持本地。",
        }
    ]


def test_generate_daily_context_includes_unmatched_todo_with_empty_evidence(tmp_path: Path) -> None:
    # A paraphrased daily todo with no verbatim segment match must NOT crash daily
    # generation; it is included with empty evidence_refs (§37.4 allows empty refs).
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_transcript(config.database_path)

    result = generate_daily_context(config=config, day="2087-05-10", llm=UnmatchedTodoLLM())

    assert result.summaries_created == 1
    conn = connect(config.database_path)
    try:
        content = json.loads(
            fetch_all(
                conn,
                "select content_json from summaries where summary_type = 'daily'",
            )[0]["content_json"]
        )
    finally:
        conn.close()
    todos = content["todos_rollup"]
    assert todos == [
        {"text": "这个待办没有对应的转写证据", "owner": "self", "session_id": None, "evidence_refs": []}
    ]


def test_generate_daily_context_merges_duplicate_candidates_within_day(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_transcript(config.database_path)
    _insert_transcript_segment(
        config.database_path,
        segment_id="seg_test_002",
        evidence_id="ev_test_002",
        text="我再次要求音频和转写处理保持本地。",
    )

    result = generate_daily_context(config=config, day="2087-05-10", llm=DuplicateDailyCandidateLLM())

    assert result.memory_candidates_created == 1
    conn = connect(config.database_path)
    try:
        candidates = fetch_all(
            conn,
            "select candidate_claim, claim_type, confidence, evidence_refs_json, status from memory_candidates",
        )
    finally:
        conn.close()
    assert len(candidates) == 1
    assert candidates[0]["candidate_claim"] == "用户要求音频和转写处理保持本地。"
    assert candidates[0]["claim_type"] == "requirement"
    assert candidates[0]["confidence"] == 0.9
    assert candidates[0]["status"] == "pending_review"
    assert json.loads(candidates[0]["evidence_refs_json"]) == ["ev_test", "ev_test_002"]


def test_generate_daily_context_does_not_merge_same_claim_for_different_subjects(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_transcript(config.database_path)
    _insert_transcript_segment(
        config.database_path,
        segment_id="seg_test_002",
        evidence_id="ev_test_002",
        text="另一个项目也必须保持音频本地处理。",
    )

    result = generate_daily_context(config=config, day="2087-05-10", llm=SameClaimDifferentSubjectLLM())

    assert result.memory_candidates_created == 2
    conn = connect(config.database_path)
    try:
        candidates = fetch_all(
            conn,
            """
            select subject_json, candidate_claim, confidence, evidence_refs_json, status
            from memory_candidates
            order by subject_json
            """,
        )
    finally:
        conn.close()
    assert [json.loads(row["subject_json"])["id"] for row in candidates] == ["project_alpha", "project_beta"]
    assert [row["candidate_claim"] for row in candidates] == [
        "必须保持音频本地处理。",
        "必须保持音频本地处理。",
    ]
    assert [row["confidence"] for row in candidates] == [0.8, 0.9]
    assert [row["status"] for row in candidates] == ["pending_review", "pending_review"]
    assert [json.loads(row["evidence_refs_json"])[0] for row in candidates] == [
        "ev_test",
        "ev_test_002",
    ]


def test_generate_daily_context_marks_cross_day_duplicates_possible_duplicate(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_transcript(config.database_path)
    generate_daily_context(config=config, day="2087-05-10", llm=EvidenceIdLLM())
    _insert_audio_and_transcript(
        config.database_path,
        audio_file_id="aud_test_002",
        segment_id="seg_test_002",
        evidence_id="ev_test_002",
        recorded_at="2087-05-11T00:00:00+08:00",
        text="我要求音频和转写处理保持本地。",
    )

    result = generate_daily_context(config=config, day="2087-05-11", llm=EvidenceIdLLM())

    assert result.memory_candidates_created == 1
    conn = connect(config.database_path)
    try:
        candidates = fetch_all(
            conn,
            """
            select date_key, candidate_claim, status
            from memory_candidates
            order by date_key
            """,
        )
    finally:
        conn.close()
    assert [(row["date_key"], row["status"]) for row in candidates] == [
        ("2087-05-10", "pending_review"),
        ("2087-05-11", "possible_duplicate"),
    ]


def _insert_transcript(database_path: Path) -> None:
    conn = connect(database_path)
    try:
        initialize(conn)
        conn.execute(
            """
            insert into audio_files (
              audio_file_id, source_device, source_path, local_raw_path, sha256,
              duration_ms, recorded_at, imported_at, status
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "aud_test",
                "DJI Mic 3",
                "/Volumes/DJI/TX02_MIC001_20250610_173550_orig.wav",
                "/private/raw/TX02_MIC001_20250610_173550_orig.wav",
                "sha256:test",
                1000,
                "2087-05-10T00:00:00+08:00",
                "2087-05-10T00:10:00+08:00",
                "imported",
            ),
        )
        conn.execute(
            """
            insert into sessions (
              session_id, date_key, started_at, ended_at, source,
              segment_count, active_speech_ms, first_segment_id,
              exclude_from_memory, created_at, updated_at
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "ses_test",
                "2087-05-10",
                "2087-05-10T00:00:00+08:00",
                "2087-05-10T00:00:01+08:00",
                "derived_from_segments",
                1,
                1000,
                "seg_test",
                0,
                "2087-05-10T00:10:00+08:00",
                "2087-05-10T00:10:00+08:00",
            ),
        )
        conn.execute(
            """
            insert into transcript_segments (
              segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms, text,
              language, speaker, evidence_id, confidence, asr_backend, model_name, model_version
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "seg_test",
                "aud_test",
                "chk_test",
                "ses_test",
                0,
                1000,
                "我要求音频和转写处理保持本地。",
                "zh",
                "self",
                "ev_test",
                0.99,
                "MockASRAdapter",
                "mock-asr",
                "test",
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _insert_audio_and_transcript(
    database_path: Path,
    *,
    audio_file_id: str,
    segment_id: str,
    evidence_id: str,
    recorded_at: str,
    text: str,
    session_id: str | None = None,
    session_date_key: str | None = None,
) -> None:
    conn = connect(database_path)
    try:
        initialize(conn)
        conn.execute(
            """
            insert into audio_files (
              audio_file_id, source_device, source_path, local_raw_path, sha256,
              duration_ms, recorded_at, imported_at, status
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                audio_file_id,
                "DJI Mic 3",
                f"/Volumes/DJI/{audio_file_id}.wav",
                f"/private/raw/{audio_file_id}.wav",
                f"sha256:{audio_file_id}",
                1000,
                recorded_at,
                recorded_at,
                "imported",
            ),
        )
        conn.execute(
            """
            insert into sessions (
              session_id, date_key, started_at, ended_at, source,
              segment_count, active_speech_ms, first_segment_id,
              exclude_from_memory, created_at, updated_at
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id or f"ses_{segment_id}",
                session_date_key or recorded_at[:10],
                recorded_at,
                recorded_at,
                "derived_from_segments",
                1,
                1000,
                segment_id,
                0,
                recorded_at,
                recorded_at,
            ),
        )
        conn.execute(
            """
            insert into transcript_segments (
              segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms, text,
              language, speaker, evidence_id, confidence, asr_backend, model_name, model_version
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                segment_id,
                audio_file_id,
                f"chk_{segment_id}",
                session_id or f"ses_{segment_id}",
                0,
                1000,
                text,
                "zh",
                "self",
                evidence_id,
                0.99,
                "MockASRAdapter",
                "mock-asr",
                "test",
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _insert_excluded_session_transcript(database_path: Path) -> None:
    conn = connect(database_path)
    try:
        initialize(conn)
        conn.execute(
            """
            insert into audio_files (
              audio_file_id, source_device, source_path, local_raw_path, sha256,
              duration_ms, recorded_at, imported_at, status
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "aud_excluded",
                "DJI Mic 3",
                "/Volumes/DJI/excluded.wav",
                "/private/raw/excluded.wav",
                "sha256:excluded",
                1000,
                "2087-05-10T00:00:00+08:00",
                "2087-05-10T00:10:00+08:00",
                "imported",
            ),
        )
        conn.execute(
            """
            insert into sessions (
              session_id, date_key, started_at, ended_at, source,
              segment_count, active_speech_ms, first_segment_id,
              exclude_from_memory, created_at, updated_at
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "ses_excluded",
                "2087-05-10",
                "2087-05-10T08:00:00+08:00",
                "2087-05-10T08:10:00+08:00",
                "derived_from_segments",
                1,
                1000,
                "seg_excluded",
                1,
                "2087-05-10T09:00:00+08:00",
                "2087-05-10T09:00:00+08:00",
            ),
        )
        conn.execute(
            """
            insert into transcript_segments (
              segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms, text,
              language, speaker, evidence_id, confidence, asr_backend, model_name, model_version
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "seg_excluded",
                "aud_excluded",
                "chk_excluded",
                "ses_excluded",
                0,
                1000,
                "这段对话不应进入长期记忆。",
                "zh",
                "self",
                "ev_excluded",
                0.99,
                "MockASRAdapter",
                "mock-asr",
                "test",
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _insert_transcript_segment(database_path: Path, *, segment_id: str, evidence_id: str, text: str) -> None:
    conn = connect(database_path)
    try:
        initialize(conn)
        conn.execute(
            """
            insert into transcript_segments (
              segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms, text,
              language, speaker, evidence_id, confidence, asr_backend, model_name, model_version
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                segment_id,
                "aud_test",
                f"chk_{segment_id}",
                "ses_test",
                1000,
                2000,
                text,
                "zh",
                "self",
                evidence_id,
                0.98,
                "MockASRAdapter",
                "mock-asr",
                "test",
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _seed_daily_fixture(database_path) -> None:
    conn = connect(database_path)
    try:
        initialize(conn)
        conn.execute(
            """
            insert into audio_files (
              audio_file_id, source_device, source_path, local_raw_path, sha256,
              duration_ms, recorded_at, imported_at, status
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("aud_d", "DJI Mic 3", "/src/d.wav", "/raw/d.wav", "sha256:d", 5000,
             "2087-05-10T00:00:00+08:00", "2087-05-10T00:10:00+08:00", "imported"),
        )
        conn.execute(
            """
            insert into sessions (
              session_id, date_key, started_at, ended_at, source,
              segment_count, active_speech_ms, first_segment_id, exclude_from_memory, created_at, updated_at
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("ses_d", "2087-05-10", "2087-05-10T00:00:00+08:00", "2087-05-10T00:00:01+08:00",
             "derived_from_segments", 1, 1000, "seg_d", 0, "2087-05-10T00:10:00+08:00", "2087-05-10T00:10:00+08:00"),
        )
        conn.execute(
            """
            insert into transcript_segments (
              segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms, text,
              language, speaker, speaker_cluster_id, evidence_id, confidence, asr_backend, model_name, model_version
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("seg_d", "aud_d", "chk_d", "ses_d", 0, 1000, "我要求音频和转写处理保持本地。",
             "zh", "self", "self", "ev_d", 0.99, "MockASRAdapter", "mock-asr", "test"),
        )
        conn.commit()
    finally:
        conn.close()


def test_generate_daily_context_is_idempotent_and_populates_report_metrics(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _seed_daily_fixture(config.database_path)
    llm = RuleBasedLLMAdapter()

    generate_daily_context(config=config, day="2087-05-10", llm=llm)
    conn = connect(config.database_path)
    try:
        first = fetch_all(conn, "select count(*) as c from memory_candidates")[0]["c"]
    finally:
        conn.close()

    # Re-running daily generation (as the confirm workflow does) must not duplicate
    # same-day candidates (§37.2).
    generate_daily_context(config=config, day="2087-05-10", llm=llm)
    generate_daily_context(config=config, day="2087-05-10", llm=llm)

    conn = connect(config.database_path)
    try:
        again = fetch_all(conn, "select count(*) as c from memory_candidates")[0]["c"]
        report = fetch_all(
            conn,
            "select total_recorded_ms, active_speech_ms, self_speech_ms, others_speech_ms, generated_at "
            "from daily_reports where date_key = '2087-05-10'",
        )[0]
    finally:
        conn.close()

    assert again == first  # idempotent
    # §27.1 statistics columns are populated, not left at 0/NULL.
    assert report["total_recorded_ms"] == 5000
    assert report["active_speech_ms"] == 1000
    assert report["self_speech_ms"] == 1000
    assert report["others_speech_ms"] == 0
    assert report["generated_at"]
