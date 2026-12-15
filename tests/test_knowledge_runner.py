# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import json
from pathlib import Path

import pytest

from personal_context_node.evidence_ledger import snapshot_evidence
from personal_context_node.knowledge_coverage import reconcile_knowledge
from personal_context_node.knowledge_runner import run_knowledge_job, codex_analyze
from personal_context_node.storage.sqlite import connect
from test_knowledge_coverage import setup, SID


def job_fixture(tmp_path):
    cfg, vault = setup(tmp_path)
    reconcile_knowledge(config=cfg, vault=vault)
    c = connect(cfg.database_path)
    job = dict(c.execute('select * from knowledge_jobs').fetchone())
    c.close()
    scope = {'evidence_revision_id': job['evidence_revision_id'],
             'segment_ids': [str(i) for i in range(9)], 'reason': 'Test work meeting'}
    return cfg, vault, job, scope


def proposal(envelope, folder):
    segments = envelope['segments']
    return {'evidence_revision_id': envelope['evidence_revision_id'],
            'scope_fingerprint': envelope['scope_fingerprint'], 'route': 'work',
            'title': 'Meeting', 'unresolved_questions': [], 'parts': [{
                'title': 'Discussion', 'first_segment_id': segments[0]['segment_id'],
                'last_segment_id': segments[-1]['segment_id'], 'claims': [{
                    'kind': 'observation', 'text': 'Statement', 'speaker_person_id': 'p',
                    'evidence': [{'segment_id': '0', 'quote': 'Main statement'}],
                }],
            }]}


def test_valid_draft_is_version_bound_and_not_published(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    result = run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=proposal)
    assert result['status'] == 'draft_ready'
    c = connect(cfg.database_path)
    stored = json.loads(c.execute('select result_json from knowledge_jobs').fetchone()[0])
    assert stored['publication_allowed'] is False
    assert stored['semantic_validation'] == 'pending'
    assert c.execute('select status from knowledge_job_attempts').fetchone()[0] == 'draft_ready'
    assert not list((vault / '进度汇报').iterdir())
    second = run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope,
                               analyze=lambda *_: pytest.fail('must not call again'))
    assert second['reused']
    c.close()


@pytest.mark.parametrize('corruption', ['quote', 'speaker', 'revision', 'gap', 'unknown_reference'])
def test_invalid_output_never_becomes_ready(tmp_path, corruption):
    cfg, vault, job, scope = job_fixture(tmp_path)
    def analyze(envelope, folder):
        result = proposal(envelope, folder)
        claim = result['parts'][0]['claims'][0]
        if corruption == 'quote': claim['evidence'][0]['quote'] = 'invented words'
        if corruption == 'speaker': claim['speaker_person_id'] = 'wrong-person'
        if corruption == 'revision': result['evidence_revision_id'] = 'stale'
        if corruption == 'gap': result['parts'][0]['last_segment_id'] = '7'
        if corruption == 'unknown_reference': claim['evidence'][0]['segment_id'] = 'missing'
        return result
    with pytest.raises(ValueError):
        run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=analyze)
    c = connect(cfg.database_path)
    row = c.execute('select status,result_json from knowledge_jobs').fetchone()
    assert tuple(row) == ('failed', None)
    assert c.execute('select status from knowledge_job_attempts').fetchone()[0] == 'failed'
    c.close()


def test_human_edit_during_analysis_rejects_stale_output(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    def analyze(envelope, folder):
        c = connect(cfg.database_path)
        c.execute("update transcript_segments set text='human correction' where segment_id='0'")
        c.commit(); c.close()
        snapshot_evidence(config=cfg)
        return proposal(envelope, folder)
    with pytest.raises(ValueError, match='source evidence changed'):
        run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=analyze)
    c = connect(cfg.database_path)
    assert c.execute('select status from knowledge_jobs').fetchone()[0] == 'superseded'
    c.close()


def test_concurrent_runner_is_rejected(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    def analyze(envelope, folder):
        with pytest.raises(ValueError, match='already running'):
            run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=proposal)
        return proposal(envelope, folder)
    run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=analyze)


def test_scoped_prompt_omits_other_text_and_local_audio_paths(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    scope['segment_ids'] = ['0']
    def analyze(envelope, folder):
        assert len(envelope['segments']) == 1
        assert envelope['omitted_segment_count'] == 8
        assert '/test' not in json.dumps(envelope)
        assert 'handover text retained' not in json.dumps(envelope)
        return proposal(envelope, folder)
    run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=analyze)


def test_stale_vault_is_detected_even_without_reconciliation(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    (vault / '进度汇报/late.md').write_text(SID)
    with pytest.raises(ValueError, match='vault context changed'):
        run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope,
                          analyze=lambda *_: pytest.fail('must not send stale context'))


def test_codex_transport_restores_exact_source_ids(tmp_path, monkeypatch):
    def command(argv, *, stdin_text, timeout_seconds, stdout_path, stderr_path):
        data = json.loads(stdin_text)
        assert data['segments'][0][0] == 's0'
        assert data['segments'][0][2] == 'p0'
        assert 'real-source-segment' not in stdin_text
        assert 'real-person' not in stdin_text
        output = Path(argv[argv.index('--output-last-message') + 1])
        output.write_text(json.dumps({
            'parts': [{'first_segment_id': 's0', 'last_segment_id': 's0',
                       'claims': [{'speaker_person_id': 'p0', 'evidence': [{'segment_id': 's0', 'quote': 'hello'}]}]}],
        }))
        return 0
    monkeypatch.setattr('personal_context_node.knowledge_runner.run_command_logged', command)
    envelope = {'evidence_revision_id': 'ev_test', 'scope_fingerprint': 'scope', 'segments': [{
        'segment_id': 'real-source-segment', 'start_at': None, 'person_id': 'real-person',
        'speaker': 'Alice', 'text': 'hello', 'eligible_for_person_claims': True,
    }]}
    result = codex_analyze(envelope, tmp_path)
    part = result['parts'][0]
    assert part['first_segment_id'] == part['last_segment_id'] == 'real-source-segment'
    assert part['claims'][0]['evidence'][0]['segment_id'] == 'real-source-segment'
    assert part['claims'][0]['speaker_person_id'] == 'real-person'


@pytest.mark.parametrize('kind,person,local,allowed', [
    ('interpretation', None, True, True), ('observation', None, True, False),
    ('open_question', None, True, True), ('open_question', 'p', True, False),
    ('open_question', None, False, False), ('decision', None, True, False),
    ('action', None, True, False),
    ('interpretation', 'p', True, False), ('interpretation', None, False, False),
])
def test_cross_topic_context_requires_explicit_unattributed_synthesis(tmp_path, kind, person, local, allowed):
    cfg, vault, job, scope = job_fixture(tmp_path)
    def synthesize(envelope, folder):
        result = proposal(envelope, folder)
        claim = result['parts'][0]['claims'][0]
        claim.update(kind=kind, speaker_person_id=person)
        if local: claim['evidence'].append({'segment_id': '1', 'quote': 'handover text retained'})
        result['parts'] = [
            {'title': 'Earlier topic', 'first_segment_id': '0', 'last_segment_id': '0', 'claims': []},
            {'title': 'Later synthesis', 'first_segment_id': '1', 'last_segment_id': '8', 'claims': [claim]},
        ]
        return result
    if allowed:
        assert run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=synthesize)['status'] == 'draft_ready'
    else:
        with pytest.raises(ValueError, match='outside its meeting part'):
            run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=synthesize)
