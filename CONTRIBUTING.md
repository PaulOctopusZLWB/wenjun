# Contributing to WenJun (闻君)

Welcome! We welcome bug fixes, new adapters (ASR / LLM / Calendar Priors / Vault Bridges), documentation improvements, and cross-platform enhancements.

## Before You Submit

1. Read [LICENSE](LICENSE), [COMMERCIAL_LICENSE.md](COMMERCIAL_LICENSE.md), and [CLA.md](CLA.md).
2. Check dependency licenses before adding any new package:
   - Core runtime dependencies must be permissive (**MIT / BSD / Apache-2.0 / ISC**).
   - Do **not** add GPL or AGPL packages to default dependencies or Docker builds.
   - Update [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) when adding or changing dependencies.
3. Add `SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0` at the top of every new source file.
4. Keep personal paths (`/Users/...`), credentials, private audio, and company-specific workflows strictly out of the repository.

## Local Development Setup

```bash
# 1. Install Python dependencies (with dev test tools)
uv sync

# 2. Run backend tests
uv run pytest -q

# 3. Install & test the Web Control Panel
cd web
npm install
npm test
npm run build
```

## Architecture & Extension Points

WenJun follows a **ports-and-adapters** design under `src/personal_context_node/`:

- `core/ports/`: Domain interfaces (`ASRPort`, `VADPort`, `LLMPort`, `ArchivePort`, `FileImportPort`, `ObsidianPort`, `KnowledgeAgentPort`, `SignaturePort`).
- `adapters/`: Pluggable implementations for each port.
- `web/`: FastAPI control panel backend + SSE status streaming.
- `mcp_server.py`: Zero-dependency stdio JSON-RPC 2.0 MCP server.

When adding a new backend (e.g., `faster-whisper`, `mlx-whisper`, CalDAV calendar prior, or a new knowledge vault bridge), implement the corresponding port with unit tests using offline mocks/fixtures so CI remains fast and deterministic.

## Pull Request Checklist

- [ ] Backend tests pass (`uv run pytest -q`)
- [ ] Frontend tests and build pass (`cd web && npm test && npm run build`)
- [ ] Compliance & sanitization test passes (`uv run pytest -q tests/test_license_and_sanitization.py`)
- [ ] New files include the SPDX license header
- [ ] Documentation and `THIRD_PARTY_NOTICES.md` updated if needed
