# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

from collections.abc import Sequence
import json
import re
import hashlib
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import yaml

from personal_context_node.atomic_write import write_text_atomic
from personal_context_node.config import AppConfig
from personal_context_node.obsidian_publish_state import note_was_user_edited, record_note_digest
from personal_context_node.obsidian_safety import assert_personal_context_vault
from personal_context_node.obsidian_sync_log import record_sync_log
from personal_context_node.person_names import require_available_person_name
from personal_context_node.storage.sqlite import connect, fetch_all, initialize


@dataclass(frozen=True)
class SpeakerReviewSyncResult:
    mappings_upserted: int
    segment_overrides_upserted: int


@dataclass(frozen=True)
class SpeakerPerson:
    person_id: str
    display_name: str
    is_self: bool = False


@dataclass(frozen=True)
class ParsedSpeakerReview:
    mappings: dict[str, str]
    persons: dict[str, SpeakerPerson]
    segment_overrides: dict[str, str]


def publish_speaker_review(*, config: AppConfig, day: str, source_run_id: str | None = None) -> Path:
    assert_personal_context_vault(config)
    review_path = config.obsidian_vault / "90_System" / "Speaker_Review" / f"{day}.md"
    if note_was_user_edited(config=config, note_path=review_path, edit_grace_seconds=config.edit_grace_seconds):
        # Do not clobber the user's in-flight speaker-mapping edits on a re-publish (§29.6).
        return review_path
    conn = connect(config.database_path)
    try:
        initialize(conn)
        speakers = fetch_all(
            conn,
            """
            select distinct ts.speaker
            from transcript_segments ts
            join audio_files af on af.audio_file_id = ts.audio_file_id
            join sessions s on s.session_id = ts.session_id
            where s.date_key = ?
            order by ts.speaker
            """,
            (day,),
        )
        segments = fetch_all(
            conn,
            """
            select ts.segment_id, ts.speaker, ts.text
            from transcript_segments ts
            join audio_files af on af.audio_file_id = ts.audio_file_id
            join sessions s on s.session_id = ts.session_id
            where s.date_key = ?
            order by s.started_at, ts.start_ms, ts.segment_id
            """,
            (day,),
        )
        # Reflect the CURRENT confirmed mappings so a re-publish (which obsidian_publish
        # does every cycle) is idempotent and does NOT revert a user's mappings back to
        # defaults (§29.4.9 declarative idempotent sync).
        existing_mappings = {
            str(row["speaker"]): str(row["person_id"])
            for row in fetch_all(
                conn, "select speaker, person_id from speaker_mappings where person_id is not null"
            )
        }
        override_rows = fetch_all(
            conn,
            """
            select o.segment_id, o.person_id
            from segment_person_overrides o
            join transcript_segments ts on ts.segment_id = o.segment_id
            join sessions s on s.session_id = ts.session_id
            where s.date_key = ? and o.person_id is not null
            order by o.segment_id
            """,
            (day,),
        )
        resolved_mappings = {
            str(row["speaker"]): existing_mappings.get(str(row["speaker"]), _default_person_id(str(row["speaker"])))
            for row in speakers
        }
        referenced = set(resolved_mappings.values()) | {str(o["person_id"]) for o in override_rows}
        referenced |= {"per_self", "per_unknown"}
        person_by_id = {
            str(row["person_id"]): row
            for row in fetch_all(
                conn,
                f"select person_id, display_name, is_self from persons where person_id in "
                f"({','.join('?' for _ in referenced)})",
                tuple(sorted(referenced)),
            )
        }
    finally:
        conn.close()

    def _person_block(person_id: str) -> list[str]:
        row = person_by_id.get(person_id)
        if row is not None:
            display_name = str(row["display_name"])
            is_self = bool(int(row["is_self"]))
        else:
            display_name = "self" if person_id == "per_self" else ("unknown" if person_id == "per_unknown" else person_id)
            is_self = person_id == "per_self"
        return [
            f"  {person_id}:",
            f"    display_name: {_yaml_scalar(display_name)}",
            f"    is_self: {'true' if is_self else 'false'}",
        ]

    review_dir = config.obsidian_vault / "90_System" / "Speaker_Review"
    review_dir.mkdir(parents=True, exist_ok=True)
    review_path = review_dir / f"{day}.md"
    lines = [
        "---",
        "pcn_schema: markdown_note.v1",
        "note_type: speaker_review",
        f"date_key: {day}",
        "generated_by: personal-context-node",
        f"generated_at: {datetime.now(timezone.utc).isoformat()}",
        *([f"source_run_id: {source_run_id}"] if source_run_id else []),
        "pcn_managed: true",
        "---",
        "",
        f"# {day} Speaker Review",
        "",
        f'<!-- pcn:speaker_mapping start date_key="{day}" version="1" -->',
        "```yaml",
        "mappings:",
    ]
    for row in speakers:
        lines.append(f"  {row['speaker']}: {resolved_mappings[str(row['speaker'])]}")
    lines.append("persons:")
    ordered_persons = ["per_self", "per_unknown"] + sorted(referenced - {"per_self", "per_unknown"})
    for person_id in ordered_persons:
        lines.extend(_person_block(person_id))
    if override_rows:
        lines.append("segment_overrides:")
        for override in override_rows:
            lines.append(f"  {override['segment_id']}: {override['person_id']}")
    else:
        lines.append("segment_overrides: {}")
    lines.extend(
        [
            "```",
            f'<!-- pcn:speaker_mapping end date_key="{day}" -->',
            "",
            "## Segments",
            "",
        ]
    )
    for row in segments:
        lines.append(f"- {row['segment_id']} | {row['speaker']} | {row['text']}")
    review_content = "\n".join(lines) + "\n"
    write_text_atomic(review_path, review_content)
    record_note_digest(config=config, note_path=review_path, content=review_content)
    return review_path


