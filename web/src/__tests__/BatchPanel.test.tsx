// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { BatchPanel } from "../features/batch/BatchPanel";

const session = { session_id: "s", date: "2026-09-20", started_at: "2026-09-20T15:00:00", status: "anonymous_pending", segment_count: 1, speech_ms: 3000, anonymous_groups: 1, issues: [{ type: "anonymous_speaker" }] };
const state = { inventory: { total: 3, finalized: 2, unprocessed: 0 }, counts: { anonymous_pending: 1 }, sessions: [session], latest: { status: "completed", error: null, progress: { phase: "completed", done: 1, total: 1 }, result: { anonymous_groups: [] } } };
afterEach(() => vi.unstubAllGlobals());

describe("BatchPanel", () => {
  it("uses persistent anonymous labels and displays regrouping uncertainty", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ...state,
      anonymous_inventory: [{ group_id: "new-group", entity_id: "same-voice", display_label: "匿名声源 042",
        session_count: 2, speech_ms: 40000, voices: [], requires_regrouping_review: true }],
    }), { status: 200 })));
    render(<BatchPanel />);
    await userEvent.click(await screen.findByText(/匿名声音集中查看/));
    expect(screen.getByText("匿名声源 042")).toBeInTheDocument();
    expect(screen.getByText("分组发生合并，尚不能视为同一个人。")).toBeInTheDocument();
  });
  it("keeps anonymous results readable without claiming a finalized identity", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => new Response(JSON.stringify(url.includes("/sessions/") ? { status: "anonymous_pending", segments: [{ segment_id: "seg", speaker: "自动候选·Alice", time: "2026-09-20T15:00:00", text: "完整原文仍然保留", audio_url: "/api/audio/segments/seg", identity_status: "candidate" }] } : state), { status: 200 })));
    render(<BatchPanel />);
    await userEvent.click(await screen.findByRole("button", { name: /2026-09-20/ }));
    expect(await screen.findByText("完整原文仍然保留")).toBeInTheDocument();
    expect(screen.getByText("自动候选·Alice")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "下载原文" })).toHaveAttribute("href", "/api/batch/sessions/s?format=md");
  });

  it("submits one batch request and displays server failures", async () => {
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => init?.method === "POST"
      ? new Response(JSON.stringify({ detail: "录音导入仍在运行" }), { status: 409 })
      : new Response(JSON.stringify(state), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    render(<BatchPanel />);
    await userEvent.click(await screen.findByRole("button", { name: "整理全部待处理对话" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("录音导入仍在运行"));
    expect(fetchMock.mock.calls.filter(c => c[1]?.method === "POST")).toHaveLength(1);
  });
});
