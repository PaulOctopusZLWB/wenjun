# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Local background inventory; no model calls or vault writes."""
from __future__ import annotations

import fcntl
import logging
import threading
import json
import time

from personal_context_node.config import AppConfig
from personal_context_node.knowledge_coverage import reconcile_knowledge, _read_vault, routing_decisions
from personal_context_node.storage.sqlite import connect, initialize

logger = logging.getLogger(__name__)


def sync_vault_references(*, config: AppConfig) -> dict:
    """Detect changed meeting notes and routing even with unchanged audio DB."""
    if config.knowledge_vault is None:
        raise ValueError('knowledge.vault is required for automatic inventory')
    references, routes = _read_vault(config.knowledge_vault)
    conn = connect(config.database_path)
    try:
        initialize(conn)
        affected = []
        for row in conn.execute('select session_id,detail_json from knowledge_coverage'):
            detail = json.loads(row['detail_json'])
            sid = row['session_id']
            if (references.get(sid, []) != detail['references']
                    or routing_decisions(routes.get(sid, [])) != routing_decisions(detail['routing_evidence'])):
                affected.append(sid)
    finally:
        conn.close()
    results, errors = [], []
    for sid in affected:
        try:
            results.append(reconcile_knowledge(config=config, vault=config.knowledge_vault, session_id=sid))
        except Exception as exc:
            logger.exception('vault reference reconciliation failed for %s', sid)
            errors.append({'session_id': sid, 'error': str(exc)})
    return {'processed': len(results), 'errors': errors,
            'jobs_created': sum(r['jobs_created'] for r in results)}


def sync_source_changes(*, config: AppConfig, limit: int = 20) -> dict:
    if config.knowledge_vault is None:
        raise ValueError('knowledge.vault is required for automatic inventory')
    if limit < 1:
        raise ValueError('inventory limit must be positive')
    conn = connect(config.database_path)
    try:
        initialize(conn)
        # Pure read first so idle 15s ticks never acquire a SQLite write lock.
        dirty_rows = conn.execute(
            '''select d.session_id, (s.session_id is not null) as session_exists
            from knowledge_dirty_sessions d
            left join sessions s using(session_id)
            order by d.updated_at, d.session_id
            limit ?''',
            (limit,),
        ).fetchall()
        orphan_ids = [str(r[0]) for r in dirty_rows if not r[1]]
        ids = [str(r[0]) for r in dirty_rows if r[1]]
        if orphan_ids:
            placeholders = ",".join("?" for _ in orphan_ids)
            conn.execute(
                f"delete from knowledge_dirty_sessions where session_id in ({placeholders})",
                tuple(orphan_ids),
            )
            conn.commit()
    finally:
        conn.close()
    results, errors = [], []
    for sid in ids:
        try:
            results.append(reconcile_knowledge(config=config, vault=config.knowledge_vault, session_id=sid))
        except Exception as exc:
            # Failed sources retain their change markers for the next tick.
            logger.exception('knowledge inventory failed for %s', sid)
            errors.append({'session_id': sid, 'error': str(exc)})
            failed = connect(config.database_path)
            try:
                failed.execute('update knowledge_dirty_sessions set updated_at=CURRENT_TIMESTAMP where session_id=?', (sid,))
                failed.commit()
            finally:
                failed.close()
    return {'processed': len(results), 'errors': errors,
            'jobs_created': sum(r['jobs_created'] for r in results)}


class KnowledgeInventoryWorker:
    def __init__(self, config: AppConfig, *, startup_delay_seconds: float = 0.0):
        self.config = config
        self.startup_delay_seconds = max(0.0, float(startup_delay_seconds))
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.last_result: dict | None = None
        self.last_error: str | None = None
        self.last_vault_result: dict | None = None

    def start(self) -> None:
        if not self.config.knowledge_auto_inventory or self.thread is not None:
            return
        self.thread = threading.Thread(target=self._run, name='pcn-knowledge-inventory', daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)

    def status(self) -> dict:
        return {'enabled': self.config.knowledge_auto_inventory,
                'running': bool(self.thread and self.thread.is_alive()),
                'last_result': self.last_result, 'last_error': self.last_error,
                'last_vault_result': self.last_vault_result}

    def _run(self) -> None:
        root = self.config.data_dir / 'exports' / 'knowledge_runs'
        root.mkdir(parents=True, exist_ok=True)
        try:
            with (root / 'inventory.lock').open('a+') as handle:
                while not self.stop_event.is_set():
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        self.last_error = '另一进程正在维护知识台账，等待其释放锁。'
                        if self.stop_event.wait(self.config.knowledge_poll_seconds):
                            return
                if self.stop_event.is_set():
                    return
                if self.config.knowledge_vault is None:
                    raise ValueError('knowledge.vault is required for automatic inventory')
                # Let HTTP startup & cache prewarm settle before running the heavy full-vault
                # reconciliation scan so the UI responds instantaneously after service restart.
                if self.startup_delay_seconds > 0 and self.stop_event.wait(self.startup_delay_seconds):
                    return
                # Startup also detects changed vault context and source schema.
                initialized = False
                last_vault_check = time.monotonic()
                while not self.stop_event.is_set():
                    try:
                        if not initialized:
                            initial = reconcile_knowledge(config=self.config, vault=self.config.knowledge_vault)
                            self.last_result = {'startup_sessions': len(initial['sessions']), 'jobs_created': initial['jobs_created']}
                            initialized = True
                        else:
                            self.last_result = sync_source_changes(config=self.config)
                            if time.monotonic() - last_vault_check >= 300:
                                self.last_vault_result = sync_vault_references(config=self.config)
                                last_vault_check = time.monotonic()
                        self.last_error = None
                    except Exception as exc:
                        self.last_error = str(exc)
                        logger.exception('knowledge inventory tick failed')
                    if self.stop_event.wait(self.config.knowledge_poll_seconds):
                        break
        except Exception as exc:
            self.last_error = str(exc)
            logger.exception('knowledge inventory stopped')
