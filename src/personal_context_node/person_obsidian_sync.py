# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Deterministic DB -> Obsidian Dual-Zone Projection for Person/Relationship Models & Roster Index.

Design contracts:
1. SQLite (`person_profiles`, `person_role_history`, `person_delta_ledger`) is the sole truth for hard org/role attributes.
2. Managed blocks (`<!-- pcn:facts:start/end -->`, `<!-- pcn:cooccurrence:start/end -->`, `<!-- pcn:roster:start/end -->`)
   are deterministically regenerated; everything outside them (cognitive prose, `updated`, `date`, `description`, custom tags)
   is preserved byte-for-byte.
3. All YAML frontmatter emitted here is strictly flat (no nested objects; empty strings quoted as `""`; empty lists as `[]`).
4. Real vault mutations always route through `obsidian_deposit_gate.submit_obsidian_proposal`.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from personal_context_node.config import AppConfig
from personal_context_node.obsidian_bridge import extract_obsidian_glossary
from personal_context_node.obsidian_deposit_gate import submit_obsidian_proposal
from personal_context_node.person_registry import (
    _collect_work_meeting_participation,
    _format_profile_row,
    _format_role_row,
    _normalize_key,
    audit_person_registry,
    compute_cooccurrence_signals,
    is_role_change_requiring_review,
    resolve_canonical_person_id,
)
from personal_context_node.storage.sqlite import connect, fetch_all, initialize

PERSON_MODEL_SCHEMA_VERSION = "person-model/v2"
RELATIONSHIP_MODEL_SCHEMA_VERSION = "relationship-model/v2"

FACTS_ANCHOR_HEADING = "## 事实档案与证据锚点"
COOCCURRENCE_ANCHOR_HEADING = "## 共现证据锚点"
ROSTER_ANCHOR_HEADING = "## Tier-0 受控花名册与升格队列（PCN 自动维护）"

_CN_TZ = timezone(timedelta(hours=8))
_FM_FULL_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", re.S)
_WIKILINK_RE = re.compile(r"\[\[([^\]\|#]+)(?:#[^\]\|]*)?(?:\|[^\]]*)?\]\]")
_SYNC_FM_DATE_RE = re.compile(r'^(facts_synced_at:\s*)"?\d{4}-\d{2}-\d{2}"?$', re.M)
_SYNC_BLOCK_DATE_RE = re.compile(r"(- \*\*受控投影基准\*\*：`)\d{4}-\d{2}-\d{2}(`)")
_SYNC_ROSTER_DATE_RE = re.compile(r"(> 以下名单由 `v2c` 于 `)\d{4}-\d{2}-\d{2}(`)")
_SYNC_REL_DAYS_RE = re.compile(r"(> \[!warning\] \*\*关系卡陈旧提醒\*\*：距认知区最近更新已有 `)\d+(` 天)")


def _normalize_sync_timestamps(text: str) -> str:
    """Strip pure projection-date stamps so cross-day runs with identical facts produce zero noisy diffs."""
    out = _SYNC_FM_DATE_RE.sub(r"\1<SYNC_DATE>", text)
    out = _SYNC_BLOCK_DATE_RE.sub(r"\1<SYNC_DATE>\2", out)
    out = _SYNC_ROSTER_DATE_RE.sub(r"\1<SYNC_DATE>\2", out)
    out = _SYNC_REL_DAYS_RE.sub(r"\1<DAYS>\2", out)
    return out

PERSON_FM_KEY_ORDER = (
    "title",
    "type",
    "status",
    "schema_version",
    "profile_tier",
    "date",
    "updated",
    "description",
    "superseded_by",
    "pcn_person_id",
    "pcn_person_ids",
    "entity_granularity",
    "scope",
    "org",
    "role_title",
    "manager",
    "role_effective_from",
    "employee_id",
    "projects",
    "aliases",
    "facts_synced_at",
    "last_seen",
    "sessions_count",
    "tags",
)

RELATIONSHIP_FM_KEY_ORDER = (
    "title",
    "type",
    "status",
    "schema_version",
    "date",
    "updated",
    "description",
    "superseded_by",
    "participants",
    "pcn_person_ids",
    "last_co_seen",
    "co_sessions",
    "tags",
)


def _today_cn() -> str:
    return datetime.now(_CN_TZ).strftime("%Y-%m-%d")


