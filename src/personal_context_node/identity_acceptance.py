# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Auditable automatic identity decisions, separate from human enrollment."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
import numpy as np

POLICY = 'batch-original-space-acceptance-v1'


def _vector(row: dict):
    blob = row.get('vector')
    if blob is None or len(blob) != 4 * row['dim']:
        raise ValueError('invalid voice vector')
    value = np.frombuffer(blob, dtype=np.float32)
    if not np.all(np.isfinite(value)) or np.linalg.norm(value) < 1e-8:
        raise ValueError('invalid voice vector')
    return value / np.linalg.norm(value)


def acoustic_fingerprint(row: dict) -> str:
    vector = row.get('vector')
    payload = [row['segment_id'], row['audio_file_id'], row['start_ms'], row['end_ms'],
               row.get('audio_sha'), row.get('embedding_model'), row.get('dim'),
               hashlib.sha256(vector).hexdigest() if vector is not None else None]
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


def _rows(conn, ids: list[str]) -> dict[str, dict]:
    result = {}
    for start in range(0, len(ids), 400):
        batch = ids[start:start + 400]
        result.update({r['segment_id']: dict(r) for r in conn.execute(f'''select t.segment_id,
            t.session_id,t.audio_file_id,t.start_ms,t.end_ms,t.is_active,
            a.sha256 audio_sha,e.model embedding_model,e.dim,e.vector,
            o.person_id,o.source,p.person_type,
            exists(select 1 from session_participants s where s.session_id=t.session_id
              and s.person_id=o.person_id and s.status='absent') as absent,
            exists(select 1 from segment_identity_negative_feedback n where n.segment_id=t.segment_id
              and n.person_id=o.person_id) as rejected
            from transcript_segments t join audio_files a using(audio_file_id)
            left join segment_embeddings e using(segment_id)
            left join segment_person_overrides o using(segment_id)
            left join persons p on p.person_id=o.person_id
            where t.segment_id in ({','.join('?' for _ in batch)})''', batch)})
    return result


def reference_proof(conn, ids: list[str], person_id: str) -> list[dict]:
    rows = _rows(conn, ids)
    proof = []
    for sid in ids:
        row = rows.get(sid)
        if (not row or not row['is_active'] or row['source'] not in {'manual', 'reviewed'}
                or row['person_id'] != person_id or row['person_type'] != 'contact'
                or row['absent'] or row['rejected'] or row['vector'] is None):
            raise ValueError('identity reference is no longer a valid human anchor')
        if not 2000 <= row['end_ms'] - row['start_ms'] <= 20000:
            raise ValueError('identity reference duration is unsuitable')
        _vector(row)
        proof.append({'segment_id': sid, 'fingerprint': acoustic_fingerprint(row),
                      'person_id': person_id, 'source': row['source']})
    if not proof:
        raise ValueError('automatic identity requires human reference evidence')
    return proof


