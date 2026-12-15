# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Versioned logical meeting boundaries, independent of physical source sessions."""
from __future__ import annotations

import json
from uuid import uuid4

from personal_context_node.config import AppConfig
from personal_context_node.evidence_ledger import build_evidence, snapshot_evidence
from personal_context_node.knowledge_coverage import _digest
from personal_context_node.knowledge_runner import _now
from personal_context_node.storage.sqlite import connect, initialize


def save_logical_meeting(
    *, config: AppConfig, title: str, spans: list[dict], reason: str,
    meeting_id: str | None = None, state: str = 'proposed',
    decision_source: str = 'agent_proposal', supersedes: list[str] | None = None,
) -> dict:
    """Store a split/merged view without moving transcript segments or notes.

    Accepted meetings cannot share evidence. Explicit supersession allows a
    merge/split replacement while preserving historical boundary decisions.
    """
    if not title.strip() or not reason.strip() or not decision_source.strip():
        raise ValueError('title, boundary reason and decision source are required')
    if state not in {'proposed', 'accepted'} or not spans:
        raise ValueError('nonempty spans and proposed/accepted state required')
    if state == 'accepted' and decision_source not in {'user', 'agent_reviewed', 'imported_review'}:
        raise ValueError('accepted boundaries require a reviewed decision source')
    required = {'session_id', 'first_segment_id', 'last_segment_id'}
    if any(set(s) != required or any(not isinstance(v, str) for v in s.values()) for s in spans):
        raise ValueError('each span requires a source session and two segment anchors')
    for sid in sorted({s['session_id'] for s in spans}):
        snapshot_evidence(config=config, session_id=sid)
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute('begin immediate')
        identifier = meeting_id or 'meeting_' + uuid4().hex
        prior = conn.execute('select * from logical_meetings where meeting_id=?', (identifier,)).fetchone()
        if meeting_id and prior is None:
            raise ValueError('unknown logical meeting')
        if prior and prior['state'] == 'superseded':
            raise ValueError('cannot update a superseded logical meeting')
        if prior and prior['state'] == 'accepted' and state != 'accepted':
            raise ValueError('accepted meeting cannot be silently downgraded to a proposal')
        supersedes = sorted(set(supersedes or []))
        if identifier in supersedes or (supersedes and state != 'accepted'):
            raise ValueError('only an accepted replacement can supersede other meetings')
        for old in supersedes:
            existing = conn.execute('select state,superseded_by from logical_meetings where meeting_id=?', (old,)).fetchone()
            if existing is None or (existing[0] != 'accepted' and not (existing[0] == 'superseded' and existing[1] == identifier)):
                raise ValueError('superseded meetings must be current accepted meetings')
        selected = set()
        resolved = []
        for span in spans:
            pack = build_evidence(conn, span['session_id'])
            revision = 'ev_' + _digest(pack)
            current = conn.execute('select revision_id from session_evidence_heads where session_id=?', (span['session_id'],)).fetchone()[0]
            if revision != current:
                raise ValueError('source changed while constructing meeting boundaries')
            ids = [s['segment_id'] for s in pack['segments']]
            try:
                first, last = ids.index(span['first_segment_id']), ids.index(span['last_segment_id'])
            except ValueError as exc:
                raise ValueError('boundary anchor is not active in the selected source') from exc
            if first > last:
                raise ValueError('meeting span is reversed')
            members = ids[first:last + 1]
            if selected.intersection(members):
                raise ValueError('logical meeting contains overlapping spans')
            selected.update(members)
            resolved.append({**span, 'source_revision_id': revision, 'segment_ids': members})
        if state == 'accepted':
            for other in conn.execute('''select m.meeting_id,r.payload_json from logical_meetings m
                join logical_meeting_revisions r on r.revision_id=m.current_revision_id
                where m.state='accepted' and m.meeting_id!=?''', (identifier,)):
                if other['meeting_id'] in supersedes:
                    continue
                previous = json.loads(other['payload_json'])
                if any(selected.intersection(s['segment_ids']) for s in previous['spans']):
                    raise ValueError('evidence already belongs to another accepted logical meeting')
        payload = {'meeting_id': identifier, 'title': title, 'state': state, 'spans': resolved,
                   'reason': reason, 'decision_source': decision_source, 'supersedes': supersedes}
        revision_id = 'lm_' + _digest(payload)
        now = _now()
        conn.execute('''insert into logical_meetings (meeting_id,title,state,current_revision_id,superseded_by,created_at,updated_at) values(?,?,?,null,null,?,?)
            on conflict(meeting_id) do nothing''', (identifier, title, state, now, now))
        conn.execute('insert or ignore into logical_meeting_revisions values(?,?,?,?)',
                     (revision_id, identifier, json.dumps(payload, ensure_ascii=False), now))
        conn.execute('''update logical_meetings set title=?,state=?,current_revision_id=?,updated_at=?
            where meeting_id=? and (current_revision_id is null or current_revision_id!=?)''',
            (title, state, revision_id, now, identifier, revision_id))
        for old in supersedes:
            conn.execute("update logical_meetings set state='superseded',superseded_by=?,updated_at=? where meeting_id=?",
                         (identifier, now, old))
        conn.commit()
        return {'revision_id': revision_id, **payload}
    finally:
        conn.close()