def _parse_flat_frontmatter_ordered(text: str) -> tuple[list[tuple[str, Any]], str]:
    """Parse flat YAML frontmatter preserving key order and exact body text after `---`."""
    m = _FM_FULL_RE.match(text)
    if not m:
        return [], text
    fm_block, body = m.group(1), m.group(2)
    items: list[tuple[str, Any]] = []
    index_by_key: dict[str, int] = {}
    current_list_key: str | None = None

    for raw_line in fm_block.splitlines():
        list_m = re.match(r"^\s+-\s+(.*)$", raw_line)
        if list_m and current_list_key is not None:
            val = list_m.group(1).strip().strip('"').strip("'")
            if val:
                idx = index_by_key[current_list_key]
                cur = items[idx][1]
                if isinstance(cur, list):
                    cur.append(val)
            continue
        kv_m = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", raw_line)
        if not kv_m:
            continue
        key = kv_m.group(1).strip()
        val_raw = kv_m.group(2).strip()
        parsed_val: Any
        if val_raw == "":
            parsed_val = []
            current_list_key = key
        elif val_raw == "[]":
            parsed_val = []
            current_list_key = None
        elif val_raw.startswith("[") and val_raw.endswith("]"):
            parsed_val = [x.strip().strip('"').strip("'") for x in val_raw[1:-1].split(",") if x.strip()]
            current_list_key = None
        else:
            if not (val_raw.startswith('"') or val_raw.startswith("'")):
                val_raw = val_raw.split(" #", 1)[0].strip()
            parsed_val = val_raw.strip('"').strip("'")
            current_list_key = None

        if key in index_by_key:
            items[index_by_key[key]] = (key, parsed_val)
        else:
            index_by_key[key] = len(items)
            items.append((key, parsed_val))

    return items, body


def _needs_yaml_quotes(s: str) -> bool:
    if s == "":
        return True
    if s != s.strip():
        return True
    if s.lower() in {"true", "false", "null", "none", "~"}:
        return True
    if any(ch in s for ch in (":", "#", "[", "]", "{", "}", '"', "'", "\n", "\r", "*", "&", "!", "|", ">")):
        return True
    return False


def _serialize_flat_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    s = "" if value is None else str(value).replace("\r", " ").replace("\n", " ").strip()
    if _needs_yaml_quotes(s):
        escaped = s.replace('"', "")
        return f'"{escaped}"'
    return s


def _serialize_flat_frontmatter(entries: list[tuple[str, Any]], *, key_order: tuple[str, ...] = ()) -> str:
    """Serialize ordered flat key-value pairs cleanly so both `obsidian_bridge` and `vault_lint` parse identically."""
    ordered: list[tuple[str, Any]] = []
    seen: set[str] = set()
    by_key = dict(entries)

    for k in key_order:
        if k in by_key:
            ordered.append((k, by_key[k]))
            seen.add(k)
    for k, v in entries:
        if k not in seen:
            ordered.append((k, v))
            seen.add(k)

    lines: list[str] = ["---"]
    for key, val in ordered:
        if isinstance(val, dict):
            raise ValueError(f"FM-NESTED: frontmatter 键 '{key}' 禁止嵌套对象")
        if isinstance(val, (list, tuple)):
            items = [str(x).strip() for x in val if str(x).strip()]
            if not items:
                lines.append(f"{key}: []")
            else:
                lines.append(f"{key}:")
                for item in items:
                    lines.append(f"  - {_serialize_flat_scalar(item)}")
        else:
            lines.append(f"{key}: {_serialize_flat_scalar(val)}")
    lines.append("---")
    return "\n".join(lines)


def update_flat_frontmatter(
    text: str,
    updates: dict[str, Any],
    *,
    key_order: tuple[str, ...] = PERSON_FM_KEY_ORDER,
) -> str:
    """Update specified frontmatter keys while preserving unmanaged keys and exact body bytes."""
    entries, body = _parse_flat_frontmatter_ordered(text)
    merged: dict[str, Any] = dict(entries)
    keys_seq = [k for k, _ in entries]
    for k, v in updates.items():
        if isinstance(v, dict):
            raise ValueError(f"FM-NESTED: frontmatter 键 '{k}' 禁止嵌套对象")
        if k not in merged:
            keys_seq.append(k)
        merged[k] = v
    rebuilt_entries = [(k, merged[k]) for k in keys_seq]
    fm_str = _serialize_flat_frontmatter(rebuilt_entries, key_order=key_order)
    if body.startswith("\n"):
        return f"{fm_str}{body}"
    return f"{fm_str}\n{body}"


