# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Prepare inspectable, version-bound knowledge vault publication plans.

Planning never writes to the vault. Existing episodic notes cannot be overwritten.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

import yaml

from personal_context_node.config import AppConfig
from personal_context_node.adapters.command_runner import run_command
from personal_context_node.knowledge_results import validate_reconstruction
from personal_context_node.knowledge_review import proposal_digest, validate_semantic_review
from personal_context_node.knowledge_runner import _current, _now, prepare_envelope
from personal_context_node.knowledge_context import validate_context_notes
from personal_context_node.storage.sqlite import connect, initialize

DESTINATIONS = {'work': '进度汇报', 'external': '外部交流', 'course': '外部交流/超体课程'}
KIND_LABELS = {'observation': '观察', 'decision': '决定', 'action': '行动',
               'open_question': '待确认', 'interpretation': '推断'}


class _VaultDumper(yaml.SafeDumper):
    def increase_indent(self, flow=False, indentless=False):
        # The existing vault linter expects indented flat frontmatter lists.
        return super().increase_indent(flow, False)


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _safe_title(title: str) -> str:
    title = re.sub(r'[^\w\u3400-\u9fff .()（）-]', ' ', title)
    return re.sub(r'\s+', ' ', title).strip(' .')[:90] or '会议证据'


def _render(envelope: dict, proposal: dict, *, title: str, held_claim_count: int = 0) -> str:
    day = envelope['date']
    frontmatter = {
        'title': title, 'type': 'meeting-log', 'status': 'reference',
        'date': day, 'updated': _now()[:10],
        'description': ('会议议题、决定、行动与未决事项：' + proposal['title'])[:150],
        'source': 'PCN versioned meeting evidence',
        'session_ids': [envelope['session_id']],
        'evidence_revision': envelope['evidence_revision_id'],
        'scope_fingerprint': envelope['scope_fingerprint'],
        'unresolved_claim_count': held_claim_count,
        'tags': ['project/work' if proposal['route'] != 'course' else 'project/learning',
                 'domain/product' if proposal['route'] != 'course' else 'domain/learning',
                 'artifact/meeting-log'],
    }
    sources = {s['segment_id']: s for s in envelope['segments']}
    positions = {sid: i for i, sid in enumerate(sources)}
    lines = ['---', yaml.dump(frontmatter, Dumper=_VaultDumper, allow_unicode=True, sort_keys=False, width=10000).strip(),
             '---', '', '# ' + title, '',
             f"> 证据范围：{len(sources)} 段；未选入 {envelope['omitted_segment_count']} 段。",
             '> 本文记录会议事件与可回查证据；讨论、计划与已完成事实分开。', '']
    if held_claim_count:
        lines += [f'> {held_claim_count}条主张证据不足，保留在未决问题中，未作为事实或人物判断采纳。', '']
    for part in proposal['parts']:
        lines += ['## ' + _safe_title(part['title']), '']
        for claim in part['claims']:
            speaker = next((s['speaker'] for s in sources.values()
                            if s['person_id'] and s['person_id'] == claim['speaker_person_id']), None)
            prefix = KIND_LABELS[claim['kind']] + (f' · {speaker}' if speaker else '')
            lines += [f"- **{prefix}**：{claim['text'].replace(chr(10), ' ')}"]
            anchors = []
            for ref in claim['evidence']:
                source = sources[ref['segment_id']]
                local = positions[part['first_segment_id']] <= positions[ref['segment_id']] <= positions[part['last_segment_id']]
                prefix = '' if local else '跨议题背景 '
                anchors.append(f"{prefix}`{ref['segment_id']}`（{source['start_at'] or '时间未标定'}）")
            lines += ['  来源：' + '；'.join(anchors) + '。']
        lines.append('')
    if proposal['unresolved_questions']:
        lines += ['## 未决问题', '']
        def source_label(match):
            index = int(match.group(1))
            if index >= len(envelope['segments']):
                return match.group(0) + '（来源未定位）'
            segment = envelope['segments'][index]
            return f"片段 `{segment['segment_id']}`（{segment['start_at'] or '时间未标定'}）"
        lines += ['- ' + re.sub(r'(?<![A-Za-z0-9_])s([0-9]+)(?![A-Za-z0-9_])', source_label, q.replace('\n', ' ')) for q in proposal['unresolved_questions']]
        lines.append('')
    return '\n'.join(lines)


