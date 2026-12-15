# Local Web Control Panel (控制室)

Localhost-only panel bound to `127.0.0.1`. It is a thin observer + one extra worker over the existing task queue — it does not replace the CLI, launchd automation, or Obsidian. The UI is all-Chinese ("控制室" / control room).

## Start

```bash
UV_CACHE_DIR=.tmp/uv-cache uv run pcn web --config config/local.toml
```

Dev frontend: `cd web && npm run dev` then open `http://127.0.0.1:5173`.
Built frontend (served by the backend under the `/app` mount): open `http://127.0.0.1:8765/app/`.

The built SPA references its assets as `/app/assets/...` (Vite `base: "/app/"`), so it only loads correctly under the `/app/` path — bookmark `http://127.0.0.1:8765/app/`.

## Run it as a background service (launchd)

The web panel ships as a long-running, kept-alive launchd user agent
(`com.personal-context-node.web`) so it loads at login and is restarted if it
exits — no `StartInterval`, it just stays up.

```bash
# 1. Generate the plist templates (writes build/launchd/com.personal-context-node.*.plist).
UV_CACHE_DIR=.tmp/uv-cache uv run pcn launchd-write-plists --config config/local.toml

# 2. Install into ~/Library/LaunchAgents and bootstrap with launchctl.
#    Without --execute this is a dry run that only prints the commands.
UV_CACHE_DIR=.tmp/uv-cache uv run pcn launchd-install --execute
```

Then bookmark `http://127.0.0.1:8765/app/`. To remove the agents:
`uv run pcn launchd-uninstall --execute`.

## Flow in the panel (control room)

The layout is a spine: **设备 → 导入 → 转写 → 审核 → 观点 → 发布** (pipeline rail
at the top). The header live indicator reads **运行中 / 空闲**.

1. **设备 (Devices)** — import is **device-first**. The device panel auto-refreshes
   and lists detected recorders (**已接入**) and known sources (**已知源**) as cards,
   each showing its label, path, and `N 个新录音`. Click **导入** on a card to import
   that source and enqueue `vad` tasks; the panel then starts the background worker.
   There is **no typed-path field** — you pick a discovered source card, never paste a path.
2. **任务 / 运行** — watch live task status (SSE) and the pipeline rail; the run
   inspector shows the worker state and task count. **停止** requests a cooperative
   stop between work units; **重试** re-runs a failed task.
3. **审核 (Transcript Review)** — navigate **日期 → 会话**, play a segment, then
   **接受 / 拒绝 / 存疑**, or correct a single segment's attribution via **改人**.
4. **发言人 (Speakers)** — **指派发言人** maps a speaker to a person (assigning two
   speakers to one person = merge), or **新建人物** adds a person inline.
5. **观点 (Viewpoint)** — read-only daily context summary + memory candidates.

## Gate mode badge

The run inspector shows the acceptance-gate state as a one-line badge:

- **仅消费已验收转写** — `require_accepted_transcripts = true`: only `accepted`
  transcript segments feed session summaries and daily context (human-in-the-loop).
- **消费全部转写** — gate off (the default): autonomous launchd runs are unchanged.

Set it under `[llm]` in `config/local.toml`.

## How it relates to the rest of the system

- Starting a run drives the *same* `process_once` loop as `pcn run-all` and launchd.
  Lease-based claiming makes the web worker safe to run alongside launchd.
- Run history and live task state come from the existing `job_runs` and `tasks`
  tables — there is no separate run table.

## Read-only viewpoint / Obsidian boundary

- The **观点** panel is **只读 (read-only)** in the control room: it shows the LLM
  session summary, daily context, and memory candidates, but cannot confirm them.
- Each candidate carries the pointer **确认/拒绝请在 Obsidian 完成** — the final
  confirm / reject / edit of memory candidates (`confirm_checked_candidates`) stays
  in Obsidian. A second HTTP mutation path would create a competing source of truth,
  so it is deliberately not exposed in the panel.

## Boundaries

- Audio and raw transcripts stay local.
- Obsidian remains the final knowledge surface and the candidate control surface.
- Speaker→person edits write the database through the same writer the markdown sync
  uses; the database is authoritative.
- The server binds `127.0.0.1` only (v1 does not allow other hosts).
