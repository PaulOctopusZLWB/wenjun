# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Read-only Obsidian Vault Intelligence Bridge (Obsidian -> WenJun).

Reads the configured Knowledge Vault strictly read-only to:
  1. Extract domain lexicon, product/topic hubs, person card names & aliases, and ASR confusion hints.
  2. Link local `persons` to `人物模型/人物/{name}.md` cards with `obsidian://open` deep links.
  3. Match relevant current-stance excerpts from `hot.md` and active design notes into Meeting Context Packs
     so downstream AI agents immediately spot cognitive evolution / supersession triggers.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.parse import quote

from personal_context_node.config import AppConfig

_FM_RE = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)$", re.S)
_GLOSSARY_CACHE: dict[str, tuple[float, dict[str, object]]] = {}
_CACHE_TTL_SECONDS = 60.0

# User-extensible ASR confusion pairs; populate `<data_dir>/asr_glossary_hints.json` for domain terms.
DEFAULT_ASR_CONFUSION_HINTS: dict[str, str] = {}


def parse_frontmatter(text: str) -> tuple[dict[str, object], str]:
    """Minimal zero-dependency YAML frontmatter parser for Obsidian Markdown notes."""
    match = _FM_RE.match(text)
    if not match:
        return {}, text
    fm_block, body = match.group(1), match.group(2)
    fm: dict[str, object] = {}
    current_list_key: str | None = None
    for raw_line in fm_block.splitlines():
        list_m = re.match(r"^\s+-\s+(.*)$", raw_line)
        if list_m and current_list_key is not None:
            val = list_m.group(1).strip().strip('"').strip("'")
            if val:
                lst = fm.setdefault(current_list_key, [])
                if isinstance(lst, list):
                    lst.append(val)
            continue
        kv_m = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", raw_line)
        if not kv_m:
            continue
        key = kv_m.group(1).strip()
        val_raw = kv_m.group(2).strip()
        if not val_raw:
            fm[key] = []
            current_list_key = key
        else:
            current_list_key = None
            if val_raw.startswith("[") and val_raw.endswith("]"):
                items = [x.strip().strip('"').strip("'") for x in val_raw[1:-1].split(",") if x.strip()]
                fm[key] = items
            else:
                # Strip inline comment outside quotes when unquoted
                if not (val_raw.startswith('"') or val_raw.startswith("'")):
                    val_raw = val_raw.split(" #", 1)[0].strip()
                fm[key] = val_raw.strip('"').strip("'")
    return fm, body


def obsidian_open_uri(vault_root: Path, relative_path: str) -> str:
    """Build an `obsidian://open?vault=...&file=...` URI for direct 1-click vault navigation."""
    vault_name = vault_root.name
    rel_no_ext = relative_path[:-3] if relative_path.endswith(".md") else relative_path
    return f"obsidian://open?vault={quote(vault_name)}&file={quote(rel_no_ext)}"


def _resolve_vault(config: AppConfig) -> Path | None:
    if config.knowledge_vault and config.knowledge_vault.exists():
        return config.knowledge_vault
    return None


