# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Context Engine v3 API: Coverage, Audio Deep-Links, Active-Learning Calibration Queue,
Obsidian Bridge & Deposit Approval Gate, DingTalk Calendar + Minutes Fusion, MCP Config & Self-Healing."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from personal_context_node.anonymous_voices import resolve_anonymous_voice
from personal_context_node.asr_recovery import (
    audit_audio_coverage,
    enqueue_missing_embeddings,
    transcribe_windowed_fallback,
)
from personal_context_node.context_engine import (
    build_calibration_queue,
    build_meeting_context_pack,
    context_coverage_overview,
    get_person_voice_evidence,
    locate_segment,
    search_context,
)
from personal_context_node.context_priors.dingtalk import sync_dingtalk_calendar_priors
from personal_context_node.context_priors.dingtalk_minutes import sync_dingtalk_minutes_priors
from personal_context_node.context_priors.ics import sync_ics_calendar_priors
from personal_context_node.evidence_ledger import compact_evidence_revisions
from personal_context_node.knowledge_inventory import sync_source_changes
from personal_context_node.meeting_workbench import meeting_detail
from personal_context_node.obsidian_bridge import extract_obsidian_glossary, match_obsidian_context
from personal_context_node.obsidian_deposit_gate import (
    approve_obsidian_proposal,
    list_obsidian_proposals,
    reject_obsidian_proposal,
    submit_obsidian_proposal,
)
from personal_context_node.speaker_embeddings import clean_poisoned_voiceprints
from personal_context_node.storage.sqlite import connect, fetch_all, initialize
from personal_context_node.transcription import prune_segment_audio_cache

router = APIRouter(prefix="/api/context")


class DingTalkSyncRequest(BaseModel):
    days_back: int = Field(default=14, ge=1, le=180)
    start_date: str | None = None
    end_date: str | None = None
    include_minutes: bool = True


class DingTalkMinutesSyncRequest(BaseModel):
    limit: int = Field(default=30, ge=1, le=100)


class IcsCalendarSyncRequest(BaseModel):
    ics_paths: list[str] | None = None
    ics_urls: list[str] | None = None
    inline_ics_text: str | None = None
    days_back: int = Field(default=30, ge=-1, le=365)
    days_ahead: int = Field(default=14, ge=-1, le=365)


class ResolveAnonymousVoiceRequest(BaseModel):
    action: Literal["known_person", "new_person", "noise", "dismiss_guest"]
    person_id: str | None = None
    display_name: str | None = None


class PruneCacheRequest(BaseModel):
    max_mb: int = Field(default=2048, ge=0, le=51200)


class CompactDbRequest(BaseModel):
    prune_unreferenced: bool = True
    vacuum: bool = False


class ProposalOperation(BaseModel):
    path: str = Field(min_length=1)
    content: str = Field(min_length=1)
    kind: Literal["create", "update"] | None = None
    layer: Literal["episodic", "semantic", "index"] | None = None
    reason: str = ""


class SubmitProposalRequest(BaseModel):
    title: str = Field(min_length=1)
    summary: str = ""
    meeting_id: str | None = None
    session_ids: list[str] = Field(default_factory=list)
    submitted_by: str = "agent"
    operations: list[ProposalOperation] = Field(min_length=1)


class RejectProposalRequest(BaseModel):
    feedback: str = ""


@router.get("/coverage")
def coverage_route(request: Request, rescan: bool = False) -> dict[str, object]:
    return context_coverage_overview(config=request.app.state.config, rescan_audio=rescan)


@router.get("/audio-coverage")
def audio_coverage_route(request: Request, rescan: bool = False) -> dict[str, object]:
    return audit_audio_coverage(config=request.app.state.config, rescan=rescan)


@router.get("/search")
def context_search_route(request: Request, q: str = Query(default=""), limit: int = 30) -> dict[str, object]:
    return search_context(config=request.app.state.config, query=q, limit=limit)


