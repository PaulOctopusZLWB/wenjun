# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import pytest

from personal_context_node.knowledge_context import read_context_notes, validate_context_notes, person_context_candidates
from personal_context_node.knowledge_runner import run_knowledge_job
from test_knowledge_runner import job_fixture, proposal


def test_context_is_pinned_and_ranges_are_explicit(tmp_path):
    path = tmp_path / '人物模型/人物/Alice.md'; path.parent.mkdir(parents=True)
    path.write_text('header\nrole\nolder evidence\n')
    notes = read_context_notes(vault=tmp_path, specifications=[{'path': '人物模型/人物/Alice.md', 'start_line': 2, 'end_line': 2}])
    assert notes[0]['text'] == 'role\n'
    assert notes[0]['is_excerpt']
    validate_context_notes(vault=tmp_path, notes=notes)
    path.write_text('header\nnew role\nolder evidence\n')
    with pytest.raises(ValueError, match='changed'):
        validate_context_notes(vault=tmp_path, notes=notes)


@pytest.mark.parametrize('path', ['../secret.md', '/tmp/secret.md', 'AGENTS.md', '.obsidian/settings.md'])
def test_outside_or_instruction_files_are_not_context(tmp_path, path):
    with pytest.raises(ValueError, match='allowed note'):
        read_context_notes(vault=tmp_path, specifications=[{'path': path}])


def test_context_change_during_analysis_prevents_ready_draft(tmp_path):
    cfg, vault, job, scope = job_fixture(tmp_path)
    person = vault / '人物模型/人物/Alice.md'; person.parent.mkdir(); person.write_text('Existing role')
    scope['historical_context'] = read_context_notes(vault=vault, specifications=[{'path': '人物模型/人物/Alice.md'}])
    def analyze(envelope, folder):
        assert envelope['historical_context'][0]['text'] == 'Existing role'
        person.write_text('Updated role')
        return proposal(envelope, folder)
    with pytest.raises(ValueError, match='historical context changed'):
        run_knowledge_job(config=cfg, job_id=job['job_id'], scope=scope, analyze=analyze)


def test_large_context_is_not_silently_truncated(tmp_path):
    p = tmp_path / 'hot.md'; p.write_text('x' * 12001)
    with pytest.raises(ValueError, match='budget exceeded'):
        read_context_notes(vault=tmp_path, specifications=[{'path': 'hot.md'}])


def test_person_context_uses_confirmed_existing_cards_only(tmp_path):
    folder = tmp_path / '人物模型/人物'; folder.mkdir(parents=True)
    (folder / 'Alice.md').write_text('Known role')
    (folder / 'Candidate.md').write_text('Another role')
    evidence = {'segments': [
        {'display_name': 'Alice', 'eligible_for_person_claims': True},
        {'display_name': 'Candidate', 'eligible_for_person_claims': False},
        {'display_name': 'Missing', 'eligible_for_person_claims': True},
    ]}
    assert person_context_candidates(vault=tmp_path, evidence=evidence) == [{'path': '人物模型/人物/Alice.md'}]
