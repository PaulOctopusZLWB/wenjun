# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import json
import pytest
from personal_context_node.config import AppConfig
from personal_context_node.storage.sqlite import connect, initialize
from personal_context_node.attribution_skips import accept_attribution_skips, valid_skips
from personal_context_node.identity_review import identity_review_for_session, safe_llm_segments
from personal_context_node.session_finalize import finalize_session
from personal_context_node.speaker_review import upsert_segment_person_override


def fixture(tmp_path, main_ms=400000):
    cfg=AppConfig(data_dir=tmp_path/'data',obsidian_vault=tmp_path/'vault')
    c=connect(cfg.database_path);initialize(c)
    c.execute("insert into persons(person_id,display_name,person_type,is_self,created_at,updated_at) values ('p','Alice','contact',1,'now','now')")
    c.execute("insert into audio_files(audio_file_id,source_device,source_path,local_raw_path,sha256,duration_ms,recorded_at,imported_at,status) values('a','test','/test','/test','sha',500000,'2026-09-14T00:00:00+08:00','now','imported')")
    c.execute("insert into sessions(session_id,date_key,started_at,ended_at,source,segment_count,active_speech_ms,first_segment_id,created_at,updated_at) values('s','2026-09-14','2026-09-14T00:00:00+08:00','2026-09-14T00:10:00+08:00','test',9,416000,'0','now','now')")
    for i in range(9):
        c.execute("insert into transcript_segments(segment_id,audio_file_id,chunk_id,session_id,start_ms,end_ms,text,language,speaker,speaker_cluster_id,evidence_id) values(?, 'a', ?, 's', 0, ?, ?, 'zh','spk','spk',?)",
                  (str(i),str(i),main_ms if i==0 else 2000,'Main statement' if i==0 else 'handover text retained',f'e{i}'))
    upsert_segment_person_override(c,segment_id='0',person_id='p',person_label='Alice',now='now')
    c.execute("insert into session_participants values('s','p','present','manual',null,'now')")
    c.commit();c.close();return cfg


def test_skips_release_gate_and_export_evidence_without_person(tmp_path):
    cfg=fixture(tmp_path)
    assert not identity_review_for_session(config=cfg,session_id='s')['can_finalize']
    accept_attribution_skips(config=cfg,session_id='s',segment_ids=[str(i) for i in range(1,9)],reason='user-approved short handovers')
    assert identity_review_for_session(config=cfg,session_id='s')['can_finalize']
    result=finalize_session(config=cfg,session_id='s')
    data=json.loads(open(result['export_json_path']).read())
    assert len(data['segments'])==9
    skipped=[r for r in data['segments'] if r['identity_status']=='skipped_attribution']
    assert len(skipped)==8 and all(r['person_id'] is None and r['exclude_from_person_memory'] for r in skipped)
    assert all(r['text']=='handover text retained' and r['audio_url'] for r in skipped)
    c=connect(cfg.database_path)
    assert c.execute('select count(*) from persons').fetchone()[0]==1
    assert c.execute('select count(*) from person_voiceprints').fetchone()[0]==0
    c.close()


def test_skip_budget_is_cumulative_and_manual_identity_protected(tmp_path):
    cfg=fixture(tmp_path,main_ms=64000)  # total 80 s => 4 s allowance
    accept_attribution_skips(config=cfg,session_id='s',segment_ids=['1','2'],reason='short')
    with pytest.raises(ValueError,match='five percent'):
        accept_attribution_skips(config=cfg,session_id='s',segment_ids=['3'],reason='short')
    with pytest.raises(ValueError,match='manual'):
        accept_attribution_skips(config=cfg,session_id='s',segment_ids=['0'],reason='short')
    c=connect(cfg.database_path);assert len(valid_skips(c,'s'))==2;c.close()


def test_changed_evidence_invalidates_skip_and_new_manual_label_clears_it(tmp_path):
    cfg=fixture(tmp_path)
    accept_attribution_skips(config=cfg,session_id='s',segment_ids=['1','2'],reason='short')
    c=connect(cfg.database_path);c.execute("update transcript_segments set text='corrected words' where segment_id='1'")
    upsert_segment_person_override(c,segment_id='2',person_id='p',person_label='Alice',now='later')
    c.commit();assert not valid_skips(c,'s');c.close()


