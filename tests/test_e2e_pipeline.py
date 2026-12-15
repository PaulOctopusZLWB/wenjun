# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import wave
import json
from pathlib import Path

from personal_context_node.config import AppConfig
from personal_context_node.core.ports.llm import DailyContext, MemoryCandidateDraft, SessionSummary
from personal_context_node.pipeline import run_first_milestone
from personal_context_node.storage.sqlite import connect, fetch_all


class RecordingMilestoneLLM:
    def __init__(self) -> None:
        self.daily_segments: list[dict[str, object]] = []

    def generate_daily_context(self, *, day: str, transcript_segments: list[dict[str, object]]) -> DailyContext:
        self.daily_segments = transcript_segments
        return DailyContext(
            day=day,
            summary="subagent 模拟 LLM 日报",
            todos=[],
            facts=["subagent 只接收转写文本"],
            inferences=[],
            memory_candidates=[
                MemoryCandidateDraft(
                    candidate_claim="subagent 模拟生成的记忆候选。",
                    claim_type="observation",
                    confidence=0.88,
                    evidence_source_ids=[str(transcript_segments[0]["evidence_id"])],
                )
            ],
        )

    def generate_session_summary(self, *, session_id: str, transcript_segments: list[dict[str, object]], prompt: str | None = None) -> SessionSummary:
        raise AssertionError("first milestone should use daily LLM context only")


def _write_tiny_wav(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16_000)
        wav.writeframes(b"\0\1" * 16_000)


def test_first_milestone_runs_end_to_end_with_mock_adapters(tmp_path: Path) -> None:
    source_dir = tmp_path / "mounted_dji"
    source_wav = source_dir / "TX02_MIC001_20250610_173550_orig.wav"
    _write_tiny_wav(source_wav)

    config = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "PersonalContext",
        source_device="DJI Mic 3",
        owner_did="did:key:test-owner",
    )

    result = run_first_milestone(config=config, source_dir=source_dir, confirm_first_candidate=True)

    assert result.imported_files == 1
    assert result.transcript_segments >= 1
    assert result.memory_candidates >= 1
    assert result.signed_events >= 1

    db = connect(config.database_path)
    try:
        audio_files = fetch_all(db, "select source_device, sha256 from audio_files")
        segments = fetch_all(db, "select chunk_id, start_ms, end_ms, absolute_start_at, absolute_end_at from transcript_segments")
        candidates = fetch_all(db, "select status, evidence_refs_json, date_key, prompt_version from memory_candidates")
        evidence_refs = fetch_all(db, "select evidence_id, source_type, source_id, source_ref, quote from evidence_refs")
        events = fetch_all(db, "select event_type, owner_sequence, trust_status from signed_events")
    finally:
        db.close()

    assert audio_files == [{"source_device": "DJI Mic 3", "sha256": audio_files[0]["sha256"]}]
    assert segments[0] == {
        "chunk_id": segments[0]["chunk_id"],
        "start_ms": 0,
        "end_ms": 3000,
        "absolute_start_at": "2025-06-10T17:35:50+08:00",
        "absolute_end_at": "2025-06-10T17:35:53+08:00",
    }
    assert str(segments[0]["chunk_id"]).startswith("chk_")
    assert candidates[0]["status"] == "confirmed"
    assert candidates[0]["date_key"] == "2025-06-10"
    assert candidates[0]["prompt_version"] == "llm_port.candidate_extraction.v1"
    candidate_evidence_ids = json.loads(candidates[0]["evidence_refs_json"])
    assert candidate_evidence_ids == [evidence_refs[0]["evidence_id"]]
    assert evidence_refs == [
        {
            "evidence_id": evidence_refs[0]["evidence_id"],
            "source_type": "transcript_segment",
            "source_id": evidence_refs[0]["source_id"],
            "source_ref": evidence_refs[0]["source_id"],
            "quote": evidence_refs[0]["quote"],
        }
    ]
    assert evidence_refs[0]["evidence_id"].startswith("ev_seg_")
    assert evidence_refs[0]["source_id"].startswith("seg_")
    assert "需要生成本地上下文和记忆候选" in str(evidence_refs[0]["quote"])
    assert events == [{"event_type": "memory_card.created", "owner_sequence": 1, "trust_status": "trusted"}]

    daily_note = config.obsidian_vault / "10_Daily" / "2025-06-10.md"
    assert daily_note.exists()
    text = daily_note.read_text(encoding="utf-8")
    assert "# 2025-06-10 Daily Context" in text
    assert "## Memory Candidates" in text
    assert "TX02_MIC001_20250610_173550_orig.wav" in text


