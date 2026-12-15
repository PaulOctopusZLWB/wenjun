# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Integration tests for Context Studio v3: Human <-> AI <-> Obsidian Bridge."""
from __future__ import annotations

import json
import textwrap
from pathlib import Path

from fastapi.testclient import TestClient

from personal_context_node.anonymous_voices import synchronize_anonymous_voices
from personal_context_node.config import AppConfig
from personal_context_node.context_engine import (
    build_calibration_queue,
    build_meeting_context_pack,
    get_person_voice_evidence,
    locate_segment,
)
from personal_context_node.context_priors.dingtalk_minutes import sync_dingtalk_minutes_priors
from personal_context_node.mcp_server import handle_jsonrpc_message
from personal_context_node.meeting_workbench import list_meetings
from personal_context_node.obsidian_bridge import extract_obsidian_glossary, match_obsidian_context
from personal_context_node.obsidian_deposit_gate import (
    approve_obsidian_proposal,
    list_obsidian_proposals,
    reject_obsidian_proposal,
    submit_obsidian_proposal,
)
from personal_context_node.speaker_embeddings import ensure_person, label_segments_as_person
from personal_context_node.storage.sqlite import connect, initialize
from personal_context_node.web.app import create_app


def _seed_vault_and_db(tmp_path: Path) -> tuple[AppConfig, Path, str, list[str]]:
    vault = tmp_path / "KnowledgeVault"
    (vault / "平台开发" / "主题入口").mkdir(parents=True)
    (vault / "人物模型" / "人物").mkdir(parents=True)
    (vault / "进度汇报").mkdir(parents=True)
    (vault / "tools").mkdir(parents=True)

    (vault / "hot.md").write_text(
        textwrap.dedent(
            """\
            ---
            title: "hot — 当前口径快照"
            type: "index"
            status: "active"
            date: 2026-07-13
            updated: 2026-11-20
            description: "Atlas 2.5 当前口径与 SyncCore 归口。"
            tags:
              - "project/work"
              - "domain/operations"
              - "artifact/index"
            ---
            # hot

            ## 主线
            - SyncCore 是唯一的生产写入出口，StudioUI 不直接写底层存储。
            - Atlas 2.5 架构评审已进入 PoC 验收阶段。
            """
        ),
        encoding="utf-8",
    )
    (vault / "平台开发" / "主题入口" / "Data Hub.md").write_text(
        textwrap.dedent(
            """\
            ---
            title: "Data Hub"
            aliases:
              - "SyncCore"
              - "数据中心"
            type: "index"
            status: "active"
            date: 2026-09-10
            updated: 2026-11-20
            description: "唯一工业数据加工与写回归口。"
            tags:
              - "project/work"
              - "domain/architecture"
              - "artifact/index"
            ---
            # Data Hub
            """
        ),
        encoding="utf-8",
    )
    (vault / "人物模型" / "人物" / "林溪.md").write_text(
        textwrap.dedent(
            """\
            ---
            title: "林溪"
            aliases:
              - "丁博"
            type: "person-model"
            status: "active"
            date: 2026-07-06
            updated: 2026-11-18
            description: "核心架构师，主导 Atlas 2.5 平台运行边界。"
            tags:
              - "people/internal"
              - "artifact/person-model"
            ---
            # 林溪
            """
        ),
        encoding="utf-8",
    )
    # Minimal mock tools/vault_lint.py enforcing frontmatter `title:` + `artifact/` tag
    (vault / "tools" / "vault_lint.py").write_text(
        textwrap.dedent(
            """\
            import json, pathlib, sys
            args = [a for a in sys.argv[1:] if not a.startswith("--")]
            issues = []
            for p in args:
                txt = pathlib.Path(p).read_text(encoding="utf-8")
                if "title:" not in txt or "artifact/" not in txt:
                    issues.append({"severity": "ERROR", "path": p, "code": "FM-MISSING", "message": "missing title or artifact tag"})
                elif "WARN_ME" in txt:
                    issues.append({"severity": "WARN", "path": p, "code": "W-TEST", "message": "test warning"})
            print(json.dumps({"issues": issues}, ensure_ascii=False))
            sys.exit(1 if any(i["severity"] == "ERROR" for i in issues) else 0)
            """
        ),
        encoding="utf-8",
    )

    data_dir = tmp_path / "data"
    cfg = AppConfig(data_dir=data_dir, obsidian_vault=tmp_path / "personal", knowledge_vault=vault)
    conn = connect(cfg.database_path)
    initialize(conn)
    now = "2026-11-20T10:00:00+08:00"
    conn.execute(
        """
        insert into audio_files (
          audio_file_id, source_device, source_path, source_size_bytes, source_mtime_ns,
          local_raw_path, sha256, duration_ms, recorded_at, imported_at, status
        ) values ('aud_1', 'mic', '/tmp/a.wav', 100, 1, '/tmp/a.wav', 'sha1', 60000, ?, ?, 'transcribed')
        """,
        (now, now),
    )
    conn.execute(
        """
        insert into sessions (
          session_id, date_key, started_at, ended_at, source, segment_count, active_speech_ms,
          name, first_segment_id, exclude_from_memory, created_at, updated_at
        ) values ('ses_1', '2026-11-20', '2026-11-20T10:00:00+08:00', '2026-11-20T10:30:00+08:00',
                  'diarize', 3, 15000, 'Atlas 2.5 SyncCore 架构评审', 'seg_1', 0, ?, ?)
        """,
        (now, now),
    )
    seg_ids = ["seg_1", "seg_2", "seg_3"]
    texts = [
        "SyncCore 必须作为唯一写入出口。",
        "StudioUI 只保留薄壳和编排，不直接写底层存储。",
        "下周二把 PoC 验收标准对齐一下。",
    ]
    for idx, (sid, txt) in enumerate(zip(seg_ids, texts)):
        conn.execute(
            """
            insert into transcript_segments (
              segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms,
              absolute_start_at, absolute_end_at, text, language, speaker, evidence_id, is_active, created_at
            ) values (?, 'aud_1', 'chk_1', 'ses_1', ?, ?, ?, ?, ?, 'zh', 'spk_0', ?, 1, ?)
            """,
            (
                sid,
                idx * 5000,
                (idx + 1) * 5000,
                f"2026-11-20T10:0{idx}:00+08:00",
                f"2026-11-20T10:0{idx}:05+08:00",
                txt,
                f"ev_{sid}",
                now,
            ),
        )
    conn.commit()
    conn.close()

    ding_id = ensure_person(config=cfg, display_name="林溪", person_type="contact")
    label_segments_as_person(config=cfg, person_id=ding_id, segment_ids=["seg_1", "seg_2"])
    conn = connect(cfg.database_path)
    conn.execute(
        "insert or replace into session_participants (session_id, person_id, status, source, updated_at) values ('ses_1', ?, 'present', 'manual', ?)",
        (ding_id, now),
    )
    conn.commit()
    conn.close()
    return cfg, vault, "ses_1", seg_ids


