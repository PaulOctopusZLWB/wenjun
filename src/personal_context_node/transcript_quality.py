# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Versioned, reversible boundary repair for unreviewed ASR evidence."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
import hashlib
import json
from pathlib import Path
from uuid import uuid4
from collections import Counter
from typing import Callable

from personal_context_node.config import AppConfig
from personal_context_node.core.ports.asr import ASRPort, ASRResult
from personal_context_node.storage.sqlite import connect, initialize
from personal_context_node.transcription import segment_audio_path

STRATEGY = "word-pause-boundary-v2"


def quality_candidates(*, config: AppConfig, session_id: str | None = None) -> list[dict]:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        return [dict(r) for r in conn.execute(
            """select t.segment_id,t.session_id,t.audio_file_id,t.absolute_start_at,
                t.end_ms-t.start_ms duration_ms,length(t.text) text_chars
            from transcript_segments t left join segment_person_overrides o using(segment_id)
            where t.is_active=1 and t.session_id is not null
              and (? is null or t.session_id=?)
              and t.end_ms-t.start_ms>20000
              and (t.end_ms-t.start_ms>45000 or t.end_ms-t.start_ms>500*length(t.text))
              and coalesce(o.source,'') not in ('manual','reviewed')
              and not exists(select 1 from session_finalizations f where f.session_id=t.session_id)
              and not exists(select 1 from transcript_segment_reviews r where r.segment_id=t.segment_id)
              and not exists(select 1 from transcript_quality_repairs q where q.parent_segment_id=t.segment_id and q.strategy=?)
            order by t.absolute_start_at,t.segment_id""",
            (session_id, session_id, STRATEGY),
        )]
    finally:
        conn.close()


def _snapshot(conn, segment_id: str) -> dict:
    row = conn.execute("select * from transcript_segments where segment_id=?", (segment_id,)).fetchone()
    if row is None:
        raise ValueError("unknown segment")
    result = dict(row)
    override = conn.execute("select * from segment_person_overrides where segment_id=?", (segment_id,)).fetchone()
    result["override"] = dict(override) if override else None
    result["has_review"] = conn.execute("select 1 from transcript_segment_reviews where segment_id=?", (segment_id,)).fetchone() is not None
    result["finalized"] = conn.execute("select 1 from session_finalizations where session_id=?", (row["session_id"],)).fetchone() is not None
    return result


def _protected(parent: dict) -> bool:
    return bool(parent["finalized"] or parent["has_review"] or
                (parent["override"] or {}).get("source") in {"manual", "reviewed"})


