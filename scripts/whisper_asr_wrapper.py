#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Multilingual local Whisper ASR wrapper for WenJun (闻君).

Supports two MIT-licensed local Whisper engines behind one uniform CLI & resident `--server` protocol:
  - `faster-whisper` (CTranslate2 — ideal for Linux / NVIDIA CUDA / x86 & ARM CPU)
  - `mlx-whisper` (Apple MLX — ideal for Apple Silicon M1/M2/M3/M4 macOS)

Install either optional extra:
  uv sync --extra whisper       # faster-whisper
  uv sync --extra mlx-whisper   # mlx-whisper (macOS Apple Silicon)

Protocol (compatible with PersistentCommandASRAdapter & CommandASRAdapter):
  - Single-shot: `python scripts/whisper_asr_wrapper.py --engine faster-whisper --model large-v3-turbo /path/to/audio.wav`
  - Resident:    `python scripts/whisper_asr_wrapper.py --server --engine auto --model large-v3-turbo`
                 Reads one audio path per stdin line; emits one JSON line per audio file on stdout.
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import traceback
from pathlib import Path
from typing import Any


def _detect_engine(requested: str) -> str:
    req = requested.strip().lower().replace("_", "-")
    if req in {"faster-whisper", "mlx-whisper"}:
        return req
    if req != "auto":
        raise ValueError(f"Unsupported whisper engine: {requested}")
    # Prefer MLX on Apple Silicon when installed; otherwise fall back to faster-whisper.
    if sys.platform == "darwin" and platform.machine() == "arm64":
        try:
            import mlx_whisper  # noqa: F401
            return "mlx-whisper"
        except ImportError:
            pass
    try:
        import faster_whisper  # noqa: F401
        return "faster-whisper"
    except ImportError:
        pass
    try:
        import mlx_whisper  # noqa: F401
        return "mlx-whisper"
    except ImportError:
        return "mlx-whisper" if (sys.platform == "darwin" and platform.machine() == "arm64") else "faster-whisper"


def _normalize_language(language: str | None) -> str | None:
    if not language:
        return None
    cleaned = language.strip().lower()
    if cleaned in {"", "auto", "detect"}:
        return None
    return cleaned


def _faster_whisper_device(device: str) -> str:
    dev = (device or "auto").strip().lower()
    # CTranslate2 supports cuda / cpu / auto (not PyTorch MPS).
    if dev in {"mps", "metal"}:
        return "cpu"
    return dev


def _faster_whisper_compute_type(precision: str, device: str) -> str:
    prec = (precision or "auto").strip().lower()
    if prec == "fp16":
        return "float16" if device == "cuda" else "int8"
    if prec == "fp32":
        return "float32"
    if prec in {"int8", "float16", "float32", "int8_float16"}:
        return prec
    return "float16" if device == "cuda" else "int8"


def _default_model_for_engine(engine: str) -> str:
    if engine == "mlx-whisper":
        return "mlx-community/whisper-large-v3-turbo"
    return "large-v3-turbo"


def _build_payload(
    *,
    segments_out: list[dict[str, Any]],
    detected_language: str,
    model_name: str,
    model_version: str,
) -> dict[str, Any]:
    joined_text = " ".join(seg["text"] for seg in segments_out if seg["text"]).strip()
    return {
        "text": joined_text,
        "language": detected_language or "auto",
        "model_name": model_name,
        "model_version": model_version,
        "segments": segments_out,
    }


def _transcribe_faster_whisper(
    model_obj: Any,
    audio_path: Path,
    *,
    language: str | None,
    model_id: str,
    model_version: str | None,
) -> dict[str, Any]:
    raw_segments, info = model_obj.transcribe(
        str(audio_path),
        language=_normalize_language(language),
        vad_filter=True,
        beam_size=5,
    )
    segments_out: list[dict[str, Any]] = []
    for seg in raw_segments:
        text = str(getattr(seg, "text", "") or "").strip()
        if not text:
            continue
        start_ms = max(0, int(round(float(getattr(seg, "start", 0.0)) * 1000.0)))
        end_ms = max(start_ms + 1, int(round(float(getattr(seg, "end", 0.0)) * 1000.0)))
        segments_out.append(
            {
                "text": text,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "speaker": None,
                "confidence": None,
            }
        )
    detected_lang = str(getattr(info, "language", None) or language or "auto")
    return _build_payload(
        segments_out=segments_out,
        detected_language=detected_lang,
        model_name="faster-whisper",
        model_version=model_version or f"faster-whisper-{model_id}",
    )


