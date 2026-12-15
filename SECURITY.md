# Security & Privacy Policy — WenJun (闻君)

## Local-First Privacy Architecture

WenJun is built around strict local-first data boundaries:

- **Raw audio never leaves your machine**: Recordings, VAD splits, ASR transcripts, voiceprint embeddings, and SQLite databases remain exclusively on local disk.
- **Text-only optional LLM boundary**: Optional LLM adapters receive text payloads only; raw audio paths are stripped before any external API call.
- **Localhost binding by default**: The Web Control Panel binds to `127.0.0.1` only. Because WenJun does not currently bundle HTTP authentication, **do not expose port 8765 directly to `0.0.0.0` or the public internet**; use SSH tunneling, Tailscale, or an authenticating reverse proxy if accessing remotely.
- **Ed25519 local signing**: Confirmed memory events are signed with a local Ed25519 private key stored with `0600` permissions (`data/keys/pcn_ed25519.key`). Keep your key directory backed up and excluded from version control.
- **Human-in-the-loop vault writes**: External AI agents connected via MCP cannot write directly to your Obsidian knowledge vault; proposals are staged, diffed, optionally linted, and written only after explicit human approval.

## Reporting a Vulnerability

If you discover a security issue (such as path traversal, unsafe subprocess execution, secret leakage, or cross-origin bypass):

1. **Do not** open a public issue with exploit details.
2. Use GitHub's **Private Vulnerability Reporting** ("Report a vulnerability" under the repository's **Security** tab) on [PaulOctopusZLWB/wenjun](https://github.com/PaulOctopusZLWB/wenjun/security).
3. Include reproduction steps, affected version/commit, and impact assessment. We aim to acknowledge reports within 72 hours.
