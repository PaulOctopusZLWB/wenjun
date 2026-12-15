# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Zero-staleness in-process read cache keyed by SQLite database + WAL state.

SQLite's main database `(size, mtime_ns, header[24:28])` combined with non-empty `-wal`
`(size, mtime_ns, head32, tail32)` changes atomically on every committed transaction —
both while transactions live in the WAL and after a same-size WAL checkpoint writes back
to the main file — while staying completely stable across read-only connection open/close
cycles (which transiently create and unlink a zero-byte `-wal` file). Computing this token
takes ~0.04 ms. Per-slot single-flight locking prevents cold-cache request stampedes.
"""
from __future__ import annotations

import copy
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Callable, TypeVar

T = TypeVar("T")

_CACHE_LOCK = threading.Lock()
# Maps (namespace, str(db_path), extra_key) -> (db_state_token, cached_value)
_CACHE: OrderedDict[tuple[object, ...], tuple[tuple[object, ...], object]] = OrderedDict()
_INFLIGHT_LOCKS: dict[tuple[object, ...], threading.Lock] = {}
_MAX_ENTRIES = 96


def db_state_token(db_path: Path) -> tuple[object, ...]:
    """Return a fast, exact fingerprint of the current committed state of a SQLite DB.

    Ignores zero-byte `-wal` creation/unlink/mtime jitter (which SQLite performs on
    read-only open/close without modifying any data) while catching every actual write:
    - in-WAL commits via non-empty `(wsize, wst.st_mtime_ns, w_head, w_tail)`
    - checkpointed writes (including same-size in-place updates) via
      `(st.st_size, st.st_mtime_ns, hdr[24:28])`
    """
    try:
        st = db_path.stat()
        with db_path.open("rb") as f:
            hdr = f.read(32)
        db_part: tuple[object, ...] = (st.st_size, st.st_mtime_ns, hdr[24:28])
    except OSError:
        return ("missing", str(db_path))

    wal_path = Path(f"{db_path}-wal")
    try:
        wst = wal_path.stat()
        wsize = wst.st_size
        if wsize > 0:
            with wal_path.open("rb") as wf:
                w_head = wf.read(32)
                if wsize > 64:
                    wf.seek(wsize - 32)
                    w_tail = wf.read(32)
                else:
                    w_tail = w_head
            wal_part: tuple[object, ...] | None = (wsize, wst.st_mtime_ns, w_head, w_tail)
        else:
            wal_part = None
    except OSError:
        wal_part = None

    return (str(db_path), db_part, wal_part)


def cached_db_read(
    db_path: Path,
    namespace: str,
    loader: Callable[[], T],
    *,
    extra_key: tuple[object, ...] = (),
    copy_result: bool = True,
) -> T:
    """Return a cached read-only query result if SQLite has not changed since computation."""
    token = db_state_token(db_path)
    slot_key = (namespace, str(db_path), extra_key)
    flight_key = (slot_key, token)
    with _CACHE_LOCK:
        entry = _CACHE.get(slot_key)
        if entry is not None and entry[0] == token:
            _CACHE.move_to_end(slot_key)
            val = entry[1]
            return copy.deepcopy(val) if copy_result else val  # type: ignore[return-value]
        key_lock = _INFLIGHT_LOCKS.setdefault(flight_key, threading.Lock())

    with key_lock:
        with _CACHE_LOCK:
            entry = _CACHE.get(slot_key)
            if entry is not None and entry[0] == token:
                _CACHE.move_to_end(slot_key)
                val = entry[1]
                return copy.deepcopy(val) if copy_result else val  # type: ignore[return-value]
        try:
            result = loader()
            stored = copy.deepcopy(result) if copy_result else result
            with _CACHE_LOCK:
                _CACHE[slot_key] = (token, stored)
                _CACHE.move_to_end(slot_key)
                while len(_CACHE) > _MAX_ENTRIES:
                    _CACHE.popitem(last=False)
            return result
        finally:
            with _CACHE_LOCK:
                _INFLIGHT_LOCKS.pop(flight_key, None)


def invalidate_db_cache() -> None:
    """Clear all cached entries (mainly for tests or explicit forced refreshes)."""
    with _CACHE_LOCK:
        _CACHE.clear()
