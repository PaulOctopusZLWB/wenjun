# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import pytest

from personal_context_node.evidence_ledger import snapshot_evidence, read_evidence
from personal_context_node.storage.sqlite import connect
from test_attribution_skips import fixture


def test_identical_source_reuses_revision_and_preserves_human_labels(tmp_path):
    cfg = fixture(tmp_path)
    first = snapshot_evidence(config=cfg)
    second = snapshot_evidence(config=cfg)
    assert first['created'] == second['unchanged'] == 1
    revision = first['revisions'][0]['revision_id']
    pack = read_evidence(config=cfg, revision_id=revision)
    assert len(pack['segments']) == 9
    assert pack['segments'][0]['eligible_for_person_claims']
    assert pack['segments'][1]['identity_status'] == 'anonymous'
    assert pack['publication'] == {'allowed': False, 'route': 'unreviewed'}
    c = connect(cfg.database_path)
    assert c.execute('select count(*) from evidence_revisions').fetchone()[0] == 1
    assert c.execute('select source from segment_person_overrides').fetchone()[0] == 'manual'
    c.close()


@pytest.mark.parametrize('change', [
    "update transcript_segments set text='corrected' where segment_id='0'",
    "update session_participants set status='absent'",
    "update audio_files set sha256='changed'",
    "update persons set display_name='Corrected name'",
    "update sessions set exclude_from_memory=1",
    "update transcript_segments set is_active=0 where segment_id='1'",
])
def test_source_changes_create_revision_without_rewriting_old_evidence(tmp_path, change):
    cfg = fixture(tmp_path)
    old_id = snapshot_evidence(config=cfg)['revisions'][0]['revision_id']
    old = read_evidence(config=cfg, revision_id=old_id)
    c = connect(cfg.database_path)
    c.execute(change); c.commit(); c.close()
    result = snapshot_evidence(config=cfg)
    assert result['changed'] == 1
    assert result['revisions'][0]['revision_id'] != old_id
    assert read_evidence(config=cfg, revision_id=old_id) == old


def test_absence_conflict_blocks_person_claims_but_keeps_text(tmp_path):
    cfg = fixture(tmp_path)
    c = connect(cfg.database_path)
    c.execute("update session_participants set status='absent'"); c.commit(); c.close()
    revision = snapshot_evidence(config=cfg)['revisions'][0]['revision_id']
    segment = read_evidence(config=cfg, revision_id=revision)['segments'][0]
    assert segment['identity_status'] == 'conflict'
    assert not segment['eligible_for_person_claims']
    assert segment['text'] == 'Main statement'


def test_unknown_session_does_not_leave_partial_snapshot(tmp_path):
    cfg = fixture(tmp_path)
    with pytest.raises(ValueError, match='unknown session'):
        snapshot_evidence(config=cfg, session_id='missing')
    c = connect(cfg.database_path)
    assert c.execute('select count(*) from evidence_revisions').fetchone()[0] == 0
    c.close()