def prepare_publication(*, config: AppConfig, job_id: str) -> dict:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute('begin immediate')
        row = conn.execute('select * from knowledge_jobs where job_id=?', (job_id,)).fetchone()
        if row is None or row['status'] != 'semantic_reviewed':
            raise ValueError('publication requires a semantically reviewed current draft')
        job = dict(row)
        pack, detail = _current(conn, job)
        receipt = json.loads(job['result_json'])
        root = (config.data_dir / 'exports' / 'knowledge_runs').resolve()
        run_path = Path(receipt['run_path']).resolve()
        if not run_path.is_relative_to(root):
            raise ValueError('draft path leaves run directory')
        scope = json.loads((run_path / 'scope.json').read_text())
        validate_context_notes(vault=Path(detail['vault']), notes=scope.get('historical_context', []))
        envelope = prepare_envelope(pack, job, scope)
        proposal = validate_reconstruction(receipt['proposal'], envelope)
        review = validate_semantic_review(receipt['review'], envelope, proposal)
        if (any(c['verdict'] != 'supported' for c in review['claim_checks']) or review['missing_topics']
                or not all(review[k] for k in ('privacy_pass', 'route_supported', 'boundaries_supported'))
                or proposal['route'] not in DESTINATIONS):
            raise ValueError('semantic review does not permit publication')
        # Existing references need reconciliation and an explicit supplement
        # relationship, never an automatically duplicated meeting log.
        previous_files = []
        if detail['references']:
            from personal_context_node.publication_coverage import current_publication_coverage
            prior = current_publication_coverage(config=config, conn=conn, session_id=job['session_id'], revision_id=job['evidence_revision_id'])
            if {r['path'] for r in detail['references']} != set(prior['primary_files']):
                raise ValueError('existing meeting references require a reconciliation plan')
            if set(scope['segment_ids']) & set(prior['covered_segment_ids']):
                raise ValueError('publication scope overlaps already published evidence')
            previous_files = prior['primary_files']
        vault = Path(detail['vault']).resolve()
        contract = vault / 'AGENTS.md'
        if not contract.is_file() or not contract.resolve().is_relative_to(vault):
            raise ValueError('vault contract is missing or outside vault')
        destination = vault / DESTINATIONS[proposal['route']]
        if not destination.is_dir() or not destination.resolve().is_relative_to(vault):
            raise ValueError('verified destination directory is missing or outside vault')
        title = f"{envelope['date']} {_safe_title(proposal['title'])} 会议日志"
        if previous_files:
            title += ' 补充 ' + envelope['scope_fingerprint'][:8]
        relative = Path(DESTINATIONS[proposal['route']]) / (title + '.md')
        target = vault / relative
        if target.exists() or target.is_symlink():
            raise ValueError('target already exists; do not overwrite historical notes')
        content = _render(envelope, proposal, title=title, held_claim_count=len(receipt.get('quarantined_claims', [])))
        if previous_files:
            content += '\n## 同源已归档范围\n\n' + '\n'.join('- [[' + Path(p).stem + ']]' for p in previous_files) + '\n'
        plan = {
            'schema_version': 'knowledge_publication.v1', 'job_id': job_id,
            'evidence_revision_id': job['evidence_revision_id'],
            'context_fingerprint': job['context_fingerprint'],
            'proposal_sha256': proposal_digest(proposal), 'vault': str(vault),
            'contract_sha256': hashlib.sha256(contract.read_bytes()).hexdigest(),
            'files': [{'path': str(relative), 'content': content,
                       'content_sha256': _hash(content), 'expected_sha256': None}],
            'remaining_checks': ['vault_lint', 'semantic_promotions', 'index_and_hot_updates', 'scoped_git_commit'],
            'status': 'prepared',
            'covered_segment_ids': [s['segment_id'] for s in envelope['segments']],
            'source_segment_count': len(pack['segments']),
        }
        if scope.get('historical_context'):
            plan['historical_context'] = scope['historical_context']
        encoded = json.dumps(plan, ensure_ascii=False, sort_keys=True)
        plan_id = 'kp_' + _hash(encoded)
        conn.execute('''insert or ignore into knowledge_publication_plans
            (plan_id,job_id,evidence_revision_id,proposal_sha256,plan_json,status,created_at)
            values(?,?,?,?,?,'prepared',?)''',
            (plan_id, job_id, job['evidence_revision_id'], plan['proposal_sha256'], encoded, _now()))
        conn.commit()
        return {'plan_id': plan_id, **plan}
    finally:
        conn.close()


