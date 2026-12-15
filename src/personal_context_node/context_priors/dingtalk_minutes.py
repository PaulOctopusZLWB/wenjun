# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Read-only DingTalk AI Minutes fusion adapter (`dws minutes +list-all`).

Brings online DingTalk meeting records (title, time window, taskUuid) into `external_context_priors`
with `source='dingtalk_minutes'` so offline DJI Mic recordings and online DingTalk meetings merge
seamlessly onto the same `LogicalMeeting` timeline without ever fabricating speaker identities.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timedelta, timezone

from personal_context_node.config import AppConfig
from personal_context_node.context_priors.dingtalk import _find_dws_binary, _now, _parse_iso
from personal_context_node.storage.sqlite import connect, initialize


def _parse_epoch_or_iso(value: object) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts = ts / 1000.0
        return datetime.fromtimestamp(ts, tz=timezone(timedelta(hours=8)))
    raw = str(value).strip()
    if raw.isdigit():
        ts = float(raw)
        if ts > 1e12:
            ts = ts / 1000.0
        return datetime.fromtimestamp(ts, tz=timezone(timedelta(hours=8)))
    return _parse_iso(raw)


def _run_dws_minutes_list(*, limit: int = 30, timeout_seconds: float = 30.0) -> list[dict]:
    dws_bin = _find_dws_binary()
    if not dws_bin:
        raise RuntimeError("未检测到 dws CLI（钉钉插件），无法同步钉钉听记")
    cmd = [
        dws_bin,
        "minutes",
        "+list-all",
        "--limit",
        str(max(1, min(limit, 100))),
        "--format",
        "json",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_seconds)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise RuntimeError(f"dws minutes 同步失败 (exit {proc.returncode}): {detail}")
    raw = (proc.stdout or "").strip()
    if not raw:
        return []
    parsed = json.loads(raw)
    if isinstance(parsed, list):
        return [x for x in parsed if isinstance(x, dict)]
    if isinstance(parsed, dict):
        for key in ("items", "minutes", "records", "data", "result", "list"):
            val = parsed.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
            if isinstance(val, dict):
                for subkey in ("items", "minutes", "records", "list"):
                    sub = val.get(subkey)
                    if isinstance(sub, list):
                        return [x for x in sub if isinstance(x, dict)]
    return []


def sync_dingtalk_minutes_priors(
    *,
    config: AppConfig,
    limit: int = 30,
    fetcher=None,
) -> dict[str, object]:
    """Pull read-only DingTalk AI Minutes metadata into `external_context_priors` (`source='dingtalk_minutes'`)."""
    fetch_fn = fetcher or (lambda lim: _run_dws_minutes_list(limit=lim))
    records = fetch_fn(limit)
    synced_at = _now()
    upserted = 0
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        for rec in records:
            task_uuid = str(
                rec.get("taskUuid") or rec.get("task_uuid") or rec.get("uuid") or rec.get("id") or ""
            ).strip()
            title = str(rec.get("title") or rec.get("subject") or rec.get("name") or "").strip()
            if not title:
                continue
            start_dt = _parse_epoch_or_iso(
                rec.get("startTime") or rec.get("start_time") or rec.get("createTime") or rec.get("createdAt")
            )
            if start_dt is None:
                continue
            end_dt = _parse_epoch_or_iso(rec.get("endTime") or rec.get("end_time"))
            if end_dt is None or end_dt <= start_dt:
                dur_ms = int(rec.get("duration") or rec.get("durationMs") or 0)
                if dur_ms > 0:
                    # Some APIs return duration in seconds (< 86400), others in ms
                    secs = dur_ms / 1000.0 if dur_ms > 86400 else float(dur_ms)
                    end_dt = start_dt + timedelta(seconds=max(60.0, secs))
                else:
                    end_dt = start_dt + timedelta(minutes=30)

            ext_id = task_uuid or hashlib.sha1(f"{title}|{start_dt.isoformat()}".encode("utf-8")).hexdigest()[:16]
            prior_id = f"dtmin_{hashlib.sha1(ext_id.encode('utf-8')).hexdigest()[:16]}"
            attendees = []
            creator = rec.get("creatorName") or rec.get("ownerName") or rec.get("creator")
            if isinstance(creator, str) and creator.strip():
                attendees.append({"name": creator.strip(), "response": "creator"})
            elif isinstance(creator, dict):
                cname = str(creator.get("name") or creator.get("nick") or "").strip()
                if cname:
                    attendees.append({"name": cname, "response": "creator"})

            conn.execute(
                """
                insert into external_context_priors (
                  prior_id, source, external_id, date_key, started_at, ended_at,
                  title, attendees_json, metadata_json, synced_at
                ) values (?, 'dingtalk_minutes', ?, ?, ?, ?, ?, ?, ?, ?)
                on conflict(source, external_id) do update set
                  date_key = excluded.date_key,
                  started_at = excluded.started_at,
                  ended_at = excluded.ended_at,
                  title = excluded.title,
                  attendees_json = excluded.attendees_json,
                  metadata_json = excluded.metadata_json,
                  synced_at = excluded.synced_at
                """,
                (
                    prior_id,
                    ext_id,
                    start_dt.strftime("%Y-%m-%d"),
                    start_dt.isoformat(),
                    end_dt.isoformat(),
                    title,
                    json.dumps(attendees, ensure_ascii=False),
                    json.dumps(rec, ensure_ascii=False),
                    synced_at,
                ),
            )
            upserted += 1
        conn.commit()
        total = conn.execute(
            "select count(*) from external_context_priors where source = 'dingtalk_minutes'"
        ).fetchone()[0]
        return {
            "source": "dingtalk_minutes",
            "fetched": len(records),
            "upserted": upserted,
            "total_minutes_priors": int(total),
            "synced_at": synced_at,
        }
    finally:
        conn.close()
