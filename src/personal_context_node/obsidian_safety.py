# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

from pathlib import Path

from personal_context_node.config import AppConfig


def assert_personal_context_vault(config: AppConfig) -> None:
    vault = config.obsidian_vault.expanduser()
    if _is_protected_vault(vault, config=config):
        raise ValueError(f"refusing to write PersonalContext notes into protected vault: {vault}")


def _is_protected_vault(path: Path, *, config: AppConfig) -> bool:
    """Guard protected/curated vaults from receiving auto-scaffolded PersonalContext notes."""
    resolved = path.expanduser().resolve(strict=False)
    resolved_parts = [part.casefold() for part in resolved.parts]

    protected_paths: list[Path] = list(getattr(config, "protected_obsidian_vaults", ()) or ())
    if config.knowledge_vault is not None:
        protected_paths.append(config.knowledge_vault)

    for candidate in protected_paths:
        target = candidate.expanduser().resolve(strict=False)
        target_parts = [part.casefold() for part in target.parts]
        if target_parts and resolved_parts[: len(target_parts)] == target_parts:
            return True
    return False

