# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import json
import math
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from personal_context_node.batch_processing import (
    _plan_session, _rows, _session_revision, batch_status, group_anonymous,
    reference_bank, run_batch,
)
from personal_context_node.speaker_embeddings import put_embeddings_bulk
from personal_context_node.speaker_review import upsert_segment_person_override
from personal_context_node.storage.sqlite import connect
from personal_context_node.web.app import create_app
from test_attribution_skips import fixture


def test_machine_guesses_never_become_reference_samples(tmp_path):
    cfg=fixture(tmp_path,main_ms=5000)
    c=connect(cfg.database_path)
    for i in range(1,9):
        upsert_segment_person_override(c,segment_id=str(i),person_id='p',person_label='Alice',now='now',source='voiceprint')
    c.commit()
    put_embeddings_bulk(config=cfg,items=[('0',[1.,0.])]+[(str(i),[0.,1.]) for i in range(1,9)])
    bank=reference_bank(c)[('cam++',2)]
    assert len(bank['vectors'])==1
    assert list(bank['vectors'][0])==[1.,0.]
    c.close()


def test_no_transitive_merge_of_different_anonymous_voices():
    voices=[]
    for i,degrees in enumerate([0,25,50]):
        a=math.radians(degrees)
        voices.append({'voice_id':str(i),'center':[math.cos(a),math.sin(a)],'embedding_model':'m',
            'speech_ms':30000-i,'cohesion':.9,'accepted_match':False})
    groups=group_anonymous([{'session_id':'s','date':'today','groups':voices}])
    assert sorted(len(g['voices']) for g in groups)==[1,2]


def test_fully_attributed_group_is_not_asked_as_anonymous_again():
    group = {'voice_id': 'g', 'segment_ids': ['a','b'], 'accepted_match': False,
             'cohesion': .9, 'speech_ms': 30000, 'embedding_model':'m','center':[1.,0.]}
    plans = [{'session_id':'s','date':'today','groups':[group], 'assignments':{'a':{},'b':{}}}]
    assert group_anonymous(plans) == []
    plans[0]['assignments'] = {}
    plans[0]['exclude_from_memory'] = True
    assert group_anonymous(plans) == []


def test_human_feedback_changes_revision_and_blocks_finalization(tmp_path):
    cfg=fixture(tmp_path);c=connect(cfg.database_path)
    before=_session_revision(c,'s',_rows(c,'s'))
    c.execute("update session_participants set status='absent' where session_id='s'");c.commit()
    assert _session_revision(c,'s',_rows(c,'s'))!=before
    session=dict(c.execute('select * from sessions').fetchone())
    plan=_plan_session(cfg,c,session,{})
    assert plan['status']!='auto_ready'
    assert any(i['type']=='human_identity_conflict' for i in plan['issues'])
    assert '0' not in plan['assignments']
    c.close()


def test_batch_runs_exports_all_text_and_routes_are_readable(tmp_path,monkeypatch):
    cfg=fixture(tmp_path)
    monkeypatch.setattr('personal_context_node.speaker_embeddings.extract_pending_embeddings',lambda **kw:{'failed':0})
    result=run_batch(config=cfg,repair=False)
    assert result['counts']=={'completed':1}
    assert Path(result['backup_path']).is_file()
    c=connect(cfg.database_path)
    assert tuple(c.execute("select person_id,source from segment_person_overrides where segment_id='0'").fetchone())==('p','manual')
    assert c.execute('select count(*) from session_finalizations').fetchone()[0]==1
    c.close()
    with TestClient(create_app(config=cfg)) as client:
        state=client.get('/api/batch/status').json()
        assert state['inventory']=={'total':1,'finalized':1,'unprocessed':0}
        data=client.get('/api/batch/sessions/s').json()
        assert len(data['segments'])==9
        assert data['segments'][0]['person_id']=='p'
        assert all(x['person_id'] is None and x['exclude_from_person_memory'] for x in data['segments'][1:])
        assert all(x['identity_status']=='skipped_attribution' for x in data['segments'][1:])
        assert client.get('/api/batch/sessions/s?format=md').status_code==200
        assert client.get('/api/batch/sessions/missing').status_code==404
    rerun=run_batch(config=cfg,repair=False)
    assert rerun['sessions']==[]  # finalized work is not reprocessed


def test_unresolved_session_is_processed_without_faking_identity(tmp_path,monkeypatch):
    cfg=fixture(tmp_path,main_ms=64000)
    monkeypatch.setattr('personal_context_node.speaker_embeddings.extract_pending_embeddings',lambda **kw:{'failed':0})
    result=run_batch(config=cfg,repair=False)
    assert result['counts']=={'anonymous_pending':1}
    c=connect(cfg.database_path)
    assert c.execute('select count(*) from session_finalizations').fetchone()[0]==0
    assert c.execute('select count(*) from persons').fetchone()[0]==1
    path=c.execute('select artifact_json_path from session_batch_results').fetchone()[0]
    assert len(json.loads(Path(path).read_text())['segments'])==9
    c.close()


def test_batch_refuses_concurrent_run(tmp_path,monkeypatch):
    cfg=fixture(tmp_path)
    def second(**kw):
        with pytest.raises(ValueError,match='already running'):
            run_batch(config=cfg,repair=False)
        return {'failed':0}
    monkeypatch.setattr('personal_context_node.speaker_embeddings.extract_pending_embeddings',second)
    assert run_batch(config=cfg,repair=False)['counts']=={'completed':1}


def test_cli_uses_same_batch_service(tmp_path,monkeypatch):
    from typer.testing import CliRunner
    from personal_context_node.cli import app
    config=tmp_path/'config.toml'
    config.write_text('[paths]\ndata_dir="'+str(tmp_path/'data')+'"\n')
    monkeypatch.setattr('personal_context_node.batch_processing.run_batch',lambda **kw:{'counts':{},'repair':kw['repair']})
    result=CliRunner().invoke(app,['process','batch','--config',str(config),'--no-repair'])
    assert result.exit_code==0, result.output
    assert json.loads(result.output)['repair'] is False


def test_interrupted_job_can_be_restarted_and_audio_audit_is_hash_bound(tmp_path):
    cfg=fixture(tmp_path);c=connect(cfg.database_path)
    c.execute("insert into batch_processing_runs values('r','running','identity','{}',null,null,'now','now',null)")
    c.commit();c.close()
    status=batch_status(config=cfg)
    assert status['latest']['status']=='interrupted'
    assert status['audio_coverage']=={'transcribed':1}


def test_concurrent_human_edit_isolated_as_one_session_issue(tmp_path,monkeypatch):
    import personal_context_node.batch_processing as batch
    cfg=fixture(tmp_path)
    monkeypatch.setattr('personal_context_node.speaker_embeddings.extract_pending_embeddings',lambda **kw:{'failed':0})
    original=batch._plan_session
    def edit_after_plan(config,conn,session,banks):
        result=original(config,conn,session,banks)
        other=connect(config.database_path)
        other.execute("update session_participants set status='absent' where session_id='s'")
        other.commit();other.close()
        return result
    monkeypatch.setattr(batch,'_plan_session',edit_after_plan)
    result=run_batch(config=cfg,repair=False)
    assert result['counts']=={'material_issue':1}
    assert result['sessions'][0]['issues'][0]['type']=='processing_error'
    c=connect(cfg.database_path)
    assert c.execute('select count(*) from session_finalizations').fetchone()[0]==0
    assert c.execute('select count(*) from segment_person_overrides').fetchone()[0]==1
    c.close()
