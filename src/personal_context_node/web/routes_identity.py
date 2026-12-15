# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from personal_context_node.config import AppConfig
from personal_context_node.person_names import DuplicatePersonName
from personal_context_node.identity_review import (
    identity_review_for_session,
    record_not_person,
    set_session_participant,
)
from personal_context_node.session_finalize import finalize_session
from personal_context_node.speaker_embeddings import ensure_person, label_segments_as_person
from personal_context_node.speaker_identify import cascade_participant_update, identify_session_speakers
from personal_context_node.storage.sqlite import connect, fetch_all, initialize


router = APIRouter(prefix="/api")


class ParticipantRequest(BaseModel):
    person_id: str
    status: Literal["present", "absent", "uncertain"]
    note: str | None = None


class NotPersonRequest(BaseModel):
    session_id: str
    segment_ids: list[str]
    person_id: str
    note: str | None = None


class ConfirmCandidateRequest(BaseModel):
    session_id: str
    action: Literal["known_person", "new_person", "noise", "unknown"]
    person_id: str | None = None
    display_name: str | None = None
    segment_ids: list[str] = []
    note: str | None = None


@router.get("/sessions/{session_id}/identity-review")
def identity_review_route(request: Request, session_id: str) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    return identity_review_for_session(config=config, session_id=session_id)


@router.post("/sessions/{session_id}/participants")
def set_session_participant_route(
    request: Request, session_id: str, payload: ParticipantRequest
) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    try:
        participant = set_session_participant(
            config=config,
            session_id=session_id,
            person_id=payload.person_id,
            status=payload.status,
            note=payload.note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # The review verdict drives the data: absent -> clear that person's inferred attributions
    # and re-identify the session without them. (Synthesis/Obsidian is codex's layer — nothing
    # LLM-shaped runs here; the reviewer finishes by hitting 定稿/finalize.)
    cascade = cascade_participant_update(
        config=config, session_id=session_id, person_id=payload.person_id, status=payload.status
    )
    return {**participant, "cascade": cascade}


@router.post("/sessions/{session_id}/finalize")
def finalize_session_route(request: Request, session_id: str) -> dict[str, object]:
    """定稿:把会话事实冻结成 exports/sessions/ 下的 md+json 产物(codex 的输入合同)。

    Requires ≥1 present participant; idempotent (re-finalizing regenerates the files after
    attendance/attribution changes).
    """
    config: AppConfig = request.app.state.config
    try:
        return finalize_session(config=config, session_id=session_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/sessions/{session_id}/identify")
def identify_session_route(request: Request, session_id: str) -> dict[str, object]:
    """Manually re-trigger the automatic identify pass (match → prune → smooth → cluster).

    The review panel's "重新识别" button: re-runs with the CURRENT review constraints, so absent
    participants stay excluded and negative feedback keeps rejected pairs out.
    """
    config: AppConfig = request.app.state.config
    return identify_session_speakers(config=config, session_id=session_id)


@router.post("/identity/not-person")
def not_person_route(request: Request, payload: NotPersonRequest) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    try:
        recorded = record_not_person(
            config=config,
            session_id=payload.session_id,
            segment_ids=payload.segment_ids,
            person_id=payload.person_id,
            note=payload.note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"recorded": recorded}


@router.post("/identity/confirm-candidate")
def confirm_candidate_route(request: Request, payload: ConfirmCandidateRequest) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    segment_ids = list(dict.fromkeys(payload.segment_ids))
    if not segment_ids:
        raise HTTPException(status_code=400, detail="segment_ids are required")
    _validate_session_segments(config=config, session_id=payload.session_id, segment_ids=segment_ids)

    if payload.action == "known_person":
        if not payload.person_id:
            raise HTTPException(status_code=400, detail="person_id is required for known_person")
        person_id = payload.person_id
        person_type = "contact"
    elif payload.action == "new_person":
        display_name = str(payload.display_name or "").strip()
        if not display_name:
            raise HTTPException(status_code=400, detail="display_name is required for new_person")
        try:
            person_id = ensure_person(config=config, display_name=display_name, person_type="contact", reuse_existing=False)
        except DuplicatePersonName as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        person_type = "contact"
    elif payload.action == "noise":
        try:
            person_id = ensure_person(config=config, display_name="噪音/多人", person_type="non_speaker")
        except DuplicatePersonName as exc:
            raise HTTPException(status_code=409, detail="分类名称已被人物占用，请先为该人物改名") from exc
        person_type = "non_speaker"
    else:
        try:
            person_id = ensure_person(config=config, display_name="未知声音", person_type="unknown_voice")
        except DuplicatePersonName as exc:
            raise HTTPException(status_code=409, detail="分类名称已被人物占用，请先为该人物改名") from exc
        person_type = "unknown_voice"

    try:
        labeled = label_segments_as_person(
            config=config, person_id=person_id, segment_ids=segment_ids
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    participant = None
    if person_type == "contact":
        try:
            participant = set_session_participant(
                config=config,
                session_id=payload.session_id,
                person_id=person_id,
                status="present",
                note=payload.note,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "accepted": True,
        "action": payload.action,
        "person_id": person_id,
        "labeled": labeled,
        "participant": participant,
    }


@router.post("/inbox/finalize-ready")
def finalize_ready_sessions_route(request: Request) -> dict[str, object]:
    """Export ready meetings; keep per-session finalization as an explicit legacy API."""
    from personal_context_node.meeting_workbench import finalize_ready_meetings
    return finalize_ready_meetings(config=request.app.state.config)


def _validate_session_segments(
    *, config: AppConfig, session_id: str, segment_ids: list[str]
) -> None:
    matched = 0
    conn = connect(config.database_path)
    try:
        initialize(conn)
        for start in range(0, len(segment_ids), 500):
            batch = segment_ids[start : start + 500]
            placeholders = ",".join("?" for _ in batch)
            count = conn.execute(
                f"""
                select count(*) from transcript_segments
                where session_id = ? and is_active = 1 and segment_id in ({placeholders})
                """,
                (session_id, *batch),
            ).fetchone()[0]
            matched += int(count)
    finally:
        conn.close()
    if matched != len(segment_ids):
        raise HTTPException(status_code=400, detail="candidate segments do not belong to this session")
