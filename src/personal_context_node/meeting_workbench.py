# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Meeting-scoped review, membership and immutable exports.

Source sessions and recordings remain untouched: a meeting is a versioned view of
non-overlapping transcript spans, including spans that share a source session.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from personal_context_node.config import AppConfig
from personal_context_node.context_priors.dingtalk import match_priors_for_window
from personal_context_node.evidence_ledger import snapshot_evidence_in_transaction
from personal_context_node.knowledge_coverage import _digest
from personal_context_node.session_groups import session_groups
from personal_context_node.storage.sqlite import connect, initialize


class MeetingConflict(ValueError):
    """The meeting or selected evidence changed since it was displayed."""


VALID_CONTEXT_ROUTES = frozenset({
    "unreviewed",
    "work_internal",
    "work_external",
    "course",
    "private_excluded",
    "low_value_excluded",
})

_CACHE_LOCK = threading.Lock()
_VIRTUAL_SCOPES: dict[tuple[str, str], dict] = {}
_VERIFIED_EXPORTS: dict[tuple[str, int, int, str], bool] = {}


def _meeting_route_info(conn, meeting_id: str) -> tuple[str, str]:
    try:
        row = conn.execute(
            "select context_route, note from meeting_context_routes where meeting_id = ?",
            (meeting_id,),
        ).fetchone()
    except Exception:
        return ("unreviewed", "")
    if row is None:
        return ("unreviewed", "")
    return (str(row["context_route"] or "unreviewed"), str(row["note"] or ""))


def _meeting_knowledge_state(conn, session_ids: list[str]) -> str | None:
    if not session_ids:
        return None
    placeholders = ",".join("?" for _ in session_ids)
    try:
        rows = conn.execute(
            f"select state from knowledge_coverage where session_id in ({placeholders})",
            tuple(session_ids),
        ).fetchall()
    except Exception:
        return None
    states = {str(r[0]) for r in rows}
    if not states:
        return None
    if states == {"published"}:
        return "published"
    if "published" in states or "partially_published" in states:
        return "partially_published"
    if states == {"excluded"}:
        return "excluded"
    if "referenced_unverified" in states:
        return "referenced_unverified"
    if "source_changed" in states:
        return "source_changed"
    return "needs_reconstruction"


def _cache_key(conn, meeting_id: str) -> tuple[str, str]:
    row = conn.execute("pragma database_list").fetchone()
    return (str(row[2]) if row else "", meeting_id)


def _verified_export(path: str, expected_sha256: str) -> bool:
    try:
        target = Path(path)
        stat = target.stat()
        if not target.is_file():
            return False
        key = (str(target), stat.st_size, stat.st_mtime_ns, expected_sha256)
        if key not in _VERIFIED_EXPORTS:
            digest = hashlib.sha256()
            with target.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            _VERIFIED_EXPORTS[key] = digest.hexdigest() == expected_sha256
            while len(_VERIFIED_EXPORTS) > 1000:
                _VERIFIED_EXPORTS.pop(next(iter(_VERIFIED_EXPORTS)))
        return _VERIFIED_EXPORTS[key]
    except (OSError, ValueError):
        return False


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _rows(conn, sql: str, args=()) -> list[dict]:
    return [dict(row) for row in conn.execute(sql, args)]


def _source_segments(conn, session_id: str) -> list[dict]:
    return _rows(conn, """select t.segment_id,t.session_id,t.audio_file_id,t.start_ms,t.end_ms,
        t.absolute_start_at,t.absolute_end_at,t.text,t.language,t.speaker,t.speaker_cluster_id,
        t.evidence_id,v.person_id,v.attribution_source,p.display_name,p.person_type,
        o.source as override_source,a.sha256 as audio_sha256,a.recorded_at as audio_recorded_at
        from transcript_segments t join v_segment_attribution v using(segment_id)
        join audio_files a using(audio_file_id)
        left join persons p on p.person_id=v.person_id
        left join segment_person_overrides o using(segment_id)
        where t.session_id=? and t.is_active=1
        order by coalesce(t.absolute_start_at,''),t.audio_file_id,t.start_ms,t.segment_id""", (session_id,))


def _source_ids(conn, session_id: str) -> list[str]:
    return [str(row[0]) for row in conn.execute("""select segment_id from transcript_segments
        where session_id=? and is_active=1
        order by coalesce(absolute_start_at,''),audio_file_id,start_ms,segment_id""", (session_id,))]


def _plain_span(session_id: str, ids: list[str], source_revision_id: str | None = None) -> dict:
    if not ids:
        raise ValueError("录音范围不能为空")
    span = {"session_id": session_id, "first_segment_id": ids[0], "last_segment_id": ids[-1],
            "segment_ids": ids}
    if source_revision_id:
        span["source_revision_id"] = source_revision_id
    return span


def _segment_time(segment: dict, *, end: bool = False) -> str:
    absolute = segment.get("absolute_end_at" if end else "absolute_start_at")
    if absolute:
        return str(absolute)
    try:
        return (datetime.fromisoformat(str(segment["audio_recorded_at"])) +
                timedelta(milliseconds=int(segment["end_ms" if end else "start_ms"]))).isoformat()
    except (KeyError, TypeError, ValueError, OverflowError):
        return ""


def _virtual_id(spans: list[dict]) -> str:
    boundaries = [{key: span[key] for key in ("session_id", "first_segment_id", "last_segment_id")} for span in spans]
    return "meeting_auto_" + _digest(boundaries)[:32]


def _session_info(conn) -> dict[str, dict]:
    counts = {
        str(r[0]): (int(r[1]), r[2], r[3])
        for r in conn.execute(
            """select session_id, count(*), min(absolute_start_at), max(absolute_end_at)
               from transcript_segments where is_active=1 group by session_id"""
        )
    }
    rows = _rows(conn, """select s.session_id,s.date_key,s.name,s.started_at,s.ended_at,
        f.finalized_at as legacy_finalized_at,f.export_md_path as legacy_export_path,f.export_json_path as legacy_json_path
        from sessions s left join session_finalizations f using(session_id)
        order by s.started_at,s.session_id""")
    out: dict[str, dict] = {}
    for row in rows:
        cnt, min_start, max_end = counts.get(str(row["session_id"]), (0, None, None))
        row["segment_count"] = cnt
        row["_min_start"] = min_start
        row["_max_end"] = max_end
        out[row["session_id"]] = row
    return out


def _preload_summary_maps(conn) -> dict[str, object]:
    audio_by_session: dict[str, set[str]] = defaultdict(set)
    for sid, afid in conn.execute(
        "select session_id, audio_file_id from transcript_segments where is_active=1 group by session_id, audio_file_id"
    ):
        if sid is not None and afid is not None:
            audio_by_session[str(sid)].add(str(afid))

    routes: dict[str, tuple[str, str]] = {}
    try:
        for mid, route, note in conn.execute("select meeting_id, context_route, note from meeting_context_routes"):
            routes[str(mid)] = (str(route or "unreviewed"), str(note or ""))
    except Exception:
        pass

    kc_by_session: dict[str, str] = {}
    try:
        for sid, st in conn.execute("select session_id, state from knowledge_coverage"):
            kc_by_session[str(sid)] = str(st)
    except Exception:
        pass

    finals: dict[str, dict] = {}
    try:
        for row in conn.execute(
            """select meeting_id, finalized_at, export_md_path, export_json_path, input_revision, boundary_revision_id
               from meeting_finalizations order by finalized_at desc, finalization_id desc"""
        ):
            mid = str(row["meeting_id"])
            if mid not in finals:
                finals[mid] = {
                    "finalized_at": row["finalized_at"],
                    "export_md_path": row["export_md_path"],
                    "export_json_path": row["export_json_path"],
                    "input_revision": row["input_revision"],
                    "boundary_revision_id": row["boundary_revision_id"],
                }
    except Exception:
        pass

    return {
        "audio_by_session": audio_by_session,
        "routes": routes,
        "kc_by_session": kc_by_session,
        "finals": finals,
    }


def _aggregate_knowledge_state(states: set[str]) -> str | None:
    if not states:
        return None
    if states == {"published"}:
        return "published"
    if "published" in states or "partially_published" in states:
        return "partially_published"
    if states == {"excluded"}:
        return "excluded"
    if "referenced_unverified" in states:
        return "referenced_unverified"
    if "source_changed" in states:
        return "source_changed"
    return "needs_reconstruction"


