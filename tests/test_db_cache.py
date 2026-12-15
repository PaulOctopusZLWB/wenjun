# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Tests for zero-staleness SQLite WAL-fingerprint read cache."""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from personal_context_node.storage.db_cache import cached_db_read, db_state_token, invalidate_db_cache
from personal_context_node.storage.sqlite import connect, initialize


def test_db_cache_hits_on_unchanged_db_and_invalidates_immediately_on_write(tmp_path: Path) -> None:
    invalidate_db_cache()
    db_path = tmp_path / "test.sqlite"
    conn = connect(db_path)
    initialize(conn)
    conn.execute("insert into persons (person_id, display_name, person_type, created_at, updated_at) values ('p1', 'Alice', 'contact', '2026-11-21', '2026-11-21')")
    conn.commit()
    conn.close()

    calls = 0

    def loader() -> list[str]:
        nonlocal calls
        calls += 1
        c = connect(db_path)
        try:
            return [str(r[0]) for r in c.execute("select display_name from persons order by person_id")]
        finally:
            c.close()

    tok1 = db_state_token(db_path)
    r1 = cached_db_read(db_path, "persons", loader)
    r2 = cached_db_read(db_path, "persons", loader)
    assert r1 == ["Alice"]
    assert r2 == ["Alice"]
    assert calls == 1

    # Mutating returned copy must not poison cache
    r2.append("Mutated")
    assert cached_db_read(db_path, "persons", loader) == ["Alice"]
    assert calls == 1

    # Any SQLite commit immediately changes db_state_token and invalidates cache
    conn2 = connect(db_path)
    conn2.execute("insert into persons (person_id, display_name, person_type, created_at, updated_at) values ('p2', 'Bob', 'contact', '2026-11-21', '2026-11-21')")
    conn2.commit()
    conn2.close()

    tok2 = db_state_token(db_path)
    assert tok2 != tok1
    r3 = cached_db_read(db_path, "persons", loader)
    assert r3 == ["Alice", "Bob"]
    assert calls == 2


def test_db_cache_ignores_zero_byte_wal_jitter_but_catches_same_size_checkpoint(tmp_path: Path) -> None:
    invalidate_db_cache()
    db_path = tmp_path / "test.sqlite"
    conn = connect(db_path)
    initialize(conn)
    conn.execute("insert into persons (person_id, display_name, person_type, created_at, updated_at) values ('p1', 'Alice', 'contact', '2026-11-21', '2026-11-21')")
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()

    calls = 0

    def loader() -> str:
        nonlocal calls
        calls += 1
        c = connect(db_path)
        try:
            row = c.execute("select display_name from persons where person_id='p1'").fetchone()
            return str(row[0])
        finally:
            c.close()

    tok_closed = db_state_token(db_path)
    assert cached_db_read(db_path, "name", loader) == "Alice"
    assert calls == 1

    # Opening a read-only connection creates a 0-byte -wal file; token MUST stay identical.
    reader = connect(db_path)
    initialize(reader)
    reader.execute("select count(*) from persons").fetchone()
    tok_ro_open = db_state_token(db_path)
    assert tok_ro_open == tok_closed
    assert cached_db_read(db_path, "name", loader) == "Alice"
    assert calls == 1
    reader.close()

    # Same-size in-place UPDATE followed by TRUNCATE checkpoint MUST invalidate cache.
    writer = connect(db_path)
    writer.execute("update persons set display_name = 'Alisa' where person_id = 'p1'")
    writer.commit()
    writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    writer.close()

    tok_after_checkpoint = db_state_token(db_path)
    assert tok_after_checkpoint != tok_closed
    assert cached_db_read(db_path, "name", loader) == "Alisa"
    assert calls == 2


def test_db_cache_single_flight_deduplicates_concurrent_cold_reads(tmp_path: Path) -> None:
    invalidate_db_cache()
    db_path = tmp_path / "test.sqlite"
    conn = connect(db_path)
    initialize(conn)
    conn.commit()
    conn.close()

    calls = 0
    lock = threading.Lock()

    def slow_loader() -> str:
        nonlocal calls
        with lock:
            calls += 1
        time.sleep(0.05)
        return "computed"

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: cached_db_read(db_path, "slow", slow_loader, copy_result=False), range(6)))

    assert results == ["computed"] * 6
    assert calls == 1
