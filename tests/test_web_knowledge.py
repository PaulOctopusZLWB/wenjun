# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from fastapi.testclient import TestClient

from personal_context_node.web.app import create_app
from test_knowledge_runner import job_fixture
from test_knowledge_receipts import committed
from personal_context_node.knowledge_receipts import verify_publication
from personal_context_node.storage.sqlite import connect


def test_status_and_job_views_do_not_claim_pending_work_is_published(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    with TestClient(create_app(config=cfg)) as client:
        response = client.get('/api/knowledge/status')
        assert response.status_code == 200
        assert response.json()['counts'] == {'needs_reconstruction': 1}
        assert response.json()['current_jobs'][0]['job_id'] == job['job_id']
        assert response.json()['sessions'][0]['date_key'] == '2026-09-14'
        detail = client.get('/api/knowledge/jobs/' + job['job_id']).json()
        assert detail['status'] == 'pending'
        assert detail['result'] is None
        assert detail['attempts'] == []
        assert client.get('/api/knowledge/jobs/missing').status_code == 404


def test_edit_immediately_hides_current_publication_before_inventory_tick(tmp_path):
    cfg, vault, plan, args = committed(tmp_path)
    receipt = verify_publication(**args)
    c = connect(cfg.database_path)
    c.execute("update transcript_segments set text='A corrected fact' where segment_id='0'"); c.commit(); c.close()
    with TestClient(create_app(config=cfg)) as client:
        status = client.get('/api/knowledge/status').json()
        assert status['counts'] == {'source_changed': 1}
        assert status['current_jobs'] == []
        assert client.get('/api/knowledge/jobs/' + receipt['job_id']).json()['status'] == 'source_changed'
