# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Comprehensive end-to-end tests for Person Model v2, SCD Type 2 Role History, Dual-Zone Obsidian Sync & v2 Lint."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from personal_context_node.cli import app as cli_app
from personal_context_node.config import AppConfig
from personal_context_node.context_engine import build_meeting_context_pack, get_person_voice_evidence
from personal_context_node.mcp_server import handle_jsonrpc_message
from personal_context_node.obsidian_bridge import extract_obsidian_glossary, match_obsidian_context, parse_frontmatter
from personal_context_node.obsidian_deposit_gate import approve_obsidian_proposal, submit_obsidian_proposal
from personal_context_node.person_obsidian_sync import (
    build_person_sync_proposal,
    replace_managed_block,
    sync_index_roster_text,
    sync_person_card_text,
    sync_relationship_card_text,
)
from personal_context_node.person_registry import (
    audit_person_registry,
    compute_cooccurrence_signals,
    get_person_role_at,
    list_person_deltas,
    list_person_role_history,
    lookup_dingtalk_contact,
    record_person_delta,
    record_person_role_change,
    seed_from_obsidian,
    soft_merge_person,
    update_person_delta_status,
    upsert_person_profile,
)
from personal_context_node.storage.sqlite import connect, fetch_all, initialize
from personal_context_node.web.app import create_app

REAL_VAULT_LINT = Path(os.environ["WENJUN_VAULT_LINT_PATH"]) if os.environ.get("WENJUN_VAULT_LINT_PATH") else Path("/nonexistent/vault_lint.py")


