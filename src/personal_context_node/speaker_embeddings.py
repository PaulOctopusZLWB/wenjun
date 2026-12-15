# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
from collections.abc import Callable, Sequence
from datetime import datetime, timezone

import numpy as np

# UMAP runs on numba's workqueue threading layer, which is NOT threadsafe — two concurrent
# UMAP runs (the web server serves projection requests on multiple threads) abort the whole
# process ("Concurrent access has been detected"). Serialize every UMAP fit behind this lock.
_UMAP_LOCK = threading.Lock()

from personal_context_node.config import AppConfig
from personal_context_node.storage.sqlite import connect, fetch_all, initialize

PROJECTION_SCOPE_LIMIT = 16_000


def projection_scope_status(
    *, config: AppConfig, session_ids: list[str] | None = None, days: list[str] | None = None
) -> dict[str, int]:
    """Count the union of active selected segments, without sampling or duplicate sessions."""
    sessions = list(dict.fromkeys(session_ids or []))
    dates = list(dict.fromkeys(days or []))
    if not sessions and not dates:
        return {"total": 0, "embedded": 0, "pending": 0, "limit": PROJECTION_SCOPE_LIMIT}
    filters: list[str] = []
    values: list[str] = []
    if sessions:
        filters.append(f"ts.session_id in ({', '.join('?' for _ in sessions)})")
        values.extend(sessions)
    if dates:
        filters.append(f"s.date_key in ({', '.join('?' for _ in dates)})")
        values.extend(dates)
    conn = connect(config.database_path)
    try:
        initialize(conn)
        row = conn.execute(
            "select count(*) as total, "
            "sum(case when exists (select 1 from segment_embeddings e where e.segment_id=ts.segment_id) "
            "then 1 else 0 end) as embedded "
            "from transcript_segments ts left join sessions s on s.session_id=ts.session_id "
            f"where ts.is_active=1 and ({' or '.join(filters)})",
            values,
        ).fetchone()
        total = int(row["total"] or 0)
        embedded = int(row["embedded"] or 0)
        return {"total": total, "embedded": embedded, "pending": total - embedded, "limit": PROJECTION_SCOPE_LIMIT}
    finally:
        conn.close()


def put_embedding(*, config: AppConfig, segment_id: str, vector: Sequence[float], model: str = "cam++") -> None:
    """Store one voiceprint for a segment, upserting on segment_id."""
    array = np.asarray(vector, dtype=np.float32)
    if not np.all(np.isfinite(array)):
        raise ValueError("embedding vector must be finite (no NaN/inf)")
    now = _now()
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute(
            """
            insert into segment_embeddings (segment_id, model, dim, vector, created_at)
            values (?, ?, ?, ?, ?)
            on conflict(segment_id) do update set
              model = excluded.model, dim = excluded.dim,
              vector = excluded.vector, created_at = excluded.created_at
            """,
            (segment_id, model, len(array), array.tobytes(), now),
        )
        conn.commit()
    finally:
        conn.close()
    # Payloads must refresh; coords are content-addressed and self-invalidate, and keeping them
    # means a background ingest can't scramble the layout of a scope whose vectors didn't change.
    clear_projection_results_cache()


def put_embeddings_bulk(*, config: AppConfig, items: list[tuple[str, Sequence[float]]], model: str = "cam++") -> int:
    """Upsert many voiceprints in one transaction; returns the count written."""
    if not items:
        return 0
    now = _now()
    rows = []
    for segment_id, vector in items:
        array = np.asarray(vector, dtype=np.float32)
        if not np.all(np.isfinite(array)):
            raise ValueError(f"embedding vector for {segment_id} must be finite (no NaN/inf)")
        rows.append((segment_id, model, len(array), array.tobytes(), now))
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.executemany(
            """
            insert into segment_embeddings (segment_id, model, dim, vector, created_at)
            values (?, ?, ?, ?, ?)
            on conflict(segment_id) do update set
              model = excluded.model, dim = excluded.dim,
              vector = excluded.vector, created_at = excluded.created_at
            """,
            rows,
        )
        conn.commit()
    finally:
        conn.close()
    # Payloads must refresh; coords are content-addressed and self-invalidate, and keeping them
    # means a background ingest can't scramble the layout of a scope whose vectors didn't change.
    clear_projection_results_cache()
    return len(rows)


_SQL_CHUNK = 500  # keep IN/VALUES bind-var counts well under SQLite's per-statement limit


def get_embeddings(*, config: AppConfig, segment_ids: list[str]) -> dict[str, np.ndarray]:
    """Read back voiceprints as float32 ndarrays keyed by segment_id.

    The IN-clause is chunked so a large scope (a whole day/session — thousands of segments) never
    trips SQLite's per-statement bind-variable limit.
    """
    if not segment_ids:
        return {}
    result: dict[str, np.ndarray] = {}
    conn = connect(config.database_path)
    try:
        initialize(conn)
        result = _get_embeddings_from_conn(conn, segment_ids)
    finally:
        conn.close()
    return result


