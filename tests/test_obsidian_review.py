# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import json
from pathlib import Path
import stat

from personal_context_node.config import AppConfig
from personal_context_node.obsidian_review import confirm_checked_candidates, publish_candidate_review
from personal_context_node.storage.sqlite import connect, fetch_all, initialize


def test_publish_and_confirm_checked_memory_candidates(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path)

    review_path = publish_candidate_review(config=config, day="2087-05-10")

    assert review_path == config.obsidian_vault / "30_Memory_Candidates" / "2087-05-10.md"
    text = review_path.read_text(encoding="utf-8")
    assert text.startswith(
        "---\n"
        "pcn_schema: markdown_note.v1\n"
        "note_type: memory_candidate_review\n"
        "date_key: 2087-05-10\n"
        "generated_by: personal-context-node\n"
    )
    assert "\npcn_managed: true\n---\n" in text
    assert "- [ ] cand_test_001 | requirement | 用户要求音频本地处理。" in text
    assert '<!-- pcn:review start type="memory_candidate" candidate_id="cand_test_001" version="1" -->' in text
    assert "action: pending" in text
    assert 'claim: "用户要求音频本地处理。"' in text
    assert "claim_type: requirement" in text
    conn = connect(config.database_path)
    try:
        published = fetch_all(conn, "select review_note_path from memory_candidates")
    finally:
        conn.close()
    assert published == [{"review_note_path": str(review_path)}]

    review_path.write_text(text.replace("- [ ] cand_test_001", "- [x] cand_test_001"), encoding="utf-8")
    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 1
    assert result.signed_events_created == 1

    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select status, memory_card_id, created_card_id, reviewed_at from memory_candidates")
        events = fetch_all(conn, "select event_type, payload_json, trust_status from signed_events")
    finally:
        conn.close()

    assert candidates[0]["status"] == "confirmed"
    assert candidates[0]["memory_card_id"].startswith("mem_")
    assert candidates[0]["created_card_id"] == candidates[0]["memory_card_id"]
    assert candidates[0]["reviewed_at"]
    assert events[0]["event_type"] == "memory_card.created"
    assert json.loads(events[0]["payload_json"])["source_type"] == "confirmed_generated"
    assert events[0]["trust_status"] == "trusted"


def test_republish_preserves_confirmed_receipts(tmp_path: Path) -> None:
    # §29.4.7: a confirmed candidate's read-only receipt must survive a later
    # re-publish of the candidate-review note, not silently disappear.
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path)
    review_path = publish_candidate_review(config=config, day="2087-05-10")
    text = review_path.read_text(encoding="utf-8")
    review_path.write_text(text.replace("- [ ] cand_test_001", "- [x] cand_test_001"), encoding="utf-8")
    confirm_checked_candidates(config=config, day="2087-05-10")

    # Re-publish (e.g. another daily_generate -> obsidian_publish for the same day).
    publish_candidate_review(config=config, day="2087-05-10")

    republished = review_path.read_text(encoding="utf-8")
    assert 'pcn:review_receipt start kind="managed" candidate_id="cand_test_001" action=confirm' in republished
    assert "cand_test_001 -> mem_" in republished
    # It must NOT be re-offered as an actionable pending block.
    assert '<!-- pcn:review start type="memory_candidate" candidate_id="cand_test_001"' not in republished

    # Re-syncing the re-published note must NOT flag the receipt as a user edit
    # (the publish output must not trip its own read-back tamper-detector).
    confirm_checked_candidates(config=config, day="2087-05-10")
    conn = connect(config.database_path)
    try:
        ignored = fetch_all(
            conn,
            "select count(*) as c from sync_logs where message like '%ignored%' or status = 'ignored'",
        )[0]["c"]
        cards = fetch_all(conn, "select count(*) as c from memory_cards")[0]["c"]
        events = fetch_all(conn, "select count(*) as c from signed_events")[0]["c"]
    finally:
        conn.close()
    assert ignored == 0
    assert cards == 1  # no duplicate card created on re-sync
    assert events == 1