def _load_custom_confusion_hints(config: AppConfig) -> dict[str, str]:
    hints = dict(DEFAULT_ASR_CONFUSION_HINTS)
    custom_path = config.data_dir / "asr_glossary_hints.json"
    if custom_path.is_file():
        try:
            parsed = json.loads(custom_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                        hints[k.strip()] = v.strip()
        except (OSError, json.JSONDecodeError):
            pass
    return hints


def extract_obsidian_glossary(*, config: AppConfig, force: bool = False) -> dict[str, object]:
    """Read-only scan of the configured Obsidian knowledge vault to build domain glossary, hotwords & person-card index."""
    vault = _resolve_vault(config)
    if vault is None:
        return {
            "vault_configured": False,
            "vault_name": None,
            "topic_hubs": [],
            "person_cards": [],
            "active_concepts": [],
            "hotwords": [],
            "asr_confusion_hints": _load_custom_confusion_hints(config),
        }

    cache_key = str(vault.resolve())
    now = time.monotonic()
    cached = _GLOSSARY_CACHE.get(cache_key)
    if not force and cached is not None and (now - cached[0]) < _CACHE_TTL_SECONDS:
        return cached[1]

    topic_hubs: list[dict[str, object]] = []
    person_cards: list[dict[str, object]] = []
    active_concepts: list[str] = []
    hotword_set: dict[str, None] = {}

    # 1. Topic hubs: 平台开发/主题入口/*.md
    hub_dir = vault / "平台开发" / "主题入口"
    if hub_dir.is_dir():
        for md in sorted(hub_dir.glob("*.md")):
            try:
                fm, _ = parse_frontmatter(md.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
            rel = md.relative_to(vault).as_posix()
            name = md.stem
            aliases = [str(a) for a in (fm.get("aliases") or []) if isinstance(a, str)] if isinstance(fm.get("aliases"), list) else []
            topic_hubs.append(
                {
                    "name": name,
                    "relative_path": rel,
                    "obsidian_uri": obsidian_open_uri(vault, rel),
                    "description": str(fm.get("description") or ""),
                    "aliases": aliases,
                }
            )
            hotword_set[name] = None
            for alias in aliases:
                if 1 <= len(alias) <= 24:
                    hotword_set[alias] = None

    def _str_list(raw: object) -> list[str]:
        if isinstance(raw, list):
            return [str(x).strip() for x in raw if str(x).strip()]
        if isinstance(raw, str) and raw.strip():
            return [raw.strip()]
        return []

    def _opt_int(raw: object) -> int | None:
        if raw is None or raw == "" or raw == []:
            return None
        try:
            return int(str(raw).strip())
        except (TypeError, ValueError):
            return None

    # 2. Person cards: 人物模型/人物/*.md (also fallback to direct 人物模型/*.md person-model notes)
    person_dirs = [vault / "人物模型" / "人物", vault / "人物模型"]
    seen_person_names: set[str] = set()
    for pdir in person_dirs:
        if not pdir.is_dir():
            continue
        for md in sorted(pdir.glob("*.md")):
            if md.stem in seen_person_names:
                continue
            try:
                fm, _ = parse_frontmatter(md.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
            note_type = str(fm.get("type") or "")
            if pdir.name == "人物模型" and note_type != "person-model":
                continue
            rel = md.relative_to(vault).as_posix()
            name = md.stem
            seen_person_names.add(name)
            aliases = _str_list(fm.get("aliases"))
            pcn_person_ids = _str_list(fm.get("pcn_person_ids"))
            entity_granularity = str(
                fm.get("entity_granularity") or ("group" if pcn_person_ids else "individual")
            ).strip()
            status_val = str(fm.get("status") or "active").strip()
            person_cards.append(
                {
                    "name": name,
                    "title": str(fm.get("title") or name).strip(),
                    "relative_path": rel,
                    "obsidian_uri": obsidian_open_uri(vault, rel),
                    "description": str(fm.get("description") or ""),
                    "updated": str(fm.get("updated") or fm.get("date") or ""),
                    "status": status_val,
                    "aliases": aliases,
                    "schema_version": str(fm.get("schema_version") or "").strip(),
                    "profile_tier": str(
                        fm.get("profile_tier") or ("active" if status_val == "active" else status_val)
                    ).strip(),
                    "pcn_person_id": str(fm.get("pcn_person_id") or "").strip(),
                    "pcn_person_ids": pcn_person_ids,
                    "entity_granularity": entity_granularity,
                    "scope": str(fm.get("scope") or "").strip(),
                    "org": str(fm.get("org") or "").strip(),
                    "role_title": str(fm.get("role_title") or "").strip(),
                    "manager": str(fm.get("manager") or "").strip(),
                    "role_effective_from": str(fm.get("role_effective_from") or "").strip(),
                    "employee_id": str(fm.get("employee_id") or "").strip(),
                    "projects": _str_list(fm.get("projects")),
                    "facts_synced_at": str(fm.get("facts_synced_at") or "").strip(),
                    "last_seen": str(fm.get("last_seen") or "").strip(),
                    "sessions_count": _opt_int(fm.get("sessions_count")),
                }
            )
            if name not in {"我"} and len(name) >= 2:
                hotword_set[name] = None
            for alias in aliases:
                if 2 <= len(alias) <= 20:
                    hotword_set[alias] = None

    # 2b. Relationship cards: 人物模型/关系/*.md
    relationship_cards: list[dict[str, object]] = []
    rel_dir = vault / "人物模型" / "关系"
    if rel_dir.is_dir():
        for md in sorted(rel_dir.glob("*.md")):
            try:
                fm, _ = parse_frontmatter(md.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
            note_type = str(fm.get("type") or "").strip()
            if note_type and note_type != "relationship-model":
                continue
            rel = md.relative_to(vault).as_posix()
            relationship_cards.append(
                {
                    "name": md.stem,
                    "title": str(fm.get("title") or md.stem).strip(),
                    "relative_path": rel,
                    "obsidian_uri": obsidian_open_uri(vault, rel),
                    "description": str(fm.get("description") or ""),
                    "updated": str(fm.get("updated") or fm.get("date") or ""),
                    "status": str(fm.get("status") or "active"),
                    "schema_version": str(fm.get("schema_version") or "").strip(),
                    "participants": _str_list(fm.get("participants")),
                    "pcn_person_ids": _str_list(fm.get("pcn_person_ids")),
                    "last_co_seen": str(fm.get("last_co_seen") or "").strip(),
                    "co_sessions": _opt_int(fm.get("co_sessions")),
                }
            )

    # 3. Active design / project / architecture note titles (configurable via [knowledge].topic_dirs)
    topic_dirs = config.knowledge_topic_dirs or ("Topics", "Projects", "Architecture", "平台开发")
    for rel_dir in topic_dirs:
        d = vault / rel_dir
        if not d.is_dir():
            continue
        for md in sorted(d.glob("*.md")):
            try:
                fm, _ = parse_frontmatter(md.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
            if str(fm.get("status") or "") != "active":
                continue
            title = str(fm.get("title") or md.stem).strip()
            if title and title not in active_concepts:
                active_concepts.append(title)
            aliases = fm.get("aliases")
            if isinstance(aliases, list):
                for a in aliases:
                    if isinstance(a, str) and 2 <= len(a.strip()) <= 24:
                        hotword_set[a.strip()] = None

    # Add core product acronyms from confusion values
    confusion_hints = _load_custom_confusion_hints(config)
    for target in confusion_hints.values():
        primary = target.split("/", 1)[0].split("(", 1)[0].strip()
        if primary:
            hotword_set[primary] = None

    result: dict[str, object] = {
        "vault_configured": True,
        "vault_name": vault.name,
        "vault_path": str(vault),
        "topic_hubs": topic_hubs,
        "person_cards": person_cards,
        "relationship_cards": relationship_cards,
        "active_concepts": active_concepts[:80],
        "hotwords": list(hotword_set.keys())[:150],
        "asr_confusion_hints": confusion_hints,
    }
    _GLOSSARY_CACHE[cache_key] = (now, result)
    return result


def _extract_hot_md_excerpts(vault: Path, keywords: list[str], *, max_items: int = 5) -> dict[str, object]:
    hot_path = vault / "hot.md"
    if not hot_path.is_file():
        return {"present": False, "updated": None, "obsidian_uri": None, "matched_lines": []}
    try:
        raw = hot_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {"present": False, "updated": None, "obsidian_uri": None, "matched_lines": []}
    fm, body = parse_frontmatter(raw)
    kw_lower = [k.lower() for k in keywords if len(k.strip()) >= 2]
    scored: list[tuple[int, str]] = []
    current_heading = ""
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            current_heading = stripped.lstrip("#").strip()
            continue
        if stripped.startswith(">") or stripped.startswith("---"):
            continue
        low = stripped.lower()
        hits = sum(1 for kw in kw_lower if kw in low)
        if hits > 0:
            prefix = f"[{current_heading}] " if current_heading else ""
            scored.append((hits, f"{prefix}{stripped[:240]}"))
    scored.sort(key=lambda item: (-item[0], len(item[1])))
    matched = [text for _, text in scored[:max_items]]
    # If no keyword hit, still include top 2 active summary bullets so AI sees current focus
    if not matched:
        for line in body.splitlines():
            s = line.strip()
            if s.startswith("- ") and len(s) > 12:
                matched.append(s[:240])
                if len(matched) >= 2:
                    break
    return {
        "present": True,
        "updated": str(fm.get("updated") or fm.get("last_verified") or ""),
        "description": str(fm.get("description") or ""),
        "obsidian_uri": obsidian_open_uri(vault, "hot.md"),
        "matched_lines": matched,
    }


def _extract_keywords(title: str, topic_hubs: list[dict[str, object]]) -> list[str]:
    kws: list[str] = []
    title_low = (title or "").lower()
    for hub in topic_hubs:
        name = str(hub.get("name") or "")
        if name and name.lower() in title_low:
            kws.append(name)
        for alias in hub.get("aliases") or []:
            if isinstance(alias, str) and alias.lower() in title_low:
                kws.append(alias)
    # Extract English/alphanumeric tokens (acronyms, technical terms) and CJK chunks
    for tok in re.findall(r"[A-Za-z][A-Za-z0-9._-]{1,20}|[\u4e00-\u9fff]{2,6}", title or ""):
        if tok not in {"会议", "讨论", "沟通", "评审", "待审核", "录音"} and tok not in kws:
            kws.append(tok)
    return kws[:12]


def _load_db_role_context(
    config: AppConfig,
    *,
    meeting_date: str | None = None,
) -> dict[str, object]:
    """Read-only lookup of merged person IDs and SCD2 role timelines from local SQLite if initialized."""
    from pathlib import Path
    import sqlite3

    db_path = Path(config.database_path) if config.database_path else None
    if db_path is None or not db_path.is_file():
        return {"canonical": {}, "card_paths": {}, "name_to_pid": {}, "current_roles": {}, "histories": {}, "roles_at": {}}

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            str(r[0])
            for r in conn.execute("select name from sqlite_master where type = 'table'").fetchall()
        }
        canonical: dict[str, str] = {}
        card_paths: dict[str, str] = {}
        name_to_pid: dict[str, str] = {}
        current_roles: dict[str, dict[str, object]] = {}
        histories: dict[str, list[dict[str, object]]] = {}
        roles_at: dict[str, dict[str, object]] = {}

        if "persons" in tables:
            name_hits: dict[str, list[str]] = {}
            for r in conn.execute(
                "select person_id, display_name from persons where person_type in ('contact', 'self')"
            ).fetchall():
                pid = str(r["person_id"])
                key = str(r["display_name"] or "").strip().lower()
                if key:
                    name_hits.setdefault(key, []).append(pid)
            for key, pids in name_hits.items():
                if len(pids) == 1:
                    name_to_pid[key] = pids[0]

        if "person_profiles" in tables:
            from personal_context_node.person_registry import resolve_canonical_person_id

            prof_rows = conn.execute(
                "select person_id, merged_into_person_id, obsidian_card_path from person_profiles"
            ).fetchall()
            for r in prof_rows:
                pid = str(r["person_id"])
                canonical[pid] = resolve_canonical_person_id(conn, pid)
                if r["obsidian_card_path"]:
                    card_paths[pid] = str(r["obsidian_card_path"]).strip()

        if "person_role_history" in tables:
            from personal_context_node.person_registry import _format_role_row, get_person_role_at

            hist_rows = conn.execute(
                """
                select * from person_role_history
                order by case when valid_to is null then 0 else 1 end, valid_from desc, created_at desc
                """
            ).fetchall()
            seen_pids: set[str] = set()
            for r in hist_rows:
                pid = str(r["person_id"])
                seen_pids.add(pid)
                formatted = _format_role_row(r)
                histories.setdefault(pid, []).append(formatted)
                if formatted["is_current"] and pid not in current_roles:
                    current_roles[pid] = formatted
            if meeting_date and str(meeting_date).strip():
                try:
                    day = str(meeting_date).strip()[:10]
                    for pid in seen_pids:
                        rat = get_person_role_at(conn, pid, day)
                        if rat is not None:
                            roles_at[pid] = rat
                except ValueError:
                    pass

        return {
            "canonical": canonical,
            "card_paths": card_paths,
            "name_to_pid": name_to_pid,
            "current_roles": current_roles,
            "histories": histories,
            "roles_at": roles_at,
        }
    except sqlite3.Error:
        return {"canonical": {}, "card_paths": {}, "name_to_pid": {}, "current_roles": {}, "histories": {}, "roles_at": {}}
    finally:
        conn.close()


def match_obsidian_context(
    *,
    config: AppConfig,
    title: str,
    participant_names: list[str],
    existing_refs: list[str] | None = None,
    transcript_sample: str = "",
    participant_person_ids: list[str] | None = None,
    meeting_date: str | None = None,
) -> dict[str, object]:
    """Build read-only Obsidian cognitive anchors for a specific meeting."""
    vault = _resolve_vault(config)
    glossary = extract_obsidian_glossary(config=config)
    if vault is None:
        return {
            "vault_configured": False,
            "hot_md": {"present": False, "matched_lines": []},
            "participant_cards": [],
            "existing_notes": [],
            "matched_hubs": [],
            "asr_confusion_hints": glossary.get("asr_confusion_hints", {}),
            "agents_contract": "",
        }

    db_ctx = _load_db_role_context(config, meeting_date=meeting_date)
    canonical_map: dict[str, str] = db_ctx["canonical"]  # type: ignore[assignment]
    profile_card_paths: dict[str, str] = db_ctx["card_paths"]  # type: ignore[assignment]
    db_name_to_pid: dict[str, str] = db_ctx["name_to_pid"]  # type: ignore[assignment]
    current_roles: dict[str, dict[str, object]] = db_ctx["current_roles"]  # type: ignore[assignment]
    role_histories: dict[str, list[dict[str, object]]] = db_ctx["histories"]  # type: ignore[assignment]
    roles_at_meeting: dict[str, dict[str, object]] = db_ctx["roles_at"]  # type: ignore[assignment]

    # Index person cards by ID, path, canonical name and aliases (case-insensitive)
    card_by_pid: dict[str, dict[str, object]] = {}
    group_card_by_pid: dict[str, dict[str, object]] = {}
    card_by_path: dict[str, dict[str, object]] = {}
    person_lookup: dict[str, dict[str, object]] = {}
    for card in glossary.get("person_cards", []):
        if not isinstance(card, dict):
            continue
        rel = str(card.get("relative_path") or "")
        if rel:
            card_by_path[rel] = card
        cpid = str(card.get("pcn_person_id") or "").strip()
        if cpid:
            card_by_pid[cpid] = card
        for gpid in card.get("pcn_person_ids") or []:
            gpid_s = str(gpid or "").strip()
            if gpid_s:
                group_card_by_pid.setdefault(gpid_s, card)
        cname = str(card.get("name") or "").strip()
        if cname:
            person_lookup[cname.lower()] = card
        for alias in card.get("aliases") or []:
            if isinstance(alias, str) and alias.strip():
                person_lookup[alias.strip().lower()] = card

    def _enrich_matched_card(
        card: dict[str, object],
        *,
        matched_by: str,
        id_unbound: bool,
        resolved_pid: str | None = None,
    ) -> dict[str, object]:
        item = dict(card)
        pid = str(resolved_pid or card.get("pcn_person_id") or "").strip()
        if not pid:
            cname = str(card.get("name") or "").strip().lower()
            pid = db_name_to_pid.get(cname, "")
        canonical_pid = canonical_map.get(pid, pid) if pid else ""
        role_pid = canonical_pid or pid
        cur_role = current_roles.get(role_pid)
        hist = role_histories.get(role_pid) or []
        at_meeting = roles_at_meeting.get(role_pid)
        item["matched_by"] = matched_by
        item["id_unbound"] = id_unbound
        if role_pid:
            item["resolved_person_id"] = role_pid
        item["current_role"] = cur_role
        item["role_at_meeting"] = at_meeting
        item["role_history"] = [
            {
                "org": r["org"],
                "role_title": r["role_title"],
                "manager_name": r["manager_name"],
                "valid_from": r["valid_from"],
                "valid_to": r["valid_to"],
                "change_reason": r["change_reason"],
            }
            for r in hist[:5]
        ]
        return item

    matched_cards: list[dict[str, object]] = []
    seen_card_paths: set[str] = set()

    # Priority 1 & 2: pcn_person_id -> merged_into_person_id / profile card path
    for raw_pid in participant_person_ids or []:
        pid = str(raw_pid or "").strip()
        if not pid:
            continue
        card: dict[str, object] | None = None
        matched_by = ""
        resolved_pid = pid
        canonical_pid = canonical_map.get(pid, pid)

        if pid in card_by_pid:
            card = card_by_pid[pid]
            matched_by = "pcn_person_id"
        elif canonical_pid != pid and canonical_pid in card_by_pid:
            card = card_by_pid[canonical_pid]
            matched_by = "merged_into_person_id"
            resolved_pid = canonical_pid
        elif canonical_pid != pid and profile_card_paths.get(canonical_pid) in card_by_path:
            card = card_by_path[profile_card_paths[canonical_pid]]
            matched_by = "merged_into_person_id"
            resolved_pid = canonical_pid
        elif profile_card_paths.get(pid) in card_by_path:
            card = card_by_path[profile_card_paths[pid]]
            matched_by = "pcn_person_id"
        elif pid in group_card_by_pid:
            card = group_card_by_pid[pid]
            matched_by = "pcn_person_ids"
        elif canonical_pid in group_card_by_pid:
            card = group_card_by_pid[canonical_pid]
            matched_by = "merged_into_person_id"
            resolved_pid = canonical_pid

        if card is not None:
            rel = str(card["relative_path"])
            if rel not in seen_card_paths:
                seen_card_paths.add(rel)
                matched_cards.append(
                    _enrich_matched_card(card, matched_by=matched_by, id_unbound=False, resolved_pid=resolved_pid)
                )

    # Priority 3: name / aliases fallback (marks `id_unbound: True`)
    for pname in participant_names:
        key = str(pname or "").strip().lower()
        card = person_lookup.get(key)
        if card and str(card["relative_path"]) not in seen_card_paths:
            seen_card_paths.add(str(card["relative_path"]))
            matched_cards.append(
                _enrich_matched_card(card, matched_by="name_or_alias", id_unbound=True)
            )

    topic_hubs = [h for h in glossary.get("topic_hubs", []) if isinstance(h, dict)]
    keywords = _extract_keywords(title, topic_hubs)
    title_low = (title or "").lower()
    sample_low = (transcript_sample or "").lower()
    matched_hubs: list[dict[str, object]] = []
    for hub in topic_hubs:
        hname = str(hub.get("name") or "").strip()
        if not hname:
            continue
        variants = [hname.lower()]
        compact = hname.lower().replace(" ", "")
        if compact != variants[0]:
            variants.append(compact)
        for a in hub.get("aliases") or []:
            if isinstance(a, str) and len(a.strip()) >= 2:
                variants.append(a.strip().lower())
        in_title = any(v in title_low for v in variants)
        in_transcript = False
        if not in_title and sample_low:
            for v in variants:
                # ASCII terms use word boundaries so "agent" doesn't match unrelated substrings
                if re.fullmatch(r"[a-z0-9 ._-]+", v):
                    hits = len(re.findall(rf"(?<![a-z0-9]){re.escape(v)}(?![a-z0-9])", sample_low))
                else:
                    hits = sample_low.count(v)
                if hits >= 2:
                    in_transcript = True
                    break
        if in_title or in_transcript:
            matched_hubs.append(hub)
            if hname not in keywords:
                keywords.append(hname)

    # Resolve existing knowledge note references to real obsidian:// URIs
    existing_notes: list[dict[str, str]] = []
    for ref in existing_refs or []:
        clean = str(ref).strip().strip("[]")
        if not clean:
            continue
        rel = clean
        if not (vault / rel).exists():
            # Try finding by stem if ref is a wikilink title
            hits = list(vault.rglob(f"{clean}.md"))[:1]
            if hits:
                rel = hits[0].relative_to(vault).as_posix()
        existing_notes.append(
            {
                "label": Path(rel).stem,
                "relative_path": rel,
                "obsidian_uri": obsidian_open_uri(vault, rel),
            }
        )

    hot_md = _extract_hot_md_excerpts(vault, keywords)
    return {
        "vault_configured": True,
        "vault_name": vault.name,
        "hot_md": hot_md,
        "participant_cards": matched_cards,
        "existing_notes": existing_notes,
        "matched_hubs": matched_hubs,
        "asr_confusion_hints": glossary.get("asr_confusion_hints", {}),
        "agents_contract": (
            "遵循 AGENTS.md: episodic(进度汇报/外部交流)只追加不回改历史正文; "
            "semantic(平台开发/人物模型)结论须带 (YYYY-MM-DD, [[来源]]) 且迭代走 §5 取代协议; "
            "所有新笔记必须通过 tools/vault_lint.py --json (ERROR=0) 方可批准入库。"
        ),
    }
