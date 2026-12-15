# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Zero-dependency JSON-RPC 2.0 Stdio MCP Server for WenJun (闻君) Personal Context Node.

Connects Antigravity, Claude Code, Codex, or Cursor directly to your local acoustic context engine
and Obsidian deposit gate — zero raw SQLite hacking, strict evidence provenance, and clickable
`#play=seg_xxx` audio anchors on every quote.

Run via:
  uv run wenjun-mcp [--config config/local.toml]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from personal_context_node.config import AppConfig
from personal_context_node.context_engine import (
    build_calibration_queue,
    build_meeting_context_pack,
    context_coverage_overview,
    get_person_voice_evidence,
    locate_segment,
    search_context,
)
from personal_context_node.meeting_workbench import list_meetings
from personal_context_node.obsidian_bridge import extract_obsidian_glossary
from personal_context_node.obsidian_deposit_gate import list_obsidian_proposals, submit_obsidian_proposal
from personal_context_node.person_obsidian_sync import build_person_sync_proposal
from personal_context_node.person_registry import (
    audit_person_registry,
    compute_cooccurrence_signals,
    record_person_role_change,
)

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "wenjun-personal-context-node", "version": "0.1.0"}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "v2c_context_coverage",
        "description": "Return 100% recording-to-context coverage, missing embeddings, unresolved anonymous voices, pending Obsidian proposals, and DB/cache health.",
        "inputSchema": {
            "type": "object",
            "properties": {"rescan_audio": {"type": "boolean", "default": False}},
        },
    },
    {
        "name": "v2c_list_meetings",
        "description": "List logical meetings with date, time window, title, context_route, knowledge_state, and finalization status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["all", "pending", "finalized"], "default": "all"},
                "date": {"type": "string", "description": "Optional YYYY-MM-DD filter"},
                "route": {"type": "string", "description": "Optional context_route filter"},
                "limit": {"type": "integer", "default": 30, "minimum": 1, "maximum": 200},
            },
        },
    },
    {
        "name": "v2c_get_meeting_context_pack",
        "description": "Fetch the full pcn_context_pack.v2 for a logical meeting: verified vs anonymous turns, clickable #play=seg_xxx audio anchors, DingTalk priors, and read-only Obsidian hot.md + person-card context.",
        "inputSchema": {
            "type": "object",
            "required": ["meeting_id"],
            "properties": {"meeting_id": {"type": "string"}},
        },
    },
    {
        "name": "v2c_search_speech",
        "description": "Full-text FTS5 search across all local transcribed speech segments, returning speaker, timestamp, text, and clickable #play=seg_xxx audio links.",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
        },
    },
    {
        "name": "v2c_locate_segment",
        "description": "Locate a specific segment_id to its owning logical meeting, speaker, transcript text, and playable #play=seg_xxx deep link.",
        "inputSchema": {
            "type": "object",
            "required": ["segment_id"],
            "properties": {"segment_id": {"type": "string"}},
        },
    },
    {
        "name": "v2c_person_evidence",
        "description": "Fetch a person's voice attribution statistics, linked Obsidian 人物模型 card, and recent confirmed speech quotes with #play=seg_xxx anchors.",
        "inputSchema": {
            "type": "object",
            "required": ["name_or_id"],
            "properties": {
                "name_or_id": {"type": "string"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
        },
    },
    {
        "name": "v2c_calibration_queue",
        "description": "Return the Active-Learning Top-leverage 2-minute human calibration queue (highest-impact anonymous voices to confirm).",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 8, "minimum": 1, "maximum": 30}},
        },
    },
    {
        "name": "v2c_obsidian_glossary",
        "description": "Return the read-only domain lexicon, topic hubs, person-card index, hotwords, and ASR confusion hints extracted from the configured Obsidian knowledge vault.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "v2c_submit_obsidian_proposal",
        "description": "Stage an Obsidian write proposal (episodic meeting log + optional semantic updates) through AGENTS.md guardrails and isolated tools/vault_lint.py dry-run for 1-click human approval in Context Studio.",
        "inputSchema": {
            "type": "object",
            "required": ["title", "operations"],
            "properties": {
                "title": {"type": "string"},
                "summary": {"type": "string", "default": ""},
                "meeting_id": {"type": "string"},
                "session_ids": {"type": "array", "items": {"type": "string"}},
                "submitted_by": {"type": "string", "default": "mcp-agent"},
                "operations": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["path", "content"],
                        "properties": {
                            "path": {"type": "string"},
                            "content": {"type": "string"},
                            "kind": {"type": "string", "enum": ["create", "update"]},
                            "layer": {"type": "string", "enum": ["episodic", "semantic", "index"]},
                            "reason": {"type": "string"},
                        },
                    },
                },
            },
        },
    },
    {
        "name": "v2c_list_proposals",
        "description": "List staged Obsidian deposit proposals with lint status, unified diffs, approval receipts, or human rejection feedback.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["pending_review", "approved", "rejected"]},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
        },
    },
    {
        "name": "v2c_person_registry_audit",
        "description": "Audit PCN person_profiles, SCD Type 2 role history, Tier-0/Tier-1 promotion queue, stale cards, and suspected ASR duplicates.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dormant_days": {"type": "integer", "default": 60, "minimum": 1, "maximum": 3650},
                "stale_rel_days": {"type": "integer", "default": 30, "minimum": 1, "maximum": 3650},
                "reference_date": {"type": "string", "description": "Optional YYYY-MM-DD override for deterministic audits."},
            },
        },
    },
    {
        "name": "v2c_person_update_role",
        "description": "Record an atomic SCD Type 2 org/role/manager transition (or overwrite_current correction) in SQLite person_role_history.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "person_id_or_name": {"type": "string"},
                "org": {"type": "string"},
                "role_title": {"type": "string"},
                "manager_person_id": {"type": "string"},
                "manager_name": {"type": "string"},
                "effective_date": {"type": "string", "description": "YYYY-MM-DD effective date"},
                "change_reason": {
                    "type": "string",
                    "enum": ["initial", "promotion", "transfer", "reorg", "correction", "dingtalk_sync"],
                    "default": "transfer",
                },
                "source": {
                    "type": "string",
                    "enum": ["manual", "obsidian_seed", "dingtalk_prior", "meeting_evidence"],
                    "default": "manual",
                },
                "evidence_ref": {"type": "string"},
                "overwrite_current": {"type": "boolean", "default": False},
            },
            "required": ["person_id_or_name"],
        },
    },
    {
        "name": "v2c_person_sync_propose",
        "description": "Generate and stage a lint-gated Obsidian proposal projecting SQLite person facts, SCD2 role history, co-occurrence signals, and/or Tier-0 roster.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "person_ids_or_names": {"type": "array", "items": {"type": "string"}},
                "sync_all_active": {"type": "boolean", "default": False},
                "sync_roster": {"type": "boolean", "default": True},
                "sync_relationships": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": False},
                "title": {"type": "string"},
                "summary": {"type": "string"},
            },
        },
    },
    {
        "name": "v2c_relationship_signals",
        "description": "Compute pairwise co-occurrence signals across finalized work meetings, stale relationship cards, and candidate pairs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "min_co_sessions": {"type": "integer", "default": 2, "minimum": 1, "maximum": 100},
                "stale_days": {"type": "integer", "default": 30, "minimum": 1, "maximum": 3650},
                "reference_date": {"type": "string"},
            },
        },
    },
]