def upsert_speaker_mapping(
    conn,
    *,
    speaker: str,
    person_id: str,
    person_label: str,
    now: str,
    source: str = "speaker_review",
) -> None:
    conn.execute(
        """
        insert into speaker_mappings (
          speaker, speaker_mapping_id, person_label, speaker_cluster_id, person_id,
          confidence, source, created_at, updated_at
        )
        values (?, ?, coalesce((select display_name from persons where person_id = ?), ?), ?, ?, ?, ?, ?, ?)
        on conflict(speaker) do update set
          speaker_mapping_id = excluded.speaker_mapping_id,
          person_label = excluded.person_label,
          speaker_cluster_id = excluded.speaker_cluster_id,
          person_id = excluded.person_id,
          confidence = excluded.confidence,
          source = excluded.source,
          updated_at = excluded.updated_at
        """,
        (speaker, f"spmap_{speaker}", person_id, person_label, speaker, person_id, 1.0, source, now, now),
    )


def upsert_segment_person_override(
    conn,
    *,
    segment_id: str,
    person_id: str,
    person_label: str,
    now: str,
    source: str = "manual",
) -> None:
    """Upsert a segment's person attribution.

    ``source`` distinguishes USER-LABELED ground truth (``'manual'``) from AUTO-INFERRED voiceprint
    guesses (``'voiceprint'``). Defaults to ``'manual'`` so existing callers keep writing ground
    truth; the global identify loop passes ``'voiceprint'`` for its nearest-centroid assignments.
    """
    # Reviewed cluster membership is protected like a manual identity, but is not
    # an enrollment exemplar. Machine retries must not undo either human verdict, and
    # automatic voiceprint passes must not overwrite pre-marked <500ms short noise.
    if source not in {"manual", "reviewed"}:
        existing = conn.execute(
            "select source from segment_person_overrides where segment_id = ?", (segment_id,)
        ).fetchone()
        if existing is not None and (
            existing["source"] in {"manual", "reviewed"}
            or (source == "voiceprint" and existing["source"] == "auto_short")
        ):
            return
    if source in {"manual", "reviewed"}:
        conn.execute("delete from segment_attribution_skips where segment_id = ?", (segment_id,))
    conn.execute(
        """
        insert into segment_person_overrides (segment_id, person_label, updated_at, person_id, source)
        values (?, coalesce((select display_name from persons where person_id = ?), ?), ?, ?, ?)
        on conflict(segment_id) do update set
          person_label = excluded.person_label,
          updated_at = excluded.updated_at,
          person_id = excluded.person_id,
          source = excluded.source
        """,
        (segment_id, person_id, person_label, now, person_id, source),
    )


