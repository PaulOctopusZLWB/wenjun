# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Structured reconstruction with mechanically checked source references.

Passing this validator means source linkage is valid, not semantic approval.
"""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


_NORM_PUNCT_RE = re.compile(r"[\s，。！？、；：,.!?;:\"'“”‘’（）()\[\]【】—\-…·~`]+")


def _quote_grounded_in_source(quote: str, source_text: str) -> bool:
    """Exact substring check first; fallback to punctuation/whitespace-normalized substring."""
    if quote in source_text:
        return True
    norm_quote = _NORM_PUNCT_RE.sub("", quote).lower()
    if len(norm_quote) < 4:
        return False
    norm_source = _NORM_PUNCT_RE.sub("", source_text).lower()
    return norm_quote in norm_source


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Quote(StrictModel):
    segment_id: str
    quote: str = Field(min_length=1)


class Claim(StrictModel):
    kind: Literal['observation', 'decision', 'action', 'open_question', 'interpretation']
    text: str = Field(min_length=1)
    speaker_person_id: str | None
    evidence: list[Quote] = Field(min_length=1)


class MeetingPart(StrictModel):
    title: str = Field(min_length=1)
    first_segment_id: str
    last_segment_id: str
    claims: list[Claim]


class Reconstruction(StrictModel):
    evidence_revision_id: str
    scope_fingerprint: str
    route: Literal['work', 'external', 'course', 'private', 'mixed', 'unknown', 'low_value']
    title: str = Field(min_length=1)
    parts: list[MeetingPart] = Field(min_length=1)
    unresolved_questions: list[str]


def validate_reconstruction(result: dict, envelope: dict) -> dict:
    proposal = Reconstruction.model_validate(result)
    if (proposal.evidence_revision_id != envelope['evidence_revision_id']
            or proposal.scope_fingerprint != envelope['scope_fingerprint']):
        raise ValueError('result does not match evidence revision and scope')
    segments = envelope['segments']
    positions = {s['segment_id']: i for i, s in enumerate(segments)}
    cursor = 0
    for part in proposal.parts:
        if part.first_segment_id not in positions or part.last_segment_id not in positions:
            raise ValueError('meeting boundary references an unavailable segment')
        start, end = positions[part.first_segment_id], positions[part.last_segment_id]
        if start != cursor or end < start:
            raise ValueError('meeting parts must partition evidence in order without gaps or overlaps')
        cursor = end + 1
        for claim in part.claims:
            attributable = False
            has_local_anchor = any(start <= positions.get(ref.segment_id, -1) <= end for ref in claim.evidence)
            for ref in claim.evidence:
                index = positions.get(ref.segment_id)
                if index is None:
                    raise ValueError('claim references unavailable source evidence')
                if not start <= index <= end and not (
                    claim.kind in {'interpretation', 'open_question'}
                    and claim.speaker_person_id is None and has_local_anchor
                ):
                    raise ValueError('claim references evidence outside its meeting part')
                # Parts are chronological topics, not separate source meetings.
                # An unattributed synthesis or unresolved question can link earlier context
                # when it also has evidence in its own topic. Direct statements,
                # decisions, actions and named attributions cannot cross this gate.
                source = segments[index]
                if not _quote_grounded_in_source(ref.quote, source['text']):
                    raise ValueError('claim quote is not present in source text')
                if (claim.speaker_person_id is not None
                        and source['person_id'] == claim.speaker_person_id
                        and source['eligible_for_person_claims']):
                    attributable = True
            if claim.speaker_person_id is not None and not attributable:
                raise ValueError('named speaker claim lacks confirmed speaker evidence')
    if cursor != len(segments):
        raise ValueError('meeting parts omit source segments')
    return proposal.model_dump()
