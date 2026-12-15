# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import json
from pathlib import Path
import pytest
from personal_context_node.config import AppConfig
from personal_context_node.core.ports.asr import ASRResult,ASRSegment
from personal_context_node.storage.sqlite import connect,initialize
from personal_context_node.speaker_review import upsert_segment_person_override
from personal_context_node.transcript_quality import quality_candidates,repair_segment,rollback_repair


def seed(tmp_path,monkeypatch):
    cfg=AppConfig(data_dir=tmp_path/'data',obsidian_vault=tmp_path/'vault')
    c=connect(cfg.database_path);initialize(c)
    c.execute("insert into audio_files(audio_file_id,source_device,source_path,local_raw_path,sha256,duration_ms,recorded_at,imported_at,status) values('a','test','/a','/a','sha',400000,'2026-09-11T10:00:00+08:00','now','imported')")
    c.execute("insert into sessions(session_id,date_key,started_at,ended_at,source,segment_count,active_speech_ms,first_segment_id,created_at,updated_at) values('s','2026-09-11','2026-09-11T10:00:00+08:00','2026-09-11T10:07:00+08:00','derived',1,370000,'parent','now','now')")
    c.execute("insert into transcript_segments(segment_id,audio_file_id,chunk_id,session_id,start_ms,end_ms,absolute_start_at,absolute_end_at,text,language,speaker,speaker_cluster_id,evidence_id) values('parent','a','chunk','s',0,370000,'2026-09-11T10:00:00+08:00','2026-09-11T10:06:10+08:00','你好，我们开始。','zh','spk_01','spk_01','ev_parent')")
    c.execute("insert into persons(person_id,display_name,person_type,is_self,created_at,updated_at) values('p','Alice','contact',0,'now','now')")
    c.commit();c.close()
    monkeypatch.setattr('personal_context_node.transcript_quality.segment_audio_path',lambda **kw:tmp_path/'slice.wav')
    return cfg


class Asr:
    model_name='fake';model_version='v2'
    def transcribe(self,path):
        return ASRResult([ASRSegment('你好，',0,350,speaker='spk_01'),ASRSegment('我们开始。',369000,369800,speaker='spk_02')],'fake','fake','v2')


def test_repair_preserves_old_evidence_and_is_reversible(tmp_path,monkeypatch):
    cfg=seed(tmp_path,monkeypatch)
    assert len(quality_candidates(config=cfg))==1
    r=repair_segment(config=cfg,asr=Asr(),segment_id='parent')
    assert r['status']=='applied' and len(r['child_ids'])==2
    c=connect(cfg.database_path)
    assert tuple(c.execute("select text,is_active from transcript_segments where segment_id='parent'").fetchone())==('你好，我们开始。',0)
    children=list(c.execute("select * from transcript_segments where is_active=1 order by start_ms"))
    assert ''.join(x['text'] for x in children)=='你好，我们开始。'
    assert all(x['session_id']=='s' and x['speaker'].startswith('spk_') and x['speaker']!='self' for x in children)
    assert c.execute('select count(*) from segment_person_overrides').fetchone()[0]==0
    c.close()
    assert repair_segment(config=cfg,asr=Asr(),segment_id='parent')['reused']
    rollback_repair(config=cfg,repair_id=r['repair_id'])
    c=connect(cfg.database_path)
    assert c.execute("select segment_id from transcript_segments where is_active=1").fetchall()[0][0]=='parent'
    assert c.execute("select first_segment_id from sessions where session_id='s'").fetchone()[0]=='parent';c.close()


def test_inference_does_not_hold_write_lock_and_detects_concurrent_review(tmp_path,monkeypatch):
    cfg=seed(tmp_path,monkeypatch)
    class Concurrent(Asr):
        def transcribe(self,path):
            c=connect(cfg.database_path)
            upsert_segment_person_override(c,segment_id='parent',person_id='p',person_label='Alice',now='later',source='reviewed')
            c.commit();c.close()
            return super().transcribe(path)
    with pytest.raises(ValueError,match='changed during repair'):
        repair_segment(config=cfg,asr=Concurrent(),segment_id='parent')
    c=connect(cfg.database_path);assert c.execute('select count(*) from transcript_segments').fetchone()[0]==1;c.close()


def test_finalized_or_reviewed_evidence_is_never_repaired(tmp_path,monkeypatch):
    cfg=seed(tmp_path,monkeypatch);c=connect(cfg.database_path)
    upsert_segment_person_override(c,segment_id='parent',person_id='p',person_label='Alice',now='now',source='manual');c.commit();c.close()
    assert not quality_candidates(config=cfg)
    assert repair_segment(config=cfg,asr=Asr(),segment_id='parent')['status']=='protected_or_inactive'


def test_bad_repair_stays_quarantined_and_rollback_preserves_later_review(tmp_path,monkeypatch):
    cfg=seed(tmp_path,monkeypatch)
    class Bad(Asr):
        def transcribe(self,path):return ASRResult([ASRSegment('完全无关',0,200000)],'fake','fake','v2')
    r=repair_segment(config=cfg,asr=Bad(),segment_id='parent');assert r['status']=='timing_unresolved'
    c=connect(cfg.database_path);assert c.execute("select is_active from transcript_segments where segment_id='parent'").fetchone()[0]==1;c.close()
    other=seed(tmp_path/'other',monkeypatch);r=repair_segment(config=other,asr=Asr(),segment_id='parent')
    c=connect(other.database_path);upsert_segment_person_override(c,segment_id=r['child_ids'][0],person_id='p',person_label='Alice',now='later',source='reviewed');c.commit();c.close()
    with pytest.raises(ValueError,match='reviewed or finalized'):
        rollback_repair(config=other,repair_id=r['repair_id'])
