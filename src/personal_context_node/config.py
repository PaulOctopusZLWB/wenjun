# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

from pathlib import Path
from typing import Any
import tomllib

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DeviceDiscoveryConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    enabled: bool = True
    volume_root: Path = Path("/Volumes")
    root_path: Path | None = None
    volume_name_patterns: tuple[str, ...] = ("DJI*", "MIC*", "NO NAME")
    audio_globs: tuple[str, ...] = ("**/*.WAV", "**/*.wav", "**/*.M4A", "**/*.m4a")
    stable_seconds: int = 10
    auto_ingest: bool = False
    auto_poll_seconds: float = Field(default=6.0, ge=1.0, le=3600.0)
    auto_notify: bool = True


class AudioProcessingConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    target_sample_rate_hz: int = 16_000
    target_channels: int = 1
    target_sample_format: str = "s16"


class AppConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    data_dir: Path = Path("data")
    raw_audio_path: Path | None = None
    work_audio_path: Path | None = None
    database_file_path: Path | None = None
    obsidian_vault: Path = Path("~/Documents/WenJun/PersonalContext")
    protected_obsidian_vaults: tuple[Path, ...] = ()
    nas_archive_root: Path = Path("/Volumes/NAS/PersonalContext")
    identity_dir_path: Path | None = None
    source_device: str = "DJI Mic 3"
    owner_did: str = "did:key:local-owner"
    identity_key_path: Path | None = None
    vad_backend: str = "mock"
    vad_command: str | None = None
    vad_threshold: float = 0.03
    vad_model_id: str = "fsmn-vad"
    vad_model_revision: str | None = None
    min_speech_ms: int = 300
    merge_gap_ms: int = 800
    max_chunk_ms: int = 120_000
    chunk_overlap_ms: int = 1_000
    asr_backend: str = "mock"
    asr_command: str | None = None
    asr_language: str = "zh"
    asr_model_name: str = "sensevoice"
    asr_model_id: str = "iic/SenseVoiceSmall"
    asr_model_version: str = "funasr-sensevoice-local"
    asr_device: str = "mps"
    # Inference numeric precision for the funasr wrappers (asr/embed/emotion). Defaults to fp32
    # (safe everywhere); "fp16" trades a little accuracy for speed/memory on GPU-ish backends. The
    # wrappers themselves fall back to fp32 with a warning if fp16 conversion fails (e.g. on MPS).
    asr_precision: str = "fp32"
    asr_mode: str = "chunk"
    asr_diarize_model: str = "paraformer-zh"
    asr_punc_model: str = "ct-punc"
    asr_spk_model: str = "cam++"
    asr_spk_mode: str = "punc_segment"
    asr_preset_spk_num: int | None = None
    llm_backend: str = "rule_based"
    llm_command: str | None = None
    send_person_names: bool = True
    send_speaker_labels: bool = True
    require_accepted_transcripts: bool = False
    # Speaker-first gate: when on, a day does not advance from ASR to session_derive until every
    # active segment that day is attributed to a person (identify-who-then-review the content).
    require_identified_speakers: bool = False
    # Automatically pre-mark newly transcribed segments strictly shorter than this duration (ms)
    # into the canonical non_speaker bucket ("噪音/多人") with source='auto_short' so sub-500ms
    # fillers/blips do not clutter new sessions as unidentified voices. Set 0 to disable.
    auto_noise_short_ms: int = 500
    max_chunk_tokens: int = 6000
    archive_backend: str = "filesystem"
    archive_command: str | None = None
    command_timeout_seconds: float = 3600.0
    edit_grace_seconds: int = 120
    task_lease_seconds: int = 1800
    task_max_retries: int = 3
    task_retry_backoff_seconds: int = 60
    session_gap_minutes: int = 20
    session_cross_midnight_policy: str = "start_date"
    # When False (default), the pipeline stops after session_derive; summarize_session /
    # daily_generate / obsidian_publish are manual (per-session 观点 generate + manual publish).
    # True restores the old auto-chain (session_derive → summarize_session → daily_generate →
    # obsidian_publish fires automatically as upstream tasks succeed).
    pipeline_auto_viewpoints: bool = False
    # Number of concurrent drain workers. 1 = the historical single-threaded drain. When >1,
    # one worker owns the GPU-bound stages (vad/asr/transcribe_diarize — their resident model
    # adapters are single-subprocess and not reentrant) and the others run CPU-bound stages
    # (session_derive/summarize/daily/publish/archive) in parallel.
    pipeline_workers: int = 1
    knowledge_auto_inventory: bool = False
    knowledge_vault: Path | None = None
    knowledge_topic_dirs: tuple[str, ...] = ()
    knowledge_poll_seconds: float = Field(default=15.0, ge=1, le=3600)
    knowledge_runner: str = "external_agent"  # external_agent | llm_api | codex_cli
    knowledge_api_base_url: str | None = None
    knowledge_api_model: str | None = None
    knowledge_api_key_env: str = "PCN_KNOWLEDGE_API_KEY"
    dingtalk_priors_enabled: bool = False
    ics_prior_paths: tuple[Path, ...] = ()
    ics_prior_urls: tuple[str, ...] = ()
    # Feature extraction (CAM++ voiceprint + optional emotion2vec) tuning. batch_size caps how many
    # same-duration-bucket segments ride one funasr generate() call; auto gates the
    # transcribe/asr → extract_features pipeline edge (a pure leaf — never blocks sessions).
    extraction_batch_size: int = 32
    pipeline_auto_extract_features: bool = True
    enable_emotion_extraction: bool = True
    # Automatic per-session speaker identification (simplified 3-step pipeline leaf):
    #   1. Session-centered duration-core clustering (UMAP-2D + HDBSCAN + 192D cosine merge)
    #   2. Cluster-First Clean Core Centroid + Cohort Z-Score + session/DingTalk priors
    #   3. In-session graph anchor propagation (1% blind share prune disabled by default)
    pipeline_auto_identify: bool = True
    identify_threshold: float = 0.5
    identify_min_session_share: float = 0.01
    identify_enable_low_share_prune: bool = False
    identify_min_cluster_size: int = 15
    identify_session_centering_alpha: float = 0.5
    identify_cluster_core_min_ms: int = 800
    identify_cluster_merge_cos: float = 0.60
    identify_cohort_z_threshold: float = 4.5
    identify_raw_sim_floor: float = 0.44
    identify_min_margin: float = 0.10
    log_dir_path: Path | None = None
    log_level: str = "INFO"
    dji_mic_3: DeviceDiscoveryConfig = DeviceDiscoveryConfig()
    audio: AudioProcessingConfig = AudioProcessingConfig()

    @field_validator("command_timeout_seconds")
    @classmethod
    def _validate_command_timeout_seconds(cls, value: float) -> float:
        # A non-positive timeout makes every external command time out before doing any work
        # (burning ASR/VAD/LLM retries; archive always pending). Fail fast at config load.
        if value <= 0:
            raise ValueError("commands.timeout_seconds must be positive")
        return value

    @field_validator("extraction_batch_size")
    @classmethod
    def _validate_extraction_batch_size(cls, value: int) -> int:
        if value < 1:
            raise ValueError("extraction.batch_size must be >= 1")
        return value

    @field_validator(
        "identify_threshold",
        "identify_min_session_share",
        "identify_session_centering_alpha",
        "identify_cluster_merge_cos",
        "identify_raw_sim_floor",
        "identify_min_margin",
    )
    @classmethod
    def _validate_identify_fractions(cls, value: float) -> float:
        if not (0.0 <= value <= 1.0):
            raise ValueError("identify threshold/share values must be in [0, 1]")
        return value

    @field_validator("auto_noise_short_ms")
    @classmethod
    def _validate_auto_noise_short_ms(cls, value: int) -> int:
        if value < 0:
            raise ValueError("speakers.auto_noise_short_ms must be >= 0")
        return value

    @field_validator("identify_cluster_core_min_ms")
    @classmethod
    def _validate_identify_core_ms(cls, value: int) -> int:
        if value < 0:
            raise ValueError("identify.cluster_core_min_ms must be >= 0")
        return value

    @field_validator("identify_cohort_z_threshold")
    @classmethod
    def _validate_identify_z(cls, value: float) -> float:
        if value < 0.0:
            raise ValueError("identify.cohort_z_threshold must be >= 0")
        return value

    @field_validator("identify_min_cluster_size")
    @classmethod
    def _validate_identify_min_cluster_size(cls, value: int) -> int:
        if value < 2:
            raise ValueError("identify.min_cluster_size must be >= 2")
        return value

    @field_validator("asr_precision")
    @classmethod
    def _validate_asr_precision(cls, value: str) -> str:
        if value not in ("fp32", "fp16"):
            raise ValueError("asr.precision must be 'fp32' or 'fp16'")
        return value

    @classmethod
    def from_toml(cls, path: Path, **overrides: Any) -> "AppConfig":
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        base_dir = path.parent
        paths = raw.get("paths", {})
        vad = raw.get("vad", {})
        asr = raw.get("asr", {})
        llm = raw.get("llm", {})
        obsidian = raw.get("obsidian", {})
        archive = raw.get("archive", {})
        commands = raw.get("commands", {})
        identity = raw.get("identity", {})
        device = raw.get("device", {})
        dji_mic_3 = device.get("dji_mic_3", {})
        audio = raw.get("audio", {})
        tasks = raw.get("tasks", {})
        session = raw.get("session", {})
        speakers = raw.get("speakers", {})
        logging_cfg = raw.get("logging", {})
        values: dict[str, Any] = {
            "data_dir": _resolve_path(base_dir, paths.get("data_dir", cls.model_fields["data_dir"].default)),
            "raw_audio_path": _optional_resolve_path(base_dir, paths.get("raw_audio_dir")),
            "work_audio_path": _optional_resolve_path(base_dir, paths.get("work_audio_dir")),
            "database_file_path": _optional_resolve_path(base_dir, paths.get("sqlite_path")),
            "obsidian_vault": _resolve_path(base_dir, paths.get("obsidian_vault", cls.model_fields["obsidian_vault"].default)),
            "nas_archive_root": _resolve_path(base_dir, paths.get("nas_archive_root", cls.model_fields["nas_archive_root"].default)),
            "identity_dir_path": _optional_resolve_path(base_dir, paths.get("identity_dir")),
            "owner_did": identity.get("owner_did", cls.model_fields["owner_did"].default),
            "identity_key_path": _optional_resolve_path(base_dir, identity.get("signing_key_path")),
            "vad_backend": vad.get("backend", cls.model_fields["vad_backend"].default),
            "vad_command": vad.get("command", cls.model_fields["vad_command"].default),
            "vad_threshold": vad.get("threshold", cls.model_fields["vad_threshold"].default),
            "vad_model_id": vad.get("model_id", cls.model_fields["vad_model_id"].default),
            "vad_model_revision": vad.get("model_revision", cls.model_fields["vad_model_revision"].default),
            "min_speech_ms": vad.get("min_speech_ms", cls.model_fields["min_speech_ms"].default),
            "merge_gap_ms": vad.get("merge_gap_ms", cls.model_fields["merge_gap_ms"].default),
            "max_chunk_ms": vad.get("max_chunk_ms", cls.model_fields["max_chunk_ms"].default),
            "chunk_overlap_ms": vad.get("chunk_overlap_ms", cls.model_fields["chunk_overlap_ms"].default),
            "asr_backend": asr.get("backend", cls.model_fields["asr_backend"].default),
            "asr_command": asr.get("command", cls.model_fields["asr_command"].default),
            "asr_language": asr.get("language", cls.model_fields["asr_language"].default),
            "asr_model_name": asr.get("model_name", cls.model_fields["asr_model_name"].default),
            "asr_model_id": asr.get("model_id", cls.model_fields["asr_model_id"].default),
            "asr_model_version": asr.get("model_version", cls.model_fields["asr_model_version"].default),
            "asr_device": asr.get("device", cls.model_fields["asr_device"].default),
            "asr_precision": asr.get("precision", cls.model_fields["asr_precision"].default),
            "asr_mode": asr.get("mode", cls.model_fields["asr_mode"].default),
            "asr_diarize_model": asr.get("diarize_model", cls.model_fields["asr_diarize_model"].default),
            "asr_punc_model": asr.get("punc_model", cls.model_fields["asr_punc_model"].default),
            "asr_spk_model": asr.get("spk_model", cls.model_fields["asr_spk_model"].default),
            "asr_spk_mode": asr.get("spk_mode", cls.model_fields["asr_spk_mode"].default),
            "asr_preset_spk_num": asr.get("preset_spk_num", cls.model_fields["asr_preset_spk_num"].default),
            "llm_backend": llm.get("backend", cls.model_fields["llm_backend"].default),
            "llm_command": llm.get("command", cls.model_fields["llm_command"].default),
            "send_person_names": llm.get("send_person_names", cls.model_fields["send_person_names"].default),
            "send_speaker_labels": llm.get("send_speaker_labels", cls.model_fields["send_speaker_labels"].default),
            "require_accepted_transcripts": llm.get(
                "require_accepted_transcripts",
                cls.model_fields["require_accepted_transcripts"].default,
            ),
            "require_identified_speakers": speakers.get(
                "require_identified_speakers",
                cls.model_fields["require_identified_speakers"].default,
            ),
            "auto_noise_short_ms": speakers.get(
                "auto_noise_short_ms",
                cls.model_fields["auto_noise_short_ms"].default,
            ),
            "max_chunk_tokens": llm.get("max_chunk_tokens", cls.model_fields["max_chunk_tokens"].default),
            "archive_backend": archive.get("backend", cls.model_fields["archive_backend"].default),
            "archive_command": archive.get("command", cls.model_fields["archive_command"].default),
            "command_timeout_seconds": commands.get(
                "timeout_seconds", cls.model_fields["command_timeout_seconds"].default
            ),
            "edit_grace_seconds": obsidian.get("edit_grace_seconds", cls.model_fields["edit_grace_seconds"].default),
            "protected_obsidian_vaults": tuple(
                _resolve_path(base_dir, p) for p in (obsidian.get("protected_vaults") or ())
            ),
            "task_lease_seconds": tasks.get("lease_seconds", cls.model_fields["task_lease_seconds"].default),
            "task_max_retries": tasks.get("max_retries", cls.model_fields["task_max_retries"].default),
            "task_retry_backoff_seconds": tasks.get(
                "retry_backoff_seconds", cls.model_fields["task_retry_backoff_seconds"].default
            ),
            "session_gap_minutes": session.get("session_gap_minutes", cls.model_fields["session_gap_minutes"].default),
            "session_cross_midnight_policy": session.get(
                "cross_midnight_policy",
                cls.model_fields["session_cross_midnight_policy"].default,
            ),
            "pipeline_auto_viewpoints": raw.get("pipeline", {}).get(
                "auto_viewpoints",
                cls.model_fields["pipeline_auto_viewpoints"].default,
            ),
            "pipeline_workers": raw.get("pipeline", {}).get(
                "workers",
                cls.model_fields["pipeline_workers"].default,
            ),
            "knowledge_auto_inventory": raw.get("knowledge", {}).get("auto_inventory", False),
            "knowledge_vault": _optional_resolve_path(base_dir, raw.get("knowledge", {}).get("vault")),
            "knowledge_topic_dirs": tuple(
                str(d).strip() for d in (raw.get("knowledge", {}).get("topic_dirs") or ()) if str(d).strip()
            ),
            "knowledge_poll_seconds": raw.get("knowledge", {}).get("poll_seconds", 15.0),
            "knowledge_runner": raw.get("knowledge", {}).get("runner", cls.model_fields["knowledge_runner"].default),
            "knowledge_api_base_url": raw.get("knowledge", {}).get("api_base_url"),
            "knowledge_api_model": raw.get("knowledge", {}).get("api_model"),
            "knowledge_api_key_env": raw.get("knowledge", {}).get(
                "api_key_env", cls.model_fields["knowledge_api_key_env"].default
            ),
            "dingtalk_priors_enabled": raw.get("priors", {}).get(
                "dingtalk_enabled", cls.model_fields["dingtalk_priors_enabled"].default
            ),
            "ics_prior_paths": tuple(
                _resolve_path(base_dir, p) for p in (raw.get("priors", {}).get("ics_paths") or ())
            ),
            "ics_prior_urls": tuple(
                str(u).strip() for u in (raw.get("priors", {}).get("ics_urls") or ()) if str(u).strip()
            ),
            "extraction_batch_size": raw.get("extraction", {}).get(
                "batch_size",
                cls.model_fields["extraction_batch_size"].default,
            ),
            "pipeline_auto_extract_features": raw.get("extraction", {}).get(
                "auto",
                cls.model_fields["pipeline_auto_extract_features"].default,
            ),
            "enable_emotion_extraction": raw.get("features", {}).get(
                "enable_emotion",
                raw.get("extraction", {}).get("enable_emotion", cls.model_fields["enable_emotion_extraction"].default),
            ),
            "pipeline_auto_identify": raw.get("identify", {}).get(
                "auto", cls.model_fields["pipeline_auto_identify"].default
            ),
            "identify_threshold": raw.get("identify", {}).get(
                "threshold", cls.model_fields["identify_threshold"].default
            ),
            "identify_min_session_share": raw.get("identify", {}).get(
                "min_session_share", cls.model_fields["identify_min_session_share"].default
            ),
            "identify_enable_low_share_prune": raw.get("identify", {}).get(
                "enable_low_share_prune", cls.model_fields["identify_enable_low_share_prune"].default
            ),
            "identify_min_cluster_size": raw.get("identify", {}).get(
                "min_cluster_size", cls.model_fields["identify_min_cluster_size"].default
            ),
            "identify_session_centering_alpha": raw.get("identify", {}).get(
                "session_centering_alpha", cls.model_fields["identify_session_centering_alpha"].default
            ),
            "identify_cluster_core_min_ms": raw.get("identify", {}).get(
                "cluster_core_min_ms", cls.model_fields["identify_cluster_core_min_ms"].default
            ),
            "identify_cluster_merge_cos": raw.get("identify", {}).get(
                "cluster_merge_cos", cls.model_fields["identify_cluster_merge_cos"].default
            ),
            "identify_cohort_z_threshold": raw.get("identify", {}).get(
                "cohort_z_threshold", cls.model_fields["identify_cohort_z_threshold"].default
            ),
            "identify_raw_sim_floor": raw.get("identify", {}).get(
                "raw_sim_floor", cls.model_fields["identify_raw_sim_floor"].default
            ),
            "identify_min_margin": raw.get("identify", {}).get(
                "min_margin", cls.model_fields["identify_min_margin"].default
            ),
            "log_dir_path": _optional_resolve_path(base_dir, logging_cfg.get("log_dir")),
            "log_level": logging_cfg.get("level", cls.model_fields["log_level"].default),
            "dji_mic_3": _device_config(base_dir, dji_mic_3),
            "audio": _audio_config(audio),
        }
        values.update({key: value for key, value in overrides.items() if value is not None})
        return cls(**values)

    @property
    def database_path(self) -> Path:
        if self.database_file_path is not None:
            return self.database_file_path
        return self.data_dir / "db" / "personal_context.sqlite"

    @property
    def raw_audio_dir(self) -> Path:
        if self.raw_audio_path is not None:
            return self.raw_audio_path
        return self.data_dir / "audio" / "raw"

    @property
    def work_audio_dir(self) -> Path:
        if self.work_audio_path is not None:
            return self.work_audio_path
        return self.data_dir / "audio" / "work"

    @property
    def log_dir(self) -> Path:
        if self.log_dir_path is not None:
            return self.log_dir_path
        return self.data_dir / "logs"

    @property
    def identity_dir(self) -> Path:
        if self.identity_dir_path is not None:
            return self.identity_dir_path
        return self.data_dir

    @property
    def signing_key_path(self) -> Path:
        if self.identity_key_path is not None:
            if self.identity_key_path.is_absolute():
                return self.identity_key_path
            return self.data_dir / self.identity_key_path
        return self.data_dir / "keys" / "pcn_ed25519.key"


