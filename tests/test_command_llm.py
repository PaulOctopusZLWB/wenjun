# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import json
import stat
from pathlib import Path

from personal_context_node.adapters.llm.command import CommandLLMAdapter
from personal_context_node.core.ports.errors import RetryablePortError, TerminalPortError


def test_command_llm_adapter_sends_text_only_and_parses_context(tmp_path: Path) -> None:
    capture = tmp_path / "input.json"
    script = tmp_path / "fake_llm.py"
    script.write_text(
        f"""
import json
import sys
payload = json.loads(sys.stdin.read())
open({str(capture)!r}, "w").write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
print(json.dumps({{
  "summary": "命令式 LLM 摘要",
  "todos": ["继续接入真实模型"],
  "facts": ["音频本地处理"],
  "inferences": ["关注证据链"],
  "memory_candidates": [
    {{
      "candidate_claim": "用户要求音频本地处理。",
      "claim_type": "requirement",
      "confidence": 0.9,
      "evidence_source_ids": ["seg_1"]
    }}
  ]
}}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    context = adapter.generate_daily_context(
        day="2087-05-10",
        transcript_segments=[
            {
                "segment_id": "seg_1",
                "speaker": "self",
                "start_ms": 0,
                "end_ms": 1000,
                "text": "音频必须本地处理。",
                "evidence_id": "ev_1",
            }
        ],
    )

    assert context.summary == "命令式 LLM 摘要"
    assert context.memory_candidates[0].evidence_source_ids == ["seg_1"]
    sent = json.loads(capture.read_text(encoding="utf-8"))
    assert sent["day"] == "2087-05-10"
    assert "local_raw_path" not in json.dumps(sent)
    assert ".wav" not in json.dumps(sent).lower()


def test_command_llm_adapter_strips_raw_audio_paths_from_input(tmp_path: Path) -> None:
    capture = tmp_path / "input.json"
    script = tmp_path / "fake_llm.py"
    script.write_text(
        f"""
import json
import sys
payload = json.loads(sys.stdin.read())
open({str(capture)!r}, "w").write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
print(json.dumps({{
  "summary": "命令式 LLM 摘要",
  "todos": [],
  "facts": [],
  "inferences": [],
  "memory_candidates": []
}}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    adapter.generate_daily_context(
        day="2087-05-10",
        transcript_segments=[
            {
                "segment_id": "seg_1",
                "evidence_id": "ev_1",
                "text": "音频必须本地处理。",
                "local_raw_path": "/private/audio/TX02_MIC001_20250610_173550_orig.wav",
                "raw_audio_path": "/private/audio/raw.wav",
                "audio_path": "/private/audio/work.wav",
                "metadata": {
                    "source_path": "/Volumes/DJI/TX02_MIC001_20250610_173550_orig.wav",
                    "nested": {"work_audio_path": "/private/work/chk_1.wav"},
                    "note": "copied from /private/audio/hidden.wav",
                },
            }
        ],
    )

    sent = json.loads(capture.read_text(encoding="utf-8"))
    serialized = json.dumps(sent, ensure_ascii=False)
    assert "raw_audio_path" not in serialized
    assert "local_raw_path" not in serialized
    assert "audio_path" not in serialized
    assert "source_path" not in serialized
    assert "work_audio_path" not in serialized
    assert ".wav" not in serialized.lower()


def test_command_llm_adapter_accepts_design_evidence_refs_field(tmp_path: Path) -> None:
    script = tmp_path / "fake_llm.py"
    script.write_text(
        """
import json
print(json.dumps({
  "summary": "命令式 LLM 摘要",
  "todos": [],
  "facts": [],
  "inferences": [],
  "memory_candidates": [
    {
      "candidate_claim": "用户要求音频本地处理。",
      "claim_type": "requirement",
      "subject": {"type": "project", "id": "project_audio", "label": "Audio Project"},
      "confidence": 0.9,
      "evidence_refs": ["ev_1"]
    }
  ]
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    context = adapter.generate_daily_context(day="2087-05-10", transcript_segments=[])

    assert context.memory_candidates[0].evidence_source_ids == ["ev_1"]
    assert context.memory_candidates[0].subject == {
        "type": "project",
        "id": "project_audio",
        "label": "Audio Project",
    }


def test_command_llm_adapter_preserves_structured_inferences(tmp_path: Path) -> None:
    script = tmp_path / "fake_llm.py"
    script.write_text(
        """
import json
print(json.dumps({
  "summary": "命令式 LLM 摘要",
  "todos": [],
  "facts": [],
  "inferences": [{"type": "inference", "text": "用户关注证据链", "confidence": 0.72}],
  "memory_candidates": []
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    context = adapter.generate_daily_context(day="2087-05-10", transcript_segments=[])

    assert context.inferences == [{"type": "inference", "text": "用户关注证据链", "confidence": 0.72}]


def test_command_llm_adapter_rejects_non_inference_structured_inference(tmp_path: Path) -> None:
    script = tmp_path / "bad_inference_type.py"
    script.write_text(
        """
import json
print(json.dumps({
  "summary": "bad",
  "todos": [],
  "facts": [],
  "inferences": [{"type": "fact", "text": "用户关注证据链", "confidence": 0.72}],
  "memory_candidates": []
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    try:
        adapter.generate_daily_context(day="2087-05-10", transcript_segments=[])
    except TerminalPortError as exc:
        assert "inference type" in str(exc)
    else:
        raise AssertionError("CommandLLMAdapter accepted a structured inference with non-inference type")


def test_command_llm_adapter_generates_session_summary(tmp_path: Path) -> None:
    capture = tmp_path / "session_input.json"
    script = tmp_path / "fake_session_llm.py"
    script.write_text(
        f"""
import json
import sys
payload = json.loads(sys.stdin.read())
open({str(capture)!r}, "w").write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
first = payload["transcript_segments"][0]["evidence_id"]
print(json.dumps({{
  "headline": "命令式 session headline",
  "summary": "命令式 session summary",
  "topics": ["asr"],
  "decisions": [{{"text": "继续本地 ASR", "evidence_refs": [first]}}],
  "todos": [{{"text": "完成 smoke test", "owner": "self", "evidence_refs": [first]}}],
  "open_questions": ["是否需要备选模型"]
}}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    summary = adapter.generate_session_summary(
        session_id="ses_1",
        transcript_segments=[
            {
                "segment_id": "seg_1",
                "speaker": "self",
                "start_ms": 0,
                "end_ms": 1000,
                "text": "继续本地 ASR。",
                "evidence_id": "ev_1",
                "local_raw_path": "/private/audio/TX02_MIC001_20250610_173550_orig.wav",
                "metadata": {
                    "raw_audio_path": "/private/audio/raw.wav",
                    "nested": {"source_path": "/Volumes/DJI/TX02_MIC001_20250610_173550_orig.wav"},
                },
            }
        ],
    )

    assert summary.session_id == "ses_1"
    assert summary.headline == "命令式 session headline"
    assert summary.summary == "命令式 session summary"
    assert summary.topics == ["asr"]
    assert summary.decisions[0].text == "继续本地 ASR"
    assert summary.decisions[0].evidence_refs == ["ev_1"]
    assert summary.todos[0].text == "完成 smoke test"
    assert summary.todos[0].owner == "self"
    assert summary.todos[0].evidence_refs == ["ev_1"]
    assert summary.open_questions == ["是否需要备选模型"]
    sent = json.loads(capture.read_text(encoding="utf-8"))
    assert sent["task"] == "session_summary"
    assert sent["session_id"] == "ses_1"
    serialized = json.dumps(sent, ensure_ascii=False)
    assert "local_raw_path" not in serialized
    assert "raw_audio_path" not in serialized
    assert "source_path" not in serialized
    assert ".wav" not in serialized.lower()


def test_command_llm_adapter_sends_prompt_in_session_payload(tmp_path: Path) -> None:
    capture = tmp_path / "session_input.json"
    script = tmp_path / "prompt_session_llm.py"
    script.write_text(
        f"""
import json
import sys
payload = json.loads(sys.stdin.read())
open({str(capture)!r}, "w").write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
print(json.dumps({{
  "headline": "h", "summary": "s", "topics": [],
  "decisions": [], "todos": [], "open_questions": []
}}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    adapter.generate_session_summary(
        session_id="ses_1",
        transcript_segments=[{"segment_id": "seg_1", "evidence_id": "ev_1", "text": "x"}],
        prompt="自定义会话提示词",
    )

    sent = json.loads(capture.read_text(encoding="utf-8"))
    assert sent["prompt"] == "自定义会话提示词"


def test_command_llm_adapter_omits_prompt_when_none(tmp_path: Path) -> None:
    capture = tmp_path / "session_input.json"
    script = tmp_path / "no_prompt_session_llm.py"
    script.write_text(
        f"""
import json
import sys
payload = json.loads(sys.stdin.read())
open({str(capture)!r}, "w").write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
print(json.dumps({{
  "headline": "h", "summary": "s", "topics": [],
  "decisions": [], "todos": [], "open_questions": []
}}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    adapter.generate_session_summary(
        session_id="ses_1",
        transcript_segments=[{"segment_id": "seg_1", "evidence_id": "ev_1", "text": "x"}],
    )

    sent = json.loads(capture.read_text(encoding="utf-8"))
    assert "prompt" not in sent


def test_command_llm_adapter_rejects_incomplete_session_summary(tmp_path: Path) -> None:
    script = tmp_path / "bad_session_llm.py"
    script.write_text(
        """
import json
print(json.dumps({
  "headline": "bad",
  "summary": "missing collections"
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    try:
        adapter.generate_session_summary(session_id="ses_1", transcript_segments=[])
    except TerminalPortError as exc:
        assert "topics" in str(exc)
    else:
        raise AssertionError("CommandLLMAdapter accepted an incomplete session summary")


def test_command_llm_adapter_reports_invalid_json(tmp_path: Path) -> None:
    script = tmp_path / "bad_llm.py"
    script.write_text("print('not json')", encoding="utf-8")
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    try:
        adapter.generate_daily_context(day="2087-05-10", transcript_segments=[])
    except TerminalPortError as exc:
        assert "invalid LLM JSON" in str(exc)
    else:
        raise AssertionError("CommandLLMAdapter accepted invalid JSON")


def test_command_llm_adapter_times_out_hung_command(tmp_path: Path) -> None:
    script = tmp_path / "hang_llm.py"
    script.write_text("import time\ntime.sleep(5)", encoding="utf-8")
    adapter = CommandLLMAdapter(command=["python3", str(script)], timeout_seconds=0.01)

    try:
        adapter.generate_daily_context(day="2087-05-10", transcript_segments=[])
    except RetryablePortError as exc:
        assert "timed out" in str(exc)
    else:
        raise AssertionError("CommandLLMAdapter did not time out a hung command")


def test_command_llm_adapter_reports_command_failure_as_retryable(tmp_path: Path) -> None:
    script = tmp_path / "failed_llm.py"
    script.write_text("import sys\nsys.stderr.write('rate limited')\nsys.exit(8)", encoding="utf-8")
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    try:
        adapter.generate_daily_context(day="2087-05-10", transcript_segments=[])
    except RetryablePortError as exc:
        assert "rate limited" in str(exc)
    else:
        raise AssertionError("CommandLLMAdapter accepted a failed command")


def test_command_llm_adapter_rejects_missing_candidate_fields(tmp_path: Path) -> None:
    script = tmp_path / "missing_candidate_field.py"
    script.write_text(
        """
import json
print(json.dumps({
  "summary": "bad",
  "todos": [],
  "facts": [],
  "inferences": [],
  "memory_candidates": [{"candidate_claim": "缺字段", "claim_type": "requirement"}]
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    try:
        adapter.generate_daily_context(day="2087-05-10", transcript_segments=[])
    except TerminalPortError as exc:
        assert "confidence" in str(exc)
    else:
        raise AssertionError("CommandLLMAdapter accepted an incomplete memory candidate")


def test_command_llm_adapter_rejects_missing_top_level_fields(tmp_path: Path) -> None:
    script = tmp_path / "missing_top_level.py"
    script.write_text(
        """
import json
print(json.dumps({
  "memory_candidates": []
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    try:
        adapter.generate_daily_context(day="2087-05-10", transcript_segments=[])
    except TerminalPortError as exc:
        assert "summary" in str(exc)
    else:
        raise AssertionError("CommandLLMAdapter accepted missing top-level LLM fields")


def test_command_llm_adapter_rejects_invalid_top_level_list_fields(tmp_path: Path) -> None:
    script = tmp_path / "bad_list_field.py"
    script.write_text(
        """
import json
print(json.dumps({
  "summary": "bad",
  "todos": "not-a-list",
  "facts": [],
  "inferences": [],
  "memory_candidates": []
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    try:
        adapter.generate_daily_context(day="2087-05-10", transcript_segments=[])
    except TerminalPortError as exc:
        assert "todos" in str(exc)
    else:
        raise AssertionError("CommandLLMAdapter accepted a non-list top-level field")


def test_command_llm_adapter_rejects_invalid_claim_type(tmp_path: Path) -> None:
    script = tmp_path / "invalid_claim_type.py"
    script.write_text(
        """
import json
print(json.dumps({
  "summary": "bad",
  "todos": [],
  "facts": [],
  "inferences": [],
  "memory_candidates": [{
    "candidate_claim": "非法类型",
    "claim_type": "secret",
    "confidence": 0.9,
    "evidence_source_ids": []
  }]
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    try:
        adapter.generate_daily_context(day="2087-05-10", transcript_segments=[])
    except TerminalPortError as exc:
        assert "claim_type" in str(exc)
    else:
        raise AssertionError("CommandLLMAdapter accepted an invalid claim_type")


def test_command_llm_adapter_rejects_empty_candidate_evidence_refs(tmp_path: Path) -> None:
    script = tmp_path / "empty_candidate_evidence.py"
    script.write_text(
        """
import json
print(json.dumps({
  "summary": "bad",
  "todos": [],
  "facts": [],
  "inferences": [],
  "memory_candidates": [{
    "candidate_claim": "缺少证据",
    "claim_type": "requirement",
    "confidence": 0.9,
    "evidence_refs": []
  }]
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    try:
        adapter.generate_daily_context(day="2087-05-10", transcript_segments=[])
    except TerminalPortError as exc:
        assert "evidence_refs" in str(exc)
    else:
        raise AssertionError("CommandLLMAdapter accepted a candidate without evidence refs")


def test_command_llm_adapter_rejects_blank_candidate_evidence_refs(tmp_path: Path) -> None:
    script = tmp_path / "blank_candidate_evidence.py"
    script.write_text(
        """
import json
print(json.dumps({
  "summary": "bad",
  "todos": [],
  "facts": [],
  "inferences": [],
  "memory_candidates": [{
    "candidate_claim": "空白证据",
    "claim_type": "requirement",
    "confidence": 0.9,
    "evidence_refs": [" "]
  }]
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    try:
        adapter.generate_daily_context(day="2087-05-10", transcript_segments=[])
    except TerminalPortError as exc:
        assert "evidence_refs" in str(exc)
    else:
        raise AssertionError("CommandLLMAdapter accepted a blank candidate evidence ref")


def test_command_llm_adapter_rejects_empty_candidate_subject_fields(tmp_path: Path) -> None:
    script = tmp_path / "empty_subject.py"
    script.write_text(
        """
import json
print(json.dumps({
  "summary": "bad",
  "todos": [],
  "facts": [],
  "inferences": [],
  "memory_candidates": [{
    "candidate_claim": "主体为空",
    "claim_type": "requirement",
    "subject": {"type": "project", "id": " ", "label": "Project"},
    "confidence": 0.9,
    "evidence_refs": ["ev_1"]
  }]
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    try:
        adapter.generate_daily_context(day="2087-05-10", transcript_segments=[])
    except TerminalPortError as exc:
        assert "subject id" in str(exc)
    else:
        raise AssertionError("CommandLLMAdapter accepted an empty subject id")


def test_command_llm_adapter_rejects_empty_session_decision_evidence_refs(tmp_path: Path) -> None:
    script = tmp_path / "empty_session_decision_evidence.py"
    script.write_text(
        """
import json
print(json.dumps({
  "headline": "bad",
  "summary": "bad",
  "topics": [],
  "decisions": [{"text": "缺少证据", "evidence_refs": []}],
  "todos": [],
  "open_questions": []
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    try:
        adapter.generate_session_summary(session_id="ses_1", transcript_segments=[])
    except TerminalPortError as exc:
        assert "evidence_refs" in str(exc)
    else:
        raise AssertionError("CommandLLMAdapter accepted a session decision without evidence refs")


def test_command_llm_adapter_parses_per_speaker_and_core_conclusions(tmp_path: Path) -> None:
    script = tmp_path / "per_speaker_llm.py"
    script.write_text(
        """
import json
print(json.dumps({
  "headline": "h",
  "summary": "s",
  "topics": [],
  "decisions": [],
  "todos": [],
  "open_questions": [],
  "core_conclusions": ["结论"],
  "per_speaker": [
    {
      "speaker_cluster_id": "spk_01",
      "viewpoints": [{"text": "观点", "evidence_refs": ["ev_1"]}],
      "sentiment": "积极",
      "stance": "支持",
      "latent_needs": ["更快"]
    }
  ]
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    summary = adapter.generate_session_summary(session_id="ses_1", transcript_segments=[])

    assert summary.core_conclusions == ["结论"]
    assert len(summary.per_speaker) == 1
    speaker = summary.per_speaker[0]
    assert speaker.speaker_cluster_id == "spk_01"
    assert speaker.sentiment == "积极"
    assert speaker.stance == "支持"
    assert speaker.latent_needs == ["更快"]
    assert len(speaker.viewpoints) == 1
    assert speaker.viewpoints[0].text == "观点"
    assert speaker.viewpoints[0].evidence_refs == ["ev_1"]


def test_command_llm_adapter_tolerates_per_speaker_dict_not_list(tmp_path: Path) -> None:
    script = tmp_path / "per_speaker_dict.py"
    script.write_text(
        """
import json
print(json.dumps({
  "headline": "h",
  "summary": "s",
  "topics": [],
  "decisions": [],
  "todos": [],
  "open_questions": [],
  "per_speaker": {"speaker_cluster_id": "spk_01"}
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    summary = adapter.generate_session_summary(session_id="ses_1", transcript_segments=[])

    assert summary.per_speaker == []
    assert summary.core_conclusions == []


def test_command_llm_adapter_tolerates_per_speaker_non_dict_item(tmp_path: Path) -> None:
    script = tmp_path / "per_speaker_non_dict_item.py"
    script.write_text(
        """
import json
print(json.dumps({
  "headline": "h",
  "summary": "s",
  "topics": [],
  "decisions": [],
  "todos": [],
  "open_questions": [],
  "per_speaker": ["not-a-dict"]
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    summary = adapter.generate_session_summary(session_id="ses_1", transcript_segments=[])

    assert summary.per_speaker == []


def test_command_llm_adapter_rejects_per_speaker_dict_missing_cluster_id(tmp_path: Path) -> None:
    script = tmp_path / "per_speaker_missing_cluster.py"
    script.write_text(
        """
import json
print(json.dumps({
  "headline": "h",
  "summary": "s",
  "topics": [],
  "decisions": [],
  "todos": [],
  "open_questions": [],
  "per_speaker": [{"viewpoints": [], "sentiment": "积极"}]
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    try:
        adapter.generate_session_summary(session_id="ses_1", transcript_segments=[])
    except TerminalPortError as exc:
        assert "speaker_cluster_id" in str(exc)
    else:
        raise AssertionError("CommandLLMAdapter accepted a per_speaker item without speaker_cluster_id")


def test_command_llm_adapter_logs_duration_and_usage_when_present(tmp_path: Path, caplog) -> None:
    script = tmp_path / "usage_llm.py"
    script.write_text(
        """
import json
print(json.dumps({
  "headline": "h",
  "summary": "s",
  "topics": [],
  "decisions": [],
  "todos": [],
  "open_questions": [],
  "usage": {"input_tokens": 123, "output_tokens": 45}
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    with caplog.at_level("INFO", logger="personal_context_node.adapters.llm.command"):
        summary = adapter.generate_session_summary(session_id="ses_1", transcript_segments=[])

    assert summary.headline == "h"
    records = [r.message for r in caplog.records if "llm_call" in r.message]
    assert len(records) == 1
    message = records[0]
    assert "task=session_summary" in message
    assert "outcome=ok" in message
    assert "input_tokens=123" in message
    assert "output_tokens=45" in message
    assert "duration_ms=" in message


def test_command_llm_adapter_logs_duration_without_usage(tmp_path: Path, caplog) -> None:
    script = tmp_path / "no_usage_llm.py"
    script.write_text(
        """
import json
print(json.dumps({
  "headline": "h",
  "summary": "s",
  "topics": [],
  "decisions": [],
  "todos": [],
  "open_questions": []
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    with caplog.at_level("INFO", logger="personal_context_node.adapters.llm.command"):
        adapter.generate_session_summary(session_id="ses_1", transcript_segments=[])

    records = [r.message for r in caplog.records if "llm_call" in r.message]
    assert len(records) == 1
    assert "input_tokens=None" in records[0]
    assert "output_tokens=None" in records[0]
    assert "outcome=ok" in records[0]


def test_command_llm_adapter_rejects_blank_session_todo_evidence_refs(tmp_path: Path) -> None:
    script = tmp_path / "blank_session_todo_evidence.py"
    script.write_text(
        """
import json
print(json.dumps({
  "headline": "bad",
  "summary": "bad",
  "topics": [],
  "decisions": [],
  "todos": [{"text": "缺少证据", "owner": "self", "evidence_refs": [" "]}],
  "open_questions": []
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    adapter = CommandLLMAdapter(command=["python3", str(script)])

    try:
        adapter.generate_session_summary(session_id="ses_1", transcript_segments=[])
    except TerminalPortError as exc:
        assert "evidence_refs" in str(exc)
    else:
        raise AssertionError("CommandLLMAdapter accepted a blank session todo evidence ref")
