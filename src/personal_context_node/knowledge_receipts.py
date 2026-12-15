# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Verify actual committed vault output before accepting a publication receipt."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

from personal_context_node.adapters.command_runner import run_command
from personal_context_node.config import AppConfig
from personal_context_node.evidence_ledger import build_evidence
from personal_context_node.knowledge_coverage import _digest
from personal_context_node.knowledge_review import proposal_digest
from personal_context_node.knowledge_runner import _now
from personal_context_node.knowledge_context import validate_context_notes
from personal_context_node.storage.sqlite import connect, initialize


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_file(vault: Path, relative: str) -> Path:
    rel = Path(relative)
    path = vault / rel
    if (rel.is_absolute() or '..' in rel.parts or rel.suffix != '.md'
            or any(part.startswith('.') for part in rel.parts)
            or not path.resolve().is_relative_to(vault)):
        raise ValueError('receipt file must be a Markdown note inside the vault')
    return path


def verify_publication(
    *, config: AppConfig, plan_id: str, commit_sha: str,
    supporting_files: list[str], semantic_outcome: str,
) -> dict:
    """Record proof of completed writes, not a caller's assertion of success.

    Caller performs scoped writes/commit first. This checks that exact commit,
    current files, lint, source revision, and minimum living-index linkage.
    """
    if not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', commit_sha):
        raise ValueError('full commit SHA required')
    if not semantic_outcome.strip():
        raise ValueError('semantic promotion outcome or exclusion reason required')
    required = {'hot.md', '人物模型/PCN 会话覆盖审计.md'}
    if not required <= set(supporting_files):
        raise ValueError('hot and session coverage updates are required')
    conn = connect(config.database_path)
    try:
        initialize(conn)
        row = conn.execute('select * from knowledge_publication_plans where plan_id=?', (plan_id,)).fetchone()
        if row is None:
            raise ValueError('unknown publication plan')
        plan = json.loads(row['plan_json'])
        if plan_id != 'kp_' + _sha(json.dumps(plan, ensure_ascii=False, sort_keys=True).encode()):
            raise ValueError('publication plan digest mismatch')
        vault = Path(plan['vault']).resolve()
        for note in plan.get('historical_context', []):
            if note['path'] in supporting_files:
                # A context card may be one of this publication's intended
                # updates. Prove the consumed version against the parent commit.
                prior = subprocess.run(['git', '-C', str(vault), 'show', f"{commit_sha}^:{note['path']}"],
                                       check=True, capture_output=True).stdout
                if _sha(prior) != note['source_sha256']:
                    raise ValueError('consumed context does not match the pre-publication version')
            else:
                validate_context_notes(vault=vault, notes=[note])
        if _sha((vault / 'AGENTS.md').read_bytes()) != plan['contract_sha256']:
            raise ValueError('vault contract changed since planning')
        job = dict(conn.execute('select * from knowledge_jobs where job_id=?', (plan['job_id'],)).fetchone())
        if job['status'] not in {'semantic_reviewed', 'published'}:
            raise ValueError('job is not ready for publication verification')
        if proposal_digest(json.loads(job['result_json'])['proposal']) != plan['proposal_sha256']:
            raise ValueError('draft changed since planning')
        sid = job['session_id']
        expected = {item['path']: item['content_sha256'] for item in plan['files']}
        paths = sorted(set(expected) | set(supporting_files))
        changed = subprocess.run(['git', '-C', str(vault), 'diff-tree', '--root', '--no-commit-id',
                                  '--name-only', '-r', '-z', commit_sha], check=True, capture_output=True).stdout
        committed_paths = set(changed.decode().strip('\0').split('\0'))
        if committed_paths != set(paths):
            raise ValueError('commit does not contain exactly the declared publication files')
        hashes = {}
        for relative in paths:
            path = _safe_file(vault, relative)
            data = path.read_bytes()
            blob = subprocess.run(['git', '-C', str(vault), 'show', f'{commit_sha}:{relative}'],
                                  check=True, capture_output=True).stdout
            if blob != data:
                raise ValueError('vault file differs from the publication commit')
            hashes[relative] = _sha(data)
            if relative in expected and hashes[relative] != expected[relative]:
                raise ValueError('published content does not match the approved plan')
        coverage_text = (vault / '人物模型/PCN 会话覆盖审计.md').read_text()
        if not all(any(sid in line and Path(p).stem in line for line in coverage_text.splitlines()) for p in expected):
            raise ValueError('coverage index does not link the published session and notes')
        script = vault / 'tools/vault_lint.py'
        if not script.resolve().is_relative_to(vault):
            raise ValueError('lint script leaves vault')
        lint = run_command([sys.executable, str(script), '--json', *[str(vault / p) for p in paths]], timeout_seconds=60)
        report = json.loads(lint.stdout)
        if lint.returncode or report.get('errors') or report.get('files') != len(paths):
            raise ValueError('published notes did not pass the full scoped vault lint')
        conn.execute('begin immediate')
        if 'ev_' + _digest(build_evidence(conn, sid)) != plan['evidence_revision_id']:
            raise ValueError('source evidence changed after publication planning')
        receipt = {'plan_id': plan_id, 'job_id': plan['job_id'], 'session_id': sid,
                   'evidence_revision_id': plan['evidence_revision_id'], 'vault': str(vault),
                   'commit_sha': commit_sha, 'file_hashes': hashes,
                   'primary_files': sorted(expected),
                   'contract_sha256': plan['contract_sha256'], 'lint': report,
                   'semantic_outcome': semantic_outcome}
        receipt_id = 'kr_' + _digest(receipt)
        existing = conn.execute('select receipt_id from knowledge_publication_receipts where plan_id=?', (plan_id,)).fetchone()
        if existing and existing[0] != receipt_id:
            raise ValueError('publication plan already has a different receipt')
        now = _now()
        conn.execute('insert or ignore into knowledge_publication_receipts values(?,?,?,?,?,?)',
                     (receipt_id, plan_id, sid, plan['evidence_revision_id'], json.dumps(receipt, ensure_ascii=False), now))
        conn.execute("update knowledge_publication_plans set status='published',published_at=coalesce(published_at,?) where plan_id=?", (now, plan_id))
        conn.execute("update knowledge_jobs set status='published',error=null,updated_at=? where job_id=?", (now, job['job_id']))
        detail = json.loads(conn.execute('select detail_json from knowledge_coverage where session_id=?', (sid,)).fetchone()[0])
        from personal_context_node.publication_coverage import plan_segments
        covered = plan_segments(conn, plan, config.data_dir / 'exports/knowledge_runs')
        all_ids = {s['segment_id'] for s in build_evidence(conn, sid)['segments']}
        # Reconciliation unions all current receipts. Here report at most the
        # scope just verified; never prematurely close the remaining source.
        complete = covered == all_ids
        detail.update(publication_verified=complete, receipt_id=receipt_id)
        conn.execute("update knowledge_coverage set state=?,detail_json=?,updated_at=? where session_id=?",
                     ('published' if complete else 'partially_published', json.dumps(detail, ensure_ascii=False), now, sid))
        conn.commit()
        return {'receipt_id': receipt_id, **receipt}
    finally:
        conn.close()


