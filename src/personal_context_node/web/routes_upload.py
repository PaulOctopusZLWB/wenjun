# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Browser drag-and-drop audio/video upload endpoint for universal hardware-free ingest."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile

from personal_context_node import settings as _settings
from personal_context_node.config import AppConfig
from personal_context_node.ingest import (
    SUPPORTED_AUDIO_EXTENSIONS,
    import_audio_files,
    is_supported_audio_filename,
)

router = APIRouter(prefix="/api/ingest")

_CHUNK_BYTES = 1024 * 1024  # 1 MiB streaming chunks
_MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB per file safety ceiling
_SAFE_CHAR_RE = re.compile(r"[^\w.\-()\[\] \u4e00-\u9fff]+")


def _sanitize_upload_filename(raw_name: str | None) -> str:
    base = Path((raw_name or "").replace("\\", "/")).name.strip()
    if not base or base in {".", ".."}:
        return ""
    cleaned = _SAFE_CHAR_RE.sub("_", base).strip(". ")
    if not cleaned or Path(cleaned).suffix == "":
        return ""
    return cleaned[:180]


@router.get("/supported-formats")
def supported_formats() -> dict[str, object]:
    """Return supported audio/video extensions accepted by Web upload and directory ingest."""
    return {
        "extensions": sorted(SUPPORTED_AUDIO_EXTENSIONS),
        "accept": ",".join(sorted(SUPPORTED_AUDIO_EXTENSIONS)),
        "max_upload_mb": _MAX_UPLOAD_BYTES // (1024 * 1024),
    }


@router.post("/upload")
async def upload_audio_files(
    request: Request,
    files: list[UploadFile] = File(...),
    auto_run: bool = Form(True),
) -> dict[str, object]:
    """Accept browser-uploaded audio/video files, normalize via ffmpeg when needed, and enqueue pipeline."""
    if not files:
        raise HTTPException(status_code=400, detail="请至少选择一个音视频文件")

    config: AppConfig = request.app.state.config
    effective = _settings.effective_config(config)

    batch_tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]
    batch_dir = effective.data_dir / "uploads" / batch_tag
    batch_dir.mkdir(parents=True, exist_ok=True)

    saved_names: list[str] = []
    rejected: list[dict[str, str]] = []
    seen_targets: set[str] = set()

    for upload in files:
        original_name = upload.filename or ""
        safe_name = _sanitize_upload_filename(original_name)
        if not safe_name or not is_supported_audio_filename(safe_name):
            rejected.append(
                {
                    "filename": original_name or "(unnamed)",
                    "reason": f"不支持的文件格式；支持: {', '.join(sorted(SUPPORTED_AUDIO_EXTENSIONS))}",
                }
            )
            await upload.close()
            continue

        stem = Path(safe_name).stem
        suffix = Path(safe_name).suffix.lower()
        candidate = f"{stem}{suffix}"
        counter = 1
        while candidate.lower() in seen_targets:
            candidate = f"{stem}_{counter}{suffix}"
            counter += 1
        seen_targets.add(candidate.lower())

        dest = (batch_dir / candidate).resolve()
        if not dest.is_relative_to(batch_dir.resolve()):
            rejected.append({"filename": original_name, "reason": "非法文件名"})
            await upload.close()
            continue

        total_bytes = 0
        try:
            with dest.open("wb") as out:
                while True:
                    chunk = await upload.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > _MAX_UPLOAD_BYTES:
                        raise ValueError("单文件大小超过 2GB 上限")
                    out.write(chunk)
        except Exception as exc:
            dest.unlink(missing_ok=True)
            rejected.append({"filename": original_name, "reason": str(exc)})
            continue
        finally:
            await upload.close()

        if total_bytes == 0:
            dest.unlink(missing_ok=True)
            rejected.append({"filename": original_name, "reason": "文件内容为空"})
            continue

        saved_names.append(candidate)

    if not saved_names:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "没有可导入的有效音视频文件",
                "rejected_files": rejected,
            },
        )

    try:
        result = import_audio_files(config=effective, source_dir=batch_dir)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"导入或转码失败：{exc}") from exc

    worker = request.app.state.worker
    worker_started = False
    if auto_run and result.imported_files > 0:
        worker_started = bool(worker.start())

    return {
        "status": "ok",
        "uploaded_files": saved_names,
        "imported_files": result.imported_files,
        "duplicate_files": result.duplicate_files,
        "rejected_files": rejected,
        "worker_started": worker_started,
        "worker_running": bool(worker.is_running()),
        "batch_dir": str(batch_dir),
    }
