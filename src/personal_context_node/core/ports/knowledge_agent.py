# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Pluggable Knowledge Agent Port — decouples context synthesis from any single CLI or vendor."""
from __future__ import annotations

from pathlib import Path
from typing import Protocol


class KnowledgeAgentPort(Protocol):
    """Contract for reconstructing and reviewing structured meeting context from an evidence envelope."""

    def reconstruct(self, envelope: dict, folder: Path, *, timeout_seconds: float = 900.0) -> dict:
        ...

    def review(self, envelope: dict, folder: Path, *, timeout_seconds: float = 900.0) -> dict:
        ...
