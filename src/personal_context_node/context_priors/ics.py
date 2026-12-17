# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Zero-dependency RFC 5545 (.ics / iCalendar / CalDAV feed) read-only calendar prior adapter.

Works with local `.ics` files, directories of `.ics` exports, and HTTPS/HTTP iCalendar feeds
(Google Calendar secret iCal URL, Apple iCloud Calendar, Outlook, Nextcloud, Feishu/Lark export).
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Callable
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from personal_context_node.config import AppConfig
from personal_context_node.core.ports.calendar_prior import CalendarPriorEvent
from personal_context_node.storage.sqlite import connect, initialize

_DURATION_RE = re.compile(
    r"^(?P<sign>[+-])?P(?:(?P<weeks>\d+)W|(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _local_tz() -> tzinfo:
    return datetime.now().astimezone().tzinfo or timezone.utc


def _unfold_ics_lines(ics_text: str) -> list[str]:
    """RFC 5545 §3.1 line unfolding: CRLF/LF followed by a single space or horizontal tab."""
    raw_lines = ics_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    unfolded: list[str] = []
    for line in raw_lines:
        if line.startswith((" ", "\t")) and unfolded:
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)
    return unfolded


def _unescape_ics_text(value: str) -> str:
    return (
        value.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
        .strip()
    )


def _split_prop_and_value(line: str) -> tuple[str, dict[str, str], str] | None:
    """Split `NAME;PARAM=VAL;CN="Alice":VALUE` safely respecting quoted parameter values."""
    in_quotes = False
    colon_idx = -1
    for i, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ":" and not in_quotes:
            colon_idx = i
            break
    if colon_idx <= 0:
        return None
    head = line[:colon_idx]
    value = line[colon_idx + 1 :]

    # Split head on `;` outside quotes
    parts: list[str] = []
    buf: list[str] = []
    in_quotes = False
    for ch in head:
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
        elif ch == ";" and not in_quotes:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))

    prop_name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for raw_param in parts[1:]:
        if "=" in raw_param:
            k, v = raw_param.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return prop_name, params, value


def _resolve_tz(tzid: str | None, fallback_tz: tzinfo) -> tzinfo:
    if not tzid:
        return fallback_tz
    cleaned = tzid.strip().strip('"')
    aliases = {
        "China Standard Time": "Asia/Shanghai",
        "Pacific Standard Time": "America/Los_Angeles",
        "Eastern Standard Time": "America/New_York",
        "UTC": "UTC",
        "GMT": "UTC",
    }
    key = aliases.get(cleaned, cleaned)
    try:
        return ZoneInfo(key)
    except ZoneInfoNotFoundError:
        return fallback_tz


def _parse_ics_datetime(value: str, params: dict[str, str], fallback_tz: tzinfo) -> datetime | None:
    raw = value.strip()
    if not raw:
        return None
    if params.get("VALUE", "").upper() == "DATE" or (len(raw) == 8 and raw.isdigit()):
        try:
            d = date(int(raw[0:4]), int(raw[4:6]), int(raw[6:8]))
            return datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=fallback_tz)
        except ValueError:
            return None

    is_utc = raw.endswith("Z")
    core = raw[:-1] if is_utc else raw
    if "T" in core and len(core) >= 15:
        try:
            dt = datetime.strptime(core[:15], "%Y%m%dT%H%M%S")
        except ValueError:
            return None
        tz = timezone.utc if is_utc else _resolve_tz(params.get("TZID"), fallback_tz)
        return dt.replace(tzinfo=tz)
    return None


def _parse_ics_duration(raw: str) -> timedelta | None:
    m = _DURATION_RE.match(raw.strip().upper())
    if not m:
        return None
    sign = -1 if m.group("sign") == "-" else 1
    delta = timedelta(
        weeks=int(m.group("weeks") or 0),
        days=int(m.group("days") or 0),
        hours=int(m.group("hours") or 0),
        minutes=int(m.group("minutes") or 0),
        seconds=int(m.group("seconds") or 0),
    )
    return delta * sign


