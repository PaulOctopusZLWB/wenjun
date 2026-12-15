# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import json
import subprocess

import pytest

from personal_context_node.knowledge_publication import prepare_publication
from personal_context_node.knowledge_receipts import verify_publication, audit_publication
from personal_context_node.knowledge_coverage import reconcile_knowledge
from personal_context_node.storage.sqlite import connect
from test_knowledge_publication import ready


def git(vault, *args):
    return subprocess.run(['git', '-C', str(vault), *args], check=True, capture_output=True, text=True).stdout.strip()


def committed(tmp_path, segment_ids=None):
    cfg, vault, job = ready(tmp_path, segment_ids)
    (vault / 'tools').mkdir()
    (vault / 'tools/vault_lint.py').write_text("import json,sys; print(json.dumps({'errors':[], 'warnings':[], 'files':len(sys.argv)-2}))")
    git(vault, 'init')
    git(vault, 'add', 'AGENTS.md', 'tools/vault_lint.py')
    git(vault, '-c', 'user.name=PCN Test', '-c', 'user.email=pcn@example.invalid', 'commit', '-m', 'Fixture')
    plan = prepare_publication(config=cfg, job_id=job['job_id'])
    note = plan['files'][0]
    (vault / note['path']).write_text(note['content'])
    (vault / 'hot.md').write_text('New meeting reference')
    coverage = vault / '人物模型/PCN 会话覆盖审计.md'
    coverage.write_text(job['session_id'] + ' [[' + (vault / note['path']).stem + ']]')
    support = ['hot.md', '人物模型/PCN 会话覆盖审计.md']
    git(vault, 'add', note['path'], *support)
    git(vault, '-c', 'user.name=PCN Test', '-c', 'user.email=pcn@example.invalid', 'commit', '-m', 'Publication fixture')
    args = dict(config=cfg, plan_id=plan['plan_id'], commit_sha=git(vault, 'rev-parse', 'HEAD'),
                supporting_files=support, semantic_outcome='No stable person conclusion in fixture')
    return cfg, vault, plan, args


def test_receipt_verifies_files_commit_and_source_then_detects_later_correction(tmp_path):
    cfg, vault, plan, args = committed(tmp_path)
    receipt = verify_publication(**args)
    assert verify_publication(**args)['receipt_id'] == receipt['receipt_id']
    assert audit_publication(config=cfg, receipt_id=receipt['receipt_id'])['current']
    inventory = reconcile_knowledge(config=cfg, vault=vault)
    assert inventory['counts'] == {'published': 1}
    assert inventory['jobs_created'] == 0
    c = connect(cfg.database_path)
    assert c.execute('select status from knowledge_jobs').fetchone()[0] == 'published'
    c.execute("update transcript_segments set text='correction' where segment_id='0'"); c.commit(); c.close()
    audit = audit_publication(config=cfg, receipt_id=receipt['receipt_id'])
    assert not audit['current']
    assert 'source_changed' in audit['problems']


def test_uncommitted_edit_cannot_receive_success_receipt(tmp_path):
    cfg, vault, plan, args = committed(tmp_path)
    (vault / plan['files'][0]['path']).write_text('different')
    with pytest.raises(ValueError, match='differs from the publication commit'):
        verify_publication(**args)


def test_living_index_update_does_not_invalidate_immutable_meeting(tmp_path):
    cfg, vault, plan, args = committed(tmp_path)
    receipt = verify_publication(**args)
    (vault / 'hot.md').write_text('Next day update')
    audit = audit_publication(config=cfg, receipt_id=receipt['receipt_id'])
    assert audit['current']
    assert audit['supporting_changes'] == ['file_changed:hot.md']


