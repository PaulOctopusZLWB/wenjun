# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Coverage comes from current publication receipts and their exact input scope."""
import json
import hashlib
from pathlib import Path

from personal_context_node.knowledge_coverage import _digest


def plan_segments(conn, plan: dict, root: Path) -> set[str]:
    if 'covered_segment_ids' in plan:
        return set(plan['covered_segment_ids'])
    # Compatibility for already published v1 plans: recover their bound scope,
    # never assume an old receipt covered the whole source.
    row = conn.execute('select result_json from knowledge_jobs where job_id=?', (plan['job_id'],)).fetchone()
    if not row or not row[0]:
        raise ValueError('legacy publication scope is unavailable')
    result = json.loads(row[0])
    path = Path(result['run_path']).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError('legacy scope leaves knowledge run directory')
    scope = json.loads((path / 'scope.json').read_text())
    from personal_context_node.knowledge_review import proposal_digest
    if (scope['evidence_revision_id'] != plan['evidence_revision_id']
            or _digest(scope) != result['scope_fingerprint']
            or proposal_digest(result['proposal']) != plan['proposal_sha256']):
        raise ValueError('legacy scope no longer matches the publication')
    return set(scope['segment_ids'])


def current_publication_coverage(*, config, conn, session_id: str, revision_id: str) -> dict:
    from personal_context_node.knowledge_receipts import audit_publication
    ids, files, receipts = set(), set(), []
    for row in conn.execute('''select r.receipt_id,r.receipt_json,p.plan_id,p.plan_json
        from knowledge_publication_receipts r join knowledge_publication_plans p using(plan_id)
        where r.session_id=? and r.evidence_revision_id=? order by r.verified_at''', (session_id, revision_id)):
        if not audit_publication(config=config, receipt_id=row['receipt_id'])['current']:
            continue
        try:
            plan = json.loads(row['plan_json'])
            if 'kp_' + hashlib.sha256(json.dumps(plan, ensure_ascii=False, sort_keys=True).encode()).hexdigest() != row['plan_id']:
                raise ValueError('publication plan was modified')
            selected = plan_segments(conn, plan, config.data_dir / 'exports/knowledge_runs')
        except (ValueError, KeyError, OSError):
            continue
        ids.update(selected)
        files.update(json.loads(row['receipt_json'])['primary_files'])
        receipts.append(row['receipt_id'])
    return {'covered_segment_ids': sorted(ids), 'primary_files': sorted(files), 'receipt_ids': receipts}
