# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]

from personal_context_node.adapters.asr.command import CommandASRAdapter
from personal_context_node.adapters.asr.mock import MockASRAdapter
from personal_context_node.adapters.llm.command import CommandLLMAdapter
from personal_context_node.adapters.llm.mock import MockLLMAdapter
from personal_context_node.adapters.llm.rule_based import RuleBasedLLMAdapter
from personal_context_node.adapters.vad.command import CommandVADAdapter
from personal_context_node.adapters.vad.energy import EnergyVadAdapter
from personal_context_node.adapters.vad.mock import MockVADAdapter
from personal_context_node.config import AppConfig
from personal_context_node.core.ports.asr import ASRPort
from personal_context_node.core.ports.llm import LLMPort
from personal_context_node.core.ports.vad import VADPort


@dataclass(frozen=True)
class PipelineAdapters:
    vad: VADPort
    asr: ASRPort
    llm: LLMPort


def build_vad(
    *,
    vad_backend: str,
    vad_command: str | None,
    vad_threshold: float,
    merge_gap_ms: int = 250,
    min_speech_ms: int = 300,
    model_id: str = "fsmn-vad",
    model_revision: str | None = None,
    timeout_seconds: float = 3600.0,
) -> VADPort:
    if vad_backend == "energy":
        return EnergyVadAdapter(threshold=vad_threshold, merge_gap_ms=merge_gap_ms, min_speech_ms=min_speech_ms)
    if vad_backend == "mock":
        return MockVADAdapter()
    if vad_backend == "command":
        if not vad_command:
            raise ValueError("vad_command is required when vad_backend is 'command'")
        return CommandVADAdapter(
            command=shlex.split(vad_command),
            merge_gap_ms=merge_gap_ms,
            min_speech_ms=min_speech_ms,
            timeout_seconds=timeout_seconds,
        )
    if vad_backend == "funasr":
        if vad_command:
            command = shlex.split(vad_command)
        else:
            # Pass the configurable VAD threshold to the wrapper; merge_gap/min_speech are
            # applied adapter-side (§5 "VAD 阈值必须配置化").
            command = [
                "python3",
                "scripts/funasr_vad_wrapper.py",
                "--model",
                model_id,
                "--threshold",
                str(vad_threshold),
            ]
            if model_revision is not None:
                command.extend(["--model-revision", model_revision])
        return CommandVADAdapter(
            command=command, merge_gap_ms=merge_gap_ms, min_speech_ms=min_speech_ms, timeout_seconds=timeout_seconds
        )
    raise ValueError("vad_backend must be 'energy', 'mock', 'command', or 'funasr'")


