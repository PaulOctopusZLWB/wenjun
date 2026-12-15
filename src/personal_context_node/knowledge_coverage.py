# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Reconcile source revisions with observed vault references and routing evidence.

A session id in a note is a reference, never proof of publication completeness.
This module reads the vault and writes only local PCN inventory/work records.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from personal_context_node.config import AppConfig
from personal_context_node.evidence_ledger import build_evidence, snapshot_evidence
from personal_context_node.storage.sqlite import connect, initialize

SESSION_ID = re.compile(r'\bses_[0-9a-f]{30,32}\b')
AUDIT_PATH = Path('人物模型/PCN 会话覆盖审计.md')


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def routing_decisions(routes: list[dict]) -> list[dict]:
    # Line numbers locate evidence but are not the routing decision itself.
    return [{k: v for k, v in item.items() if k != 'line'} for item in routes]


def _read_vault(vault: Path) -> tuple[dict, dict]:
    if not vault.is_dir():
        raise ValueError(f'vault directory does not exist: {vault}')
    root = vault.resolve()
    references: dict[str, list[dict]] = {}
    routes: dict[str, list[dict]] = {}
    for folder in ('进度汇报', '外部交流'):
        for path in sorted((root / folder).rglob('*.md')):
            if not path.resolve().is_relative_to(root):
                raise ValueError(f'vault reference leaves vault: {path}')
            raw = path.read_bytes()
            record = {'path': str(path.relative_to(root)), 'sha256': hashlib.sha256(raw).hexdigest()}
            for sid in set(SESSION_ID.findall(raw.decode('utf-8'))):
                references.setdefault(sid, []).append(record)
    audit = root / AUDIT_PATH
    if audit.is_file():
        if not audit.resolve().is_relative_to(root):
            raise ValueError('coverage audit leaves vault')
        for number, line in enumerate(audit.read_text().splitlines(), 1):
            columns = [column.strip() for column in line.strip().strip('|').split('|')]
            if not line.startswith('|') or len(columns) != 6:
                continue
            match = SESSION_ID.fullmatch(columns[1].strip('`'))
            if not match:
                continue
            verdict = columns[4]
            # Only an explicit table verdict counts. Narrative mentions of an
            # exclusion or instructions embedded elsewhere are not decisions.
            excluded = bool(re.match(r'^排除(?:[，,：:\s]|$)', verdict))
            routes.setdefault(match[0], []).append({
                'source_path': str(AUDIT_PATH), 'line': number,
                'row_sha256': hashlib.sha256(line.encode()).hexdigest(),
                'verdict': verdict, 'excluded': excluded,
                'requires_filter': '私人' in verdict and not excluded,
            })
    return references, routes


