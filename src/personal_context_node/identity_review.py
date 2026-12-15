# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable

from personal_context_node.config import AppConfig
from personal_context_node.storage.sqlite import connect, fetch_all, initialize


PARTICIPANT_STATUSES = {"present", "absent", "uncertain"}
# Conservative candidate gate: a few diarization fragments remain in the transcript/audio
# evidence, but do not become a person-review task or block finalization.
MIN_CANDIDATE_SEGMENTS = 8
MIN_CANDIDATE_SPEECH_MS = 15_000
MIN_CANDIDATE_TEXT_CHARS = 80


def confirm_labeled_segment_presence(
    conn, *, person_id: str, segment_ids: list[str], now: str,
) -> None:
    """Reconcile an explicit human label with attendance in the same transaction.

    Called by label actions, never by automatic voiceprint matching. Only active
    selected evidence establishes attendance; unknown/noise labels are not people.
    """
    person = conn.execute("select person_type from persons where person_id=?", (person_id,)).fetchone()
    if person is None or person["person_type"] not in {"contact", "self"}:
        return
    unique_ids = list(dict.fromkeys(segment_ids))
    sessions = set()
    for start in range(0, len(unique_ids), 500):
        chunk = unique_ids[start:start + 500]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"select segment_id,session_id from transcript_segments where is_active=1 and segment_id in ({placeholders})",
            chunk,
        ).fetchall()
        for row in rows:
            if row["session_id"] is not None:
                sessions.add(row["session_id"])
            # A later explicit positive verdict replaces only this exact negative pair.
            conn.execute("delete from segment_identity_negative_feedback where segment_id=? and person_id=?", (row["segment_id"], person_id))
    for session_id in sessions:
        conn.execute(
            """insert into session_participants(session_id,person_id,status,source,note,updated_at)
               values(?,?,'present','manual','根据人工说话人标注同步出席',?)
               on conflict(session_id,person_id) do update set status='present',source='manual',
                 note=excluded.note,updated_at=excluded.updated_at
               where session_participants.status!='present'""",
            (session_id, person_id, now),
        )


def set_session_participant(
    *,
    config: AppConfig,
    session_id: str,
    person_id: str,
    status: str,
    note: str | None = None,
    source: str = "manual",
) -> dict[str, object]:
    if status not in PARTICIPANT_STATUSES:
        raise ValueError(f"invalid participant status: {status}")
    now = _now()
    conn = connect(config.database_path)
    try:
        initialize(conn)
        person = conn.execute("select display_name from persons where person_id = ?", (person_id,)).fetchone()
        if person is None:
            raise ValueError(f"unknown person_id: {person_id}")
        conn.execute(
            """
            insert into session_participants (session_id, person_id, status, source, note, updated_at)
            values (?, ?, ?, ?, ?, ?)
            on conflict(session_id, person_id) do update set
              status = excluded.status,
              source = excluded.source,
              note = excluded.note,
              updated_at = excluded.updated_at
            """,
            (session_id, person_id, status, source, note, now),
        )
        conn.commit()
        return {"person_id": person_id, "display_name": str(person["display_name"]), "status": status}
    finally:
        conn.close()


def record_not_person(
    *,
    config: AppConfig,
    session_id: str,
    segment_ids: list[str],
    person_id: str,
    note: str | None = None,
    source: str = "manual",
) -> int:
    if not segment_ids:
        return 0
    now = _now()
    unique_segment_ids = list(dict.fromkeys(segment_ids))
    conn = connect(config.database_path)
    try:
        initialize(conn)
        if conn.execute("select 1 from persons where person_id = ?", (person_id,)).fetchone() is None:
            raise ValueError(f"unknown person_id: {person_id}")
        cleared = 0
        for segment_id in unique_segment_ids:
            conn.execute(
                """
                insert into segment_identity_negative_feedback
                  (segment_id, person_id, session_id, source, note, updated_at)
                values (?, ?, ?, ?, ?, ?)
                on conflict(segment_id, person_id) do update set
                  session_id = excluded.session_id,
                  source = excluded.source,
                  note = excluded.note,
                  updated_at = excluded.updated_at
                """,
                (segment_id, person_id, session_id, source, note, now),
            )
            # "不是 X" is the most recent human verdict on this exact (segment, person) pair:
            # the contradicted attribution goes too — manual included, the user just overrode
            # their earlier label. auto_attribute consults the feedback, so it can't come back.
            cur = conn.execute(
                "delete from segment_person_overrides where segment_id = ? and person_id = ?",
                (segment_id, person_id),
            )
            cleared += int(cur.rowcount)
        conn.commit()
    finally:
        conn.close()
    if cleared:
        from personal_context_node.speaker_embeddings import clear_projection_results_cache

        clear_projection_results_cache()  # attributions recolor points; fitted coords stay valid
    return len(unique_segment_ids)


