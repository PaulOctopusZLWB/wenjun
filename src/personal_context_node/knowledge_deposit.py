# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Prepare and apply scoped vault changes with optimistic checks and rollback."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from personal_context_node.adapters.command_runner import run_command
from personal_context_node.config import AppConfig
from personal_context_node.atomic_write import write_text_atomic
from personal_context_node.knowledge_coverage import _digest
from personal_context_node.knowledge_receipts import verify_publication, audit_publication, _safe_file
from personal_context_node.knowledge_runner import _current
from personal_context_node.knowledge_context import validate_context_notes
from personal_context_node.storage.sqlite import connect, initialize

LIVING_FILES = {'hot.md', '人物模型/PCN 会话覆盖审计.md', '人物模型/人物模型索引.md', 'index.md'}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def prepare_deposit(*, config: AppConfig, plan_id: str, supporting_changes: list[dict], semantic_outcome: str) -> dict:
    """Prepare exact new text and before hashes; never change vault files here."""
    if not semantic_outcome.strip():
        raise ValueError('semantic promotion outcome is required')
    conn = connect(config.database_path)
    try:
        initialize(conn)
        row = conn.execute('select plan_json from knowledge_publication_plans where plan_id=?', (plan_id,)).fetchone()
        if row is None:
            raise ValueError('unknown publication plan')
        plan = json.loads(row[0])
        if plan_id != 'kp_' + _sha(json.dumps(plan, ensure_ascii=False, sort_keys=True).encode()):
            raise ValueError('plan digest mismatch')
        job = dict(conn.execute('select * from knowledge_jobs where job_id=?', (plan['job_id'],)).fetchone())
        if job['status'] != 'semantic_reviewed':
            raise ValueError('draft is not semantically reviewed')
        _current(conn, job)
        vault = Path(plan['vault']).resolve()
        files = list(plan['files'])
        seen = {f['path'] for f in files}
        for item in supporting_changes:
            relative = item['path']
            if relative in seen:
                raise ValueError('duplicate deposit target')
            if relative not in LIVING_FILES and not relative.startswith(('人物模型/人物/', '人物模型/关系/')):
                raise ValueError('only explicitly supported living notes can be updated')
            path = _safe_file(vault, relative)
            before = _sha(path.read_bytes()) if path.exists() else None
            if before != item['expected_sha256']:
                raise ValueError('supporting note changed while preparing deposit')
            content_hash = _sha(item['content'].encode())
            if content_hash == before:
                raise ValueError('supporting update has no change')
            files.append({**item, 'content_sha256': content_hash})
            seen.add(relative)
        if not {'hot.md', '人物模型/PCN 会话覆盖审计.md'} <= seen:
            raise ValueError('hot and session coverage updates are required')
        bundle = {'plan_id': plan_id, 'job_id': plan['job_id'], 'vault': str(vault),
                  'contract_sha256': plan['contract_sha256'], 'files': files,
                  'supporting_files': [x['path'] for x in supporting_changes], 'semantic_outcome': semantic_outcome}
        if plan.get('historical_context'):
            bundle['historical_context'] = plan['historical_context']
        bundle_id = 'deposit_' + _digest(bundle)
        folder = config.data_dir / 'exports' / 'deposits' / bundle_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'bundle.json').write_text(json.dumps(bundle, ensure_ascii=False, indent=2))
        return {'bundle_id': bundle_id, 'bundle_path': str(folder / 'bundle.json'), **bundle}
    finally:
        conn.close()


