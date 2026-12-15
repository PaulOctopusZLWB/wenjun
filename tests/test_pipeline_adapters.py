# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from personal_context_node.adapters.asr.mock import MockASRAdapter
from personal_context_node.adapters.llm.mock import MockLLMAdapter
from personal_context_node.adapters.llm.rule_based import RuleBasedLLMAdapter
from personal_context_node.adapters.vad.energy import EnergyVadAdapter
from personal_context_node.config import AppConfig
from personal_context_node.pipeline_adapters import build_asr, build_llm, build_pipeline_adapters, build_vad

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SENSEVOICE_SCRIPT = str(_REPO_ROOT / "scripts" / "funasr_sensevoice_wrapper.py")
_DIARIZE_SCRIPT = str(_REPO_ROOT / "scripts" / "funasr_paraformer_diarize_wrapper.py")


def test_build_vad_energy_returns_energy_adapter() -> None:
    assert isinstance(build_vad(vad_backend="energy", vad_command=None, vad_threshold=0.5), EnergyVadAdapter)


def test_build_asr_mock_returns_mock_adapter() -> None:
    assert isinstance(build_asr(asr_backend="mock", asr_command=None, mock_text=None), MockASRAdapter)


def test_build_unknown_backend_raises_value_error() -> None:
    with pytest.raises(ValueError):
        build_llm(llm_backend="nope", llm_command=None)


def test_build_pipeline_adapters_uses_config_defaults() -> None:
    # AppConfig defaults to the rule-based LLM so the pipeline runs without an API key.
    config = AppConfig()
    adapters = build_pipeline_adapters(config=config)
    assert isinstance(adapters.llm, RuleBasedLLMAdapter)


def test_build_llm_rule_based_returns_rule_based_adapter() -> None:
    assert isinstance(build_llm(llm_backend="rule_based", llm_command=None), RuleBasedLLMAdapter)


def test_pipeline_adapters_default_llm_is_rule_based() -> None:
    adapters = build_pipeline_adapters(config=AppConfig())

    assert isinstance(adapters.llm, RuleBasedLLMAdapter)


def test_build_llm_mock_remains_explicit_fixture_adapter() -> None:
    assert isinstance(build_llm(llm_backend="mock", llm_command=None), MockLLMAdapter)


def test_build_asr_funasr_server_returns_persistent_adapter() -> None:
    from personal_context_node.adapters.asr.persistent_command import PersistentCommandASRAdapter
    adapter = build_asr(
        asr_backend="funasr_server", asr_command=None, mock_text=None,
        asr_device="cpu", language="ja", model_id="iic/Custom", model_version="v9",
    )
    assert isinstance(adapter, PersistentCommandASRAdapter)
    # Pin the WHOLE argv, not just flag presence: dropping --model/--model-version/--language or
    # wiring the wrong --device VALUE all silently break the resident server (e.g. wrong model,
    # lost model_version provenance, wrong device). The configured values must reach the command.
    assert adapter.command == [
        sys.executable, _SENSEVOICE_SCRIPT, "--server",
        "--model", "iic/Custom", "--model-version", "v9",
        "--device", "cpu", "--language", "ja",
    ]
    # model_version also threads into the adapter so provenance survives even before first reply.
    assert adapter.model_version == "v9"


def test_build_asr_diarize_mode_returns_persistent_adapter_with_full_argv() -> None:
    from personal_context_node.adapters.asr.persistent_command import PersistentCommandASRAdapter
    adapter = build_asr(
        asr_backend="funasr_server", asr_mode="diarize", asr_command=None, mock_text=None,
        asr_device="mps", language="zh",
    )
    assert isinstance(adapter, PersistentCommandASRAdapter)
    # Pin the WHOLE diarize argv: dropping/mis-wiring any flag silently breaks the resident
    # diarization server (wrong model/punc/spk model, wrong device, wrong language).
    assert adapter.command == [
        sys.executable, _DIARIZE_SCRIPT, "--server",
        "--model", "paraformer-zh",
        "--vad-model", "fsmn-vad",
        "--punc-model", "ct-punc",
        "--spk-model", "cam++",
        "--spk-mode", "punc_segment",
        "--device", "mps",
        "--language", "zh",
    ]


def test_build_asr_diarize_mode_appends_preset_spk_num() -> None:
    from personal_context_node.adapters.asr.persistent_command import PersistentCommandASRAdapter
    adapter = build_asr(
        asr_backend="funasr_server", asr_mode="diarize", asr_command=None, mock_text=None,
        asr_device="mps", language="zh", asr_preset_spk_num=2,
    )
    assert isinstance(adapter, PersistentCommandASRAdapter)
    assert adapter.command == [
        sys.executable, _DIARIZE_SCRIPT, "--server",
        "--model", "paraformer-zh",
        "--vad-model", "fsmn-vad",
        "--punc-model", "ct-punc",
        "--spk-model", "cam++",
        "--spk-mode", "punc_segment",
        "--device", "mps",
        "--language", "zh",
        "--preset-spk-num", "2",
    ]


def test_build_asr_diarize_mode_threads_configured_diarize_knobs() -> None:
    from personal_context_node.adapters.asr.persistent_command import PersistentCommandASRAdapter
    adapter = build_asr(
        asr_backend="funasr_server", asr_mode="diarize", asr_command=None, mock_text=None,
        asr_device="cpu", language="ja", model_version="diarize-v9",
        asr_diarize_model="paraformer-en", asr_punc_model="ct-punc-en",
        asr_spk_model="eres2net", asr_spk_mode="vad_segment",
    )
    assert isinstance(adapter, PersistentCommandASRAdapter)
    assert adapter.command == [
        sys.executable, _DIARIZE_SCRIPT, "--server",
        "--model", "paraformer-en",
        "--vad-model", "fsmn-vad",
        "--punc-model", "ct-punc-en",
        "--spk-model", "eres2net",
        "--spk-mode", "vad_segment",
        "--device", "cpu",
        "--language", "ja",
    ]
    assert adapter.model_version == "diarize-v9"


