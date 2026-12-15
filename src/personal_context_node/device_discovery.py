# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from personal_context_node.adapters.file_import.local_directory import LocalDirectoryFileImportAdapter
from personal_context_node.config import AppConfig
from personal_context_node.ingest import imported_source_snapshots_in_conn
from personal_context_node.storage.sqlite import connect, initialize

# If a mounted removable volume blocks on macOS TCC ("Removable Volumes" permission dialog)
# or USB stall, never let `/api/devices` or the auto-ingest watcher freeze indefinitely or pile
# up uninterruptible threads. Remember the blocked volume for a short cooldown and surface a
# clear actionable permission status to the user.
_PROBE_TIMEOUT_SECONDS = 2.5
_BLOCKED_COOLDOWN_SECONDS = 20.0
_PROBE_LOCK = threading.Lock()
_IN_FLIGHT_PROBES: set[str] = set()
_BLOCKED_UNTIL: dict[str, tuple[float, str]] = {}

_TCC_PERMISSION_HINT = (
    "macOS 尚未放行此可移动宗卷的读取权限：请在弹窗点「允许」，或在"
    "「系统设置 → 隐私与安全性 → 文件与文件夹 / 完全磁盘访问权限」为终端/Python 开启权限"
    "（或直接将新录音拖入本地 inbox 目录，系统同样会自动接管处理）。"
)


def _adapter(config: AppConfig) -> LocalDirectoryFileImportAdapter:
    # Always scan mounted removable volumes under `volume_root` even when a fixed local
    # `root_path` (inbox) is also configured; `root_path` is appended separately as kind='known'.
    return LocalDirectoryFileImportAdapter(
        device_roots=[],
        device_label=config.source_device,
        audio_globs=config.dji_mic_3.audio_globs,
        volume_name_patterns=config.dji_mic_3.volume_name_patterns,
        volume_root=config.dji_mic_3.volume_root,
    )


def probe_directory_access(path: Path, *, timeout: float = _PROBE_TIMEOUT_SECONDS) -> tuple[bool, str | None]:
    """Check whether `os.listdir(path)` completes cleanly within `timeout` seconds.

    Returns `(True, None)` when readable, or `(False, reason)` when permission-denied or
    blocked in the kernel (e.g. macOS TCC Removable Volumes gate or stalled USB mount).
    """
    key = str(path)
    now = time.monotonic()
    with _PROBE_LOCK:
        blocked = _BLOCKED_UNTIL.get(key)
        if blocked is not None:
            until, reason = blocked
            if now < until:
                return False, reason
            _BLOCKED_UNTIL.pop(key, None)
        if key in _IN_FLIGHT_PROBES:
            return False, "permission_required"
        _IN_FLIGHT_PROBES.add(key)

    result: dict[str, object] = {"ok": False, "reason": "permission_required"}
    done = threading.Event()

    def _run() -> None:
        try:
            os.listdir(path)
            result["ok"] = True
            result["reason"] = None
        except PermissionError:
            result["ok"] = False
            result["reason"] = "permission_required"
        except OSError as exc:
            result["ok"] = False
            result["reason"] = f"io_error:{exc.errno or 'unknown'}"
        finally:
            with _PROBE_LOCK:
                _IN_FLIGHT_PROBES.discard(key)
                if result["ok"]:
                    _BLOCKED_UNTIL.pop(key, None)
            done.set()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    finished = done.wait(timeout=timeout)
    if not finished:
        with _PROBE_LOCK:
            _BLOCKED_UNTIL[key] = (time.monotonic() + _BLOCKED_COOLDOWN_SECONDS, "permission_required")
        return False, "permission_required"
    ok = bool(result["ok"])
    reason = str(result["reason"]) if result["reason"] else None
    if not ok and reason:
        with _PROBE_LOCK:
            _BLOCKED_UNTIL[key] = (time.monotonic() + _BLOCKED_COOLDOWN_SECONDS, reason)
    return ok, reason


def discover_import_sources(*, config: AppConfig) -> list[dict[str, object]]:
    """Detected mounted recorder volumes (kind='device') plus configured known sources
    (kind='known'), each with an unseen `audio_count` and safe macOS access status."""
    adapter = _adapter(config)
    sources: list[dict[str, object]] = []
    seen: set[str] = set()
    conn = connect(config.database_path)
    try:
        initialize(conn)
        imported = imported_source_snapshots_in_conn(conn)
        for device in adapter.discover_devices():
            root = str(device.root_path)
            seen.add(root)
            readable, reason = probe_directory_access(device.root_path)
            if not readable:
                sources.append(
                    {
                        "kind": "device",
                        "device_id": device.device_id,
                        "label": f"{device.label} ({device.root_path.name})",
                        "root_path": root,
                        "audio_count": 0,
                        "access_status": reason or "permission_required",
                        "access_hint": _TCC_PERMISSION_HINT,
                    }
                )
                continue
            try:
                device_files = adapter.discover_audio_files(device)
                unseen = sum(
                    1
                    for source in device_files
                    if (str(source.source_path), source.size_bytes, source.mtime_ns) not in imported
                )
            except OSError:
                sources.append(
                    {
                        "kind": "device",
                        "device_id": device.device_id,
                        "label": f"{device.label} ({device.root_path.name})",
                        "root_path": root,
                        "audio_count": 0,
                        "access_status": "permission_required",
                        "access_hint": _TCC_PERMISSION_HINT,
                    }
                )
                continue
            sources.append(
                {
                    "kind": "device",
                    "device_id": device.device_id,
                    "label": f"{device.label} ({device.root_path.name})",
                    "root_path": root,
                    "audio_count": unseen,
                    "access_status": "ok",
                }
            )
        # Known source: the configured local inbox root (e.g. dji_mic_3.root_path), shown even
        # when no USB volume is mounted so users can always inspect or drop files there.
        known_root = config.dji_mic_3.root_path
        if known_root is not None and str(known_root) not in seen and known_root.exists():
            from personal_context_node.ingest import scan_audio_files_recursive

            known_files = scan_audio_files_recursive(source_dir=known_root).files
            sources.append(
                {
                    "kind": "known",
                    "device_id": str(known_root),
                    "label": config.source_device,
                    "root_path": str(known_root),
                    "audio_count": sum(
                        1
                        for path in known_files
                        if _path_snapshot(path) not in imported
                    ),
                    "access_status": "ok",
                }
            )
    finally:
        conn.close()
    return sources


def _path_snapshot(path: Path) -> tuple[str, int, int]:
    stat = path.stat()
    return (str(path), stat.st_size, stat.st_mtime_ns)
