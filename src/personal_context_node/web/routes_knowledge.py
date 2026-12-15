# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Read-only visibility into evidence-to-knowledge processing."""
import json

from fastapi import APIRouter, HTTPException, Request

from personal_context_node.knowledge_coverage import knowledge_status
from personal_context_node.storage.sqlite import connect, initialize

router = APIRouter(prefix='/api/knowledge')


@router.get('/anonymous-voices')
def anonymous_voices(request: Request) -> dict:
    from personal_context_node.anonymous_voices import anonymous_voice_cards
    groups = anonymous_voice_cards(config=request.app.state.config)
    return {'initialized': groups is not None, 'groups': groups or []}


@router.get('/status')
def status(request: Request) -> dict:
    result = knowledge_status(config=request.app.state.config)
    result['inventory_worker'] = request.app.state.knowledge_inventory.status()
    return result


@router.get('/jobs/{job_id}')
def job_detail(request: Request, job_id: str) -> dict:
    conn = connect(request.app.state.config.database_path)
    try:
        initialize(conn)
        row = conn.execute('select * from knowledge_jobs where job_id=?', (job_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail='unknown knowledge job')
        result = dict(row)
        if conn.execute('select 1 from knowledge_dirty_sessions where session_id=?', (row['session_id'],)).fetchone():
            result['stored_status'] = result['status']
            result['status'] = 'source_changed'
        result['result'] = json.loads(result.pop('result_json') or 'null')
        result['attempts'] = [dict(r) for r in conn.execute(
            'select attempt_id,status,error,started_at,finished_at from knowledge_job_attempts where job_id=? order by started_at',
            (job_id,))]
        return result
    finally:
        conn.close()
