# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Bounded, resumable orchestration from routed evidence to publication plan."""
from __future__ import annotations

import fcntl
import json
from pathlib import Path

from personal_context_node.config import AppConfig
from personal_context_node.knowledge_publication import prepare_publication, lint_publication_plan
from personal_context_node.knowledge_review import review_knowledge_job, quarantine_uncertain_claims
from personal_context_node.knowledge_runner import run_knowledge_job, ReconstructionValidationError
from personal_context_node.storage.sqlite import connect, initialize


def _state(config: AppConfig, job_id: str) -> tuple[str, int]:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        row = conn.execute('select status from knowledge_jobs where job_id=?', (job_id,)).fetchone()
        if row is None:
            raise ValueError('unknown knowledge job')
        attempts = conn.execute('select count(*) from knowledge_job_attempts where job_id=?', (job_id,)).fetchone()[0]
        return row[0], attempts
    finally:
        conn.close()


def process_knowledge_job(
    *, config: AppConfig, job_id: str, scope: dict, max_total_attempts: int = 6,
    reconstruct=run_knowledge_job, review=review_knowledge_job,
    prepare=prepare_publication, lint=lint_publication_plan,
) -> dict:
    """Advance an existing job without silently publishing or retrying forever.

    Budget counts durable attempts across invocations, including failures and
    mechanical recovery, conservatively. A higher budget is an explicit choice.
    """
    if not 1 <= max_total_attempts <= 20:
        raise ValueError('attempt budget must be between 1 and 20')
    root = config.data_dir / 'exports' / 'knowledge_runs'
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'pipeline.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError('knowledge pipeline is already running') from exc
        actions = []
        while True:
            status, attempts = _state(config, job_id)
            if status == 'needs_revision':
                disposition = quarantine_uncertain_claims(config=config, job_id=job_id)
                if disposition:
                    actions.append(disposition)
                    continue
            if status == 'semantic_reviewed':
                plan = prepare(config=config, job_id=job_id)
                checked = lint(config=config, plan_id=plan['plan_id'])
                result = {'job_id': job_id, 'status': 'publication_prepared' if checked['passed'] else 'publication_lint_failed',
                          'plan_id': plan['plan_id'], 'lint': checked, 'actions': actions,
                          'published': False, 'attempts': attempts}
                break
            if attempts >= max_total_attempts:
                result = {'job_id': job_id, 'status': 'attempt_budget_reached',
                          'job_status': status, 'attempts': attempts, 'actions': actions, 'published': False}
                break
            if status in {'pending', 'interrupted', 'failed', 'needs_revision'}:
                try:
                    action = reconstruct(config=config, job_id=job_id, scope=scope)
                except ReconstructionValidationError as exc:
                    # Source, routing and execution failures deliberately propagate.
                    # Only recorded model-output failures may consume another attempt.
                    after_status, after_attempts = _state(config, job_id)
                    if after_status != 'failed' or after_attempts <= attempts:
                        raise
                    actions.append({'status': 'validation_failed', 'error': str(exc)})
                    continue
            elif status == 'draft_ready':
                action = review(config=config, job_id=job_id)
            else:
                result = {'job_id': job_id, 'status': 'not_runnable', 'job_status': status,
                          'actions': actions, 'published': False}
                break
            actions.append(action)
            after_status, after_attempts = _state(config, job_id)
            if after_status == status and after_attempts == attempts:
                raise RuntimeError('knowledge stage made no durable progress')
        # Keep the receipt separate from model drafts and publishing state.
        (root / (job_id + '-pipeline.json')).write_text(json.dumps(result, ensure_ascii=False, indent=2))
        errors = {
            'attempt_budget_reached': f'自动整理已达到 {max_total_attempts} 次尝试上限，已保留草稿与复核意见。',
            'publication_lint_failed': '归档草稿未通过笔记规范检查，尚未写入知识库。',
            'publication_prepared': None,
        }
        if result['status'] in errors:
            conn = connect(config.database_path)
            try:
                conn.execute('update knowledge_jobs set error=? where job_id=? and status=?',
                    (errors[result['status']], job_id, result.get('job_status', 'semantic_reviewed')))
                conn.commit()
            finally:
                conn.close()
        return result
