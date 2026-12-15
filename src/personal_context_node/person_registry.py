# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Person Registry, SCD Type 2 Role History, Delta Ledger, Co-occurrence & Audit Services.

SQLite (`person_profiles`, `person_role_history`, `person_delta_ledger`) is the single source
of truth for organization hard attributes and temporal role changes. All Obsidian updates are
projected deterministically downstream via `person_obsidian_sync.py` + `obsidian_deposit_gate.py`.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import unicodedata
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from itertools import combinations
from pathlib import Path
from typing import Any
from uuid import uuid4

from personal_context_node.config import AppConfig
from personal_context_node.obsidian_bridge import extract_obsidian_glossary, parse_frontmatter
from personal_context_node.storage.sqlite import connect, fetch_all, initialize

VALID_SCOPES = frozenset(
    {"work", "external_customer", "partner", "course", "private", "placeholder", "unclassified"}
)
VALID_GRANULARITIES = frozenset({"individual", "group"})
VALID_TIERS = frozenset({"roster", "active", "dormant", "excluded"})
VALID_CHANGE_REASONS = frozenset(
    {"initial", "promotion", "transfer", "reorg", "correction", "dingtalk_sync"}
)
VALID_ROLE_SOURCES = frozenset({"manual", "obsidian_seed", "dingtalk_prior", "meeting_evidence"})
VALID_DELTA_STATUSES = frozenset({"pending", "merged", "skipped", "stub_only"})

PROMOTION_MIN_FINALIZED_MEETINGS = 3
_CN_TZ = timezone(timedelta(hours=8))
_PER_ID_RE = re.compile(r"\bper_[0-9a-f]{32}\b")
_SES_ID_RE = re.compile(r"\bses_[0-9a-f]{30,32}\b")
_MEETING_ID_RE = re.compile(r"\bmeeting_(?:auto_)?[0-9a-f]{16,32}\b")
_WIKILINK_RE = re.compile(r"\[\[([^\]\|#]+)(?:#[^\]\|]*)?(?:\|[^\]]*)?\]\]")

_PLACEHOLDER_PATTERNS = (
    re.compile(r"^客户\s*\d+$"),
    re.compile(r"^访客\s*\d+$"),
    re.compile(r"^未知(?:人物|发言人)\s*\d*$"),
    re.compile(r"(?:领导|参会人员|专家|架构|本体论)$"),
)

# Common CJK homophone / ASR confusion groups for suspected duplicate detection (read-only audit only; never auto-merge).
_HOMOPHONE_CHAR_SETS = (
    frozenset("帆凡翻烦方芳防访"),
    frozenset("伊一依衣医"),
    frozenset("俊骏峻郡"),
    frozenset("滔涛陶"),
    frozenset("博柏伯"),
    frozenset("文闻雯"),
    frozenset("越跃悦"),
    frozenset("扬洋杨"),
    frozenset("春纯唇"),
    frozenset("杰捷洁"),
    frozenset("伟纬韦炜"),
    frozenset("峰锋烽"),
    frozenset("李理里"),
    frozenset("张章"),
    frozenset("王汪"),
    frozenset("陈程"),
    frozenset("徐许"),
    frozenset("胡吴"),
)


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today_cn() -> str:
    return datetime.now(_CN_TZ).strftime("%Y-%m-%d")


def _validate_iso_date(value: str, *, field_name: str = "date") -> str:
    cleaned = str(value or "").strip()[:10]
    try:
        date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"{field_name} 必须是 YYYY-MM-DD 格式: {value}") from exc
    return cleaned