def test_confirm_review_rewrites_checked_candidates_as_read_only_receipts(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path)
    review_path = publish_candidate_review(config=config, day="2087-05-10")
    text = review_path.read_text(encoding="utf-8")
    review_path.write_text(text.replace("- [ ] cand_test_001", "- [x] cand_test_001"), encoding="utf-8")

    first = confirm_checked_candidates(config=config, day="2087-05-10")

    assert first.candidates_confirmed == 1
    receipt = review_path.read_text(encoding="utf-8")
    assert "<!-- pcn:review_receipt start kind=\"managed\" candidate_id=\"cand_test_001\"" in receipt
    assert "action=confirm" in receipt
    assert "card_id=mem_" in receipt
    assert "- [x] cand_test_001" not in receipt

    review_path.write_text(receipt + "\n- [x] cand_test_001 | requirement | 用户要求音频本地处理。\n", encoding="utf-8")
    second = confirm_checked_candidates(config=config, day="2087-05-10")

    assert second.candidates_confirmed == 0
    assert second.signed_events_created == 0
    conn = connect(config.database_path)
    try:
        events = fetch_all(conn, "select event_type from signed_events")
        logs = fetch_all(conn, "select source, target_id, status, message from sync_logs")
    finally:
        conn.close()
    assert events == [{"event_type": "memory_card.created"}]
    assert logs == [
        {
            "source": "memory_candidate_review",
            "target_id": "cand_test_001",
            "status": "ignored",
            "message": "ignored edit to consumed review receipt: cand_test_001",
        }
    ]