def identity_review_for_session(*, config: AppConfig, session_id: str) -> dict[str, object]:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        participants = _participants(conn, session_id=session_id)
        participant_status = {str(row["person_id"]): str(row["status"]) for row in participants}
        negative = _negative_by_segment(conn, session_id=session_id)
        rows = _attribution_rows(conn, session_id=session_id)
        from personal_context_node.attribution_skips import valid_skips
        skipped = valid_skips(conn, session_id)
        negative_count = int(
            conn.execute(
                "select count(*) c from segment_identity_negative_feedback where session_id = ?",
                (session_id,),
            ).fetchone()["c"]
        )
    finally:
        conn.close()

    unknown_labels = _unknown_labeler()
    grouped: dict[str, dict[str, object]] = {}
    new_person_candidates: dict[str, dict[str, object]] = {}
    for row in rows:
        segment_id = str(row["segment_id"])
        if segment_id in skipped:
            continue
        person_id = row.get("person_id")
        display_name = row.get("person_label") or row.get("display_name")
        raw_label = str(row.get("speaker_cluster_id") or row.get("speaker") or segment_id)
        text = str(row.get("text") or "")
        duration_ms = max(0, int(row.get("end_ms") or 0) - int(row.get("start_ms") or 0))
        if person_id is None:
            if str(row.get("speaker") or "") == "self":
                continue
            candidate = new_person_candidates.setdefault(
                raw_label,
                {
                    "speaker": raw_label,
                    "status": "unknown",
                    "safe_label": unknown_labels(raw_label),
                    "segment_count": 0,
                    "total_speech_ms": 0,
                    "text_chars": 0,
                    "segment_ids": [],
                    "sample_text": text,
                },
            )
            _add_candidate_segment(candidate, segment_id=segment_id, text=text, duration_ms=duration_ms)
            continue

        pid = str(person_id)
        person_type = str(row.get("person_type") or "contact")
        status = _candidate_status(
            person_id=pid,
            segment_ids=[segment_id],
            participant_status=participant_status,
            negative=negative,
        )
        if person_type == "non_speaker":
            status = "noise"
        elif person_type == "unknown_voice":
            status = "unknown"
        safe_label = str(display_name) if status == "trusted" else unknown_labels(pid)
        candidate = grouped.setdefault(
            pid,
            {
                "person_id": pid,
                "display_name": str(display_name or pid),
                "status": status,
                "person_type": person_type,
                "safe_label": safe_label,
                "segment_count": 0,
                "total_speech_ms": 0,
                "text_chars": 0,
                "segment_ids": [],
                "sample_text": text,
                "evidence_sources": [],
                "manually_attributed": False,
            },
        )
        _add_candidate_segment(candidate, segment_id=segment_id, text=text, duration_ms=duration_ms)
        if status == "excluded":
            candidate["status"] = "excluded"
            candidate["safe_label"] = safe_label
        elif candidate["status"] != "excluded" and status == "trusted":
            candidate["status"] = "trusted"
            candidate["safe_label"] = str(display_name or pid)
        source = row.get("attribution_source")
        if source and source not in candidate["evidence_sources"]:
            candidate["evidence_sources"].append(source)
        if row.get("override_source") in {"manual", "reviewed"}:
            candidate["manually_attributed"] = True

    all_candidates = [*grouped.values(), *new_person_candidates.values()]
    for candidate in all_candidates:
        candidate.pop("_segment_id_set", None)
        candidate["eligible"] = _is_review_candidate(candidate)
        if not candidate["eligible"]:
            candidate["filter_reason"] = (
                f"零散声音：少于 {MIN_CANDIDATE_SEGMENTS} 段，且不足 "
                f"{MIN_CANDIDATE_SPEECH_MS // 1000} 秒 / {MIN_CANDIDATE_TEXT_CHARS} 字"
            )

    eligible_unknown = [candidate for candidate in new_person_candidates.values() if candidate["eligible"]]
    incidental = [candidate for candidate in all_candidates if not candidate["eligible"]]
    unresolved_known = [
        candidate
        for candidate in grouped.values()
        if candidate["eligible"] and candidate["status"] == "suggested"
    ]
    uncertain_count = sum(1 for row in participants if row["status"] == "uncertain")
    blocker_count = len(unresolved_known) + len(eligible_unknown) + uncertain_count

    present_count = sum(1 for row in participants if row["status"] == "present")
    from personal_context_node.session_finalize import finalization_state

    return {
        "session_id": session_id,
        "can_summarize": present_count > 0,
        "can_finalize": present_count > 0 and blocker_count == 0,
        "gate": {
            "present_count": present_count,
            "unresolved_candidate_count": blocker_count,
            "incidental_candidate_count": len(incidental),
            "min_candidate_segments": MIN_CANDIDATE_SEGMENTS,
            "min_candidate_speech_ms": MIN_CANDIDATE_SPEECH_MS,
            "min_candidate_text_chars": MIN_CANDIDATE_TEXT_CHARS,
        },
        "finalized": finalization_state(config=config, session_id=session_id),
        "participants": participants,
        "candidates": sorted(grouped.values(), key=lambda item: (str(item["status"]), str(item["display_name"]))),
        "new_person_candidates": sorted(eligible_unknown, key=lambda item: str(item["speaker"])),
        "incidental_candidates": sorted(
            incidental, key=lambda item: (-int(item["segment_count"]), str(item.get("safe_label") or ""))
        ),
        "mixed_clusters": [],
        "excluded_people": [item for item in grouped.values() if item["status"] == "excluded"],
        "negative_feedback_count": negative_count,
        "skipped_attribution": {
            "segment_count": len(skipped),
            "speech_ms": sum(r["end_ms"]-r["start_ms"] for r in skipped.values()),
            "segment_ids": list(skipped),
        },
    }