def _dedupe_strs(items: list[str] | tuple[str, ...] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items or ():
        val = str(raw or "").strip()
        if not val or val in seen:
            continue
        seen.add(val)
        out.append(val)
    return out


def _normalize_key(text: str) -> str:
    return unicodedata.normalize("NFKC", str(text or "").strip()).strip().casefold()


def _ensure_profile_row(conn, person_id: str, *, now: str | None = None) -> dict[str, Any]:
    existing = conn.execute("select * from person_profiles where person_id = ?", (person_id,)).fetchone()
    if existing is not None:
        return dict(existing)
    ts = now or _now_utc()
    conn.execute(
        """
        insert into person_profiles (
          person_id, scope, entity_granularity, profile_tier, pinned_active,
          employee_id, aliases_json, projects_json, merged_into_person_id,
          obsidian_card_path, notes, created_at, updated_at
        ) values (?, 'unclassified', 'individual', 'roster', 0, '', '[]', '[]', null, '', '', ?, ?)
        """,
        (person_id, ts, ts),
    )
    row = conn.execute("select * from person_profiles where person_id = ?", (person_id,)).fetchone()
    return dict(row)


def _resolve_person_row(conn, person_id_or_name: str) -> dict[str, Any]:
    key = str(person_id_or_name or "").strip()
    if not key:
        raise ValueError("person_id_or_name 不能为空")
    row = conn.execute(
        "select person_id, display_name, person_type, is_self, created_at, updated_at from persons where person_id = ?",
        (key,),
    ).fetchone()
    if row is not None:
        return dict(row)
    row = conn.execute(
        "select person_id, display_name, person_type, is_self, created_at, updated_at from persons where display_name = ?",
        (key,),
    ).fetchone()
    if row is not None:
        return dict(row)
    norm_key = _normalize_key(key)
    all_persons = fetch_all(
        conn,
        "select person_id, display_name, person_type, is_self, created_at, updated_at from persons",
    )
    for r in all_persons:
        if _normalize_key(r["display_name"]) == norm_key:
            return r
    # Fallback: check unique alias match in person_profiles
    alias_hits: list[dict[str, Any]] = []
    for pr in fetch_all(
        conn,
        """
        select p.person_id, p.display_name, p.person_type, p.is_self, p.created_at, p.updated_at, pp.aliases_json
        from persons p
        join person_profiles pp on pp.person_id = p.person_id
        """,
    ):
        try:
            aliases = json.loads(pr["aliases_json"] or "[]")
        except json.JSONDecodeError:
            aliases = []
        if any(_normalize_key(a) == norm_key for a in aliases):
            alias_hits.append(pr)
    if len(alias_hits) == 1:
        return alias_hits[0]
    if len(alias_hits) > 1:
        raise ValueError(f"别名 '{person_id_or_name}' 匹配到多个人物，请使用 person_id")
    raise ValueError(f"person not found: {person_id_or_name}")


def resolve_canonical_person_id(conn, person_id: str) -> str:
    """Follow `merged_into_person_id` chain safely with cycle protection."""
    cursor = str(person_id)
    visited: set[str] = set()
    while cursor and cursor not in visited:
        visited.add(cursor)
        row = conn.execute(
            "select merged_into_person_id from person_profiles where person_id = ?",
            (cursor,),
        ).fetchone()
        if row is None or not row["merged_into_person_id"]:
            break
        cursor = str(row["merged_into_person_id"])
    return cursor


def _format_role_row(row: dict[str, Any] | Any) -> dict[str, object]:
    d = dict(row)
    return {
        "role_history_id": str(d["role_history_id"]),
        "person_id": str(d["person_id"]),
        "org": str(d["org"] or ""),
        "role_title": str(d["role_title"] or ""),
        "manager_person_id": d["manager_person_id"],
        "manager_name": str(d["manager_name"] or ""),
        "valid_from": str(d["valid_from"]),
        "valid_to": d["valid_to"],
        "is_current": d["valid_to"] is None,
        "change_reason": str(d["change_reason"]),
        "source": str(d["source"]),
        "evidence_ref": str(d["evidence_ref"] or ""),
        "created_at": str(d["created_at"]),
        "updated_at": str(d["updated_at"]),
    }


def _format_profile_row(person_row: dict[str, Any], profile_row: dict[str, Any] | None) -> dict[str, object]:
    prof = profile_row or {}
    try:
        aliases = json.loads(prof.get("aliases_json") or "[]")
    except json.JSONDecodeError:
        aliases = []
    try:
        projects = json.loads(prof.get("projects_json") or "[]")
    except json.JSONDecodeError:
        projects = []
    return {
        "person_id": str(person_row["person_id"]),
        "display_name": str(person_row["display_name"]),
        "person_type": str(person_row["person_type"]),
        "is_self": bool(person_row.get("is_self")),
        "scope": str(prof.get("scope") or "unclassified"),
        "entity_granularity": str(prof.get("entity_granularity") or "individual"),
        "profile_tier": str(prof.get("profile_tier") or "roster"),
        "pinned_active": bool(prof.get("pinned_active")),
        "employee_id": str(prof.get("employee_id") or ""),
        "aliases": _dedupe_strs(aliases),
        "projects": _dedupe_strs(projects),
        "merged_into_person_id": prof.get("merged_into_person_id"),
        "obsidian_card_path": str(prof.get("obsidian_card_path") or ""),
        "notes": str(prof.get("notes") or ""),
        "created_at": str(prof.get("created_at") or person_row.get("created_at") or ""),
        "updated_at": str(prof.get("updated_at") or person_row.get("updated_at") or ""),
    }


def upsert_person_profile(
    *,
    config: AppConfig,
    person_id_or_name: str,
    scope: str | None = None,
    entity_granularity: str | None = None,
    profile_tier: str | None = None,
    pinned_active: bool | None = None,
    employee_id: str | None = None,
    aliases: list[str] | None = None,
    add_aliases: list[str] | None = None,
    projects: list[str] | None = None,
    obsidian_card_path: str | None = None,
    notes: str | None = None,
) -> dict[str, object]:
    """Create or update a `person_profiles` record for an existing `persons` row."""
    if scope is not None and scope not in VALID_SCOPES:
        raise ValueError(f"无效 scope: {scope}（允许: {sorted(VALID_SCOPES)}）")
    if entity_granularity is not None and entity_granularity not in VALID_GRANULARITIES:
        raise ValueError(f"无效 entity_granularity: {entity_granularity}")
    if profile_tier is not None and profile_tier not in VALID_TIERS:
        raise ValueError(f"无效 profile_tier: {profile_tier}")

    now = _now_utc()
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        person = _resolve_person_row(conn, person_id_or_name)
        pid = str(person["person_id"])
        prof = _ensure_profile_row(conn, pid, now=now)

        next_scope = scope if scope is not None else prof["scope"]
        next_gran = entity_granularity if entity_granularity is not None else prof["entity_granularity"]
        next_tier = profile_tier if profile_tier is not None else prof["profile_tier"]
        next_pinned = int(bool(pinned_active)) if pinned_active is not None else int(prof["pinned_active"])
        next_emp_id = str(employee_id).strip() if employee_id is not None else str(prof["employee_id"] or "")
        next_card_path = (
            str(obsidian_card_path).strip().replace("\\", "/")
            if obsidian_card_path is not None
            else str(prof["obsidian_card_path"] or "")
        )
        next_notes = str(notes).strip() if notes is not None else str(prof["notes"] or "")

        cur_aliases = json.loads(prof["aliases_json"] or "[]")
        if aliases is not None:
            next_aliases = _dedupe_strs(aliases)
        else:
            next_aliases = _dedupe_strs(cur_aliases)
        if add_aliases:
            next_aliases = _dedupe_strs([*next_aliases, *add_aliases])

        cur_projects = json.loads(prof["projects_json"] or "[]")
        next_projects = _dedupe_strs(projects) if projects is not None else _dedupe_strs(cur_projects)

        conn.execute(
            """
            update person_profiles
            set scope = ?, entity_granularity = ?, profile_tier = ?, pinned_active = ?,
                employee_id = ?, aliases_json = ?, projects_json = ?,
                obsidian_card_path = ?, notes = ?, updated_at = ?
            where person_id = ?
            """,
            (
                next_scope,
                next_gran,
                next_tier,
                next_pinned,
                next_emp_id,
                json.dumps(next_aliases, ensure_ascii=False),
                json.dumps(next_projects, ensure_ascii=False),
                next_card_path,
                next_notes,
                now,
                pid,
            ),
        )
        conn.commit()
        updated_prof = dict(conn.execute("select * from person_profiles where person_id = ?", (pid,)).fetchone())
        return _format_profile_row(person, updated_prof)
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_person_profile(*, config: AppConfig, person_id_or_name: str) -> dict[str, object]:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        person = _resolve_person_row(conn, person_id_or_name)
        pid = str(person["person_id"])
        prof = conn.execute("select * from person_profiles where person_id = ?", (pid,)).fetchone()
        role_row = conn.execute(
            "select * from person_role_history where person_id = ? and valid_to is null",
            (pid,),
        ).fetchone()
        out = _format_profile_row(person, dict(prof) if prof else None)
        out["current_role"] = _format_role_row(role_row) if role_row else None
        return out
    finally:
        conn.close()


def record_person_role_change(
    config: AppConfig,
    person_id: str,
    *,
    org: str | None = None,
    role_title: str | None = None,
    manager_person_id: str | None = None,
    manager_name: str = "",
    effective_date: str | None = None,
    change_reason: str = "transfer",
    source: str = "manual",
    evidence_ref: str = "",
    overwrite_current: bool = False,
) -> dict[str, object]:
    """Record an SCD Type 2 role/org/manager change in `person_role_history`.

    - If `(org, role_title, manager_person_id, manager_name)` matches the current row and
      `overwrite_current` is False, returns an idempotent no-op without writing duplicate history.
    - If `overwrite_current=True`, updates the current active row in place (for corrections).
    - Otherwise atomically closes the old active row (`valid_to = effective_date`) and inserts a
      new active row (`valid_from = effective_date, valid_to = NULL`).
    """
    if change_reason not in VALID_CHANGE_REASONS:
        raise ValueError(f"无效 change_reason: {change_reason}（允许: {sorted(VALID_CHANGE_REASONS)}）")
    if source not in VALID_ROLE_SOURCES:
        raise ValueError(f"无效 source: {source}（允许: {sorted(VALID_ROLE_SOURCES)}）")

    explicit_date = effective_date is not None and str(effective_date).strip() != ""
    eff_date = _validate_iso_date(str(effective_date), field_name="effective_date") if explicit_date else _today_cn()
    now = _now_utc()

    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        person = _resolve_person_row(conn, person_id)
        pid = str(person["person_id"])
        _ensure_profile_row(conn, pid, now=now)

        current = conn.execute(
            "select * from person_role_history where person_id = ? and valid_to is null",
            (pid,),
        ).fetchone()

        resolved_mgr_pid = str(manager_person_id).strip() if manager_person_id else None
        resolved_mgr_name = str(manager_name or "").strip()
        if resolved_mgr_pid:
            mgr_row = conn.execute(
                "select person_id, display_name from persons where person_id = ?",
                (resolved_mgr_pid,),
            ).fetchone()
            if mgr_row is None:
                raise ValueError(f"manager_person_id not found: {resolved_mgr_pid}")
            if not resolved_mgr_name:
                resolved_mgr_name = str(mgr_row["display_name"])
        elif resolved_mgr_name:
            matches = fetch_all(
                conn,
                "select person_id, display_name from persons where display_name = ? and person_type in ('contact', 'self')",
                (resolved_mgr_name,),
            )
            if len(matches) == 1:
                resolved_mgr_pid = str(matches[0]["person_id"])
                resolved_mgr_name = str(matches[0]["display_name"])

        next_org = str(org).strip() if org is not None else (str(current["org"]) if current else "")
        next_role = str(role_title).strip() if role_title is not None else (str(current["role_title"]) if current else "")

        notice: str | None = None
        if current is None:
            new_id = f"prh_{uuid4().hex[:16]}"
            reason_val = change_reason if change_reason != "transfer" else "initial"
            conn.execute(
                """
                insert into person_role_history (
                  role_history_id, person_id, org, role_title, manager_person_id, manager_name,
                  valid_from, valid_to, change_reason, source, evidence_ref, created_at, updated_at
                ) values (?, ?, ?, ?, ?, ?, ?, null, ?, ?, ?, ?, ?)
                """,
                (
                    new_id,
                    pid,
                    next_org,
                    next_role,
                    resolved_mgr_pid,
                    resolved_mgr_name,
                    eff_date,
                    reason_val,
                    source,
                    str(evidence_ref or "").strip(),
                    now,
                    now,
                ),
            )
            action = "created"
            changed = True
            active_id = new_id
        else:
            same_state = (
                next_org == str(current["org"] or "")
                and next_role == str(current["role_title"] or "")
                and resolved_mgr_pid == current["manager_person_id"]
                and resolved_mgr_name == str(current["manager_name"] or "")
            )
            if same_state and not overwrite_current:
                conn.commit()
                hist_count = int(
                    conn.execute("select count(*) from person_role_history where person_id = ?", (pid,)).fetchone()[0]
                )
                return {
                    "changed": False,
                    "action": "noop",
                    "person_id": pid,
                    "display_name": str(person["display_name"]),
                    "current_role": _format_role_row(current),
                    "history_count": hist_count,
                }

            if overwrite_current:
                next_valid_from = eff_date if explicit_date else str(current["valid_from"])
                prev_closed = conn.execute(
                    """
                    select max(valid_from) as prev_from, max(valid_to) as prev_to
                    from person_role_history
                    where person_id = ? and valid_to is not null
                    """,
                    (pid,),
                ).fetchone()
                if prev_closed and prev_closed["prev_from"] and next_valid_from < str(prev_closed["prev_from"]):
                    raise ValueError(
                        f"纠错生效日期 {next_valid_from} 早于上一条历史任职起算日 {prev_closed['prev_from']}"
                    )
                conn.execute(
                    """
                    update person_role_history
                    set org = ?, role_title = ?, manager_person_id = ?, manager_name = ?,
                        valid_from = ?, change_reason = ?, source = ?, evidence_ref = ?, updated_at = ?
                    where role_history_id = ?
                    """,
                    (
                        next_org,
                        next_role,
                        resolved_mgr_pid,
                        resolved_mgr_name,
                        next_valid_from,
                        change_reason,
                        source,
                        str(evidence_ref or "").strip() or str(current["evidence_ref"] or ""),
                        now,
                        current["role_history_id"],
                    ),
                )
                action = "overwritten"
                changed = True
                active_id = str(current["role_history_id"])
            else:
                cur_valid_from = str(current["valid_from"])
                if eff_date < cur_valid_from:
                    raise ValueError(
                        f"生效日期 {eff_date} 早于当前任职生效日 {cur_valid_from}（禁止倒序覆盖历史履历）"
                    )
                if eff_date == cur_valid_from:
                    if change_reason == "correction":
                        raise ValueError(
                            f"同日（{eff_date}）纠错请传 overwrite_current=True（--overwrite）原地修正，避免裂变冗余履历"
                        )
                    notice = (
                        f"同一天（{eff_date}）记录了新的任职变更；若属误录纠错请改用 overwrite_current=True。"
                    )
                # Close old row BEFORE inserting new valid_to=NULL row to satisfy idx_person_role_current.
                conn.execute(
                    "update person_role_history set valid_to = ?, updated_at = ? where role_history_id = ?",
                    (eff_date, now, current["role_history_id"]),
                )
                new_id = f"prh_{uuid4().hex[:16]}"
                conn.execute(
                    """
                    insert into person_role_history (
                      role_history_id, person_id, org, role_title, manager_person_id, manager_name,
                      valid_from, valid_to, change_reason, source, evidence_ref, created_at, updated_at
                    ) values (?, ?, ?, ?, ?, ?, ?, null, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id,
                        pid,
                        next_org,
                        next_role,
                        resolved_mgr_pid,
                        resolved_mgr_name,
                        eff_date,
                        change_reason,
                        source,
                        str(evidence_ref or "").strip(),
                        now,
                        now,
                    ),
                )
                action = "transitioned"
                changed = True
                active_id = new_id

        conn.commit()
        active_row = conn.execute(
            "select * from person_role_history where role_history_id = ?",
            (active_id,),
        ).fetchone()
        hist_count = int(
            conn.execute("select count(*) from person_role_history where person_id = ?", (pid,)).fetchone()[0]
        )
        res: dict[str, object] = {
            "changed": changed,
            "action": action,
            "person_id": pid,
            "display_name": str(person["display_name"]),
            "current_role": _format_role_row(active_row),
            "history_count": hist_count,
        }
        if notice:
            res["notice"] = notice
        return res
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_person_role_at(conn, person_id: str, on_date: str) -> dict[str, object] | None:
    """Query the person's effective role on `on_date` (YYYY-MM-DD) using SCD2 `[valid_from, valid_to)`."""
    day = _validate_iso_date(str(on_date)[:10], field_name="on_date")
    pid = str(person_id or "").strip()
    if not pid:
        return None
    row = conn.execute(
        """
        select * from person_role_history
        where person_id = ?
          and valid_from <= ?
          and (valid_to is null or valid_to > ?)
        order by valid_from desc, created_at desc
        limit 1
        """,
        (pid, day, day),
    ).fetchone()
    if row is None:
        canonical = resolve_canonical_person_id(conn, pid)
        if canonical != pid:
            row = conn.execute(
                """
                select * from person_role_history
                where person_id = ?
                  and valid_from <= ?
                  and (valid_to is null or valid_to > ?)
                order by valid_from desc, created_at desc
                limit 1
                """,
                (canonical, day, day),
            ).fetchone()
    return _format_role_row(row) if row is not None else None


def list_person_role_history(config: AppConfig, person_id: str) -> list[dict[str, object]]:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        person = _resolve_person_row(conn, person_id)
        pid = str(person["person_id"])
        rows = fetch_all(
            conn,
            """
            select * from person_role_history
            where person_id = ?
            order by case when valid_to is null then 0 else 1 end, valid_from desc, created_at desc
            """,
            (pid,),
        )
        if not rows:
            canonical = resolve_canonical_person_id(conn, pid)
            if canonical != pid:
                rows = fetch_all(
                    conn,
                    """
                    select * from person_role_history
                    where person_id = ?
                    order by case when valid_to is null then 0 else 1 end, valid_from desc, created_at desc
                    """,
                    (canonical,),
                )
        return [_format_role_row(r) for r in rows]
    finally:
        conn.close()


def soft_merge_person(
    config: AppConfig,
    source_person_id: str,
    target_person_id: str,
    *,
    reason: str = "",
) -> dict[str, object]:
    """Soft-merge `source_person_id` into `target_person_id` without deleting the source row."""
    now = _now_utc()
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        src_person = _resolve_person_row(conn, source_person_id)
        tgt_person = _resolve_person_row(conn, target_person_id)
        src_id = str(src_person["person_id"])
        tgt_id = str(tgt_person["person_id"])
        if src_id == tgt_id:
            raise ValueError("source_person_id 与 target_person_id 不能相同")

        # Prevent circular merge chains
        canonical_tgt = resolve_canonical_person_id(conn, tgt_id)
        if canonical_tgt == src_id:
            raise ValueError("检测到循环软合并链，拒绝合并")

        src_prof = _ensure_profile_row(conn, src_id, now=now)
        tgt_prof = _ensure_profile_row(conn, tgt_id, now=now)

        src_aliases = json.loads(src_prof["aliases_json"] or "[]")
        tgt_aliases = json.loads(tgt_prof["aliases_json"] or "[]")
        merged_aliases = _dedupe_strs(
            [
                *tgt_aliases,
                str(src_person["display_name"]),
                *src_aliases,
            ]
        )
        # Never store the target's own primary display_name redundantly in its aliases list
        merged_aliases = [a for a in merged_aliases if a != str(tgt_person["display_name"])]

        merge_note = f"[merged->{tgt_id} @ {now[:10]}] {reason}".strip()
        prev_notes = str(src_prof.get("notes") or "").strip()
        next_src_notes = f"{prev_notes}\n{merge_note}".strip() if prev_notes else merge_note

        conn.execute(
            """
            update person_profiles
            set merged_into_person_id = ?, profile_tier = 'excluded', notes = ?, updated_at = ?
            where person_id = ?
            """,
            (tgt_id, next_src_notes, now, src_id),
        )
        conn.execute(
            """
            update person_profiles
            set aliases_json = ?, updated_at = ?
            where person_id = ?
            """,
            (json.dumps(merged_aliases, ensure_ascii=False), now, tgt_id),
        )
        conn.commit()
        return {
            "source_person_id": src_id,
            "source_display_name": str(src_person["display_name"]),
            "target_person_id": tgt_id,
            "target_display_name": str(tgt_person["display_name"]),
            "target_aliases": merged_aliases,
            "reason": reason.strip(),
            "source_preserved": True,
        }
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def record_person_delta(
    *,
    config: AppConfig,
    source_note_path: str,
    target_kind: str,
    target_key: str,
    summary: str,
    dimension: str = "",
    session_id: str = "",
    meeting_id: str = "",
    evidence_anchor: str = "",
    status: str = "pending",
) -> dict[str, object]:
    if target_kind not in {"person", "relationship"}:
        raise ValueError(f"无效 target_kind: {target_kind}")
    if status not in VALID_DELTA_STATUSES:
        raise ValueError(f"无效 delta status: {status}")
    now = _now_utc()
    delta_id = f"pdl_{uuid4().hex[:16]}"
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        conn.execute(
            """
            insert into person_delta_ledger (
              delta_id, source_note_path, session_id, meeting_id, target_kind, target_key,
              dimension, summary, evidence_anchor, status, resolved_proposal_id, created_at, resolved_at
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, null, ?, null)
            """,
            (
                delta_id,
                str(source_note_path).strip(),
                str(session_id).strip(),
                str(meeting_id).strip(),
                target_kind,
                str(target_key).strip(),
                str(dimension).strip(),
                str(summary).strip(),
                str(evidence_anchor).strip(),
                status,
                now,
            ),
        )
        conn.commit()
        row = dict(conn.execute("select * from person_delta_ledger where delta_id = ?", (delta_id,)).fetchone())
        return row
    finally:
        conn.close()


def list_person_deltas(
    *, config: AppConfig, status: str | None = None, target_key: str | None = None, limit: int = 100
) -> list[dict[str, object]]:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if target_key:
            clauses.append("target_key = ?")
            params.append(target_key)
        where = f"where {' and '.join(clauses)}" if clauses else ""
        params.append(max(1, min(int(limit), 500)))
        return fetch_all(
            conn,
            f"select * from person_delta_ledger {where} order by created_at desc limit ?",
            tuple(params),
        )
    finally:
        conn.close()


def update_person_delta_status(
    *,
    config: AppConfig,
    delta_id: str,
    status: str,
    resolved_proposal_id: str | None = None,
) -> dict[str, object]:
    if status not in VALID_DELTA_STATUSES:
        raise ValueError(f"无效 delta status: {status}")
    now = _now_utc()
    resolved_at = now if status in {"merged", "skipped"} else None
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        cur = conn.execute(
            """
            update person_delta_ledger
            set status = ?, resolved_proposal_id = coalesce(?, resolved_proposal_id), resolved_at = ?
            where delta_id = ?
            """,
            (status, resolved_proposal_id, resolved_at, delta_id),
        )
        if cur.rowcount == 0:
            raise ValueError(f"person delta not found: {delta_id}")
        conn.commit()
        return dict(conn.execute("select * from person_delta_ledger where delta_id = ?", (delta_id,)).fetchone())
    finally:
        conn.close()


def _scan_vault_meeting_refs(vault: Path | None) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Return `(refs_by_session_id, refs_by_meeting_id)` mapping to relative note paths."""
    by_session: dict[str, list[str]] = defaultdict(list)
    by_meeting: dict[str, list[str]] = defaultdict(list)
    if vault is None or not vault.is_dir():
        return by_session, by_meeting
    for folder in ("进度汇报", "外部交流"):
        fdir = vault / folder
        if not fdir.is_dir():
            continue
        for md in sorted(fdir.rglob("*.md")):
            try:
                text = md.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            rel = md.relative_to(vault).as_posix()
            for sid in set(_SES_ID_RE.findall(text)):
                if rel not in by_session[sid]:
                    by_session[sid].append(rel)
            for mid in set(_MEETING_ID_RE.findall(text)):
                if rel not in by_meeting[mid]:
                    by_meeting[mid].append(rel)
    return by_session, by_meeting


def _load_kc_session_refs(conn) -> tuple[dict[str, list[str]], set[str], set[str]]:
    refs_by_session: dict[str, list[str]] = defaultdict(list)
    excluded_sessions: set[str] = set()
    course_sessions: set[str] = set()
    for r in fetch_all(conn, "select session_id, state, detail_json from knowledge_coverage"):
        sid = str(r["session_id"])
        if r["state"] == "excluded":
            excluded_sessions.add(sid)
        try:
            detail = json.loads(r["detail_json"] or "{}")
        except json.JSONDecodeError:
            detail = {}
        for ref in detail.get("references") or []:
            p = str(ref.get("path") or "").strip() if isinstance(ref, dict) else str(ref or "").strip()
            if p:
                if p not in refs_by_session[sid]:
                    refs_by_session[sid].append(p)
                if "超体课程" in p or "Denny" in p:
                    course_sessions.add(sid)
        for ev in detail.get("routing_evidence") or []:
            if isinstance(ev, dict):
                verdict = str(ev.get("verdict") or "")
                if ev.get("excluded"):
                    excluded_sessions.add(sid)
                if "课程" in verdict:
                    course_sessions.add(sid)
    return refs_by_session, excluded_sessions, course_sessions


def _collect_work_meeting_participation(conn, *, vault: Path | None = None) -> dict[str, Any]:
    """Compute canonical, deterministic finalized work-meeting participation & segment stats."""
    from personal_context_node.identity_acceptance import valid_acceptances

    person_rows = fetch_all(
        conn,
        "select person_id, display_name, person_type, is_self, created_at, updated_at from persons",
    )
    profile_rows = {
        str(r["person_id"]): r
        for r in fetch_all(conn, "select * from person_profiles")
    }
    canonical_of: dict[str, str] = {}
    for pr in person_rows:
        pid = str(pr["person_id"])
        canonical_of[pid] = resolve_canonical_person_id(conn, pid)

    def _is_non_work_person(pid: str) -> bool:
        cid = canonical_of.get(pid, pid)
        pr = next((x for x in person_rows if x["person_id"] == cid), None)
        if pr is None or pr["person_type"] not in {"contact", "self"}:
            return True
        prof = profile_rows.get(cid)
        if prof and prof["scope"] in {"course", "private", "placeholder"}:
            return True
        return str(pr["display_name"]) in {"老婆", "Denny"}

    kc_refs, kc_excluded, kc_course = _load_kc_session_refs(conn)
    vault_ses_refs, vault_mtg_refs = _scan_vault_meeting_refs(vault)

    # Merge references cleanly (excluding 补标记录 or non-log only when sorting? Keep all valid log refs)
    def _note_links_for(session_ids: set[str], meeting_id: str | None = None) -> list[str]:
        paths: list[str] = []
        if meeting_id:
            for p in vault_mtg_refs.get(meeting_id, []):
                if p not in paths:
                    paths.append(p)
        for sid in sorted(session_ids):
            for p in [*kc_refs.get(sid, []), *vault_ses_refs.get(sid, [])]:
                if p not in paths:
                    paths.append(p)
        # Prefer primary 会议日志 over 补标记录 when listing top logs
        paths.sort(key=lambda p: (1 if "补标记录" in p else 0, p), reverse=False)
        return paths

    routes = {
        str(r["meeting_id"]): str(r["context_route"])
        for r in fetch_all(conn, "select meeting_id, context_route from meeting_context_routes")
    }
    session_meta = {
        str(r["session_id"]): r
        for r in fetch_all(conn, "select session_id, date_key, name, exclude_from_memory, started_at from sessions")
    }
    sf_sids = {str(r[0]) for r in conn.execute("select session_id from session_finalizations").fetchall()}
    mf_mids = {str(r[0]) for r in conn.execute("select distinct meeting_id from meeting_finalizations").fetchall()}

    finalized_units: list[dict[str, Any]] = []
    claimed_sids: set[str] = set()

    # 1. Accepted logical meetings that are finalized (meeting_finalizations OR legacy session_finalizations)
    for row in fetch_all(
        conn,
        """
        select m.meeting_id, m.title, m.state, r.payload_json
        from logical_meetings m
        join logical_meeting_revisions r on r.revision_id = m.current_revision_id
        where m.state = 'accepted'
        order by m.created_at, m.meeting_id
        """,
    ):
        mid = str(row["meeting_id"])
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except json.JSONDecodeError:
            continue
        spans = payload.get("spans") or []
        sids = {str(sp["session_id"]) for sp in spans if sp.get("session_id")}
        if not sids:
            continue
        is_finalized = (mid in mf_mids) or sids.issubset(sf_sids)
        if not is_finalized:
            continue
        claimed_sids |= sids
        route = routes.get(mid, "unreviewed")
        if route in {"course", "private_excluded", "low_value_excluded"}:
            continue
        if all(
            bool((session_meta.get(s) or {}).get("exclude_from_memory"))
            or s in kc_excluded
            or s in kc_course
            for s in sids
        ):
            continue

        seg_ids = [str(seg) for sp in spans for seg in (sp.get("segment_ids") or [])]
        seg_set = set(seg_ids)
        # Confirmed participants
        present: set[str] = set()
        absent: set[str] = set()
        for mp in fetch_all(
            conn,
            "select person_id, status from meeting_participants where meeting_id = ?",
            (mid,),
        ):
            cid = canonical_of.get(str(mp["person_id"]), str(mp["person_id"]))
            if mp["status"] == "present":
                present.add(cid)
            elif mp["status"] == "absent":
                absent.add(cid)

        # Whole-session attendance if the meeting spans the entire source session
        for sp in spans:
            sid = str(sp["session_id"])
            sp_segs = set(sp.get("segment_ids") or [])
            total_active_in_ses = int(
                conn.execute(
                    "select count(*) from transcript_segments where session_id = ? and is_active = 1",
                    (sid,),
                ).fetchone()[0]
            )
            if total_active_in_ses > 0 and len(sp_segs) == total_active_in_ses:
                for spr in fetch_all(
                    conn,
                    "select person_id, status from session_participants where session_id = ? and source in ('manual', 'reviewed')",
                    (sid,),
                ):
                    cid = canonical_of.get(str(spr["person_id"]), str(spr["person_id"]))
                    if spr["status"] == "absent":
                        absent.add(cid)
                    elif spr["status"] == "present":
                        present.add(cid)

        # Confirmed / validly auto_accepted segments inside spans
        valid_auto = {sid: valid_acceptances(conn, sid) for sid in sids}
        for start in range(0, len(seg_ids), 500):
            chunk = seg_ids[start : start + 500]
            ph = ",".join("?" for _ in chunk)
            for sr in fetch_all(
                conn,
                f"""
                select spo.segment_id, spo.person_id, spo.source, ts.session_id
                from segment_person_overrides spo
                join transcript_segments ts on ts.segment_id = spo.segment_id
                where spo.segment_id in ({ph}) and spo.person_id is not null and ts.is_active = 1
                """,
                tuple(chunk),
            ):
                cid = canonical_of.get(str(sr["person_id"]), str(sr["person_id"]))
                if sr["source"] in {"manual", "reviewed"} or sr["segment_id"] in valid_auto.get(str(sr["session_id"]), {}):
                    present.add(cid)

        participants = {pid for pid in (present - absent) if not _is_non_work_person(pid)}
        date_keys = [str((session_meta.get(s) or {}).get("date_key") or "") for s in sids]
        date_key = min((d for d in date_keys if d), default="")
        note_links = _note_links_for(sids, mid)
        finalized_units.append(
            {
                "unit_id": mid,
                "kind": "meeting",
                "title": str(row["title"]),
                "date_key": date_key,
                "session_ids": sorted(sids),
                "segment_ids": seg_set,
                "participants": participants,
                "note_links": note_links,
            }
        )

    # 2. Remaining finalized sessions not claimed by any accepted logical meeting
    for sid in sorted(sf_sids - claimed_sids):
        smeta = session_meta.get(sid) or {}
        if smeta.get("exclude_from_memory") or sid in kc_excluded or sid in kc_course:
            continue
        present = set()
        absent = set()
        for spr in fetch_all(
            conn,
            "select person_id, status from session_participants where session_id = ? and source in ('manual', 'reviewed')",
            (sid,),
        ):
            cid = canonical_of.get(str(spr["person_id"]), str(spr["person_id"]))
            if spr["status"] == "absent":
                absent.add(cid)
            elif spr["status"] == "present":
                present.add(cid)
        valid_auto = valid_acceptances(conn, sid)
        for sr in fetch_all(
            conn,
            """
            select spo.segment_id, spo.person_id, spo.source
            from segment_person_overrides spo
            join transcript_segments ts on ts.segment_id = spo.segment_id
            where ts.session_id = ? and ts.is_active = 1 and spo.person_id is not null
            """,
            (sid,),
        ):
            cid = canonical_of.get(str(sr["person_id"]), str(sr["person_id"]))
            if sr["source"] in {"manual", "reviewed"} or sr["segment_id"] in valid_auto:
                present.add(cid)
        participants = {pid for pid in (present - absent) if not _is_non_work_person(pid)}
        note_links = _note_links_for({sid}, None)
        finalized_units.append(
            {
                "unit_id": sid,
                "kind": "session",
                "title": str(smeta.get("name") or sid),
                "date_key": str(smeta.get("date_key") or ""),
                "session_ids": [sid],
                "segment_ids": None,
                "participants": participants,
                "note_links": note_links,
            }
        )

    # Sort units chronologically descending for recent-meeting listings
    finalized_units.sort(key=lambda u: (u["date_key"], u["unit_id"]), reverse=True)

    # Aggregate per-person finalized stats & overall segment/session stats
    person_finalized_units: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for unit in finalized_units:
        for pid in unit["participants"]:
            person_finalized_units[pid].append(unit)

    seg_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "confirmed_segments": 0,
            "total_attributed_segments": 0,
            "total_sessions": set(),
            "first_seen": "",
            "last_seen": "",
        }
    )
    for row in fetch_all(
        conn,
        """
        select
          spo.person_id,
          ts.session_id,
          s.date_key,
          sum(case when spo.source in ('manual', 'reviewed') then 1 else 0 end) as conf_cnt,
          count(*) as tot_cnt
        from segment_person_overrides spo
        join transcript_segments ts on ts.segment_id = spo.segment_id
        left join sessions s on s.session_id = ts.session_id
        where ts.is_active = 1 and spo.person_id is not null
        group by spo.person_id, ts.session_id, s.date_key
        """,
    ):
        cid = canonical_of.get(str(row["person_id"]), str(row["person_id"]))
        st = seg_stats[cid]
        st["confirmed_segments"] += int(row["conf_cnt"] or 0)
        st["total_attributed_segments"] += int(row["tot_cnt"] or 0)
        if row["session_id"]:
            st["total_sessions"].add(str(row["session_id"]))
        dk = str(row["date_key"] or "")
        if dk:
            if not st["first_seen"] or dk < st["first_seen"]:
                st["first_seen"] = dk
            if not st["last_seen"] or dk > st["last_seen"]:
                st["last_seen"] = dk

    # Also build speaker_mappings fallback session counts if any person has cluster mappings without overrides
    for row in fetch_all(
        conn,
        """
        select sm.person_id, ts.session_id, s.date_key, count(*) as cnt
        from speaker_mappings sm
        join transcript_segments ts on coalesce(ts.speaker_cluster_id, ts.speaker) = sm.speaker_cluster_id
        left join segment_person_overrides spo on spo.segment_id = ts.segment_id
        left join sessions s on s.session_id = ts.session_id
        where ts.is_active = 1 and spo.segment_id is null and sm.person_id is not null
        group by sm.person_id, ts.session_id, s.date_key
        """,
    ):
        cid = canonical_of.get(str(row["person_id"]), str(row["person_id"]))
        st = seg_stats[cid]
        st["total_attributed_segments"] += int(row["cnt"] or 0)
        if row["session_id"]:
            st["total_sessions"].add(str(row["session_id"]))
        dk = str(row["date_key"] or "")
        if dk:
            if not st["first_seen"] or dk < st["first_seen"]:
                st["first_seen"] = dk
            if not st["last_seen"] or dk > st["last_seen"]:
                st["last_seen"] = dk

    return {
        "person_rows": person_rows,
        "profile_rows": profile_rows,
        "canonical_of": canonical_of,
        "finalized_units": finalized_units,
        "person_finalized_units": person_finalized_units,
        "seg_stats": seg_stats,
    }


def compute_cooccurrence_signals(
    config: AppConfig,
    *,
    min_co_sessions: int = 2,
    stale_days: int = 30,
    reference_date: str | None = None,
) -> dict[str, object]:
    """Compute pairwise co-occurrence signals across finalized work meetings and compare with Obsidian relationship cards."""
    today_str = _validate_iso_date(reference_date, field_name="reference_date") if reference_date else _today_cn()
    today_dt = date.fromisoformat(today_str)

    conn = connect(config.database_path)
    try:
        initialize(conn)
        data = _collect_work_meeting_participation(conn, vault=config.knowledge_vault)
    finally:
        conn.close()

    person_by_id = {str(r["person_id"]): r for r in data["person_rows"]}
    profile_by_id = data["profile_rows"]
    canonical_of = data["canonical_of"]
    finalized_units = data["finalized_units"]

    glossary = extract_obsidian_glossary(config=config, force=True)
    person_cards = [c for c in (glossary.get("person_cards") or []) if isinstance(c, dict)]
    rel_cards = [c for c in (glossary.get("relationship_cards") or []) if isinstance(c, dict)]

    # Build lookup from participant name/id -> canonical person_id
    name_to_cid: dict[str, str] = {}
    for pid, pr in person_by_id.items():
        cid = canonical_of.get(pid, pid)
        name_to_cid[_normalize_key(pr["display_name"])] = cid
        prof = profile_by_id.get(pid)
        if prof:
            for al in json.loads(prof["aliases_json"] or "[]"):
                name_to_cid.setdefault(_normalize_key(al), cid)
    for card in person_cards:
        cpid = str(card.get("pcn_person_id") or "").strip()
        if cpid and cpid in person_by_id:
            cid = canonical_of.get(cpid, cpid)
            name_to_cid[_normalize_key(card.get("name") or "")] = cid

    def _is_individual_eligible(pid: str) -> bool:
        pr = person_by_id.get(pid)
        if not pr or pr["person_type"] not in {"contact", "self"}:
            return False
        prof = profile_by_id.get(pid)
        if prof:
            if prof["merged_into_person_id"]:
                return False
            if prof["scope"] in {"course", "private", "placeholder"}:
                return False
            if prof["entity_granularity"] == "group":
                return False
        if _is_placeholder_name(str(pr["display_name"])):
            return False
        return str(pr["display_name"]) not in {"老婆", "Denny"}

    # Pairwise co-occurrence over finalized work meetings
    pair_units: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for unit in finalized_units:
        elig = sorted(pid for pid in unit["participants"] if _is_individual_eligible(pid))
        for a, b in combinations(elig, 2):
            pair_units[(a, b)].append(unit)

    # Evaluate existing relationship cards
    covered_pairs: set[tuple[str, str]] = set()
    existing_card_signals: list[dict[str, object]] = []
    stale_cards: list[dict[str, object]] = []
    for rc in rel_cards:
        title = str(rc.get("title") or rc.get("name") or "")
        raw_participants = [str(p).strip() for p in (rc.get("participants") or []) if str(p).strip()]
        if not raw_participants and "--" in title:
            raw_participants = [part.strip() for part in title.split("--") if part.strip()]
        raw_pids = [str(p).strip() for p in (rc.get("pcn_person_ids") or []) if str(p).strip()]

        resolved_pids: list[str] = []
        for p in raw_pids:
            cid = canonical_of.get(p, p)
            if cid in person_by_id and cid not in resolved_pids:
                resolved_pids.append(cid)
        if not resolved_pids:
            for pname in raw_participants:
                cid = name_to_cid.get(_normalize_key(pname))
                if cid and cid not in resolved_pids:
                    resolved_pids.append(cid)

        for a, b in combinations(sorted(resolved_pids), 2):
            covered_pairs.add((a, b))

        # Determine co-occurring finalized work meetings
        if len(resolved_pids) >= 2:
            req_set = set(resolved_pids)
            matched_units = [u for u in finalized_units if req_set.issubset(u["participants"])]
        elif len(resolved_pids) == 1:
            # Collective target like `林溪--研发团队` or `陈明--团队`
            anchor = resolved_pids[0]
            matched_units = [
                u for u in finalized_units if anchor in u["participants"] and len(u["participants"]) >= 2
            ]
        else:
            matched_units = []

        updated_str = str(rc.get("updated") or "")[:10]
        new_since_updated = [
            u for u in matched_units if updated_str and u["date_key"] and u["date_key"] > updated_str
        ]
        days_since_updated: int | None = None
        if updated_str:
            try:
                days_since_updated = (today_dt - date.fromisoformat(updated_str)).days
            except ValueError:
                days_since_updated = None
        is_stale = bool(
            days_since_updated is not None and days_since_updated >= stale_days and len(new_since_updated) > 0
        )
        last_co_date = matched_units[0]["date_key"] if matched_units else ""
        recent_logs: list[str] = []
        for u in matched_units:
            for link in u["note_links"]:
                if link not in recent_logs:
                    recent_logs.append(link)
                if len(recent_logs) >= 5:
                    break
            if len(recent_logs) >= 5:
                break

        card_rec: dict[str, object] = {
            "title": title,
            "relative_path": rc.get("relative_path"),
            "obsidian_uri": rc.get("obsidian_uri"),
            "updated": updated_str,
            "participants": raw_participants,
            "pcn_person_ids": resolved_pids,
            "co_sessions": len(matched_units),
            "last_co_date": last_co_date,
            "new_co_sessions_since_updated": len(new_since_updated),
            "days_since_updated": days_since_updated,
            "is_stale": is_stale,
            "recent_meeting_logs": recent_logs,
        }
        existing_card_signals.append(card_rec)
        if is_stale:
            stale_cards.append(card_rec)

    candidate_pairs: list[dict[str, object]] = []
    for (a, b), units in pair_units.items():
        if (a, b) in covered_pairs:
            continue
        if len(units) < min_co_sessions:
            continue
        pa = person_by_id[a]
        pb = person_by_id[b]
        logs: list[str] = []
        for u in units:
            for ln in u["note_links"]:
                if ln not in logs:
                    logs.append(ln)
                if len(logs) >= 5:
                    break
            if len(logs) >= 5:
                break
        candidate_pairs.append(
            {
                "person_a_id": a,
                "person_a_name": str(pa["display_name"]),
                "person_b_id": b,
                "person_b_name": str(pb["display_name"]),
                "suggested_title": f"{pa['display_name']}--{pb['display_name']}",
                "co_sessions": len(units),
                "last_co_date": units[0]["date_key"] if units else "",
                "recent_meeting_logs": logs,
            }
        )
    candidate_pairs.sort(
        key=lambda item: (-int(item["co_sessions"]), str(item["last_co_date"]), str(item["suggested_title"]))
    )
    candidate_pairs.sort(key=lambda item: (int(item["co_sessions"]), str(item["last_co_date"])), reverse=True)

    return {
        "generated_at": _now_utc(),
        "reference_date": today_str,
        "min_co_sessions": min_co_sessions,
        "stale_days": stale_days,
        "existing_cards": existing_card_signals,
        "stale_relationship_cards": stale_cards,
        "candidate_pairs": candidate_pairs,
    }


def _is_placeholder_name(name: str) -> bool:
    s = str(name or "").strip()
    return any(pat.search(s) for pat in _PLACEHOLDER_PATTERNS)


def _chars_homophone_similar(c1: str, c2: str) -> bool:
    if c1 == c2:
        return True
    return any(c1 in grp and c2 in grp for grp in _HOMOPHONE_CHAR_SETS)


def _names_suspected_duplicate(a: str, b: str) -> str | None:
    na = str(a or "").strip()
    nb = str(b or "").strip()
    if not na or not nb or na == nb:
        return None
    if _normalize_key(na) == _normalize_key(nb):
        return "normalized_equal"
    if len(na) == len(nb) and len(na) >= 2 and na[0] == nb[0]:
        diffs = [(ca, cb) for ca, cb in zip(na[1:], nb[1:]) if ca != cb]
        if len(diffs) == 1 and _chars_homophone_similar(diffs[0][0], diffs[0][1]):
            return "homophone_given_name"
        if all(_chars_homophone_similar(ca, cb) for ca, cb in zip(na[1:], nb[1:])):
            return "homophone_full_given_name"
    return None


def _suggest_scope_for_unclassified(name: str) -> str:
    s = str(name or "").strip()
    if any(k in s for k in ("客户", "访客")):
        return "external_customer"
    if any(k in s for k in ("伙伴", "合作方")):
        return "partner"
    if _is_placeholder_name(s):
        return "placeholder"
    return "work"


def is_role_change_requiring_review(
    current_role: dict[str, Any] | None,
    *,
    history_count: int = 1,
    card_updated: str | None = None,
) -> bool:
    """Return True only when a real role transition (not an initial seed backfill) occurred after card_updated."""
    if not current_role or not card_updated:
        return False
    eff_from = str(current_role.get("valid_from") or "")[:10]
    updated = str(card_updated or "")[:10]
    if not eff_from or not updated or eff_from <= updated:
        return False
    reason = str(current_role.get("change_reason") or "").strip().lower()
    if reason == "initial" and int(history_count or 0) < 2:
        return False
    return True


def audit_person_registry(
    config: AppConfig,
    *,
    dormant_days: int = 60,
    stale_rel_days: int = 30,
    reference_date: str | None = None,
) -> dict[str, object]:
    """Produce a full read-only audit of person profiles, roles, promotion queue, staleness & duplicates."""
    today_str = _validate_iso_date(reference_date, field_name="reference_date") if reference_date else _today_cn()
    today_dt = date.fromisoformat(today_str)

    conn = connect(config.database_path)
    try:
        initialize(conn)
        data = _collect_work_meeting_participation(conn, vault=config.knowledge_vault)
        current_roles = {
            str(r["person_id"]): _format_role_row(r)
            for r in fetch_all(conn, "select * from person_role_history where valid_to is null")
        }
        role_counts = {
            str(r["person_id"]): int(r["cnt"])
            for r in fetch_all(conn, "select person_id, count(*) as cnt from person_role_history group by person_id")
        }
        pending_deltas_count = int(
            conn.execute("select count(*) from person_delta_ledger where status = 'pending'").fetchone()[0]
        )
    finally:
        conn.close()

    glossary = extract_obsidian_glossary(config=config, force=True)
    person_cards = [c for c in (glossary.get("person_cards") or []) if isinstance(c, dict)]
    card_by_pid: dict[str, dict[str, Any]] = {}
    card_by_name: dict[str, dict[str, Any]] = {}
    for c in person_cards:
        cpid = str(c.get("pcn_person_id") or "").strip()
        if cpid:
            card_by_pid[cpid] = c
        card_by_name[_normalize_key(c.get("name") or "")] = c

    person_rows = data["person_rows"]
    profile_rows = data["profile_rows"]
    person_finalized_units = data["person_finalized_units"]
    seg_stats = data["seg_stats"]

    scope_counts: dict[str, int] = defaultdict(int)
    tier_counts: dict[str, int] = defaultdict(int)
    unclassified_contacts: list[dict[str, object]] = []
    promotion_candidates: list[dict[str, object]] = []
    roster_contacts: list[dict[str, object]] = []
    active_cards: list[dict[str, object]] = []
    role_review_needed: list[dict[str, object]] = []
    dormant_cards: list[dict[str, object]] = []
    placeholders: list[dict[str, object]] = []

    eligible_contacts: list[dict[str, Any]] = []

    for pr in person_rows:
        if pr["person_type"] not in {"contact", "self"}:
            continue
        pid = str(pr["person_id"])
        name = str(pr["display_name"])
        prof = profile_rows.get(pid)
        formatted_prof = _format_profile_row(pr, prof)
        scope = str(formatted_prof["scope"])
        tier = str(formatted_prof["profile_tier"])
        merged_into = formatted_prof["merged_into_person_id"]
        pinned = bool(formatted_prof["pinned_active"])

        scope_counts[scope] += 1
        tier_counts[tier] += 1
        if merged_into:
            continue

        eligible_contacts.append(pr)
        fin_units = person_finalized_units.get(pid, [])
        fin_count = len(fin_units)
        st = seg_stats.get(pid, {})
        total_ses = len(st.get("total_sessions") or ())
        conf_segs = int(st.get("confirmed_segments") or 0)
        tot_segs = int(st.get("total_attributed_segments") or 0)
        last_seen = str(st.get("last_seen") or (fin_units[0]["date_key"] if fin_units else ""))
        role = current_roles.get(pid)
        card = card_by_pid.get(pid) or (
            card_by_name.get(_normalize_key(name))
            if not formatted_prof["obsidian_card_path"]
            else next((c for c in person_cards if c.get("relative_path") == formatted_prof["obsidian_card_path"]), None)
        )
        if card is None and formatted_prof["obsidian_card_path"]:
            card = card_by_name.get(_normalize_key(name))

        recent_logs: list[str] = []
        for u in fin_units:
            for ln in u["note_links"]:
                if ln not in recent_logs:
                    recent_logs.append(ln)
                if len(recent_logs) >= 5:
                    break
            if len(recent_logs) >= 5:
                break

        entry: dict[str, object] = {
            "person_id": pid,
            "display_name": name,
            "scope": scope,
            "profile_tier": tier,
            "pinned_active": pinned,
            "employee_id": formatted_prof["employee_id"],
            "org": role["org"] if role else "",
            "role_title": role["role_title"] if role else "",
            "manager_name": role["manager_name"] if role else "",
            "role_effective_from": role["valid_from"] if role else "",
            "role_history_count": role_counts.get(pid, 0),
            "finalized_work_meetings": fin_count,
            "total_sessions": total_ses,
            "confirmed_segments": conf_segs,
            "total_attributed_segments": tot_segs,
            "last_seen": last_seen,
            "recent_meeting_logs": recent_logs,
            "obsidian_card_path": card.get("relative_path") if card else formatted_prof["obsidian_card_path"],
        }

        if _is_placeholder_name(name) or scope == "placeholder":
            placeholders.append({**entry, "reason": "placeholder_naming_pattern"})

        if scope == "unclassified":
            unclassified_contacts.append({**entry, "suggested_scope": _suggest_scope_for_unclassified(name)})

        has_card = card is not None or tier == "active"
        if has_card:
            card_updated = str((card or {}).get("updated") or "")[:10]
            entry["card_updated"] = card_updated
            active_cards.append(entry)
            if is_role_change_requiring_review(role, history_count=role_counts.get(pid, 0), card_updated=card_updated):
                role_review_needed.append(
                    {
                        **entry,
                        "reason": f"任职于 {role['valid_from']} 变动，晚于人物卡认知更新日 {card_updated}",
                    }
                )
            if last_seen:
                try:
                    days_idle = (today_dt - date.fromisoformat(last_seen[:10])).days
                    if days_idle >= dormant_days or tier == "dormant":
                        dormant_cards.append({**entry, "days_since_last_seen": days_idle})
                except ValueError:
                    pass
        elif tier == "roster" and scope not in {"course", "private", "placeholder", "excluded"}:
            if (fin_count >= PROMOTION_MIN_FINALIZED_MEETINGS or pinned) and not _is_placeholder_name(name):
                promotion_candidates.append(entry)
            elif 1 <= fin_count < PROMOTION_MIN_FINALIZED_MEETINGS:
                roster_contacts.append(entry)

    # Suspected near-duplicate pairs (e.g. 孙伊帆 vs 孙一方)
    suspected_duplicates: list[dict[str, object]] = []
    sorted_eligible = sorted(eligible_contacts, key=lambda r: str(r["display_name"]))
    for i, pa in enumerate(sorted_eligible):
        for pb in sorted_eligible[i + 1 :]:
            reason = _names_suspected_duplicate(str(pa["display_name"]), str(pb["display_name"]))
            if reason:
                suspected_duplicates.append(
                    {
                        "person_a_id": str(pa["person_id"]),
                        "person_a_name": str(pa["display_name"]),
                        "person_b_id": str(pb["person_id"]),
                        "person_b_name": str(pb["display_name"]),
                        "reason": reason,
                    }
                )

    promotion_candidates.sort(key=lambda x: (-int(x["finalized_work_meetings"]), -int(x["confirmed_segments"]), str(x["display_name"])))
    roster_contacts.sort(key=lambda x: (-int(x["finalized_work_meetings"]), -int(x["confirmed_segments"]), str(x["display_name"])))
    unclassified_contacts.sort(key=lambda x: (-int(x["finalized_work_meetings"]), -int(x["total_sessions"]), str(x["display_name"])))

    rel_signals = compute_cooccurrence_signals(config, stale_days=stale_rel_days, reference_date=today_str)

    return {
        "generated_at": _now_utc(),
        "reference_date": today_str,
        "summary": {
            "total_contacts": len(eligible_contacts),
            "by_scope": dict(sorted(scope_counts.items())),
            "by_tier": dict(sorted(tier_counts.items())),
            "active_cards_count": len(active_cards),
            "promotion_candidates_count": len(promotion_candidates),
            "roster_contacts_count": len(roster_contacts),
            "unclassified_count": len(unclassified_contacts),
            "role_review_needed_count": len(role_review_needed),
            "dormant_cards_count": len(dormant_cards),
            "suspected_duplicates_count": len(suspected_duplicates),
            "placeholders_count": len(placeholders),
            "stale_relationships_count": len(rel_signals["stale_relationship_cards"]),
            "candidate_relationships_count": len(rel_signals["candidate_pairs"]),
            "pending_deltas_count": pending_deltas_count,
        },
        "active_cards": active_cards,
        "promotion_candidates": promotion_candidates,
        "roster_contacts": roster_contacts,
        "unclassified_contacts": unclassified_contacts,
        "role_review_needed": role_review_needed,
        "dormant_cards": dormant_cards,
        "suspected_duplicates": suspected_duplicates,
        "placeholders": placeholders,
        "relationship_signals": rel_signals,
    }


def _split_org_and_role(phrase: str) -> tuple[str, str]:
    """Split explicit Chinese org+role phrase like '价值设计组组长' or '平台组产品经理' without guessing."""
    cleaned = str(phrase or "").strip()
    if not cleaned:
        return "", ""
    # Match explicit `<ASCII-team> <role>` or `...组<role>` / `...团队<role>`
    m_prefix = re.match(r"^([A-Za-z][A-Za-z0-9_-]{1,16})\s+(.+)$", cleaned)
    if m_prefix:
        return m_prefix.group(1).strip(), m_prefix.group(2).strip()
    m = re.match(r"^(.+?(?:平台组|研发组|专家组|能力组|智能组|设计组|组))\s*(.+)$", cleaned)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return "", cleaned


def parse_seed_roster_from_obsidian_index(vault_path: Path) -> dict[str, object]:
    """Read-only parser for `人物模型/人物模型索引.md` and `人物模型/人物/*.md` seed metadata.

    Only extracts explicitly documented fields (`per_xxx`, `employee_id`, `org`, `role_title`,
    `manager_name`, `aliases`, `evidence_refs`); never guesses unstated attributes.
    """
    vault = Path(vault_path)
    active_cards: list[dict[str, object]] = []
    person_dir = vault / "人物模型" / "人物"
    if person_dir.is_dir():
        for md in sorted(person_dir.glob("*.md")):
            fm, _ = parse_frontmatter(md.read_text(encoding="utf-8", errors="ignore"))
            title = str(fm.get("title") or md.stem).strip()
            gran = str(fm.get("entity_granularity") or ("group" if fm.get("pcn_person_ids") else "individual"))
            aliases = fm.get("aliases") if isinstance(fm.get("aliases"), list) else []
            projects = fm.get("projects") if isinstance(fm.get("projects"), list) else []
            active_cards.append(
                {
                    "name": title,
                    "obsidian_card_path": md.relative_to(vault).as_posix(),
                    "pcn_person_id": str(fm.get("pcn_person_id") or "").strip(),
                    "pcn_person_ids": [str(x).strip() for x in (fm.get("pcn_person_ids") or []) if str(x).strip()],
                    "entity_granularity": gran,
                    "scope": str(fm.get("scope") or ("external_customer" if gran == "group" else "work")),
                    "employee_id": str(fm.get("employee_id") or "").strip(),
                    "org": str(fm.get("org") or "").strip(),
                    "role_title": str(fm.get("role_title") or "").strip(),
                    "manager_name": str(fm.get("manager") or "").strip(),
                    "role_effective_from": str(fm.get("role_effective_from") or "").strip(),
                    "aliases": _dedupe_strs(aliases),
                    "projects": _dedupe_strs(projects),
                    "updated": str(fm.get("updated") or fm.get("date") or "").strip(),
                }
            )

    pending_entries: list[dict[str, object]] = []
    idx_path = vault / "人物模型" / "人物模型索引.md"
    if idx_path.is_file():
        text = idx_path.read_text(encoding="utf-8", errors="ignore")
        # Slice from `### 待建人物来源与边界` up to next `## `
        m_sec = re.search(r"###\s*待建人物来源与边界\s*\n(.*?)(?:\n## |\Z)", text, re.S)
        if m_sec:
            sec_text = m_sec.group(1)
            blocks = re.split(r"(?m)^###\s+", sec_text)
            for blk in blocks:
                blk = blk.strip()
                if not blk:
                    continue
                lines = blk.splitlines()
                name = lines[0].strip()
                if not name or name.startswith("以下入口"):
                    continue
                body = "\n".join(lines[1:]).strip()
                per_m = _PER_ID_RE.search(body)
                person_id = per_m.group(0) if per_m else ""
                links = _WIKILINK_RE.findall(body)
                meeting_refs = [lk for lk in links if re.match(r"^\d{4}-\d{2}-\d{2}\s", lk)]
                latest_ref_date = ""
                for lk in meeting_refs:
                    d = lk[:10]
                    if d > latest_ref_date:
                        latest_ref_date = d

                employee_id = ""
                org = ""
                role_title = ""
                manager_name = ""
                aliases: list[str] = []

                # Parse explicit role/org/employee_id/manager clauses in `；<role>（...），PCN 身份`
                role_m = re.search(
                    r"；\s*([^；\n（(]+?)(?:（([^）]+)）)?(?:，|,)\s*PCN\s*身份",
                    body,
                )
                if role_m:
                    raw_role = role_m.group(1).strip()
                    paren = (role_m.group(2) or "").strip()
                    if raw_role and not raw_role.startswith("PCN"):
                        if "（" not in raw_role and "(" not in raw_role:
                            org, role_title = _split_org_and_role(raw_role)
                    if paren:
                        # Look for numeric employee ID in backticks
                        emp_m = re.search(r"`(\d{5,12})`", paren)
                        if emp_m:
                            employee_id = emp_m.group(1)
                        mgr_m = re.search(r"主管\s*(?:\[\[([^\]]+)\]\]|([^\s，,）)]+))", paren)
                        if mgr_m:
                            manager_name = (mgr_m.group(1) or mgr_m.group(2) or "").strip()
                        # Explicit org in parentheses like `公司副总裁（经营管理团队）`
                        if not org and re.search(r"(经营管理团队|产品业务部)", paren):
                            org = paren
                        alias_m = re.search(r"重名[“\"]([^”\"]+)[”\"]", paren)
                        if alias_m:
                            aliases.append(alias_m.group(1).strip())

                scope = "placeholder" if _is_placeholder_name(name) else "work"
                pending_entries.append(
                    {
                        "name": name,
                        "person_id": person_id,
                        "scope": scope,
                        "employee_id": employee_id,
                        "org": org,
                        "role_title": role_title,
                        "manager_name": manager_name,
                        "aliases": aliases,
                        "evidence_refs": meeting_refs,
                        "effective_date": latest_ref_date,
                    }
                )

    return {
        "vault_path": str(vault),
        "active_cards": active_cards,
        "pending_entries": pending_entries,
    }


def seed_from_obsidian(config: AppConfig, *, apply: bool = False) -> dict[str, object]:
    """Seed zero-ambiguity profiles & initial role history from Obsidian index & active cards.

    Strictly refuses auto-merging near-duplicates or guessing unverified scopes/roles.
    """
    vault = config.knowledge_vault
    if vault is None or not vault.is_dir():
        raise ValueError("未配置有效的 knowledge.vault")

    parsed = parse_seed_roster_from_obsidian_index(vault)
    conn = connect(config.database_path)
    try:
        initialize(conn)
        persons_by_id = {
            str(r["person_id"]): dict(r)
            for r in fetch_all(conn, "select * from persons where person_type in ('contact', 'self')")
        }
        persons_by_name: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for pr in persons_by_id.values():
            persons_by_name[_normalize_key(pr["display_name"])].append(pr)

        bound_active: list[dict[str, object]] = []
        seeded_roster: list[dict[str, object]] = []
        seeded_roles: list[dict[str, object]] = []
        skipped: list[dict[str, object]] = []

        if apply:
            conn.execute("begin immediate")
        now = _now_utc()

        # 1. Bind existing active individual person cards
        for card in parsed["active_cards"]:
            if card["entity_granularity"] == "group":
                skipped.append({"name": card["name"], "reason": "group_card_requires_manual_member_mapping"})
                continue
            pid = str(card["pcn_person_id"] or "")
            if pid and pid in persons_by_id:
                target = persons_by_id[pid]
            else:
                hits = persons_by_name.get(_normalize_key(str(card["name"])), [])
                if len(hits) != 1:
                    skipped.append({"name": card["name"], "reason": f"ambiguous_or_missing_in_db (hits={len(hits)})"})
                    continue
                target = hits[0]
                pid = str(target["person_id"])

            bound_active.append(
                {
                    "person_id": pid,
                    "display_name": str(target["display_name"]),
                    "obsidian_card_path": card["obsidian_card_path"],
                }
            )
            if apply:
                prof = _ensure_profile_row(conn, pid, now=now)
                merged_aliases = _dedupe_strs([*json.loads(prof["aliases_json"] or "[]"), *(card["aliases"] or [])])
                merged_projects = _dedupe_strs([*json.loads(prof["projects_json"] or "[]"), *(card["projects"] or [])])
                conn.execute(
                    """
                    update person_profiles
                    set scope = case when scope = 'unclassified' then ? else scope end,
                        profile_tier = 'active',
                        obsidian_card_path = ?,
                        employee_id = case when employee_id = '' then ? else employee_id end,
                        aliases_json = ?,
                        projects_json = ?,
                        updated_at = ?
                    where person_id = ?
                    """,
                    (
                        str(card["scope"] or "work"),
                        str(card["obsidian_card_path"]),
                        str(card["employee_id"] or ""),
                        json.dumps(merged_aliases, ensure_ascii=False),
                        json.dumps(merged_projects, ensure_ascii=False),
                        now,
                        pid,
                    ),
                )
                if card["org"] or card["role_title"] or card["manager_name"]:
                    has_role = conn.execute(
                        "select 1 from person_role_history where person_id = ? limit 1",
                        (pid,),
                    ).fetchone()
                    if not has_role:
                        eff = str(card["role_effective_from"] or card["updated"] or _today_cn())[:10]
                        mgr_hits = persons_by_name.get(_normalize_key(str(card["manager_name"] or "")), [])
                        mgr_pid = str(mgr_hits[0]["person_id"]) if len(mgr_hits) == 1 else None
                        conn.execute(
                            """
                            insert into person_role_history (
                              role_history_id, person_id, org, role_title, manager_person_id, manager_name,
                              valid_from, valid_to, change_reason, source, evidence_ref, created_at, updated_at
                            ) values (?, ?, ?, ?, ?, ?, ?, null, 'initial', 'obsidian_seed', ?, ?, ?)
                            """,
                            (
                                f"prh_{uuid4().hex[:16]}",
                                pid,
                                str(card["org"] or ""),
                                str(card["role_title"] or ""),
                                mgr_pid,
                                str(card["manager_name"] or ""),
                                eff,
                                str(card["obsidian_card_path"]),
                                now,
                                now,
                            ),
                        )
                        seeded_roles.append({"person_id": pid, "name": target["display_name"], "org": card["org"], "role_title": card["role_title"]})

        # 2. Seed unambiguous pending entries from 人物模型索引.md
        for entry in parsed["pending_entries"]:
            pid = str(entry["person_id"] or "")
            if pid and pid in persons_by_id:
                target = persons_by_id[pid]
            elif not pid:
                hits = persons_by_name.get(_normalize_key(str(entry["name"])), [])
                if len(hits) != 1:
                    skipped.append({"name": entry["name"], "reason": f"unmatched_or_ambiguous (hits={len(hits)})"})
                    continue
                target = hits[0]
                pid = str(target["person_id"])
            else:
                skipped.append({"name": entry["name"], "reason": f"person_id {pid} not in persons table"})
                continue

            tier = "excluded" if entry["scope"] == "placeholder" else "roster"
            seeded_roster.append(
                {
                    "person_id": pid,
                    "display_name": str(target["display_name"]),
                    "scope": entry["scope"],
                    "profile_tier": tier,
                    "employee_id": entry["employee_id"],
                    "org": entry["org"],
                    "role_title": entry["role_title"],
                    "manager_name": entry["manager_name"],
                }
            )
            if apply:
                prof = _ensure_profile_row(conn, pid, now=now)
                merged_aliases = _dedupe_strs([*json.loads(prof["aliases_json"] or "[]"), *(entry["aliases"] or [])])
                conn.execute(
                    """
                    update person_profiles
                    set scope = case when scope = 'unclassified' then ? else scope end,
                        profile_tier = case when obsidian_card_path = '' then ? else profile_tier end,
                        employee_id = case when employee_id = '' then ? else employee_id end,
                        aliases_json = ?,
                        updated_at = ?
                    where person_id = ?
                    """,
                    (
                        str(entry["scope"]),
                        tier,
                        str(entry["employee_id"] or ""),
                        json.dumps(merged_aliases, ensure_ascii=False),
                        now,
                        pid,
                    ),
                )
                if entry["org"] or entry["role_title"] or entry["manager_name"]:
                    has_role = conn.execute(
                        "select 1 from person_role_history where person_id = ? limit 1",
                        (pid,),
                    ).fetchone()
                    if not has_role:
                        eff = str(entry["effective_date"] or "2026-11-25")[:10]
                        mgr_hits = persons_by_name.get(_normalize_key(str(entry["manager_name"] or "")), [])
                        mgr_pid = str(mgr_hits[0]["person_id"]) if len(mgr_hits) == 1 else None
                        ev_ref = ", ".join(f"[[{r}]]" for r in (entry["evidence_refs"] or [])[:3])
                        conn.execute(
                            """
                            insert into person_role_history (
                              role_history_id, person_id, org, role_title, manager_person_id, manager_name,
                              valid_from, valid_to, change_reason, source, evidence_ref, created_at, updated_at
                            ) values (?, ?, ?, ?, ?, ?, ?, null, 'initial', 'obsidian_seed', ?, ?, ?)
                            """,
                            (
                                f"prh_{uuid4().hex[:16]}",
                                pid,
                                str(entry["org"] or ""),
                                str(entry["role_title"] or ""),
                                mgr_pid,
                                str(entry["manager_name"] or ""),
                                eff,
                                ev_ref,
                                now,
                                now,
                            ),
                        )
                        seeded_roles.append(
                            {
                                "person_id": pid,
                                "name": str(target["display_name"]),
                                "org": entry["org"],
                                "role_title": entry["role_title"],
                                "valid_from": eff,
                            }
                        )

        if apply:
            conn.commit()
        return {
            "dry_run": not apply,
            "bound_active_count": len(bound_active),
            "seeded_roster_count": len(seeded_roster),
            "seeded_roles_count": len(seeded_roles),
            "skipped_count": len(skipped),
            "bound_active": bound_active,
            "seeded_roster": seeded_roster,
            "seeded_roles": seeded_roles,
            "skipped": skipped,
        }
    except BaseException:
        if apply:
            conn.rollback()
        raise
    finally:
        conn.close()


# ---- Optional read-only DingTalk Contact prior adapter ----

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


def _run_dws_contact_lookup(name: str, *, timeout_seconds: float = 20.0) -> list[dict[str, Any]]:
    dws_bin = _find_dws_binary()
    if not dws_bin:
        raise RuntimeError("未检测到 dws CLI（钉钉插件），无法查询钉钉通讯录先验")
    cmd = [dws_bin, "contact", "+lookup", "--name", str(name).strip(), "--format", "json"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_seconds)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise RuntimeError(f"dws contact +lookup 失败 (exit {proc.returncode}): {detail}")
    raw = proc.stdout.strip()
    if not raw:
        return []
    parsed = json.loads(raw)
    if isinstance(parsed, dict) and parsed.get("error"):
        raise RuntimeError(f"dws contact +lookup 返回错误: {parsed['error']}")
    if isinstance(parsed, dict) and isinstance(parsed.get("result"), list):
        return [x for x in parsed["result"] if isinstance(x, dict)]
    if isinstance(parsed, list):
        return [x for x in parsed if isinstance(x, dict)]
    return []


def lookup_dingtalk_contact(name: str, *, fetcher=None) -> dict[str, object]:
    """Read-only DingTalk contact lookup returning normalized org/title/manager/employee_id candidates."""
    fetch_fn = fetcher or _run_dws_contact_lookup
    rows = fetch_fn(str(name).strip())
    matches: list[dict[str, object]] = []
    for row in rows:
        emp = row.get("orgEmployeeModel") if isinstance(row.get("orgEmployeeModel"), dict) else row
        if not isinstance(emp, dict):
            continue
        depts = emp.get("depts") if isinstance(emp.get("depts"), list) else []
        dept_name = ""
        dept_path = ""
        if depts and isinstance(depts[0], dict):
            dept_name = str(depts[0].get("deptName") or "").strip()
            dept_path = str(depts[0].get("deptPathName") or "").strip()
        matches.append(
            {
                "name": str(emp.get("orgUserName") or emp.get("name") or name).strip(),
                "employee_id": str(emp.get("jobNumber") or emp.get("orgUserId") or "").strip(),
                "org": dept_name,
                "dept_path": dept_path,
                "role_title": str(emp.get("orgTitle") or "").strip(),
                "manager_name": str(emp.get("orgMasterDisplayName") or "").strip(),
                "manager_user_id": str(emp.get("orgMasterUserId") or "").strip(),
            }
        )
    return {
        "query": str(name).strip(),
        "match_count": len(matches),
        "unique_match": matches[0] if len(matches) == 1 else None,
        "matches": matches,
    }
