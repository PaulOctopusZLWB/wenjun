# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Versioned source evidence for reconstruction and downstream invalidation.

Snapshots are local evidence, not permission to publish or a claim that identities
are correct. Source revisions include explicit decisions and recording hashes.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import zlib
from datetime import datetime, timezone
from typing import Any

from personal_context_node.attribution_skips import valid_skips
from personal_context_node.config import AppConfig
from personal_context_node.storage.sqlite import connect, initialize

SCHEMA_VERSION = "meeting_evidence.v1"


def encode_evidence_zlib(encoded_json: str) -> bytes:
    """Compress canonical evidence JSON for compact storage while preserving exact sha256 identity."""
    return zlib.compress(encoded_json.encode("utf-8"), level=6)


def decode_evidence_row(row: Any) -> dict:
    """Decode an evidence_revisions row transparently from payload_zlib or legacy payload_json."""
    keys = row.keys() if hasattr(row, "keys") else ()
    raw_zlib = row["payload_zlib"] if "payload_zlib" in keys else None
    if raw_zlib:
        return json.loads(zlib.decompress(bytes(raw_zlib)).decode("utf-8"))
    raw_json = row["payload_json"] if "payload_json" in keys else row[0]
    return json.loads(raw_json)


def _records(conn: sqlite3.Connection, sql: str, session_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, (session_id,))]