def test_two_disjoint_publications_close_source_only_after_both_are_verified(tmp_path):
    from personal_context_node.knowledge_runner import run_knowledge_job
    from personal_context_node.knowledge_review import review_knowledge_job
    from test_knowledge_runner import proposal
    from test_knowledge_review import supported
    cfg, vault, first, args = committed(tmp_path, ['0'])
    receipt = verify_publication(**args)
    inventory = reconcile_knowledge(config=cfg, vault=vault)
    assert inventory['counts'] == {'partially_published': 1}
    assert inventory['sessions'][0]['publication_coverage']['remaining_segment_ids'] == [str(i) for i in range(1, 9)]
    assert audit_publication(config=cfg, receipt_id=receipt['receipt_id'])['current']
    c = connect(cfg.database_path)
    job = dict(c.execute("select * from knowledge_jobs where status='pending'").fetchone()); c.close()
    scope = {'evidence_revision_id': job['evidence_revision_id'], 'segment_ids': [str(i) for i in range(1, 9)], 'reason': 'Remaining source'}
    def remaining(envelope, folder):
        result = proposal(envelope, folder)
        result['parts'][0]['claims'][0].update(speaker_person_id=None,
            evidence=[{'segment_id': '1', 'quote': 'handover text retained'}])
        return result
    def check(envelope, draft, folder):
        result = supported(envelope, draft, folder)
        result['claim_checks'][0]['evidence'] = [{'segment_id': '1', 'quote': 'handover text retained'}]
        return result
    run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=remaining)
    review_knowledge_job(config=cfg, job_id=job['job_id'], review=check)
    second = prepare_publication(config=cfg, job_id=job['job_id'])
    old_text = (vault / first['files'][0]['path']).read_text()
    note = second['files'][0]
    assert '[[' + (vault / first['files'][0]['path']).stem + ']]' in note['content']
    (vault / note['path']).write_text(note['content'])
    (vault / 'hot.md').write_text('Additional source evidence')
    coverage = vault / '人物模型/PCN 会话覆盖审计.md'
    coverage.write_text(coverage.read_text() + '\n' + job['session_id'] + ' [[' + (vault / note['path']).stem + ']]')
    git(vault, 'add', note['path'], *args['supporting_files'])
    git(vault, '-c', 'user.name=PCN Test', '-c', 'user.email=pcn@example.invalid', 'commit', '-m', 'Remaining publication')
    verify_publication(**{**args, 'plan_id': second['plan_id'], 'commit_sha': git(vault, 'rev-parse', 'HEAD')})
    inventory = reconcile_knowledge(config=cfg, vault=vault)
    assert inventory['counts'] == {'published': 1}
    assert inventory['sessions'][0]['publication_coverage']['remaining_segment_ids'] == []
    assert (vault / first['files'][0]['path']).read_text() == old_text
    # A stale or damaged earlier note must reopen exactly its covered source.
    (vault / first['files'][0]['path']).write_text(old_text + '\nChanged historical content')
    inventory = reconcile_knowledge(config=cfg, vault=vault)
    assert inventory['counts'] == {'partially_published': 1}
    assert inventory['sessions'][0]['publication_coverage']['remaining_segment_ids'] == ['0']


def test_continuation_cannot_republish_already_covered_segments(tmp_path):
    from personal_context_node.knowledge_runner import run_knowledge_job
    from personal_context_node.knowledge_review import review_knowledge_job
    from test_knowledge_runner import proposal
    from test_knowledge_review import supported
    cfg, vault, plan, args = committed(tmp_path, ['0'])
    verify_publication(**args)
    reconcile_knowledge(config=cfg, vault=vault)
    c = connect(cfg.database_path)
    job = dict(c.execute("select * from knowledge_jobs where status='pending'").fetchone()); c.close()
    scope = {'evidence_revision_id': job['evidence_revision_id'], 'segment_ids': [str(i) for i in range(9)], 'reason': 'Incorrect overlapping scope'}
    run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=proposal)
    review_knowledge_job(config=cfg, job_id=job['job_id'], review=supported)
    with pytest.raises(ValueError, match='overlaps already published'):
        prepare_publication(config=cfg, job_id=job['job_id'])