RESOURCE_DEFINITIONS: list[dict[str, str]] = [
    {
        "uri": "v2c://coverage",
        "name": "v2c Context Coverage & Health",
        "description": "Live recording-to-context coverage, missing embeddings, and system health.",
        "mimeType": "application/json",
    },
    {
        "uri": "v2c://obsidian/glossary",
        "name": "Obsidian Domain Lexicon & Person Cards",
        "description": "Read-only topic hubs, person cards, hotwords, and ASR confusion hints from Obsidian.",
        "mimeType": "application/json",
    },
]


def _dispatch_tool(config: AppConfig, name: str, args: dict[str, Any]) -> Any:
    if name == "v2c_context_coverage":
        return context_coverage_overview(config=config, rescan_audio=bool(args.get("rescan_audio", False)))
    if name == "v2c_list_meetings":
        meetings = list_meetings(config=config, limit=None)
        status = str(args.get("status") or "all")
        date_filter = str(args.get("date") or "").strip()
        route_filter = str(args.get("route") or "").strip()
        limit = max(1, min(int(args.get("limit") or 30), 200))
        filtered = []
        for m in meetings:
            is_done = bool(m.get("finalized") and m["finalized"].get("current"))
            if status == "pending" and is_done:
                continue
            if status == "finalized" and not is_done:
                continue
            if date_filter and m.get("date_key") != date_filter:
                continue
            if route_filter and m.get("context_route") != route_filter:
                continue
            filtered.append(
                {
                    "meeting_id": m["meeting_id"],
                    "title": m["title"],
                    "date_key": m["date_key"],
                    "started_at": m["started_at"],
                    "ended_at": m["ended_at"],
                    "segment_count": m["segment_count"],
                    "recording_count": m["recording_count"],
                    "state": m["state"],
                    "context_route": m.get("context_route", "unreviewed"),
                    "knowledge_state": m.get("knowledge_state", "needs_reconstruction"),
                    "finalized": is_done,
                }
            )
            if len(filtered) >= limit:
                break
        return {"total_matched": len(filtered), "meetings": filtered}
    if name == "v2c_get_meeting_context_pack":
        return build_meeting_context_pack(config=config, meeting_id=str(args["meeting_id"]))
    if name == "v2c_search_speech":
        return search_context(config=config, query=str(args["query"]), limit=int(args.get("limit") or 20))
    if name == "v2c_locate_segment":
        return locate_segment(config=config, segment_id=str(args["segment_id"]))
    if name == "v2c_person_evidence":
        return get_person_voice_evidence(
            config=config, name_or_id=str(args["name_or_id"]), limit=int(args.get("limit") or 20)
        )
    if name == "v2c_calibration_queue":
        return build_calibration_queue(config=config, limit=int(args.get("limit") or 8))
    if name == "v2c_obsidian_glossary":
        return extract_obsidian_glossary(config=config)
    if name == "v2c_submit_obsidian_proposal":
        return submit_obsidian_proposal(
            config=config,
            title=str(args["title"]),
            operations=list(args["operations"]),
            meeting_id=args.get("meeting_id"),
            session_ids=args.get("session_ids"),
            summary=str(args.get("summary") or ""),
            submitted_by=str(args.get("submitted_by") or "mcp-agent"),
        )
    if name == "v2c_list_proposals":
        return {
            "proposals": list_obsidian_proposals(
                config=config, status=args.get("status"), limit=int(args.get("limit") or 20)
            )
        }
    if name == "v2c_person_registry_audit":
        return audit_person_registry(
            config,
            dormant_days=int(args.get("dormant_days") or 60),
            stale_rel_days=int(args.get("stale_rel_days") or 30),
            reference_date=args.get("reference_date"),
        )
    if name == "v2c_person_update_role":
        return record_person_role_change(
            config,
            str(args["person_id_or_name"]),
            org=args.get("org"),
            role_title=args.get("role_title"),
            manager_person_id=args.get("manager_person_id"),
            manager_name=str(args.get("manager_name") or ""),
            effective_date=args.get("effective_date"),
            change_reason=str(args.get("change_reason") or "transfer"),
            source=str(args.get("source") or "manual"),
            evidence_ref=str(args.get("evidence_ref") or ""),
            overwrite_current=bool(args.get("overwrite_current", False)),
        )
    if name == "v2c_person_sync_propose":
        return build_person_sync_proposal(
            config,
            person_ids_or_names=args.get("person_ids_or_names"),
            sync_all_active=bool(args.get("sync_all_active", False)),
            sync_roster=bool(args.get("sync_roster", True)),
            sync_relationships=bool(args.get("sync_relationships", False)),
            dry_run=bool(args.get("dry_run", False)),
            title=args.get("title"),
            summary=args.get("summary"),
            submitted_by="mcp:v2c_person_sync_propose",
        )
    if name == "v2c_relationship_signals":
        return compute_cooccurrence_signals(
            config,
            min_co_sessions=int(args.get("min_co_sessions") or 2),
            stale_days=int(args.get("stale_days") or 30),
            reference_date=args.get("reference_date"),
        )
    raise ValueError(f"unknown tool: {name}")


