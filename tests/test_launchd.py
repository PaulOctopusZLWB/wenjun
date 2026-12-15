# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import os
import plistlib
from pathlib import Path

from personal_context_node.launchd import (
    LaunchdJob,
    _environment_path,
    install_launchd_plists,
    render_plist,
    uninstall_launchd_plists,
    write_launchd_plists,
)


def test_environment_path_includes_resolved_uv_directory() -> None:
    path = _environment_path("/Users/me/.local/bin/uv")

    assert path.split(":")[0] == "/Users/me/.local/bin"  # uv's own dir is first on PATH
    assert "/usr/bin" in path.split(":")  # default dirs still present


def test_environment_path_does_not_duplicate_a_default_directory() -> None:
    path = _environment_path("/opt/homebrew/bin/uv")

    assert path.split(":").count("/opt/homebrew/bin") == 1


def test_environment_path_falls_back_to_default_for_bare_uv() -> None:
    assert _environment_path("uv") == "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def test_write_launchd_plists_does_not_require_writable_data_dir(tmp_path) -> None:
    # Generating templates must not depend on the data volume being writable/mounted; the
    # log directory is created at install time, not during plist emission.
    read_only = tmp_path / "ro"
    read_only.mkdir()
    os.chmod(read_only, 0o500)
    try:
        paths = write_launchd_plists(
            output_dir=tmp_path / "plists",
            working_directory=str(tmp_path),
            data_dir=str(read_only / "data"),
            obsidian_vault=str(tmp_path / "vault"),
            source_dir=None,
            archive_root=str(tmp_path / "nas"),
            dry_run=True,
        )
    finally:
        os.chmod(read_only, 0o700)

    assert len(paths) == 5


def test_install_launchd_plists_creates_log_directory(tmp_path) -> None:
    data_dir = tmp_path / "data"
    paths = write_launchd_plists(
        output_dir=tmp_path / "generated",
        working_directory="/repo",
        data_dir=str(data_dir),
        obsidian_vault="/vault",
        source_dir="/Volumes/DJI",
        archive_root="/nas",
        dry_run=True,
    )

    install_launchd_plists(
        plist_paths=paths[:1],
        launch_agents_dir=tmp_path / "LaunchAgents",
        uid=501,
        runner=lambda command: None,
        dry_run=False,
    )

    assert (data_dir / "logs" / "launchd").is_dir()


def test_render_plist_contains_uv_pcn_command_and_logs() -> None:
    job = LaunchdJob(
        label="com.personal-context-node.ingest",
        command=["uv", "run", "pcn", "run-first-milestone", "--source-dir", "/Volumes/DJI"],
        start_interval_seconds=300,
        working_directory="/workspace/wenjun-local",
        log_directory="/tmp/pcn-logs",
    )

    plist_bytes = render_plist(job)
    parsed = plistlib.loads(plist_bytes)

    assert parsed["Label"] == "com.personal-context-node.ingest"
    assert parsed["ProgramArguments"] == ["uv", "run", "pcn", "run-first-milestone", "--source-dir", "/Volumes/DJI"]
    assert parsed["StartInterval"] == 300
    assert parsed["StandardOutPath"] == "/tmp/pcn-logs/com.personal-context-node.ingest.out.log"
    assert parsed["StandardErrorPath"] == "/tmp/pcn-logs/com.personal-context-node.ingest.err.log"


def test_render_plist_includes_environment_path_and_absolute_logs(tmp_path: Path) -> None:
    job = LaunchdJob(
        label="com.personal-context-node.test",
        command=["/opt/homebrew/bin/uv", "run", "pcn", "health"],
        start_interval_seconds=60,
        working_directory=str(tmp_path),
        log_directory=str(tmp_path / "logs" / "launchd"),
    )

    payload = plistlib.loads(render_plist(job))

    assert payload["ProgramArguments"][0] == "/opt/homebrew/bin/uv"
    assert payload["EnvironmentVariables"]["PATH"]
    assert payload["StandardOutPath"] == str(tmp_path / "logs" / "launchd" / "com.personal-context-node.test.out.log")
    assert payload["StandardErrorPath"] == str(tmp_path / "logs" / "launchd" / "com.personal-context-node.test.err.log")