def replace_managed_block(
    body: str,
    block_name: str,
    new_inner: str,
    *,
    anchor_heading: str | None = None,
    create_if_missing: bool = False,
) -> str:
    """Replace `<!-- pcn:{block_name}:start/end -->` content while preserving surrounding bytes byte-for-byte."""
    start_marker = f"<!-- pcn:{block_name}:start -->"
    end_marker = f"<!-- pcn:{block_name}:end -->"

    start_positions = [m.start() for m in re.finditer(re.escape(start_marker), body)]
    end_positions = [m.start() for m in re.finditer(re.escape(end_marker), body)]

    if len(start_positions) == 0 and len(end_positions) == 0:
        if not create_if_missing:
            raise ValueError(f"MANAGED-BLOCK-MISSING: 缺少受控块 {start_marker}")
        block_text = f"{start_marker}\n{new_inner.strip()}\n{end_marker}"
        if anchor_heading and anchor_heading in body:
            anchor_idx = body.find(anchor_heading)
            line_end = body.find("\n", anchor_idx)
            if line_end == -1:
                return f"{body}\n\n{block_text}\n"
            return f"{body[: line_end + 1]}\n{block_text}\n{body[line_end + 1 :]}"
        heading_prefix = f"{anchor_heading}\n\n" if anchor_heading else ""
        if body.endswith("\n\n"):
            return f"{body}{heading_prefix}{block_text}\n"
        if body.endswith("\n"):
            return f"{body}\n{heading_prefix}{block_text}\n"
        return f"{body}\n\n{heading_prefix}{block_text}\n"

    if len(start_positions) != 1 or len(end_positions) != 1 or start_positions[0] >= end_positions[0]:
        raise ValueError(
            f"MANAGED-BLOCK-BROKEN: 托管区块 '{block_name}' 起止标记不成对或乱序 "
            f"(starts={len(start_positions)}, ends={len(end_positions)})"
        )

    s_idx = start_positions[0]
    e_end = end_positions[0] + len(end_marker)
    replacement = f"{start_marker}\n{new_inner.strip()}\n{end_marker}"
    return f"{body[:s_idx]}{replacement}{body[e_end:]}"


def _vault_note_stems(vault: Path | None) -> set[str]:
    stems: set[str] = set()
    if vault is None or not vault.is_dir():
        return stems
    for md in vault.rglob("*.md"):
        if any(part.startswith(".") for part in md.relative_to(vault).parts):
            continue
        stems.add(md.stem)
        stems.add(md.relative_to(vault).with_suffix("").as_posix())
    return stems


def _safe_wikilink(target: str, known_stems: set[str]) -> str:
    clean = str(target or "").strip()
    if not clean:
        return "—"
    if clean.startswith("[[") and clean.endswith("]]"):
        inner = clean[2:-2].split("|", 1)[0].split("#", 1)[0].strip()
        if inner in known_stems:
            return clean
        return f"`{inner}`"
    no_ext = clean[:-3] if clean.endswith(".md") else clean
    stem = Path(no_ext).name
    if no_ext in known_stems or stem in known_stems:
        return f"[[{stem}]]"
    return f"`{stem}`"


def _sanitize_evidence_text(raw: str, known_stems: set[str]) -> str:
    text = str(raw or "").strip()
    if not text:
        return "—"

    def _repl(match: re.Match[str]) -> str:
        inner = match.group(1).strip()
        if inner in known_stems or Path(inner).name in known_stems:
            return match.group(0)
        return f"`{inner}`"

    sanitized = _WIKILINK_RE.sub(_repl, text)
    if sanitized == text and text.endswith(".md"):
        return _safe_wikilink(text, known_stems)
    return sanitized.replace("|", "\\|")


