# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from personal_context_node.adapters.asr.persistent_command import PersistentCommandASRAdapter
from personal_context_node.pipeline_adapters import build_asr

REPO_ROOT = Path(__file__).resolve().parents[1]
WRAPPER = REPO_ROOT / "scripts" / "whisper_asr_wrapper.py"


def test_build_asr_wires_faster_whisper_and_mlx_whisper() -> None:
    fw = build_asr(
        asr_backend="faster_whisper",
        asr_command=None,
        mock_text=None,
        language="auto",
        model_id="large-v3-turbo",
        asr_device="cuda",
        asr_precision="fp16",
    )
    assert isinstance(fw, PersistentCommandASRAdapter)
    assert fw.model_name == "faster-whisper"
    assert "--engine" in fw.command and "faster-whisper" in fw.command
    assert "--model" in fw.command and "large-v3-turbo" in fw.command
    assert "--server" in fw.command

    mlx = build_asr(
        asr_backend="mlx_whisper",
        asr_command=None,
        mock_text=None,
        language="en",
        model_id="mlx-community/whisper-large-v3-turbo",
    )
    assert isinstance(mlx, PersistentCommandASRAdapter)
    assert mlx.model_name == "mlx-whisper"
    assert "mlx-whisper" in mlx.command


def test_whisper_wrapper_faster_whisper_server_mode_with_stub(tmp_path: Path) -> None:
    stub_pkg = tmp_path / "stub_fw"
    stub_pkg.mkdir()
    (stub_pkg / "faster_whisper.py").write_text(
        """
from types import SimpleNamespace

class WhisperModel:
    def __init__(self, model_size_or_path, device="auto", compute_type="default"):
        self.model = model_size_or_path
        self.device = device
        self.compute_type = compute_type

    def transcribe(self, audio_path, language=None, vad_filter=True, beam_size=5):
        segs = [
            SimpleNamespace(start=0.25, end=2.50, text=" Good morning team. "),
            SimpleNamespace(start=2.60, end=5.10, text=" Let's review Q4 goals. "),
        ]
        info = SimpleNamespace(language=language or "en")
        return iter(segs), info
""",
        encoding="utf-8",
    )

    env = {**os.environ, "PYTHONPATH": str(stub_pkg) + os.pathsep + os.environ.get("PYTHONPATH", "")}
    proc = subprocess.run(
        [
            sys.executable,
            str(WRAPPER),
            "--server",
            "--engine",
            "faster-whisper",
            "--model",
            "small",
            "--device",
            "mps",
            "--language",
            "auto",
        ],
        input="/tmp/demo_a.wav\n/tmp/demo_b.wav\n",
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    lines = [json.loads(line) for line in proc.stdout.strip().splitlines()]
    assert len(lines) == 2
    assert lines[0]["model_name"] == "faster-whisper"
    assert lines[0]["language"] == "en"
    assert lines[0]["text"] == "Good morning team. Let's review Q4 goals."
    assert lines[0]["segments"][0]["start_ms"] == 250
    assert lines[0]["segments"][1]["end_ms"] == 5100


def test_whisper_wrapper_mlx_single_shot_with_stub(tmp_path: Path) -> None:
    stub_pkg = tmp_path / "stub_mlx"
    stub_pkg.mkdir()
    (stub_pkg / "mlx_whisper.py").write_text(
        """
def transcribe(audio_path, path_or_hf_repo="", language=None):
    return {
        "text": "我们对齐一下本周发布节奏。",
        "language": language or "zh",
        "segments": [
            {"start": 0.0, "end": 3.2, "text": "我们对齐一下本周发布节奏。"},
        ],
    }
""",
        encoding="utf-8",
    )
    env = {**os.environ, "PYTHONPATH": str(stub_pkg) + os.pathsep + os.environ.get("PYTHONPATH", "")}
    proc = subprocess.run(
        [
            sys.executable,
            str(WRAPPER),
            "--engine",
            "mlx-whisper",
            "--model",
            "mlx-community/whisper-large-v3-turbo",
            "--language",
            "zh",
            "/tmp/demo.wav",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    payload = json.loads(proc.stdout)
    assert payload["model_name"] == "mlx-whisper"
    assert payload["language"] == "zh"
    assert payload["segments"][0]["end_ms"] == 3200
