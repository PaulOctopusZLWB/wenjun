// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AudioDock } from "../components/AudioDock";
import { BatchPanel } from "../features/batch/BatchPanel";
import { MeetingInboxPanel } from "../features/inbox/MeetingInboxPanel";
import { __resetAudioForTests, useSegmentAudio } from "../hooks/useSegmentAudio";

afterEach(() => {
  __resetAudioForTests();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Context Studio v2 flagship features", () => {
  it("AudioDock surfaces active speaker/text, switches playback rate, and hides on stop", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(new Blob([new Uint8Array([1, 2, 3])]), { status: 200 })
    );
    function Harness() {
      const audio = useSegmentAudio();
      return (
        <>
          <button
            type="button"
            onClick={() => void audio.play("seg_1", { speaker: "张工", text: "今天评审架构方案", timestamp: "10:15" })}
          >
            播放
          </button>
          <AudioDock />
        </>
      );
    }

    render(<Harness />);
    expect(screen.queryByRole("region", { name: "正在播放音频" })).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "播放" }));
    const dock = await screen.findByRole("region", { name: "正在播放音频" });
    expect(dock).toHaveTextContent("张工");
    expect(dock).toHaveTextContent("今天评审架构方案");

    await userEvent.click(screen.getByRole("button", { name: "1.5×" }));
    expect(screen.getByRole("button", { name: "1.5×" })).toHaveAttribute("aria-pressed", "true");

    await act(async () => {
      await userEvent.click(screen.getByRole("button", { name: "停止播放" }));
    });
    expect(screen.queryByRole("region", { name: "正在播放音频" })).not.toBeInTheDocument();
  });

  it("MeetingInboxPanel updates context route, applies DingTalk prior title, previews Context Pack, and splits inline", async () => {
    const calls: Array<{ url: string; method: string; body: unknown }> = [];
    let detail = {
      meeting_id: "m1",
      title: "10:00 会议",
      state: "accepted",
      virtual: false,
      revision: "rev1",
      started_at: "2026-11-20T10:00:00+08:00",
      ended_at: "2026-11-20T10:40:00+08:00",
      segment_count: 2,
      context_route: "unreviewed",
      context_note: "",
      knowledge_state: "needs_reconstruction",
      dingtalk_priors: [
        {
          prior_id: "dt_1",
          source: "dingtalk_calendar",
          title: "Atlas 2.5 架构评审",
          started_at: "2026-11-20T10:00:00+08:00",
          ended_at: "2026-11-20T11:00:00+08:00",
          overlap_minutes: 40,
          attendees: [{ name: "Paul", person_id: "p1" }],
          matched_person_ids: ["p1"],
        },
      ],
      parts: [
        {
          session_id: "s1",
          audio_file_id: "a1",
          first_segment_id: "seg1",
          last_segment_id: "seg2",
          started_at: "2026-11-20T10:00:00+08:00",
          ended_at: "2026-11-20T10:40:00+08:00",
          segment_count: 2,
          segment_ids: ["seg1", "seg2"],
        },
      ],
      segments: [
        {
          segment_id: "seg1",
          session_id: "s1",
          audio_file_id: "a1",
          absolute_start_at: "2026-11-20T10:00:00+08:00",
          absolute_end_at: "2026-11-20T10:00:05+08:00",
          text: "第一场主题讨论",
          person_id: "p1",
          person_type: "self",
          override_source: "manual",
          speaker_display: "Paul",
          meeting_identity: "confirmed",
          identity_status: "confirmed",
          unknown_accepted: false,
          audio_url: "/api/audio/segments/seg1",
        },
        {
          segment_id: "seg2",
          session_id: "s1",
          audio_file_id: "a1",
          absolute_start_at: "2026-11-20T10:25:00+08:00",
          absolute_end_at: "2026-11-20T10:25:05+08:00",
          text: "现在切到第二场会议",
          person_id: "p1",
          person_type: "self",
          override_source: "manual",
          speaker_display: "Paul",
          meeting_identity: "confirmed",
          identity_status: "confirmed",
          unknown_accepted: false,
          audio_url: "/api/audio/segments/seg2",
        },
      ],
      participants: [{ person_id: "p1", display_name: "Paul", status: "present", source: "manual" }],
      candidates: [],
      unknown_candidates: [],
      needs_scope_review: false,
      can_confirm_scope: true,
      legacy_exports: [],
      gate: { present_count: 1, unresolved_candidate_count: 0, unknown_segment_count: 0 },
      can_finalize: true,
      finalized: null,
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        calls.push({ url, method, body });
        if (url.startsWith("/api/meetings?")) {
          return new Response(
            JSON.stringify({
              meetings: [
                {
                  meeting_id: "m1",
                  title: detail.title,
                  state: "accepted",
                  date_key: "2026-11-20",
                  started_at: detail.started_at,
                  ended_at: detail.ended_at,
                  segment_count: detail.segment_count,
                  recording_count: 1,
                  parts: detail.parts,
                  finalized: null,
                  legacy_finalized: false,
                  virtual: false,
                  context_route: detail.context_route,
                },
              ],
            })
          );
        }
        if (url === "/api/meetings/m1" && method === "PATCH") {
          detail = { ...detail, ...(body as Partial<typeof detail>) };
          return new Response(JSON.stringify(detail));
        }
        if (url === "/api/meetings/m1/split" && method === "POST") {
          detail = { ...detail, revision: "rev2", segment_count: 1, segments: [detail.segments[0]] };
          return new Response(JSON.stringify({ meeting: detail, new_meeting_id: "m2" }));
        }
        if (url === "/api/context/meetings/m1/pack") {
          return new Response(
            JSON.stringify({
              schema_version: "pcn_context_pack.v2",
              exported_at: "2026-11-20T11:00:00Z",
              meeting: {
                meeting_id: "m1",
                title: detail.title,
                state: "accepted",
                context_route: detail.context_route,
                context_note: "",
                started_at: detail.started_at,
                ended_at: detail.ended_at,
                session_ids: ["s1"],
                segment_count: 2,
                verified_segment_count: 2,
                anonymous_segment_count: 0,
                confirmed_participants: ["Paul"],
                existing_knowledge_notes: [],
                finalized: null,
              },
              dingtalk_priors: detail.dingtalk_priors,
              speaker_distribution: { Paul: 2 },
              identity_contract: "仅实名轮次可写入人物卡",
              turns: [],
            })
          );
        }
        if (url === "/api/meetings/m1") return new Response(JSON.stringify(detail));
        if (url === "/api/persons") return new Response(JSON.stringify({ persons: [] }));
        return new Response(JSON.stringify({}));
      })
    );

    const onOpenWorkbench = vi.fn();
    render(<MeetingInboxPanel push={vi.fn()} onOpenWorkbench={onOpenWorkbench} />);

    // DingTalk prior card renders and applies title in one click
    await userEvent.click(await screen.findByRole("button", { name: "套用日程标题" }));
    await waitFor(() =>
      expect(calls.find((c) => c.url === "/api/meetings/m1" && c.method === "PATCH")?.body).toEqual({
        title: "Atlas 2.5 架构评审",
      })
    );

    // Context route pill updates route via PATCH
    await userEvent.click(screen.getByRole("button", { name: "内部研发" }));
    await waitFor(() =>
      expect(
        calls.some(
          (c) =>
            c.url === "/api/meetings/m1" &&
            c.method === "PATCH" &&
            (c.body as { context_route?: string })?.context_route === "work_internal"
        )
      ).toBe(true)
    );

    // Antigravity Context Pack drawer fetches & displays schema_version
    await userEvent.click(screen.getByRole("button", { name: "Antigravity 上下文包" }));
    expect(await screen.findByText("pcn_context_pack.v2")).toBeInTheDocument();

    // Jump to Voiceprint Map button wires onOpenWorkbench
    await userEvent.click(screen.getByRole("button", { name: /声纹星图定位/ }));
    expect(onOpenWorkbench).toHaveBeenCalledWith("s1");

    // Inline split calls POST /api/meetings/m1/split on second segment
    await userEvent.click(screen.getByText(/浏览整场原文与录音/));
    await userEvent.click(await screen.findByRole("button", { name: "从此拆分" }));
    await waitFor(() =>
      expect(calls.find((c) => c.url === "/api/meetings/m1/split")?.body).toEqual({
        segment_id: "seg2",
        expected_revision: "rev1",
      })
    );
  });

  it("BatchPanel resolves a cross-meeting anonymous voice entity directly", async () => {
    const calls: Array<{ url: string; method: string; body: unknown }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        calls.push({ url, method, body });
        if (url === "/api/batch/status") {
          return new Response(
            JSON.stringify({
              inventory: { total: 2, finalized: 1, unprocessed: 0 },
              counts: { anonymous_pending: 1 },
              sessions: [],
              latest: null,
              anonymous_inventory: [
                {
                  group_id: "g1",
                  entity_id: "anon_ent_1",
                  display_label: "匿名声源 007",
                  session_count: 3,
                  speech_ms: 45000,
                  voices: [{ voice_id: "v1", date: "2026-11-19", anchors: ["seg9"], candidate_name: null, score: 0, session_id: "s9" }],
                },
              ],
            })
          );
        }
        if (url === "/api/persons") return new Response(JSON.stringify({ persons: [] }));
        if (url === "/api/knowledge/status") {
          return new Response(JSON.stringify({ counts: {}, sessions: [], current_jobs: [] }));
        }
        if (url === "/api/context/anonymous-voices/anon_ent_1/resolve" && method === "POST") {
          return new Response(
            JSON.stringify({
              entity_id: "anon_ent_1",
              action: "new_person",
              state: "resolved",
              person_id: "p_new",
              display_name: "陈总监",
              labeled_segments: 18,
              skipped_protected_segments: 0,
              affected_session_ids: ["s1", "s2", "s3"],
            })
          );
        }
        return new Response(JSON.stringify({}));
      })
    );

    const push = vi.fn();
    render(<BatchPanel push={push} />);
    const input = await screen.findByLabelText("匿名声源 007 新人物姓名");
    await userEvent.type(input, "陈总监");
    await userEvent.click(screen.getByRole("button", { name: "创建并命名" }));
    await waitFor(() =>
      expect(calls.find((c) => c.url === "/api/context/anonymous-voices/anon_ent_1/resolve")?.body).toEqual({
        action: "new_person",
        display_name: "陈总监",
      })
    );
    expect(push).toHaveBeenCalledWith("匿名声源 007 处理完成", expect.stringContaining("18 段"), "success");
  });
});
