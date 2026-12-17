# <img src="docs/assets/wenjun-icon.svg" width="44" height="44" align="absmiddle" alt="WenJun Icon" /> 闻君 · WenJun

> **「此时相望不相闻，愿逐月华流照君。」** — 张若虚《春江花月夜》
>
> *Local-first audio-to-context personal memory node: multi-format web ingest, multi-engine local ASR (FunASR / faster-whisper / mlx-whisper), CAM++ voiceprint identity, universal `.ics`/CalDAV calendar priors, `#play=` audio provenance, native MCP server, and approval-gated Obsidian deposit.*

[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/License-PolyForm--Noncommercial--1.0.0-blue.svg)](LICENSE)
[![Commercial License](https://img.shields.io/badge/Commercial%20Use-Separate%20License%20Required-orange.svg)](COMMERCIAL_LICENSE.md)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)

English | [简体中文](README.zh-CN.md) | [Promo Video (MP4)](docs/assets/wenjun-promo.mp4) | [Interactive Showcase Page](docs/showcase.html)

<p align="center">
  <img src="docs/assets/wenjun-demo.gif" alt="WenJun Executive Workbench Walkthrough" width="100%" />
</p>

> Full 37-second HD walkthrough with chapters and audio: **[docs/assets/wenjun-promo.mp4](docs/assets/wenjun-promo.mp4)** · Open **[docs/showcase.html](docs/showcase.html)** in any browser for an interactive dark/light preview and chapter player.

---

## Interface Gallery

| Paper & Ink Editorial (Default — Inbox + ICS Prior + Obsidian Bridge) | Warm Ink-Stone Dark Mode (Zero Neon) |
| --- | --- |
| ![Inbox Paper & Ink](docs/assets/inbox-light.png) | ![Inbox Ink-Stone Dark](docs/assets/inbox-dark.png) |

| CAM++ 192D UMAP Voiceprint Map & Identity Gate | Human-in-the-Loop Obsidian Diff Approval Gate |
| --- | --- |
| ![Voiceprint Map](docs/assets/voiceprint-map.png) | ![Obsidian Gate](docs/assets/obsidian-gate.png) |

<details>
<summary>Local MCP Server (14 Tools) & Real-Time Knowledge Vault Glossary</summary>

![MCP Settings](docs/assets/mcp-settings.png)

</details>

---

## Why WenJun (闻君)?

Most voice note tools upload raw recordings to the cloud and treat every meeting as an isolated transcript. **WenJun** treats your spoken world as a **local-first, verifiable personal context engine**:

- **100% Local Audio & Voiceprints**: Raw audio, VAD splits, ASR transcripts, 192-D CAM++ voiceprint embeddings, acoustic emotions, and SQLite databases never leave your device.
- **Zero-Hardware Browser Audio Upload (11 Formats)**: Drag-and-drop recordings directly onto any screen or click **Upload Audio** in the top status bar (`.wav`, `.m4a`, `.mp3`, `.ogg`, `.opus`, `.flac`, `.webm`, `.mp4`, `.mov`, `.aac`). Automatic 16 kHz mono normalization with chunked streaming upload and immediate progress feedback.
- **Multi-Engine Local ASR**: Choose **FunASR** (`paraformer-zh` + `fsmn-vad` + `ct-punc` + `cam++` for Mandarin + voiceprints), **`faster-whisper`** (Linux/CUDA/CPU multilingual), or **`mlx-whisper`** (Apple Silicon native acceleration) behind a unified `ASRPort`.
- **Universal `.ics` & CalDAV Calendar Priors**: Import any standard RFC 5545 `.ics` file (Google Calendar, Apple Calendar, Outlook, Nextcloud) or sync read-only CalDAV feeds via `wenjun priors sync-ics` or the Web UI top bar — zero proprietary chat-app lock-in.
- **Continuous Speaker Identity & Active Learning**: Persistent 2D UMAP voiceprint map + HDBSCAN clustering + **2-minute high-leverage calibration queue** so confirming one voice unlocks dozens of segments across days.
- **Clickable `#play=seg_xxx` Audio Provenance**: Every transcript quote, MCP search hit, and Obsidian note link anchors directly back to the exact spoken utterance in the local audio player.
- **Native Zero-Dependency MCP Server (`wenjun-mcp`)**: Connect Claude Code, Cursor, Antigravity, or Codex directly to 14 structured local tools (`v2c_search_speech`, `v2c_get_meeting_context_pack`, `v2c_person_evidence`, `v2c_calibration_queue`, `v2c_submit_obsidian_proposal`, etc.).
- **Human-in-the-Loop Obsidian Deposit Gate**: AI agents never write directly to your knowledge vault. Proposals are staged with unified diffs and optional isolated `vault_lint.py` dry-runs for explicit human sign-off.
- **Signed Memory Chain**: Confirmed personal memory events are signed locally with an Ed25519 key (`0600`) bound to your `did:key` identity.

---

## License & Commercial Use Boundary

WenJun is **Source-Available** under the **[PolyForm Noncommercial License 1.0.0](LICENSE)** (`PolyForm-Noncommercial-1.0.0`):

| Usage Scenario | Permitted Under Free License? |
| --- | --- |
| Personal daily recording, voiceprint indexing, personal Obsidian vault | Yes |
| Academic research, coursework, personal open study & modification | Yes |
| Non-profit internal noncommercial use (per [LICENSE](LICENSE)) | Yes |
| For-profit company / enterprise internal deployment | **No — [Commercial License Required](COMMERCIAL_LICENSE.md)** |
| Hosted SaaS, managed API, multi-tenant service | **No — [Commercial License Required](COMMERCIAL_LICENSE.md)** |
| Hardware OEM bundling / commercial resale / paid client integration | **No — [Commercial License Required](COMMERCIAL_LICENSE.md)** |

Third-party libraries and pretrained model weights retain their own respective licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for the complete dependency audit (including why GPL-compiled `imageio-ffmpeg` is excluded from default installs in favor of system `ffmpeg`).

---

## Architecture

WenJun uses a **ports-and-adapters** design (`src/personal_context_node/core/ports/` + `adapters/`) so domain logic stays decoupled from any specific ASR engine, LLM provider, calendar source, or OS scheduler.

```text
Audio Input (Browser Drag-and-Drop / 11 Audio & Video Formats / Watch Folder / USB Recorder)
   │  ingest (chunked streaming + ffmpeg normalization + sha256 evidence ledger)
   ▼
audio_files ─▶ VAD ─▶ Local ASR (FunASR / faster-whisper / mlx-whisper) ─▶ CAM++ Voiceprints & Emotion
                                                 │
   Calendar Priors (.ics / CalDAV) ──────────────┤
                                                 ▼
                 ┌───────────────────────────────┴───────────────────────────────┐
                 ▼                                                               ▼
   Active-Learning Identity Calibration                          Logical Meetings & FTS5 Search
   (UMAP Map + 2-min Calibration Queue)                          (#play=seg_xxx Audio Provenance)
                 │                                                               │
                 └───────────────────────────────┬───────────────────────────────┘
                                                 ▼
                       Native Stdio MCP Server (14 tools) & Executive Web Studio
                                                 │
                                  Human Diff + Lint Approval Gate
                                                 ▼
                         Obsidian Knowledge Vault & Verified Archive (NAS)
```

---

## 60-Second Offline Quick Start (Zero Hardware Needed)

Requirements: **Python 3.11+**, **[uv](https://docs.astral.sh/uv/)**, and **Node.js 18+** (for the Web UI). For non-WAV formats (`.m4a`, `.mp3`, `.ogg`, `.mp4`, etc.), install system `ffmpeg` (`brew install ffmpeg` / `apt install ffmpeg`).

```bash
# 1. Clone and install core dependencies
git clone https://github.com/PaulOctopusZLWB/wenjun.git
cd wenjun
uv sync

# 2. Check version & license notice
uv run wenjun version

# 3. Run the self-contained offline demo (generates synthetic WAV, DB, config, and demo vault)
uv run wenjun demo

# 4. Launch the local Web Control Panel on http://127.0.0.1:8765/app/
./scripts/start-web.sh .tmp/wenjun-demo/demo.toml
```

---

## Production Local Setup (Multi-Engine ASR & Calendar Priors)

### Option A: FunASR (Mandarin + CAM++ Voiceprints + Diarization)

Models download once into `~/.cache/modelscope/` and run completely offline afterward.

```bash
uv sync --extra funasr
cp config/local.example.toml config/local.toml
uv run wenjun init --data-dir data --obsidian-vault ~/Documents/WenJun/PersonalContext
uv run wenjun doctor --config config/local.toml
./scripts/start-web.sh config/local.toml
```

### Option B: Multilingual Whisper (`faster-whisper` / Apple Silicon `mlx-whisper`)

Ideal for English, Japanese, or mixed-language workflows without FunASR:

```bash
# Linux / CUDA / CPU:
uv sync --extra whisper
# Or on Apple Silicon macOS (native MLX acceleration):
uv sync --extra mlx-whisper

cp config/whisper.example.toml config/local.toml
# Set [asr].backend = "faster_whisper" or "mlx_whisper" (or "whisper" for auto-detect)
./scripts/start-web.sh config/local.toml
```

### Universal Calendar Priors (`.ics` / CalDAV)

Import standard `.ics` files directly from the Web Studio top bar (**Import Calendar**), or configure local `.ics` paths / CalDAV URLs in `config/local.toml` under `[priors]`:

```bash
uv run wenjun priors sync-ics --config config/local.toml --path ~/Downloads/calendar.ics
```

---

## Native MCP Integration (Claude Code / Cursor / Antigravity / Codex)

WenJun ships a zero-dependency JSON-RPC 2.0 stdio MCP server exposing 14 read/stage tools. Copy the exact snippet directly from **Settings → Local MCP Server** in the Web Studio, or configure manually:

```json
{
  "mcpServers": {
    "wenjun-context": {
      "command": "/abs/path/to/wenjun/.venv/bin/python",
      "args": [
        "-m",
        "personal_context_node.mcp_server",
        "--config",
        "/abs/path/to/wenjun/config/local.toml"
      ]
    }
  }
}
```

Key MCP tools include:
- `v2c_context_coverage`, `v2c_list_meetings`, `v2c_get_meeting_context_pack`
- `v2c_search_speech`, `v2c_locate_segment`, `v2c_person_evidence`
- `v2c_calibration_queue`, `v2c_obsidian_glossary`
- `v2c_submit_obsidian_proposal`, `v2c_list_proposals`
- `v2c_person_registry_audit`, `v2c_person_update_role`, `v2c_person_sync_propose`, `v2c_relationship_signals`

---

## Docker Deployment (Linux / Self-Hosted)

```bash
mkdir -p runtime/{input,data,obsidian,archive}
docker compose up -d --build
curl --fail http://127.0.0.1:8765/api/health
```

`compose.yaml` deliberately binds only to `127.0.0.1` because WenJun has no built-in HTTP login layer. Access remotely over an SSH tunnel (`ssh -N -L 8765:127.0.0.1:8765 user@host`) or Tailscale.

To build with FunASR enabled:

```bash
PCN_INSTALL_FUNASR=true docker compose build personal-context-node
PCN_INSTALL_FUNASR=true docker compose run --rm personal-context-node doctor --config config/funasr.example.toml
```

---

## Development & Testing

```bash
# Backend test suite (1100+ tests including upload, Whisper, ICS, license & sanitization checks)
uv run pytest -q

# Frontend test suite & production bundle
cd web && npm ci && npm test && npm run build
```

See [CONTRIBUTING.md](CONTRIBUTING.md), [CLA.md](CLA.md), [SECURITY.md](SECURITY.md), and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) before opening a pull request.
