// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PeoplePanel } from "../features/people/PeoplePanel";
import type { PersonRow } from "../api/types";

const people: PersonRow[] = [
  { person_id: "per_a", display_name: "沈青", person_type: "contact", is_self: 0, enrolled: true, attributed_count: 12, manual_count: 4 },
  { person_id: "per_b", display_name: "李雷", person_type: "contact", is_self: 0, enrolled: false, attributed_count: 0, manual_count: 0 }
];

/** Drive the People-panel endpoints; everything unmatched is `{}`. */
function mockFetch(overrides: Record<string, unknown> = {}) {
  const body: Record<string, unknown> = {
    "/api/people": { people },
    ...overrides
  };
  return vi.fn(async (url: string, init?: RequestInit) => {
    const path = String(url).split("?")[0];
    if (path === "/api/people" && (!init || init.method === undefined || init.method === "GET"))
      return new Response(JSON.stringify(body["/api/people"]), { status: 200 });
    if (path in body && path !== "/api/people")
      return new Response(JSON.stringify(body[path]), { status: 200 });
    return new Response("{}", { status: 200 });
  });
}

const noop = () => {};
const confirmYes = async () => true;

async function findSummary(match: RegExp) {
  return screen.findByText((_, node) =>
    node?.tagName.toLowerCase() === "summary" && match.test(node.textContent ?? "")
  );
}

async function openDetails(match: RegExp) {
  const summary = await findSummary(match);
  const details = summary.closest("details") as HTMLDetailsElement;
  if (!details.open) await userEvent.click(summary);
  return details;
}

async function openRoster() {
  return openDetails(/人物 ·/);
}

async function openManagement() {
  return openDetails(/管理工具/);
}

