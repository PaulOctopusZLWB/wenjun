# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import pytest

from personal_context_node.batch_processing import _rows, reference_bank
from personal_context_node.evidence_ledger import build_evidence
from personal_context_node.identity_acceptance import record_acceptances, reference_proof, valid_acceptances
from personal_context_node.speaker_embeddings import put_embeddings_bulk
from personal_context_node.speaker_review import upsert_segment_person_override
from personal_context_node.storage.sqlite import connect
from test_attribution_skips import fixture


def prepared(tmp_path):
    cfg = fixture(tmp_path, main_ms=5000)
    put_embeddings_bulk(config=cfg, items=[('0', [1., 0.]), ('1', [1., 0.]), ('2', [1., 0.])])
    c = connect(cfg.database_path)
    for sid in ['1', '2']:
        upsert_segment_person_override(c, segment_id=sid, person_id='p', person_label='Alice', now='now', source='voiceprint')
    c.commit()
    group = {'voice_id': 'g', 'segment_ids': ['1'], 'accepted_match': True,
             'score': 1., 'margin': .3, 'cohesion': 1., 'center': [1., 0.], 'embedding_model': 'cam++',
             'reference_proof': reference_proof(c, ['0'], 'p'),
             'acceptance_inputs': {'score': 1., 'margin': .3, 'cohesion': 1., 'anchored_person_ids': []}}
    plan = {'session_id': 's', 'status': 'completed', 'issues': [], 'rows': _rows(c, 's'),
            'groups': [group], 'assignments': {'1': {'source': 'voiceprint', 'voice_id': 'g', 'person_id': 'p'}}}
    return cfg, c, plan


def test_certificate_promotes_only_accepted_segments_without_training_on_them(tmp_path):
    cfg, c, plan = prepared(tmp_path)
    assert record_acceptances(c, plan) == 1
    c.commit()
    segments = {s['segment_id']: s for s in build_evidence(c, 's')['segments']}
    assert segments['1']['identity_status'] == 'auto_accepted'
    assert segments['1']['eligible_for_person_claims']
    assert not segments['2']['eligible_for_person_claims']
    assert c.execute("select source from segment_person_overrides where segment_id='1'").fetchone()[0] == 'voiceprint'
    bank = reference_bank(c)[('cam++', 2)]
    assert all(r['segment_id'] == '0' for proof in bank['proofs'] for r in proof)
    c.execute('delete from knowledge_dirty_sessions'); c.commit()
    record_acceptances(c, plan); c.commit()
    assert c.execute('select count(*) from speaker_identity_decisions').fetchone()[0] == 1
    assert c.execute('select count(*) from knowledge_dirty_sessions').fetchone()[0] == 0
    c.close()


@pytest.mark.parametrize('change', [
    "update transcript_segments set start_ms=1 where segment_id='1'",
    "update segment_person_overrides set person_id=null where segment_id='0'",
    "update session_participants set status='absent'",
    "insert into segment_identity_negative_feedback values('0','p','s','manual','not this person','now')",
])
def test_changed_voice_or_human_reference_invalidates_acceptance(tmp_path, change):
    cfg, c, plan = prepared(tmp_path)
    record_acceptances(c, plan); c.commit()
    assert valid_acceptances(c, 's')
    c.execute(change); c.commit()
    assert valid_acceptances(c, 's') == {}
    c.close()


def test_failed_plan_or_unsubstantiated_score_cannot_be_accepted(tmp_path):
    cfg, c, plan = prepared(tmp_path)
    plan['status'] = 'anonymous_pending'
    with pytest.raises(ValueError, match='completed clean'):
        record_acceptances(c, plan)
    plan['status'] = 'completed'
    plan['groups'][0]['acceptance_inputs']['score'] = .9
    with pytest.raises(ValueError, match='differs from reference'):
        record_acceptances(c, plan)
    c.close()


def test_undated_reference_cannot_leak_into_date_heldout_evaluation(tmp_path):
    cfg, c, plan = prepared(tmp_path)
    assert reference_bank(c)
    assert reference_bank(c, before_day='2026-09-01') == {}
    c.close()


def test_reference_correction_dirties_other_dependent_session(tmp_path):
    cfg, c, plan = prepared(tmp_path)
    c.execute("update sessions set first_segment_id='1' where session_id='s'")
    c.execute("""insert into sessions(session_id,date_key,started_at,ended_at,source,
      segment_count,active_speech_ms,first_segment_id,created_at,updated_at)
      values('ref','2026-09-13','2026-09-13T01:00:00+08:00','2026-09-13T02:00:00+08:00','test',1,5000,'0','now','now')""")
    c.execute("update transcript_segments set session_id='ref' where segment_id='0'")
    record_acceptances(c, plan); c.commit()
    c.execute('delete from knowledge_dirty_sessions'); c.commit()
    c.execute("update segment_person_overrides set person_id=null where segment_id='0'"); c.commit()
    assert 's' in {r[0] for r in c.execute('select session_id from knowledge_dirty_sessions')}
    assert valid_acceptances(c, 's') == {}
    c.close()