def render_person_facts_block(
    *,
    profile: dict[str, Any],
    current_role: dict[str, Any] | None,
    role_history: list[dict[str, Any]],
    meeting_stats: dict[str, Any],
    card_updated: str = "",
    known_stems: set[str] | None = None,
    sync_date: str | None = None,
) -> str:
    """Render deterministic Markdown for `<!-- pcn:facts:start/end -->` (including SCD2 history table)."""
    stems = known_stems or set()
    today = sync_date or _today_cn()
    pid = str(profile["person_id"])
    emp_id = str(profile.get("employee_id") or "") or "—"
    scope = str(profile.get("scope") or "unclassified")
    tier = str(profile.get("profile_tier") or "roster")
    projects = [str(p) for p in (profile.get("projects") or []) if str(p).strip()]
    aliases = [str(a) for a in (profile.get("aliases") or []) if str(a).strip()]

    org = str(current_role.get("org") or "") if current_role else ""
    role_title = str(current_role.get("role_title") or "") if current_role else ""
    mgr_name = str(current_role.get("manager_name") or "") if current_role else ""
    eff_from = str(current_role.get("valid_from") or "") if current_role else ""

    lines: list[str] = []
    if is_role_change_requiring_review(current_role, history_count=len(role_history), card_updated=card_updated):
        lines.append(
            f"> [!warning] **任职变动复核提醒**：PCN 记录该成员已于 `{eff_from}` 发生任职/组织变动，"
            f"晚于本卡认知区更新日 `{card_updated[:10]}`；请人工核对「当前职责与关注焦点」「稳定决策侧写」「近期演进与待验证假设」"
            "中关于其当前职责与协作重心的描述，并在确认后更新 `updated`。"
        )
        lines.append("")

    mgr_display = _safe_wikilink(mgr_name, stems) if mgr_name else "—"
    lines.extend(
        [
            f"- **PCN 身份**：`{pid}`｜`scope={scope}`｜`tier={tier}`｜工号：`{emp_id}`",
            f"- **现任组织/职务**：{org or '—'} / {role_title or '—'}（生效日：`{eff_from or '—'}`；直接主管：{mgr_display}）",
            f"- **关联项目 / 别名**：{'、'.join(projects) if projects else '—'} ｜ 别名：{'、'.join(aliases) if aliases else '—'}",
            f"- **语音出席统计**：已定稿工作会议 **{int(meeting_stats.get('finalized_work_meetings') or 0)}** 场｜"
            f"总会话 **{int(meeting_stats.get('total_sessions') or 0)}** 场｜"
            f"已确认发言 **{int(meeting_stats.get('confirmed_segments') or 0)}** 段｜"
            f"最近活跃：`{meeting_stats.get('last_seen') or '—'}`",
            "",
            "### 任职变动履历（SCD Type 2）",
            "",
            "| 起算日 | 失效日 | 组织/部门 | 岗位/角色 | 直接主管 | 变更原因 | 证据来源 |",
            "|---|---|---|---|---|---|---|",
        ]
    )

    if role_history:
        for rh in role_history:
            v_from = str(rh.get("valid_from") or "—")
            v_to = str(rh.get("valid_to") or "现任")
            r_org = str(rh.get("org") or "—").replace("|", "\\|")
            r_title = str(rh.get("role_title") or "—").replace("|", "\\|")
            r_mgr = _safe_wikilink(str(rh.get("manager_name") or ""), stems) if rh.get("manager_name") else "—"
            reason = str(rh.get("change_reason") or "—")
            ev = _sanitize_evidence_text(str(rh.get("evidence_ref") or rh.get("source") or ""), stems)
            lines.append(f"| {v_from} | {v_to} | {r_org} | {r_title} | {r_mgr} | {reason} | {ev} |")
    else:
        lines.append("| — | — | — | 暂无 PCN 任职记录 | — | — | — |")

    recent_logs = [str(x) for x in (meeting_stats.get("recent_meeting_logs") or []) if str(x).strip()]
    if recent_logs:
        formatted_logs = "、".join(_safe_wikilink(p, stems) for p in recent_logs[:5])
        lines.extend(["", f"- **近期已定稿工作日志**：{formatted_logs}"])

    lines.extend(["", f"- **受控投影基准**：`{today}`（由 `v2c` 单向同步；仅更新事实块，保留认知正文与 `updated`）"])
    return "\n".join(lines)


def sync_person_card_text(
    existing_text: str,
    *,
    profile: dict[str, Any],
    current_role: dict[str, Any] | None,
    role_history: list[dict[str, Any]],
    meeting_stats: dict[str, Any],
    known_stems: set[str] | None = None,
    sync_date: str | None = None,
) -> dict[str, object]:
    """Project `person_profiles` + SCD2 `person_role_history` onto a person card without overwriting cognitive prose."""
    today = sync_date or _today_cn()
    entries, _ = _parse_flat_frontmatter_ordered(existing_text)
    fm_map = dict(entries)
    card_updated = str(fm_map.get("updated") or fm_map.get("date") or "")[:10]

    org = str(current_role.get("org") or "") if current_role else ""
    role_title = str(current_role.get("role_title") or "") if current_role else ""
    mgr_name = str(current_role.get("manager_name") or "") if current_role else ""
    eff_from = str(current_role.get("valid_from") or "") if current_role else ""

    updates: dict[str, Any] = {
        "schema_version": PERSON_MODEL_SCHEMA_VERSION,
        "profile_tier": str(profile.get("profile_tier") or "active"),
        "pcn_person_id": str(profile["person_id"]),
        "entity_granularity": str(profile.get("entity_granularity") or "individual"),
        "scope": str(profile.get("scope") or "work"),
        "org": org,
        "role_title": role_title,
        "manager": mgr_name,
        "role_effective_from": eff_from,
        "employee_id": str(profile.get("employee_id") or ""),
        "projects": list(profile.get("projects") or []),
        "aliases": list(profile.get("aliases") or []),
        "facts_synced_at": today,
        "last_seen": str(meeting_stats.get("last_seen") or ""),
        "sessions_count": int(meeting_stats.get("finalized_work_meetings") or 0),
    }

    with_fm = update_flat_frontmatter(existing_text, updates, key_order=PERSON_FM_KEY_ORDER)
    _, body = _parse_flat_frontmatter_ordered(with_fm)
    facts_inner = render_person_facts_block(
        profile=profile,
        current_role=current_role,
        role_history=role_history,
        meeting_stats=meeting_stats,
        card_updated=card_updated,
        known_stems=known_stems,
        sync_date=today,
    )
    new_body = replace_managed_block(
        body,
        "facts",
        facts_inner,
        anchor_heading=FACTS_ANCHOR_HEADING,
        create_if_missing=True,
    )
    fm_header, _ = _parse_flat_frontmatter_ordered(with_fm)
    fm_prefix = _serialize_flat_frontmatter(fm_header, key_order=PERSON_FM_KEY_ORDER)
    sep = "" if new_body.startswith("\n") else "\n"
    final_text = f"{fm_prefix}{sep}{new_body}"
    stale_role_review = is_role_change_requiring_review(
        current_role, history_count=len(role_history), card_updated=card_updated
    )
    substantive_changed = _normalize_sync_timestamps(final_text) != _normalize_sync_timestamps(existing_text)
    return {
        "content": final_text if substantive_changed else existing_text,
        "changed": substantive_changed,
        "stale_cognitive_alert": stale_role_review,
        "card_updated": card_updated,
        "role_effective_from": eff_from,
    }