def build_asr(
    *,
    asr_backend: str,
    asr_command: str | None,
    mock_text: str | None,
    language: str = "zh",
    model_name: str = "mock-asr",
    model_id: str = "iic/SenseVoiceSmall",
    model_version: str = "funasr-sensevoice-local",
    timeout_seconds: float = 3600.0,
    asr_device: str = "mps",
    asr_mode: str = "chunk",
    asr_diarize_model: str = "paraformer-zh",
    asr_punc_model: str = "ct-punc",
    asr_spk_model: str = "cam++",
    asr_spk_mode: str = "punc_segment",
    asr_preset_spk_num: int | None = None,
    asr_precision: str = "fp32",
) -> ASRPort:
    if asr_backend == "mock":
        return MockASRAdapter(text=mock_text, language=language, model_name=model_name)
    if asr_backend == "command":
        if not asr_command:
            raise ValueError("asr_command is required when asr_backend is 'command'")
        return CommandASRAdapter(command=shlex.split(asr_command), timeout_seconds=timeout_seconds)
    if asr_backend == "funasr_server":
        from personal_context_node.adapters.asr.persistent_command import PersistentCommandASRAdapter
        if asr_command:
            command = shlex.split(asr_command)
        elif asr_mode == "diarize":
            # Opt-in whole-file Paraformer+CAM++ diarization server: emits per-sentence
            # text+speaker+timestamps. Pin the full argv so the resident wrapper boots the
            # configured models/device/language. Note: diarize wrapper does not accept --precision.
            command = [
                sys.executable, str(_REPO_ROOT / "scripts/funasr_paraformer_diarize_wrapper.py"), "--server",
                "--model", asr_diarize_model,
                "--vad-model", "fsmn-vad",
                "--punc-model", asr_punc_model,
                "--spk-model", asr_spk_model,
                "--spk-mode", asr_spk_mode,
                "--device", asr_device,
                "--language", language,
            ]
            if asr_preset_spk_num is not None:
                command.extend(["--preset-spk-num", str(asr_preset_spk_num)])
        else:
            command = [sys.executable, str(_REPO_ROOT / "scripts/funasr_sensevoice_wrapper.py"), "--server",
                       "--model", model_id, "--model-version", model_version, "--device", asr_device, "--language", language]
        if not asr_command and asr_precision == "fp16":
            command.extend(["--precision", "fp16"])
        return PersistentCommandASRAdapter(command=command, timeout_seconds=timeout_seconds, model_version=model_version)
    if asr_backend == "funasr":
        command = (
            shlex.split(asr_command)
            if asr_command
            else [
                "python3",
                "scripts/funasr_sensevoice_wrapper.py",
                "--model",
                model_id,
                "--model-version",
                model_version,
                "--language",
                language,
            ]
        )
        if not asr_command and asr_precision == "fp16":
            command.extend(["--precision", "fp16"])
        return CommandASRAdapter(command=command, timeout_seconds=timeout_seconds)
    if asr_backend in {"faster_whisper", "mlx_whisper", "whisper"}:
        from personal_context_node.adapters.asr.persistent_command import PersistentCommandASRAdapter

        engine_flag = {
            "faster_whisper": "faster-whisper",
            "mlx_whisper": "mlx-whisper",
            "whisper": "auto",
        }[asr_backend]
        if asr_command:
            command = shlex.split(asr_command)
        else:
            command = [
                sys.executable,
                str(_REPO_ROOT / "scripts/whisper_asr_wrapper.py"),
                "--server",
                "--engine",
                engine_flag,
                "--language",
                language,
                "--device",
                asr_device,
                "--precision",
                asr_precision,
            ]
            if model_id and model_id != "iic/SenseVoiceSmall":
                command.extend(["--model", model_id])
            if model_version and model_version != "funasr-sensevoice-local":
                command.extend(["--model-version", model_version])
        adapter = PersistentCommandASRAdapter(
            command=command,
            timeout_seconds=timeout_seconds,
            model_version=model_version if model_version != "funasr-sensevoice-local" else f"{engine_flag}-local",
        )
        adapter.model_name = engine_flag
        return adapter
    raise ValueError(
        "asr_backend must be 'mock', 'command', 'funasr', 'funasr_server', "
        "'faster_whisper', 'mlx_whisper', or 'whisper'"
    )


def build_llm(*, llm_backend: str, llm_command: str | None, timeout_seconds: float = 3600.0) -> LLMPort:
    if llm_backend == "rule_based":
        return RuleBasedLLMAdapter()
    if llm_backend == "mock":
        return MockLLMAdapter()
    if llm_backend == "command":
        if not llm_command:
            raise ValueError("llm_command is required when llm_backend is 'command'")
        return CommandLLMAdapter(command=shlex.split(llm_command), timeout_seconds=timeout_seconds)
    raise ValueError("llm_backend must be 'rule_based', 'mock', or 'command'")


def build_pipeline_adapters(*, config: AppConfig) -> PipelineAdapters:
    return PipelineAdapters(
        vad=build_vad(
            vad_backend=config.vad_backend,
            vad_command=config.vad_command,
            vad_threshold=config.vad_threshold,
            merge_gap_ms=config.merge_gap_ms,
            min_speech_ms=config.min_speech_ms,
            model_id=config.vad_model_id,
            model_revision=config.vad_model_revision,
            timeout_seconds=config.command_timeout_seconds,
        ),
        asr=build_asr(
            asr_backend=config.asr_backend,
            asr_command=config.asr_command,
            mock_text=None,
            language=config.asr_language,
            model_name=config.asr_model_name,
            model_id=config.asr_model_id,
            model_version=config.asr_model_version,
            timeout_seconds=config.command_timeout_seconds,
            asr_device=config.asr_device,
            asr_mode=config.asr_mode,
            asr_diarize_model=config.asr_diarize_model,
            asr_punc_model=config.asr_punc_model,
            asr_spk_model=config.asr_spk_model,
            asr_spk_mode=config.asr_spk_mode,
            asr_preset_spk_num=config.asr_preset_spk_num,
            asr_precision=config.asr_precision,
        ),
        llm=build_llm(
            llm_backend=config.llm_backend,
            llm_command=config.llm_command,
            timeout_seconds=config.command_timeout_seconds,
        ),
    )