def lint_deposit(*, config: AppConfig, bundle_id: str) -> dict:
    """Validate all proposed notes in a Markdown-only mirror without vault writes."""
    root = (config.data_dir / 'exports' / 'deposits').resolve()
    folder = (root / bundle_id).resolve()
    if not folder.is_relative_to(root):
        raise ValueError('invalid deposit identifier')
    bundle = json.loads((folder / 'bundle.json').read_text())
    if bundle_id != 'deposit_' + _digest(bundle):
        raise ValueError('deposit bundle digest mismatch')
    vault = Path(bundle['vault']).resolve()
    validate_context_notes(vault=vault, notes=bundle.get('historical_context', []))
    paths = [f['path'] for f in bundle['files']]
    import tempfile

    with tempfile.TemporaryDirectory(prefix="pcn-lint-stage-") as tmp_dir:
        stage = Path(tmp_dir)
        for path in vault.rglob('*.md'):
            rel = path.relative_to(vault)
            if any(p.startswith('.') for p in rel.parts):
                continue
            if not path.resolve().is_relative_to(vault):
                raise ValueError('vault note symlink leaves vault')
            dest = stage / rel; dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(path.read_bytes())
        (stage / 'tools').mkdir(exist_ok=True)
        shutil.copyfile(vault / 'tools/vault_lint.py', stage / 'tools/vault_lint.py')
        for item in bundle['files']:
            _safe_file(vault, item['path'])
            dest = stage / item['path']; dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(item['content'])
        checked = run_command([sys.executable, str(stage / 'tools/vault_lint.py'), '--json',
                               *[str(stage / p) for p in paths]], timeout_seconds=60)
        report = json.loads(checked.stdout)
        result = {'passed': checked.returncode == 0 and not report.get('errors') and report.get('files') == len(paths),
                  'report': report, 'staged_path': str(stage)}
    (folder / 'lint.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def apply_deposit(*, config: AppConfig, bundle_id: str) -> dict:
    root = (config.data_dir / 'exports' / 'deposits').resolve()
    folder = (root / bundle_id).resolve()
    if not folder.is_relative_to(root):
        raise ValueError('invalid deposit identifier')
    bundle = json.loads((folder / 'bundle.json').read_text())
    if bundle_id != 'deposit_' + _digest(bundle):
        raise ValueError('deposit bundle digest mismatch')
    vault = Path(bundle['vault']).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'writer.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError('vault deposit is already running') from exc
        conn = connect(config.database_path)
        try:
            existing = conn.execute('select receipt_id,receipt_json from knowledge_publication_receipts where plan_id=?',
                                    (bundle['plan_id'],)).fetchone()
            if existing:
                receipt = json.loads(existing['receipt_json'])
                if receipt['file_hashes'] != {f['path']: f['content_sha256'] for f in bundle['files']}:
                    raise ValueError('plan was published with a different deposit bundle')
                if not audit_publication(config=config, receipt_id=existing['receipt_id'])['current']:
                    raise ValueError('published evidence changed; reconciliation is required')
                return {'receipt_id': existing['receipt_id'], **receipt}
            if (folder / 'commit.txt').is_file():
                receipt = verify_publication(config=config, plan_id=bundle['plan_id'],
                    commit_sha=(folder / 'commit.txt').read_text().strip(),
                    supporting_files=bundle['supporting_files'], semantic_outcome=bundle['semantic_outcome'])
                (folder / 'receipt.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2))
                return receipt
            job = dict(conn.execute('select * from knowledge_jobs where job_id=?', (bundle['job_id'],)).fetchone())
            if job['status'] != 'semantic_reviewed':
                raise ValueError('deposit requires a current reviewed draft')
            _current(conn, job)
        finally:
            conn.close()
        if _sha((vault / 'AGENTS.md').read_bytes()) != bundle['contract_sha256']:
            raise ValueError('vault contract changed')
        validate_context_notes(vault=vault, notes=bundle.get('historical_context', []))
        paths = [f['path'] for f in bundle['files']]
        dirty = subprocess.run(['git', '-C', str(vault), 'status', '--porcelain', '--', *paths],
                               check=True, capture_output=True, text=True).stdout
        if dirty.strip():
            (folder / 'blocked-dirty.txt').write_text(dirty)
            raise ValueError('deposit targets have pre-existing uncommitted changes; bundle retained for resolution')
        originals = {}
        for item in bundle['files']:
            path = _safe_file(vault, item['path'])
            data = path.read_bytes() if path.exists() else None
            if (_sha(data) if data is not None else None) != item['expected_sha256']:
                raise ValueError('deposit target changed since preparation')
            if _sha(item['content'].encode()) != item['content_sha256']:
                raise ValueError('deposit content digest mismatch')
            originals[item['path']] = data
        if not lint_deposit(config=config, bundle_id=bundle_id)['passed']:
            raise ValueError('deposit did not pass staged vault lint')
        written = []
        committed = False
        try:
            for item in bundle['files']:
                path = _safe_file(vault, item['path'])
                data = path.read_bytes() if path.exists() else None
                if data != originals[item['path']]:
                    raise ValueError('concurrent edit detected before deposit')
                if data is not None:
                    backup = folder / 'before' / item['path']; backup.parent.mkdir(parents=True, exist_ok=True)
                    backup.write_bytes(data)
                path.parent.mkdir(parents=True, exist_ok=True)
                if data is None:
                    temp = path.with_name('.' + path.name + '.' + uuid4().hex + '.tmp')
                    try:
                        write_text_atomic(temp, item['content'])
                        os.link(temp, path)  # exclusive creation; never replace a new user file
                    finally:
                        temp.unlink(missing_ok=True)
                else:
                    write_text_atomic(path, item['content'])
                written.append(item)
            subprocess.run(['git', '-C', str(vault), 'add', '--', *paths], check=True, capture_output=True)
            subprocess.run(['git', '-C', str(vault), 'commit', '--only', '-m', '归档已复核会议证据并更新覆盖索引', '--', *paths],
                           check=True, capture_output=True)
            committed = True
            sha = subprocess.run(['git', '-C', str(vault), 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()
            (folder / 'commit.txt').write_text(sha)
            receipt = verify_publication(config=config, plan_id=bundle['plan_id'], commit_sha=sha,
                                        supporting_files=bundle['supporting_files'], semantic_outcome=bundle['semantic_outcome'])
            (folder / 'receipt.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2))
            return receipt
        except Exception:
            if not committed:
                for item in reversed(written):
                    path = vault / item['path']
                    if path.exists() and _sha(path.read_bytes()) == item['content_sha256']:
                        old = originals[item['path']]
                        if old is None: path.unlink()
                        else: path.write_bytes(old)
                subprocess.run(['git', '-C', str(vault), 'reset', '--', *paths], capture_output=True)
            raise
