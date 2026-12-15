# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Meeting-scoped inbox, review and export API."""
from __future__ import annotations

from typing import Literal
from pathlib import Path
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from personal_context_node.meeting_workbench import (
    MeetingConflict, accept_unknown, available_recordings, confirm_meeting_scope, exclude_recording, finalize_meeting, finalize_ready_meetings,
    include_recording, label_meeting_segments, list_meetings, meeting_detail, meeting_export_file, meeting_export_history, meeting_scope_options,
    reject_meeting_candidate, replace_meeting_scope, set_meeting_participant, split_meeting_at_segment, update_meeting_metadata,
)
from personal_context_node.storage.sqlite import connect, initialize

router = APIRouter(prefix="/api/meetings")


class RevisionRequest(BaseModel):
    expected_revision: str = Field(min_length=1)


class ParticipantRequest(RevisionRequest):
    person_id: str = Field(min_length=1)
    status: Literal["present", "absent", "uncertain"]


class SegmentsRequest(RevisionRequest):
    segment_ids: list[str] = Field(min_length=1)


class LabelRequest(SegmentsRequest):
    person_id: str = Field(min_length=1)
    allow_reassign: bool = False


class NotPersonRequest(SegmentsRequest):
    person_id: str = Field(min_length=1)


class NewPersonRequest(SegmentsRequest):
    display_name: str = Field(min_length=1)


class RecordingRequest(RevisionRequest):
    session_id: str = Field(min_length=1)
    first_segment_id: str = Field(min_length=1)
    last_segment_id: str = Field(min_length=1)


class IncludeRequest(RecordingRequest):
    source_meeting_id: str = Field(min_length=1)
    source_expected_revision: str = Field(min_length=1)


class ScopeSpan(BaseModel):
    session_id: str = Field(min_length=1)
    first_segment_id: str = Field(min_length=1)
    last_segment_id: str = Field(min_length=1)


class ReplaceScopeRequest(RevisionRequest):
    spans: list[ScopeSpan] = Field(min_length=1)
    source_versions: dict[str, str]


class UpdateMeetingRequest(BaseModel):
    title: str | None = None
    context_route: Literal[
        "unreviewed", "work_internal", "work_external", "course", "private_excluded", "low_value_excluded"
    ] | None = None
    note: str | None = None


class SplitMeetingRequest(RevisionRequest):
    segment_id: str = Field(min_length=1)
    new_title: str | None = None


def _run(fn, **kwargs):
    try:
        return fn(**kwargs)
    except MeetingConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("")
def meetings_route(request: Request, limit: int = 100):
    meetings = list_meetings(config=request.app.state.config, limit=None, copy_result=False)
    pending = sum(not (item["finalized"] and item["finalized"].get("current")) and
                  (not item["legacy_finalized"] or bool(item["finalized"])) for item in meetings)
    return {"meetings": meetings[:max(1, min(limit, 500))], "total": len(meetings), "pending": pending}


@router.post("/finalize-ready")
def finalize_ready_route(request: Request):
    return _run(finalize_ready_meetings, config=request.app.state.config)


@router.get("/{meeting_id}")
def meeting_route(request: Request, meeting_id: str):
    return _run(meeting_detail, config=request.app.state.config, meeting_id=meeting_id, copy_result=False)


@router.get("/{meeting_id}/available-recordings")
def available_route(request: Request, meeting_id: str):
    return {"recordings": _run(available_recordings, config=request.app.state.config, meeting_id=meeting_id)}


@router.get("/{meeting_id}/scope-options")
def scope_options_route(request: Request, meeting_id: str):
    return _run(meeting_scope_options, config=request.app.state.config, meeting_id=meeting_id)


def _safe_export(path: str | None, root: Path) -> Path:
    if not path:
        raise HTTPException(status_code=404, detail="导出文件不存在")
    target = Path(path).resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        raise HTTPException(status_code=404, detail="导出文件不存在")
    return target


