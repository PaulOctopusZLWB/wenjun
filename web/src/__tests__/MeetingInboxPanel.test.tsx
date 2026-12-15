// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MeetingInboxPanel } from "../features/inbox/MeetingInboxPanel";

vi.mock("../hooks/useSegmentAudio", () => ({ useSegmentAudio: () => ({ play: vi.fn().mockResolvedValue([]), playing: null }) }));

const parts = [
  { session_id: "a", audio_file_id: "a", first_segment_id: "a1", last_segment_id: "a1", started_at: "2026-11-09T19:00:00+08:00", ended_at: "2026-11-09T19:30:00+08:00", segment_count: 1, segment_ids: ["a1"] },
  { session_id: "b", audio_file_id: "b", first_segment_id: "b1", last_segment_id: "b2", started_at: "2026-11-09T19:30:00+08:00", ended_at: "2026-11-09T20:00:00+08:00", segment_count: 2, segment_ids: ["b1", "b2"] },
  { session_id: "c", audio_file_id: "c", first_segment_id: "c1", last_segment_id: "c1", started_at: "2026-11-09T20:00:00+08:00", ended_at: "2026-11-09T20:30:00+08:00", segment_count: 1, segment_ids: ["c1"] }
];
const segments = [
  { segment_id: "a1", session_id: "a", audio_file_id: "a", absolute_start_at: "2026-11-09T19:00:00+08:00", absolute_end_at: "2026-11-09T19:00:02+08:00", text: "第一段", person_id: "p", person_type: "contact", override_source: "manual", speaker_display: "Alice", meeting_identity: "confirmed", identity_status: "confirmed", unknown_accepted: false, audio_url: "/a" },
  { segment_id: "b1", session_id: "b", audio_file_id: "b", absolute_start_at: "2026-11-09T19:30:00+08:00", absolute_end_at: "2026-11-09T19:30:02+08:00", text: "中间一段", person_id: null, person_type: null, override_source: null, speaker_display: "未知声音", meeting_identity: "unknown", identity_status: "unknown", unknown_accepted: false, audio_url: "/b1" },
  { segment_id: "b2", session_id: "b", audio_file_id: "b", absolute_start_at: "2026-11-09T19:30:03+08:00", absolute_end_at: "2026-11-09T19:30:05+08:00", text: "中间另一段", person_id: null, person_type: null, override_source: null, speaker_display: "未知声音", meeting_identity: "unknown", identity_status: "unknown", unknown_accepted: false, audio_url: "/b2" },
  { segment_id: "c1", session_id: "c", audio_file_id: "c", absolute_start_at: "2026-11-09T20:00:00+08:00", absolute_end_at: "2026-11-09T20:00:02+08:00", text: "最后一段", person_id: "p", person_type: "contact", override_source: "manual", speaker_display: "Alice", meeting_identity: "confirmed", identity_status: "confirmed", unknown_accepted: false, audio_url: "/c" }
];