def premark_short_noise_segments_in_conn(
    conn,
    *,
    segment_ids: Sequence[str],
    max_duration_ms: int,
    now: str,
) -> int:
    """Pre-mark newly initialized active segments strictly shorter than ``max_duration_ms`` into
    the canonical ``non_speaker`` ("噪音/多人") bucket using ``source='auto_short'``.

    Runs inside the caller's transaction so transcription initialization is atomic:
      - Never overwrites an existing override (manual, reviewed, or otherwise).
      - Lazily reuses the earliest existing ``person_type='non_speaker'`` record, creating
        ``噪音/多人`` only when at least one qualifying short segment actually exists.
      - Reversible: manual user relabeling (``source='manual'``) or clearing overrides cleanly
        replaces/removes the auto-short mark, while automatic voiceprint/clustering passes keep it.
    """
    if max_duration_ms <= 0 or not segment_ids:
        return 0
    unique_ids = list(dict.fromkeys(str(sid) for sid in segment_ids if sid))
    if not unique_ids:
        return 0

    targets: list[str] = []
    for start in range(0, len(unique_ids), 500):
        chunk = unique_ids[start : start + 500]
        placeholders = ", ".join("?" for _ in chunk)
        rows = fetch_all(
            conn,
            f"""
            select ts.segment_id
            from transcript_segments ts
            where ts.is_active = 1
              and ts.segment_id in ({placeholders})
              and (ts.end_ms - ts.start_ms) < ?
              and not exists (
                select 1 from segment_person_overrides o where o.segment_id = ts.segment_id
              )
            """,
            (*chunk, int(max_duration_ms)),
        )
        targets.extend(str(row["segment_id"]) for row in rows)

    if not targets:
        return 0

    noise_row = conn.execute(
        "select person_id, display_name from persons where person_type = 'non_speaker' order by created_at limit 1"
    ).fetchone()
    if noise_row is not None:
        noise_person_id = str(noise_row["person_id"])
        noise_label = str(noise_row["display_name"])
    else:
        noise_person_id = f"per_{uuid4().hex}"
        noise_label = "噪音/多人"
        conn.execute(
            """
            insert into persons (person_id, display_name, person_type, is_self, created_at, updated_at)
            values (?, ?, 'non_speaker', 0, ?, ?)
            """,
            (noise_person_id, noise_label, now, now),
        )

    conn.executemany(
        """
        insert into segment_person_overrides (segment_id, person_label, updated_at, person_id, source)
        values (?, ?, ?, ?, 'auto_short')
        on conflict(segment_id) do nothing
        """,
        [(sid, noise_label, now, noise_person_id) for sid in targets],
    )
    return len(targets)


