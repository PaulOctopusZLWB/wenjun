# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from personal_context_node.cli import app
from personal_context_node.config import AppConfig
from personal_context_node.context_priors.dingtalk import match_priors_for_window
from personal_context_node.context_priors.ics import parse_ics_events, sync_ics_calendar_priors
from personal_context_node.storage.sqlite import connect, initialize
from personal_context_node.web.app import create_app


def _sample_ics(day_str: str) -> str:
    ymd = day_str.replace("-", "")
    return "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//WenJun//CalendarTest//EN",
            "BEGIN:VEVENT",
            "UID:evt-active-001@example.com",
            f"DTSTART;TZID=Asia/Shanghai:{ymd}T100000",
            f"DTEND;TZID=Asia/Shanghai:{ymd}T110000",
            "SUMMARY:Q4 产品路线与客户交付",
            " 复盘会",
            "LOCATION:3F 会议室 A",
            'ORGANIZER;CN="林溪":mailto:linxi@example.com',
            'ATTENDEE;CN="沈青";PARTSTAT=ACCEPTED:mailto:shenqing@example.com',
            "ATTENDEE;PARTSTAT=TENTATIVE:mailto:guyuan@example.com",
            "STATUS:CONFIRMED",
            "END:VEVENT",
            "BEGIN:VEVENT",
            "UID:evt-cancelled-002@example.com",
            f"DTSTART;TZID=Asia/Shanghai:{ymd}T140000",
            f"DTEND;TZID=Asia/Shanghai:{ymd}T150000",
            "SUMMARY:已取消的同步会",
            "STATUS:CANCELLED",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )


def test_parse_ics_handles_unfolding_tzid_attendees_and_cancelled() -> None:
    events = parse_ics_events(_sample_ics("2026-12-17"), default_tz=timezone(timedelta(hours=8)))
    assert len(events) == 2

    active = events[0]
    assert active.external_id == "evt-active-001@example.com"
    assert active.title == "Q4 产品路线与客户交付复盘会"
    assert active.date_key == "2026-12-17"
    assert active.location == "3F 会议室 A"
    assert [a["name"] for a in active.attendees] == ["林溪", "沈青", "guyuan"]
    assert active.attendees[0]["response"] == "organizer"

    cancelled = events[1]
    assert cancelled.status == "cancelled"


def test_sync_ics_persists_priors_prunes_cancelled_and_matches_meeting_window(tmp_path: Path) -> None:
    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    ics_file = tmp_path / "calendar.ics"
    ics_file.write_text(_sample_ics(today), encoding="utf-8")

    cfg = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        ics_prior_paths=(ics_file,),
    )
    res = sync_ics_calendar_priors(
        config=cfg,
        default_tz=timezone(timedelta(hours=8)),
    )
    assert res["source"] == "ics_calendar"
    assert res["upserted"] == 1
    assert res["skipped_cancelled"] == 1
    assert res["errors"] == []

    # Verify match_priors_for_window reads ICS priors identically to DingTalk priors
    conn = connect(cfg.database_path)
    try:
        initialize(conn)
        conn.execute(
            "insert into persons (person_id, display_name, person_type, is_self, created_at, updated_at) "
            "values ('per_linxi', '林溪', 'contact', 0, '2026-12-17T00:00:00Z', '2026-12-17T00:00:00Z')"
        )
        conn.commit()
        matches = match_priors_for_window(
            conn,
            started_at=f"{today}T10:05:00+08:00",
            ended_at=f"{today}T10:50:00+08:00",
        )
    finally:
        conn.close()

    assert len(matches) == 1
    assert matches[0]["source"] == "ics_calendar"
    assert matches[0]["title"] == "Q4 产品路线与客户交付复盘会"
    assert matches[0]["matched_person_candidates"] == [{"person_id": "per_linxi", "display_name": "林溪"}]


def test_ics_sync_via_web_api_and_cli(tmp_path: Path) -> None:
    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    ics_text = _sample_ics(today)
    ics_file = tmp_path / "work.ics"
    ics_file.write_text(ics_text, encoding="utf-8")

    cfg = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    with TestClient(create_app(config=cfg)) as client:
        resp = client.post(
            "/api/context/priors/ics/sync",
            json={"inline_ics_text": ics_text, "days_back": 30, "days_ahead": 14},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["upserted"] == 1
    assert body["skipped_cancelled"] == 1

    runner = CliRunner()
    cli_res = runner.invoke(
        app,
        [
            "priors",
            "sync-ics",
            "--ics-path",
            str(ics_file),
            "--data-dir",
            str(tmp_path / "data2"),
            "--obsidian-vault",
            str(tmp_path / "vault2"),
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    cli_payload = json.loads(cli_res.output)
    assert cli_payload["upserted"] == 1