def _summary(conn, meeting_id: str, title: str | None, state: str, spans: list[dict],
             sessions: dict[str, dict], *, empty_context: dict | None = None, virtual: bool = False,
             preloaded: dict[str, object] | None = None) -> dict:
    parts = []
    segment_count = 0
    recording_ids: set[str] = set()
    selected_by_session: dict[str, set[str]] = defaultdict(set)
    audio_map = preloaded["audio_by_session"] if preloaded else None
    for span in spans:
        ids = span.get("segment_ids", [])
        if not ids:
            continue
        sid = span["session_id"]
        info = sessions.get(sid, {})
        segment_count += len(ids)
        selected_by_session[sid].update(ids)
        is_full_session = (
            audio_map is not None
            and int(info.get("segment_count") or 0) > 0
            and len(ids) == int(info.get("segment_count") or 0)
        )
        if is_full_session:
            recording_ids.update(audio_map.get(sid, ()))
            part_start = info.get("_min_start") or info.get("started_at", "")
            part_end = info.get("_max_end") or info.get("ended_at", "")
        else:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                marks = ",".join("?" for _ in chunk)
                recording_ids.update(str(row[0]) for row in conn.execute(
                    f"select distinct audio_file_id from transcript_segments where segment_id in ({marks})", chunk))
            first = conn.execute("select absolute_start_at from transcript_segments where segment_id=?", (ids[0],)).fetchone()
            last = conn.execute("select absolute_end_at from transcript_segments where segment_id=?", (ids[-1],)).fetchone()
            part_start = (first[0] if first else None) or info.get("started_at", "")
            part_end = (last[0] if last else None) or info.get("ended_at", "")
        parts.append({"session_id": sid, "first_segment_id": ids[0], "last_segment_id": ids[-1],
                      "started_at": part_start,
                      "ended_at": part_end,
                      "segment_count": len(ids)})
    parts.sort(key=lambda part: (part["started_at"], part["session_id"], part["first_segment_id"]))
    empty_context = empty_context or {}
    started = parts[0]["started_at"] if parts else empty_context.get("started_at", "")
    ended = max((part["ended_at"] for part in parts), default=empty_context.get("ended_at", ""))
    date_key = started[:10] or empty_context.get("date_key", "")
    finalized = None
    if not virtual:
        if preloaded is not None:
            fin = preloaded["finals"].get(meeting_id)
            if fin:
                finalized = dict(fin)
        else:
            final = conn.execute("""select finalized_at,export_md_path,export_json_path,input_revision,boundary_revision_id
                from meeting_finalizations where meeting_id=? order by finalized_at desc,finalization_id desc limit 1""",
                (meeting_id,)).fetchone()
            if final:
                finalized = dict(final)
    legacy_finalized = state != "proposed" and bool(parts) and all(
        sessions.get(sid, {}).get("legacy_finalized_at") and
        len(ids) == sessions.get(sid, {}).get("segment_count") for sid, ids in selected_by_session.items())
    if preloaded is not None:
        context_route, context_note = preloaded["routes"].get(meeting_id, ("unreviewed", ""))
        kc_map = preloaded["kc_by_session"]
        knowledge_state = _aggregate_knowledge_state({kc_map[s] for s in selected_by_session if s in kc_map})
    else:
        context_route, context_note = _meeting_route_info(conn, meeting_id)
        knowledge_state = _meeting_knowledge_state(conn, sorted(selected_by_session.keys()))
    return {"meeting_id": meeting_id, "title": title or (f"{started[11:16]} 待审核会议" if started else "待补录会议"),
            "state": state, "date_key": date_key, "started_at": started, "ended_at": ended,
            "segment_count": segment_count, "recording_count": len(recording_ids), "parts": parts,
            "finalized": finalized, "legacy_finalized": legacy_finalized, "virtual": virtual,
            "context_route": context_route, "context_note": context_note, "knowledge_state": knowledge_state,
            "_spans": spans}


def _list_conn(conn, *, sessions: dict[str, dict] | None = None) -> list[dict]:
    if sessions is None:
        sessions = _session_info(conn)
    preloaded = _preload_summary_maps(conn)
    source_cache: dict[str, list[str]] = {}

    def source(sid: str) -> list[str]:
        if sid not in source_cache:
            source_cache[sid] = _source_ids(conn, sid)
        return source_cache[sid]

    claimed: dict[str, set[str]] = defaultdict(set)
    meetings = []
    for row in conn.execute("""select m.meeting_id,m.title,m.state,r.payload_json
        from logical_meetings m join logical_meeting_revisions r on r.revision_id=m.current_revision_id
        where m.state in ('accepted','proposed') order by m.created_at,m.meeting_id"""):
        try:
            payload = json.loads(row["payload_json"])
            spans = payload["spans"]
            if not isinstance(spans, list):
                continue
            for span in spans:
                claimed[span["session_id"]].update(span["segment_ids"])
            meetings.append(_summary(conn, row["meeting_id"], row["title"], row["state"], spans, sessions,
                                     empty_context=payload.get("empty_context"), preloaded=preloaded))
        except (TypeError, KeyError, ValueError, json.JSONDecodeError):
            # A damaged historical boundary is not an excuse to consume its source elsewhere.
            continue

    free_full: set[str] = set()
    residual: list[dict] = []
    for sid, info in sessions.items():
        if not claimed.get(sid):
            if int(info["segment_count"] or 0):
                free_full.add(sid)
            continue
        active = source(sid)
        run: list[str] = []
        for segment_id in active:
            if segment_id in claimed[sid]:
                if run:
                    residual.append(_plain_span(sid, run)); run = []
            else:
                run.append(segment_id)
        if run:
            residual.append(_plain_span(sid, run))

    grouped: set[str] = set()
    # Only pass unclaimed full sessions into session_groups — accepted/draft sessions are already
    # materialized above, so passing all sessions would waste hundreds of ms re-hashing old ledgers.
    for group in session_groups(conn, sorted(free_full)):
        members = group["session_ids"]
        if group["source"] != "continuous" or not set(members).issubset(free_full):
            continue
        spans = [_plain_span(sid, source(sid)) for sid in members if source(sid)]
        if len(spans) < 2:
            continue
        grouped.update(members)
        meetings.append(_summary(conn, _virtual_id(spans), None, "suggested", spans, sessions, virtual=True, preloaded=preloaded))
    for sid in sorted(free_full - grouped, key=lambda key: sessions[key]["started_at"]):
        ids = source(sid)
        if ids:
            span = _plain_span(sid, ids)
            meetings.append(_summary(conn, _virtual_id([span]), sessions[sid].get("name"), "suggested", [span], sessions, virtual=True, preloaded=preloaded))
    for span in residual:
        meetings.append(_summary(conn, _virtual_id([span]), None, "suggested", [span], sessions, virtual=True, preloaded=preloaded))
    for item in meetings:
        if item["virtual"]:
            with _CACHE_LOCK:
                _VIRTUAL_SCOPES[_cache_key(conn, item["meeting_id"])] = item
                while len(_VIRTUAL_SCOPES) > 1000:
                    _VIRTUAL_SCOPES.pop(next(iter(_VIRTUAL_SCOPES)))
    return sorted(meetings, key=lambda item: (item["started_at"], item["meeting_id"]), reverse=True)


def _export_file_fingerprint(finalized: dict | None) -> tuple[object, ...] | None:
    if not finalized:
        return None
    parts: list[object] = []
    for key in ("export_md_path", "export_json_path"):
        p = finalized.get(key)
        if not p:
            parts.append(None)
            continue
        try:
            st = Path(str(p)).stat()
            parts.append((str(p), st.st_size, st.st_mtime_ns))
        except OSError:
            parts.append((str(p), "missing"))
    return tuple(parts)


def list_meetings(*, config: AppConfig, limit: int | None = 100, copy_result: bool = True) -> list[dict]:
    from personal_context_node.storage.db_cache import cached_db_read

    def _load_all() -> tuple[list[dict], dict[str, tuple[object, ...] | None]]:
        conn = connect(config.database_path)
        try:
            initialize(conn)
            sessions = _session_info(conn)
            items = _list_conn(conn, sessions=sessions)
            file_fps: dict[str, tuple[object, ...] | None] = {}
            for item in items:
                if item["finalized"]:
                    item["finalized"] = _detail_conn(
                        conn, _meeting(conn, item["meeting_id"]), sessions=sessions
                    )["finalized"]
                    file_fps[str(item["meeting_id"])] = _export_file_fingerprint(item["finalized"])
            cleaned = [{k: v for k, v in item.items() if k != "_spans"} for item in items]
            return cleaned, file_fps
        finally:
            conn.close()

    all_items, cached_fps = cached_db_read(
        config.database_path, "list_meetings_all", _load_all, copy_result=copy_result
    )

    # Re-verify external export files on disk (< 0.2 ms for finalized items) so out-of-band
    # export deletion or edits invalidate immediately with zero staleness.
    stale_ids = [
        mid for mid, prev_fp in cached_fps.items()
        if _export_file_fingerprint(next((i["finalized"] for i in all_items if i["meeting_id"] == mid), None)) != prev_fp
    ]
    if stale_ids:
        conn = connect(config.database_path)
        try:
            initialize(conn)
            sessions = _session_info(conn)
            for item in all_items:
                if item["meeting_id"] in stale_ids and item["finalized"]:
                    item["finalized"] = _detail_conn(
                        conn, _meeting(conn, item["meeting_id"]), sessions=sessions
                    )["finalized"]
        finally:
            conn.close()

    if limit is not None:
        return all_items[:max(1, min(limit, 500))]
    return all_items