@router.get("/{meeting_id}/exports/{kind}")
def meeting_export_route(request: Request, meeting_id: str, kind: Literal["markdown", "json"], version: str | None = None):
    config = request.app.state.config
    try:
        result = meeting_export_file(config=config, meeting_id=meeting_id, kind=kind, version=version)
    except (MeetingConflict, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    target = _safe_export(result["path"], config.data_dir / "exports" / "meetings")
    title = re.sub(r"[\x00-\x1f\x7f/\\]+", "-", str(result["title"])).strip()[:120] or "会议"
    return FileResponse(target, filename=title + (".md" if kind == "markdown" else ".json"))


@router.get("/{meeting_id}/export-history")
def export_history_route(request: Request, meeting_id: str):
    return {"exports": _run(meeting_export_history, config=request.app.state.config, meeting_id=meeting_id)}


@router.get("/{meeting_id}/legacy-exports/{session_id}/{kind}")
def legacy_export_route(request: Request, meeting_id: str, session_id: str, kind: Literal["markdown", "json"]):
    config = request.app.state.config
    detail = _run(meeting_detail, config=config, meeting_id=meeting_id)
    if not any(item["session_id"] == session_id for item in detail["legacy_exports"]):
        raise HTTPException(status_code=404, detail="该录音的历史导出不属于整场范围")
    conn = connect(config.database_path)
    try:
        initialize(conn)
        row = conn.execute("select export_md_path,export_json_path from session_finalizations where session_id=?", (session_id,)).fetchone()
    finally:
        conn.close()
    target = _safe_export(row[0 if kind == "markdown" else 1] if row else None, config.data_dir / "exports" / "sessions")
    return FileResponse(target, filename=target.name)


@router.post("/{meeting_id}/participants")
def participant_route(request: Request, meeting_id: str, payload: ParticipantRequest):
    return _run(set_meeting_participant, config=request.app.state.config, meeting_id=meeting_id, **payload.model_dump())


@router.post("/{meeting_id}/confirm-scope")
def confirm_scope_route(request: Request, meeting_id: str, payload: RevisionRequest):
    return _run(confirm_meeting_scope, config=request.app.state.config, meeting_id=meeting_id, **payload.model_dump())


@router.post("/{meeting_id}/replace-scope")
def replace_scope_route(request: Request, meeting_id: str, payload: ReplaceScopeRequest):
    return _run(replace_meeting_scope, config=request.app.state.config, meeting_id=meeting_id, **payload.model_dump())


@router.post("/{meeting_id}/unknown")
def unknown_route(request: Request, meeting_id: str, payload: SegmentsRequest):
    return _run(accept_unknown, config=request.app.state.config, meeting_id=meeting_id, **payload.model_dump())


@router.post("/{meeting_id}/label")
def label_route(request: Request, meeting_id: str, payload: LabelRequest):
    return _run(label_meeting_segments, config=request.app.state.config, meeting_id=meeting_id, **payload.model_dump())


@router.post("/{meeting_id}/new-person")
def new_person_route(request: Request, meeting_id: str, payload: NewPersonRequest):
    return _run(label_meeting_segments, config=request.app.state.config, meeting_id=meeting_id, **payload.model_dump())


@router.post("/{meeting_id}/noise")
def noise_route(request: Request, meeting_id: str, payload: SegmentsRequest):
    return _run(label_meeting_segments, config=request.app.state.config, meeting_id=meeting_id, noise=True, **payload.model_dump())


@router.post("/{meeting_id}/not-person")
def not_person_route(request: Request, meeting_id: str, payload: NotPersonRequest):
    return _run(reject_meeting_candidate, config=request.app.state.config, meeting_id=meeting_id, **payload.model_dump())


@router.post("/{meeting_id}/exclude-recording")
def exclude_route(request: Request, meeting_id: str, payload: RecordingRequest):
    return _run(exclude_recording, config=request.app.state.config, meeting_id=meeting_id, **payload.model_dump())


@router.post("/{meeting_id}/include-recording")
def include_route(request: Request, meeting_id: str, payload: IncludeRequest):
    return _run(include_recording, config=request.app.state.config, meeting_id=meeting_id, **payload.model_dump())


@router.post("/{meeting_id}/finalize")
def finalize_route(request: Request, meeting_id: str, payload: RevisionRequest):
    return _run(finalize_meeting, config=request.app.state.config, meeting_id=meeting_id, **payload.model_dump())


@router.patch("/{meeting_id}")
def update_meeting_route(request: Request, meeting_id: str, payload: UpdateMeetingRequest):
    return _run(update_meeting_metadata, config=request.app.state.config, meeting_id=meeting_id, **payload.model_dump())


@router.post("/{meeting_id}/split")
def split_meeting_route(request: Request, meeting_id: str, payload: SplitMeetingRequest):
    return _run(split_meeting_at_segment, config=request.app.state.config, meeting_id=meeting_id, **payload.model_dump())