def render_relationship_cooccurrence_block(
    *,
    signal: dict[str, Any],
    known_stems: set[str] | None = None,
    sync_date: str | None = None,
) -> str:
    """Render deterministic Markdown for relationship `<!-- pcn:cooccurrence:start/end -->`."""
    stems = known_stems or set()
    today = sync_date or _today_cn()
    participants = [str(p) for p in (signal.get("participants") or []) if str(p).strip()]
    pids = [str(p) for p in (signal.get("pcn_person_ids") or []) if str(p).strip()]
    co_sessions = int(signal.get("co_sessions") or 0)
    last_co = str(signal.get("last_co_seen") or signal.get("last_co_date") or "") or "—"
    new_since = int(signal.get("new_co_sessions_since_updated") or 0)
    days_idle = signal.get("days_since_updated")
    is_stale = bool(signal.get("is_stale"))

    lines: list[str] = []
    if is_stale:
        lines.append(
            f"> [!warning] **关系卡陈旧提醒**：距认知区最近更新已有 `{days_idle}` 天，"
            f"期间新增共现工作会议 **{new_since}** 场，建议结合近期纪要复核双方合作模式与边界。"
        )
        lines.append("")

    part_links = "、".join(_safe_wikilink(p, stems) for p in participants) if participants else "—"
    pid_str = "、".join(f"`{p}`" for p in pids) if pids else "待绑定"
    logs = [str(x) for x in (signal.get("recent_meeting_logs") or []) if str(x).strip()]
    log_str = "、".join(_safe_wikilink(p, stems) for p in logs[:5]) if logs else "—"

    lines.extend(
        [
            f"- **参与方**：{part_links}（PCN ID：{pid_str}）",
            f"- **共现频次**：已定稿工作会议共 **{co_sessions}** 场（更新后新增：{new_since} 场）",
            f"- **最近共现日**：`{last_co}`",
            f"- **近期共现会议**：{log_str}",
            f"- **受控投影基准**：`{today}`（由 `v2c` 单向同步；保留关系认知正文与 `updated`）",
        ]
    )
    return "\n".join(lines)


def sync_relationship_card_text(
    existing_text: str,
    *,
    signal: dict[str, Any],
    known_stems: set[str] | None = None,
    sync_date: str | None = None,
) -> dict[str, object]:
    """Project co-occurrence evidence onto a relationship-model card while preserving narrative prose."""
    today = sync_date or _today_cn()
    updates: dict[str, Any] = {
        "schema_version": RELATIONSHIP_MODEL_SCHEMA_VERSION,
        "participants": list(signal.get("participants") or []),
        "pcn_person_ids": list(signal.get("pcn_person_ids") or []),
        "last_co_seen": str(signal.get("last_co_date") or signal.get("last_co_seen") or ""),
        "co_sessions": int(signal.get("co_sessions") or 0),
    }
    with_fm = update_flat_frontmatter(existing_text, updates, key_order=RELATIONSHIP_FM_KEY_ORDER)
    fm_header, body = _parse_flat_frontmatter_ordered(with_fm)
    co_inner = render_relationship_cooccurrence_block(
        signal=signal,
        known_stems=known_stems,
        sync_date=today,
    )
    new_body = replace_managed_block(
        body,
        "cooccurrence",
        co_inner,
        anchor_heading=COOCCURRENCE_ANCHOR_HEADING,
        create_if_missing=True,
    )
    fm_prefix = _serialize_flat_frontmatter(fm_header, key_order=RELATIONSHIP_FM_KEY_ORDER)
    sep = "" if new_body.startswith("\n") else "\n"
    final_text = f"{fm_prefix}{sep}{new_body}"
    substantive_changed = _normalize_sync_timestamps(final_text) != _normalize_sync_timestamps(existing_text)
    return {
        "content": final_text if substantive_changed else existing_text,
        "changed": substantive_changed,
        "is_stale": bool(signal.get("is_stale")),
    }