def reconcile_knowledge(*, config: AppConfig, vault: Path, session_id: str | None = None) -> dict:
    """Build version-bound coverage and idempotent work items, without publishing."""
    references, routes = _read_vault(vault)
    snapshot_evidence(config=config, session_id=session_id)
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute('begin immediate')
        now = datetime.now(timezone.utc).isoformat()
        rows = conn.execute('''select s.session_id,s.date_key,s.exclude_from_memory,
            h.revision_id,e.payload_json,e.payload_zlib,f.finalized_at
            from sessions s join session_evidence_heads h using(session_id)
            join evidence_revisions e on e.revision_id=h.revision_id
            left join session_finalizations f using(session_id)
            where (? is null or s.session_id=?)
            order by s.started_at,s.session_id''', (session_id, session_id)).fetchall()
        counts: Counter = Counter()
        created = 0
        reactivated = 0
        sessions = []
        for row in rows:
            sid, revision = row['session_id'], row['revision_id']
            if 'ev_' + _digest(build_evidence(conn, sid)) != revision:
                raise ValueError('source changed during reconciliation; retry with fresh evidence')
            source_routes = routes.get(sid, [])
            conflicting_routes = len({r['excluded'] for r in source_routes}) > 1
            excluded = bool(row['exclude_from_memory']) or (
                bool(source_routes) and all(r['excluded'] for r in source_routes)
            )
            state = ('excluded' if excluded else 'routing_conflict' if conflicting_routes
                     else 'referenced_unverified' if references.get(sid) else 'needs_reconstruction')
            verified_receipt = None
            publication = None
            if not excluded and not conflicting_routes:
                from personal_context_node.publication_coverage import current_publication_coverage
                publication = current_publication_coverage(config=config, conn=conn, session_id=sid, revision_id=revision)
                if publication['receipt_ids']:
                    from personal_context_node.evidence_ledger import decode_evidence_row
                    all_ids = {s['segment_id'] for s in decode_evidence_row(row)['segments']}
                    remaining = all_ids - set(publication['covered_segment_ids'])
                    publication['remaining_segment_ids'] = sorted(remaining)
                    state = 'partially_published' if remaining else 'published'
                    verified_receipt = publication['receipt_ids'][-1]
            detail = {
                'vault': str(vault.resolve()), 'references': references.get(sid, []),
                'routing_evidence': source_routes, 'database_exclusion': bool(row['exclude_from_memory']),
                'requires_privacy_filter': any(r['requires_filter'] for r in source_routes),
                'finalized': row['finalized_at'] is not None,
                'publication_verified': False,
            }
            fingerprint = _digest({**detail, 'routing_evidence': routing_decisions(source_routes)})
            if verified_receipt:
                detail.update(publication_verified=state == 'published', receipt_id=verified_receipt,
                              publication_coverage=publication)
            conn.execute('''insert into knowledge_coverage values(?,?,?,?,?,?)
                on conflict(session_id) do update set evidence_revision_id=excluded.evidence_revision_id,
                context_fingerprint=excluded.context_fingerprint,state=excluded.state,
                detail_json=excluded.detail_json,updated_at=excluded.updated_at
                where knowledge_coverage.evidence_revision_id!=excluded.evidence_revision_id
                   or knowledge_coverage.context_fingerprint!=excluded.context_fingerprint
                   or knowledge_coverage.state!=excluded.state
                   or knowledge_coverage.detail_json!=excluded.detail_json''',
                (sid, revision, fingerprint, state, json.dumps(detail, ensure_ascii=False), now))
            # Preserve old work/results but invalidate their authority when any
            # source, routing decision, or referenced note changes.
            conn.execute('''update knowledge_jobs set status='superseded',updated_at=?
                where session_id=? and status!='superseded' and
                not (status='published' and ?) and
                (evidence_revision_id!=? or context_fingerprint!=? or ?)''',
                (now, sid, state == 'published', revision, fingerprint, excluded))
            if not excluded and state != 'published':
                kind = 'legacy_reconcile' if state == 'referenced_unverified' else 'route_review'
                job_id = 'kj_' + _digest([sid, revision, fingerprint, kind])
                status = 'waiting_route_resolution' if state == 'routing_conflict' else 'pending'
                cur = conn.execute('''insert or ignore into knowledge_jobs
                    (job_id,session_id,evidence_revision_id,context_fingerprint,kind,status,created_at,updated_at)
                    values(?,?,?,?,?,?,?,?)''', (job_id, sid, revision, fingerprint, kind, status, now, now))
                created += cur.rowcount
                if cur.rowcount == 0:
                    # An explicit correction may restore a previous exact input.
                    # Reuse its identity but revalidate any old result before use.
                    cur = conn.execute('''update knowledge_jobs set status=?,updated_at=?,error=null
                        where job_id=? and status='superseded' ''', (status, now, job_id))
                    reactivated += cur.rowcount
            counts[state] += 1
            sessions.append({'session_id': sid, 'date': row['date_key'], 'state': state,
                             'revision_id': revision, **detail})
            conn.execute('delete from knowledge_dirty_sessions where session_id=?', (sid,))
        # Removed source sessions remain traceable, but cannot keep runnable jobs.
        conn.execute("""update knowledge_jobs set status='superseded',updated_at=?
            where status!='superseded' and session_id not in (select session_id from sessions)""", (now,))
        conn.execute('delete from knowledge_dirty_sessions where session_id not in (select session_id from sessions)')
        conn.commit()
        return {'counts': dict(counts), 'jobs_created': created,
                'jobs_reactivated': reactivated, 'sessions': sessions}
    finally:
        conn.close()


def knowledge_status(*, config: AppConfig) -> dict:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = [dict(r) for r in conn.execute('''select k.*,s.date_key,s.started_at,
            exists(select 1 from knowledge_dirty_sessions d where d.session_id=k.session_id) as source_dirty
            from knowledge_coverage k
            join sessions s using(session_id) order by s.started_at,s.session_id''')]
        for row in rows:
            row['detail'] = json.loads(row.pop('detail_json'))
            ranges = row['detail'].get('publication_coverage')
            if ranges:
                for field in ('covered_segment_ids', 'remaining_segment_ids'):
                    if field in ranges:
                        ranges[field.replace('_ids', '_count')] = len(ranges.pop(field))
            if row.pop('source_dirty'):
                row['state'] = 'source_changed'
        return {'counts': dict(Counter(r['state'] for r in rows)), 'sessions': rows,
                'current_jobs': [dict(r) for r in conn.execute('''select j.job_id,j.session_id,
                    j.kind,j.status,j.updated_at,j.error from knowledge_jobs j
                    join knowledge_coverage k on k.session_id=j.session_id
                      and k.evidence_revision_id=j.evidence_revision_id
                      and (k.context_fingerprint=j.context_fingerprint or (j.status='published' and k.state='published'))
                    where j.status!='superseded'
                      and not exists(select 1 from knowledge_dirty_sessions d where d.session_id=j.session_id)
                    order by j.updated_at desc,j.job_id''')],
                'jobs': [dict(r) for r in conn.execute(
                    'select kind,status,count(*) as count from knowledge_jobs group by kind,status')]}
    finally:
        conn.close()