def test_obsidian_bridge_glossary_and_meeting_context_pack_audio_anchors(tmp_path: Path) -> None:
    cfg, vault, ses_id, _ = _seed_vault_and_db(tmp_path)

    glossary = extract_obsidian_glossary(config=cfg, force=True)
    assert glossary["vault_configured"] is True
    assert any(h["name"] == "Data Hub" for h in glossary["topic_hubs"])
    assert any(p["name"] == "林溪" for p in glossary["person_cards"])
    assert "SyncCore" in glossary["hotwords"]
    assert "丁博" in glossary["hotwords"]

    meetings = list_meetings(config=cfg)
    assert len(meetings) == 1
    mid = meetings[0]["meeting_id"]

    # Audio deep-link locator
    loc = locate_segment(config=cfg, segment_id="seg_1")
    assert loc["meeting_id"] == mid
    assert loc["speaker_display"] == "林溪"
    assert loc["deep_link_url"].endswith("#play=seg_1")
    assert "[🎧 10:00](http://127.0.0.1:8765/app/#play=seg_1)" == loc["markdown_citation"]

    # Context pack carries per-turn audio links + Obsidian hot.md & person card context
    pack = build_meeting_context_pack(config=cfg, meeting_id=mid)
    assert pack["turns"][0]["audio_deep_link"].endswith("#play=seg_1")
    assert "obsidian_context" in pack
    obs = pack["obsidian_context"]
    assert obs["hot_md"]["present"] is True
    assert any("SyncCore" in ln for ln in obs["hot_md"]["matched_lines"])
    assert any(c["name"] == "林溪" and c["obsidian_uri"].startswith("obsidian://open?") for c in obs["participant_cards"])

    # Person voice evidence links local quotes + Obsidian person card
    ev = get_person_voice_evidence(config=cfg, name_or_id="林溪")
    assert ev["confirmed_segments"] == 2
    assert ev["obsidian_card"]["name"] == "林溪"
    assert ev["recent_utterances"][0]["audio_deep_link"].endswith("#play=seg_2") or ev["recent_utterances"][0]["audio_deep_link"].endswith("#play=seg_1")