def test_build_asr_chunk_mode_keeps_sensevoice_argv() -> None:
    # The default asr_mode="chunk" must leave the existing SenseVoice server argv byte-for-byte.
    from personal_context_node.adapters.asr.persistent_command import PersistentCommandASRAdapter
    adapter = build_asr(
        asr_backend="funasr_server", asr_mode="chunk", asr_command=None, mock_text=None,
        asr_device="cpu", language="ja", model_id="iic/Custom", model_version="v9",
    )
    assert isinstance(adapter, PersistentCommandASRAdapter)
    assert adapter.command == [
        sys.executable, _SENSEVOICE_SCRIPT, "--server",
        "--model", "iic/Custom", "--model-version", "v9",
        "--device", "cpu", "--language", "ja",
    ]


def test_build_asr_diarize_command_override_wins() -> None:
    # An explicit asr_command still overrides the diarize argv (shlex.split), as in chunk mode.
    from personal_context_node.adapters.asr.persistent_command import PersistentCommandASRAdapter
    adapter = build_asr(
        asr_backend="funasr_server", asr_mode="diarize",
        asr_command="uv run python scripts/diarize.py --server", mock_text=None,
    )
    assert isinstance(adapter, PersistentCommandASRAdapter)
    assert adapter.command == ["uv", "run", "python", "scripts/diarize.py", "--server"]


def test_build_asr_funasr_server_appends_precision_fp16() -> None:
    from personal_context_node.adapters.asr.persistent_command import PersistentCommandASRAdapter
    adapter = build_asr(
        asr_backend="funasr_server", asr_command=None, mock_text=None,
        asr_device="cpu", language="ja", model_id="iic/Custom", model_version="v9",
        asr_precision="fp16",
    )
    assert isinstance(adapter, PersistentCommandASRAdapter)
    assert adapter.command == [
        sys.executable, _SENSEVOICE_SCRIPT, "--server",
        "--model", "iic/Custom", "--model-version", "v9",
        "--device", "cpu", "--language", "ja",
        "--precision", "fp16",
    ]


def test_build_asr_funasr_server_omits_precision_flag_for_fp32_default() -> None:
    # fp32 is the default and must NOT change the existing argv (byte-for-byte compatibility).
    from personal_context_node.adapters.asr.persistent_command import PersistentCommandASRAdapter
    adapter = build_asr(
        asr_backend="funasr_server", asr_command=None, mock_text=None,
        asr_device="cpu", language="ja", model_id="iic/Custom", model_version="v9",
    )
    assert isinstance(adapter, PersistentCommandASRAdapter)
    assert "--precision" not in adapter.command


def test_build_asr_diarize_mode_appends_precision_fp16() -> None:
    from personal_context_node.adapters.asr.persistent_command import PersistentCommandASRAdapter
    adapter = build_asr(
        asr_backend="funasr_server", asr_mode="diarize", asr_command=None, mock_text=None,
        asr_device="mps", language="zh", asr_precision="fp16",
    )
    assert isinstance(adapter, PersistentCommandASRAdapter)
    assert adapter.command[-2:] == ["--precision", "fp16"]


def test_build_asr_funasr_command_mode_appends_precision_fp16() -> None:
    from personal_context_node.adapters.asr.command import CommandASRAdapter
    adapter = build_asr(
        asr_backend="funasr", asr_command=None, mock_text=None,
        model_id="iic/Custom", model_version="v9", language="ja", asr_precision="fp16",
    )
    assert isinstance(adapter, CommandASRAdapter)
    assert adapter.command == [
        "python3", "scripts/funasr_sensevoice_wrapper.py",
        "--model", "iic/Custom", "--model-version", "v9", "--language", "ja",
        "--precision", "fp16",
    ]


def test_build_asr_precision_ignored_when_explicit_command_given() -> None:
    # An explicit asr_command (shlex.split) must win over any constructed argv, precision included.
    from personal_context_node.adapters.asr.persistent_command import PersistentCommandASRAdapter
    adapter = build_asr(
        asr_backend="funasr_server", asr_command="uv run python scripts/custom.py --server",
        mock_text=None, asr_precision="fp16",
    )
    assert isinstance(adapter, PersistentCommandASRAdapter)
    assert adapter.command == ["uv", "run", "python", "scripts/custom.py", "--server"]


def test_build_pipeline_adapters_threads_asr_precision() -> None:
    from personal_context_node.adapters.asr.persistent_command import PersistentCommandASRAdapter

    config = AppConfig(asr_backend="funasr_server", asr_precision="fp16")
    adapters = build_pipeline_adapters(config=config)
    assert isinstance(adapters.asr, PersistentCommandASRAdapter)
    assert "--precision" in adapters.asr.command
    assert adapters.asr.command[adapters.asr.command.index("--precision") + 1] == "fp16"


def test_command_with_quoted_space_path_is_one_token() -> None:
    # A repo path containing a space (e.g. "v2c 本地部署") must survive command parsing:
    # shlex honours the quotes so the interpreter path stays a single argv token.
    from personal_context_node.adapters.asr.command import CommandASRAdapter

    cmd = '"/Users/x/v2c 本地部署/.venv/bin/python3" scripts/asr.py --language zh'
    adapter = build_asr(asr_backend="command", asr_command=cmd, mock_text=None)
    assert isinstance(adapter, CommandASRAdapter)
    assert adapter.command[0] == "/Users/x/v2c 本地部署/.venv/bin/python3"
    assert adapter.command[1] == "scripts/asr.py"