def _attendee_name(params: dict[str, str], value: str) -> str:
    cn = _unescape_ics_text(params.get("CN", ""))
    if cn:
        return cn
    cleaned = value.strip()
    if cleaned.lower().startswith("mailto:"):
        cleaned = cleaned[7:]
    if "@" in cleaned:
        return cleaned.split("@", 1)[0].strip()
    return cleaned


def parse_ics_events(ics_text: str, *, default_tz: tzinfo | None = None) -> list[CalendarPriorEvent]:
    """Parse RFC 5545 VEVENT entries from iCalendar text into normalized read-only priors."""
    tz = default_tz or _local_tz()
    lines = _unfold_ics_lines(ics_text)
    events: list[CalendarPriorEvent] = []

    in_event = False
    uid = ""
    summary = ""
    status = "confirmed"
    location: str | None = None
    start_dt: datetime | None = None
    end_dt: datetime | None = None
    duration: timedelta | None = None
    attendees: list[dict[str, str]] = []
    seen_attendees: set[str] = set()

    def _reset() -> None:
        nonlocal uid, summary, status, location, start_dt, end_dt, duration, attendees, seen_attendees
        uid = ""
        summary = ""
        status = "confirmed"
        location = None
        start_dt = None
        end_dt = None
        duration = None
        attendees = []
        seen_attendees = set()

    for line in lines:
        upper = line.strip().upper()
        if upper == "BEGIN:VEVENT":
            in_event = True
            _reset()
            continue
        if upper == "END:VEVENT":
            if in_event and start_dt is not None:
                resolved_end = end_dt or (start_dt + duration if duration else start_dt + timedelta(hours=1))
                if resolved_end <= start_dt:
                    resolved_end = start_dt + timedelta(minutes=30)
                ext_id = uid or f"ics:{start_dt.isoformat()}:{summary}"
                local_start = start_dt.astimezone(tz)
                local_end = resolved_end.astimezone(tz)
                events.append(
                    CalendarPriorEvent(
                        external_id=ext_id,
                        title=summary,
                        started_at=local_start.isoformat(),
                        ended_at=local_end.isoformat(),
                        date_key=local_start.strftime("%Y-%m-%d"),
                        status=status.lower(),
                        attendees=tuple(attendees),
                        location=location,
                        metadata={"location": location, "status": status.lower()},
                    )
                )
            in_event = False
            continue
        if not in_event:
            continue

        parsed = _split_prop_and_value(line)
        if parsed is None:
            continue
        prop, params, val = parsed
        if prop == "UID":
            uid = val.strip()
        elif prop == "SUMMARY":
            summary = _unescape_ics_text(val)
        elif prop == "STATUS":
            status = val.strip().lower() or "confirmed"
        elif prop == "LOCATION":
            location = _unescape_ics_text(val) or None
        elif prop == "DTSTART":
            start_dt = _parse_ics_datetime(val, params, tz)
        elif prop == "DTEND":
            end_dt = _parse_ics_datetime(val, params, tz)
        elif prop == "DURATION":
            duration = _parse_ics_duration(val)
        elif prop in {"ATTENDEE", "ORGANIZER"}:
            name = _attendee_name(params, val)
            if name and name not in seen_attendees:
                seen_attendees.add(name)
                role = "organizer" if prop == "ORGANIZER" else params.get("PARTSTAT", "").lower()
                item = {"name": name, "response": role}
                if prop == "ORGANIZER":
                    attendees.insert(0, item)
                else:
                    attendees.append(item)

    return events


def _fetch_ics_url(url: str, *, timeout_seconds: float = 20.0) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "WenJun-CalendarPrior/0.1 (+https://github.com/PaulOctopusZLWB/wenjun)"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"ICS feed HTTP {exc.code}: {url}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"ICS feed network error ({url}): {exc.reason}") from exc
    return raw.decode("utf-8", errors="replace")


