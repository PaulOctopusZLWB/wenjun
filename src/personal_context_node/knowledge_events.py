# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Coalesced source-change events shared by UI, CLI and processing workers."""
from __future__ import annotations

import sqlite3


def install_source_triggers(conn: sqlite3.Connection) -> None:
    # Field sets mirror evidence_ledger inputs; timestamps alone do not dirty a
    # session. All identifiers below are constants, never caller-provided SQL.
    rules = {
        'transcript_segments': ('session_id,audio_file_id,evidence_id,text,speaker,speaker_cluster_id,start_ms,end_ms,absolute_start_at,absolute_end_at,language,confidence,asr_backend,model_name,model_version,asr_tags_json,is_active',
                               lambda ref: f'select {ref}.session_id as session_id'),
        'sessions': ('name,date_key,started_at,ended_at,exclude_from_memory',
                     lambda ref: f'select {ref}.session_id as session_id'),
        'segment_person_overrides': ('person_id,person_label,source,segment_id',
                     lambda ref: f'select session_id from transcript_segments where segment_id={ref}.segment_id'),
        'session_participants': ('session_id,person_id,status,source,note',
                     lambda ref: f'select {ref}.session_id as session_id'),
        'segment_identity_negative_feedback': ('segment_id,person_id',
                     lambda ref: f'select session_id from transcript_segments where segment_id={ref}.segment_id'),
        'segment_attribution_skips': ('segment_id,session_id,source_text,start_ms,end_ms,reason,policy_id',
                     lambda ref: f'select {ref}.session_id as session_id'),
        'transcript_segment_reviews': ('segment_id,status,reviewer,note',
                     lambda ref: f'select session_id from transcript_segments where segment_id={ref}.segment_id'),
        'persons': ('display_name,person_type,is_self',
                     lambda ref: f'select distinct t.session_id from transcript_segments t join v_segment_attribution a using(segment_id) where a.person_id={ref}.person_id union select session_id from session_participants where person_id={ref}.person_id'),
        'speaker_mappings': ('speaker_cluster_id,person_id,person_label',
                     lambda ref: f'select distinct session_id from transcript_segments where coalesce(speaker_cluster_id,speaker)={ref}.speaker_cluster_id'),
        'audio_files': ('sha256,local_raw_path,source_device,recorded_at,duration_ms,exclude_from_sessions,session_exclusion_reason',
                     lambda ref: f'select distinct session_id from transcript_segments where audio_file_id={ref}.audio_file_id'),
        'segment_identity_acceptances': ('segment_id,decision_id,input_fingerprint',
                     lambda ref: f'select session_id from transcript_segments where segment_id={ref}.segment_id'),
        'segment_embeddings': ('segment_id,model,dim,vector',
                     lambda ref: f'select session_id from transcript_segments where segment_id={ref}.segment_id'),
    }
    for table, (fields, select) in rules.items():
        for event, refs in [('insert', ['new']), ('delete', ['old']), ('update', ['old', 'new'])]:
            condition = ''
            if event == 'update':
                condition = 'when ' + ' or '.join(f'old.{field} is not new.{field}' for field in fields.split(','))
            affected = ' union '.join(select(ref) for ref in refs)
            conn.execute(f'''create trigger if not exists pcn_knowledge_{table}_{event}_v1
                after {event} on {table} {condition}
                begin
                  insert into knowledge_dirty_sessions(session_id,generation,reason,updated_at)
                  select session_id,1,'{table}:{event}',CURRENT_TIMESTAMP from ({affected})
                  where session_id is not null
                  on conflict(session_id) do update set
                    generation=knowledge_dirty_sessions.generation+1,
                    reason=excluded.reason,updated_at=excluded.updated_at;
                end''')
    # Revoke downstream use when a supporting human voice sample changes.
    dependency_tables = {
        'segment_embeddings': ('segment_id,model,dim,vector', lambda ref: f"r.segment_id={ref}.segment_id"),
        'segment_person_overrides': ('segment_id,person_id,source', lambda ref: f"r.segment_id={ref}.segment_id"),
        'transcript_segments': ('segment_id,session_id,audio_file_id,start_ms,end_ms,is_active', lambda ref: f"r.segment_id={ref}.segment_id"),
        'session_participants': ('session_id,person_id,status', lambda ref: f"r.segment_id in (select segment_id from transcript_segments where session_id={ref}.session_id)"),
        'segment_identity_negative_feedback': ('segment_id,person_id', lambda ref: f"r.segment_id={ref}.segment_id"),
        'audio_files': ('sha256', lambda ref: f"r.segment_id in (select segment_id from transcript_segments where audio_file_id={ref}.audio_file_id)"),
        'persons': ('person_type', lambda ref: f"d.person_id={ref}.person_id"),
    }
    for table, (fields, condition) in dependency_tables.items():
        for event, refs in [('insert', ['new']), ('delete', ['old']), ('update', ['old', 'new'])]:
            when = 'when ' + ' or '.join(f'old.{f} is not new.{f}' for f in fields.split(',')) if event == 'update' else ''
            predicate = ' or '.join(condition(ref) for ref in refs)
            conn.execute(f'''create trigger if not exists pcn_identity_dependency_{table}_{event}_v1
                after {event} on {table} {when}
                begin
                  insert into knowledge_dirty_sessions(session_id,generation,reason,updated_at)
                  select distinct d.session_id,1,'identity_reference_changed',CURRENT_TIMESTAMP
                  from speaker_identity_decisions d join speaker_identity_references r using(decision_id)
                  join segment_identity_acceptances a on a.decision_id=d.decision_id
                  where {predicate}
                  on conflict(session_id) do update set generation=knowledge_dirty_sessions.generation+1,
                    reason=excluded.reason,updated_at=excluded.updated_at;
                end''')