def _resolve_path(base_dir: Path, value: object) -> Path:
    # Expand a leading ~ so the documented `identity_dir = "~/.personal-context-node"`
    # (§30.1/§32) resolves under $HOME, not a literal "~" dir inside the config dir.
    path = Path(str(value)).expanduser()
    if path.is_absolute():
        return path.resolve(strict=False)
    return (base_dir / path).resolve(strict=False)


def _optional_resolve_path(base_dir: Path, value: object | None) -> Path | None:
    if value is None:
        return None
    return _resolve_path(base_dir, value)


def _device_config(base_dir: Path, raw: dict[str, Any]) -> DeviceDiscoveryConfig:
    return DeviceDiscoveryConfig(
        enabled=raw.get("enabled", DeviceDiscoveryConfig.model_fields["enabled"].default),
        volume_root=_resolve_path(base_dir, raw.get("volume_root", DeviceDiscoveryConfig.model_fields["volume_root"].default)),
        root_path=_optional_resolve_path(base_dir, raw.get("root_path")),
        volume_name_patterns=tuple(raw.get("volume_name_patterns", DeviceDiscoveryConfig.model_fields["volume_name_patterns"].default)),
        audio_globs=tuple(raw.get("audio_globs", DeviceDiscoveryConfig.model_fields["audio_globs"].default)),
        stable_seconds=raw.get("stable_seconds", DeviceDiscoveryConfig.model_fields["stable_seconds"].default),
        auto_ingest=raw.get("auto_ingest", DeviceDiscoveryConfig.model_fields["auto_ingest"].default),
        auto_poll_seconds=raw.get("auto_poll_seconds", DeviceDiscoveryConfig.model_fields["auto_poll_seconds"].default),
        auto_notify=raw.get("auto_notify", DeviceDiscoveryConfig.model_fields["auto_notify"].default),
    )


def _audio_config(raw: dict[str, Any]) -> AudioProcessingConfig:
    return AudioProcessingConfig(
        target_sample_rate_hz=raw.get("target_sample_rate_hz", AudioProcessingConfig.model_fields["target_sample_rate_hz"].default),
        target_channels=raw.get("target_channels", AudioProcessingConfig.model_fields["target_channels"].default),
        target_sample_format=raw.get("target_sample_format", AudioProcessingConfig.model_fields["target_sample_format"].default),
    )
