# 闻君 · WenJun

> **「此时相望不相闻，愿逐月华流照君。」** — 张若虚《春江花月夜》
>
> *Local-first audio-to-context personal memory node: voiceprint identity, `#play=` audio provenance, native MCP server, and approval-gated Obsidian knowledge deposit.*

[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/License-PolyForm--Noncommercial--1.0.0-blue.svg)](LICENSE)
[![Commercial License](https://img.shields.io/badge/Commercial%20Use-Separate%20License%20Required-orange.svg)](COMMERCIAL_LICENSE.md)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)

English | [简体中文](README.zh-CN.md)

---

## Why WenJun (闻君)?

Most voice note tools upload raw recordings to the cloud and treat every meeting as an isolated transcript. **WenJun** treats your spoken world as a **local-first, verifiable personal context engine**:

- **100% Local Audio & Voiceprints**: Raw audio, VAD splits, ASR transcripts, 192-D CAM++ voiceprint embeddings, acoustic emotions, and SQLite databases never leave your device.
- **Continuous Speaker Identity & Active Learning**: Instead of guessing speakers from scratch on every file, WenJun builds a persistent voiceprint map (UMAP + HDBSCAN + cohort Z-score) and surfaces a **2-minute high-leverage calibration queue** so confirming one voice unlocks dozens of segments.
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
Audio Source (USB Recorder / Watch Folder / Local WAV & M4A)
   │  ingest (size + mtime + sha256 evidence ledger)
   ▼
audio_files ─▶ VAD ─▶ ASR + Diarization ─▶ CAM++ Voiceprints & Emotion
                                                 │
                 ┌───────────────────────────────┴───────────────────────────────┐
                 ▼                                                               ▼
   Active-Learning Identity Calibration                          Logical Meetings & FTS5 Search
   (UMAP Map + 2-min Calibration Queue)                          (#play=seg_xxx Audio Provenance)
                 │                                                               │
                 └───────────────────────────────┬───────────────────────────────┘
                                                 ▼
                       Native Stdio MCP Server (14 tools) & Local Web Studio
                                                 │
                                  Human Diff + Lint Approval Gate
                                                 ▼
                         Obsidian Knowledge Vault & Verified Archive (NAS)
```

---

## 60-Second Offline Quick Start (Zero Hardware Needed)

Requirements: **Python 3.11+**, **[uv](https://docs.astral.sh/uv/)**, and **Node.js 18+** (for the Web UI). For non-WAV formats (`.m4a`, etc.), install system `ffmpeg` (`brew install ffmpeg` / `apt install ffmpeg`).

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

## Production Local Setup (Real ASR & Voiceprint Diarization)

WenJun runs local inference via PyTorch + FunASR (`paraformer-zh` + `fsmn-vad` + `ct-punc` + `cam++`). Models download once into `~/.cache/modelscope/` and run offline afterward.

```bash
# 1. Install optional FunASR runtime
uv sync --extra funasr

# 2. Create your local config
cp config/local.example.toml config/local.toml
# Edit config/local.toml to set paths, ASR backend ("funasr_server", mode="diarize"),
# and optional [knowledge].vault / [obsidian].protected_vaults

# 3. Initialize workspace & verify environment
uv run wenjun init --data-dir data --obsidian-vault ~/Documents/WenJun/PersonalContext
uv run wenjun doctor --config config/local.toml

# 4. Start the local Web Studio (binds to 127.0.0.1 only)
./scripts/start-web.sh config/local.toml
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
# Backend test suite (1100+ tests including license & sanitization checks)
uv run pytest -q

# Frontend test suite & production bundle
cd web && npm ci && npm test && npm run build
```

See [CONTRIBUTING.md](CONTRIBUTING.md), [CLA.md](CLA.md), [SECURITY.md](SECURITY.md), and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) before opening a pull request.