def record_acceptances(conn, plan: dict) -> int:
    """Called only after the complete batch gate passes; no labels are changed."""
    if plan['status'] != 'completed' or plan.get('issues'):
        raise ValueError('automatic acceptance requires a completed clean batch plan')
    planned = {r['segment_id']: r for r in plan['rows']}
    current = _rows(conn, list(plan['assignments']))
    count = 0
    now = datetime.now(timezone.utc).isoformat()
    for group in plan['groups']:
        assigned = [(sid, a) for sid, a in plan['assignments'].items()
                    if a.get('voice_id') == group['voice_id'] and a['source'] == 'voiceprint']
        if not assigned:
            continue
        if not group['accepted_match'] or not group.get('reference_proof'):
            raise ValueError('accepted group lacks reference proof')
        pid = assigned[0][1]['person_id']
        metrics = group.get('acceptance_inputs', {})
        score, margin, cohesion = (metrics.get(k, 0) for k in ('score', 'margin', 'cohesion'))
        anchors = metrics.get('anchored_person_ids', [])
        threshold = ((score >= .75 and margin >= .10) or (score >= .70 and margin >= .20))
        if anchors:
            threshold = anchors == [pid] and score >= .65 and margin >= .08
            if not any(current.get(sid, {}).get('source') in {'manual', 'reviewed'}
                       and current[sid]['person_id'] == pid and not current[sid]['absent']
                       and not current[sid]['rejected'] for sid in group['segment_ids']):
                raise ValueError('human anchor extension lacks a current human anchor')
        if not threshold or cohesion < .55:
            raise ValueError('identity decision does not satisfy the acceptance policy')
        proof = reference_proof(conn, [r['segment_id'] for r in group['reference_proof']], pid)
        if proof != group['reference_proof']:
            raise ValueError('identity reference changed after matching')
        reference_rows = _rows(conn, [r['segment_id'] for r in proof])
        if any(r['embedding_model'] != group['embedding_model'] for r in reference_rows.values()):
            raise ValueError('reference voice model differs from the matched group')
        center = np.asarray(group['center'], dtype=np.float32)
        if not np.all(np.isfinite(center)) or np.linalg.norm(center) < 1e-8:
            raise ValueError('invalid group center')
        center = center / np.linalg.norm(center)
        reference_center = np.stack([_vector(reference_rows[r['segment_id']]) for r in proof]).mean(0)
        reference_center /= np.linalg.norm(reference_center)
        if abs(float(center @ reference_center) - score) > 1e-4:
            raise ValueError('recorded match score differs from reference evidence')
        members = {}
        for sid, assignment in assigned:
            row = current.get(sid)
            if (not row or not row['is_active'] or row['source'] != 'voiceprint'
                    or row['person_id'] != pid or assignment['person_id'] != pid
                    or row['absent'] or row['rejected']):
                raise ValueError('current attribution conflicts with automatic acceptance')
            fingerprint = acoustic_fingerprint(row)
            if fingerprint != acoustic_fingerprint(planned[sid]):
                raise ValueError('voice evidence changed after matching')
            if row['embedding_model'] != group['embedding_model'] or float(_vector(row) @ center) < .5:
                raise ValueError('individual voice does not belong to the accepted group')
            members[sid] = fingerprint
        payload = {'session_id': plan['session_id'], 'person_id': pid, 'policy_id': POLICY,
                   'voice_id': group['voice_id'], 'score': group['score'], 'margin': group['margin'],
                   'cohesion': group['cohesion'], 'references': proof, 'members': members}
        payload['acceptance_inputs'] = metrics
        payload['center'] = group['center']
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        decision_id = 'identity_' + hashlib.sha256(encoded.encode()).hexdigest()
        conn.execute('insert or ignore into speaker_identity_decisions values(?,?,?,?,?,?)',
                     (decision_id, plan['session_id'], pid, POLICY, encoded, now))
        for ref in proof:
            conn.execute('insert or ignore into speaker_identity_references values(?,?,?)',
                         (decision_id, ref['segment_id'], ref['fingerprint']))
        for sid, fingerprint in members.items():
            conn.execute('''insert into segment_identity_acceptances values(?,?,?)
                on conflict(segment_id) do update set decision_id=excluded.decision_id,
                input_fingerprint=excluded.input_fingerprint
                where decision_id!=excluded.decision_id or input_fingerprint!=excluded.input_fingerprint''',
                (sid, decision_id, fingerprint))
            count += 1
    return count


def valid_acceptances(conn, session_id: str) -> dict[str, str]:
    heads = [dict(r) for r in conn.execute('''select a.*,d.person_id,d.decision_json
        from segment_identity_acceptances a join speaker_identity_decisions d using(decision_id)
        where d.session_id=?''', (session_id,))]
    current = _rows(conn, [h['segment_id'] for h in heads])
    valid_decisions = {}
    result = {}
    for head in heads:
        did = head['decision_id']
        if did not in valid_decisions:
            decision = json.loads(head['decision_json'])
            try:
                if decision.get('policy_id') != POLICY or 'identity_' + hashlib.sha256(json.dumps(decision, sort_keys=True, ensure_ascii=False).encode()).hexdigest() != did:
                    raise ValueError('invalid identity decision provenance')
                proof = reference_proof(conn, [r['segment_id'] for r in decision['references']], head['person_id'])
                valid_decisions[did] = proof == decision['references']
            except ValueError:
                valid_decisions[did] = False
        row = current.get(head['segment_id'])
        if (valid_decisions[did] and row and row['is_active'] and row['session_id'] == session_id
                and row['source'] == 'voiceprint' and row['person_id'] == head['person_id']
                and row['person_type'] == 'contact' and not row['absent'] and not row['rejected']
                and acoustic_fingerprint(row) == head['input_fingerprint']):
            result[head['segment_id']] = did
    return result


def revalidate_finalized_identity(*, config, session_id: str) -> dict:
    """Evaluate a historical finalized session now; never manufacture old proof."""
    from personal_context_node.batch_processing import _plan_session, _rows as batch_rows, _session_revision, reference_bank
    from personal_context_node.storage.sqlite import connect, initialize
    conn = connect(config.database_path)
    try:
        initialize(conn)
        session = conn.execute('select * from sessions where session_id=?', (session_id,)).fetchone()
        if session is None or not conn.execute('select 1 from session_finalizations where session_id=?', (session_id,)).fetchone():
            raise ValueError('identity revalidation requires an existing finalized session')
        plan = _plan_session(config, conn, dict(session), reference_bank(conn))
        if plan['status'] != 'auto_ready':
            return {'session_id': session_id, 'status': 'not_accepted', 'issues': plan['issues']}
        conn.execute('begin immediate')
        if _session_revision(conn, session_id, batch_rows(conn, session_id)) != plan['source_fingerprint']:
            raise ValueError('source changed while revalidating identity')
        plan['status'] = 'completed'
        count = record_acceptances(conn, plan)
        conn.commit()
        return {'session_id': session_id, 'status': 'accepted', 'accepted_segments': count,
                'groups': [{'person': g['candidate_name'], 'score': g['score'], 'margin': g['margin'],
                            'references': len(g.get('reference_proof', []))} for g in plan['groups']]}
    finally:
        conn.close()