def test_write_launchd_plists_dry_run_writes_project_files(tmp_path) -> None:
    output_dir = tmp_path / "launchd"

    paths = write_launchd_plists(
        output_dir=output_dir,
        working_directory="/repo",
        data_dir=str(tmp_path / "data"),
        obsidian_vault="/vault",
        source_dir="/Volumes/DJI",
        archive_root="/nas",
        dry_run=True,
    )

    assert sorted(path.name for path in paths) == [
        "com.personal-context-node.archive.plist",
        "com.personal-context-node.daily.plist",
        "com.personal-context-node.ingest.plist",
        "com.personal-context-node.process.plist",
        "com.personal-context-node.web.plist",
    ]
    process = plistlib.loads((output_dir / "com.personal-context-node.process.plist").read_bytes())
    assert "process-run" in process["ProgramArguments"]
    assert "preprocess" not in process["ProgramArguments"]
    assert "transcribe" not in process["ProgramArguments"]
    daily = plistlib.loads((output_dir / "com.personal-context-node.daily.plist").read_bytes())
    assert "process-run" in daily["ProgramArguments"]
    assert "TODAY" not in daily["ProgramArguments"]


def test_install_launchd_plists_copies_files_and_bootstraps_with_runner(tmp_path) -> None:
    source_dir = tmp_path / "generated"
    launch_agents = tmp_path / "LaunchAgents"
    paths = write_launchd_plists(
        output_dir=source_dir,
        working_directory="/repo",
        data_dir=str(tmp_path / "data"),
        obsidian_vault="/vault",
        source_dir="/Volumes/DJI",
        archive_root="/nas",
        dry_run=True,
    )
    commands: list[list[str]] = []

    result = install_launchd_plists(
        plist_paths=paths[:1],
        launch_agents_dir=launch_agents,
        uid=501,
        runner=lambda command: commands.append(command),
        dry_run=False,
    )

    installed = launch_agents / "com.personal-context-node.ingest.plist"
    assert result.installed_paths == [installed]
    assert installed.exists()
    assert commands == [["launchctl", "bootstrap", "gui/501", str(installed)]]


def test_launchd_install_dry_run_does_not_copy_or_run(tmp_path) -> None:
    plist = tmp_path / "com.personal-context-node.ingest.plist"
    plist.write_bytes(render_plist(LaunchdJob(
        label="com.personal-context-node.ingest",
        command=["uv", "run", "pcn", "run-first-milestone"],
        start_interval_seconds=300,
        working_directory="/repo",
        log_directory="/tmp/logs",
    )))
    launch_agents = tmp_path / "LaunchAgents"
    commands: list[list[str]] = []

    result = install_launchd_plists(
        plist_paths=[plist],
        launch_agents_dir=launch_agents,
        uid=501,
        runner=lambda command: commands.append(command),
        dry_run=True,
    )

    expected = launch_agents / "com.personal-context-node.ingest.plist"
    assert result.installed_paths == [expected]
    assert result.commands == [["launchctl", "bootstrap", "gui/501", str(expected)]]
    assert not expected.exists()
    assert commands == []


def test_uninstall_launchd_plists_boots_out_and_removes_files(tmp_path) -> None:
    launch_agents = tmp_path / "LaunchAgents"
    launch_agents.mkdir()
    plist = launch_agents / "com.personal-context-node.ingest.plist"
    plist.write_bytes(b"plist")
    commands: list[list[str]] = []

    result = uninstall_launchd_plists(
        labels=["com.personal-context-node.ingest"],
        launch_agents_dir=launch_agents,
        uid=501,
        runner=lambda command: commands.append(command),
        dry_run=False,
    )

    assert result.removed_paths == [plist]
    assert not plist.exists()
    assert commands == [["launchctl", "bootout", "gui/501", str(plist)]]
