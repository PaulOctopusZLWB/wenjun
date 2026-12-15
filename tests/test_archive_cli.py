# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import hashlib
from pathlib import Path

from typer.testing import CliRunner

from personal_context_node.cli import app
from personal_context_node.config import AppConfig
from personal_context_node.storage.sqlite import connect, fetch_all, initialize


def test_archive_cli_archives_imported_audio(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    raw_path = config.data_dir / "audio" / "raw" / "2087-05-10" / "sample.wav"
    raw_path.parent.mkdir(parents=True)
    raw_path.write_bytes(b"raw audio bytes")
    _insert_audio(config.database_path, raw_path, _sha256(raw_path))
    archive_root = tmp_path / "nas" / "PersonalContext"
    archive_root.mkdir(parents=True, exist_ok=True)  # simulate a mounted NAS

    result = CliRunner().invoke(
        app,
        [
            "archive",
            "--data-dir",
            str(config.data_dir),
            "--obsidian-vault",
            str(config.obsidian_vault),
            "--archive-root",
            str(archive_root),
        ],
    )

    assert result.exit_code == 0, result.output
    assert "files_archived=1" in result.output
    assert "files_pending=0" in result.output
    assert "events_archived=0" in result.output
    assert "transcripts_archived=0" in result.output
    assert "summaries_archived=0" in result.output
    assert "memory_candidates_archived=0" in result.output
    assert "memory_candidates_pending=0" in result.output
    assert (archive_root / "audio" / "raw" / "2087-05-10" / "sample.wav").exists()


def test_archive_cli_does_not_override_config_vault_when_no_vault_option(tmp_path: Path, monkeypatch) -> None:
    config_path = tmp_path / "config" / "local.toml"
    config_path.parent.mkdir()
    config_path.write_text(
        f"[paths]\ndata_dir = '{tmp_path / 'data'}'\nobsidian_vault = '{tmp_path / 'vault'}'\n",
        encoding="utf-8",
    )
    captured = {}

    def fake_archive_run(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr("personal_context_node.cli._archive_run", fake_archive_run)

    result = CliRunner().invoke(app, ["archive", "--config", str(config_path)])

    assert result.exit_code == 0, result.output
    assert captured["config_path"] == config_path
    assert captured["obsidian_vault"] is None


def test_archive_run_group_cli_archives_imported_audio(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    raw_path = config.data_dir / "audio" / "raw" / "2087-05-10" / "sample.wav"
    raw_path.parent.mkdir(parents=True)
    raw_path.write_bytes(b"raw audio bytes")
    _insert_audio(config.database_path, raw_path, _sha256(raw_path))
    archive_root = tmp_path / "nas" / "PersonalContext"
    archive_root.mkdir(parents=True, exist_ok=True)  # simulate a mounted NAS

    result = CliRunner().invoke(
        app,
        [
            "archive",
            "run",
            "--data-dir",
            str(config.data_dir),
            "--obsidian-vault",
            str(config.obsidian_vault),
            "--archive-root",
            str(archive_root),
        ],
    )

    assert result.exit_code == 0, result.output
    assert "files_archived=1" in result.output
    assert "files_pending=0" in result.output
    assert "events_archived=0" in result.output
    assert "transcripts_archived=0" in result.output
    assert "summaries_archived=0" in result.output
    assert "memory_candidates_archived=0" in result.output
    assert "memory_candidates_pending=0" in result.output
    assert (archive_root / "audio" / "raw" / "2087-05-10" / "sample.wav").exists()


def test_archive_run_group_cli_supports_command_backend(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    raw_path = config.data_dir / "audio" / "raw" / "2087-05-10" / "sample.wav"
    raw_path.parent.mkdir(parents=True)
    raw_path.write_bytes(b"raw audio bytes")
    _insert_audio(config.database_path, raw_path, _sha256(raw_path))
    archive_root = tmp_path / "nas" / "PersonalContext"
    archive_root.mkdir(parents=True, exist_ok=True)  # simulate a mounted NAS
    script = tmp_path / "copy_archive.py"
    script.write_text(
        """
from pathlib import Path
import shutil
import sys

source = Path(sys.argv[1])
target = Path(sys.argv[2])
target.parent.mkdir(parents=True, exist_ok=True)
shutil.copy2(source, target)
""".strip(),
        encoding="utf-8",
    )

    result = CliRunner().invoke(
        app,
        [
            "archive",
            "run",
            "--data-dir",
            str(config.data_dir),
            "--obsidian-vault",
            str(config.obsidian_vault),
            "--archive-root",
            str(archive_root),
            "--archive-backend",
            "command",
            "--archive-command",
            f"python3 {script} {{source_path}} {{archive_path}}",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "files_archived=1" in result.output
    assert "files_pending=0" in result.output
    assert (archive_root / "audio" / "raw" / "2087-05-10" / "sample.wav").read_bytes() == b"raw audio bytes"


def test_archive_run_group_cli_requires_command_for_command_backend(tmp_path: Path) -> None:
    import re

    result = CliRunner().invoke(
        app,
        [
            "archive",
            "run",
            "--data-dir",
            str(tmp_path / "data"),
            "--obsidian-vault",
            str(tmp_path / "vault"),
            "--archive-backend",
            "command",
        ],
    )

    assert result.exit_code == 2
    plain = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    normalized = " ".join(plain.replace("│", " ").split())
    assert "--archive-command is required when --archive-backend command" in normalized


def test_archive_cleanup_cli_removes_verified_retained_local_audio(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    raw_path = config.data_dir / "audio" / "raw" / "2087-05-10" / "sample.wav"
    raw_path.parent.mkdir(parents=True)
    raw_path.write_bytes(b"raw audio bytes")
    archive_root = tmp_path / "nas" / "PersonalContext"
    archive_root.mkdir(parents=True, exist_ok=True)  # simulate a mounted NAS
    archive_path = archive_root / "audio" / "raw" / "2087-05-10" / "sample.wav"
    archive_path.parent.mkdir(parents=True)
    archive_path.write_bytes(raw_path.read_bytes())
    _insert_audio(config.database_path, raw_path, _sha256(raw_path), status="cleanup_eligible")
    _insert_archive_record(
        config.database_path,
        source_path=raw_path,
        archive_path=archive_path,
        sha256=_sha256(archive_path),
        archived_at="2087-05-01T00:00:00+00:00",
    )

    result = CliRunner().invoke(
        app,
        [
            "archive",
            "cleanup",
            "--data-dir",
            str(config.data_dir),
            "--obsidian-vault",
            str(config.obsidian_vault),
            "--archive-root",
            str(archive_root),
            "--archived-before",
            "2087-05-05T00:00:00+00:00",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "files_removed=1" in result.output
    assert "files_pending=0" in result.output
    assert not raw_path.exists()
    conn = connect(config.database_path)
    try:
        rows = fetch_all(conn, "select status from audio_files where audio_file_id = 'aud_test'")
    finally:
        conn.close()
    assert rows == [{"status": "locally_removed"}]


def test_archive_mark_cleanup_eligible_cli_marks_without_removing_local_audio(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    raw_path = config.data_dir / "audio" / "raw" / "2087-05-10" / "sample.wav"
    raw_path.parent.mkdir(parents=True)
    raw_path.write_bytes(b"raw audio bytes")
    archive_root = tmp_path / "nas" / "PersonalContext"
    archive_root.mkdir(parents=True, exist_ok=True)  # simulate a mounted NAS
    archive_path = archive_root / "audio" / "raw" / "2087-05-10" / "sample.wav"
    archive_path.parent.mkdir(parents=True)
    archive_path.write_bytes(raw_path.read_bytes())
    _insert_audio(config.database_path, raw_path, _sha256(raw_path), status="archived")
    _insert_archive_record(
        config.database_path,
        source_path=raw_path,
        archive_path=archive_path,
        sha256=_sha256(archive_path),
        archived_at="2087-05-01T00:00:00+00:00",
    )

    result = CliRunner().invoke(
        app,
        [
            "archive",
            "mark-cleanup-eligible",
            "--data-dir",
            str(config.data_dir),
            "--obsidian-vault",
            str(config.obsidian_vault),
            "--archive-root",
            str(archive_root),
            "--archived-before",
            "2087-05-05T00:00:00+00:00",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "files_marked=1" in result.output
    assert "files_pending=0" in result.output
    assert raw_path.exists()
    conn = connect(config.database_path)
    try:
        rows = fetch_all(conn, "select status from audio_files where audio_file_id = 'aud_test'")
    finally:
        conn.close()
    assert rows == [{"status": "cleanup_eligible"}]


def test_archive_status_cli_lists_archived_records(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    raw_path = config.data_dir / "audio" / "raw" / "2087-05-10" / "sample.wav"
    raw_path.parent.mkdir(parents=True)
    raw_path.write_bytes(b"raw audio bytes")
    archive_path = tmp_path / "nas" / "audio" / "raw" / "2087-05-10" / "sample.wav"
    archive_path.parent.mkdir(parents=True)
    archive_path.write_bytes(raw_path.read_bytes())
    _insert_audio(config.database_path, raw_path, _sha256(raw_path), status="archived")
    _insert_archive_record(
        config.database_path,
        source_path=raw_path,
        archive_path=archive_path,
        sha256=_sha256(archive_path),
        archived_at="2087-05-01T00:00:00+00:00",
    )

    result = CliRunner().invoke(
        app,
        [
            "archive-status",
            "--data-dir",
            str(config.data_dir),
            "--obsidian-vault",
            str(config.obsidian_vault),
        ],
    )

    assert result.exit_code == 0, result.output
    assert "archive_record_id=arc_test" in result.output
    assert "target_type=audio_file" in result.output
    assert "target_id=aud_test" in result.output
    assert "status=verified" in result.output
    assert "verified=1" in result.output
    assert f"archive_path={archive_path}" in result.output


def test_archive_status_group_cli_lists_archived_records(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    raw_path = config.data_dir / "audio" / "raw" / "2087-05-10" / "sample.wav"
    raw_path.parent.mkdir(parents=True)
    raw_path.write_bytes(b"raw audio bytes")
    archive_path = tmp_path / "nas" / "audio" / "raw" / "2087-05-10" / "sample.wav"
    archive_path.parent.mkdir(parents=True)
    archive_path.write_bytes(raw_path.read_bytes())
    _insert_audio(config.database_path, raw_path, _sha256(raw_path), status="archived")
    _insert_archive_record(
        config.database_path,
        source_path=raw_path,
        archive_path=archive_path,
        sha256=_sha256(archive_path),
        archived_at="2087-05-01T00:00:00+00:00",
    )

    result = CliRunner().invoke(
        app,
        [
            "archive",
            "status",
            "--data-dir",
            str(config.data_dir),
            "--obsidian-vault",
            str(config.obsidian_vault),
        ],
    )

    assert result.exit_code == 0, result.output
    assert "archive_record_id=arc_test" in result.output
    assert "status=verified" in result.output


def test_archive_status_group_cli_uses_config_path(tmp_path: Path) -> None:
    data_dir = tmp_path / "configured-data"
    vault = tmp_path / "configured-vault"
    config_path = tmp_path / "config" / "local.toml"
    config_path.parent.mkdir()
    config_path.write_text(f"[paths]\ndata_dir = '{data_dir}'\nobsidian_vault = '{vault}'\n", encoding="utf-8")
    config = AppConfig(data_dir=data_dir, obsidian_vault=vault)
    raw_path = config.data_dir / "audio" / "raw" / "2087-05-10" / "sample.wav"
    raw_path.parent.mkdir(parents=True)
    raw_path.write_bytes(b"raw audio bytes")
    archive_path = tmp_path / "nas" / "audio" / "raw" / "2087-05-10" / "sample.wav"
    archive_path.parent.mkdir(parents=True)
    archive_path.write_bytes(raw_path.read_bytes())
    _insert_audio(config.database_path, raw_path, _sha256(raw_path), status="archived")
    _insert_archive_record(
        config.database_path,
        source_path=raw_path,
        archive_path=archive_path,
        sha256=_sha256(archive_path),
        archived_at="2087-05-01T00:00:00+00:00",
    )

    result = CliRunner().invoke(app, ["archive", "status", "--config", str(config_path)])

    assert result.exit_code == 0, result.output
    assert "archive_record_id=arc_test" in result.output
    assert "status=verified" in result.output


def _insert_audio(database_path: Path, raw_path: Path, sha256: str, *, status: str = "imported") -> None:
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
                "/source.wav",
                str(raw_path),
                sha256,
                1000,
                "2087-05-10T00:00:00+08:00",
                "2087-05-10T00:10:00+08:00",
                status,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _insert_archive_record(
    database_path: Path,
    *,
    source_path: Path,
    archive_path: Path,
    sha256: str,
    archived_at: str,
) -> None:
    conn = connect(database_path)
    try:
        initialize(conn)
        conn.execute(
            """
            insert into archive_records (
              archive_record_id, target_type, target_id, audio_file_id,
              source_path, archive_path, sha256, status, verified, archived_at,
              created_at, updated_at
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "arc_test",
                "audio_file",
                "aud_test",
                "aud_test",
                str(source_path),
                str(archive_path),
                sha256,
                "verified",
                1,
                archived_at,
                archived_at,
                archived_at,
            ),
        )
        conn.commit()
    finally:
        conn.close()