def test_obsidian_deposit_gate_lints_enforces_guardrails_and_approves(tmp_path: Path) -> None:
    cfg, vault, ses_id, _ = _seed_vault_and_db(tmp_path)
    meetings = list_meetings(config=cfg)
    mid = meetings[0]["meeting_id"]

    # Guardrail 1: forbidden .obsidian/ path rejected immediately
    try:
        submit_obsidian_proposal(
            config=cfg,
            title="bad path",
            operations=[{"path": ".obsidian/app.json", "content": "{}"}],
        )
        assert False, "should reject non-md/.obsidian path"
    except ValueError as exc:
        assert "仅允许写入 Markdown" in str(exc) or "禁止写入区" in str(exc)

    # Guardrail 2: proposal with lint ERROR is staged with lint_error_count=1 and CANNOT be approved
    bad_prop = submit_obsidian_proposal(
        config=cfg,
        title="缺 frontmatter 草稿",
        meeting_id=mid,
        session_ids=[ses_id],
        operations=[{"path": "进度汇报/2026-11-20 测试草稿.md", "content": "# no frontmatter"}],
    )
    assert bad_prop["lint_error_count"] == 1
    assert not (vault / "进度汇报" / "2026-11-20 测试草稿.md").exists()
    try:
        approve_obsidian_proposal(config=cfg, proposal_id=str(bad_prop["proposal_id"]))
        assert False, "should block approving proposal with lint errors"
    except ValueError as exc:
        assert "ERROR" in str(exc)

    # Reject bad proposal with feedback
    rejected = reject_obsidian_proposal(config=cfg, proposal_id=str(bad_prop["proposal_id"]), feedback="补齐 frontmatter")
    assert rejected["status"] == "rejected"
    assert rejected["feedback"] == "补齐 frontmatter"

    # Valid proposal passes isolated vault_lint.py with 0 ERROR and atomically writes on human approval
    valid_md = textwrap.dedent(
        """\
        ---
        title: "2026-11-20 Atlas 2.5 SyncCore 架构评审会议日志"
        type: "meeting-log"
        status: "active"
        date: 2026-11-20
        updated: 2026-11-20
        description: "确认 SyncCore 唯一写入出口与 StudioUI 薄壳边界。"
        tags:
          - "project/work"
          - "domain/architecture"
          - "artifact/meeting-log"
        ---
        # 2026-11-20 Atlas 2.5 SyncCore 架构评审会议日志

        - [[林溪]] 确认 SyncCore 唯一写入出口 [🎧 10:00](http://127.0.0.1:8765/app/#play=seg_1)
        """
    )
    good_prop = submit_obsidian_proposal(
        config=cfg,
        title="沉淀 SyncCore 架构评审日志",
        meeting_id=mid,
        session_ids=[ses_id],
        operations=[{"path": "进度汇报/2026-11-20 Atlas 2.5 SyncCore 架构评审会议日志.md", "content": valid_md, "reason": "新增会议日志"}],
    )
    assert good_prop["lint_error_count"] == 0
    assert good_prop["status"] == "pending_review"
    assert not (vault / "进度汇报" / "2026-11-20 Atlas 2.5 SyncCore 架构评审会议日志.md").exists()

    approved = approve_obsidian_proposal(config=cfg, proposal_id=str(good_prop["proposal_id"]))
    assert approved["status"] == "approved"
    assert approved["receipt_id"] is not None
    assert (vault / "进度汇报" / "2026-11-20 Atlas 2.5 SyncCore 架构评审会议日志.md").is_file()

    # Guardrail 3: once episodic file exists, AGENTS.md §8 blocks overwriting it
    try:
        submit_obsidian_proposal(
            config=cfg,
            title="试图覆盖历史日志",
            operations=[{"path": "进度汇报/2026-11-20 Atlas 2.5 SyncCore 架构评审会议日志.md", "content": valid_md}],
        )
        assert False, "should block modifying existing episodic file"
    except ValueError as exc:
        assert "episodic" in str(exc)


