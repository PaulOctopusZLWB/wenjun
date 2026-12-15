# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Zero-touch automatic USB mic / inbox ingest, pipeline drain, and human-only escalation.

When enabled (`[device.dji_mic_3] auto_ingest = true`), polls mounted recorder volumes
(`/Volumes/NO NAME`, `DJI*`, `MIC*`) and the configured local inbox. Whenever unseen
recordings appear, automatically imports them (read-only on the mic), drains the full
ASR -> voiceprint -> speaker-identify -> session-derive pipeline, syncs DingTalk
Calendar/Minutes priors, refreshes the anonymous voice inventory, and escalates to the
human ONLY if genuinely new/unrecognized voices require human ears to identify.
"""
from __future__ import annotations

import contextlib
import logging
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Callable
from uuid import uuid4

from personal_context_node.config import AppConfig
from personal_context_node.device_discovery import discover_import_sources
from personal_context_node.storage.sqlite import connect, initialize

logger = logging.getLogger(__name__)


def send_macos_notification(*, title: str, message: str, subtitle: str = "") -> bool:
    """Best-effort native macOS desktop notification via osascript."""
    if sys.platform != "darwin":
        return False

    def _esc(text: str) -> str:
        return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")

    parts = [f'display notification "{_esc(message)}" with title "{_esc(title)}"']
    if subtitle:
        parts.append(f'subtitle "{_esc(subtitle)}"')
    script = " ".join(parts)
    try:
        proc = subprocess.run(
            ["/usr/bin/osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _snapshot_voice_state(config: AppConfig) -> tuple[set[str], set[str], set[str]]:
    """Return `(unresolved_entity_ids, existing_session_ids, existing_audio_ids)`."""
    conn = connect(config.database_path)
    try:
        initialize(conn)
        entities = {
            str(r[0])
            for r in conn.execute(
                "select entity_id from anonymous_voice_entities where state in ('unresolved', 'regrouped')"
            ).fetchall()
        }
        sessions = {
            str(r[0])
            for r in conn.execute("select session_id from sessions").fetchall()
        }
        audios = {
            str(r[0])
            for r in conn.execute("select audio_file_id from audio_files").fetchall()
        }
        return entities, sessions, audios
    finally:
        conn.close()


def _failed_asr_audio_ids(config: AppConfig, candidate_audio_ids: set[str]) -> list[str]:
    """Return newly imported audio files whose whole-file ASR exhausted retries with 0 segments."""
    if not candidate_audio_ids:
        return []
    conn = connect(config.database_path)
    try:
        initialize(conn)
        ph = ",".join("?" for _ in candidate_audio_ids)
        rows = conn.execute(
            f"""
            select distinct t.target_id
            from tasks t
            where t.task_type = 'transcribe_diarize'
              and t.target_id in ({ph})
              and (t.status = 'failed_terminal' or (t.status = 'failed_retryable' and t.retry_count >= t.max_retries))
              and not exists (
                select 1 from transcript_segments ts
                where ts.audio_file_id = t.target_id and ts.is_active = 1
              )
            order by t.target_id
            """,
            tuple(candidate_audio_ids),
        ).fetchall()
        return [str(r[0]) for r in rows]
    finally:
        conn.close()


def _default_recover_audio(config: AppConfig, audio_file_id: str) -> dict[str, object]:
    from personal_context_node.asr_recovery import transcribe_windowed_fallback

    return transcribe_windowed_fallback(config=config, audio_file_id=audio_file_id)


def _unattributed_count_for_sessions(config: AppConfig, session_ids: set[str]) -> int:
    if not session_ids:
        return 0
    conn = connect(config.database_path)
    try:
        initialize(conn)
        ph = ",".join("?" for _ in session_ids)
        row = conn.execute(
            f"""
            select count(*)
            from transcript_segments ts
            left join segment_person_overrides spo on spo.segment_id = ts.segment_id
            where ts.is_active = 1
              and ts.session_id in ({ph})
              and spo.segment_id is null
            """,
            tuple(session_ids),
        ).fetchone()
        return int(row[0] or 0) if row else 0
    finally:
        conn.close()


def _default_post_drain(config: AppConfig) -> dict[str, object]:
    """Best-effort post-processing once new recordings finish ASR + voiceprint + identify."""
    priors_synced = 0
    if getattr(config, "dingtalk_priors_enabled", False):
        with contextlib.suppress(Exception):
            from personal_context_node.context_priors.dingtalk import sync_dingtalk_calendar_priors

            res = sync_dingtalk_calendar_priors(config=config, days_back=7)
            priors_synced += int(res.get("fetched") or 0)
        with contextlib.suppress(Exception):
            from personal_context_node.context_priors.dingtalk_minutes import sync_dingtalk_minutes_priors

            mres = sync_dingtalk_minutes_priors(config=config, limit=15)
            priors_synced += int(mres.get("fetched") or 0)

    rebuilt = False
    with contextlib.suppress(Exception):
        from personal_context_node.anonymous_voices import rebuild_anonymous_inventory

        rebuild_anonymous_inventory(config=config)
        rebuilt = True
    return {"priors_synced": priors_synced, "inventory_rebuilt": rebuilt}


class AutoDeviceIngestWatcher:
    """Background daemon that auto-ingests newly plugged-in mic or inbox recordings."""

    def __init__(
        self,
        *,
        config: AppConfig,
        worker,
        poll_seconds: float | None = None,
        discover_fn: Callable[..., list[dict[str, object]]] = discover_import_sources,
        notifier: Callable[..., bool] = send_macos_notification,
        post_drain_fn: Callable[[AppConfig], dict[str, object]] = _default_post_drain,
        recover_audio_fn: Callable[[AppConfig, str], dict[str, object]] = _default_recover_audio,
        suppress_osascript_fn: Callable[[], bool] | None = None,
        retry_cooldown_seconds: float = 60.0,
    ) -> None:
        self._config = config
        self._worker = worker
        self._poll_seconds = float(
            poll_seconds if poll_seconds is not None else config.dji_mic_3.auto_poll_seconds
        )
        self._discover_fn = discover_fn
        self._notifier = notifier
        self._post_drain_fn = post_drain_fn
        self._recover_audio_fn = recover_audio_fn
        self._suppress_osascript_fn = suppress_osascript_fn
        self._retry_cooldown = retry_cooldown_seconds

        self._lock = threading.Lock()
        self._enabled = bool(config.dji_mic_3.enabled and config.dji_mic_3.auto_ingest)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

        self._phase = "idle"
        self._active_source: str | None = None
        self._last_scan_at: str | None = None
        self._last_sources: list[dict[str, object]] = []
        self._blocked_sources: list[dict[str, object]] = []
        self._active_batch: dict[str, object] | None = None
        self._last_run: dict[str, object] | None = None
        self._notified_blocked: set[str] = set()
        self._recent_attempts: dict[str, tuple[float, int]] = {}

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._wake.clear()
            self._thread = threading.Thread(
                target=self._loop, name="pcn-auto-device-ingest", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)

    def set_enabled(self, enabled: bool) -> dict[str, object]:
        with self._lock:
            self._enabled = bool(enabled)
        if enabled:
            self.start()
            self._wake.set()
        return self.status()

    def trigger_scan(self) -> dict[str, object]:
        with self._lock:
            self._recent_attempts.clear()
        self.start()
        self._wake.set()
        return self.status()

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "enabled": self._enabled,
                "running": bool(self._thread is not None and self._thread.is_alive()),
                "poll_seconds": self._poll_seconds,
                "phase": self._phase,
                "active_source": self._active_source,
                "last_scan_at": self._last_scan_at,
                "blocked_sources": list(self._blocked_sources),
                "last_run": dict(self._last_run) if self._last_run is not None else None,
            }

    def last_sources(self) -> list[dict[str, object]]:
        with self._lock:
            return [dict(src) for src in self._last_sources]

    def active_batch(self) -> dict[str, object] | None:
        with self._lock:
            return dict(self._active_batch) if self._active_batch is not None else None

    def _should_notify(self) -> bool:
        if not self._config.dji_mic_3.auto_notify:
            return False
        if self._suppress_osascript_fn is not None:
            try:
                if self._suppress_osascript_fn():
                    return False
            except Exception:
                pass
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self._enabled:
                    self.poll_once()
            except Exception:
                logger.exception("auto-device-ingest poll tick failed")
            self._wake.wait(timeout=self._poll_seconds)
            self._wake.clear()

    def poll_once(self) -> dict[str, object] | None:
        """Run one scan cycle; if a ready source has unseen files, import + drain + escalate."""
        if not self._enabled or self._worker.is_running():
            return None

        sources = self._discover_fn(config=self._config)
        now_iso = datetime.now(timezone.utc).isoformat()
        blocked: list[dict[str, object]] = []
        ready: list[dict[str, object]] = []

        for src in sources:
            if src.get("access_status", "ok") != "ok":
                blocked.append(src)
                continue
            if int(src.get("audio_count") or 0) > 0:
                ready.append(src)

        # Prefer mounted physical USB devices over local inbox when both have files.
        ready.sort(key=lambda s: (0 if s.get("kind") == "device" else 1, -int(s.get("audio_count") or 0)))

        current_blocked_roots = {str(b["root_path"]) for b in blocked}
        with self._lock:
            self._last_scan_at = now_iso
            self._last_sources = [dict(src) for src in sources]
            self._blocked_sources = blocked
            # Clear notification memory once a blocked volume is unmounted or unlocked.
            self._notified_blocked.intersection_update(current_blocked_roots)

        for b in blocked:
            root = str(b["root_path"])
            if root not in self._notified_blocked:
                with self._lock:
                    self._notified_blocked.add(root)
                if self._should_notify():
                    self._notifier(
                        title="闻君 · 检测到麦克风但等待授权",
                        subtitle=str(b.get("label") or root),
                        message="macOS 尚未放行可移动宗卷读取权限，请点「允许」或在系统设置授权后自动导入。",
                    )

        if not ready:
            return None

        now_mono = time.monotonic()
        chosen = None
        for src in ready:
            root = str(src["root_path"])
            count = int(src.get("audio_count") or 0)
            prev = self._recent_attempts.get(root)
            if prev is not None and (now_mono - prev[0]) < self._retry_cooldown and count <= prev[1]:
                continue
            chosen = src
            break

        if chosen is None:
            return None

        return self._execute_auto_pipeline(chosen)

    def _execute_auto_pipeline(self, source: dict[str, object]) -> dict[str, object]:
        root_path = str(source["root_path"])
        label = str(source.get("label") or root_path)
        expected_files = int(source.get("audio_count") or 0)
        started_at = datetime.now(timezone.utc).isoformat()

        before_entities, before_sessions, before_audios = _snapshot_voice_state(self._config)
        run_id = f"run_{uuid4().hex[:12]}"
        with self._lock:
            self._phase = "importing_and_processing"
            self._active_source = root_path
            self._recent_attempts[root_path] = (time.monotonic(), expected_files)
            self._active_batch = {
                "run_id": run_id,
                "source_label": label,
                "source_root": root_path,
                "started_at": started_at,
                "detected_files": expected_files,
                "before_audio_ids": frozenset(before_audios),
                "audio_ids": None,
                "recovering_done": 0,
                "recovering_total": 0,
                "recovering_current_audio_id": None,
                "recovered_files": 0,
            }

        try:
            started = self._worker.start_import(root_path)
            if not started:
                return {"status": "busy", "source": root_path}

            # Wait cleanly until the worker finishes import + full pipeline drain.
            while self._worker.is_running() and not self._stop.is_set():
                time.sleep(0.5)

            if self._stop.is_set():
                return {"status": "interrupted", "source": root_path}

            import_state = self._worker.import_state() or {}
            imported_files = int(import_state.get("imported_files") or 0)
            _, mid_sessions, mid_audios = _snapshot_voice_state(self._config)
            new_audios = mid_audios - before_audios
            with self._lock:
                if self._active_batch is not None:
                    self._active_batch["audio_ids"] = frozenset(new_audios)
            if imported_files == 0 and len(mid_sessions - before_sessions) == 0 and not new_audios:
                return {
                    "status": "no_new_files",
                    "source_label": label,
                    "source_root": root_path,
                    "started_at": started_at,
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "detected_files": expected_files,
                    "imported_files": 0,
                    "needs_human_attention": False,
                }

            # Self-healing: if any newly imported long recording exhausted whole-file FunASR
            # retries, automatically fall back to bounded 5-minute windowed ASR and re-drain.
            recovered_files = 0
            failed_new = _failed_asr_audio_ids(self._config, new_audios)
            if failed_new and not self._stop.is_set():
                with self._lock:
                    self._phase = "recovering_windowed_asr"
                    if self._active_batch is not None:
                        self._active_batch["recovering_total"] = len(failed_new)
                        self._active_batch["recovering_done"] = 0
                        self._active_batch["recovering_current_audio_id"] = failed_new[0]
                for idx, af_id in enumerate(failed_new):
                    if self._stop.is_set():
                        break
                    with self._lock:
                        if self._active_batch is not None:
                            self._active_batch["recovering_done"] = idx
                            self._active_batch["recovering_current_audio_id"] = af_id
                    try:
                        rec = self._recover_audio_fn(self._config, af_id)
                        if rec.get("status") == "recovered":
                            recovered_files += 1
                    except Exception:
                        logger.exception("auto windowed ASR fallback failed for %s", af_id)
                    with self._lock:
                        if self._active_batch is not None:
                            self._active_batch["recovering_done"] = idx + 1
                            self._active_batch["recovered_files"] = recovered_files
                with self._lock:
                    if self._active_batch is not None:
                        self._active_batch["recovering_current_audio_id"] = None
                if recovered_files > 0 and not self._stop.is_set():
                    with self._lock:
                        self._phase = "importing_and_processing"
                    if hasattr(self._worker, "start"):
                        self._worker.start()
                        while self._worker.is_running() and not self._stop.is_set():
                            time.sleep(0.5)

            with self._lock:
                self._phase = "enriching"

            post_meta = self._post_drain_fn(self._config)

            after_entities, after_sessions, _ = _snapshot_voice_state(self._config)
            new_entities = after_entities - before_entities
            new_sessions = after_sessions - before_sessions
            new_unattributed = _unattributed_count_for_sessions(self._config, new_sessions)

            needs_human = len(new_entities) > 0 or new_unattributed >= 10
            outcome = "needs_speaker_review" if needs_human else "auto_completed"
            summary: dict[str, object] = {
                "run_id": run_id,
                "status": outcome,
                "source_label": label,
                "source_root": root_path,
                "started_at": started_at,
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "detected_files": expected_files,
                "imported_files": imported_files,
                "windowed_recovered_files": recovered_files,
                "new_sessions": len(new_sessions),
                "new_unknown_voices": len(new_entities),
                "new_unattributed_segments": new_unattributed,
                "needs_human_attention": needs_human,
                "review_url": "http://127.0.0.1:8765/app/#tab=batch" if needs_human else "http://127.0.0.1:8765/app/#tab=inbox",
                **post_meta,
            }

            with self._lock:
                self._last_run = summary

            if self._should_notify() and (imported_files > 0 or len(new_sessions) > 0):
                if needs_human:
                    self._notifier(
                        title="闻君 · 发现新声音需要你辨识",
                        subtitle=f"{label} · 已自动处理 {imported_files} 份录音",
                        message=(
                            f"新增 {len(new_entities)} 组未知声源 / {new_unattributed} 段未归属发言，"
                            "请打开全库整理试听 3 秒确认。"
                        ),
                    )
                else:
                    self._notifier(
                        title="闻君 · 录音已全自动处理完成",
                        subtitle=f"{label} · 已导入 {imported_files} 份录音",
                        message="所有说话人已自动匹配并同步日程/听记先验，无需人工介入。",
                    )
            return summary
        finally:
            with self._lock:
                self._phase = "idle"
                self._active_source = None
                self._active_batch = None
