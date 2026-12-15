// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { api } from "../api/client";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { VoiceprintMap } from "../features/viz/VoiceprintMap";
import type { PersonRow, ProjectionPoint, ProjectionRequest, ProjectionResult } from "../api/types";

/** Four points across two person/speaker keys (per_a x2, spk_1 x2) and two sessions. */
const points: ProjectionPoint[] = [
  { segment_id: "seg_1", x: 0.1, y: 0.2, speaker: "spk_0", person_id: "per_a", person_label: "李雷", text: "第一段", session_id: "ses_1" },
  { segment_id: "seg_2", x: 0.3, y: 0.4, speaker: "spk_0", person_id: "per_a", person_label: "李雷", text: "第二段", session_id: "ses_1" },
  { segment_id: "seg_3", x: 0.7, y: 0.6, speaker: "spk_1", person_id: null, person_label: null, text: "第三段", session_id: "ses_2" },
  { segment_id: "seg_4", x: 0.9, y: 0.8, speaker: "spk_1", person_id: null, person_label: null, text: "第四段", session_id: "ses_2" }
];

const projection = { points, method: "umap", n: 4, projection_id: "proj_test" } as ProjectionResult & {
  projection_id: string;
};

/** A request scoped to one session, default UMAP — the parent passes this in. */
const REQ: ProjectionRequest = { session_ids: ["ses_1"], days: [], method: "umap" };

/** A minimal 2D-context stub so canvas draw paths run without a real renderer (jsdom
 *  returns null from getContext). Every method is a no-op vi.fn(). */
function stubCanvas() {
  const ctx = new Proxy(
    {},
    {
      get: (_t, prop) => {
        if (prop === "canvas") return undefined;
        return vi.fn();
      },
      set: () => true
    }
  );
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
}

/** Resolve POST /api/speakers/projection (+ emotion labels) with the given body; else `{}`. */
function mockFetch(body: unknown = projection, labels: Record<string, string> = {}) {
  return vi.fn(async (url: string) => {
    const path = String(url).split("?")[0];
    if (path === "/api/speakers/projection")
      return new Response(JSON.stringify(body), { status: 200 });
    if (path === "/api/emotions/labels")
      return new Response(JSON.stringify({ labels }), { status: 200 });
    return new Response("{}", { status: 200 });
  });
}