def safe_llm_segments(
    *,
    config: AppConfig,
    session_id: str,
    segments: list[dict[str, object]],
    include_speaker: bool,
) -> tuple[list[dict[str, object]], str]:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        participants = _participants(conn, session_id=session_id)
        present = {
            str(row["person_id"]): str(row["display_name"])
            for row in participants
            if row["status"] == "present"
        }
        negative = _negative_by_segment(conn, session_id=session_id)
        from personal_context_node.attribution_skips import valid_skips
        skipped = valid_skips(conn, session_id)
    finally:
        conn.close()

    unknown_labels = _unknown_labeler()
    safe_segments: list[dict[str, object]] = []
    for row in segments:
        segment_id = str(row["segment_id"])
        safe = {
            "segment_id": row["segment_id"],
            "start_ms": row["start_ms"],
            "end_ms": row["end_ms"],
            "text": row["text"],
            "evidence_id": row["evidence_id"],
        }
        if segment_id in skipped:
            safe["identity_status"] = "skipped_attribution"
            safe["exclude_from_person_memory"] = True
        if include_speaker:
            person_id = row.get("person_id")
            pid = str(person_id) if person_id is not None else None
            if segment_id in skipped:
                safe["speaker"] = "交接/归属未定"
            elif pid is not None and pid in present and pid not in negative.get(segment_id, set()):
                safe["speaker"] = present[pid]
            else:
                raw_key = str(pid or row.get("speaker_cluster_id") or row.get("speaker") or segment_id)
                safe["speaker"] = unknown_labels(raw_key)
        safe_segments.append(safe)

    names = sorted(present.values())
    if names:
        prompt_suffix = (
            f"本场确认出现的人物: {', '.join(names)}。\n"
            "进入总结时只能把这些确认人物作为真实姓名；任何不在确认名单中的归属都已替换为未确认说话人_N。\n"
            "不得输出未出现在确认名单中的人物姓名；per_speaker 只能使用确认人物或未确认说话人_N。"
        )
    else:
        prompt_suffix = (
            "本场确认出现的人物: （尚未确认）。\n"
            "不得输出任何未确认人物姓名；所有说话人只能写作未确认说话人_N。"
        )
    if skipped:
        prompt_suffix += "\n交接/归属未定片段只保留会谈内容，不得用于任何人物观点、承诺或个人画像归因。"
    return safe_segments, prompt_suffix


