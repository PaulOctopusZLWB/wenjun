// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api } from "./api/client";
import { AmbientBackground } from "./components/AmbientBackground";
import { AudioDock } from "./components/AudioDock";
import { Progress } from "./components/Progress";
import { RunInspector } from "./components/RunInspector";
import { SettingsPanel } from "./components/SettingsPanel";
import { TaskList } from "./components/TaskList";
import { Icon } from "./components/Icon";
import { Toasts, useToasts } from "./components/Toasts";
import { DialogHost, useDialog } from "./components/ui/Dialog";
import { DevicePanel } from "./features/device/DevicePanel";
import { HomePanel } from "./features/home/HomePanel";
import { PipelinePanel, readAutoReview } from "./features/pipeline/PipelinePanel";
import { MemoryPanel } from "./features/memory/MemoryPanel";
import { WorkspaceNav } from "./features/workspace/WorkspaceNav";
import { ReviewQueue } from "./features/transcript/ReviewQueue";
import { TranscriptReviewPanel } from "./features/transcript/TranscriptReviewPanel";
import { SpeakerPanel } from "./features/speakers/SpeakerPanel";
import { IdentityReviewPanel } from "./features/speakers/IdentityReviewPanel";
import { SegmentLabelPanel } from "./features/speakers/SegmentLabelPanel";
import type { IdentificationStatus } from "./features/speakers/voiceprintWorkflow";
import { PeoplePanel } from "./features/people/PeoplePanel";
import { VoiceprintMap } from "./features/viz/VoiceprintMap";
import { ScopeSelector, type Scope } from "./features/viz/ScopeSelector";
import { ProjectionControls, PROJ_DEFAULTS, type ProjParams } from "./features/viz/ProjectionControls";
import { DynamicsCharts } from "./features/viz/DynamicsCharts";
import { EmotionCharts } from "./features/viz/EmotionCharts";
import { LlmResultPanel } from "./features/llm/LlmResultPanel";
import { ViewpointWorkspace } from "./features/viewpoint/ViewpointWorkspace";
import { InboxPanel } from "./features/inbox/InboxPanel";
import { BatchPanel } from "./features/batch/BatchPanel";
import { Sidebar, SIDEBAR_NAV } from "./features/workspace/Sidebar";
import { StatusBar } from "./features/workspace/StatusBar";
import { useTheme } from "./features/workspace/useTheme";
import { useTab } from "./features/workspace/useTab";
import type { TabId } from "./features/workspace/useTab";
import { CommandPalette, type Command } from "./features/command/CommandPalette";
import { useHotkeys } from "./features/command/useHotkeys";
import { usePipelineStatus } from "./hooks/usePipelineStatus";
import { useSegmentAudio } from "./hooks/useSegmentAudio";
import { stageForTaskType, STAGES } from "./lib/stages";
import { mergeDaysWithStatus } from "./lib/days";
import type { Stage } from "./lib/stages";
import { dayLabel, taskTypeZh } from "./lib/format";
import { t } from "./i18n";
import type { DailyLlmResult, DayStatusRow, Health, HomeOverview, IdentityReview, ImportSource, Person, PersonRow, ProjectionRequest, ProjectionScopeStatus, ReviewStatus, SearchResult, TaskRow, TranscriptSession } from "./api/types";

/** 状态条左侧的当前页名(设计稿全局框架)。 */
const PAGE_TITLES: Record<TabId, string> = { inbox: "收件箱", batch: "全库整理", home: "今日", ingest: "管道", review: "审核", speakers: "人物", memory: "记忆", llm: "总结", settings: "设置" };

export const DEVICE_POLL_MS = 20000;
const IN_FLIGHT_STATUSES = ["claimed", "running"];

/** Per-task_type done/total breakdown for the Progress bar, from the compact SSE summary
 *  (so the always-visible header shows it without fetching the full task list). */
function stageBreakdownFromSummary(
  stageCounts: Record<string, { done: number; total: number }> | undefined
): Array<{ label: string; done: number; total: number }> {
  if (!stageCounts) return [];
  // Only show stages that still have unfinished work, ordered by the pipeline DAG.
  const order = ["vad", "asr", "transcribe_diarize", "extract_features", "identify_speakers", "session_derive", "summarize_session", "daily_generate", "obsidian_publish", "archive"];
  return Object.entries(stageCounts)
    .filter(([, c]) => c.done < c.total)
    .sort((a, b) => order.indexOf(a[0]) - order.indexOf(b[0]))
    .map(([type, c]) => ({ label: taskTypeZh(type), done: c.done, total: c.total }));
}

function elapsedZh(seconds: number): string {
  const value = Math.max(0, Math.floor(seconds));
  if (value < 60) return `${value} 秒`;
  const minutes = Math.floor(value / 60);
  const remainder = value % 60;
  return remainder ? `${minutes} 分 ${remainder} 秒` : `${minutes} 分`;
}

/** Build the UMAP request, or the empty map state when no scope is selected. */
function buildRequest(scope: Scope, params: ProjParams): ProjectionRequest | null {
  if (scope.session_ids.length === 0 && scope.days.length === 0) return null;
  return { session_ids: scope.session_ids, days: scope.days, method: "umap", n_neighbors: params.n_neighbors, min_dist: params.min_dist };
}

/** Bold the (case-insensitive) first occurrence of `q` within `text` for a search snippet.
 *  Returns the plain string when q is empty or doesn't appear, so non-matches render unchanged. */
function highlightMatch(text: string, q: string): ReactNode {
  if (!q) return text;
  const idx = text.toLowerCase().indexOf(q.toLowerCase());
  if (idx < 0) return text;
  return (
    <>
      {text.slice(0, idx)}
      <strong>{text.slice(idx, idx + q.length)}</strong>
      {text.slice(idx + q.length)}
    </>
  );
}