def render_index_roster_block(
    *,
    audit_data: dict[str, Any],
    known_stems: set[str] | None = None,
    sync_date: str | None = None,
) -> str:
    """Render Tier-0 lightweight roster & Tier-1 promotion queue inside `<!-- pcn:roster:start/end -->`."""
    stems = known_stems or set()
    today = sync_date or _today_cn()
    summary = audit_data.get("summary") or {}
    promo = list(audit_data.get("promotion_candidates") or [])
    roster = list(audit_data.get("roster_contacts") or [])
    role_reviews = list(audit_data.get("role_review_needed") or [])

    lines: list[str] = [
        f"> 以下名单由 `v2c` 于 `{today}` 从本地 `personal_context.sqlite` 单向投影生成；",
        "> 未达 3 场已定稿工作会议且未人工置顶（`pinned_active=1`）的联系人仅在下方 Tier-0 花名册维护，不单独创建人物卡。",
        "",
        "| 统计项 | 当前计数 | 说明 |",
        "|---|---|---|",
        f"| 已纳管联系人总数 | {int(summary.get('total_contacts') or 0)} | 排除合并失效与非人声占位行 |",
        f"| Tier-1 主动人物卡（active） | {int(summary.get('active_cards_count') or 0)} | `人物模型/人物/*.md` 独立维护 |",
        f"| 待升格主动卡队列 | {int(summary.get('promotion_candidates_count') or 0)} | 已达 ≥3 场已定稿工作会议或人工置顶 |",
        f"| Tier-0 轻量花名册 | {int(summary.get('roster_contacts_count') or 0)} | 1–2 场已定稿工作会议联系人 |",
        f"| 待人工分类联系人（unclassified） | {int(summary.get('unclassified_count') or 0)} | 见分诊报告，不猜测或自动合并 |",
        f"| 任职变动待复核认知区 | {int(summary.get('role_review_needed_count') or 0)} | `role_effective_from > card.updated` |",
        f"| 疑似同音重名待裁决 | {int(summary.get('suspected_duplicates_count') or 0)} | 禁止自动合并，须人工裁决 |",
        "",
        "### 1. 待升格主动卡队列（≥3 场已定稿工作会议或置顶）",
        "",
        "| 姓名 | PCN ID | Scope | 组织 / 岗位 | 已定稿会议数 | 最近活跃 | 建议动作 |",
        "|---|---|---|---|---:|---|---|",
    ]
    if promo:
        for p in promo:
            name = str(p["display_name"])
            name_cell = f"[[{name}]]" if name in stems else name
            org_role = " / ".join(x for x in (str(p.get("org") or ""), str(p.get("role_title") or "")) if x) or "待核实"
            pin_note = "（已置顶）" if p.get("pinned_active") else ""
            lines.append(
                f"| {name_cell} | `{p['person_id']}` | {p.get('scope')} | {org_role} | "
                f"{int(p.get('finalized_work_meetings') or 0)}{pin_note} | `{p.get('last_seen') or '—'}` | "
                "补齐证据后生成 active 卡 |"
            )
    else:
        lines.append("| — | — | — | 暂无待升格人员 | 0 | — | — |")

    lines.extend(
        [
            "",
            "### 2. Tier-0 轻量花名册（1–2 场已定稿工作会议）",
            "",
            "| 姓名 | PCN ID | Scope | 组织 / 岗位 | 主管 | 工号 | 会议数 | 最近活跃 | 证据线索 |",
            "|---|---|---|---|---|---|---:|---|---|",
        ]
    )
    if roster:
        for r in roster:
            name = str(r["display_name"])
            org_role = " / ".join(x for x in (str(r.get("org") or ""), str(r.get("role_title") or "")) if x) or "—"
            mgr = _safe_wikilink(str(r.get("manager_name") or ""), stems) if r.get("manager_name") else "—"
            emp = f"`{r['employee_id']}`" if r.get("employee_id") else "—"
            logs = [str(x) for x in (r.get("recent_meeting_logs") or []) if str(x).strip()]
            ev = "、".join(_safe_wikilink(lk, stems) for lk in logs[:2]) if logs else "—"
            lines.append(
                f"| {name} | `{r['person_id']}` | {r.get('scope')} | {org_role} | {mgr} | {emp} | "
                f"{int(r.get('finalized_work_meetings') or 0)} | `{r.get('last_seen') or '—'}` | {ev} |"
            )
    else:
        lines.append("| — | — | — | — | — | — | 0 | — | — |")

    if role_reviews:
        lines.extend(["", "### 3. 任职变动后待复核人物卡", ""])
        for rr in role_reviews:
            lines.append(f"- {_safe_wikilink(str(rr['display_name']), stems)}：{rr.get('reason')}")

    return "\n".join(lines)


