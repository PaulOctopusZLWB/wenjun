# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Refine punctuation sentences using aligned token timestamps without dropping words."""
from __future__ import annotations

import re
from typing import Any

_PUNCTUATION = re.compile(r"^[\s，。？！,.!?、:;：；'\"“”‘’()（）\-…]*$")
_FALLBACK_TOKEN = re.compile(r"[A-Za-z0-9]+(?:[._'-][A-Za-z0-9]+)*|[^\s]")


def refine_sentence(
    sentence: dict[str, Any], *, pause_ms: int = 1500, max_span_ms: int = 15000,
) -> list[dict[str, Any]]:
    """Split at real token gaps and bounded word boundaries, preserving recognized text.

    Unalignable text stays intact and is flagged for quality review. This function
    cannot infer word-level speaker identity; output speaker labels remain anonymous.
    """
    text = str(sentence.get("text", ""))
    stamps = sentence.get("timestamp")
    if not isinstance(stamps, list) or not stamps:
        return [sentence]
    try:
        times = [(int(t[0]), int(t[1])) for t in stamps if isinstance(t, (list, tuple)) and len(t) == 2]
    except (TypeError, ValueError, OverflowError):
        return [_flag(sentence, "invalid_token_timestamps")]
    if len(times) != len(stamps) or any(s < 0 or e <= s for s, e in times):
        return [_flag(sentence, "invalid_token_timestamps")]
    if any(times[i][0] < times[i-1][0] for i in range(1, len(times))):
        return [_flag(sentence, "invalid_token_timestamps")]
    tokens = sentence.get("_tokens")
    if not isinstance(tokens, list):
        raw_text = str(sentence.get("raw_text", text))
        tokens = _FALLBACK_TOKEN.findall(raw_text)
        if len(tokens) != len(times):
            return [_flag(sentence, "unaligned_token_text")]
    if len(tokens) != len(times):
        return [_flag(sentence, "unaligned_token_text")]
    offsets: list[int] = []
    cursor = 0
    for token in tokens:
        token = str(token)
        if not token:
            return [_flag(sentence, "unaligned_token_text")]
        pos = text.find(token, cursor)
        if pos < 0 or not _PUNCTUATION.fullmatch(text[cursor:pos]):
            return [_flag(sentence, "unaligned_token_text")]
        offsets.append(pos)
        cursor = pos + len(token)
    if not _PUNCTUATION.fullmatch(text[cursor:]):
        return [_flag(sentence, "unaligned_token_text")]
    groups = [0]
    for i in range(1, len(times)):
        if times[i][0] - times[i-1][1] >= pause_ms or times[i][1] - times[groups[-1]][0] > max_span_ms:
            groups.append(i)
    if len(groups) == 1:
        # Token bounds also trim leading/trailing silence supplied by a backend.
        result = dict(sentence, start=times[0][0], end=times[-1][1])
        if times[-1][1] - times[0][0] > max_span_ms:
            result = _flag(result, "overlong_token")
        return [result]
    source = f"source_sentence_ms:{sentence.get('start', times[0][0])}:{sentence.get('end', times[-1][1])}"
    parts = []
    edges = groups + [len(times)]
    for n, (left, right) in enumerate(zip(edges, edges[1:])):
        a = 0 if n == 0 else offsets[left]
        b = len(text) if right == len(times) else offsets[right]
        part = dict(sentence, text=text[a:b].strip(), start=times[left][0], end=times[right-1][1],
                    timestamp=stamps[left:right], _tokens=tokens[left:right])
        part["tags"] = [*sentence.get("tags", []), "boundary_refined_v2", source]
        if part["end"] - part["start"] > max_span_ms:
            part = _flag(part, "overlong_token")
        parts.append(part)
    return parts


def _flag(sentence: dict, reason: str) -> dict:
    return {**sentence, "tags": [*sentence.get("tags", []), "quality:" + reason]}
