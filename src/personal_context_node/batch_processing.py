# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Local batch processing with durable outcomes and no per-session approval loop.

Completed, anonymous_pending and material_issue are distinct outcomes. Only sessions
that pass the identity gate enter session_finalizations; anonymous drafts never do.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
from typing import Callable
from uuid import uuid4

import numpy as np

from personal_context_node.config import AppConfig
from personal_context_node.storage.sqlite import connect, initialize


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _unit(vector) -> np.ndarray:
    v=np.asarray(vector,dtype=np.float32)
    return v/max(float(np.linalg.norm(v)),1e-9)


def _revision(rows: list[dict]) -> str:
    return hashlib.sha256(json.dumps([(r['segment_id'],r['text'],r['start_ms'],r['end_ms'],
        r['person_id'],r['attribution_source']) for r in rows],ensure_ascii=False).encode()).hexdigest()


def _session_revision(conn, session_id: str, rows: list[dict]) -> str:
    feedback = [tuple(r) for r in conn.execute('''select n.* from segment_identity_negative_feedback n
        join transcript_segments t using(segment_id) where t.session_id=? and t.is_active=1
        order by n.segment_id,n.person_id''',(session_id,))]
    attendance = [tuple(r) for r in conn.execute('select * from session_participants where session_id=? order by person_id',(session_id,))]
    finalized = conn.execute('select finalized_at from session_finalizations where session_id=?',(session_id,)).fetchone()
    return hashlib.sha256(json.dumps([_revision(rows),feedback,attendance,tuple(finalized) if finalized else None],ensure_ascii=False).encode()).hexdigest()


def _rows(conn, session_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute('''select t.*,a.sha256 audio_sha,o.person_id,o.person_label,o.source attribution_source,
      p.person_type,e.model embedding_model,e.dim,e.vector from transcript_segments t
      join audio_files a using(audio_file_id)
      left join segment_person_overrides o using(segment_id) left join persons p on p.person_id=o.person_id
      left join segment_embeddings e using(segment_id) where t.session_id=? and t.is_active=1
      order by t.absolute_start_at,t.segment_id''',(session_id,))]