def handle_jsonrpc_message(config: AppConfig, message: dict[str, Any]) -> dict[str, Any] | None:
    """Process a single MCP JSON-RPC 2.0 message; return response dict or None for notifications."""
    msg_id = message.get("id")
    method = str(message.get("method") or "")
    params = message.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOL_DEFINITIONS}}
    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        tool_args = params.get("arguments") or {}
        try:
            data = _dispatch_tool(config, tool_name, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            }
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"resources": RESOURCE_DEFINITIONS}}
    if method == "resources/read":
        uri = str(params.get("uri") or "")
        try:
            if uri == "v2c://coverage":
                payload = context_coverage_overview(config=config)
            elif uri == "v2c://obsidian/glossary":
                payload = extract_obsidian_glossary(config=config)
            else:
                raise ValueError(f"unknown resource uri: {uri}")
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "contents": [
                        {"uri": uri, "mimeType": "application/json", "text": json.dumps(payload, ensure_ascii=False)}
                    ]
                },
            }
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32602, "message": str(exc)}}

    if msg_id is None:
        return None
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def load_config_for_mcp(config_path: str | None = None) -> AppConfig:
    candidate = Path(config_path) if config_path else Path(__file__).resolve().parents[2] / "config" / "local.toml"
    if candidate.is_file():
        return AppConfig.from_toml(candidate)
    return AppConfig()


def run_stdio_server(config: AppConfig) -> None:
    """Serve newline-delimited JSON-RPC 2.0 MCP requests over stdin/stdout."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        response = handle_jsonrpc_message(config, message)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="v2c / Personal Context Node Local MCP Server (stdio)")
    parser.add_argument("--config", default=None, help="Path to config/local.toml")
    args = parser.parse_args(argv)
    cfg = load_config_for_mcp(args.config)
    run_stdio_server(cfg)


if __name__ == "__main__":
    main()
