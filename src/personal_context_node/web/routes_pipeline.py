# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from personal_context_node.config import AppConfig
from personal_context_node.ingest import import_audio_files
from personal_context_node.pipeline_events import (
    EventCursor,
    active_feature_progress,
    derive_tick_events,
    estimate_pipeline_eta,
    fetch_new_segments,
    max_segment_rowid,
)
from personal_context_node.storage.sqlite import connect
from personal_context_node.tasks import process_status_rows, retry_failed_tasks, retry_task, task_metrics


router = APIRouter(prefix="/api/pipeline")
# SSE lives at /api/events per the API contract, NOT under /api/pipeline — so it gets its own router.
events_router = APIRouter(prefix="/api")


class ImportRequest(BaseModel):
    source_dir: str
    wait: bool = False  # default: import + enqueue, return immediately; the UI then calls /run


@router.post("/import")
def import_stage(request: Request, payload: ImportRequest) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    worker = request.app.state.worker
    if not payload.wait:
        # Non-blocking: hand the (possibly multi-GB) copy to a background thread so the
        # request returns immediately and the UI can render a live progress bar via SSE.
        started = worker.start_import(payload.source_dir)
        return {"started": started, "importing": True}
    # wait=True: synchronous import + drain (tests / explicit "import and wait" only). Use the
    # effective config so an asr_mode override routes the import to the right task_type too.
    from personal_context_node import settings as _settings

    result = import_audio_files(config=_settings.effective_config(config), source_dir=Path(payload.source_dir))
    response: dict[str, object] = {
        "imported_files": result.imported_files,
        "scanned_files": result.scanned_files,
        "duplicate_files": result.duplicate_files,
        "new_files": result.new_files,
        "queued": True,
    }
    drain = worker.drain_now()
    response["drain"] = {
        "status": drain.status,
        "process_steps": drain.process_steps,
        "tasks_succeeded": drain.tasks_succeeded,
    }
    return response


@router.post("/run")
def run_stage(request: Request) -> dict[str, object]:
    started = request.app.state.worker.start()
    return {"worker_started": started, "worker_running": request.app.state.worker.is_running()}


@router.post("/stop")
def stop_stage(request: Request) -> dict[str, object]:
    request.app.state.worker.request_stop()
    return {"stop_requested": True, "worker_running": request.app.state.worker.is_running()}


@router.post("/tasks/{task_id}/retry")
def retry_task_route(request: Request, task_id: str) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    try:
        result = retry_task(config=config, task_id=task_id)
    except ValueError as exc:  # tasks.retry_task raises ValueError("task not found: ...")
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    # RetryTaskResult is exactly (task_id, status) — see tasks.py:29-32.
    return {"task_id": result.task_id, "status": result.status}


@router.post("/retry-failed")
def retry_failed_route(request: Request) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    count = retry_failed_tasks(config=config)
    return {"retried": count}


@router.get("/metrics")
def pipeline_metrics(request: Request) -> dict[str, object]:
    """Per-stage timing/success metrics (P50/P95 over recent finished attempts)."""
    config: AppConfig = request.app.state.config
    return task_metrics(config=config)


# Task statuses that mean "more is still going to happen on its own" — the SSE stream
# stays open while any task is in flight or the worker is running. Once everything is
# terminal AND the worker is idle, the stream closes after its final snapshot and the
# browser EventSource reconnects on the next action. (This also lets the buffering
# TestClient — which materializes the whole body before returning — complete on a fresh
# DB instead of blocking forever on an endless generator.)
_ACTIVE_TASK_STATUSES = frozenset({"pending", "claimed", "running"})


def _is_settled(row: dict[str, object]) -> bool:
    """A task that won't progress on its own: succeeded, terminally failed, or a retryable
    failure that has exhausted its retries (the claimer skips it once retry_count >= max_retries,
    so it is effectively terminal even though its status string is still 'failed_retryable')."""
    status = str(row["status"])
    if status in ("succeeded", "failed_terminal"):
        return True
    if status == "failed_retryable":
        return int(row["retry_count"]) >= int(row["max_retries"])
    return False