def test_skipped_identity_is_hidden_from_summary_and_attribution_view(tmp_path):
    cfg=fixture(tmp_path)
    accept_attribution_skips(config=cfg,session_id='s',segment_ids=['1'],reason='short')
    c=connect(cfg.database_path)
    # A later inference cannot turn an accepted handover into a person claim.
    upsert_segment_person_override(c,segment_id='1',person_id='p',person_label='Alice',now='later',source='voiceprint');c.commit()
    assert c.execute("select person_id from v_segment_attribution where segment_id='1'").fetchone()[0] is None
    row=dict(c.execute("select t.*,o.person_id from transcript_segments t join segment_person_overrides o using(segment_id) where t.segment_id='1'").fetchone());c.close()
    named,_=safe_llm_segments(config=cfg,session_id='s',segments=[row],include_speaker=True)
    unnamed,_=safe_llm_segments(config=cfg,session_id='s',segments=[row],include_speaker=False)
    assert named[0]['speaker']=='交接/归属未定'
    assert named[0]['exclude_from_person_memory'] and unnamed[0]['exclude_from_person_memory']


def test_rejects_wrong_scope_and_long_segment(tmp_path):
    cfg=fixture(tmp_path)
    with pytest.raises(ValueError,match='active'):
        accept_attribution_skips(config=cfg,session_id='s',segment_ids=['missing'],reason='short')
    c=connect(cfg.database_path);c.execute("update transcript_segments set end_ms=9000 where segment_id='1'");c.commit();c.close()
    with pytest.raises(ValueError,match='eight seconds'):
        accept_attribution_skips(config=cfg,session_id='s',segment_ids=['1'],reason='short')


def test_reviewed_membership_survives_automatic_matching_without_training_leak(tmp_path):
    from personal_context_node.speaker_embeddings import put_embedding, auto_attribute_enrolled, enroll_person
    cfg=fixture(tmp_path)
    c=connect(cfg.database_path)
    c.execute("insert into persons(person_id,display_name,person_type,is_self,created_at,updated_at) values ('q','Carol','contact',0,'now','now')")
    upsert_segment_person_override(c,segment_id='1',person_id='p',person_label='Alice',now='now',source='reviewed')
    upsert_segment_person_override(c,segment_id='2',person_id='q',person_label='Carol',now='now',source='manual')
    c.commit();c.close()
    for sid,vector in [('0',[1.,0.]),('1',[0.,1.]),('2',[0.,1.])]:
        put_embedding(config=cfg,segment_id=sid,vector=vector)
    auto_attribute_enrolled(config=cfg,session_id='s')
    c=connect(cfg.database_path)
    row=c.execute("select person_id,source from segment_person_overrides where segment_id='1'").fetchone()
    assert tuple(row)==('p','reviewed');c.close()
    assert enroll_person(config=cfg,person_id='p')['n_segments']==1
    with pytest.raises(ValueError,match='reviewed'):
        accept_attribution_skips(config=cfg,session_id='s',segment_ids=['1'],reason='short')


def test_large_identification_keeps_negative_feedback_and_last_segments(tmp_path):
    from personal_context_node.speaker_embeddings import put_embeddings_bulk, auto_attribute_enrolled
    cfg=fixture(tmp_path);c=connect(cfg.database_path)
    c.execute("insert into persons(person_id,display_name,person_type,is_self,created_at,updated_at) values ('q','Carol','contact',0,'now','now')")
    upsert_segment_person_override(c,segment_id='1',person_id='q',person_label='Carol',now='now')
    for i in range(530):
        sid=f'b{i:03}'
        c.execute("insert into transcript_segments(segment_id,audio_file_id,chunk_id,session_id,start_ms,end_ms,text,language,speaker,speaker_cluster_id,evidence_id) values(?,'a',?,'s',0,2000,'speech','zh','spk','spk',?)",(sid,sid,'e'+sid))
    c.execute("insert into segment_identity_negative_feedback values('b510','p','s','manual',null,'now')")
    c.commit();c.close()
    items=[('0',[1.,0.]),('1',[0.,1.])]+[(f'b{i:03}',[1.,0.] if i%2==0 else [0.,1.]) for i in range(530)]
    put_embeddings_bulk(config=cfg,items=items)
    result=auto_attribute_enrolled(config=cfg,session_id='s')
    assert result['assigned']==529
    c=connect(cfg.database_path)
    assert c.execute("select 1 from segment_person_overrides where segment_id='b510'").fetchone() is None
    assert c.execute("select person_id from segment_person_overrides where segment_id='b512'").fetchone()[0]=='p'
    assert c.execute("select person_id from segment_person_overrides where segment_id='b529'").fetchone()[0]=='q'
    c.close()