def sync_speaker_review(*, config: AppConfig, day: str) -> SpeakerReviewSyncResult:
    assert_personal_context_vault(config)
    review_path = config.obsidian_vault / "90_System" / "Speaker_Review" / f"{day}.md"
    if not review_path.exists():
        return SpeakerReviewSyncResult(mappings_upserted=0, segment_overrides_upserted=0)
    if _within_edit_grace(review_path, edit_grace_seconds=config.edit_grace_seconds):
        conn = connect(config.database_path)
        try:
            initialize(conn)
            record_sync_log(
                config=config,
                conn=conn,
                day=day,
                source="speaker_mapping_review",
                target_id=day,
                status="skipped",
                message=f"review file modified within edit grace: {day}",
            )
            conn.commit()
        finally:
            conn.close()
        return SpeakerReviewSyncResult(mappings_upserted=0, segment_overrides_upserted=0)

    text = review_path.read_text(encoding="utf-8")
    mapping_block = _speaker_mapping_block(text)
    if mapping_block is None:
        return SpeakerReviewSyncResult(mappings_upserted=0, segment_overrides_upserted=0)
    try:
        parsed = _parse_speaker_review(mapping_block)
    except yaml.YAMLError:
        conn = connect(config.database_path)
        try:
            initialize(conn)
            record_sync_log(
                config=config,
                conn=conn,
                day=day,
                source="speaker_mapping_review",
                target_id=day,
                status="failed",
                message=f"yaml parse failed: {day}",
            )
            conn.commit()
        finally:
            conn.close()
        return SpeakerReviewSyncResult(mappings_upserted=0, segment_overrides_upserted=0)
    unknown_person_ids = _unknown_person_references(parsed)
    if unknown_person_ids:
        conn = connect(config.database_path)
        try:
            initialize(conn)
            record_sync_log(
                config=config,
                conn=conn,
                day=day,
                source="speaker_mapping_review",
                target_id=day,
                status="failed",
                message=f"unknown person reference: {', '.join(unknown_person_ids)}",
            )
            conn.commit()
        finally:
            conn.close()
        return SpeakerReviewSyncResult(mappings_upserted=0, segment_overrides_upserted=0)
    self_person_ids = sorted(person_id for person_id, person in parsed.persons.items() if person.is_self)
    if len(self_person_ids) > 1:
        # At most one self person is allowed (idx_persons_self). Report the validation
        # failure to the sync log instead of crashing the daily_generate task (§29.6).
        conn = connect(config.database_path)
        try:
            initialize(conn)
            record_sync_log(
                config=config,
                conn=conn,
                day=day,
                source="speaker_mapping_review",
                target_id=day,
                status="failed",
                message=f"multiple persons marked is_self: {', '.join(self_person_ids)}",
            )
            conn.commit()
        finally:
            conn.close()
        return SpeakerReviewSyncResult(mappings_upserted=0, segment_overrides_upserted=0)
    mappings = {speaker: person_id for speaker, person_id in parsed.mappings.items() if person_id in parsed.persons}
    overrides = {segment_id: person_id for segment_id, person_id in parsed.segment_overrides.items() if person_id in parsed.persons}
    now = datetime.now(timezone.utc).isoformat()

    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        _delete_stale_attribution_for_day(conn, day=day, parsed=parsed)
        for speaker, person_id in mappings.items():
            person = parsed.persons[person_id]
            display_name = _upsert_person(conn, person=person, now=now)
            _upsert_speaker_cluster(conn, speaker=speaker, now=now)
            upsert_speaker_mapping(
                conn,
                speaker=speaker,
                person_id=person.person_id,
                person_label=display_name,
                now=now,
                source="speaker_review",
            )
        for segment_id, person_id in overrides.items():
            person = parsed.persons[person_id]
            display_name = _upsert_person(conn, person=person, now=now)
            upsert_segment_person_override(
                conn,
                segment_id=segment_id,
                person_id=person.person_id,
                person_label=display_name,
                now=now,
            )
        conn.commit()
    except ValueError as exc:
        conn.rollback()
        record_sync_log(config=config, conn=conn, day=day, source="speaker_mapping_review",
                        target_id=day, status="failed", message=str(exc))
        conn.commit()
        return SpeakerReviewSyncResult(mappings_upserted=0, segment_overrides_upserted=0)
    finally:
        conn.close()
    return SpeakerReviewSyncResult(
        mappings_upserted=len(mappings),
        segment_overrides_upserted=len(overrides),
    )


def _delete_stale_attribution_for_day(conn, *, day: str, parsed: ParsedSpeakerReview) -> None:
    speakers = [
        str(row["speaker"])
        for row in fetch_all(
            conn,
            """
            select distinct ts.speaker
            from transcript_segments ts
            join sessions s on s.session_id = ts.session_id
            where s.date_key = ?
            """,
            (day,),
        )
    ]
    stale_speakers = sorted(set(speakers) - set(parsed.mappings))
    if stale_speakers:
        placeholders = ",".join("?" for _ in stale_speakers)
        conn.execute(f"delete from speaker_mappings where speaker in ({placeholders})", tuple(stale_speakers))

    segment_ids = [
        str(row["segment_id"])
        for row in fetch_all(
            conn,
            """
            select ts.segment_id
            from transcript_segments ts
            join sessions s on s.session_id = ts.session_id
            where s.date_key = ?
            """,
            (day,),
        )
    ]
    stale_segments = sorted(set(segment_ids) - set(parsed.segment_overrides))
    if stale_segments:
        placeholders = ",".join("?" for _ in stale_segments)
        conn.execute(f"delete from segment_person_overrides where segment_id in ({placeholders})", tuple(stale_segments))