def _is_failed(row: dict[str, object]) -> bool:
    """A settled task that ended in failure (a subset of _is_settled — excludes 'succeeded')."""
    return _is_settled(row) and str(row["status"]) != "succeeded"


@events_router.get("/events")
async def events_stream(request: Request, keepalive: bool = False) -> StreamingResponse:
    config: AppConfig = request.app.state.config
    worker = request.app.state.worker

    def _poll_snapshot(cursor: EventCursor) -> tuple[list[dict], dict | None, bool, dict, list[tuple[int, dict]]]:
        conn = connect(config.database_path)
        try:
            rows = process_status_rows(config=config, conn=conn)
            import_progress = worker.import_state()
            worker_running = worker.is_running()
            feature_progress = active_feature_progress(config=config, conn=conn)
            new_segments, next_rowid = fetch_new_segments(
                config=config, after_rowid=cursor.segment_rowid or 0, conn=conn
            )
            cursor.segment_rowid = next_rowid
            return rows, import_progress, worker_running, feature_progress, new_segments
        finally:
            conn.close()

    def _init_rowid() -> int:
        conn = connect(config.database_path)
        try:
            return max_segment_rowid(config=config, conn=conn)
        finally:
            conn.close()

    init_rowid = await asyncio.to_thread(_init_rowid)

    async def stream():
        last_signature: str | None = None
        cursor = EventCursor(segment_rowid=init_rowid)
        idle_ticks = 0
        for _ in range(10_000):
            if await request.is_disconnected():
                break
            rows, import_progress, worker_running, feature_progress, new_segments = await asyncio.to_thread(
                _poll_snapshot, cursor
            )

            from collections import Counter
            status_counts = dict(Counter(str(r["status"]) for r in rows))
            total = len(rows)
            stage_counts: dict[str, dict[str, int]] = {}
            done_total = 0
            failed_total = 0
            for r in rows:
                bucket = stage_counts.setdefault(str(r["task_type"]), {"done": 0, "total": 0})
                bucket["total"] += 1
                if _is_settled(r):
                    bucket["done"] += 1
                    done_total += 1
                    if _is_failed(r):
                        failed_total += 1
            active_stage: str | None = None
            current_target: str | None = None
            for r in rows:
                if r["status"] in ("claimed", "running"):
                    active_stage = str(r["task_type"])
                    current_target = str(r["target_id"])
                    break
            eta_seconds, eta_confidence = estimate_pipeline_eta(rows=rows, feature_progress=feature_progress)

            signature = json.dumps(
                (
                    sorted(status_counts.items()),
                    worker_running,
                    active_stage,
                    current_target,
                    import_progress,
                    feature_progress,
                    eta_seconds,
                    eta_confidence,
                ),
                sort_keys=True,
                default=str,
            )
            payload = {
                "status_counts": status_counts,
                "total": total,
                "stage_counts": stage_counts,
                "done_total": done_total,
                "failed_total": failed_total,
                "eta_seconds": eta_seconds,
                "eta_confidence": eta_confidence,
                "active_stage": active_stage,
                "current_target": current_target,
                "import_progress": import_progress,
                "feature_progress": feature_progress,
                "worker_running": worker_running,
            }
            summary_changed = signature != last_signature
            if summary_changed:
                last_signature = signature
                yield "event: status.summary\n"
                yield f"data: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"

            for name, data in derive_tick_events(
                cursor=cursor,
                rows=rows,
                summary=payload,
                summary_changed=summary_changed,
                is_failed=_is_failed,
                new_segments=new_segments,
            ):
                yield f"event: {name}\n"
                yield f"data: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"

            import_active = bool(import_progress and import_progress.get("active"))
            is_idle = not worker_running and not import_active and not any(r["status"] in _ACTIVE_TASK_STATUSES for r in rows)
            if is_idle:
                if not keepalive:
                    break
                idle_ticks += 1
                if idle_ticks % 5 == 0:
                    yield ": keepalive\n\n"
                await asyncio.sleep(3.0)
            else:
                idle_ticks = 0
                await asyncio.sleep(1.0)

    return StreamingResponse(stream(), media_type="text/event-stream")
