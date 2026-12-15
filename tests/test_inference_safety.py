# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import subprocess
import sys

import numpy as np
import pytest

from personal_context_node.inference_safety import BoundedFeatureModel, physical_footprint


def audio(tmp_path, seconds):
    sf = pytest.importorskip("soundfile")
    path = tmp_path / "input.wav"
    sf.write(path, np.zeros(int(seconds * 16000), dtype=np.float32), 16000, subtype="FLOAT")
    return path


def test_long_emotion_is_streamed_and_duration_weighted(tmp_path):
    sf = pytest.importorskip("soundfile")
    path = audio(tmp_path, 25)
    original = path.read_bytes()
    calls = []

    class Model:
        def generate(self, input, **kwargs):
            calls.append(sf.info(input).duration)
            return [{"labels": ["a", "b"], "scores": [1, 0] if len(calls) < 3 else [0, 1]}]

    result = BoundedFeatureModel(Model(), "emotion").generate(str(path))[0]
    assert calls == [10, 10, 5]
    assert result == {"labels": ["a", "b"], "scores": [0.8, 0.2]}
    assert path.read_bytes() == original


def test_voiceprint_window_mean_normalizes_individual_vectors(tmp_path):
    sf = pytest.importorskip("soundfile")
    path = audio(tmp_path, 20)
    calls = []

    class Model:
        def generate(self, input, **kwargs):
            calls.append(sf.info(input).duration)
            return [{"spk_embedding": np.array([[100, 0] if len(calls) == 1 else [0, 2]])}]

    result = BoundedFeatureModel(Model(), "embed").generate(str(path))[0]
    assert calls == [15, 5]
    np.testing.assert_allclose(result["spk_embedding"], [[3 / np.sqrt(10), 1 / np.sqrt(10)]])


def test_short_audio_is_unchanged_and_batches_are_solo(tmp_path):
    path = audio(tmp_path, 1)
    calls = []
    class Model:
        def generate(self, input, **kwargs):
            assert isinstance(input, str)
            assert "batch_size" not in kwargs
            calls.append(input)
            return [{"spk_embedding": [[2, 3]]}]
    result = BoundedFeatureModel(Model(), "embed").generate([str(path)] * 3, batch_size=3)
    assert calls == [str(path)] * 3
    assert result == [{"spk_embedding": [[2, 3]]}] * 3


def test_oom_exits_without_solo_retry(tmp_path):
    path = audio(tmp_path, 1)
    calls = []
    class Model:
        def generate(self, **kwargs):
            calls.append(1)
            raise RuntimeError("MPS backend out of memory")
    with pytest.raises(SystemExit) as exc:
        BoundedFeatureModel(Model(), "embed").generate([str(path)] * 3)
    assert exc.value.code == 75
    assert calls == [1]


def test_native_footprint_probe():
    assert 0 < physical_footprint() < 32 * 1024 ** 3


def test_watchdog_exits_on_budget_without_allocating_memory():
    code = """
import time
from personal_context_node import inference_safety as s
s.physical_footprint = lambda: 100
s.start_memory_guard('cpu', limit_bytes=10)
time.sleep(5)
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=10)
    assert result.returncode == 75
    assert "PCN_MEMORY_GUARD" in result.stderr


@pytest.mark.parametrize("kind", ["embed", "emotion"])
def test_worker_recycles_and_preserves_diagnostics(tmp_path, monkeypatch, kind):
    from personal_context_node.adapters.embed.command import PersistentCommandEmbedAdapter
    from personal_context_node.adapters.emotion.command import PersistentCommandEmotionAdapter
    monkeypatch.setenv("PCN_INFERENCE_LOG_DIR", str(tmp_path / "logs"))
    script = tmp_path / "worker.py"
    script.write_text('''import json, sys
for line in sys.stdin:
    print("diagnostic", file=sys.stderr, flush=True)
    print(json.dumps({"embedding": [1], "label": "a", "scores": {"a": 1}}), flush=True)
''')
    cls = PersistentCommandEmbedAdapter if kind == "embed" else PersistentCommandEmotionAdapter
    adapter = cls(command=[sys.executable, str(script)])
    adapter.max_worker_requests = 2
    call = adapter.embed if kind == "embed" else adapter.classify
    try:
        call("a")
        first = adapter._proc
        call("b")
        assert adapter._proc is first
        call("c")
        assert adapter._proc.pid != first.pid
        assert first.poll() is not None
    finally:
        adapter.close()
    assert "diagnostic" in (tmp_path / "logs" / f"{kind}.log").read_text()


def test_partial_failure_is_not_reported_as_success(monkeypatch, tmp_path):
    from personal_context_node.config import AppConfig
    from personal_context_node.feature_extraction import extract_features_for_audio_file
    from personal_context_node import speaker_embeddings
    monkeypatch.setattr(speaker_embeddings, "extract_pending_embeddings_and_emotions", lambda **kw: {
        "embedding": {"embedded": 3, "failed": 1}, "emotion": {"emoted": 4, "failed": 0},
    })
    class Adapter:
        closed = False
        def embed(self, path): pass
        def classify(self, path): pass
        def close(self): self.closed = True
    embed, emotion = Adapter(), Adapter()
    with pytest.raises(RuntimeError, match="incomplete"):
        extract_features_for_audio_file(config=AppConfig(data_dir=tmp_path), audio_file_id="a", embed=embed, emotion=emotion)
    assert embed.closed and emotion.closed
