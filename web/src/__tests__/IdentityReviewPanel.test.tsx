// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { IdentityReviewPanel } from "../features/speakers/IdentityReviewPanel";

function mockFetch() {
  const calls: Array<{ url: string; body?: unknown }> = [];
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (url === "/api/sessions/ses_1/identity-review") {
      return new Response(JSON.stringify({
        session_id: "ses_1",
        can_summarize: false,
        participants: [{ person_id: "per_a", display_name: "Alice", status: "present" }],
        candidates: [{ person_id: "per_b", display_name: "Bob", status: "suggested", segment_count: 2, safe_label: "未确认说话人_1", sample_text: "hello", segment_ids: ["seg_1"] }],
        new_person_candidates: [],
        negative_feedback_count: 0
      }), { status: 200 });
    }
    if (url === "/api/identity/not-person") return new Response(JSON.stringify({ recorded: 1 }), { status: 200 });
    if (url === "/api/sessions/ses_1/participants") return new Response(JSON.stringify({ person_id: "per_b", status: "present" }), { status: 200 });
    return new Response(JSON.stringify({}), { status: 200 });
  });
  return calls;
}

describe("IdentityReviewPanel", () => {
  it("exposes unknown voices for labeling and does not claim the queue is clear", async () => {
    const openLabel = vi.fn(); const openInbox = vi.fn();
    vi.stubGlobal("fetch", async () => new Response(JSON.stringify({
      session_id: "ses_1", can_summarize: false, can_finalize: false,
      gate: { present_count: 0, unresolved_candidate_count: 1 },
      participants: [], candidates: [], negative_feedback_count: 0,
      new_person_candidates: [{ safe_label: "声音A", status: "unknown", segment_count: 12, segment_ids: ["seg_1"] }]
    }), { status: 200 }));
    render(<IdentityReviewPanel sessionId="ses_1" onChanged={vi.fn()} push={vi.fn()} onOpenLabelSegments={openLabel} onOpenInbox={openInbox} />);
    expect(await screen.findByText("未知声音 1")).toBeInTheDocument();
    expect(screen.queryByText(/没有待确认候选/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "定稿并导出当前段" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "试听并补标" }));
    await userEvent.click(screen.getByRole("button", { name: "去收件箱处理剩余声音" }));
    expect(openLabel).toHaveBeenCalledOnce();
    expect(openInbox).toHaveBeenCalledOnce();
  });

  it("finalizes only the currently inspected segment when its gate is open", async () => {
    const finalize = vi.fn();
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === "/api/sessions/ses_1/finalize") {
        finalize(init); return new Response(JSON.stringify({ segment_count: 12 }), { status: 200 });
      }
      return new Response(JSON.stringify({ session_id: "ses_1", can_summarize: true, can_finalize: true,
        participants: [], candidates: [], new_person_candidates: [], negative_feedback_count: 0 }), { status: 200 });
    });
    const onChanged = vi.fn();
    render(<IdentityReviewPanel sessionId="ses_1" onChanged={onChanged} push={vi.fn()} />);
    await userEvent.click(await screen.findByRole("button", { name: "定稿并导出当前段" }));
    await waitFor(() => expect(finalize).toHaveBeenCalledOnce());
    expect(finalize.mock.calls[0][0]).toMatchObject({ method: "POST" });
    expect(onChanged).toHaveBeenCalled();
  });
  it("reloads attendance after an external map label changes the refresh version", async () => {
    let status = "absent";
    vi.stubGlobal("fetch", async () => new Response(JSON.stringify({
      session_id: "ses_1", can_summarize: false,
      participants: [{ person_id: "per_a", display_name: "Alice", status }],
      candidates: [], new_person_candidates: [], negative_feedback_count: 0
    }), { status: 200 }));
    const onReviewChange = vi.fn();
    const props = { sessionId: "ses_1", onChanged: vi.fn(), onReviewChange, push: vi.fn() };
    const { rerender } = render(<IdentityReviewPanel {...props} refreshVersion={0} />);
    await waitFor(() => expect(onReviewChange).toHaveBeenLastCalledWith(expect.objectContaining({ participants: [expect.objectContaining({ status: "absent" })] })));
    status = "present";
    rerender(<IdentityReviewPanel {...props} refreshVersion={1} />);
    await waitFor(() => expect(onReviewChange).toHaveBeenLastCalledWith(expect.objectContaining({ participants: [expect.objectContaining({ status: "present" })] })));
  });

  it("shows participants and records not-person feedback", async () => {
    const calls = mockFetch();
    render(<IdentityReviewPanel sessionId="ses_1" onChanged={vi.fn()} push={vi.fn()} />);

    expect(await screen.findByText("本场参与人")).toBeInTheDocument();
    expect(screen.getByText("Alice")).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: /不是 Bob/ }));

    await waitFor(() => expect(calls.some((c) => c.url === "/api/identity/not-person")).toBe(true));
  });

  it("re-identify button runs the identify pass and reports the stats", async () => {
    const calls = mockFetch();
    const push = vi.fn();
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      if (url === "/api/sessions/ses_1/identify") {
        return new Response(JSON.stringify({
          session_id: "ses_1",
          excluded_absent: [],
          attributed: { assigned: 3, unassigned: 1, total: 4, per_person: {}, threshold: 0.5 },
          pruned: { pruned: { per_x: 2 }, total_segments: 4 },
          corrections_applied: 1,
          clusters: { clusters: 1, assigned: 4, unassigned: 0, scope_segments: 4 }
        }), { status: 200 });
      }
      if (url === "/api/sessions/ses_1/identity-review") {
        return new Response(JSON.stringify({
          session_id: "ses_1", can_summarize: false, participants: [], candidates: [],
          new_person_candidates: [], negative_feedback_count: 0
        }), { status: 200 });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });
    const onChanged = vi.fn();
    render(<IdentityReviewPanel sessionId="ses_1" onChanged={onChanged} push={push} />);

    await userEvent.click(await screen.findByRole("button", { name: "重新识别" }));

    await waitFor(() => expect(calls.some((c) => c.url === "/api/sessions/ses_1/identify")).toBe(true));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(push).toHaveBeenCalledWith("已重新识别本场", expect.stringMatching(/归属 3\/4.*剔除 2.*纠偏 1/));
  });

  it("absent verdict surfaces the cascade (cleared + re-identified) from the response", async () => {
    const push = vi.fn();
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/sessions/ses_1/identity-review") {
        return new Response(JSON.stringify({
          session_id: "ses_1",
          can_summarize: false,
          participants: [],
          candidates: [{ person_id: "per_b", display_name: "Bob", status: "suggested", segment_count: 2, safe_label: "未确认说话人_1", sample_text: "hello", segment_ids: ["seg_1"] }],
          new_person_candidates: [],
          negative_feedback_count: 0
        }), { status: 200 });
      }
      if (url === "/api/sessions/ses_1/participants") {
        return new Response(JSON.stringify({
          person_id: "per_b", display_name: "Bob", status: "absent",
          cascade: { cascade: "absent", cleared: 5 }, summary_enqueued: false
        }), { status: 200 });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });
    render(<IdentityReviewPanel sessionId="ses_1" onChanged={vi.fn()} push={push} />);

    await userEvent.click(await screen.findByRole("button", { name: "本场没出现" }));

    await waitFor(() =>
      expect(push).toHaveBeenCalledWith("已排除 Bob", expect.stringMatching(/清除 5 段推断归属/))
    );
  });

  it("turns excluded candidates into a next-step summary path", async () => {
    const openSummary = vi.fn();
    vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/sessions/ses_1/identity-review") {
        return new Response(JSON.stringify({
          session_id: "ses_1",
          can_summarize: true,
          participants: [
            { person_id: "per_a", display_name: "Alice", status: "present" },
            { person_id: "per_b", display_name: "Bob", status: "absent" }
          ],
          candidates: [{ person_id: "per_b", display_name: "Bob", status: "excluded", segment_count: 2, safe_label: "未确认说话人_1", sample_text: "hello", segment_ids: ["seg_1"] }],
          new_person_candidates: [],
          negative_feedback_count: 0
        }), { status: 200 });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });

    render(<IdentityReviewPanel sessionId="ses_1" onChanged={vi.fn()} onOpenSummary={openSummary} push={vi.fn()} />);

    expect(await screen.findByText("身份足够，去总结")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /不是 Bob/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "去总结" }));
    expect(openSummary).toHaveBeenCalledTimes(1);
  });
});
