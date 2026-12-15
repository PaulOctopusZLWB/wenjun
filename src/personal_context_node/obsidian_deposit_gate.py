# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Human-in-the-Loop Obsidian Deposit Approval Gate (AI -> Human Sign-Off -> Obsidian).

Workflow:
  1. AI agent (via MCP or REST) submits a structured proposal (`episodic` meeting log + optional
     `semantic` person-model/design-note/hot.md updates) via `submit_obsidian_proposal()`.
  2. Server enforces `AGENTS.md §8` Do-Not-Touch guardrails, runs the vault's real `tools/vault_lint.py --json`
     inside an isolated temporary copy (zero mutation to the real vault!), and stores unified diffs + lint report.
  3. Human inspects the diff & lint status in Context Studio UI (20-second sign-off) and clicks Approve or Reject.
  4. On Approve (blocked if `lint_error_count > 0`): atomically writes the files to `knowledge_vault`,
     re-verifies `vault_lint.py`, records `knowledge_publication_receipts`, and updates `knowledge_coverage`.
"""
from __future__ import annotations

import difflib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from personal_context_node.atomic_write import write_text_atomic
from personal_context_node.config import AppConfig
from personal_context_node.obsidian_bridge import obsidian_open_uri
from personal_context_node.storage.sqlite import connect, fetch_all, initialize

EPISODIC_PREFIXES = (
    "会议日志/",
    "进度汇报/",
    "昨日简报/",
    "信息雷达/",
    "外部交流/",
    "平台开发/认知审计/",
    "Meetings/",
    "Daily/",
)
FORBIDDEN_PREFIXES = (
    ".obsidian/",
    ".git/",
    "tools/",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _validate_rel_path(vault: Path, raw_path: str) -> tuple[str, Path]:
    rel = str(raw_path or "").strip().replace("\\", "/").lstrip("/")
    if not rel or ".." in Path(rel).parts or rel.startswith("/"):
        raise ValueError(f"非法相对路径: {raw_path}")
    if not rel.endswith(".md"):
        raise ValueError(f"仅允许写入 Markdown (.md) 笔记: {rel}")
    for prefix in FORBIDDEN_PREFIXES:
        if rel.startswith(prefix) or rel == prefix.rstrip("/"):
            raise ValueError(f"违反 AGENTS.md §8 禁止写入区: {rel}")
    resolved = (vault / rel).resolve()
    if not resolved.is_relative_to(vault.resolve()):
        raise ValueError(f"路径越界: {raw_path}")
    return rel, resolved


def _run_staged_vault_lint(vault: Path, operations: list[dict[str, str]]) -> dict[str, object]:
    """Stage proposed files into an isolated temporary copy and run real `tools/vault_lint.py --json`."""
    lint_script = vault / "tools" / "vault_lint.py"
    if not lint_script.is_file():
        return {"available": False, "errors": [], "warnings": [], "raw_exit": 0}

    with tempfile.TemporaryDirectory(prefix="pcn-vault-lint-") as tmp:
        stage_root = Path(tmp) / vault.name
        stage_root.mkdir(parents=True, exist_ok=True)
        # Copy tools/vault_lint.py and link/copy top-level entries for reference resolution
        for entry in vault.iterdir():
            if entry.name in {".git", ".obsidian"}:
                continue
            target = stage_root / entry.name
            if entry.is_file():
                shutil.copy2(entry, target)
            elif entry.is_dir():
                # Symlink unchanged directories; materialize directories we modify below
                os.symlink(entry, target)

        staged_targets: list[str] = []
        for op in operations:
            rel = op["path"]
            parts = Path(rel).parts
            # Materialize the top-level directory if symlinked so we never write through a symlink into the real vault!
            if len(parts) > 1:
                top_dir = stage_root / parts[0]
                if top_dir.is_symlink():
                    real_src = Path(os.readlink(top_dir))
                    top_dir.unlink()
                    top_dir.mkdir(parents=True, exist_ok=True)
                    # Symlink sibling entries inside that top-level dir safely
                    for child in real_src.iterdir():
                        dest_child = top_dir / child.name
                        if child.is_file():
                            shutil.copy2(child, dest_child)
                        elif child.is_dir():
                            os.symlink(child, dest_child)
                # Materialize nested subdirectories along `parts[:-1]`
                cursor = stage_root / parts[0]
                real_cursor = vault / parts[0]
                for sub in parts[1:-1]:
                    nxt = cursor / sub
                    real_nxt = real_cursor / sub
                    if nxt.is_symlink():
                        nxt.unlink()
                        nxt.mkdir(parents=True, exist_ok=True)
                        if real_nxt.is_dir():
                            for child in real_nxt.iterdir():
                                dc = nxt / child.name
                                if child.is_file():
                                    shutil.copy2(child, dc)
                                elif child.is_dir():
                                    os.symlink(child, dc)
                    else:
                        nxt.mkdir(parents=True, exist_ok=True)
                    cursor = nxt
                    real_cursor = real_nxt

            dest_file = stage_root / rel
            if dest_file.is_symlink():
                dest_file.unlink()
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            dest_file.write_text(op["content"], encoding="utf-8")
            staged_targets.append(rel)

        stage_lint = stage_root / "tools" / "vault_lint.py"
        if stage_lint.is_symlink():
            stage_lint.unlink()
            shutil.copy2(lint_script, stage_lint)
        elif stage_root.joinpath("tools").is_symlink():
            stage_root.joinpath("tools").unlink()
            stage_root.joinpath("tools").mkdir(parents=True, exist_ok=True)
            shutil.copy2(lint_script, stage_root / "tools" / "vault_lint.py")

        proc = subprocess.run(
            [sys.executable, str(stage_root / "tools" / "vault_lint.py"), "--json", *staged_targets],
            cwd=str(stage_root),
            capture_output=True,
            text=True,
            timeout=30,
        )
        stdout = (proc.stdout or "").strip()
        parsed_errors: list[dict[str, str]] = []
        parsed_warnings: list[dict[str, str]] = []
        try:
            data = json.loads(stdout) if stdout else {}
            if isinstance(data, dict):
                issues = data.get("issues") or data.get("findings") or []
                for item in issues:
                    if not isinstance(item, dict):
                        continue
                    sev = str(item.get("severity") or item.get("level") or "").upper()
                    rec = {
                        "path": str(item.get("path") or item.get("file") or ""),
                        "code": str(item.get("code") or ""),
                        "message": str(item.get("message") or item.get("msg") or ""),
                    }
                    if sev == "ERROR":
                        parsed_errors.append(rec)
                    else:
                        parsed_warnings.append(rec)
                for e in data.get("errors") or []:
                    parsed_errors.append(e if isinstance(e, dict) else {"path": "", "code": "LINT", "message": str(e)})
                for w in data.get("warnings") or []:
                    parsed_warnings.append(w if isinstance(w, dict) else {"path": "", "code": "WARN", "message": str(w)})
            elif isinstance(data, list):
                for item in data:
                    if isinstance(item, dict):
                        sev = str(item.get("severity") or item.get("level") or "").upper()
                        rec = {
                            "path": str(item.get("path") or item.get("file") or ""),
                            "code": str(item.get("code") or ""),
                            "message": str(item.get("message") or item.get("msg") or ""),
                        }
                        if sev == "ERROR":
                            parsed_errors.append(rec)
                        else:
                            parsed_warnings.append(rec)
        except json.JSONDecodeError:
            if proc.returncode != 0:
                parsed_errors.append(
                    {
                        "path": "",
                        "code": "LINT_RUNTIME",
                        "message": (proc.stderr or stdout or f"vault_lint exited {proc.returncode}")[-400:],
                    }
                )
        return {
            "available": True,
            "raw_exit": int(proc.returncode),
            "errors": parsed_errors,
            "warnings": parsed_warnings,
        }


def submit_obsidian_proposal(
    *,
    config: AppConfig,
    title: str,
    operations: list[dict[str, object]],
    meeting_id: str | None = None,
    session_ids: list[str] | None = None,
    summary: str = "",
    submitted_by: str = "agent",
) -> dict[str, object]:
    """Validate, diff, dry-run `vault_lint.py`, and stage an Obsidian deposit proposal for human sign-off."""
    vault = config.knowledge_vault
    if vault is None or not vault.exists():
        raise ValueError("未配置有效的 knowledge.vault（Obsidian 知识库路径）")
    if not title.strip():
        raise ValueError("提案标题不能为空")
    if not operations:
        raise ValueError("至少需要包含一个文件写入操作")

    normalized_ops: list[dict[str, str]] = []
    diffs: list[dict[str, object]] = []
    seen_paths: set[str] = set()
    for raw_op in operations:
        rel, abs_path = _validate_rel_path(vault, str(raw_op.get("path") or ""))
        if rel in seen_paths:
            raise ValueError(f"同一提案包含重复路径: {rel}")
        seen_paths.add(rel)

        content = str(raw_op.get("content") or "")
        if not content.strip():
            raise ValueError(f"写入内容不能为空: {rel}")
        exists = abs_path.is_file()
        kind = str(raw_op.get("kind") or ("update" if exists else "create"))
        layer = str(raw_op.get("layer") or ("episodic" if rel.startswith(EPISODIC_PREFIXES) else "semantic"))
        reason = str(raw_op.get("reason") or "")

        # Enforce AGENTS.md §8: never silently overwrite historical episodic narrative!
        if exists and rel.startswith(EPISODIC_PREFIXES):
            raise ValueError(f"违反 AGENTS.md §8：episodic 历史笔记禁止覆写正文（请新建文件或仅人工核准元数据修正）: {rel}")

        old_text = abs_path.read_text(encoding="utf-8", errors="ignore") if exists else ""
        diff_lines = list(
            difflib.unified_diff(
                old_text.splitlines(),
                content.splitlines(),
                fromfile=f"a/{rel}" if exists else "/dev/null",
                tofile=f"b/{rel}",
                lineterm="",
                n=3,
            )
        )
        added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
        removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
        normalized_ops.append(
            {
                "path": rel,
                "kind": "update" if exists else "create",
                "layer": layer,
                "reason": reason,
                "content": content,
            }
        )
        diffs.append(
            {
                "path": rel,
                "kind": "update" if exists else "create",
                "layer": layer,
                "reason": reason,
                "added_lines": added,
                "removed_lines": removed,
                "obsidian_uri": obsidian_open_uri(vault, rel),
                "diff": "\n".join(diff_lines[:220]),
                "truncated": len(diff_lines) > 220,
            }
        )

    lint_report = _run_staged_vault_lint(vault, normalized_ops)
    err_count = len(lint_report.get("errors") or [])
    warn_count = len(lint_report.get("warnings") or [])
    proposal_id = f"prop_{uuid4().hex[:16]}"
    now = _now()
    clean_sessions = [str(s) for s in (session_ids or []) if str(s).strip()]

    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        conn.execute(
            """
            insert into obsidian_proposals (
              proposal_id, meeting_id, session_ids_json, title, summary, submitted_by,
              status, ops_json, diffs_json, lint_json, lint_error_count, lint_warn_count,
              feedback, receipt_id, created_at, updated_at, decided_at
            ) values (?, ?, ?, ?, ?, ?, 'pending_review', ?, ?, ?, ?, ?, '', null, ?, ?, null)
            """,
            (
                proposal_id,
                meeting_id,
                json.dumps(clean_sessions, ensure_ascii=False),
                title.strip(),
                summary.strip(),
                submitted_by.strip() or "agent",
                json.dumps(normalized_ops, ensure_ascii=False),
                json.dumps(diffs, ensure_ascii=False),
                json.dumps(lint_report, ensure_ascii=False),
                err_count,
                warn_count,
                now,
                now,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    return get_obsidian_proposal(config=config, proposal_id=proposal_id)


def _format_proposal_row(row: dict) -> dict[str, object]:
    return {
        "proposal_id": row["proposal_id"],
        "meeting_id": row["meeting_id"],
        "session_ids": json.loads(row["session_ids_json"] or "[]"),
        "title": row["title"],
        "summary": row["summary"],
        "submitted_by": row["submitted_by"],
        "status": row["status"],
        "diffs": json.loads(row["diffs_json"] or "[]"),
        "lint": json.loads(row["lint_json"] or "{}"),
        "lint_error_count": int(row["lint_error_count"] or 0),
        "lint_warn_count": int(row["lint_warn_count"] or 0),
        "feedback": row["feedback"] or "",
        "receipt_id": row["receipt_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "decided_at": row["decided_at"],
    }


def get_obsidian_proposal(*, config: AppConfig, proposal_id: str) -> dict[str, object]:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        row = conn.execute("select * from obsidian_proposals where proposal_id = ?", (proposal_id,)).fetchone()
        if row is None:
            raise ValueError(f"proposal not found: {proposal_id}")
        return _format_proposal_row(dict(row))
    finally:
        conn.close()


def list_obsidian_proposals(
    *, config: AppConfig, status: str | None = None, limit: int = 50
) -> list[dict[str, object]]:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        if status:
            rows = fetch_all(
                conn,
                "select * from obsidian_proposals where status = ? order by updated_at desc limit ?",
                (status, max(1, min(limit, 200))),
            )
        else:
            rows = fetch_all(
                conn,
                "select * from obsidian_proposals order by case status when 'pending_review' then 0 else 1 end, updated_at desc limit ?",
                (max(1, min(limit, 200)),),
            )
        return [_format_proposal_row(r) for r in rows]
    finally:
        conn.close()


def approve_obsidian_proposal(*, config: AppConfig, proposal_id: str) -> dict[str, object]:
    """Human sign-off: atomically write lint-verified markdown files to Obsidian and record publication receipts."""
    vault = config.knowledge_vault
    if vault is None or not vault.exists():
        raise ValueError("未配置有效的 knowledge.vault")

    conn = connect(config.database_path)
    try:
        initialize(conn)
        row = conn.execute("select * from obsidian_proposals where proposal_id = ?", (proposal_id,)).fetchone()
        if row is None:
            raise ValueError(f"proposal not found: {proposal_id}")
        if row["status"] != "pending_review":
            raise ValueError(f"提案当前状态为 {row['status']}，无法重复批准")
        ops = json.loads(row["ops_json"] or "[]")
        session_ids = json.loads(row["session_ids_json"] or "[]")
    finally:
        conn.close()

    # Re-run staged lint right before writing so vault drift cannot sneak an ERROR past the gate
    lint_report = _run_staged_vault_lint(vault, ops)
    if len(lint_report.get("errors") or []) > 0:
        raise ValueError(f"vault_lint.py 检测到 {len(lint_report['errors'])} 条 ERROR，禁止写入 Obsidian")

    written_paths: list[str] = []
    for op in ops:
        rel, abs_path = _validate_rel_path(vault, op["path"])
        if abs_path.is_file() and rel.startswith(EPISODIC_PREFIXES):
            raise ValueError(f"episodic 历史文件已存在，拒绝覆盖: {rel}")
        write_text_atomic(abs_path, op["content"])
        written_paths.append(rel)

    now = _now()
    receipt_id = f"rcpt_{uuid4().hex[:16]}"
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        conn.execute(
            """
            update obsidian_proposals
            set status = 'approved', receipt_id = ?, lint_json = ?,
                lint_error_count = ?, lint_warn_count = ?, updated_at = ?, decided_at = ?
            where proposal_id = ?
            """,
            (
                receipt_id,
                json.dumps(lint_report, ensure_ascii=False),
                len(lint_report.get("errors") or []),
                len(lint_report.get("warnings") or []),
                now,
                now,
                proposal_id,
            ),
        )
        # Update knowledge_coverage for linked sessions with a cryptographic evidence snapshot
        from personal_context_node.evidence_ledger import snapshot_evidence_in_transaction

        for sid in session_ids:
            try:
                _, ev_rev_id, _ = snapshot_evidence_in_transaction(conn, sid, now=now)
            except ValueError:
                continue
            existing = conn.execute("select detail_json from knowledge_coverage where session_id = ?", (sid,)).fetchone()
            detail = json.loads(existing["detail_json"]) if existing and existing["detail_json"] else {}
            refs = list(detail.get("references") or [])
            for p in written_paths:
                if p not in refs:
                    refs.append(p)
            detail["references"] = refs
            detail["proposal_id"] = proposal_id
            detail["receipt_id"] = receipt_id
            detail["published_at"] = now
            conn.execute(
                """
                insert into knowledge_coverage (session_id, evidence_revision_id, context_fingerprint, state, detail_json, updated_at)
                values (?, ?, ?, 'published', ?, ?)
                on conflict(session_id) do update set
                  evidence_revision_id = excluded.evidence_revision_id,
                  context_fingerprint = excluded.context_fingerprint,
                  state = 'published',
                  detail_json = excluded.detail_json,
                  updated_at = excluded.updated_at
                """,
                (sid, ev_rev_id, f"proposal:{proposal_id}", json.dumps(detail, ensure_ascii=False), now),
            )
        conn.commit()
    finally:
        conn.close()

    result = get_obsidian_proposal(config=config, proposal_id=proposal_id)
    result["written_paths"] = written_paths
    return result


def reject_obsidian_proposal(
    *, config: AppConfig, proposal_id: str, feedback: str = ""
) -> dict[str, object]:
    """Reject a staged proposal with optional feedback so the AI agent can revise."""
    now = _now()
    conn = connect(config.database_path)
    try:
        initialize(conn)
        row = conn.execute("select status from obsidian_proposals where proposal_id = ?", (proposal_id,)).fetchone()
        if row is None:
            raise ValueError(f"proposal not found: {proposal_id}")
        if row["status"] != "pending_review":
            raise ValueError(f"提案当前状态为 {row['status']}，无法退回")
        conn.execute("begin immediate")
        conn.execute(
            """
            update obsidian_proposals
            set status = 'rejected', feedback = ?, updated_at = ?, decided_at = ?
            where proposal_id = ?
            """,
            (feedback.strip(), now, now, proposal_id),
        )
        conn.commit()
    finally:
        conn.close()
    return get_obsidian_proposal(config=config, proposal_id=proposal_id)
