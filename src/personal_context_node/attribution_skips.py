# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Policy-approved short ambiguous speech: retain evidence without inventing a person."""
from datetime import datetime, timezone

from personal_context_node.config import AppConfig
from personal_context_node.storage.sqlite import connect, initialize

DEFAULT_POLICY = "short-ambiguous-v1-5pct-240s-8s"


def valid_skips(conn, session_id: str) -> dict[str, dict]:
    rows = conn.execute(
        """select d.* from segment_attribution_skips d join transcript_segments t using(segment_id)
        where d.session_id=? and t.session_id=d.session_id and t.is_active=1
          and d.source_text=t.text and d.start_ms=t.start_ms and d.end_ms=t.end_ms""",
        (session_id,),
    )
    return {r["segment_id"]: dict(r) for r in rows}


def accept_attribution_skips(
    *, config: AppConfig, session_id: str, segment_ids: list[str], reason: str,
    policy_id: str = DEFAULT_POLICY,
) -> dict:
    """Persist a bounded, authorized skip set. Caller must rule out coherent new speakers.

    No person/voiceprint is created. Existing explicit manual assignments are protected.
    Budgets apply cumulatively, so repeated small calls cannot bypass the session limit.
    """
    if not reason.strip():
        raise ValueError("skip reason is required")
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        rows = {r["segment_id"]: dict(r) for r in conn.execute(
            """select t.*,o.source as attribution_source from transcript_segments t
            left join segment_person_overrides o using(segment_id)
            where t.session_id=? and t.is_active=1""", (session_id,),
        )}
        requested = set(segment_ids)
        if not requested <= rows.keys():
            raise ValueError("skip segments must be active and belong to this session")
        selected = set(valid_skips(conn, session_id)) | requested
        if any(rows[s]["attribution_source"] in {"manual", "reviewed"} for s in selected):
            raise ValueError("cannot skip an explicit manual/reviewed identity")
        durations = {s: max(0, r["end_ms"]-r["start_ms"]) for s, r in rows.items()}
        if any(durations[s] > 8000 for s in selected):
            raise ValueError("ambiguous segment exceeds eight seconds")
        skipped_ms = sum(durations[s] for s in selected)
        total_ms = sum(durations.values())
        if skipped_ms > 240000 or skipped_ms > total_ms * .05:
            raise ValueError("ambiguous speech exceeds five percent or four minutes")
        now = datetime.now(timezone.utc).isoformat()
        for sid in requested:
            r = rows[sid]
            conn.execute(
                """insert into segment_attribution_skips values(?,?,?,?,?,?,?,?)
                on conflict(segment_id) do update set session_id=excluded.session_id,
                source_text=excluded.source_text,start_ms=excluded.start_ms,end_ms=excluded.end_ms,
                reason=excluded.reason,policy_id=excluded.policy_id,updated_at=excluded.updated_at""",
                (sid, session_id, r["text"], r["start_ms"], r["end_ms"], reason, policy_id, now),
            )
            conn.execute("delete from segment_person_overrides where segment_id=? and source!='manual'", (sid,))
        conn.commit()
        return {"skipped_segments": len(selected), "skipped_seconds": skipped_ms/1000,
                "speech_ratio": skipped_ms/max(total_ms, 1), "policy_id": policy_id}
    finally:
        conn.close()