export function App() {
  // run.completed:success toast「立即审核 ↵」;开了「完成后自动跳转审核」则直接切页。
  const { summary, worker_running, import_progress } = usePipelineStatus({
    onRunCompleted: (e) => {
      if (readAutoReview()) {
        setTab("inbox");
        return;
      }
      pushAction(
        `转写完成 · ${e.done_total}/${e.total} 任务${e.failed_total ? ` · 失败 ${e.failed_total}` : ""}`,
        "进入收件箱",
        () => setTab("inbox")
      );
    }
  });
  const { tab, setTab } = useTab();
  const themeController = useTheme();
  const { toasts, push, pushAction, dismiss } = useToasts();
  const audio = useSegmentAudio();
  const [deepLinkFocus, setDeepLinkFocus] = useState<{ meetingId: string; segmentId: string; nonce: number } | null>(null);
  const [quickUploading, setQuickUploading] = useState(false);
  const [windowDragging, setWindowDragging] = useState(false);
  const dragDepthRef = useRef(0);
  const lastHandledPlayRef = useRef<string | null>(null);

  const handleQuickUploadFiles = useCallback(
    async (files: File[]) => {
      if (!files.length || quickUploading) return;
      setQuickUploading(true);
      try {
        const res = await api.uploadAudioFiles(files, true);
        pushAction(
          `已上传导入 ${res.imported_files} 份音视频${res.duplicate_files ? `（跳过重复 ${res.duplicate_files} 份）` : ""}`,
          "查看管道进度",
          () => setTab("ingest")
        );
      } catch (err) {
        push("音视频上传失败", err instanceof Error ? err.message : String(err), "error");
      } finally {
        setQuickUploading(false);
      }
    },
    [push, pushAction, quickUploading, setTab]
  );

  const handleImportIcsFile = useCallback(
    async (file: File) => {
      try {
        const text = await file.text();
        const res = await api.syncIcsCalendar({ inline_ics_text: text, days_back: 60, days_ahead: 30 });
        push(
          `日程先验同步完成 · ${res.upserted} 场`,
          res.skipped_cancelled ? `已自动忽略 ${res.skipped_cancelled} 场已取消会议` : `来源：${file.name}`,
          "success"
        );
      } catch (err) {
        push("ICS 日程导入失败", err instanceof Error ? err.message : String(err), "error");
      }
    },
    [push]
  );

  // Audio-anchored deep-link provenance (#play=<segment_id> from Obsidian or AI citations):
  // locates the segment's owning meeting, jumps Inbox straight to that utterance, and starts playback.
  useEffect(() => {
    let alive = true;
    const handleHash = () => {
      const segId = new URLSearchParams(window.location.hash.replace(/^#/, "")).get("play");
      if (!segId || segId === lastHandledPlayRef.current) return;
      lastHandledPlayRef.current = segId;
      void api
        .locateSegment(segId)
        .then((loc) => {
          if (!alive || !loc?.meeting_id) return;
          setInboxFilterDay(null);
          setDeepLinkFocus({ meetingId: loc.meeting_id, segmentId: loc.segment_id, nonce: Date.now() });
          if (tab !== "inbox") setTab("inbox");
          const meta = {
            speaker: loc.speaker_display,
            text: loc.text,
            timestamp: loc.absolute_start_at?.slice(11, 16) || loc.date_key || undefined,
          };
          const label = `${loc.meeting_title || "原声会议"} · ${loc.speaker_display}`;
          void audio.play(loc.segment_id, meta).then(
            () => {
              push("已定位至原声锚点", label, "success");
            },
            () => {
              pushAction(`已定位：${label}`, "点击播放原声", () => {
                void audio.play(loc.segment_id, meta).catch(() => undefined);
              });
            }
          );
        })
        .catch((err: unknown) => {
          if (alive) push("原声锚点定位失败", err instanceof Error ? err.message : String(err), "error");
        });
    };
    handleHash();
    window.addEventListener("hashchange", handleHash);
    return () => {
      alive = false;
      window.removeEventListener("hashchange", handleHash);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- tab/audio/push stable enough for hash navigation
  }, []);
  // 自研 Dialog(替代 window.prompt/confirm):App 持有唯一的 useDialog(),把
  // confirm/promptText 注入面板;<DialogHost> 渲染在两个布局分支里。
  const { request: dialogRequest, confirm, promptText, settle: settleDialog } = useDialog();
  const [sources, setSources] = useState<ImportSource[]>([]);
  const [health, setHealth] = useState<Health | null>(null);
  const [days, setDays] = useState<Array<{ day: string; session_count: number; meeting_count?: number }>>([]);
  const [dayStatus, setDayStatus] = useState<DayStatusRow[]>([]);
  // The full task list is fetched lazily (only when the TaskList panel opens) — the
  // per-tick SSE stream now carries a compact summary, not the ~1881-row array.
  const [tasks, setTasks] = useState<TaskRow[]>([]);
  const [tasksOpen, setTasksOpen] = useState(false);
  const [selectedDay, setSelectedDay] = useState<string | null>(null);
  const [inboxFilterDay, setInboxFilterDay] = useState<string | null>(null);
  // The day the 声纹聚类 panel inspects: defaults to the currently-selected day, but the user
  // can pick any day via a date input when no day is selected from the rail.
  const [clusterDay, setClusterDay] = useState<string>("");
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null);
  const [session, setSession] = useState<TranscriptSession | null>(null);
  // 审核 tab left column: the global review queue (default) vs. the by-day browser. `queueVersion`
  // bumps after a review action so the queue refetches and a finished session leaves the list.
  const [reviewMode, setReviewMode] = useState<"queue" | "days">("queue");
  const [queueVersion, setQueueVersion] = useState(0);
  // Bumped after a session rename/delete so WorkspaceNav's local by-day session list refetches.
  const [sessionsVersion, setSessionsVersion] = useState(0);
  const [persons, setPersons] = useState<Person[]>([]);
  // "People taught once": the enriched person roster (enrollment + attribution) for the 声纹 tab,
  // plus a refresh version shared by the map, candidate list and roster.
  const [people, setPeople] = useState<PersonRow[]>([]);
  const [peopleLoading, setPeopleLoading] = useState(true);
  const [peopleError, setPeopleError] = useState<string | null>(null);
  const peopleSequence = useRef(0);
  const [mapKey, setMapKey] = useState(0);
  // 声纹 projection — a multi-day/session scope + tunable params, and the applied request that
  // the map actually fetches. Param edits update projParams but DON'T refetch; method/scope
  // changes auto-apply, while slider drags wait for the 投射 button.
  const [scope, setScope] = useState<Scope>({ session_ids: [], days: [] });
  const [projParams, setProjParams] = useState<ProjParams>({ ...PROJ_DEFAULTS });
  const [appliedRequest, setAppliedRequest] = useState<ProjectionRequest | null>(null);
  const [projectionRunning, setProjectionRunning] = useState(false);
  const [advancedVoiceprintTools, setAdvancedVoiceprintTools] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem("pcn_advanced_voiceprint_tools") === "1";
    } catch {
      return false;
    }
  });
  const toggleAdvancedVoiceprintTools = () => {
    setAdvancedVoiceprintTools((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem("pcn_advanced_voiceprint_tools", next ? "1" : "0");
      } catch {
        /* ignore storage errors */
      }
      return next;
    });
  };
  // Deep-link support from macOS desktop widget (`#tab=speakers&session=<session_id>`):
  // locks the 2D Voiceprint Map onto the requested session immediately.
  const lastHandledSessionHashRef = useRef<string | null>(null);
  useEffect(() => {
    const syncSessionHash = () => {
      const params = new URLSearchParams(window.location.hash.replace(/^#/, ""));
      const sessionParam = params.get("session");
      if (!sessionParam || sessionParam === lastHandledSessionHashRef.current) return;
      lastHandledSessionHashRef.current = sessionParam;
      scopeFollowsSession.current = true;
      setSelectedSessionId(sessionParam);
      setScope({ session_ids: [sessionParam], days: [] });
      setRightTab("identity");
    };
    syncSessionHash();
    window.addEventListener("hashchange", syncSessionHash);
    return () => window.removeEventListener("hashchange", syncSessionHash);
  }, []);
  // 会话上下文统一:审核里选中的会话自动成为地图的默认范围,直到用户手动定制范围为止
  // (手动定制后跟随停止,避免覆盖刻意搭建的跨会话对比 scope)。
  const scopeFollowsSession = useRef(true);
  useEffect(() => {
    if (!selectedSessionId || !scopeFollowsSession.current) return;
    if (scope.session_ids.length === 1 && scope.session_ids[0] === selectedSessionId && scope.days.length === 0) return;
    const next: Scope = { session_ids: [selectedSessionId], days: [] };
    setScope(next);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- projParams is read, not followed
  }, [selectedSessionId, scope]);
  const [rightTab, setRightTab] = useState<"identity" | "label" | "people">("identity");
  const speakersPeopleRef = useRef<HTMLDivElement | null>(null);
  const labelScrollRequested = useRef(false);
  const scopeKey = JSON.stringify({ session_ids: [...scope.session_ids].sort(), days: [...scope.days].sort() });
  const [scopeMeasure, setScopeMeasure] = useState<{ key: string; status: ProjectionScopeStatus | null; error: string | null }>({ key: "", status: null, error: null });
  useEffect(() => {
    let current = true;
    if (!scope.session_ids.length && !scope.days.length) {
      setScopeMeasure({ key: scopeKey, status: { total: 0, embedded: 0, pending: 0, limit: 16000 }, error: null });
    } else {
      setScopeMeasure({ key: "", status: null, error: null });
      void api.projectionScope(scope).then((status) => {
        if (current) setScopeMeasure({ key: scopeKey, status, error: null });
      }).catch((error: unknown) => {
        if (current) setScopeMeasure({ key: scopeKey, status: null, error: error instanceof Error ? error.message : "读取失败" });
      });
    }
    return () => { current = false; };
  }, [scopeKey, mapKey, worker_running, summary?.feature_progress?.active]);
  const autoProjection = useRef({ scopeKey: "", applied: false });
  const projectionParamsRef = useRef(projParams);
  projectionParamsRef.current = projParams;
  useEffect(() => {
    if (autoProjection.current.scopeKey !== scopeKey) autoProjection.current = { scopeKey, applied: false };
    if (!scope.session_ids.length && !scope.days.length) {
      setAppliedRequest(null);
      return;
    }
    if (scopeMeasure.key !== scopeKey || !scopeMeasure.status || tab !== "speakers") return;
    const { embedded, limit } = scopeMeasure.status;
    if (embedded < 5 || embedded > limit) {
      autoProjection.current.applied = false;
      setAppliedRequest(null);
    } else if (!autoProjection.current.applied) {
      autoProjection.current.applied = true;
      setAppliedRequest(buildRequest(scope, projectionParamsRef.current));
    }
  }, [scopeKey, scopeMeasure, tab]);
  const defaultScopeAttempted = useRef(false);
  useEffect(() => {
    const latestDay = days.find((item) => item.session_count > 0);
    if (tab !== "speakers" || selectedSessionId || scope.session_ids.length || scope.days.length ||
        !scopeFollowsSession.current || defaultScopeAttempted.current || !latestDay) return;
    defaultScopeAttempted.current = true;
    let current = true;
    const day = latestDay.day;
    void api.sessionsForDay(day).then((result) => {
      const latest = result.sessions?.[result.sessions.length - 1];
      const group = latest && result.meeting_groups?.find((item) => item.session_ids.includes(latest.session_id));
      if (current && scopeFollowsSession.current && latest) void inspectIdentitySession(latest.session_id, day, true, group?.session_ids);
    }).catch(() => undefined);
    return () => { current = false; };
  }, [tab, selectedSessionId, scopeKey, days]);
  const projectionStale = !!appliedRequest && JSON.stringify(appliedRequest) !== JSON.stringify(buildRequest(scope, projParams));
  const [identityReview, setIdentityReview] = useState<IdentityReview | null>(null);
  const [meetingPendingCount, setMeetingPendingCount] = useState<number | null>(null);
  // Identification progress for the 声纹 gate row + stepper.
  const [idStatus, setIdStatus] = useState<IdentificationStatus | null>(null);
  const [llm, setLlm] = useState<DailyLlmResult | null>(null);
  // 观点 tab view: the per-session editable workspace (default) vs. the legacy read-only
  // 日报汇总 (daily rollup) reusing LlmResultPanel.
  const [llmMode, setLlmMode] = useState<"session" | "daily">("session");
  const [highlightedSegmentId, setHighlightedSegmentId] = useState<string | null>(null);
  const [bootstrapError, setBootstrapError] = useState<string | null>(null);
  const [bootstrapped, setBootstrapped] = useState(false);
  // ⌘K command palette (keyboard-driven launcher); closed by default.
  const [paletteOpen, setPaletteOpen] = useState(false);
  // The 对话分析 charts use recharts ResponsiveContainer, which measures 0 width inside a
  // collapsed <details> (display:none) and never re-measures on expand — so mount them only
  // once the section is open, when the container has its real (full) width.
  const [analysisOpen, setAnalysisOpen] = useState(false);
  useHotkeys({
    // Dialog 打开时不开 ⌘K(模态优先,防止面板叠开并抢焦点)。
    "mod+k": (e) => {
      if (dialogRequest) return;
      e.preventDefault();
      setPaletteOpen((v) => !v);
    },
    // Enter:优先执行最新可操作 toast 的主操作(如「立即审核 ↵」);
    // 首页无 toast 时 = 开始审核(设计稿全局键盘映射)。输入框聚焦时自动旁路。
    enter: (e) => {
      if (dialogRequest || paletteOpen) return;
      const actionable = [...toasts].reverse().find((toast) => toast.onAction);
      if (actionable) {
        e.preventDefault();
        actionable.onAction?.();
        return;
      }
      if (tab === "home") {
        e.preventDefault();
        setTab("review");
      }
    },
    // Esc 只关最上层:Dialog(自行捕获处理)> ⌘K > 最新 toast。消费时标记
    // preventDefault,useHotkeys 会跳过已消费的键(其它监听者不再重复响应)。
    escape: (e) => {
      if (dialogRequest) return;
      if (paletteOpen) { e.preventDefault(); setPaletteOpen(false); return; }
      const last = toasts[toasts.length - 1];
      if (last) { e.preventDefault(); dismiss(last.id); }
    },
    // 数字 1–5 直达主导航,t 切换主题(输入框聚焦时旁路;模态/⌘K 打开时让位)。
    ...Object.fromEntries(
      SIDEBAR_NAV.filter((n) => n.key).map((n) => [n.key!, () => { if (!dialogRequest && !paletteOpen) setTab(n.id); }])
    ),
    t: () => { if (!dialogRequest && !paletteOpen) themeController.toggle(); }
  });
  // Global transcript search, driven from the palette: the typed query + its async results.
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<SearchResult[]>([]);
  // 首页 overview 提升到 App:今日页与侧栏「审核」徽标共用一次获取;审核动作
  // (queueVersion)或 rename/delete(sessionsVersion)后刷新,保持徽标即时。
  const [overview, setOverview] = useState<HomeOverview | null>(null);
  const [overviewError, setOverviewError] = useState<string | null>(null);
  // 身份/人物操作(onPeopleChanged)也 bump 这个计数,保证 参与人 列与徽标不落后。
  const [overviewVersion, setOverviewVersion] = useState(0);
  useEffect(() => {
    let stale = false;
    api
      .homeOverview()
      .then((data) => { if (!stale) { setOverview(data); setOverviewError(null); } })
      .catch((err) => { if (!stale) setOverviewError(err instanceof Error ? err.message : "加载失败"); });
    return () => { stale = true; };
  }, [queueVersion, sessionsVersion, worker_running, overviewVersion]);
  // Mirror bootstrap state into a ref so the mount-time poll interval reads the latest value
  // (its closure captures the initial state).
  const bootstrappedRef = useRef(false);
  const sessionExcludedPersonIds = useMemo(() => {
    const isCurrentSingleSessionProjection =
      !!selectedSessionId &&
      identityReview?.session_id === selectedSessionId &&
      appliedRequest?.session_ids?.length === 1 &&
      appliedRequest.session_ids[0] === selectedSessionId &&
      (appliedRequest.days?.length ?? 0) === 0;
    if (!isCurrentSingleSessionProjection) return [];

    const ids = new Set<string>();
    for (const participant of identityReview.participants) {
      if (participant.status === "absent") ids.add(participant.person_id);
    }
    for (const candidate of identityReview.candidates) {
      if (candidate.status === "excluded" && candidate.person_id) ids.add(candidate.person_id);
    }
    return Array.from(ids).sort();
  }, [selectedSessionId, identityReview, appliedRequest]);

  useEffect(() => {
    let stale = false;
    setIdentityReview(null);
    if (selectedSessionId) {
      void api.identityReview(selectedSessionId).then((review) => {
        if (!stale && review.session_id === selectedSessionId &&
          Array.isArray(review.participants) && Array.isArray(review.candidates)) setIdentityReview(review);
      }).catch(() => undefined);
    }
    return () => { stale = true; };
  }, [selectedSessionId, mapKey]);

  useEffect(() => {
    bootstrappedRef.current = bootstrapped;
  }, [bootstrapped]);
  // Mirror tasksOpen into a ref so the mount-time poll closure re-reads the latest value.
  const tasksOpenRef = useRef(false);
  useEffect(() => {
    tasksOpenRef.current = tasksOpen;
  }, [tasksOpen]);

  // Wrap any async action so a rejected api call surfaces a dismissable error toast.
  function guard<A extends unknown[]>(fn: (...args: A) => Promise<unknown>) {
    return async (...args: A) => {
      try {
        await fn(...args);
      } catch (err) {
        push(t.error.title, err instanceof Error ? err.message : undefined);
      }
    };
  }

  async function refreshDevices() {
    try {
      setSources((await api.devices()).sources ?? []);
    } catch {
      /* keep last-known sources on transient errors */
    }
  }

  async function refreshDays() {
    // Fetch the day list and the per-day processing/ready aggregate together so the
    // rail can render a live badge during a run, not only on running -> idle.
    const [daysResult, statusResult] = await Promise.all([api.days(), api.dayStatus().catch(() => ({ days: [] }))]);
    const statusDays = statusResult.days ?? [];
    setDays(mergeDaysWithStatus(daysResult.days ?? [], statusDays));
    setDayStatus(statusDays);
  }

  // Reload the enriched person roster (enrollment + attribution counts) for the People panel.
  async function refreshPeople() {
    const sequence = ++peopleSequence.current;
    setPeopleLoading(true);
    setPeopleError(null);
    try {
      const result = await api.people();
      if (sequence === peopleSequence.current) setPeople(result.people ?? []);
    } catch (err) {
      if (sequence === peopleSequence.current) setPeopleError(err instanceof Error ? err.message : "人物读取失败");
    } finally {
      if (sequence === peopleSequence.current) setPeopleLoading(false);
    }
  }

  // A teaching mutation (label/enroll/suggest/auto-attribute) landed: reload the People roster,
  // refresh the base persons list and the recoloured projection without leaving selection mode.
  function onPeopleChanged() {
    void refreshPeople();
    void api.persons().then((r) => setPersons(r.persons ?? [])).catch(() => undefined);
    void refreshIdStatus();
    setMapKey((k) => k + 1);
    // 身份/人物变化也会改变首页的 参与人 列与侧栏徽标 → 触发 overview 重取。
    setOverviewVersion((v) => v + 1);
  }

  // Identification progress (未识别 counter + stepper signals) for the 声纹 tab.
  const refreshIdStatus = useCallback(() => {
    void api.identificationStatus().then(setIdStatus).catch(() => undefined);
  }, []);

  // Lazily load the full task list — only when the TaskList panel is open. The SSE
  // summary feeds counts/progress; the heavy per-row detail is fetched on demand.
  async function refreshTasks() {
    const result = await api.statusTasks();
    setTasks(result.tasks ?? []);
  }

  // Load the initial workspace state. If the backend/API is unreachable, surface an
  // actionable error + retry instead of silently rendering an empty workspace.
  async function refreshBootstrap() {
    setBootstrapError(null);
    try {
      const [personsResult, healthResult, daysResult, statusResult, devicesResult] = await Promise.all([
        api.persons(),
        api.health(),
        api.days(),
        api.dayStatus().catch(() => ({ days: [] })),
        api.devices(),
        refreshPeople()
      ]);
      const statusDays = statusResult.days ?? [];
      setPersons(personsResult.persons ?? []);
      setHealth(healthResult);
      setDays(mergeDaysWithStatus(daysResult.days ?? [], statusDays));
      setDayStatus(statusDays);
      setSources(devicesResult.sources ?? []);
      setBootstrapped(true);
    } catch (err) {
      setBootstrapError(err instanceof Error ? err.message : "API bootstrap failed");
    }
  }

  // Refresh the identification progress (gate + stepper) whenever the 声纹 tab is opened.
  useEffect(() => {
    if (tab === "speakers") refreshIdStatus();
  }, [tab, refreshIdStatus, worker_running, summary?.feature_progress?.active]);

  useEffect(() => {
    // When Inbox is active, MeetingInboxPanel already loads the full meeting list and reports
    // the exact pending count via onPendingChange — avoid a redundant parallel /api/meetings?limit=1.
    if (tab === "inbox") return;
    let current = true;
    void api.meetings(1).then((result) => {
      if (current && typeof result.pending === "number") setMeetingPendingCount(result.pending);
    }).catch(() => undefined);
    return () => { current = false; };
  }, [tab, queueVersion, sessionsVersion, worker_running, overviewVersion]);

  useEffect(() => {
    void refreshBootstrap();
    const timer = setInterval(() => {
      // Don't poll while the bootstrap-error screen is up: refreshBootstrap (重试) is the
      // sole recovery path, so the rail can't fill with days while the center stays errored.
      if (!bootstrappedRef.current || document.visibilityState === "hidden") return;
      void refreshDevices();
      // Backstop the running -> idle day refresh: if that single SSE transition is missed
      // (dropped/coalesced frame), the poll still surfaces a freshly produced day. This also
      // refreshes the per-day processing/ready badge live during a run.
      void refreshDays().catch(() => undefined);
      // Keep the lazily-fetched task list fresh while its panel is open.
      if (tasksOpenRef.current) void refreshTasks().catch(() => undefined);
    }, DEVICE_POLL_MS);
    return () => clearInterval(timer);
  }, []);

  async function handleImport(root: string) {
    if (!root) return;
    await api.importDir(root);
    await api.run(); // import only enqueues; explicitly start the background worker.
    // The new day appears once the run finishes (the running -> idle effect calls
    // refreshDays): import is async and days derive from sessions that exist only after
    // the pipeline drains, so refreshing here would just re-fetch the same empty list.
  }

  async function selectDay(day: string) {
    setSelectedDay(day);
    setClusterDay(day); // keep the 声纹聚类 panel in sync with the rail selection
    setSelectedSessionId(null);
    setSession(null);
    setHighlightedSegmentId(null);
    try {
      setLlm(await api.dailyLlm(day));
    } catch {
      setLlm(null);
    }
  }

  async function selectSession(id: string, followScope = true) {
    if (followScope) {
      scopeFollowsSession.current = true;
      setScope((previous) => previous.days.length === 0 && previous.session_ids.length === 1 && previous.session_ids[0] === id
        ? previous : { session_ids: [id], days: [] });
    }
    setSelectedSessionId(id);
    setHighlightedSegmentId(null);
    setSession(await api.session(id));
  }

  async function inspectIdentitySession(sessionId: string, day?: string, followScope = true, scopeSessionIds?: string[], panel: "identity" | "label" = "identity") {
    if (day && day !== selectedDay) {
      setSelectedDay(day);
      setClusterDay(day);
      try {
        setLlm(await api.dailyLlm(day));
      } catch {
        setLlm(null);
      }
    }
    setRightTab(panel);
    if (followScope && scopeSessionIds && scopeSessionIds.length > 1) {
      scopeFollowsSession.current = false;
      setScope({ session_ids: scopeSessionIds, days: [] });
      await selectSession(sessionId, false);
    } else await selectSession(sessionId, followScope);
  }

  // Debounced global transcript search: while the palette is open and the query is >=2 chars,
  // hit /api/transcripts/search ~200ms after the last keystroke; shorter/blank queries clear the
  // results. Each run is guarded by a stale flag so an out-of-order response can't overwrite a
  // newer query's results.
  useEffect(() => {
    const q = searchQuery.trim();
    if (!paletteOpen || q.length < 2) {
      setSearchResults([]);
      return;
    }
    let stale = false;
    const timer = setTimeout(() => {
      void api
        .search(q, 30)
        .then((r) => { if (!stale) setSearchResults(r.results ?? []); })
        .catch(() => { if (!stale) setSearchResults([]); });
    }, 200);
    return () => {
      stale = true;
      clearTimeout(timer);
    };
  }, [searchQuery, paletteOpen]);

  // Jump from a search hit straight to its utterance: load+select its session (so the 审核 panel
  // has data), switch to that tab, highlight the segment (the existing `.hl`/scroll path makes it
  // visible), and best-effort play its audio. Audio playback failures are swallowed — the jump +
  // highlight is the contract.
  async function jumpToSegment(segment_id: string, session_id: string) {
    await selectSession(session_id);
    setTab("review");
    setHighlightedSegmentId(segment_id);
    try {
      await new Audio(api.audioUrl(segment_id)).play();
    } catch {
      /* best-effort: highlight + scroll is enough */
    }
  }

  async function reloadSession() {
    if (selectedSessionId) setSession(await api.session(selectedSessionId));
  }

  // Name a session (empty clears it), then refetch the by-day session list so the new name shows.
  async function handleRenameSession(sessionId: string, name: string) {
    await api.renameSession(sessionId, name);
    setSessionsVersion((v) => v + 1);
  }

  // 采纳 AI 预审的说话人建议:逐段 override 归属到建议人,并接受这些段;
  // 然后重载会话让 turn 重新按新身份分组。
  async function handleAdoptSpeaker(segmentIds: string[], personId: string) {
    for (const id of segmentIds) await api.overridePerson(id, personId);
    await api.batchReview(segmentIds, "accepted");
    await reloadSession();
    setQueueVersion((v) => v + 1);
  }

  // Delete a session (cascades server-side), then refresh the day + session lists and the review
  // queue; if the deleted session was open, clear the selection so the panel doesn't show stale data.
  async function handleDeleteSession(sessionId: string) {
    await api.deleteSession(sessionId);
    if (sessionId === selectedSessionId) {
      setSelectedSessionId(null);
      setSession(null);
      setHighlightedSegmentId(null);
    }
    setSessionsVersion((v) => v + 1);
    setQueueVersion((v) => v + 1);
    await refreshDays();
  }

  // Patch the given segments' review_status in local session state, leaving everything else
  // untouched. Pure functional update so React sees a new object and TurnBlock re-renders.
  function patchSegmentStatuses(updates: Map<string, ReviewStatus>) {
    setSession((prev) =>
      prev
        ? {
            ...prev,
            segments: prev.segments.map((seg) =>
              updates.has(seg.segment_id) ? { ...seg, review_status: updates.get(seg.segment_id)! } : seg
            )
          }
        : prev
    );
  }

  // Restore each segment to a remembered prior status: those that were 'pending_review' get
  // their review row CLEARED (api.clearReview), the rest re-batched per their prior status.
  // Used by the Undo affordance on accept/reject/needs_fix.
  async function restorePriorStatuses(prior: Map<string, ReviewStatus>) {
    const byStatus = new Map<ReviewStatus, string[]>();
    for (const [id, status] of prior) {
      const bucket = byStatus.get(status) ?? [];
      bucket.push(id);
      byStatus.set(status, bucket);
    }
    for (const [status, ids] of byStatus) {
      if (status === "pending_review") await api.clearReview(ids);
      else await api.batchReview(ids, status);
    }
  }

  // OPTIMISTIC batch review: flip local state immediately (no refetch first), call the API,
  // then offer an Undo toast. On API failure, roll the local state back.
  async function handleBatchReview(segment_ids: string[], status: ReviewStatus) {
    if (!session || segment_ids.length === 0) return;
    // Snapshot each affected segment's PREVIOUS status so Undo / rollback can restore it.
    const byId = new Map(session.segments.map((s) => [s.segment_id, s.review_status as ReviewStatus]));
    const priorById = new Map<string, ReviewStatus>(
      segment_ids.map((id) => [id, byId.get(id) ?? "pending_review"])
    );

    // Update the UI instantly.
    patchSegmentStatuses(new Map(segment_ids.map((id) => [id, status])));

    try {
      await api.batchReview(segment_ids, status);
    } catch (err) {
      // Roll back to the captured previous statuses and surface the error.
      patchSegmentStatuses(priorById);
      push(t.error.title, err instanceof Error ? err.message : undefined);
      return;
    }

    const verb = t.review[status as keyof typeof t.review] ?? status;
    pushAction(`已${verb} ${segment_ids.length} 段`, "撤销", () => {
      void guard(async () => {
        await restorePriorStatuses(priorById);
        patchSegmentStatuses(priorById);
        await reloadSession();
        setQueueVersion((v) => v + 1);
      })();
    });

    // Reconcile session-level review_status in the background (AFTER the optimistic update,
    // so the UI never blocks on it).
    void reloadSession().catch(() => undefined);
    // Refetch the review queue so a session that just lost its last pending segment drops out.
    setQueueVersion((v) => v + 1);
  }

  // OPTIMISTIC accept-整场: mark every still-pending segment accepted at once, call
  // accept-remaining, offer Undo. Only the pending segments are affected (so Undo only
  // reverts those back to pending — already-rejected/needs_fix segments are left alone).
  async function handleAcceptSession() {
    if (!session) return;
    const pendingIds = session.segments.filter((s) => s.review_status === "pending_review").map((s) => s.segment_id);
    if (pendingIds.length === 0) return;
    const priorById = new Map<string, ReviewStatus>(pendingIds.map((id) => [id, "pending_review" as ReviewStatus]));

    patchSegmentStatuses(new Map(pendingIds.map((id) => [id, "accepted" as ReviewStatus])));

    try {
      await api.acceptRemaining(session.session_id);
    } catch (err) {
      patchSegmentStatuses(priorById);
      push(t.error.title, err instanceof Error ? err.message : undefined);
      return;
    }

    pushAction(`已${t.review.accepted} ${pendingIds.length} 段`, "撤销", () => {
      void guard(async () => {
        await api.clearReview(pendingIds);
        patchSegmentStatuses(priorById);
        await reloadSession();
        setQueueVersion((v) => v + 1);
      })();
    });

    void reloadSession().catch(() => undefined);
    // The whole session is now reviewed — refetch the queue so it leaves the inbox.
    setQueueVersion((v) => v + 1);
  }

  // 后端管道现在自动完成"提取→匹配→剔除→聚类"(identify_speakers 叶子任务),前端不再
  // 静默补跑匹配;这里只保留手动重触发,跑的是完整识别通道而不只是匹配。
  async function handleMatchCurrentSession() {
    if (!session) return;
    const res = await api.identifySession(session.session_id);
    const prunedCount = Object.values(res.pruned.pruned).reduce((a, b) => a + b, 0);
    push(
      "已重新识别当前会话",
      `归属 ${res.attributed.assigned}/${res.attributed.total} 段 · 剔除 ${prunedCount} · 纠偏 ${res.corrections_applied}`,
      "success"
    );
    onPeopleChanged();
    await reloadSession();
  }

  function highlightEvidence(candidateId: string) {
    const candidate = (llm?.memory_candidates ?? []).find((c) => c.candidate_id === candidateId);
    setHighlightedSegmentId(candidate?.evidence_segment_ids?.[0] ?? null);
    // The cited segment lives in the 审核 (review) tab; jump there so the highlight is visible
    // (panels are no longer co-mounted, so setting the id alone would leave the user on 观点).
    setTab("review");
  }

  const speakers = session ? Array.from(new Set(session.segments.map((s) => s.speaker))) : [];
  const gateOn = health?.require_accepted_transcripts ?? false;

  // Summary-derived counts (the SSE stream no longer carries the full task array).
  const counts = summary?.status_counts ?? {};
  const summaryTotal = summary?.total ?? 0;
  const inFlightCount = IN_FLIGHT_STATUSES.reduce((n, s) => n + (counts[s] ?? 0), 0);
  // Prefer the backend's settled-task count (it knows retryable-but-exhausted failures count
  // as done); fall back to total-minus-active only for an older backend without done_total.
  const doneCount =
    summary?.done_total ??
    (summaryTotal > 0 ? summaryTotal - (counts["pending"] ?? 0) - (counts["claimed"] ?? 0) - (counts["running"] ?? 0) : 0);

  const firstRun = summaryTotal === 0 && days.length === 0;

  const importing = !!import_progress?.active;
  // The pipeline is "running" if importing, the worker is alive, OR a task is mid-flight.
  const pipelineRunning = importing || worker_running || inFlightCount > 0;

  // Re-list days whenever the pipeline finishes (running -> idle), so a completed run
  // surfaces its new day without a manual refresh.
  const wasPipelineRunning = useRef(false);
  useEffect(() => {
    if (wasPipelineRunning.current && !pipelineRunning) {
      void refreshDays().catch((err) => push(t.error.title, err instanceof Error ? err.message : undefined));
    }
    wasPipelineRunning.current = pipelineRunning;
  }, [pipelineRunning]);

  // Live progress: import phase first (copying files), then transcription/processing
  // driven by the compact summary counts. At idle / 100% the bar disappears.
  const inFlight = worker_running || inFlightCount > 0;
  const featureProgress = !importing && summary?.feature_progress?.active ? summary.feature_progress : null;
  const current: Stage = summary?.active_stage ? stageForTaskType(summary.active_stage) : "device";
  const total = importing ? import_progress!.total : featureProgress?.total ?? (inFlight ? summaryTotal : 0);
  const done = importing ? import_progress!.done : featureProgress?.done ?? doneCount;
  const progressLabel = importing
    ? import_progress?.phase === "scanning"
      ? "扫描源文件"
      : `导入新增 ${import_progress!.done}/${import_progress!.total}${import_progress!.current ? ` · ${import_progress!.current}` : ""}`
    : featureProgress
      ? `声纹/情绪提取 · ${featureProgress.current || featureProgress.target_id} · 已运行 ${elapsedZh(featureProgress.elapsed_seconds)}`
    : summary?.active_stage
      ? taskTypeZh(summary.active_stage)
      : STAGES.find((s) => s.id === current)?.label;

  // Per-stage breakdown + ETA need the full task list (durations live there, not in the
  // summary), so they show in the always-visible header without the heavy task fetch.
  const stageBreakdown = featureProgress
    ? [
        { label: "声纹", done: featureProgress.embedded, total: featureProgress.total_segments },
        { label: "情绪", done: featureProgress.emoted, total: featureProgress.total_segments }
      ]
    : stageBreakdownFromSummary(summary?.stage_counts);
  const etaSeconds = importing ? import_progress?.eta_seconds ?? null : summary?.eta_seconds ?? null;
  // The summary's failed_total counts terminal + retry-exhausted failures (matching the
  // backend's "done" semantics); the task-list fallback over-counts retryable failures that
  // still have attempts left, but only applies when the summary hasn't arrived yet.
  const failedCount = summary?.failed_total ?? tasks.filter((tk) => tk.status.startsWith("failed")).length;

  // ⌘K command set, rebuilt from current state each render: jump to any tab, open any
  // loaded day (-> 审核), or run a global action. Keep to navigation/tab jumps for now —
  // only actions trivially callable from App scope.
  const TAB_LABELS = PAGE_TITLES;
  const commands: Command[] = [
    ...(Object.keys(TAB_LABELS) as TabId[]).map((id) => ({
      id: `tab-${id}`,
      title: `前往「${TAB_LABELS[id]}」`,
      group: "命令",
      keywords: `${id} ${TAB_LABELS[id]} tab`,
      run: () => setTab(id)
    })),
    {
      id: "action-toggle-theme",
      title: "切换明暗主题",
      group: "命令",
      keywords: "theme dark light 主题 明暗",
      run: () => themeController.toggle()
    },
    ...days.map(({ day }) => ({
      id: `day-${day}`,
      title: `打开 ${day}`,
      group: "命令",
      keywords: `day ${day} 审核`,
      run: () => {
        void guard(selectDay)(day);
        setTab("review");
      }
    })),
    {
      id: "action-refresh-days",
      title: "刷新日期列表",
      group: "命令",
      keywords: "refresh days reload",
      run: () => void refreshDays().catch(() => undefined)
    }
  ];

  // Async transcript-search hits rendered as palette items(设计稿「语义检索」分组):
  // mono 时间戳/说话人 chip + 命中片段(匹配子串加粗),右侧「↵ 跳转」,选中跳到该话语。
  const searchItems: Command[] = searchResults.map((r) => ({
    id: `search-${r.segment_id}`,
    title: r.text,
    node: (
      <>
        <span className="cmdk-time num">{r.day} · {r.speaker}</span>
        {highlightMatch(r.text, searchQuery.trim())}
      </>
    ),
    hint: "↵ 跳转",
    group: "语义检索",
    run: () => void guard(jumpToSegment)(r.segment_id, r.session_id)
  }));

  // The bootstrap-error screen pre-empts every tab: 重试 (refreshBootstrap) is the sole
  // recovery path, so don't let a tab render an empty workspace behind it.
  if (bootstrapError && !bootstrapped) {
    return (
      <main className="workbench bare">
        <AmbientBackground />
        <section className="tab-page single">
          <div className="empty error-state" role="alert">
            <Icon name="run" className="empty-icon" />
            <h3>后端或 API 不可用</h3>
            <p>{bootstrapError}</p>
            <button className="primary" onClick={() => void refreshBootstrap()}>
              <Icon name="refresh" /> 重试
            </button>
          </div>
        </section>
        <Toasts toasts={toasts} onDismiss={dismiss} />
        <DialogHost request={dialogRequest} onSettle={settleDialog} />
      </main>
    );
  }

  // 今日 (home): the default landing — 待审 hero + 人物/覆盖卡 + 管道 spine + 最近会话表.
  function renderHome() {
    return (
      <HomePanel
        overview={overview}
        error={overviewError}
        summary={summary}
        importProgress={import_progress}
        running={pipelineRunning}
        onStartReview={() => setTab("review")}
        onGoMemory={() => setTab("memory")}
        onGoPipeline={() => setTab("ingest")}
        onOpenSession={(sid, day) => {
          void guard(async () => {
            await selectDay(day);
            await selectSession(sid);
          })();
          setTab("review");
        }}
      />
    );
  }

  // 管道 (ingest) — 控制室三栏:阶段栈 | 实时转写流 | 任务栏(运行控制/设备导入/任务列表)。
  function renderIngest() {
    return (
      <PipelinePanel
        summary={summary}
        importProgress={import_progress}
        running={pipelineRunning}
        onGoReview={() => setTab("inbox")}
        push={push}
        progress={
          total > 0 ? (
            <Progress
              done={done}
              total={total}
              label={progressLabel}
              stages={importing ? undefined : stageBreakdown}
              etaSeconds={etaSeconds}
              etaConfidence={importing ? undefined : summary?.eta_confidence}
            />
          ) : null
        }
        runInspector={
          <div id="panel-run">
            <RunInspector
              workerRunning={pipelineRunning}
              taskCount={summaryTotal}
              gateOn={gateOn}
              onRun={guard(() => api.run())}
              onStop={guard(() => api.stop())}
            />
          </div>
        }
        devicePanel={
          <div id="panel-device">
            <DevicePanel sources={sources ?? []} onImport={guard(handleImport)} onRefresh={() => void refreshDevices()} />
          </div>
        }
        taskList={
          <TaskList
            tasks={tasks}
            taskCount={summaryTotal}
            failedCount={failedCount}
            onToggle={(open) => {
              setTasksOpen(open);
              if (open) void refreshTasks().catch(() => undefined);
            }}
            onRetry={guard(async (taskId: string) => { await api.retry(taskId); await api.run(); await refreshTasks(); })}
            onRetryAllFailed={guard(async () => { await api.retryFailed(); await api.run(); await refreshTasks(); })}
          />
        }
      />
    );
  }

  // 记忆 (memory): 确认/拒绝/搁置记忆候选,确认即 Ed25519 签名并写回 vault。
  function renderMemory() {
    return (
      <MemoryPanel
        push={push}
        onPlaybackError={(message) => push("音频播放失败", message)}
        onJumpToSegment={(segmentId, sessionId) => void guard(jumpToSegment)(segmentId, sessionId)}
      />
    );
  }

  // 审核 (review): the day/session picker on the left, the selected session's transcript +
  // speaker mapping on the right. Empty states when no day/session is chosen.
  function renderReview() {
    return (
      <div className="tab-page two-col">
        <aside className="col-nav">
          <div className="nav-mode" role="tablist" aria-label="审核浏览方式">
            <button
              type="button"
              role="tab"
              aria-selected={reviewMode === "queue"}
              className={`nav-mode-btn${reviewMode === "queue" ? " active" : ""}`}
              onClick={() => setReviewMode("queue")}
            >
              待审队列
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={reviewMode === "days"}
              className={`nav-mode-btn${reviewMode === "days" ? " active" : ""}`}
              onClick={() => setReviewMode("days")}
            >
              按天浏览
            </button>
          </div>
          {reviewMode === "queue" ? (
            <ReviewQueue
              activeSessionId={selectedSessionId}
              version={queueVersion}
              onOpen={(sid, day) => {
                void guard(async () => {
                  await selectDay(day);
                  await selectSession(sid);
                })();
              }}
            />
          ) : (
            <WorkspaceNav
              days={days}
              dayStatus={dayStatus}
              selectedDay={selectedDay}
              selectedSessionId={selectedSessionId}
              sessionsVersion={sessionsVersion}
              onSelectDay={(d) => void guard(selectDay)(d)}
              onSelectSession={(id) => void guard(selectSession)(id)}
              onRenameSession={(id, name) => guard(handleRenameSession)(id, name)}
              onDeleteSession={(id) => guard(handleDeleteSession)(id)}
              confirm={confirm}
              promptText={promptText}
            />
          )}
        </aside>
        <section className="col-content" id="panel-transcript">
          {session ? (
            <>
              <TranscriptReviewPanel
                session={session}
                persons={persons ?? []}
                highlightedSegmentId={highlightedSegmentId}
                onBatchReview={handleBatchReview}
                onAcceptSession={handleAcceptSession}
                onMatchCurrentSession={guard(handleMatchCurrentSession)}
                onPlaybackError={(message) => push("音频播放失败", message)}
                onAdoptSpeaker={guard(handleAdoptSpeaker)}
                onRenameSession={(name) => guard(async () => {
                  await handleRenameSession(session.session_id, name);
                  await reloadSession();
                })()}
                promptText={promptText}
                onArchive={() => setTab("home")}
              />
              <SpeakerPanel
                speakers={speakers}
                persons={persons ?? []}
                onAssign={guard(async (speaker, personId) => { await api.assignPerson(speaker, personId); await reloadSession(); })}
                onCreatePerson={guard(async (name) => { await api.createPerson(name); setPersons((await api.persons()).persons ?? []); })}
              />
            </>
          ) : firstRun ? (
            <div className="empty">
              <Icon name="device" className="empty-icon" />
              <h3>{t.empty.firstRun}</h3>
              <p>{t.empty.firstRunHint}</p>
            </div>
          ) : !selectedDay ? (
            <div className="empty">
              <Icon name="inbox" className="empty-icon" />
              <h3>{t.empty.pickDay}</h3>
              <p>{t.empty.pickDayHint}</p>
            </div>
          ) : (
            <div className="empty">
              <Icon name="clock" className="empty-icon" />
              <h3>{t.empty.pickSession}</h3>
              <p>{t.empty.pickSessionHint}</p>
            </div>
          )}
        </section>
      </div>
    );
  }

  // 声纹: automatic processing status above the scope, map and session-review workspace.
  function renderSpeakers() {
    // ONE inspected-day source of truth: the left projection scope/day rail drives the same day for
    // extraction and analytics; do not add a second date picker in the top action rail.
    const inspectDay = clusterDay || selectedDay;
    // 非发言人 (噪音/多人) labels — passed to the analytics charts so noise is filtered out and
    // can't masquerade as a real speaker.
    const nonSpeakerLabels = new Set(
      (people ?? []).filter((p) => p.person_type === "non_speaker").map((p) => p.display_name)
    );
    return (
      <div className="tab-page single speakers-layout">
        {/* Voiceprint extraction is automatic; the pipeline remains the source of status. */}
        <section className="speakers-toolbar card">
          <div className="speakers-toolbar-title">
            <Icon name="mic" />
            <strong>身份审核</strong>
            <span className="dim">点击云图试听，框选拆分重复或混合声音</span>
          </div>
          <div className="speakers-toolbar-right">
            <div className="speakers-extract muted" role="status">
              声纹自动处理{idStatus ? ` · 已覆盖 ${idStatus.embedded}/${idStatus.total}` : ""}
              {summary?.feature_progress?.active ? " · 正在提取" : ""}
              {summary?.failed_total ? ` · 管道有 ${summary.failed_total} 项失败` : ""}
            </div>
            <button
              type="button"
              className={`ghost ghost-sm speakers-adv-toggle${advancedVoiceprintTools ? " active" : ""}`}
              aria-pressed={advancedVoiceprintTools}
              onClick={toggleAdvancedVoiceprintTools}
              title="展开或收起 UMAP 参数、邻域纠偏与短段清理等高级调试工具"
            >
              {advancedVoiceprintTools ? "收起高级工具" : "高级工具"}
            </button>
          </div>
        </section>

        {/* Main row: scope controls | voiceprint evidence map | session identity gate. */}
        <div className="speakers-main speakers-main-proj">
          <div className="speakers-proj-rail">
            <ScopeSelector
              value={scope}
              refreshVersion={mapKey}
              activeSessionId={selectedSessionId}
              activeSessionDay={inspectDay}
              onInspectSession={(sessionId, day, followScope, scopeSessionIds) => void guard(inspectIdentitySession)(sessionId, day, followScope, scopeSessionIds)}
              onLabelSession={(sessionId, day) => void guard(async () => {
                labelScrollRequested.current = true;
                await inspectIdentitySession(sessionId, day, true, undefined, "label");
                requestAnimationFrame(() => speakersPeopleRef.current?.scrollIntoView?.({ behavior: "smooth", block: "start" }));
              })()}
              onChange={(next) => {
                // A manual scope edit ends the "follow the reviewed session" default.
                scopeFollowsSession.current = false;
                setScope(next);
              }}
            />
            {advancedVoiceprintTools ? (
              <ProjectionControls
                value={projParams}
                onChange={setProjParams}
                onApply={() => setAppliedRequest(buildRequest(scope, projParams))}
                scopeStatus={scopeMeasure.key === scopeKey ? scopeMeasure.status : null}
                counting={scopeMeasure.key !== scopeKey}
                scopeError={scopeMeasure.key === scopeKey ? scopeMeasure.error : null}
                processing={projectionRunning}
              />
            ) : scopeMeasure.key === scopeKey && scopeMeasure.status && scopeMeasure.status.embedded > scopeMeasure.status.limit ? (
              <div className="card vmap-mixed-badge" role="alert">
                当前范围有 {scopeMeasure.status.embedded} 段，超过上限 {scopeMeasure.status.embedded - scopeMeasure.status.limit} 段（上限 {scopeMeasure.status.limit}），请缩小日期或会话范围。
              </div>
            ) : null}
          </div>
          <div className="speakers-map">
            <VoiceprintMap
              refreshVersion={mapKey}
              request={appliedRequest}
              stale={projectionStale}
              onState={(state) => setProjectionRunning(state.status === "loading")}
              onPlaybackError={(message) => push("音频播放失败", message)}
              people={people ?? []}
              peopleLoading={peopleLoading}
              peopleError={peopleError}
              onReloadPeople={() => void refreshPeople()}
              sessionExcludedPersonIds={sessionExcludedPersonIds}
              sessionCandidates={identityReview ? {
                session_id: identityReview.session_id,
                person_ids: [
                  ...identityReview.participants.filter((p) => p.status === "present").map((p) => p.person_id),
                  ...identityReview.candidates.filter((p) => p.status === "suggested" || p.status === "trusted")
                    .flatMap((p) => p.person_id ? [p.person_id] : []),
                ],
              } : undefined}
              onLabel={async (personId, segmentIds) => {
                await api.labelSegments(personId, segmentIds);
                push(`已标注 ${segmentIds.length} 段`, undefined, "success");
              }}
              onClearAttributions={async (segmentIds) => {
                const result = await api.clearSegmentAttributions(segmentIds);
                push(`已取消识别 ${result.cleared} 段`, undefined, "success");
                return result;
              }}
              onPreviewNeighborCorrection={advancedVoiceprintTools ? (body) => api.previewNeighborCorrection(body) : undefined}
              onApplyNeighborCorrection={advancedVoiceprintTools ? async (body) => {
                const result = await api.applyNeighborCorrection(body);
                push(`邻域纠偏 ${result.applied ?? result.changed} 段`, undefined, "success");
                return result;
              } : undefined}
              onChanged={onPeopleChanged}
            />
          </div>
          <div className="speakers-people" ref={speakersPeopleRef}>
            <div className="people-mode identity-mode" role="group" aria-label="身份工作台切换">
              <button
                type="button"
                className={rightTab === "identity" ? "active" : ""}
                aria-pressed={rightTab === "identity"}
                onClick={() => setRightTab("identity")}
              >
                会话身份
              </button>
              <button
                type="button"
                className={rightTab === "label" ? "active" : ""}
                aria-pressed={rightTab === "label"}
                onClick={() => setRightTab("label")}
              >
                补标发言
              </button>
              <button
                type="button"
                className={rightTab === "people" ? "active" : ""}
                aria-pressed={rightTab === "people"}
                onClick={() => setRightTab("people")}
              >
                人物库
              </button>
            </div>
            {rightTab === "identity" ? (
              <IdentityReviewPanel
                sessionId={selectedSessionId}
                refreshVersion={mapKey}
                showAdvancedTools={advancedVoiceprintTools}
                onChanged={onPeopleChanged}
                onReviewChange={setIdentityReview}
                onOpenSummary={() => {
                  setLlmMode("session");
                  setTab("llm");
                }}
                onOpenLabelSegments={() => setRightTab("label")}
                onOpenInbox={() => setTab("inbox")}
                push={push}
              />
            ) : rightTab === "label" ? (
              <SegmentLabelPanel
                sessionId={selectedSessionId}
                people={people}
                peopleLoading={peopleLoading}
                refreshVersion={mapKey}
                onChanged={onPeopleChanged}
                onPlaybackError={(message) => push("音频播放失败", message)}
                onOpenIdentity={() => setRightTab("identity")}
                onReady={() => {
                  if (!labelScrollRequested.current) return;
                  labelScrollRequested.current = false;
                  requestAnimationFrame(() => speakersPeopleRef.current?.scrollIntoView?.({ behavior: "smooth", block: "start" }));
                }}
                push={push}
              />
            ) : (
              <PeoplePanel
                refreshVersion={mapKey}
                sessionId={selectedSessionId}
                day={inspectDay}
                onChanged={onPeopleChanged}
                push={push}
                pushAction={pushAction}
                confirm={confirm}
              />
            )}
          </div>
        </div>

        {/* 对话分析 — session analytics, secondary to identity; collapsed by default. */}
        <details
          className="speakers-analysis card"
          onToggle={(e) => setAnalysisOpen((e.currentTarget as HTMLDetailsElement).open)}
        >
          <summary>对话分析(发言占比 · 情绪)</summary>
          <div className="speakers-analysis-body">
            {analysisOpen ? (
              <>
                <DynamicsCharts sessionId={selectedSessionId} nonSpeakerLabels={nonSpeakerLabels} />
                <EmotionCharts sessionId={selectedSessionId} nonSpeakerLabels={nonSpeakerLabels} />
              </>
            ) : null}
          </div>
        </details>
      </div>
    );
  }

  // 观点 (llm): the per-session editable workspace is the hero (edit transcript/prompt/result,
  // manual generate + publish to Obsidian). A 日报汇总 toggle exposes the legacy read-only daily
  // rollup (LlmResultPanel) behind a day picker.
  function renderLlm() {
    const modeToggle = (
      <div className="llm-mode card" role="tablist" aria-label="总结视图">
        <button
          type="button"
          role="tab"
          aria-selected={llmMode === "session"}
          className={`nav-mode-btn${llmMode === "session" ? " active" : ""}`}
          onClick={() => setLlmMode("session")}
        >
          会话总结
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={llmMode === "daily"}
          className={`nav-mode-btn${llmMode === "daily" ? " active" : ""}`}
          onClick={() => setLlmMode("daily")}
        >
          日报汇总
        </button>
      </div>
    );

    if (llmMode === "session") {
      return (
        <div className="tab-page single is-reading">
          {modeToggle}
          <ViewpointWorkspace
            initialDay={selectedDay}
            initialSessionId={selectedSessionId}
            onPlaybackError={(message) => push("音频播放失败", message)}
            confirm={confirm}
          />
        </div>
      );
    }

    return (
      <div className="tab-page single is-reading">
        {modeToggle}
        <div className="llm-daypick card">
          <label htmlFor="llm-day">总结日期</label>
          <select
            id="llm-day"
            value={selectedDay ?? ""}
            disabled={days.length === 0}
            onChange={(e) => {
              if (e.target.value) void guard(selectDay)(e.target.value);
            }}
          >
            <option value="" disabled>
              {days.length === 0 ? "暂无有数据的日期" : "选择有数据的日期…"}
            </option>
            {days.map((d) => (
              <option key={d.day} value={d.day}>
                {dayLabel(d.day)} · {d.session_count} 场
              </option>
            ))}
          </select>
        </div>
        {llm ? (
          <LlmResultPanel result={llm} onHighlightEvidence={highlightEvidence} />
        ) : (
          <div className="empty">
            <Icon name="inbox" className="empty-icon" />
            <h3>{t.empty.pickDay}</h3>
            <p>{t.empty.pickDayHint}</p>
          </div>
        )}
      </div>
    );
  }

  // 设置 (settings).
  function renderSettings() {
    return (
      <div className="tab-page single is-reading">
        <SettingsPanel onSaved={() => push("设置已保存", "将在下次运行管道时生效", "success")} />
      </div>
    );
  }

  function renderTab() {
    switch (tab) {
      case "batch":
        return <BatchPanel push={push} onPeopleChanged={onPeopleChanged} />;
      case "home":
        return renderHome();
      case "ingest":
        return renderIngest();
      case "inbox":
        return (
          <InboxPanel
            push={push}
            initialSessionId={selectedSessionId}
            filterDay={inboxFilterDay}
            onClearFilterDay={() => setInboxFilterDay(null)}
            onPendingChange={setMeetingPendingCount}
            focusMeetingId={deepLinkFocus?.meetingId ?? null}
            focusSegmentId={deepLinkFocus?.segmentId ?? null}
            focusNonce={deepLinkFocus?.nonce ?? 0}
            onOpenWorkbench={(sessionId) => {
              void guard(inspectIdentitySession)(sessionId);
              setTab("speakers");
            }}
          />
        );
      case "review":
        return renderReview();
      case "speakers":
        return renderSpeakers();
      case "memory":
        return renderMemory();
      case "llm":
        return renderLlm();
      case "settings":
        return renderSettings();
    }
  }

  return (
    <main
      className="workbench"
      onDragEnter={(e) => {
        if (!e.dataTransfer?.types?.includes("Files")) return;
        e.preventDefault();
        dragDepthRef.current += 1;
        setWindowDragging(true);
      }}
      onDragOver={(e) => {
        if (!e.dataTransfer?.types?.includes("Files")) return;
        e.preventDefault();
      }}
      onDragLeave={(e) => {
        if (!e.dataTransfer?.types?.includes("Files")) return;
        e.preventDefault();
        dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
        if (dragDepthRef.current === 0) setWindowDragging(false);
      }}
      onDrop={(e) => {
        if (!e.dataTransfer?.files?.length) return;
        e.preventDefault();
        dragDepthRef.current = 0;
        setWindowDragging(false);
        const dropped = Array.from(e.dataTransfer.files);
        if (dropped.length === 1 && dropped[0].name.toLowerCase().endsWith(".ics")) {
          void handleImportIcsFile(dropped[0]);
          return;
        }
        void handleQuickUploadFiles(dropped);
      }}
    >
      <AmbientBackground />
      {windowDragging ? (
        <div className="global-drop-overlay" role="status" aria-live="polite">
          <div className="global-drop-card">
            <Icon name="import" />
            <strong>松开即可本地导入</strong>
            <span>支持 WAV / M4A / MP3 / OGG / FLAC / MP4 音视频，或 .ics 日程文件</span>
          </div>
        </div>
      ) : null}
      <Sidebar
        active={tab}
        onSelect={setTab}
        onOpenPalette={() => setPaletteOpen(true)}
        pipelineRunning={pipelineRunning}
        reviewPending={meetingPendingCount ?? overview?.review.pending_sessions}
        memoryPending={overview?.memory?.pending}
        days={days}
        onOpenDay={(day) => {
          setSelectedDay(day);
          setClusterDay(day);
          setInboxFilterDay(day);
          setTab("inbox");
        }}
      />
      <div className="workbench-main">
        <StatusBar
          pageTitle={PAGE_TITLES[tab]}
          summary={summary}
          importProgress={import_progress}
          running={pipelineRunning}
          onGoPipeline={() => setTab("ingest")}
          onUploadFiles={handleQuickUploadFiles}
          onImportIcsFile={handleImportIcsFile}
          uploading={quickUploading}
          theme={themeController.theme}
          onToggleTheme={() => {
            const next = themeController.theme === "dark" ? "light" : "dark";
            themeController.toggle();
            push(next === "light" ? "已切换至亮色商务主题" : "已切换至暗色专注主题", undefined, "success");
          }}
        />
        {renderTab()}
        <AudioDock />
      </div>

      <CommandPalette
        open={paletteOpen}
        commands={commands}
        extraItems={searchItems}
        onQueryChange={setSearchQuery}
        onClose={() => {
          setPaletteOpen(false);
          setSearchQuery("");
          setSearchResults([]);
        }}
      />
      <Toasts toasts={toasts} onDismiss={dismiss} />
      <DialogHost request={dialogRequest} onSettle={settleDialog} />
    </main>
  );
}
