# Changelog

All notable changes to **WenJun (闻君)** are documented in this file.

## [0.2.0] - 2026-12-17

### Added & Redesigned

- **Zero-Hardware Multi-Format Web Audio Upload**:
  - Added `POST /api/ingest/upload` and `GET /api/ingest/supported-formats` with 1 MiB chunked streaming, filename traversal sanitization, automatic `ffmpeg` 16 kHz mono normalization, and optional worker trigger.
  - Expanded supported ingest formats to 11 audio/video extensions (`.wav`, `.wave`, `.m4a`, `.mp3`, `.ogg`, `.opus`, `.flac`, `.webm`, `.mp4`, `.mov`, `.aac`).
  - Added global window drag-and-drop overlay, top-bar **上传音频** quick action, and embedded `AudioUploadDropzone` in the pipeline tab.
- **Multi-Engine Local ASR (`faster-whisper` & `mlx-whisper`)**:
  - Added `scripts/whisper_asr_wrapper.py` (single-shot and resident JSONL server modes, `language="auto"`, `--engine auto|faster-whisper|mlx-whisper`) wired into `ASRPort` (`faster_whisper`, `mlx_whisper`, `whisper`).
  - Added optional extras `whisper` and `mlx-whisper` (MIT) and starter configuration `config/whisper.example.toml`.
- **Universal `.ics` & CalDAV Calendar Priors**:
  - Added zero-dependency RFC 5545 parser (`context_priors/ics.py`) behind `CalendarPriorPort` supporting local `.ics` files/directories, read-only CalDAV/iCal feeds, inline uploads, timezone offsets, `DURATION`, `ATTENDEE`/`ORGANIZER`, and `STATUS:CANCELLED` pruning.
  - Added `wenjun priors sync-ics` CLI command, `POST /api/context/priors/ics/sync` endpoint, Web top-bar **导入日程** button, and dynamic `CALENDAR PRIOR (ICS)` badges.
- **Paper & Ink Editorial UI Redesign & Promo Showcase Assets**:
  - Replaced dark-blue AI SaaS styling with **Paper & Ink Editorial Dossier** default light theme (`#FAF8F3` warm ivory paper, `#F2EEE6` limestone rail, Song/Ming serif display titles, `#B83B2A` vermilion seal/playhead, `#2E5A4C` deep celadon primary controls) and **Warm Ink-Stone** dark theme (`#141311`, zero blue/purple cast).
  - Updated 2D UMAP Voiceprint Map to a refined mineral-pigment palette with theme-aware cartographic gridlines and removed decorative ambient glow/grid overlays.
  - Added matching Paper & Ink interface screenshots (`docs/assets/*.png`), interactive workflow GIF (`docs/assets/wenjun-demo.gif`), 1440×810 HD promo video (`docs/assets/wenjun-promo.mp4`), and standalone interactive showcase page (`docs/showcase.html`).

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
