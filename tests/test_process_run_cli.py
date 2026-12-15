# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import math
import wave
from pathlib import Path

from typer.testing import CliRunner

from personal_context_node.adapters.asr.mock import MockASRAdapter
from personal_context_node.adapters.vad.energy import EnergyVadAdapter
from personal_context_node.cli import app
from personal_context_node.config import AppConfig
from personal_context_node.pipeline import run_first_milestone
from personal_context_node.process_runner import process_once
from personal_context_node.storage.sqlite import connect, fetch_all


def test_process_run_cli_advances_vad_task(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _write_voice_wav(source / "TX02_MIC001_20250610_173550_orig.wav")
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    run_first_milestone(config=config, source_dir=source, confirm_first_candidate=False)

    result = CliRunner().invoke(
        app,
        [
            "process-run",
            "--data-dir",
            str(config.data_dir),
            "--obsidian-vault",
            str(config.obsidian_vault),
            "--vad-threshold",
            "0.05",
            "--max-chunk-ms",
            "1000",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "task_type=vad" in result.output
    assert "status=succeeded" in result.output

    conn = connect(config.database_path)
    try:
        job_rows = fetch_all(conn, "select run_id from job_runs where job_name = 'process-run'")
        task_rows = fetch_all(conn, "select claimed_by_run_id from tasks where task_type = 'vad'")
    finally:
        conn.close()

    assert len(job_rows) == 1
    assert task_rows == [{"claimed_by_run_id": job_rows[0]["run_id"]}]


def test_process_run_group_cli_advances_vad_task(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _write_voice_wav(source / "TX02_MIC001_20250610_173550_orig.wav")
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    run_first_milestone(config=config, source_dir=source, confirm_first_candidate=False)

    result = CliRunner().invoke(
        app,
        [
            "process",
            "run",
            "--data-dir",
            str(config.data_dir),
            "--obsidian-vault",
            str(config.obsidian_vault),
            "--vad-threshold",
            "0.05",
            "--max-chunk-ms",
            "1000",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "task_type=vad" in result.output
    assert "status=succeeded" in result.output


def test_process_run_group_cli_accepts_explicit_mock_flag(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _write_voice_wav(source / "TX02_MIC001_20250610_173550_orig.wav")
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    run_first_milestone(config=config, source_dir=source, confirm_first_candidate=False)

    result = CliRunner().invoke(
        app,
        [
            "process",
            "run",
            "--mock",
            "--data-dir",
            str(config.data_dir),
            "--obsidian-vault",
            str(config.obsidian_vault),
            "--vad-threshold",
            "0.05",
            "--max-chunk-ms",
            "1000",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "task_type=vad" in result.output
    assert "status=succeeded" in result.output


def test_process_run_group_cli_dry_run_reports_next_task_without_mutating_state(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _write_voice_wav(source / "TX02_MIC001_20250610_173550_orig.wav")
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    run_first_milestone(config=config, source_dir=source, confirm_first_candidate=False)

    result = CliRunner().invoke(
        app,
        [
            "process",
            "run",
            "--dry-run",
            "--data-dir",
            str(config.data_dir),
            "--obsidian-vault",
            str(config.obsidian_vault),
        ],
    )

    assert result.exit_code == 0, result.output
    assert "task_type=vad" in result.output
    assert "status=dry_run" in result.output

    conn = connect(config.database_path)
    try:
        job_rows = fetch_all(conn, "select run_id from job_runs where job_name = 'process-run'")
        task_rows = fetch_all(
            conn,
            "select status, attempt_count, claimed_by_run_id from tasks where task_type = 'vad'",
        )
    finally:
        conn.close()

    assert job_rows == []
    assert task_rows == [{"status": "pending", "attempt_count": 0, "claimed_by_run_id": None}]


def test_process_run_group_mock_flag_overrides_vad_asr_and_llm_config(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _write_voice_wav(source / "TX02_MIC001_20250610_173550_orig.wav")
    data = tmp_path / "data"
    vault = tmp_path / "vault"
    config_path = tmp_path / "config" / "local.toml"
    config_path.parent.mkdir()
    config_path.write_text(
        f"""
[paths]
data_dir = "{data}"
obsidian_vault = "{vault}"

[device.dji_mic_3]
root_path = "{source}"
volume_name_patterns = ["*"]
stable_seconds = 0

[vad]
backend = "energy"
threshold = 1.0
max_chunk_ms = 1000
chunk_overlap_ms = 0

[asr]
backend = "command"
command = "python3 missing_asr.py"

[llm]
backend = "rule_based"

[pipeline]
auto_viewpoints = true
""".strip(),
        encoding="utf-8",
    )
    runner = CliRunner()

    ingest_result = runner.invoke(app, ["ingest", "import", "--config", str(config_path)])
    assert ingest_result.exit_code == 0, ingest_result.output
    outputs = []
    for _ in range(10):
        result = runner.invoke(app, ["process", "run", "--mock", "--config", str(config_path)])
        assert result.exit_code == 0, result.output
        outputs.append(result.output)
        if "status=no_task" in result.output:
            break

    assert any("task_type=daily_generate" in output for output in outputs)
    conn = connect(AppConfig.from_toml(config_path).database_path)
    try:
        chunks = fetch_all(conn, "select vad_backend from audio_chunks")
        summaries = fetch_all(conn, "select content_json from summaries where summary_type = 'daily'")
    finally:
        conn.close()
    assert chunks == [{"vad_backend": "MockVADAdapter"}]
    assert "fixture 模拟 LLM 日报" in summaries[0]["content_json"]


def test_process_run_cli_uses_command_vad_backend(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _write_voice_wav(source / "TX02_MIC001_20250610_173550_orig.wav")
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    run_first_milestone(config=config, source_dir=source, confirm_first_candidate=False)
    vad_script = tmp_path / "fake_vad.py"
    vad_script.write_text(
        """
import json
print(json.dumps({"ranges": [{"start_ms": 0, "end_ms": 500}]}))
""",
        encoding="utf-8",
    )

    result = CliRunner().invoke(
        app,
        [
            "process-run",
            "--data-dir",
            str(config.data_dir),
            "--obsidian-vault",
            str(config.obsidian_vault),
            "--vad-backend",
            "command",
            "--vad-command",
            f"python3 {vad_script}",
            "--max-chunk-ms",
            "1000",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "task_type=vad" in result.output
    assert "status=succeeded" in result.output


def test_process_run_group_cli_uses_command_llm_from_config_for_session_summary(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _write_voice_wav(source / "TX02_MIC001_20250610_173550_orig.wav")
    data = tmp_path / "data"
    vault = tmp_path / "vault"
    # auto-chain ON: prep runs session_derive (which must enqueue summarize_session) and the
    # later `process run` consumes that summarize_session task.
    config = AppConfig(data_dir=data, obsidian_vault=vault, pipeline_auto_viewpoints=True)
    run_first_milestone(config=config, source_dir=source, confirm_first_candidate=False)
    for run_id in ["run_vad", "run_asr", "run_session"]:
        process_once(
            config=config,
            run_id=run_id,
            vad=EnergyVadAdapter(frame_ms=50, threshold=0.05, merge_gap_ms=100, min_speech_ms=150),
            asr=MockASRAdapter(text="我决定继续接入真实 ASR。"),
            max_chunk_ms=1000,
        )
    llm_script = tmp_path / "fake_llm.py"
    llm_script.write_text(
        """
import json
import sys
payload = json.loads(sys.stdin.read())
if payload["task"] != "session_summary":
    raise SystemExit(2)
first = payload["transcript_segments"][0]["evidence_id"]
print(json.dumps({
  "headline": "配置 LLM session headline",
  "summary": "配置 LLM session summary",
  "topics": ["asr"],
  "decisions": [{"text": "继续接入真实 ASR", "evidence_refs": [first]}],
  "todos": [],
  "open_questions": []
}, ensure_ascii=False))
""".strip(),
        encoding="utf-8",
    )
    config_path = tmp_path / "config" / "local.toml"
    config_path.parent.mkdir()
    config_path.write_text(
        f"""
[paths]
data_dir = "{data}"
obsidian_vault = "{vault}"

[llm]
backend = "command"
command = "python3 {llm_script}"
""".strip(),
        encoding="utf-8",
    )

    result = CliRunner().invoke(app, ["process", "run", "--config", str(config_path)])

    assert result.exit_code == 0, result.output
    assert "task_type=summarize_session" in result.output
    conn = connect(config.database_path)
    try:
        summaries = fetch_all(conn, "select content_json from summaries where summary_type = 'session'")
    finally:
        conn.close()
    assert "配置 LLM session headline" in summaries[0]["content_json"]


def _write_voice_wav(path: Path, seconds: float = 0.7, sample_rate: int = 16_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        frames = bytearray()
        for index in range(int(seconds * sample_rate)):
            sample = int(10_000 * math.sin(2 * math.pi * 440 * index / sample_rate))
            frames.extend(sample.to_bytes(2, byteorder="little", signed=True))
        wav.writeframes(bytes(frames))


def test_process_run_uses_configured_vad_command(tmp_path: Path) -> None:
    # Scheduled launchd process/daily jobs invoke `pcn process-run --config <toml>` only;
    # a config-driven command VAD must be honored, not rejected with "vad_command is required".
    config_path = tmp_path / "local.toml"
    config_path.write_text(
        "\n".join(
            [
                "[paths]",
                f'data_dir = "{tmp_path / "data"}"',
                f'obsidian_vault = "{tmp_path / "vault"}"',
                "[vad]",
                'backend = "command"',
                'command = "python3 scripts/my_vad.py"',
                "[asr]",
                'backend = "mock"',
                "[llm]",
                'backend = "mock"',
            ]
        ),
        encoding="utf-8",
    )

    result = CliRunner().invoke(app, ["process-run", "--config", str(config_path)])

    assert result.exit_code == 0, result.output  # was exit 2: BadParameter "vad_command is required"
