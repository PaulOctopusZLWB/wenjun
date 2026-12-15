# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from personal_context_node.knowledge_coverage import reconcile_knowledge, knowledge_status
from personal_context_node.knowledge_inventory import sync_source_changes, sync_vault_references, KnowledgeInventoryWorker
import threading
import fcntl
from personal_context_node.storage.sqlite import connect
from test_knowledge_coverage import setup, SID


def test_source_edit_is_detected_and_incrementally_reconciled(tmp_path):
    cfg, vault = setup(tmp_path)
    cfg = cfg.model_copy(update={'knowledge_vault': vault})
    reconcile_knowledge(config=cfg, vault=vault)
    c = connect(cfg.database_path)
    assert c.execute('select count(*) from knowledge_dirty_sessions').fetchone()[0] == 0
    c.execute("update transcript_segments set text='New statement' where segment_id='0'"); c.commit()
    assert c.execute('select count(*) from knowledge_dirty_sessions').fetchone()[0] == 1
    assert knowledge_status(config=cfg)['counts'] == {'source_changed': 1}
    first = sync_source_changes(config=cfg)
    assert first['processed'] == first['jobs_created'] == 1
    assert first['errors'] == []
    assert sync_source_changes(config=cfg)['processed'] == 0
    assert {r['status'] for r in knowledge_status(config=cfg)['jobs']} == {'pending', 'superseded'}
    c.close()


def test_timestamp_only_change_does_not_requeue(tmp_path):
    cfg, vault = setup(tmp_path)
    reconcile_knowledge(config=cfg, vault=vault)
    c = connect(cfg.database_path)
    c.execute("update segment_person_overrides set updated_at='later'"); c.commit()
    assert c.execute('select count(*) from knowledge_dirty_sessions').fetchone()[0] == 0
    c.execute("update session_participants set status='absent'"); c.commit()
    assert c.execute('select count(*) from knowledge_dirty_sessions').fetchone()[0] == 1
    c.close()


def test_routing_line_move_does_not_create_new_work(tmp_path):
    cfg, vault = setup(tmp_path)
    p = vault / '人物模型/PCN 会话覆盖审计.md'
    row = f'| day | {SID} | time | 9 | 已覆盖，工作讨论 | note |\n'
    p.write_text(row)
    first = reconcile_knowledge(config=cfg, vault=vault)
    p.write_text('New heading\n\n' + row)
    second = reconcile_knowledge(config=cfg, vault=vault)
    assert first['jobs_created'] == 1
    assert second['jobs_created'] == second['jobs_reactivated'] == 0


def test_attendee_only_person_rename_dirties_the_session(tmp_path):
    cfg, vault = setup(tmp_path)
    c = connect(cfg.database_path)
    c.execute("insert into persons(person_id,display_name,person_type,is_self,created_at,updated_at) values('p2','Guest','contact',0,'now','now')")
    c.execute("insert into session_participants values(?,'p2','present','manual',null,'now')", (SID,))
    c.commit()
    reconcile_knowledge(config=cfg, vault=vault)
    c.execute("update persons set display_name='Correct name' where person_id='p2'"); c.commit()
    assert c.execute('select session_id from knowledge_dirty_sessions').fetchone()[0] == SID
    c.close()


def test_worker_retries_startup_and_stops_without_orphan_thread(tmp_path, monkeypatch):
    cfg, vault = setup(tmp_path)
    cfg = cfg.model_copy(update={'knowledge_vault': vault, 'knowledge_auto_inventory': True, 'knowledge_poll_seconds': 1})
    ready = threading.Event()
    calls = []
    def reconcile(**kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OSError('temporary read failure')
        ready.set()
        return {'sessions': [], 'jobs_created': 0}
    monkeypatch.setattr('personal_context_node.knowledge_inventory.reconcile_knowledge', reconcile)
    worker = KnowledgeInventoryWorker(cfg)
    try:
        worker.start()
        assert ready.wait(4)
        assert worker.status()['running']
    finally:
        worker.stop()
    assert not worker.status()['running']


def test_vault_changes_reconcile_without_audio_database_edits(tmp_path):
    cfg, vault = setup(tmp_path)
    cfg = cfg.model_copy(update={'knowledge_vault': vault})
    reconcile_knowledge(config=cfg, vault=vault)
    assert sync_vault_references(config=cfg)['processed'] == 0
    note = vault / '进度汇报/meeting.md'
    note.write_text(SID + '\nInitial evidence')
    assert sync_vault_references(config=cfg)['jobs_created'] == 1
    assert knowledge_status(config=cfg)['counts'] == {'referenced_unverified': 1}
    assert sync_vault_references(config=cfg)['processed'] == 0
    note.write_text(SID + '\nChanged conclusion')
    assert sync_vault_references(config=cfg)['jobs_created'] == 1
    note.unlink()
    assert sync_vault_references(config=cfg)['processed'] == 1
    assert knowledge_status(config=cfg)['counts'] == {'needs_reconstruction': 1}


def test_vault_routing_change_excludes_pending_job(tmp_path):
    cfg, vault = setup(tmp_path)
    cfg = cfg.model_copy(update={'knowledge_vault': vault})
    reconcile_knowledge(config=cfg, vault=vault)
    p = vault / '人物模型/PCN 会话覆盖审计.md'
    row = f'| day | {SID} | time | 9 | 排除：私人 | none |\n'
    p.write_text(row)
    assert sync_vault_references(config=cfg)['processed'] == 1
    assert knowledge_status(config=cfg)['counts'] == {'excluded': 1}
    p.write_text('Heading moved\n\n' + row)
    assert sync_vault_references(config=cfg)['processed'] == 0


def test_worker_recovers_after_previous_process_releases_lock(tmp_path, monkeypatch):
    cfg, vault = setup(tmp_path)
    cfg = cfg.model_copy(update={'knowledge_vault': vault, 'knowledge_auto_inventory': True, 'knowledge_poll_seconds': 1})
    root = cfg.data_dir / 'exports/knowledge_runs'
    root.mkdir(parents=True, exist_ok=True)
    blocked, ready = threading.Event(), threading.Event()
    original = fcntl.flock
    def observe_lock(handle, flags):
        try:
            return original(handle, flags)
        except BlockingIOError:
            blocked.set()
            raise
    def reconcile(**kwargs):
        ready.set()
        return {'sessions': [], 'jobs_created': 0}
    with (root / 'inventory.lock').open('a+') as held:
        original(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        monkeypatch.setattr('personal_context_node.knowledge_inventory.fcntl.flock', observe_lock)
        monkeypatch.setattr('personal_context_node.knowledge_inventory.reconcile_knowledge', reconcile)
        worker = KnowledgeInventoryWorker(cfg)
        try:
            worker.start()
            assert blocked.wait(3)
            assert worker.status()['running']
            assert not ready.is_set()
            original(held, fcntl.LOCK_UN)
            assert ready.wait(3)
        finally:
            worker.stop()