def _meeting(conn, meeting_id: str) -> dict:
    row = conn.execute("""select m.meeting_id,m.title,m.state,m.current_revision_id,r.payload_json
        from logical_meetings m join logical_meeting_revisions r on r.revision_id=m.current_revision_id
        where m.meeting_id=? and m.state in ('accepted','proposed')""", (meeting_id,)).fetchone()
    if row:
        payload = json.loads(row["payload_json"])
        return {**dict(row), "spans": payload["spans"], "empty_context": payload.get("empty_context"), "virtual": False}
    item = _VIRTUAL_SCOPES.get(_cache_key(conn, meeting_id))
    if item is None:
        item = next((candidate for candidate in _list_conn(conn)
                     if candidate["meeting_id"] == meeting_id and candidate["virtual"]), None)
    if item:
        selected = {sid for span in item["_spans"] for sid in span["segment_ids"]}
        for span in item["_spans"]:
            active = _source_ids(conn, span["session_id"])
            try:
                start, end = active.index(span["first_segment_id"]), active.index(span["last_segment_id"])
            except ValueError as exc:
                raise MeetingConflict("录音范围已变化，请刷新") from exc
            if active[start:end + 1] != span["segment_ids"]:
                raise MeetingConflict("录音范围已变化，请刷新")
        for row in conn.execute("""select r.payload_json from logical_meetings m
            join logical_meeting_revisions r on r.revision_id=m.current_revision_id
            where m.state in ('accepted','proposed')"""):
            try:
                if any(selected.intersection(span["segment_ids"]) for span in json.loads(row[0])["spans"]):
                    raise MeetingConflict("录音已归入其他会议，请刷新")
            except (KeyError, TypeError, json.JSONDecodeError) as exc:
                raise MeetingConflict("其他会议范围需要核对") from exc
        return {"meeting_id": meeting_id, "title": item["title"], "state": "suggested", "current_revision_id": None,
                "spans": item["_spans"], "empty_context": None, "virtual": True}
    raise ValueError("会议不存在或已发生变化，请刷新")


def _unknown_fingerprint(segment: dict) -> str:
    return _digest({key: segment.get(key) for key in (
        "segment_id", "session_id", "audio_file_id", "start_ms", "end_ms", "text", "person_id", "override_source"
    )})


def _content_key(segment: dict) -> dict:
    return {key: segment.get(key) for key in (
        "segment_id", "audio_file_id", "start_ms", "end_ms", "absolute_start_at", "absolute_end_at",
        "text", "language", "evidence_id"
    )}


def _source_content_version(segments: list[dict]) -> str:
    return "sv_" + _digest([{**_content_key(segment), "audio_sha256": segment["audio_sha256"]} for segment in segments])


