# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import json

import pytest

from personal_context_node.knowledge_coverage import reconcile_knowledge, knowledge_status
from personal_context_node.evidence_ledger import snapshot_evidence
from personal_context_node.storage.sqlite import connect
from test_attribution_skips import fixture

SID = 'ses_' + 'a' * 32


def setup(tmp_path):
    cfg = fixture(tmp_path)
    c = connect(cfg.database_path)
    # Fixture has no session foreign keys in its transcript/participant tables.
    c.execute('pragma foreign_keys=off')
    for table in ('sessions', 'transcript_segments', 'session_participants'):
        c.execute(f'update {table} set session_id=?', (SID,))
    c.commit(); c.close()
    vault = tmp_path / 'knowledge_vault'
    (vault / '人物模型').mkdir(parents=True)
    (vault / '进度汇报').mkdir()
    return cfg, vault


def test_references_are_not_publication_proof_and_jobs_are_idempotent(tmp_path):
    cfg, vault = setup(tmp_path)
    note = vault / '进度汇报/meeting.md'
    note.write_text(f'session_ids:\n  - {SID}\n')
    first = reconcile_knowledge(config=cfg, vault=vault)
    assert first['counts'] == {'referenced_unverified': 1}
    assert first['jobs_created'] == 1
    assert first['sessions'][0]['publication_verified'] is False
    assert reconcile_knowledge(config=cfg, vault=vault)['jobs_created'] == 0
    assert note.read_text() == f'session_ids:\n  - {SID}\n'


def test_explicit_exclusion_prevents_work_and_narrative_does_not(tmp_path):
    cfg, vault = setup(tmp_path)
    audit = vault / '人物模型/PCN 会话覆盖审计.md'
    audit.write_text(f'{SID} 排除，私人对话\n')
    assert reconcile_knowledge(config=cfg, vault=vault)['jobs_created'] == 1
    audit.write_text(f'| 2026-09-14 | `{SID}` | 09:00 | 9 | 排除，私人对话主导 | 不建项目日志 |\n')
    result = reconcile_knowledge(config=cfg, vault=vault)
    assert result['counts'] == {'excluded': 1}
    assert result['jobs_created'] == 0
    assert knowledge_status(config=cfg)['jobs'][0]['status'] == 'superseded'


@pytest.mark.parametrize('target', ['source', 'note'])
def test_changed_evidence_or_note_invalidates_old_job(tmp_path, target):
    cfg, vault = setup(tmp_path)
    note = vault / '进度汇报/meeting.md'
    note.write_text(SID)
    reconcile_knowledge(config=cfg, vault=vault)
    if target == 'note':
        note.write_text(SID + '\n补充信息')
    else:
        c = connect(cfg.database_path)
        c.execute("update transcript_segments set text='corrected' where segment_id='0'")
        c.commit(); c.close()
    result = reconcile_knowledge(config=cfg, vault=vault)
    assert result['jobs_created'] == 1
    assert {r['status'] for r in knowledge_status(config=cfg)['jobs']} == {'pending', 'superseded'}


def test_conflicting_exclusion_decisions_block_dispatch(tmp_path):
    cfg, vault = setup(tmp_path)
    audit = vault / '人物模型/PCN 会话覆盖审计.md'
    audit.write_text('\n'.join(f'| date | {SID} | time | 9 | {verdict} | note |'
                               for verdict in ['排除，私人', '已覆盖，工作会议']))
    result = reconcile_knowledge(config=cfg, vault=vault)
    assert result['counts'] == {'routing_conflict': 1}
    assert knowledge_status(config=cfg)['jobs'][0]['status'] == 'waiting_route_resolution'


def test_missing_vault_fails_without_creating_work(tmp_path):
    cfg, vault = setup(tmp_path)
    with pytest.raises(ValueError, match='does not exist'):
        reconcile_knowledge(config=cfg, vault=vault / 'missing')
    assert knowledge_status(config=cfg)['jobs'] == []


def test_restoring_previous_input_reactivates_its_work(tmp_path):
    cfg, vault = setup(tmp_path)
    note = vault / '进度汇报/meeting.md'
    note.write_text(SID)
    reconcile_knowledge(config=cfg, vault=vault)
    note.write_text(SID + '\nchanged')
    reconcile_knowledge(config=cfg, vault=vault)
    note.write_text(SID)
    result = reconcile_knowledge(config=cfg, vault=vault)
    assert result['jobs_created'] == 0
    assert result['jobs_reactivated'] == 1
    jobs = knowledge_status(config=cfg)['jobs']
    assert sum(r['count'] for r in jobs if r['status'] == 'pending') == 1


def test_new_snapshot_invalidates_work_before_next_vault_reconciliation(tmp_path):
    cfg, vault = setup(tmp_path)
    reconcile_knowledge(config=cfg, vault=vault)
    c = connect(cfg.database_path)
    c.execute("update transcript_segments set text='new correction' where segment_id='0'")
    c.commit(); c.close()
    snapshot_evidence(config=cfg)
    state = knowledge_status(config=cfg)
    assert state['counts'] == {'source_changed': 1}
    assert state['jobs'][0]['status'] == 'superseded'
