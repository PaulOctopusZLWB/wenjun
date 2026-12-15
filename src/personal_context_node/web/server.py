# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import contextlib
import resource
from pathlib import Path

import uvicorn

from personal_context_node.speaker_embeddings import warm_projection_engine
from personal_context_node.web.app import create_app
from personal_context_node.web.config import load_web_config
from personal_context_node.web.projection_cancellation import warm_projection_worker

_DEFAULT_MIN_OPEN_FILES = 65_536


def ensure_open_file_limit(min_soft: int = _DEFAULT_MIN_OPEN_FILES) -> tuple[int, int]:
    """Lift macOS launchd's legacy 256-FD soft limit so concurrent SQLite/SSE/worker I/O cannot starve."""
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    except (AttributeError, OSError, ValueError):
        return (0, 0)
    if soft >= min_soft:
        return (soft, hard)
    target = min_soft if (hard == resource.RLIM_INFINITY or hard < 0) else min(min_soft, hard)
    if target > soft:
        with contextlib.suppress(OSError, ValueError):
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
            soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    return (soft, hard)


def run_web_server(
    *,
    config_path: Path | None,
    data_dir: Path | None,
    obsidian_vault: Path | None,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> None:
    if host not in {"127.0.0.1", "0.0.0.0"}:
        raise ValueError("web server host must be 127.0.0.1 or 0.0.0.0")
    ensure_open_file_limit()
    config = load_web_config(config_path=config_path, data_dir=data_dir, obsidian_vault=obsidian_vault)
    # Pre-JIT the UMAP/numba stack while uvicorn boots so the first voiceprint-map request
    # doesn't pay the ~10s import + compile cost. Daemon thread; only the real server does this
    # (tests build apps via create_app and must not spawn warmup CPU load).
    warm_projection_engine()
    # Wait only for the subprocess to start; its JIT warmup continues in the background.
    warm_projection_worker().join()
    uvicorn.run(create_app(config=config), host=host, port=port)
