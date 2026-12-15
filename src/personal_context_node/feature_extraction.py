# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Pipeline-facing feature extraction: CAM++ voiceprints + emotion2vec per audio file.

The ``extract_features`` task is a pure LEAF of the pipeline DAG — it fans in from
``transcribe_diarize``/``asr`` but has no downstream edge, so a slow or failed extraction can
never delay sessions, summaries, or reports. Idempotency comes for free from the pending-scope
queries (a re-run finds fewer or zero pending segments and no-ops), so standard task retry
semantics apply with no bespoke logic here.
"""
from __future__ import annotations

import contextlib
import sys
from pathlib import Path

from personal_context_node.config import AppConfig

_REPO_ROOT = Path(__file__).resolve().parents[2]


def build_extraction_adapters(*, config: AppConfig) -> tuple[object, object]:
    """Build the resident CAM++ embed + emotion2vec adapters from config.

    Mirrors the web worker's default factories (same wrapper commands, same device/precision
    flags) so CLI drains and the pipeline task produce byte-identical artifacts to the manual
    extraction routes. A mock ASR backend gets mock extraction adapters too — the whole model
    stack is stubbed together, keeping run-all/E2E flows hermetic (no funasr subprocess).
    """
    if config.asr_backend == "mock":
        from personal_context_node.adapters.embed.mock import MockEmbedAdapter
        from personal_context_node.adapters.emotion.mock import MockEmotionAdapter

        return (MockEmbedAdapter(), MockEmotionAdapter())

    from personal_context_node.adapters.embed.command import PersistentCommandEmbedAdapter
    from personal_context_node.adapters.emotion.command import PersistentCommandEmotionAdapter

    embed_command = [
        sys.executable, str(_REPO_ROOT / "scripts/funasr_campplus_embed_wrapper.py"), "--server",
        "--device", config.asr_device,
    ]
    emotion_command = [
        sys.executable, str(_REPO_ROOT / "scripts/funasr_emotion2vec_wrapper.py"), "--server",
        "--device", config.asr_device,
    ]
    if config.asr_precision == "fp16":
        embed_command.extend(["--precision", "fp16"])
        emotion_command.extend(["--precision", "fp16"])
    return (
        PersistentCommandEmbedAdapter(command=embed_command),
        PersistentCommandEmotionAdapter(command=emotion_command),
    )


def close_extraction_adapters(adapters: tuple[object, object] | None) -> None:
    """Best-effort close of a (embed, emotion) adapter pair; never raises."""
    if adapters is None:
        return
    for adapter in adapters:
        with contextlib.suppress(Exception):
            adapter.close()


def extract_features_for_audio_file(
    *,
    config: AppConfig,
    audio_file_id: str,
    embed: object | None = None,
    emotion: object | None = None,
) -> dict:
    """Run bounded embedding (+ optional emotion) passes over ONE audio file."""
    from personal_context_node.speaker_embeddings import (
        extract_pending_embeddings,
        extract_pending_embeddings_and_emotions,
    )

    owned = embed is None or (config.enable_emotion_extraction and emotion is None)
    if owned:
        built_embed, built_emotion = build_extraction_adapters(config=config)
        embed = embed or built_embed
        emotion = emotion or built_emotion
    batch_size = max(1, int(getattr(config, "extraction_batch_size", 32) or 32))
    try:
        if not getattr(config, "enable_emotion_extraction", True):
            emb = extract_pending_embeddings(
                config=config,
                embed_fn=embed.embed,
                embed_batch_fn=getattr(embed, "embed_batch", None),
                audio_file_id=audio_file_id,
                batch_size=batch_size,
            )
            result = {
                "embedding": emb,
                "emotion": {"emoted": 0, "skipped_missing_audio": 0, "failed": 0, "total": 0, "disabled": True},
            }
        else:
            result = extract_pending_embeddings_and_emotions(
                config=config,
                embed_fn=embed.embed,
                classify_fn=emotion.classify,
                embed_batch_fn=getattr(embed, "embed_batch", None),
                classify_batch_fn=getattr(emotion, "classify_batch", None),
                audio_file_id=audio_file_id,
                batch_size=batch_size,
            )
    finally:
        # Release native caches at file boundaries, even for web-owned adapters.
        # Adapters remain reusable and lazily start a fresh worker on the next file.
        close_extraction_adapters((embed, emotion))
    # Preserve successful rows but expose incomplete work to the bounded task retry policy.
    # Retrying selects only missing artifacts; a worker OOM must never look like success.
    embedding = result.get("embedding", {})
    emotion_result = result.get("emotion", {})
    if embedding.get("failed", 0) > 0 or (
        getattr(config, "enable_emotion_extraction", True) and emotion_result.get("failed", 0) > 0
    ):
        raise RuntimeError(f"feature extraction incomplete for {audio_file_id}: {result}")
    return result