describe("PeoplePanel", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("renames an existing person and refreshes the roster", async () => {
    let roster = people.map((person) => ({ ...person }));
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), init });
      if (String(url) === "/api/people") return new Response(JSON.stringify({ people: roster }), { status: 200 });
      if (String(url) === "/api/persons/per_a" && init?.method === "PATCH") {
        roster = roster.map((person) => person.person_id === "per_a" ? { ...person, display_name: "沈清" } : person);
        return new Response(JSON.stringify({ person_id: "per_a", display_name: "沈清" }), { status: 200 });
      }
      return new Response("{}", { status: 200 });
    }));
    const onChanged = vi.fn();
    render(<PeoplePanel onChanged={onChanged} push={noop} confirm={confirmYes} />);
    await userEvent.click(await screen.findByRole("button", { name: "改名 沈青" }));
    const input = screen.getByRole("textbox", { name: "沈青的新名称" });
    await userEvent.clear(input);
    await userEvent.type(input, "沈清");
    await userEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByText("沈清")).toBeInTheDocument();
    const call = calls.find((entry) => entry.url === "/api/persons/per_a" && entry.init?.method === "PATCH");
    expect(JSON.parse(String(call?.init?.body))).toEqual({ display_name: "沈清", expected_display_name: "沈青" });
    expect(onChanged).toHaveBeenCalled();
  });

  it("blocks duplicate names when renaming or creating", async () => {
    const fetcher = mockFetch(); vi.stubGlobal("fetch", fetcher);
    render(<PeoplePanel onChanged={noop} push={noop} confirm={confirmYes} />);
    await userEvent.click(await screen.findByRole("button", { name: "改名 沈青" }));
    const edit = screen.getByRole("textbox", { name: "沈青的新名称" });
    await userEvent.clear(edit); await userEvent.type(edit, " 李雷 ");
    expect(screen.getByRole("button", { name: "保存" })).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("人物名称已存在");
    await userEvent.click(screen.getByRole("button", { name: "取消" }));
    await openManagement();
    await userEvent.type(screen.getByLabelText("新建人物"), "沈青");
    expect(screen.getByRole("button", { name: "新建人物" })).toBeDisabled();
    expect(screen.getByRole("alert")).toHaveTextContent("人物名称已存在");
    expect(fetcher.mock.calls.some(([url, init]) => String(url) === "/api/persons" && init?.method === "POST")).toBe(false);
  });

  it("keeps the edited name and displays a server-side duplicate error", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (String(url) === "/api/people") return new Response(JSON.stringify({ people }), { status: 200 });
      if (init?.method === "PATCH") return new Response(JSON.stringify({ detail: "人物名称已存在，请使用其他名称" }), { status: 409 });
      return new Response("{}", { status: 200 });
    }));
    render(<PeoplePanel onChanged={noop} push={noop} confirm={confirmYes} />);
    await userEvent.click(await screen.findByRole("button", { name: "改名 沈青" }));
    const input = screen.getByRole("textbox", { name: "沈青的新名称" });
    await userEvent.clear(input); await userEvent.type(input, "新名称");
    await userEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("人物名称已存在");
    expect(input).toHaveValue("新名称");
  });

  it("opens the roster immediately while keeping management tools collapsed", async () => {
    vi.stubGlobal("fetch", mockFetch());
    render(<PeoplePanel sessionId={null} day={null} onChanged={noop} push={noop} pushAction={noop} confirm={confirmYes} />);

    expect(await screen.findByRole("complementary", { name: "人物证据" })).toBeInTheDocument();
    expect(((await findSummary(/人物 ·/)).closest("details") as HTMLDetailsElement).open).toBe(true);
    expect(((await findSummary(/管理工具/)).closest("details") as HTMLDetailsElement).open).toBe(false);
    expect((screen.getByRole("searchbox", { name: "搜索人物" }).closest("details") as HTMLDetailsElement).open).toBe(true);
    expect(screen.queryByRole("button", { name: /全局识别/ })).not.toBeInTheDocument();
  });

  it("does not report an empty roster while the request is pending", async () => {
    let resolve!: (value: Response) => void;
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((r) => { resolve = r; })));
    render(<PeoplePanel onChanged={noop} push={noop} pushAction={noop} confirm={confirmYes} />);
    expect(screen.getByRole("status")).toHaveTextContent("正在加载人物名单");
    expect(screen.queryByText("暂无人物")).not.toBeInTheDocument();
    resolve(new Response(JSON.stringify({ people }), { status: 200 }));
    expect(await screen.findByText("沈青")).toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("offers a working retry when loading fails", async () => {
    vi.stubGlobal("fetch", vi.fn()
      .mockRejectedValueOnce(new Error("network unavailable"))
      .mockResolvedValue(new Response(JSON.stringify({ people }), { status: 200 })));
    render(<PeoplePanel onChanged={noop} push={noop} pushAction={noop} confirm={confirmYes} />);
    await userEvent.click(await screen.findByRole("button", { name: "重新加载人物" }));
    expect(await screen.findByText("沈青")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("renders people with an enrolled badge plus manual + attributed counts", async () => {
    vi.stubGlobal("fetch", mockFetch());
    render(<PeoplePanel sessionId={null} day={null} onChanged={noop} push={noop} pushAction={noop} confirm={confirmYes} />);

    await openRoster();
    expect(await screen.findByText("沈青")).toBeInTheDocument();
    expect(screen.getByText("李雷")).toBeInTheDocument();
    // enrolled person shows the ✓ badge + both its manual (ground-truth) and attributed counts.
    const hanRow = screen.getByText("沈青").closest(".person-row") as HTMLElement;
    expect(hanRow.querySelector(".person-enrolled")).toBeTruthy();
    expect(hanRow.textContent).toContain("4"); // manual_count
    expect(hanRow.textContent).toContain("12"); // attributed_count
    const leiRow = screen.getByText("李雷").closest(".person-row") as HTMLElement;
    expect(leiRow.querySelector(".person-enrolled")).toBeFalsy();
  });

  it("renders as an inspector with searchable people", async () => {
    vi.stubGlobal("fetch", mockFetch());
    render(<PeoplePanel sessionId={null} day="2087-05-10" onChanged={noop} push={noop} pushAction={noop} confirm={confirmYes} />);

    expect(await screen.findByRole("complementary", { name: "人物证据" })).toBeInTheDocument();
    await openRoster();
    const search = screen.getByPlaceholderText("搜索人物");
    expect(search).toBeInTheDocument();

    await userEvent.type(search, "沈");
    expect(screen.getByText("沈青")).toBeInTheDocument();
    expect(screen.queryByText("李雷")).not.toBeInTheDocument();
  });

  it("disables 登记声纹 for a person with no manual labels, enables it when labelled", async () => {
    vi.stubGlobal("fetch", mockFetch());
    render(<PeoplePanel sessionId={null} day={null} onChanged={noop} push={noop} pushAction={noop} confirm={confirmYes} />);

    await openRoster();
    // 李雷 has manual_count 0 → can't enroll (the 400 the user hit). Button is disabled.
    const leiRow = (await screen.findByText("李雷")).closest(".person-row") as HTMLElement;
    expect(within(leiRow).getByRole("button", { name: /登记声纹/ })).toBeDisabled();
    // 沈青 has manual_count 4 → enroll button is enabled.
    const hanRow = screen.getByText("沈青").closest(".person-row") as HTMLElement;
    expect(within(hanRow).getByRole("button", { name: /登记声纹/ })).not.toBeDisabled();
  });

  it("clicking 登记声纹 calls enrollPerson for a labelled person", async () => {
    vi.stubGlobal("fetch", mockFetch({ "/api/people/per_a/enroll": { person_id: "per_a", n_segments: 8, dim: 192 } }));
    const onChanged = vi.fn();
    render(<PeoplePanel sessionId={null} day={null} onChanged={onChanged} push={noop} pushAction={noop} confirm={confirmYes} />);

    await openRoster();
    const hanRow = (await screen.findByText("沈青")).closest(".person-row") as HTMLElement;
    await userEvent.click(within(hanRow).getByRole("button", { name: /登记声纹/ }));

    await waitFor(() => {
      const calls = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls;
      const enroll = calls.find((c) => String(c[0]) === "/api/people/per_a/enroll");
      expect(enroll).toBeTruthy();
      expect((enroll![1] as RequestInit).method).toBe("POST");
    });
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
  });

  it("智能建议 with a session fetches suggestions and renders them with a confidence chip", async () => {
    vi.stubGlobal(
      "fetch",
      mockFetch({
        "/api/speakers/suggest": {
          suggestions: [{ speaker: "spk_01", person_id: "per_a", person_label: "沈青", score: 0.82 }]
        }
      })
    );
    render(<PeoplePanel sessionId="ses_1" day={null} onChanged={noop} push={noop} pushAction={noop} confirm={confirmYes} />);

    await openManagement();
    await userEvent.click(screen.getByRole("button", { name: /智能建议/ }));

    expect(await screen.findByText(/spk_01/)).toBeInTheDocument();
    // the suggested person + a confidence chip showing the score.
    const row = screen.getByText(/spk_01/).closest(".suggestion-row") as HTMLElement;
    expect(row.textContent).toContain("沈青");
    expect(row.querySelector(".confidence-chip")?.textContent).toContain("0.82");
  });

  it("采用 on a suggestion fetches that speaker's segments then labels them for the person", async () => {
    const segments = [
      { segment_id: "seg_1", text: "一", speaker: "spk_01", absolute_start_at: null, has_embedding: true },
      { segment_id: "seg_2", text: "二", speaker: "spk_01", absolute_start_at: null, has_embedding: true }
    ];
    vi.stubGlobal(
      "fetch",
      mockFetch({
        "/api/speakers/suggest": {
          suggestions: [{ speaker: "spk_01", person_id: "per_a", person_label: "沈青", score: 0.82 }]
        },
        "/api/speakers/segments": { segments },
        "/api/people/per_a/label-segments": { labeled: 2 }
      })
    );
    const onChanged = vi.fn();
    render(<PeoplePanel sessionId="ses_1" day={null} onChanged={onChanged} push={noop} pushAction={noop} confirm={confirmYes} />);

    await openManagement();
    await userEvent.click(screen.getByRole("button", { name: /智能建议/ }));
    await screen.findByText(/spk_01/);

    await userEvent.click(screen.getByRole("button", { name: /采用/ }));

    await waitFor(() => {
      const calls = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((c) => ({ url: String(c[0]), init: c[1] as RequestInit | undefined }));
      // fetched the cluster's segments scoped to the session + speaker...
      const segCall = calls.find((c) => c.url.startsWith("/api/speakers/segments"));
      expect(segCall).toBeTruthy();
      expect(segCall!.url).toContain("session_id=ses_1");
      expect(segCall!.url).toContain("speaker=spk_01");
      // ...then labelled those segment ids for the suggested person.
      const labelCall = calls.find((c) => c.url === "/api/people/per_a/label-segments");
      expect(labelCall).toBeTruthy();
      expect(JSON.parse(String(labelCall!.init!.body)).segment_ids).toEqual(["seg_1", "seg_2"]);
    });
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
  });

  it("does not expose global re-identification in management tools", async () => {
    vi.stubGlobal("fetch", mockFetch());
    render(<PeoplePanel sessionId="ses_1" onChanged={noop} push={noop} confirm={confirmYes} />);
    await openManagement();
    expect(screen.queryByRole("button", { name: /全局识别/ })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("归人阈值")).not.toBeInTheDocument();
  });

  it("删除 a person (dialog confirmed) calls deletePerson then reloads + onChanged", async () => {
    vi.stubGlobal("fetch", mockFetch({ "/api/persons/per_a": { deleted: true } }));
    const confirmSpy = vi.fn(async () => true);
    const onChanged = vi.fn();
    render(<PeoplePanel sessionId={null} day={null} onChanged={onChanged} push={noop} pushAction={noop} confirm={confirmSpy} />);

    await openRoster();
    const hanRow = (await screen.findByText("沈青")).closest(".person-row") as HTMLElement;
    await userEvent.click(within(hanRow).getByRole("button", { name: /删除/ }));

    await waitFor(() => expect(confirmSpy).toHaveBeenCalled());
    await waitFor(() => {
      const calls = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((c) => ({ url: String(c[0]), init: c[1] as RequestInit | undefined }));
      const del = calls.find((c) => c.url === "/api/persons/per_a" && c.init?.method === "DELETE");
      expect(del).toBeTruthy();
    });
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
  });

  it("does not delete when the dialog is declined", async () => {
    vi.stubGlobal("fetch", mockFetch({ "/api/persons/per_a": { deleted: true } }));
    const confirmNo = vi.fn(async () => false);
    render(<PeoplePanel sessionId={null} day={null} onChanged={noop} push={noop} pushAction={noop} confirm={confirmNo} />);

    await openRoster();
    const hanRow = (await screen.findByText("沈青")).closest(".person-row") as HTMLElement;
    await userEvent.click(within(hanRow).getByRole("button", { name: /删除/ }));

    await waitFor(() => expect(confirmNo).toHaveBeenCalled());
    const calls = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((c) => ({ url: String(c[0]), init: c[1] as RequestInit | undefined }));
    expect(calls.find((c) => c.url === "/api/persons/per_a" && c.init?.method === "DELETE")).toBeUndefined();
  });

  it("hides the 删除 button for a 本人 (is_self) person", async () => {
    const withSelf = [
      { person_id: "per_self", display_name: "我", person_type: "self", is_self: 1, enrolled: true, attributed_count: 3, manual_count: 3 },
      ...people
    ];
    vi.stubGlobal("fetch", mockFetch({ "/api/people": { people: withSelf } }));
    render(<PeoplePanel sessionId={null} day={null} onChanged={noop} push={noop} pushAction={noop} confirm={confirmYes} />);

    await openRoster();
    const selfRow = (await screen.findByText("我")).closest(".person-row") as HTMLElement;
    expect(within(selfRow).queryByRole("button", { name: /删除/ })).toBeNull();
    // a normal person still has the delete button.
    const hanRow = screen.getByText("沈青").closest(".person-row") as HTMLElement;
    expect(within(hanRow).getByRole("button", { name: /删除/ })).toBeInTheDocument();
  });

  it("新建人物 creates a person then reloads the list", async () => {
    vi.stubGlobal(
      "fetch",
      mockFetch({ "/api/persons": { person_id: "per_c", display_name: "王芳", person_type: "other", is_self: 0 } })
    );
    render(<PeoplePanel sessionId={null} day={null} onChanged={noop} push={noop} pushAction={noop} confirm={confirmYes} />);

    await openManagement();
    await userEvent.type(screen.getByLabelText("新建人物"), "王芳");
    await userEvent.click(screen.getByRole("button", { name: /新建/ }));

    await waitFor(() => {
      const calls = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((c) => ({ url: String(c[0]), init: c[1] as RequestInit | undefined }));
      const create = calls.find((c) => c.url === "/api/persons" && c.init?.method === "POST");
      expect(create).toBeTruthy();
      expect(JSON.parse(String(create!.init!.body)).display_name).toBe("王芳");
    });
  });

  // --- 非发言人 (non_speaker / 噪音·多人) class ---
  it("renders non_speaker people in a separate 非发言人 group WITHOUT a 登记声纹 button", async () => {
    const withNoise: PersonRow[] = [
      ...people,
      { person_id: "per_noise", display_name: "噪音/多人", person_type: "non_speaker", is_self: 0, enrolled: false, attributed_count: 7, manual_count: 2 }
    ];
    vi.stubGlobal("fetch", mockFetch({ "/api/people": { people: withNoise } }));
    render(<PeoplePanel sessionId={null} day={null} onChanged={noop} push={noop} pushAction={noop} confirm={confirmYes} />);

    await openRoster();
    await openManagement();
    // The non_speaker person lives in the dedicated 非发言人 group, not the normal roster.
    const noiseRow = (await screen.findByText("噪音/多人")).closest(".person-row") as HTMLElement;
    expect(noiseRow.closest(".people-nonspeakers")).toBeTruthy();
    // No 登记声纹 — they are not a voiceprint identity.
    expect(within(noiseRow).queryByRole("button", { name: /登记声纹/ })).toBeNull();
    // Normal people are NOT inside that group.
    const hanRow = screen.getByText("沈青").closest(".person-row") as HTMLElement;
    expect(hanRow.closest(".people-nonspeakers")).toBeNull();
  });

  it("'+ 噪音/多人 类别' button creates a non_speaker person when none exists yet", async () => {
    vi.stubGlobal(
      "fetch",
      mockFetch({ "/api/persons": { person_id: "per_noise", display_name: "噪音/多人", person_type: "non_speaker", is_self: 0 } })
    );
    render(<PeoplePanel sessionId={null} day={null} onChanged={noop} push={noop} pushAction={noop} confirm={confirmYes} />);

    await openManagement();
    await userEvent.click(screen.getByRole("button", { name: /噪音\/多人 类别/ }));

    await waitFor(() => {
      const calls = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((c) => ({ url: String(c[0]), init: c[1] as RequestInit | undefined }));
      const create = calls.find((c) => c.url === "/api/persons" && c.init?.method === "POST");
      expect(create).toBeTruthy();
      const body = JSON.parse(String(create!.init!.body));
      expect(body.display_name).toBe("噪音/多人");
      expect(body.person_type).toBe("non_speaker");
    });
  });

  it("hides the '+ 噪音/多人 类别' button when a non_speaker person already exists", async () => {
    const withNoise: PersonRow[] = [
      ...people,
      { person_id: "per_noise", display_name: "噪音/多人", person_type: "non_speaker", is_self: 0, enrolled: false, attributed_count: 0, manual_count: 0 }
    ];
    vi.stubGlobal("fetch", mockFetch({ "/api/people": { people: withNoise } }));
    render(<PeoplePanel sessionId={null} day={null} onChanged={noop} push={noop} pushAction={noop} confirm={confirmYes} />);

    await openManagement();
    await screen.findByText("噪音/多人");
    expect(screen.queryByRole("button", { name: /\+ 噪音\/多人 类别/ })).toBeNull();
  });
});