def _transcribe_mlx_whisper(
    mlx_mod: Any,
    audio_path: Path,
    *,
    model_id: str,
    language: str | None,
    model_version: str | None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"path_or_hf_repo": model_id}
    lang = _normalize_language(language)
    if lang is not None:
        kwargs["language"] = lang
    raw = mlx_mod.transcribe(str(audio_path), **kwargs)
    segments_out: list[dict[str, Any]] = []
    for seg in raw.get("segments") or []:
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        start_ms = max(0, int(round(float(seg.get("start") or 0.0) * 1000.0)))
        end_ms = max(start_ms + 1, int(round(float(seg.get("end") or 0.0) * 1000.0)))
        segments_out.append(
            {
                "text": text,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "speaker": None,
                "confidence": None,
            }
        )
    if not segments_out and str(raw.get("text") or "").strip():
        segments_out.append(
            {
                "text": str(raw["text"]).strip(),
                "start_ms": 0,
                "end_ms": 1,
                "speaker": None,
                "confidence": None,
            }
        )
    detected_lang = str(raw.get("language") or language or "auto")
    return _build_payload(
        segments_out=segments_out,
        detected_language=detected_lang,
        model_name="mlx-whisper",
        model_version=model_version or f"mlx-whisper-{model_id}",
    )


def _load_backend(engine: str, *, model_id: str, device: str, precision: str) -> Any:
    if engine == "faster-whisper":
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            print(
                "faster-whisper is not installed. Run `uv sync --extra whisper` to enable faster-whisper.",
                file=sys.stderr,
            )
            raise SystemExit(2)
        resolved_device = _faster_whisper_device(device)
        compute_type = _faster_whisper_compute_type(precision, resolved_device)
        return WhisperModel(model_id, device=resolved_device, compute_type=compute_type)

    if engine == "mlx-whisper":
        try:
            import mlx_whisper
        except ImportError:
            print(
                "mlx-whisper is not installed. Run `uv sync --extra mlx-whisper` on Apple Silicon macOS.",
                file=sys.stderr,
            )
            raise SystemExit(2)
        return mlx_whisper

    print(f"Unsupported whisper engine: {engine}", file=sys.stderr)
    raise SystemExit(2)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run faster-whisper or mlx-whisper and emit WenJun ASR JSON.")
    parser.add_argument(
        "--engine",
        default="auto",
        choices=["auto", "faster-whisper", "mlx-whisper"],
        help="Whisper runtime backend (auto picks mlx-whisper on Apple Silicon when available, else faster-whisper).",
    )
    parser.add_argument("--model", default=None, help="Whisper model name or Hugging Face repo ID.")
    parser.add_argument("--model-version", default=None, help="Explicit model_version tag recorded in transcripts.")
    parser.add_argument("--language", default="auto", help="ISO language code (e.g. zh, en, ja) or 'auto'.")
    parser.add_argument("--device", default="auto", help="Device for faster-whisper (auto, cuda, cpu).")
    parser.add_argument("--precision", default="auto", help="Precision/compute type (auto, fp16, fp32, int8).")
    parser.add_argument("--server", action="store_true", help="Keep model resident; read audio paths from stdin.")
    parser.add_argument("audio_path", nargs="?", help="Input audio file path (single-shot mode).")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    engine = _detect_engine(args.engine)
    model_id = args.model or _default_model_for_engine(engine)
    backend_obj = _load_backend(engine, model_id=model_id, device=args.device, precision=args.precision)

    def _run_one(path: Path) -> dict[str, Any]:
        if engine == "faster-whisper":
            return _transcribe_faster_whisper(
                backend_obj,
                path,
                language=args.language,
                model_id=model_id,
                model_version=args.model_version,
            )
        return _transcribe_mlx_whisper(
            backend_obj,
            path,
            model_id=model_id,
            language=args.language,
            model_version=args.model_version,
        )

    if args.server:
        for raw_line in sys.stdin:
            target = raw_line.strip()
            if not target:
                continue
            try:
                payload = _run_one(Path(target))
            except Exception as exc:
                traceback.print_exc(file=sys.stderr)
                payload = {"error": str(exc)}
            sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
            sys.stdout.flush()
        return 0

    if not args.audio_path:
        print("audio_path is required unless --server is passed", file=sys.stderr)
        return 2
    payload = _run_one(Path(args.audio_path))
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
