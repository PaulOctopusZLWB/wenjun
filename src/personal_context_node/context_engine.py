# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Unified Context Engine: 100% Recording-to-Context Coverage, FTS5 Search, Audio Deep-Links,
Active-Learning Calibration Queue, Obsidian Bridge Context, and Antigravity Context Packs."""
from __future__ import annotations

import json
import os
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from personal_context_node.asr_recovery import audit_audio_coverage
from personal_context_node.config import AppConfig
from personal_context_node.context_priors.dingtalk import match_priors_for_window
from personal_context_node.obsidian_bridge import extract_obsidian_glossary, match_obsidian_context
from personal_context_node.storage.sqlite import connect, fetch_all, initialize

_DIR_SIZE_CACHE: dict[str, tuple[float, int]] = {}
_DIR_SIZE_TTL_SECONDS = 60.0
LOCAL_APP_BASE_URL = "http://127.0.0.1:8765/app/"


def _dir_size_bytes(path: Path, *, force: bool = False) -> int:
    if not path.exists():
        return 0
    key = str(path)
    now = time.monotonic()
    cached = _DIR_SIZE_CACHE.get(key)
    if not force and cached is not None and (now - cached[0]) < _DIR_SIZE_TTL_SECONDS:
        return cached[1]
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                continue
    _DIR_SIZE_CACHE[key] = (now, total)
    return total


def segment_deep_link(segment_id: str) -> str:
    """Stable clickable localhost deep link that opens Context Studio and plays this exact utterance."""
    return f"{LOCAL_APP_BASE_URL}#play={segment_id}"


def segment_markdown_citation(segment_id: str, timestamp: str | None) -> str:
    hhmm = (timestamp or "")[11:16] or "原声"
    return f"[🎧 {hhmm}]({segment_deep_link(segment_id)})"


def context_coverage_overview(*, config: AppConfig, rescan_audio: bool = False) -> dict[str, object]:
    """Single source of truth for Recording -> Logical Meeting -> Context -> Knowledge Vault coverage + storage health."""
    from personal_context_node.storage.db_cache import cached_db_read

    def _compute() -> dict[str, object]:
        return _compute_context_coverage_overview(config=config, rescan_audio=rescan_audio)

    if rescan_audio:
        return _compute()
    return cached_db_read(config.database_path, "context_coverage_overview", _compute)


def _compute_context_coverage_overview(*, config: AppConfig, rescan_audio: bool = False) -> dict[str, object]:
    audio_audit = audit_audio_coverage(config=config, rescan=rescan_audio)
    conn = connect(config.database_path)
    try:
        initialize(conn)
        sessions_total = int(conn.execute("select count(*) from sessions").fetchone()[0])
        active_segments = int(conn.execute("select count(*) from transcript_segments where is_active = 1").fetchone()[0])
        embedded_segments = int(
            conn.execute(
                """
                select count(*) from transcript_segments ts
                join segment_embeddings se on se.segment_id = ts.segment_id
                where ts.is_active = 1
                """
            ).fetchone()[0]
        )
        unattributed_segments = int(
            conn.execute(
                """
                select count(*) from transcript_segments ts
                left join segment_person_overrides spo on spo.segment_id = ts.segment_id
                where ts.is_active = 1 and spo.segment_id is null
                """
            ).fetchone()[0]
        )
        poisoned_voiceprints = int(
            conn.execute(
                """
                select count(*) from person_voiceprints pv
                join persons p on p.person_id = pv.person_id
                where p.person_type = 'unknown_voice'
                """
            ).fetchone()[0]
        )
        poisoned_overrides = int(
            conn.execute(
                """
                select count(*) from segment_person_overrides spo
                join persons p on p.person_id = spo.person_id
                where spo.source = 'voiceprint' and p.person_type = 'unknown_voice'
                """
            ).fetchone()[0]
        )
        kc_counts = {
            str(r["state"]): int(r["cnt"])
            for r in fetch_all(conn, "select state, count(*) as cnt from knowledge_coverage group by state")
        }
        route_counts = {
            str(r["context_route"]): int(r["cnt"])
            for r in fetch_all(conn, "select context_route, count(*) as cnt from meeting_context_routes group by context_route")
        }
        receipts_count = int(conn.execute("select count(*) from knowledge_publication_receipts").fetchone()[0])
        priors_count = int(conn.execute("select count(*) from external_context_priors").fetchone()[0])
        unresolved_anon = int(
            conn.execute(
                "select count(*) from anonymous_voice_entities where state in ('unresolved', 'regrouped')"
            ).fetchone()[0]
        )
        pending_proposals = int(
            conn.execute(
                "select count(*) from obsidian_proposals where status = 'pending_review'"
            ).fetchone()[0]
        )
        ev_revs = conn.execute(
            """
            select count(*) as rows,
                   sum(case when payload_zlib is null and length(payload_json) > 0 then 1 else 0 end) as uncompressed
            from evidence_revisions
            """
        ).fetchone()
    finally:
        conn.close()

    db_bytes = config.database_path.stat().st_size if config.database_path.exists() else 0
    seg_cache_bytes = _dir_size_bytes(config.data_dir / "audio" / "segments", force=rescan_audio)
    backups_bytes = _dir_size_bytes(config.data_dir / "backups", force=rescan_audio)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "audio": audio_audit,
        "corpus": {
            "sessions_total": sessions_total,
            "active_segments": active_segments,
            "embedded_segments": embedded_segments,
            "missing_embeddings": max(0, active_segments - embedded_segments),
            "unattributed_segments": unattributed_segments,
            "unresolved_anonymous_voices": unresolved_anon,
            "dingtalk_priors_synced": priors_count,
            "pending_obsidian_proposals": pending_proposals,
        },
        "knowledge": {
            "coverage_states": kc_counts,
            "meeting_routes": route_counts,
            "publication_receipts": receipts_count,
            "pending_proposals": pending_proposals,
            "runner": config.knowledge_runner,
            "vault": str(config.knowledge_vault) if config.knowledge_vault else None,
        },
        "health": {
            "db_bytes": db_bytes,
            "segment_cache_bytes": seg_cache_bytes,
            "backups_bytes": backups_bytes,
            "evidence_revisions_total": int(ev_revs["rows"] or 0),
            "evidence_revisions_uncompressed": int(ev_revs["uncompressed"] or 0),
            "poisoned_unknown_centroids": poisoned_voiceprints,
            "poisoned_unknown_overrides": poisoned_overrides,
            "emotion_extraction_enabled": bool(config.enable_emotion_extraction),
        },
    }


def locate_segment(*, config: AppConfig, segment_id: str) -> dict[str, object]:
    """Resolve any `segment_id` to its owning LogicalMeeting, speaker, text, audio URL, and deep link."""
    from personal_context_node.meeting_workbench import list_meetings

    conn = connect(config.database_path)
    try:
        initialize(conn)
        row = conn.execute(
            """
            select ts.segment_id, ts.session_id, ts.audio_file_id, ts.text,
                   ts.absolute_start_at, ts.absolute_end_at, ts.speaker,
                   s.date_key, s.name as session_name,
                   p.person_id, p.display_name, p.person_type
            from transcript_segments ts
            left join sessions s on s.session_id = ts.session_id
            left join v_segment_attribution v on v.segment_id = ts.segment_id
            left join persons p on p.person_id = v.person_id
            where ts.segment_id = ?
            """,
            (segment_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"unknown segment: {segment_id}")
        seg = dict(row)
    finally:
        conn.close()

    meeting_id: str | None = None
    meeting_title: str | None = seg.get("session_name")
    session_id = seg.get("session_id")
    seg_ts = str(seg.get("absolute_start_at") or "")
    if session_id:
        from personal_context_node.meeting_workbench import meeting_detail

        candidates: list[dict[str, object]] = []
        time_matched: list[dict[str, object]] = []
        for m in list_meetings(config=config, limit=None):
            for part in m.get("parts") or []:
                if part.get("session_id") != session_id:
                    continue
                sids = part.get("segment_ids")
                if sids:
                    if segment_id in sids:
                        meeting_id = str(m["meeting_id"])
                        meeting_title = str(m["title"])
                        break
                    continue
                candidates.append(m)
                p_start = str(part.get("started_at") or "")
                p_end = str(part.get("ended_at") or "")
                if seg_ts and p_start and p_end and p_start <= seg_ts <= p_end:
                    time_matched.append(m)
            if meeting_id:
                break

        if not meeting_id:
            if len(time_matched) == 1:
                meeting_id = str(time_matched[0]["meeting_id"])
                meeting_title = str(time_matched[0]["title"])
            else:
                # Split session with ambiguous/missing timestamps: verify exact segment ownership
                for cand in (time_matched or candidates):
                    try:
                        det = meeting_detail(config=config, meeting_id=str(cand["meeting_id"]))
                        if any(s.get("segment_id") == segment_id for s in det.get("segments") or []):
                            meeting_id = str(cand["meeting_id"])
                            meeting_title = str(cand["title"])
                            break
                    except Exception:
                        continue
                if not meeting_id and candidates:
                    meeting_id = str(candidates[0]["meeting_id"])
                    meeting_title = str(candidates[0]["title"])

    speaker_display = str(seg.get("display_name") or "未知声音")
    started = seg.get("absolute_start_at")
    return {
        "segment_id": segment_id,
        "session_id": session_id,
        "meeting_id": meeting_id,
        "meeting_title": meeting_title,
        "date_key": seg.get("date_key"),
        "speaker_display": speaker_display,
        "person_id": seg.get("person_id"),
        "text": seg.get("text") or "",
        "absolute_start_at": started,
        "absolute_end_at": seg.get("absolute_end_at"),
        "audio_url": f"/api/audio/segments/{segment_id}",
        "deep_link_url": segment_deep_link(segment_id),
        "markdown_citation": segment_markdown_citation(segment_id, started),
    }


def build_meeting_context_pack(*, config: AppConfig, meeting_id: str) -> dict[str, object]:
    """Build a clean, self-contained, Antigravity-ready structured context pack for a logical meeting.

    Separates verified human/auto-accepted speakers from unverified/anonymous speech, attaches
    clickable `#play=seg_xxx` audio deep links per turn, and injects read-only Obsidian `hot.md`
    + `人物模型` cognitive anchors so downstream AI agents synthesize accurate, non-hallucinated logs.
    """
    from personal_context_node.meeting_workbench import meeting_detail

    detail = meeting_detail(config=config, meeting_id=meeting_id)
    conn = connect(config.database_path)
    try:
        initialize(conn)
        route_row = conn.execute(
            "select context_route, note, updated_at from meeting_context_routes where meeting_id = ?",
            (meeting_id,),
        ).fetchone()
        priors = match_priors_for_window(conn, started_at=detail["started_at"], ended_at=detail["ended_at"])
        session_ids = sorted({str(p["session_id"]) for p in detail["parts"]})
        knowledge_refs: list[str] = []
        if session_ids:
            placeholders = ",".join("?" for _ in session_ids)
            for row in fetch_all(
                conn,
                f"select detail_json from knowledge_coverage where session_id in ({placeholders})",
                tuple(session_ids),
            ):
                try:
                    info = json.loads(row["detail_json"])
                    for ref in info.get("references", []):
                        if ref not in knowledge_refs:
                            knowledge_refs.append(ref)
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
    finally:
        conn.close()

    turns: list[dict[str, object]] = []
    speaker_stats: Counter[str] = Counter()
    eligible_count = 0
    anonymous_count = 0
    for seg in detail["segments"]:
        if seg.get("meeting_identity") == "noise":
            continue
        is_verified = seg.get("identity_status") in {"confirmed", "auto_accepted"}
        if is_verified:
            eligible_count += 1
        else:
            anonymous_count += 1
        speaker = str(seg.get("speaker_display") or "未知声音")
        speaker_stats[speaker] += 1
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        if (
            turns
            and turns[-1]["speaker"] == speaker
            and turns[-1]["eligible_for_person_claims"] == is_verified
            and len(turns[-1]["segment_ids"]) < 12
        ):
            turns[-1]["text"] = f"{turns[-1]['text']} {text}"
            turns[-1]["end_at"] = seg.get("absolute_end_at")
            turns[-1]["segment_ids"].append(seg["segment_id"])
        else:
            first_sid = str(seg["segment_id"])
            start_at = seg.get("absolute_start_at")
            turns.append(
                {
                    "speaker": speaker,
                    "person_id": seg.get("person_id") if is_verified else None,
                    "eligible_for_person_claims": is_verified,
                    "identity_status": seg.get("identity_status"),
                    "start_at": start_at,
                    "end_at": seg.get("absolute_end_at"),
                    "segment_ids": [first_sid],
                    "audio_deep_link": segment_deep_link(first_sid),
                    "markdown_citation": segment_markdown_citation(first_sid, start_at),
                    "text": text,
                }
            )

    route = str(route_row["context_route"]) if route_row else "unreviewed"
    note = str(route_row["note"]) if route_row else ""
    present = [p["display_name"] for p in detail["participants"] if p["status"] == "present"]
    prior_names = [
        str(att.get("name") or "")
        for p in priors
        for att in (p.get("attendees") or [])
        if isinstance(att, dict) and att.get("name")
    ]
    present_ids = list(
        dict.fromkeys(
            [
                str(p["person_id"])
                for p in detail.get("participants", [])
                if p.get("status") == "present" and p.get("person_id")
            ]
            + [str(t["person_id"]) for t in turns if t.get("person_id")]
        )
    )
    meeting_date = str(detail.get("date_key") or str(detail.get("started_at") or "")[:10])[:10] or None
    transcript_sample = " ".join(str(seg.get("text") or "") for seg in (detail.get("segments") or [])[:250])
    obsidian_ctx = match_obsidian_context(
        config=config,
        title=str(detail["title"]),
        participant_names=list(dict.fromkeys([*present, *prior_names])),
        existing_refs=knowledge_refs,
        transcript_sample=transcript_sample,
        participant_person_ids=present_ids,
        meeting_date=meeting_date,
    )

    return {
        "schema_version": "pcn_context_pack.v2",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "meeting": {
            "meeting_id": detail["meeting_id"],
            "title": detail["title"],
            "state": detail["state"],
            "context_route": route,
            "context_note": note,
            "started_at": detail["started_at"],
            "ended_at": detail["ended_at"],
            "session_ids": session_ids,
            "segment_count": detail["segment_count"],
            "verified_segment_count": eligible_count,
            "anonymous_segment_count": anonymous_count,
            "confirmed_participants": present,
            "existing_knowledge_notes": knowledge_refs,
            "finalized": detail["finalized"],
        },
        "dingtalk_priors": priors,
        "obsidian_context": obsidian_ctx,
        "speaker_distribution": dict(speaker_stats.most_common()),
        "identity_contract": (
            "eligible_for_person_claims=true 的轮次可支撑实名人物结论；"
            "false 的轮次仅可作为会议事件与议题事实，不得写入实名人物卡；"
            "dingtalk_priors 仅作会议主题与候选参会人参考，不证明实际出席；"
            "写入 Obsidian 时可在关键结论后保留 markdown_citation 实现一键原声溯源。"
        ),
        "turns": turns,
    }


def build_calibration_queue(*, config: AppConfig, limit: int = 8) -> dict[str, object]:
    """Active-Learning 2-Min Calibration Queue: rank the highest-leverage human micro-decisions.

    Scores unresolved anonymous voice entities by `segments × session_multiplier × recency × clarity`
    so spending 2 minutes listening unlocks the maximum number of segments across meetings.
    """
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(
            conn,
            """
            select e.entity_id, e.display_number, e.state, r.payload_json
            from anonymous_voice_entities e
            join anonymous_voice_revisions r on r.revision_id = e.current_revision_id
            where e.state in ('unresolved', 'regrouped')
            """,
        )
        person_name_to_id = {
            str(r["display_name"]): str(r["person_id"])
            for r in fetch_all(conn, "select person_id, display_name from persons where person_type in ('contact', 'self')")
        }
        items: list[dict[str, object]] = []
        for row in rows:
            p = json.loads(row["payload_json"])
            sids = p.get("segment_ids") or []
            voices = p.get("voices") or []
            if not sids:
                continue
            speech_s = round(int(p.get("speech_ms") or 0) / 1000)
            session_count = max(1, int(p.get("session_count") or len({v.get("session_id") for v in voices if v.get("session_id")}) or 1))
            top = max(voices, key=lambda v: float(v.get("score") or 0.0)) if voices else {}
            cand_name = top.get("candidate_name")
            cand_id = top.get("candidate_id") or (person_name_to_id.get(str(cand_name)) if cand_name else None)
            score = round(float(top.get("score") or 0.0), 3)
            margin = round(float(top.get("margin") or 0.0), 3)
            dates = sorted({str(v.get("date") or "") for v in voices if v.get("date")})
            latest_date = dates[-1] if dates else ""
            recency_mult = 1.4 if latest_date >= "2026-10-15" else 1.0
            clarity_mult = 1.35 if (score >= 0.80 and margin >= 0.15) else 1.0
            leverage = round(len(sids) * (1.0 + 0.5 * (session_count - 1)) * recency_mult * clarity_mult, 1)

            anchors = [a for v in voices for a in (v.get("anchors") or [])]
            sample_sid = anchors[0] if anchors else sids[0]
            seg_row = conn.execute(
                "select text, absolute_start_at from transcript_segments where segment_id = ?",
                (sample_sid,),
            ).fetchone()
            sample_text = str(seg_row["text"]) if seg_row and seg_row["text"] else ""
            sample_ts = str(seg_row["absolute_start_at"] or "") if seg_row else ""

            if score >= 0.80 and margin >= 0.15:
                tier = "high_confidence"
                reason = f"高置信高间隔候选「{cand_name}」({score:.2f} / 间隔 {margin:.2f})，听 3 秒即可解锁 {len(sids)} 段"
            elif cand_name and any(k in cand_name for k in ("客户", "访客", "外部")):
                tier = "external_guest"
                reason = f"疑似外部访客/客户声源（{len(sids)} 段），确认后可一键归类或作为外部访客忽略"
            else:
                tier = "needs_listening"
                reason = f"跨 {session_count} 场会话共 {len(sids)} 段（{speech_s}s），确认 1 次即批量归属"

            items.append(
                {
                    "entity_id": row["entity_id"],
                    "display_label": f"匿名声源 {int(row['display_number']):03d}",
                    "leverage_score": leverage,
                    "segment_count": len(sids),
                    "session_count": session_count,
                    "speech_seconds": speech_s,
                    "dates": dates,
                    "tier": tier,
                    "reason": reason,
                    "top_candidate_name": cand_name,
                    "top_candidate_id": cand_id,
                    "top_score": score,
                    "top_margin": margin,
                    "sample_segment_id": sample_sid,
                    "sample_text": sample_text[:120],
                    "sample_timestamp": sample_ts,
                    "audio_deep_link": segment_deep_link(sample_sid),
                }
            )
        items.sort(key=lambda x: (-float(x["leverage_score"]), -int(x["segment_count"])))
        top_items = items[: max(1, min(limit, 30))]
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "total_unresolved_entities": len(items),
            "top_unlockable_segments": sum(int(x["segment_count"]) for x in top_items),
            "voice_items": top_items,
        }
    finally:
        conn.close()


def get_person_voice_evidence(
    *, config: AppConfig, name_or_id: str, limit: int = 25
) -> dict[str, object]:
    """Fetch a person's confirmed/attributed speech evidence, SCD2 roles, and linked Obsidian card."""
    from personal_context_node.person_registry import (
        _format_role_row,
        _resolve_person_row,
        get_person_role_at,
        resolve_canonical_person_id,
    )

    conn = connect(config.database_path)
    try:
        initialize(conn)
        person = _resolve_person_row(conn, name_or_id)
        raw_pid = str(person["person_id"])
        pid = resolve_canonical_person_id(conn, raw_pid)
        if pid != raw_pid:
            canon_row = conn.execute(
                "select person_id, display_name, person_type, is_self from persons where person_id = ?",
                (pid,),
            ).fetchone()
            if canon_row is not None:
                person = dict(canon_row)
        pname = str(person["display_name"])

        merged_rows = fetch_all(
            conn,
            "select person_id from person_profiles where merged_into_person_id = ?",
            (pid,),
        )
        all_pids = list(dict.fromkeys([pid, *[str(r["person_id"]) for r in merged_rows]]))
        ph = ",".join("?" for _ in all_pids)

        counts = conn.execute(
            f"""
            select
              sum(case when spo.source in ('manual', 'reviewed') then 1 else 0 end) as confirmed_count,
              count(*) as total_attributed,
              count(distinct ts.session_id) as session_count
            from segment_person_overrides spo
            join transcript_segments ts on ts.segment_id = spo.segment_id
            where spo.person_id in ({ph}) and ts.is_active = 1
            """,
            tuple(all_pids),
        ).fetchone()

        utterances = fetch_all(
            conn,
            f"""
            select ts.segment_id, ts.session_id, ts.text, ts.absolute_start_at,
                   s.date_key, s.name as session_name, spo.source
            from segment_person_overrides spo
            join transcript_segments ts on ts.segment_id = spo.segment_id
            left join sessions s on s.session_id = ts.session_id
            where spo.person_id in ({ph}) and ts.is_active = 1 and length(trim(ts.text)) >= 6
            order by case when spo.source in ('manual', 'reviewed') then 0 else 1 end,
                     coalesce(ts.absolute_start_at, '') desc
            limit ?
            """,
            (*all_pids, max(1, min(limit, 100))),
        )

        prof_row = conn.execute("select * from person_profiles where person_id = ?", (pid,)).fetchone()
        aliases: list[str] = []
        prof_card_path = ""
        scope = "unclassified"
        profile_tier = "roster"
        if prof_row is not None:
            try:
                aliases = [str(a) for a in json.loads(prof_row["aliases_json"] or "[]") if str(a).strip()]
            except json.JSONDecodeError:
                aliases = []
            prof_card_path = str(prof_row["obsidian_card_path"] or "").strip()
            scope = str(prof_row["scope"] or "unclassified")
            profile_tier = str(prof_row["profile_tier"] or "roster")

        hist_rows = fetch_all(
            conn,
            """
            select * from person_role_history
            where person_id = ?
            order by case when valid_to is null then 0 else 1 end, valid_from desc, created_at desc
            """,
            (pid,),
        )
        role_history = [_format_role_row(r) for r in hist_rows]
        current_role = next((r for r in role_history if r["is_current"]), None)
        roles_by_day: dict[str, dict[str, object] | None] = {}
        for u in utterances:
            dk = str(u["date_key"] or "").strip()[:10]
            if dk and dk not in roles_by_day:
                try:
                    roles_by_day[dk] = get_person_role_at(conn, pid, dk)
                except ValueError:
                    roles_by_day[dk] = None
    finally:
        conn.close()

    glossary = extract_obsidian_glossary(config=config)
    cards = [c for c in (glossary.get("person_cards") or []) if isinstance(c, dict)]
    obsidian_card = None
    for card in cards:
        if str(card.get("pcn_person_id") or "").strip() == pid:
            obsidian_card = {**card, "matched_by": "pcn_person_id", "id_unbound": False}
            break
    if obsidian_card is None:
        all_pid_set = set(all_pids)
        for card in cards:
            cpid = str(card.get("pcn_person_id") or "").strip()
            if (cpid and cpid in all_pid_set) or (prof_card_path and card.get("relative_path") == prof_card_path):
                obsidian_card = {
                    **card,
                    "matched_by": "merged_into_person_id" if pid != raw_pid else "pcn_person_id",
                    "id_unbound": False,
                }
                break
    if obsidian_card is None:
        name_keys = {pname.lower(), *(a.lower() for a in aliases)}
        for card in cards:
            cname = str(card.get("name") or "").lower()
            calias = {str(a).lower() for a in (card.get("aliases") or []) if isinstance(a, str)}
            if cname in name_keys or bool(calias & name_keys):
                obsidian_card = {**card, "matched_by": "name_or_alias", "id_unbound": True}
                break

    return {
        "person_id": pid,
        "display_name": pname,
        "person_type": person["person_type"],
        "is_self": bool(person["is_self"]),
        "scope": scope,
        "profile_tier": profile_tier,
        "aliases": aliases,
        "current_role": current_role,
        "role_history": role_history,
        "confirmed_segments": int(counts["confirmed_count"] or 0),
        "total_attributed_segments": int(counts["total_attributed"] or 0),
        "session_count": int(counts["session_count"] or 0),
        "obsidian_card": obsidian_card,
        "recent_utterances": [
            {
                "segment_id": u["segment_id"],
                "session_id": u["session_id"],
                "date_key": u["date_key"],
                "session_name": u["session_name"],
                "started_at": u["absolute_start_at"],
                "source": u["source"],
                "confirmed": u["source"] in {"manual", "reviewed"},
                "role_at_utterance": roles_by_day.get(str(u["date_key"] or "").strip()[:10]),
                "text": u["text"],
                "audio_deep_link": segment_deep_link(str(u["segment_id"])),
                "markdown_citation": segment_markdown_citation(str(u["segment_id"]), u["absolute_start_at"]),
            }
            for u in utterances
        ],
    }


def search_context(*, config: AppConfig, query: str, limit: int = 30) -> dict[str, object]:
    """Search across all active transcripts via FTS5, returning audio-playable context hits."""
    from personal_context_node.transcript_fts import search_transcripts

    q = query.strip()
    if not q:
        return {"query": q, "hits": [], "total": 0}
    raw_hits = search_transcripts(config=config, query=q, limit=max(1, min(limit, 100)))
    return {
        "query": q,
        "total": len(raw_hits),
        "hits": [
            {
                "segment_id": h["segment_id"],
                "session_id": h["session_id"],
                "date_key": h.get("date_key"),
                "started_at": h.get("absolute_start_at"),
                "speaker": h.get("person_label") or h.get("speaker") or "未知声音",
                "text": h["text"],
                "audio_url": f"/api/audio/segments/{h['segment_id']}",
                "audio_deep_link": segment_deep_link(str(h["segment_id"])),
                "markdown_citation": segment_markdown_citation(str(h["segment_id"]), h.get("absolute_start_at")),
            }
            for h in raw_hits
        ],
    }
