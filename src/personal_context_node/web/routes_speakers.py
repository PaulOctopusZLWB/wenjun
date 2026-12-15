# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from personal_context_node.config import AppConfig
from personal_context_node.person_names import (
    DuplicatePersonName, PersonNameChanged, PersonNotFound, create_person_record, rename_person_record,
)
from personal_context_node.segment_emotions import emotion_distribution, emotion_labels_for_scope
from personal_context_node.speaker_embeddings import (
    apply_neighbor_corrections,
    auto_attribute_enrolled,
    assign_cluster_to_person,
    clear_projection_results_cache,
    clear_segment_person_attributions,
    cluster_voiceprints,
    embedding_projection,
    global_clusters,
    identification_status,
    mark_noise_segments,
    enroll_person,
    label_segments_as_person,
    preview_neighbor_corrections,
    projection_scope_status,
    project_embeddings,
    PROJECTION_SCOPE_LIMIT,
    resolve_short_unidentified_segments,
    scoped_embedding_segment_ids,
    recluster_by_anchors,
    suggest_candidates_for_segments,
    suggest_people_for_session,
)
from personal_context_node.speaker_review import upsert_segment_person_override, upsert_speaker_mapping
from personal_context_node.storage.sqlite import connect, fetch_all, initialize
from personal_context_node.web import projection_cancellation


router = APIRouter(prefix="/api")


class AssignPersonRequest(BaseModel):
    person_id: str


class CreatePersonRequest(BaseModel):
    display_name: str
    person_type: str = "contact"


class RenamePersonRequest(BaseModel):
    display_name: str
    expected_display_name: str | None = None


class AssignPersonBulkRequest(BaseModel):
    speakers: list[str]
    person_id: str


class ReclusterRequest(BaseModel):
    anchors: dict[str, str]
    threshold: float = 0.5
    session_id: str | None = None
    day: str | None = None


class AutoClusterRequest(BaseModel):
    min_cluster_size: int = 30
    session_id: str | None = None
    day: str | None = None


class MarkNoiseRequest(BaseModel):
    filler: bool = False
    max_duration_ms: int | None = None
    noise_person_id: str | None = None
    session_id: str | None = None
    day: str | None = None


class ResolveShortRequest(BaseModel):
    session_id: str
    short_ms: int = 800
    backchannel_ms: int = 1500
    noise_blip_ms: int = 500


class ExtractEmbeddingsRequest(BaseModel):
    session_id: str | None = None
    day: str | None = None


class ExtractEmotionsRequest(BaseModel):
    session_id: str | None = None
    day: str | None = None


class LabelSegmentsRequest(BaseModel):
    segment_ids: list[str]


class ClearSegmentAttributionsRequest(BaseModel):
    segment_ids: list[str]


class EnrollPersonRequest(BaseModel):
    segment_ids: list[str] | None = None


class SuggestPeopleRequest(BaseModel):
    session_id: str


class SuggestForSegmentsRequest(BaseModel):
    segment_ids: list[str]
    session_id: str | None = None
    target_person_id: str | None = None
    new_person_name: str | None = None
    top_k: int = 5


class AutoAttributeRequest(BaseModel):
    session_id: str | None = None
    day: str | None = None
    threshold: float = 0.5


class NeighborCorrectionRequest(BaseModel):
    session_ids: list[str] = []
    days: list[str] = []
    k: int = 15
    min_neighbours: int = 8
    majority_ratio: float = 0.75
    similarity_floor: float = 0.35
    max_points: int = 0
    projection_id: str | None = None
    exclude_person_ids: list[str] = []
    viewport_aspect: float = 1.0
    preview_token: str | None = None


class MergePeopleRequest(BaseModel):
    from_id: str
    into_id: str


class ProjectionRequest(BaseModel):
    session_ids: list[str] = []
    days: list[str] = []
    method: str = "umap"
    n_neighbors: int = 15
    min_dist: float = 0.1
    pca_x: int = 0
    pca_y: int = 1
    perplexity: int = 30
    max_points: int = 0
    projection_job_id: str | None = None


