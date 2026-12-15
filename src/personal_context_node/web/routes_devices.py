# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from personal_context_node.config import AppConfig
from personal_context_node.device_discovery import discover_import_sources


router = APIRouter(prefix="/api")


class AutoIngestToggleRequest(BaseModel):
    enabled: bool


@router.get("/devices")
def devices(request: Request) -> dict[str, object]:
    # audio_count is the number of source snapshots not yet present in audio_files.
    config: AppConfig = request.app.state.config
    auto_ingest = getattr(request.app.state, "auto_ingest", None)
    return {
        "sources": discover_import_sources(config=config),
        "auto_ingest": auto_ingest.status() if auto_ingest is not None else None,
    }


@router.get("/devices/auto-ingest")
def auto_ingest_status(request: Request) -> dict[str, object]:
    auto_ingest = getattr(request.app.state, "auto_ingest", None)
    if auto_ingest is None:
        return {"enabled": False, "running": False, "phase": "disabled"}
    return auto_ingest.status()


@router.post("/devices/auto-ingest")
def set_auto_ingest(request: Request, payload: AutoIngestToggleRequest) -> dict[str, object]:
    auto_ingest = getattr(request.app.state, "auto_ingest", None)
    if auto_ingest is None:
        return {"enabled": False, "running": False, "phase": "disabled"}
    return auto_ingest.set_enabled(payload.enabled)


@router.post("/devices/auto-ingest/scan-now")
def scan_devices_now(request: Request) -> dict[str, object]:
    auto_ingest = getattr(request.app.state, "auto_ingest", None)
    if auto_ingest is None:
        return {"enabled": False, "running": False, "phase": "disabled"}
    return auto_ingest.trigger_scan()
