# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Bound local inference independently of transcript segment size.

Only model workers import torch/soundfile. A watchdog uses macOS physical footprint
(including compressed memory), not RSS, to catch allocations outside the MPS pool.
"""
from __future__ import annotations

import contextlib
import ctypes
import json
import os
from pathlib import Path
import sys
import tempfile
import threading

GIB = 1024 ** 3
_LIBPROC = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True) if sys.platform == "darwin" else None


class _RUsageInfoV0(ctypes.Structure):
    _fields_ = [("uuid", ctypes.c_byte * 16)] + [
        (name, ctypes.c_uint64) for name in (
            "user", "system", "wakeups", "idle_wakeups", "pageins",
            "wired", "resident", "footprint", "start", "exit",
        )
    ]


def physical_footprint() -> int:
    if sys.platform == "darwin" and _LIBPROC is not None:
        usage = _RUsageInfoV0()
        if _LIBPROC.proc_pid_rusage(os.getpid(), 0, ctypes.byref(usage)) != 0:
            raise OSError(ctypes.get_errno(), "proc_pid_rusage failed")
        return usage.footprint
    # Linux workers: resident pages. Device allocations are bounded separately.
    return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")


def start_memory_guard(device: str, *, limit_bytes: int = 6 * GIB) -> None:
    """Start before loading models; fail closed if footprint monitoring fails."""
    physical_footprint()  # validate the platform before accepting any work

    def monitor():
        while True:
            try:
                used = physical_footprint()
                if used > limit_bytes:
                    raise MemoryError(f"physical footprint {used} exceeds {limit_bytes}")
            except Exception as exc:
                print(f"PCN_MEMORY_GUARD: {exc}", file=sys.stderr, flush=True)
                os._exit(75)  # terminate even if inference is stuck in native code
            threading.Event().wait(0.25)

    threading.Thread(target=monitor, daemon=True, name="memory-guard").start()
    try:
        import torch
    except ImportError:
        return
    if device == "mps" and torch.backends.mps.is_available():
        fraction = min(0.25, limit_bytes / torch.mps.recommended_max_memory())
        torch.mps.set_per_process_memory_fraction(fraction)


def is_oom(exc: BaseException) -> bool:
    message = str(exc).lower()
    return isinstance(exc, MemoryError) or any(
        token in message for token in ("out of memory", "not enough memory", "failed to allocate", "invalid buffer size")
    )


@contextlib.contextmanager
def inference_slot():
    """One heavy extraction call across manual and pipeline worker processes."""
    import fcntl
    path = Path(tempfile.gettempdir()) / f"pcn-inference-{os.getuid()}.lock"
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


class BoundedFeatureModel:
    """Keep short-input outputs intact; aggregate bounded windows for long audio.

    Emotion scores use duration-weighted means. Voiceprints use a normalized,
    duration-weighted mean of unit vectors. Original audio is never modified.
    Lists are processed solo to avoid batch activation spikes and padding changes.
    """

    def __init__(self, model, kind: str, *, device: str = "cpu"):
        self.model = model
        self.kind = kind
        self.device = device
        self.window_seconds = 10 if kind == "emotion" else 15

    def generate(self, input, **kwargs):
        paths = input if isinstance(input, list) else [input]
        kwargs.pop("batch_size", None)
        with inference_slot():
            return [self._one(path, kwargs) for path in paths]

    def _infer(self, path, kwargs):
        try:
            result = self.model.generate(input=str(path), **kwargs)[0]
            if self.kind == "embed":
                value = result["spk_embedding"]
                if hasattr(value, "detach"):
                    result = {**result, "spk_embedding": value.detach().cpu().numpy().copy()}
            stats = {"event": "feature_memory", "kind": self.kind,
                     "physical_footprint": physical_footprint()}
            if self.device == "mps":
                import torch
                if torch.backends.mps.is_available():
                    torch.mps.synchronize()
                    stats["mps_tensor_bytes"] = torch.mps.current_allocated_memory()
                    stats["mps_driver_bytes"] = torch.mps.driver_allocated_memory()
                    torch.mps.empty_cache()
            print(json.dumps(stats), file=sys.stderr, flush=True)
            return result
        except Exception as exc:
            if is_oom(exc):
                print(f"PCN_OOM: {path}: {exc}", file=sys.stderr, flush=True)
                raise SystemExit(75) from exc  # never retry in the damaged process
            raise

    def _one(self, path, kwargs):
        import numpy as np
        import soundfile as sf

        with sf.SoundFile(path) as source:
            if source.samplerate <= 0 or len(source) <= 0 or source.channels > 8:
                raise ValueError("invalid audio metadata")
            seconds = len(source) / source.samplerate
            if seconds > 7200 or source.samplerate > 192000:
                raise ValueError("audio exceeds feature extraction input limits")
            print(json.dumps({"event": "feature_input", "kind": self.kind,
                              "path": str(path), "seconds": seconds,
                              "window_seconds": self.window_seconds}), file=sys.stderr, flush=True)
            if seconds <= self.window_seconds:
                return self._infer(path, kwargs)
            total = 0
            aggregate = None
            labels = None
            with tempfile.TemporaryDirectory(prefix="pcn-feature-") as tmp:
                window_path = Path(tmp) / "window.wav"
                while True:
                    samples = source.read(int(self.window_seconds * source.samplerate), dtype="float32", always_2d=True)
                    if not len(samples):
                        break
                    # A tiny final tail cannot produce model features; preceding windows
                    # already cover the segment. Never pad it into a misleading voiceprint.
                    if len(samples) < source.samplerate * 0.1:
                        break
                    sf.write(window_path, samples, source.samplerate, subtype="FLOAT")
                    result = self._infer(window_path, kwargs)
                    if self.kind == "emotion":
                        if labels is not None and labels != result["labels"]:
                            raise ValueError("emotion labels changed between windows")
                        labels = result["labels"]
                        vector = np.asarray(result["scores"], dtype=np.float64)
                    else:
                        vector = np.asarray(result["spk_embedding"], dtype=np.float64).reshape(-1)
                        vector = vector / max(float(np.linalg.norm(vector)), 1e-12)
                    if not np.all(np.isfinite(vector)):
                        raise ValueError("non-finite window result")
                    aggregate = vector * len(samples) if aggregate is None else aggregate + vector * len(samples)
                    total += len(samples)
            if total == 0:
                raise ValueError("audio contains no usable windows")
            aggregate /= total
            if self.kind == "emotion":
                return {"labels": labels, "scores": aggregate.tolist()}
            norm = float(np.linalg.norm(aggregate))
            if norm < 1e-12:
                raise ValueError("window voiceprints cancel to zero")
            return {"spk_embedding": (aggregate / norm).reshape(1, -1)}