def audit_logical_meeting(*, config: AppConfig, meeting_id: str) -> dict:
    conn = connect(config.database_path)
    try:
        row = conn.execute('''select m.state,m.superseded_by,r.payload_json from logical_meetings m
            join logical_meeting_revisions r on r.revision_id=m.current_revision_id where m.meeting_id=?''',
            (meeting_id,)).fetchone()
        if row is None:
            raise ValueError('unknown logical meeting')
        payload = json.loads(row['payload_json'])
        changed = []
        for span in payload['spans']:
            try:
                if 'ev_' + _digest(build_evidence(conn, span['session_id'])) != span['source_revision_id']:
                    changed.append(span['session_id'])
            except ValueError:
                changed.append(span['session_id'])
        return {'meeting_id': meeting_id, 'state': row['state'], 'superseded_by': row['superseded_by'],
                'current': not changed and row['state'] != 'superseded', 'changed_sources': sorted(set(changed)),
                'mapping': payload}
    finally:
        conn.close()


def logical_meeting_evidence(*, config: AppConfig, meeting_id: str) -> dict:
    """Assemble accepted, current spans while retaining session-scoped attendance."""
    conn = connect(config.database_path)
    try:
        conn.execute('begin')
        row = conn.execute('''select m.state,m.current_revision_id,r.payload_json from logical_meetings m
            join logical_meeting_revisions r on r.revision_id=m.current_revision_id where m.meeting_id=?''',
            (meeting_id,)).fetchone()
        if row is None or row['state'] != 'accepted':
            raise ValueError('logical meeting evidence requires current accepted boundaries')
        mapping = json.loads(row['payload_json'])
        sources = {}
        segments = []
        recordings = {}
        for span in mapping['spans']:
            sid = span['session_id']
            if sid not in sources:
                sources[sid] = build_evidence(conn, sid)
            pack = sources[sid]
            if 'ev_' + _digest(pack) != span['source_revision_id']:
                raise ValueError('logical meeting source changed; review boundaries again')
            members = {s['segment_id']: s for s in pack['segments']}
            for segment_id in span['segment_ids']:
                segments.append({**members[segment_id], 'source_session_id': sid})
            recordings.update({r['audio_file_id']: r for r in pack['recordings']})
        return {
            'schema_version': 'logical_meeting_evidence.v1',
            'meeting_id': meeting_id, 'title': mapping['title'],
            'boundary_revision_id': row['current_revision_id'],
            'source_sessions': [pack['session'] for pack in sources.values()],
            'attendance_by_session': {sid: pack['participants'] for sid, pack in sources.items()},
            'segments': segments, 'recordings': list(recordings.values()),
            'publication_allowed': False,
        }
    finally:
        conn.close()
