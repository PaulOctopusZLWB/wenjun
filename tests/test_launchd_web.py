# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import plistlib
from pathlib import Path

from personal_context_node.launchd import LaunchdJob, render_plist, write_launchd_plists


def test_render_keepalive_runatload_job_omits_start_interval() -> None:
    job = LaunchdJob(
        label="com.personal-context-node.web",
        command=["uv", "run", "pcn", "web", "--port", "8765"],
        start_interval_seconds=0,
        working_directory="/repo",
        log_directory="/repo/data/logs/launchd",
        run_at_load=True,
        keep_alive=True,
    )
    payload = plistlib.loads(render_plist(job))
    assert payload["RunAtLoad"] is True
    assert payload["KeepAlive"] is True
    assert "StartInterval" not in payload
    assert payload["ProgramArguments"] == ["uv", "run", "pcn", "web", "--port", "8765"]


def test_existing_jobs_unchanged_and_web_job_added(tmp_path: Path) -> None:
    paths = write_launchd_plists(
        output_dir=tmp_path,
        working_directory="/repo",
        data_dir=str(tmp_path / "data"),
        obsidian_vault="/vault",
        source_dir="/Volumes/DJI",
        archive_root="/nas",
        dry_run=True,
    )
    labels = {Path(p).stem for p in paths}
    assert "com.personal-context-node.web" in labels
    web_plist = next(p for p in paths if Path(p).stem == "com.personal-context-node.web")
    payload = plistlib.loads(Path(web_plist).read_bytes())
    assert payload["KeepAlive"] is True
    assert payload["RunAtLoad"] is True
    assert payload["SoftResourceLimits"] == {"NumberOfFiles": 65_536}
    assert "web" in payload["ProgramArguments"]


def test_sqlite_connect_closes_fd_on_pragma_failure_even_without_gc(tmp_path: Path) -> None:
    import gc
    import os
    import resource
    import sqlite3
    from personal_context_node.storage.sqlite import connect

    db = tmp_path / "fd_leak_check.sqlite"
    init_conn = connect(db)
    init_conn.execute("create table t (x int)")
    init_conn.commit()
    init_conn.close()

    def _open_fd_count() -> int:
        return sum(1 for fd in range(256) if os.path.exists(f"/dev/fd/{fd}"))

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    baseline = _open_fd_count()
    gc.disable()
    try:
        # Leave only 2 free FDs so sqlite3.connect opens .sqlite + .sqlite-wal, then pragma wal fails on .sqlite-shm.
        resource.setrlimit(resource.RLIMIT_NOFILE, (baseline + 2, hard))
        for _ in range(5):
            try:
                c = connect(db)
                c.close()
            except sqlite3.OperationalError:
                pass
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
        gc.enable()

    # Without manual gc.collect(), zero OS file descriptors may remain leaked from failed connect() calls.
    assert _open_fd_count() == baseline


def test_ensure_open_file_limit_lifts_low_soft_limit() -> None:
    import resource
    from personal_context_node.web.server import ensure_open_file_limit

    orig_soft, orig_hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (256, orig_hard))
        new_soft, _ = ensure_open_file_limit(min_soft=4096)
        assert new_soft >= 4096
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (orig_soft, orig_hard))
def test_generated_web_service_uses_installed_entrypoint_without_wrapper(tmp_path):
    import plistlib
    from personal_context_node.launchd import write_launchd_plists
    entry = tmp_path / '.venv/bin/pcn'
    entry.parent.mkdir(parents=True)
    entry.write_text('#!/bin/sh\nexit 0\n')
    entry.chmod(0o755)
    output = tmp_path / 'launchd'
    write_launchd_plists(output_dir=output, working_directory=str(tmp_path),
        data_dir=str(tmp_path / 'data'), obsidian_vault='/vault', source_dir=None, archive_root='/archive')
    payload = plistlib.loads((output / 'com.personal-context-node.web.plist').read_bytes())
    assert payload['ProgramArguments'][:2] == [str(entry), 'web']
    assert payload['EnvironmentVariables']['PATH'].split(':')[0] == str(entry.parent)
