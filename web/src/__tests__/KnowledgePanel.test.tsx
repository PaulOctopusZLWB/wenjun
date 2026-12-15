// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { KnowledgePanel } from "../features/batch/KnowledgePanel";

const state = {
  counts: { referenced_unverified: 48, needs_reconstruction: 32, excluded: 3 },
  sessions: [{ session_id: "s", date_key: "2026-09-14", started_at: "2026-09-14T10:00:00", state: "needs_reconstruction" }],
  current_jobs: [{ job_id: "j", session_id: "s", status: "needs_revision", error: null }],
};
afterEach(() => vi.unstubAllGlobals());

describe("KnowledgePanel", () => {
  it("does not present a published subset as a completed meeting", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ...state,
      counts: { partially_published: 1 },
      sessions: [{ ...state.sessions[0], state: "partially_published" }],
      current_jobs: [{ ...state.current_jobs[0], status: "published" }],
    }), { status: 200 })));
    render(<KnowledgePanel />);
    expect(await screen.findByText("部分范围已归档：1 场；其余内容仍待处理。")).toBeInTheDocument();
    await userEvent.click(screen.getByText("查看全部会话的知识处理状态"));
    expect(screen.getByText("部分已归档 · 仍有未处理内容")).toBeInTheDocument();
    expect(screen.queryByText("已归档并核验")).not.toBeInTheDocument();
  });
  it("shows stopped automatic inventory without claiming it is retrying", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ ...state,
      inventory_worker: { enabled: true, running: false, last_error: "configuration missing", last_result: null },
    }), { status: 200 })));
    render(<KnowledgePanel />);
    expect(await screen.findByText("自动核对已停止，请检查处理状态。")).toBeInTheDocument();
    expect(screen.queryByText("正在自动跟踪会话与身份变更。")).not.toBeInTheDocument();
  });
  it("shows review findings without presenting the draft as archived", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => new Response(JSON.stringify(url.endsWith("/status") ? state : {
      status: "needs_revision", error: null, result: {
        proposal: { title: "设备健康讨论", parts: [{ title: "生产化", claims: [{ kind: "observation", text: "封装尚未完成" }] }] },
        review: { overall_reason: "存在遗漏", missing_topics: [{ text: "需要补充生产化缺口" }] },
      },
    }), { status: 200 })));
    render(<KnowledgePanel />);
    expect(await screen.findByText("48")).toBeInTheDocument();
    await userEvent.click(screen.getByText("查看全部会话的知识处理状态"));
    await userEvent.click(screen.getByRole("button", { name: /查看 2026-09-14/ }));
    expect(await screen.findByText("设备健康讨论")).toBeInTheDocument();
    expect(screen.getByText(/尚未完成知识归档/)).toBeInTheDocument();
    expect(screen.getByText("待补齐：需要补充生产化缺口")).toBeInTheDocument();
  });

  it("reports API failure rather than inventing zero coverage", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("offline", { status: 503 })));
    render(<KnowledgePanel />);
    expect(await screen.findByRole("alert")).toHaveTextContent("503");
    expect(screen.queryByText("明确排除")).not.toBeInTheDocument();
  });

  it("distinguishes verified publication from unfinished drafts", async () => {
    const published = { ...state, counts: { published: 1 }, current_jobs: [{ ...state.current_jobs[0], status: "published" }] };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => new Response(JSON.stringify(url.endsWith("/status") ? published : {
      status: "published", error: null, result: { proposal: { title: "已归档会议", parts: [], unresolved_questions: ["金额待核"] } },
    }), { status: 200 })));
    render(<KnowledgePanel />);
    expect(await screen.findByText("已核验知识归档：1 场。")).toBeInTheDocument();
    await userEvent.click(screen.getByText("查看全部会话的知识处理状态"));
    await userEvent.click(screen.getByRole("button", { name: /查看 2026-09-14/ }));
    expect(await screen.findByText("已归档会议")).toBeInTheDocument();
    expect(screen.queryByText(/尚未完成知识归档/)).not.toBeInTheDocument();
    expect(screen.getByText("未决问题与待核证据")).toBeInTheDocument();
  });
});