def test_publish_candidate_review_only_includes_candidates_for_requested_date_key(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _insert_candidate(config.database_path, candidate_id="cand_test_001", claim="当天候选。", date_key="2087-05-10")
    _insert_candidate(config.database_path, candidate_id="cand_test_002", claim="次日候选。", date_key="2087-05-11")

    review_path = publish_candidate_review(config=config, day="2087-05-10")

    text = review_path.read_text(encoding="utf-8")
    assert "cand_test_001" in text
    assert "cand_test_002" not in text
    conn = connect(config.database_path)
    try:
        rows = fetch_all(conn, "select candidate_id, review_note_path from memory_candidates order by candidate_id")
    finally:
        conn.close()
    assert rows == [
        {"candidate_id": "cand_test_001", "review_note_path": str(review_path)},
        {"candidate_id": "cand_test_002", "review_note_path": None},
    ]


def test_sync_review_ignores_candidates_from_other_date_keys(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path, candidate_id="cand_test_001", claim="当天候选。", date_key="2087-05-10")
    _insert_candidate(config.database_path, candidate_id="cand_test_002", claim="次日候选。", date_key="2087-05-11")
    review_dir = config.obsidian_vault / "30_Memory_Candidates"
    review_dir.mkdir(parents=True, exist_ok=True)
    review_path = review_dir / "2087-05-10.md"
    review_path.write_text(
        """
# 2087-05-10 Memory Candidate Review

<!-- pcn:review start type="memory_candidate" candidate_id="cand_test_002" version="1" -->
```yaml
action: confirm
claim: "次日候选。"
claim_type: requirement
```
<!-- pcn:review end candidate_id="cand_test_002" -->
""".lstrip(),
        encoding="utf-8",
    )

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 0
    assert result.signed_events_created == 0
    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select candidate_id, status from memory_candidates order by candidate_id")
        events = fetch_all(conn, "select event_type from signed_events")
    finally:
        conn.close()
    assert candidates == [
        {"candidate_id": "cand_test_001", "status": "pending_review"},
        {"candidate_id": "cand_test_002", "status": "pending_review"},
    ]
    assert events == []


def test_sync_review_parses_review_block_and_ignores_checked_free_text(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path, candidate_id="cand_test_001", claim="用户要求音频本地处理。")
    _insert_candidate(config.database_path, candidate_id="cand_test_002", claim="自由文本不应确认。")
    review_dir = config.obsidian_vault / "30_Memory_Candidates"
    review_dir.mkdir(parents=True, exist_ok=True)
    review_path = review_dir / "2087-05-10.md"
    review_path.write_text(
        """
# 2087-05-10 Memory Candidate Review

- [x] cand_test_002 | requirement | 自由文本不应确认。

<!-- pcn:review start type="memory_candidate" candidate_id="cand_test_001" version="1" -->
```yaml
action: confirm
claim: "用户要求音频本地处理。"
claim_type: requirement
```
<!-- pcn:review end candidate_id="cand_test_001" -->
""".lstrip(),
        encoding="utf-8",
    )

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 1
    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select candidate_id, status from memory_candidates order by candidate_id")
    finally:
        conn.close()

    assert candidates == [
        {"candidate_id": "cand_test_001", "status": "confirmed"},
        {"candidate_id": "cand_test_002", "status": "pending_review"},
    ]


def test_sync_review_confirm_uses_claim_from_review_block(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path, claim="原始候选声明。")
    review_dir = config.obsidian_vault / "30_Memory_Candidates"
    review_dir.mkdir(parents=True, exist_ok=True)
    review_path = review_dir / "2087-05-10.md"
    review_path.write_text(
        """
# 2087-05-10 Memory Candidate Review

<!-- pcn:review start type="memory_candidate" candidate_id="cand_test_001" version="1" -->
```yaml
action: confirm
claim: "用户确认后的声明。"
claim_type: requirement
```
<!-- pcn:review end candidate_id="cand_test_001" -->
""".lstrip(),
        encoding="utf-8",
    )

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 1
    conn = connect(config.database_path)
    try:
        cards = fetch_all(conn, "select claim, candidate_claim from memory_cards")
        candidates = fetch_all(conn, "select edited_claim, status from memory_candidates")
    finally:
        conn.close()
    assert cards == [{"claim": "用户确认后的声明。", "candidate_claim": "原始候选声明。"}]
    assert candidates == [{"edited_claim": "用户确认后的声明。", "status": "confirmed"}]


def test_sync_review_rewrites_review_block_as_managed_receipt(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path)
    review_path = publish_candidate_review(config=config, day="2087-05-10")
    text = review_path.read_text(encoding="utf-8")
    review_path.write_text(text.replace("action: pending", "action: confirm"), encoding="utf-8")

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 1
    receipt = review_path.read_text(encoding="utf-8")
    assert "<!-- pcn:review start" not in receipt
    assert "<!-- pcn:review end" not in receipt
    assert receipt.count("pcn:review_receipt start") == 1
    assert '<!-- pcn:review_receipt start kind="managed" candidate_id="cand_test_001"' in receipt
    assert "action=confirm" in receipt
    assert "card_id=mem_" in receipt
    assert "- [ ] cand_test_001" not in receipt


def test_sync_review_normalizes_visibility_from_review_block(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path, candidate_id="cand_test_001", claim="公开声明。")
    _insert_candidate(config.database_path, candidate_id="cand_test_002", claim="未知可见性声明。")
    review_dir = config.obsidian_vault / "30_Memory_Candidates"
    review_dir.mkdir(parents=True, exist_ok=True)
    review_path = review_dir / "2087-05-10.md"
    review_path.write_text(
        """
# 2087-05-10 Memory Candidate Review

<!-- pcn:review start type="memory_candidate" candidate_id="cand_test_001" version="1" -->
```yaml
action: confirm
claim: "公开声明。"
claim_type: requirement
visibility: public
```
<!-- pcn:review end candidate_id="cand_test_001" -->

<!-- pcn:review start type="memory_candidate" candidate_id="cand_test_002" version="1" -->
```yaml
action: confirm
claim: "未知可见性声明。"
claim_type: requirement
visibility: friends
```
<!-- pcn:review end candidate_id="cand_test_002" -->
""".lstrip(),
        encoding="utf-8",
    )

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 2
    conn = connect(config.database_path)
    try:
        cards = fetch_all(conn, "select claim, visibility_json from memory_cards order by claim")
        events = fetch_all(conn, "select payload_json from signed_events order by owner_sequence")
    finally:
        conn.close()
    assert cards == [
        {"claim": "公开声明。", "visibility_json": json.dumps({"type": "public"}, ensure_ascii=False, sort_keys=True)},
        {"claim": "未知可见性声明。", "visibility_json": json.dumps({"type": "private"}, ensure_ascii=False, sort_keys=True)},
    ]
    assert json.loads(events[0]["payload_json"])["visibility"] == {"type": "public"}
    assert json.loads(events[1]["payload_json"])["visibility"] == {"type": "private"}


def test_sync_review_accepts_parameterized_visibility_object_from_review_block(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path, candidate_id="cand_test_001", claim="群组可见声明。")
    review_dir = config.obsidian_vault / "30_Memory_Candidates"
    review_dir.mkdir(parents=True, exist_ok=True)
    review_path = review_dir / "2087-05-10.md"
    review_path.write_text(
        """
# 2087-05-10 Memory Candidate Review

<!-- pcn:review start type="memory_candidate" candidate_id="cand_test_001" version="1" -->
```yaml
action: confirm
claim: "群组可见声明。"
claim_type: requirement
visibility:
  type: group
  group_id: grp_review
```
<!-- pcn:review end candidate_id="cand_test_001" -->
""".lstrip(),
        encoding="utf-8",
    )

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 1
    conn = connect(config.database_path)
    try:
        cards = fetch_all(conn, "select visibility_json from memory_cards")
        events = fetch_all(conn, "select payload_json from signed_events")
    finally:
        conn.close()
    expected_visibility = {"type": "group", "group_id": "grp_review"}
    assert cards == [{"visibility_json": json.dumps(expected_visibility, ensure_ascii=False, sort_keys=True)}]
    assert json.loads(events[0]["payload_json"])["visibility"] == expected_visibility


def test_sync_review_applies_review_subject_and_tags_to_memory_card(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path, candidate_id="cand_test_001", claim="带主题和标签的声明。")
    review_dir = config.obsidian_vault / "30_Memory_Candidates"
    review_dir.mkdir(parents=True, exist_ok=True)
    review_path = review_dir / "2087-05-10.md"
    review_path.write_text(
        """
# 2087-05-10 Memory Candidate Review

<!-- pcn:review start type="memory_candidate" candidate_id="cand_test_001" version="1" -->
```yaml
action: confirm
claim: "带主题和标签的声明。"
claim_type: requirement
subject:
  type: project
  id: project_review
  label: Review Project
tags:
  - local-first
  - review-edited
```
<!-- pcn:review end candidate_id="cand_test_001" -->
""".lstrip(),
        encoding="utf-8",
    )

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 1
    conn = connect(config.database_path)
    try:
        cards = fetch_all(conn, "select subject_json, tags_json from memory_cards")
        events = fetch_all(conn, "select payload_json from signed_events")
    finally:
        conn.close()
    expected_subject = {"type": "project", "id": "project_review", "label": "Review Project"}
    assert json.loads(cards[0]["subject_json"]) == expected_subject
    assert json.loads(cards[0]["tags_json"]) == ["local-first", "review-edited"]
    event_payload = json.loads(events[0]["payload_json"])
    assert event_payload["subject"] == expected_subject
    assert event_payload["tags"] == ["local-first", "review-edited"]


def test_sync_review_rejects_candidate_without_signed_event(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path)
    review_path = publish_candidate_review(config=config, day="2087-05-10")
    text = review_path.read_text(encoding="utf-8")
    review_path.write_text(
        text.replace("- [ ] cand_test_001 | requirement | 用户要求音频本地处理。", "- [x] cand_test_001 | requirement | 用户要求音频本地处理。 | reject"),
        encoding="utf-8",
    )

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 0
    assert result.signed_events_created == 0
    receipt = review_path.read_text(encoding="utf-8")
    assert "action=reject" in receipt
    assert "card_id=" not in receipt
    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select status, memory_card_id from memory_candidates")
        events = fetch_all(conn, "select event_type from signed_events")
    finally:
        conn.close()
    assert candidates == [{"status": "rejected", "memory_card_id": None}]
    assert events == []


def test_sync_review_defers_candidate_without_side_effects(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path)
    review_path = publish_candidate_review(config=config, day="2087-05-10")
    text = review_path.read_text(encoding="utf-8")
    review_path.write_text(
        text.replace("- [ ] cand_test_001 | requirement | 用户要求音频本地处理。", "- [x] cand_test_001 | requirement | 用户要求音频本地处理。 | defer"),
        encoding="utf-8",
    )

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 0
    assert result.signed_events_created == 0
    receipt = review_path.read_text(encoding="utf-8")
    assert "action=defer" in receipt
    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select status, memory_card_id from memory_candidates")
        events = fetch_all(conn, "select event_type from signed_events")
    finally:
        conn.close()
    assert candidates == [{"status": "pending_review", "memory_card_id": None}]
    assert events == []


def test_sync_review_marks_evidence_session_excluded_from_memory(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_session_with_segment(config.database_path)
    _insert_candidate(config.database_path)
    review_path = publish_candidate_review(config=config, day="2087-05-10")
    text = review_path.read_text(encoding="utf-8")
    review_path.write_text(
        text.replace(
            "- [ ] cand_test_001 | requirement | 用户要求音频本地处理。",
            "- [x] cand_test_001 | requirement | 用户要求音频本地处理。 | exclude_from_memory",
        ),
        encoding="utf-8",
    )

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 0
    assert result.signed_events_created == 0
    receipt = review_path.read_text(encoding="utf-8")
    assert "action=exclude_from_memory" in receipt
    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select status, memory_card_id from memory_candidates")
        sessions = fetch_all(conn, "select exclude_from_memory from sessions where session_id = 'ses_test'")
        events = fetch_all(conn, "select event_type from signed_events")
    finally:
        conn.close()
    assert candidates == [{"status": "excluded_from_memory", "memory_card_id": None}]
    assert sessions == [{"exclude_from_memory": 1}]
    assert events == []


def test_sync_review_edits_claim_while_preserving_candidate_claim(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path)
    review_path = publish_candidate_review(config=config, day="2087-05-10")
    text = review_path.read_text(encoding="utf-8")
    edited_claim = "用户要求 ASR 和原始转写必须在本地处理。"
    review_path.write_text(
        text.replace(
            "- [ ] cand_test_001 | requirement | 用户要求音频本地处理。",
            f"- [x] cand_test_001 | requirement | 用户要求音频本地处理。 | edit: {edited_claim}",
        ),
        encoding="utf-8",
    )

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 1
    assert result.signed_events_created == 1
    receipt = review_path.read_text(encoding="utf-8")
    assert "action=edit" in receipt
    conn = connect(config.database_path)
    try:
        cards = fetch_all(conn, "select claim, candidate_claim from memory_cards")
        candidates = fetch_all(conn, "select edited_claim, created_card_id, reviewed_at from memory_candidates")
    finally:
        conn.close()
    assert cards == [{"claim": edited_claim, "candidate_claim": "用户要求音频本地处理。"}]
    assert candidates[0]["edited_claim"] == edited_claim
    assert candidates[0]["created_card_id"]
    assert candidates[0]["reviewed_at"]


def test_sync_review_logs_empty_edit_claim_without_side_effects(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path)
    review_path = publish_candidate_review(config=config, day="2087-05-10")
    text = review_path.read_text(encoding="utf-8")
    review_path.write_text(
        text.replace(
            "- [ ] cand_test_001 | requirement | 用户要求音频本地处理。",
            "- [x] cand_test_001 | requirement | 用户要求音频本地处理。 | edit:",
        ),
        encoding="utf-8",
    )

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 0
    assert result.signed_events_created == 0
    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select status, memory_card_id from memory_candidates")
        events = fetch_all(conn, "select event_type from signed_events")
        logs = fetch_all(conn, "select source, status, message from sync_logs")
    finally:
        conn.close()
    assert candidates == [{"status": "pending_review", "memory_card_id": None}]
    assert events == []
    assert logs == [{"source": "memory_candidate_review", "status": "failed", "message": "empty edit claim: cand_test_001"}]


def test_sync_review_logs_empty_block_claim_without_side_effects(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path)
    review_dir = config.obsidian_vault / "30_Memory_Candidates"
    review_dir.mkdir(parents=True, exist_ok=True)
    review_path = review_dir / "2087-05-10.md"
    review_path.write_text(
        """
# 2087-05-10 Memory Candidate Review

<!-- pcn:review start type="memory_candidate" candidate_id="cand_test_001" version="1" -->
```yaml
action: confirm
claim: ""
claim_type: requirement
```
<!-- pcn:review end candidate_id="cand_test_001" -->
""".lstrip(),
        encoding="utf-8",
    )

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 0
    assert result.signed_events_created == 0
    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select status, memory_card_id from memory_candidates")
        events = fetch_all(conn, "select event_type from signed_events")
        logs = fetch_all(conn, "select source, status, message from sync_logs")
    finally:
        conn.close()
    assert candidates == [{"status": "pending_review", "memory_card_id": None}]
    assert events == []
    assert logs == [{"source": "memory_candidate_review", "status": "failed", "message": "empty claim: cand_test_001"}]


def test_sync_review_logs_malformed_yaml_without_side_effects(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path)
    review_dir = config.obsidian_vault / "30_Memory_Candidates"
    review_dir.mkdir(parents=True, exist_ok=True)
    review_path = review_dir / "2087-05-10.md"
    review_path.write_text(
        """
# 2087-05-10 Memory Candidate Review

<!-- pcn:review start type="memory_candidate" candidate_id="cand_test_001" version="1" -->
```yaml
action: confirm
claim "用户确认后的声明。"
claim_type: requirement
```
<!-- pcn:review end candidate_id="cand_test_001" -->
""".lstrip(),
        encoding="utf-8",
    )

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 0
    assert result.signed_events_created == 0
    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select status, memory_card_id from memory_candidates")
        events = fetch_all(conn, "select event_type from signed_events")
        logs = fetch_all(conn, "select source, target_id, status, message from sync_logs")
    finally:
        conn.close()
    assert candidates == [{"status": "pending_review", "memory_card_id": None}]
    assert events == []
    assert logs == [
        {
            "source": "memory_candidate_review",
            "target_id": "cand_test_001",
            "status": "failed",
            "message": "yaml parse failed: cand_test_001",
        }
    ]
    sync_log_note = config.obsidian_vault / "90_System" / "Sync_Log" / "2087-05-10.md"
    assert sync_log_note.exists()
    sync_log_text = sync_log_note.read_text(encoding="utf-8")
    assert "note_type: sync_log" in sync_log_text
    assert '<!-- pcn:block start id="sync_log_entry:' in sync_log_text
    assert '<!-- pcn:block end id="sync_log_entry:' in sync_log_text
    assert "- status: failed" in sync_log_text
    assert "target_id: cand_test_001" in sync_log_text
    assert "yaml parse failed: cand_test_001" in sync_log_text
    assert "pcn:managed start" not in sync_log_text


def test_sync_review_logs_unknown_action_without_side_effects(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path)
    review_dir = config.obsidian_vault / "30_Memory_Candidates"
    review_dir.mkdir(parents=True, exist_ok=True)
    review_path = review_dir / "2087-05-10.md"
    review_path.write_text(
        """
# 2087-05-10 Memory Candidate Review

<!-- pcn:review start type="memory_candidate" candidate_id="cand_test_001" version="1" -->
```yaml
action: publish_now
claim: "用户确认后的声明。"
claim_type: requirement
```
<!-- pcn:review end candidate_id="cand_test_001" -->
""".lstrip(),
        encoding="utf-8",
    )

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 0
    assert result.signed_events_created == 0
    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select status, memory_card_id from memory_candidates")
        events = fetch_all(conn, "select event_type from signed_events")
        logs = fetch_all(conn, "select source, target_id, status, message from sync_logs")
    finally:
        conn.close()
    assert candidates == [{"status": "pending_review", "memory_card_id": None}]
    assert events == []
    assert logs == [
        {
            "source": "memory_candidate_review",
            "target_id": "cand_test_001",
            "status": "failed",
            "message": "invalid action publish_now: cand_test_001",
        }
    ]


def test_sync_review_skips_recently_modified_review_file(tmp_path: Path) -> None:
    config = AppConfig(
        data_dir=tmp_path / "data",
        obsidian_vault=tmp_path / "vault",
        owner_did="did:key:test-owner",
        edit_grace_seconds=120,
    )
    _insert_candidate(config.database_path)
    review_path = publish_candidate_review(config=config, day="2087-05-10")
    text = review_path.read_text(encoding="utf-8")
    review_path.write_text(text.replace("- [ ] cand_test_001", "- [x] cand_test_001"), encoding="utf-8")

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 0
    assert result.signed_events_created == 0
    conn = connect(config.database_path)
    try:
        candidates = fetch_all(conn, "select status, memory_card_id from memory_candidates")
        events = fetch_all(conn, "select event_type from signed_events")
        logs = fetch_all(conn, "select source, status, message from sync_logs")
    finally:
        conn.close()
    assert candidates == [{"status": "pending_review", "memory_card_id": None}]
    assert events == []
    assert logs == [{"source": "memory_candidate_review", "status": "skipped", "message": "review file modified within edit grace: 2087-05-10"}]


def test_confirming_multiple_candidates_creates_owner_hash_chain(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", owner_did="did:key:test-owner", edit_grace_seconds=0)
    _insert_candidate(config.database_path, candidate_id="cand_test_001", claim="用户要求音频本地处理。")
    _insert_candidate(config.database_path, candidate_id="cand_test_002", claim="用户决定保留本地证据链。")
    review_path = publish_candidate_review(config=config, day="2087-05-10")
    text = review_path.read_text(encoding="utf-8")
    review_path.write_text(text.replace("- [ ]", "- [x]"), encoding="utf-8")

    result = confirm_checked_candidates(config=config, day="2087-05-10")

    assert result.candidates_confirmed == 2
    assert result.signed_events_created == 2
    conn = connect(config.database_path)
    try:
        events = fetch_all(
            conn,
            """
            select event_hash, owner_id, owner_sequence, prev_event_hash, public_key,
                   raw_event_json, signing_body_json, canonical_signing_body_hash, trust_status
            from signed_events
            order by owner_sequence
            """,
        )
    finally:
        conn.close()

    assert events[0]["owner_id"] == "did:key:test-owner"
    assert events[0]["owner_sequence"] == 1
    assert events[0]["prev_event_hash"] is None
    assert events[0]["event_hash"] == events[0]["canonical_signing_body_hash"]
    assert events[0]["trust_status"] == "trusted"
    assert events[1]["owner_sequence"] == 2
    assert events[1]["prev_event_hash"] == events[0]["event_hash"]
    assert events[1]["event_hash"] == events[1]["canonical_signing_body_hash"]
    assert events[1]["public_key"] == events[0]["public_key"]
    assert config.signing_key_path.exists()
    assert stat.S_IMODE(config.signing_key_path.stat().st_mode) == 0o600
    assert '"signature"' in events[1]["raw_event_json"]
    assert '"signature"' not in events[1]["signing_body_json"]


def _insert_candidate(
    database_path: Path,
    *,
    candidate_id: str = "cand_test_001",
    claim: str = "用户要求音频本地处理。",
    date_key: str = "2087-05-10",
) -> None:
    conn = connect(database_path)
    try:
        initialize(conn)
        conn.execute(
            """
            insert into memory_candidates (
              candidate_id, candidate_claim, claim_type, subject_json,
              confidence, evidence_refs_json, status, memory_card_id, date_key
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                candidate_id,
                claim,
                "requirement",
                json.dumps({"type": "project", "id": "personal_context_node", "label": "Personal Context Node"}),
                0.95,
                json.dumps(
                    [
                        {
                            "evidence_id": "ev_test",
                            "source_type": "transcript_segment",
                            "source_id": "seg_test",
                            "quote": "音频必须本地处理。",
                        }
                    ],
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                "pending_review",
                None,
                date_key,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _insert_session_with_segment(database_path: Path) -> None:
    conn = connect(database_path)
    try:
        initialize(conn)
        conn.execute(
            """
            insert into audio_files (
              audio_file_id, source_device, source_path, local_raw_path, sha256,
              duration_ms, recorded_at, imported_at, status
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "aud_test",
                "DJI Mic 3",
                "/source.wav",
                "/local.wav",
                "sha256:test",
                1000,
                "2087-05-10T00:00:00+08:00",
                "2087-05-10T00:10:00+08:00",
                "imported",
            ),
        )
        conn.execute(
            """
            insert into sessions (
              session_id, date_key, started_at, ended_at, source,
              segment_count, active_speech_ms, first_segment_id, created_at, updated_at
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "ses_test",
                "2087-05-10",
                "2087-05-10T08:00:00+08:00",
                "2087-05-10T08:10:00+08:00",
                "derived_from_segments",
                1,
                1000,
                "seg_test",
                "2087-05-10T09:00:00+08:00",
                "2087-05-10T09:00:00+08:00",
            ),
        )
        conn.execute(
            """
            insert into transcript_segments (
              segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms, text,
              language, speaker, evidence_id, confidence, asr_backend, model_name, model_version
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "seg_test",
                "aud_test",
                "chk_test",
                "ses_test",
                0,
                1000,
                "音频必须本地处理。",
                "zh",
                "self",
                "ev_test",
                0.99,
                "MockASRAdapter",
                "mock-asr",
                "test",
            ),
        )
        conn.commit()
    finally:
        conn.close()