def _make_cfg(tmp_path: Path) -> tuple[AppConfig, Path, Path]:
    data_dir = tmp_path / "pcn_data"
    obsidian_personal = tmp_path / "PersonalContext"
    knowledge_vault = tmp_path / "KnowledgeVault"
    obsidian_personal.mkdir(parents=True, exist_ok=True)
    knowledge_vault.mkdir(parents=True, exist_ok=True)
    (knowledge_vault / "tools").mkdir(parents=True, exist_ok=True)
    if REAL_VAULT_LINT.is_file():
        shutil.copy2(REAL_VAULT_LINT, knowledge_vault / "tools" / "vault_lint.py")
    (knowledge_vault / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")
    (knowledge_vault / "hot.md").write_text(
        "---\ntitle: hot\ntype: index\nstatus: active\ndate: 2026-11-26\nupdated: 2026-11-26\n"
        "description: hot summary\ntags:\n  - artifact/index\n  - domain/work\n  - project/atlas\n---\n\n# Hot\n",
        encoding="utf-8",
    )
    (knowledge_vault / "index.md").write_text(
        "---\ntitle: index\ntype: index\nstatus: active\ndate: 2026-11-26\nupdated: 2026-11-26\n"
        "description: vault index\ntags:\n  - artifact/index\n  - domain/work\n  - project/atlas\n---\n\n"
        "- [[人物模型索引]]\n",
        encoding="utf-8",
    )
    (knowledge_vault / "人物模型").mkdir(parents=True, exist_ok=True)
    (knowledge_vault / "人物模型" / "人物").mkdir(parents=True, exist_ok=True)
    (knowledge_vault / "人物模型" / "关系").mkdir(parents=True, exist_ok=True)
    (knowledge_vault / "人物模型" / "人物模型索引.md").write_text(
        "---\ntitle: 人物模型索引\ntype: index\nstatus: active\ndate: 2026-08-01\nupdated: 2026-11-25\n"
        "description: 人物索引\ntags:\n  - artifact/index\n  - domain/people\n  - project/atlas\n---\n\n"
        "# 人物模型索引\n\n人工维护说明保留区。\n\n### 待建人物来源与边界\n\n### 李明\n- 原记录：CoreTeam 价值设计组组长（100001，主管 [[陈明]]），PCN 身份 `per_liming000000000000000000000000`，仅见 1 场 `[[2026-11-10 测试日志]]`。\n",
        encoding="utf-8",
    )
    (knowledge_vault / "进度汇报").mkdir(parents=True, exist_ok=True)
    (knowledge_vault / "进度汇报" / "2026-11-10 测试日志.md").write_text(
        "---\ntitle: 2026-11-10 测试日志\ntype: meeting-log\nstatus: active\ndate: 2026-11-10\nupdated: 2026-11-10\n"
        "description: test log\ntags:\n  - artifact/meeting-log\n  - domain/core\n  - project/atlas\n---\n\n# 会议纪要\n",
        encoding="utf-8",
    )
    cfg = AppConfig(
        data_dir=data_dir,
        obsidian_vault=obsidian_personal,
        knowledge_vault=knowledge_vault,
    )
    return cfg, knowledge_vault, data_dir / "db" / "personal_context.sqlite"


def _seed_sample_db(db_path: Path) -> None:
    conn = connect(db_path)
    try:
        initialize(conn)
        ts = "2026-11-26T00:00:00+00:00"
        people = [
            ("per_11111111111111111111111111111111", "陈明", "contact", 0),
            ("per_22222222222222222222222222222222", "林川", "contact", 0),
            ("per_liming00000000000000000000000000", "李明", "contact", 0),
            ("per_33333333333333333333333333333333", "赵凯", "contact", 0),
            ("per_laozhang000000000000000000000000", "老张", "contact", 0),
            ("per_zhangjun000000000000000000000000", "张军", "contact", 0),
            ("per_44444444444444444444444444444444", "孙伊帆", "contact", 0),
            ("per_55555555555555555555555555555555", "孙一方", "contact", 0),
            ("per_self0000000000000000000000000000", "我", "self", 1),
        ]
        for pid, name, ptype, is_self in people:
            conn.execute(
                "insert into persons (person_id, display_name, person_type, is_self, created_at, updated_at) values (?, ?, ?, ?, ?, ?)",
                (pid, name, ptype, is_self, ts, ts),
            )
        conn.execute(
            """
            insert into audio_files (
              audio_file_id, source_device, source_path, source_size_bytes, source_mtime_ns,
              local_raw_path, sha256, duration_ms, recorded_at, imported_at, status
            ) values ('aud_1', 'mic', '/tmp/a.wav', 100, 1, '/tmp/a.wav', 'sha1', 60000, ?, ?, 'transcribed')
            """,
            (ts, ts),
        )
        # 3 finalized sessions + 1 finalized logical meeting
        sessions = [
            ("ses_s1", "2026-03-10", "会议一"),
            ("ses_s2", "2026-06-20", "会议二"),
            ("ses_s3", "2026-11-10", "会议三"),
        ]
        for idx, (sid, dk, name) in enumerate(sessions, start=1):
            conn.execute(
                """
                insert into sessions (
                  session_id, date_key, started_at, ended_at, source, segment_count, active_speech_ms,
                  name, first_segment_id, exclude_from_memory, created_at, updated_at
                ) values (?, ?, ?, ?, 'diarize', 1, 5000, ?, ?, 0, ?, ?)
                """,
                (sid, dk, f"{dk}T09:00:00+08:00", f"{dk}T10:00:00+08:00", name, f"seg_{idx}", ts, ts),
            )
            conn.execute(
                """
                insert into transcript_segments (
                  segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms,
                  absolute_start_at, absolute_end_at, text, language, speaker, evidence_id, is_active, created_at
                ) values (?, 'aud_1', 'chk_1', ?, 0, 5000, ?, ?, ?, 'zh', 'spk_0', ?, 1, ?)
                """,
                (
                    f"seg_{idx}",
                    sid,
                    f"{dk}T09:05:00+08:00",
                    f"{dk}T09:05:05+08:00",
                    f"第{idx}场已定稿会议里关于项目推进的完整讨论内容。",
                    f"ev_{idx}",
                    ts,
                ),
            )

        # Finalize ses_s1 & ses_s2 via session_finalizations
        for sid in ("ses_s1", "ses_s2"):
            conn.execute(
                """
                insert into session_finalizations (
                  session_id, finalized_at, export_md_path, export_json_path, present_count, segment_count
                ) values (?, ?, '/tmp/e.md', '/tmp/e.json', 3, 1)
                """,
                (sid, ts),
            )
        # Assign 陈明, 赵凯 across ses_s1 & ses_s2 & ses_s3
        overrides = [
            ("seg_1", "陈明", "per_11111111111111111111111111111111", "manual"),
            ("seg_2", "赵凯", "per_33333333333333333333333333333333", "manual"),
            ("seg_3", "赵凯", "per_33333333333333333333333333333333", "manual"),
        ]
        for seg_id, label, pid, src in overrides:
            conn.execute(
                """
                insert into segment_person_overrides (
                  segment_id, person_label, updated_at, person_id, source
                ) values (?, ?, ?, ?, ?)
                """,
                (seg_id, label, ts, pid, src),
            )

        sp_rows = [
            ("ses_s1", "per_11111111111111111111111111111111"),
            ("ses_s1", "per_33333333333333333333333333333333"),
            ("ses_s1", "per_self0000000000000000000000000000"),
            ("ses_s2", "per_11111111111111111111111111111111"),
            ("ses_s2", "per_33333333333333333333333333333333"),
            ("ses_s2", "per_self0000000000000000000000000000"),
            ("ses_s2", "per_laozhang000000000000000000000000"),
        ]
        for sid, pid in sp_rows:
            conn.execute(
                """
                insert into session_participants (
                  session_id, person_id, status, source, updated_at
                ) values (?, ?, 'present', 'reviewed', ?)
                """,
                (sid, pid, ts),
            )

        # ses_s3 wrapped in logical meeting `meeting_m3`
        conn.execute(
            "insert into logical_meetings (meeting_id, title, state, created_at, updated_at) values ('meeting_m3', '2026-11-10 测试物流讨论', 'accepted', ?, ?)",
            (ts, ts),
        )
        payload = json.dumps({"spans": [{"session_id": "ses_s3", "segment_ids": ["seg_3"]}]}, ensure_ascii=False)
        conn.execute(
            "insert into logical_meeting_revisions (revision_id, meeting_id, payload_json, created_at) values ('rev_m3', 'meeting_m3', ?, ?)",
            (payload, ts),
        )
        conn.execute("update logical_meetings set current_revision_id = 'rev_m3' where meeting_id = 'meeting_m3'")
        conn.execute(
            """
            insert into meeting_finalizations (
              finalization_id, meeting_id, boundary_revision_id, input_revision, finalized_at,
              export_md_path, export_json_path, md_sha256, json_sha256, present_count, segment_count
            ) values ('fin_m3', 'meeting_m3', 'rev_m3', 'in_1', ?, '/tmp/m.md', '/tmp/m.json', 'a', 'b', 4, 1)
            """,
            (ts,),
        )
        for pid in (
            "per_33333333333333333333333333333333",
            "per_liming00000000000000000000000000",
            "per_zhangjun000000000000000000000000",
            "per_22222222222222222222222222222222",
        ):
            conn.execute(
                "insert into meeting_participants (meeting_id, person_id, status, source, updated_at) values ('meeting_m3', ?, 'present', 'reviewed', ?)",
                (pid, ts),
            )
        conn.commit()
    finally:
        conn.close()


def _write_sample_cards(knowledge_vault: Path) -> None:
    (knowledge_vault / "人物模型" / "人物" / "陈明.md").write_text(
        """---
title: 陈明
type: person-model
status: active
schema_version: person-model/v2
profile_tier: active
date: 2026-08-01
updated: 2026-08-15
description: CoreTeam 团队负责人
pcn_person_id: per_11111111111111111111111111111111
entity_granularity: individual
scope: work
tags:
  - people/team
  - artifact/person-model
---

# 陈明

## 事实档案与证据锚点

<!-- pcn:facts:start -->
旧事实占位
<!-- pcn:facts:end -->

## 当前职责与关注焦点

统筹 Atlas 2.5 与 CoreTeam 核心研发边界 (2026-08-15, [[2026-11-10 测试日志]])。

## 稳定决策侧写

偏好机制明确后再推进编码 (2026-08-15, [[2026-11-10 测试日志]])。

## 沟通与说服手册

先给接口契约与红线，再讨论排期 (2026-08-15, [[2026-11-10 测试日志]])。

## 关键关系

向高管层汇报，并与 [[张军]] 协同交付 (2026-08-15, [[2026-11-10 测试日志]])。

## 近期演进与待验证假设

- 关注工业本体与工作流收敛节奏。
""",
        encoding="utf-8",
    )
    (knowledge_vault / "人物模型" / "人物" / "张军.md").write_text(
        """---
title: 张军
type: person-model
status: active
date: 2026-08-01
updated: 2026-08-15
description: 未绑定 ID 的存量 v1 人物卡
tags:
  - people/team
  - artifact/person-model
---

# 张军

## 核心认知

老卡正文。
""",
        encoding="utf-8",
    )
    (knowledge_vault / "人物模型" / "关系" / "我--陈明.md").write_text(
        """---
title: 我--陈明
type: relationship-model
status: active
schema_version: relationship-model/v2
date: 2026-08-01
updated: 2026-08-15
description: 架构协作关系
participants:
  - 我
  - 陈明
tags:
  - relationship/work
  - artifact/relationship-model
---

# 我--陈明

## 共现证据锚点

<!-- pcn:cooccurrence:start -->
待同步
<!-- pcn:cooccurrence:end -->

## 关系定位与稳定互动模式

长期产品架构互补 (2026-08-15, [[2026-11-10 测试日志]])。

## 冲突轴与权力/校正方向

需要显式契约消除歧义。

## 关键说服与收敛事件

通过 Spec 评审达成共识 (2026-08-15, [[2026-11-10 测试日志]])。

## 当前状态

高频协作进行中。

## 下一次沟通策略

以端到端验收证据驱动。
""",
        encoding="utf-8",
    )


def test_schema_v3_to_v4_migration_and_partial_unique_index(tmp_path: Path) -> None:
    db_path = tmp_path / "v3.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            create table schema_migrations (version integer primary key, name text not null, applied_at text not null);
            insert into schema_migrations (version, name, applied_at) values
              (1, 'base_schema', '2026-01-01T00:00:00Z'),
              (2, 'context_engine_v2_indexes_and_compression', '2026-02-01T00:00:00Z'),
              (3, 'context_studio_v3_obsidian_proposals', '2026-03-01T00:00:00Z');
            create table persons (
              person_id text primary key, display_name text not null, person_type text not null,
              is_self integer not null default 0, created_at text not null, updated_at text not null
            );
            insert into persons values ('per_a', '测试员', 'contact', 0, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            """
        )
        conn.commit()
    finally:
        conn.close()

    conn2 = connect(db_path)
    try:
        initialize(conn2)
        initialize(conn2)
        tables = {r["name"] for r in fetch_all(conn2, "select name from sqlite_master where type='table'")}
        assert {"person_profiles", "person_role_history", "person_delta_ledger"}.issubset(tables)
        conn2.execute(
            """
            insert into person_role_history (
              role_history_id, person_id, org, role_title, manager_name, valid_from, valid_to,
              change_reason, source, evidence_ref, created_at, updated_at
            ) values ('r1', 'per_a', 'OrgA', 'Eng', '', '2026-01-01', null, 'initial', 'manual', '', 't', 't')
            """
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn2.execute(
                """
                insert into person_role_history (
                  role_history_id, person_id, org, role_title, manager_name, valid_from, valid_to,
                  change_reason, source, evidence_ref, created_at, updated_at
                ) values ('r2', 'per_a', 'OrgB', 'Lead', '', '2026-05-01', null, 'promotion', 'manual', '', 't', 't')
                """
            )
    finally:
        conn2.close()


def test_scd2_role_history_time_travel_bridge_and_lossless_sync(tmp_path: Path) -> None:
    cfg, vault, db_path = _make_cfg(tmp_path)
    _seed_sample_db(db_path)
    _write_sample_cards(vault)

    upsert_person_profile(
        config=cfg,
        person_id_or_name="陈明",
        scope="work",
        profile_tier="active",
        employee_id="010001",
        projects=["Atlas2.5", "CoreTeam"],
        obsidian_card_path="人物模型/人物/陈明.md",
    )
    # 1. Initial role
    r1 = record_person_role_change(
        cfg,
        "per_11111111111111111111111111111111",
        org="CoreTeam 架构组",
        role_title="架构师",
        manager_name="林溪",
        effective_date="2025-09-01",
        change_reason="initial",
        source="obsidian_seed",
        evidence_ref="进度汇报/2026-11-10 测试日志.md",
    )
    assert r1["action"] == "created"

    # 2. Idempotent repeat does not add duplicate row
    noop = record_person_role_change(
        cfg,
        "陈明",
        org="CoreTeam 架构组",
        role_title="架构师",
        manager_name="林溪",
        effective_date="2026-02-01",
        change_reason="transfer",
    )
    assert noop["changed"] is False and noop["action"] == "noop"

    # 3. Promotion transition on 2026-09-01 (after card.updated 2026-08-15 to trigger stale alert)
    r2 = record_person_role_change(
        cfg,
        "陈明",
        org="TPT 平台研发中心",
        role_title="研发负责人",
        manager_name="林溪",
        effective_date="2026-09-01",
        change_reason="promotion",
        evidence_ref="2026-09-01 晋升任命",
    )
    assert r2["action"] == "transitioned" and r2["history_count"] == 2

    # 4. Reject out-of-order past effective_date
    with pytest.raises(ValueError, match="早于当前任职生效日"):
        record_person_role_change(
            cfg,
            "陈明",
            org="旧组",
            role_title="旧岗",
            effective_date="2026-03-01",
            change_reason="transfer",
        )

    # 5. overwrite_current correction keeps history_count == 2
    r_fix = record_person_role_change(
        cfg,
        "陈明",
        role_title="首席架构与研发负责人",
        change_reason="correction",
        overwrite_current=True,
    )
    assert r_fix["action"] == "overwritten" and r_fix["history_count"] == 2

    hist = list_person_role_history(cfg, "陈明")
    assert len(hist) == 2
    assert hist[0]["valid_to"] is None and hist[0]["role_title"] == "首席架构与研发负责人"
    assert hist[1]["valid_to"] == "2026-09-01" and hist[1]["role_title"] == "架构师"

    conn = connect(db_path)
    try:
        role_march = get_person_role_at(conn, "per_11111111111111111111111111111111", "2026-03-10")
        role_sept = get_person_role_at(conn, "per_11111111111111111111111111111111", "2026-09-05")
        assert role_march is not None and role_march["role_title"] == "架构师"
        assert role_sept is not None and role_sept["role_title"] == "首席架构与研发负责人"
    finally:
        conn.close()

    # 6. Lossless dual-zone sync preserves narrative + updated while flagging role_effective_from > card.updated
    raw_card = (vault / "人物模型" / "人物" / "陈明.md").read_text(encoding="utf-8")
    synced = sync_person_card_text(
        raw_card,
        profile=upsert_person_profile(config=cfg, person_id_or_name="陈明", aliases=["老周"]),
        current_role=hist[0],
        role_history=hist,
        meeting_stats={
            "finalized_work_meetings": 2,
            "total_sessions": 2,
            "confirmed_segments": 1,
            "last_seen": "2026-09-05",
            "recent_meeting_logs": ["进度汇报/2026-11-10 测试日志.md"],
        },
        known_stems={"陈明", "张军", "2026-11-10 测试日志"},
        sync_date="2026-11-26",
    )
    assert synced["stale_cognitive_alert"] is True
    out_text = str(synced["content"])
    fm_after, body_after = parse_frontmatter(out_text)
    assert fm_after["updated"] == "2026-08-15"
    assert fm_after["role_effective_from"] == "2026-09-01"
    assert "任职变动复核提醒" in out_text
    assert "| 2025-09-01 | 2026-09-01 | CoreTeam 架构组 | 架构师 |" in out_text
    assert "偏好机制明确后再推进编码" in body_after
    # Second sync with another date leaves prose byte-for-byte identical outside managed block
    resynced = sync_person_card_text(
        out_text,
        profile=upsert_person_profile(config=cfg, person_id_or_name="陈明"),
        current_role=hist[0],
        role_history=hist,
        meeting_stats={"finalized_work_meetings": 2, "total_sessions": 2, "confirmed_segments": 1, "last_seen": "2026-06-20"},
        sync_date="2026-11-27",
    )
    assert out_text.split("<!-- pcn:facts:end -->", 1)[1] == str(resynced["content"]).split("<!-- pcn:facts:end -->", 1)[1]

    # Corrupted managed block raises ValueError instead of silent clobber
    with pytest.raises(ValueError, match="MANAGED-BLOCK-BROKEN"):
        replace_managed_block("<!-- pcn:facts:start -->\nbroken", "facts", "new")


def test_soft_merge_and_three_tier_bridge_priority(tmp_path: Path) -> None:
    cfg, vault, _db_path = _make_cfg(tmp_path)
    _seed_sample_db(cfg.database_path)
    _write_sample_cards(vault)
    upsert_person_profile(
        config=cfg,
        person_id_or_name="陈明",
        scope="work",
        profile_tier="active",
        obsidian_card_path="人物模型/人物/陈明.md",
    )
    record_person_role_change(
        cfg,
        "per_11111111111111111111111111111111",
        org="旧组",
        role_title="架构师",
        effective_date="2026-01-01",
        change_reason="initial",
    )
    record_person_role_change(
        cfg,
        "per_11111111111111111111111111111111",
        org="新组",
        role_title="负责人",
        effective_date="2026-07-01",
        change_reason="promotion",
    )
    merge_res = soft_merge_person(
        cfg,
        "per_laozhang000000000000000000000000",
        "per_zhangjun000000000000000000000000",
        reason="同一人合并测试",
    )
    assert merge_res["source_preserved"] is True and "老张" in merge_res["target_aliases"]
    upsert_person_profile(
        config=cfg,
        person_id_or_name="张军",
        scope="work",
        profile_tier="active",
        obsidian_card_path="人物模型/人物/张军.md",
    )

    # Tier 1 (`pcn_person_id`), Tier 2 (`merged_into_person_id`), Tier 3 (`name_or_alias` id_unbound=True)
    ctx = match_obsidian_context(
        config=cfg,
        title="架构对齐",
        participant_names=["张军", "林川"],
        participant_person_ids=[
            "per_11111111111111111111111111111111",
            "per_laozhang000000000000000000000000",
        ],
        meeting_date="2026-03-10",
    )
    cards = {c["name"]: c for c in ctx["participant_cards"]}
    assert cards["陈明"]["matched_by"] == "pcn_person_id"
    assert cards["陈明"]["id_unbound"] is False
    assert cards["陈明"]["role_at_meeting"]["role_title"] == "架构师"
    assert cards["陈明"]["current_role"]["role_title"] == "负责人"
    assert cards["张军"]["matched_by"] == "merged_into_person_id"
    assert cards["张军"]["id_unbound"] is False

    # Name fallback without ID marks `id_unbound: True`
    ctx_fallback = match_obsidian_context(
        config=cfg,
        title="对齐",
        participant_names=["张军"],
    )
    assert ctx_fallback["participant_cards"][0]["id_unbound"] is True

    # Context Engine integration: build_meeting_context_pack & get_person_voice_evidence
    pack = build_meeting_context_pack(config=cfg, meeting_id="meeting_m3")
    assert pack["meeting"]["meeting_id"] == "meeting_m3"
    assert any(c["name"] == "张军" for c in pack["obsidian_context"]["participant_cards"])
    ev = get_person_voice_evidence(config=cfg, name_or_id="陈明")
    assert ev["current_role"]["role_title"] == "负责人"
    assert ev["recent_utterances"][0]["role_at_utterance"]["role_title"] == "架构师"


def test_audit_cooccurrence_delta_ledger_and_gated_proposals(tmp_path: Path) -> None:
    cfg, vault, _db_path = _make_cfg(tmp_path)
    _seed_sample_db(cfg.database_path)
    _write_sample_cards(vault)

    # Seed from obsidian index & active cards
    seed_res = seed_from_obsidian(cfg, apply=True)
    assert seed_res["bound_active_count"] == 2
    assert seed_res["seeded_roster_count"] >= 1

    # Delta ledger lifecycle
    d_row = record_person_delta(
        config=cfg,
        source_note_path="进度汇报/2026-11-10 测试日志.md",
        target_kind="person",
        target_key="per_33333333333333333333333333333333",
        dimension="当前职责",
        summary="主导工业现场交付协同",
    )
    assert len(list_person_deltas(config=cfg, status="pending")) == 1
    update_person_delta_status(config=cfg, delta_id=str(d_row["delta_id"]), status="merged", resolved_proposal_id="prop_x")
    assert len(list_person_deltas(config=cfg, status="pending")) == 0

    audit = audit_person_registry(cfg, reference_date="2026-11-26")
    promo_names = {x["display_name"] for x in audit["promotion_candidates"]}
    roster_names = {x["display_name"] for x in audit["roster_contacts"]}
    dup_pairs = {(d["person_a_name"], d["person_b_name"]) for d in audit["suspected_duplicates"]}
    assert "赵凯" in promo_names
    assert "李明" in roster_names
    assert ("孙一方", "孙伊帆") in dup_pairs

    co = compute_cooccurrence_signals(cfg, min_co_sessions=2, stale_days=30, reference_date="2026-11-26")
    assert len(co["existing_cards"]) == 1 and co["existing_cards"][0]["co_sessions"] == 2
    assert co["existing_cards"][0]["is_stale"] is False  # updated 2026-08-15, last_co 2026-06-20

    # Sync proposal goes through obsidian_deposit_gate & real vault_lint.py with 0 errors
    upsert_person_profile(
        config=cfg,
        person_id_or_name="陈明",
        scope="work",
        profile_tier="active",
        obsidian_card_path="人物模型/人物/陈明.md",
    )
    record_person_role_change(
        cfg,
        "陈明",
        org="CoreTeam",
        role_title="负责人",
        effective_date="2026-09-01",
        change_reason="initial",
    )
    prop_res = build_person_sync_proposal(
        cfg,
        person_ids_or_names=["陈明"],
        sync_roster=True,
        sync_relationships=True,
        dry_run=False,
    )
    assert prop_res["submitted"] is True
    prop = prop_res["proposal"]
    assert prop["status"] == "pending_review"
    assert prop["lint_error_count"] == 0, f"unexpected lint errors: {prop['lint']}"
    approved = approve_obsidian_proposal(config=cfg, proposal_id=str(prop["proposal_id"]))
    assert approved["status"] == "approved"

    # Vault glossary recognizes v2 fields and relationship cards
    glossary = extract_obsidian_glossary(config=cfg, force=True)
    assert len(glossary["relationship_cards"]) == 1
    assert any(c["name"] == "陈明" and c["schema_version"] == "person-model/v2" for c in glossary["person_cards"])


@pytest.mark.skipif(not REAL_VAULT_LINT.is_file(), reason="optional external vault_lint.py not configured")
def test_real_vault_lint_v2_error_and_warn_gates(tmp_path: Path) -> None:
    _cfg, vault, _db_path = _make_cfg(tmp_path)
    _write_sample_cards(vault)

    # Valid v2 person + broken v2 person + bloated buffer/chars + v1 legacy + invalid rel
    (vault / "人物模型" / "人物" / "坏卡.md").write_text(
        """---
title: 坏卡
type: person-model
status: active
schema_version: person-model/v2
date: 2026-11-26
updated: 2026-11-26
description: 缺少 ID 与节且含日期追加节
tags:
  - people/team
  - artifact/person-model
---

# 坏卡

<!-- pcn:facts:start -->
未闭合受控块

## 2026-11-25 增量追加

## 近期演进与待验证假设

- 1
- 2
- 3
- 4
- 5
- 6
""",
        encoding="utf-8",
    )
    (vault / "人物模型" / "关系" / "坏关系.md").write_text(
        """---
title: 坏关系
type: relationship-model
status: active
schema_version: relationship-model/v2
date: 2026-11-26
updated: 2026-11-26
description: 缺少参与方与规范节
tags:
  - relationship/work
  - artifact/relationship-model
---

# 坏关系

## 2026-11-25 追加节
""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(vault / "tools" / "vault_lint.py"), "--json"],
        cwd=str(vault),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    report = json.loads(proc.stdout)
    err_codes = {(e["file"], e["code"]) for e in report["errors"]}
    warn_codes = {(w["file"], w["code"]) for w in report["warnings"]}

    assert ("人物模型/人物/坏卡.md", "MANAGED-BLOCK-BROKEN") in err_codes
    assert ("人物模型/人物/坏卡.md", "PERSON-ID-MISSING") in err_codes
    assert ("人物模型/人物/坏卡.md", "PERSON-SECTION-MISSING") in err_codes
    assert ("人物模型/人物/坏卡.md", "PERSON-DATE-APPEND") in err_codes
    assert ("人物模型/人物/坏卡.md", "PERSON-BUFFER-OVERFLOW") in warn_codes
    assert ("人物模型/人物/张军.md", "SCHEMA-V1-LEGACY") in warn_codes
    assert ("人物模型/关系/坏关系.md", "REL-PARTICIPANTS-MISSING") in err_codes
    assert ("人物模型/关系/坏关系.md", "REL-SECTION-MISSING") in err_codes
    assert ("人物模型/关系/坏关系.md", "REL-DATE-APPEND") in err_codes


def test_cli_mcp_web_rest_and_dingtalk_lookup(tmp_path: Path) -> None:
    cfg, vault, _db_path = _make_cfg(tmp_path)
    _seed_sample_db(cfg.database_path)
    _write_sample_cards(vault)
    cfg_file = tmp_path / "local.toml"
    cfg_file.write_text(
        f'[paths]\ndata_dir = "{cfg.data_dir}"\nobsidian_vault = "{cfg.obsidian_vault}"\n'
        f'[knowledge]\nvault = "{vault}"\n',
        encoding="utf-8",
    )

    runner = CliRunner()
    res_seed = runner.invoke(cli_app, ["person", "seed-from-obsidian", "--apply", "--config", str(cfg_file)])
    assert res_seed.exit_code == 0, res_seed.output
    assert json.loads(res_seed.stdout)["bound_active_count"] == 2

    res_prof = runner.invoke(
        cli_app,
        ["person", "set-profile", "赵凯", "--scope", "work", "--pin-active", "--config", str(cfg_file)],
    )
    assert res_prof.exit_code == 0 and json.loads(res_prof.stdout)["pinned_active"] is True

    res_role = runner.invoke(
        cli_app,
        [
            "person",
            "set-role",
            "陈明",
            "--org",
            "CoreTeam",
            "--role",
            "CTO",
            "--effective-date",
            "2026-10-01",
            "--reason",
            "promotion",
            "--config",
            str(cfg_file),
        ],
    )
    assert res_role.exit_code == 0 and json.loads(res_role.stdout)["action"] == "created"

    res_hist = runner.invoke(
        cli_app,
        ["person", "role-history", "陈明", "--on-date", "2026-10-15", "--config", str(cfg_file)],
    )
    assert res_hist.exit_code == 0 and json.loads(res_hist.stdout)["role_at_date"]["role_title"] == "CTO"

    res_audit = runner.invoke(cli_app, ["person", "audit", "--json", "--config", str(cfg_file)])
    assert res_audit.exit_code == 0 and json.loads(res_audit.stdout)["summary"]["total_contacts"] == 9

    # MCP JSON-RPC 4 new tools
    tools_list = handle_jsonrpc_message(cfg, {"jsonrpc": "2.0", "id": 10, "method": "tools/list", "params": {}})
    names = {t["name"] for t in tools_list["result"]["tools"]}
    assert {
        "v2c_person_registry_audit",
        "v2c_person_update_role",
        "v2c_person_sync_propose",
        "v2c_relationship_signals",
    }.issubset(names)
    assert len(names) == 14

    mcp_role = handle_jsonrpc_message(
        cfg,
        {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {
                "name": "v2c_person_update_role",
                "arguments": {
                    "person_id_or_name": "陈明",
                    "org": "AI 平台部",
                    "role_title": "首席科学家",
                    "effective_date": "2026-11-01",
                    "change_reason": "transfer",
                },
            },
        },
    )
    assert mcp_role["result"]["isError"] is False
    assert json.loads(mcp_role["result"]["content"][0]["text"])["history_count"] == 2

    # FastAPI Web REST routes
    client = TestClient(create_app(config=cfg))
    assert client.get("/api/person-model/audit").status_code == 200
    assert client.get("/api/person-model/relationships").status_code == 200
    assert client.get("/api/person-model/deltas").status_code == 200
    detail = client.get("/api/person-model/persons/陈明", params={"on_date": "2026-10-15"}).json()
    assert detail["role_at_date"]["role_title"] == "CTO"
    assert client.post("/api/person-model/sync-propose", json={"dry_run": True, "sync_roster": True}).status_code == 200

    # DingTalk lookup normalizer with injected offline mock fetcher
    dt = lookup_dingtalk_contact(
        "赵凯",
        fetcher=lambda _name: [
            {
                "orgEmployeeModel": {
                    "orgUserName": "赵凯",
                    "jobNumber": "280254",
                    "orgTitle": "CoreTeam 现场交付",
                    "orgMasterDisplayName": "陈明",
                    "depts": [{"deptName": "CoreTeam 实施部", "deptPathName": "研发/CoreTeam/CoreTeam 实施部"}],
                }
            }
        ],
    )
    assert dt["match_count"] == 1 and dt["unique_match"]["employee_id"] == "280254"


def test_initial_role_backfill_no_false_warning_and_cross_day_sync_idempotent(tmp_path: Path) -> None:
    cfg, vault, _db_path = _make_cfg(tmp_path)
    _seed_sample_db(cfg.database_path)
    _write_sample_cards(vault)

    # Seed an initial DingTalk backfill dated AFTER card.updated (2026-08-15)
    upsert_person_profile(
        config=cfg,
        person_id_or_name="陈明",
        scope="work",
        profile_tier="active",
        obsidian_card_path="人物模型/人物/陈明.md",
    )
    record_person_role_change(
        cfg,
        "per_11111111111111111111111111111111",
        org="TPT平台组",
        role_title="TPT平台组组长",
        effective_date="2026-11-26",
        change_reason="initial",
        source="dingtalk_prior",
    )

    # 1. Single initial backfill MUST NOT raise a false role-change warning in audit or card sync
    audit1 = audit_person_registry(cfg, reference_date="2026-11-27")
    assert audit1["summary"]["role_review_needed_count"] == 0

    hist_init = list_person_role_history(cfg, "陈明")
    raw_card = (vault / "人物模型" / "人物" / "陈明.md").read_text(encoding="utf-8")
    sync_d1 = sync_person_card_text(
        raw_card,
        profile=upsert_person_profile(config=cfg, person_id_or_name="陈明"),
        current_role=hist_init[0],
        role_history=hist_init,
        meeting_stats={"finalized_work_meetings": 1, "total_sessions": 1, "confirmed_segments": 1, "last_seen": "2026-08-01"},
        known_stems={"陈明"},
        sync_date="2026-11-27",
    )
    assert sync_d1["changed"] is True
    assert sync_d1["stale_cognitive_alert"] is False
    assert "任职变动复核提醒" not in str(sync_d1["content"])

    # 2. Cross-day re-sync with identical facts MUST be a no-op (zero noisy date-only diffs)
    sync_d2 = sync_person_card_text(
        str(sync_d1["content"]),
        profile=upsert_person_profile(config=cfg, person_id_or_name="陈明"),
        current_role=hist_init[0],
        role_history=hist_init,
        meeting_stats={"finalized_work_meetings": 1, "total_sessions": 1, "confirmed_segments": 1, "last_seen": "2026-08-01"},
        known_stems={"陈明"},
        sync_date="2026-11-30",
    )
    assert sync_d2["changed"] is False
    assert sync_d2["content"] == sync_d1["content"]

    # Roster & relationship cross-day idempotency
    idx_path = vault / "人物模型" / "人物模型索引.md"
    idx_d1 = sync_index_roster_text(
        idx_path.read_text(encoding="utf-8"),
        audit_data=audit1,
        known_stems={"陈明"},
        sync_date="2026-11-27",
    )
    idx_d2 = sync_index_roster_text(
        str(idx_d1["content"]),
        audit_data=audit1,
        known_stems={"陈明"},
        sync_date="2026-11-30",
    )
    assert idx_d2["changed"] is False
    assert idx_d2["content"] == idx_d1["content"]

    rel_path = next((vault / "人物模型" / "关系").glob("*.md"))
    sig_base = {
        "participants": ["陈明", "张军"],
        "pcn_person_ids": ["per_11111111111111111111111111111111", "per_zhangjun000000000000000000000000"],
        "co_sessions": 2,
        "last_co_date": "2026-08-10",
        "new_co_sessions_since_updated": 1,
        "days_since_updated": 100,
        "is_stale": True,
        "recent_meeting_logs": [],
    }
    rel_d1 = sync_relationship_card_text(rel_path.read_text(encoding="utf-8"), signal=sig_base, sync_date="2026-11-27")
    sig_later = {**sig_base, "days_since_updated": 103}
    rel_d2 = sync_relationship_card_text(str(rel_d1["content"]), signal=sig_later, sync_date="2026-11-30")
    assert rel_d2["changed"] is False
    assert rel_d2["content"] == rel_d1["content"]

    # 3. Real job transfer after card.updated MUST trigger warning immediately
    record_person_role_change(
        cfg,
        "per_11111111111111111111111111111111",
        org="AI 平台部",
        role_title="总架构师",
        effective_date="2026-11-28",
        change_reason="transfer",
        source="manual",
    )
    audit2 = audit_person_registry(cfg, reference_date="2026-11-30")
    assert audit2["summary"]["role_review_needed_count"] == 1
    hist_after = list_person_role_history(cfg, "陈明")
    sync_d3 = sync_person_card_text(
        str(sync_d1["content"]),
        profile=upsert_person_profile(config=cfg, person_id_or_name="陈明"),
        current_role=hist_after[0],
        role_history=hist_after,
        meeting_stats={"finalized_work_meetings": 1, "total_sessions": 1, "confirmed_segments": 1, "last_seen": "2026-08-01"},
        known_stems={"陈明"},
        sync_date="2026-11-30",
    )
    assert sync_d3["changed"] is True
    assert sync_d3["stale_cognitive_alert"] is True
    assert "任职变动复核提醒" in str(sync_d3["content"])