def _assign_speaker_to_person(conn, *, speaker: str, person_id: str, person_label: str, now: str) -> None:
    """Map one speaker/cluster to a person (mirrors the single assign-person route).

    Ensures a speaker_clusters row exists (it carries a not-null label) then upserts the
    speaker_mapping; v_segment_attribution then collapses the cluster's segments onto the person.
    """
    conn.execute(
        "insert into speaker_clusters (speaker_cluster_id, label, source_type, source_ref, created_at) values (?, ?, ?, ?, ?) on conflict(speaker_cluster_id) do nothing",
        (speaker, speaker, "web_review", speaker, now),
    )
    upsert_speaker_mapping(conn, speaker=speaker, person_id=person_id, person_label=person_label, now=now, source="web_review")


def _person_label(conn, *, person_id: str) -> str:
    rows = fetch_all(conn, "select display_name from persons where person_id = ?", (person_id,))
    if not rows:
        raise ValueError(f"unknown person_id: {person_id}")
    return str(rows[0]["display_name"])


def _delete_person(conn, *, person_id: str) -> None:
    """Remove a person and every row that references them, in the caller's transaction.

    Deletes the person's segment_person_overrides, person_voiceprints, and speaker_mappings;
    nulls sessions.primary_person_id pointing at them; then deletes the persons row. The caller
    has already verified the person exists and is responsible for the commit.
    """
    conn.execute("delete from segment_person_overrides where person_id = ?", (person_id,))
    conn.execute("delete from person_voiceprints where person_id = ?", (person_id,))
    conn.execute("delete from speaker_mappings where person_id = ?", (person_id,))
    conn.execute("delete from meeting_participants where person_id = ?", (person_id,))
    conn.execute("delete from session_participants where person_id = ?", (person_id,))
    conn.execute("delete from segment_identity_negative_feedback where person_id = ?", (person_id,))
    conn.execute(
        "delete from segment_identity_acceptances where decision_id in (select decision_id from speaker_identity_decisions where person_id = ?)",
        (person_id,),
    )
    conn.execute(
        "delete from speaker_identity_references where decision_id in (select decision_id from speaker_identity_decisions where person_id = ?)",
        (person_id,),
    )
    conn.execute("delete from speaker_identity_decisions where person_id = ?", (person_id,))
    conn.execute("update sessions set primary_person_id = null where primary_person_id = ?", (person_id,))
    conn.execute("delete from persons where person_id = ?", (person_id,))


@router.get("/persons")
def list_persons(request: Request) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(
            conn,
            "select person_id, display_name, person_type, is_self from persons order by is_self desc, display_name",
        )
    finally:
        conn.close()
    return {"persons": rows}


@router.post("/persons")
def create_person(request: Request, payload: CreatePersonRequest) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    try:
        return create_person_record(config=config, display_name=payload.display_name, person_type=payload.person_type)
    except DuplicatePersonName as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/persons/{person_id}")
def rename_person_route(request: Request, person_id: str, payload: RenamePersonRequest) -> dict[str, object]:
    try:
        result = rename_person_record(
            config=request.app.state.config, person_id=person_id, display_name=payload.display_name,
            expected_display_name=payload.expected_display_name,
        )
    except PersonNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (DuplicatePersonName, PersonNameChanged) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clear_projection_results_cache()
    return result


@router.delete("/persons/{person_id}")
def delete_person_route(request: Request, person_id: str) -> dict[str, bool]:
    """Delete a person (e.g. an accidental duplicate) and cascade across every referencing table.

    All deletions/nulling happen in one transaction; 404 if the person does not exist. The 2D
    voiceprint map colors segments by person, so clear its projection cache afterward.
    """
    config: AppConfig = request.app.state.config
    conn = connect(config.database_path)
    try:
        initialize(conn)
        if not fetch_all(conn, "select 1 from persons where person_id = ?", (person_id,)):
            raise HTTPException(status_code=404, detail=f"unknown person_id: {person_id}")
        _delete_person(conn, person_id=person_id)
        conn.commit()
    finally:
        conn.close()
    clear_projection_results_cache()  # segments lose their color; fitted coords stay valid
    return {"deleted": True}


