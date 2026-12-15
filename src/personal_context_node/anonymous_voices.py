# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Stable anonymous voice handles without inventing or merging person identities."""
from __future__ import annotations

import json
from uuid import uuid4

from personal_context_node.config import AppConfig
from personal_context_node.knowledge_coverage import _digest
from personal_context_node.knowledge_runner import _now
from personal_context_node.storage.sqlite import connect, initialize


def synchronize_anonymous_voices(*, config: AppConfig, groups: list[dict], members: dict[str, list[str]], fingerprints: dict[str, str] | None = None) -> list[dict]:
    """Persist a complete inventory produced by the acoustic batch planner.

    Reuse an existing handle only when at least 80% of its evidence remains in
    exactly one current group. Merges are surfaced as conflicts, not identities.
    This function never assigns a person or changes transcript labels.
    """
    seen = set()
    candidates = []
    for group in groups:
        ids = set(members.get(group['group_id'], []))
        if not ids:
            continue
        if seen.intersection(ids):
            raise ValueError('anonymous groups contain overlapping evidence')
        seen.update(ids)
        candidates.append((group, ids))
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute('begin immediate')
        old = []
        for row in conn.execute('''select e.*,r.payload_json from anonymous_voice_entities e
            join anonymous_voice_revisions r on r.revision_id=e.current_revision_id
            where e.state in ('unresolved','regrouped','not_in_current_inventory') order by e.display_number'''):
            item = dict(row)
            item['payload'] = json.loads(item['payload_json'])
            item['members'] = set(item['payload']['segment_ids'])
            old.append(item)
        next_number = conn.execute('select coalesce(max(display_number),0)+1 from anonymous_voice_entities').fetchone()[0]
        used = set()
        output = []
        now = _now()
        for group, ids in candidates:
            matches = [e for e in old if e['entity_id'] not in used
                       and len(ids & e['members']) / max(1, len(e['members'])) >= .8]
            related = [e['entity_id'] for e in old if ids & e['members']]
            merged = len(related) > 1
            if len(matches) == 1 and not merged:
                entity_id = matches[0]['entity_id']; number = matches[0]['display_number']
                related.extend(matches[0]['payload'].get('possible_previous_entities', []))
            else:
                entity_id = 'voice_entity_' + uuid4().hex; number = next_number; next_number += 1
                conn.execute('insert into anonymous_voice_entities values(?,?,?,null,?,?)',
                             (entity_id, number, 'unresolved', now, now))
            used.add(entity_id)
            regrouped = merged or (len(matches) == 1 and matches[0]['payload'].get('requires_regrouping_review', False))
            payload = {**group, 'segment_ids': sorted(ids),
                       'source_fingerprints': {sid: fingerprints[sid] for sid in sorted(ids) if fingerprints and sid in fingerprints},
                       'possible_previous_entities': sorted({x for x in related if x != entity_id}),
                       'requires_regrouping_review': regrouped}
            revision_id = 'av_' + _digest([entity_id, payload])
            conn.execute('insert or ignore into anonymous_voice_revisions values(?,?,?,?)',
                         (revision_id, entity_id, json.dumps(payload, ensure_ascii=False), now))
            conn.execute('''update anonymous_voice_entities set current_revision_id=?,state=?,updated_at=?
                where entity_id=? and (current_revision_id is null or current_revision_id!=? or state!=?)''',
                (revision_id, 'regrouped' if regrouped else 'unresolved', now, entity_id, revision_id,
                 'regrouped' if regrouped else 'unresolved'))
            output.append({**group, 'entity_id': entity_id, 'entity_revision_id': revision_id,
                           'display_label': f'匿名声源 {number:03d}',
                           'requires_regrouping_review': regrouped})
        for entry in old:
            if entry['entity_id'] not in used:
                state = 'replaced_by_regrouping' if entry['members'] & seen else 'not_in_current_inventory'
                conn.execute("update anonymous_voice_entities set state=?,updated_at=? where entity_id=?",
                             (state, now, entry['entity_id']))
        conn.execute('insert into anonymous_voice_inventory_state values(1,?) on conflict(singleton) do update set updated_at=excluded.updated_at', (now,))
        conn.commit()
        return output
    finally:
        conn.close()


def anonymous_voice_inventory(*, config: AppConfig) -> list[dict]:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        result = []
        for row in conn.execute('''select e.*,r.payload_json from anonymous_voice_entities e
            join anonymous_voice_revisions r on r.revision_id=e.current_revision_id order by display_number'''):
            item = dict(row)
            item['evidence'] = json.loads(item.pop('payload_json'))
            item['display_label'] = f"匿名声源 {item['display_number']:03d}"
            result.append(item)
        return result
    finally:
        conn.close()


def anonymous_voice_cards(*, config: AppConfig) -> list[dict] | None:
    entities = anonymous_voice_inventory(config=config)
    conn = connect(config.database_path)
    try:
        if not conn.execute('select 1 from anonymous_voice_inventory_state').fetchone():
            return None
    finally:
        conn.close()
    return [{**{k:v for k,v in e['evidence'].items() if k not in {'segment_ids','source_fingerprints'}},
             'entity_id': e['entity_id'], 'entity_revision_id': e['current_revision_id'],
             'display_label': e['display_label']} for e in entities if e['state'] in {'unresolved','regrouped'}]