def _baseline_is_current(conn, span: dict, current: dict[str, dict]) -> bool:
    from personal_context_node.evidence_ledger import decode_evidence_row

    revision = span.get("source_revision_id")
    if not revision:
        return False
    row = conn.execute("select * from evidence_revisions where revision_id=? and session_id=?",
                       (revision, span["session_id"])).fetchone()
    if not row:
        return False
    try:
        payload = decode_evidence_row(row)
        if "ev_" + _digest(payload) != revision:
            return False
        original = {segment["segment_id"]: segment for segment in payload["segments"]}
        recording_hashes = {recording["audio_file_id"]: recording["sha256"] for recording in payload["recordings"]}
        return all(sid in original and sid in current and _content_key(original[sid]) == _content_key(current[sid])
                   and recording_hashes.get(current[sid]["audio_file_id"]) == current[sid]["audio_sha256"]
                   for sid in span["segment_ids"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return False


def _detail_conn(conn, meeting: dict, *, sessions: dict[str, dict] | None = None) -> dict:
    meeting_id = meeting["meeting_id"]
    spans = meeting["spans"]
    if sessions is None:
        sessions = _session_info(conn)
    source_cache: dict[str, list[dict]] = {}
    source_maps: dict[str, dict[str, dict]] = {}
    selected: dict[str, set[str]] = defaultdict(set)
    segments: list[dict] = []
    parts: list[dict] = []
    needs_scope_review = False
    contiguous_scope = True
    for span in spans:
        sid = span["session_id"]
        if sid not in source_cache:
            source_cache[sid] = _source_segments(conn, sid)
            source_maps[sid] = {segment["segment_id"]: segment for segment in source_cache[sid]}
        ids = span.get("segment_ids", [])
        if not ids or selected[sid].intersection(ids):
            needs_scope_review = True
            continue
        selected[sid].update(ids)
        if any(segment_id not in source_maps[sid] for segment_id in ids):
            needs_scope_review = True
            contiguous_scope = False
        else:
            ordered = [segment["segment_id"] for segment in source_cache[sid]]
            start, end = ordered.index(ids[0]), ordered.index(ids[-1])
            if start > end or ordered[start:end + 1] != ids:
                needs_scope_review = True
                contiguous_scope = False
        if not meeting["virtual"] and not _baseline_is_current(conn, span, source_maps[sid]):
            needs_scope_review = True
        rows = [source_maps[sid][segment_id] for segment_id in ids if segment_id in source_maps[sid]]
        segments.extend(rows)
        # One stored span can cross recorder files; show each file as a distinct source.
        run: list[dict] = []
        for segment in rows:
            if run and run[-1]["audio_file_id"] != segment["audio_file_id"]:
                parts.append(_part(sid, run)); run = []
            run.append(segment)
        if run:
            parts.append(_part(sid, run))
    segments.sort(key=lambda row: (_segment_time(row), row["audio_file_id"], row["start_ms"], row["segment_id"]))
    parts.sort(key=lambda part: (part["started_at"], part["session_id"], part["first_segment_id"]))

    participant_rows = _rows(conn, """select mp.person_id,p.display_name,mp.status,mp.source
        from meeting_participants mp join persons p using(person_id) where mp.meeting_id=? order by p.display_name""",
        (meeting_id,)) if not meeting["virtual"] else []
    explicit = {row["person_id"]: row for row in participant_rows}
    people: dict[str, dict] = {}
    source_absent: dict[str, set[str]] = defaultdict(set)
    # A user-labelled utterance inside the meeting proves that person spoke here.
    for segment in segments:
        pid = segment["person_id"]
        if (pid and segment["person_type"] in {"contact", "self"}
                and segment["override_source"] in {"manual", "reviewed"}):
            people[pid] = {"person_id": pid, "display_name": segment["display_name"], "status": "present", "source": "labeled_speech"}
    # A session-wide attendance verdict is reusable only when the entire source session
    # belongs to this meeting. Partial source sessions can contain a different meeting.
    for sid, ids in selected.items():
        if ids != {row["segment_id"] for row in source_cache[sid]}:
            continue
        for row in conn.execute("""select sp.person_id,p.display_name,sp.status from session_participants sp
            join persons p using(person_id) where sp.session_id=? and sp.status in ('present','absent')
            and sp.source in ('manual','reviewed')
            and p.person_type in ('contact','self')""", (sid,)):
            if row["status"] == "absent":
                source_absent[sid].add(row["person_id"])
            else:
                people.setdefault(row["person_id"], {"person_id": row["person_id"], "display_name": row["display_name"],
                                                     "status": "present", "source": "whole_source_attendance"})
    people.update(explicit)
    participants = sorted(people.values(), key=lambda row: (row["status"] != "present", row["display_name"] or ""))
    statuses = {row["person_id"]: row["status"] for row in participants}

    unknown_saved = {}
    if not meeting["virtual"]:
        unknown_saved = {row["segment_id"]: row["input_fingerprint"] for row in conn.execute(
            "select segment_id,input_fingerprint from meeting_unknown_decisions where meeting_id=?", (meeting_id,))
                         if any(row["segment_id"] in ids for ids in selected.values())}
    negative: dict[str, set[str]] = defaultdict(set)
    for sid in selected:
        for row in conn.execute("select segment_id,person_id from segment_identity_negative_feedback where session_id=?", (sid,)):
            if row["segment_id"] in selected[sid]:
                negative[row["segment_id"]].add(row["person_id"])

    from personal_context_node.identity_acceptance import valid_acceptances
    automatic = {sid: valid_acceptances(conn, sid) for sid in selected}
    known: dict[str, dict] = {}
    unknown: dict[tuple[str, str], dict] = {}
    conflicts = []
    public_segments = []
    for segment in segments:
        pid = segment["person_id"]
        is_person = bool(pid and segment["person_type"] in {"contact", "self"})
        is_noise = segment["person_type"] == "non_speaker"
        skipped = segment["attribution_source"] == "skipped_attribution"
        unknown_accepted = (skipped or (segment["person_type"] == "unknown_voice" and
            segment["override_source"] in {"manual", "reviewed"}) or
            unknown_saved.get(segment["segment_id"]) == _unknown_fingerprint(segment))
        rejected = bool(pid and (pid in negative[segment["segment_id"]] or pid in source_absent[segment["session_id"]]))
        status = statuses.get(pid) if pid else None
        manual = segment["override_source"] in {"manual", "reviewed"}
        if is_person and manual and (status == "absent" or rejected):
            conflicts.append(segment["segment_id"])
        confirmed = is_person and status == "present" and not rejected and not unknown_accepted
        if is_person and not confirmed and not unknown_accepted and status != "absent" and not rejected:
            candidate = known.setdefault(pid, {"person_id": pid, "display_name": segment["display_name"],
                "status": "suggested", "segment_ids": [], "segment_count": 0, "total_speech_ms": 0, "text_chars": 0,
                "sample_text": segment["text"]})
            _add_candidate(candidate, segment)
        elif not confirmed and not is_noise and not unknown_accepted:
            cluster_id = str(segment["speaker_cluster_id"] or "")
            if cluster_id.startswith("vp_") and not cluster_id.endswith("_unassigned"):
                # Session-wide CAM++ voiceprint clusters already unify the same voice across 30-min WAV splits.
                key = ("cluster", cluster_id)
            else:
                voice = str(cluster_id or segment["speaker"] or segment["segment_id"])
                # Raw diarization labels (spk_01, speaker1) can repeat across different recorder files.
                key = (segment["audio_file_id"], voice)
            candidate = unknown.setdefault(key, {"status": "unknown", "segment_ids": [], "segment_count": 0,
                "total_speech_ms": 0, "text_chars": 0, "substantive_count": 0,
                "sample_text": segment["text"], "session_id": segment["session_id"]})
            _add_candidate(candidate, segment)
        display = segment["display_name"] if confirmed else "噪音/多人" if is_noise else "交接/归属未定" if skipped else "未知声音"
        public_segments.append({**segment, "absolute_start_at": _segment_time(segment), "absolute_end_at": _segment_time(segment, end=True),
            "speaker_display": display,
            "meeting_identity": "confirmed" if confirmed else "noise" if is_noise else "unknown",
            "identity_status": ("confirmed" if confirmed and manual else
                                "auto_accepted" if confirmed and segment["segment_id"] in automatic[segment["session_id"]] else
                                "inferred" if confirmed else "noise" if is_noise else "skipped_attribution" if skipped else "unknown"),
            "automatic_identity_decision": automatic[segment["session_id"]].get(segment["segment_id"]) if confirmed else None,
            "unknown_accepted": unknown_accepted, "audio_url": f"/api/audio/segments/{segment['segment_id']}"})

    def eligible(candidate: dict) -> bool:
        count = candidate["segment_count"]
        if count < 8 or not (candidate["total_speech_ms"] >= 15000 or candidate["text_chars"] >= 80):
            return False
        # Pure sub-450ms filler dust ("嗯/啊/对") with <3 substantive (>=1s) utterances is not a real human voice blocker.
        if candidate.get("status") == "unknown":
            avg_ms = candidate["total_speech_ms"] / float(max(1, count))
            if avg_ms < 450.0 and candidate.get("substantive_count", 0) < 3:
                return False
        return True

    known_candidates = [candidate for candidate in known.values() if eligible(candidate)]
    unknown_candidates = []
    for number, candidate in enumerate((candidate for candidate in unknown.values() if eligible(candidate)), 1):
        candidate["safe_label"] = f"未知声音 {number}"
        unknown_candidates.append(candidate)
    present_count = sum(row["status"] == "present" for row in participants)
    uncertain_count = sum(row["status"] == "uncertain" for row in participants)
    unresolved = len(known_candidates) + len(unknown_candidates) + uncertain_count + len(conflicts)
    input_payload = {"meeting_id": meeting_id, "boundary_revision": meeting["current_revision_id"],
        "spans": [{key: span.get(key) for key in ("session_id", "first_segment_id", "last_segment_id", "segment_ids")}
                  for span in spans], "segments": public_segments, "participants": participants,
        "unknown_decisions": sorted(unknown_saved.items()), "needs_scope_review": needs_scope_review,
        "scope_review_sources": {sid: _source_content_version(rows) for sid, rows in source_cache.items()} if needs_scope_review else {}}
    revision = "mr_" + _digest(input_payload)
    final = None
    if not meeting["virtual"]:
        row = conn.execute("""select * from meeting_finalizations where meeting_id=?
            order by finalized_at desc,finalization_id desc limit 1""", (meeting_id,)).fetchone()
        if row:
            final = dict(row)
            final["files_verified"] = (_verified_export(final["export_md_path"], final["md_sha256"]) and
                                       _verified_export(final["export_json_path"], final["json_sha256"]))
            final["current"] = final["input_revision"] == revision and not needs_scope_review and final["files_verified"]
    first = _segment_time(segments[0]) if segments else (meeting.get("empty_context") or {}).get("started_at", "")
    last = max((_segment_time(segment, end=True) for segment in segments), default=(meeting.get("empty_context") or {}).get("ended_at", ""))
    expected_count = sum(len(span.get("segment_ids", [])) for span in spans)
    legacy_exports = []
    for sid, ids in selected.items():
        info = sessions.get(sid, {})
        if ids == {row["segment_id"] for row in source_cache[sid]} and info.get("legacy_finalized_at"):
            legacy_exports.append({"session_id": sid, "started_at": info.get("started_at", ""), "ended_at": info.get("ended_at", ""),
                "finalized_at": info["legacy_finalized_at"], "has_markdown": bool(info.get("legacy_export_path") and Path(info["legacy_export_path"]).is_file()),
                "has_json": bool(info.get("legacy_json_path") and Path(info["legacy_json_path"]).is_file())})
    context_route, context_note = _meeting_route_info(conn, meeting_id)
    knowledge_state = _meeting_knowledge_state(conn, sorted(selected.keys()))
    dingtalk_priors = match_priors_for_window(conn, started_at=first, ended_at=last)
    return {"meeting_id": meeting_id, "title": meeting["title"], "state": meeting["state"], "virtual": meeting["virtual"],
        "revision": revision, "boundary_revision": meeting["current_revision_id"], "started_at": first, "ended_at": last,
        "segment_count": len(segments), "parts": parts, "participants": participants, "candidates": known_candidates,
        "unknown_candidates": unknown_candidates, "segments": public_segments, "needs_scope_review": needs_scope_review,
        "can_confirm_scope": contiguous_scope and len(segments) == expected_count and len({row["segment_id"] for row in segments}) == expected_count,
        "legacy_exports": legacy_exports,
        "context_route": context_route,
        "context_note": context_note,
        "knowledge_state": knowledge_state,
        "dingtalk_priors": dingtalk_priors,
        "gate": {"present_count": present_count, "unresolved_candidate_count": unresolved,
                 "unknown_segment_count": sum(row["meeting_identity"] == "unknown" for row in public_segments)},
        "can_finalize": bool(segments) and present_count > 0 and unresolved == 0 and not needs_scope_review,
        "finalized": final}


def _part(session_id: str, rows: list[dict]) -> dict:
    return {"session_id": session_id, "audio_file_id": rows[0]["audio_file_id"],
            "first_segment_id": rows[0]["segment_id"], "last_segment_id": rows[-1]["segment_id"],
            "started_at": _segment_time(rows[0]), "ended_at": _segment_time(rows[-1], end=True),
            "segment_count": len(rows), "segment_ids": [row["segment_id"] for row in rows]}


def _add_candidate(candidate: dict, segment: dict) -> None:
    candidate["segment_ids"].append(segment["segment_id"])
    candidate["segment_count"] += 1
    dur = max(0, int(segment["end_ms"]) - int(segment["start_ms"]))
    candidate["total_speech_ms"] += dur
    text = segment["text"].strip()
    candidate["text_chars"] += len(text)
    if dur >= 1000 and len(text) >= 4:
        candidate["substantive_count"] = candidate.get("substantive_count", 0) + 1
    if len(text) > len(str(candidate.get("sample_text") or "").strip()):
        candidate["sample_text"] = segment["text"]


def meeting_detail(*, config: AppConfig, meeting_id: str, copy_result: bool = True) -> dict:
    from personal_context_node.storage.db_cache import cached_db_read

    def _load() -> tuple[dict, tuple[object, ...] | None]:
        conn = connect(config.database_path)
        try:
            initialize(conn)
            conn.execute("begin")
            det = _detail_conn(conn, _meeting(conn, meeting_id))
            return det, _export_file_fingerprint(det.get("finalized"))
        finally:
            conn.close()

    detail, cached_fp = cached_db_read(
        config.database_path, "meeting_detail", _load, extra_key=(meeting_id,), copy_result=copy_result
    )
    if cached_fp is not None and _export_file_fingerprint(detail.get("finalized")) != cached_fp:
        detail, _ = _load()
    return detail


def meeting_export_history(*, config: AppConfig, meeting_id: str) -> list[dict]:
    conn = connect(config.database_path)
    try:
        initialize(conn); conn.execute("begin")
        meeting = _meeting(conn, meeting_id)
        detail = _detail_conn(conn, meeting)
        if meeting["virtual"]:
            return []
        result = []
        for row in conn.execute("""select finalization_id,finalized_at,input_revision,export_md_path,export_json_path,md_sha256,json_sha256,segment_count
            from meeting_finalizations where meeting_id=? order by finalized_at desc,finalization_id desc""", (meeting_id,)):
            verified = (_verified_export(row["export_md_path"], row["md_sha256"]) and
                        _verified_export(row["export_json_path"], row["json_sha256"]))
            result.append({"version": row["finalization_id"], "finalized_at": row["finalized_at"],
                "segment_count": row["segment_count"], "files_verified": verified,
                "current": verified and row["input_revision"] == detail["revision"] and not detail["needs_scope_review"]})
        return result
    finally:
        conn.close()


def meeting_export_file(*, config: AppConfig, meeting_id: str, kind: str, version: str | None = None) -> dict:
    if kind not in {"markdown", "json"}:
        raise ValueError("无效的导出格式")
    conn = connect(config.database_path)
    try:
        initialize(conn); conn.execute("begin")
        meeting = _meeting(conn, meeting_id)
        if meeting["virtual"]:
            raise ValueError("会议尚未导出")
        if version:
            row = conn.execute("select * from meeting_finalizations where meeting_id=? and finalization_id=?", (meeting_id, version)).fetchone()
        else:
            row = conn.execute("select * from meeting_finalizations where meeting_id=? order by finalized_at desc,finalization_id desc limit 1", (meeting_id,)).fetchone()
        if not row:
            raise ValueError("会议尚未导出")
        path = row["export_md_path" if kind == "markdown" else "export_json_path"]
        sha = row["md_sha256" if kind == "markdown" else "json_sha256"]
        if not _verified_export(path, sha):
            raise ValueError("导出文件不存在或已变化")
        return {"path": path, "title": meeting["title"]}
    finally:
        conn.close()


def _check_revision(detail: dict, expected_revision: str) -> None:
    if not expected_revision or detail["revision"] != expected_revision:
        raise MeetingConflict("会议内容已在其他页面更新，请刷新后重试")


def _persist(conn, meeting: dict, spans: list[dict], *, state: str | None = None,
             empty_context: dict | None = None, exclude_meetings: set[str] | None = None) -> str:
    meeting_id = meeting["meeting_id"]
    state = state or ("proposed" if meeting["virtual"] else meeting["state"])
    if not spans:
        state = "proposed"
    selected: set[str] = set()
    resolved = []
    cache: dict[str, dict] = {}
    for span in spans:
        sid = span["session_id"]
        if sid not in cache:
            pack, revision, _ = snapshot_evidence_in_transaction(conn, sid)
            cache[sid] = {"pack": pack, "revision": revision}
        ids = [segment["segment_id"] for segment in cache[sid]["pack"]["segments"]]
        try:
            first, last = ids.index(span["first_segment_id"]), ids.index(span["last_segment_id"])
        except ValueError as exc:
            raise MeetingConflict("录音边界已变化，请重新选择") from exc
        if first > last:
            raise ValueError("起点必须早于终点")
        members = ids[first:last + 1]
        if span.get("segment_ids") is not None and members != span["segment_ids"]:
            raise MeetingConflict("录音中的发言边界已变化，请重新选择范围")
        if selected.intersection(members):
            raise ValueError("会议范围不能重复")
        selected.update(members)
        resolved.append(_plain_span(sid, members, cache[sid]["revision"]))
    def span_order(span: dict) -> tuple:
        segment = next(item for item in cache[span["session_id"]]["pack"]["segments"]
                       if item["segment_id"] == span["first_segment_id"])
        return (segment.get("absolute_start_at") or "", segment.get("audio_file_id") or "",
                segment.get("start_ms") or 0, segment["segment_id"])
    resolved.sort(key=span_order)
    merged: list[dict] = []
    for span in resolved:
        if merged and merged[-1]["session_id"] == span["session_id"]:
            ordered = [segment["segment_id"] for segment in cache[span["session_id"]]["pack"]["segments"]]
            if ordered.index(merged[-1]["last_segment_id"]) + 1 == ordered.index(span["first_segment_id"]):
                merged[-1] = _plain_span(span["session_id"], merged[-1]["segment_ids"] + span["segment_ids"], span["source_revision_id"])
                continue
        merged.append(span)
    resolved = merged
    excluded = {meeting_id, *(exclude_meetings or set())}
    for row in conn.execute("""select m.meeting_id,r.payload_json from logical_meetings m
        join logical_meeting_revisions r on r.revision_id=m.current_revision_id
        where m.state in ('accepted','proposed')"""):
        if row["meeting_id"] in excluded:
            continue
        try:
            other = json.loads(row["payload_json"])["spans"]
            if any(selected.intersection(span["segment_ids"]) for span in other):
                raise MeetingConflict("所选发言已属于另一场会议，请先从原会议移出")
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise MeetingConflict("另一场会议的范围需要先核对") from exc
    now = _now()
    payload = {"meeting_id": meeting_id, "title": meeting["title"], "state": state, "spans": resolved,
               "reason": "用户在会议工作台确认范围", "decision_source": "user", "supersedes": [],
               "previous_revision_id": meeting.get("current_revision_id"),
               "empty_context": empty_context}
    revision = "lm_" + _digest(payload)
    conn.execute("""insert into logical_meetings values(?,?,?,null,null,?,?) on conflict(meeting_id) do nothing""",
                 (meeting_id, meeting["title"], state, now, now))
    conn.execute("insert or ignore into logical_meeting_revisions values(?,?,?,?)",
                 (revision, meeting_id, json.dumps(payload, ensure_ascii=False), now))
    conn.execute("update logical_meetings set title=?,state=?,current_revision_id=?,updated_at=? where meeting_id=?",
                 (meeting["title"], state, revision, now, meeting_id))
    return revision


def _ensure_materialized(conn, meeting: dict) -> dict:
    if meeting["virtual"]:
        _persist(conn, meeting, meeting["spans"], state="proposed")
        return _meeting(conn, meeting["meeting_id"])
    return meeting


def set_meeting_participant(*, config: AppConfig, meeting_id: str, person_id: str,
                            status: str, expected_revision: str) -> dict:
    if status not in {"present", "absent", "uncertain"}:
        raise ValueError("无效的出席状态")
    before = meeting_detail(config=config, meeting_id=meeting_id)
    _check_revision(before, expected_revision)
    conn = connect(config.database_path)
    try:
        initialize(conn); conn.execute("begin immediate")
        meeting = _meeting(conn, meeting_id)
        _check_revision(_detail_conn(conn, meeting), expected_revision)
        person = conn.execute("select person_type from persons where person_id=?", (person_id,)).fetchone()
        if not person or person[0] not in {"contact", "self"}:
            raise ValueError("请选择实际参会人")
        _ensure_materialized(conn, meeting)
        conn.execute("""insert into meeting_participants values(?,?,?,?,?)
            on conflict(meeting_id,person_id) do update set status=excluded.status,source=excluded.source,updated_at=excluded.updated_at""",
            (meeting_id, person_id, status, "manual", _now()))
        conn.commit()
        return _detail_conn(conn, _meeting(conn, meeting_id))
    finally:
        conn.close()


def confirm_meeting_scope(*, config: AppConfig, meeting_id: str, expected_revision: str) -> dict:
    before = meeting_detail(config=config, meeting_id=meeting_id)
    _check_revision(before, expected_revision)
    if not before["can_confirm_scope"]:
        raise ValueError("录音中的发言边界已变化，请重新选择范围")
    conn = connect(config.database_path)
    try:
        initialize(conn); conn.execute("begin immediate")
        meeting = _meeting(conn, meeting_id)
        detail = _detail_conn(conn, meeting)
        _check_revision(detail, expected_revision)
        if not detail["can_confirm_scope"]:
            raise MeetingConflict("录音中的发言边界已变化，请重新选择范围")
        _persist(conn, meeting, meeting["spans"], state="accepted")
        conn.commit()
        return _detail_conn(conn, _meeting(conn, meeting_id))
    finally:
        conn.close()


def meeting_scope_options(*, config: AppConfig, meeting_id: str) -> dict:
    conn = connect(config.database_path)
    try:
        initialize(conn); conn.execute("begin")
        meeting = _meeting(conn, meeting_id)
        detail = _detail_conn(conn, meeting)
        cache: dict[str, list[dict]] = {}
        options = []
        for span in meeting["spans"]:
            sid = span["session_id"]
            if sid not in cache:
                cache[sid] = _source_segments(conn, sid)
            options.append({"session_id": sid, "first_segment_id": span["first_segment_id"],
                "last_segment_id": span["last_segment_id"], "segments": [
                    {"segment_id": row["segment_id"], "started_at": _segment_time(row), "text": row["text"]}
                    for row in cache[sid]]})
        return {"meeting_id": meeting_id, "revision": detail["revision"], "spans": options,
                "source_versions": {sid: _source_content_version(rows) for sid, rows in cache.items()}}
    finally:
        conn.close()


def replace_meeting_scope(*, config: AppConfig, meeting_id: str, expected_revision: str,
                          spans: list[dict], source_versions: dict[str, str]) -> dict:
    conn = connect(config.database_path)
    try:
        initialize(conn); conn.execute("begin immediate")
        meeting = _meeting(conn, meeting_id)
        detail = _detail_conn(conn, meeting)
        _check_revision(detail, expected_revision)
        old = meeting["spans"]
        if len(spans) != len(old) or any(new.get("session_id") != prior["session_id"] for new, prior in zip(spans, old)):
            raise ValueError("请逐个重新选择本场录音的起点和终点")
        cache = {sid: _source_segments(conn, sid) for sid in {span["session_id"] for span in old}}
        if {sid: _source_content_version(rows) for sid, rows in cache.items()} != source_versions:
            raise MeetingConflict("录音内容已变化，请重新选择范围")
        updated = []
        selected: set[str] = set()
        for span in spans:
            sid = span["session_id"]
            ids = [row["segment_id"] for row in cache[sid]]
            try:
                start, end = ids.index(span["first_segment_id"]), ids.index(span["last_segment_id"])
            except (KeyError, ValueError) as exc:
                raise MeetingConflict("选择的发言已变化，请重新选择") from exc
            if start > end:
                raise ValueError("起点必须早于终点")
            members = ids[start:end + 1]
            if selected.intersection(members):
                raise ValueError("会议范围不能重复")
            selected.update(members)
            updated.append(_plain_span(sid, members))
        old_active = {sid: set() for sid in cache}
        for span in old:
            old_active[span["session_id"]].update(span["segment_ids"])
        removed = []
        for sid, rows in cache.items():
            run: list[str] = []
            for row in rows:
                segment_id = row["segment_id"]
                if segment_id in old_active[sid] and segment_id not in selected:
                    run.append(segment_id)
                elif run:
                    removed.append(_plain_span(sid, run)); run = []
            if run:
                removed.append(_plain_span(sid, run))
        _persist(conn, meeting, updated, state="accepted")
        created = []
        for span in removed:
            first = next(row for row in cache[span["session_id"]] if row["segment_id"] == span["first_segment_id"])
            start = _segment_time(first)
            new_id = "meeting_" + uuid4().hex
            draft = {"meeting_id": new_id, "title": f"{start[:10]} {start[11:16]} 待审核会议".strip(), "state": "proposed", "virtual": True}
            _persist(conn, draft, [span], state="proposed")
            created.append(new_id)
        conn.commit()
        return {"meeting": _detail_conn(conn, _meeting(conn, meeting_id)), "new_meeting_ids": created}
    finally:
        conn.close()


def accept_unknown(*, config: AppConfig, meeting_id: str, segment_ids: list[str], expected_revision: str) -> dict:
    ids = list(dict.fromkeys(segment_ids))
    if not ids:
        raise ValueError("请先选择需要保留未知的发言")
    before = meeting_detail(config=config, meeting_id=meeting_id)
    _check_revision(before, expected_revision)
    conn = connect(config.database_path)
    try:
        initialize(conn); conn.execute("begin immediate")
        meeting = _meeting(conn, meeting_id)
        detail = _detail_conn(conn, meeting)
        _check_revision(detail, expected_revision)
        rows = {row["segment_id"]: row for row in detail["segments"]}
        for sid in ids:
            row = rows.get(sid)
            if not row:
                raise MeetingConflict("所选发言不属于本场，请刷新")
            if row["meeting_identity"] == "noise":
                raise ValueError("所选发言已标为噪音，请先修改分类")
            if row["person_id"] and row["person_type"] in {"contact", "self"} and row["override_source"] in {"manual", "reviewed"}:
                raise ValueError("人工标注存在冲突，请先核对人物")
        _ensure_materialized(conn, meeting)
        now = _now()
        conn.executemany("""insert into meeting_unknown_decisions values(?,?,?,?)
            on conflict(meeting_id,segment_id) do update set input_fingerprint=excluded.input_fingerprint,updated_at=excluded.updated_at""",
            [(meeting_id, sid, _unknown_fingerprint(rows[sid]), now) for sid in ids])
        conn.commit()
        return _detail_conn(conn, _meeting(conn, meeting_id))
    finally:
        conn.close()


def label_meeting_segments(*, config: AppConfig, meeting_id: str, segment_ids: list[str], expected_revision: str,
                           person_id: str | None = None, display_name: str | None = None, noise: bool = False,
                           allow_reassign: bool = False) -> dict:
    ids = list(dict.fromkeys(segment_ids))
    if not ids:
        raise ValueError("请先选择发言")
    if sum((bool(person_id), bool(display_name and display_name.strip()), noise)) != 1:
        raise ValueError("请选择已有的人物或填写一个新人物姓名")
    before = meeting_detail(config=config, meeting_id=meeting_id)
    _check_revision(before, expected_revision)
    from personal_context_node.speaker_review import upsert_segment_person_override
    conn = connect(config.database_path)
    try:
        initialize(conn); conn.execute("begin immediate")
        meeting = _meeting(conn, meeting_id)
        detail = _detail_conn(conn, meeting)
        _check_revision(detail, expected_revision)
        rows = {row["segment_id"]: row for row in detail["segments"]}
        if any(sid not in rows for sid in ids):
            raise MeetingConflict("所选发言不属于本场，请刷新")
        if not allow_reassign and any(rows[sid]["person_id"] and rows[sid]["person_type"] in {"contact", "self"}
                and rows[sid]["override_source"] in {"manual", "reviewed"} and rows[sid]["person_id"] != person_id for sid in ids):
            raise ValueError("所选声音含人工标注，请在原文中逐段核对后修改")
        # This is an explicit user edit of only the selected utterances; unlike the
        # session helper it does not mark the person present in the whole source session.
        _ensure_materialized(conn, meeting)
        now = _now()
        if display_name:
            from personal_context_node.person_names import require_available_person_name
            name = require_available_person_name(conn, display_name)
            person_id = "per_" + uuid4().hex
            conn.execute("insert into persons(person_id,display_name,person_type,is_self,created_at,updated_at) values(?,?,'contact',0,?,?)",
                         (person_id, name, now, now))
        elif noise:
            from personal_context_node.person_names import matching_person
            existing = matching_person(conn, "噪音/多人")
            if existing and existing["person_type"] != "non_speaker":
                raise ValueError("噪音分类名称已被人物占用，请先调整名称")
            person_id = str(existing["person_id"]) if existing else "per_" + uuid4().hex
            if not existing:
                conn.execute("insert into persons(person_id,display_name,person_type,is_self,created_at,updated_at) values(?,'噪音/多人','non_speaker',0,?,?)",
                             (person_id, now, now))
        person = conn.execute("select display_name,person_type from persons where person_id=?", (person_id,)).fetchone()
        if not person or person["person_type"] not in {"contact", "self", "non_speaker"}:
            raise ValueError("请选择人物或噪音分类")
        for sid in ids:
            upsert_segment_person_override(conn, segment_id=sid, person_id=person_id,
                                           person_label=person["display_name"], now=now, source="manual")
            conn.execute("delete from meeting_unknown_decisions where meeting_id=? and segment_id=?", (meeting_id, sid))
            conn.execute("delete from segment_identity_negative_feedback where segment_id=? and person_id=?", (sid, person_id))
        if person["person_type"] in {"contact", "self"}:
            conn.execute("""insert into meeting_participants values(?,?,'present','manual',?)
                on conflict(meeting_id,person_id) do update set status='present',source='manual',updated_at=excluded.updated_at""",
                (meeting_id, person_id, now))
        conn.commit()
        result = _detail_conn(conn, _meeting(conn, meeting_id))
    finally:
        conn.close()
    from personal_context_node.speaker_embeddings import clear_projection_results_cache, enroll_person
    clear_projection_results_cache()
    if person["person_type"] in {"contact", "self"}:
        try:
            enroll_person(config=config, person_id=person_id)
        except ValueError:
            pass
    return result


def reject_meeting_candidate(*, config: AppConfig, meeting_id: str, person_id: str,
                             segment_ids: list[str], expected_revision: str) -> dict:
    ids = list(dict.fromkeys(segment_ids))
    if not ids:
        raise ValueError("请先选择需要核对的发言")
    before = meeting_detail(config=config, meeting_id=meeting_id)
    _check_revision(before, expected_revision)
    conn = connect(config.database_path)
    try:
        initialize(conn); conn.execute("begin immediate")
        meeting = _meeting(conn, meeting_id)
        detail = _detail_conn(conn, meeting)
        _check_revision(detail, expected_revision)
        rows = {row["segment_id"]: row for row in detail["segments"]}
        if any(sid not in rows or rows[sid]["person_id"] != person_id for sid in ids):
            raise MeetingConflict("人物归属已变化，请刷新")
        if any(rows[sid]["override_source"] in {"manual", "reviewed"} for sid in ids):
            raise ValueError("所选发言含人工标注，请逐段核对后修改")
        _ensure_materialized(conn, meeting)
        now = _now()
        for sid in ids:
            conn.execute("""insert into segment_identity_negative_feedback(segment_id,person_id,session_id,source,note,updated_at)
                values(?,?,?,'manual',?,?) on conflict(segment_id,person_id) do update set
                session_id=excluded.session_id,source=excluded.source,note=excluded.note,updated_at=excluded.updated_at""",
                (sid, person_id, rows[sid]["session_id"], "会议中确认不是该人物", now))
            conn.execute("delete from segment_person_overrides where segment_id=? and person_id=? and source='voiceprint'", (sid, person_id))
        conn.commit()
        result = _detail_conn(conn, _meeting(conn, meeting_id))
    finally:
        conn.close()
    from personal_context_node.speaker_embeddings import clear_projection_results_cache
    clear_projection_results_cache()
    return result


def _subtract_range(spans: list[dict], session_id: str, first: str, last: str) -> tuple[list[dict], dict]:
    remaining = []
    removed = None
    for span in spans:
        ids = span["segment_ids"]
        if span["session_id"] != session_id or first not in ids or last not in ids:
            remaining.append(span)
            continue
        if removed is not None:
            raise ValueError("录音范围重复")
        start, end = ids.index(first), ids.index(last)
        if start > end:
            raise ValueError("起点必须早于终点")
        if start:
            remaining.append(_plain_span(session_id, ids[:start], span.get("source_revision_id")))
        removed = _plain_span(session_id, ids[start:end + 1], span.get("source_revision_id"))
        if end + 1 < len(ids):
            remaining.append(_plain_span(session_id, ids[end + 1:], span.get("source_revision_id")))
    if removed is None:
        raise MeetingConflict("所选录音范围已变化，请刷新")
    return remaining, removed


def exclude_recording(*, config: AppConfig, meeting_id: str, session_id: str, first_segment_id: str,
                      last_segment_id: str, expected_revision: str) -> dict:
    before = meeting_detail(config=config, meeting_id=meeting_id)
    _check_revision(before, expected_revision)
    conn = connect(config.database_path)
    try:
        initialize(conn); conn.execute("begin immediate")
        meeting = _meeting(conn, meeting_id)
        detail = _detail_conn(conn, meeting)
        _check_revision(detail, expected_revision)
        remaining, removed = _subtract_range(meeting["spans"], session_id, first_segment_id, last_segment_id)
        empty = {"started_at": detail["started_at"], "ended_at": detail["ended_at"], "date_key": str(detail["started_at"] or "")[:10]}
        _persist(conn, meeting, remaining, empty_context=empty)
        first = next(row for row in detail["segments"] if row["segment_id"] == removed["first_segment_id"])
        start = str(first["absolute_start_at"] or "")
        new_id = "meeting_" + uuid4().hex
        new = {"meeting_id": new_id, "title": f"{start[:10]} {start[11:16]} 待审核会议".strip(),
               "state": "proposed", "virtual": True}
        _persist(conn, new, [removed], state="proposed")
        conn.commit()
        return {"meeting": _detail_conn(conn, _meeting(conn, meeting_id)), "new_meeting_id": new_id}
    finally:
        conn.close()


def include_recording(*, config: AppConfig, meeting_id: str, source_meeting_id: str, session_id: str,
                      first_segment_id: str, last_segment_id: str, expected_revision: str,
                      source_expected_revision: str) -> dict:
    if meeting_id == source_meeting_id:
        raise ValueError("不能从同一场会议移动录音")
    target_before = meeting_detail(config=config, meeting_id=meeting_id)
    source_before = meeting_detail(config=config, meeting_id=source_meeting_id)
    _check_revision(target_before, expected_revision)
    _check_revision(source_before, source_expected_revision)
    if source_before["state"] == "accepted":
        raise ValueError("请先从已确认的会议移出该录音")
    conn = connect(config.database_path)
    try:
        initialize(conn); conn.execute("begin immediate")
        target = _meeting(conn, meeting_id)
        source = _meeting(conn, source_meeting_id)
        target_detail = _detail_conn(conn, target)
        source_detail = _detail_conn(conn, source)
        _check_revision(target_detail, expected_revision)
        _check_revision(source_detail, source_expected_revision)
        if source["state"] == "accepted":
            raise ValueError("请先从已确认的会议移出该录音")
        left, moved = _subtract_range(source["spans"], session_id, first_segment_id, last_segment_id)
        source_empty = {"started_at": source_detail["started_at"], "ended_at": source_detail["ended_at"],
                        "date_key": str(source_detail["started_at"] or "")[:10]}
        _persist(conn, target, [*target["spans"], moved], exclude_meetings={source_meeting_id})
        _persist(conn, source, left, empty_context=source_empty, exclude_meetings={meeting_id})
        if not left and not source["virtual"]:
            # An explicit "present" verdict for the entire moved draft remains
            # evidence for the receiving meeting. Absence is not transferable:
            # someone absent from this recording may appear elsewhere in the meeting.
            for row in conn.execute("select person_id from meeting_participants where meeting_id=? and status='present'", (source_meeting_id,)).fetchall():
                existing = conn.execute("select status from meeting_participants where meeting_id=? and person_id=?", (meeting_id, row["person_id"])).fetchone()
                if not existing:
                    conn.execute("insert into meeting_participants values(?,?,'present','moved_meeting_attendance',?)", (meeting_id, row["person_id"], _now()))
                elif existing["status"] == "absent":
                    conn.execute("update meeting_participants set status='uncertain',source='merge_conflict',updated_at=? where meeting_id=? and person_id=?", (_now(), meeting_id, row["person_id"]))
        conn.commit()
        return {"meeting": _detail_conn(conn, _meeting(conn, meeting_id)), "source_meeting_id": source_meeting_id}
    finally:
        conn.close()


def available_recordings(*, config: AppConfig, meeting_id: str) -> list[dict]:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        _meeting(conn, meeting_id)
        result = []
        for item in _list_conn(conn):
            if item["meeting_id"] == meeting_id or item["state"] == "accepted" or not item["parts"]:
                continue
            detail = _detail_conn(conn, _meeting(conn, item["meeting_id"]))
            for part in detail["parts"]:
                result.append({"meeting_id": item["meeting_id"], "title": item["title"],
                               "revision": detail["revision"], "part": part})
        return result
    finally:
        conn.close()


def _meeting_markdown(detail: dict, finalized_at: str) -> str:
    lines = [f"# {detail['title']}", "", f"时间：{detail['started_at']} – {detail['ended_at']}",
             f"定稿时间：{finalized_at}", "", "## 参会人员", ""]
    present = [person["display_name"] for person in detail["participants"] if person["status"] == "present"]
    lines.extend(f"- {name}" for name in present)
    lines.extend(["", "## 录音与转写", ""])
    for segment in detail["segments"]:
        stamp = str(segment["absolute_start_at"] or "")[11:19]
        lines.append(f"- {stamp} **{segment['speaker_display']}**：{segment['text']}")
    return "\n".join(lines) + "\n"


def finalize_meeting(*, config: AppConfig, meeting_id: str, expected_revision: str) -> dict:
    before = meeting_detail(config=config, meeting_id=meeting_id)
    _check_revision(before, expected_revision)
    if not before["can_finalize"]:
        raise ValueError("请先确认出席人员并处理待确认声音")
    conn = connect(config.database_path)
    written: list[Path] = []
    committed = False
    try:
        initialize(conn); conn.execute("begin immediate")
        meeting = _meeting(conn, meeting_id)
        detail = _detail_conn(conn, meeting)
        _check_revision(detail, expected_revision)
        if not detail["can_finalize"]:
            raise ValueError("请先确认出席人员并处理待确认声音")
        # Finalization is the user's confirmation of the current boundary. A new
        # source snapshot refreshes the evidence revision but never edits the sources.
        _persist(conn, meeting, meeting["spans"], state="accepted")
        meeting = _meeting(conn, meeting_id)
        detail = _detail_conn(conn, meeting)
        if not detail["can_finalize"]:
            raise MeetingConflict("会议来源已变化，请重新核对")
        finalized_at = _now()
        finalization_id = "mf_" + uuid4().hex
        date_key = str(detail["started_at"] or "")[:10] or "unknown-date"
        directory = config.data_dir / "exports" / "meetings" / date_key / meeting_id
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        md_path, json_path = directory / f"{finalization_id}.md", directory / f"{finalization_id}.json"
        export_segments = [{**segment, "source_person_id": segment["person_id"],
            "person_id": segment["person_id"] if segment["meeting_identity"] == "confirmed" else None,
            "exclude_from_person_memory": segment["identity_status"] not in {"confirmed", "auto_accepted"}}
            for segment in detail["segments"]]
        json_data = {"schema_version": "meeting_finalization.v1", "meeting_id": meeting_id,
            "title": detail["title"], "started_at": detail["started_at"], "ended_at": detail["ended_at"],
            "finalized_at": finalized_at, "boundary_revision": detail["boundary_revision"],
            "input_revision": detail["revision"], "participants": detail["participants"], "parts": detail["parts"],
            "segments": export_segments}
        raw_json = (json.dumps(json_data, ensure_ascii=False, indent=2) + "\n").encode()
        raw_md = _meeting_markdown(detail, finalized_at).encode()
        for path, raw in ((md_path, raw_md), (json_path, raw_json)):
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            written.append(path)
            with os.fdopen(descriptor, "wb") as output:
                output.write(raw); output.flush(); os.fsync(output.fileno())
        conn.execute("""insert into meeting_finalizations values(?,?,?,?,?,?,?,?,?,?,?)""",
            (finalization_id, meeting_id, detail["boundary_revision"], detail["revision"], finalized_at,
             str(md_path), str(json_path), hashlib.sha256(raw_md).hexdigest(), hashlib.sha256(raw_json).hexdigest(),
             detail["gate"]["present_count"], detail["segment_count"]))
        conn.commit()
        committed = True
        return {"meeting_id": meeting_id, "finalized_at": finalized_at, "segment_count": detail["segment_count"],
                "present_count": detail["gate"]["present_count"], "export_md_path": str(md_path),
                "export_json_path": str(json_path), "revision": detail["revision"]}
    finally:
        if not committed:
            for path in written:
                path.unlink(missing_ok=True)
        conn.close()


def finalize_ready_meetings(*, config: AppConfig) -> dict:
    """Finalize ready reviewed meetings, never silently accept inferred boundaries."""
    finalized, skipped = [], []
    for item in list_meetings(config=config, limit=None):
        if item["finalized"] and item["finalized"].get("current"):
            continue
        if item["legacy_finalized"] and not item["finalized"]:
            # Historical source exports remain available; do not silently create
            # a new meeting artifact for every previously completed recording.
            continue
        if item["state"] != "accepted":
            skipped.append({"meeting_id": item["meeting_id"], "reason": "会议范围待确认"})
            continue
        try:
            detail = meeting_detail(config=config, meeting_id=item["meeting_id"])
            if detail["can_finalize"]:
                finalized.append(finalize_meeting(config=config, meeting_id=item["meeting_id"], expected_revision=detail["revision"]))
            else:
                skipped.append({"meeting_id": item["meeting_id"], "gate": detail["gate"]})
        except (MeetingConflict, ValueError) as exc:
            skipped.append({"meeting_id": item["meeting_id"], "reason": str(exc)})
    return {"finalized": finalized, "skipped": skipped}


def update_meeting_metadata(
    *,
    config: AppConfig,
    meeting_id: str,
    title: str | None = None,
    context_route: str | None = None,
    note: str | None = None,
) -> dict:
    """Rename a logical meeting and/or update its context routing tag (`work_internal`, `work_external`, etc.)."""
    if context_route is not None and context_route not in VALID_CONTEXT_ROUTES:
        raise ValueError(f"无效的会议路由分类: {context_route}")
    clean_title = title.strip() if title is not None else None
    if title is not None and not clean_title:
        raise ValueError("会议标题不能为空")

    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        meeting = _ensure_materialized(conn, _meeting(conn, meeting_id))
        now = _now()
        if clean_title is not None and clean_title != meeting["title"]:
            updated_meeting = {**meeting, "title": clean_title}
            _persist(conn, updated_meeting, meeting["spans"], state=meeting["state"])
        if context_route is not None or note is not None:
            cur_route, cur_note = _meeting_route_info(conn, meeting_id)
            next_route = context_route if context_route is not None else cur_route
            next_note = note.strip() if note is not None else cur_note
            conn.execute(
                """
                insert into meeting_context_routes (meeting_id, context_route, note, updated_at)
                values (?, ?, ?, ?)
                on conflict(meeting_id) do update set
                  context_route = excluded.context_route,
                  note = excluded.note,
                  updated_at = excluded.updated_at
                """,
                (meeting_id, next_route, next_note, now),
            )
            # Propagate privacy exclusion to source sessions only when this meeting covers full session(s)
            # and route is explicitly marked private_excluded or low_value_excluded.
        conn.commit()
        return _detail_conn(conn, _meeting(conn, meeting_id))
    finally:
        conn.close()


def split_meeting_at_segment(
    *,
    config: AppConfig,
    meeting_id: str,
    segment_id: str,
    expected_revision: str,
    new_title: str | None = None,
) -> dict:
    """Split a meeting into two chronological logical meetings right at `segment_id`.

    All utterances strictly before `segment_id` stay in `meeting_id`; `segment_id` and every
    subsequent utterance form a brand-new `proposed` logical meeting — replacing the cumbersome
    3,000-option start/end dropdown with a single click in the transcript stream.
    """
    before = meeting_detail(config=config, meeting_id=meeting_id)
    _check_revision(before, expected_revision)
    ordered_ids = [seg["segment_id"] for seg in before["segments"]]
    if segment_id not in ordered_ids:
        raise ValueError("所选发言不属于当前会议")
    cut_idx = ordered_ids.index(segment_id)
    if cut_idx <= 0:
        raise ValueError("不能在第一句处拆分会议，请选择后续发言作为新会议起点")

    before_set = set(ordered_ids[:cut_idx])
    after_set = set(ordered_ids[cut_idx:])
    cut_time = str(before["segments"][cut_idx].get("absolute_start_at") or "")

    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        meeting = _meeting(conn, meeting_id)
        detail = _detail_conn(conn, meeting)
        _check_revision(detail, expected_revision)

        left_spans: list[dict] = []
        right_spans: list[dict] = []
        for span in meeting["spans"]:
            sid = span["session_id"]
            seg_ids = span["segment_ids"]
            left_ids = [x for x in seg_ids if x in before_set]
            right_ids = [x for x in seg_ids if x in after_set]
            if left_ids:
                left_spans.append(_plain_span(sid, left_ids))
            if right_ids:
                right_spans.append(_plain_span(sid, right_ids))

        if not left_spans or not right_spans:
            raise ValueError("拆分后每场会议至少需要保留一条发言")

        new_id = "meeting_" + uuid4().hex
        title_b = (new_title or "").strip() or (f"{cut_time[11:16]} 拆分会议" if len(cut_time) >= 16 else "拆分新会议")
        new_meeting_stub = {
            "meeting_id": new_id,
            "title": title_b,
            "state": "proposed",
            "current_revision_id": None,
            "virtual": True,
        }
        left_state = (
            "proposed"
            if meeting.get("virtual") or meeting.get("state") not in {"accepted", "proposed"}
            else meeting["state"]
        )
        _persist(conn, meeting, left_spans, state=left_state, exclude_meetings={new_id})
        _persist(conn, new_meeting_stub, right_spans, state="proposed", exclude_meetings={meeting_id})
        conn.commit()
        return {
            "meeting": _detail_conn(conn, _meeting(conn, meeting_id)),
            "new_meeting_id": new_id,
            "new_meeting": _detail_conn(conn, _meeting(conn, new_id)),
        }
    finally:
        conn.close()