@router.post("/people/merge")
def merge_people_route(request: Request, payload: MergePeopleRequest) -> dict[str, int]:
    """Merge a duplicate person (from_id) into another (into_id) without losing labels.

    Reassigns from_id's segment_person_overrides (person_id + person_label) and speaker_mappings to
    into_id, then deletes from_id (cascading the rest). 404 if either is missing; 400 if from==into.
    Returns the number of attribution rows moved (overrides + mappings).
    """
    if payload.from_id == payload.into_id:
        raise HTTPException(status_code=400, detail="from_id and into_id must differ")
    config: AppConfig = request.app.state.config
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        try:
            into_label = _person_label(conn, person_id=payload.into_id)
            _person_label(conn, person_id=payload.from_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        # Reassign from_id's labels to into_id (keeping the attribution), then delete from_id.
        overrides = conn.execute(
            "update segment_person_overrides set person_id = ?, person_label = ? where person_id = ?",
            (payload.into_id, into_label, payload.from_id),
        )
        mappings = conn.execute(
            "update speaker_mappings set person_id = ?, person_label = ? where person_id = ?",
            (payload.into_id, into_label, payload.from_id),
        )
        now = datetime.now(timezone.utc).isoformat()
        for row in conn.execute("select meeting_id,status,source,updated_at from meeting_participants where person_id=?", (payload.from_id,)).fetchall():
            existing = conn.execute("select status from meeting_participants where meeting_id=? and person_id=?", (row["meeting_id"], payload.into_id)).fetchone()
            if not existing:
                conn.execute("insert into meeting_participants values(?,?,?,?,?)", (row["meeting_id"], payload.into_id, row["status"], row["source"], row["updated_at"]))
            elif existing["status"] != row["status"]:
                conn.execute("update meeting_participants set status='uncertain',source='merge_conflict',updated_at=? where meeting_id=? and person_id=?", (now, row["meeting_id"], payload.into_id))
        for row in conn.execute("select session_id,status,source,note,updated_at from session_participants where person_id=?", (payload.from_id,)).fetchall():
            existing = conn.execute("select status from session_participants where session_id=? and person_id=?", (row["session_id"], payload.into_id)).fetchone()
            if not existing:
                conn.execute("insert into session_participants values(?,?,?,?,?,?)", (row["session_id"], payload.into_id, row["status"], row["source"], row["note"], row["updated_at"]))
            elif existing["status"] != row["status"]:
                conn.execute("update session_participants set status='uncertain',source='merge_conflict',note=?,updated_at=? where session_id=? and person_id=?", ("合并人物时出席状态冲突，待核对", now, row["session_id"], payload.into_id))
        for row in conn.execute("select segment_id,session_id,source,note,updated_at from segment_identity_negative_feedback where person_id=?", (payload.from_id,)).fetchall():
            conn.execute("""insert or ignore into segment_identity_negative_feedback
                (segment_id,person_id,session_id,source,note,updated_at) values(?,?,?,?,?,?)""",
                (row["segment_id"], payload.into_id, row["session_id"], row["source"], row["note"], row["updated_at"]))
        moved = overrides.rowcount + mappings.rowcount
        _delete_person(conn, person_id=payload.from_id)
        conn.commit()
    finally:
        conn.close()
    clear_projection_results_cache()  # the merged person's segments recolor; fitted coords stay valid
    try:
        enroll_person(config=config, person_id=payload.into_id)
    except ValueError:
        pass
    return {"moved": moved}


@router.post("/speakers/{speaker}/assign-person")
def assign_speaker_route(request: Request, speaker: str, payload: AssignPersonRequest) -> dict[str, str]:
    config: AppConfig = request.app.state.config
    now = datetime.now(timezone.utc).isoformat()
    conn = connect(config.database_path)
    try:
        initialize(conn)
        try:
            label = _person_label(conn, person_id=payload.person_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _assign_speaker_to_person(conn, speaker=speaker, person_id=payload.person_id, person_label=label, now=now)
        conn.commit()
    finally:
        conn.close()
    clear_projection_results_cache()
    return {"speaker": speaker, "person_id": payload.person_id, "person_label": label}


@router.get("/speakers/clusters")
def list_speaker_clusters(request: Request, day: str) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    conn = connect(config.database_path)
    try:
        initialize(conn)
        clusters = fetch_all(
            conn,
            """
            with day_segments as (
              select
                ts.speaker_cluster_id,
                ts.segment_id,
                ts.text,
                ts.end_ms - ts.start_ms as speech_ms
              from transcript_segments ts
              join sessions sess on sess.session_id = ts.session_id
              where sess.date_key = ? and ts.is_active = 1
            )
            select
              ds.speaker_cluster_id,
              mapping.person_id as person_id,
              mapping.person_label as person_label,
              count(*) as segment_count,
              coalesce(sum(ds.speech_ms), 0) as total_speech_ms,
              (
                select s.segment_id from day_segments s
                where s.speaker_cluster_id = ds.speaker_cluster_id
                order by s.speech_ms desc, s.segment_id
                limit 1
              ) as sample_segment_id,
              (
                select s.text from day_segments s
                where s.speaker_cluster_id = ds.speaker_cluster_id
                order by s.speech_ms desc, s.segment_id
                limit 1
              ) as sample_text
            from day_segments ds
            left join speaker_mappings mapping on mapping.speaker_cluster_id = ds.speaker_cluster_id
            group by ds.speaker_cluster_id, mapping.person_id, mapping.person_label
            order by segment_count desc, ds.speaker_cluster_id
            """,
            (day,),
        )
    finally:
        conn.close()
    return {"clusters": clusters}


@router.post("/speakers/assign-person-bulk")
def assign_person_bulk_route(request: Request, payload: AssignPersonBulkRequest) -> dict[str, int]:
    if not payload.speakers:
        raise HTTPException(status_code=400, detail="speakers must not be empty")
    config: AppConfig = request.app.state.config
    now = datetime.now(timezone.utc).isoformat()
    conn = connect(config.database_path)
    try:
        initialize(conn)
        try:
            label = _person_label(conn, person_id=payload.person_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        for speaker in payload.speakers:
            _assign_speaker_to_person(conn, speaker=speaker, person_id=payload.person_id, person_label=label, now=now)
        conn.commit()
    finally:
        conn.close()
    clear_projection_results_cache()
    return {"assigned": len(payload.speakers)}


@router.post("/transcripts/segments/{segment_id}/person-override")
def segment_override_route(request: Request, segment_id: str, payload: AssignPersonRequest) -> dict[str, str]:
    config: AppConfig = request.app.state.config
    now = datetime.now(timezone.utc).isoformat()
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        try:
            label = _person_label(conn, person_id=payload.person_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if conn.execute("select 1 from transcript_segments where segment_id=? and is_active=1",
                        (segment_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail="片段已更新或不存在，请刷新后标注")
        upsert_segment_person_override(conn, segment_id=segment_id, person_id=payload.person_id, person_label=label, now=now)
        from personal_context_node.identity_review import confirm_labeled_segment_presence

        confirm_labeled_segment_presence(conn, person_id=payload.person_id, segment_ids=[segment_id], now=now)
        conn.commit()
    finally:
        conn.close()
    clear_projection_results_cache()
    return {"segment_id": segment_id, "person_id": payload.person_id, "person_label": label}


@router.get("/speakers/embedding-status")
def embedding_status_route(request: Request, day: str | None = None, session_id: str | None = None) -> dict[str, int]:
    config: AppConfig = request.app.state.config
    where = ["ts.is_active = 1"]
    params: list[object] = []
    join = ""
    if session_id is not None:
        where.append("ts.session_id = ?")
        params.append(session_id)
    if day is not None:
        join = "join sessions s on s.session_id = ts.session_id"
        where.append("s.date_key = ?")
        params.append(day)
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(
            conn,
            f"""
            select
              count(*) as total,
              sum(case when exists (select 1 from segment_embeddings se where se.segment_id = ts.segment_id) then 1 else 0 end) as embedded
            from transcript_segments ts
            {join}
            where {" and ".join(where)}
            """,
            tuple(params),
        )
    finally:
        conn.close()
    total = int(rows[0]["total"] or 0)
    embedded = int(rows[0]["embedded"] or 0)
    return {"total": total, "embedded": embedded, "pending": total - embedded}


@router.get("/speakers/embedding-projection")
def embedding_projection_route(
    request: Request, session_id: str | None = None, day: str | None = None, method: str = "umap"
) -> dict[str, object]:
    """2D projection of in-scope CAM++ voiceprints for a scatter "voiceprint map" (UMAP/PCA)."""
    if method not in {"umap", "pca"}:
        raise HTTPException(status_code=400, detail="method must be one of: umap, pca")
    config: AppConfig = request.app.state.config
    count = len(scoped_embedding_segment_ids(config=config, session_id=session_id, day=day))
    if count > PROJECTION_SCOPE_LIMIT:
        raise HTTPException(status_code=400, detail=f"投射范围有 {count} 段，超过上限 {PROJECTION_SCOPE_LIMIT} 段")
    return embedding_projection(config=config, session_id=session_id, day=day, method=method)


@router.post("/speakers/projection")
def projection_route(request: Request, payload: ProjectionRequest) -> dict[str, object]:
    """Multi-scope, tunable 2D projection of in-scope CAM++ voiceprints (UMAP/PCA-components/t-SNE).

    Projects the union of the given sessions + days together, without sampling. Requests above
    the interactive scope limit are rejected before fitting the projection.
    """
    if payload.method not in {"umap", "pca", "tsne"}:
        raise HTTPException(status_code=400, detail="method must be one of: umap, pca, tsne")
    config: AppConfig = request.app.state.config
    job = None
    try:
        if payload.projection_job_id:
            job = projection_cancellation.register(payload.projection_job_id)
        result = project_embeddings(
            config=config,
            session_ids=payload.session_ids,
            days=payload.days,
            method=payload.method,
            n_neighbors=payload.n_neighbors,
            min_dist=payload.min_dist,
            pca_x=payload.pca_x,
            pca_y=payload.pca_y,
            perplexity=payload.perplexity,
            max_points=0,
            hard_limit=PROJECTION_SCOPE_LIMIT,
            strict_umap=True,
            fit_coords=(lambda matrix, **kwargs: projection_cancellation.fit(job, matrix, **kwargs)) if job else None,
        )
        if job and job.cancelled.is_set():
            raise ValueError("投射已取消")
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        if job and payload.projection_job_id:
            projection_cancellation.finish(payload.projection_job_id, job)


@router.post("/speakers/projection-scope")
def projection_scope_route(request: Request, payload: ProjectionRequest) -> dict[str, int]:
    return projection_scope_status(
        config=request.app.state.config, session_ids=payload.session_ids, days=payload.days
    )


@router.post("/speakers/projection-cancel/{job_id}")
def projection_cancel_route(job_id: str) -> dict[str, bool]:
    try:
        projection_cancellation.cancel(job_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"cancelled": True}


@router.post("/speakers/extract-embeddings")
def extract_embeddings_route(request: Request, payload: ExtractEmbeddingsRequest) -> dict[str, bool]:
    """Kick off background CAM++ voiceprint extraction over pending segments (optionally scoped).

    The resident model is loaded and released inside the worker thread; returns immediately with
    started=False if an extraction (or any worker job) is already running.
    """
    worker = request.app.state.worker
    started = worker.start_embedding_extraction(session_id=payload.session_id, day=payload.day)
    return {"started": started}


@router.get("/emotions/status")
def emotion_status_route(request: Request, day: str | None = None, session_id: str | None = None) -> dict[str, int]:
    config: AppConfig = request.app.state.config
    where = ["ts.is_active = 1"]
    params: list[object] = []
    join = ""
    if session_id is not None:
        where.append("ts.session_id = ?")
        params.append(session_id)
    if day is not None:
        join = "join sessions s on s.session_id = ts.session_id"
        where.append("s.date_key = ?")
        params.append(day)
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(
            conn,
            f"""
            select
              count(*) as total,
              sum(case when exists (select 1 from segment_emotions se where se.segment_id = ts.segment_id) then 1 else 0 end) as emoted
            from transcript_segments ts
            {join}
            where {" and ".join(where)}
            """,
            tuple(params),
        )
    finally:
        conn.close()
    total = int(rows[0]["total"] or 0)
    emoted = int(rows[0]["emoted"] or 0)
    return {"total": total, "emoted": emoted, "pending": total - emoted}


@router.get("/emotions/distribution")
def emotion_distribution_route(
    request: Request, session_id: str | None = None, day: str | None = None
) -> dict[str, object]:
    """Per-segment dominant-emotion distribution (overall + per-speaker) over an active scope."""
    config: AppConfig = request.app.state.config
    return emotion_distribution(config=config, session_id=session_id, day=day)


@router.get("/emotions/labels")
def emotion_labels_route(
    request: Request, session_id: str | None = None, day: str | None = None
) -> dict[str, object]:
    """``{labels: {segment_id: dominant_emotion}}`` for the map's color-by-emotion mode."""
    config: AppConfig = request.app.state.config
    return {"labels": emotion_labels_for_scope(config=config, session_id=session_id, day=day)}


@router.post("/emotions/extract")
def extract_emotions_route(request: Request, payload: ExtractEmotionsRequest) -> dict[str, bool]:
    """Kick off background acoustic-emotion (emotion2vec) extraction over pending segments.

    The resident model is loaded and released inside the worker thread; returns immediately with
    started=False if an extraction (or any worker job) is already running.
    """
    worker = request.app.state.worker
    started = worker.start_emotion_extraction(session_id=payload.session_id, day=payload.day)
    return {"started": started}


@router.post("/speakers/recluster")
def recluster_route(request: Request, payload: ReclusterRequest) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    try:
        return recluster_by_anchors(
            config=config,
            anchors=payload.anchors,
            threshold=payload.threshold,
            scope_session_id=payload.session_id,
            scope_day=payload.day,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/speakers/identification-status")
def identification_status_route(request: Request) -> dict[str, object]:
    """Progress signals for the 声纹 gate + stepper: total/embedded/clusters/identified/unidentified
    over all active segments. unidentified=0 means every voice is attributed (gate-ready)."""
    config: AppConfig = request.app.state.config
    return identification_status(config=config)


@router.get("/speakers/global-clusters")
def global_clusters_route(request: Request, min_size: int = 1) -> dict[str, object]:
    """List GLOBAL voiceprint clusters (vp_*) largest-first, with size + sample + current person.
    Feeds the cluster→person panel (cross-file, unlike the per-day /speakers/clusters)."""
    config: AppConfig = request.app.state.config
    return {"clusters": global_clusters(config=config, min_size=min_size)}


@router.post("/speakers/clusters/{cluster_id}/assign-person")
def assign_cluster_route(request: Request, cluster_id: str, payload: AssignPersonRequest) -> dict[str, object]:
    """Attribute every active segment of a voiceprint cluster to one person (one-click cluster→人).
    Writes per-segment manual overrides (consistent with map-lasso labels, survives re-cluster)."""
    config: AppConfig = request.app.state.config
    try:
        return assign_cluster_to_person(config=config, cluster_id=cluster_id, person_id=payload.person_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/speakers/auto-cluster")
def auto_cluster_route(request: Request, payload: AutoClusterRequest) -> dict[str, object]:
    """Coarse unsupervised speaker grouping by voiceprint: rewrites speaker_cluster_id to global
    vp_* groups (replacing the per-file, collision-prone spk_NN labels). Run once for a first
    pass, then refine in the panel (rename / assign / merge). Reversible and re-runnable."""
    config: AppConfig = request.app.state.config
    return cluster_voiceprints(
        config=config,
        min_cluster_size=payload.min_cluster_size,
        scope_session_id=payload.session_id,
        scope_day=payload.day,
    )


@router.post("/speakers/mark-noise")
def mark_noise_route(request: Request, payload: MarkNoiseRequest) -> dict[str, object]:
    """Bulk-attribute meaningless segments to a non_speaker noise person: filler/backchannel text
    (嗯/啊/…) and/or segments shorter than a duration threshold. Never overwrites a manual label to
    a real person."""
    config: AppConfig = request.app.state.config
    try:
        return mark_noise_segments(
            config=config,
            noise_person_id=payload.noise_person_id,
            filler=payload.filler,
            max_duration_ms=payload.max_duration_ms,
            scope_session_id=payload.session_id,
            scope_day=payload.day,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/speakers/resolve-short")
def resolve_short_route(request: Request, payload: ResolveShortRequest) -> dict[str, object]:
    """Resolve ultra-short & filler unidentified segments in a session via pure-channel
    inheritance, strong same-session centroid match, and residual filler->noise routing."""
    config: AppConfig = request.app.state.config
    from personal_context_node.speaker_identify import absent_person_ids

    absent = absent_person_ids(config=config, session_id=payload.session_id)
    result = resolve_short_unidentified_segments(
        config=config,
        session_id=payload.session_id,
        exclude_person_ids=absent,
        short_ms=payload.short_ms,
        backchannel_ms=payload.backchannel_ms,
        noise_blip_ms=payload.noise_blip_ms,
    )
    return {"session_id": payload.session_id, **result}


@router.get("/speakers/segments")
def segments_for_labeling_route(
    request: Request, session_id: str, speaker: str | None = None, limit: int = 200
) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    where = ["ts.is_active = 1", "ts.session_id = ?"]
    params: list[object] = [session_id]
    if speaker is not None:
        where.append("ts.speaker = ?")
        params.append(speaker)
    params.append(limit)
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(
            conn,
            f"""
            select
              ts.segment_id,
              ts.text,
              ts.speaker,
              ts.absolute_start_at,
              exists (select 1 from segment_embeddings se where se.segment_id = ts.segment_id) as has_embedding
            from transcript_segments ts
            where {" and ".join(where)}
            order by ts.absolute_start_at, ts.segment_id
            limit ?
            """,
            tuple(params),
        )
    finally:
        conn.close()
    segments = [
        {
            "segment_id": row["segment_id"],
            "text": row["text"],
            "speaker": row["speaker"],
            "absolute_start_at": row["absolute_start_at"],
            "has_embedding": bool(row["has_embedding"]),
        }
        for row in rows
    ]
    return {"segments": segments}


@router.post("/speakers/suggest-for-segments")
def suggest_for_segments_route(request: Request, payload: SuggestForSegmentsRequest) -> dict[str, object]:
    """Return Top-K enrolled voiceprint candidates and mislabel/duplicate/mixed-selection guards."""
    config: AppConfig = request.app.state.config
    top_k = max(1, min(10, int(payload.top_k)))
    return suggest_candidates_for_segments(
        config=config,
        segment_ids=payload.segment_ids,
        target_person_id=payload.target_person_id,
        new_person_name=payload.new_person_name,
        session_id=payload.session_id,
        top_k=top_k,
    )


@router.post("/people/{person_id}/label-segments")
def label_segments_route(request: Request, person_id: str, payload: LabelSegmentsRequest) -> dict[str, int]:
    """Bulk-attribute segments to a person (the map's lasso-to-label commit)."""
    if not payload.segment_ids:
        raise HTTPException(status_code=400, detail="segment_ids must not be empty")
    config: AppConfig = request.app.state.config
    try:
        labeled = label_segments_as_person(config=config, person_id=person_id, segment_ids=payload.segment_ids)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"labeled": labeled}


@router.post("/people/clear-segment-attributions")
def clear_segment_attributions_route(request: Request, payload: ClearSegmentAttributionsRequest) -> dict[str, int]:
    """Clear selected per-segment person overrides so they return to 未识别 on the map."""
    if not payload.segment_ids:
        return {"cleared": 0}
    config: AppConfig = request.app.state.config
    return clear_segment_person_attributions(config=config, segment_ids=payload.segment_ids)


@router.post("/people/neighbor-correction/preview")
def neighbor_correction_preview_route(request: Request, payload: NeighborCorrectionRequest) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    try:
        if not payload.projection_id:
            if not payload.session_ids and not payload.days:
                raise ValueError("请选择投射范围")
            status = projection_scope_status(config=config, session_ids=payload.session_ids, days=payload.days)
            if status["embedded"] > PROJECTION_SCOPE_LIMIT:
                raise ValueError(f"投射范围有 {status['embedded']} 段，超过上限 {PROJECTION_SCOPE_LIMIT} 段")
        return preview_neighbor_corrections(
            config=config,
            session_ids=payload.session_ids,
            days=payload.days,
            k=payload.k,
            min_neighbours=payload.min_neighbours,
            majority_ratio=payload.majority_ratio,
            similarity_floor=payload.similarity_floor,
            max_points=0,
            exclude_person_ids=set(payload.exclude_person_ids),
            projection_id=payload.projection_id,
            viewport_aspect=payload.viewport_aspect,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/people/neighbor-correction/apply")
def neighbor_correction_apply_route(request: Request, payload: NeighborCorrectionRequest) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    try:
        if not payload.preview_token:
            raise ValueError("请先预览邻域纠偏")
        if not payload.projection_id:
            if not payload.session_ids and not payload.days:
                raise ValueError("请选择投射范围")
            status = projection_scope_status(config=config, session_ids=payload.session_ids, days=payload.days)
            if status["embedded"] > PROJECTION_SCOPE_LIMIT:
                raise ValueError(f"投射范围有 {status['embedded']} 段，超过上限 {PROJECTION_SCOPE_LIMIT} 段")
        return apply_neighbor_corrections(
            config=config,
            session_ids=payload.session_ids,
            days=payload.days,
            k=payload.k,
            min_neighbours=payload.min_neighbours,
            majority_ratio=payload.majority_ratio,
            similarity_floor=payload.similarity_floor,
            max_points=0,
            exclude_person_ids=set(payload.exclude_person_ids),
            projection_id=payload.projection_id,
            viewport_aspect=payload.viewport_aspect,
            preview_token=payload.preview_token,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/people/{person_id}/enroll")
def enroll_person_route(request: Request, person_id: str, payload: EnrollPersonRequest) -> dict[str, object]:
    """Enroll a person's voiceprint from explicit segments (or their attributed segments)."""
    config: AppConfig = request.app.state.config
    conn = connect(config.database_path)
    try:
        initialize(conn)
        try:
            _person_label(conn, person_id=person_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    finally:
        conn.close()
    try:
        return enroll_person(config=config, person_id=person_id, segment_ids=payload.segment_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/people")
def list_people_route(request: Request) -> dict[str, object]:
    """Persons enriched with enrollment + attribution counts (powers the People panel)."""
    config: AppConfig = request.app.state.config
    conn = connect(config.database_path)
    try:
        rows = fetch_all(
            conn,
            """
            select
              p.person_id,
              p.display_name,
              p.person_type,
              p.is_self,
              exists (select 1 from person_voiceprints vp where vp.person_id = p.person_id) as enrolled,
              coalesce(counts.attributed_count, 0) as attributed_count,
              coalesce(counts.manual_count, 0) as manual_count
            from persons p
            left join (
              select person_id, count(*) as attributed_count,
                sum(case when source = 'manual' then 1 else 0 end) as manual_count
              from segment_person_overrides
              group by person_id
            ) counts on counts.person_id = p.person_id
            order by p.is_self desc, p.display_name
            """,
        )
    finally:
        conn.close()
    people = [
        {
            "person_id": row["person_id"],
            "display_name": row["display_name"],
            "person_type": row["person_type"],
            "is_self": row["is_self"],
            "enrolled": bool(row["enrolled"]),
            "attributed_count": int(row["attributed_count"] or 0),
            "manual_count": int(row["manual_count"] or 0),
        }
        for row in rows
    ]
    return {"people": people}


@router.post("/speakers/suggest")
def suggest_people_route(request: Request, payload: SuggestPeopleRequest) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    return suggest_people_for_session(config=config, session_id=payload.session_id)


@router.post("/people/auto-attribute")
def auto_attribute_route(request: Request, payload: AutoAttributeRequest) -> dict[str, object]:
    config: AppConfig = request.app.state.config
    try:
        return auto_attribute_enrolled(
            config=config,
            session_id=payload.session_id,
            day=payload.day,
            threshold=payload.threshold,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
