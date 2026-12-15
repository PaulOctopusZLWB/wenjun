# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import subprocess
import sys

import pytest

from personal_context_node.adapters.command_runner import run_command_logged


def test_output_survives_timeout_for_diagnosis(tmp_path):
    out, err = tmp_path / 'events', tmp_path / 'errors'
    with pytest.raises(subprocess.TimeoutExpired):
        run_command_logged([sys.executable, '-c', "import time; print('started',flush=True); time.sleep(30)"],
                           stdin_text='', timeout_seconds=.3, stdout_path=out, stderr_path=err)
    assert out.read_text() == 'started\n'


def test_stdin_stdout_stderr_and_exit_code(tmp_path):
    out, err = tmp_path / 'events', tmp_path / 'errors'
    result = run_command_logged([sys.executable, '-c',
        "import sys; print(sys.stdin.read()); print('failure',file=sys.stderr); sys.exit(3)"],
        stdin_text='input', timeout_seconds=5, stdout_path=out, stderr_path=err)
    assert result == 3
    assert out.read_text() == 'input\n'
    assert err.read_text() == 'failure\n'
