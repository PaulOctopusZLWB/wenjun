# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import contextlib
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from personal_context_node.config import AppConfig
from personal_context_node.license_info import (
    COMMERCIAL_USE_ALLOWED,
    LICENSE_SPDX,
    PRODUCT_NAME,
    VERSION,
)
from personal_context_node.web.routes_audio import router as audio_router
from personal_context_node.web.routes_batch import router as batch_router
from personal_context_node.web.routes_context import router as context_router
from personal_context_node.web.routes_knowledge import router as knowledge_router
from personal_context_node.web.routes_devices import router as devices_router
from personal_context_node.web.routes_dynamics import router as dynamics_router
from personal_context_node.web.routes_home import router as home_router
from personal_context_node.web.routes_identity import router as identity_router
from personal_context_node.web.routes_inbox import router as inbox_router
from personal_context_node.web.routes_llm import router as llm_router
from personal_context_node.web.routes_clusters import router as clusters_router
from personal_context_node.web.routes_memory import router as memory_router
from personal_context_node.web.routes_meetings import router as meetings_router
from personal_context_node.web.routes_person_model import router as person_model_router
from personal_context_node.web.routes_pipeline import events_router, router as pipeline_router
from personal_context_node.web.routes_settings import router as settings_router
from personal_context_node.web.routes_speakers import router as speakers_router
from personal_context_node.web.routes_status import router as status_router
from personal_context_node.web.routes_tray import TraySubscriberTracker, router as tray_router
from personal_context_node.web.routes_transcripts import router as transcripts_router
from personal_context_node.web.routes_triage import router as triage_router
from personal_context_node.web.routes_upload import router as upload_router
from personal_context_node.web.routes_viewpoints import prompts_router, router as viewpoints_router
from personal_context_node.web.worker import PipelineWorker
from personal_context_node.auto_ingest import AutoDeviceIngestWatcher
from personal_context_node.knowledge_inventory import KnowledgeInventoryWorker


def create_app(*, config: AppConfig) -> FastAPI:
    # Prepare the database before serving requests; read-only endpoints should
    # not rerun schema migrations for every page visit.
    from personal_context_node.storage.sqlite import connect, initialize
    conn = connect(config.database_path)
    try:
        initialize(conn)
    finally:
        conn.close()
    from personal_context_node.tasks import reclaim_expired_tasks
    reclaim_expired_tasks(config=config, lease_seconds=config.task_lease_seconds)

    def _prewarm_caches() -> None:
        from personal_context_node.context_engine import context_coverage_overview
        from personal_context_node.home_overview import home_overview
        from personal_context_node.meeting_workbench import list_meetings
        from personal_context_node.storage.db_cache import cached_db_read
        from personal_context_node.transcript_review import list_days

        with contextlib.suppress(Exception):
            list_meetings(config=config, limit=None)
        with contextlib.suppress(Exception):
            cached_db_read(config.database_path, "transcript_days", lambda: list_days(config=config))
        with contextlib.suppress(Exception):
            cached_db_read(config.database_path, "home_overview", lambda: home_overview(config=config))
        with contextlib.suppress(Exception):
            context_coverage_overview(config=config, rescan_audio=False)

    @asynccontextmanager
    async def _lifespan(app: FastAPI):
        app.state.knowledge_inventory.start()
        if config.dji_mic_3.enabled and config.dji_mic_3.auto_ingest:
            app.state.auto_ingest.start()
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            threading.Thread(target=_prewarm_caches, name="pcn-cache-prewarm", daemon=True).start()
        yield
        app.state.auto_ingest.stop()
        app.state.knowledge_inventory.stop()
        # Drains release model subprocesses when the queue becomes idle. Keep shutdown cleanup
        # as an idempotent safety net for an interrupted in-flight drain.
        app.state.worker.request_stop()
        app.state.worker.close_adapters()

    app = FastAPI(title="WenJun (闻君) — Local Personal Context Node", lifespan=_lifespan)
    app.state.config = config

    _LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

    @app.middleware("http")
    async def _local_origin_guard(request: Request, call_next):
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            origin = request.headers.get("origin")
            if origin:
                host = urlparse(origin).hostname or ""
                if host not in _LOCAL_HOSTS:
                    return JSONResponse(status_code=403, content={"detail": "cross-site origin rejected"})
        return await call_next(request)

    @app.get("/api/health")
    async def health() -> dict[str, object]:
        return {
            "status": "ok",
            "product": PRODUCT_NAME,
            "version": VERSION,
            "license": LICENSE_SPDX,
            "commercial_use_allowed": COMMERCIAL_USE_ALLOWED,
            "host": "127.0.0.1",
            "data_dir": str(config.data_dir),
            "obsidian_vault": str(config.obsidian_vault),
            "knowledge_vault": str(config.knowledge_vault) if config.knowledge_vault else None,
            "knowledge_runner": config.knowledge_runner,
            "enable_emotion_extraction": bool(config.enable_emotion_extraction),
            "require_accepted_transcripts": bool(config.require_accepted_transcripts),
        }

    app.state.worker = PipelineWorker(config=config)
    app.state.tray_subscribers = TraySubscriberTracker()
    app.state.knowledge_inventory = KnowledgeInventoryWorker(
        config, startup_delay_seconds=0.0 if os.environ.get("PYTEST_CURRENT_TEST") else 10.0
    )
    app.state.auto_ingest = AutoDeviceIngestWatcher(
        config=config,
        worker=app.state.worker,
        suppress_osascript_fn=app.state.tray_subscribers.has_clients,
    )
    app.include_router(status_router)
    app.include_router(tray_router)
    app.include_router(pipeline_router)
    app.include_router(events_router)  # serves GET /api/events
    app.include_router(home_router)
    app.include_router(transcripts_router)
    app.include_router(viewpoints_router)
    app.include_router(prompts_router)
    app.include_router(speakers_router)
    app.include_router(identity_router)
    app.include_router(inbox_router)
    app.include_router(meetings_router)
    app.include_router(batch_router)
    app.include_router(knowledge_router)
    app.include_router(context_router)
    app.include_router(person_model_router)
    app.include_router(triage_router)
    app.include_router(dynamics_router)
    app.include_router(audio_router)
    app.include_router(llm_router)
    app.include_router(memory_router)
    app.include_router(clusters_router)
    app.include_router(devices_router)
    app.include_router(upload_router)
    app.include_router(settings_router)

    @app.get("/")
    def root() -> dict[str, str]:
        return {"app": "Personal Context Node", "mode": "api-only"}

    dist_dir = Path(__file__).resolve().parents[3] / "web" / "dist"
    if dist_dir.exists():
        app.mount("/app", StaticFiles(directory=dist_dir, html=True), name="frontend")

    return app