def materialized_transcript_segments(*, config: AppConfig, day: str) -> list[dict[str, object]]:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        return fetch_all(
            conn,
            """
            select
              ts.segment_id,
              ts.speaker,
              coalesce(override.person_label, mapping.person_label, ts.speaker) as effective_person,
              coalesce(override.person_id, mapping.person_id) as person_id,
              ts.text,
              ts.start_ms,
              ts.end_ms
            from transcript_segments ts
            join audio_files af on af.audio_file_id = ts.audio_file_id
            join sessions s on s.session_id = ts.session_id
            left join speaker_mappings mapping on mapping.speaker = ts.speaker
            left join segment_person_overrides override on override.segment_id = ts.segment_id
            where s.date_key = ?
            order by s.started_at, ts.start_ms, ts.segment_id
            """,
            (day,),
        )
    finally:
        conn.close()


def _parse_mappings(text: str) -> dict[str, str]:
    mappings: dict[str, str] = {}
    for line in text.splitlines():
        match = re.match(r"-\s+([^:]+):\s*(.+)\s*$", line)
        if match:
            mappings[match.group(1).strip()] = match.group(2).strip()
    return mappings


def _unknown_person_references(parsed: ParsedSpeakerReview) -> list[str]:
    referenced = set(parsed.mappings.values()) | set(parsed.segment_overrides.values())
    return sorted(person_id for person_id in referenced if person_id not in parsed.persons)


def _within_edit_grace(path: Path, *, edit_grace_seconds: int) -> bool:
    if edit_grace_seconds <= 0:
        return False
    return time.time() - path.stat().st_mtime < edit_grace_seconds


def _parse_speaker_review(text: str) -> ParsedSpeakerReview:
    yaml_data = _speaker_mapping_yaml(text)
    if yaml_data is not None:
        return _parse_yaml_speaker_review(yaml_data)
    mappings_by_label = _parse_mappings(text)
    raw_overrides = _parse_overrides(text)
    persons: dict[str, SpeakerPerson] = {}
    mappings: dict[str, str] = {}
    for speaker, label in mappings_by_label.items():
        person_id = _person_id_for_label(label)
        persons[person_id] = SpeakerPerson(person_id=person_id, display_name=label, is_self=person_id == "per_self")
        mappings[speaker] = person_id
    segment_overrides: dict[str, str] = {}
    for segment_id, (speaker, label) in raw_overrides.items():
        if label in {"self", "unknown"} or mappings_by_label.get(speaker, speaker) == label:
            continue
        person_id = _person_id_for_label(label)
        persons[person_id] = SpeakerPerson(person_id=person_id, display_name=label, is_self=person_id == "per_self")
        segment_overrides[segment_id] = person_id
    return ParsedSpeakerReview(mappings=mappings, persons=persons, segment_overrides=segment_overrides)


def _speaker_mapping_yaml(text: str) -> dict[str, object] | None:
    match = re.search(r"```yaml\n(?P<body>.*?)\n```", text, flags=re.DOTALL)
    if not match:
        return None
    loaded = yaml.safe_load(match.group("body"))
    return loaded if isinstance(loaded, dict) else None


def _parse_yaml_speaker_review(data: dict[str, object]) -> ParsedSpeakerReview:
    persons: dict[str, SpeakerPerson] = {}
    raw_persons = data.get("persons")
    if isinstance(raw_persons, dict):
        for person_id, raw_person in raw_persons.items():
            if not isinstance(person_id, str) or not isinstance(raw_person, dict):
                continue
            display_name = raw_person.get("display_name")
            if not isinstance(display_name, str) or not display_name:
                continue
            persons[person_id] = SpeakerPerson(
                person_id=person_id,
                display_name=display_name,
                is_self=bool(raw_person.get("is_self", False)),
            )
    mappings = _string_map(data.get("mappings"))
    segment_overrides = _string_map(data.get("segment_overrides"))
    return ParsedSpeakerReview(mappings=mappings, persons=persons, segment_overrides=segment_overrides)


