# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Automatic per-session speaker identification (simplified 3-step ``identify_speakers`` leaf).

Once voiceprints land for a session, this pass turns raw segments into a reviewable "who spoke"
draft with zero clicks:

  1. **Cluster (分声音)** — session-centered (alpha=0.5) duration-core (>=800ms) UMAP-2D + HDBSCAN
     + greedy 192D centered-cosine merge (>=0.60) + centered-kNN backfill groups the session's
     voices into clean ``vp_*`` clusters while keeping low-similarity <500ms blips unassigned.
  2. **Identify (认熟人)** — Cluster-First matching against Clean Core Centroids using Cohort
     Z-Score + raw similarity floor + Top1-Top2 margin + per-segment support, wired with
     ``session_participants(present)`` and DingTalk calendar/minutes priors (and excluding
     ``absent`` participants). Blind 1% share pruning is disabled by default so real low-share
     speakers are preserved.
  3. **Propagate (图传播补全)** — if the session already contains manual anchors (or after a user
     labels a voice), Cluster-Snap + sparse cosine^3 kNN label spreading fills same-speaker
     drifted segments without touching manual labels or absent participants.
"""

from __future__ import annotations

from personal_context_node.config import AppConfig
from personal_context_node.context_priors.dingtalk import match_priors_for_window
from personal_context_node.speaker_embeddings import (
    auto_attribute_enrolled,
    cluster_voiceprints,
    propagate_session_anchors,
    scoped_embedding_segment_ids,
)
from personal_context_node.storage.sqlite import connect, fetch_all, initialize

_SQL_CHUNK = 500  # keep IN-clause bind-var counts well under SQLite's per-statement limit


def absent_person_ids(*, config: AppConfig, session_id: str) -> set[str]:
    """Persons the identity review marked ``absent`` for this session (excluded from matching)."""
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(
            conn,
            "select person_id from session_participants where session_id = ? and status = 'absent'",
            (session_id,),
        )
        return {str(row["person_id"]) for row in rows}
    finally:
        conn.close()


def present_and_prior_person_ids(*, config: AppConfig, session_id: str) -> set[str]:
    """Persons confirmed ``present`` in this session OR matched from overlapping DingTalk priors.

    Priors only provide a bounded acoustic ranking/threshold boost and never fabricate an identity
    when acoustic similarity is below the open-set floor.
    """
    conn = connect(config.database_path)
    try:
        initialize(conn)
        present_rows = fetch_all(
            conn,
            """
            select sp.person_id
            from session_participants sp
            join persons p on p.person_id = sp.person_id
            where sp.session_id = ? and sp.status = 'present'
              and p.person_type in ('contact', 'self')
            """,
            (session_id,),
        )
        result = {str(r["person_id"]) for r in present_rows}

        if config.dingtalk_priors_enabled:
            ses = conn.execute(
                "select started_at, ended_at from sessions where session_id = ?",
                (session_id,),
            ).fetchone()
            if ses is not None and ses["started_at"] and ses["ended_at"]:
                priors = match_priors_for_window(
                    conn,
                    started_at=str(ses["started_at"]),
                    ended_at=str(ses["ended_at"]),
                )
                for prior in priors:
                    for cand in prior.get("matched_person_candidates") or []:
                        pid = cand.get("person_id") if isinstance(cand, dict) else None
                        if pid:
                            result.add(str(pid))
        return result
    finally:
        conn.close()


def prune_low_share_attributions(
    *,
    config: AppConfig,
    session_id: str,
    min_share: float,
) -> dict:
    """Drop voiceprint-sourced attributions of persons below ``min_share`` of the session.

    "少于 min_share 会话有效位点的人": share = that person's voiceprint-attributed segments /
    the session's embedded active segments. Guards:
      - a person with ANY manual label in the session is never pruned (the reviewer vouched);
      - ``non_speaker`` persons are never pruned (the noise class is legitimately sparse);
      - only ``source='voiceprint'`` rows are deleted — manual ground truth survives.

    Returns ``{"pruned": {person_id: count}, "total_segments": n}``.
    """
    scope_ids = scoped_embedding_segment_ids(config=config, session_id=session_id)
    total = len(scope_ids)
    if total == 0 or min_share <= 0.0:
        return {"pruned": {}, "total_segments": total}

    conn = connect(config.database_path)
    try:
        initialize(conn)
        voiceprint_counts: dict[str, int] = {}
        manual_people: set[str] = set()
        for start in range(0, len(scope_ids), _SQL_CHUNK):
            chunk = scope_ids[start : start + _SQL_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            rows = fetch_all(
                conn,
                f"select person_id, source from segment_person_overrides "
                f"where person_id is not null and segment_id in ({placeholders})",
                tuple(chunk),
            )
            for row in rows:
                person_id = str(row["person_id"])
                if row["source"] in ("manual", "reviewed"):
                    manual_people.add(person_id)
                elif row["source"] == "voiceprint":
                    voiceprint_counts[person_id] = voiceprint_counts.get(person_id, 0) + 1

        low_share = [
            person_id
            for person_id, count in voiceprint_counts.items()
            if count / float(total) < min_share and person_id not in manual_people
        ]
        if not low_share:
            return {"pruned": {}, "total_segments": total}

        # Noise-class persons are exempt: sparse by nature, and dropping their labels would
        # resurface filler segments as "unidentified" work in the review panel.
        placeholders = ", ".join("?" for _ in low_share)
        noise_rows = fetch_all(
            conn,
            f"select person_id from persons where person_id in ({placeholders}) and person_type = 'non_speaker'",
            tuple(low_share),
        )
        noise_ids = {str(row["person_id"]) for row in noise_rows}
        prune_ids = [person_id for person_id in low_share if person_id not in noise_ids]
        if not prune_ids:
            return {"pruned": {}, "total_segments": total}

        pruned: dict[str, int] = {}
        for person_id in prune_ids:
            deleted = 0
            for start in range(0, len(scope_ids), _SQL_CHUNK):
                chunk = scope_ids[start : start + _SQL_CHUNK]
                placeholders = ", ".join("?" for _ in chunk)
                cur = conn.execute(
                    f"delete from segment_person_overrides "
                    f"where source = 'voiceprint' and person_id = ? and segment_id in ({placeholders})",
                    (person_id, *chunk),
                )
                deleted += int(cur.rowcount)
            if deleted:
                pruned[person_id] = deleted
        conn.commit()
    finally:
        conn.close()

    if pruned:
        from personal_context_node.speaker_embeddings import clear_projection_results_cache

        clear_projection_results_cache()  # attributions recolor points; fitted coords stay valid
    return {"pruned": pruned, "total_segments": total}


def clear_person_session_attributions(*, config: AppConfig, session_id: str, person_id: str) -> int:
    """Delete one person's ``source='voiceprint'`` attributions inside a session.

    The identity-review cascade for "本场没出现": inferred attributions to an absent person are
    by definition wrong for this session. Manual labels are NOT touched here — a manual label
    contradicting an absent mark is a conflict the reviewer must see, not silent data loss.
    Returns the number of rows cleared.
    """
    scope_ids = scoped_embedding_segment_ids(config=config, session_id=session_id)
    if not scope_ids:
        return 0
    cleared = 0
    conn = connect(config.database_path)
    try:
        initialize(conn)
        for start in range(0, len(scope_ids), _SQL_CHUNK):
            chunk = scope_ids[start : start + _SQL_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            cur = conn.execute(
                f"delete from segment_person_overrides "
                f"where source = 'voiceprint' and person_id = ? and segment_id in ({placeholders})",
                (person_id, *chunk),
            )
            cleared += int(cur.rowcount)
        conn.commit()
    finally:
        conn.close()
    if cleared:
        from personal_context_node.speaker_embeddings import clear_projection_results_cache

        clear_projection_results_cache()  # attributions recolor points; fitted coords stay valid
    return cleared


def cascade_participant_update(*, config: AppConfig, session_id: str, person_id: str, status: str) -> dict:
    """Turn an identity-review verdict into attribution changes (the review DRIVES the data).

    - ``absent``: the person's voiceprint attributions in this session are cleared, then the
      full identify pass re-runs — with the person now excluded — so their former segments get
      re-matched to whoever else fits (or fall back to reviewable clusters).
    - ``present`` / ``uncertain``: no destructive action (present is an endorsement, not new
      evidence; summary release is handled by the caller who owns the task queue).
    """
    if status != "absent":
        return {"cascade": "none"}
    cleared = clear_person_session_attributions(config=config, session_id=session_id, person_id=person_id)
    identify = identify_session_speakers(config=config, session_id=session_id)
    return {"cascade": "absent", "cleared": cleared, "identify": identify}


def identify_session_speakers(*, config: AppConfig, session_id: str) -> dict:
    """Run the simplified 3-step automatic identify pass for one session (cluster → identify → propagate).

    Cold-start safe: with no enrolled exemplars yet, step 2 is skipped and step 1 still
    clusters the session's voices into reviewable ``vp_*`` candidates. Absent participants from
    the identity review are excluded from matching and propagation, while present participants
    and overlapping DingTalk calendar/minutes priors gently assist cluster ranking.
    """
    absent = absent_person_ids(config=config, session_id=session_id)
    priors = present_and_prior_person_ids(config=config, session_id=session_id) - absent

    # Step 1: Session-centered duration-core clustering FIRST so Cluster-First matching has clean clusters.
    clusters = cluster_voiceprints(
        config=config,
        scope_session_id=session_id,
        min_cluster_size=config.identify_min_cluster_size,
    )

    # Step 2: Cluster-First Clean Core Centroid + Cohort Z-Score + session/DingTalk priors.
    attributed: dict = {"assigned": 0, "unassigned": 0, "total": 0, "per_person": {}, "skipped": False}
    try:
        attributed = auto_attribute_enrolled(
            config=config,
            session_id=session_id,
            threshold=config.identify_threshold,
            exclude_person_ids=absent,
            candidate_person_ids=priors,
            cluster_first=True,
        )
    except ValueError:
        attributed["skipped"] = True

    # Blind 1% share pruning is disabled by default; only runs if explicitly enabled in config.
    if config.identify_enable_low_share_prune and config.identify_min_session_share > 0.0:
        pruned = prune_low_share_attributions(
            config=config,
            session_id=session_id,
            min_share=config.identify_min_session_share,
        )
    else:
        pruned = {"pruned": {}, "total_segments": int(attributed.get("total", 0))}

    # Step 3: Propagate in-session manual anchors via Cluster-Snap + sparse cosine^3 kNN graph.
    propagated = propagate_session_anchors(
        config=config,
        session_id=session_id,
        exclude_person_ids=absent,
    )

    return {
        "session_id": session_id,
        "excluded_absent": sorted(absent),
        "prior_person_ids": sorted(priors),
        "attributed": attributed,
        "pruned": pruned,
        "propagated": propagated,
        "corrections_applied": int(propagated.get("propagated", 0)),
        "clusters": clusters,
    }