def sync_ics_calendar_priors(
    *,
    config: AppConfig,
    ics_paths: list[Path] | None = None,
    ics_urls: list[str] | None = None,
    inline_ics_text: str | None = None,
    days_back: int = 30,
    days_ahead: int = 14,
    url_fetcher: Callable[[str], str] | None = None,
    default_tz: tzinfo | None = None,
) -> dict[str, object]:
    """Import read-only calendar priors from local .ics files, remote ICS/CalDAV URLs, or inline ICS text."""
    tz = default_tz or _local_tz()
    now_dt = datetime.now(tz)
    win_start = now_dt - timedelta(days=days_back)
    win_end = now_dt + timedelta(days=days_ahead)

    paths = list(ics_paths) if ics_paths is not None else list(config.ics_prior_paths)
    urls = list(ics_urls) if ics_urls is not None else list(config.ics_prior_urls)
    fetcher = url_fetcher or _fetch_ics_url

    collected: list[CalendarPriorEvent] = []
    sources_loaded: list[str] = []
    errors: list[str] = []

    if inline_ics_text and inline_ics_text.strip():
        collected.extend(parse_ics_events(inline_ics_text, default_tz=tz))
        sources_loaded.append("inline_ics")

    for raw_path in paths:
        p = Path(raw_path).expanduser()
        targets = sorted(p.glob("*.ics")) if p.is_dir() else ([p] if p.is_file() else [])
        if not targets:
            errors.append(f"未找到 ICS 文件或目录: {p}")
            continue
        for f in targets:
            try:
                collected.extend(parse_ics_events(f.read_text(encoding="utf-8", errors="replace"), default_tz=tz))
                sources_loaded.append(str(f))
            except OSError as exc:
                errors.append(f"读取失败 {f}: {exc}")

    for url in urls:
        cleaned_url = str(url).strip()
        if not cleaned_url:
            continue
        try:
            text = fetcher(cleaned_url)
            collected.extend(parse_ics_events(text, default_tz=tz))
            sources_loaded.append(cleaned_url)
        except Exception as exc:
            errors.append(str(exc))

    synced_at = _now_utc_iso()
    upserted = 0
    skipped_cancelled = 0
    skipped_out_of_window = 0

    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        for ev in collected:
            if ev.status in {"cancelled", "canceled"}:
                conn.execute(
                    "delete from external_context_priors where source = 'ics_calendar' and external_id = ?",
                    (ev.external_id,),
                )
                skipped_cancelled += 1
                continue
            if not ev.title:
                continue
            try:
                ev_start = datetime.fromisoformat(ev.started_at)
                ev_end = datetime.fromisoformat(ev.ended_at)
            except ValueError:
                continue
            if days_back >= 0 and days_ahead >= 0 and (ev_end < win_start or ev_start > win_end):
                skipped_out_of_window += 1
                continue

            conn.execute(
                """
                insert into external_context_priors (
                  prior_id, source, external_id, date_key, title, started_at, ended_at,
                  attendees_json, transcript_json, metadata_json, synced_at
                ) values (?, 'ics_calendar', ?, ?, ?, ?, ?, ?, null, ?, ?)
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
                    ev.external_id,
                    ev.date_key,
                    ev.title,
                    ev.started_at,
                    ev.ended_at,
                    json.dumps(list(ev.attendees), ensure_ascii=False),
                    json.dumps(ev.metadata, ensure_ascii=False),
                    synced_at,
                ),
            )
            upserted += 1
        conn.commit()
        total = int(conn.execute("select count(*) from external_context_priors").fetchone()[0])
        return {
            "source": "ics_calendar",
            "sources_loaded": sources_loaded,
            "fetched": len(collected),
            "upserted": upserted,
            "skipped_cancelled": skipped_cancelled,
            "skipped_out_of_window": skipped_out_of_window,
            "errors": errors,
            "total_priors": total,
            "synced_at": synced_at,
        }
    finally:
        conn.close()
