# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import json
import copy
from pathlib import Path

import pytest

from personal_context_node.knowledge_review import review_knowledge_job, proposal_digest, codex_review, reusable_claim_checks, quarantine_uncertain_claims
from personal_context_node.knowledge_runner import run_knowledge_job
from personal_context_node.storage.sqlite import connect
from test_knowledge_runner import job_fixture, proposal


def supported(envelope, draft, folder):
    return {'evidence_revision_id': envelope['evidence_revision_id'],
            'proposal_sha256': proposal_digest(draft),
            'claim_checks': [{'part_index': 0, 'claim_index': 0, 'verdict': 'supported',
                              'reason': 'Direct statement',
                              'evidence': [{'segment_id': '0', 'quote': 'Main statement'}]}],
            'missing_topics': [], 'route_supported': True, 'boundaries_supported': True,
            'privacy_pass': True, 'overall_reason': 'Test review'}


def test_reviewed_draft_still_requires_publication_plan(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=proposal)
    result = review_knowledge_job(config=cfg, job_id=job['job_id'], review=supported)
    assert result['status'] == 'semantic_reviewed'
    c = connect(cfg.database_path)
    stored = json.loads(c.execute('select result_json from knowledge_jobs').fetchone()[0])
    assert stored['publication_allowed'] is False
    assert stored['review']['claim_checks'][0]['verdict'] == 'supported'
    c.close()


@pytest.mark.parametrize('field', ['privacy_pass', 'route_supported', 'boundaries_supported'])
def test_failed_gate_requires_revision(tmp_path, field):
    cfg, vault, job, scope = job_fixture(tmp_path)
    run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=proposal)
    def reject(envelope, draft, folder):
        result = supported(envelope, draft, folder); result[field] = False
        return result
    result = review_knowledge_job(config=cfg, job_id=job['job_id'], review=reject)
    assert result['status'] == 'needs_revision'
    def repair(envelope, folder):
        assert envelope['review_feedback'][field] is False
        return proposal(envelope, folder)
    assert run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=repair)['status'] == 'draft_ready'


@pytest.mark.parametrize('fault', ['missing_claim', 'duplicate_claim', 'wrong_draft'])
def test_invalid_review_cannot_pass(tmp_path, fault):
    cfg, vault, job, scope = job_fixture(tmp_path)
    run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=proposal)
    def invalid(envelope, draft, folder):
        result = supported(envelope, draft, folder)
        if fault == 'missing_claim': result['claim_checks'] = []
        if fault == 'duplicate_claim': result['claim_checks'] *= 2
        if fault == 'invented_quote': result['claim_checks'][0]['evidence'][0]['quote'] = 'not in source'
        if fault == 'wrong_draft': result['proposal_sha256'] = 'different'
        return result
    with pytest.raises(ValueError):
        review_knowledge_job(config=cfg, job_id=job['job_id'], review=invalid)
    c = connect(cfg.database_path)
    assert c.execute('select status from knowledge_jobs').fetchone()[0] == 'draft_ready'
    c.close()


def test_review_transport_preserves_source_identity(tmp_path, monkeypatch):
    def command(argv, *, stdin_text, **kwargs):
        data = json.loads(stdin_text)
        assert data['source'][0][:2] == ['s0', 'p0']
        assert data['proposal']['parts'][0]['claims'][0]['evidence'][0]['segment_id'] == 's0'
        path = Path(argv[argv.index('--output-last-message') + 1])
        path.write_text(json.dumps({'claim_checks': [{'evidence': [{'segment_id': 's0', 'quote': 'text'}]}],
                                    'missing_topics': []}))
        return 0
    monkeypatch.setattr('personal_context_node.knowledge_review.run_command_logged', command)
    envelope = {'evidence_revision_id': 'revision', 'segments': [
        {'segment_id': 'actual', 'person_id': 'person', 'speaker': 'Alice', 'text': 'text'}]}
    draft = {'parts': [{'first_segment_id': 'actual', 'last_segment_id': 'actual', 'claims': [
        {'speaker_person_id': 'person', 'evidence': [{'segment_id': 'actual', 'quote': 'text'}]}]}]}
    result = codex_review(envelope, draft, tmp_path)
    assert result['claim_checks'][0]['evidence'][0]['segment_id'] == 'actual'
    assert draft['parts'][0]['claims'][0]['evidence'][0]['segment_id'] == 'actual'