def rebuild_anonymous_inventory(*, config: AppConfig) -> dict:
    """Re-evaluate existing embeddings; do not run ASR or change any identities."""
    from personal_context_node.batch_processing import _plan_session, group_anonymous, reference_bank
    from personal_context_node.identity_acceptance import acoustic_fingerprint
    conn = connect(config.database_path)
    try:
        initialize(conn)
        bank = reference_bank(conn)
        sessions = [dict(r) for r in conn.execute('''select s.* from sessions s
            left join session_finalizations f using(session_id) where f.session_id is null order by s.started_at''')]
        plans = [_plan_session(config, conn, s, bank) for s in sessions]
    finally:
        conn.close()
    groups = group_anonymous(plans)
    voice_members = {g['voice_id']: [sid for sid in g['segment_ids'] if sid not in p['assignments']]
                     for p in plans for g in p['groups']}
    members = {g['group_id']: sorted({sid for voice in g['voices'] for sid in voice_members[voice['voice_id']]}) for g in groups}
    fingerprints = {r['segment_id']: acoustic_fingerprint(r) for p in plans for r in p['rows']}
    result = synchronize_anonymous_voices(config=config, groups=groups, members=members, fingerprints=fingerprints)
    return {'sessions': len(sessions), 'groups': result}


def resolve_anonymous_voice(
    *,
    config: AppConfig,
    entity_id: str,
    action: str,
    person_id: str | None = None,
    display_name: str | None = None,
) -> dict:
    """Resolve a cross-meeting anonymous voice entity once and propagate across all its active segments.

    Actions:
      - `known_person`: attribute entity segments to an existing `person_id`.
      - `new_person`: create a new contact person with `display_name` and attribute segments.
      - `noise`: attribute entity segments to the `噪音/多人` non_speaker category.
      - `dismiss_guest`: mark the entity as an acknowledged external/one-off guest without naming.
    Never overwrites existing `manual` / `reviewed` overrides belonging to another person.
    """
    from personal_context_node.speaker_embeddings import ensure_person, label_segments_as_person

    if action not in {"known_person", "new_person", "noise", "dismiss_guest"}:
        raise ValueError(f"unsupported resolve action: {action}")

    conn = connect(config.database_path)
    try:
        initialize(conn)
        row = conn.execute(
            """
            select e.entity_id, e.display_number, e.state, r.payload_json
            from anonymous_voice_entities e
            join anonymous_voice_revisions r on r.revision_id = e.current_revision_id
            where e.entity_id = ?
            """,
            (entity_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"unknown anonymous voice entity: {entity_id}")
        payload = json.loads(row["payload_json"])
        raw_segment_ids = [str(sid) for sid in payload.get("segment_ids", []) if isinstance(sid, str)]
        active_segments: list[str] = []
        affected_sessions: set[str] = set()
        for start in range(0, len(raw_segment_ids), 500):
            batch = raw_segment_ids[start : start + 500]
            marks = ",".join("?" for _ in batch)
            found = conn.execute(
                f"""
                select ts.segment_id, ts.session_id, spo.source
                from transcript_segments ts
                left join segment_person_overrides spo on spo.segment_id = ts.segment_id
                where ts.is_active = 1 and ts.segment_id in ({marks})
                """,
                tuple(batch),
            ).fetchall()
            for r in found:
                if r["source"] in {"manual", "reviewed"}:
                    continue
                active_segments.append(str(r["segment_id"]))
                if r["session_id"]:
                    affected_sessions.add(str(r["session_id"]))
    finally:
        conn.close()

    target_person_id: str | None = None
    target_label: str | None = None
    labeled_count = 0

    if action == "known_person":
        if not person_id:
            raise ValueError("person_id is required for known_person")
        target_person_id = person_id
        labeled_count = label_segments_as_person(
            config=config, person_id=target_person_id, segment_ids=active_segments
        )
    elif action == "new_person":
        name = str(display_name or "").strip()
        if not name:
            raise ValueError("display_name is required for new_person")
        target_person_id = ensure_person(config=config, display_name=name, person_type="contact", reuse_existing=False)
        target_label = name
        labeled_count = label_segments_as_person(
            config=config, person_id=target_person_id, segment_ids=active_segments
        )
    elif action == "noise":
        target_person_id = ensure_person(config=config, display_name="噪音/多人", person_type="non_speaker")
        target_label = "噪音/多人"
        labeled_count = label_segments_as_person(
            config=config, person_id=target_person_id, segment_ids=active_segments
        )

    now = _now()
    new_state = "dismissed_guest" if action == "dismiss_guest" else "resolved"
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        if target_person_id and not target_label:
            p_row = conn.execute("select display_name from persons where person_id=?", (target_person_id,)).fetchone()
            if p_row:
                target_label = str(p_row["display_name"])
        conn.execute(
            "update anonymous_voice_entities set state=?, updated_at=? where entity_id=?",
            (new_state, now, entity_id),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "entity_id": entity_id,
        "action": action,
        "state": new_state,
        "person_id": target_person_id,
        "display_name": target_label,
        "labeled_segments": labeled_count,
        "skipped_protected_segments": max(0, len(raw_segment_ids) - len(active_segments)),
        "affected_session_ids": sorted(affected_sessions),
    }
