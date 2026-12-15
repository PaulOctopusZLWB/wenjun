# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Read-only DingTalk calendar & minutes prior adapter (`dws calendar`).

Strict evidence contract:
  - Calendar events provide READ-ONLY priors: suggested titles, scheduled windows,
    and invitee names to help split continuous recordings and narrow candidate speakers.
  - A calendar invite NEVER establishes real attendance, NEVER writes `session_participants`
    or `meeting_participants`, and NEVER enrolls or modifies local voiceprints.
  - If `dws` is unavailable or unauthenticated, sync degrades gracefully with a clear error.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from personal_context_node.config import AppConfig
from personal_context_node.storage.sqlite import connect, fetch_all, initialize


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_cancelled_status(status: object) -> bool:
    return str(status or "").strip().lower() in {"cancelled", "canceled"}


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = str(value).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
        return dt
    except ValueError:
        return None


def _extract_event_time(field: object) -> str | None:
    if isinstance(field, str):
        return field
    if isinstance(field, dict):
        return str(field.get("dateTime") or field.get("date") or "") or None
    return None


def _extract_attendees(raw_event: dict) -> list[dict[str, str]]:
    attendees = []
    seen: set[str] = set()
    for item in raw_event.get("attendees") or []:
        if isinstance(item, str):
            name = item.strip()
            if name and name not in seen:
                seen.add(name)
                attendees.append({"name": name, "response": ""})
        elif isinstance(item, dict):
            name = str(item.get("displayName") or item.get("name") or item.get("nick") or "").strip()
            if name and name not in seen:
                seen.add(name)
                attendees.append(
                    {
                        "name": name,
                        "response": str(item.get("responseStatus") or item.get("status") or ""),
                    }
                )
    organizer = raw_event.get("organizer")
    if isinstance(organizer, dict):
        org_name = str(organizer.get("displayName") or organizer.get("name") or "").strip()
        if org_name and org_name not in seen:
            attendees.insert(0, {"name": org_name, "response": "organizer"})
    return attendees