def sync_index_roster_text(
    existing_text: str,
    *,
    audit_data: dict[str, Any],
    known_stems: set[str] | None = None,
    sync_date: str | None = None,
) -> dict[str, object]:
    """Project roster/promotion queues into `人物模型/人物模型索引.md` without losing human notes."""
    fm_entries, body = _parse_flat_frontmatter_ordered(existing_text)
    inner = render_index_roster_block(audit_data=audit_data, known_stems=known_stems, sync_date=sync_date)
    new_body = replace_managed_block(
        body,
        "roster",
        inner,
        anchor_heading=ROSTER_ANCHOR_HEADING,
        create_if_missing=True,
    )
    if fm_entries:
        fm_prefix = _serialize_flat_frontmatter(fm_entries)
        sep = "" if new_body.startswith("\n") else "\n"
        final_text = f"{fm_prefix}{sep}{new_body}"
    else:
        final_text = new_body
    substantive_changed = _normalize_sync_timestamps(final_text) != _normalize_sync_timestamps(existing_text)
    return {"content": final_text if substantive_changed else existing_text, "changed": substantive_changed}


def build_person_sync_operations(
    config: AppConfig,
    *,
    person_ids_or_names: list[str] | None = None,
    sync_all_active: bool = False,
    sync_roster: bool = False,
    sync_relationships: bool = False,
    sync_date: str | None = None,
) -> dict[str, object]:
    """Compute lossless DB -> Obsidian file operations ready for `submit_obsidian_proposal`."""
    vault = config.knowledge_vault
    if vault is None or not vault.is_dir():
        raise ValueError("未配置有效的 knowledge.vault")

    today = sync_date or _today_cn()
    known_stems = _vault_note_stems(vault)

    conn = connect(config.database_path)
    try:
        initialize(conn)
        data = _collect_work_meeting_participation(conn, vault=vault)
        role_hist_rows = fetch_all(
            conn,
            """
            select * from person_role_history
            order by case when valid_to is null then 0 else 1 end, valid_from desc, created_at desc
            """,
        )
    finally:
        conn.close()

    person_rows = {str(r["person_id"]): r for r in data["person_rows"]}
    profile_rows = data["profile_rows"]
    person_units = data["person_finalized_units"]
    seg_stats = data["seg_stats"]

    history_by_pid: dict[str, list[dict[str, Any]]] = {}
    for rh in role_hist_rows:
        history_by_pid.setdefault(str(rh["person_id"]), []).append(_format_role_row(rh))

    glossary = extract_obsidian_glossary(config=config, force=True)
    cards = [c for c in (glossary.get("person_cards") or []) if isinstance(c, dict)]

    # Map existing cards by person_id or name
    target_filters = {_normalize_key(x) for x in (person_ids_or_names or []) if str(x).strip()}
    operations: list[dict[str, str]] = []
    synced_people: list[dict[str, object]] = []

    if sync_all_active or target_filters:
        for card in cards:
            rel_path = str(card.get("relative_path") or "")
            if not rel_path or not rel_path.startswith("人物模型/人物/"):
                continue
            if card.get("entity_granularity") == "group":
                continue

            cpid = str(card.get("pcn_person_id") or "").strip()
            pid = ""
            if cpid and cpid in person_rows:
                pid = cpid
            else:
                name_key = _normalize_key(str(card.get("name") or ""))
                hits = [
                    str(pr["person_id"])
                    for pr in person_rows.values()
                    if pr["person_type"] in {"contact", "self"} and _normalize_key(pr["display_name"]) == name_key
                ]
                if len(hits) == 1:
                    pid = hits[0]
            if not pid:
                continue

            pr = person_rows[pid]
            if target_filters:
                matches_filter = (
                    _normalize_key(pid) in target_filters
                    or _normalize_key(str(pr["display_name"])) in target_filters
                    or _normalize_key(str(card.get("name") or "")) in target_filters
                )
                if not matches_filter:
                    continue

            prof = _format_profile_row(pr, profile_rows.get(pid))
            fin_units = person_units.get(pid, [])
            st = seg_stats.get(pid, {})
            recent_logs: list[str] = []
            for u in fin_units:
                for ln in u["note_links"]:
                    if ln not in recent_logs:
                        recent_logs.append(ln)
                    if len(recent_logs) >= 5:
                        break
                if len(recent_logs) >= 5:
                    break
            meeting_stats = {
                "finalized_work_meetings": len(fin_units),
                "total_sessions": len(st.get("total_sessions") or ()),
                "confirmed_segments": int(st.get("confirmed_segments") or 0),
                "last_seen": str(st.get("last_seen") or (fin_units[0]["date_key"] if fin_units else "")),
                "recent_meeting_logs": recent_logs,
            }
            role_hist = history_by_pid.get(pid, [])
            cur_role = next((r for r in role_hist if r["is_current"]), None)
            abs_card = vault / rel_path
            existing_text = abs_card.read_text(encoding="utf-8", errors="ignore")
            synced = sync_person_card_text(
                existing_text,
                profile=prof,
                current_role=cur_role,
                role_history=role_hist,
                meeting_stats=meeting_stats,
                known_stems=known_stems,
                sync_date=today,
            )
            if synced["changed"]:
                operations.append(
                    {
                        "path": rel_path,
                        "kind": "update",
                        "layer": "semantic",
                        "reason": f"PCN v2 事实与 SCD2 任职履历单向投影 ({pr['display_name']})",
                        "content": str(synced["content"]),
                    }
                )
            synced_people.append(
                {
                    "person_id": pid,
                    "display_name": pr["display_name"],
                    "path": rel_path,
                    "changed": synced["changed"],
                    "stale_cognitive_alert": synced["stale_cognitive_alert"],
                }
            )

    if sync_relationships:
        signals = compute_cooccurrence_signals(config, reference_date=today)
        for sig in signals.get("existing_cards") or []:
            rel_path = str(sig.get("relative_path") or "")
            if not rel_path:
                continue
            abs_rel = vault / rel_path
            existing_text = abs_rel.read_text(encoding="utf-8", errors="ignore")
            synced_rel = sync_relationship_card_text(
                existing_text,
                signal=sig,
                known_stems=known_stems,
                sync_date=today,
            )
            if synced_rel["changed"]:
                operations.append(
                    {
                        "path": rel_path,
                        "kind": "update",
                        "layer": "semantic",
                        "reason": f"关系卡共现证据单向投影 ({sig.get('title')})",
                        "content": str(synced_rel["content"]),
                    }
                )

    if sync_roster:
        audit_data = audit_person_registry(config, reference_date=today)
        idx_rel = "人物模型/人物模型索引.md"
        idx_abs = vault / idx_rel
        existing_idx = idx_abs.read_text(encoding="utf-8", errors="ignore") if idx_abs.is_file() else ""
        synced_idx = sync_index_roster_text(
            existing_idx,
            audit_data=audit_data,
            known_stems=known_stems,
            sync_date=today,
        )
        if synced_idx["changed"]:
            operations.append(
                {
                    "path": idx_rel,
                    "kind": "update" if idx_abs.is_file() else "create",
                    "layer": "semantic",
                    "reason": "Tier-0 轻量花名册与升格队列单向投影",
                    "content": str(synced_idx["content"]),
                }
            )

    return {
        "sync_date": today,
        "operation_count": len(operations),
        "operations": operations,
        "synced_people": synced_people,
    }


