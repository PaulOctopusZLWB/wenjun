# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import json
import subprocess
import threading

from personal_context_node.adapters.worker_safety import FeatureWorkerSafety


class PersistentCommandEmotionAdapter(FeatureWorkerSafety):
    """Keeps a --server emotion2vec wrapper resident: one audio path in, one emotion JSON line
    out, so the model loads once per extraction run instead of once per segment.

    Mirrors PersistentCommandEmbedAdapter's subprocess lifecycle: lazy-spawn on first classify, a
    bounded readline so a stalled server can't hang past timeout_seconds, and a prompt kill in
    close() (the server is stateless). The wire protocol is the emotion wrapper's: an input line
    ``{"segment_id", "audio_path"}`` produces an output line ``{"segment_id", "label", "scores"}``
    or ``{"segment_id", "error": ...}``.
    """

    def __init__(self, *, command: list[str], timeout_seconds: float = 3600.0) -> None:
        if not command:
            raise ValueError("emotion server command must not be empty")
        self.command = command
        self.timeout_seconds = timeout_seconds
        self._proc: subprocess.Popen[str] | None = None

    def _ensure(self) -> subprocess.Popen[str]:
        return self._safe_ensure("emotion")

    def _readline_with_timeout(self, proc: "subprocess.Popen[str]") -> str | None:
        # Bound the blocking readline so a server that stalls -- including after flushing a partial,
        # newline-less line -- can't hang past timeout_seconds. Returns None on timeout, "" on EOF,
        # or the line. The caller close()s on timeout, which unblocks the daemon reader thread.
        holder: list[str] = []

        def _read() -> None:
            try:
                holder.append(proc.stdout.readline())
            except (OSError, ValueError):
                pass

        reader = threading.Thread(target=_read, daemon=True)
        reader.start()
        reader.join(self.timeout_seconds)
        if reader.is_alive():
            return None
        return holder[0] if holder else ""

    def classify(self, audio_path: str) -> dict:
        proc = self._ensure()
        try:
            proc.stdin.write(json.dumps({"segment_id": "_", "audio_path": audio_path}) + "\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            self.close()
            raise RuntimeError("emotion server stdin closed") from exc
        line = self._readline_with_timeout(proc)
        if line is None:
            # The server is still working (or stalled mid-line); its result would later desync the
            # one-line-in/one-line-out protocol. Kill the poisoned process so the next call spawns a
            # fresh server with an empty pipe.
            self.close()
            raise RuntimeError(f"emotion server timed out after {self.timeout_seconds:g}s")
        if not line:
            self.close()
            raise RuntimeError(self._worker_failure("emotion"))
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            self.close()
            raise RuntimeError(f"invalid emotion server JSON: {exc}") from exc
        if "error" in payload:
            raise RuntimeError(f"emotion server error: {payload['error']}")
        return {"label": payload["label"], "scores": payload["scores"]}

    def classify_batch(self, items: list[tuple[str, str]]) -> list[dict]:
        """Classify a bucket of segments in one wire round-trip; results in input order.

        ``items`` is ``[(segment_id, audio_path), ...]``. Each returned entry is the server's
        per-item payload — ``{"segment_id", "label", "scores"}`` or ``{"segment_id", "error"}`` —
        so a bad wav inside the bucket does NOT raise here; only protocol-level failures (timeout,
        EOF, bad JSON, result-count mismatch) raise, killing the poisoned server like classify().
        """
        if not items:
            return []
        proc = self._ensure()
        request = {"batch": [{"segment_id": sid, "audio_path": path} for sid, path in items]}
        try:
            proc.stdin.write(json.dumps(request) + "\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            self.close()
            raise RuntimeError("emotion server stdin closed") from exc
        line = self._readline_with_timeout(proc)
        if line is None:
            self.close()
            raise RuntimeError(f"emotion server timed out after {self.timeout_seconds:g}s")
        if not line:
            self.close()
            raise RuntimeError(self._worker_failure("emotion"))
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            self.close()
            raise RuntimeError(f"invalid emotion server JSON: {exc}") from exc
        results = payload.get("results")
        if not isinstance(results, list) or len(results) != len(items):
            # A malformed/short reply means the stream can no longer be trusted to stay in
            # one-line-in/one-line-out sync — kill the server so the next call starts clean.
            self.close()
            got = len(results) if isinstance(results, list) else None
            raise RuntimeError(f"emotion server batch returned {got} results for {len(items)} items")
        return results

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None or proc.poll() is not None:
            self._finish_diagnostics()
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        # The server may be blocked mid-inference, so don't wait on a graceful EOF exit -- kill
        # promptly (it is stateless) and reap so close() returns fast and leaves no zombie.
        proc.kill()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        self._finish_diagnostics()

    def __del__(self) -> None:  # best-effort cleanup if the caller forgets to close()
        try:
            self.close()
        except Exception:
            pass
