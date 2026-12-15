# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Unified batch-scoped status aggregation for the macOS menu bar & floating HUD app.

Produces a single compact snapshot (`TrayStatusSnapshot`) combining:
- Physical USB mic connection state, macOS TCC permission status, and `safe_to_eject`
- Current-batch scoped progress across the 5 workflow stages (unpolluted by historical tasks)
- Human-readable active file/session label, audio duration, elapsed seconds, and ETA
- Auto-ingest post-drain phases (`recovering_windowed_asr`, `enriching`) and `last_run` outcome
"""
from __future__ import annotations

import fnmatch
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from personal_context_node.config import AppConfig
from personal_context_node.pipeline_events import active_feature_progress, estimate_pipeline_eta
from personal_context_node.storage.sqlite import connect, fetch_all, initialize
from personal_context_node.tasks import process_status_rows

_ACTIVE_STATUSES = frozenset({"pending", "claimed", "running"})
_TRANSCRIBE_TYPES = frozenset({"vad", "transcribe_diarize", "asr"})
_FEATURE_TYPES = frozenset({"extract_features", "identify_speakers"})
_SESSION_TYPES = frozenset({"session_derive", "summarize_session", "daily_generate", "obsidian_publish"})

_STAGE_LABELS = {
    "vad": "语音分段 (VAD)",
    "transcribe_diarize": "转写与说话人分离",
    "asr": "语音转写",
    "extract_features": "声纹特征提取",
    "identify_speakers": "说话人自动归属",
    "session_derive": "切分会议会话",
    "summarize_session": "生成会话摘要",
    "daily_generate": "生成每日视图",
    "obsidian_publish": "同步笔记发布",
    "archive": "归档原始音频",
}


def _is_settled(row: dict[str, object]) -> bool:
    status = str(row["status"])
    if status in ("succeeded", "failed_terminal"):
        return True
    if status == "failed_retryable":
        return int(row.get("retry_count") or 0) >= int(row.get("max_retries") or 0)
    return False


def _is_failed(row: dict[str, object]) -> bool:
    return _is_settled(row) and str(row["status"]) != "succeeded"


def _elapsed_since(iso_ts: str | None) -> int | None:
    if not iso_ts:
        return None
    try:
        dt = datetime.fromisoformat(str(iso_ts))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    except ValueError:
        return None


def _format_bytes(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "0 B"
    if num_bytes >= 1_000_000_000:
        return f"{num_bytes / 1_000_000_000:.2f} GB"
    if num_bytes >= 1_000_000:
        return f"{num_bytes / 1_000_000:.0f} MB"
    if num_bytes >= 1_000:
        return f"{num_bytes / 1_000:.0f} KB"
    return f"{num_bytes} B"


def _format_duration_ms(duration_ms: int | None) -> str | None:
    if duration_ms is None or duration_ms <= 0:
        return None
    total_sec = max(1, round(duration_ms / 1000.0))
    hours, rem = divmod(total_sec, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours > 0:
        return f"{hours}小时{minutes:02d}分"
    if minutes > 0:
        return f"{minutes}分{seconds:02d}秒"
    return f"{seconds}秒"


def _detect_mounted_device_fast(
    *,
    config: AppConfig,
    cached_sources: list[dict[str, object]],
    blocked_sources: list[dict[str, object]],
    import_progress: dict[str, object] | None,
    active_source: str | None,
) -> dict[str, object]:
    """Build current physical USB mic status without recursively scanning the volume."""
    blocked_by_root = {str(b.get("root_path")): b for b in blocked_sources if b.get("root_path")}

    chosen: dict[str, object] | None = None
    for src in cached_sources:
        if src.get("kind") != "device":
            continue
        root = str(src.get("root_path") or "")
        if not root or not Path(root).exists():
            continue
        chosen = dict(src)
        break

    if chosen is None:
        for root, blk in blocked_by_root.items():
            if Path(root).exists():
                chosen = dict(blk)
                break

    if chosen is None and config.dji_mic_3.enabled:
        vol_root = config.dji_mic_3.volume_root
        if vol_root.exists():
            try:
                entries = sorted(os.listdir(vol_root))
            except OSError:
                entries = []
            for name in entries:
                if name.startswith("."):
                    continue
                if any(fnmatch.fnmatch(name, pat) for pat in config.dji_mic_3.volume_name_patterns):
                    candidate = vol_root / name
                    if candidate.is_dir():
                        chosen = {
                            "kind": "device",
                            "label": f"{config.source_device} ({name})",
                            "root_path": str(candidate),
                            "audio_count": 0,
                            "access_status": "ok",
                            "access_hint": None,
                        }
                        break

    if chosen is None:
        return {
            "connected": False,
            "label": None,
            "root_path": None,
            "unseen_audio_count": 0,
            "access_status": "disconnected",
            "access_hint": None,
            "safe_to_eject": False,
        }

    root_path = str(chosen.get("root_path") or "")
    access_status = str(chosen.get("access_status") or "ok")
    access_hint = chosen.get("access_hint")
    unseen_count = int(chosen.get("audio_count") or 0)
    import_active = bool(import_progress and import_progress.get("active"))
    import_complete = bool(import_progress and not import_active and import_progress.get("phase") == "complete")

    # Once import finishes copying from this volume, all subsequent processing reads local_raw_path.
    if active_source == root_path and import_complete:
        unseen_count = 0

    safe_to_eject = bool(
        access_status == "ok"
        and not import_active
        and unseen_count == 0
    )

    return {
        "connected": True,
        "label": str(chosen.get("label") or Path(root_path).name),
        "root_path": root_path,
        "unseen_audio_count": unseen_count,
        "access_status": access_status,
        "access_hint": str(access_hint) if access_hint else None,
        "safe_to_eject": safe_to_eject,
    }


def _resolve_audio_info(conn: sqlite3.Connection, audio_file_id: str) -> tuple[str, int | None]:
    row = conn.execute(
        "select source_path, local_raw_path, duration_ms from audio_files where audio_file_id = ?",
        (audio_file_id,),
    ).fetchone()
    if row is None:
        return audio_file_id, None
    raw_name = str(row["source_path"] or row["local_raw_path"] or audio_file_id)
    duration = int(row["duration_ms"]) if row["duration_ms"] is not None else None
    return Path(raw_name).name, duration


def _effective_feature_counts(
    feature_progress: dict[str, object] | None, *, enable_emotion: bool
) -> tuple[int, int]:
    if not feature_progress:
        return 0, 0
    if not enable_emotion:
        return int(feature_progress.get("embedded") or 0), int(feature_progress.get("total_segments") or 0)
    return int(feature_progress.get("done") or 0), int(feature_progress.get("total") or 0)


def _resolve_current_item(
    conn: sqlite3.Connection,
    *,
    phase: str,
    import_progress: dict[str, object] | None,
    feature_progress: dict[str, object] | None,
    enable_emotion: bool,
    active_task: dict[str, object] | None,
    active_batch: dict[str, object] | None,
) -> dict[str, object] | None:
    if import_progress and import_progress.get("active"):
        current_name = str(import_progress.get("current") or "")
        bytes_done = int(import_progress.get("bytes_done") or 0)
        bytes_total = int(import_progress.get("bytes_total") or 0)
        detail = (
            f"{_format_bytes(bytes_done)} / {_format_bytes(bytes_total)}"
            if bytes_total > 0
            else (
                "正在扫描新录音"
                if import_progress.get("phase") == "scanning"
                else f"{int(import_progress.get('done') or 0)}/{int(import_progress.get('total') or 0)} 份"
            )
        )
        return {
            "stage_key": "import",
            "label": current_name or "正在扫描录音文件",
            "duration_ms": None,
            "detail": detail,
            "elapsed_seconds": None,
        }

    if phase == "recovering_windowed_asr":
        af_id = str((active_batch or {}).get("recovering_current_audio_id") or "")
        filename, duration_ms = _resolve_audio_info(conn, af_id) if af_id else ("长录音分段转写", None)
        rec_done = int((active_batch or {}).get("recovering_done") or 0)
        rec_total = int((active_batch or {}).get("recovering_total") or 0)
        parts = []
        if rec_total > 0:
            parts.append(f"分段兜底 {min(rec_done + 1, rec_total)}/{rec_total}")
        dur_text = _format_duration_ms(duration_ms)
        if dur_text:
            parts.append(dur_text)
        return {
            "stage_key": "transcribe",
            "label": filename,
            "duration_ms": duration_ms,
            "detail": " · ".join(parts) if parts else "5 分钟窗口分段转写",
            "elapsed_seconds": None,
        }

    if phase == "enriching":
        return {
            "stage_key": "enrich",
            "label": "同步钉钉日程/听记与声源库",
            "duration_ms": None,
            "detail": "自动匹配会议先验并刷新匿名声源",
            "elapsed_seconds": None,
        }

    if feature_progress and feature_progress.get("active"):
        done, total = _effective_feature_counts(feature_progress, enable_emotion=enable_emotion)
        target_id = str(feature_progress.get("target_id") or "")
        filename = str(feature_progress.get("current") or target_id)
        _, duration_ms = _resolve_audio_info(conn, target_id) if target_id else (filename, None)
        pct = round((done / total) * 100) if total > 0 else 0
        return {
            "stage_key": "features",
            "label": filename,
            "duration_ms": duration_ms,
            "detail": f"声纹段落 {done}/{total} ({pct}%)" if total > 0 else "提取声纹特征",
            "elapsed_seconds": int(feature_progress.get("elapsed_seconds") or 0),
        }

    if active_task is None:
        return None

    task_type = str(active_task["task_type"])
    target_type = str(active_task["target_type"])
    target_id = str(active_task["target_id"])
    elapsed = _elapsed_since(str(active_task.get("started_at") or ""))

    if task_type in _TRANSCRIBE_TYPES:
        stage_key = "transcribe"
    elif task_type in _FEATURE_TYPES:
        stage_key = "features"
    elif task_type in _SESSION_TYPES:
        stage_key = "sessions"
    else:
        stage_key = "enrich"

    if target_type == "audio_file":
        filename, duration_ms = _resolve_audio_info(conn, target_id)
        return {
            "stage_key": stage_key,
            "label": filename,
            "duration_ms": duration_ms,
            "detail": _format_duration_ms(duration_ms),
            "elapsed_seconds": elapsed,
        }

    if target_type == "audio_chunk":
        row = conn.execute(
            """
            select af.source_path, af.local_raw_path, af.duration_ms
            from audio_chunks ac
            join audio_files af on af.audio_file_id = ac.audio_file_id
            where ac.chunk_id = ?
            """,
            (target_id,),
        ).fetchone()
        if row is not None:
            filename = Path(str(row["source_path"] or row["local_raw_path"] or target_id)).name
            duration_ms = int(row["duration_ms"]) if row["duration_ms"] is not None else None
            return {
                "stage_key": stage_key,
                "label": filename,
                "duration_ms": duration_ms,
                "detail": _format_duration_ms(duration_ms),
                "elapsed_seconds": elapsed,
            }

    if target_type == "session":
        row = conn.execute(
            "select name, date_key, started_at, segment_count from sessions where session_id = ?",
            (target_id,),
        ).fetchone()
        if row is not None:
            label = str(row["name"] or f"{row['date_key']} 会话")
            seg_count = int(row["segment_count"] or 0)
            return {
                "stage_key": stage_key,
                "label": label,
                "duration_ms": None,
                "detail": f"{seg_count} 段发言" if seg_count > 0 else str(row["date_key"]),
                "elapsed_seconds": elapsed,
            }

    return {
        "stage_key": stage_key,
        "label": target_id,
        "duration_ms": None,
        "detail": _STAGE_LABELS.get(task_type, task_type),
        "elapsed_seconds": elapsed,
    }


def _collect_batch_audio_ids(
    conn: sqlite3.Connection,
    *,
    active_batch: dict[str, object] | None,
    import_meta: dict[str, object] | None,
    worker_running: bool,
    rows: list[dict[str, object]],
) -> set[str]:
    if active_batch is not None:
        fixed = active_batch.get("audio_ids")
        if fixed is not None:
            return {str(x) for x in fixed}
        before = active_batch.get("before_audio_ids")
        if before is not None:
            before_set = {str(x) for x in before}
            current_rows = conn.execute("select audio_file_id from audio_files").fetchall()
            return {str(r[0]) for r in current_rows if str(r[0]) not in before_set}
        started_at = active_batch.get("started_at")
        if started_at:
            found = conn.execute(
                "select audio_file_id from audio_files where imported_at >= ?",
                (str(started_at),),
            ).fetchall()
            return {str(r[0]) for r in found}

    if worker_running and import_meta and import_meta.get("started_at"):
        found = conn.execute(
            "select audio_file_id from audio_files where imported_at >= ?",
            (str(import_meta["started_at"]),),
        ).fetchall()
        if found:
            return {str(r[0]) for r in found}

    # Fallback: manual drain without a fresh import batch -> scope to active audio targets.
    active_audio_ids = {
        str(r["target_id"])
        for r in rows
        if str(r["status"]) in _ACTIVE_STATUSES and str(r["target_type"]) == "audio_file"
    }
    return active_audio_ids


def _stage_status(done: int, total: int, is_active: bool) -> str:
    if is_active:
        return "running"
    if total > 0 and done >= total:
        return "done"
    if done > 0 and total > 0:
        return "running"
    return "pending"


def build_tray_status(
    *,
    config: AppConfig,
    worker=None,
    auto_ingest=None,
    web_base_url: str = "http://127.0.0.1:8765/app/",
    conn: sqlite3.Connection | None = None,
) -> dict[str, object]:
    """Compute a single batch-scoped status snapshot for the native macOS tray/HUD app."""
    owns_conn = conn is None
    if conn is None:
        conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = process_status_rows(config=config, conn=conn)
        feature_progress = active_feature_progress(config=config, conn=conn)

        worker_running = bool(worker.is_running()) if worker is not None else False
        import_progress = worker.import_state() if worker is not None else None
        import_meta = worker.import_meta() if (worker is not None and hasattr(worker, "import_meta")) else None

        ai_status = auto_ingest.status() if auto_ingest is not None else {
            "enabled": False,
            "running": False,
            "phase": "disabled",
            "active_source": None,
            "last_scan_at": None,
            "blocked_sources": [],
            "last_run": None,
        }
        ai_phase = str(ai_status.get("phase") or "idle")
        active_source = str(ai_status["active_source"]) if ai_status.get("active_source") else None
        blocked_sources = list(ai_status.get("blocked_sources") or [])
        last_run = dict(ai_status["last_run"]) if isinstance(ai_status.get("last_run"), dict) else None
        cached_sources = (
            auto_ingest.last_sources()
            if (auto_ingest is not None and hasattr(auto_ingest, "last_sources"))
            else []
        )
        active_batch = (
            auto_ingest.active_batch()
            if (auto_ingest is not None and hasattr(auto_ingest, "active_batch"))
            else None
        )

        device = _detect_mounted_device_fast(
            config=config,
            cached_sources=cached_sources,
            blocked_sources=blocked_sources,
            import_progress=import_progress,
            active_source=active_source,
        )

        import_active = bool(import_progress and import_progress.get("active"))
        active_tasks = [r for r in rows if str(r["status"]) in _ACTIVE_STATUSES]
        running_task = next((r for r in rows if str(r["status"]) in ("claimed", "running")), None)
        if running_task is None and active_tasks:
            running_task = active_tasks[0]

        has_pipeline_work = bool(
            import_active
            or worker_running
            or active_tasks
            or ai_phase in ("importing_and_processing", "recovering_windowed_asr", "enriching")
        )

        eta_seconds, eta_confidence = estimate_pipeline_eta(rows=rows, feature_progress=feature_progress)
        if import_active and import_progress is not None:
            eta_seconds = import_progress.get("eta_seconds")  # type: ignore[assignment]
            eta_confidence = "live" if eta_seconds is not None else "learning"

        batch_audio_ids = (
            _collect_batch_audio_ids(
                conn,
                active_batch=active_batch,
                import_meta=import_meta,
                worker_running=worker_running,
                rows=rows,
            )
            if has_pipeline_work
            else set()
        )

        batch_dates: set[str] = set()
        batch_session_ids: set[str] = set()
        batch_chunk_ids: set[str] = set()
        if batch_audio_ids:
            ph = ",".join("?" for _ in batch_audio_ids)
            audio_rows = fetch_all(
                conn,
                f"select audio_file_id, substr(recorded_at, 1, 10) as d from audio_files where audio_file_id in ({ph})",
                tuple(batch_audio_ids),
            )
            batch_dates = {str(r["d"]) for r in audio_rows if r["d"]}
            ses_rows = fetch_all(
                conn,
                f"select distinct session_id from transcript_segments where audio_file_id in ({ph}) and session_id is not null",
                tuple(batch_audio_ids),
            )
            batch_session_ids = {str(r["session_id"]) for r in ses_rows if r["session_id"]}
            chk_rows = fetch_all(
                conn,
                f"select chunk_id from audio_chunks where audio_file_id in ({ph})",
                tuple(batch_audio_ids),
            )
            batch_chunk_ids = {str(r["chunk_id"]) for r in chk_rows if r["chunk_id"]}

        # Scope tasks strictly to the current batch when a batch exists; otherwise active queue tasks.
        if batch_audio_ids:
            scoped_rows = [
                r for r in rows
                if (
                    (str(r["target_type"]) == "audio_file" and str(r["target_id"]) in batch_audio_ids)
                    or (str(r["target_type"]) == "audio_chunk" and str(r["target_id"]) in batch_chunk_ids)
                    or (str(r["target_type"]) == "session" and str(r["target_id"]) in batch_session_ids)
                    or (str(r["target_type"]) == "date_key" and str(r["target_id"]) in batch_dates)
                )
            ]
        elif has_pipeline_work:
            scoped_rows = active_tasks
        else:
            scoped_rows = []

        transcribe_rows = [r for r in scoped_rows if str(r["task_type"]) in _TRANSCRIBE_TYPES]
        extract_rows = [r for r in scoped_rows if str(r["task_type"]) == "extract_features"]
        identify_rows = [r for r in scoped_rows if str(r["task_type"]) == "identify_speakers"]
        session_rows = [r for r in scoped_rows if str(r["task_type"]) in _SESSION_TYPES]

        transcribe_done = sum(1 for r in transcribe_rows if _is_settled(r))
        transcribe_total = max(len(transcribe_rows), len(batch_audio_ids))
        extract_done = sum(1 for r in extract_rows if _is_settled(r))
        extract_expected = (
            max(len(extract_rows), len(batch_audio_ids))
            if (batch_audio_ids and config.pipeline_auto_extract_features)
            else len(extract_rows)
        )
        identify_done = sum(1 for r in identify_rows if _is_settled(r))
        features_done = extract_done + identify_done
        features_total = extract_expected + len(identify_rows)

        sessions_done = sum(1 for r in session_rows if _is_settled(r))
        sessions_total = max(len(session_rows), len(batch_dates)) if batch_audio_ids else len(session_rows)

        failed_in_batch = sum(1 for r in scoped_rows if _is_failed(r))

        # Import stage metrics
        imp_done = int((import_progress or {}).get("done") or 0)
        imp_total = int((import_progress or {}).get("total") or 0)
        imp_bytes_done = int((import_progress or {}).get("bytes_done") or 0)
        imp_bytes_total = int((import_progress or {}).get("bytes_total") or 0)
        imp_imported = int((import_progress or {}).get("imported_files") or len(batch_audio_ids))
        imp_dup = int((import_progress or {}).get("duplicate_files") or 0)

        if import_active:
            import_ratio = (
                min(1.0, imp_bytes_done / imp_bytes_total)
                if imp_bytes_total > 0
                else (min(1.0, imp_done / imp_total) if imp_total > 0 else 0.0)
            )
            import_stage_status = "running"
            import_detail = (
                f"{_format_bytes(imp_bytes_done)} / {_format_bytes(imp_bytes_total)}"
                if imp_bytes_total > 0
                else ("扫描中" if (import_progress or {}).get("phase") == "scanning" else f"{imp_done}/{imp_total}")
            )
        elif has_pipeline_work:
            import_ratio = 1.0
            import_stage_status = "done"
            import_detail = _format_bytes(imp_bytes_total) if imp_bytes_total > 0 else (
                f"{imp_imported} 份" if imp_imported > 0 else None
            )
        elif last_run is not None:
            import_ratio = 1.0
            import_stage_status = "done"
            import_detail = f"{int(last_run.get('imported_files') or 0)} 份"
            imp_done = int(last_run.get("imported_files") or 0)
            imp_total = imp_done
        else:
            import_ratio = 0.0
            import_stage_status = "pending"
            import_detail = None

        active_stage_type = str(running_task["task_type"]) if running_task is not None else None
        transcribe_active = (not import_active) and (
            active_stage_type in _TRANSCRIBE_TYPES or ai_phase == "recovering_windowed_asr"
        )
        features_active = (not import_active) and (
            active_stage_type in _FEATURE_TYPES or bool(feature_progress and feature_progress.get("active"))
        )
        sessions_active = (not import_active) and (active_stage_type in _SESSION_TYPES)
        enrich_active = ai_phase == "enriching"

        # Fractional feature progress when a file is mid-embedding
        fp_done, fp_total = _effective_feature_counts(
            feature_progress, enable_emotion=bool(config.enable_emotion_extraction)
        )
        feature_fraction = 0.0
        if features_total > 0:
            extra = 0.0
            if feature_progress and feature_progress.get("active") and fp_total > 0:
                extra = min(0.99, fp_done / fp_total)
            feature_fraction = min(1.0, (features_done + extra) / features_total)

        transcribe_fraction = (
            min(1.0, transcribe_done / transcribe_total) if transcribe_total > 0 else (1.0 if not has_pipeline_work and last_run else 0.0)
        )
        sessions_fraction = (
            min(1.0, sessions_done / sessions_total) if sessions_total > 0 else (1.0 if not has_pipeline_work and last_run else 0.0)
        )
        enrich_done = 1 if (not has_pipeline_work and last_run is not None) else 0
        enrich_fraction = 0.5 if enrich_active else float(enrich_done)

        # Determine top-level state, headline, subheadline, and weighted progress
        current_item = (
            _resolve_current_item(
                conn,
                phase=ai_phase,
                import_progress=import_progress,
                feature_progress=feature_progress,
                enable_emotion=bool(config.enable_emotion_extraction),
                active_task=running_task,
                active_batch=active_batch,
            )
            if has_pipeline_work
            else None
        )

        if device["connected"] and device["access_status"] != "ok" and not has_pipeline_work:
            state = "permission_blocked"
            headline = "等待可移动宗卷授权"
            subheadline = str(device["label"] or "DJI Mic")
            progress = 0.0
        elif import_active:
            state = "importing"
            headline = "正在拷贝录音" if (import_progress or {}).get("phase") != "scanning" else "正在扫描麦克风"
            subheadline = (
                f"第 {min(imp_done + 1, imp_total)} / {imp_total} 份 · 请勿拔出麦克风"
                if imp_total > 0
                else "正在比对新录音"
            )
            progress = round(0.10 * import_ratio, 4)
        elif ai_phase == "recovering_windowed_asr":
            state = "recovering"
            rec_done = int((active_batch or {}).get("recovering_done") or 0)
            rec_total = max(1, int((active_batch or {}).get("recovering_total") or 1))
            headline = "长录音分段自愈"
            subheadline = f"第 {min(rec_done + 1, rec_total)} / {rec_total} 份 · 5 分钟窗口兜底"
            progress = round(0.76 + 0.12 * (rec_done / rec_total), 4)
        elif enrich_active:
            state = "enriching"
            headline = "同步钉钉先验与声源库"
            subheadline = "正在更新日程/听记先验并整理匿名声源"
            progress = 0.92
        elif has_pipeline_work:
            state = "processing"
            if features_active and not transcribe_active:
                headline = "声纹特征与说话人归属"
                subheadline = (
                    f"已完成 {features_done} / {features_total} 项"
                    if features_total > 0
                    else "正在匹配说话人"
                )
            elif sessions_active and not transcribe_active:
                headline = _STAGE_LABELS.get(active_stage_type or "", "切分与整理会话")
                subheadline = f"已完成 {sessions_done} / {max(1, sessions_total)}"
            else:
                headline = _STAGE_LABELS.get(active_stage_type or "", "转写与说话人分离")
                subheadline = (
                    f"第 {min(transcribe_done + 1, transcribe_total)} / {transcribe_total} 份录音"
                    if transcribe_total > 0
                    else "后台排空队列中"
                )
            progress = round(
                min(
                    0.95,
                    0.10 * import_ratio
                    + 0.55 * transcribe_fraction
                    + 0.20 * feature_fraction
                    + 0.05 * sessions_fraction
                    + 0.10 * enrich_fraction,
                ),
                4,
            )
        elif last_run is not None and bool(last_run.get("needs_human_attention")):
            state = "needs_attention"
            unk = int(last_run.get("new_unknown_voices") or 0)
            unattr = int(last_run.get("new_unattributed_segments") or 0)
            headline = f"发现 {unk} 组新声音待辨识" if unk > 0 else f"{unattr} 段发言待确认归属"
            subheadline = f"已自动处理 {int(last_run.get('imported_files') or 0)} 份录音 · 点此试听确认"
            progress = 1.0
        elif last_run is not None and str(last_run.get("status") or "") == "auto_completed":
            state = "completed"
            headline = "录音已全自动处理完成"
            imp_n = int(last_run.get("imported_files") or 0)
            priors_n = int(last_run.get("priors_synced") or 0)
            subheadline = f"已导入 {imp_n} 份录音 · 同步 {priors_n} 条先验 · 无需介入"
            progress = 1.0
        else:
            state = "idle"
            headline = "麦克风已连接，无新录音" if device["connected"] else "闻君待命中"
            subheadline = "连接 DJI Mic 后将自动导入并处理" if not device["connected"] else "所有录音均已入库，可安全弹出"
            progress = 0.0

        # Build the 5-stage pipeline list
        enrich_detail = None
        if enrich_active:
            enrich_detail = "同步中"
        elif last_run is not None and not has_pipeline_work:
            priors_n = int(last_run.get("priors_synced") or 0)
            enrich_detail = f"{priors_n} 条先验" if priors_n > 0 else "已完成"

        stages = [
            {
                "key": "import",
                "label": "导入拷贝",
                "status": import_stage_status,
                "done": imp_done if has_pipeline_work or import_active else (int(last_run.get("imported_files") or 0) if last_run else 0),
                "total": imp_total if has_pipeline_work or import_active else (int(last_run.get("imported_files") or 0) if last_run else 0),
                "detail": import_detail,
            },
            {
                "key": "transcribe",
                "label": "转写分离",
                "status": (
                    "done"
                    if (not has_pipeline_work and last_run is not None)
                    else _stage_status(transcribe_done, transcribe_total, transcribe_active)
                ),
                "done": transcribe_done if has_pipeline_work else (int(last_run.get("imported_files") or 0) if last_run else 0),
                "total": transcribe_total if has_pipeline_work else (int(last_run.get("imported_files") or 0) if last_run else 0),
                "detail": (
                    f"自愈 {int((active_batch or {}).get('recovering_done') or 0)}/{int((active_batch or {}).get('recovering_total') or 0)}"
                    if ai_phase == "recovering_windowed_asr"
                    else (f"{transcribe_done}/{transcribe_total}" if transcribe_total > 0 else None)
                ),
            },
            {
                "key": "features",
                "label": "声纹归属",
                "status": (
                    "done"
                    if (not has_pipeline_work and last_run is not None)
                    else _stage_status(features_done, features_total, features_active)
                ),
                "done": features_done if has_pipeline_work else (1 if last_run else 0),
                "total": features_total if has_pipeline_work else (1 if last_run else 0),
                "detail": (
                    f"{fp_done}/{fp_total} 段"
                    if (feature_progress and feature_progress.get("active") and fp_total > 0)
                    else (f"{features_done}/{features_total}" if features_total > 0 else None)
                ),
            },
            {
                "key": "sessions",
                "label": "会话切分",
                "status": (
                    "done"
                    if (not has_pipeline_work and last_run is not None)
                    else _stage_status(sessions_done, sessions_total, sessions_active)
                ),
                "done": sessions_done if has_pipeline_work else (1 if last_run else 0),
                "total": sessions_total if has_pipeline_work else (1 if last_run else 0),
                "detail": f"{sessions_done}/{sessions_total}" if sessions_total > 0 else None,
            },
            {
                "key": "enrich",
                "label": "先验整理",
                "status": (
                    "running"
                    if enrich_active
                    else ("done" if (not has_pipeline_work and last_run is not None) else "pending")
                ),
                "done": enrich_done,
                "total": 1,
                "detail": enrich_detail,
            },
        ]

        batch_started_at = (
            str(active_batch["started_at"])
            if active_batch and active_batch.get("started_at")
            else (str(import_meta["started_at"]) if worker_running and import_meta and import_meta.get("started_at") else None)
        )
        batch_payload: dict[str, object] | None = None
        if has_pipeline_work:
            batch_payload = {
                "run_id": str(
                    (active_batch or {}).get("run_id")
                    or (import_meta or {}).get("run_id")
                    or "active"
                ),
                "source_label": str(
                    (active_batch or {}).get("source_label")
                    or (import_meta or {}).get("source_label")
                    or device.get("label")
                    or config.source_device
                ),
                "started_at": batch_started_at,
                "detected_files": int((active_batch or {}).get("detected_files") or imp_total or len(batch_audio_ids)),
                "imported_files": imp_imported,
                "duplicate_files": imp_dup,
                "bytes_done": imp_bytes_done,
                "bytes_total": imp_bytes_total,
                "failed_in_batch": failed_in_batch,
                "recovered_files": int((active_batch or {}).get("recovered_files") or 0),
                "recovering_done": int((active_batch or {}).get("recovering_done") or 0),
                "recovering_total": int((active_batch or {}).get("recovering_total") or 0),
            }

        try:
            from personal_context_node.quick_identify import count_quick_pending_groups

            quick_pending_count = count_quick_pending_groups(config=config, days=14)
        except Exception:
            quick_pending_count = 0

        return {
            "state": state,
            "headline": headline,
            "subheadline": subheadline,
            "progress": progress,
            "eta_seconds": eta_seconds if has_pipeline_work else None,
            "eta_confidence": eta_confidence if has_pipeline_work else "none",
            "elapsed_seconds": _elapsed_since(batch_started_at) if has_pipeline_work else None,
            "worker_running": worker_running,
            "device": device,
            "current_item": current_item,
            "stages": stages,
            "batch": batch_payload,
            "auto_ingest": {
                "enabled": bool(ai_status.get("enabled")),
                "running": bool(ai_status.get("running")),
                "phase": ai_phase,
                "last_scan_at": ai_status.get("last_scan_at"),
            },
            "last_run": last_run,
            "quick_pending_count": quick_pending_count,
            "web_base_url": web_base_url,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
    finally:
        if owns_conn:
            conn.close()
