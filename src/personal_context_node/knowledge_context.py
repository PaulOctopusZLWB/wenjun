# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Bounded, version-pinned vault context for meeting reconstruction."""
from __future__ import annotations

import hashlib
from collections import Counter
from pathlib import Path

ALLOWED_ROOTS = ('人物模型/人物/', '人物模型/关系/', '主题入口/', '平台开发/主题入口/', '进度汇报/', '外部交流/', 'Meetings/', 'People/')
ALLOWED_ENTRIES = {'hot.md', 'index.md', '人物模型/人物模型索引.md', '工作索引.md'}


def person_context_candidates(*, vault: Path, evidence: dict, limit: int = 4) -> list[dict]:
    """Find existing cards for confirmed speakers; never create identities."""
    if not 0 <= limit <= 5:
        raise ValueError('context candidate limit must be between zero and five')
    counts = Counter(s['display_name'] for s in evidence['segments']
                     if s.get('eligible_for_person_claims') and s.get('display_name'))
    root = vault.resolve()
    result = []
    for name, _ in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        if '/' in name or '\\' in name or name in {'.', '..'}:
            continue
        relative = '人物模型/人物/' + name + '.md'
        path = root / relative
        if path.is_file() and path.resolve().is_relative_to(root):
            result.append({'path': relative})
    return result[:limit]


def read_context_notes(*, vault: Path, specifications: list[dict]) -> list[dict]:
    """Read up to five explicitly selected notes/ranges; never silently truncate."""
    if len(specifications) > 5:
        raise ValueError('select at most five context notes')
    root = vault.resolve()
    result = []
    total = 0
    seen = set()
    for spec in specifications:
        if set(spec) - {'path', 'start_line', 'end_line'}:
            raise ValueError('unknown context range field')
        relative = spec['path']
        path = root / relative
        if (Path(relative).is_absolute() or '..' in Path(relative).parts
                or not relative.endswith('.md') or not path.resolve().is_relative_to(root)
                or (relative not in ALLOWED_ENTRIES and not relative.startswith(ALLOWED_ROOTS))):
            raise ValueError('context must be an allowed note inside the vault')
        if relative in seen:
            raise ValueError('select each context note only once')
        seen.add(relative)
        raw = path.read_bytes()
        text = raw.decode('utf-8')
        lines = text.splitlines(keepends=True)
        start, end = spec.get('start_line', 1), spec.get('end_line', len(lines))
        if type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(lines):
            raise ValueError('invalid context line range')
        excerpt = ''.join(lines[start - 1:end])
        total += len(excerpt)
        if len(excerpt) > 12000 or total > 30000:
            raise ValueError('context budget exceeded; select narrower relevant line ranges')
        result.append({'path': relative, 'source_sha256': hashlib.sha256(raw).hexdigest(),
                       'start_line': start, 'end_line': end, 'total_lines': len(lines),
                       'is_excerpt': start != 1 or end != len(lines), 'text': excerpt})
    return result


def validate_context_notes(*, vault: Path, notes: list[dict]) -> None:
    specs = [{k: note[k] for k in ('path', 'start_line', 'end_line')} for note in notes]
    if read_context_notes(vault=vault, specifications=specs) != notes:
        raise ValueError('historical context changed or its snapshot was modified')