def test_calibration_queue_dingtalk_minutes_mcp_and_http_routes(tmp_path: Path) -> None:
    cfg, vault, ses_id, _ = _seed_vault_and_db(tmp_path)

    # Seed an anonymous voice entity so calibration queue ranks it
    synchronize_anonymous_voices(
        config=cfg,
        groups=[
            {
                "group_id": "g_1",
                "speech_ms": 120000,
                "session_count": 2,
                "voices": [
                    {
                        "voice_id": "v_1",
                        "session_id": ses_id,
                        "date": "2026-11-20",
                        "anchors": ["seg_3"],
                        "candidate_name": "林溪",
                        "score": 0.89,
                        "margin": 0.21,
                    }
                ],
            }
        ],
        members={"g_1": ["seg_3"]},
    )

    q = build_calibration_queue(config=cfg, limit=5)
    assert q["total_unresolved_entities"] == 1
    assert q["voice_items"][0]["tier"] == "high_confidence"
    assert q["voice_items"][0]["audio_deep_link"].endswith("#play=seg_3")

    # Sync DingTalk AI Minutes prior (injected fetcher)
    mres = sync_dingtalk_minutes_priors(
        config=cfg,
        limit=10,
        fetcher=lambda lim: [
            {
                "taskUuid": "min_uuid_1",
                "title": "Atlas 2.5 线上同步会",
                "startTime": "2026-11-20T10:00:00+08:00",
                "endTime": "2026-11-20T10:35:00+08:00",
                "creatorName": "林溪",
            }
        ],
    )
    assert mres["upserted"] == 1

    # Native MCP JSON-RPC 2.0 protocol checks
    init_resp = handle_jsonrpc_message(cfg, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_resp is not None and init_resp["result"]["serverInfo"]["name"] == "wenjun-personal-context-node"

    list_resp = handle_jsonrpc_message(cfg, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    tool_names = {t["name"] for t in list_resp["result"]["tools"]}
    assert {
        "v2c_context_coverage",
        "v2c_list_meetings",
        "v2c_get_meeting_context_pack",
        "v2c_search_speech",
        "v2c_locate_segment",
        "v2c_person_evidence",
        "v2c_calibration_queue",
        "v2c_obsidian_glossary",
        "v2c_submit_obsidian_proposal",
        "v2c_list_proposals",
    }.issubset(tool_names)

    call_resp = handle_jsonrpc_message(
        cfg, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "v2c_locate_segment", "arguments": {"segment_id": "seg_1"}}}
    )
    assert call_resp["result"]["isError"] is False
    parsed = json.loads(call_resp["result"]["content"][0]["text"])
    assert parsed["deep_link_url"].endswith("#play=seg_1")

    # FastAPI HTTP routes smoke check
    client = TestClient(create_app(config=cfg))
    assert client.get("/api/context/segments/seg_1/locate").status_code == 200
    assert client.get("/api/context/calibration-queue").json()["total_unresolved_entities"] == 1
    assert client.get("/api/context/obsidian/glossary").json()["vault_configured"] is True
    assert client.get("/api/context/obsidian/proposals").json()["total"] == 0
    assert client.get("/api/context/mcp-config").json()["tool_count"] == 14
    mid = list_meetings(config=cfg)[0]["meeting_id"]
    mc = client.get(f"/api/context/obsidian/meeting-context/{mid}").json()
    assert mc["hot_md"]["present"] is True
    assert len(mc["participant_cards"]) == 1


def test_locate_segment_disambiguates_split_meetings_and_hub_transcript_matching(tmp_path: Path) -> None:
    from personal_context_node.meeting_workbench import meeting_detail, split_meeting_at_segment

    cfg, _vault, _pid, _seg_ids = _seed_vault_and_db(tmp_path)
    meetings = list_meetings(config=cfg)
    orig_id = meetings[0]["meeting_id"]
    det = meeting_detail(config=cfg, meeting_id=orig_id)
    split_res = split_meeting_at_segment(
        config=cfg,
        meeting_id=orig_id,
        segment_id="seg_3",
        expected_revision=det["revision"],
        new_title="下半场讨论",
    )
    new_id = split_res["new_meeting_id"]

    loc1 = locate_segment(config=cfg, segment_id="seg_1")
    loc3 = locate_segment(config=cfg, segment_id="seg_3")
    assert loc1["meeting_id"] == orig_id
    assert loc3["meeting_id"] == new_id
    assert loc1["meeting_id"] != loc3["meeting_id"]

    # Transcript-based hub matching should discover "Data Hub" even though title says "下半场讨论"
    ctx = match_obsidian_context(
        config=cfg,
        title="下半场讨论",
        participant_names=["林溪"],
        transcript_sample="我们今天重点看 SyncCore 和 SyncCore 的写出口规范。",
    )
    assert any(h["name"] == "Data Hub" for h in ctx["matched_hubs"])
