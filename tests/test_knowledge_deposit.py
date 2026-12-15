# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import hashlib
import subprocess

import pytest

from personal_context_node.knowledge_deposit import prepare_deposit, apply_deposit
from personal_context_node.knowledge_publication import prepare_publication
from personal_context_node.knowledge_context import read_context_notes
from personal_context_node.knowledge_runner import run_knowledge_job
from personal_context_node.knowledge_review import review_knowledge_job
from test_knowledge_runner import job_fixture, proposal
from test_knowledge_review import supported
from personal_context_node.storage.sqlite import connect
from test_knowledge_publication import ready
from test_knowledge_receipts import git


def bundle_fixture(tmp_path):
    cfg, vault, job = ready(tmp_path)
    (vault / 'tools').mkdir()
    (vault / 'tools/vault_lint.py').write_text("import json,sys; print(json.dumps({'errors':[], 'warnings':[], 'files':len(sys.argv)-2}))")
    (vault / 'hot.md').write_text('Existing current context')
    coverage = vault / '人物模型/PCN 会话覆盖审计.md'
    coverage.write_text('Existing coverage')
    git(vault, 'init'); git(vault, 'config', 'user.name', 'PCN Test'); git(vault, 'config', 'user.email', 'pcn@example.invalid')
    git(vault, 'add', 'AGENTS.md', 'tools/vault_lint.py', 'hot.md', '人物模型/PCN 会话覆盖审计.md')
    git(vault, 'commit', '-m', 'Initial fixture')
    plan = prepare_publication(config=cfg, job_id=job['job_id'])
    title = (vault / plan['files'][0]['path']).stem
    changes = [{'path': rel, 'expected_sha256': hashlib.sha256((vault / rel).read_bytes()).hexdigest(), 'content': content}
               for rel, content in [('hot.md', 'Current meeting [[' + title + ']]'),
               ('人物模型/PCN 会话覆盖审计.md', job['session_id'] + ' [[' + title + ']]')]]
    bundle = prepare_deposit(config=cfg, plan_id=plan['plan_id'], supporting_changes=changes,
                              semantic_outcome='No stable conclusion to promote in fixture')
    return cfg, vault, plan, bundle


def test_scoped_deposit_preserves_unrelated_staged_work(tmp_path):
    cfg, vault, plan, bundle = bundle_fixture(tmp_path)
    (vault / 'unrelated.md').write_text('user work'); git(vault, 'add', 'unrelated.md')
    receipt = apply_deposit(config=cfg, bundle_id=bundle['bundle_id'])
    assert receipt['plan_id'] == plan['plan_id']
    assert (vault / plan['files'][0]['path']).read_text() == plan['files'][0]['content']
    assert git(vault, 'diff', '--cached', '--name-only') == 'unrelated.md'
    head = git(vault, 'rev-parse', 'HEAD')
    assert apply_deposit(config=cfg, bundle_id=bundle['bundle_id'])['receipt_id'] == receipt['receipt_id']
    assert git(vault, 'rev-parse', 'HEAD') == head
    c = connect(cfg.database_path)
    assert c.execute('select status from knowledge_jobs').fetchone()[0] == 'published'
    c.close()


def test_overlapping_user_edit_stops_before_any_write(tmp_path):
    cfg, vault, plan, bundle = bundle_fixture(tmp_path)
    (vault / 'hot.md').write_text('User edit')
    with pytest.raises(ValueError, match='pre-existing uncommitted changes'):
        apply_deposit(config=cfg, bundle_id=bundle['bundle_id'])
    assert (vault / 'hot.md').read_text() == 'User edit'
    assert not (vault / plan['files'][0]['path']).exists()


def test_commit_failure_rolls_back_only_owned_changes(tmp_path, monkeypatch):
    cfg, vault, plan, bundle = bundle_fixture(tmp_path)
    original = subprocess.run
    def fail_commit(args, **kwargs):
        if 'commit' in args:
            raise subprocess.CalledProcessError(1, args)
        return original(args, **kwargs)
    monkeypatch.setattr('personal_context_node.knowledge_deposit.subprocess.run', fail_commit)
    with pytest.raises(subprocess.CalledProcessError):
        apply_deposit(config=cfg, bundle_id=bundle['bundle_id'])
    assert (vault / 'hot.md').read_text() == 'Existing current context'
    assert not (vault / plan['files'][0]['path']).exists()
    assert git(vault, 'status', '--porcelain') == ''


def test_retry_after_commit_recovers_receipt_without_rewriting(tmp_path, monkeypatch):
    cfg, vault, plan, bundle = bundle_fixture(tmp_path)
    from personal_context_node.knowledge_receipts import verify_publication
    def fail(**kwargs):
        raise RuntimeError('simulated crash before receipt')
    monkeypatch.setattr('personal_context_node.knowledge_deposit.verify_publication', fail)
    with pytest.raises(RuntimeError, match='simulated crash'):
        apply_deposit(config=cfg, bundle_id=bundle['bundle_id'])
    head = git(vault, 'rev-parse', 'HEAD')
    monkeypatch.setattr('personal_context_node.knowledge_deposit.verify_publication', verify_publication)
    result = apply_deposit(config=cfg, bundle_id=bundle['bundle_id'])
    assert result['commit_sha'] == head
    assert git(vault, 'rev-parse', 'HEAD') == head


def test_context_note_can_be_intentionally_updated_in_same_deposit(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    (vault / 'AGENTS.md').write_text('Test contract')
    (vault / 'hot.md').write_text('Prior context')
    (vault / '人物模型/PCN 会话覆盖审计.md').write_text('Prior coverage')
    (vault / 'tools').mkdir()
    (vault / 'tools/vault_lint.py').write_text("import json,sys; print(json.dumps({'errors':[], 'warnings':[], 'files':len(sys.argv)-2}))")
    git(vault, 'init'); git(vault, 'config', 'user.name', 'PCN Test'); git(vault, 'config', 'user.email', 'pcn@example.invalid')
    git(vault, 'add', 'AGENTS.md', 'hot.md', '人物模型/PCN 会话覆盖审计.md', 'tools/vault_lint.py')
    git(vault, 'commit', '-m', 'Initial context fixture')
    scope['historical_context'] = read_context_notes(vault=vault, specifications=[{'path': 'hot.md'}])
    run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=proposal)
    review_knowledge_job(config=cfg, job_id=job['job_id'], review=supported)
    plan = prepare_publication(config=cfg, job_id=job['job_id'])
    title = (vault / plan['files'][0]['path']).stem
    changes = [{'path': rel, 'expected_sha256': hashlib.sha256((vault / rel).read_bytes()).hexdigest(), 'content': text}
               for rel, text in [('hot.md', 'Updated context [[' + title + ']]'),
                 ('人物模型/PCN 会话覆盖审计.md', job['session_id'] + ' [[' + title + ']]')]]
    bundle = prepare_deposit(config=cfg, plan_id=plan['plan_id'], supporting_changes=changes,
                             semantic_outcome='Update current context from meeting evidence')
    receipt = apply_deposit(config=cfg, bundle_id=bundle['bundle_id'])
    assert apply_deposit(config=cfg, bundle_id=bundle['bundle_id'])['receipt_id'] == receipt['receipt_id']