describe("VoiceprintMap", () => {
  beforeEach(() => {
    stubCanvas();
    vi.stubGlobal("fetch", mockFetch());
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("shows the pick/empty state when request is null (no fetch)", () => {
    render(<VoiceprintMap request={null} />);
    expect(screen.getByText(/选择日期\/会话/)).toBeInTheDocument();
    const calls = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((c) => String(c[0]));
    expect(calls.some((u) => u.startsWith("/api/speakers/projection"))).toBe(false);
  });

  it("shows a loading state, then a legend with the two keys and their counts", async () => {
    render(<VoiceprintMap request={REQ} />);

    // Loading state while the (slow) projection request is in flight.
    expect(screen.getByText(/正在投影声纹/)).toBeInTheDocument();

    // After it resolves, the legend lists both keys (person_label for labelled, speaker for not).
    const legend = await screen.findByRole("list", { name: /图例/ });
    expect(legend).toBeInTheDocument();
    const items = await screen.findAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(screen.getByText("李雷")).toBeInTheDocument(); // labelled key
    expect(screen.getByText("未识别")).toBeInTheDocument(); // unlabelled -> shared 未识别 bucket
    const counts = legend.querySelectorAll(".vmap-legend-count");
    expect(Array.from(counts).map((c) => c.textContent)).toEqual(["2", "2"]);
  });

  it("fetches via POST /api/speakers/projection with the request body", async () => {
    render(<VoiceprintMap request={REQ} />);
    await screen.findByRole("list", { name: /图例/ });

    const call = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.find(
      (c) => String(c[0]) === "/api/speakers/projection"
    );
    expect(call).toBeTruthy();
    expect(call![1]?.method).toBe("POST");
    expect(JSON.parse(call![1]!.body as string)).toMatchObject({ session_ids: ["ses_1"], method: "umap" });
  });

  it("cancels an in-flight projection and tells the server to stop its worker", async () => {
    const calls: string[] = [];
    vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
      const path = String(url); calls.push(path);
      if (path === "/api/speakers/projection") return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
      });
      return Promise.resolve(new Response(JSON.stringify({ cancelled: true }), { status: 200 }));
    }));
    render(<VoiceprintMap request={REQ} />);
    await userEvent.click(await screen.findByRole("button", { name: "取消投射" }));
    expect(await screen.findByText(/已取消投射/)).toBeInTheDocument();
    await waitFor(() => expect(calls.some((url) => url.startsWith("/api/speakers/projection-cancel/"))).toBe(true));
  });

  it("shows the empty state when the projection returns no points (n===0)", async () => {
    vi.stubGlobal("fetch", mockFetch({ points: [], method: "umap", n: 0 }));
    render(<VoiceprintMap request={REQ} />);

    expect(await screen.findByText(/该范围没有可投射的声纹/)).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: /图例/ })).not.toBeInTheDocument();
  });

  it("clicking a legend item focuses that cluster (dims the others)", async () => {
    render(<VoiceprintMap request={REQ} />);
    await screen.findByRole("list", { name: /图例/ });

    const leiItem = screen.getByText("李雷").closest(".vmap-legend-item") as HTMLElement;
    const spkItem = screen.getByText("未识别").closest(".vmap-legend-item") as HTMLElement;
    expect(leiItem).toBeTruthy();

    expect(leiItem.classList.contains("focused")).toBe(false);
    expect(leiItem).toHaveAttribute("aria-pressed", "false");

    await userEvent.click(leiItem);

    expect(leiItem.classList.contains("focused")).toBe(true);
    expect(leiItem).toHaveAttribute("aria-pressed", "true");
    expect(spkItem.classList.contains("dimmed")).toBe(true);

    await userEvent.click(leiItem);
    expect(leiItem.classList.contains("focused")).toBe(false);
    expect(spkItem.classList.contains("dimmed")).toBe(false);
  });

  it("arms an assigned legend group on first click and clears it on second click", async () => {
    const onClearAttributions = vi.fn().mockResolvedValue({ cleared: 2 });
    render(<VoiceprintMap request={REQ} onClearAttributions={onClearAttributions} />);
    await screen.findByRole("list", { name: /图例/ });

    await userEvent.click(screen.getByRole("button", { name: /取消李雷的识别/ }));
    expect(onClearAttributions).not.toHaveBeenCalled();
    const confirmButton = screen.getByRole("button", { name: /确认取消李雷的识别/ });
    expect(confirmButton).toHaveClass("confirming");
    expect(confirmButton).toHaveTextContent("×");

    await userEvent.click(confirmButton);

    await waitFor(() => expect(onClearAttributions).toHaveBeenCalledWith(["seg_1", "seg_2"]));
  });

  it("reports clear-attribution failures without replacing a valid projection", async () => {
    const onClearAttributions = vi.fn().mockRejectedValue(new Error("Not Found"));
    render(<VoiceprintMap request={REQ} onClearAttributions={onClearAttributions} />);
    await screen.findByRole("list", { name: /图例/ });

    await userEvent.click(screen.getByRole("button", { name: /取消李雷的识别/ }));
    await userEvent.click(screen.getByRole("button", { name: /确认取消李雷的识别/ }));

    expect(await screen.findByRole("alert")).toHaveTextContent("取消识别失败：Not Found");
    expect(screen.queryByText(/投影失败/)).not.toBeInTheDocument();
    expect(screen.getByRole("list", { name: /图例/ })).toBeInTheDocument();
  });

  it("previews and applies neighbour correction only after in-page confirmation", async () => {
    const preview = {
      total: 4,
      total_before_cap: 4,
      changed: 1,
      skipped_manual: 0,
      preview_token: "preview_test",
      params: { k: 15, min_neighbours: 8, majority_ratio: 0.75, similarity_floor: 0.35, max_points: 4000 },
      groups: [
        {
          from_person_id: "per_b",
          from_person_label: "Bob",
          to_person_id: "per_a",
          to_person_label: "Alice",
          count: 1,
          segment_ids: ["seg_2"]
        }
      ],
      corrections: []
    };
    const onPreviewNeighborCorrection = vi.fn().mockResolvedValue(preview);
    const onApplyNeighborCorrection = vi.fn().mockResolvedValue(preview);
    render(
      <VoiceprintMap
        request={REQ}
        onPreviewNeighborCorrection={onPreviewNeighborCorrection}
        onApplyNeighborCorrection={onApplyNeighborCorrection}
      />
    );
    await screen.findByRole("list", { name: /图例/ });

    await userEvent.click(screen.getByRole("button", { name: /邻域纠偏/ }));

    await waitFor(() =>
      expect(onPreviewNeighborCorrection).toHaveBeenCalledWith({
        ...REQ,
        projection_id: "proj_test",
        exclude_person_ids: [],
        viewport_aspect: 616 / 396
      })
    );
    expect(onApplyNeighborCorrection).not.toHaveBeenCalled();
    const dialog = await screen.findByRole("dialog", { name: "确认邻域纠偏" });
    expect(dialog).toHaveTextContent("Bob");
    expect(dialog).toHaveTextContent("Alice");
    await userEvent.click(screen.getByRole("button", { name: "确认纠偏" }));
    await waitFor(() =>
      expect(onApplyNeighborCorrection).toHaveBeenCalledWith({
        ...REQ,
        projection_id: "proj_test",
        exclude_person_ids: [],
      viewport_aspect: 616 / 396,
        preview_token: "preview_test"
      })
    );
  });

  it("cancels an in-page neighbour correction preview without applying it", async () => {
    const preview = {
      total: 4,
      total_before_cap: 4,
      changed: 1,
      skipped_manual: 0,
      preview_token: "preview_test",
      params: { k: 15, min_neighbours: 8, majority_ratio: 0.75, similarity_floor: 0.35, max_points: 4000 },
      groups: [{
        from_person_id: "per_b",
        from_person_label: "Bob",
        to_person_id: "per_a",
        to_person_label: "Alice",
        count: 1,
        segment_ids: ["seg_2"]
      }],
      corrections: []
    };
    const onApplyNeighborCorrection = vi.fn();
    render(
      <VoiceprintMap
        request={REQ}
        onPreviewNeighborCorrection={vi.fn().mockResolvedValue(preview)}
        onApplyNeighborCorrection={onApplyNeighborCorrection}
      />
    );
    await screen.findByRole("list", { name: /图例/ });

    await userEvent.click(screen.getByRole("button", { name: /邻域纠偏/ }));
    await userEvent.click(await screen.findByRole("button", { name: "取消" }));

    expect(screen.queryByRole("dialog", { name: "确认邻域纠偏" })).not.toBeInTheDocument();
    expect(onApplyNeighborCorrection).not.toHaveBeenCalled();
  });

  it("reports when neighbour correction preview has no changes", async () => {
    const onPreviewNeighborCorrection = vi.fn().mockResolvedValue({
      total: 4,
      total_before_cap: 4,
      changed: 0,
      skipped_manual: 0,
      params: { k: 15, min_neighbours: 8, majority_ratio: 0.75, similarity_floor: 0.35, max_points: 4000 },
      groups: [],
      corrections: []
    });
    render(
      <VoiceprintMap
        request={REQ}
        onPreviewNeighborCorrection={onPreviewNeighborCorrection}
        onApplyNeighborCorrection={vi.fn()}
      />
    );
    await screen.findByRole("list", { name: /图例/ });

    await userEvent.click(screen.getByRole("button", { name: /邻域纠偏/ }));

    expect(await screen.findByText(/没有发现可安全纠正/)).toBeInTheDocument();
  });

  it("shows protected human conflicts without offering an automatic write", async () => {
    const onApply = vi.fn();
    const group = { from_person_id: "per_a", from_person_label: "Alice", to_person_id: "per_b", to_person_label: "Bob", count: 1, segment_ids: ["seg_1"] };
    const preview = { total: 4, changed: 0, skipped_manual: 1, groups: [], corrections: [],
      protected_groups: [group], protected_conflicts: [{ segment_id: "seg_1" }] };
    render(<VoiceprintMap request={REQ} onPreviewNeighborCorrection={vi.fn().mockResolvedValue(preview)} onApplyNeighborCorrection={onApply} />);
    await screen.findByRole("list", { name: /图例/ });
    await userEvent.click(screen.getByRole("button", { name: /邻域纠偏/ }));
    expect(await screen.findByText(/人工标签待核对（不会自动修改）/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "确认纠偏" })).toBeDisabled();
    expect(onApply).not.toHaveBeenCalled();
  });

  it("invalidates an open preview when the selected scope changes", async () => {
    const preview = { total: 4, changed: 1, skipped_manual: 0, groups: [], corrections: [] };
    const onApply = vi.fn();
    const { rerender } = render(<VoiceprintMap request={REQ} onPreviewNeighborCorrection={vi.fn().mockResolvedValue(preview)} onApplyNeighborCorrection={onApply} />);
    await screen.findByRole("list", { name: /图例/ });
    await userEvent.click(screen.getByRole("button", { name: /邻域纠偏/ }));
    expect(await screen.findByRole("dialog", { name: "确认邻域纠偏" })).toBeInTheDocument();
    rerender(<VoiceprintMap request={REQ} stale onPreviewNeighborCorrection={vi.fn().mockResolvedValue(preview)} onApplyNeighborCorrection={onApply} />);
    expect(screen.getByText(/范围或参数已变更/)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "确认邻域纠偏" })).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: /邻域纠偏/ })).toBeDisabled();
    expect(onApply).not.toHaveBeenCalled();
  });

  it("renders an error state when the projection request fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (String(url).startsWith("/api/speakers/projection"))
          return new Response("boom", { status: 500 });
        return new Response("{}", { status: 200 });
      })
    );
    render(<VoiceprintMap request={REQ} />);
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });

  it("reports projection lifecycle through onState", async () => {
    const states: string[] = [];
    render(<VoiceprintMap request={REQ} onState={(state) => states.push(state.status)} />);

    await screen.findByRole("list", { name: /图例/ });

    expect(states).toContain("loading");
    expect(states).toContain("ready");
  });

  it("reports empty projection state through onState", async () => {
    vi.stubGlobal("fetch", mockFetch({ points: [], method: "umap", n: 0 }));
    const states: string[] = [];
    render(<VoiceprintMap request={REQ} onState={(state) => states.push(state.status)} />);

    await screen.findByText(/该范围没有可投射的声纹/);

    expect(states).toContain("empty");
  });

  it("reports error projection state through onState", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("bad", { status: 500 })));
    const states: string[] = [];
    render(<VoiceprintMap request={REQ} onState={(state) => states.push(state.status)} />);

    await screen.findByRole("alert");

    expect(states).toContain("error");
  });

  it("re-fetches when the request prop changes", async () => {
    const { rerender } = render(<VoiceprintMap request={REQ} />);
    await screen.findByRole("list", { name: /图例/ });

    rerender(<VoiceprintMap request={{ session_ids: ["ses_2"], days: [], method: "pca" }} />);

    await waitFor(() => {
      const bodies = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls
        .filter((c) => String(c[0]) === "/api/speakers/projection")
        .map((c) => JSON.parse(c[1]!.body as string));
      expect(bodies.some((b) => b.method === "pca" && b.session_ids[0] === "ses_2")).toBe(true);
    });
  });

  it("hovering does NOT reallocate the canvas backing store (no width/height churn per move)", async () => {
    const { container } = render(<VoiceprintMap request={REQ} />);
    await screen.findByRole("list", { name: /图例/ });

    const canvas = container.querySelector(".vmap-canvas") as HTMLCanvasElement;
    const w0 = canvas.width;
    const h0 = canvas.height;

    const move = (clientX: number, clientY: number) =>
      fireEvent(canvas, new MouseEvent("pointermove", { clientX, clientY, bubbles: true }));
    move(64, 336);
    move(70, 330);
    move(200, 100);

    expect(canvas.width).toBe(w0);
    expect(canvas.height).toBe(h0);
  });

  // --- color-by-session (cross-session comparison) ---
  it("toggling to 会话 colour mode renders a per-session legend", async () => {
    render(<VoiceprintMap request={{ session_ids: ["ses_1", "ses_2"], days: [], method: "umap" }} />);
    await screen.findByRole("list", { name: /图例/ });

    await userEvent.click(screen.getByRole("button", { name: /会话/ }));

    await waitFor(() => {
      const legend = screen.getByRole("list", { name: /图例/ });
      // One legend entry per distinct session id (ses_1 = 2 points, ses_2 = 2 points).
      expect(legend).toHaveTextContent("ses_1");
      expect(legend).toHaveTextContent("ses_2");
    });
    const legend = screen.getByRole("list", { name: /图例/ });
    const counts = legend.querySelectorAll(".vmap-legend-count");
    expect(Array.from(counts).map((c) => c.textContent)).toEqual(["2", "2"]);
  });

  // --- lasso-to-label (still works across the multi-scope selection) ---
  const labelPeople: PersonRow[] = [
    { person_id: "per_a", display_name: "李雷", person_type: "contact", is_self: 0, enrolled: true, attributed_count: 4, manual_count: 2 },
    { person_id: "per_b", display_name: "沈青", person_type: "contact", is_self: 0, enrolled: false, attributed_count: 0, manual_count: 0 }
  ];

  it("does not show the select toolbar until 框选 is toggled on (and the map still works without people)", async () => {
    render(<VoiceprintMap request={REQ} />);
    await screen.findByRole("list", { name: /图例/ });
    expect(screen.queryByRole("button", { name: /框选/ })).not.toBeInTheDocument();
  });

  it("entering select mode reveals the 标注 toolbar, disabled until a person + selection exist", async () => {
    const { container } = render(<VoiceprintMap request={REQ} people={labelPeople} onLabel={vi.fn()} />);
    await screen.findByRole("list", { name: /图例/ });
    const map = container.querySelector(".voiceprint-map");
    expect(map).not.toHaveClass("has-select-toolbar");

    await userEvent.click(screen.getByRole("button", { name: /框选/ }));
    expect(map).toHaveClass("has-select-toolbar");
    const stage = container.querySelector(".vmap-stage");
    const toolbar = screen.getByRole("group", { name: "标注选中" });
    expect(toolbar).toBeInTheDocument();
    expect(stage).not.toContainElement(toolbar);
    expect(map).toContainElement(toolbar);
    await userEvent.click(screen.getByRole("group", { name: "当前范围候选人物" }).querySelector("button")!);
    expect(screen.getByRole("combobox", { name: "标注为" })).toHaveTextContent("李雷");
    const label = screen.getByRole("button", { name: /^标注$/ });
    expect(label).toBeDisabled();
    expect(screen.getByText(/已选 0 点/)).toBeInTheDocument();
  });

  it("reports selected segment count when selection changes", async () => {
    const selectedCounts: number[] = [];
    render(<VoiceprintMap request={REQ} people={labelPeople} onLabel={vi.fn()} onSelectionChange={(count) => selectedCounts.push(count)} />);

    await screen.findByRole("list", { name: /图例/ });

    expect(selectedCounts).toContain(0);
  });

  it("retains selected points on a failed label, supports retry, and keeps selection mode on refresh", async () => {
    const onLabel = vi.fn().mockRejectedValueOnce(new Error("网络断开")).mockResolvedValue({});
    const { container, rerender } = render(<VoiceprintMap request={REQ} people={labelPeople} onLabel={onLabel} />);
    await screen.findByRole("list", { name: /图例/ });
    await userEvent.click(screen.getByRole("button", { name: /框选/ }));
    const canvas = container.querySelector(".vmap-canvas")!;
    for (const [type, x, y] of [["pointerdown",430,50],["pointermove",600,200],["pointerup",600,200]] as const)
      fireEvent(canvas, new MouseEvent(type, { clientX: x, clientY: y, bubbles: true }));
    await userEvent.click(screen.getByRole("combobox", { name: "标注为" }));
    await userEvent.click(screen.getByRole("option", { name: "沈青" }));
    await userEvent.click(screen.getByRole("button", { name: "标注" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("标注失败，请重试");
    expect(screen.getByText("已选 2 点")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "标注" }));
    await screen.findByText("已选 0 点");
    expect(onLabel).toHaveBeenCalledTimes(2);
    rerender(<VoiceprintMap request={REQ} refreshVersion={1} people={labelPeople} onLabel={onLabel} />);
    await screen.findByRole("list", { name: /图例/ });
    expect(screen.getByRole("group", { name: "标注选中" })).toBeInTheDocument();
  });

  it("removes old candidates and selections while the next scope loads", async () => {
    const { container, rerender } = render(<VoiceprintMap request={REQ} people={labelPeople} onLabel={vi.fn()} />);
    await screen.findByRole("list", { name: /图例/ });
    await userEvent.click(screen.getByRole("button", { name: /框选/ }));
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    rerender(<VoiceprintMap request={{ ...REQ, session_ids: ["another"] }} people={labelPeople} onLabel={vi.fn()} />);
    expect(container.querySelector(".vmap-quick-people")).not.toHaveTextContent("李雷");
    expect(screen.queryByRole("list", { name: /图例/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "标注" })).toBeDisabled();
  });

  it("keeps normalized boundary points inside the canvas for both hover and lasso", async () => {
    vi.stubGlobal("fetch", mockFetch({ ...projection, n: 2,
      points: [{ ...points[0], x: 0, y: 0 }, { ...points[1], x: 1, y: 1 }] }));
    const { container } = render(<VoiceprintMap request={REQ} people={labelPeople} onLabel={vi.fn()} />);
    await screen.findByRole("list", { name: /图例/ });
    const canvas = container.querySelector(".vmap-canvas")!;
    fireEvent(canvas, new MouseEvent("pointermove", { clientX: 12, clientY: 408, bubbles: true }));
    expect(await screen.findByRole("tooltip")).toHaveTextContent("第一段");
    await userEvent.click(screen.getByRole("button", { name: /框选/ }));
    for (const [type, x, y] of [["pointerdown",2,2],["pointermove",638,418],["pointerup",638,418]] as const)
      fireEvent(canvas, new MouseEvent(type, { clientX: x, clientY: y, bubbles: true }));
    expect(screen.getByText("已选 2 点")).toBeInTheDocument();
  });

  it("does not let a late post-label refresh replace a newly selected scope", async () => {
    let finishOld!: (result: ProjectionResult) => void;
    const spy = vi.spyOn(api, "projection").mockResolvedValueOnce(projection)
      .mockImplementationOnce(() => new Promise<ProjectionResult>((resolve) => { finishOld = resolve; }))
      .mockResolvedValueOnce({ ...projection, n: 1, points: [
        { ...points[0], segment_id: "new", person_id: "new_person", person_label: "新范围人物", session_id: "new_session" }
      ] });
    const onLabel = vi.fn().mockResolvedValue({});
    const { container, rerender } = render(<VoiceprintMap request={REQ} people={labelPeople} onLabel={onLabel} />);
    await screen.findByRole("list", { name: /图例/ });
    await userEvent.click(screen.getByRole("button", { name: /框选/ }));
    const canvas = container.querySelector(".vmap-canvas")!;
    for (const [type, x, y] of [["pointerdown",430,50],["pointermove",600,200],["pointerup",600,200]] as const)
      fireEvent(canvas, new MouseEvent(type, { clientX: x, clientY: y, bubbles: true }));
    await userEvent.click(screen.getByRole("combobox", { name: "标注为" }));
    await userEvent.click(screen.getByRole("option", { name: "沈青" }));
    await userEvent.click(screen.getByRole("button", { name: "标注" }));
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));
    rerender(<VoiceprintMap request={{ ...REQ, session_ids: ["new_session"] }} people={labelPeople} onLabel={onLabel} />);
    await screen.findByText("新范围人物");
    await act(async () => { finishOld(projection); });
    expect(screen.getByText("新范围人物")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "李雷 2" })).not.toBeInTheDocument();
  });

  it("offers confirmed participants without plotted points only for a session in scope", async () => {
    const { rerender } = render(<VoiceprintMap request={REQ} people={labelPeople} onLabel={vi.fn()}
      sessionCandidates={{ session_id: "ses_1", person_ids: ["per_b"] }} />);
    await screen.findByRole("list", { name: /图例/ });
    await userEvent.click(screen.getByRole("button", { name: /框选/ }));
    const candidates = screen.getByRole("group", { name: "当前范围候选人物" });
    expect(candidates).toHaveTextContent("沈青");
    rerender(<VoiceprintMap request={REQ} people={labelPeople} onLabel={vi.fn()}
      sessionCandidates={{ session_id: "other_session", person_ids: ["per_b"] }} />);
    expect(candidates).not.toHaveTextContent("沈青");
  });

  it("dragging a rectangle in select mode selects the enclosed points and 标注 calls onLabel with their ids", async () => {
    const onLabel = vi.fn().mockResolvedValue({ labeled: 2 });
    const onChanged = vi.fn();
    const selectedCounts: number[] = [];
    const { container } = render(
      <VoiceprintMap
        request={REQ}
        people={labelPeople}
        onLabel={onLabel}
        onChanged={onChanged}
        onSelectionChange={(count) => selectedCounts.push(count)}
      />
    );
    await screen.findByRole("list", { name: /图例/ });
    await userEvent.click(screen.getByRole("button", { name: /框选/ }));

    const canvas = container.querySelector(".vmap-canvas") as HTMLCanvasElement;
    const pointer = (type: string, clientX: number, clientY: number) =>
      fireEvent(canvas, new MouseEvent(type, { clientX, clientY, bubbles: true }));
    pointer("pointerdown", 430, 50);
    pointer("pointermove", 600, 200);
    pointer("pointerup", 600, 200);

    expect(await screen.findByText(/已选 2 点/)).toBeInTheDocument();
    expect(selectedCounts).toContain(2);

    await userEvent.click(screen.getByRole("combobox", { name: /标注为/ }));
    await userEvent.click(await screen.findByRole("option", { name: "沈青" }));
    await userEvent.click(screen.getByRole("button", { name: /^标注$/ }));

    await waitFor(() => {
      expect(onLabel).toHaveBeenCalledTimes(1);
      const [personId, ids] = onLabel.mock.calls[0];
      expect(personId).toBe("per_b");
      expect([...ids].sort()).toEqual(["seg_3", "seg_4"]);
    });
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(await screen.findByText(/已选 0 点/)).toBeInTheDocument();
    expect(selectedCounts[selectedCounts.length - 1]).toBe(0);
  });

  // --- color-by-emotion ---
  it("toggling to 情绪 colour mode fetches emotion labels and switches the legend to emotion classes", async () => {
    vi.stubGlobal(
      "fetch",
      mockFetch(projection, { seg_1: "开心/happy", seg_2: "开心/happy", seg_3: "难过/sad", seg_4: "中立/neutral" })
    );
    render(<VoiceprintMap request={REQ} />);
    await screen.findByRole("list", { name: /图例/ });

    expect(screen.getByText("李雷")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /情绪/ }));

    await waitFor(() => {
      const calls = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((c) => String(c[0]));
      const url = calls.find((u) => u.startsWith("/api/emotions/labels"));
      expect(url).toBeTruthy();
    });

    await waitFor(() => {
      const legend = screen.getByRole("list", { name: /图例/ });
      expect(legend).toHaveTextContent("开心");
      expect(legend).toHaveTextContent("难过");
      expect(legend).toHaveTextContent("中立");
    });
    const legend = screen.getByRole("list", { name: /图例/ });
    expect(legend).toHaveTextContent("🙂");
  });

  it("surfaces a capped note when the result was subsampled", async () => {
    vi.stubGlobal("fetch", mockFetch({ points, method: "umap", n: 4, capped: true, total_in_scope: 9000 }));
    render(<VoiceprintMap request={REQ} />);
    await screen.findByRole("list", { name: /图例/ });
    expect(screen.getByText(/已采样/)).toHaveTextContent("9000");
  });
});