def test_extra_review_check_becomes_unresolved_not_silent_approval(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=proposal)
    def extra(envelope, draft, folder):
        result = supported(envelope, draft, folder)
        result['claim_checks'].append({**result['claim_checks'][0], 'claim_index': 9})
        return result
    assert review_knowledge_job(config=cfg, job_id=job['job_id'], review=extra)['status'] == 'needs_revision'
    c = connect(cfg.database_path)
    report = json.loads(c.execute('select result_json from knowledge_jobs').fetchone()[0])['review']
    assert len(report['claim_checks']) == 1
    assert len(report['missing_topics']) == 1
    c.close()


def test_mismatched_review_quote_becomes_uncertain_not_approval(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=proposal)
    def incorrect(envelope, draft, folder):
        result = supported(envelope, draft, folder)
        result['claim_checks'][0]['evidence'][0]['quote'] = 'not in this segment'
        return result
    result = review_knowledge_job(config=cfg, job_id=job['job_id'], review=incorrect)
    assert result['status'] == 'needs_revision'
    c = connect(cfg.database_path)
    report = json.loads(c.execute('select result_json from knowledge_jobs').fetchone()[0])['review']
    assert report['claim_checks'][0]['verdict'] == 'uncertain'
    assert '引用与该片段原文不一致' in report['claim_checks'][0]['reason']
    c.close()


def test_claim_cache_requires_exact_claim_source_and_scope():
    envelope = {'evidence_revision_id': 'ev', 'scope_fingerprint': 'scope',
                'segments': [{'segment_id': '0', 'text': 'Main statement'}]}
    draft = {'evidence_revision_id': 'ev', 'scope_fingerprint': 'scope',
             'parts': [{'claims': [{'kind': 'observation', 'text': 'Statement', 'speaker_person_id': None,
                                  'evidence': [{'segment_id': '0', 'quote': 'Main statement'}]}]}]}
    report = supported(envelope, draft, None)
    previous = {'previous_proposal': draft, 'review_feedback': report}
    assert len(reusable_claim_checks(envelope, draft, previous)) == 1
    changed = copy.deepcopy(draft); changed['parts'][0]['claims'][0]['text'] = 'Different claim'
    assert reusable_claim_checks(envelope, changed, previous) == []
    assert reusable_claim_checks({**envelope, 'evidence_revision_id': 'changed'}, draft, previous) == []
    assert reusable_claim_checks({**envelope, 'scope_fingerprint': 'changed'}, draft, previous) == []
    report['claim_checks'][0]['verdict'] = 'uncertain'
    assert reusable_claim_checks(envelope, draft, previous) == []


@pytest.mark.parametrize('count,privacy,allowed', [(20, True, True), (2, True, False), (20, False, False)])
def test_partial_release_keeps_uncertain_claim_out_of_facts(tmp_path, count, privacy, allowed):
    cfg, vault, job, scope = job_fixture(tmp_path)
    def many(envelope, folder):
        result = proposal(envelope, folder)
        result['parts'][0]['claims'] = [copy.deepcopy(result['parts'][0]['claims'][0]) for _ in range(count)]
        return result
    run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=many)
    def check(envelope, draft, folder):
        result = supported(envelope, draft, folder)
        item = result['claim_checks'][0]
        result['claim_checks'] = [{**copy.deepcopy(item), 'claim_index': i,
                                  'verdict': 'uncertain' if i == 0 else 'supported'} for i in range(count)]
        result['privacy_pass'] = privacy
        return result
    review_knowledge_job(config=cfg, job_id=job['job_id'], review=check)
    result = quarantine_uncertain_claims(config=cfg, job_id=job['job_id'])
    if not allowed:
        assert result is None
        return
    assert result['retained_claims'] == count - 1
    assert result['unresolved_claims'] == 1
    c = connect(cfg.database_path)
    receipt = json.loads(c.execute('select result_json from knowledge_jobs').fetchone()[0])
    assert len(receipt['proposal']['parts'][0]['claims']) == count - 1
    assert '暂不采纳为事实' in receipt['proposal']['unresolved_questions'][-1]
    assert receipt['quarantined_claims'][0]['review']['verdict'] == 'uncertain'
    c.close()