def lint_publication_plan(*, config: AppConfig, plan_id: str) -> dict:
    """Run the vault's actual lint program against staged new notes, never the vault.

    This verifies document mechanics only. Index/hot/promotion and commit checks
    are deliberately still outstanding after this succeeds.
    """
    conn = connect(config.database_path)
    try:
        initialize(conn)
        row = conn.execute('select * from knowledge_publication_plans where plan_id=?', (plan_id,)).fetchone()
        if row is None:
            raise ValueError('unknown publication plan')
        plan = json.loads(row['plan_json'])
        if plan_id != 'kp_' + _hash(json.dumps(plan, ensure_ascii=False, sort_keys=True)):
            raise ValueError('publication plan digest mismatch')
        job = dict(conn.execute('select * from knowledge_jobs where job_id=?', (plan['job_id'],)).fetchone())
        if job['status'] != 'semantic_reviewed':
            raise ValueError('publication draft is no longer reviewed')
        _current(conn, job)
        if proposal_digest(json.loads(job['result_json'])['proposal']) != plan['proposal_sha256']:
            raise ValueError('publication proposal has changed')
        vault = Path(plan['vault']).resolve()
        validate_context_notes(vault=vault, notes=plan.get('historical_context', []))
        if hashlib.sha256((vault / 'AGENTS.md').read_bytes()).hexdigest() != plan['contract_sha256']:
            raise ValueError('vault contract changed; prepare a fresh plan')
        script = vault / 'tools/vault_lint.py'
        if not script.is_file() or not script.resolve().is_relative_to(vault):
            raise ValueError('vault lint script missing or outside vault')
        stage = (config.data_dir / 'exports' / 'publication_plans' / plan_id / 'staged_vault').resolve()
        (stage / 'tools').mkdir(parents=True, exist_ok=True)
        shutil.copyfile(script, stage / 'tools/vault_lint.py')
        targets = []
        for item in plan['files']:
            relative = Path(item['path'])
            target = stage / relative
            if relative.is_absolute() or '..' in relative.parts or not target.resolve().is_relative_to(stage):
                raise ValueError('publication target leaves stage')
            if _hash(item['content']) != item['content_sha256']:
                raise ValueError('publication content digest mismatch')
            if (vault / relative).exists() or (vault / relative).is_symlink():
                raise ValueError('publication target already exists')
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(item['content'])
            targets.append(str(target))
        completed = run_command([sys.executable, str(stage / 'tools/vault_lint.py'), '--json', *targets],
                                timeout_seconds=60)
        if completed.returncode not in {0, 1}:
            raise RuntimeError('vault lint execution failed')
        report = json.loads(completed.stdout)
        if report.get('files') != len(targets):
            raise ValueError('vault lint did not inspect all planned notes')
        result = {'plan_id': plan_id, 'lint_script_sha256': hashlib.sha256(script.read_bytes()).hexdigest(),
                  'staged_path': str(stage), 'passed': completed.returncode == 0 and not report['errors'],
                  'scope': 'new_notes_only', 'report': report}
        (stage.parent / 'lint-result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
        return result
    finally:
        conn.close()