def _find_dws_binary() -> str | None:
    found = shutil.which("dws")
    if found:
        return found
    for candidate in (
        Path.home() / ".local" / "bin" / "dws",
        Path("/opt/homebrew/bin/dws"),
        Path("/usr/local/bin/dws"),
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def _run_dws_calendar_list(start_iso: str, end_iso: str, *, timeout_seconds: float = 30.0) -> list[dict]:
    dws_bin = _find_dws_binary()
    if not dws_bin:
        raise RuntimeError("未检测到 dws CLI（钉钉插件），无法同步钉钉日程先验")
    cmd = [
        dws_bin,
        "calendar",
        "event",
        "list",
        "--start",
        start_iso,
        "--end",
        end_iso,
        "--format",
        "json",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_seconds)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise RuntimeError(f"dws calendar 同步失败 (exit {proc.returncode}): {detail}")
    raw = proc.stdout.strip()
    if not raw:
        return []
    parsed = json.loads(raw)
    if isinstance(parsed, list):
        return [x for x in parsed if isinstance(x, dict)]
    if isinstance(parsed, dict):
        for key in ("events", "items", "data", "result"):
            val = parsed.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
            if isinstance(val, dict):
                for subkey in ("events", "items", "list"):
                    sub = val.get(subkey)
                    if isinstance(sub, list):
                        return [x for x in sub if isinstance(x, dict)]
    return []


def sync_dingtalk_calendar_priors(
    *,
    config: AppConfig,
    days_back: int = 14,
    start_date: str | None = None,
    end_date: str | None = None,
    fetcher=None,
) -> dict[str, object]:
    """Pull read-only DingTalk calendar events into `external_context_priors`."""
    tz_cn = timezone(timedelta(hours=8))
    now_dt = datetime.now(tz_cn)
    if start_date:
        start_dt = _parse_iso(start_date) or (now_dt - timedelta(days=days_back))
    else:
        start_dt = (now_dt - timedelta(days=days_back)).replace(hour=0, minute=0, second=0, microsecond=0)
    if end_date:
        end_dt = _parse_iso(end_date) or now_dt
    else:
        end_dt = (now_dt + timedelta(days=1)).replace(hour=23, minute=59, second=59, microsecond=0)

    fetch_fn = fetcher or _run_dws_calendar_list
    events = fetch_fn(start_dt.isoformat(), end_dt.isoformat())
    synced_at = _now()
    upserted = 0
    skipped_cancelled = 0
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        for ev in events:
            ext_id = str(ev.get("id") or ev.get("eventId") or ev.get("event_id") or "").strip()
            title = str(ev.get("summary") or ev.get("title") or "").strip()
            start_str = _extract_event_time(ev.get("start") or ev.get("startTime"))
            end_str = _extract_event_time(ev.get("end") or ev.get("endTime"))
            if not ext_id:
                continue
            # Never store or keep cancelled DingTalk meetings as active calendar priors.
            if _is_cancelled_status(ev.get("status")):
                conn.execute(
                    "delete from external_context_priors where source = 'dingtalk_calendar' and external_id = ?",
                    (ext_id,),
                )
                skipped_cancelled += 1
                continue
            if not title or not start_str or not end_str:
                continue
            dt_s = _parse_iso(start_str)
            date_key = dt_s.strftime("%Y-%m-%d") if dt_s else start_str[:10]
            attendees = _extract_attendees(ev)
            meta = {
                "location": ev.get("location"),
                "status": ev.get("status"),
                "online_meeting_info": ev.get("onlineMeetingInfo"),
            }
            conn.execute(
                """
                insert into external_context_priors (
                  prior_id, source, external_id, date_key, title, started_at, ended_at,
                  attendees_json, transcript_json, metadata_json, synced_at
                ) values (?, 'dingtalk_calendar', ?, ?, ?, ?, ?, ?, null, ?, ?)
                on conflict(source, external_id) do update set
                  date_key = excluded.date_key,
                  title = excluded.title,
                  started_at = excluded.started_at,
                  ended_at = excluded.ended_at,
                  attendees_json = excluded.attendees_json,
                  metadata_json = excluded.metadata_json,
                  synced_at = excluded.synced_at
                """,
                (
                    f"prior_{uuid4().hex}",
                    ext_id,
                    date_key,
                    title,
                    start_str,
                    end_str,
                    json.dumps(attendees, ensure_ascii=False),
                    json.dumps(meta, ensure_ascii=False),
                    synced_at,
                ),
            )
            upserted += 1
        conn.commit()
        total = conn.execute("select count(*) from external_context_priors").fetchone()[0]
        return {
            "source": "dingtalk_calendar",
            "fetched": len(events),
            "upserted": upserted,
            "skipped_cancelled": skipped_cancelled,
            "total_priors": int(total),
            "range": {"start": start_dt.isoformat(), "end": end_dt.isoformat()},
            "synced_at": synced_at,
        }
    finally:
        conn.close()


def match_priors_for_window(
    conn,
    *,
    started_at: str | None,
    ended_at: str | None,
    pad_minutes: int = 15,
) -> list[dict[str, object]]:
    """Find external calendar/minutes priors overlapping [started_at - pad, ended_at + pad]
    and map attendee names (read-only) to local `persons` candidates."""
    dt_start = _parse_iso(started_at)
    dt_end = _parse_iso(ended_at)
    if dt_start is None or dt_end is None:
        return []
    win_start = dt_start - timedelta(minutes=pad_minutes)
    win_end = dt_end + timedelta(minutes=pad_minutes)
    dates = sorted({win_start.strftime("%Y-%m-%d"), dt_start.strftime("%Y-%m-%d"), dt_end.strftime("%Y-%m-%d")})
    placeholders = ",".join("?" for _ in dates)
    try:
        rows = fetch_all(
            conn,
            f"select * from external_context_priors where date_key in ({placeholders}) order by started_at",
            tuple(dates),
        )
    except Exception:
        return []
    if not rows:
        return []

    person_by_name = {
        str(r["display_name"]).strip(): {"person_id": str(r["person_id"]), "display_name": str(r["display_name"])}
        for r in fetch_all(conn, "select person_id, display_name from persons where person_type in ('contact', 'self')")
    }
    matches: list[dict[str, object]] = []
    for row in rows:
        try:
            meta = json.loads(row["metadata_json"] or "{}")
        except Exception:
            meta = {}
        if isinstance(meta, dict) and _is_cancelled_status(meta.get("status")):
            continue
        ev_start = _parse_iso(row["started_at"])
        ev_end = _parse_iso(row["ended_at"])
        if ev_start is None or ev_end is None:
            continue
        if ev_end < win_start or ev_start > win_end:
            continue
        overlap_start = max(dt_start, ev_start)
        overlap_end = min(dt_end, ev_end)
        overlap_seconds = (overlap_end - overlap_start).total_seconds()
        if overlap_seconds <= 0:
            continue
        overlap_minutes = max(1, int(round(overlap_seconds / 60.0)))
        attendees = json.loads(row["attendees_json"] or "[]")
        matched_people = []
        for att in attendees:
            name = str(att.get("name") or "").strip()
            hit = person_by_name.get(name)
            if hit:
                matched_people.append(hit)
        matches.append(
            {
                "prior_id": row["prior_id"],
                "source": row["source"],
                "title": row["title"],
                "started_at": row["started_at"],
                "ended_at": row["ended_at"],
                "overlap_minutes": overlap_minutes,
                "attendees": attendees,
                "matched_person_candidates": matched_people,
                "synced_at": row["synced_at"],
            }
        )
    matches.sort(key=lambda item: (-int(item["overlap_minutes"]), str(item["started_at"])))
    return matches
