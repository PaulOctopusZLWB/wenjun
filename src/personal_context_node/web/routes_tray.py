# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""REST + SSE routes dedicated to the native macOS menu bar & floating HUD app."""
from __future__ import annotations

import asyncio
import json
import threading

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from personal_context_node.config import AppConfig
from personal_context_node.meeting_workbench import MeetingConflict
from personal_context_node.person_names import DuplicatePersonName
from personal_context_node.quick_identify import (
    apply_quick_label,
    build_quick_identify_queue,
    list_quick_people,
)
from personal_context_node.tray_status import build_tray_status

router = APIRouter(prefix="/api/tray")

_ACTIVE_STATES = frozenset({"importing", "processing", "recovering", "enriching"})


class QuickLabelRequest(BaseModel):
    action: str
    meeting_id: str
    session_id: str | None = None
    segment_ids: list[str] = []
    person_id: str | None = None
    display_name: str | None = None
    force: bool = False


class TraySubscriberTracker:
    """Thread-safe active SSE subscriber counter so auto_ingest avoids duplicate osascript alerts."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._count = 0

    def enter(self) -> int:
        with self._lock:
            self._count += 1
            return self._count

    def exit(self) -> int:
        with self._lock:
            self._count = max(0, self._count - 1)
            return self._count

    def count(self) -> int:
        with self._lock:
            return self._count

    def has_clients(self) -> bool:
        with self._lock:
            return self._count > 0


def _web_base_url(request: Request) -> str:
    host = request.url.hostname or "127.0.0.1"
    port = request.url.port or 8765
    scheme = request.url.scheme or "http"
    return f"{scheme}://{host}:{port}/app/"


def _snapshot_signature(payload: dict[str, object]) -> str:
    comparable = {k: v for k, v in payload.items() if k != "updated_at"}
    return json.dumps(comparable, ensure_ascii=False, sort_keys=True, default=str)


@router.get("/status")
def tray_status(request: Request) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    return build_tray_status(
        config=config,
        worker=getattr(request.app.state, "worker", None),
        auto_ingest=getattr(request.app.state, "auto_ingest", None),
        web_base_url=_web_base_url(request),
    )


@router.get("/quick-queue")
def tray_quick_queue(request: Request, days: int = 14, limit: int = 20) -> dict[str, object]:
    """Pending actionable voice groups for 1-tap desktop widget identification."""
    config: AppConfig = request.app.state.config
    return build_quick_identify_queue(
        config=config,
        days=max(1, min(90, int(days))),
        limit=max(1, min(50, int(limit))),
        web_base_url=_web_base_url(request),
    )


@router.get("/people")
def tray_quick_people(request: Request) -> dict[str, object]:
    """Compact contact/self roster for desktop widget person search."""
    config: AppConfig = request.app.state.config
    return {"people": list_quick_people(config=config)}


@router.post("/quick-label")
def tray_quick_label(request: Request, payload: QuickLabelRequest) -> dict[str, object]:
    """Guarded quick-label endpoint (returns status='warning' without writing on conflict unless force=True)."""
    config: AppConfig = request.app.state.config
    try:
        return apply_quick_label(
            config=config,
            action=payload.action,
            meeting_id=payload.meeting_id,
            session_id=payload.session_id,
            segment_ids=payload.segment_ids,
            person_id=payload.person_id,
            display_name=payload.display_name,
            force=payload.force,
        )
    except (MeetingConflict, DuplicatePersonName) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/events")
async def tray_events(request: Request, once: bool = False) -> StreamingResponse:
    config: AppConfig = request.app.state.config
    worker = getattr(request.app.state, "worker", None)
    auto_ingest = getattr(request.app.state, "auto_ingest", None)
    tracker: TraySubscriberTracker | None = getattr(request.app.state, "tray_subscribers", None)
    base_url = _web_base_url(request)

    def _compute() -> dict[str, object]:
        return build_tray_status(
            config=config,
            worker=worker,
            auto_ingest=auto_ingest,
            web_base_url=base_url,
        )

    # Preflight the first snapshot before returning StreamingResponse (200 OK headers), so a
    # database/FD error fails with HTTP 500 and preserves client reconnect backoff instead of
    # sending 200 OK and triggering a 1-second reconnect loop.
    initial_payload = await asyncio.to_thread(_compute)

    async def stream():
        if tracker is not None:
            tracker.enter()
        try:
            last_sig: str | None = None
            idle_ticks = 0
            pending_payload: dict[str, object] | None = initial_payload
            while True:
                if await request.is_disconnected():
                    break
                if pending_payload is not None:
                    payload = pending_payload
                    pending_payload = None
                else:
                    payload = await asyncio.to_thread(_compute)
                sig = _snapshot_signature(payload)
                if sig != last_sig:
                    last_sig = sig
                    yield "event: tray.status\n"
                    yield f"data: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
                if once:
                    break
                is_active = str(payload.get("state") or "") in _ACTIVE_STATES
                if is_active:
                    idle_ticks = 0
                    await asyncio.sleep(1.0)
                else:
                    idle_ticks += 1
                    if idle_ticks % 5 == 0:
                        yield ": keepalive\n\n"
                    await asyncio.sleep(3.0)
        finally:
            if tracker is not None:
                tracker.exit()

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
