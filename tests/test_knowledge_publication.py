# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import json

import pytest
import yaml

from personal_context_node.knowledge_publication import prepare_publication, lint_publication_plan
from personal_context_node.knowledge_review import review_knowledge_job
from personal_context_node.knowledge_runner import run_knowledge_job
from personal_context_node.storage.sqlite import connect
from test_knowledge_runner import job_fixture, proposal
from test_knowledge_review import supported


def ready(tmp_path, segment_ids=None):
    cfg, vault, job, scope = job_fixture(tmp_path)
    if segment_ids is not None:
        scope['segment_ids'] = segment_ids
    (vault / 'AGENTS.md').write_text('Test vault contract')
    run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=proposal)
    review_knowledge_job(config=cfg, job_id=job['job_id'], review=supported)
    return cfg, vault, job


def test_plan_is_idempotent_and_leaves_vault_untouched(tmp_path):
    cfg, vault, job = ready(tmp_path)
    first = prepare_publication(config=cfg, job_id=job['job_id'])
    second = prepare_publication(config=cfg, job_id=job['job_id'])
    assert first['plan_id'] == second['plan_id']
    assert list((vault / '进度汇报').iterdir()) == []
    content = first['files'][0]['content']
    assert '\ntags:\n  - project/work' in content
    fm = yaml.safe_load(content.split('---', 2)[1])
    assert fm['type'] == 'meeting-log'
    assert fm['session_ids'] == [job['session_id']]
    assert first['evidence_revision_id'] in content
    assert '来源：`0`' in content
    assert first['remaining_checks']
    c = connect(cfg.database_path)
    assert c.execute('select count(*) from knowledge_publication_plans').fetchone()[0] == 1
    c.close()


def test_old_note_is_never_overwritten(tmp_path):
    cfg, vault, job = ready(tmp_path)
    plan = prepare_publication(config=cfg, job_id=job['job_id'])
    target = vault / plan['files'][0]['path']
    target.write_text('Historical body')
    with pytest.raises(ValueError, match='already exists'):
        prepare_publication(config=cfg, job_id=job['job_id'])
    assert target.read_text() == 'Historical body'


def test_source_change_blocks_publication_plan(tmp_path):
    cfg, vault, job = ready(tmp_path)
    c = connect(cfg.database_path)
    c.execute("update transcript_segments set text='corrected' where segment_id='0'")
    c.commit(); c.close()
    with pytest.raises(ValueError, match='source evidence changed'):
        prepare_publication(config=cfg, job_id=job['job_id'])


def test_draft_without_semantic_review_cannot_produce_plan(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=proposal)
    with pytest.raises(ValueError, match='semantically reviewed'):
        prepare_publication(config=cfg, job_id=job['job_id'])


def test_forged_ready_status_does_not_bypass_failed_review(tmp_path):
    cfg, vault, job = ready(tmp_path)
    c = connect(cfg.database_path)
    receipt = json.loads(c.execute('select result_json from knowledge_jobs').fetchone()[0])
    receipt['review']['privacy_pass'] = False
    c.execute('update knowledge_jobs set result_json=?', (json.dumps(receipt),))
    c.commit(); c.close()
    with pytest.raises(ValueError, match='does not permit'):
        prepare_publication(config=cfg, job_id=job['job_id'])


def test_lint_runs_only_in_stage_and_rejects_zero_file_success(tmp_path):
    cfg, vault, job = ready(tmp_path)
    tools = vault / 'tools'; tools.mkdir()
    script = tools / 'vault_lint.py'
    script.write_text("import json; print(json.dumps({'errors':[], 'warnings':[], 'files':0}))")
    plan = prepare_publication(config=cfg, job_id=job['job_id'])
    with pytest.raises(ValueError, match='did not inspect all'):
        lint_publication_plan(config=cfg, plan_id=plan['plan_id'])
    assert not list((vault / '进度汇报').iterdir())
    script.write_text("import json; print(json.dumps({'errors':[], 'warnings':[], 'files':1}))")
    result = lint_publication_plan(config=cfg, plan_id=plan['plan_id'])
    assert result['passed']
    assert result['scope'] == 'new_notes_only'
    assert not list((vault / '进度汇报').iterdir())


def test_contract_change_invalidates_plan(tmp_path):
    cfg, vault, job = ready(tmp_path)
    plan = prepare_publication(config=cfg, job_id=job['job_id'])
    (vault / 'AGENTS.md').write_text('Changed contract')
    with pytest.raises(ValueError, match='contract changed'):
        lint_publication_plan(config=cfg, plan_id=plan['plan_id'])


def test_partial_source_plan_records_exact_scope_without_closing_session(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    scope['segment_ids'] = ['0']
    (vault / 'AGENTS.md').write_text('Test vault contract')
    run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=proposal)
    review_knowledge_job(config=cfg, job_id=job['job_id'], review=supported)
    plan = prepare_publication(config=cfg, job_id=job['job_id'])
    assert plan['covered_segment_ids'] == ['0']
    assert plan['source_segment_count'] == 9
    c = connect(cfg.database_path)
    assert c.execute('select count(*) from knowledge_publication_plans').fetchone()[0] == 1
    assert c.execute('select state from knowledge_coverage').fetchone()[0] != 'published'
    c.close()
