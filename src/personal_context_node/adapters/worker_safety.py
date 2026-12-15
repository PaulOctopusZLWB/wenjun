# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Bound resident worker lifetime and retain drained, rotating diagnostics."""
from __future__ import annotations

from collections import deque
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
import threading


class FeatureWorkerSafety:
    max_worker_requests = 16

    def _safe_ensure(self, kind: str):
        if getattr(self, "_worker_requests", 0) >= self.max_worker_requests:
            self.close()
        if self._proc is None or self._proc.poll() is not None:
            if self._proc is not None:
                self._proc.wait()
            self._worker_requests = 0
            self._stderr_tail = deque(maxlen=8)
            log_dir = Path(os.environ.get("PCN_INFERENCE_LOG_DIR", Path.home() / ".local/state/personal-context-node/inference"))
            log_dir.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(log_dir / f"{kind}.log", maxBytes=1024 * 1024, backupCount=2)
            handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
            try:
                self._proc = subprocess.Popen(
                    self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, text=True, start_new_session=True,
                )
            except BaseException:
                handler.close()
                raise
            stream = self._proc.stderr
            tail = self._stderr_tail

            def drain():
                try:
                    # Fixed-size reads also bound a malformed, newline-free diagnostic.
                    while line := stream.readline(4096):
                        tail.append(line.rstrip())
                        handler.emit(logging.LogRecord(kind, logging.INFO, "", 0, line.rstrip(), (), None))
                finally:
                    stream.close()
                    handler.close()

            self._stderr_thread = threading.Thread(target=drain, daemon=True, name=f"{kind}-stderr")
            self._stderr_thread.start()
        self._worker_requests += 1
        return self._proc

    def _finish_diagnostics(self):
        thread = getattr(self, "_stderr_thread", None)
        if thread is not None:
            thread.join(timeout=2)

    def _worker_failure(self, kind: str) -> str:
        tail = " | ".join(getattr(self, "_stderr_tail", ()))
        logging.getLogger(__name__).error("%s worker failed: %s", kind, tail)
        return f"{kind} server exited before returning a result; {tail[-2000:]}"