def build_person_sync_proposal(
    config: AppConfig,
    *,
    person_ids_or_names: list[str] | None = None,
    sync_all_active: bool = False,
    sync_roster: bool = False,
    sync_relationships: bool = False,
    dry_run: bool = False,
    title: str | None = None,
    summary: str | None = None,
    submitted_by: str = "person_obsidian_sync",
    sync_date: str | None = None,
) -> dict[str, object]:
    """Generate and optionally submit a lint-gated Obsidian proposal for person/relationship/roster sync."""
    plan = build_person_sync_operations(
        config,
        person_ids_or_names=person_ids_or_names,
        sync_all_active=sync_all_active,
        sync_roster=sync_roster,
        sync_relationships=sync_relationships,
        sync_date=sync_date,
    )
    ops: list[dict[str, str]] = plan["operations"]  # type: ignore[assignment]
    if dry_run or not ops:
        return {
            "dry_run": dry_run,
            "submitted": False,
            "operation_count": len(ops),
            "target_paths": [op["path"] for op in ops],
            "synced_people": plan["synced_people"],
            "operations": ops if dry_run else [],
        }

    prop_title = title or f"PCN 人物模型受控投影更新 ({plan['sync_date']}, {len(ops)} 项)"
    prop_summary = summary or f"确定性同步 {len(ops)} 个 Obsidian 人物/关系/花名册受控块，保留认知正文与 updated 不变。"
    proposal = submit_obsidian_proposal(
        config=config,
        title=prop_title,
        operations=ops,
        session_ids=[],
        summary=prop_summary,
        submitted_by=submitted_by,
    )
    return {
        "dry_run": False,
        "submitted": True,
        "operation_count": len(ops),
        "synced_people": plan["synced_people"],
        "proposal": proposal,
    }
