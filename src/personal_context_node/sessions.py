# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from personal_context_node.config import AppConfig
from personal_context_node.storage.sqlite import connect, fetch_all, initialize


_TRACK_JOIN_TOLERANCE_MS = 2_000


@dataclass(frozen=True)
class DeriveSessionsResult:
    sessions_derived: int
    segments_assigned: int


def derive_sessions_for_day(
    *,
    config: AppConfig,
    day: str,
    session_gap_minutes: int = 20,
    preserve_existing: bool = False,
) -> DeriveSessionsResult:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        _ensure_session_columns(conn)
        conn.execute("begin immediate")
        segments = fetch_all(
            conn,
            """
            select
              ts.segment_id,
              ts.audio_file_id,
              ts.chunk_id,
              ts.start_ms,
              ts.end_ms,
              af.recorded_at,
              af.source_device,
              af.duration_ms,
              ts.session_id,
              attr.person_id,
              p.person_type
            from transcript_segments ts
            join audio_files af on af.audio_file_id = ts.audio_file_id
            left join v_segment_attribution attr on attr.segment_id = ts.segment_id
            left join persons p on p.person_id = attr.person_id
            where substr(af.recorded_at, 1, 10) = ?
              and ts.is_active = 1
              and af.exclude_from_sessions = 0
            order by af.recorded_at, ts.start_ms, ts.segment_id
            """,
            (day,),
        )
        now = datetime.now(timezone.utc).isoformat()
        # Key the existing-session lookup and delete by the FILE recorded-day (the unit
        # being re-derived), not by date_key — a cross-midnight session is attributed to
        # its started_at date (§25.3 rule 2), so its date_key may differ from `day`.
        existing_rows = fetch_all(
            conn,
            """
            select
              s.first_segment_id, s.session_id, s.exclude_from_memory,
              ts.chunk_id as first_chunk_id,
              (
                s.name is not null
                or exists (select 1 from session_finalizations f where f.session_id = s.session_id)
                or exists (select 1 from session_participants p where p.session_id = s.session_id)
                or exists (select 1 from session_viewpoint_state v where v.session_id = s.session_id)
                or exists (
                  select 1 from summaries sm
                  where sm.target_type = 'session' and sm.target_id = s.session_id
                )
              ) as is_pinned
            from sessions s
            join transcript_segments ts on ts.segment_id = s.first_segment_id
            join audio_files af on af.audio_file_id = ts.audio_file_id
            where substr(af.recorded_at, 1, 10) = ?
            """,
            (day,),
        )
        referenced_session_ids = _referenced_session_ids(conn)
        pinned_session_ids = {
            str(row["session_id"]) for row in existing_rows
            if int(row["is_pinned"]) or str(row["session_id"]) in referenced_session_ids
        }
        # A backfill may create bridge segments in historical recordings. Keep every
        # existing session intact while deriving only the newly imported material.
        if preserve_existing:
            pinned_session_ids.update(str(row["session_id"]) for row in existing_rows)
        mutable_rows = [
            row for row in existing_rows if str(row["session_id"]) not in pinned_session_ids
        ]
        groups = _group_segments(
            [row for row in segments if str(row.get("session_id") or "") not in pinned_session_ids],
            gap_ms=session_gap_minutes * 60 * 1000,
        )
        existing_by_first_segment = {str(row["first_segment_id"]): row for row in mutable_rows}
        # Anchor reuse on the first segment's CHUNK too: an ASR re-run replaces every
        # segment id (old ones go is_active=0), so first-segment containment can't match;
        # but chunks are stable, so the regrouped session's first chunk identifies the
        # same session and its id stays stable (§26.2.7, §36.2.6).
        existing_by_first_chunk = {
            str(row["first_chunk_id"]): row for row in mutable_rows if row["first_chunk_id"] is not None
        }
        # Rebuild only machine-owned sessions. A named/reviewed/summarized/finalized session is a
        # user artifact and therefore an immutable anchor; clearing or deleting it caused the live
        # FOREIGN KEY failure and could invalidate exported evidence.
        mutable_session_ids = [str(row["session_id"]) for row in mutable_rows]
        if mutable_session_ids:
            placeholders = ",".join("?" for _ in mutable_session_ids)
            conn.execute(
                f"update transcript_segments set session_id = null where session_id in ({placeholders})",
                mutable_session_ids,
            )
            conn.execute(
                f"delete from sessions where session_id in ({placeholders})",
                mutable_session_ids,
            )
        # Explicitly excluded duplicate sources must also lose any stale machine assignment.
        conn.execute(
            """
            update transcript_segments
            set session_id = null
            where audio_file_id in (
              select audio_file_id from audio_files
              where substr(recorded_at, 1, 10) = ? and exclude_from_sessions = 1
            )
              and (session_id is null or session_id not in (
                select session_id from session_finalizations
              ))
            """,
            (day,),
        )
        assigned = 0
        used_session_ids: set[str] = set()
        for group in groups:
            first_segment_id = str(group[0]["segment_id"])
            group_segment_ids = [str(row["segment_id"]) for row in group]
            # Reuse an existing session_id when this group CONTAINS that session's
            # first segment (rule 26.2.7) — not only when it starts with it — so note
            # filenames and [[ses_*]] references do not drift when a rerun extends a
            # session with earlier audio.
            reused = None
            for segment_id in group_segment_ids:
                candidate = existing_by_first_segment.get(segment_id)
                if candidate is not None and str(candidate["session_id"]) not in used_session_ids:
                    reused = candidate
                    break
            if reused is None:
                # Fallback: match by the group's first chunk (survives an ASR re-run that
                # replaced all segment ids).
                chunk_candidate = existing_by_first_chunk.get(str(group[0]["chunk_id"]))
                if chunk_candidate is not None and str(chunk_candidate["session_id"]) not in used_session_ids:
                    reused = chunk_candidate
            session_id = str(reused["session_id"]) if reused is not None else f"ses_{uuid4().hex}"
            used_session_ids.add(session_id)
            # Preserve any prior exclude_from_memory flag across reruns (§38.5): if any
            # existing session folded into this group (by first-segment or first-chunk)
            # was excluded, keep it excluded.
            group_chunk_ids = {str(row["chunk_id"]) for row in group}
            exclude_from_memory = 1 if any(
                int(row["exclude_from_memory"])
                for row in mutable_rows
                if str(row["first_segment_id"]) in group_segment_ids
                or str(row["first_chunk_id"]) in group_chunk_ids
            ) else 0
            started_at = _absolute_time(group[0])
            ended_at = _absolute_time({**group[-1], "start_ms": group[-1]["end_ms"]})
            # Attribute the session to the date of its started_at (§25.3 rule 2,
            # cross_midnight_policy = start_date), which may differ from the file's day.
            date_key = started_at[:10]
            active_speech_ms = sum(int(row["end_ms"]) - int(row["start_ms"]) for row in group)
            primary_person_id = _primary_person_id(group)
            conn.execute(
                """
                insert into sessions (
                  session_id, date_key, started_at, ended_at, source,
                  segment_count, active_speech_ms, primary_person_id, first_segment_id,
                  exclude_from_memory, created_at, updated_at
                ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    date_key,
                    started_at,
                    ended_at,
                    "derived_from_segments",
                    len(group),
                    active_speech_ms,
                    primary_person_id,
                    first_segment_id,
                    exclude_from_memory,
                    now,
                    now,
                ),
            )
            for row in group:
                conn.execute(
                    "update transcript_segments set session_id = ? where segment_id = ?",
                    (session_id, row["segment_id"]),
                )
                assigned += 1
        conn.commit()
        return DeriveSessionsResult(sessions_derived=len(groups), segments_assigned=assigned)
    finally:
        conn.close()


def _referenced_session_ids(conn) -> set[str]:
    """Preserve sessions owned by any installed artifact table, including newer modules.

    Optional modules can add foreign keys without changing the core schema. A
    re-derive must not delete those anchors or cascade away their reviewed work.
    """
    referenced: set[str] = set()
    def quote(value: str) -> str:
        return '"' + value.replace('"', '""') + '"'
    tables = [row[0] for row in conn.execute("select name from sqlite_master where type='table'")]
    for table in tables:
        for fk in conn.execute(f"pragma foreign_key_list({quote(table)})"):
            if fk["table"] != "sessions" or fk["to"] not in ("session_id", None):
                continue
            column = quote(fk["from"])
            referenced.update(str(row[0]) for row in conn.execute(
                f"select distinct {column} from {quote(table)} where {column} is not null"
            ))
    # Logical meeting spans are stored in versioned JSON, not as foreign keys.
    # An accepted boundary is a user artifact just like a finalized session:
    # filling a transcription gap must not merge or delete its source sessions.
    if {'logical_meetings', 'logical_meeting_revisions'}.issubset(tables):
        for row in conn.execute('''select m.meeting_id,m.state,r.payload_json from logical_meetings m
            left join logical_meeting_revisions r on r.revision_id=m.current_revision_id
            where m.state in ('accepted','proposed') '''):
            if row['payload_json'] is None:
                raise ValueError(f"accepted logical meeting has no current revision: {row['meeting_id']}")
            payload = json.loads(row['payload_json'])
            spans = payload.get('spans')
            if not isinstance(spans, list) or (row['state'] == 'accepted' and not spans) or any(
                not isinstance(span, dict) or not isinstance(span.get('session_id'), str) for span in spans
            ):
                raise ValueError(f"invalid accepted logical meeting spans: {row['meeting_id']}")
            referenced.update(span['session_id'] for span in spans)
    return referenced


def _group_segments(rows: list[dict[str, object]], *, gap_ms: int) -> list[list[dict[str, object]]]:
    tracked_rows = _with_recording_tracks(rows)
    groups: list[list[dict[str, object]]] = []
    current: list[dict[str, object]] = []
    previous_end: int | None = None
    previous_track: object = None
    for row in tracked_rows:
        start_ms = _absolute_epoch_ms(row, offset_field="start_ms")
        track = row.get("recording_track")
        # A gap splits a single recorder timeline. A track change always splits, including
        # overlapping recordings that happen to share the same configured source_device.
        gap_break = current and previous_end is not None and start_ms - previous_end > gap_ms
        track_break = current and track != previous_track
        if gap_break or track_break:
            groups.append(current)
            current = []
        current.append(row)
        previous_end = _absolute_epoch_ms(row, offset_field="end_ms")
        previous_track = track
    if current:
        groups.append(current)
    return groups


def _with_recording_tracks(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """Assign overlapping files from one configured device to separate physical timelines.

    DJI's 30-minute split files join the closest track whose previous file has ended. A phone
    recording that starts while that track is still active opens another track instead of being
    interleaved into one giant session.
    """
    files: dict[str, dict[str, object]] = {}
    for row in rows:
        files.setdefault(str(row["audio_file_id"]), row)

    track_by_audio: dict[str, tuple[str, int]] = {}
    by_device: dict[str, list[dict[str, object]]] = {}
    for row in files.values():
        by_device.setdefault(str(row.get("source_device") or ""), []).append(row)

    for device, device_files in by_device.items():
        track_ends: list[int] = []
        ordered = sorted(
            device_files,
            key=lambda row: (
                _absolute_epoch_ms(row, offset_field="start_ms") - int(row["start_ms"]),
                str(row["audio_file_id"]),
            ),
        )
        for row in ordered:
            recorded_at_ms = _absolute_epoch_ms(row, offset_field="start_ms") - int(row["start_ms"])
            eligible = [
                index
                for index, end_ms in enumerate(track_ends)
                if end_ms <= recorded_at_ms + _TRACK_JOIN_TOLERANCE_MS
            ]
            if eligible:
                track_index = max(eligible, key=lambda index: track_ends[index])
            else:
                track_index = len(track_ends)
                track_ends.append(recorded_at_ms)
            track_ends[track_index] = max(
                track_ends[track_index], recorded_at_ms + int(row.get("duration_ms") or 0)
            )
            track_by_audio[str(row["audio_file_id"])] = (device, track_index)

    annotated = [
        {**row, "recording_track": track_by_audio[str(row["audio_file_id"])]}
        for row in rows
    ]
    return sorted(
        annotated,
        key=lambda row: (
            row["recording_track"],
            _absolute_epoch_ms(row, offset_field="start_ms"),
            str(row["segment_id"]),
        ),
    )


def _absolute_epoch_ms(row: dict[str, object], *, offset_field: str) -> int:
    recorded_at = datetime.fromisoformat(str(row["recorded_at"]))
    return int(recorded_at.timestamp() * 1000) + int(row[offset_field])


def _absolute_time(row: dict[str, object]) -> str:
    recorded_at = datetime.fromisoformat(str(row["recorded_at"]))
    return (recorded_at + timedelta(milliseconds=int(row["start_ms"]))).isoformat()


def _primary_person_id(group: list[dict[str, object]]) -> str | None:
    counts: dict[str, int] = {}
    for row in group:
        person_id = row.get("person_id")
        if person_id and row.get("person_type") not in ("non_speaker", "unknown_voice"):
            counts[str(person_id)] = counts.get(str(person_id), 0) + 1
    if not counts:
        return None
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[0][0]


def _ensure_session_columns(conn) -> None:
    existing = {row["name"] for row in conn.execute("pragma table_info(transcript_segments)").fetchall()}
    if "session_id" not in existing:
        conn.execute("alter table transcript_segments add column session_id text")
        conn.commit()
