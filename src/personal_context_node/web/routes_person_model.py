# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""REST routes for Person Registry, SCD Type 2 Role History, Relationships & Obsidian v2 Sync."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from personal_context_node.person_obsidian_sync import build_person_sync_proposal
from personal_context_node.person_registry import (
    audit_person_registry,
    compute_cooccurrence_signals,
    get_person_profile,
    get_person_role_at,
    list_person_deltas,
    list_person_role_history,
    record_person_role_change,
    soft_merge_person,
    upsert_person_profile,
)
from personal_context_node.storage.sqlite import connect, initialize

router = APIRouter(prefix="/api/person-model")


class UpsertProfileRequest(BaseModel):
    scope: str | None = None
    entity_granularity: str | None = None
    profile_tier: str | None = None
    pinned_active: bool | None = None
    employee_id: str | None = None
    aliases: list[str] | None = None
    add_aliases: list[str] | None = None
    projects: list[str] | None = None
    obsidian_card_path: str | None = None
    notes: str | None = None


class RecordRoleChangeRequest(BaseModel):
    org: str | None = None
    role_title: str | None = None
    manager_person_id: str | None = None
    manager_name: str = ""
    effective_date: str | None = None
    change_reason: str = "transfer"
    source: str = "manual"
    evidence_ref: str = ""
    overwrite_current: bool = False


class MergePersonRequest(BaseModel):
    target_person_id: str
    reason: str = ""


class SyncProposeRequest(BaseModel):
    person_ids_or_names: list[str] | None = None
    sync_all_active: bool = False
    sync_roster: bool = True
    sync_relationships: bool = False
    dry_run: bool = False
    title: str | None = None
    summary: str | None = None
    submitted_by: str = Field(default="web:person_model")


@router.get("/audit")
def person_registry_audit_route(
    request: Request,
    dormant_days: int = 60,
    stale_rel_days: int = 30,
    reference_date: str | None = None,
) -> dict[str, object]:
    try:
        return audit_person_registry(
            request.app.state.config,
            dormant_days=dormant_days,
            stale_rel_days=stale_rel_days,
            reference_date=reference_date,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/relationships")
def relationship_signals_route(
    request: Request,
    min_co_sessions: int = 2,
    stale_days: int = 30,
    reference_date: str | None = None,
) -> dict[str, object]:
    try:
        return compute_cooccurrence_signals(
            request.app.state.config,
            min_co_sessions=min_co_sessions,
            stale_days=stale_days,
            reference_date=reference_date,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/deltas")
def person_deltas_route(
    request: Request,
    status: str | None = None,
    target_key: str | None = None,
    limit: int = 100,
) -> dict[str, object]:
    rows = list_person_deltas(
        config=request.app.state.config,
        status=status,
        target_key=target_key,
        limit=limit,
    )
    return {"deltas": rows, "total": len(rows)}


@router.get("/persons/{person_id_or_name}")
def person_detail_route(
    request: Request,
    person_id_or_name: str,
    on_date: str | None = None,
) -> dict[str, object]:
    config = request.app.state.config
    try:
        profile = get_person_profile(config=config, person_id_or_name=person_id_or_name)
        pid = str(profile["person_id"])
        history = list_person_role_history(config, pid)
        role_at = None
        if on_date:
            conn = connect(config.database_path)
            try:
                initialize(conn)
                role_at = get_person_role_at(conn, pid, on_date)
            finally:
                conn.close()
        return {
            **profile,
            "role_history": history,
            "role_at_date": role_at,
        }
    except ValueError as exc:
        code = 404 if "not found" in str(exc) else 400
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.post("/persons/{person_id_or_name}/profile")
def upsert_person_profile_route(
    request: Request,
    person_id_or_name: str,
    payload: UpsertProfileRequest,
) -> dict[str, object]:
    try:
        return upsert_person_profile(
            config=request.app.state.config,
            person_id_or_name=person_id_or_name,
            scope=payload.scope,
            entity_granularity=payload.entity_granularity,
            profile_tier=payload.profile_tier,
            pinned_active=payload.pinned_active,
            employee_id=payload.employee_id,
            aliases=payload.aliases,
            add_aliases=payload.add_aliases,
            projects=payload.projects,
            obsidian_card_path=payload.obsidian_card_path,
            notes=payload.notes,
        )
    except ValueError as exc:
        code = 404 if "not found" in str(exc) else 400
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.post("/persons/{person_id_or_name}/roles")
def record_role_change_route(
    request: Request,
    person_id_or_name: str,
    payload: RecordRoleChangeRequest,
) -> dict[str, object]:
    try:
        return record_person_role_change(
            request.app.state.config,
            person_id_or_name,
            org=payload.org,
            role_title=payload.role_title,
            manager_person_id=payload.manager_person_id,
            manager_name=payload.manager_name,
            effective_date=payload.effective_date,
            change_reason=payload.change_reason,
            source=payload.source,
            evidence_ref=payload.evidence_ref,
            overwrite_current=payload.overwrite_current,
        )
    except ValueError as exc:
        code = 404 if "not found" in str(exc) else 400
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.post("/persons/{source_id}/merge")
def soft_merge_person_route(
    request: Request,
    source_id: str,
    payload: MergePersonRequest,
) -> dict[str, object]:
    try:
        return soft_merge_person(
            request.app.state.config,
            source_id,
            payload.target_person_id,
            reason=payload.reason,
        )
    except ValueError as exc:
        code = 404 if "not found" in str(exc) else 400
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.post("/sync-propose")
def sync_propose_route(
    request: Request,
    payload: SyncProposeRequest,
) -> dict[str, object]:
    try:
        return build_person_sync_proposal(
            request.app.state.config,
            person_ids_or_names=payload.person_ids_or_names,
            sync_all_active=payload.sync_all_active,
            sync_roster=payload.sync_roster,
            sync_relationships=payload.sync_relationships,
            dry_run=payload.dry_run,
            title=payload.title,
            summary=payload.summary,
            submitted_by=payload.submitted_by,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