@router.get("/segments/{segment_id}/locate")
def locate_segment_route(request: Request, segment_id: str) -> dict[str, object]:
    try:
        return locate_segment(config=request.app.state.config, segment_id=segment_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/calibration-queue")
def calibration_queue_route(request: Request, limit: int = 8) -> dict[str, object]:
    return build_calibration_queue(config=request.app.state.config, limit=limit)


@router.get("/people/{name_or_id}/evidence")
def person_evidence_route(request: Request, name_or_id: str, limit: int = 25) -> dict[str, object]:
    try:
        return get_person_voice_evidence(config=request.app.state.config, name_or_id=name_or_id, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/meetings/{meeting_id}/pack")
def meeting_context_pack_route(request: Request, meeting_id: str) -> dict[str, object]:
    try:
        return build_meeting_context_pack(config=request.app.state.config, meeting_id=meeting_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/obsidian/glossary")
def obsidian_glossary_route(request: Request, refresh: bool = False) -> dict[str, object]:
    return extract_obsidian_glossary(config=request.app.state.config, force=refresh)


@router.get("/obsidian/meeting-context/{meeting_id}")
def obsidian_meeting_context_route(request: Request, meeting_id: str) -> dict[str, object]:
    from personal_context_node.storage.db_cache import cached_db_read

    config = request.app.state.config
    vault = config.knowledge_vault
    hot_mtime = 0
    if vault and (vault / "hot.md").is_file():
        try:
            hot_mtime = (vault / "hot.md").stat().st_mtime_ns
        except OSError:
            hot_mtime = 0

    def _compute() -> dict[str, object]:
        try:
            detail = meeting_detail(config=config, meeting_id=meeting_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        present = [str(p["display_name"]) for p in detail.get("participants", []) if p.get("status") == "present"]
        prior_names = [
            str(att.get("name") or "")
            for pr in detail.get("dingtalk_priors") or []
            for att in (pr.get("attendees") or [])
            if isinstance(att, dict) and att.get("name")
        ]
        session_ids = sorted({str(p["session_id"]) for p in detail.get("parts") or []})
        knowledge_refs: list[str] = []
        if session_ids:
            conn = connect(config.database_path)
            try:
                initialize(conn)
                ph = ",".join("?" for _ in session_ids)
                for row in fetch_all(
                    conn, f"select detail_json from knowledge_coverage where session_id in ({ph})", tuple(session_ids)
                ):
                    try:
                        import json

                        for ref in json.loads(row["detail_json"] or "{}").get("references") or []:
                            if ref not in knowledge_refs:
                                knowledge_refs.append(ref)
                    except Exception:
                        continue
            finally:
                conn.close()
        present_ids = [
            str(p["person_id"])
            for p in detail.get("participants", [])
            if p.get("status") == "present" and p.get("person_id")
        ]
        meeting_date = str(detail.get("date_key") or str(detail.get("started_at") or "")[:10])[:10] or None
        transcript_sample = " ".join(str(seg.get("text") or "") for seg in (detail.get("segments") or [])[:250])
        return match_obsidian_context(
            config=config,
            title=str(detail.get("title") or ""),
            participant_names=list(dict.fromkeys([*present, *prior_names])),
            existing_refs=knowledge_refs,
            transcript_sample=transcript_sample,
            participant_person_ids=present_ids,
            meeting_date=meeting_date,
        )

    return cached_db_read(
        config.database_path,
        "obsidian_meeting_context",
        _compute,
        extra_key=(meeting_id, hot_mtime),
    )


@router.get("/obsidian/proposals")
def list_proposals_route(
    request: Request, status: str | None = None, limit: int = 50
) -> dict[str, object]:
    proposals = list_obsidian_proposals(config=request.app.state.config, status=status, limit=limit)
    pending = sum(1 for p in proposals if p["status"] == "pending_review")
    return {"proposals": proposals, "pending": pending, "total": len(proposals)}


@router.post("/obsidian/proposals")
def submit_proposal_route(request: Request, payload: SubmitProposalRequest) -> dict[str, object]:
    try:
        return submit_obsidian_proposal(
            config=request.app.state.config,
            title=payload.title,
            summary=payload.summary,
            meeting_id=payload.meeting_id,
            session_ids=payload.session_ids,
            submitted_by=payload.submitted_by,
            operations=[op.model_dump() for op in payload.operations],
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/obsidian/proposals/{proposal_id}/approve")
def approve_proposal_route(request: Request, proposal_id: str) -> dict[str, object]:
    try:
        return approve_obsidian_proposal(config=request.app.state.config, proposal_id=proposal_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/obsidian/proposals/{proposal_id}/reject")
def reject_proposal_route(
    request: Request, proposal_id: str, payload: RejectProposalRequest | None = None
) -> dict[str, object]:
    req = payload or RejectProposalRequest()
    try:
        return reject_obsidian_proposal(
            config=request.app.state.config, proposal_id=proposal_id, feedback=req.feedback
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/mcp-config")
def mcp_config_route(request: Request) -> dict[str, object]:
    repo_root = Path(__file__).resolve().parents[3]
    config_file = repo_root / "config" / "local.toml"
    python_bin = sys.executable
    mcp_entry = {
        "command": python_bin,
        "args": ["-m", "personal_context_node.mcp_server", "--config", str(config_file)],
        "cwd": str(repo_root),
    }
    from personal_context_node.mcp_server import TOOL_DEFINITIONS

    return {
        "server_name": "wenjun-context",
        "protocol_version": "2024-11-05",
        "tool_count": len(TOOL_DEFINITIONS),
        "snippet": {"mcpServers": {"wenjun-context": mcp_entry}},
        "cli_command": f'"{python_bin}" -m personal_context_node.mcp_server --config "{config_file}"',
    }


@router.post("/audio/{audio_file_id}/recover")
def recover_audio_route(request: Request, audio_file_id: str) -> dict[str, object]:
    try:
        result = transcribe_windowed_fallback(config=request.app.state.config, audio_file_id=audio_file_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if result.get("status") == "recovered":
        request.app.state.worker.start()
    return result


@router.post("/priors/dingtalk/sync")
def dingtalk_sync_route(request: Request, payload: DingTalkSyncRequest | None = None) -> dict[str, object]:
    req = payload or DingTalkSyncRequest()
    try:
        cal = sync_dingtalk_calendar_priors(
            config=request.app.state.config,
            days_back=req.days_back,
            start_date=req.start_date,
            end_date=req.end_date,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    minutes_result: dict[str, object] | None = None
    if req.include_minutes:
        try:
            minutes_result = sync_dingtalk_minutes_priors(config=request.app.state.config, limit=30)
        except Exception as exc:
            minutes_result = {"source": "dingtalk_minutes", "error": str(exc)}
    return {**cal, "minutes": minutes_result}


@router.post("/priors/dingtalk/sync-minutes")
def dingtalk_minutes_sync_route(
    request: Request, payload: DingTalkMinutesSyncRequest | None = None
) -> dict[str, object]:
    req = payload or DingTalkMinutesSyncRequest()
    try:
        return sync_dingtalk_minutes_priors(config=request.app.state.config, limit=req.limit)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/priors/ics/sync")
def ics_calendar_sync_route(
    request: Request, payload: IcsCalendarSyncRequest | None = None
) -> dict[str, object]:
    """Sync read-only calendar priors from local .ics files, CalDAV/iCal URLs, or inline ICS content."""
    req = payload or IcsCalendarSyncRequest()
    paths = [Path(p) for p in req.ics_paths] if req.ics_paths is not None else None
    return sync_ics_calendar_priors(
        config=request.app.state.config,
        ics_paths=paths,
        ics_urls=req.ics_urls,
        inline_ics_text=req.inline_ics_text,
        days_back=req.days_back,
        days_ahead=req.days_ahead,
    )


@router.post("/anonymous-voices/{entity_id}/resolve")
def resolve_anonymous_voice_route(
    request: Request, entity_id: str, payload: ResolveAnonymousVoiceRequest
) -> dict[str, object]:
    try:
        return resolve_anonymous_voice(
            config=request.app.state.config,
            entity_id=entity_id,
            action=payload.action,
            person_id=payload.person_id,
            display_name=payload.display_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/maintenance/enqueue-missing-embeddings")
def enqueue_missing_embeddings_route(request: Request) -> dict[str, object]:
    result = enqueue_missing_embeddings(config=request.app.state.config)
    if result["enqueued_files"] > 0:
        request.app.state.worker.start()
    return result


@router.post("/maintenance/prune-cache")
def prune_cache_route(request: Request, payload: PruneCacheRequest | None = None) -> dict[str, object]:
    req = payload or PruneCacheRequest()
    return prune_segment_audio_cache(
        config=request.app.state.config,
        max_bytes=req.max_mb * 1024 * 1024,
    )


@router.post("/maintenance/clean-voiceprints")
def clean_voiceprints_route(request: Request) -> dict[str, int]:
    return clean_poisoned_voiceprints(config=request.app.state.config)


@router.post("/maintenance/compact-db")
def compact_db_route(request: Request, payload: CompactDbRequest | None = None) -> dict[str, object]:
    req = payload or CompactDbRequest()
    return compact_evidence_revisions(
        config=request.app.state.config,
        prune_unreferenced=req.prune_unreferenced,
        vacuum=req.vacuum,
    )


@router.post("/knowledge/reconcile")
def reconcile_knowledge_route(request: Request) -> dict[str, object]:
    config = request.app.state.config
    if config.knowledge_vault is None:
        raise HTTPException(status_code=400, detail="未配置 knowledge.vault")
    return sync_source_changes(config=config, limit=100)