def audit_publication(*, config: AppConfig, receipt_id: str) -> dict:
    conn = connect(config.database_path)
    try:
        row = conn.execute('select receipt_json from knowledge_publication_receipts where receipt_id=?', (receipt_id,)).fetchone()
        if row is None:
            raise ValueError('unknown publication receipt')
        receipt = json.loads(row[0])
        problems = []
        try:
            if 'ev_' + _digest(build_evidence(conn, receipt['session_id'])) != receipt['evidence_revision_id']:
                problems.append('source_changed')
        except ValueError:
            problems.append('source_missing')
        vault = Path(receipt['vault']).resolve()
        supporting_changes = []
        for relative, expected in receipt['file_hashes'].items():
            try:
                if _sha(_safe_file(vault, relative).read_bytes()) != expected:
                    (problems if relative in receipt['primary_files'] else supporting_changes).append('file_changed:' + relative)
            except (OSError, ValueError):
                problems.append('file_missing_or_unsafe:' + relative)
        try:
            coverage = (vault / '人物模型/PCN 会话覆盖审计.md').read_text()
            if not all(any(receipt['session_id'] in line and Path(p).stem in line for line in coverage.splitlines()) for p in receipt['primary_files']):
                problems.append('coverage_link_missing')
            if _sha((vault / 'AGENTS.md').read_bytes()) != receipt['contract_sha256']:
                problems.append('contract_changed')
        except OSError:
            problems.append('vault_metadata_missing')
        return {'receipt_id': receipt_id, 'current': not problems, 'problems': problems,
                'supporting_changes': supporting_changes}
    finally:
        conn.close()