function mockServer(needsRepair = false) {
  const calls: Array<{ url: string; body: any }> = [];
  let detail = { meeting_id: "m", title: "整场会议", state: "accepted", virtual: false, revision: "rev1", started_at: parts[0].started_at,
    ended_at: parts[2].ended_at, segment_count: 4, parts, segments, participants: [{ person_id: "p", display_name: "Alice", status: "present", source: "manual" }],
    candidates: [], unknown_candidates: [{ safe_label: "未知声音 1", status: "unknown", segment_count: 2, segment_ids: ["b1", "b2"], session_id: "b", sample_text: "中间一段" }],
    needs_scope_review: needsRepair, can_confirm_scope: !needsRepair, gate: { present_count: 1, unresolved_candidate_count: 1, unknown_segment_count: 2 }, can_finalize: false, finalized: null as null | object };
  let hasDraft = false;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input); const body = init?.body ? JSON.parse(String(init.body)) : null; calls.push({ url, body });
    if (url.startsWith("/api/meetings?")) return new Response(JSON.stringify({ meetings: [{ meeting_id: "m", title: "整场会议", state: "accepted", date_key: "2026-11-09", started_at: parts[0].started_at, ended_at: parts[2].ended_at,
      segment_count: detail.segment_count, recording_count: detail.parts.length, parts: detail.parts, finalized: detail.finalized, legacy_finalized: false, virtual: false },
      ...(hasDraft ? [{ meeting_id: "draft", title: "待审核会议", state: "proposed", date_key: "2026-11-09", started_at: parts[1].started_at, ended_at: parts[1].ended_at, segment_count: 2, recording_count: 1, parts: [parts[1]], finalized: null, legacy_finalized: false, virtual: false }] : [])] }));
    if (url === "/api/persons") return new Response(JSON.stringify({ persons: [{ person_id: "p", display_name: "Alice", person_type: "contact", is_self: 0 }, { person_id: "q", display_name: "Bob", person_type: "contact", is_self: 0 }] }));
    if (url === "/api/meetings/finalize-ready") return new Response(JSON.stringify({ finalized: [], skipped: [{ meeting_id: "m" }] }));
    if (url === "/api/meetings/m/unknown") {
      detail = { ...detail, revision: "rev2", unknown_candidates: [], segments: detail.segments.map((s) => ["b1", "b2"].includes(s.segment_id) ? { ...s, unknown_accepted: true } : s),
        gate: { ...detail.gate, unresolved_candidate_count: 0 }, can_finalize: true };
      return new Response(JSON.stringify(detail));
    }
    if (url === "/api/meetings/m/exclude-recording") {
      hasDraft = true; detail = { ...detail, revision: "rev2", parts: [parts[0], parts[2]], segments: [segments[0], segments[3]], segment_count: 2, unknown_candidates: [], can_finalize: true,
        gate: { ...detail.gate, unresolved_candidate_count: 0, unknown_segment_count: 0 } };
      return new Response(JSON.stringify({ meeting: detail, new_meeting_id: "draft" }));
    }
    if (url === "/api/meetings/m/available-recordings") return new Response(JSON.stringify({ recordings: hasDraft ? [{ meeting_id: "draft", title: "待审核会议", revision: "draftrev", part: parts[1] }] : [] }));
    if (url === "/api/meetings/m/scope-options") return new Response(JSON.stringify({ meeting_id: "m", revision: "rev1", source_versions: { b: "source1" }, spans: [{
      session_id: "b", first_segment_id: "b1", last_segment_id: "b2", segments: segments.slice(1, 3).map((s) => ({ segment_id: s.segment_id, started_at: s.absolute_start_at, text: s.text }))
    }] }));
    if (url === "/api/meetings/m/replace-scope") {
      detail = { ...detail, revision: "rev2", needs_scope_review: false, can_confirm_scope: true };
      return new Response(JSON.stringify({ meeting: detail, new_meeting_ids: [] }));
    }
    if (url === "/api/meetings/m/include-recording") {
      hasDraft = false; detail = { ...detail, revision: "rev3", parts, segments, segment_count: 4 };
      return new Response(JSON.stringify({ meeting: detail, source_meeting_id: "draft" }));
    }
    if (url === "/api/meetings/m/finalize") {
      detail = { ...detail, finalized: { finalized_at: "now", export_md_path: "/m.md", export_json_path: "/m.json", current: true } };
      return new Response(JSON.stringify({ meeting_id: "m", finalized_at: "now", segment_count: 4, present_count: 1, export_md_path: "/m.md", export_json_path: "/m.json", revision: "rev2" }));
    }
    if (url === "/api/meetings/m") return new Response(JSON.stringify(detail));
    return new Response(JSON.stringify({}));
  }));
  return calls;
}

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe("meeting inbox", () => {
  it("reviews all recordings together and finalizes one meeting after retaining unknown speech", async () => {
    const calls = mockServer();
    render(<MeetingInboxPanel push={vi.fn()} />);
    const workspace = await screen.findByRole("article", { name: "整场会议审核" });
    expect(within(workspace).getByText("整场会议审核")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "不属于本场" })).toHaveLength(3);
    expect(within(workspace).getAllByText("Alice", { selector: "strong" })).toHaveLength(1);
    expect(within(workspace).getByRole("button", { name: "整场定稿并导出" })).toBeDisabled();
    await userEvent.click(within(workspace).getByRole("button", { name: "保留未知" }));
    await waitFor(() => expect(calls.find((call) => call.url === "/api/meetings/m/unknown")?.body).toEqual({ segment_ids: ["b1", "b2"], expected_revision: "rev1" }));
    await userEvent.click(await within(workspace).findByRole("button", { name: "整场定稿并导出" }));
    await waitFor(() => expect(calls.find((call) => call.url === "/api/meetings/m/finalize")?.body).toEqual({ expected_revision: "rev2" }));
    expect(await within(workspace).findByRole("link", { name: "下载整场原文" })).toHaveAttribute("href", "/api/meetings/m/exports/markdown");
    expect(within(workspace).getByRole("link", { name: "下载 JSON" })).toHaveAttribute("href", "/api/meetings/m/exports/json");
    expect(calls.some((call) => call.url.includes("/sessions/") && call.url.endsWith("/finalize"))).toBe(false);
  });

  it("moves a recording to a new pending meeting without changing other recordings", async () => {
    const calls = mockServer();
    render(<MeetingInboxPanel push={vi.fn()} />);
    await screen.findByRole("article", { name: "整场会议审核" });
    const recording = screen.getByText("19:30—20:00").closest(".meeting-recording") as HTMLElement;
    await userEvent.click(within(recording).getByRole("button", { name: "不属于本场" }));
    await waitFor(() => expect(calls.find((call) => call.url === "/api/meetings/m/exclude-recording")?.body).toEqual({
      session_id: "b", first_segment_id: "b1", last_segment_id: "b2", expected_revision: "rev1"
    }));
    expect(await screen.findByRole("button", { name: /待审核会议/ })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "不属于本场" })).toHaveLength(2);
    await userEvent.click(screen.getByRole("button", { name: "加入录音段" }));
    await userEvent.click(await screen.findByRole("button", { name: "加入本场" }));
    await waitFor(() => expect(calls.find((call) => call.url === "/api/meetings/m/include-recording")?.body).toEqual({
      session_id: "b", first_segment_id: "b1", last_segment_id: "b2", expected_revision: "rev2",
      source_meeting_id: "draft", source_expected_revision: "draftrev"
    }));
    expect(screen.getAllByRole("button", { name: "不属于本场" })).toHaveLength(3);
  });

  it("lets the user move a precise range instead of the whole recording", async () => {
    const calls = mockServer();
    render(<MeetingInboxPanel push={vi.fn()} />);
    await screen.findByRole("article", { name: "整场会议审核" });
    const recording = screen.getByText("19:30—20:00").closest(".meeting-recording") as HTMLElement;
    await userEvent.click(within(recording).getByText("只移出部分发言"));
    await userEvent.selectOptions(within(recording).getByLabelText("选择 19:30 录音的起点"), "b2");
    await userEvent.click(within(recording).getByRole("button", { name: "移出所选范围" }));
    await waitFor(() => expect(calls.find((call) => call.url === "/api/meetings/m/exclude-recording")?.body).toEqual({
      session_id: "b", first_segment_id: "b2", last_segment_id: "b2", expected_revision: "rev1"
    }));
  });

  it("batch export uses meeting-level readiness rather than the legacy session endpoint", async () => {
    const calls = mockServer();
    render(<MeetingInboxPanel push={vi.fn()} />);
    await userEvent.click(await screen.findByRole("button", { name: "导出全部已就绪" }));
    await waitFor(() => expect(calls.some((call) => call.url === "/api/meetings/finalize-ready")).toBe(true));
    expect(calls.some((call) => call.url === "/api/inbox/finalize-ready")).toBe(false);
  });

  it("lets the user reselect changed transcript boundaries", async () => {
    const calls = mockServer(true);
    render(<MeetingInboxPanel push={vi.fn()} />);
    await userEvent.click(await screen.findByRole("button", { name: "重新选择范围" }));
    await userEvent.selectOptions(await screen.findByLabelText("录音范围 1 起点"), "b2");
    await userEvent.click(screen.getByRole("button", { name: "保存范围" }));
    await waitFor(() => expect(calls.find((call) => call.url === "/api/meetings/m/replace-scope")?.body).toEqual({
      expected_revision: "rev1", spans: [{ session_id: "b", first_segment_id: "b2", last_segment_id: "b2" }], source_versions: { b: "source1" }
    }));
  });
});