def _participants(conn, *, session_id: str) -> list[dict[str, object]]:
    return fetch_all(
        conn,
        """
        select sp.person_id, p.display_name, sp.status
        from session_participants sp
        join persons p on p.person_id = sp.person_id
        where sp.session_id = ?
        order by case sp.status when 'present' then 0 when 'uncertain' then 1 else 2 end,
                 p.display_name, sp.person_id
        """,
        (session_id,),
    )


def _negative_by_segment(conn, *, session_id: str) -> dict[str, set[str]]:
    rows = fetch_all(
        conn,
        """
        select segment_id, person_id
        from segment_identity_negative_feedback
        where session_id = ?
        """,
        (session_id,),
    )
    result: dict[str, set[str]] = {}
    for row in rows:
        result.setdefault(str(row["segment_id"]), set()).add(str(row["person_id"]))
    return result


def _attribution_rows(conn, *, session_id: str) -> list[dict[str, object]]:
    return fetch_all(
        conn,
        """
        select
          ts.segment_id,
          ts.speaker,
          coalesce(ts.speaker_cluster_id, ts.speaker) as speaker_cluster_id,
          ts.text, ts.start_ms, ts.end_ms,
          coalesce(o.person_id, m.person_id) as person_id,
          coalesce(o.person_label, m.person_label, p.display_name) as person_label,
          p.display_name as display_name,
          p.person_type as person_type,
          o.source as override_source,
          case
            when o.person_id is not null then 'segment_override'
            when m.person_id is not null then 'speaker_mapping'
            else 'raw_speaker'
          end as attribution_source
        from transcript_segments ts
        left join segment_person_overrides o on o.segment_id = ts.segment_id
        left join speaker_mappings m
          on m.speaker_cluster_id = coalesce(ts.speaker_cluster_id, ts.speaker)
          or m.speaker = coalesce(ts.speaker_cluster_id, ts.speaker)
        left join persons p on p.person_id = coalesce(o.person_id, m.person_id)
        where ts.session_id = ? and ts.is_active = 1
        order by coalesce(ts.absolute_start_at, ''), ts.start_ms, ts.segment_id
        """,
        (session_id,),
    )


def _candidate_status(
    *,
    person_id: str,
    segment_ids: Iterable[str],
    participant_status: dict[str, str],
    negative: dict[str, set[str]],
) -> str:
    if participant_status.get(person_id) == "absent":
        return "excluded"
    if any(person_id in negative.get(segment_id, set()) for segment_id in segment_ids):
        return "excluded"
    if participant_status.get(person_id) == "present":
        return "trusted"
    return "suggested"


def _add_candidate_segment(
    candidate: dict[str, object], *, segment_id: str, text: str, duration_ms: int
) -> None:
    segment_ids = candidate["segment_ids"]
    seen = candidate.get("_segment_id_set")
    if not isinstance(seen, set):
        seen = set(segment_ids) if isinstance(segment_ids, list) else set()
        candidate["_segment_id_set"] = seen
    if isinstance(segment_ids, list) and segment_id not in seen:
        seen.add(segment_id)
        segment_ids.append(segment_id)
    candidate["segment_count"] = int(candidate["segment_count"]) + 1
    candidate["total_speech_ms"] = int(candidate.get("total_speech_ms") or 0) + duration_ms
    candidate["text_chars"] = int(candidate.get("text_chars") or 0) + len(text.strip())
    if not candidate.get("sample_text"):
        candidate["sample_text"] = text


def _is_review_candidate(candidate: dict[str, object]) -> bool:
    if candidate.get("manually_attributed"):
        return True
    if candidate.get("status") in {"trusted", "excluded", "noise"}:
        return True
    segment_count = int(candidate.get("segment_count") or 0)
    enough_content = (
        int(candidate.get("total_speech_ms") or 0) >= MIN_CANDIDATE_SPEECH_MS
        or int(candidate.get("text_chars") or 0) >= MIN_CANDIDATE_TEXT_CHARS
    )
    return segment_count >= MIN_CANDIDATE_SEGMENTS and enough_content


def _unknown_labeler():
    labels: dict[str, str] = {}

    def label(key: str) -> str:
        if key not in labels:
            labels[key] = f"未确认说话人_{len(labels) + 1}"
        return labels[key]

    return label


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
