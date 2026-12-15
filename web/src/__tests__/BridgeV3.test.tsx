// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AudioDock } from "../components/AudioDock";
import { SettingsPanel } from "../components/SettingsPanel";
import { CalibrationSpotlight } from "../features/batch/CalibrationSpotlight";
import { ObsidianGatePanel } from "../features/batch/ObsidianGatePanel";
import { MeetingInboxPanel } from "../features/inbox/MeetingInboxPanel";
import * as audioHook from "../hooks/useSegmentAudio";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function stubClipboard() {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText },
  });
  return writeText;
}

describe("Context Studio v3 — Human ↔ AI ↔ Obsidian Bridge UI", () => {
  it("AudioDock copies Obsidian audio-anchor markdown link", async () => {
    const writeText = stubClipboard();
    vi.spyOn(audioHook, "useSegmentAudio").mockReturnValue({
      playing: "seg_anchor_01",
      meta: { speaker: "林溪", text: "统一工作流架构边界", timestamp: "14:20" },
      play: vi.fn().mockResolvedValue([]),
      stop: vi.fn(),
      leveling: true,
      setLeveling: vi.fn(),
      rate: 1,
      setRate: vi.fn(),
    });

    render(<AudioDock />);
    await userEvent.click(screen.getByRole("button", { name: "复制原声锚点" }));
    await waitFor(() =>
      expect(writeText).toHaveBeenCalledWith(expect.stringContaining("[🎧 14:20]("))
    );
    expect(writeText).toHaveBeenCalledWith(expect.stringContaining("/app/#play=seg_anchor_01)"));
  });

  it("CalibrationSpotlight confirms high-confidence voice with one click", async () => {
    const onResolved = vi.fn();
    const push = vi.fn();
    const calls: Array<{ url: string; method?: string; body?: unknown }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        calls.push({ url, method: init?.method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
        if (url.startsWith("/api/context/calibration-queue")) {
          return new Response(
            JSON.stringify({
              generated_at: "2026-11-20T18:00:00+08:00",
              total_unresolved_entities: 54,
              top_unlockable_segments: 1200,
              voice_items: [
                {
                  entity_id: "ent_004",
                  display_label: "匿名声源 004",
                  leverage_score: 98.5,
                  segment_count: 580,
                  session_count: 4,
                  speech_seconds: 1200,
                  dates: ["2026-11-18"],
                  tier: "high_confidence",
                  reason: "声纹高置信匹配 林溪 (0.71, margin 0.14)",
                  top_candidate_name: "林溪",
                  top_candidate_id: "p_ding",
                  top_score: 0.71,
                  top_margin: 0.14,
                  sample_segment_id: "seg_444",
                  sample_text: "我们把 SyncCore 作为唯一写出口。",
                  sample_timestamp: "10:15",
                  audio_deep_link: "http://127.0.0.1:8765/app/#play=seg_444",
                },
              ],
            }),
            { status: 200 }
          );
        }
        if (url === "/api/context/anonymous-voices/ent_004/resolve") {
          return new Response(
            JSON.stringify({
              entity_id: "ent_004",
              action: "known_person",
              person_id: "p_ding",
              display_name: "林溪",
              labeled_segments: 580,
              affected_session_ids: ["s1", "s2"],
            }),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 200 });
      })
    );

    render(<CalibrationSpotlight push={push} onResolved={onResolved} />);
    expect(await screen.findByText(/可解锁/)).toBeInTheDocument();
    expect(screen.getByText("匿名声源 004")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "确认是「林溪」" }));
    await waitFor(() =>
      expect(
        calls.find((c) => c.url === "/api/context/anonymous-voices/ent_004/resolve")
      ).toMatchObject({
        method: "POST",
        body: { action: "known_person", person_id: "p_ding" },
      })
    );
    expect(onResolved).toHaveBeenCalled();
  });

  it("ObsidianGatePanel blocks lint-error proposals and approves clean proposals", async () => {
    const onApproved = vi.fn();
    const push = vi.fn();
    const calls: Array<{ url: string; method?: string; body?: unknown }> = [];
    const proposals = [
      {
        proposal_id: "prop_bad",
        meeting_id: "m1",
        session_ids: ["s1"],
        title: "存在 Lint 错误的提案",
        summary: "缺少 frontmatter",
        submitted_by: "antigravity",
        status: "pending_review",
        diffs: [
          {
            path: "平台开发/bad.md",
            kind: "create",
            layer: "semantic",
            reason: "测试错误",
            added_lines: 3,
            removed_lines: 0,
            obsidian_uri: "obsidian://open?vault=KnowledgeVault&file=bad",
            diff: "@@ -0,0 +1,3 @@\n+# Bad Note",
            truncated: false,
          },
        ],
        lint: {
          available: true,
          errors: [{ path: "平台开发/bad.md", code: "MISSING_FRONTMATTER", message: "缺少 YAML frontmatter" }],
          warnings: [],
        },
        lint_error_count: 1,
        lint_warn_count: 0,
        feedback: "",
        receipt_id: null,
        created_at: "2026-11-20T18:00:00+08:00",
        updated_at: "2026-11-20T18:00:00+08:00",
        decided_at: null,
      },
      {
        proposal_id: "prop_ok",
        meeting_id: "m2",
        session_ids: ["s2"],
        title: "Atlas 2.5 架构评审沉淀",
        summary: "新增情景记录与语义更新",
        submitted_by: "antigravity",
        status: "pending_review",
        diffs: [
          {
            path: "进度汇报/2026-11-20-评审.md",
            kind: "create",
            layer: "episodic",
            reason: "沉淀会议纪要",
            added_lines: 8,
            removed_lines: 0,
            obsidian_uri: "obsidian://open?vault=KnowledgeVault&file=ok",
            diff: "@@ -0,0 +1,2 @@\n+---\n+description: ok",
            truncated: false,
          },
        ],
        lint: { available: true, errors: [], warnings: [] },
        lint_error_count: 0,
        lint_warn_count: 0,
        feedback: "",
        receipt_id: null,
        created_at: "2026-11-20T18:10:00+08:00",
        updated_at: "2026-11-20T18:10:00+08:00",
        decided_at: null,
      },
    ];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        calls.push({ url, method: init?.method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
        if (url === "/api/context/obsidian/proposals") {
          return new Response(JSON.stringify({ total: 2, pending: 2, proposals }), { status: 200 });
        }
        if (url === "/api/context/obsidian/proposals/prop_ok/approve") {
          return new Response(
            JSON.stringify({ ...proposals[1], status: "approved", receipt_id: "rcpt_999" }),
            { status: 200 }
          );
        }
        if (url === "/api/context/obsidian/proposals/prop_bad/reject") {
          return new Response(
            JSON.stringify({ ...proposals[0], status: "rejected", feedback: "补齐 frontmatter" }),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 200 });
      })
    );

    render(<ObsidianGatePanel push={push} onApproved={onApproved} />);
    expect(await screen.findByText("存在 Lint 错误的提案")).toBeInTheDocument();
    expect(screen.getByText(/缺少 YAML frontmatter/)).toBeInTheDocument();

    const approveBtns = screen.getAllByRole("button", { name: "批准写入 Obsidian 并登记回执" });
    expect(approveBtns[0]).toBeDisabled();
    expect(approveBtns[1]).not.toBeDisabled();

    await userEvent.click(approveBtns[1]);
    await waitFor(() =>
      expect(calls.find((c) => c.url === "/api/context/obsidian/proposals/prop_ok/approve")).toBeTruthy()
    );
    expect(onApproved).toHaveBeenCalled();

    await userEvent.type(screen.getByLabelText("存在 Lint 错误的提案 退回修改意见"), "补齐 frontmatter");
    const rejectBtns = screen.getAllByRole("button", { name: "退回修改" });
    await userEvent.click(rejectBtns[0]);
    await waitFor(() =>
      expect(calls.find((c) => c.url === "/api/context/obsidian/proposals/prop_bad/reject")?.body).toEqual({
        feedback: "补齐 frontmatter",
      })
    );
  });

  it("MeetingInboxPanel renders Obsidian 认知联结 card and focuses deep-linked segment", async () => {
    const writeText = stubClipboard();
    vi.spyOn(audioHook, "useSegmentAudio").mockReturnValue({
      playing: null,
      meta: null,
      play: vi.fn().mockResolvedValue([]),
      stop: vi.fn(),
      leveling: true,
      setLeveling: vi.fn(),
      rate: 1,
      setRate: vi.fn(),
    });

    const seg = {
      segment_id: "seg_focus_9",
      session_id: "s1",
      audio_file_id: "a1",
      absolute_start_at: "2026-11-19T14:20:00+08:00",
      absolute_end_at: "2026-11-19T14:20:05+08:00",
      text: "StudioUI 序列链不包含 LLM",
      person_id: "p1",
      person_type: "contact",
      override_source: "manual",
      speaker_display: "肖俊",
      meeting_identity: "confirmed",
      identity_status: "confirmed",
      unknown_accepted: false,
      audio_url: "/api/audio/segments/seg_focus_9",
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.startsWith("/api/meetings?")) {
          return new Response(
            JSON.stringify({
              meetings: [
                {
                  meeting_id: "m_obs",
                  title: "Atlas 2.5 StudioUI 评审",
                  state: "accepted",
                  date_key: "2026-11-19",
                  started_at: seg.absolute_start_at,
                  ended_at: seg.absolute_end_at,
                  segment_count: 1,
                  recording_count: 1,
                  parts: [
                    {
                      session_id: "s1",
                      audio_file_id: "a1",
                      first_segment_id: "seg_focus_9",
                      last_segment_id: "seg_focus_9",
                      started_at: seg.absolute_start_at,
                      ended_at: seg.absolute_end_at,
                      segment_count: 1,
                      segment_ids: ["seg_focus_9"],
                    },
                  ],
                  finalized: null,
                  legacy_finalized: false,
                  virtual: false,
                },
              ],
            }),
            { status: 200 }
          );
        }
        if (url === "/api/meetings/m_obs") {
          return new Response(
            JSON.stringify({
              meeting_id: "m_obs",
              title: "Atlas 2.5 StudioUI 评审",
              state: "accepted",
              virtual: false,
              revision: "r1",
              started_at: seg.absolute_start_at,
              ended_at: seg.absolute_end_at,
              segment_count: 1,
              parts: [
                {
                  session_id: "s1",
                  audio_file_id: "a1",
                  first_segment_id: "seg_focus_9",
                  last_segment_id: "seg_focus_9",
                  started_at: seg.absolute_start_at,
                  ended_at: seg.absolute_end_at,
                  segment_count: 1,
                  segment_ids: ["seg_focus_9"],
                },
              ],
              segments: [seg],
              participants: [{ person_id: "p1", display_name: "肖俊", status: "present", source: "manual" }],
              candidates: [],
              unknown_candidates: [],
              needs_scope_review: false,
              can_confirm_scope: true,
              gate: { present_count: 1, unresolved_candidate_count: 0, unknown_segment_count: 0 },
              can_finalize: true,
              finalized: null,
            }),
            { status: 200 }
          );
        }
        if (url === "/api/context/obsidian/meeting-context/m_obs") {
          return new Response(
            JSON.stringify({
              vault_configured: true,
              vault_name: "知识库",
              hot_md: {
                present: true,
                updated: "2026-11-20",
                obsidian_uri: "obsidian://open?vault=%E7%9F%A5%E8%AF%86%E5%BA%93&file=hot",
                matched_lines: ["Atlas 2.5 StudioUI 模块与工作流边界确认"],
              },
              participant_cards: [
                {
                  name: "肖俊",
                  relative_path: "人物模型/人物/肖俊.md",
                  obsidian_uri: "obsidian://open?vault=%E7%9F%A5%E8%AF%86%E5%BA%93&file=xiaojun",
                  description: "架构负责人",
                  updated: "2026-11-18",
                  aliases: [],
                },
              ],
              existing_notes: [],
              matched_hubs: [
                {
                  name: "StudioUI",
                  relative_path: "平台开发/主题入口/StudioUI.md",
                  obsidian_uri: "obsidian://open?vault=%E7%9F%A5%E8%AF%86%E5%BA%93&file=StudioUI",
                  description: "StudioUI 主题入口",
                  aliases: [],
                },
              ],
              asr_confusion_hints: {},
              agents_contract: "AGENTS.md",
            }),
            { status: 200 }
          );
        }
        if (url === "/api/persons") {
          return new Response(JSON.stringify({ persons: [] }), { status: 200 });
        }
        return new Response("{}", { status: 200 });
      })
    );

    const push = vi.fn();
    render(
      <MeetingInboxPanel push={push} focusMeetingId="m_obs" focusSegmentId="seg_focus_9" focusNonce={1} />
    );

    expect(await screen.findByLabelText("Obsidian 认知联结")).toBeInTheDocument();
    expect(screen.getByText(/Atlas 2\.5 StudioUI 模块与工作流边界确认/)).toBeInTheDocument();
    expect(screen.getByText(/◈ StudioUI/)).toBeInTheDocument();

    // Focused utterance is auto-expanded & highlighted
    const sentence = await screen.findByText("StudioUI 序列链不包含 LLM");
    expect(sentence.closest("li")).toHaveClass("is-focused-anchor");

    // Copy per-line anchor button works
    await userEvent.click(screen.getByRole("button", { name: /复制原声锚点/ }));
    await waitFor(() =>
      expect(writeText).toHaveBeenCalledWith(expect.stringContaining("#play=seg_focus_9)"))
    );
  });

  it("SettingsPanel displays Obsidian Glossary Feedback and copyable MCP config", async () => {
    const writeText = stubClipboard();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/api/settings") {
          return new Response(
            JSON.stringify({
              asr_mode: "diarize",
              asr_preset_spk_num: null,
              glm_model: "glm-5.1",
              glm_base_url: "https://open.bigmodel.cn/api/paas/v4",
              glm_thinking: true,
            }),
            { status: 200 }
          );
        }
        if (url === "/api/context/obsidian/glossary") {
          return new Response(
            JSON.stringify({
              vault_configured: true,
              vault_name: "知识库",
              topic_hubs: [
                {
                  name: "Data Hub",
                  relative_path: "平台开发/主题入口/Data Hub.md",
                  obsidian_uri: "obsidian://open?vault=x&file=Data%20Hub",
                  description: "数据中台",
                  aliases: [],
                },
              ],
              person_cards: [
                {
                  name: "林溪",
                  relative_path: "人物模型/人物/林溪.md",
                  obsidian_uri: "obsidian://open?vault=x&file=ding",
                  description: "研发",
                  aliases: [],
                },
              ],
              active_concepts: ["Atlas 2.5"],
              hotwords: ["SyncCore", "StudioUI", "Atlas 2.5"],
              asr_confusion_hints: { TPT: "PPT" },
            }),
            { status: 200 }
          );
        }
        if (url === "/api/context/mcp-config") {
          return new Response(
            JSON.stringify({
              server_name: "v2c-context",
              protocol_version: "2024-11-05",
              tool_count: 10,
              snippet: { mcpServers: { "v2c-context": { command: "/venv/bin/python", args: ["-m", "personal_context_node.mcp_server"] } } },
              cli_command: "/venv/bin/python -m personal_context_node.mcp_server",
            }),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 200 });
      })
    );

    render(<SettingsPanel />);
    expect(await screen.findByLabelText("Obsidian 领域词库反哺")).toBeInTheDocument();
    expect(screen.getByText(/SyncCore · StudioUI · Atlas 2\.5/)).toBeInTheDocument();
    expect(screen.getByLabelText("本地 MCP Server 接入指南")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "复制 MCP 配置" }));
    await waitFor(() =>
      expect(writeText).toHaveBeenCalledWith(expect.stringContaining('"v2c-context"'))
    );
  });
});
