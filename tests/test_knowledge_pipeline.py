# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from functools import partial

import pytest

from personal_context_node.knowledge_pipeline import process_knowledge_job
from personal_context_node.knowledge_runner import run_knowledge_job
from personal_context_node.knowledge_review import review_knowledge_job
from personal_context_node.storage.sqlite import connect
from test_knowledge_runner import job_fixture, proposal
from test_knowledge_review import supported


def test_coordinator_advances_and_resumes_without_repeating_models(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    reconstruct = partial(run_knowledge_job, analyze=proposal)
    review = partial(review_knowledge_job, review=supported)
    prepare = lambda **kw: {'plan_id': 'plan'}
    lint = lambda **kw: {'passed': True}
    result = process_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope,
        reconstruct=reconstruct, review=review, prepare=prepare, lint=lint)
    assert result['status'] == 'publication_prepared'
    assert result['published'] is False
    assert len(result['actions']) == 2
    again = process_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope,
        reconstruct=lambda **kw: pytest.fail('must reuse'), review=lambda **kw: pytest.fail('must reuse'),
        prepare=prepare, lint=lint)
    assert again['actions'] == []


def test_attempt_budget_survives_repeated_invocations(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    def reject(envelope, draft, folder):
        result = supported(envelope, draft, folder); result['route_supported'] = False
        return result
    kwargs = dict(config=cfg, job_id=job['job_id'], scope=scope, max_total_attempts=2,
        reconstruct=partial(run_knowledge_job, analyze=proposal),
        review=partial(review_knowledge_job, review=reject))
    result = process_knowledge_job(**kwargs)
    assert result['status'] == 'attempt_budget_reached'
    assert result['job_status'] == 'needs_revision'
    assert result['attempts'] == 2
    again = process_knowledge_job(**kwargs)
    assert again['actions'] == []
    assert again['attempts'] == 2
    c = connect(cfg.database_path)
    assert '尝试上限' in c.execute('select error from knowledge_jobs').fetchone()[0]
    c.close()


def test_mechanical_failure_repairs_using_failed_draft_and_feedback(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    calls = []
    def analyze(envelope, folder):
        calls.append(envelope)
        result = proposal(envelope, folder)
        if len(calls) == 1:
            result['parts'][0]['claims'][0]['evidence'][0]['quote'] = 'invented quote'
        else:
            assert 'quote is not present' in envelope['validation_feedback']
            assert envelope['previous_proposal']['parts'][0]['claims'][0]['evidence'][0]['quote'] == 'invented quote'
        return result
    result = process_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope,
        reconstruct=partial(run_knowledge_job, analyze=analyze),
        review=partial(review_knowledge_job, review=supported),
        prepare=lambda **kw: {'plan_id': 'plan'}, lint=lambda **kw: {'passed': True})
    assert result['status'] == 'publication_prepared'
    assert result['attempts'] == 3
    assert result['actions'][0]['status'] == 'validation_failed'
    assert not result['published']


def test_repeated_mechanical_failure_stops_at_durable_budget(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    def invalid(envelope, folder):
        result = proposal(envelope, folder)
        result['evidence_revision_id'] = 'wrong'
        return result
    kwargs = dict(config=cfg, job_id=job['job_id'], scope=scope, max_total_attempts=2,
                  reconstruct=partial(run_knowledge_job, analyze=invalid))
    result = process_knowledge_job(**kwargs)
    assert result['status'] == 'attempt_budget_reached'
    assert result['attempts'] == 2
    assert process_knowledge_job(**kwargs)['actions'] == []


def test_source_failure_is_not_retried(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    conn = connect(cfg.database_path)
    conn.execute("update transcript_segments set text='changed' where segment_id='0'")
    conn.commit(); conn.close()
    with pytest.raises(ValueError, match='source evidence changed'):
        process_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope,
            reconstruct=partial(run_knowledge_job, analyze=lambda *_: pytest.fail('must not send stale evidence')))
    conn = connect(cfg.database_path)
    assert conn.execute('select count(*) from knowledge_job_attempts').fetchone()[0] == 0
    conn.close()
