# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Unified Quick Speaker Identification queue & guarded labeling service.

Shared by both the native macOS desktop widget (``macos/ZhiJiStatus`` via ``/api/tray/*``)
and Web review flows. Never fabricates speaker identities, hides internal cluster/algorithm
IDs from user-facing payloads, and runs explicit mislabel/duplicate/mixed-voice guards
before persisting any manual assignment unless ``force=True``.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from personal_context_node.config import AppConfig
from personal_context_node.meeting_workbench import (
    accept_unknown,
    label_meeting_segments,
    list_meetings,
    meeting_detail,
    reject_meeting_candidate,
    set_meeting_participant,
)
from personal_context_node.speaker_embeddings import (
    propagate_session_anchors,
    suggest_candidates_for_segments,
)
from personal_context_node.speaker_identify import absent_person_ids
from personal_context_node.storage.db_cache import cached_db_read
from personal_context_node.storage.sqlite import connect, fetch_all, initialize


def _cutoff_date_key(days: int) -> str:
    tz_cn = timezone(timedelta(hours=8))
    return (datetime.now(tz_cn) - timedelta(days=max(1, days))).strftime("%Y-%m-%d")


def _hhmm(iso: str | None) -> str:
    if not iso or len(iso) < 16:
        return ""
    return str(iso)[11:16]


def _pick_representative_clips(
    segment_ids: list[str],
    seg_map: dict[str, dict],
    *,
    max_clips: int = 3,
) -> list[dict[str, object]]:
    """Select up to 3 clear, temporally diverse audio clips for rapid user audition."""
    ranked: list[tuple[int, int, int, dict]] = []
    for pos, sid in enumerate(segment_ids):
        row = seg_map.get(sid)
        if not row:
            continue
        dur = max(0, int(row.get("end_ms") or 0) - int(row.get("start_ms") or 0))
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        # Prefer natural 1.5s-7.5s utterances with substantive readable text.
        if 1500 <= dur <= 7500 and len(text) >= 6:
            tier = 3
        elif dur >= 1000 and len(text) >= 4:
            tier = 2
        elif dur >= 600:
            tier = 1
        else:
            tier = 0
        # Score closer to 3.5s ideal clip length higher within the same tier.
        closeness = -abs(dur - 3500)
        ranked.append((tier, closeness, len(text), {"pos": pos, "dur": dur, "row": row}))

    if not ranked:
        # Fallback to first few segments even if text is empty.
        out: list[dict[str, object]] = []
        for sid in segment_ids[:max_clips]:
            row = seg_map.get(sid)
            if not row:
                continue
            dur = max(0, int(row.get("end_ms") or 0) - int(row.get("start_ms") or 0))
            out.append(
                {
                    "segment_id": sid,
                    "text": str(row.get("text") or "").strip() or "（语音片段）",
                    "duration_ms": dur,
                    "timestamp": _hhmm(row.get("absolute_start_at")),
                    "audio_url": f"/api/audio/segments/{sid}",
                }
            )
        return out

    ranked.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)

    # Pick diverse clips spaced across the speaker's timeline when possible.
    chosen: list[dict] = []
    total_len = max(1, len(segment_ids))
    min_gap = max(2, total_len // (max_clips + 2))
    for _, _, _, meta in ranked:
        if len(chosen) >= max_clips:
            break
        if all(abs(meta["pos"] - prev["pos"]) >= min_gap for prev in chosen):
            chosen.append(meta)
    if len(chosen) < max_clips:
        chosen_ids = {m["row"]["segment_id"] for m in chosen}
        for _, _, _, meta in ranked:
            if len(chosen) >= max_clips:
                break
            if meta["row"]["segment_id"] not in chosen_ids:
                chosen.append(meta)
                chosen_ids.add(meta["row"]["segment_id"])

    return [
        {
            "segment_id": str(meta["row"]["segment_id"]),
            "text": str(meta["row"].get("text") or "").strip(),
            "duration_ms": int(meta["dur"]),
            "timestamp": _hhmm(meta["row"].get("absolute_start_at")),
            "audio_url": f"/api/audio/segments/{meta['row']['segment_id']}",
        }
        for meta in chosen
    ]


def _group_id(meeting_id: str, kind: str, segment_ids: list[str]) -> str:
    h = hashlib.blake2b(digest_size=8)
    h.update(f"{meeting_id}:{kind}:".encode("utf-8"))
    h.update(",".join(segment_ids[:16]).encode("utf-8"))
    h.update(f":{len(segment_ids)}".encode("utf-8"))
    return f"qg_{h.hexdigest()}"


def _format_candidates(raw_candidates: list[dict], *, limit: int = 3) -> list[dict[str, object]]:
    """Strip internal debug metrics from user-facing desktop/web candidate chips."""
    out: list[dict[str, object]] = []
    for c in raw_candidates[:limit]:
        out.append(
            {
                "person_id": str(c["person_id"]),
                "display_name": str(c["display_name"]),
                "confidence": str(c.get("confidence") or "low"),
                "confidence_label": str(c.get("confidence_label") or "参考候选"),
                "is_session_prior": bool(c.get("is_session_prior")),
            }
        )
    return out


def _recent_pending_meetings(config: AppConfig, *, days: int) -> list[dict]:
    cutoff = _cutoff_date_key(days)
    meetings = list_meetings(config=config)
    pending: list[dict] = []
    for m in meetings:
        date_key = str(m.get("date_key") or "")
        if date_key and date_key < cutoff:
            continue
        finalized = m.get("finalized")
        is_current_final = isinstance(finalized, dict) and bool(finalized.get("current"))
        is_legacy_final = not finalized and bool(m.get("legacy_finalized"))
        if is_current_final or is_legacy_final:
            continue
        if int(m.get("segment_count") or 0) <= 0:
            continue
        pending.append(m)
    pending.sort(key=lambda item: (str(item.get("started_at") or ""), str(item.get("meeting_id") or "")), reverse=True)
    return pending


def count_quick_pending_groups(*, config: AppConfig, days: int = 14) -> int:
    """Sub-30ms SQLite count of pending actionable voice groups in recent unfinalized sessions.

    Safe to call on every SSE tray status tick without invoking full meeting_detail hashing.
    Cached per SQLite data_version via ``cached_db_read``.
    """

    def _compute() -> int:
        cutoff = _cutoff_date_key(days)
        conn = connect(config.database_path)
        try:
            initialize(conn)
            rows = fetch_all(
                conn,
                """
                with recent_open_sessions as (
                  select s.session_id
                  from sessions s
                  left join session_finalizations sf on sf.session_id = s.session_id
                  where s.date_key >= ?
                    and sf.session_id is null
                ),
                present_people as (
                  select sp.session_id, sp.person_id
                  from session_participants sp
                  where sp.status = 'present'
                  union
                  select ts.session_id, o.person_id
                  from transcript_segments ts
                  join segment_person_overrides o on o.segment_id = ts.segment_id
                  join persons p on p.person_id = o.person_id
                  where ts.is_active = 1
                    and o.source in ('manual', 'reviewed')
                    and p.person_type in ('contact', 'self')
                ),
                absent_people as (
                  select sp.session_id, sp.person_id
                  from session_participants sp
                  where sp.status = 'absent'
                ),
                accepted_unknown as (
                  select distinct segment_id from meeting_unknown_decisions
                ),
                grouped as (
                  select
                    ts.session_id,
                    case
                      when v.person_id is not null and p.person_type in ('contact', 'self')
                        then 'suggested:' || v.person_id
                      when ts.speaker_cluster_id like 'vp_%' and ts.speaker_cluster_id not like '%_unassigned'
                        then 'unknown:cluster:' || ts.speaker_cluster_id
                      else 'unknown:file:' || coalesce(ts.audio_file_id, '') || ':' || coalesce(ts.speaker_cluster_id, ts.speaker, ts.segment_id)
                    end as gkey,
                    case
                      when v.person_id is not null and p.person_type in ('contact', 'self') then 'suggested'
                      else 'unknown'
                    end as gkind,
                    count(*) as cnt,
                    sum(max(0, coalesce(ts.end_ms, 0) - coalesce(ts.start_ms, 0))) as speech_ms,
                    sum(length(trim(coalesce(ts.text, '')))) as text_chars,
                    sum(case when (coalesce(ts.end_ms, 0) - coalesce(ts.start_ms, 0)) >= 1000 and length(trim(coalesce(ts.text, ''))) >= 4 then 1 else 0 end) as subst_cnt
                  from transcript_segments ts
                  join recent_open_sessions ros on ros.session_id = ts.session_id
                  join v_segment_attribution v on v.segment_id = ts.segment_id
                  left join persons p on p.person_id = v.person_id
                  left join segment_person_overrides o on o.segment_id = ts.segment_id
                  left join accepted_unknown au on au.segment_id = ts.segment_id
                  left join present_people pp on pp.session_id = ts.session_id and pp.person_id = v.person_id
                  left join absent_people ap on ap.session_id = ts.session_id and ap.person_id = v.person_id
                  where ts.is_active = 1
                    and coalesce(p.person_type, '') != 'non_speaker'
                    and not (coalesce(p.person_type, '') = 'unknown_voice' and coalesce(o.source, '') in ('manual', 'reviewed'))
                    and coalesce(v.attribution_source, '') != 'skipped_attribution'
                    and au.segment_id is null
                    and pp.person_id is null
                    and not (v.person_id is not null and ap.person_id is not null)
                  group by ts.session_id, gkey, gkind
                )
                select count(*) as n
                from grouped
                where cnt >= 8
                  and (speech_ms >= 15000 or text_chars >= 80)
                  and not (gkind = 'unknown' and (speech_ms * 1.0 / cnt) < 450.0 and subst_cnt < 3)
                """,
                (cutoff,),
            )
            return int(rows[0]["n"]) if rows else 0
        finally:
            conn.close()

    return int(cached_db_read(config.database_path, "quick_pending_count", _compute, extra_key=(days,), copy_result=False))


def build_quick_identify_queue(
    *,
    config: AppConfig,
    days: int = 14,
    limit: int = 20,
    web_base_url: str = "http://127.0.0.1:8765/app/",
) -> dict[str, object]:
    """Build the ordered queue of pending voice groups ready for 1-tap desktop/web identification."""
    pending_meetings = _recent_pending_meetings(config, days=days)
    base_url = web_base_url if web_base_url.endswith("/") else f"{web_base_url}/"
    items: list[dict[str, object]] = []
    seen_pending = 0

    for m in pending_meetings[:25]:
        if len(items) >= limit:
            break
        meeting_id = str(m["meeting_id"])
        try:
            det = meeting_detail(config=config, meeting_id=meeting_id, copy_result=False)
        except Exception:
            continue

        known_cands = det.get("candidates") or []
        unk_cands = det.get("unknown_candidates") or []
        if not known_cands and not unk_cands:
            continue

        seen_pending += len(known_cands) + len(unk_cands)

        seg_map = {str(s["segment_id"]): s for s in (det.get("segments") or [])}
        parts = det.get("parts") or []
        default_session_id = str(parts[0]["session_id"]) if parts else ""
        meeting_title = str(det.get("title") or "未命名会议")
        started_at = str(det.get("started_at") or "")
        ended_at = str(det.get("ended_at") or "")
        date_label = started_at[:10] if len(started_at) >= 10 else str(m.get("date_key") or "")
        t_start, t_end = _hhmm(started_at), _hhmm(ended_at)
        time_range = f"{t_start}–{t_end}" if t_start and t_end else t_start

        # 1. Suggested known-person groups (waiting for quick confirmation).
        for cand in known_cands:
            if len(items) >= limit:
                break
            seg_ids = [str(sid) for sid in (cand.get("segment_ids") or [])]
            if not seg_ids:
                continue
            first_seg = seg_map.get(seg_ids[0])
            session_id = str((first_seg or {}).get("session_id") or default_session_id)
            sugg = suggest_candidates_for_segments(
                config=config,
                segment_ids=seg_ids,
                session_id=session_id or None,
                top_k=3,
            )
            formatted = _format_candidates(sugg.get("candidates") or [], limit=3)
            sugg_pid = str(cand.get("person_id") or "")
            sugg_name = str(cand.get("display_name") or "")
            # Ensure the meeting's suggested person appears first in the candidate chips.
            if sugg_pid and not any(c["person_id"] == sugg_pid for c in formatted):
                formatted.insert(
                    0,
                    {
                        "person_id": sugg_pid,
                        "display_name": sugg_name,
                        "confidence": "high",
                        "confidence_label": "高度相似",
                        "is_session_prior": True,
                    },
                )
                formatted = formatted[:3]
            items.append(
                {
                    "group_id": _group_id(meeting_id, "suggested", seg_ids),
                    "kind": "suggested",
                    "meeting_id": meeting_id,
                    "meeting_title": meeting_title,
                    "session_id": session_id,
                    "date_label": date_label,
                    "time_range": time_range,
                    "segment_ids": seg_ids,
                    "segment_count": int(cand.get("segment_count") or len(seg_ids)),
                    "speech_seconds": round(float(cand.get("total_speech_ms") or 0) / 1000.0, 1),
                    "suggested_person_id": sugg_pid or None,
                    "suggested_display_name": sugg_name or None,
                    "clips": _pick_representative_clips(seg_ids, seg_map, max_clips=3),
                    "candidates": formatted,
                    "has_mixed_risk": bool(sugg.get("mixed_risk")),
                    "mixed_people": (sugg.get("warning") or {}).get("mixed_people", [])
                    if (sugg.get("warning") or {}).get("type") == "mixed_selection"
                    else [],
                    "web_split_url": f"{base_url}#tab=speakers&session={session_id}" if session_id else f"{base_url}#tab=speakers",
                    "web_meeting_url": f"{base_url}#tab=inbox",
                }
            )

        # 2. Unknown voice groups (need acoustic candidate tap or naming).
        for cand in unk_cands:
            if len(items) >= limit:
                break
            seg_ids = [str(sid) for sid in (cand.get("segment_ids") or [])]
            if not seg_ids:
                continue
            session_id = str(cand.get("session_id") or (seg_map.get(seg_ids[0]) or {}).get("session_id") or default_session_id)
            sugg = suggest_candidates_for_segments(
                config=config,
                segment_ids=seg_ids,
                session_id=session_id or None,
                top_k=3,
            )
            items.append(
                {
                    "group_id": _group_id(meeting_id, "unknown", seg_ids),
                    "kind": "unknown",
                    "meeting_id": meeting_id,
                    "meeting_title": meeting_title,
                    "session_id": session_id,
                    "date_label": date_label,
                    "time_range": time_range,
                    "segment_ids": seg_ids,
                    "segment_count": int(cand.get("segment_count") or len(seg_ids)),
                    "speech_seconds": round(float(cand.get("total_speech_ms") or 0) / 1000.0, 1),
                    "suggested_person_id": None,
                    "suggested_display_name": None,
                    "clips": _pick_representative_clips(seg_ids, seg_map, max_clips=3),
                    "candidates": _format_candidates(sugg.get("candidates") or [], limit=3),
                    "has_mixed_risk": bool(sugg.get("mixed_risk")),
                    "mixed_people": (sugg.get("warning") or {}).get("mixed_people", [])
                    if (sugg.get("warning") or {}).get("type") == "mixed_selection"
                    else [],
                    "web_split_url": f"{base_url}#tab=speakers&session={session_id}" if session_id else f"{base_url}#tab=speakers",
                    "web_meeting_url": f"{base_url}#tab=inbox",
                }
            )

    total_pending = max(seen_pending, count_quick_pending_groups(config=config, days=days))
    return {
        "total_pending": total_pending,
        "returned": len(items),
        "days": days,
        "items": items,
    }


def list_quick_people(*, config: AppConfig) -> list[dict[str, object]]:
    """Return contact/self people ordered by self-first, recent manual usage, and name."""
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(
            conn,
            """
            select p.person_id, p.display_name, p.person_type, p.is_self,
                   count(spo.segment_id) as manual_count
            from persons p
            left join segment_person_overrides spo
              on spo.person_id = p.person_id and spo.source = 'manual'
            where p.person_type in ('contact', 'self')
            group by p.person_id, p.display_name, p.person_type, p.is_self
            order by p.is_self desc, manual_count desc, p.display_name asc
            """,
        )
    finally:
        conn.close()
    return [
        {
            "person_id": str(r["person_id"]),
            "display_name": str(r["display_name"]),
            "person_type": str(r["person_type"]),
            "is_self": bool(r["is_self"]),
        }
        for r in rows
    ]


def apply_quick_label(
    *,
    config: AppConfig,
    action: str,
    meeting_id: str,
    session_id: str | None,
    segment_ids: list[str],
    person_id: str | None = None,
    display_name: str | None = None,
    force: bool = False,
) -> dict[str, object]:
    """Execute one guarded quick-identify action from desktop widget or quick review.

    Actions:
      - ``confirm_suggested``: confirm ``person_id`` present in meeting (no destructive overwrite).
      - ``reject_suggested``: reject spurious voiceprint suggestion for ``person_id``.
      - ``assign``: assign ``segment_ids`` to existing ``person_id`` (runs mislabel guard unless ``force``).
      - ``create_person``: create ``display_name`` & assign ``segment_ids`` (runs duplicate guard unless ``force``).
      - ``keep_unknown``: accept ``segment_ids`` as anonymous voice in this meeting.
      - ``mark_noise``: mark ``segment_ids`` as non-speaker noise/overlap.
    """
    valid_actions = {"confirm_suggested", "reject_suggested", "assign", "create_person", "keep_unknown", "mark_noise"}
    if action not in valid_actions:
        raise ValueError(f"unsupported quick-label action: {action}")
    ids = list(dict.fromkeys(str(s) for s in segment_ids if s))
    if not ids and action != "confirm_suggested":
        raise ValueError("segment_ids must be non-empty")

    # Guard check before committing manual person assignment or creating a new person.
    if not force and action in {"assign", "create_person"}:
        check = suggest_candidates_for_segments(
            config=config,
            segment_ids=ids,
            target_person_id=person_id if action == "assign" else None,
            new_person_name=display_name if action == "create_person" else None,
            session_id=session_id,
            top_k=3,
        )
        if check.get("warning") is not None:
            return {
                "status": "warning",
                "warning": check["warning"],
                "candidates": _format_candidates(check.get("candidates") or [], limit=3),
                "mixed_risk": bool(check.get("mixed_risk")),
            }

    detail = meeting_detail(config=config, meeting_id=meeting_id)
    rev = str(detail["revision"])
    resolved_pid = person_id
    resolved_name = display_name
    propagated_count = 0

    if action == "confirm_suggested":
        if not person_id:
            raise ValueError("person_id is required for confirm_suggested")
        set_meeting_participant(
            config=config,
            meeting_id=meeting_id,
            person_id=person_id,
            status="present",
            expected_revision=rev,
        )
    elif action == "reject_suggested":
        if not person_id:
            raise ValueError("person_id is required for reject_suggested")
        reject_meeting_candidate(
            config=config,
            meeting_id=meeting_id,
            person_id=person_id,
            segment_ids=ids,
            expected_revision=rev,
        )
    elif action == "assign":
        if not person_id:
            raise ValueError("person_id is required for assign")
        updated = label_meeting_segments(
            config=config,
            meeting_id=meeting_id,
            segment_ids=ids,
            expected_revision=rev,
            person_id=person_id,
            allow_reassign=force,
        )
        for p in updated.get("participants") or []:
            if str(p.get("person_id")) == person_id:
                resolved_name = str(p.get("display_name") or "")
                break
        if session_id:
            absent = absent_person_ids(config=config, session_id=session_id)
            prop = propagate_session_anchors(config=config, session_id=session_id, exclude_person_ids=absent)
            propagated_count = int(prop.get("propagated", 0))
    elif action == "create_person":
        clean_name = (display_name or "").strip()
        if not clean_name:
            raise ValueError("display_name is required for create_person")
        updated = label_meeting_segments(
            config=config,
            meeting_id=meeting_id,
            segment_ids=ids,
            expected_revision=rev,
            display_name=clean_name,
            allow_reassign=force,
        )
        for p in updated.get("participants") or []:
            if str(p.get("display_name") or "").strip() == clean_name:
                resolved_pid = str(p.get("person_id"))
                resolved_name = clean_name
                break
        if session_id:
            absent = absent_person_ids(config=config, session_id=session_id)
            prop = propagate_session_anchors(config=config, session_id=session_id, exclude_person_ids=absent)
            propagated_count = int(prop.get("propagated", 0))
    elif action == "keep_unknown":
        accept_unknown(
            config=config,
            meeting_id=meeting_id,
            segment_ids=ids,
            expected_revision=rev,
        )
    elif action == "mark_noise":
        label_meeting_segments(
            config=config,
            meeting_id=meeting_id,
            segment_ids=ids,
            expected_revision=rev,
            noise=True,
            allow_reassign=force,
        )

    remaining = count_quick_pending_groups(config=config, days=14)
    return {
        "status": "ok",
        "action": action,
        "labeled_count": len(ids),
        "propagated_count": propagated_count,
        "person_id": resolved_pid,
        "display_name": resolved_name,
        "remaining_pending": remaining,
    }