def reference_bank(conn, *, before_day: str | None = None) -> dict:
    """Bounded exemplars; machine inferences never feed the reference bank."""
    pools=defaultdict(list);labels={};contexts=defaultdict(list)
    from personal_context_node.identity_acceptance import acoustic_fingerprint
    query='''select t.segment_id,t.audio_file_id,t.start_ms,t.end_ms,a.sha256 audio_sha,
      o.person_id,p.display_name,t.session_id,t.absolute_start_at,e.model,e.model embedding_model,e.dim,e.vector,o.source
      from transcript_segments t join segment_person_overrides o using(segment_id)
      join audio_files a using(audio_file_id)
      join persons p on p.person_id=o.person_id join segment_embeddings e using(segment_id)
      where t.is_active=1 and p.person_type='contact' and o.source in ('manual','reviewed')
      and t.end_ms-t.start_ms between 2000 and 20000 and length(e.vector)=4*e.dim
      and not exists(select 1 from session_participants sp where sp.session_id=t.session_id and sp.person_id=o.person_id and sp.status='absent')
      and not exists(select 1 from segment_identity_negative_feedback nf where nf.segment_id=t.segment_id and nf.person_id=o.person_id)
      order by t.absolute_start_at,t.segment_id'''
    for r in conn.execute(query):
        if before_day and (not r['absolute_start_at'] or str(r['absolute_start_at'])>=before_day):continue
        v=np.frombuffer(r['vector'],dtype=np.float32)
        if not np.all(np.isfinite(v)) or np.linalg.norm(v)<1e-8:continue
        key=(r['model'],r['dim'],r['person_id']);labels[r['person_id']]=r['display_name']
        proof={'segment_id':r['segment_id'],'person_id':r['person_id'],'source':r['source'],
               'fingerprint':acoustic_fingerprint(dict(r))}
        if r['source']=='manual':pools[key].append((_unit(v),proof))
        else:contexts[(*key,r['session_id'])].append((_unit(v),proof))
    banks=defaultdict(lambda:{'vectors':[],'ids':[],'names':labels,'proofs':[]})
    for (model,dim,pid),vs in pools.items():
        chosen=[vs[i] for i in np.linspace(0,len(vs)-1,min(128,len(vs)),dtype=int)]
        sample=np.stack([x[0] for x in chosen]);proofs=[x[1] for x in chosen]
        banks[(model,dim)]['vectors'].append(_unit(sample.mean(0)));banks[(model,dim)]['ids'].append(pid)
        banks[(model,dim)]['proofs'].append(proofs)
        if len(sample)>=32:
            from sklearn.cluster import KMeans
            from threadpoolctl import threadpool_limits
            with threadpool_limits(limits=2):
                modes=KMeans(n_clusters=min(4,len(sample)//16),random_state=42,n_init=5).fit_predict(sample)
            for mode in set(modes):
                members=sample[modes==mode]
                if len(members)>=8:
                    banks[(model,dim)]['vectors'].append(_unit(members.mean(0)));banks[(model,dim)]['ids'].append(pid)
                    banks[(model,dim)]['proofs'].append([proofs[i] for i in np.where(modes==mode)[0]])
    for (model,dim,pid,session),vs in contexts.items():
        if len(vs)<3:continue
        chosen=[vs[i] for i in np.linspace(0,len(vs)-1,min(64,len(vs)),dtype=int)]
        sample=np.stack([x[0] for x in chosen])
        banks[(model,dim)]['vectors'].append(_unit(sample.mean(0)));banks[(model,dim)]['ids'].append(pid)
        banks[(model,dim)]['proofs'].append([x[1] for x in chosen])
    return dict(banks)


def _plan_session(config: AppConfig, conn, session: dict, banks: dict) -> dict:
    from sklearn.cluster import HDBSCAN
    from sklearn.decomposition import PCA
    from sklearn.manifold import TSNE
    from threadpoolctl import threadpool_limits
    rows=_rows(conn,session['session_id']);by={r['segment_id']:r for r in rows}
    speech_ms=sum(max(0,r['end_ms']-r['start_ms']) for r in rows)
    plan={'session_id':session['session_id'],'date':session['date_key'],'started_at':session['started_at'],
        'source_fingerprint':_session_revision(conn,session['session_id'],rows),'segment_count':len(rows),'speech_ms':speech_ms,
        'assignments':{},'skip_ids':[],'groups':[],'issues':[],'rows':rows}
    routing=conn.execute('select state,detail_json from knowledge_coverage where session_id=?',(session['session_id'],)).fetchone()
    plan['exclude_from_memory']=bool(session.get('exclude_from_memory')) or bool(routing and (
        routing['state']=='excluded' or any(r.get('excluded') for r in json.loads(routing['detail_json']).get('routing_evidence',[]))))
    if len(rows)<=3 and speech_ms<=5000:
        plan['status']='completed_fragment';return plan
    bad_quality={r[0] for r in conn.execute('''select parent_segment_id from transcript_quality_repairs
        where status in ('timing_unresolved','no_speech_result','text_change_requires_review')''')}
    usable=[r for r in rows if r['vector'] is not None and r['segment_id'] not in bad_quality
        and len(r['vector'])==4*r['dim'] and np.all(np.isfinite(np.frombuffer(r['vector'],dtype=np.float32)))
        and np.linalg.norm(np.frombuffer(r['vector'],dtype=np.float32))>1e-8]
    protected={r['segment_id']:r for r in rows if r['attribution_source'] in {'manual','reviewed'} and r['person_type']=='contact'}
    absent={r[0] for r in conn.execute("select person_id from session_participants where session_id=? and status='absent'",(session['session_id'],))}
    negative=defaultdict(set)
    for r in conn.execute('''select n.segment_id,n.person_id from segment_identity_negative_feedback n
        join transcript_segments t using(segment_id) where t.session_id=? and t.is_active=1''',(session['session_id'],)):negative[r[0]].add(r[1])
    for sid,r in protected.items():
        if r['person_id'] in absent or r['person_id'] in negative[sid]:
            plan['issues'].append({'type':'human_identity_conflict','segment_id':sid})
        else:plan['assignments'][sid]={'person_id':r['person_id'],'name':r['person_label'],'source':'protected'}
    if any(r['segment_id'] in bad_quality for r in rows):plan['issues'].append({'type':'audio_quality','count':sum(r['segment_id'] in bad_quality for r in rows)})
    usable_ids={x['segment_id'] for x in usable}
    missing=[r for r in rows if r['segment_id'] not in usable_ids
        and r['segment_id'] not in protected and r['segment_id'] not in bad_quality and r['end_ms']-r['start_ms']>8000]
    if missing:plan['issues'].append({'type':'missing_voice_evidence','count':len(missing)})
    models=Counter((r['embedding_model'],r['dim']) for r in usable)
    key=models.most_common(1)[0][0] if models else None
    usable=[r for r in usable if (r['embedding_model'],r['dim'])==key]
    if len(usable)>=10:
        X=np.stack([_unit(np.frombuffer(r['vector'],dtype=np.float32)) for r in usable])
        token=hashlib.sha256(b'tsne30-pca50-hdbscan-v2'+b'\0'.join(r['segment_id'].encode() for r in usable)+X.tobytes()).hexdigest()
        folder=config.data_dir/'cache'/'batch-clusters';folder.mkdir(parents=True,exist_ok=True);cache=folder/(token+'.npz')
        if cache.exists():labels=np.load(cache,allow_pickle=False)['labels']
        else:
            with threadpool_limits(limits=2):
                reduced=PCA(n_components=min(50,len(X)-1,X.shape[1]),random_state=42).fit_transform(X)
                xy=TSNE(n_components=2,perplexity=min(30,(len(X)-1)//3),init='pca',random_state=42,max_iter=1000,n_jobs=2).fit_transform(reduced)
                labels=HDBSCAN(min_cluster_size=min(30,max(5,len(X)//20)),min_samples=min(10,max(3,len(X)//50))).fit_predict(xy)
            np.savez_compressed(cache,labels=labels)
        bank=banks.get(key);P=np.stack(bank['vectors']) if bank and bank['vectors'] else None
        pids=sorted(set(bank['ids'])) if bank else []
        for label in sorted(set(labels)-{-1}):
            idx=np.where(labels==label)[0];members=[usable[i] for i in idx];center=_unit(X[idx].mean(0));cohesion=X[idx]@center
            scores={pid:float((P[[i for i,x in enumerate(bank['ids']) if x==pid]]@center).max()) for pid in pids} if P is not None else {}
            ranking=sorted(scores.items(),key=lambda x:-x[1]);best=ranking[0] if ranking else (None,0.0);margin=best[1]-(ranking[1][1] if len(ranking)>1 else 0)
            anchored={protected[r['segment_id']]['person_id'] for r in members if r['segment_id'] in protected}
            accepted=bool(best[0] and ((best[1]>=.75 and margin>=.10) or (best[1]>=.70 and margin>=.20)) and np.median(cohesion)>=.55 and len(anchored)<=1)
            if len(anchored)==1:
                accepted=False  # A machine winner must never overrule a human anchor.
                pid=next(iter(anchored));own=scores.get(pid,0);gap=own-max((v for k,v in scores.items() if k!=pid),default=0)
                if own>=.65 and gap>=.08 and np.median(cohesion)>=.55:best=(pid,own);margin=gap;accepted=True
            gid='voice_'+hashlib.sha256(('\0'.join(sorted(r['segment_id'] for r in members))).encode()).hexdigest()[:16]
            anchors=sorted([j for j,r in enumerate(members) if 3000<=r['end_ms']-r['start_ms']<=15000],key=lambda j:-cohesion[j])[:3]
            group={'voice_id':gid,'segment_ids':[r['segment_id'] for r in members],'anchors':[members[j]['segment_id'] for j in anchors],
                'candidate_id':best[0],'candidate_name':bank['names'].get(best[0]) if bank else None,'score':round(best[1],4),'margin':round(margin,4),
                'cohesion':round(float(np.median(cohesion)),4),'accepted_match':accepted and best[0] not in absent,
                'center':center.tolist(),'embedding_model':key[0],'speech_ms':sum(r['end_ms']-r['start_ms'] for r in members)}
            group['acceptance_inputs']={'score':best[1],'margin':margin,'cohesion':float(np.median(cohesion)),
                                        'anchored_person_ids':sorted(anchored)}
            if accepted and bank and bank.get('proofs'):
                reference_index=max((i for i,pid in enumerate(bank['ids']) if pid==best[0]), key=lambda i:float(P[i]@center))
                group['reference_proof']=bank['proofs'][reference_index]
            plan['groups'].append(group)
            if accepted and best[0] not in absent:
                for i,j in enumerate(idx):
                    r=usable[j];sid=r['segment_id']
                    if sid in protected:
                        if protected[sid]['person_id']!=best[0]:plan['issues'].append({'type':'human_identity_conflict','segment_id':sid})
                        continue
                    if r['attribution_source'] in {'manual','reviewed','auto_short'} or r['person_type'] == 'non_speaker':continue
                    if best[0] in negative[sid] or float(cohesion[i])<.5:continue
                    plan['assignments'][sid]={'person_id':best[0],'name':group['candidate_name'],'source':'voiceprint','voice_id':gid}
            elif best[0] in absent and accepted:plan['issues'].append({'type':'attendance_conflict','voice_id':gid})
            elif not anchored and group['speech_ms']>=15000 and group['cohesion']>=.55:
                plan['issues'].append({'type':'anonymous_speaker','voice_id':gid})
    remaining=[r for r in rows if r['segment_id'] not in plan['assignments'] and r['person_type'] != 'non_speaker']
    plan['skip_ids']=[r['segment_id'] for r in remaining if r['end_ms']-r['start_ms']<=8000 and r['attribution_source'] not in {'manual','reviewed'} and r['segment_id'] not in bad_quality]
    skipped=sum(by[s]['end_ms']-by[s]['start_ms'] for s in plan['skip_ids'])
    if len(plan['skip_ids'])<len(remaining):plan['issues'].append({'type':'unresolved_content','count':len(remaining)-len(plan['skip_ids'])})
    if skipped>240000 or skipped>speech_ms*.05:plan['issues'].append({'type':'ambiguity_budget','speech_ms':skipped})
    plan['skip_ms']=skipped
    plan['status']='auto_ready' if not plan['issues'] and plan['assignments'] else 'material_issue' if any(i['type'] in {'audio_quality','missing_voice_evidence','human_identity_conflict','attendance_conflict'} for i in plan['issues']) else 'anonymous_pending'
    return plan


def _prepare_artifacts(config: AppConfig, run_id: str, plan: dict) -> tuple[Path,Path]:
    folder=config.data_dir/'exports'/'batch'/run_id;folder.mkdir(parents=True,exist_ok=True)
    voice_for={s:g['voice_id'] for g in plan['groups'] for s in g['segment_ids']}
    segments=[]
    for r in plan['rows']:
        assignment=plan['assignments'].get(r['segment_id']);confirmed=bool(assignment and (assignment['source']=='protected' or plan['status']=='completed'))
        skipped=plan['status']=='completed' and r['segment_id'] in plan['skip_ids']
        segments.append({'segment_id':r['segment_id'],'time':r['absolute_start_at'],'text':r['text'],
            'speaker':'短应答/交接（略过人名）' if skipped else assignment['name'] if confirmed else '自动候选·'+assignment['name'] if assignment else voice_for.get(r['segment_id'],'交接/归属未定'),
            'person_id':assignment['person_id'] if confirmed else None,
            'candidate_person_id':assignment['person_id'] if assignment else None,
            'identity_status':'skipped_attribution' if skipped else 'confirmed' if confirmed else 'candidate' if assignment else 'anonymous',
            'audio_url':f"/api/audio/segments/{r['segment_id']}",'exclude_from_person_memory':not confirmed})
    payload={k:v for k,v in plan.items() if k not in {'rows','assignments'}};payload['segments']=segments;payload['run_id']=run_id
    payload['groups']=[{k:v for k,v in g.items() if k!='center'} for g in plan['groups']]
    js=folder/(plan['session_id']+'.json');md=folder/(plan['session_id']+'.md')
    js.write_text(json.dumps(payload,ensure_ascii=False,indent=2))
    lines=[f"# 会话整理 · {plan['date']} {plan['started_at'][11:16]}",'',f"处理状态：{plan['status']}",
        '候选姓名和匿名声音尚未核实，不用于人物画像。原文与音频证据保留。','']
    lines += [f"- [{(s['time'] or '')[11:19]}] **{s['speaker']}**：{s['text']} [原声]({s['audio_url']})" for s in segments]
    md.write_text('\n'.join(lines));return js,md


def _save_session(config: AppConfig, run_id: str, plan: dict) -> dict:
    js,md=_prepare_artifacts(config,run_id,plan)
    summary={k:plan[k] for k in ('session_id','date','started_at','status','segment_count','speech_ms','issues')}
    summary['anonymous_groups']=sum(not g['accepted_match'] for g in plan['groups'])
    c=connect(config.database_path)
    try:
        c.execute('''insert into session_batch_results values(?,?,?,?,?,?,?,?) on conflict(session_id) do update set
            run_id=excluded.run_id,status=excluded.status,source_fingerprint=excluded.source_fingerprint,
            artifact_json_path=excluded.artifact_json_path,artifact_md_path=excluded.artifact_md_path,
            summary_json=excluded.summary_json,updated_at=excluded.updated_at''',
            (plan['session_id'],run_id,plan['status'],plan['source_fingerprint'],str(js),str(md),json.dumps(summary,ensure_ascii=False),_now()))
        c.commit()
    finally:c.close()
    return summary


def group_anonymous(plans: list[dict]) -> list[dict]:
    """Complete-link acoustic suggestions; never merge person identities transitively."""
    groups=[]
    candidates=[]
    for p in plans:
        if p.get('exclude_from_memory'):continue
        rows={r['segment_id']:r for r in p.get('rows',[])}
        for g in p['groups']:
            if g['accepted_match']:continue
            candidate=dict(g,session_id=p['session_id'],date=p['date'])
            if 'segment_ids' in g:
                remaining=[sid for sid in g['segment_ids'] if sid not in p.get('assignments',{})]
                if not remaining:continue
                candidate['segment_ids']=remaining
                candidate['anchors']=[sid for sid in g.get('anchors',[]) if sid in remaining]
                if rows:
                    vectors=[_unit(np.frombuffer(rows[sid]['vector'],dtype=np.float32)) for sid in remaining if rows[sid]['vector'] is not None]
                    if not vectors:continue
                    center=_unit(np.stack(vectors).mean(0))
                    candidate['center']=center.tolist()
                    candidate['cohesion']=float(np.median(np.stack(vectors)@center))
                    candidate['speech_ms']=sum(rows[sid]['end_ms']-rows[sid]['start_ms'] for sid in remaining)
                    if not candidate['anchors']:
                        candidate['anchors']=sorted(remaining,key=lambda sid:-(rows[sid]['end_ms']-rows[sid]['start_ms']))[:3]
            if candidate['cohesion']>=.55 and candidate['speech_ms']>=15000:candidates.append(candidate)
    for candidate in sorted(candidates,key=lambda g:-g['speech_ms']):
        match=next((group for group in groups if all(
            candidate['embedding_model']==other['embedding_model']
            and len(candidate['center'])==len(other['center'])
            and float(np.asarray(candidate['center'])@np.asarray(other['center']))>=.85
            for other in group)),None)
        if match is None:groups.append([candidate])
        else:match.append(candidate)
    return [{'group_id':'unknown_'+hashlib.sha256('\0'.join(sorted(x['voice_id'] for x in group)).encode()).hexdigest()[:16],
        'speech_ms':sum(x['speech_ms'] for x in group),'session_count':len(set(x['session_id'] for x in group)),
        'voices':[{k:v for k,v in x.items() if k not in {'center','segment_ids'}} for x in group]} for group in groups]


def run_batch(*,config:AppConfig,repair:bool=True,progress:Callable[[dict],None]|None=None) -> dict:
    from personal_context_node.transcript_quality import run_quality_repairs
    from personal_context_node.attribution_skips import accept_attribution_skips
    from personal_context_node.session_finalize import finalize_session
    from personal_context_node.speaker_review import upsert_segment_person_override
    folder=config.data_dir/'locks';folder.mkdir(parents=True,exist_ok=True)
    lock=(folder/'batch-processing.lock').open('a+')
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:lock.close();raise ValueError('a batch is already running')
    from contextlib import closing
    run_id='batch_'+uuid4().hex;now=_now()
    with closing(connect(config.database_path)) as conn:
        initialize(conn)
        conn.execute("update batch_processing_runs set status='interrupted',finished_at=? where status='running'",(now,))
        conn.execute('insert into batch_processing_runs values(?,?,?,?,?,?,?,?,?)',(run_id,'running','starting','{}',None,None,now,now,None));conn.commit()
    def tick(phase:str,**values):
        state={'run_id':run_id,'phase':phase,**values}
        with closing(connect(config.database_path)) as c:
            c.execute('update batch_processing_runs set phase=?,progress_json=?,updated_at=? where run_id=?',(phase,json.dumps(state,ensure_ascii=False),_now(),run_id));c.commit()
        if progress:progress(state)
    try:
        import sqlite3
        from personal_context_node.db_backup import prune_rotating_backups
        backup=config.data_dir/'backups'/(run_id+'.sqlite');backup.parent.mkdir(parents=True,exist_ok=True)
        with closing(connect(config.database_path)) as source, closing(sqlite3.connect(backup)) as destination:
            source.backup(destination)
        prune_rotating_backups(config.data_dir/'backups', prefix='batch_', keep=3)
        quality=run_quality_repairs(config=config,progress=lambda x:tick('repair',done=x['done'],total=x['total'])) if repair else None
        from personal_context_node.adapters.embed.command import PersistentCommandEmbedAdapter
        from personal_context_node.speaker_embeddings import extract_pending_embeddings
        import sys
        with closing(connect(config.database_path)) as c:
            sessions=[dict(r) for r in c.execute('''select s.* from sessions s left join session_finalizations f using(session_id) where f.session_id is null order by s.started_at''')]
        wrapper=Path(__file__).resolve().parents[2]/'scripts/funasr_campplus_embed_wrapper.py'
        embedding_errors={}
        for i,s in enumerate(sessions):
            tick('embeddings',done=i,total=len(sessions),session_id=s['session_id'])
            adapter=PersistentCommandEmbedAdapter(command=[sys.executable,str(wrapper),'--server','--device',config.asr_device],timeout_seconds=120)
            try:
                extracted=extract_pending_embeddings(config=config,session_id=s['session_id'],embed_fn=adapter.embed,embed_batch_fn=adapter.embed_batch,batch_size=32,min_duration_ms=300)
                if extracted.get('failed') or extracted.get('skipped_missing_audio'):
                    check=connect(config.database_path)
                    try:
                        substantial=check.execute('''select count(*) from transcript_segments t left join segment_embeddings e using(segment_id)
                            where t.session_id=? and t.is_active=1 and e.segment_id is null and t.end_ms-t.start_ms>=300''',(s['session_id'],)).fetchone()[0]
                    finally:check.close()
                    if substantial:embedding_errors[s['session_id']]=f"{substantial} nontrivial segments still lack voice evidence"
            except Exception as exc:embedding_errors[s['session_id']]=str(exc)
            finally:adapter.close()
        with closing(connect(config.database_path)) as c:
            banks=reference_bank(c)
        results=[];plans=[]
        for i,s in enumerate(sessions):
            tick('identity',done=i,total=len(sessions),session_id=s['session_id'])
            c=connect(config.database_path)
            try:plan=_plan_session(config,c,s,banks)
            except Exception as exc:
                rows=_rows(c,s['session_id'])
                plan={'session_id':s['session_id'],'date':s['date_key'],'started_at':s['started_at'],
                    'source_fingerprint':_session_revision(c,s['session_id'],rows),'segment_count':len(rows),
                    'speech_ms':sum(r['end_ms']-r['start_ms'] for r in rows),'rows':rows,
                    'assignments':{},'skip_ids':[],'groups':[],'status':'material_issue','issues':[{'type':'processing_error','detail':str(exc)}]}
            finally:c.close()
            if s['session_id'] in embedding_errors:
                plan['issues'].append({'type':'embedding_error','detail':embedding_errors[s['session_id']]});plan['status']='material_issue'
            # Only fully resolved plans mutate identity records or enter finalizations.
            if plan['status']=='auto_ready':
                c=connect(config.database_path)
                try:
                    c.execute('begin immediate')
                    if _session_revision(c,s['session_id'],_rows(c,s['session_id']))!=plan['source_fingerprint']:raise ValueError('session changed during planning')
                    for sid,a in plan['assignments'].items():
                        if a['source']!='protected':upsert_segment_person_override(c,segment_id=sid,person_id=a['person_id'],person_label=a['name'],now=_now(),source='voiceprint')
                    for pid in {a['person_id'] for a in plan['assignments'].values()}:
                        c.execute("insert into session_participants values (?,?,'present','batch_auto',?,?) on conflict(session_id,person_id) do nothing",(s['session_id'],pid,run_id,_now()))
                    c.commit()
                except Exception as exc:
                    c.rollback();plan['status']='material_issue'
                    plan['issues'].append({'type':'processing_error','detail':str(exc)})
                finally:c.close()
                if plan['status']=='auto_ready':
                    try:
                        accept_attribution_skips(config=config,session_id=s['session_id'],segment_ids=plan['skip_ids'],reason='用户授权批量处理中的少量交接/短应答')
                        plan['finalization']=finalize_session(config=config,session_id=s['session_id']);plan['status']='completed'
                        from personal_context_node.identity_acceptance import record_acceptances
                        proof_conn=connect(config.database_path)
                        try:
                            proof_conn.execute('begin immediate')
                            plan['automatic_identity_acceptances']=record_acceptances(proof_conn,plan)
                            proof_conn.commit()
                        finally:proof_conn.close()
                    except Exception as exc:
                        plan['status']='material_issue';plan['issues'].append({'type':'identity_gate','detail':str(exc)})
            results.append(_save_session(config,run_id,plan));plans.append(plan)
        unknown=group_anonymous(plans)
        from personal_context_node.anonymous_voices import synchronize_anonymous_voices
        voice_members={g['voice_id']:[sid for sid in g['segment_ids'] if sid not in p.get('assignments',{})] for p in plans for g in p['groups']}
        memberships={g['group_id']:sorted({sid for voice in g['voices'] for sid in voice_members[voice['voice_id']]}) for g in unknown}
        from personal_context_node.identity_acceptance import acoustic_fingerprint
        fingerprints={r['segment_id']:acoustic_fingerprint(r) for p in plans for r in p['rows']}
        unknown=synchronize_anonymous_voices(config=config,groups=unknown,members=memberships,fingerprints=fingerprints)
        result={'run_id':run_id,'counts':dict(Counter(r['status'] for r in results)),'sessions':results,
            'anonymous_groups':unknown,'backup_path':str(backup),'quality_run':quality['run_id'] if quality else None}
        with closing(connect(config.database_path)) as c:
            c.execute("update batch_processing_runs set status='completed',phase='completed',result_json=?,finished_at=?,updated_at=? where run_id=?",(json.dumps(result,ensure_ascii=False),_now(),_now(),run_id));c.commit()
        tick('completed',done=len(sessions),total=len(sessions),counts=result['counts']);return result
    except Exception as exc:
        with closing(connect(config.database_path)) as c:
            c.execute("update batch_processing_runs set status='failed',error=?,finished_at=?,updated_at=? where run_id=?",(str(exc),_now(),_now(),run_id));c.commit()
        raise
    finally:fcntl.flock(lock,fcntl.LOCK_UN);lock.close()


def batch_status(*,config:AppConfig) -> dict:
    c=connect(config.database_path)
    try:
        initialize(c);r=c.execute('select * from batch_processing_runs order by started_at desc limit 1').fetchone()
        latest=dict(r) if r else None
        if latest:
            if latest['status']=='running':
                folder=config.data_dir/'locks';folder.mkdir(parents=True,exist_ok=True)
                with (folder/'batch-processing.lock').open('a+') as handle:
                    try:fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    except BlockingIOError:pass
                    else:
                        latest['status']='interrupted';latest['phase']='interrupted'
                        c.execute("update batch_processing_runs set status='interrupted',phase='interrupted',finished_at=? where run_id=? and status='running'",(_now(),latest['run_id']));c.commit()
                    finally:fcntl.flock(handle,fcntl.LOCK_UN)
            latest['progress']=json.loads(latest.pop('progress_json'));latest['result']=json.loads(latest.pop('result_json') or 'null')
            if latest['status']=='interrupted':latest['progress']['phase']='interrupted'
        sessions=[json.loads(r['summary_json']) for r in c.execute('select summary_json from session_batch_results order by updated_at desc')]
        inventory=dict(c.execute('''select count(*) total,
            sum(case when exists(select 1 from session_finalizations f where f.session_id=s.session_id) then 1 else 0 end) finalized,
            sum(case when not exists(select 1 from session_finalizations f where f.session_id=s.session_id)
                and not exists(select 1 from session_batch_results b where b.session_id=s.session_id) then 1 else 0 end) unprocessed
            from sessions s''').fetchone())
        coverage_path=config.data_dir/'exports'/'audio_coverage'/'latest.json'
        try:audits={r['audio_file_id']:r for r in json.loads(coverage_path.read_text()).get('files',[])}
        except (OSError,ValueError):audits={}
        audio_counts=Counter()
        for audio in c.execute('''select a.audio_file_id,a.sha256,a.duration_ms,a.exclude_from_sessions,
            exists(select 1 from transcript_segments t where t.audio_file_id=a.audio_file_id and t.is_active=1) has_text from audio_files a'''):
            audit=audits.get(audio['audio_file_id'],{})
            if audio['has_text']:state='transcribed'
            elif audio['exclude_from_sessions']:state='excluded'
            elif audio['duration_ms'] is not None and audio['duration_ms']<=10000:state='short_clip_retained'
            elif audit.get('sha256')==audio['sha256']:state=audit.get('status','unresolved')
            else:state='unresolved'
            audio_counts[state]+=1
        from personal_context_node.anonymous_voices import anonymous_voice_cards
        return {'latest':latest,'sessions':sessions,'counts':dict(Counter(s['status'] for s in sessions)),
            'inventory':inventory,'audio_coverage':dict(audio_counts),
            'anonymous_inventory':anonymous_voice_cards(config=config)}
    finally:c.close()