def _string_map(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {key: item for key, item in value.items() if isinstance(key, str) and isinstance(item, str)}


def _speaker_mapping_block(text: str) -> str | None:
    match = re.search(
        r'<!--\s*pcn:speaker_mapping start\b[^>]*-->(?P<body>.*?)<!--\s*pcn:speaker_mapping end\b[^>]*-->',
        text,
        flags=re.DOTALL,
    )
    if not match:
        return None
    return match.group("body")


def _person_id_for_label(label: str) -> str:
    if label == "self":
        return "per_self"
    digest = hashlib.sha256(label.encode("utf-8")).hexdigest()[:16]
    return f"per_{digest}"


def _default_person_id(speaker: str) -> str:
    return "per_self" if speaker in {"self", "spk_self"} else "per_unknown"


_SAFE_YAML_SCALAR = re.compile(r"^[\w 一-鿿]+$")


def _yaml_scalar(value: str) -> str:
    # Emit a plain YAML scalar for simple names (letters/digits/spaces/CJK), else a
    # double-quoted scalar (valid YAML) for anything that could need escaping.
    if value and value == value.strip() and _SAFE_YAML_SCALAR.match(value):
        return value
    return json.dumps(value, ensure_ascii=False)


def _upsert_person(conn, *, person: SpeakerPerson, now: str) -> str:
    current = conn.execute(
        "select p.display_name, exists(select 1 from person_name_overrides n where n.person_id=p.person_id) as renamed "
        "from persons p where p.person_id = ?", (person.person_id,)
    ).fetchone()
    display_name = str(current["display_name"]) if current and current["renamed"] else person.display_name
    display_name = require_available_person_name(conn, display_name, exclude_person_id=person.person_id)
    if person.is_self:
        # At most one person may be self (idx_persons_self). Reassigning/renaming self to a new
        # person_id must MOVE the designation, not crash the partial unique index — clear is_self
        # on every other person first, in this same transaction (clear-then-set never leaves two
        # self rows). Otherwise a routine correction (mapping the self cluster to a real name)
        # would raise IntegrityError and wedge the daily_generate task on every retry.
        conn.execute(
            "update persons set is_self = 0, person_type = 'local', updated_at = ? "
            "where is_self = 1 and person_id != ?",
            (now, person.person_id),
        )
    conn.execute(
        """
        insert into persons (person_id, display_name, person_type, is_self, public_identity_id, created_at, updated_at)
        values (?, ?, ?, ?, ?, ?, ?)
        on conflict(person_id) do update set
          display_name = excluded.display_name,
          person_type = excluded.person_type,
          is_self = excluded.is_self,
          updated_at = excluded.updated_at
        """,
        (
            person.person_id,
            display_name,
            "self" if person.is_self else "local",
            1 if person.is_self else 0,
            None,
            now,
            now,
        ),
    )
    if current is not None and current["display_name"] != display_name:
        conn.execute("update segment_person_overrides set person_label=? where person_id=?", (display_name, person.person_id))
        conn.execute("update speaker_mappings set person_label=? where person_id=?", (display_name, person.person_id))
    return display_name


def _upsert_speaker_cluster(conn, *, speaker: str, now: str) -> None:
    conn.execute(
        """
        insert into speaker_clusters (speaker_cluster_id, label, source_type, source_ref, created_at)
        values (?, ?, ?, ?, ?)
        on conflict(speaker_cluster_id) do nothing
        """,
        (speaker, speaker, "transcript_speaker", speaker, now),
    )


def _parse_overrides(text: str) -> dict[str, tuple[str, str]]:
    overrides: dict[str, tuple[str, str]] = {}
    current_segment_id: str | None = None
    for line in text.splitlines():
        marker = re.match(r"<!--\s*segment_id:\s*([^ ]+)\s*-->", line)
        if marker:
            current_segment_id = marker.group(1)
            continue
        override = re.match(r"([^ ]+)\s*->\s*([^:]+):", line)
        if current_segment_id and override:
            overrides[current_segment_id] = (override.group(1).strip(), override.group(2).strip())
            current_segment_id = None
    return overrides