def build_evidence(conn: sqlite3.Connection, session_id: str) -> dict:
    """Read within the caller's transaction to obtain a consistent source view."""
    row = conn.execute(
        """select session_id,date_key,started_at,ended_at,name,exclude_from_memory
        from sessions where session_id=?""", (session_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"unknown session: {session_id}")
    participants = _records(conn, """select sp.person_id,p.display_name,
        sp.status,sp.source,sp.note from session_participants sp
        join persons p using(person_id) where sp.session_id=? order by sp.person_id""", session_id)
    negative = _records(conn, """select nf.segment_id,nf.person_id
        from segment_identity_negative_feedback nf join transcript_segments t using(segment_id)
        where t.session_id=? and t.is_active=1 order by nf.segment_id,nf.person_id""", session_id)
    rejected = {(r['segment_id'], r['person_id']) for r in negative}
    absent = {r['person_id'] for r in participants if r['status'] == 'absent'}
    skips = valid_skips(conn, session_id)
    from personal_context_node.identity_acceptance import valid_acceptances
    automatic = valid_acceptances(conn, session_id)
    segments = _records(conn, """select t.segment_id,t.evidence_id,t.audio_file_id,
        t.start_ms,t.end_ms,t.absolute_start_at,t.absolute_end_at,t.text,t.language,
        t.speaker,t.speaker_cluster_id,t.confidence,t.asr_backend,t.model_name,
        t.model_version,t.asr_tags_json,v.person_id,p.display_name,p.person_type,
        v.attribution_source,o.source as override_source
        from transcript_segments t join v_segment_attribution v using(segment_id)
        left join persons p on p.person_id=v.person_id
        left join segment_person_overrides o using(segment_id)
        where t.session_id=? and t.is_active=1
        order by coalesce(t.absolute_start_at,''),t.audio_file_id,t.start_ms,t.segment_id""", session_id)
    for segment in segments:
        sid, pid = segment['segment_id'], segment['person_id']
        conflict = pid in absent or (sid, pid) in rejected
        confirmed = (pid is not None and segment['person_type'] == 'contact'
                     and segment['attribution_source'] == 'override'
                     and segment['override_source'] in {'manual', 'reviewed'} and not conflict)
        auto_accepted = sid in automatic and not conflict and sid not in skips
        segment['identity_status'] = (
            'skipped_attribution' if sid in skips else 'conflict' if conflict
            else 'confirmed' if confirmed else 'auto_accepted' if auto_accepted else 'inferred' if pid else 'anonymous'
        )
        # Conservative input contract: inferred labels are candidates, not person facts.
        segment['eligible_for_person_claims'] = confirmed or auto_accepted
        if auto_accepted:
            segment['automatic_identity_decision'] = automatic[sid]
        segment['skip_decision'] = ({k: skips[sid][k] for k in ('reason', 'policy_id')}
                                    if sid in skips else None)
    recordings = _records(conn, """select distinct a.audio_file_id,a.sha256,
        a.local_raw_path,a.source_device,a.recorded_at,a.duration_ms,
        a.exclude_from_sessions,a.session_exclusion_reason
        from audio_files a join transcript_segments t using(audio_file_id)
        where t.session_id=? and t.is_active=1 order by a.audio_file_id""", session_id)
    reviews = _records(conn, """select r.segment_id,r.status,r.reviewer,r.note
        from transcript_segment_reviews r join transcript_segments t using(segment_id)
        where t.session_id=? and t.is_active=1 order by r.segment_id""", session_id)
    return {'schema_version': SCHEMA_VERSION, 'session': dict(row),
            'recordings': recordings, 'participants': participants,
            'negative_identity_feedback': negative, 'transcript_reviews': reviews,
            'segments': segments,
            'boundary': {'kind': 'source_session', 'logical_meeting_review': 'pending'},
            'publication': {'route': 'excluded' if row['exclude_from_memory'] else 'unreviewed',
                            'allowed': False}}


def snapshot_evidence_in_transaction(conn: sqlite3.Connection, session_id: str, *, now: str | None = None) -> tuple[dict, str, str]:
    """Snapshot one source using the caller's write transaction, without committing it."""
    now = now or datetime.now(timezone.utc).isoformat()
    payload = build_evidence(conn, session_id)
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    revision = 'ev_' + hashlib.sha256(encoded.encode()).hexdigest()
    head = conn.execute('select revision_id from session_evidence_heads where session_id=?', (session_id,)).fetchone()
    previous = head[0] if head else None
    state = 'unchanged' if previous == revision else 'changed' if previous else 'created'
    if previous != revision:
        conn.execute(
            'insert or ignore into evidence_revisions (revision_id,session_id,schema_version,payload_json,created_at,payload_zlib) values(?,?,?,?,?,?)',
            (revision, session_id, SCHEMA_VERSION, '', now, encode_evidence_zlib(encoded)),
        )
        conn.execute('''insert into session_evidence_heads values(?,?,?,?)
            on conflict(session_id) do update set revision_id=excluded.revision_id,
            previous_revision_id=excluded.previous_revision_id,updated_at=excluded.updated_at''',
            (session_id, revision, previous, now))
        conn.execute('''update knowledge_jobs set status='superseded',updated_at=?
            where session_id=? and evidence_revision_id!=? and status!='superseded' ''',
            (now, session_id, revision))
        conn.execute('''update knowledge_coverage set state='source_changed',updated_at=?
            where session_id=? and evidence_revision_id!=?''', (now, session_id, revision))
    return payload, revision, state


def snapshot_evidence(*, config: AppConfig, session_id: str | None = None) -> dict:
    """Append immutable revisions; identical evidence reuses the existing revision.

    One write transaction prevents a concurrent human correction being silently
    folded into a different revision. No source labels, text or notes are modified.
    """
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute('begin immediate')
        ids = ([session_id] if session_id is not None else
               [r[0] for r in conn.execute('select session_id from sessions order by started_at,session_id')])
        now = datetime.now(timezone.utc).isoformat()
        result = {'sessions': len(ids), 'created': 0, 'changed': 0, 'unchanged': 0, 'revisions': []}
        for sid in ids:
            _, revision, state = snapshot_evidence_in_transaction(conn, sid, now=now)
            result[state] += 1
            result['revisions'].append({'session_id': sid, 'revision_id': revision, 'state': state})
        conn.commit()
        return result
    finally:
        conn.close()


def read_evidence(*, config: AppConfig, revision_id: str) -> dict:
    conn = connect(config.database_path)
    try:
        row = conn.execute(
            'select payload_json, payload_zlib from evidence_revisions where revision_id=?',
            (revision_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f'unknown evidence revision: {revision_id}')
        return {'revision_id': revision_id, **decode_evidence_row(row)}
    finally:
        conn.close()


def compact_evidence_revisions(*, config: AppConfig, prune_unreferenced: bool = True, vacuum: bool = False) -> dict:
    """Compress legacy uncompressed evidence_revisions into payload_zlib and optionally prune orphan rows.

    Retains every revision referenced by session_evidence_heads (current + previous),
    knowledge_coverage, active/published knowledge_jobs, publication plans/receipts,
    or logical_meeting_revisions spans (`source_revision_id`).
    """
    conn = connect(config.database_path)
    try:
        initialize(conn)
        protected: set[str] = set()
        for sql in (
            "select revision_id from session_evidence_heads where revision_id is not null",
            "select previous_revision_id from session_evidence_heads where previous_revision_id is not null",
            "select evidence_revision_id from knowledge_coverage where evidence_revision_id is not null",
            "select evidence_revision_id from knowledge_jobs where evidence_revision_id is not null",
            "select evidence_revision_id from knowledge_publication_plans where evidence_revision_id is not null",
            "select evidence_revision_id from knowledge_publication_receipts where evidence_revision_id is not null",
        ):
            for (rev,) in conn.execute(sql).fetchall():
                protected.add(str(rev))
        for (lm_payload,) in conn.execute("select payload_json from logical_meeting_revisions").fetchall():
            try:
                parsed = json.loads(lm_payload)
                for span in parsed.get("spans", []):
                    rev = span.get("source_revision_id")
                    if isinstance(rev, str) and rev:
                        protected.add(rev)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue

        pruned = 0
        compressed = 0
        bytes_before = 0
        bytes_after = 0

        all_ids = [
            r[0]
            for r in conn.execute("select revision_id from evidence_revisions").fetchall()
        ]
        conn.execute("begin immediate")
        if prune_unreferenced:
            for rev_id in all_ids:
                if rev_id not in protected:
                    conn.execute("delete from evidence_revisions where revision_id=?", (rev_id,))
                    pruned += 1
        uncompressed_ids = [
            r[0]
            for r in conn.execute(
                "select revision_id from evidence_revisions where payload_zlib is null and length(payload_json) > 0"
            ).fetchall()
        ]
        conn.commit()

        # Compress in bounded batches to keep write-lock duration short.
        for start in range(0, len(uncompressed_ids), 20):
            batch = uncompressed_ids[start : start + 20]
            updates: list[tuple[bytes, str]] = []
            for rev_id in batch:
                row = conn.execute(
                    "select payload_json from evidence_revisions where revision_id=?",
                    (rev_id,),
                ).fetchone()
                if row is None or not row[0]:
                    continue
                raw = str(row[0])
                blob = encode_evidence_zlib(raw)
                bytes_before += len(raw.encode("utf-8"))
                bytes_after += len(blob)
                updates.append((blob, rev_id))
            if updates:
                conn.execute("begin immediate")
                conn.executemany(
                    "update evidence_revisions set payload_zlib=?, payload_json='' where revision_id=?",
                    updates,
                )
                conn.commit()
                compressed += len(updates)

        remaining = conn.execute("select count(*) from evidence_revisions").fetchone()[0]
        if vacuum:
            conn.execute("pragma wal_checkpoint(TRUNCATE)")
            conn.execute("vacuum")
        return {
            "total_before": len(all_ids),
            "pruned": pruned,
            "compressed": compressed,
            "remaining": int(remaining),
            "raw_bytes_before": bytes_before,
            "compressed_bytes_after": bytes_after,
            "vacuumed": vacuum,
        }
    finally:
        conn.close()