def test_first_milestone_uses_injected_llm_subagent_for_e2e(tmp_path: Path) -> None:
    source_dir = tmp_path / "mounted_dji"
    _write_tiny_wav(source_dir / "TX02_MIC001_20250610_173550_orig.wav")
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "PersonalContext")
    llm = RecordingMilestoneLLM()

    result = run_first_milestone(
        config=config,
        source_dir=source_dir,
        confirm_first_candidate=True,
        llm=llm,
    )

    assert result.memory_candidates == 1
    assert llm.daily_segments
    assert "wav" not in json.dumps(llm.daily_segments, ensure_ascii=False).lower()

    db = connect(config.database_path)
    try:
        candidates = fetch_all(db, "select candidate_claim, source_type, prompt_version, status from memory_candidates")
        summaries = fetch_all(db, "select content_json from summaries where summary_type = 'daily'")
    finally:
        db.close()

    assert candidates == [
        {
            "candidate_claim": "subagent 模拟生成的记忆候选。",
            "source_type": "llm_daily_context",
            "prompt_version": "llm_port.candidate_extraction.v1",
            "status": "confirmed",
        }
    ]
    assert "subagent 模拟 LLM 日报" in summaries[0]["content_json"]


def test_first_milestone_mock_transcript_comes_from_fixture(tmp_path: Path) -> None:
    fixture_path = Path("src/personal_context_node/fixtures/mock_first_milestone_transcript.json")
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    source_dir = tmp_path / "mounted_dji"
    _write_tiny_wav(source_dir / "TX02_MIC001_20250610_173550_orig.wav")
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "PersonalContext")

    run_first_milestone(config=config, source_dir=source_dir)

    db = connect(config.database_path)
    try:
        rows = fetch_all(db, "select text, language, speaker, start_ms, end_ms from transcript_segments")
    finally:
        db.close()

    expected = fixture["segments"][0]
    assert rows == [
        {
            "text": expected["text_template"].format(index=1),
            "language": expected["language"],
            "speaker": expected["speaker"],
            "start_ms": expected["start_ms"],
            "end_ms": expected["end_ms"],
        }
    ]


def test_first_milestone_default_mock_keeps_one_candidate_per_recording_without_exposing_audio_names(tmp_path: Path) -> None:
    source_dir = tmp_path / "mounted_dji"
    _write_tiny_wav(source_dir / "TX02_MIC001_20250610_173550_orig.wav")
    _write_tiny_wav(source_dir / "TX02_MIC002_20250610_174010_orig.wav")
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "PersonalContext")

    result = run_first_milestone(config=config, source_dir=source_dir, confirm_first_candidate=False)

    assert result.imported_files == 2
    assert result.transcript_segments == 2
    assert result.memory_candidates == 2

    db = connect(config.database_path)
    try:
        rows = fetch_all(db, "select candidate_claim, evidence_refs_json from memory_candidates order by candidate_claim")
    finally:
        db.close()

    assert len(rows) == 2
    assert rows[0]["candidate_claim"] != rows[1]["candidate_claim"]
    assert ".wav" not in json.dumps(rows, ensure_ascii=False).lower()
