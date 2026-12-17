# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Domain port for read-only external calendar prior adapters (ICS, CalDAV, DingTalk, etc.).

Strict evidence invariant:
  - Calendar priors provide READ-ONLY context hints (suggested meeting title, scheduled window,
    and invited attendee names) to aid meeting splitting and narrow candidate speakers.
  - A calendar invite NEVER establishes physical attendance and NEVER modifies voiceprints.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class CalendarPriorEvent:
    external_id: str
    title: str
    started_at: str
    ended_at: str
    date_key: str
    status: str = "confirmed"
    attendees: tuple[dict[str, str], ...] = ()
    location: str | None = None
    metadata: dict[str, object] = field(default_factory=dict)


class CalendarPriorPort(Protocol):
    source_name: str

    def fetch_events(self, *, start_dt: datetime, end_dt: datetime) -> list[CalendarPriorEvent]:
        """Return read-only calendar events overlapping [start_dt, end_dt]."""
        ...
