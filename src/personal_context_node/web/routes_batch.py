# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Durable local batch jobs, shared with the CLI."""
import fcntl
import json
import logging
import threading
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from personal_context_node.batch_processing import batch_status, run_batch
from personal_context_node.storage.sqlite import connect, initialize

router = APIRouter(prefix="/api/batch")
_dispatch_lock = threading.Lock()


@router.get("/status")
def status(request: Request) -> dict:
    return batch_status(config=request.app.state.config)


@router.post("/run", status_code=202)
def start(request: Request) -> dict:
    config = request.app.state.config
    with _dispatch_lock:
        thread = getattr(request.app.state, "batch_thread", None)
        if thread and thread.is_alive():
            return {"started": False, "running": True}
        if request.app.state.worker.is_running():
            raise HTTPException(409, "录音导入仍在运行，完成后即可批量整理。")
        folder = config.data_dir / "locks"
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "batch-processing.lock").open("a+") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"started": False, "running": True}
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

        def work():
            try:
                run_batch(config=config)
            except Exception:
                logging.getLogger(__name__).exception("Batch processing failed")

        thread = threading.Thread(target=work, name="pcn-batch", daemon=True)
        request.app.state.batch_thread = thread
        thread.start()
        return {"started": True, "running": True}


@router.get("/sessions/{session_id}")
def artifact(request: Request, session_id: str, format: str = "json"):
    config = request.app.state.config
    conn = connect(config.database_path)
    try:
        initialize(conn)
        row = conn.execute("select artifact_json_path,artifact_md_path from session_batch_results where session_id=?", (session_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "此会话尚未批量整理。")
        path = Path(row["artifact_md_path" if format == "md" else "artifact_json_path"]).resolve()
        if not path.is_relative_to((config.data_dir / "exports" / "batch").resolve()) or not path.is_file():
            raise HTTPException(404, "整理文件不可用。")
        if format == "md":
            return FileResponse(path, media_type="text/markdown", filename=path.name)
        return json.loads(path.read_text())
    finally:
        conn.close()
