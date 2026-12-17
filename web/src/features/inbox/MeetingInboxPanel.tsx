// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api/client";
import type {
  AvailableMeetingRecording,
  ContextCoverageOverview,
  ContextRoute,
  DingTalkPrior,
  IdentityCandidate,
  LabelGuardWarning,
  MeetingContextPack,
  MeetingDetail,
  MeetingExportHistory,
  MeetingPart,
  MeetingScopeOptions,
  MeetingSummary,
  ObsidianMeetingContext,
  Person,
  SegmentSuggestionCandidate,
} from "../../api/types";
import { Icon } from "../../components/Icon";
import { Select } from "../../components/ui/Select";
import { LabelGuardDialog } from "../speakers/LabelGuardDialog";
import { clockOfDay } from "../../lib/format";
import { personOptions } from "../../lib/personSearch";
import { useSegmentAudio } from "../../hooks/useSegmentAudio";

type Push = (title: string, message?: string, tone?: "success" | "error") => void;
const hhmm = (value: string | null | undefined) => value?.slice(11, 16) || "";
const stamp = (value: string | null | undefined) => clockOfDay(value) || "时间未知";

/** Render lightweight inline markdown from Obsidian hot.md lines without raw ** / ` / [[]] noise. */
function renderHotLine(raw: string) {
  let text = raw.trim();
  let section: string | null = null;
  const secMatch = text.match(/^\[([^\]]+)\]\s*(.*)$/);
  if (secMatch) {
    section = secMatch[1];
    text = secMatch[2].replace(/^[-*]\s+/, "");
  } else {
    text = text.replace(/^[-*]\s+/, "");
  }
  const tokens = text.split(/(\*\*[^*]+\*\*|`[^`]+`|\[\[[^\]]+\]\])/g);
  return (
    <>
      {section ? <span className="obsidian-hot-section">{section}</span> : null}
      {tokens.map((tok, i) => {
        if (!tok) return null;
        if (tok.startsWith("**") && tok.endsWith("**")) {
          return <strong key={i}>{tok.slice(2, -2)}</strong>;
        }
        if (tok.startsWith("`") && tok.endsWith("`")) {
          return <code key={i}>{tok.slice(1, -1)}</code>;
        }
        if (tok.startsWith("[[") && tok.endsWith("]]")) {
          const label = tok.slice(2, -2).split("|").pop() || tok.slice(2, -2);
          return (
            <span key={i} className="obsidian-hot-wikilink">
              {label}
            </span>
          );
        }
        return <span key={i}>{tok}</span>;
      })}
    </>
  );
}

const ROUTE_META: Array<{ value: ContextRoute; label: string; short: string; tone?: string }> = [
  { value: "unreviewed", label: "未分类", short: "未分类" },
  { value: "work_internal", label: "内部研发", short: "内部研发", tone: "accent" },
  { value: "work_external", label: "对外交流", short: "对外交流", tone: "info" },
  { value: "course", label: "外部课程", short: "课程", tone: "purple" },
  { value: "private_excluded", label: "私人排除", short: "私人排除", tone: "muted" },
  { value: "low_value_excluded", label: "低价值排除", short: "低价值", tone: "muted" },
];

const ROUTE_LABEL_MAP: Record<string, string> = Object.fromEntries(ROUTE_META.map((r) => [r.value, r.short]));

const KNOWLEDGE_LABELS: Record<string, string> = {
  published: "已沉淀知识库",
  partially_published: "部分沉淀",
  referenced_unverified: "笔记待核验",
  needs_reconstruction: "待知识整理",
  excluded: "已排除沉淀",
  waiting_route_resolution: "待分类",
};

/** The left-hand item and all right-hand operations use the same meeting scope. */
export function MeetingInboxPanel({
  push,
  onOpenWorkbench,
  initialSessionId,
  filterDay,
  onClearFilterDay,
  onPendingChange,
  focusMeetingId,
  focusSegmentId,
  focusNonce,
  onLegacyFallback,
}: {
  push: Push;
  onOpenWorkbench?: (sessionId: string) => void;
  initialSessionId?: string | null;
  filterDay?: string | null;
  onClearFilterDay?: () => void;
  onPendingChange?: (count: number) => void;
  focusMeetingId?: string | null;
  focusSegmentId?: string | null;
  focusNonce?: number;
  onLegacyFallback?: () => void;
}) {
  const [items, setItems] = useState<MeetingSummary[] | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<MeetingDetail | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [persons, setPersons] = useState<Person[]>([]);
  const [peopleError, setPeopleError] = useState<string | null>(null);
  const [coverage, setCoverage] = useState<ContextCoverageOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [batchBusy, setBatchBusy] = useState(false);
  const [syncingPriors, setSyncingPriors] = useState(false);
  const [total, setTotal] = useState<number | null>(null);
  const [pendingTotal, setPendingTotal] = useState<number | null>(null);
  const [listQuery, setListQuery] = useState("");
  const [routeFilter, setRouteFilter] = useState<string>("all");
  const selectedRef = useRef(selected);
  selectedRef.current = selected;
  const busyRef = useRef(busy);
  busyRef.current = busy;
  const legacyFallbackRef = useRef(onLegacyFallback);
  legacyFallbackRef.current = onLegacyFallback;
  const sequence = useRef(0);
  const audio = useSegmentAudio();

  const loadList = useCallback(async () => {
    const result = await api.meetings(500);
    if (!Array.isArray(result?.meetings)) {
      legacyFallbackRef.current?.();
      return;
    }
    const next = result.meetings;
    setItems(next);
    const pending =
      result.pending ??
      next.filter((item) => !item.finalized?.current && (!item.legacy_finalized || !!item.finalized)).length;
    setPendingTotal(pending);
    setTotal(result.total ?? next.length);
    onPendingChange?.(pending);
    setError(null);
    setSelected((current) => {
      if (current && next.some((item) => item.meeting_id === current)) return current;
      const initial = initialSessionId
        ? next.find((item) => item.parts.some((part) => part.session_id === initialSessionId))
        : undefined;
      return (
        initial?.meeting_id ??
        next.find((item) => !item.finalized?.current && (!item.legacy_finalized || !!item.finalized))?.meeting_id ??
        next[0]?.meeting_id ??
        null
      );
    });
  }, [initialSessionId, onPendingChange]);

  const loadDetail = useCallback(async (id: string) => {
    const request = ++sequence.current;
    const value = await api.meeting(id);
    if (request === sequence.current && selectedRef.current === id) {
      setDetail(value);
      setDetailError(null);
    }
    return value;
  }, []);

  const loadPeople = useCallback(async () => {
    try {
      const result = await api.persons();
      setPersons(result.persons ?? []);
      setPeopleError(null);
    } catch (err) {
      setPeopleError(err instanceof Error ? err.message : "人物名单读取失败");
    }
  }, []);

  const loadCoverage = useCallback(async () => {
    try {
      const data = await api.contextCoverage();
      if (data && data.corpus) setCoverage(data);
    } catch {
      /* optional overview metrics */
    }
  }, []);

  useEffect(() => {
    let alive = true;
    void loadList().catch((err: unknown) => {
      if (!alive) return;
      if (legacyFallbackRef.current && err instanceof Error && /404|Not Found/i.test(err.message)) {
        legacyFallbackRef.current();
        return;
      }
      setError(err instanceof Error ? err.message : "读取失败");
    });
    void loadPeople();
    void loadCoverage();
    return () => {
      alive = false;
      sequence.current++;
    };
  }, [loadList, loadPeople, loadCoverage]);

  useEffect(() => {
    setDetail(null);
    setDetailError(null);
    if (!selected) return;
    void loadDetail(selected).catch((err: unknown) => {
      if (selectedRef.current === selected) setDetailError(err instanceof Error ? err.message : "读取失败");
    });
  }, [selected, loadDetail]);

  // When a sidebar day filter arrives, jump selection into that day if current meeting isn't on that day.
  useEffect(() => {
    if (!filterDay || !items) return;
    const match = items.find((item) => item.date_key === filterDay);
    if (match && !items.some((item) => item.meeting_id === selectedRef.current && item.date_key === filterDay)) {
      setSelected(match.meeting_id);
    }
  }, [filterDay, items]);

  // When an audio-anchor deep link (#play=<segment_id>) resolves, jump straight to that meeting.
  useEffect(() => {
    if (!focusMeetingId) return;
    setListQuery("");
    setRouteFilter("all");
    setSelected(focusMeetingId);
  }, [focusMeetingId, focusNonce]);

  // Refresh another browser's changes without interrupting an in-flight action (throttled).
  const lastRefreshAt = useRef(0);
  useEffect(() => {
    const refresh = () => {
      if (document.visibilityState === "hidden" || busyRef.current) return;
      const now = Date.now();
      if (now - lastRefreshAt.current < 15000) return;
      lastRefreshAt.current = now;
      void loadList().catch(() => undefined);
      if (selectedRef.current) void loadDetail(selectedRef.current).catch(() => undefined);
    };
    window.addEventListener("focus", refresh);
    const timer = window.setInterval(refresh, 45000);
    return () => {
      window.removeEventListener("focus", refresh);
      window.clearInterval(timer);
    };
  }, [loadDetail, loadList]);

  const act = async (fn: (current: MeetingDetail) => Promise<MeetingDetail>, success: string) => {
    if (!detail || busy) return false;
    const id = detail.meeting_id;
    setBusy(true);
    try {
      const next = await fn(detail);
      sequence.current++;
      if (selectedRef.current === id) setDetail(next);
      push(success, undefined, "success");
      await loadList();
      void loadPeople();
      return true;
    } catch (err) {
      push("操作未完成", err instanceof Error ? err.message : String(err), "error");
      if (selectedRef.current === id) await loadDetail(id).catch(() => undefined);
      await loadList().catch(() => undefined);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const finalize = async () => {
    if (!detail || busy) return;
    const id = detail.meeting_id;
    setBusy(true);
    try {
      const result = await api.finalizeMeeting(id, detail.revision);
      push("整场会议已定稿并导出", `${result.segment_count} 段已导出`, "success");
      await loadDetail(id);
      await loadList();
      void loadCoverage();
    } catch (err) {
      push("定稿失败", err instanceof Error ? err.message : String(err), "error");
      await loadDetail(id).catch(() => undefined);
    } finally {
      setBusy(false);
    }
  };

  const finalizeReady = async () => {
    setBatchBusy(true);
    try {
      const result = await api.finalizeReadyMeetings();
      push(
        result.finalized.length ? "已导出就绪会议" : "暂时没有可导出的会议",
        `${result.finalized.length} 场已导出，${result.skipped.length} 场待处理`,
        result.finalized.length ? "success" : undefined
      );
      await loadList();
      if (selectedRef.current) await loadDetail(selectedRef.current);
      void loadCoverage();
    } catch (err) {
      push("批量导出失败", err instanceof Error ? err.message : String(err), "error");
    } finally {
      setBatchBusy(false);
    }
  };

  const syncPriors = async () => {
    setSyncingPriors(true);
    try {
      const ics = await api.syncIcsCalendar({ days_back: 14 });
      if (ics.sources_loaded.length > 0 || ics.fetched > 0) {
        push(
          "日历先验已同步",
          `从 ${ics.sources_loaded.length} 个 ICS 日历源拉取 ${ics.fetched} 条日程 · 库内共 ${ics.total_priors} 条先验`,
          "success"
        );
        void loadCoverage();
        if (selectedRef.current) await loadDetail(selectedRef.current).catch(() => undefined);
        return;
      }
      const res = await api.syncDingTalkPriors(14);
      const minFetched = res.minutes?.fetched ?? 0;
      const detailText =
        minFetched > 0
          ? `拉取 ${res.fetched} 条日程 · ${minFetched} 条听记 · 库内共 ${res.total_priors} 条先验`
          : `拉取 ${res.fetched} 条日程 · 库内共 ${res.total_priors} 条先验`;
      push("日程先验已同步", detailText, "success");
      void loadCoverage();
      if (selectedRef.current) await loadDetail(selectedRef.current).catch(() => undefined);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      push(
        "未检测到可同步的外部日历源",
        msg.includes("dws") ? "可点击顶栏「导入日程」直接上传 .ics 文件，或在配置中设置 ics_prior_paths" : msg,
        "error"
      );
    } finally {
      setSyncingPriors(false);
    }
  };

  if (error && !items) {
    return (
      <section className="card inbox-empty">
        <h2>会议列表读取失败</h2>
        <p>{error}</p>
        <button type="button" onClick={() => void loadList()}>重试</button>
      </section>
    );
  }
  if (!items) {
    return (
      <section className="card inbox-empty">
        <h2>读取会议…</h2>
      </section>
    );
  }

  const normalizedQuery = listQuery.trim().toLowerCase();
  const visibleItems = items.filter((item) => {
    if (filterDay && item.date_key !== filterDay) return false;
    const route = item.context_route || "unreviewed";
    if (routeFilter === "excluded") {
      if (route !== "private_excluded" && route !== "low_value_excluded") return false;
    } else if (routeFilter !== "all" && route !== routeFilter) {
      return false;
    }
    if (normalizedQuery) {
      const haystack = `${item.title} ${item.date_key} ${hhmm(item.started_at)} ${ROUTE_LABEL_MAP[route] || ""}`.toLowerCase();
      if (!haystack.includes(normalizedQuery)) return false;
    }
    return true;
  });

  const pending = visibleItems.filter((item) => !item.finalized?.current && (!item.legacy_finalized || !!item.finalized));
  const legacy = visibleItems.filter((item) => !item.finalized && item.legacy_finalized);
  const done = visibleItems.filter((item) => item.finalized?.current);

  const embedPct =
    coverage && coverage.corpus.active_segments > 0
      ? Math.round((coverage.corpus.embedded_segments / coverage.corpus.active_segments) * 100)
      : null;

  return (
    <div className="tab-page inbox-layout">
      <header className="inbox-hero page-band">
        <div className="inbox-hero-copy">
          <span className="inbox-kicker num">CONTEXT STUDIO · 录音 → 逻辑会议 → 可验证上下文</span>
          <h1>收件箱</h1>
          <p>按会议确认录音边界、出席身份与用途路由，一键生成可核验的上下文包并沉淀至知识库。</p>
        </div>
        <div className="inbox-totals" aria-label="收件箱统计">
          <span className={pendingTotal ? "is-pending" : "is-clear"}>
            <b className="num">{pendingTotal ?? pending.length}</b>
            <small>待处理</small>
          </span>
          <span>
            <b className="num">{total ?? items.length}</b>
            <small>全部会议</small>
          </span>
          {embedPct !== null ? (
            <span>
              <b className="num">{embedPct}%</b>
              <small>声纹覆盖</small>
            </span>
          ) : null}
          <div className="inbox-hero-btns">
            <button
              type="button"
              className="ghost ghost-sm"
              disabled={syncingPriors}
              aria-busy={syncingPriors}
              onClick={() => void syncPriors()}
              title="从本地配置的 .ics / CalDAV 日历或可选 CLI 插件只读拉取近 14 天日程作为标题与参会人先验"
            >
              {syncingPriors ? "同步中…" : "同步日程先验"}
            </button>
            {items.some((item) => !item.finalized?.current && (!item.legacy_finalized || !!item.finalized)) ? (
              <button
                type="button"
                className="primary"
                disabled={batchBusy}
                aria-busy={batchBusy}
                onClick={() => void finalizeReady()}
              >
                {batchBusy ? "正在导出…" : "导出全部已就绪"}
              </button>
            ) : null}
          </div>
        </div>
      </header>

      <div className="inbox-workspace page-body">
        <aside className="inbox-index" aria-label="会议时间轴">
          <header className="inbox-index-head">
            <div>
              <span className="inbox-record-dot" aria-hidden />
              <strong>会议时间轴</strong>
            </div>
            <span className="dim num">{visibleItems.length}/{items.length} 场</span>
          </header>
          <div className="inbox-index-filters">
            <input
              type="search"
              aria-label="筛选会议时间轴"
              placeholder="搜索标题或日期…"
              value={listQuery}
              onChange={(e) => setListQuery(e.target.value)}
            />
            {filterDay ? (
              <div className="inbox-day-chip">
                <span className="num">日期：{filterDay}</span>
                <button type="button" className="ghost ghost-sm" aria-label="清除日期筛选" onClick={() => onClearFilterDay?.()}>
                  ×
                </button>
              </div>
            ) : null}
            <div className="inbox-route-pills" role="group" aria-label="按用途筛选">
              {[
                { id: "all", label: "全部" },
                { id: "unreviewed", label: "未分类" },
                { id: "work_internal", label: "内部" },
                { id: "work_external", label: "对外" },
                { id: "excluded", label: "排除" },
              ].map((pill) => (
                <button
                  key={pill.id}
                  type="button"
                  className={`inbox-route-pill${routeFilter === pill.id ? " is-active" : ""}`}
                  aria-pressed={routeFilter === pill.id}
                  onClick={() => setRouteFilter(pill.id)}
                >
                  {pill.label}
                </button>
              ))}
            </div>
          </div>

          <div className="inbox-index-scroll panel-scroll">
            {[
              { title: "待处理", rows: pending },
              { title: "历史录音已定稿", rows: legacy },
              { title: "会议已定稿", rows: done },
            ].map((group) =>
              group.rows.length ? (
                <section className="inbox-index-section" key={group.title} aria-label={`${group.title}会议`}>
                  <div className="inbox-index-label">
                    <span>{group.title}</span>
                    <span className="num">{group.rows.length}</span>
                  </div>
                  {group.rows.map((item) => {
                    const route = item.context_route || "unreviewed";
                    return (
                      <button
                        type="button"
                        key={item.meeting_id}
                        className={`inbox-session-row${selected === item.meeting_id ? " is-selected" : ""}`}
                        aria-pressed={selected === item.meeting_id}
                        onClick={() => setSelected(item.meeting_id)}
                      >
                        <span className="inbox-tape" aria-hidden>
                          <span />
                        </span>
                        <span className="inbox-session-copy">
                          <span className="inbox-session-overline">
                            <span>{item.date_key.slice(5)}</span>
                            <span className="num">
                              {hhmm(item.started_at)}—{hhmm(item.ended_at)}
                            </span>
                          </span>
                          <strong>{item.title}</strong>
                          <span className="inbox-session-meta">
                            <span>{item.segment_count.toLocaleString()} 段</span>
                            <span>{item.recording_count} 录</span>
                            {route !== "unreviewed" ? (
                              <span className={`inbox-route-tag is-${route}`}>{ROUTE_LABEL_MAP[route] || route}</span>
                            ) : null}
                            {item.finalized && !item.finalized.current ? (
                              <span className="warn">需重定稿</span>
                            ) : item.legacy_finalized && !item.finalized ? (
                              <span>历史已定稿</span>
                            ) : null}
                          </span>
                        </span>
                        <span
                          className={`inbox-row-status ${item.finalized?.current ? "done" : "pending"}`}
                          aria-label={item.finalized?.current ? "已定稿" : "待定稿"}
                        />
                      </button>
                    );
                  })}
                </section>
              ) : null
            )}
            {visibleItems.length === 0 ? (
              <p className="dim inbox-filter-empty">当前筛选条件下没有匹配会议。</p>
            ) : null}
          </div>
        </aside>

        {!selected ? (
          <section className="card inbox-empty">
            <h2>暂无会议</h2>
            <p>导入录音后会在这里显示。</p>
          </section>
        ) : detailError && (!detail || detail.meeting_id !== selected) ? (
          <section className="card inbox-empty">
            <h2>会议读取失败</h2>
            <p>{detailError}</p>
            <button
              type="button"
              onClick={() =>
                void loadDetail(selected).catch((err: unknown) =>
                  setDetailError(err instanceof Error ? err.message : "读取失败")
                )
              }
            >
              重试
            </button>
          </section>
        ) : !detail || detail.meeting_id !== selected ? (
          <section className="card inbox-empty">
            <h2>读取会议…</h2>
          </section>
        ) : (
          <MeetingWorkspace
            detail={detail}
            persons={persons}
            peopleError={peopleError}
            onRetryPeople={loadPeople}
            busy={busy}
            audio={audio}
            push={push}
            act={act}
            finalize={finalize}
            onOpenWorkbench={onOpenWorkbench}
            focusSegmentId={focusMeetingId === detail.meeting_id ? focusSegmentId : null}
            focusNonce={focusNonce}
          />
        )}
      </div>
    </div>
  );
}

function ContextPipelineRail({ detail }: { detail: MeetingDetail }) {
  const scopeOk = detail.state === "accepted" && !detail.needs_scope_review && detail.segment_count > 0;
  const identityOk = detail.gate.present_count > 0 && detail.gate.unresolved_candidate_count === 0;
  const finalizedOk = !!detail.finalized?.current;
  const knowledgeOk = detail.knowledge_state === "published";

  const steps = [
    { label: "录音转写", done: detail.segment_count > 0 },
    { label: "边界确认", done: scopeOk },
    { label: "身份核对", done: identityOk },
    { label: "定稿导出", done: finalizedOk },
    { label: KNOWLEDGE_LABELS[detail.knowledge_state || ""] || "知识沉淀", done: knowledgeOk },
  ];
  const currentIdx = steps.findIndex((s) => !s.done);

  return (
    <ol className="context-rail" aria-label="上下文进度">
      {steps.map((step, i) => {
        const cls = step.done ? "is-done" : i === currentIdx ? "is-current" : "is-pending";
        return (
          <li key={step.label} className={`context-rail-step ${cls}`}>
            <span className="context-rail-dot num" aria-hidden>
              {step.done ? "✓" : i + 1}
            </span>
            <span>{step.label}</span>
          </li>
        );
      })}
    </ol>
  );
}

function MeetingWorkspace({
  detail,
  persons,
  peopleError,
  onRetryPeople,
  busy,
  audio,
  push,
  act,
  finalize,
  onOpenWorkbench,
  focusSegmentId,
  focusNonce,
}: {
  detail: MeetingDetail;
  persons: Person[];
  peopleError: string | null;
  onRetryPeople: () => Promise<void>;
  busy: boolean;
  audio: ReturnType<typeof useSegmentAudio>;
  push: Push;
  act: (fn: (current: MeetingDetail) => Promise<MeetingDetail>, success: string) => Promise<boolean>;
  finalize: () => Promise<void>;
  onOpenWorkbench?: (sessionId: string) => void;
  focusSegmentId?: string | null;
  focusNonce?: number;
}) {
  const [available, setAvailable] = useState<AvailableMeetingRecording[] | null>(null);
  const [loadingAvailable, setLoadingAvailable] = useState(false);
  const [scopeOptions, setScopeOptions] = useState<MeetingScopeOptions | null>(null);
  const [exportHistory, setExportHistory] = useState<MeetingExportHistory[] | null>(null);
  const [newPerson, setNewPerson] = useState("");
  const [editingTitle, setEditingTitle] = useState(false);
  const [titleDraft, setTitleDraft] = useState(detail.title);
  const [pack, setPack] = useState<MeetingContextPack | null>(null);
  const [loadingPack, setLoadingPack] = useState(false);
  const [obsCtx, setObsCtx] = useState<ObsidianMeetingContext | null>(null);

  useEffect(() => {
    setAvailable(null);
    setScopeOptions(null);
    setExportHistory(null);
    setNewPerson("");
    setEditingTitle(false);
    setTitleDraft(detail.title);
    setPack(null);
  }, [detail.meeting_id, detail.finalized?.finalized_at, detail.title]);

  useEffect(() => {
    let alive = true;
    setObsCtx(null);
    void api
      .obsidianMeetingContext(detail.meeting_id)
      .then((res) => {
        if (alive && res && typeof res.vault_configured === "boolean") setObsCtx(res);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [detail.meeting_id, detail.revision]);

  const contacts = useMemo(
    () => persons.filter((person) => person.person_type === "contact" || person.person_type === "self"),
    [persons]
  );
  const contactOptions = useMemo(
    () =>
      personOptions(
        contacts.map((c) => ({ ...c, enrolled: false, attributed_count: 0, manual_count: 0 }))
      ),
    [contacts]
  );

  const unaccepted = detail.segments.filter(
    (segment) =>
      segment.meeting_identity === "unknown" &&
      !segment.unknown_accepted &&
      !(
        segment.person_id &&
        ["contact", "self"].includes(segment.person_type || "") &&
        ["manual", "reviewed"].includes(segment.override_source || "")
      )
  );

  const loadAvailable = async () => {
    setLoadingAvailable(true);
    try {
      setAvailable((await api.meetingAvailable(detail.meeting_id)).recordings);
    } catch (err) {
      push("录音列表读取失败", err instanceof Error ? err.message : String(err), "error");
    } finally {
      setLoadingAvailable(false);
    }
  };

  const togglePack = async () => {
    if (pack) {
      setPack(null);
      return;
    }
    setLoadingPack(true);
    try {
      setPack(await api.meetingContextPack(detail.meeting_id));
    } catch (err) {
      push("上下文包生成失败", err instanceof Error ? err.message : String(err), "error");
    } finally {
      setLoadingPack(false);
    }
  };

  const copyPackJson = async () => {
    if (!pack) return;
    try {
      await navigator.clipboard.writeText(JSON.stringify(pack, null, 2));
      push("上下文包 JSON 已复制", "可直接粘贴给 Antigravity 或其他 Agent", "success");
    } catch {
      push("复制失败", "请手动展开并复制", "error");
    }
  };

  const saveTitle = async () => {
    const clean = titleDraft.trim();
    if (!clean || clean === detail.title) {
      setEditingTitle(false);
      setTitleDraft(detail.title);
      return;
    }
    const ok = await act((d) => api.updateMeeting(d.meeting_id, { title: clean }), "会议标题已更新");
    if (ok) setEditingTitle(false);
  };

  const currentRoute: ContextRoute = detail.context_route || "unreviewed";
  const firstSessionId = detail.parts[0]?.session_id ?? null;

  return (
    <div className="inbox-meeting-workspace panel-scroll meeting-workspace" aria-label={`${detail.title}完整会议`}>
      <section className="inbox-meeting-summary card">
        <div className="meeting-summary-top">
          <div className="meeting-summary-title-block">
            <span className="inbox-detail-overline num">
              {detail.started_at?.slice(0, 10)} · {hhmm(detail.started_at)}—{hhmm(detail.ended_at)}
            </span>
            {editingTitle ? (
              <form
                className="meeting-title-edit"
                onSubmit={(e) => {
                  e.preventDefault();
                  void saveTitle();
                }}
              >
                <input
                  aria-label="编辑会议标题"
                  value={titleDraft}
                  autoFocus
                  disabled={busy}
                  onChange={(e) => setTitleDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Escape") {
                      setEditingTitle(false);
                      setTitleDraft(detail.title);
                    }
                  }}
                />
                <button type="submit" className="primary" disabled={busy || !titleDraft.trim()}>
                  保存
                </button>
                <button
                  type="button"
                  className="ghost ghost-sm"
                  disabled={busy}
                  onClick={() => {
                    setEditingTitle(false);
                    setTitleDraft(detail.title);
                  }}
                >
                  取消
                </button>
              </form>
            ) : (
              <div className="meeting-title-row">
                <h2>{detail.title}</h2>
                <button
                  type="button"
                  className="ghost ghost-sm"
                  disabled={busy}
                  onClick={() => {
                    setTitleDraft(detail.title);
                    setEditingTitle(true);
                  }}
                >
                  重命名
                </button>
              </div>
            )}
            <p className="dim">
              {detail.segment_count.toLocaleString()} 段发言 · {detail.parts.length} 段录音
            </p>
          </div>

          <div className="meeting-studio-actions">
            {firstSessionId && onOpenWorkbench ? (
              <button
                type="button"
                className="ghost ghost-sm"
                onClick={() => onOpenWorkbench(firstSessionId)}
                title="在声纹星图中查看和框选本场发言"
              >
                <Icon name="mic" /> 声纹星图定位
              </button>
            ) : null}
            <button
              type="button"
              className={`ghost ghost-sm${pack ? " is-active" : ""}`}
              disabled={loadingPack}
              onClick={() => void togglePack()}
              title="生成带实名/匿名证据契约的 Antigravity 结构化上下文包"
            >
              {loadingPack ? "打包中…" : pack ? "收起上下文包" : "Antigravity 上下文包"}
            </button>
          </div>
        </div>

        <ContextPipelineRail detail={detail} />

        {/* Context Route Selector */}
        <div className="meeting-route-bar" role="group" aria-label="上下文用途分类">
          <span className="meeting-route-bar-label">用途路由</span>
          {ROUTE_META.map((r) => (
            <button
              key={r.value}
              type="button"
              className={`meeting-route-btn${currentRoute === r.value ? " is-active" : ""}`}
              aria-pressed={currentRoute === r.value}
              disabled={busy}
              onClick={() => {
                if (r.value !== currentRoute) {
                  void act((d) => api.updateMeeting(d.meeting_id, { context_route: r.value }), `用途已设为「${r.label}」`);
                }
              }}
            >
              {r.label}
            </button>
          ))}
        </div>

        {/* Calendar Priors Card (ICS / CalDAV / optional DingTalk) */}
        {detail.dingtalk_priors && detail.dingtalk_priors.length > 0 ? (
          <div className="meeting-priors-card" aria-label="日程先验参考">
            <div className="meeting-priors-head">
              <span className="meeting-priors-kicker num">
                {detail.dingtalk_priors.every((p) => p.source === "ics_calendar")
                  ? "CALENDAR PRIOR (ICS) · 仅作参考，不证明实际出席"
                  : detail.dingtalk_priors.some((p) => p.source === "ics_calendar")
                    ? "CALENDAR PRIOR · 仅作参考，不证明实际出席"
                    : "DINGTALK PRIOR · 仅作参考，不证明实际出席"}
              </span>
            </div>
            {detail.dingtalk_priors.map((prior: DingTalkPrior) => (
              <div key={prior.prior_id} className="meeting-prior-row">
                <div className="meeting-prior-copy">
                  <strong>{prior.title}</strong>
                  <span className="dim num">
                    {hhmm(prior.started_at)}—{hhmm(prior.ended_at)} · 重叠 {prior.overlap_minutes} 分钟
                  </span>
                  {prior.attendees.length > 0 ? (
                    <span className="meeting-prior-attendees">
                      受邀：{prior.attendees.slice(0, 8).map((a) => a.name).join("、")}
                      {prior.attendees.length > 8 ? ` 等 ${prior.attendees.length} 人` : ""}
                    </span>
                  ) : null}
                </div>
                <button
                  type="button"
                  className="ghost ghost-sm"
                  disabled={busy || prior.title === detail.title}
                  onClick={() =>
                    void act((d) => api.updateMeeting(d.meeting_id, { title: prior.title }), "已套用日程标题")
                  }
                >
                  套用日程标题
                </button>
              </div>
            ))}
          </div>
        ) : null}

        {/* Obsidian Bidirectional Cognitive Context Card */}
        {obsCtx?.vault_configured &&
        (obsCtx.existing_notes.length > 0 ||
          obsCtx.participant_cards.length > 0 ||
          obsCtx.matched_hubs.length > 0 ||
          obsCtx.hot_md.matched_lines.length > 0) ? (
          <div className="meeting-obsidian-card" aria-label="Obsidian 认知联结">
            <div className="meeting-obsidian-head">
              <span className="meeting-obsidian-kicker num">
                OBSIDIAN BRIDGE · {obsCtx.vault_name || "知识库"} 双向认知联结
              </span>
              {obsCtx.hot_md.obsidian_uri ? (
                <a className="meeting-obsidian-hotlink" href={obsCtx.hot_md.obsidian_uri}>
                  打开 hot.md{obsCtx.hot_md.updated ? ` (${obsCtx.hot_md.updated})` : ""} ↗
                </a>
              ) : null}
            </div>

            {obsCtx.existing_notes.length > 0 ? (
              <div className="meeting-obsidian-group">
                <small>已有沉淀笔记</small>
                <div className="meeting-obsidian-chips">
                  {obsCtx.existing_notes.map((note) => (
                    <a
                      key={note.relative_path}
                      className="obsidian-chip is-note"
                      href={note.obsidian_uri}
                      title={note.relative_path}
                    >
                      📄 {note.label} ↗
                    </a>
                  ))}
                </div>
              </div>
            ) : null}

            {obsCtx.participant_cards.length > 0 ? (
              <div className="meeting-obsidian-group">
                <small>人物模型卡片</small>
                <div className="meeting-obsidian-chips">
                  {obsCtx.participant_cards.map((card) => (
                    <a
                      key={card.relative_path}
                      className="obsidian-chip is-person"
                      href={card.obsidian_uri}
                      title={card.description || card.relative_path}
                    >
                      👤 {card.name}
                      {card.updated ? <span className="dim num"> · {card.updated.slice(5)}</span> : null} ↗
                    </a>
                  ))}
                </div>
              </div>
            ) : null}

            {obsCtx.matched_hubs.length > 0 ? (
              <div className="meeting-obsidian-group">
                <small>关联主题入口</small>
                <div className="meeting-obsidian-chips">
                  {obsCtx.matched_hubs.map((hub) => (
                    <a
                      key={hub.relative_path}
                      className="obsidian-chip is-hub"
                      href={hub.obsidian_uri}
                      title={hub.description || hub.relative_path}
                    >
                      ◈ {hub.name} ↗
                    </a>
                  ))}
                </div>
              </div>
            ) : null}

            {obsCtx.hot_md.matched_lines.length > 0 ? (
              <div className="meeting-obsidian-hot">
                <small>hot.md 近期关注匹配</small>
                <ul>
                  {obsCtx.hot_md.matched_lines.slice(0, 3).map((line, i) => (
                    <li key={i}>{renderHotLine(line)}</li>
                  ))}
                </ul>
              </div>
            ) : null}
          </div>
        ) : null}

        {/* Antigravity Context Pack Drawer */}
        {pack ? (
          <div className="context-pack-drawer" aria-label="Antigravity 上下文包预览">
            <div className="context-pack-head">
              <div>
                <strong className="num">{pack.schema_version}</strong>
                <span className="dim">
                  {" "}
                  · 实名验证 {pack.meeting.verified_segment_count} 段 · 匿名事实 {pack.meeting.anonymous_segment_count} 段 ·{" "}
                  {pack.turns.length} 轮对话
                </span>
              </div>
              <div className="context-pack-actions">
                <button type="button" className="primary" onClick={() => void copyPackJson()}>
                  复制 JSON
                </button>
                <a
                  className="context-pack-link"
                  href={`/api/context/meetings/${encodeURIComponent(detail.meeting_id)}/pack`}
                  target="_blank"
                  rel="noreferrer"
                >
                  打开原始接口 ↗
                </a>
              </div>
            </div>
            <p className="context-pack-contract">{pack.identity_contract}</p>
            <div className="context-pack-speakers">
              {Object.entries(pack.speaker_distribution)
                .slice(0, 10)
                .map(([name, cnt]) => (
                  <span key={name} className="context-pack-speaker-pill">
                    {name} <b className="num">{cnt}</b>
                  </span>
                ))}
            </div>
            {pack.meeting.existing_knowledge_notes.length > 0 ? (
              <div className="context-pack-notes dim">
                已有知识库笔记引用：{pack.meeting.existing_knowledge_notes.join(" · ")}
              </div>
            ) : null}
          </div>
        ) : null}

        {detail.finalized && !detail.finalized.current ? (
          <p className="meeting-stale" role="status">
            {detail.finalized.files_verified === false
              ? "导出文件缺失或发生变化，需要重新定稿。"
              : "会议内容或人物标注已更新，需要重新定稿。"}
          </p>
        ) : null}
        {detail.needs_scope_review || detail.state !== "accepted" ? (
          <div className="meeting-stale" role={detail.needs_scope_review ? "alert" : "status"}>
            {detail.needs_scope_review ? "录音内容或范围已变化，请核对后确认。" : "请核对哪些录音属于本场。"}
            {detail.can_confirm_scope ? (
              <button
                type="button"
                disabled={busy || !detail.segment_count}
                onClick={() => void act((d) => api.confirmMeetingScope(d.meeting_id, d.revision), "会议范围已确认")}
              >
                确认当前范围
              </button>
            ) : (
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  void api
                    .meetingScopeOptions(detail.meeting_id)
                    .then(setScopeOptions)
                    .catch((err: unknown) => push("范围读取失败", err instanceof Error ? err.message : String(err), "error"))
                }
              >
                重新选择范围
              </button>
            )}
          </div>
        ) : null}
        {scopeOptions ? (
          <ScopeRepair options={scopeOptions} busy={busy} act={act} onClose={() => setScopeOptions(null)} />
        ) : null}
        <div className="meeting-recordings-head">
          <h3>本场录音</h3>
          <button
            type="button"
            className="ghost ghost-sm"
            disabled={busy || loadingAvailable}
            onClick={() => void loadAvailable()}
          >
            {loadingAvailable ? "读取中…" : "加入录音段"}
          </button>
        </div>
        {detail.parts.length ? (
          detail.parts.map((part) => (
            <RecordingRow
              key={`${part.session_id}-${part.first_segment_id}-${part.last_segment_id}`}
              part={part}
              detail={detail}
              busy={busy}
              act={act}
            />
          ))
        ) : (
          <p className="dim">当前没有录音，加入录音后可继续审核。</p>
        )}
        {available ? (
          <div className="meeting-available">
            <strong>可加入的待审核录音</strong>
            {!available.length ? (
              <p className="dim">没有可加入的待审核录音。</p>
            ) : (
              available.map((candidate) => (
                <div key={`${candidate.meeting_id}-${candidate.part.first_segment_id}`}>
                  <span>
                    {candidate.title} · {hhmm(candidate.part.started_at)}—{hhmm(candidate.part.ended_at)} ·{" "}
                    {candidate.part.segment_count} 段
                  </span>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      void act(
                        async (d) =>
                          (
                            await api.meetingInclude(d.meeting_id, {
                              session_id: candidate.part.session_id,
                              first_segment_id: candidate.part.first_segment_id,
                              last_segment_id: candidate.part.last_segment_id,
                              expected_revision: d.revision,
                              source_meeting_id: candidate.meeting_id,
                              source_expected_revision: candidate.revision,
                            })
                          ).meeting,
                        "录音已加入本场"
                      ).then(() => setAvailable(null))
                    }
                  >
                    加入本场
                  </button>
                </div>
              ))
            )}
          </div>
        ) : null}
        {detail.legacy_exports?.length ? (
          <details className="meeting-legacy-exports">
            <summary>历史逐段导出（{detail.legacy_exports.length}）</summary>
            {detail.legacy_exports.map((item) => (
              <div key={item.session_id}>
                <span>
                  {hhmm(item.started_at)}—{hhmm(item.ended_at)}
                </span>
                {item.has_markdown ? (
                  <a href={api.meetingLegacyExportUrl(detail.meeting_id, item.session_id, "markdown")}>下载原文</a>
                ) : null}
                {item.has_json ? (
                  <a href={api.meetingLegacyExportUrl(detail.meeting_id, item.session_id, "json")}>下载 JSON</a>
                ) : null}
              </div>
            ))}
          </details>
        ) : null}
        {detail.finalized ? (
          <details
            className="meeting-legacy-exports"
            onToggle={(event) => {
              if (event.currentTarget.open && exportHistory === null) {
                void api
                  .meetingExportHistory(detail.meeting_id)
                  .then((result) => setExportHistory(result.exports))
                  .catch((err: unknown) =>
                    push("历史导出读取失败", err instanceof Error ? err.message : String(err), "error")
                  );
              }
            }}
          >
            <summary>查看整场定稿版本</summary>
            {exportHistory === null ? (
              <p>读取中…</p>
            ) : (
              exportHistory.map((item) => (
                <div key={item.version}>
                  <span>
                    {new Date(item.finalized_at).toLocaleString("zh-CN", { hour12: false })} · {item.segment_count} 段
                    {item.current ? " · 当前" : " · 历史"}
                  </span>
                  {item.files_verified ? (
                    <>
                      <a href={api.meetingExportUrl(detail.meeting_id, "markdown", item.version)}>下载原文</a>
                      <a href={api.meetingExportUrl(detail.meeting_id, "json", item.version)}>下载 JSON</a>
                    </>
                  ) : (
                    <span>文件不可用</span>
                  )}
                </div>
              ))
            )}
          </details>
        ) : null}
      </section>

      <article className={`inbox-detail${detail.finalized?.current ? " is-finalized" : ""}`} aria-label="整场会议审核">
        <header className="inbox-detail-head">
          <div className="inbox-detail-title">
            <h2>整场会议审核</h2>
            <p>人员和发言按本场范围合并，不需要逐段重复确认。</p>
          </div>
          <span className={`inbox-badge ${detail.finalized?.current ? "done" : "pending"}`}>
            {detail.finalized?.current ? "已定稿" : "待定稿"}
          </span>
        </header>
        <div className="inbox-facts" aria-label="会议概况">
          <span>
            <small>录音</small>
            <b className="num">{detail.parts.length} 段</b>
          </span>
          <span>
            <small>转写</small>
            <b className="num">{detail.segment_count.toLocaleString()} 段</b>
          </span>
          <span>
            <small>已确认出席</small>
            <b className="num">{detail.gate.present_count} 人</b>
          </span>
          <span className={detail.gate.unknown_segment_count ? "has-gap" : "is-complete"}>
            <small>未知发言</small>
            <b className="num">{detail.gate.unknown_segment_count} 段</b>
          </span>
        </div>
        <div className="inbox-detail-scroll panel-scroll">
          <section className="inbox-detail-section">
            <div className="inbox-section-head">
              <div>
                <span className="inbox-section-index num">A</span>
                <h3>出席与身份</h3>
              </div>
            </div>
            {peopleError ? (
              <p role="alert">
                人物名单读取失败：{peopleError}{" "}
                <button type="button" onClick={() => void onRetryPeople()}>
                  重试
                </button>
              </p>
            ) : null}
            <div className="meeting-participants">
              {detail.participants.map((person) => (
                <label key={person.person_id}>
                  <strong>{person.display_name}</strong>
                  <select
                    aria-label={`${person.display_name}在本场的状态`}
                    value={person.status}
                    disabled={busy}
                    onChange={(event) =>
                      void act(
                        (d) =>
                          api.meetingParticipant(d.meeting_id, {
                            person_id: person.person_id,
                            status: event.target.value as "present" | "absent" | "uncertain",
                            expected_revision: d.revision,
                          }),
                        "会议出席状态已更新"
                      )
                    }
                  >
                    <option value="present">出现</option>
                    <option value="absent">未出现</option>
                    <option value="uncertain">不确定</option>
                  </select>
                </label>
              ))}
            </div>
            <div className="meeting-add-person">
              <Select
                ariaLabel="添加本场出席人"
                placeholder="搜索或选择出席人…"
                value={newPerson}
                searchable
                disabled={busy}
                options={contactOptions}
                onChange={setNewPerson}
              />
              <button
                type="button"
                disabled={busy || !newPerson}
                onClick={() =>
                  void act(
                    (d) =>
                      api.meetingParticipant(d.meeting_id, {
                        person_id: newPerson,
                        status: "present",
                        expected_revision: d.revision,
                      }),
                    "已确认出席"
                  ).then(() => setNewPerson(""))
                }
              >
                确认出席
              </button>
            </div>
            {detail.candidates.map((candidate) => (
              <div className="inbox-candidate" key={candidate.person_id}>
                <span className="inbox-candidate-name">
                  <strong>{candidate.display_name}</strong>
                  <small>{candidate.segment_count} 段候选发言</small>
                </span>
                <span className="inbox-candidate-actions">
                  <button
                    type="button"
                    disabled={busy || !candidate.person_id}
                    onClick={() =>
                      void act(
                        (d) =>
                          api.meetingParticipant(d.meeting_id, {
                            person_id: candidate.person_id!,
                            status: "present",
                            expected_revision: d.revision,
                          }),
                        "已确认出席"
                      )
                    }
                  >
                    出现了
                  </button>
                  <button
                    type="button"
                    disabled={busy || !candidate.person_id}
                    onClick={() =>
                      void act(
                        (d) =>
                          api.meetingNotPerson(d.meeting_id, {
                            person_id: candidate.person_id!,
                            segment_ids: candidate.segment_ids,
                            expected_revision: d.revision,
                          }),
                        "已移除候选归属"
                      )
                    }
                  >
                    不是TA
                  </button>
                </span>
              </div>
            ))}
            {detail.unknown_candidates.map((candidate) => (
              <UnknownVoice
                key={`${candidate.session_id ?? ""}-${candidate.safe_label}`}
                candidate={candidate}
                contactOptions={contactOptions}
                busy={busy}
                audio={audio}
                detail={detail}
                act={act}
                push={push}
              />
            ))}
            {unaccepted.length ? (
              <button
                type="button"
                className="ghost meeting-unknown-all"
                disabled={busy}
                onClick={() =>
                  void act(
                    (d) =>
                      api.meetingUnknown(d.meeting_id, {
                        segment_ids: unaccepted.map((segment) => segment.segment_id),
                        expected_revision: d.revision,
                      }),
                    "剩余发言已保留未知"
                  )
                }
              >
                剩余 {unaccepted.length} 段保留未知
              </button>
            ) : null}
            {!detail.candidates.length && !detail.unknown_candidates.length ? (
              <p className="inbox-identity-clear">✓ 当前没有待确认的有效声音。</p>
            ) : null}
            {detail.gate.unresolved_candidate_count > detail.candidates.length + detail.unknown_candidates.length ? (
              <p className="meeting-stale">有出席状态或人工标注冲突，请在下方发言中核对。</p>
            ) : null}
          </section>
          <section className="inbox-detail-section">
            <div className="inbox-section-head">
              <div>
                <span className="inbox-section-index num">B</span>
                <h3>整场原文与录音</h3>
              </div>
            </div>
            <MeetingEvidence
              detail={detail}
              persons={persons}
              busy={busy}
              audio={audio}
              act={act}
              push={push}
              focusSegmentId={focusSegmentId}
              focusNonce={focusNonce}
            />
          </section>
        </div>
        <footer className="inbox-detail-actions">
          <button type="button" className="primary" disabled={busy || !detail.can_finalize} onClick={() => void finalize()}>
            {detail.finalized ? "重新定稿并导出整场" : "整场定稿并导出"}
          </button>
          {!detail.can_finalize ? (
            <span className="dim">
              {!detail.segment_count
                ? "先加入录音"
                : detail.needs_scope_review
                  ? "先核对录音范围"
                  : !detail.gate.present_count
                    ? "先确认至少一位出席者"
                    : `还有 ${detail.gate.unresolved_candidate_count} 项身份待处理`}
            </span>
          ) : null}
          {detail.finalized?.current ? <span className="ok">✓ 已导出整场</span> : null}
          {detail.finalized && detail.finalized.files_verified !== false ? (
            <span className="meeting-export-links">
              <a href={api.meetingExportUrl(detail.meeting_id, "markdown")}>
                {detail.finalized.current ? "下载整场原文" : "下载上次原文"}
              </a>
              <a href={api.meetingExportUrl(detail.meeting_id, "json")}>下载 JSON</a>
            </span>
          ) : null}
        </footer>
      </article>
    </div>
  );
}

type MeetingAction = (fn: (current: MeetingDetail) => Promise<MeetingDetail>, success: string) => Promise<boolean>;

function ScopeRepair({
  options,
  busy,
  act,
  onClose,
}: {
  options: MeetingScopeOptions;
  busy: boolean;
  act: MeetingAction;
  onClose: () => void;
}) {
  const [ranges, setRanges] = useState(() =>
    options.spans.map((span) => ({
      session_id: span.session_id,
      first_segment_id: span.segments.some((segment) => segment.segment_id === span.first_segment_id)
        ? span.first_segment_id
        : "",
      last_segment_id: span.segments.some((segment) => segment.segment_id === span.last_segment_id)
        ? span.last_segment_id
        : "",
    }))
  );
  const valid = ranges.every((range, index) => {
    const segments = options.spans[index].segments;
    const first = segments.findIndex((segment) => segment.segment_id === range.first_segment_id);
    const last = segments.findIndex((segment) => segment.segment_id === range.last_segment_id);
    return first >= 0 && last >= first;
  });
  const change = (index: number, key: "first_segment_id" | "last_segment_id", value: string) =>
    setRanges((previous) => previous.map((range, n) => (n === index ? { ...range, [key]: value } : range)));
  return (
    <div className="meeting-scope-repair">
      <strong>重新核对录音范围</strong>
      <p className="dim">请选择每段录音的起点和终点；中间发言将纳入本场，移出的发言会新建待审核会议。</p>
      {options.spans.map((span, index) => (
        <div key={`${span.session_id}-${index}`}>
          <span>录音范围 {index + 1}</span>
          <label>
            起点
            <select
              aria-label={`录音范围 ${index + 1} 起点`}
              value={ranges[index].first_segment_id}
              onChange={(event) => change(index, "first_segment_id", event.target.value)}
            >
              <option value="">选择起点…</option>
              {span.segments.map((segment) => (
                <option key={segment.segment_id} value={segment.segment_id}>
                  {stamp(segment.started_at)} {segment.text.slice(0, 40)}
                </option>
              ))}
            </select>
          </label>
          <label>
            终点
            <select
              aria-label={`录音范围 ${index + 1} 终点`}
              value={ranges[index].last_segment_id}
              onChange={(event) => change(index, "last_segment_id", event.target.value)}
            >
              <option value="">选择终点…</option>
              {span.segments.map((segment) => (
                <option key={segment.segment_id} value={segment.segment_id}>
                  {stamp(segment.started_at)} {segment.text.slice(0, 40)}
                </option>
              ))}
            </select>
          </label>
        </div>
      ))}
      <button
        type="button"
        disabled={busy || !valid}
        onClick={() =>
          void act(
            async (current) =>
              (
                await api.replaceMeetingScope(current.meeting_id, {
                  expected_revision: current.revision,
                  spans: ranges,
                  source_versions: options.source_versions,
                })
              ).meeting,
            "会议范围已更新"
          ).then((ok) => {
            if (ok) onClose();
          })
        }
      >
        保存范围
      </button>
      <button type="button" disabled={busy} onClick={onClose}>
        取消
      </button>
    </div>
  );
}

function RecordingRow({
  part,
  detail,
  busy,
  act,
}: {
  part: MeetingPart;
  detail: MeetingDetail;
  busy: boolean;
  act: MeetingAction;
}) {
  const [first, setFirst] = useState(part.first_segment_id);
  const [last, setLast] = useState(part.last_segment_id);
  const [rangeOpen, setRangeOpen] = useState(false);
  const partIds = useMemo(() => new Set(part.segment_ids ?? []), [part.segment_ids]);
  const segments = useMemo(
    () => (rangeOpen ? detail.segments.filter((segment) => partIds.has(segment.segment_id)) : []),
    [rangeOpen, detail.segments, partIds]
  );
  const firstIndex = segments.findIndex((segment) => segment.segment_id === first);
  const lastIndex = segments.findIndex((segment) => segment.segment_id === last);
  const exclude = (from: string, to: string) =>
    void act(
      async (current) =>
        (
          await api.meetingExclude(current.meeting_id, {
            session_id: part.session_id,
            first_segment_id: from,
            last_segment_id: to,
            expected_revision: current.revision,
          })
        ).meeting,
      "录音已移出，并新建待审核会议"
    );
  return (
    <div className="meeting-recording">
      <div>
        <strong>
          {hhmm(part.started_at)}—{hhmm(part.ended_at)}
        </strong>
        <span className="dim"> · {part.segment_count} 段发言 · 属于本场</span>
      </div>
      <button type="button" disabled={busy} onClick={() => exclude(part.first_segment_id, part.last_segment_id)}>
        不属于本场
      </button>
      {part.segment_count > 1 ? (
        <details
          className="meeting-recording-range"
          onToggle={(e) => setRangeOpen((e.currentTarget as HTMLDetailsElement).open)}
        >
          <summary>只移出部分发言</summary>
          {rangeOpen ? (
            <>
              <p className="dim">按原文选择起点和终点（也可在下方「整场原文」中直接点击单句的「从此拆分」）。</p>
              <label>
                从
                <select
                  aria-label={`选择 ${hhmm(part.started_at)} 录音的起点`}
                  value={first}
                  onChange={(event) => setFirst(event.target.value)}
                >
                  {segments.map((segment) => (
                    <option value={segment.segment_id} key={segment.segment_id}>
                      {stamp(segment.absolute_start_at)} {segment.text.slice(0, 35)}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                到
                <select
                  aria-label={`选择 ${hhmm(part.started_at)} 录音的终点`}
                  value={last}
                  onChange={(event) => setLast(event.target.value)}
                >
                  {segments.map((segment) => (
                    <option value={segment.segment_id} key={segment.segment_id}>
                      {stamp(segment.absolute_start_at)} {segment.text.slice(0, 35)}
                    </option>
                  ))}
                </select>
              </label>
              <button
                type="button"
                disabled={busy || firstIndex < 0 || lastIndex < firstIndex}
                onClick={() => exclude(first, last)}
              >
                移出所选范围
              </button>
            </>
          ) : null}
        </details>
      ) : null}
    </div>
  );
}

function UnknownVoice({
  candidate,
  contactOptions,
  busy,
  audio,
  detail,
  act,
  push,
}: {
  candidate: IdentityCandidate;
  contactOptions: ReturnType<typeof personOptions>;
  busy: boolean;
  audio: ReturnType<typeof useSegmentAudio>;
  detail: MeetingDetail;
  act: MeetingAction;
  push: Push;
}) {
  const [personId, setPersonId] = useState("");
  const [newName, setNewName] = useState("");
  const [sampleIdx, setSampleIdx] = useState(0);
  const [acousticCands, setAcousticCands] = useState<SegmentSuggestionCandidate[]>([]);
  const [mixedRisk, setMixedRisk] = useState(false);
  const [guardState, setGuardState] = useState<{
    warning: LabelGuardWarning;
    mode: "assign" | "create";
    targetPersonId?: string;
    chosenLabel: string;
  } | null>(null);
  const sampleClips = candidate.segment_ids.slice(0, 5);
  const sample = sampleClips[sampleIdx % Math.max(1, sampleClips.length)];
  const sampleSeg = useMemo(
    () => detail.segments.find((s) => s.segment_id === sample),
    [detail.segments, sample]
  );

  // Fetch Top-3 acoustic voiceprint candidates for this unknown voice group (gracefully degrades if unavailable).
  const segKey = `${candidate.segment_ids[0] ?? ""}:${candidate.segment_ids.length}`;
  useEffect(() => {
    if (!candidate.segment_ids.length || typeof api.suggestForSegments !== "function") {
      setAcousticCands([]);
      setMixedRisk(false);
      return;
    }
    let alive = true;
    void api
      .suggestForSegments({
        segment_ids: candidate.segment_ids,
        session_id: candidate.session_id ?? null,
        top_k: 3,
      })
      .then((res) => {
        if (!alive || !res) return;
        setAcousticCands(res.candidates ?? []);
        setMixedRisk(!!res.mixed_risk);
      })
      .catch(() => {
        if (alive) {
          setAcousticCands([]);
          setMixedRisk(false);
        }
      });
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed by stable group signature
  }, [segKey, candidate.session_id]);

  const executeAssign = (id: string) =>
    void act(
      (current) =>
        api.meetingLabel(current.meeting_id, {
          person_id: id,
          segment_ids: candidate.segment_ids,
          expected_revision: current.revision,
        }),
      "发言标注已保存"
    );

  const executeCreate = (cleanName: string) =>
    void act(
      (current) =>
        api.meetingNewPerson(current.meeting_id, {
          display_name: cleanName,
          segment_ids: candidate.segment_ids,
          expected_revision: current.revision,
        }),
      "已创建人物并标注发言"
    ).then((ok) => {
      if (ok) setNewName("");
    });

  const assignWithGuard = async (id: string, displayLabel?: string) => {
    if (!id) return;
    if (typeof api.suggestForSegments === "function") {
      try {
        const res = await api.suggestForSegments({
          segment_ids: candidate.segment_ids,
          session_id: candidate.session_id ?? null,
          target_person_id: id,
          top_k: 3,
        });
        if (res?.warning) {
          const label = displayLabel || contactOptions.find((o) => o.value === id)?.label || id;
          setGuardState({ warning: res.warning, mode: "assign", targetPersonId: id, chosenLabel: label });
          return;
        }
      } catch {
        // Degrade smoothly if check unavailable
      }
    }
    executeAssign(id);
  };

  const createWithGuard = async (rawName: string) => {
    const clean = rawName.trim();
    if (!clean) return;
    if (typeof api.suggestForSegments === "function") {
      try {
        const res = await api.suggestForSegments({
          segment_ids: candidate.segment_ids,
          session_id: candidate.session_id ?? null,
          new_person_name: clean,
          top_k: 3,
        });
        if (res?.warning) {
          setGuardState({ warning: res.warning, mode: "create", chosenLabel: clean });
          return;
        }
      } catch {
        // Degrade smoothly if check unavailable
      }
    }
    executeCreate(clean);
  };

  const playCurrent = () => {
    if (!sample) return;
    if (audio.playing === sample) {
      audio.stop?.();
      return;
    }
    void audio
      .play(sample, {
        speaker: candidate.safe_label,
        text: sampleSeg?.text || candidate.sample_text || "",
        timestamp: stamp(sampleSeg?.absolute_start_at),
      })
      .catch((err: unknown) => push("音频播放失败", err instanceof Error ? err.message : undefined, "error"));
  };

  return (
    <div className="inbox-candidate unknown">
      <span className="inbox-candidate-name">
        <strong>{candidate.safe_label}</strong>
        <small>{candidate.segment_count} 段发言</small>
        {mixedRisk ? <span className="vmap-mixed-badge">可能含多人 · 建议云图拆分</span> : null}
      </span>
      {sampleSeg?.text || candidate.sample_text ? <p>{sampleSeg?.text || candidate.sample_text}</p> : null}
      {acousticCands.length > 0 ? (
        <div className="inbox-acoustic-cands" role="group" aria-label="声纹推荐候选">
          <span className="dim">声纹最像：</span>
          {acousticCands.map((c) => (
            <button
              key={c.person_id}
              type="button"
              className={`ghost ghost-sm vmap-acoustic-pill is-${c.confidence}`}
              disabled={busy}
              onClick={() => void assignWithGuard(c.person_id, c.display_name)}
            >
              <strong>{c.display_name}</strong>
              <small>{c.confidence_label}</small>
            </button>
          ))}
        </div>
      ) : null}
      <div className="meeting-unknown-actions">
        <button type="button" disabled={!sample} onClick={playCurrent}>
          {audio.playing === sample ? "■ 停止" : `▶ 试听${sampleClips.length > 1 ? ` ${sampleIdx + 1}/${sampleClips.length}` : ""}`}
        </button>
        {sampleClips.length > 1 ? (
          <button
            type="button"
            className="ghost ghost-sm"
            onClick={() => setSampleIdx((i) => (i + 1) % sampleClips.length)}
            title="换一段代表音频试听核对"
          >
            换一段
          </button>
        ) : null}
        <Select
          ariaLabel={`${candidate.safe_label}分配给人物`}
          placeholder="搜索选择人物…"
          value={personId}
          searchable
          disabled={busy}
          options={contactOptions}
          onChange={setPersonId}
        />
        <button type="button" disabled={busy || !personId} onClick={() => void assignWithGuard(personId)}>
          分配
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() =>
            void act(
              (current) =>
                api.meetingNoise(current.meeting_id, {
                  segment_ids: candidate.segment_ids,
                  expected_revision: current.revision,
                }),
              "发言已标为噪音/多人"
            )
          }
        >
          噪音/多人
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() =>
            void act(
              (current) =>
                api.meetingUnknown(current.meeting_id, {
                  segment_ids: candidate.segment_ids,
                  expected_revision: current.revision,
                }),
              "发言已保留未知"
            )
          }
        >
          保留未知
        </button>
      </div>
      <div className="meeting-unknown-actions">
        <input
          aria-label={`${candidate.safe_label}的新人物姓名`}
          value={newName}
          placeholder="新人物姓名"
          onChange={(event) => setNewName(event.target.value)}
        />
        <button
          type="button"
          disabled={busy || !newName.trim()}
          onClick={() => void createWithGuard(newName)}
        >
          创建并分配
        </button>
      </div>
      <small className="dim">声音分组可能包含多人，分配前建议试听多段核对。</small>
      <LabelGuardDialog
        warning={guardState?.warning ?? null}
        chosenLabel={guardState?.chosenLabel ?? ""}
        busy={busy}
        onUseRecommended={(recId) => {
          setGuardState(null);
          executeAssign(recId);
        }}
        onConfirmOriginal={() => {
          const st = guardState;
          setGuardState(null);
          if (!st) return;
          if (st.mode === "assign" && st.targetPersonId) executeAssign(st.targetPersonId);
          else if (st.mode === "create") executeCreate(st.chosenLabel);
        }}
        onCancel={() => setGuardState(null)}
      />
    </div>
  );
}

function MeetingEvidence({
  detail,
  persons,
  busy,
  audio,
  act,
  push,
  focusSegmentId,
  focusNonce,
}: {
  detail: MeetingDetail;
  persons: Person[];
  busy: boolean;
  audio: ReturnType<typeof useSegmentAudio>;
  act: MeetingAction;
  push: Push;
  focusSegmentId?: string | null;
  focusNonce?: number;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [unknownOnly, setUnknownOnly] = useState(false);
  const [page, setPage] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [personId, setPersonId] = useState("");
  const listRef = useRef<HTMLUListElement | null>(null);

  useEffect(() => {
    setQuery("");
    setPage(0);
    setSelected(new Set());
    setPersonId("");
  }, [detail.meeting_id]);

  // When an audio-anchor deep link targets a segment in this meeting, auto-expand,
  // switch to its page, and scroll it into view.
  useEffect(() => {
    if (!focusSegmentId) return;
    const idx = detail.segments.findIndex((s) => s.segment_id === focusSegmentId);
    if (idx < 0) return;
    setQuery("");
    setUnknownOnly(false);
    setOpen(true);
    setPage(Math.floor(idx / 40));
    const timer = window.setTimeout(() => {
      const target = listRef.current?.querySelector(`[data-segment-id="${focusSegmentId}"]`);
      if (target && "scrollIntoView" in target) {
        (target as HTMLElement).scrollIntoView({ behavior: "smooth", block: "center" });
      }
    }, 60);
    return () => window.clearTimeout(timer);
  }, [focusSegmentId, focusNonce, detail.segments]);

  const copyAnchor = async (segmentId: string, timeLabel: string) => {
    const origin = typeof window !== "undefined" && window.location?.origin ? window.location.origin : "http://127.0.0.1:8765";
    const citation = `[🎧 ${timeLabel}](${origin}/app/#play=${segmentId})`;
    try {
      await navigator.clipboard.writeText(citation);
      push("原声锚点已复制", "粘贴到 Obsidian 笔记后点击即可直达并回放此句", "success");
    } catch {
      push("复制失败", citation, "error");
    }
  };

  const filtered = detail.segments.filter(
    (segment) =>
      (!unknownOnly || segment.meeting_identity === "unknown") &&
      `${segment.speaker_display} ${stamp(segment.absolute_start_at)} ${segment.text}`
        .toLocaleLowerCase()
        .includes(query.trim().toLocaleLowerCase())
  );
  const pages = Math.max(1, Math.ceil(filtered.length / 40));
  const currentPage = Math.min(page, pages - 1);
  const visible = filtered.slice(currentPage * 40, (currentPage + 1) * 40);
  const choiceOptions = useMemo(
    () =>
      personOptions(
        persons
          .filter((person) => ["contact", "self", "non_speaker"].includes(person.person_type))
          .map((c) => ({ ...c, enrolled: false, attributed_count: 0, manual_count: 0 }))
      ),
    [persons]
  );
  const firstSegmentId = detail.segments[0]?.segment_id;

  const toggle = (id: string) =>
    setSelected((previous) => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <details
      className="inbox-evidence"
      open={open}
      onToggle={(event) => setOpen((event.currentTarget as HTMLDetailsElement).open)}
    >
      <summary>
        <Icon name="mic" /> 浏览整场原文与录音（{detail.segments.length.toLocaleString()} 段）
      </summary>
      <div className="meeting-evidence-tools">
        <input
          type="search"
          aria-label="搜索整场原文"
          placeholder="搜索时间、人物或内容"
          value={query}
          onChange={(event) => {
            setQuery(event.target.value);
            setPage(0);
            setSelected(new Set());
          }}
        />
        <label>
          <input
            type="checkbox"
            checked={unknownOnly}
            onChange={(event) => {
              setUnknownOnly(event.target.checked);
              setPage(0);
              setSelected(new Set());
            }}
          />{" "}
          只看未知
        </label>
      </div>
      <div className="meeting-evidence-actions">
        <Select
          ariaLabel="将选中发言标注为"
          placeholder="搜索选择人物…"
          value={personId}
          searchable
          disabled={busy}
          options={choiceOptions}
          onChange={setPersonId}
        />
        <button
          type="button"
          disabled={busy || !personId || !selected.size}
          onClick={() =>
            void act(
              (current) =>
                api.meetingLabel(current.meeting_id, {
                  person_id: personId,
                  segment_ids: [...selected],
                  expected_revision: current.revision,
                  allow_reassign: true,
                }),
              "发言标注已保存"
            ).then((ok) => {
              if (ok) setSelected(new Set());
            })
          }
        >
          标注 {selected.size} 段
        </button>
        <button
          type="button"
          disabled={busy || !selected.size}
          onClick={() =>
            void act(
              (current) =>
                api.meetingUnknown(current.meeting_id, {
                  segment_ids: [...selected],
                  expected_revision: current.revision,
                }),
              "所选发言已保留未知"
            ).then((ok) => {
              if (ok) setSelected(new Set());
            })
          }
        >
          所选保留未知
        </button>
        <button type="button" disabled={busy || !selected.size} onClick={() => setSelected(new Set())}>
          清空
        </button>
      </div>
      <div className="meeting-evidence-pages">
        <span>
          {filtered.length} 段 · {currentPage + 1}/{pages} 页
        </span>
        <button type="button" disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)}>
          上一页
        </button>
        <button type="button" disabled={currentPage + 1 >= pages} onClick={() => setPage(currentPage + 1)}>
          下一页
        </button>
      </div>
      <ul className="meeting-evidence-list" ref={listRef}>
        {visible.map((segment) => {
          const isPlaying = audio.playing === segment.segment_id;
          const isFocused = focusSegmentId === segment.segment_id;
          const cls = [isPlaying ? "is-playing" : "", isFocused ? "is-focused-anchor" : ""].filter(Boolean).join(" ");
          return (
            <li key={segment.segment_id} data-segment-id={segment.segment_id} className={cls || undefined}>
              <label>
                <input
                  type="checkbox"
                  aria-label={`选择 ${stamp(segment.absolute_start_at)} ${segment.text}`}
                  checked={selected.has(segment.segment_id)}
                  disabled={busy}
                  onChange={() => toggle(segment.segment_id)}
                />
                <span>
                  <small className="num">
                    {stamp(segment.absolute_start_at)} · {segment.speaker_display}
                  </small>
                  <span>{segment.text}</span>
                </span>
              </label>
              <div className="meeting-evidence-row-btns">
                {segment.segment_id !== firstSegmentId ? (
                  <button
                    type="button"
                    className="ghost ghost-sm meeting-split-btn"
                    disabled={busy}
                    title="从这一句开始拆分成一场独立的新会议"
                    onClick={() =>
                      void act(
                        async (current) =>
                          (
                            await api.splitMeeting(current.meeting_id, {
                              segment_id: segment.segment_id,
                              expected_revision: current.revision,
                            })
                          ).meeting,
                        "已从此句拆分出新会议"
                      )
                    }
                  >
                    从此拆分
                  </button>
                ) : null}
                <button
                  type="button"
                  className="ghost ghost-sm meeting-anchor-btn"
                  aria-label={`复制原声锚点 ${stamp(segment.absolute_start_at)}`}
                  title="复制 Obsidian 原声锚点链接"
                  onClick={() => void copyAnchor(segment.segment_id, stamp(segment.absolute_start_at))}
                >
                  🔗
                </button>
                <button
                  type="button"
                  aria-label={`试听 ${stamp(segment.absolute_start_at)} ${segment.text}`}
                  onClick={() => {
                    if (isPlaying) {
                      audio.stop?.();
                      return;
                    }
                    void audio
                      .play(segment.segment_id, {
                        speaker: segment.speaker_display,
                        text: segment.text,
                        timestamp: stamp(segment.absolute_start_at),
                      })
                      .catch((err: unknown) =>
                        push("音频播放失败", err instanceof Error ? err.message : undefined, "error")
                      );
                  }}
                >
                  {isPlaying ? "■" : "▶"}
                </button>
              </div>
            </li>
          );
        })}
      </ul>
    </details>
  );
}
