# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path


def run_command(
    command: list[str],
    *,
    stdin_text: str | None = None,
    timeout_seconds: float,
) -> subprocess.CompletedProcess[str]:
    """Run an external command with a hard timeout that kills its whole process group.

    Wrapper scripts (ASR/VAD/LLM/archive) commonly fork heavyweight model workers; killing
    only the direct child — as ``subprocess.run(timeout=...)`` does — leaves those
    grandchildren holding GPU/CPU/file handles after a timeout, leaking across retries. We
    start the child in its own session/process group and, on timeout, signal the entire
    group, then re-raise ``subprocess.TimeoutExpired`` so callers keep their existing
    timeout handling.
    """
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE if stdin_text is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(input=stdin_text, timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        _kill_process_group(process)
        # Close our pipe ends before reaping: a grandchild that detached into its own
        # session (escaping the group SIGKILL) may still hold the write ends, and reading
        # them (communicate) would block until it exits. wait() reaps the killed child
        # without reading, so the timeout stays bounded regardless of detached children.
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _kill_process_group(process: "subprocess.Popen[str]") -> None:
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        # No process group (already exited) or not permitted: fall back to the direct child.
        process.kill()


def run_command_logged(
    command: list[str], *, stdin_text: str, timeout_seconds: float,
    stdout_path: Path, stderr_path: Path,
) -> int:
    """Stream long-running agent events to disk, with the same bounded teardown."""
    with stdout_path.open('w') as out, stderr_path.open('w') as err:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=out, stderr=err,
                                   text=True, start_new_session=True)
        try:
            process.communicate(input=stdin_text, timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            _kill_process_group(process)
            if process.stdin is not None:
                process.stdin.close()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            raise
        return process.returncode