def _get_embeddings_from_conn(conn: object, segment_ids: list[str]) -> dict[str, np.ndarray]:
    result: dict[str, np.ndarray] = {}
    for start in range(0, len(segment_ids), _SQL_CHUNK):
        chunk = segment_ids[start : start + _SQL_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        rows = fetch_all(
            conn,
            f"select segment_id, dim, vector from segment_embeddings where segment_id in ({placeholders})",
            tuple(chunk),
        )
        for row in rows:
            array = np.frombuffer(row["vector"], dtype=np.float32)
            result[str(row["segment_id"])] = array.reshape(int(row["dim"])).copy()
    return result


def pending_embedding_segment_ids(
    *,
    config: AppConfig,
    session_id: str | None = None,
    day: str | None = None,
    audio_file_id: str | None = None,
) -> list[str]:
    """Active transcript segments lacking an embedding row, optionally scoped.

    Ordered by (absolute_start_at, segment_id) for deterministic batching.
    """
    where = [
        "ts.is_active = 1",
        "not exists (select 1 from segment_embeddings se where se.segment_id = ts.segment_id)",
    ]
    params: list[object] = []
    join = ""
    if session_id is not None:
        where.append("ts.session_id = ?")
        params.append(session_id)
    if day is not None:
        join = "join sessions s on s.session_id = ts.session_id"
        where.append("s.date_key = ?")
        params.append(day)
    if audio_file_id is not None:
        where.append("ts.audio_file_id = ?")
        params.append(audio_file_id)
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(
            conn,
            f"""
            select ts.segment_id
            from transcript_segments ts
            {join}
            where {" and ".join(where)}
            order by ts.absolute_start_at, ts.segment_id
            """,
            tuple(params),
        )
    finally:
        conn.close()
    return [str(row["segment_id"]) for row in rows]


def scoped_embedding_segment_ids(*, config: AppConfig, session_id: str | None = None, day: str | None = None) -> list[str]:
    """Active transcript segments that DO have an embedding row, optionally scoped.

    Ordered by (absolute_start_at, segment_id) for deterministic processing.
    """
    where = [
        "ts.is_active = 1",
        "exists (select 1 from segment_embeddings se where se.segment_id = ts.segment_id)",
    ]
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
            select ts.segment_id
            from transcript_segments ts
            {join}
            where {" and ".join(where)}
            order by ts.absolute_start_at, ts.segment_id
            """,
            tuple(params),
        )
    finally:
        conn.close()
    return [str(row["segment_id"]) for row in rows]


def _session_center_unit(X: np.ndarray, *, alpha: float = 0.5) -> np.ndarray:
    """Apply partial session centering: v' = norm(v - alpha * mean(v)).

    Removes shared room/microphone channel coloration without collapsing a 1-speaker
    session (since alpha < 1 preserves the primary vocal direction).
    """
    if len(X) == 0:
        return X
    arr = np.asarray(X, dtype=np.float64)
    if alpha <= 0.0 or len(arr) < 2:
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        return np.divide(arr, np.where(norms > 1e-12, norms, 1.0))
    mu = arr.mean(axis=0, keepdims=True)
    centered = arr - float(alpha) * mu
    norms = np.linalg.norm(centered, axis=1, keepdims=True)
    safe = np.where(norms > 1e-12, norms, 1.0)
    out = centered / safe
    # If any vector collapsed near zero (identical to alpha*mu), keep original unit vector.
    collapsed = (norms[:, 0] <= 1e-12)
    if np.any(collapsed):
        orig_norms = np.linalg.norm(arr[collapsed], axis=1, keepdims=True)
        out[collapsed] = arr[collapsed] / np.where(orig_norms > 1e-12, orig_norms, 1.0)
    return out


def _clean_core_centroid(
    vectors: list[np.ndarray],
    durations_ms: list[int] | None = None,
    *,
    core_min_ms: int = 800,
    trim_cos_floor: float = 0.35,
    trim_bottom_frac: float = 0.10,
) -> tuple[np.ndarray, int]:
    """Build a robust unit centroid by preferring >=core_min_ms segments and trimming outliers.

    Gracefully falls back to all provided vectors for tiny/short test fixtures (<6 samples)
    so unit tests and newly created low-sample persons remain predictable.
    """
    if not vectors:
        raise ValueError("cannot compute centroid from empty vectors")
    unit_vecs = [_normalize(v) for v in vectors]
    pool = unit_vecs
    if durations_ms is not None and len(durations_ms) == len(unit_vecs) and core_min_ms > 0:
        long_pool = [v for v, d in zip(unit_vecs, durations_ms) if int(d) >= core_min_ms]
        if len(long_pool) >= 3:
            pool = long_pool

    if len(pool) < 6:
        return _normalize(np.mean(pool, axis=0)), len(pool)

    mat = np.vstack(pool)
    c0 = _normalize(mat.mean(axis=0))
    sims = mat @ c0
    cutoff = float(np.quantile(sims, trim_bottom_frac))
    keep = (sims >= trim_cos_floor) & (sims >= cutoff)
    if int(keep.sum()) < max(3, len(pool) // 2):
        # Preserve at least the top half so multi-modal voices are never over-trimmed.
        order = np.argsort(-sims)
        k_keep = max(3, int(round(len(pool) * (1.0 - trim_bottom_frac))))
        keep = np.zeros(len(pool), dtype=bool)
        keep[order[:k_keep]] = True
    kept = mat[keep]
    return _normalize(kept.mean(axis=0)), int(len(kept))


def _cohort_z_scores(sims: np.ndarray, *, min_std: float = 0.03) -> np.ndarray | None:
    """Compute leave-one-out cohort Z-scores across >=5 enrolled speakers."""
    n = len(sims)
    if n < 5:
        return None
    arr = np.asarray(sims, dtype=np.float64)
    z = np.zeros(n, dtype=np.float64)
    total_sum = float(arr.sum())
    total_sq = float((arr * arr).sum())
    denom = float(n - 1)
    for i in range(n):
        mean_other = (total_sum - float(arr[i])) / denom
        var_other = max(0.0, (total_sq - float(arr[i] * arr[i])) / denom - mean_other * mean_other)
        std_other = max(min_std, float(np.sqrt(var_other)))
        z[i] = (float(arr[i]) - mean_other) / std_other
    return z


def _graph_label_spread(
    X_centered: np.ndarray,
    seed_indices: dict[int, int],
    n_classes: int,
    *,
    k: int = 12,
    alpha: float = 0.80,
    n_iter: int = 20,
) -> tuple[np.ndarray, np.ndarray]:
    """Sparse symmetric cosine^3 kNN absorbing label spreading over centered embeddings."""
    from scipy import sparse

    n = len(X_centered)
    if n == 0 or n_classes <= 0 or not seed_indices:
        return np.full(n, -1, dtype=np.int64), np.zeros(n, dtype=np.float64)

    k_eff = min(k, max(1, n - 1))
    X32 = np.asarray(X_centered, dtype=np.float32)

    rows_list: list[np.ndarray] = []
    cols_list: list[np.ndarray] = []
    vals_list: list[np.ndarray] = []
    block = 512
    for offset in range(0, n, block):
        end = min(n, offset + block)
        sim_blk = X32[offset:end] @ X32.T  # [B, N]
        for r in range(end - offset):
            sim_blk[r, offset + r] = -1.0  # exclude self-loop
        if k_eff < n:
            top_idx = np.argpartition(-sim_blk, k_eff - 1, axis=1)[:, :k_eff]
        else:
            top_idx = np.tile(np.arange(n), (end - offset, 1))
        row_ids = np.repeat(np.arange(offset, end, dtype=np.int32), k_eff)
        col_ids = top_idx.reshape(-1).astype(np.int32)
        top_sims = sim_blk[np.arange(end - offset)[:, None], top_idx].reshape(-1)
        pos = top_sims > 0.0
        if np.any(pos):
            w = np.power(top_sims[pos].astype(np.float64), 3.0)
            rows_list.append(row_ids[pos])
            cols_list.append(col_ids[pos])
            vals_list.append(w)

    if not rows_list:
        pred = np.full(n, -1, dtype=np.int64)
        conf = np.zeros(n, dtype=np.float64)
        for idx, cls in seed_indices.items():
            pred[idx] = cls
            conf[idx] = 1.0
        return pred, conf

    rows_all = np.concatenate(rows_list)
    cols_all = np.concatenate(cols_list)
    vals_all = np.concatenate(vals_list)
    W = sparse.csr_matrix((vals_all, (rows_all, cols_all)), shape=(n, n), dtype=np.float64)
    W = 0.5 * (W + W.T)
    deg = np.asarray(W.sum(axis=1)).reshape(-1)
    inv_deg = np.where(deg > 1e-12, 1.0 / deg, 0.0)
    S = sparse.diags(inv_deg) @ W

    Y0 = np.zeros((n, n_classes), dtype=np.float64)
    seed_mask = np.zeros(n, dtype=bool)
    for idx, cls in seed_indices.items():
        if 0 <= idx < n and 0 <= cls < n_classes:
            Y0[idx, cls] = 1.0
            seed_mask[idx] = True

    F = Y0.copy()
    for _ in range(n_iter):
        F = alpha * (S @ F) + (1.0 - alpha) * Y0
        F[seed_mask] = Y0[seed_mask]

    row_sums = F.sum(axis=1)
    best_cls = np.argmax(F, axis=1)
    best_val = F[np.arange(n), best_cls]
    conf = np.where(row_sums > 1e-6, best_val / np.where(row_sums > 1e-6, row_sums, 1.0), 0.0)
    pred = np.where(row_sums > 1e-6, best_cls, -1)
    return pred, conf


def _segment_durations_ms(*, config: AppConfig, segment_ids: list[str]) -> dict[str, int]:
    """Fetch max(0, end_ms - start_ms) for a list of segment_ids."""
    if not segment_ids:
        return {}
    result: dict[str, int] = {}
    conn = connect(config.database_path)
    try:
        initialize(conn)
        for start in range(0, len(segment_ids), _SQL_CHUNK):
            chunk = segment_ids[start : start + _SQL_CHUNK]
            marks = ", ".join("?" for _ in chunk)
            rows = fetch_all(
                conn,
                f"select segment_id, start_ms, end_ms from transcript_segments where segment_id in ({marks})",
                tuple(chunk),
            )
            for row in rows:
                result[str(row["segment_id"])] = max(0, int(row["end_ms"] or 0) - int(row["start_ms"] or 0))
    finally:
        conn.close()
    return result


def recluster_by_anchors(
    *,
    config: AppConfig,
    anchors: dict[str, str],
    threshold: float,
    scope_session_id: str | None = None,
    scope_day: str | None = None,
    model: str = "cam++",
) -> dict:
    """Attribute every in-scope segment to a person using anchor-guided clustering.

    For real scopes (>= 12 valid embedded segments, >= 2 anchor persons, threshold < 0.95):
      1. Partial session centering (alpha=0.5) on 192D embeddings.
      2. Cluster-Snap: pure vp_* clusters whose anchors all agree on one person snap cleanly.
      3. Sparse Cosine^3 kNN Graph Label Spreading propagates across drifted manifolds.

    For tiny test fixtures (< 12 segments, single anchor person, or strict threshold >= 0.95),
    falls back cleanly to nearest-centroid cosine matching against ``threshold``.
    Anchors are always assigned to their labelled person regardless of threshold.

    Writes ONLY segment_person_overrides in a single transaction; never touches
    transcript_segments.speaker or speaker_cluster_id.
    """
    if not anchors:
        raise ValueError("anchors must be non-empty")
    if not (0.0 <= threshold <= 1.0):
        raise ValueError("threshold must be in [0, 1]")

    anchor_segment_ids = list(anchors.keys())
    anchor_embeddings = get_embeddings(config=config, segment_ids=anchor_segment_ids)
    if not anchor_embeddings:
        raise ValueError("no embeddings found for any anchor segment")
    anchor_dims = {int(v.shape[0]) for v in anchor_embeddings.values()}
    if len(anchor_dims) > 1:
        raise ValueError(f"inconsistent anchor embedding dim: {sorted(anchor_dims)}")

    per_person_vectors: dict[str, list[np.ndarray]] = {}
    for segment_id, person_id in anchors.items():
        vector = anchor_embeddings.get(segment_id)
        if vector is None or not np.all(np.isfinite(vector)):
            continue
        per_person_vectors.setdefault(person_id, []).append(_normalize(vector))
    if not per_person_vectors:
        raise ValueError("no embeddings found for any anchor segment")

    person_ids: list[str] = list(per_person_vectors.keys())
    pid_to_cls = {pid: idx for idx, pid in enumerate(person_ids)}
    centroids = np.vstack([_normalize(np.mean(per_person_vectors[pid], axis=0)) for pid in person_ids])
    centroid_dim = int(centroids.shape[1])

    scope_ids = scoped_embedding_segment_ids(config=config, session_id=scope_session_id, day=scope_day)
    scope_embeddings = get_embeddings(config=config, segment_ids=scope_ids)
    all_embeddings = {**scope_embeddings, **anchor_embeddings}

    candidate_ids = list(dict.fromkeys(scope_ids + anchor_segment_ids))
    auto_short_ids = _auto_short_override_segment_ids(config=config, segment_ids=candidate_ids) - set(anchors.keys())

    now = _now()
    person_labels = _person_labels(config=config, person_ids=person_ids)

    # Filter to valid finite dim-matched candidates for graph propagation (skipping pre-marked
    # auto_short noise segments unless explicitly included as an anchor).
    valid_ids: list[str] = []
    valid_vecs: list[np.ndarray] = []
    for segment_id in candidate_ids:
        if segment_id in auto_short_ids:
            continue
        vector = all_embeddings.get(segment_id)
        if vector is None or int(vector.shape[0]) != centroid_dim or not np.all(np.isfinite(vector)):
            continue
        valid_ids.append(segment_id)
        valid_vecs.append(_normalize(vector))

    writes_map: dict[str, str] = {sid: pid for sid, pid in anchors.items()}

    use_graph = len(valid_ids) >= 12 and len(person_ids) >= 2 and threshold < 0.95
    if use_graph:
        X_unit = np.vstack(valid_vecs)
        X_centered = _session_center_unit(X_unit, alpha=config.identify_session_centering_alpha)
        id_to_idx = {sid: i for i, sid in enumerate(valid_ids)}

        # Phase A: Cluster-Snap pure vp_* clusters whose anchors all agree on one person.
        cluster_by_seg: dict[str, str] = {}
        conn_r = connect(config.database_path)
        try:
            initialize(conn_r)
            for start in range(0, len(valid_ids), _SQL_CHUNK):
                chunk = valid_ids[start : start + _SQL_CHUNK]
                marks = ", ".join("?" for _ in chunk)
                for row in fetch_all(
                    conn_r,
                    f"select segment_id, speaker_cluster_id from transcript_segments where segment_id in ({marks})",
                    tuple(chunk),
                ):
                    cid = str(row["speaker_cluster_id"] or "")
                    if cid.startswith("vp_") and not cid.endswith("_unassigned"):
                        cluster_by_seg[str(row["segment_id"])] = cid
        finally:
            conn_r.close()

        cluster_members: dict[str, list[int]] = {}
        cluster_anchor_people: dict[str, set[str]] = {}
        for sid, idx in id_to_idx.items():
            cid = cluster_by_seg.get(sid)
            if cid is None:
                continue
            cluster_members.setdefault(cid, []).append(idx)
            if sid in anchors:
                cluster_anchor_people.setdefault(cid, set()).add(anchors[sid])

        seed_indices: dict[int, int] = {}
        for sid, pid in anchors.items():
            idx = id_to_idx.get(sid)
            if idx is not None and pid in pid_to_cls:
                seed_indices[idx] = pid_to_cls[pid]

        snap_floor = max(0.35, threshold - 0.15)
        for cid, apids in cluster_anchor_people.items():
            if len(apids) != 1:
                continue
            owner_pid = next(iter(apids))
            owner_cls = pid_to_cls[owner_pid]
            anchor_idxs = [i for i in cluster_members[cid] if valid_ids[i] in anchors]
            if not anchor_idxs:
                continue
            anchor_mean = _normalize(X_centered[anchor_idxs].mean(axis=0))
            for idx in cluster_members[cid]:
                sid = valid_ids[idx]
                if sid in writes_map:
                    continue
                if float(X_centered[idx] @ anchor_mean) >= snap_floor:
                    writes_map[sid] = owner_pid
                    seed_indices[idx] = owner_cls

        # Phase B: Sparse Cosine^3 kNN Graph Label Spreading for remaining points.
        pred_cls, conf = _graph_label_spread(X_centered, seed_indices, len(person_ids), k=12, alpha=0.80, n_iter=20)
        conf_floor = max(0.55, threshold)
        raw_floor = max(0.28, threshold - 0.18)
        for idx, sid in enumerate(valid_ids):
            if sid in writes_map:
                continue
            cls = int(pred_cls[idx])
            if cls < 0 or float(conf[idx]) < conf_floor:
                continue
            pid = person_ids[cls]
            raw_sim = float(centroids[cls] @ X_unit[idx])
            if not np.isfinite(raw_sim) or raw_sim < raw_floor:
                continue
            writes_map[sid] = pid
    else:
        for segment_id in candidate_ids:
            if segment_id in writes_map or segment_id in auto_short_ids:
                continue
            vector = scope_embeddings.get(segment_id)
            if vector is None or int(vector.shape[0]) != centroid_dim:
                continue
            sims = centroids @ _normalize(vector)
            best = int(np.argmax(sims))
            best_sim = float(sims[best])
            if not np.isfinite(best_sim) or best_sim < threshold:
                continue
            writes_map[segment_id] = person_ids[best]

    writes: list[tuple[str, str]] = []
    per_person: dict[str, int] = {pid: 0 for pid in person_ids}
    for segment_id in candidate_ids:
        assigned_person = writes_map.get(segment_id)
        if assigned_person is None:
            continue
        writes.append((segment_id, assigned_person))
        per_person[assigned_person] = per_person.get(assigned_person, 0) + 1

    assigned = len(writes)
    total = len(candidate_ids)
    unassigned = total - assigned

    conn = connect(config.database_path)
    try:
        initialize(conn)
        from personal_context_node.speaker_review import upsert_segment_person_override

        for segment_id, person_id in writes:
            upsert_segment_person_override(
                conn,
                segment_id=segment_id,
                person_id=person_id,
                person_label=person_labels.get(person_id, person_id),
                now=now,
            )
        conn.commit()
    finally:
        conn.close()

    clear_projection_results_cache()  # attributions recolor points; fitted coords stay valid
    return {
        "assigned": assigned,
        "unassigned": unassigned,
        "total": total,
        "per_person": per_person,
        "threshold": threshold,
    }


def propagate_session_anchors(
    *,
    config: AppConfig,
    session_id: str,
    exclude_person_ids: set[str] | None = None,
) -> dict:
    """Propagate in-session manual labels to remaining unassigned segments via Cluster-Snap + kNN graph.

    Strict guardrails:
      - Never overwrites ``manual`` / ``reviewed`` / existing ``voiceprint`` attributions.
      - Never propagates ``absent`` (``exclude_person_ids``), ``unknown_voice``, or ``non_speaker`` labels.
      - Respects per-segment negative feedback (``segment_identity_negative_feedback``).
      - Requires direct raw cosine >= 0.45 to the anchor person's session centroid so genuine
        unknown speakers are never swallowed by graph spreading.
    """
    excluded = exclude_person_ids or set()
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(
            conn,
            """
            select ts.segment_id, ts.speaker_cluster_id, ts.start_ms, ts.end_ms,
                   o.person_id, o.source, p.person_type
            from transcript_segments ts
            left join segment_person_overrides o on o.segment_id = ts.segment_id
            left join persons p on p.person_id = o.person_id
            where ts.session_id = ? and ts.is_active = 1
              and exists (select 1 from segment_embeddings se where se.segment_id = ts.segment_id)
            order by ts.segment_id
            """,
            (session_id,),
        )
    finally:
        conn.close()

    if not rows:
        return {"propagated": 0, "per_person": {}}

    all_ids = [str(r["segment_id"]) for r in rows]
    embs = get_embeddings(config=config, segment_ids=all_ids)
    valid_rows = [r for r in rows if str(r["segment_id"]) in embs and np.all(np.isfinite(embs[str(r["segment_id"])]))]
    if not valid_rows:
        return {"propagated": 0, "per_person": {}}

    dims = {int(embs[str(r["segment_id"])].shape[0]) for r in valid_rows}
    dim = max(dims, key=lambda d: sum(1 for r in valid_rows if int(embs[str(r["segment_id"])].shape[0]) == d))
    valid_rows = [r for r in valid_rows if int(embs[str(r["segment_id"])].shape[0]) == dim]

    # Eligible seed anchors: manual/reviewed human labels + already-assigned voiceprint human labels
    # (for multi-class graph balance), strictly excluding absent/non_speaker/unknown_voice.
    manual_anchors: dict[int, str] = {}
    all_seeds: dict[int, str] = {}
    unassigned_idxs: list[int] = []
    for idx, r in enumerate(valid_rows):
        pid = r["person_id"]
        src = str(r["source"] or "")
        ptype = str(r["person_type"] or "")
        if pid is None:
            unassigned_idxs.append(idx)
            continue
        pid_s = str(pid)
        if pid_s in excluded or ptype not in ("contact", "self"):
            continue
        if src in ("manual", "reviewed"):
            manual_anchors[idx] = pid_s
            all_seeds[idx] = pid_s
        elif src == "voiceprint":
            all_seeds[idx] = pid_s

    if not manual_anchors or not unassigned_idxs:
        return {"propagated": 0, "per_person": {}}

    X_unit = np.vstack([_normalize(embs[str(r["segment_id"])]) for r in valid_rows])
    X_centered = _session_center_unit(X_unit, alpha=config.identify_session_centering_alpha)

    # Compute per-person session unit centroids from all_seeds.
    person_ids = list(dict.fromkeys(all_seeds.values()))
    pid_to_cls = {pid: i for i, pid in enumerate(person_ids)}
    session_centroids: dict[str, np.ndarray] = {}
    for pid in person_ids:
        idxs = [i for i, p in all_seeds.items() if p == pid]
        durs = [max(0, int(valid_rows[i]["end_ms"] or 0) - int(valid_rows[i]["start_ms"] or 0)) for i in idxs]
        c, _ = _clean_core_centroid([X_unit[i] for i in idxs], durs, core_min_ms=config.identify_cluster_core_min_ms)
        session_centroids[pid] = c

    negative = _negative_person_ids_by_segment(
        config=config,
        segment_ids=[str(valid_rows[i]["segment_id"]) for i in unassigned_idxs],
    )
    writes: dict[int, str] = {}

    # Step A: Pure vp_* Cluster-Snap for clusters holding a single manual person and no conflicting seeds.
    cluster_members: dict[str, list[int]] = {}
    cluster_seed_people: dict[str, set[str]] = {}
    cluster_has_manual: dict[str, bool] = {}
    for idx, r in enumerate(valid_rows):
        cid = str(r["speaker_cluster_id"] or "")
        if not (cid.startswith("vp_") and not cid.endswith("_unassigned")):
            continue
        cluster_members.setdefault(cid, []).append(idx)
        if idx in all_seeds:
            cluster_seed_people.setdefault(cid, set()).add(all_seeds[idx])
        if idx in manual_anchors:
            cluster_has_manual[cid] = True

    for cid, seed_pids in cluster_seed_people.items():
        if len(seed_pids) != 1 or not cluster_has_manual.get(cid):
            continue
        owner_pid = next(iter(seed_pids))
        c_owner = session_centroids[owner_pid]
        for idx in cluster_members[cid]:
            if valid_rows[idx]["person_id"] is not None:
                continue
            sid = str(valid_rows[idx]["segment_id"])
            if owner_pid in negative.get(sid, set()):
                continue
            if float(X_unit[idx] @ c_owner) >= 0.42:
                writes[idx] = owner_pid
                all_seeds[idx] = owner_pid

    # Step B: Multi-speaker Sparse Cosine^3 kNN Graph Label Spreading for remaining unassigned points.
    if len(person_ids) >= 2 and len(valid_rows) >= 12:
        seed_cls = {idx: pid_to_cls[pid] for idx, pid in all_seeds.items()}
        pred_cls, conf = _graph_label_spread(X_centered, seed_cls, len(person_ids), k=12, alpha=0.80, n_iter=20)
        for idx in unassigned_idxs:
            if idx in writes:
                continue
            cls = int(pred_cls[idx])
            if cls < 0 or float(conf[idx]) < 0.70:
                continue
            pid = person_ids[cls]
            sid = str(valid_rows[idx]["segment_id"])
            if pid in negative.get(sid, set()):
                continue
            raw_sim = float(X_unit[idx] @ session_centroids[pid])
            if raw_sim < 0.45:
                continue
            writes[idx] = pid

    if not writes:
        return {"propagated": 0, "per_person": {}}

    person_labels = _person_labels(config=config, person_ids=list(set(writes.values())))
    now = _now()
    per_person: dict[str, int] = {}
    rows_to_write: list[tuple[str, str, str, str]] = []
    for idx, pid in writes.items():
        sid = str(valid_rows[idx]["segment_id"])
        rows_to_write.append((sid, pid, person_labels.get(pid, pid), now))
        per_person[pid] = per_person.get(pid, 0) + 1

    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        conn.executemany(
            """
            insert into segment_person_overrides (segment_id, person_id, person_label, source, updated_at)
            values (?, ?, ?, 'voiceprint', ?)
            on conflict(segment_id) do nothing
            """,
            rows_to_write,
        )
        conn.commit()
    finally:
        conn.close()

    clear_projection_results_cache()
    return {"propagated": len(rows_to_write), "per_person": per_person}


def label_segments_as_person(*, config: AppConfig, person_id: str, segment_ids: list[str]) -> int:
    """Bulk-attribute a list of segments to one person (the map's lasso-to-label primitive).

    Resolves the person's label from ``persons.display_name`` (raising ``ValueError`` if the
    person is unknown) and upserts a ``segment_person_overrides`` row for every segment in ONE
    transaction. These are GROUND TRUTH, so each row is written with ``source='manual'``.
    Active selected segments also confirm attendance in their own sessions and clear older
    contradictory negative verdicts. After commit, the voiceprint is re-enrolled from the
    new labels. Empty input writes nothing and returns 0. Returns the count written.
    """
    if not segment_ids:
        return 0
    segment_ids = list(dict.fromkeys(segment_ids))
    from personal_context_node.speaker_review import upsert_segment_person_override

    now = _now()
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        rows = fetch_all(conn, "select display_name, person_type from persons where person_id = ?", (person_id,))
        if not rows:
            raise ValueError(f"unknown person_id: {person_id}")
        person_label = str(rows[0]["display_name"])
        person_type = str(rows[0]["person_type"] or "contact")
        for start in range(0, len(segment_ids), 500):
            batch = segment_ids[start:start + 500]
            marks = ",".join("?" for _ in batch)
            count = conn.execute(
                f"select count(*) from transcript_segments where is_active=1 and segment_id in ({marks})",
                batch,
            ).fetchone()[0]
            if count != len(batch):
                raise ValueError("片段已更新或不存在，请重新投射后标注")
        conn.executemany(
            """
            insert into segment_person_overrides (segment_id, person_id, person_label, source, updated_at)
            values (?, ?, ?, 'manual', ?)
            on conflict(segment_id) do update set
              person_id = excluded.person_id,
              person_label = excluded.person_label,
              source = excluded.source,
              updated_at = excluded.updated_at
            """,
            [(segment_id, person_id, person_label, now) for segment_id in segment_ids],
        )
        from personal_context_node.identity_review import confirm_labeled_segment_presence

        confirm_labeled_segment_presence(conn, person_id=person_id, segment_ids=segment_ids, now=now)
        conn.commit()
    finally:
        conn.close()
    clear_projection_results_cache()  # attributions recolor points; fitted coords stay valid
    # Never enroll the unknown_voice placeholder into person_voiceprints — it holds unrelated voices.
    if person_type != "unknown_voice":
        try:
            enroll_person(config=config, person_id=person_id)
        except ValueError:
            # No embeddings yet for any labelled segment -> nothing to enroll; the labels still stand.
            pass
    return len(segment_ids)


def clear_segment_person_attributions(*, config: AppConfig, segment_ids: list[str]) -> dict[str, int]:
    """Clear explicit person attributions for selected segments.

    This is the map legend's "回到未识别" primitive: it deletes only per-segment overrides, leaving
    person rows, speaker mappings, transcript text, and voiceprint embeddings untouched.
    """
    if not segment_ids:
        return {"cleared": 0}

    cleared = 0
    unique_ids = list(dict.fromkeys(segment_ids))
    conn = connect(config.database_path)
    try:
        initialize(conn)
        for start in range(0, len(unique_ids), _SQL_CHUNK):
            chunk = unique_ids[start : start + _SQL_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            cur = conn.execute(
                f"delete from segment_person_overrides where segment_id in ({placeholders})",
                tuple(chunk),
            )
            cleared += int(cur.rowcount)
        conn.commit()
    finally:
        conn.close()

    if cleared:
        clear_projection_results_cache()  # attributions recolor points; fitted coords stay valid
    return {"cleared": cleared}


def preview_neighbor_corrections(
    *,
    config: AppConfig,
    session_ids: list[str] | None = None,
    days: list[str] | None = None,
    k: int = 15,
    min_neighbours: int = 8,
    majority_ratio: float = 0.75,
    similarity_floor: float = 0.35,
    max_points: int = 0,
    exclude_person_ids: set[str] | None = None,
    projection_id: str | None = None,
    viewport_aspect: float = 1.0,
) -> dict:
    """Preview local-neighbour person attribution corrections for the current map scope.

    This is a conservative smoothing pass for "one wrong colour inside a strong cluster". When
    ``projection_id`` is provided, the primary vote uses the exact displayed 2D layout and a second,
    independent raw-CAM++ vote vetoes projection artefacts. Without it, the legacy embedding-only
    behaviour remains available for non-map callers. Human labels vote and are evaluated for
    conflicts, but are returned separately and are never automatic writes.

    ``exclude_person_ids`` blocks corrections TOWARD those persons (the identity-review cascade:
    someone marked absent still has manual labels in scope that would otherwise pull their
    neighbours back to them).
    """
    params = _neighbor_params(k=k, min_neighbours=min_neighbours, majority_ratio=majority_ratio, similarity_floor=similarity_floor, max_points=max_points)
    if not np.isfinite(viewport_aspect) or not (0.1 <= viewport_aspect <= 10.0):
        raise ValueError("viewport_aspect must be finite and in [0.1, 10]")
    projection_coords: np.ndarray | None = None
    if projection_id is not None:
        snapshot = _projection_snapshot(config=config, projection_id=projection_id)
        scope_ids = list(snapshot["segment_ids"])
        projection_coords = np.asarray(snapshot["coords"], dtype=np.float64)
        total_before_cap = int(snapshot["total_in_scope"])
        params["max_points"] = int(snapshot["max_points"])
        if total_before_cap > PROJECTION_SCOPE_LIMIT:
            raise ValueError(f"投射范围超过上限 {PROJECTION_SCOPE_LIMIT} 段，请缩小范围")
        current_scope_ids, current_total = _correction_scope_segment_ids(
            config=config,
            session_ids=list(snapshot["session_ids"]),
            days=list(snapshot["days"]),
            max_points=int(snapshot["max_points"]),
        )
        if current_scope_ids != scope_ids or current_total != total_before_cap:
            raise ValueError("projection scope changed; re-project before previewing corrections")
    else:
        scope_ids, total_before_cap = _correction_scope_segment_ids(
            config=config,
            session_ids=session_ids,
            days=days,
            max_points=params["max_points"],
        )
    if not scope_ids:
        return _empty_neighbor_preview(total=0, total_before_cap=0, params=params)

    embeddings = get_embeddings(config=config, segment_ids=scope_ids)
    usable_ids, matrix = _normalized_scope_matrix(scope_ids=scope_ids, embeddings=embeddings)
    if not usable_ids:
        raise ValueError("no usable embeddings in correction scope")

    if projection_coords is not None:
        if snapshot.get("embedding_token") != _embedding_token(segment_ids=usable_ids, embeddings=embeddings):
            raise ValueError("projection voiceprints changed; re-project before previewing corrections")
        coord_by_id = {sid: projection_coords[index] for index, sid in enumerate(scope_ids)}
        projection_coords = np.vstack([coord_by_id[sid] for sid in usable_ids])

    attributions = _segment_override_attributions(config=config, segment_ids=usable_ids)
    negative = _correction_blocked_people(config=config, segment_ids=usable_ids)
    embedding_token = _embedding_token(segment_ids=usable_ids, embeddings=embeddings)
    state_token = _correction_state_token(
        segment_ids=usable_ids,
        attributions=attributions,
        negative=negative,
        embedding_token=embedding_token,
    )
    if projection_id is not None:
        snapshot_attributions = snapshot.get("attributions")
        snapshot_state_token = snapshot.get("attribution_token")
        current_attribution_token = _correction_state_token(segment_ids=usable_ids, attributions=attributions, negative={})
        if snapshot_attributions is None or snapshot_state_token != current_attribution_token:
            raise ValueError("projection labels changed; re-project before previewing corrections")
        # Vote on the labels that produced the visible colors, after proving they still match DB state.
        attributions = {sid: dict(snapshot_attributions[sid]) for sid in usable_ids}
    skipped_manual = sum(1 for sid in usable_ids if attributions.get(sid, {}).get("source") in {"manual", "reviewed"})
    corrections: list[dict[str, object]] = []
    protected_conflicts: list[dict[str, object]] = []
    labels_by_person: dict[str, str] = {}
    for attr in attributions.values():
        if attr.get("person_id") and attr.get("person_label"):
            labels_by_person.setdefault(str(attr["person_id"]), str(attr["person_label"]))

    k_eff = min(params["k"], max(0, len(usable_ids) - 1))
    if k_eff == 0:
        return _empty_neighbor_preview(total=len(usable_ids), total_before_cap=total_before_cap, params=params, skipped_manual=skipped_manual)

    projection_local_radii: np.ndarray | None = None
    projection_neighbors: list[list[tuple[int, float]]] | None = None
    if projection_coords is not None:
        # A smaller density neighbourhood detects islands/outliers even when vote-k is as large as
        # the whole labelled island (where every island point's kth neighbour could be the outlier).
        density_k = min(max(2, params["min_neighbours"] // 2), len(usable_ids) - 1)
        from scipy.spatial import cKDTree

        scaled = projection_coords.copy()
        scaled[:, 0] *= viewport_aspect
        distances, indices = cKDTree(scaled).query(scaled, k=max(k_eff, density_k) + 1)
        projection_neighbors = []
        projection_local_radii = np.empty(len(usable_ids), dtype=np.float64)
        for index, (row_indices, row_distances) in enumerate(zip(indices, distances)):
            neighbors = [(int(idx), float(dist)) for idx, dist in zip(row_indices, row_distances) if int(idx) != index]
            projection_local_radii[index] = neighbors[density_k - 1][1]
            projection_neighbors.append(neighbors[:k_eff])

    for row_idx, (top_idx, top_sims) in enumerate(_iter_raw_neighbors(matrix, k_eff)):
        segment_id = usable_ids[row_idx]
        current = attributions.get(segment_id, {})
        if current.get("source") == "auto_short":
            continue
        protected = current.get("source") in {"manual", "reviewed"}
        current_person = current.get("person_id")
        raw_confidence: float | None = None
        raw_neighbor_count: int | None = None
        raw_support_count: int | None = None
        if projection_coords is None:
            neighbours: list[tuple[str | None, float]] = []
            for idx, sim in zip(top_idx, top_sims):
                sim = float(sim)
                if not np.isfinite(sim) or sim < params["similarity_floor"]:
                    continue
                neighbour_attr = attributions.get(usable_ids[int(idx)], {})
                neighbours.append((neighbour_attr.get("person_id"), sim))
            if len(neighbours) < params["min_neighbours"]:
                continue
            vote_people = [person_id for person_id, _sim in neighbours if person_id is not None]
            if current_person is not None and len(vote_people) < len(neighbours):
                vote_people.extend([None] * (len(neighbours) - len(vote_people)))
        else:
            # Follow what is actually on screen. The kNN set is chosen from ALL displayed points;
            # otherwise a far isolated point could search past its real (unknown) neighbourhood
            # until it found k arbitrarily distant labelled anchors.
            assert projection_local_radii is not None
            assert projection_neighbors is not None
            candidate_radius = float(projection_local_radii[row_idx])
            local_limit = max(1e-6, candidate_radius * 3.0)
            projected_indices = [idx for idx, distance in projection_neighbors[row_idx] if distance <= local_limit]
            vote_people = [
                attributions.get(usable_ids[idx], {}).get("person_id")
                for idx in projected_indices
            ]
            if len(projected_indices) < params["min_neighbours"]:
                continue
            reference_radii = projection_local_radii[projected_indices]
            reference_radius = float(np.median(reference_radii))
            if candidate_radius > max(1e-6, reference_radius * 3.0):
                continue
        if len(vote_people) < params["min_neighbours"]:
            continue

        counts: dict[str | None, int] = {}
        for person_id in vote_people:
            counts[person_id] = counts.get(person_id, 0) + 1
        ranked = sorted(counts.items(), key=lambda item: (-item[1], "" if item[0] is None else str(item[0])))
        if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
            continue
        target_person, winning_count = ranked[0]
        confidence = winning_count / float(len(vote_people))
        if confidence < params["majority_ratio"] or target_person == current_person:
            continue
        if target_person is not None and exclude_person_ids and target_person in exclude_person_ids:
            continue  # never smooth segments TOWARD an excluded (e.g. review-absent) person
        if target_person is not None and target_person in negative.get(segment_id, set()):
            continue

        if projection_coords is not None:
            # UMAP/t-SNE can create false visual neighbours. The raw voice space must independently
            # choose the same target. Its threshold is deliberately weaker (50% weighted support)
            # so it acts as a safety veto instead of recreating the 2D majority decision.
            raw_neighbours: list[tuple[str | None, float]] = []
            for idx, sim in zip(top_idx, top_sims):
                sim = float(sim)
                if not np.isfinite(sim) or sim < params["similarity_floor"]:
                    continue
                person_id = attributions.get(usable_ids[int(idx)], {}).get("person_id")
                raw_neighbours.append((str(person_id) if person_id is not None else None, sim))
            raw_min = max(2, min(params["min_neighbours"], (params["min_neighbours"] + 1) // 2))
            if len(raw_neighbours) < raw_min:
                continue
            raw_weights: dict[str | None, float] = {}
            raw_counts: dict[str | None, int] = {}
            for person_id, sim in raw_neighbours:
                raw_weights[person_id] = raw_weights.get(person_id, 0.0) + sim
                raw_counts[person_id] = raw_counts.get(person_id, 0) + 1
            raw_ranked = sorted(raw_weights.items(), key=lambda item: (-item[1], "" if item[0] is None else item[0]))
            if not raw_ranked or raw_ranked[0][0] != target_person:
                continue
            if len(raw_ranked) > 1 and np.isclose(raw_ranked[0][1], raw_ranked[1][1]):
                continue
            raw_total_weight = float(sum(raw_weights.values()))
            raw_confidence = raw_ranked[0][1] / raw_total_weight if raw_total_weight > 0 else 0.0
            if raw_confidence < 0.5:
                continue
            raw_neighbor_count = len(raw_neighbours)
            raw_support_count = raw_counts.get(str(target_person) if target_person is not None else None, 0)
            target_similarities = [sim for person_id, sim in raw_neighbours if person_id == target_person]
            strong_floor = min(1.0, max(0.45, float(params["similarity_floor"]) + 0.1))
            if not target_similarities or max(target_similarities) < strong_floor:
                continue

        target_label = "未识别" if target_person is None else labels_by_person.get(target_person, target_person)
        (protected_conflicts if protected else corrections).append(
            {
                "segment_id": segment_id,
                "from_person_id": current_person,
                "from_person_label": current.get("person_label") if current_person is not None else "未识别",
                "to_person_id": target_person,
                "to_person_label": target_label,
                "neighbor_count": len(vote_people),
                "majority_count": winning_count,
                "confidence": round(confidence, 4),
                "projection_confidence": round(confidence, 4) if projection_coords is not None else None,
                "raw_neighbor_count": raw_neighbor_count,
                "raw_support_count": raw_support_count,
                "raw_confidence": round(raw_confidence, 4) if raw_confidence is not None else None,
            }
        )

    return {
        "total": len(usable_ids),
        "total_before_cap": total_before_cap,
        "changed": len(corrections),
        "skipped_manual": skipped_manual,
        "protected_count": skipped_manual,
        "protected_conflicts": protected_conflicts,
        "protected_groups": _neighbor_correction_groups(protected_conflicts),
        "no_suggestion": len(usable_ids) - len(corrections) - len(protected_conflicts),
        "groups": _neighbor_correction_groups(corrections),
        "corrections": corrections,
        "params": params,
        "algorithm": "projection-hybrid-v2" if projection_coords is not None else "embedding-knn-v1",
        "projection_id": projection_id,
        "scope_ids": list(usable_ids),
        "scope_session_ids": list(snapshot["session_ids"]) if projection_id is not None else list(session_ids or []),
        "scope_days": list(snapshot["days"]) if projection_id is not None else list(days or []),
        "state_token": state_token,
        "preview_token": _correction_preview_token(
            projection_id=projection_id,
            params=params,
            exclude_person_ids=exclude_person_ids or set(),
            viewport_aspect=viewport_aspect,
            state_token=state_token,
            corrections=corrections,
        ),
    }


def apply_neighbor_corrections(
    *,
    config: AppConfig,
    session_ids: list[str] | None = None,
    days: list[str] | None = None,
    k: int = 15,
    min_neighbours: int = 8,
    majority_ratio: float = 0.75,
    similarity_floor: float = 0.35,
    max_points: int = 0,
    exclude_person_ids: set[str] | None = None,
    projection_id: str | None = None,
    viewport_aspect: float = 1.0,
    preview_token: str | None = None,
) -> dict:
    """Apply the previewed neighbour corrections as voiceprint-sourced overrides."""
    preview = preview_neighbor_corrections(
        config=config,
        session_ids=session_ids,
        days=days,
        k=k,
        min_neighbours=min_neighbours,
        majority_ratio=majority_ratio,
        similarity_floor=similarity_floor,
        max_points=max_points,
        exclude_person_ids=exclude_person_ids,
        projection_id=projection_id,
        viewport_aspect=viewport_aspect,
    )
    if projection_id is not None or preview_token is not None:
        if not preview_token or preview_token != preview.get("preview_token"):
            raise ValueError("correction preview changed or expired; preview again before applying")
    corrections = list(preview.get("corrections", []))
    if not corrections:
        preview["applied"] = 0
        return preview

    now = _now()
    from personal_context_node.speaker_review import upsert_segment_person_override

    conn = connect(config.database_path)
    applied = 0
    try:
        initialize(conn)
        conn.execute("begin immediate")
        locked_scope_ids, locked_total = _correction_scope_segment_ids_from_conn(
            conn,
            session_ids=[str(value) for value in preview.get("scope_session_ids", [])],
            days=[str(value) for value in preview.get("scope_days", [])],
            max_points=int(preview.get("params", {}).get("max_points", max_points)),
        )
        preview_scope_ids = [str(sid) for sid in preview.get("scope_ids", [])]
        if locked_scope_ids != preview_scope_ids or locked_total != int(preview.get("total_before_cap", 0)):
            raise ValueError("correction scope changed after preview; preview again before applying")
        locked_attributions = _segment_override_attributions_from_conn(conn, preview_scope_ids)
        locked_negative = _correction_blocked_people_from_conn(conn, preview_scope_ids)
        locked_embeddings = _get_embeddings_from_conn(conn, preview_scope_ids)
        locked_state_token = _correction_state_token(
            segment_ids=preview_scope_ids,
            attributions=locked_attributions,
            negative=locked_negative,
            embedding_token=_embedding_token(segment_ids=preview_scope_ids, embeddings=locked_embeddings),
        )
        if locked_state_token != preview.get("state_token"):
            raise ValueError("correction data changed after preview; preview again before applying")
        for correction in corrections:
            segment_id = str(correction["segment_id"])
            to_person_id = correction.get("to_person_id")
            if to_person_id is None:
                cur = conn.execute(
                    "delete from segment_person_overrides where segment_id = ? and source = 'voiceprint'",
                    (segment_id,),
                )
                applied += int(cur.rowcount)
                continue
            upsert_segment_person_override(
                conn,
                segment_id=segment_id,
                person_id=str(to_person_id),
                person_label=str(correction["to_person_label"]),
                now=now,
                source="voiceprint",
            )
            applied += 1
        conn.commit()
    finally:
        conn.close()

    if applied:
        clear_projection_results_cache()  # attributions recolor points; fitted coords stay valid
    preview["applied"] = applied
    return preview


def enroll_person(*, config: AppConfig, person_id: str, segment_ids: list[str] | None = None) -> dict:
    """Compute and persist a person's clean core voiceprint centroid from their segments.

    If ``segment_ids`` is given those are used; otherwise the person's CONFIRMED labels are gathered
    from ``segment_person_overrides`` where ``source='manual'`` (NOT auto-inferred 'voiceprint'
    guesses — so an inferred attribution can never drift the centroid). Prefers segments >= 800ms
    and trims bottom/outlier vectors when >= 6 segments are available, preventing short-noise or
    occasional mislabel drift without changing the ``person_voiceprints`` schema.
    Raises ``ValueError`` if no embeddings are found.

    Returns ``{"person_id", "n_segments", "dim"}``.
    """
    conn = connect(config.database_path)
    try:
        initialize(conn)
        person_row = conn.execute(
            "select person_type from persons where person_id = ?", (person_id,)
        ).fetchone()
        if person_row is not None and str(person_row["person_type"]) == "unknown_voice":
            raise ValueError(f"cannot enroll unknown_voice placeholder: {person_id}")
        if segment_ids is None:
            rows = fetch_all(
                conn,
                "select segment_id from segment_person_overrides where person_id = ? and source = 'manual'",
                (person_id,),
            )
            segment_ids = [str(row["segment_id"]) for row in rows]
    finally:
        conn.close()

    embeddings = get_embeddings(config=config, segment_ids=list(segment_ids))
    if not embeddings:
        raise ValueError(f"no embeddings found for person {person_id}")
    dims = {int(v.shape[0]) for v in embeddings.values()}
    if len(dims) > 1:
        raise ValueError(f"inconsistent embedding dim for person {person_id}: {sorted(dims)}")

    ordered_ids = list(embeddings.keys())
    durations_map = _segment_durations_ms(config=config, segment_ids=ordered_ids)
    vectors = [embeddings[sid] for sid in ordered_ids]
    durations = [durations_map.get(sid, 0) for sid in ordered_ids]
    centroid_f64, used_count = _clean_core_centroid(
        vectors,
        durations,
        core_min_ms=config.identify_cluster_core_min_ms,
    )
    centroid = centroid_f64.astype(np.float32)
    dim = int(centroid.shape[0])
    n_segments = used_count if len(embeddings) >= 6 else len(embeddings)
    now = _now()

    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute(
            """
            insert into person_voiceprints (person_id, dim, vector, n_segments, updated_at)
            values (?, ?, ?, ?, ?)
            on conflict(person_id) do update set
              dim = excluded.dim, vector = excluded.vector,
              n_segments = excluded.n_segments, updated_at = excluded.updated_at
            """,
            (person_id, dim, centroid.tobytes(), n_segments, now),
        )
        conn.commit()
    finally:
        conn.close()
    return {"person_id": person_id, "n_segments": n_segments, "dim": dim}


def get_person_centroids(*, config: AppConfig) -> dict[str, np.ndarray]:
    """Read all enrolled voiceprints as unit-normalized float64 ndarrays keyed by person_id."""
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(conn, "select person_id, dim, vector from person_voiceprints")
    finally:
        conn.close()
    result: dict[str, np.ndarray] = {}
    for row in rows:
        array = np.frombuffer(row["vector"], dtype=np.float32).reshape(int(row["dim"]))
        result[str(row["person_id"])] = _normalize(array.copy())
    return result


def suggest_people_for_session(*, config: AppConfig, session_id: str) -> dict:
    """Suggest the nearest enrolled person for each speaker cluster in a session.

    For each distinct ``speaker`` among the session's embedded segments, the cluster's mean
    (L2-normalized) embedding is matched by cosine to the nearest enrolled person centroid.
    Returns ``{"suggestions": [{"speaker", "person_id", "person_label", "score"}]}`` sorted by
    score desc. Clusters with no usable embedding are omitted; if no people are enrolled the
    suggestion list is empty.
    """
    centroids = get_person_centroids(config=config)
    # Never suggest a non_speaker (噪音/多人) person as a cluster's identity — it's a noise class,
    # not a real voiceprint identity, so drop its centroid from the suggestion candidates.
    non_speaker_ids = _non_speaker_person_ids(config=config)
    centroids = {pid: vec for pid, vec in centroids.items() if pid not in non_speaker_ids}
    if not centroids:
        return {"suggestions": []}
    person_ids = list(centroids.keys())
    centroid_matrix = np.vstack([centroids[pid] for pid in person_ids])
    centroid_dim = int(centroid_matrix.shape[1])
    person_labels = _person_labels(config=config, person_ids=person_ids)

    scope_ids = scoped_embedding_segment_ids(config=config, session_id=session_id)
    embeddings = get_embeddings(config=config, segment_ids=scope_ids)
    speakers = _segment_speakers(config=config, segment_ids=scope_ids)
    negative = _negative_person_ids_by_segment(config=config, segment_ids=scope_ids)

    per_speaker_vectors: dict[str, list[tuple[str, np.ndarray]]] = {}
    for segment_id in scope_ids:
        vector = embeddings.get(segment_id)
        speaker = speakers.get(segment_id)
        if vector is None or speaker is None or int(vector.shape[0]) != centroid_dim:
            continue
        per_speaker_vectors.setdefault(speaker, []).append((segment_id, _normalize(vector)))

    suggestions = []
    for speaker, segment_vectors in per_speaker_vectors.items():
        disallowed = set().union(*(negative.get(segment_id, set()) for segment_id, _ in segment_vectors))
        allowed_indices = [index for index, person_id in enumerate(person_ids) if person_id not in disallowed]
        if not allowed_indices:
            continue
        cluster_mean = _normalize(np.mean([vector for _, vector in segment_vectors], axis=0))
        sims = centroid_matrix @ cluster_mean
        best = allowed_indices[int(np.argmax(sims[allowed_indices]))]
        best_sim = float(sims[best])
        if not np.isfinite(best_sim):
            continue
        suggestions.append(
            {
                "speaker": speaker,
                "person_id": person_ids[best],
                "person_label": person_labels.get(person_ids[best], person_ids[best]),
                "score": round(best_sim, 3),
            }
        )
    suggestions.sort(key=lambda item: item["score"], reverse=True)
    return {"suggestions": suggestions}


_KNN_K = 15  # neighbours considered in the kNN vote (capped at the labeled-set size)
_KNN_COSINE_FLOOR = 0.25  # a far-away isolated point (best single cosine below this) stays unassigned
_MAX_EXEMPLARS_PER_PERSON = 80  # diverse bounded exemplars per person — avoids 115k-row O(N*M) blowup


def _sample_diverse_exemplars(pairs: list[tuple[str, str]], *, cap: int = _MAX_EXEMPLARS_PER_PERSON) -> list[tuple[str, str]]:
    """Keep up to `cap` evenly strided exemplars per person to preserve multi-session voice diversity."""
    if cap <= 0:
        return pairs
    by_person: dict[str, list[str]] = {}
    for seg_id, pid in pairs:
        by_person.setdefault(pid, []).append(seg_id)
    selected: list[tuple[str, str]] = []
    for pid, seg_ids in by_person.items():
        if len(seg_ids) <= cap:
            selected.extend((sid, pid) for sid in seg_ids)
        else:
            step = len(seg_ids) / float(cap)
            for i in range(cap):
                selected.append((seg_ids[int(i * step)], pid))
    return selected


_CENTROID_MAX_MANUAL_PER_PERSON = 120


def _stride_person_segments(
    items: list[tuple[str, int]],
    *,
    core_min_ms: int,
    cap: int = _CENTROID_MAX_MANUAL_PER_PERSON,
) -> list[tuple[str, int]]:
    """Keep up to ``cap`` evenly strided segments per person, preferring >= core_min_ms clips."""
    long_items = [item for item in items if item[1] >= core_min_ms]
    pool = long_items if len(long_items) >= 3 else items
    if cap <= 0 or len(pool) <= cap:
        return pool
    step = len(pool) / float(cap)
    return [pool[int(i * step)] for i in range(cap)]


def _load_clean_human_centroids(
    *,
    config: AppConfig,
    exclude_person_ids: set[str] | None = None,
    exclude_segment_ids: set[str] | None = None,
) -> tuple[list[str], np.ndarray | None, dict[str, str]]:
    """Build clean unit centroids for every eligible human person (contact/self).

    Uses ``manual`` overrides (preferring >=800ms + outlier trim when >=6 segments, strided to
    120 segments/person for sub-50ms cold latency on 100k+ segment databases) and falls back
    to ``person_voiceprints`` for persons enrolled from explicit segment lists without manual rows.
    Base centroids are cached per SQLite ``data_version`` via ``cached_db_read``.
    """
    from personal_context_node.storage.db_cache import cached_db_read

    excluded = exclude_person_ids or set()
    excl_segs = exclude_segment_ids or set()
    core_min_ms = config.identify_cluster_core_min_ms

    def _compute_base() -> tuple[dict[str, np.ndarray], dict[str, str], int]:
        conn = connect(config.database_path)
        try:
            initialize(conn)
            manual_rows = fetch_all(
                conn,
                """
                select spo.segment_id, spo.person_id, p.display_name, ts.start_ms, ts.end_ms
                from segment_person_overrides spo
                join persons p on p.person_id = spo.person_id
                left join transcript_segments ts on ts.segment_id = spo.segment_id
                where spo.source = 'manual'
                  and spo.person_id is not null
                  and p.person_type in ('contact', 'self')
                order by spo.person_id, spo.segment_id
                """,
            )
            vp_rows = fetch_all(
                conn,
                """
                select pv.person_id, pv.dim, pv.vector, p.display_name
                from person_voiceprints pv
                join persons p on p.person_id = pv.person_id
                where p.person_type in ('contact', 'self')
                order by pv.person_id
                """,
            )
        finally:
            conn.close()

        labels_map: dict[str, str] = {}
        manual_by_person: dict[str, list[tuple[str, int]]] = {}
        for row in manual_rows:
            pid = str(row["person_id"])
            sid = str(row["segment_id"])
            labels_map[pid] = str(row["display_name"] or pid)
            dur = max(0, int(row["end_ms"] or 0) - int(row["start_ms"] or 0))
            manual_by_person.setdefault(pid, []).append((sid, dur))

        sampled_by_person: dict[str, list[tuple[str, int]]] = {}
        fetch_ids: list[str] = []
        for pid, items in manual_by_person.items():
            chosen = _stride_person_segments(items, core_min_ms=core_min_ms)
            sampled_by_person[pid] = chosen
            fetch_ids.extend(sid for sid, _ in chosen)

        embs = get_embeddings(config=config, segment_ids=fetch_ids) if fetch_ids else {}
        dim_counts: dict[int, int] = {}
        for vec in embs.values():
            if np.all(np.isfinite(vec)):
                d = int(vec.shape[0])
                dim_counts[d] = dim_counts.get(d, 0) + 1
        for row in vp_rows:
            d = int(row["dim"])
            dim_counts[d] = dim_counts.get(d, 0) + 1
        if not dim_counts:
            return {}, {}, 0
        target_dim = max(dim_counts, key=lambda d: dim_counts[d])

        base_centroids: dict[str, np.ndarray] = {}
        for row in vp_rows:
            pid = str(row["person_id"])
            if int(row["dim"]) != target_dim:
                continue
            arr = np.frombuffer(row["vector"], dtype=np.float32).reshape(target_dim).copy()
            if not np.all(np.isfinite(arr)):
                continue
            labels_map[pid] = str(row["display_name"] or pid)
            base_centroids[pid] = _normalize(arr)

        for pid, items in sampled_by_person.items():
            vecs: list[np.ndarray] = []
            durs: list[int] = []
            for sid, dur in items:
                vec = embs.get(sid)
                if vec is None or int(vec.shape[0]) != target_dim or not np.all(np.isfinite(vec)):
                    continue
                vecs.append(vec)
                durs.append(dur)
            if not vecs:
                continue
            c_vec, _ = _clean_core_centroid(vecs, durs, core_min_ms=core_min_ms)
            base_centroids[pid] = c_vec

        return base_centroids, labels_map, target_dim

    base_centroids, labels_map, target_dim = cached_db_read(
        config.database_path,
        "clean_human_centroids",
        _compute_base,
        extra_key=(core_min_ms,),
        copy_result=False,
    )
    if not base_centroids or target_dim <= 0:
        return [], None, {}

    centroids = {pid: vec for pid, vec in base_centroids.items() if pid not in excluded}
    labels = {pid: labels_map.get(pid, pid) for pid in centroids}

    # If exclude_segment_ids is provided (e.g. checking a potentially mislabeled manual block),
    # recompute ONLY the 1-2 affected persons who actually own manual labels inside excl_segs.
    if excl_segs:
        affected_pids: set[str] = set()
        excl_list = list(excl_segs)
        conn = connect(config.database_path)
        try:
            initialize(conn)
            for start in range(0, len(excl_list), _SQL_CHUNK):
                chunk = excl_list[start : start + _SQL_CHUNK]
                marks = ", ".join("?" for _ in chunk)
                for row in fetch_all(
                    conn,
                    f"select distinct person_id from segment_person_overrides where source = 'manual' and person_id is not null and segment_id in ({marks})",
                    tuple(chunk),
                ):
                    pid = str(row["person_id"])
                    if pid in centroids:
                        affected_pids.add(pid)
            for pid in affected_pids:
                rows = fetch_all(
                    conn,
                    """
                    select spo.segment_id, ts.start_ms, ts.end_ms
                    from segment_person_overrides spo
                    left join transcript_segments ts on ts.segment_id = spo.segment_id
                    where spo.source = 'manual' and spo.person_id = ?
                    order by spo.segment_id
                    """,
                    (pid,),
                )
                rem = [
                    (str(r["segment_id"]), max(0, int(r["end_ms"] or 0) - int(r["start_ms"] or 0)))
                    for r in rows
                    if str(r["segment_id"]) not in excl_segs
                ]
                if not rem:
                    centroids.pop(pid, None)
                    continue
                chosen = _stride_person_segments(rem, core_min_ms=core_min_ms)
                embs = get_embeddings(config=config, segment_ids=[sid for sid, _ in chosen])
                vecs, durs = [], []
                for sid, dur in chosen:
                    vec = embs.get(sid)
                    if vec is None or int(vec.shape[0]) != target_dim or not np.all(np.isfinite(vec)):
                        continue
                    vecs.append(vec)
                    durs.append(dur)
                if vecs:
                    c_vec, _ = _clean_core_centroid(vecs, durs, core_min_ms=core_min_ms)
                    centroids[pid] = c_vec
                else:
                    centroids.pop(pid, None)
        finally:
            conn.close()

    if not centroids:
        return [], None, {}
    ordered_pids = sorted(centroids.keys())
    matrix = np.vstack([centroids[pid] for pid in ordered_pids])
    return ordered_pids, matrix, labels


def suggest_candidates_for_segments(
    *,
    config: AppConfig,
    segment_ids: list[str],
    target_person_id: str | None = None,
    new_person_name: str | None = None,
    session_id: str | None = None,
    top_k: int = 5,
) -> dict:
    """Rank Top-K enrolled voiceprint candidates for a segment selection and run mislabel guards.

    Returns:
      - ``candidates``: Top-K matched enrolled people with confidence tier (``high``/``medium``/``low``)
        and human-readable ``confidence_label`` (no raw algorithm scores exposed to default UI).
      - ``warning``: ``None`` when safe, or a structured natural-language warning dict when:
          * ``mixed_selection``: selection spans >= 2 distinct enrolled speakers;
          * ``stronger_other_candidate`` / ``low_self_sim_not_top1``: chosen ``target_person_id``
            strongly conflicts with another enrolled voiceprint;
          * ``looks_like_existing_person``: ``new_person_name`` matches an existing enrolled person.
      - ``mixed_risk``: bool indicating suspected multi-speaker selection.
    """
    unique_ids = list(dict.fromkeys(str(s) for s in segment_ids if s))
    if not unique_ids:
        return {"candidates": [], "warning": None, "mixed_risk": False, "analyzed_segment_count": 0}

    # Exclude the selected segments themselves when computing clean centroids so a user re-checking
    # an existing mislabeled block isn't circularly fooled by its own mislabeled vectors.
    person_ids, centroid_matrix, labels = _load_clean_human_centroids(
        config=config,
        exclude_segment_ids=set(unique_ids),
    )
    if centroid_matrix is None or not person_ids:
        return {"candidates": [], "warning": None, "mixed_risk": False, "analyzed_segment_count": 0}

    target_dim = int(centroid_matrix.shape[1])
    embs = get_embeddings(config=config, segment_ids=unique_ids)
    durations = _segment_durations_ms(config=config, segment_ids=unique_ids)

    all_vecs: list[np.ndarray] = []
    long_vecs: list[np.ndarray] = []
    core_min_ms = config.identify_cluster_core_min_ms
    for sid in unique_ids:
        vec = embs.get(sid)
        if vec is None or int(vec.shape[0]) != target_dim or not np.all(np.isfinite(vec)):
            continue
        u = _normalize(vec)
        all_vecs.append(u)
        if durations.get(sid, 0) >= core_min_ms:
            long_vecs.append(u)

    if not all_vecs:
        return {"candidates": [], "warning": None, "mixed_risk": False, "analyzed_segment_count": 0}

    eval_vecs = long_vecs if len(long_vecs) >= 2 else all_vecs
    eval_mat = np.vstack(eval_vecs)  # [M x D]
    sel_centroid = _normalize(eval_mat.mean(axis=0))
    sims = centroid_matrix @ sel_centroid  # [P]
    z_scores = _cohort_z_scores(sims)

    # Per-segment similarity matrix to compute segment vote share & mixed-speaker detection.
    seg_sims = eval_mat @ centroid_matrix.T  # [M x P]
    n_people = len(person_ids)
    top1_per_seg = np.argmax(seg_sims, axis=1)
    seg_shares = np.bincount(top1_per_seg, minlength=n_people).astype(np.float64) / float(len(eval_vecs))

    # Session priors (optional soft flag; never fabricates acoustic match).
    prior_pids: set[str] = set()
    if session_id:
        try:
            from personal_context_node.speaker_identify import present_and_prior_person_ids

            prior_pids = present_and_prior_person_ids(config=config, session_id=session_id)
        except Exception:
            prior_pids = set()

    order = np.argsort(-sims)
    candidates: list[dict] = []
    for idx in order[: max(1, min(top_k, n_people))]:
        i = int(idx)
        s = float(sims[i])
        if not np.isfinite(s) or s < 0.25:
            continue
        z = float(z_scores[i]) if z_scores is not None else None
        if (z is not None and z >= config.identify_cohort_z_threshold and s >= 0.48) or (z is None and s >= 0.65):
            tier, label_zh = "high", "高度相似"
        elif (z is not None and z >= 3.0 and s >= 0.38) or (z is None and s >= 0.50):
            tier, label_zh = "medium", "可能匹配"
        else:
            tier, label_zh = "low", "参考候选"
        pid = person_ids[i]
        candidates.append(
            {
                "person_id": pid,
                "display_name": labels.get(pid, pid),
                "confidence": tier,
                "confidence_label": label_zh,
                "is_session_prior": pid in prior_pids,
                "debug": {
                    "sim": round(s, 3),
                    "z_score": round(z, 2) if z is not None else None,
                    "seg_share": round(float(seg_shares[i]), 3),
                },
            }
        )

    # Mixed-selection detection: check if >= 2 distinct enrolled speakers hold strong support.
    mixed_risk = False
    mixed_people: list[dict[str, str]] = []
    if len(eval_vecs) >= 6 and n_people >= 2:
        part = np.partition(seg_sims, -2, axis=1)
        s1 = part[:, -1]
        s2 = part[:, -2]
        strong_mask = (s1 >= 0.50) & ((s1 - s2) >= 0.08)
        if int(strong_mask.sum()) >= 6:
            strong_counts = np.bincount(top1_per_seg[strong_mask], minlength=n_people)
            ranked_mix = np.argsort(-strong_counts)
            min_second = max(3, int(round(0.15 * len(eval_vecs))))
            c1, c2 = int(strong_counts[ranked_mix[0]]), int(strong_counts[ranked_mix[1]])
            if c1 >= min_second and c2 >= min_second:
                mixed_risk = True
                for mi in ranked_mix[:3]:
                    if int(strong_counts[mi]) >= min_second:
                        mpid = person_ids[int(mi)]
                        mixed_people.append({"person_id": mpid, "display_name": labels.get(mpid, mpid)})

    warning: dict | None = None
    best_idx = int(order[0])
    best_pid = person_ids[best_idx]
    best_name = labels.get(best_pid, best_pid)
    best_sim = float(sims[best_idx])
    best_z = float(z_scores[best_idx]) if z_scores is not None else None

    if mixed_risk and len(mixed_people) >= 2:
        names = "、".join(p["display_name"] for p in mixed_people[:2])
        warning = {
            "type": "mixed_selection",
            "severity": "high",
            "title": "这段声音可能混入了不止一个人",
            "message": f"所选片段同时高度接近「{names}」的历史声纹，建议在 2D 声纹云图上分开框选后再标注。",
            "recommended_person_id": None,
            "recommended_display_name": None,
            "mixed_people": mixed_people,
        }
    elif target_person_id:
        pid_to_idx = {pid: i for i, pid in enumerate(person_ids)}
        target_name = labels.get(target_person_id) or _person_labels(config=config, person_ids=[target_person_id]).get(
            target_person_id, target_person_id
        )
        if target_person_id in pid_to_idx and best_pid != target_person_id:
            t_idx = pid_to_idx[target_person_id]
            t_sim = float(sims[t_idx])
            strong_other = (
                (best_z is not None and best_z >= config.identify_cohort_z_threshold and best_sim >= 0.48 and (best_sim - t_sim) >= 0.12)
                or (best_z is None and best_sim >= 0.60 and (best_sim - t_sim) >= 0.18)
            )
            low_self = (
                t_sim < 0.35
                and (
                    (best_z is not None and best_z >= 3.5 and best_sim >= 0.44)
                    or (best_z is None and best_sim >= 0.55)
                )
            )
            if strong_other:
                warning = {
                    "type": "stronger_other_candidate",
                    "severity": "high",
                    "title": f"这段声音更像「{best_name}」",
                    "message": f"与库中「{best_name}」的历史声纹高度一致，但与「{target_name}」差异较大。是否改标为「{best_name}」？",
                    "recommended_person_id": best_pid,
                    "recommended_display_name": best_name,
                    "mixed_people": [],
                }
            elif low_self:
                warning = {
                    "type": "low_self_sim_not_top1",
                    "severity": "medium",
                    "title": f"与「{target_name}」历史声纹差异较大",
                    "message": f"这段声音不太像「{target_name}」，库中最接近的是「{best_name}」。建议试听核对后再决定。",
                    "recommended_person_id": best_pid,
                    "recommended_display_name": best_name,
                    "mixed_people": [],
                }
    elif new_person_name and new_person_name.strip():
        clean_new = new_person_name.strip()
        looks_existing = (
            (best_z is not None and best_z >= config.identify_cohort_z_threshold and best_sim >= 0.50)
            or (best_z is None and best_sim >= 0.70)
        )
        if looks_existing:
            warning = {
                "type": "looks_like_existing_person",
                "severity": "high",
                "title": f"声音与已有熟人「{best_name}」非常接近",
                "message": f"准备新建「{clean_new}」，但这段声音与库中已有的「{best_name}」高度相似。是否直接归属给「{best_name}」以免重复建档？",
                "recommended_person_id": best_pid,
                "recommended_display_name": best_name,
                "mixed_people": [],
            }

    return {
        "candidates": candidates,
        "warning": warning,
        "mixed_risk": mixed_risk,
        "analyzed_segment_count": len(eval_vecs),
    }


def auto_attribute_enrolled(
    *,
    config: AppConfig,
    session_id: str | None = None,
    day: str | None = None,
    threshold: float = 0.5,
    exclude_person_ids: set[str] | None = None,
    candidate_person_ids: set[str] | None = None,
    prior_boost: float = 0.08,
    max_exemplars_per_person: int = _MAX_EXEMPLARS_PER_PERSON,
    cluster_first: bool = False,
) -> dict:
    """Global, manual-respecting "identify": assign in-scope embedded segments to enrolled people.

    Supports two modes:
      - ``cluster_first=True`` (used by ``identify_session_speakers``): matches each clean ``vp_*``
        voiceprint cluster as a unit against Clean Core Centroids using Cohort Z-Score + raw cosine
        floor + Top1-Top2 margin + per-segment support + gentle session/DingTalk prior boost.
        Falls back cleanly to segment-level kNN if the session has 0 ``vp_*`` clusters (e.g. short
        <15-segment notes).
      - ``cluster_first=False`` (default for direct API / unit callers): segment-level kNN vote over
        bounded manual exemplars.

    Manual/reviewed overrides are NEVER overwritten; negative feedback and ``exclude_person_ids``
    are strictly honoured.
    """
    if not (0.0 <= threshold <= 1.0):
        raise ValueError("threshold must be in [0, 1]")
    excluded = exclude_person_ids or set()
    prior_set = (candidate_person_ids or set()) - excluded

    scope_ids = scoped_embedding_segment_ids(config=config, session_id=session_id, day=day)
    embeddings = get_embeddings(config=config, segment_ids=scope_ids)
    negative = _negative_person_ids_by_segment(config=config, segment_ids=scope_ids)
    protected_segment_ids = _protected_override_segment_ids(config=config, segment_ids=scope_ids)

    # Check if Cluster-First matching applies (clean vp_* clusters exist in scope).
    vp_clusters: dict[str, list[str]] = {}
    seg_durations: dict[str, int] = {}
    if cluster_first and scope_ids:
        conn_c = connect(config.database_path)
        try:
            initialize(conn_c)
            for start in range(0, len(scope_ids), _SQL_CHUNK):
                chunk = scope_ids[start : start + _SQL_CHUNK]
                marks = ", ".join("?" for _ in chunk)
                for r in fetch_all(
                    conn_c,
                    f"select segment_id, speaker_cluster_id, start_ms, end_ms from transcript_segments where segment_id in ({marks})",
                    tuple(chunk),
                ):
                    sid = str(r["segment_id"])
                    seg_durations[sid] = max(0, int(r["end_ms"] or 0) - int(r["start_ms"] or 0))
                    cid = str(r["speaker_cluster_id"] or "")
                    if cid.startswith("vp_") and not cid.endswith("_unassigned"):
                        vp_clusters.setdefault(cid, []).append(sid)
        finally:
            conn_c.close()

    if cluster_first and vp_clusters:
        person_ids, centroid_matrix, person_labels = _load_clean_human_centroids(
            config=config,
            exclude_person_ids=excluded,
        )
        if centroid_matrix is None or not person_ids:
            raise ValueError("no labeled segments to attribute against")

        target_dim = int(centroid_matrix.shape[1])
        prior_mask = np.asarray([1.0 if pid in prior_set else 0.0 for pid in person_ids], dtype=np.float64)
        core_min_ms = config.identify_cluster_core_min_ms

        writes: list[tuple[str, str]] = []
        per_person: dict[str, int] = {pid: 0 for pid in person_ids}
        matched_people: set[str] = set()
        clustered_seg_set: set[str] = set()

        for cid, member_ids in vp_clusters.items():
            clustered_seg_set.update(member_ids)
            valid_members: list[tuple[str, np.ndarray, int]] = []
            for sid in member_ids:
                vec = embeddings.get(sid)
                if vec is None or int(vec.shape[0]) != target_dim or not np.all(np.isfinite(vec)):
                    continue
                valid_members.append((sid, _normalize(vec), seg_durations.get(sid, 0)))
            if not valid_members:
                continue

            core_vecs = [v for _, v, d in valid_members if d >= core_min_ms]
            eval_vecs = core_vecs if len(core_vecs) >= 3 else [v for _, v, _ in valid_members]
            eval_mat = np.vstack(eval_vecs)
            cluster_centroid = _normalize(eval_mat.mean(axis=0))

            sims = centroid_matrix @ cluster_centroid
            z_scores = _cohort_z_scores(sims)
            eff_sims = sims + 0.035 * prior_mask

            top1 = int(np.argmax(eff_sims))
            raw_top1 = float(sims[top1])
            if not np.isfinite(raw_top1):
                continue
            if len(person_ids) > 1:
                other_sims = np.delete(sims, top1)
                raw_top2 = float(np.max(other_sims))
            else:
                raw_top2 = 0.0
            margin = raw_top1 - raw_top2

            seg_votes = np.argmax(eval_mat @ centroid_matrix.T, axis=1)
            support = float(np.mean(seg_votes == top1))
            pid_top1 = person_ids[top1]
            is_prior = pid_top1 in prior_set

            accepted = False
            if z_scores is not None:
                eff_z = float(z_scores[top1]) + (0.45 if is_prior else 0.0)
                sim_floor = max(0.42, config.identify_raw_sim_floor - (0.02 if is_prior else 0.0))
                margin_floor = max(0.06, config.identify_min_margin - (0.04 if is_prior else 0.0))
                if (
                    eff_z >= config.identify_cohort_z_threshold
                    and raw_top1 >= sim_floor
                    and margin >= margin_floor
                    and (support >= 0.50 or (len(eval_vecs) <= 3 and raw_top1 >= 0.55))
                ):
                    accepted = True
            else:
                if (
                    raw_top1 >= max(0.45, threshold * 0.85)
                    and (len(person_ids) == 1 or margin >= 0.10)
                    and support >= 0.50
                ):
                    accepted = True

            if not accepted:
                continue

            matched_people.add(pid_top1)
            for sid, _, _ in valid_members:
                if sid in protected_segment_ids or pid_top1 in negative.get(sid, set()):
                    continue
                writes.append((sid, pid_top1))
                per_person[pid_top1] = per_person.get(pid_top1, 0) + 1

        # High-precision backfill for unclustered tail segments against session-active matched people only.
        if matched_people:
            active_indices = [i for i, pid in enumerate(person_ids) if pid in matched_people]
            active_mat = centroid_matrix[active_indices]
            for sid in scope_ids:
                if sid in clustered_seg_set or sid in protected_segment_ids:
                    continue
                vec = embeddings.get(sid)
                if vec is None or int(vec.shape[0]) != target_dim or not np.all(np.isfinite(vec)):
                    continue
                u = _normalize(vec)
                all_s = centroid_matrix @ u
                act_s = active_mat @ u
                best_local = int(np.argmax(act_s))
                best_global = active_indices[best_local]
                best_sim = float(act_s[best_local])
                other_max = float(np.max(np.delete(all_s, best_global))) if len(person_ids) > 1 else 0.0
                pid_best = person_ids[best_global]
                if best_sim >= 0.55 and (best_sim - other_max) >= 0.12 and pid_best not in negative.get(sid, set()):
                    writes.append((sid, pid_best))
                    per_person[pid_best] = per_person.get(pid_best, 0) + 1

        assigned = len(writes)
        total = len(scope_ids)
        unassigned = total - assigned
        now = _now()

        conn = connect(config.database_path)
        try:
            initialize(conn)
            conn.execute("begin immediate")
            if scope_ids:
                for start in range(0, len(scope_ids), _SQL_CHUNK):
                    chunk = scope_ids[start : start + _SQL_CHUNK]
                    placeholders = ", ".join("?" for _ in chunk)
                    conn.execute(
                        f"delete from segment_person_overrides "
                        f"where source = 'voiceprint' and segment_id in ({placeholders})",
                        tuple(chunk),
                    )
            if writes:
                conn.executemany(
                    """
                    insert into segment_person_overrides (segment_id, person_id, person_label, source, updated_at)
                    values (?, ?, ?, 'voiceprint', ?)
                    on conflict(segment_id) do update set
                      person_id = excluded.person_id,
                      person_label = excluded.person_label,
                      source = excluded.source,
                      updated_at = excluded.updated_at
                    """,
                    [
                        (segment_id, person_id, person_labels.get(person_id, person_id), now)
                        for segment_id, person_id in writes
                    ],
                )
            conn.commit()
        finally:
            conn.close()

        clear_projection_results_cache()
        return {
            "assigned": assigned,
            "unassigned": unassigned,
            "total": total,
            "per_person": per_person,
            "threshold": threshold,
            "mode": "cluster_first",
        }

    # (a) Build the labelled exemplar set from manual overrides, strictly excluding unknown_voice.
    conn = connect(config.database_path)
    try:
        initialize(conn)
        manual_rows = fetch_all(
            conn,
            """
            select spo.segment_id, spo.person_id
            from segment_person_overrides spo
            join persons p on p.person_id = spo.person_id
            where spo.source = 'manual'
              and spo.person_id is not null
              and p.person_type != 'unknown_voice'
            order by spo.person_id, spo.updated_at, spo.segment_id
            """,
        )
    finally:
        conn.close()
    raw_pairs = [
        (str(r["segment_id"]), str(r["person_id"])) for r in manual_rows if str(r["person_id"]) not in excluded
    ]
    labeled_pairs = _sample_diverse_exemplars(raw_pairs, cap=max_exemplars_per_person)
    if not labeled_pairs:
        raise ValueError("no labeled segments to attribute against")

    labeled_embeddings = get_embeddings(config=config, segment_ids=[sid for sid, _ in labeled_pairs])
    labeled_dims = {int(v.shape[0]) for v in labeled_embeddings.values() if np.all(np.isfinite(v))}
    if not labeled_dims:
        raise ValueError("no labeled segments have a usable embedding")
    labeled_dim = max(labeled_dims, key=lambda d: sum(1 for v in labeled_embeddings.values() if int(v.shape[0]) == d))

    labeled_vectors: list[np.ndarray] = []
    labeled_person: list[str] = []
    for segment_id, person_id in labeled_pairs:
        vector = labeled_embeddings.get(segment_id)
        if vector is None or int(vector.shape[0]) != labeled_dim or not np.all(np.isfinite(vector)):
            continue
        labeled_vectors.append(_normalize(vector).astype(np.float32))
        labeled_person.append(person_id)
    if not labeled_vectors:
        raise ValueError("no labeled segments have a usable embedding")

    L = np.vstack(labeled_vectors)  # [num_labeled x dim], float32 rows L2-normalized
    labeled_person_arr = np.asarray(labeled_person, dtype=object)
    num_labeled = L.shape[0]
    K = min(_KNN_K, num_labeled)

    person_ids = list(dict.fromkeys(labeled_person))  # stable unique person order
    person_labels = _person_labels(config=config, person_ids=person_ids)
    now = _now()

    candidate_ids: list[str] = []
    candidate_rows: list[np.ndarray] = []
    for segment_id in scope_ids:
        if segment_id in protected_segment_ids:
            continue  # manual/reviewed and pre-marked auto_short overrides always win
        vector = embeddings.get(segment_id)
        if vector is None or int(vector.shape[0]) != labeled_dim or not np.all(np.isfinite(vector)):
            continue
        candidate_ids.append(segment_id)
        candidate_rows.append(_normalize(vector).astype(np.float32))

    assigned = 0
    per_person: dict[str, int] = {pid: 0 for pid in person_ids}
    writes: list[tuple[str, str]] = []  # (segment_id, person_id)
    prior_mask = np.asarray([pid in prior_set for pid in labeled_person], dtype=np.bool_) if prior_set else None

    if candidate_rows:
        S = np.vstack(candidate_rows)  # [N x dim], float32 rows L2-normalized
        block_rows = max(1, min(512, (64 * 1024 * 1024) // max(1, num_labeled * 4)))
        for offset in range(0, len(S), block_rows):
            sims = S[offset:offset + block_rows] @ L.T
            score_mat = sims + (prior_boost * prior_mask) if prior_mask is not None and prior_boost > 0 else sims
            if K < num_labeled:
                top_idx = np.argpartition(-score_mat, K - 1, axis=1)[:, :K]
            else:
                top_idx = np.tile(np.arange(num_labeled), (sims.shape[0], 1))

            for row in range(sims.shape[0]):
                segment_id = candidate_ids[offset + row]
                idx = top_idx[row]
                raw_top_sims = sims[row, idx]
                vote_sims = score_mat[row, idx]
                top_people = labeled_person_arr[idx]
                denom = float(vote_sims.sum())
                if not np.isfinite(denom) or denom <= 0.0:
                    continue
                best_person: str | None = None
                best_weight = -1.0
                for pid in set(top_people.tolist()):
                    weight = float(vote_sims[top_people == pid].sum())
                    if weight > best_weight:
                        best_weight = weight
                        best_person = pid
                if best_person is None:
                    continue
                confidence = best_weight / denom
                best_single = float(raw_top_sims[top_people == best_person].max())
                if confidence < threshold or best_single < _KNN_COSINE_FLOOR:
                    continue
                if best_person in negative.get(segment_id, set()):
                    continue
                writes.append((segment_id, best_person))
                assigned += 1
                per_person[best_person] = per_person.get(best_person, 0) + 1

    total = len(scope_ids)
    unassigned = total - assigned

    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        if scope_ids:
            for start in range(0, len(scope_ids), _SQL_CHUNK):
                chunk = scope_ids[start : start + _SQL_CHUNK]
                placeholders = ", ".join("?" for _ in chunk)
                conn.execute(
                    f"delete from segment_person_overrides "
                    f"where source = 'voiceprint' and segment_id in ({placeholders})",
                    tuple(chunk),
                )
        if writes:
            conn.executemany(
                """
                insert into segment_person_overrides (segment_id, person_id, person_label, source, updated_at)
                values (?, ?, ?, 'voiceprint', ?)
                on conflict(segment_id) do update set
                  person_id = excluded.person_id,
                  person_label = excluded.person_label,
                  source = excluded.source,
                  updated_at = excluded.updated_at
                """,
                [
                    (segment_id, person_id, person_labels.get(person_id, person_id), now)
                    for segment_id, person_id in writes
                ],
            )
        conn.commit()
    finally:
        conn.close()

    clear_projection_results_cache()  # attributions recolor points; fitted coords stay valid
    return {
        "assigned": assigned,
        "unassigned": unassigned,
        "total": total,
        "per_person": per_person,
        "threshold": threshold,
        "mode": "segment_knn",
    }


def _override_segment_ids_by_sources(
    *, config: AppConfig, segment_ids: list[str], sources: tuple[str, ...]
) -> set[str]:
    if not segment_ids or not sources:
        return set()
    result: set[str] = set()
    source_marks = ", ".join("?" for _ in sources)
    conn = connect(config.database_path)
    try:
        initialize(conn)
        for start in range(0, len(segment_ids), _SQL_CHUNK):
            chunk = segment_ids[start : start + _SQL_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            rows = fetch_all(
                conn,
                f"select segment_id from segment_person_overrides "
                f"where source in ({source_marks}) and segment_id in ({placeholders})",
                (*sources, *chunk),
            )
            for row in rows:
                result.add(str(row["segment_id"]))
    finally:
        conn.close()
    return result


def _manual_override_segment_ids(*, config: AppConfig, segment_ids: list[str]) -> set[str]:
    """Human-protected assignments; reviewed memberships are not enrollment exemplars."""
    return _override_segment_ids_by_sources(config=config, segment_ids=segment_ids, sources=("manual", "reviewed"))


def _auto_short_override_segment_ids(*, config: AppConfig, segment_ids: list[str]) -> set[str]:
    """Sub-500ms noise segments automatically pre-marked at recording initialization."""
    return _override_segment_ids_by_sources(config=config, segment_ids=segment_ids, sources=("auto_short",))


def _protected_override_segment_ids(*, config: AppConfig, segment_ids: list[str]) -> set[str]:
    """Assignments preserved across automatic voiceprint identification passes."""
    return _override_segment_ids_by_sources(
        config=config, segment_ids=segment_ids, sources=("manual", "reviewed", "auto_short")
    )


def _negative_person_ids_by_segment(*, config: AppConfig, segment_ids: list[str]) -> dict[str, set[str]]:
    if not segment_ids:
        return {}
    result: dict[str, set[str]] = {}

    conn = connect(config.database_path)
    try:
        initialize(conn)
        result = _negative_person_ids_by_segment_from_conn(conn, segment_ids)
    finally:
        conn.close()
    return result


def _negative_person_ids_by_segment_from_conn(conn: object, segment_ids: list[str]) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for start in range(0, len(segment_ids), _SQL_CHUNK):
        chunk = segment_ids[start : start + _SQL_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        rows = fetch_all(
            conn,
            f"select segment_id, person_id from segment_identity_negative_feedback "
            f"where segment_id in ({placeholders})",
            tuple(chunk),
        )
        for row in rows:
            result.setdefault(str(row["segment_id"]), set()).add(str(row["person_id"]))
    return result


def _correction_blocked_people_from_conn(conn: object, segment_ids: list[str]) -> dict[str, set[str]]:
    """Apply negative feedback and attendance exclusions to each segment's own session."""
    result = _negative_person_ids_by_segment_from_conn(conn, segment_ids)
    for start in range(0, len(segment_ids), _SQL_CHUNK):
        chunk = segment_ids[start : start + _SQL_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        rows = fetch_all(
            conn,
            f"select ts.segment_id, sp.person_id from transcript_segments ts "
            f"join session_participants sp on sp.session_id=ts.session_id and sp.status='absent' "
            f"where ts.segment_id in ({placeholders})",
            tuple(chunk),
        )
        for row in rows:
            result.setdefault(str(row["segment_id"]), set()).add(str(row["person_id"]))
    return result


def _correction_blocked_people(*, config: AppConfig, segment_ids: list[str]) -> dict[str, set[str]]:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        return _correction_blocked_people_from_conn(conn, segment_ids)
    finally:
        conn.close()


def _iter_raw_neighbors(matrix: np.ndarray, k: int):
    """Yield exact top-k cosine neighbors without materializing an N-by-N matrix."""
    n = len(matrix)
    block_rows = max(1, min(128, (32 * 1024 * 1024) // max(1, n * 8)))
    for start in range(0, n, block_rows):
        scores = matrix[start : start + block_rows] @ matrix.T
        local = np.arange(len(scores))
        scores[local, start + local] = -np.inf
        indices = np.argpartition(-scores, k - 1, axis=1)[:, :k]
        values = np.take_along_axis(scores, indices, axis=1)
        order = np.argsort(-values, axis=1)
        indices = np.take_along_axis(indices, order, axis=1)
        values = np.take_along_axis(values, order, axis=1)
        for idx, sim in zip(indices, values):
            yield idx, sim


def _neighbor_params(*, k: int, min_neighbours: int, majority_ratio: float, similarity_floor: float, max_points: int) -> dict[str, int | float]:
    if k < 1:
        raise ValueError("k must be >= 1")
    if min_neighbours < 1:
        raise ValueError("min_neighbours must be >= 1")
    if not (0.0 < majority_ratio <= 1.0):
        raise ValueError("majority_ratio must be in (0, 1]")
    if not (-1.0 <= similarity_floor <= 1.0):
        raise ValueError("similarity_floor must be in [-1, 1]")
    if max_points < 0:
        raise ValueError("max_points must be >= 0")
    return {
        "k": int(k),
        "min_neighbours": int(min_neighbours),
        "majority_ratio": float(majority_ratio),
        "similarity_floor": float(similarity_floor),
        "max_points": int(max_points),
    }


def _correction_scope_segment_ids(
    *,
    config: AppConfig,
    session_ids: list[str] | None,
    days: list[str] | None,
    max_points: int,
) -> tuple[list[str], int]:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        return _correction_scope_segment_ids_from_conn(
            conn,
            session_ids=session_ids,
            days=days,
            max_points=max_points,
        )
    finally:
        conn.close()


def _correction_scope_segment_ids_from_conn(
    conn: object,
    *,
    session_ids: list[str] | None,
    days: list[str] | None,
    max_points: int,
) -> tuple[list[str], int]:
    scope_ids: list[str] = []
    seen: set[str] = set()
    requested_sessions = list(session_ids or [])
    requested_days = list(days or [])

    if not requested_sessions and not requested_days:
        requested = _scoped_embedding_segment_ids_from_conn(conn)
        for sid in requested:
            if sid not in seen:
                seen.add(sid)
                scope_ids.append(sid)
    else:
        for session_id in requested_sessions:
            for sid in _scoped_embedding_segment_ids_from_conn(conn, session_id=session_id):
                if sid not in seen:
                    seen.add(sid)
                    scope_ids.append(sid)
        for day in requested_days:
            for sid in _scoped_embedding_segment_ids_from_conn(conn, day=day):
                if sid not in seen:
                    seen.add(sid)
                    scope_ids.append(sid)

    total_before_cap = len(scope_ids)
    if max_points > 0 and total_before_cap > max_points:
        stride = total_before_cap / float(max_points)
        scope_ids = [scope_ids[int(i * stride)] for i in range(max_points)]
    return scope_ids, total_before_cap


def _scoped_embedding_segment_ids_from_conn(
    conn: object,
    *,
    session_id: str | None = None,
    day: str | None = None,
) -> list[str]:
    where = [
        "ts.is_active = 1",
        "exists (select 1 from segment_embeddings se where se.segment_id = ts.segment_id)",
    ]
    params: list[object] = []
    join = ""
    if session_id is not None:
        where.append("ts.session_id = ?")
        params.append(session_id)
    if day is not None:
        join = "join sessions s on s.session_id = ts.session_id"
        where.append("s.date_key = ?")
        params.append(day)
    rows = fetch_all(
        conn,
        f"select ts.segment_id from transcript_segments ts {join} "
        f"where {' and '.join(where)} order by ts.absolute_start_at, ts.segment_id",
        tuple(params),
    )
    return [str(row["segment_id"]) for row in rows]


def _normalized_scope_matrix(*, scope_ids: list[str], embeddings: dict[str, np.ndarray]) -> tuple[list[str], np.ndarray]:
    finite_dims = [
        int(vector.shape[0])
        for vector in embeddings.values()
        if np.all(np.isfinite(vector))
    ]
    if not finite_dims:
        return [], np.zeros((0, 0), dtype=np.float64)
    dim = max(set(finite_dims), key=finite_dims.count)
    usable_ids: list[str] = []
    rows: list[np.ndarray] = []
    for segment_id in scope_ids:
        vector = embeddings.get(segment_id)
        if vector is None or int(vector.shape[0]) != dim or not np.all(np.isfinite(vector)):
            continue
        usable_ids.append(segment_id)
        rows.append(_normalize(vector))
    if not rows:
        return [], np.zeros((0, 0), dtype=np.float64)
    return usable_ids, np.vstack(rows).astype(np.float64)


def _segment_override_attributions(*, config: AppConfig, segment_ids: list[str]) -> dict[str, dict[str, str | None]]:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        result = _segment_override_attributions_from_conn(conn, segment_ids)
    finally:
        conn.close()
    return result


def _segment_override_attributions_from_conn(conn: object, segment_ids: list[str]) -> dict[str, dict[str, str | None]]:
    result: dict[str, dict[str, str | None]] = {sid: {"person_id": None, "person_label": None, "source": None} for sid in segment_ids}
    for start in range(0, len(segment_ids), _SQL_CHUNK):
        chunk = segment_ids[start : start + _SQL_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        rows = fetch_all(
            conn,
            f"select segment_id, person_id, person_label, source from segment_person_overrides where segment_id in ({placeholders})",
            tuple(chunk),
        )
        for row in rows:
            result[str(row["segment_id"])] = {
                "person_id": row["person_id"],
                "person_label": row["person_label"],
                "source": row["source"],
            }
    return result


def _correction_state_token(
    *,
    segment_ids: list[str],
    attributions: dict[str, dict[str, str | None]],
    negative: dict[str, set[str]],
    embedding_token: str = "",
) -> str:
    state = [
        (
            sid,
            attributions.get(sid, {}).get("person_id"),
            attributions.get(sid, {}).get("person_label"),
            attributions.get(sid, {}).get("source"),
            sorted(negative.get(sid, set())),
        )
        for sid in segment_ids
    ]
    payload = {"segments": state, "embedding_token": embedding_token}
    digest = hashlib.blake2b(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), digest_size=16)
    return f"state_{digest.hexdigest()}"


def _embedding_token(*, segment_ids: list[str], embeddings: dict[str, np.ndarray]) -> str:
    digest = hashlib.blake2b(digest_size=16)
    for segment_id in segment_ids:
        digest.update(b"\0")
        digest.update(segment_id.encode("utf-8"))
        vector = embeddings.get(segment_id)
        if vector is not None:
            digest.update(np.ascontiguousarray(vector, dtype=np.float32).tobytes())
    return f"embedding_{digest.hexdigest()}"


def _correction_preview_token(
    *,
    projection_id: str | None,
    params: dict[str, int | float],
    exclude_person_ids: set[str],
    viewport_aspect: float,
    state_token: str,
    corrections: list[dict[str, object]],
) -> str:
    plan = {
        "projection_id": projection_id,
        "params": params,
        "exclude_person_ids": sorted(exclude_person_ids),
        "viewport_aspect": round(float(viewport_aspect), 6),
        "state_token": state_token,
        "corrections": corrections,
    }
    digest = hashlib.blake2b(json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"), digest_size=16)
    return f"preview_{digest.hexdigest()}"


def _attribution_label(*, attributions: dict[str, dict[str, str | None]], person_id: str | None) -> str:
    if person_id is None:
        return "未识别"
    for attr in attributions.values():
        if attr.get("person_id") == person_id and attr.get("person_label"):
            return str(attr["person_label"])
    return person_id


def _neighbor_correction_groups(corrections: list[dict[str, object]]) -> list[dict[str, object]]:
    grouped: dict[tuple[object, object], dict[str, object]] = {}
    for correction in corrections:
        key = (correction.get("from_person_id"), correction.get("to_person_id"))
        entry = grouped.get(key)
        if entry is None:
            entry = {
                "from_person_id": correction.get("from_person_id"),
                "from_person_label": correction.get("from_person_label"),
                "to_person_id": correction.get("to_person_id"),
                "to_person_label": correction.get("to_person_label"),
                "count": 0,
                "segment_ids": [],
            }
            grouped[key] = entry
        entry["count"] = int(entry["count"]) + 1
        cast_ids = entry["segment_ids"]
        if isinstance(cast_ids, list):
            cast_ids.append(str(correction["segment_id"]))
    return list(grouped.values())


def _empty_neighbor_preview(
    *,
    total: int,
    total_before_cap: int,
    params: dict[str, int | float],
    skipped_manual: int = 0,
) -> dict[str, object]:
    return {
        "total": total,
        "total_before_cap": total_before_cap,
        "changed": 0,
        "skipped_manual": skipped_manual,
        "protected_count": skipped_manual,
        "protected_conflicts": [],
        "protected_groups": [],
        "no_suggestion": total,
        "groups": [],
        "corrections": [],
        "params": params,
        "algorithm": "embedding-knn-v1",
        "projection_id": None,
    }


def _projection_snapshot(*, config: AppConfig, projection_id: str) -> dict[str, object]:
    with _COORDS_LOCK:
        snapshot = _PROJECTION_SNAPSHOTS.get(projection_id)
    if snapshot is None or snapshot.get("database_path") != str(config.database_path):
        raise ValueError("projection is unknown or expired; re-project the current scope")
    return snapshot


def _segment_speakers(*, config: AppConfig, segment_ids: list[str]) -> dict[str, str]:
    """Per-segment ``speaker`` cluster id, chunked to stay under SQLite's bind-var limit."""
    if not segment_ids:
        return {}
    result: dict[str, str] = {}
    conn = connect(config.database_path)
    try:
        initialize(conn)
        for start in range(0, len(segment_ids), _SQL_CHUNK):
            chunk = segment_ids[start : start + _SQL_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            rows = fetch_all(
                conn,
                f"select segment_id, speaker from transcript_segments where segment_id in ({placeholders})",
                tuple(chunk),
            )
            for row in rows:
                result[str(row["segment_id"])] = str(row["speaker"])
    finally:
        conn.close()
    return result


# Projection state is memoized at two levels:
#
#  - Result caches: the full JSON-ready payload (points + per-segment speaker/person metadata).
#    _PROJECTION_CACHE serves the single-scope map, _MULTI_PROJECTION_CACHE the multi-scope
#    tunable projection (different key shapes). Stale after ANY write that changes what the map
#    shows — attribution writes AND embedding writes.
#  - _COORDS_CACHE: the fitted, normalized 2D coordinates, CONTENT-ADDRESSED: the key is a
#    blake2b digest of the segment ids + the actual vector bytes + the reducer params that apply
#    to the chosen method. A vector change changes the key, so entries can never go stale and no
#    write path needs to clear this layer — which is what keeps a background ingest from
#    scrambling the (unseeded, parallel) UMAP layout a user is currently lasso-labelling.
#    Bounded FIFO; guarded by _COORDS_LOCK (FastAPI serves projections on multiple threads).
_PROJECTION_CACHE: dict[tuple, dict] = {}
_MULTI_PROJECTION_CACHE: dict[tuple, dict] = {}
_COORDS_CACHE: dict[tuple, tuple[np.ndarray, str]] = {}
_PROJECTION_SNAPSHOTS: dict[str, dict[str, object]] = {}
_COORDS_CACHE_MAX = 64  # FIFO bound; one entry is ~64 KB at the default 4k-point cap
_PROJECTION_SNAPSHOTS_MAX = 16  # exact displayed layouts available to neighbour correction
_COORDS_LOCK = threading.Lock()  # guards _COORDS_CACHE get/store/evict/clear


def clear_projection_cache() -> None:
    """Drop ALL memoized projection state, coordinates included (full reset, e.g. between tests).

    Coordinate entries are content-addressed and can't go stale, so dropping them is about
    memory/test hygiene, not correctness.
    """
    with _COORDS_LOCK:
        _PROJECTION_CACHE.clear()
        _MULTI_PROJECTION_CACHE.clear()
        _COORDS_CACHE.clear()
        _PROJECTION_SNAPSHOTS.clear()


def clear_projection_results_cache() -> None:
    """Drop memoized projection payloads but KEEP fitted 2D coordinates.

    For any write that changes what the map shows (attribution writes AND embedding writes):
    payloads must refresh, but coordinates are content-addressed — a scope whose vectors are
    unchanged keeps its layout, a changed scope simply misses the cache and refits.
    """
    with _COORDS_LOCK:
        _PROJECTION_CACHE.clear()
        _MULTI_PROJECTION_CACHE.clear()
        _PROJECTION_SNAPSHOTS.clear()


def _umap_speed_kwargs(n_points: int) -> dict:
    """Shared UMAP performance tuning for the map projection and the pre-HDBSCAN reduction.

    Below 4096 points umap silently switches to an exact pairwise-kNN path that is ~10x slower
    than its NN-descent default here; force NN-descent once n is large enough for the
    approximation to be both safe and worthwhile. 500 epochs (umap's small-data default) refines
    little over 200 (its large-data default) on voiceprint clusters but costs 2.5x the layout time.
    """
    return {
        "force_approximation_algorithm": n_points >= 1024,
        "n_epochs": 500 if n_points < 1024 else 200,
    }


def _unit_matrix(ids: list[str], embeddings: dict[str, np.ndarray]) -> np.ndarray:
    """Stack the vectors for ``ids`` into an L2-row-normalized float32 matrix (cosine geometry).

    float32 on purpose: umap works in float32 internally, float64 input just forces an extra copy.
    """
    matrix = np.vstack([embeddings[sid] for sid in ids]).astype(np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0.0] = 1.0
    return matrix / norms


def _coords_cache_key(
    X: np.ndarray,
    *,
    db_path: str,
    ids: list[str],
    method: str,
    n_neighbors: int = 15,
    min_dist: float = 0.1,
    perplexity: int = 30,
    pca_x: int = 0,
    pca_y: int = 1,
    strict_umap: bool = False,
) -> tuple:
    """Key coordinates by the input, independently of presentation metadata."""
    if method == "umap":
        params: tuple = ("umap", n_neighbors, float(min_dist))
    elif method == "tsne":
        params = ("tsne", perplexity)
    else:
        params = ("pca", pca_x, pca_y)
    digest = hashlib.blake2b("\x00".join(ids).encode(), digest_size=16)
    digest.update(np.ascontiguousarray(X).tobytes())
    return (db_path, digest.hexdigest(), params)


def _fit_coords_2d(
    X: np.ndarray,
    *,
    db_path: str,
    ids: list[str],
    method: str,
    n_neighbors: int = 15,
    min_dist: float = 0.1,
    perplexity: int = 30,
    pca_x: int = 0,
    pca_y: int = 1,
    strict_umap: bool = False,
) -> tuple[np.ndarray, str]:
    """Reduce unit-normalized voiceprints to ``[0, 1]^2`` coords, memoized on content + params.

    UMAP runs UNSEEDED: a fixed ``random_state`` forces numba down to one thread (measured 6-35x
    slower on real voiceprints). Layout stability across re-renders and any write that leaves the
    scope's vectors unchanged comes from ``_COORDS_CACHE`` instead. PCA stays seed-free and
    deterministic by construction; t-SNE keeps its fixed seed (sklearn's Barnes-Hut gains nothing
    from threads).
    """
    # Content-addressed key: ids + vector bytes + only the params the chosen method actually
    # reads (so e.g. nudging the tsne-only perplexity slider while in umap mode is a cache hit,
    # not a refit that scrambles the layout). blake2b makes cross-scope collisions a non-issue.
    cache_key = _coords_cache_key(
        X, db_path=db_path, ids=ids, method=method, n_neighbors=n_neighbors,
        min_dist=min_dist, perplexity=perplexity, pca_x=pca_x, pca_y=pca_y,
    )
    with _COORDS_LOCK:
        cached = _COORDS_CACHE.get(cache_key)
    if cached is not None:
        return cached

    used_method = "pca"
    coords: np.ndarray | None = None
    if method == "umap" and len(X) >= 5:
        try:
            import umap  # type: ignore

            reducer = umap.UMAP(
                n_components=2,
                n_neighbors=min(max(2, n_neighbors), len(X) - 1),
                min_dist=float(min_dist),
                metric="cosine",
                **_umap_speed_kwargs(len(X)),
            )
            with _UMAP_LOCK:  # numba workqueue is not threadsafe — never fit two at once
                coords = np.asarray(reducer.fit_transform(X), dtype=np.float64)
            used_method = "umap"
        except Exception as exc:
            if strict_umap:
                raise ValueError("UMAP 投射失败，请稍后重试") from exc
            coords = None  # other callers retain the documented fallback
    elif method == "tsne" and len(X) >= 10:
        try:
            from sklearn.decomposition import PCA
            from sklearn.manifold import TSNE

            # PCA-reduce first (standard t-SNE preconditioning) then embed.
            pre_dim = min(50, X.shape[1], len(X) - 1)
            with _UMAP_LOCK:  # serialize all heavy embeddings ops (numba/BLAS thread safety)
                reduced = PCA(n_components=pre_dim, random_state=42).fit_transform(X) if pre_dim >= 2 else X
                perp = min(max(5, perplexity), (len(X) - 1) // 3 or 5)
                tsne = TSNE(n_components=2, perplexity=perp, init="pca", random_state=42)
                coords = np.asarray(tsne.fit_transform(reduced), dtype=np.float64)
            used_method = "tsne"
        except Exception:
            coords = None  # any failure -> deterministic PCA fallback

    if coords is None:
        coords = _pca_components(X, pca_x=pca_x, pca_y=pca_y)
        used_method = "pca"

    # Normalize coords to [0, 1]^2 for a stable scatter viewport.
    lo = coords.min(axis=0)
    span = coords.max(axis=0) - lo
    norm_coords = (coords - lo) / (span + 1e-9)

    # Cache only when the requested reducer actually ran: a PCA fallback is ~free to recompute,
    # and caching it under the umap/tsne key would pin a transient failure for the process life.
    if used_method == method:
        with _COORDS_LOCK:
            if len(_COORDS_CACHE) >= _COORDS_CACHE_MAX:
                _COORDS_CACHE.pop(next(iter(_COORDS_CACHE)))
            _COORDS_CACHE[cache_key] = (norm_coords, used_method)
    return norm_coords, used_method


def warm_projection_engine() -> threading.Thread:
    """Pre-compile the UMAP/numba stack in a background daemon thread.

    A cold process pays ~2s of ``import umap`` plus several seconds of numba JIT on the first
    projection request; fitting two throwaway datasets — one under umap's 4096-point exact-kNN
    cutoff and one on the forced NN-descent path — compiles both code paths up front. Best-effort:
    any failure is swallowed (a real request would then fall back to PCA anyway).
    """

    def _warm() -> None:
        try:
            import umap  # type: ignore

            rng = np.random.default_rng(0)
            # Take the lock once per fit, not across both: a real projection request that
            # arrives mid-warmup can interleave instead of queueing behind the whole warmup.
            with _UMAP_LOCK:
                umap.UMAP(n_components=2, n_neighbors=5, metric="cosine").fit_transform(
                    rng.random((64, 8), dtype=np.float32)
                )
            with _UMAP_LOCK:
                umap.UMAP(
                    n_components=2,
                    n_neighbors=5,
                    metric="cosine",
                    force_approximation_algorithm=True,
                    n_epochs=200,
                ).fit_transform(rng.random((1100, 8), dtype=np.float32))
        except Exception:
            pass

    thread = threading.Thread(target=_warm, name="umap-warmup", daemon=True)
    thread.start()
    return thread


def embedding_projection(
    *,
    config: AppConfig,
    session_id: str | None = None,
    day: str | None = None,
    method: str = "umap",
) -> dict:
    """Project stored CAM++ voiceprints in a scope down to 2D points for a scatter "voiceprint map".

    Returns ``{"points": [...], "method": <"umap"|"pca">, "n": <count>}`` where each point carries
    its ``segment_id``, normalized ``x``/``y`` in ``[0, 1]``, ``speaker``, person attribution
    (``person_id``/``person_label``, null when unlabeled) and a truncated ``text`` preview.

    UMAP (cosine metric, unseeded/parallel — see ``_fit_coords_2d``) gives the best cluster
    separation but needs >=5 points; PCA (numpy SVD on centered, L2-normalized vectors) is the
    deterministic fallback for small/instant cases and on any UMAP import/runtime failure.
    Results are memoized (payloads per scope, fitted coordinates per vector set).
    """
    scope_ids = scoped_embedding_segment_ids(config=config, session_id=session_id, day=day)
    cache_key = (str(config.database_path), session_id, day, method, len(scope_ids))
    cached = _PROJECTION_CACHE.get(cache_key)
    if cached is not None:
        return cached

    if not scope_ids:
        result = {"points": [], "method": method, "n": 0}
        _PROJECTION_CACHE[cache_key] = result
        return result

    embeddings = get_embeddings(config=config, segment_ids=scope_ids)
    # Keep only ids that actually have a vector, preserving the deterministic scope order.
    ids = [sid for sid in scope_ids if sid in embeddings]
    if not ids:
        result = {"points": [], "method": method, "n": 0}
        _PROJECTION_CACHE[cache_key] = result
        return result

    X = _unit_matrix(ids, embeddings)
    norm_coords, used_method = _fit_coords_2d(X, db_path=str(config.database_path), ids=ids, method=method)

    metadata = _projection_metadata(config=config, segment_ids=ids)
    points = []
    for sid, (x, y) in zip(ids, norm_coords):
        meta = metadata.get(sid, {})
        points.append(
            {
                "segment_id": sid,
                "x": round(float(x), 4),
                "y": round(float(y), 4),
                "speaker": meta.get("speaker"),
                "person_id": meta.get("person_id"),
                "person_label": meta.get("person_label"),
                "text": meta.get("text"),
            }
        )

    result = {"points": points, "method": used_method, "n": len(points)}
    _PROJECTION_CACHE[cache_key] = result
    return result


def project_embeddings(
    *,
    config: AppConfig,
    session_ids: list[str] | None = None,
    days: list[str] | None = None,
    method: str = "umap",
    n_neighbors: int = 15,
    min_dist: float = 0.1,
    pca_x: int = 0,
    pca_y: int = 1,
    perplexity: int = 30,
    max_points: int = 0,
    hard_limit: int | None = None,
    strict_umap: bool = False,
    fit_coords: Callable[..., tuple[np.ndarray, str]] | None = None,
) -> dict:
    """Project stored CAM++ voiceprints across MULTIPLE sessions/days to 2D, tunable + responsive.

    The scope is the union (dedup, order-preserving) of active, embedded segments across every
    ``session_ids`` entry PLUS every ``days`` entry. Over ``max_points`` segments are evenly
    subsampled (deterministic stride) so UMAP/t-SNE stay responsive; ``capped``/``total_in_scope``
    report this. ``method`` is ``"pca"`` (deterministic, selectable components ``pca_x``/``pca_y``),
    ``"umap"`` (needs >=5 points; tunable ``n_neighbors``/``min_dist``) or ``"tsne"`` (needs >=10;
    tunable ``perplexity``); umap/tsne fall back to PCA below their minimum or on any failure. Each
    point carries its ``session_id`` so the UI can color/compare by session. Results are memoized.
    """
    session_ids = list(session_ids or [])
    days = list(days or [])

    # Union of active, embedded segment ids across all sessions + days, dedup (order-preserving).
    scope_ids: list[str] = []
    seen: set[str] = set()
    for session_id in session_ids:
        for sid in scoped_embedding_segment_ids(config=config, session_id=session_id):
            if sid not in seen:
                seen.add(sid)
                scope_ids.append(sid)
    for day in days:
        for sid in scoped_embedding_segment_ids(config=config, day=day):
            if sid not in seen:
                seen.add(sid)
                scope_ids.append(sid)

    total_in_scope = len(scope_ids)

    if hard_limit is not None and total_in_scope > hard_limit:
        raise ValueError(f"投射范围有 {total_in_scope} 段，超过上限 {hard_limit} 段；请缩小范围")

    # Evenly subsample (deterministic stride) when the scope exceeds the cap, so heavy reducers
    # stay responsive and the result is consistent across methods/calls.
    capped = False
    if max_points > 0 and total_in_scope > max_points:
        stride = total_in_scope / float(max_points)
        scope_ids = [scope_ids[int(i * stride)] for i in range(max_points)]
        capped = True

    cache_key = (
        str(config.database_path),
        tuple(sorted(session_ids)),
        tuple(sorted(days)),
        method,
        n_neighbors,
        min_dist,
        pca_x,
        pca_y,
        perplexity,
        max_points,
        strict_umap,
        total_in_scope,
    )
    cached = _MULTI_PROJECTION_CACHE.get(cache_key)
    if cached is not None:
        cached_projection_id = cached.get("projection_id")
        if cached_projection_id is None:
            return cached
        with _COORDS_LOCK:
            snapshot_available = cached_projection_id in _PROJECTION_SNAPSHOTS
        if snapshot_available:
            return cached
        # The bounded snapshot cache may evict an old layout before the result cache. Refit (normally
        # a cheap coordinate-cache hit) so the UI never receives a projection_id it cannot correct.
        _MULTI_PROJECTION_CACHE.pop(cache_key, None)

    if not scope_ids:
        result = {"points": [], "method": method, "n": 0, "capped": False}
        _MULTI_PROJECTION_CACHE[cache_key] = result
        return result

    embeddings = get_embeddings(config=config, segment_ids=scope_ids)
    ids = [sid for sid in scope_ids if sid in embeddings]
    if strict_umap and method == "umap":
        if len(ids) != len(scope_ids):
            raise ValueError("声纹数据已变化，请重新选择范围")
        if len(ids) < 5:
            raise ValueError("UMAP 至少需要 5 段已提取声纹")
        dims = {embeddings[sid].shape for sid in ids}
        if len(dims) != 1 or any(not np.all(np.isfinite(embeddings[sid])) or not np.any(embeddings[sid]) for sid in ids):
            raise ValueError("范围内存在不可用的声纹，请检查后重试")
    if not ids:
        result = {"points": [], "method": method, "n": 0, "capped": False}
        _MULTI_PROJECTION_CACHE[cache_key] = result
        return result

    X = _unit_matrix(ids, embeddings)
    norm_coords, used_method = (fit_coords or _fit_coords_2d)(
        X,
        db_path=str(config.database_path),
        ids=ids,
        method=method,
        n_neighbors=n_neighbors,
        min_dist=min_dist,
        perplexity=perplexity,
        pca_x=pca_x,
        pca_y=pca_y,
        strict_umap=strict_umap,
    )
    if strict_umap and method == "umap" and used_method != "umap":
        raise ValueError("UMAP 投射失败，请稍后重试")

    metadata = _projection_metadata(config=config, segment_ids=ids)
    display_coords = np.round(np.asarray(norm_coords, dtype=np.float64), 4)
    points = []
    for sid, (x, y) in zip(ids, display_coords):
        meta = metadata.get(sid, {})
        points.append(
            {
                "segment_id": sid,
                "x": round(float(x), 4),
                "y": round(float(y), 4),
                "speaker": meta.get("speaker"),
                "person_id": meta.get("person_id"),
                "person_label": meta.get("person_label"),
                "text": meta.get("text"),
                "session_id": meta.get("session_id"),
            }
        )

    # A projection id is an opaque one-time generation id, not a content hash. Reusing the same id
    # after an attribution write could let an old browser view accidentally address a new snapshot.
    projection_id = f"proj_{secrets.token_hex(12)}"
    snapshot_attributions = _segment_override_attributions(config=config, segment_ids=ids)
    snapshot = {
        "database_path": str(config.database_path),
        "segment_ids": tuple(ids),
        "coords": display_coords.copy(),
        "total_in_scope": total_in_scope,
        "session_ids": tuple(session_ids),
        "days": tuple(days),
        "max_points": max_points,
        "embedding_token": _embedding_token(segment_ids=ids, embeddings=embeddings),
        "attributions": snapshot_attributions,
        "attribution_token": _correction_state_token(
            segment_ids=ids,
            attributions=snapshot_attributions,
            negative={},
        ),
    }
    with _COORDS_LOCK:
        _PROJECTION_SNAPSHOTS[projection_id] = snapshot
        while len(_PROJECTION_SNAPSHOTS) > _PROJECTION_SNAPSHOTS_MAX:
            _PROJECTION_SNAPSHOTS.pop(next(iter(_PROJECTION_SNAPSHOTS)))

    result = {
        "points": points,
        "method": used_method,
        "n": len(points),
        "capped": capped,
        "total_in_scope": total_in_scope,
        "projection_id": projection_id,
    }
    _MULTI_PROJECTION_CACHE[cache_key] = result
    return result


def _pca_components(X: np.ndarray, *, pca_x: int, pca_y: int) -> np.ndarray:
    """Two selectable principal-component coordinates (columns ``pca_x``, ``pca_y``) via SVD.

    Indices are clamped into the available component range; if both resolve to the same axis,
    ``pca_y`` is bumped to a distinct one so the two output axes never collapse onto each other.
    """
    centered = X - X.mean(axis=0, keepdims=True)
    _u, _s, vt = np.linalg.svd(centered, full_matrices=False)
    n_components = vt.shape[0]
    ax = max(0, min(int(pca_x), n_components - 1))
    ay = max(0, min(int(pca_y), n_components - 1))
    if ay == ax and n_components >= 2:
        ay = ax + 1 if ax + 1 < n_components else ax - 1
    components = vt[[ax, ay]] if n_components >= 2 else vt[[ax]]
    coords = centered @ components.T
    if coords.shape[1] < 2:  # degenerate (single component): pad the missing axis.
        coords = np.hstack([coords, np.zeros((coords.shape[0], 2 - coords.shape[1]))])
    return coords


def _projection_metadata(*, config: AppConfig, segment_ids: list[str]) -> dict[str, dict]:
    """Per-segment {speaker, text(truncated), person_id, person_label, session_id} in one chunked query."""
    result: dict[str, dict] = {}
    conn = connect(config.database_path)
    try:
        initialize(conn)
        for start in range(0, len(segment_ids), _SQL_CHUNK):
            chunk = segment_ids[start : start + _SQL_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            rows = fetch_all(
                conn,
                f"""
                select
                  ts.segment_id,
                  ts.speaker,
                  ts.text,
                  ts.session_id,
                  override.person_id as person_id,
                  override.person_label as person_label
                from transcript_segments ts
                left join segment_person_overrides override on override.segment_id = ts.segment_id
                where ts.segment_id in ({placeholders})
                """,
                tuple(chunk),
            )
            for row in rows:
                text = row["text"]
                if text is not None and len(text) > 60:
                    text = text[:60]
                result[str(row["segment_id"])] = {
                    "speaker": row["speaker"],
                    "text": text,
                    "person_id": row["person_id"],
                    "person_label": row["person_label"],
                    "session_id": row["session_id"],
                }
    finally:
        conn.close()
    return result


def _normalize(vector: np.ndarray) -> np.ndarray:
    array = np.asarray(vector, dtype=np.float64)
    norm = float(np.linalg.norm(array))
    if norm == 0.0:
        return array
    return array / norm


def ensure_person(*, config: AppConfig, display_name: str, person_type: str = "contact", reuse_existing: bool = True) -> str:
    """Return the existing person with ``display_name``, or create one and return its id.

    Internal category creation is idempotent. User-facing new-person flows pass
    ``reuse_existing=False`` so an existing name is rejected rather than silently reused.
    """
    from personal_context_node.person_names import create_person_record

    result = create_person_record(config=config, display_name=display_name, person_type=person_type, reuse_existing=reuse_existing)
    return str(result["person_id"])


def _non_speaker_person_ids(*, config: AppConfig) -> set[str]:
    """Ids of persons that are NOT real voiceprint identities (噪音/多人 and 未知声音 placeholders)."""
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(conn, "select person_id from persons where person_type in ('non_speaker', 'unknown_voice')")
    finally:
        conn.close()
    return {str(row["person_id"]) for row in rows}


def clean_poisoned_voiceprints(*, config: AppConfig) -> dict[str, int]:
    """Remove unknown_voice centroids and automatic voiceprint attributions to unknown_voice.

    Strictly preserves ALL manual/reviewed human labels; removes only bogus centroids
    for `unknown_voice` placeholders and `source='voiceprint'` guesses pointing at them.
    """
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        unknown_ids = [
            str(r["person_id"])
            for r in fetch_all(conn, "select person_id from persons where person_type = 'unknown_voice'")
        ]
        if not unknown_ids:
            conn.commit()
            return {"unknown_voice_persons": 0, "deleted_centroids": 0, "deleted_voiceprint_overrides": 0}
        placeholders = ", ".join("?" for _ in unknown_ids)
        cur_vp = conn.execute(
            f"delete from person_voiceprints where person_id in ({placeholders})",
            tuple(unknown_ids),
        )
        cur_ov = conn.execute(
            f"delete from segment_person_overrides where source = 'voiceprint' and person_id in ({placeholders})",
            tuple(unknown_ids),
        )
        conn.commit()
    finally:
        conn.close()
    clear_projection_results_cache()
    return {
        "unknown_voice_persons": len(unknown_ids),
        "deleted_centroids": int(cur_vp.rowcount),
        "deleted_voiceprint_overrides": int(cur_ov.rowcount),
    }


def _person_labels(*, config: AppConfig, person_ids: list[str]) -> dict[str, str]:
    if not person_ids:
        return {}
    placeholders = ", ".join("?" for _ in person_ids)
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(
            conn,
            f"select person_id, display_name from persons where person_id in ({placeholders})",
            tuple(person_ids),
        )
    finally:
        conn.close()
    return {str(row["person_id"]): str(row["display_name"]) for row in rows}


# Batching guardrail: funasr zero-pads a variable-length batch at the fbank-FRAME level and
# CAM++ has no length masking, so ANY padding corrupts the voiceprint — measured on real
# production slices, even duration ratios <= 1.25 within a bucket degraded cosine(solo vs
# batched same audio) to as low as 0.71 (downstream identify thresholds sit near 0.5, and the
# tens of thousands of stored embeddings were all computed solo). The ONLY safe grouping is
# zero padding at all: segments whose fbank frame counts are exactly equal batch to results
# bit-identical to solo inference (measured cosine 1.000000), and on real data ~94% of segments
# share their frame count with at least one sibling, ~80% are in groups of 4+.
#
# Kaldi fbank (25ms window / 10ms shift, snip_edges) at 16kHz gives
#   frames = 1 + (duration_ms - 25) // 10        for duration_ms >= 25
# which is exact for the 48k/16k sources this pipeline ingests (16000 samples/s divides both).


def _fbank_frame_key(duration_ms: int) -> int:
    """Bucket key: the exact Kaldi fbank frame count for a clip of ``duration_ms``.

    Sub-25ms clips (shorter than one fbank window) key on their negative exact millisecond
    length instead — equal length still means an identical, padding-free batch, and the
    negative range can never collide with a real frame count (which is >= 1).
    """
    duration = int(duration_ms)
    if duration < 25:
        return -duration - 1
    return 1 + (duration - 25) // 10


def _bucket_by_duration(
    items: list[tuple[str, str, int]],
    *,
    max_batch_size: int = 32,
) -> list[list[tuple[str, str]]]:
    """Group ``(segment_id, audio_path, duration_ms)`` into ZERO-PADDING buckets.

    Only segments with the exact same fbank frame count (see ``_fbank_frame_key``) share a
    bucket, capped at ``max_batch_size``; everything else rides a smaller (possibly singleton)
    bucket, which is exactly solo inference. Buckets come out in ascending frame-count order,
    items in their incoming (pending) order within a bucket — fully deterministic.
    """
    if not items:
        return []
    groups: dict[int, list[tuple[str, str]]] = {}
    for segment_id, path, duration_ms in items:
        groups.setdefault(_fbank_frame_key(int(duration_ms)), []).append((segment_id, path))
    size = max(1, int(max_batch_size))
    buckets: list[list[tuple[str, str]]] = []
    for key in sorted(groups):
        group = groups[key]
        for start in range(0, len(group), size):
            buckets.append(group[start : start + size])
    return buckets


def _run_embed_batched(
    *,
    config: AppConfig,
    embed_batch_fn: Callable[[list[tuple[str, str]]], list[dict]],
    pending: list[str],
    model: str,
    batch_size: int,
    tick: Callable[[], None],
) -> dict:
    """Batched embedding sub-pass over ``pending``: bulk path resolve -> duration buckets ->
    one ``embed_batch_fn`` wire round-trip per bucket -> bulk write per bucket.

    Per-item skip/fail semantics mirror the serial loop: a segment with no resolvable audio is
    "skipped" (kept pending); a per-item error entry or non-finite vector is "failed"; a whole
    bucket whose wire call raises (timeout/protocol poisoning — the adapter already killed the
    server) fails ONLY that bucket and the pass continues. ``tick`` fires once per segment.
    """
    # Lazy import: transcription.py pulls in heavier deps and may import this module transitively.
    from personal_context_node.transcription import bulk_segment_audio_info

    info = bulk_segment_audio_info(config=config, segment_ids=pending)
    embedded = 0
    failed = 0
    skipped = 0
    items: list[tuple[str, str, int]] = []
    for segment_id in pending:
        entry = info.get(segment_id)
        if entry is None:
            skipped += 1
            tick()
        else:
            items.append((segment_id, str(entry[0]), int(entry[1])))

    for bucket in _bucket_by_duration(items, max_batch_size=batch_size):
        try:
            results = embed_batch_fn(bucket)
        except Exception:
            failed += len(bucket)
            for _ in bucket:
                tick()
            continue
        writes: list[tuple[str, Sequence[float]]] = []
        for (segment_id, _path), result in zip(bucket, results):
            vector = result.get("embedding") if isinstance(result, dict) else None
            if vector is None or not np.all(np.isfinite(np.asarray(vector, dtype=np.float32))):
                failed += 1
            else:
                writes.append((segment_id, vector))
            tick()
        if writes:
            embedded += put_embeddings_bulk(config=config, items=writes, model=model)
    return {"embedded": embedded, "skipped_missing_audio": skipped, "failed": failed, "total": len(pending)}


def extract_pending_embeddings(
    *,
    config: AppConfig,
    embed_fn: Callable[[str], list[float]],
    embed_batch_fn: Callable[[list[tuple[str, str]]], list[dict]] | None = None,
    session_id: str | None = None,
    day: str | None = None,
    audio_file_id: str | None = None,
    model: str = "cam++",
    batch_size: int = 32,
    progress: Callable[[int, int], None] | None = None,
    min_duration_ms: int = 0,
) -> dict:
    """Embed every pending transcript segment over its existing audio slice.

    ``embed_fn`` takes an audio file path (str) and returns the embedding vector; the heavy
    CAM++ model is injected here so this orchestration stays model-free (and test-stubbable).
    Segments whose audio slice is unavailable are skipped (kept pending) and counted separately.

    When ``embed_batch_fn`` is provided (see ``PersistentCommandEmbedAdapter.embed_batch``) the
    pass runs the duration-bucketed BATCHED path instead of the per-segment serial loop — same
    counters, same return shape, ~7x faster on real hardware. Omitted (the default), behavior is
    exactly the historical serial loop.
    """
    pending = pending_embedding_segment_ids(
        config=config, session_id=session_id, day=day, audio_file_id=audio_file_id
    )
    if min_duration_ms > 0:
        # Sub-frame acknowledgments cannot produce a meaningful voiceprint. The batch
        # path retains their text/audio and evaluates them under its ambiguity budget.
        conn = connect(config.database_path)
        try:
            eligible = {r[0] for r in conn.execute(
                "select segment_id from transcript_segments where is_active=1 and end_ms-start_ms>=?",
                (min_duration_ms,),
            )}
            pending = [sid for sid in pending if sid in eligible]
        finally:
            conn.close()

    if embed_batch_fn is not None:
        total = len(pending)
        done = 0

        def _tick() -> None:
            nonlocal done
            done += 1
            if progress is not None:
                progress(done, total)

        result = _run_embed_batched(
            config=config, embed_batch_fn=embed_batch_fn, pending=pending,
            model=model, batch_size=batch_size, tick=_tick,
        )
        if result["embedded"]:
            clear_projection_results_cache()  # new voiceprints -> payloads refresh; coords self-invalidate
        return result

    # Lazy import: transcription.py pulls in heavier deps and may import this module transitively.
    from personal_context_node.transcription import segment_audio_path
    total = len(pending)
    embedded = 0
    skipped = 0
    failed = 0
    done = 0
    batch: list[tuple[str, Sequence[float]]] = []

    def flush() -> None:
        nonlocal embedded
        if batch:
            embedded += put_embeddings_bulk(config=config, items=batch, model=model)
            batch.clear()

    try:
        for segment_id in pending:
            path = segment_audio_path(config=config, segment_id=segment_id)
            if path is None:
                skipped += 1
            else:
                # One bad segment (corrupt slice, daemon error payload, decode failure) must NOT
                # abort the whole pass — the resident wrapper survives it, so count and continue.
                try:
                    vector = embed_fn(str(path))
                except Exception:
                    failed += 1
                else:
                    if not np.all(np.isfinite(np.asarray(vector, dtype=np.float32))):
                        failed += 1
                        continue
                    batch.append((segment_id, vector))
                    if len(batch) >= batch_size:
                        flush()
            done += 1
            if progress is not None:
                progress(done, total)
    finally:
        # Flush whatever was buffered even if an unexpected error escaped the loop.
        flush()
    if embedded:
        clear_projection_results_cache()  # new voiceprints -> payloads refresh; coords self-invalidate
    return {"embedded": embedded, "skipped_missing_audio": skipped, "failed": failed, "total": total}


def extract_pending_embeddings_and_emotions(
    *,
    config: AppConfig,
    embed_fn: Callable[[str], list[float]],
    classify_fn: Callable[[str], dict],
    embed_batch_fn: Callable[[list[tuple[str, str]]], list[dict]] | None = None,
    classify_batch_fn: Callable[[list[tuple[str, str]]], list[dict]] | None = None,
    session_id: str | None = None,
    day: str | None = None,
    audio_file_id: str | None = None,
    embed_model: str = "cam++",
    emotion_model: str | None = None,
    batch_size: int = 32,
    progress: Callable[[int, int], None] | None = None,
) -> dict:
    """Embed AND classify-emotion every pending segment in one pass over its audio slice.

    Combines ``extract_pending_embeddings`` and ``segment_emotions.extract_pending_emotions``:
    the pending scope is the UNION of "missing embedding" and "missing emotion" segments, and each
    segment's audio path is resolved via ``segment_audio_path`` exactly ONCE regardless of how many
    of the two artifacts it is missing — then fed to whichever of ``embed_fn``/``classify_fn``
    applies. This halves the audio-path resolution and (when both are pending) the file I/O
    compared to running the two extractions back to back.

    Per artifact, the skip/fail/write semantics exactly mirror the standalone functions:
    - a segment with no resolvable audio path is "skipped" for whichever artifact it lacks (kept
      pending), counted in that artifact's ``skipped_missing_audio``;
    - one bad ``embed_fn``/``classify_fn`` call (or a non-finite embedding) is caught, counted as
      "failed" for that artifact ONLY, and does not affect the other artifact or abort the pass;
    - each artifact is upserted via its own bulk writer in batches of ``batch_size`` (independent
      batching per artifact, since one may have fewer pending than the other in this run).

    Returns ``{"embedding": {...as extract_pending_embeddings...}, "emotion": {...as
    extract_pending_emotions...}}``. ``progress(done, total)`` reports over the UNION size (one
    segment fully processed for whichever artifacts it needed = one "done" tick), so a caller
    driving a single progress bar for the combined pass sees an accurate total.

    When BOTH ``embed_batch_fn`` and ``classify_batch_fn`` are provided, the two artifacts run
    sequentially to avoid overlapping model activation peaks, with the
    batched per-artifact passes. Progress then ticks once per ARTIFACT operation — ``total`` is
    ``len(pending embeddings) + len(pending emotions)`` — still monotonic and ending at total,
    so any fraction-style progress consumer keeps working.
    """
    # Lazy import: transcription.py pulls in heavier deps and may import this module transitively.
    from personal_context_node.segment_emotions import (
        _MODEL as _EMOTION_MODEL,
        _run_classify_batched,
        pending_emotion_segment_ids,
        put_emotions_bulk,
    )
    from personal_context_node.transcription import segment_audio_path

    if emotion_model is None:
        emotion_model = _EMOTION_MODEL

    if embed_batch_fn is not None and classify_batch_fn is not None:
        pending_embed = pending_embedding_segment_ids(
            config=config, session_id=session_id, day=day, audio_file_id=audio_file_id
        )
        pending_emotion = pending_emotion_segment_ids(
            config=config, session_id=session_id, day=day, audio_file_id=audio_file_id
        )
        combined_total = len(pending_embed) + len(pending_emotion)
        tick_lock = threading.Lock()
        ticks = 0

        def _tick() -> None:
            nonlocal ticks
            with tick_lock:
                ticks += 1
                done_now = ticks
            if progress is not None:
                progress(done_now, combined_total)

        results: dict[str, dict] = {}
        errors: list[BaseException] = []

        def _embed_pass() -> None:
            try:
                results["embedding"] = _run_embed_batched(
                    config=config, embed_batch_fn=embed_batch_fn, pending=pending_embed,
                    model=embed_model, batch_size=batch_size, tick=_tick,
                )
            except BaseException as exc:  # surfaced after join — a thread must not die silently
                errors.append(exc)

        def _emotion_pass() -> None:
            try:
                results["emotion"] = _run_classify_batched(
                    config=config, classify_batch_fn=classify_batch_fn, pending=pending_emotion,
                    model=emotion_model, batch_size=batch_size, tick=_tick,
                )
            except BaseException as exc:
                errors.append(exc)

        _embed_pass()
        _emotion_pass()
        if errors:
            raise errors[0]
        if results.get("embedding", {}).get("embedded"):
            clear_projection_results_cache()  # new voiceprints -> payloads refresh; coords self-invalidate
        return {"embedding": results["embedding"], "emotion": results["emotion"]}

    pending_embed_ids = set(
        pending_embedding_segment_ids(config=config, session_id=session_id, day=day, audio_file_id=audio_file_id)
    )
    pending_emotion_ids = set(
        pending_emotion_segment_ids(config=config, session_id=session_id, day=day, audio_file_id=audio_file_id)
    )
    union_ids = sorted(pending_embed_ids | pending_emotion_ids)
    total = len(union_ids)

    embedded = 0
    embed_skipped = 0
    embed_failed = 0
    emoted = 0
    emotion_skipped = 0
    emotion_failed = 0
    done = 0

    embed_batch: list[tuple[str, Sequence[float]]] = []
    emotion_batch: list[tuple[str, dict]] = []

    def flush_embed() -> None:
        nonlocal embedded
        if embed_batch:
            embedded += put_embeddings_bulk(config=config, items=embed_batch, model=embed_model)
            embed_batch.clear()

    def flush_emotion() -> None:
        nonlocal emoted
        if emotion_batch:
            emoted += put_emotions_bulk(config=config, items=emotion_batch, model=emotion_model)
            emotion_batch.clear()

    try:
        for segment_id in union_ids:
            needs_embed = segment_id in pending_embed_ids
            needs_emotion = segment_id in pending_emotion_ids

            # Resolve the audio path exactly once, regardless of how many artifacts are pending.
            path = segment_audio_path(config=config, segment_id=segment_id)

            if needs_embed:
                if path is None:
                    embed_skipped += 1
                else:
                    try:
                        vector = embed_fn(str(path))
                    except Exception:
                        embed_failed += 1
                    else:
                        if not np.all(np.isfinite(np.asarray(vector, dtype=np.float32))):
                            embed_failed += 1
                        else:
                            embed_batch.append((segment_id, vector))
                            if len(embed_batch) >= batch_size:
                                flush_embed()

            if needs_emotion:
                if path is None:
                    emotion_skipped += 1
                else:
                    try:
                        emotion = classify_fn(str(path))
                    except Exception:
                        emotion_failed += 1
                    else:
                        emotion_batch.append((segment_id, emotion))
                        if len(emotion_batch) >= batch_size:
                            flush_emotion()

            done += 1
            if progress is not None:
                progress(done, total)
    finally:
        # Flush whatever was buffered even if an unexpected error escaped the loop.
        flush_embed()
        flush_emotion()

    if embedded:
        clear_projection_results_cache()  # new voiceprints -> payloads refresh; coords self-invalidate

    return {
        "embedding": {
            "embedded": embedded,
            "skipped_missing_audio": embed_skipped,
            "failed": embed_failed,
            "total": len(pending_embed_ids),
        },
        "emotion": {
            "emoted": emoted,
            "skipped_missing_audio": emotion_skipped,
            "failed": emotion_failed,
            "total": len(pending_emotion_ids),
        },
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _merge_centered_clusters(
    X_centered: np.ndarray,
    labels: np.ndarray,
    *,
    merge_cos: float = 0.60,
) -> np.ndarray:
    """Greedily merge HDBSCAN sub-clusters whose 192D centered centroids exceed ``merge_cos``.

    Recomputes the merged centroid after every merge so transitive chaining cannot occur.
    """
    out = np.asarray(labels, dtype=np.int64).copy()
    unique_labels = sorted(int(c) for c in set(out.tolist()) if c >= 0)
    if len(unique_labels) <= 1 or merge_cos >= 1.0:
        return out

    members: dict[int, list[int]] = {c: np.flatnonzero(out == c).tolist() for c in unique_labels}
    centroids: dict[int, np.ndarray] = {c: _normalize(X_centered[idxs].mean(axis=0)) for c, idxs in members.items()}

    while len(members) > 1:
        keys = sorted(members.keys())
        mat = np.vstack([centroids[k] for k in keys])
        sim = mat @ mat.T
        np.fill_diagonal(sim, -2.0)
        flat_best = int(np.argmax(sim))
        i, j = divmod(flat_best, len(keys))
        if float(sim[i, j]) < merge_cos:
            break
        ki, kj = keys[i], keys[j]
        keep_k, drop_k = (ki, kj) if len(members[ki]) >= len(members[kj]) else (kj, ki)
        members[keep_k].extend(members.pop(drop_k))
        centroids.pop(drop_k)
        centroids[keep_k] = _normalize(X_centered[members[keep_k]].mean(axis=0))

    final = np.full(len(out), -1, dtype=np.int64)
    for new_id, (_, idxs) in enumerate(sorted(members.items(), key=lambda kv: -len(kv[1]))):
        final[idxs] = new_id
    return final


def cluster_voiceprints(
    *,
    config: AppConfig,
    min_cluster_size: int = 15,
    scope_session_id: str | None = None,
    scope_day: str | None = None,
    model: str = "cam++",
) -> dict:
    """Session-centered duration-core speaker clustering (C10 pipeline).

    Steps:
      1. Partial session centering (alpha=0.5) removes room/mic coloration without collapsing 1-speaker scopes.
      2. Duration-core selection (>= 800ms, non-empty text; falls back to all points on tiny scopes)
         runs deterministic UMAP-2D + HDBSCAN so short noisy blips cannot bridge distinct speakers.
      3. Greedy 192D centered-cosine merge (>= 0.60) reconnects drifted multi-lobe same-speaker clusters.
      4. Centered-kNN backfill assigns valid short segments back to their speaker while leaving
         low-similarity <500ms noise blips cleanly ``*_unassigned``.

    Overwrites ``transcript_segments.speaker_cluster_id`` with scope/version-specific vp_* ids;
    ``speaker = 'self'`` segments and original per-file ``speaker`` labels are preserved untouched.
    """
    from collections import Counter

    from sklearn.cluster import HDBSCAN

    conn = connect(config.database_path)
    try:
        initialize(conn)
        where = [
            "ts.is_active = 1",
            "ts.speaker != 'self'",
            "exists (select 1 from segment_embeddings se where se.segment_id = ts.segment_id)",
            "not exists ("
            "  select 1 from segment_person_overrides o"
            "  join persons p on p.person_id = o.person_id"
            "  where o.segment_id = ts.segment_id and p.person_type = 'non_speaker'"
            ")",
        ]
        params: list[object] = []
        join = ""
        if scope_session_id is not None:
            where.append("ts.session_id = ?")
            params.append(scope_session_id)
        if scope_day is not None:
            join = "join sessions s on s.session_id = ts.session_id"
            where.append("s.date_key = ?")
            params.append(scope_day)
        rows = fetch_all(
            conn,
            f"select ts.segment_id, ts.start_ms, ts.end_ms, ts.text from transcript_segments ts {join} where {' and '.join(where)} order by ts.segment_id",
            tuple(params),
        )
        raw_ids = [str(r["segment_id"]) for r in rows]
        meta_by_id = {
            str(r["segment_id"]): (
                max(0, int(r["end_ms"] or 0) - int(r["start_ms"] or 0)),
                str(r["text"] or ""),
            )
            for r in rows
        }
        embs = get_embeddings(config=config, segment_ids=raw_ids)
        ids = [i for i in raw_ids if i in embs]
        if len(ids) < max(min_cluster_size, 2):
            return {"clusters": 0, "assigned": 0, "unassigned": 0, "scope_segments": len(ids)}

        X_unit = _unit_matrix(ids, embs)
        alpha = config.identify_session_centering_alpha
        X_centered = _session_center_unit(X_unit, alpha=alpha)
        durs = [meta_by_id[i][0] for i in ids]
        texts = [meta_by_id[i][1] for i in ids]

        # Select duration-core segments so <800ms noise cannot bridge distinct speakers.
        core_min_ms = config.identify_cluster_core_min_ms
        core_idx = [
            idx
            for idx, (dur, txt) in enumerate(zip(durs, texts))
            if dur >= core_min_ms and (_stripped_content_len(txt) > 0 or not txt)
        ]
        if len(core_idx) < max(min_cluster_size, 2):
            core_idx = list(range(len(ids)))

        X_core = X_centered[core_idx]
        # Adapt neighborhood & cluster size only on very short sessions (< 3 * min_cluster_size)
        # so 15-44 segment 2-person chats still separate cleanly; real meetings (>= 45 core segs)
        # run with the exact benchmarked C10 parameters (n_neighbors=15, min_cluster_size=15).
        eff_mcs = min_cluster_size
        if len(X_core) < min_cluster_size * 3:
            eff_mcs = min(min_cluster_size, max(4, len(X_core) // 4))
        eff_neighbors = min(15, len(X_core) - 1)
        if len(X_core) < 45:
            eff_neighbors = min(eff_neighbors, max(3, len(X_core) // 3))

        space = X_core
        if len(X_core) >= 5:
            try:
                import umap  # type: ignore

                reducer = umap.UMAP(
                    n_components=min(2, len(X_core) - 2),
                    n_neighbors=eff_neighbors,
                    min_dist=0.05,
                    metric="cosine",
                    random_state=42,
                    **_umap_speed_kwargs(len(X_core)),
                )
                with _UMAP_LOCK:
                    space = np.asarray(reducer.fit_transform(X_core), dtype=np.float64)
            except Exception:
                space = X_core

        eff_min_samples = min(5, eff_mcs)
        core_labels = HDBSCAN(min_cluster_size=eff_mcs, min_samples=eff_min_samples, copy=True).fit_predict(space)

        # Single-speaker monologue safeguard: sklearn HDBSCAN defaults to allow_single_cluster=False,
        # which can label a single clean speaker as all -1. Detect a tight single voice cleanly.
        if int(np.max(core_labels)) < 0 and len(core_idx) >= min_cluster_size:
            raw_core = X_unit[core_idx]
            mu_raw = _normalize(raw_core.mean(axis=0))
            cos_to_mu = raw_core @ mu_raw
            if float(np.mean(cos_to_mu)) >= 0.65:
                core_labels = np.where(cos_to_mu >= 0.50, 0, -1).astype(np.int64)

        # Greedy 192D centered-cosine merge reconnects drifted multi-lobe same-speaker sub-clusters.
        core_labels = _merge_centered_clusters(
            X_core,
            core_labels,
            merge_cos=config.identify_cluster_merge_cos,
        )

        labels = np.full(len(ids), -1, dtype=np.int64)
        for pos, orig_idx in enumerate(core_idx):
            labels[orig_idx] = int(core_labels[pos])

        # Centered-kNN backfill for non-core short segments & HDBSCAN boundary points.
        clustered_idx = np.flatnonzero(labels >= 0)
        unassigned_idx = np.flatnonzero(labels < 0)
        if len(clustered_idx) > 0 and len(unassigned_idx) > 0:
            k_fill = min(7, len(clustered_idx))
            X_cl = X_centered[clustered_idx].astype(np.float32)
            cl_labels = labels[clustered_idx]
            X_un = X_centered[unassigned_idx].astype(np.float32)
            block = 512
            for offset in range(0, len(unassigned_idx), block):
                end = min(len(unassigned_idx), offset + block)
                sims = X_un[offset:end] @ X_cl.T
                if k_fill < len(clustered_idx):
                    top_idx = np.argpartition(-sims, k_fill - 1, axis=1)[:, :k_fill]
                else:
                    top_idx = np.tile(np.arange(len(clustered_idx)), (end - offset, 1))
                for r in range(end - offset):
                    orig_i = int(unassigned_idx[offset + r])
                    nbrs = top_idx[r]
                    nbr_sims = sims[r, nbrs]
                    nbr_labs = cl_labels[nbrs]
                    pos_mask = nbr_sims > 0.0
                    if not np.any(pos_mask):
                        continue
                    pos_sims = nbr_sims[pos_mask]
                    pos_labs = nbr_labs[pos_mask]
                    total_w = float(pos_sims.sum())
                    if total_w <= 0.0:
                        continue
                    best_lab = -1
                    best_w = -1.0
                    best_avg = 0.0
                    for lab in set(pos_labs.tolist()):
                        m = pos_labs == lab
                        w = float(pos_sims[m].sum())
                        if w > best_w:
                            best_w = w
                            best_lab = int(lab)
                            best_avg = float(pos_sims[m].mean())
                    share = best_w / total_w
                    is_tiny = durs[orig_i] < 500
                    cos_req = 0.50 if is_tiny else 0.45
                    share_req = 0.60 if is_tiny else 0.55
                    if best_lab >= 0 and best_avg >= cos_req and share >= share_req:
                        labels[orig_i] = best_lab

        counts = Counter(int(label) for label in labels if label >= 0)
        scope_token = hashlib.blake2b(digest_size=8)
        scope_token.update(f"c10:{scope_session_id}:{scope_day}:{model}:{min_cluster_size}".encode())
        scope_token.update("\0".join(ids).encode())
        scope_token.update(np.ascontiguousarray(X_unit).tobytes())
        prefix = f"vp_{scope_token.hexdigest()}_"
        vp_of = {label: f"{prefix}{rank + 1:03d}" for rank, (label, _) in enumerate(counts.most_common())}
        updates: list[tuple[str, str]] = []
        assigned = 0
        unassigned = 0
        for segment_id, label in zip(ids, labels):
            label = int(label)
            if label < 0:
                updates.append((prefix + "unassigned", segment_id))
                unassigned += 1
            else:
                updates.append((vp_of[label], segment_id))
                assigned += 1
        conn.executemany(
            "update transcript_segments set speaker_cluster_id = ? where segment_id = ?",
            updates,
        )
        conn.commit()
        return {"clusters": len(vp_of), "assigned": assigned, "unassigned": unassigned, "scope_segments": len(ids)}
    finally:
        conn.close()


# Pure filler / backchannel interjections (no semantic content) — repetitions and punctuation
# only. Deliberately conservative: 对/行/不是/OK carry meaning and are NOT included in _FILLER_RE.
_FILLER_RE = re.compile(
    r"^(?:[嗯啊呃哦哎唉呣呵哼哈噢诶喂]+|(?:uh|um|mm|hmm|mhm|oh|ah|eh|er|huh))[\s，。、？！!?,.~…\-]*$",
    re.IGNORECASE,
)
# Broader conversational backchannels used ONLY for high-purity diarizer-channel inheritance
# or strong same-session centroid attribution (never blindly discarded to noise if >= 500ms).
_BACKCHANNEL_RE = re.compile(
    r"^(?:[嗯啊呃哦哎唉呣呵哼哈噢诶喂对行好是的吧嘛呀呢啦]+|(?:yeah|yes|ok|okay|uh|um|mm|hmm|mhm|oh|ah|right|sure|yep|yup))[\s，。、？！!?,.~…\-]*$",
    re.IGNORECASE,
)
_PUNCT_WS_RE = re.compile(r"[\s，。、？！!?,.~…\-]+")


def _stripped_content_len(text: str) -> int:
    return len(_PUNCT_WS_RE.sub("", text or ""))


def resolve_short_unidentified_segments(
    *,
    config: AppConfig,
    session_id: str,
    exclude_person_ids: set[str] | None = None,
    short_ms: int = 800,
    backchannel_ms: int = 1500,
    noise_blip_ms: int = 500,
) -> dict[str, int]:
    """Resolve ultra-short & filler unidentified segments without inventing speakers or polluting centroids.

    CAM++ embeddings degrade on sub-second clips (e.g. 150–600ms "嗯/啊/对/对吧/yeah"), leaving a
    gray tail on the voiceprint map even when every real speaker in the session is already known.
    This reversible, `source='voiceprint'` pass handles them in three conservative tiers:

      A. **Pure diarizer-channel inheritance**: if a recording channel `(audio_file_id, speaker)`
         has >= 5 identified real segments with >= 90% purity for person P (and is NOT hiding an
         unlabeled substantive speaker), inherit P for short unassigned clips when acoustics do not
         contradict P (`sim_p >= 0.15` and no competing session speaker beats P by > 0.12).
      B. **Tight same-session centroid match**: for remaining short clips with a clear acoustic
         match to an already-identified speaker in this session (`sim >= 0.45`, margin >= 0.10).
      C. **Residual pure-filler / sub-500ms blip cleanup**: if at least one real speaker is already
         identified in the session and the clip's channel does NOT contain an unlabeled substantive
         speaker (`< 8` unassigned `>= 1000ms` non-filler segments), route pure vocal fillers
         (`嗯/啊/呃/uh/um` < 1500ms) and unidentifiable sub-500ms blips (<= 3 chars) to the
         `噪音/多人` (`non_speaker`) bucket as `source='voiceprint'` (reversible, never enrolled).
    """
    excluded = exclude_person_ids or set()
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(
            conn,
            """
            select ts.segment_id, ts.audio_file_id, ts.speaker, ts.start_ms, ts.end_ms, ts.text,
                   o.person_id, o.person_label, o.source, p.person_type, p.display_name
            from transcript_segments ts
            left join segment_person_overrides o on o.segment_id = ts.segment_id
            left join persons p on p.person_id = o.person_id
            where ts.session_id = ? and ts.is_active = 1
            """,
            (session_id,),
        )
    finally:
        conn.close()

    if not rows:
        return {"resolved": 0, "inherited": 0, "centroid_matched": 0, "marked_noise": 0, "remaining_unassigned": 0}

    all_ids = [str(r["segment_id"]) for r in rows]
    unassigned_rows = [r for r in rows if r["person_id"] is None]
    if not unassigned_rows:
        return {"resolved": 0, "inherited": 0, "centroid_matched": 0, "marked_noise": 0, "remaining_unassigned": 0}

    embeddings = get_embeddings(config=config, segment_ids=all_ids)
    negative = _negative_person_ids_by_segment(config=config, segment_ids=[str(r["segment_id"]) for r in unassigned_rows])

    # Build same-session real-speaker centroids (excluding absent / non_speaker / unknown_voice).
    vecs_by_person: dict[str, list[np.ndarray]] = {}
    label_by_person: dict[str, str] = {}
    channel_real: dict[tuple[str, str], dict[str, int]] = {}
    channel_total: dict[tuple[str, str], int] = {}
    channel_unid_substantive: dict[tuple[str, str], int] = {}

    for r in rows:
        af = str(r["audio_file_id"] or "")
        spk = str(r["speaker"] or "")
        ch = (af, spk)
        channel_total[ch] = channel_total.get(ch, 0) + 1
        pid = str(r["person_id"]) if r["person_id"] is not None else None
        ptype = str(r["person_type"] or "")
        dur = max(0, int(r["end_ms"]) - int(r["start_ms"]))
        text = str(r["text"] or "").strip()
        is_filler = bool(text) and _FILLER_RE.match(text) is not None

        if pid is not None and ptype in ("contact", "self") and pid not in excluded:
            label_by_person[pid] = str(r["display_name"] or r["person_label"] or pid)
            per_ch = channel_real.setdefault(ch, {})
            per_ch[pid] = per_ch.get(pid, 0) + 1
            vec = embeddings.get(str(r["segment_id"]))
            if vec is not None and np.all(np.isfinite(vec)):
                vecs_by_person.setdefault(pid, []).append(_normalize(vec).astype(np.float32))
        elif pid is None and dur >= 1000 and not is_filler:
            channel_unid_substantive[ch] = channel_unid_substantive.get(ch, 0) + 1

    # Require at least one identified real speaker in the session before resolving short clips.
    if not label_by_person:
        return {
            "resolved": 0,
            "inherited": 0,
            "centroid_matched": 0,
            "marked_noise": 0,
            "remaining_unassigned": len(unassigned_rows),
        }

    # Determine consistent embedding dim & normalized centroids for session speakers (>= 3 vectors).
    dims = [int(v.shape[0]) for vecs in vecs_by_person.values() for v in vecs]
    target_dim = max(set(dims), key=dims.count) if dims else 0
    centroids: dict[str, np.ndarray] = {}
    if target_dim > 0:
        for pid, vecs in vecs_by_person.items():
            matched = [v for v in vecs if int(v.shape[0]) == target_dim]
            if len(matched) >= 3:
                centroids[pid] = _normalize(np.mean(matched, axis=0)).astype(np.float32)

    # Identify pure diarizer channels (>= 5 real identified segments, >= 90% purity, not hiding a new speaker).
    pure_channel_owner: dict[tuple[str, str], str] = {}
    for ch, counts in channel_real.items():
        if not ch[1]:
            continue
        total_real = sum(counts.values())
        if total_real < 5:
            continue
        best_pid, best_cnt = max(counts.items(), key=lambda kv: kv[1])
        unid_sub = channel_unid_substantive.get(ch, 0)
        ch_tot = max(1, channel_total.get(ch, total_real))
        if best_cnt / float(total_real) >= 0.90 and unid_sub <= 5 and (unid_sub / float(ch_tot)) < 0.15:
            pure_channel_owner[ch] = best_pid

    writes: list[tuple[str, str, str]] = []  # (segment_id, person_id, person_label)
    noise_candidates: list[str] = []
    inherited = 0
    centroid_matched = 0

    for r in unassigned_rows:
        seg_id = str(r["segment_id"])
        af = str(r["audio_file_id"] or "")
        spk = str(r["speaker"] or "")
        ch = (af, spk)
        dur = max(0, int(r["end_ms"]) - int(r["start_ms"]))
        text = str(r["text"] or "").strip()
        stripped_len = _stripped_content_len(text)
        is_pure_filler = bool(text) and _FILLER_RE.match(text) is not None
        is_backchannel = bool(text) and _BACKCHANNEL_RE.match(text) is not None
        is_short_candidate = (dur < short_ms) or (dur < backchannel_ms and (is_backchannel or stripped_len <= 3))
        if not is_short_candidate:
            continue

        neg = negative.get(seg_id, set())
        vec = embeddings.get(seg_id)
        norm_vec = (
            _normalize(vec).astype(np.float32)
            if (vec is not None and target_dim > 0 and int(vec.shape[0]) == target_dim and np.all(np.isfinite(vec)))
            else None
        )
        sims = {pid: float(norm_vec @ c) for pid, c in centroids.items()} if norm_vec is not None and centroids else {}

        # Tier A: Pure diarizer-channel inheritance with acoustic contradiction guard.
        owner = pure_channel_owner.get(ch)
        if owner is not None and owner not in neg:
            acoustic_ok = True
            if sims and owner in sims:
                sim_owner = sims[owner]
                best_other = max((s for pid, s in sims.items() if pid != owner), default=-1.0)
                if sim_owner < 0.15 or (best_other - sim_owner) > 0.12:
                    acoustic_ok = False
            if acoustic_ok:
                writes.append((seg_id, owner, label_by_person[owner]))
                inherited += 1
                continue

        # Tier B: Strong same-session centroid match for short segments.
        if sims:
            allowed_sims = sorted(((pid, s) for pid, s in sims.items() if pid not in neg), key=lambda kv: -kv[1])
            if allowed_sims:
                top_pid, top_sim = allowed_sims[0]
                second_sim = allowed_sims[1][1] if len(allowed_sims) > 1 else 0.0
                if top_sim >= 0.45 and (top_sim - second_sim) >= 0.10:
                    writes.append((seg_id, top_pid, label_by_person[top_pid]))
                    centroid_matched += 1
                    continue

        # Tier C: Pure vocal filler or sub-500ms unidentifiable blip (never steal from an unlabeled real speaker).
        has_unlabeled_speaker = channel_unid_substantive.get(ch, 0) >= 8
        if not has_unlabeled_speaker and (
            (is_pure_filler and dur < backchannel_ms) or (dur < noise_blip_ms and stripped_len <= 3)
        ):
            noise_candidates.append(seg_id)

    marked_noise = 0
    if writes or noise_candidates:
        now = _now()
        noise_pid: str | None = None
        noise_label = "噪音/多人"
        if noise_candidates:
            conn_check = connect(config.database_path)
            try:
                initialize(conn_check)
                noise_rows = fetch_all(
                    conn_check,
                    "select person_id, display_name from persons where person_type = 'non_speaker' order by created_at limit 1",
                )
                if noise_rows:
                    noise_pid = str(noise_rows[0]["person_id"])
                    noise_label = str(noise_rows[0]["display_name"])
            finally:
                conn_check.close()
            if noise_pid is None:
                noise_pid = ensure_person(config=config, display_name="噪音/多人", person_type="non_speaker")
            for seg_id in noise_candidates:
                writes.append((seg_id, noise_pid, noise_label))
            marked_noise = len(noise_candidates)

        conn = connect(config.database_path)
        try:
            initialize(conn)
            conn.execute("begin immediate")
            conn.executemany(
                """
                insert into segment_person_overrides (segment_id, person_id, person_label, source, updated_at)
                values (?, ?, ?, 'voiceprint', ?)
                on conflict(segment_id) do update set
                  person_id = excluded.person_id,
                  person_label = excluded.person_label,
                  source = excluded.source,
                  updated_at = excluded.updated_at
                where segment_person_overrides.source not in ('manual', 'reviewed')
                """,
                [(seg_id, pid, lbl, now) for seg_id, pid, lbl in writes],
            )
            conn.commit()
        finally:
            conn.close()
        clear_projection_results_cache()

    resolved = inherited + centroid_matched + marked_noise
    return {
        "resolved": resolved,
        "inherited": inherited,
        "centroid_matched": centroid_matched,
        "marked_noise": marked_noise,
        "remaining_unassigned": max(0, len(unassigned_rows) - resolved),
    }


def mark_noise_segments(
    *,
    config: AppConfig,
    noise_person_id: str | None = None,
    filler: bool = False,
    max_duration_ms: int | None = None,
    scope_session_id: str | None = None,
    scope_day: str | None = None,
) -> dict:
    """Bulk-attribute meaningless segments to a non_speaker "noise" person (one-click cleanup).

    Targets segments matching EITHER criterion (union): ``filler`` = text is pure filler/backchannel
    ("嗯", "啊啊", …); ``max_duration_ms`` = shorter than the threshold. Segments already MANUALLY
    attributed to a different (real) person are left untouched, so this never clobbers ground truth.
    Writes ``segment_person_overrides`` (source='manual'); does NOT enroll a voiceprint (filler
    voiceprints are unreliable and must not drift any centroid).

    Returns ``{"marked", "noise_person_id", "noise_label", "scope_segments"}``.
    """
    if not filler and max_duration_ms is None:
        raise ValueError("specify filler=True and/or max_duration_ms")
    from personal_context_node.speaker_review import upsert_segment_person_override

    conn = connect(config.database_path)
    try:
        initialize(conn)
        if noise_person_id is None:
            rows = fetch_all(conn, "select person_id from persons where person_type = 'non_speaker' order by created_at limit 1")
            if not rows:
                raise ValueError("no non_speaker (noise) person exists; create one first")
            noise_person_id = str(rows[0]["person_id"])
        label_rows = fetch_all(conn, "select display_name from persons where person_id = ?", (noise_person_id,))
        if not label_rows:
            raise ValueError(f"unknown person_id: {noise_person_id}")
        noise_label = str(label_rows[0]["display_name"])

        where = ["ts.is_active = 1"]
        params: list[object] = []
        join = ""
        if scope_session_id is not None:
            where.append("ts.session_id = ?")
            params.append(scope_session_id)
        if scope_day is not None:
            join = "join sessions s on s.session_id = ts.session_id"
            where.append("s.date_key = ?")
            params.append(scope_day)
        # Never overwrite an existing MANUAL label to a different (real) person.
        where.append(
            "not exists (select 1 from segment_person_overrides o where o.segment_id = ts.segment_id "
            "and o.source in ('manual', 'reviewed') and o.person_id != ?)"
        )
        params.append(noise_person_id)
        rows = fetch_all(
            conn,
            f"select ts.segment_id, ts.text, (ts.end_ms - ts.start_ms) as dur from transcript_segments ts {join} where {' and '.join(where)}",
            tuple(params),
        )
        scope_n = len(rows)
        now = _now()
        marked = 0
        for row in rows:
            dur = int(row["dur"])
            text = str(row["text"] or "")
            is_short = max_duration_ms is not None and dur < max_duration_ms
            is_filler = filler and bool(text.strip()) and _FILLER_RE.match(text.strip()) is not None
            if is_short or is_filler:
                upsert_segment_person_override(
                    conn, segment_id=str(row["segment_id"]), person_id=noise_person_id,
                    person_label=noise_label, now=now, source="manual",
                )
                marked += 1
        conn.commit()
        return {"marked": marked, "noise_person_id": noise_person_id, "noise_label": noise_label, "scope_segments": scope_n}
    finally:
        conn.close()


def global_clusters(*, config: AppConfig, min_size: int = 1) -> list[dict]:
    """List GLOBAL voiceprint clusters (vp_*) across ALL active segments, largest first.

    Each entry carries size, total speech ms, representative samples (longest segments), and the
    cluster's DOMINANT manual person attribution (if any) so the UI can show what is already
    assigned. Unlike the per-day /speakers/clusters, this aggregates cross-file vp_* groups, which
    is what the cluster→person panel assigns against.

    Returns ``[{cluster_id, segment_count, total_speech_ms, sample_segment_id, sample_text,
    sample_segments, person_id, person_label, labeled_count}]``.
    """
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(
            conn,
            """
            select ts.speaker_cluster_id as cluster_id,
                   count(*) as segment_count,
                   coalesce(sum(ts.end_ms - ts.start_ms), 0) as total_speech_ms,
                   (select s.segment_id from transcript_segments s
                      where s.speaker_cluster_id = ts.speaker_cluster_id and s.is_active = 1
                      order by (s.end_ms - s.start_ms) desc, s.segment_id limit 1) as sample_segment_id,
                   (select s.text from transcript_segments s
                      where s.speaker_cluster_id = ts.speaker_cluster_id and s.is_active = 1
                      order by (s.end_ms - s.start_ms) desc, s.segment_id limit 1) as sample_text
            from transcript_segments ts
            where ts.is_active = 1 and ts.speaker_cluster_id like 'vp_%'
            group by ts.speaker_cluster_id
            having count(*) >= ?
            order by segment_count desc, ts.speaker_cluster_id
            """,
            (min_size,),
        )
        dom = fetch_all(
            conn,
            """
            select cluster_id, person_id, person_label, c from (
              select ts.speaker_cluster_id as cluster_id, o.person_id, o.person_label, count(*) as c,
                     row_number() over (partition by ts.speaker_cluster_id order by count(*) desc) as rn
              from transcript_segments ts
              join segment_person_overrides o on o.segment_id = ts.segment_id and o.source = 'manual'
              where ts.is_active = 1 and ts.speaker_cluster_id like 'vp_%'
              group by ts.speaker_cluster_id, o.person_id, o.person_label
            ) where rn = 1
            """,
        )
        sample_rows = fetch_all(
            conn,
            """
            select cluster_id, segment_id, text from (
              select ts.speaker_cluster_id as cluster_id,
                     ts.segment_id,
                     ts.text,
                     row_number() over (
                       partition by ts.speaker_cluster_id
                       order by (ts.end_ms - ts.start_ms) desc, ts.segment_id
                     ) as rn
              from transcript_segments ts
              where ts.is_active = 1
                and ts.speaker_cluster_id like 'vp_%'
                and coalesce(trim(ts.text), '') != ''
            ) where rn <= 4
            order by cluster_id, rn
            """,
        )
        dom_by_cluster = {str(r["cluster_id"]): r for r in dom}
        samples_by_cluster: dict[str, list[dict[str, str]]] = {}
        for sample in sample_rows:
            cid = str(sample["cluster_id"])
            samples_by_cluster.setdefault(cid, []).append(
                {"segment_id": str(sample["segment_id"]), "text": str(sample["text"])}
            )
        out: list[dict] = []
        for row in rows:
            cid = str(row["cluster_id"])
            d = dom_by_cluster.get(cid)
            out.append(
                {
                    "speaker_cluster_id": cid,
                    "segment_count": int(row["segment_count"]),
                    "total_speech_ms": int(row["total_speech_ms"]),
                    "sample_segment_id": row["sample_segment_id"],
                    "sample_text": row["sample_text"],
                    "sample_segments": samples_by_cluster.get(cid, []),
                    "person_id": (d["person_id"] if d else None),
                    "person_label": (d["person_label"] if d else None),
                    "labeled_count": (int(d["c"]) if d else 0),
                }
            )
        return out
    finally:
        conn.close()


def assign_cluster_to_person(*, config: AppConfig, cluster_id: str, person_id: str) -> dict:
    """Attribute EVERY active segment of a voiceprint cluster to one person (one-click cluster→人).

    Writes per-segment manual overrides (via label_segments_as_person), so it is consistent with
    map-lasso labels, survives a re-cluster (overrides are per-segment, not keyed on the vp id), and
    re-enrolls the person's voiceprint from the enlarged manual set. Returns the labeled count.
    """
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(
            conn,
            "select segment_id from transcript_segments where speaker_cluster_id = ? and is_active = 1",
            (cluster_id,),
        )
        segment_ids = [str(r["segment_id"]) for r in rows]
    finally:
        conn.close()
    if not segment_ids:
        return {"cluster_id": cluster_id, "person_id": person_id, "labeled": 0}
    labeled = label_segments_as_person(config=config, person_id=person_id, segment_ids=segment_ids)
    return {"cluster_id": cluster_id, "person_id": person_id, "labeled": labeled}


def identification_status(*, config: AppConfig) -> dict:
    """Progress signals for the 声纹 tab's gate + stepper, over ALL active segments.

    - ``total`` active segments; ``embedded`` with a voiceprint; ``clusters`` distinct vp_* groups.
    - ``identified`` segments attributed to a person (override or cluster mapping, via
      v_segment_attribution); ``unidentified`` = total - identified. The day-level gate
      (require_identified_speakers) opens a day when its unidentified reaches 0; this global count
      is the overall "how close am I" signal.
    """
    conn = connect(config.database_path)
    try:
        initialize(conn)
        total = int(fetch_all(conn, "select count(*) c from transcript_segments where is_active=1")[0]["c"])
        embedded = int(fetch_all(conn, "select count(*) c from transcript_segments ts where ts.is_active=1 and exists (select 1 from segment_embeddings se where se.segment_id=ts.segment_id)")[0]["c"])
        clusters = int(fetch_all(conn, "select count(distinct speaker_cluster_id) c from transcript_segments where is_active=1 and speaker_cluster_id like 'vp_%'")[0]["c"])
        identified = int(fetch_all(conn, "select count(*) c from transcript_segments ts join v_segment_attribution va on va.segment_id=ts.segment_id where ts.is_active=1 and va.person_id is not null")[0]["c"])
        return {
            "total": total,
            "embedded": embedded,
            "clusters": clusters,
            "identified": identified,
            "unidentified": max(0, total - identified),
        }
    finally:
        conn.close()
