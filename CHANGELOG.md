# Changelog

All notable changes to **WenJun (闻君)** are documented in this file.

## [0.1.0] - 2026-12-15

### Initial Public Release (Source-Available · Noncommercial)

- **Brand & Licensing**: Released as **WenJun (闻君)** under `PolyForm-Noncommercial-1.0.0` with commercial licensing option (`COMMERCIAL_LICENSE.md`) and full third-party dependency inventory (`THIRD_PARTY_NOTICES.md`).
- **Local Audio-to-Context Pipeline**: Local WAV/M4A ingest, VAD, FunASR Paraformer + CAM++ speaker diarization, acoustic emotion extraction (optional), session derivation, and verified archive cleanup.
- **Voiceprint Identity & Active Learning**: UMAP 2D voiceprint projection map, anonymous voice clustering, 2-minute high-leverage calibration queue, and SCD Type 2 person role history.
- **Human-AI-Obsidian Bridge**:
  - Clickable `#play=<segment_id>` audio provenance anchors in transcripts and Obsidian notes.
  - Zero-dependency native stdio MCP server (`wenjun-mcp` / `pcn-mcp`) exposing 14 structured context tools for Claude Code, Cursor, Antigravity, and Codex.
  - Approval-gated Obsidian deposit workflow with unified diff inspection and isolated `vault_lint.py` dry-run support.
- **Compliance & Packaging**:
  - Separated GPL-compiled `imageio-ffmpeg` into optional `ffmpeg-bundled` extra; default installs rely on system `ffmpeg`.
  - Added configurable `[obsidian].protected_vaults` and `[knowledge].topic_dirs` replacing hardcoded personal/org defaults.
  - Added `wenjun demo` sandbox command and `wenjun license` / `wenjun version` CLI commands.
  - Added GitHub Actions CI workflow covering backend tests, frontend tests/build, SPDX header check, and sanitization audit.
