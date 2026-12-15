// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { PersonRow, TranscriptSegment } from "../api/types";
import { SegmentLabelPanel } from "../features/speakers/SegmentLabelPanel";

vi.mock("../api/client", () => ({ api: { session: vi.fn(), labelSegments: vi.fn() } }));
const play = vi.fn().mockResolvedValue([]);
vi.mock("../hooks/useSegmentAudio", () => ({ useSegmentAudio: () => ({ play, playing: null }) }));

const people: PersonRow[] = [
  { person_id: "person_a", display_name: "沈青", person_type: "contact", is_self: 0, enrolled: false, manual_count: 0, attributed_count: 0 },
  { person_id: "unknown", display_name: "未知声音", person_type: "unknown_voice", is_self: 0, enrolled: false, manual_count: 0, attributed_count: 0 }
];
const segment = (id: string, second: number, personId: string | null = null): TranscriptSegment => ({
  segment_id: id, text: `发言 ${id}`, speaker: "speaker", start_ms: 0, end_ms: 1000,
  absolute_start_at: `2026-11-09T19:30:${String(second).padStart(2, "0")}+08:00`,
  absolute_end_at: `2026-11-09T19:30:${String(second + 1).padStart(2, "0")}+08:00`,
  review_status: "pending_review", note: null, person_id: personId,
  person_label: personId === "person_a" ? "沈青" : personId === "unknown" ? "未知声音" : null
});
const props = { sessionId: "middle", people, peopleLoading: false, refreshVersion: 0,
  onChanged: vi.fn(), onPlaybackError: vi.fn(), onOpenIdentity: vi.fn(), push: vi.fn() };

describe("SegmentLabelPanel", () => {
  beforeEach(() => {
    vi.mocked(api.session).mockResolvedValue({ session_id: "middle", review_status: "pending_review",
      segments: [segment("one", 1), segment("two", 2, "unknown"), segment("named", 3, "person_a")] });
    vi.mocked(api.labelSegments).mockResolvedValue({ labeled: 1 });
  });
  afterEach(() => vi.clearAllMocks());

  it("lets the user listen and label only explicitly selected unknown speech", async () => {
    render(<SegmentLabelPanel {...props} />);
    const panel = await screen.findByRole("region", { name: "逐段补标" });
    expect(await within(panel).findByText("发言 one")).toBeInTheDocument();
    expect(within(panel).getByText("发言 two")).toBeInTheDocument();
    expect(within(panel).queryByText("发言 named")).not.toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: /试听 19:30:01/ }));
    expect(play).toHaveBeenCalledWith("one");
    await userEvent.click(within(panel).getByRole("checkbox", { name: /选择 19:30:02/ }));
    await userEvent.click(within(panel).getByRole("combobox", { name: "补标人物" }));
    await userEvent.click(await screen.findByRole("option", { name: "沈青" }));
    await userEvent.click(within(panel).getByRole("button", { name: "标注 1 段" }));
    await waitFor(() => expect(api.labelSegments).toHaveBeenCalledWith("person_a", ["two"]));
    expect(props.onChanged).toHaveBeenCalled();
  });

  it("allows viewing already named speech and clears selection when switching recordings", async () => {
    vi.mocked(api.session).mockImplementation(async (id) => ({ session_id: id, review_status: "pending_review",
      segments: id === "middle" ? [segment("one", 1), segment("named", 3, "person_a")] : [segment("other", 4)] }));
    const { rerender } = render(<SegmentLabelPanel {...props} />);
    await screen.findByText("发言 one");
    await userEvent.click(screen.getByRole("checkbox", { name: /选择 19:30:01/ }));
    expect(screen.getByRole("button", { name: "标注 1 段" })).toBeInTheDocument();
    rerender(<SegmentLabelPanel {...props} sessionId="next" />);
    expect(await screen.findByText("发言 other")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "标注 0 段" })).toBeDisabled();
    expect(screen.queryByText("发言 one")).not.toBeInTheDocument();
  });
});