def _fingerprint(parent: dict) -> str:
    return hashlib.sha256(json.dumps(parent, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def repair_segment(*, config: AppConfig, asr: ASRPort, segment_id: str) -> dict:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        parent = _snapshot(conn, segment_id)
        existing = conn.execute("select repair_id,status,metrics_json from transcript_quality_repairs where parent_segment_id=? and strategy=? order by created_at desc limit 1", (segment_id, STRATEGY)).fetchone()
        if existing:
            return {"repair_id": existing["repair_id"], "status": existing["status"], "reused": True}
        if not parent["is_active"] or _protected(parent):
            return {"segment_id": segment_id, "status": "protected_or_inactive"}
    finally:
        conn.close()
    path = segment_audio_path(config=config, segment_id=segment_id)
    if path is None:
        raise ValueError("source audio unavailable")
    # No database write lock is held while inference runs.
    result = asr.transcribe(path)
    return apply_repair_result(config=config, parent=parent, result=result)


def apply_repair_result(*, config: AppConfig, parent: dict, result: ASRResult) -> dict:
    duration = parent["end_ms"]-parent["start_ms"]
    parts = [s for s in result.segments if s.text.strip()]
    before_text = "".join(str(parent["text"]).split())
    after_text = "".join("".join(s.text.split()) for s in parts)
    ratio = SequenceMatcher(None, before_text, after_text).ratio()
    metrics = {"before_ms": duration, "after_ms": sum(max(0,s.end_ms-s.start_ms) for s in parts),
               "before_chars": len(before_text), "after_chars": len(after_text), "text_similarity": ratio,
               "max_after_ms": max((s.end_ms-s.start_ms for s in parts), default=0), "children": len(parts)}
    # A repair is not permission to silently discard a different recognition result.
    status = "applied"
    if not parts:
        status = "no_speech_result"
    elif any(s.start_ms<0 or s.start_ms>=duration or min(s.end_ms,duration)<=s.start_ms or s.end_ms>duration+200 or s.end_ms-s.start_ms>15000
             or any(t.startswith('quality:') for t in s.tags) for s in parts):
        status = "timing_unresolved"
    elif ratio < .45 or len(after_text)<max(1,len(before_text)*.35):
        status = "text_change_requires_review"
    elif len(parts)==1 and metrics["after_ms"]>duration*.8:
        status = "no_improvement"
    repair_id = 'repair_'+uuid4().hex
    folder=config.data_dir/'exports'/'repairs';folder.mkdir(parents=True,exist_ok=True)
    artifact=folder/(repair_id+'.json')
    artifact.write_text(json.dumps({"parent":parent,"proposed_asr":asdict(result),"proposed_status":status,"metrics":metrics},ensure_ascii=False,indent=2))
    child_ids=[];now=datetime.now(timezone.utc).isoformat();fingerprint=_fingerprint(parent)
    conn=connect(config.database_path)
    try:
        initialize(conn);conn.execute('begin immediate')
        if _fingerprint(_snapshot(conn,parent['segment_id']))!=fingerprint:
            raise ValueError('source or human review changed during repair')
        if status=='applied':
            base=datetime.fromisoformat(parent['absolute_start_at']) if parent['absolute_start_at'] else None
            for i,s in enumerate(parts):
                child='seg_'+uuid4().hex;child_ids.append(child)
                row={k:v for k,v in parent.items() if k not in {'override','has_review','finalized'}}
                # A local speaker label is scoped to this repair, not shared across files.
                speaker=f'spk_{repair_id[7:19]}_{s.speaker}'
                row.update(segment_id=child,chunk_id=parent['chunk_id'] if i==0 else f"repair_{parent['segment_id']}_{i}",
                    start_ms=parent['start_ms']+s.start_ms,end_ms=min(parent['end_ms'],parent['start_ms']+s.end_ms),
                    absolute_start_at=(base+timedelta(milliseconds=s.start_ms)).isoformat() if base else None,
                    absolute_end_at=(base+timedelta(milliseconds=min(duration,s.end_ms))).isoformat() if base else None,
                    text=s.text,language=s.language,speaker=speaker,speaker_cluster_id=speaker,
                    evidence_id='ev_'+uuid4().hex,confidence=s.confidence,asr_backend=result.backend,
                    model_name=result.model_name,model_version=result.model_version,
                    decode_config_json=json.dumps({**result.decode_config,'repair_id':repair_id,'parent_segment_id':parent['segment_id']},ensure_ascii=False),
                    asr_tags_json=json.dumps([*s.tags,'boundary_repair'],ensure_ascii=False),asr_run_id=repair_id,
                    is_active=1,created_at=now)
                keys=list(row);conn.execute('insert into transcript_segments ('+','.join(keys)+') values ('+','.join('?' for _ in keys)+')',tuple(row[k] for k in keys))
                conn.execute('insert or ignore into speaker_clusters values (?,?,?,?,?)',(speaker,speaker,'boundary_repair',repair_id,now))
            conn.execute('update transcript_segments set is_active=0 where segment_id=?',(parent['segment_id'],))
            conn.execute('update sessions set first_segment_id=? where session_id=? and first_segment_id=?',(child_ids[0],parent['session_id'],parent['segment_id']))
            conn.execute('''update sessions set segment_count=(select count(*) from transcript_segments where session_id=? and is_active=1),
                active_speech_ms=(select coalesce(sum(end_ms-start_ms),0) from transcript_segments where session_id=? and is_active=1),updated_at=? where session_id=?''',
                (parent['session_id'],parent['session_id'],now,parent['session_id']))
        conn.execute('insert into transcript_quality_repairs values (?,?,?,?,?,?,?,?,?,?)',
            (repair_id,parent['segment_id'],STRATEGY,fingerprint,status,json.dumps(parent,ensure_ascii=False),json.dumps(child_ids),json.dumps(metrics),str(artifact),now))
        conn.commit()
    finally:conn.close()
    return {'repair_id':repair_id,'segment_id':parent['segment_id'],'status':status,'child_ids':child_ids,'metrics':metrics,'artifact_path':str(artifact)}


def rollback_repair(*, config: AppConfig, repair_id: str) -> dict:
    conn=connect(config.database_path)
    try:
        initialize(conn);conn.execute('begin immediate')
        r=conn.execute('select * from transcript_quality_repairs where repair_id=?',(repair_id,)).fetchone()
        if r is None or r['status']!='applied':raise ValueError('repair is not applied')
        parent=json.loads(r['parent_json']);children=json.loads(r['child_ids_json'])
        for sid in children:
            current=_snapshot(conn,sid)
            if _protected(current):raise ValueError('cannot roll back reviewed or finalized repaired evidence')
        conn.executemany('update transcript_segments set is_active=0 where segment_id=?',[(x,) for x in children])
        conn.execute('update transcript_segments set is_active=1 where segment_id=?',(parent['segment_id'],))
        conn.execute('update sessions set first_segment_id=? where session_id=? and first_segment_id=?',(parent['segment_id'],parent['session_id'],children[0]))
        conn.execute('''update sessions set segment_count=(select count(*) from transcript_segments where session_id=? and is_active=1),
            active_speech_ms=(select coalesce(sum(end_ms-start_ms),0) from transcript_segments where session_id=? and is_active=1) where session_id=?''',
            (parent['session_id'],parent['session_id'],parent['session_id']))
        conn.execute("update transcript_quality_repairs set status='rolled_back' where repair_id=?",(repair_id,));conn.commit()
        return {'repair_id':repair_id,'status':'rolled_back'}
    finally:conn.close()


def run_quality_repairs(
    *, config: AppConfig, session_id: str | None = None, limit: int | None = None,
    progress: Callable[[dict], None] | None = None,
) -> dict:
    """Run all eligible repairs serially with bounded model lifetime and a durable receipt."""
    import sys
    from personal_context_node.pipeline_adapters import build_pipeline_adapters
    candidates=quality_candidates(config=config,session_id=session_id)
    if limit is not None:candidates=candidates[:max(0,limit)]
    run_id='quality_'+uuid4().hex
    folder=config.data_dir/'exports'/'repair_runs';folder.mkdir(parents=True,exist_ok=True)
    path=folder/(run_id+'.json')
    state={'run_id':run_id,'status':'running','total':len(candidates),'done':0,'results':[],'artifact_path':str(path)}
    adapter=build_pipeline_adapters(config=config.model_copy(update={'command_timeout_seconds':240.0})).asr
    if hasattr(adapter,'command') and adapter.command[0]=='python3':adapter.command[0]=sys.executable
    def report():
        state['counts']=dict(Counter(r['status'] for r in state['results']))
        temp=path.with_suffix('.tmp');temp.write_text(json.dumps(state,ensure_ascii=False,indent=2));temp.replace(path)
        if progress:progress({k:v for k,v in state.items() if k!='results'})
    report()
    try:
        for index,candidate in enumerate(candidates):
            state['current_segment_id']=candidate['segment_id'];report()
            try:
                result=repair_segment(config=config,asr=adapter,segment_id=candidate['segment_id'])
            except Exception as exc:
                result={'segment_id':candidate['segment_id'],'status':'error','error':str(exc)}
                if hasattr(adapter,'close'):adapter.close()
            state['results'].append(result);state['done']=index+1
            if (index+1)%8==0 and hasattr(adapter,'close'):adapter.close()
            report()
        state['status']='completed';state.pop('current_segment_id',None);report()
        return state
    finally:
        if hasattr(adapter,'close'):adapter.close()
