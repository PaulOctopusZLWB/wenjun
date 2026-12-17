// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api/client";
import type { LabelGuardWarning, NeighborCorrectionPreview, PersonRow, ProjectionPoint, ProjectionRequest, ProjectionResult, SegmentSuggestionCandidate } from "../../api/types";
import { speakerColor } from "../../lib/speakerColors";
import { emotionColor, emotionMeta } from "../../lib/emotionColors";
import { Select } from "../../components/ui/Select";
import { Portal } from "../../components/ui/Portal";
import { LabelGuardDialog } from "../speakers/LabelGuardDialog";
import { personOptions } from "../../lib/personSearch";
import { useSegmentAudio } from "../../hooks/useSegmentAudio";
import { Icon } from "../../components/Icon";

type ColorMode = "person" | "session" | "emotion";
type NeighborCorrectionMapRequest = ProjectionRequest & {
  projection_id: string;
  exclude_person_ids: string[];
  viewport_aspect: number;
  preview_token?: string;
};

export type VoiceprintMapState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "empty" }
  | { status: "error"; message: string }
  | { status: "ready"; pointCount: number; capped: boolean; total?: number };

/** Default emotion for a point with no extracted emotion row (so it still draws a colour). */
const DEFAULT_EMOTION = "中立/neutral";

/** A stable short label for a session id (last 6 chars when long), for the 会话 legend. */
function sessionKey(p: ProjectionPoint): string {
  return p.session_id ?? "未知会话";
}

/** Points with no person attribution collapse to ONE 未识别 group (a distinct neutral hue), so the
 *  gate's remaining work is visible spatially — assigned points keep their person colour. */
const UNASSIGNED_KEY = "__未识别__";
const UNASSIGNED_COLOR = "#8b93a7";
const SESSION_EXCLUDED_KEY = "__本场已排除__";
const SESSION_EXCLUDED_COLOR = "#e16f76";

/** The stable cluster key for a point: the labelled person, else the shared 未识别 bucket. */
function clusterKey(p: ProjectionPoint): string {
  return p.person_id ?? UNASSIGNED_KEY;
}

/** Human label for a cluster key: the person, else 未识别. */
function clusterLabel(p: ProjectionPoint): string {
  return p.person_id ? p.person_label ?? p.person_id : "未识别";
}

function reviewKey(p: ProjectionPoint, sessionExcludedPersonIds: ReadonlySet<string>): string {
  if (p.person_id && sessionExcludedPersonIds.has(p.person_id)) return SESSION_EXCLUDED_KEY;
  return clusterKey(p);
}

function reviewLabel(p: ProjectionPoint, sessionExcludedPersonIds: ReadonlySet<string>): string {
  if (p.person_id && sessionExcludedPersonIds.has(p.person_id)) return "本场已排除";
  return clusterLabel(p);
}

/** Colour for a person/cluster key — fixed grey for the 未识别 bucket, fixed green for 本人, 12-color palette otherwise. */
function keyColor(key: string, selfPersonIds?: ReadonlySet<string>): string {
  if (key === SESSION_EXCLUDED_KEY) return SESSION_EXCLUDED_COLOR;
  return key === UNASSIGNED_KEY ? UNASSIGNED_COLOR : speakerColor(key, selfPersonIds?.has(key) ?? false);
}

function correctionPersonLabel(label: string | null, id: string | null): string {
  return label || id || "未识别";
}

interface View {
  scale: number;
  tx: number;
  ty: number;
}

const IDENTITY: View = { scale: 1, tx: 0, ty: 0 };

function projectPoint(p: ProjectionPoint, w: number, h: number, view: View) {
  const padding = Math.min(12, w / 4, h / 4);
  return {
    px: (padding + p.x * (w - 2 * padding)) * view.scale + view.tx,
    py: (padding + (1 - p.y) * (h - 2 * padding)) * view.scale + view.ty
  };
}

/**
 * 声纹云图 — the flagship "voiceprint cluster map". Projects stored CAM++ embeddings to a 2D
 * scatter (UMAP default, PCA quick-preview) that visibly clusters by speaker/person. Pure
 * canvas (devicePixelRatio-aware, no heavy deps): wheel zooms toward the cursor, drag pans,
 * hover highlights + tooltips the sentence, click plays the segment, the legend focuses a
 * cluster. Self-contained and lazy-friendly.
 */
export function VoiceprintMap({
  request,
  refreshVersion = 0,
  onResult,
  onState,
  onSelectionChange,
  onPlaybackError,
  people,
  peopleLoading = false,
  peopleError,
  onReloadPeople,
  onLabel,
  onClearAttributions,
  onPreviewNeighborCorrection,
  onApplyNeighborCorrection,
  onChanged,
  sessionCandidates,
  sessionExcludedPersonIds,
  stale = false
}: {
  /** The multi-scope, tunable projection to fetch + render. `null` → the pick/empty state.
   *  The parent rebuilds this only on 投射 / scope / method change, so dragging a slider in
   *  ProjectionControls never refetches here. */
  request: ProjectionRequest | null;
  stale?: boolean;
  refreshVersion?: number;
  /** Report each result's subsample state up (lets the parent's controls show the capped note). */
  onResult?: (r: { capped: boolean; n: number; total: number } | null) => void;
  onState?: (state: VoiceprintMapState) => void;
  onSelectionChange?: (count: number) => void;
  onPlaybackError?: (message: string) => void;
  /** When provided alongside onLabel, enables a 框选 (lasso) → 标注 teaching toolbar. */
  people?: PersonRow[];
  peopleLoading?: boolean;
  peopleError?: string | null;
  onReloadPeople?: () => void;
  /** Commit the selected segments to a person; resolve to refetch colours. */
  onLabel?: (personId: string, segmentIds: string[]) => Promise<unknown> | void;
  /** Clear selected person attributions back to 未识别 without deleting the person. */
  onClearAttributions?: (segmentIds: string[]) => Promise<{ cleared?: number } | unknown> | void;
  /** Preview automatic neighbour-based correction before applying it. */
  onPreviewNeighborCorrection?: (request: NeighborCorrectionMapRequest) => Promise<NeighborCorrectionPreview>;
  /** Apply automatic neighbour-based correction after user confirmation. */
  onApplyNeighborCorrection?: (request: NeighborCorrectionMapRequest) => Promise<NeighborCorrectionPreview>;
  /** Notify the parent after a successful label (e.g. to reload the People panel). */
  onChanged?: () => void;
  /** Person ids marked absent/excluded for the currently inspected single session. */
  sessionExcludedPersonIds?: string[];
  sessionCandidates?: { session_id: string; person_ids: string[] };
}) {
  const audio = useSegmentAudio();
  const [points, setPoints] = useState<ProjectionPoint[] | null>(null);
  const [projectionId, setProjectionId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [projectionCancelled, setProjectionCancelled] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Subsampling note from the last result (the scope had more points than max_points).
  const [capped, setCapped] = useState<{ n: number; total: number } | null>(null);
  const [clearingKey, setClearingKey] = useState<string | null>(null);
  const [armedClearKey, setArmedClearKey] = useState<string | null>(null);
  const [correcting, setCorrecting] = useState(false);
  const [acousticCandidates, setAcousticCandidates] = useState<SegmentSuggestionCandidate[]>([]);
  const [selectionMixedRisk, setSelectionMixedRisk] = useState(false);
  const [pendingGuard, setPendingGuard] = useState<{
    warning: LabelGuardWarning;
    targetPersonId: string;
    targetLabel: string;
    segmentIds: string[];
  } | null>(null);
  const selfPersonIds = useMemo(
    () => new Set((people ?? []).filter((p) => p.is_self || p.person_type === "self").map((p) => p.person_id)),
    [people]
  );
  const selfPersonIdsRef = useRef(selfPersonIds);
  selfPersonIdsRef.current = selfPersonIds;
  const [pendingCorrection, setPendingCorrection] = useState<{
    preview: NeighborCorrectionPreview;
    request: NeighborCorrectionMapRequest;
  } | null>(null);
  const correctionDialogRef = useRef<HTMLDivElement | null>(null);
  const correctingRef = useRef(correcting);
  correctingRef.current = correcting;
  useEffect(() => {
    if (!pendingCorrection) return;
    const previous = document.activeElement as HTMLElement | null;
    correctionDialogRef.current?.focus({ preventScroll: true });
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !correctingRef.current) {
        event.preventDefault(); event.stopPropagation(); setPendingCorrection(null);
      } else if (event.key === "Tab") {
        const buttons = [...(correctionDialogRef.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)") ?? [])];
        if (!buttons.length) return;
        const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
        if ((event.shiftKey && index <= 0) || (!event.shiftKey && index === buttons.length - 1)) {
          event.preventDefault(); buttons[event.shiftKey ? buttons.length - 1 : 0].focus();
        }
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => { window.removeEventListener("keydown", onKey, true); if (previous?.isConnected) previous.focus(); };
  }, [!!pendingCorrection]);
  const [correctionNote, setCorrectionNote] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  // Keep onResult out of the fetch effect's deps (it may change identity each render).
  const onResultRef = useRef(onResult);
  useEffect(() => { onResultRef.current = onResult; }, [onResult]);
  const onStateRef = useRef(onState);
  useEffect(() => { onStateRef.current = onState; }, [onState]);
  const reportState = useCallback((state: VoiceprintMapState) => {
    onStateRef.current?.(state);
  }, []);
  const activeProjection = useRef<{ id: string; controller: AbortController; cancelled: boolean } | null>(null);
  const cancelProjection = useCallback(() => {
    const active = activeProjection.current;
    if (!active) return;
    active.cancelled = true;
    activeProjection.current = null;
    active.controller.abort();
    void api.cancelProjection(active.id).catch(() => setActionError("取消请求未送达，后台计算可能尚未结束。"));
    setLoading(false);
    setProjectionCancelled(true);
    setPoints(null);
    setProjectionId(null);
    reportState({ status: "idle" });
  }, [reportState]);

  const currentRequest = useRef(request);
  const lastFetchedRequest = useRef<ProjectionRequest | null>(null);
  const suppressOwnRefresh = useRef(false);
  const staleRef = useRef(stale);
  staleRef.current = stale;
  const projectionGeneration = useRef(0);
  currentRequest.current = request;
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const refetchProjection = useCallback(async () => {
    if (!request) return null;
    const generation = projectionGeneration.current;
    const res = await api.projection(request);
    if (!mounted.current || currentRequest.current !== request || generation !== projectionGeneration.current) return null;
    const pts = res.points ?? [];
    const pointCount = res.n ?? pts.length;
    const total = res.total_in_scope ?? 0;
    setProjectionId((res as ProjectionResult & { projection_id?: string }).projection_id ?? null);
    setPoints(pts);
    setCapped(res.capped ? { n: pointCount, total } : null);
    onResultRef.current?.({ capped: !!res.capped, n: pointCount, total });
    if (pts.length === 0) reportState({ status: "empty" });
    else reportState({ status: "ready", pointCount: pts.length, capped: !!res.capped, total });
    return res;
  }, [request, reportState]);

  // Colour mode: by person/speaker cluster (default) or by acoustic emotion. In 情绪 mode the
  // per-segment dominant-emotion labels are fetched for the scope and drive both the point
  // colours and the legend (emotion classes instead of person keys).
  const [colorMode, setColorMode] = useState<ColorMode>("person");
  const colorModeRef = useRef<ColorMode>("person");
  useEffect(() => { colorModeRef.current = colorMode; }, [colorMode]);
  const [emotionLabels, setEmotionLabels] = useState<Record<string, string>>({});
  const emotionLabelsRef = useRef<Record<string, string>>({});
  useEffect(() => { emotionLabelsRef.current = emotionLabels; }, [emotionLabels]);
  const excludedPersonIdSet = useMemo(() => new Set(sessionExcludedPersonIds ?? []), [sessionExcludedPersonIds]);
  const excludedPersonIdSetRef = useRef<ReadonlySet<string>>(excludedPersonIdSet);
  useEffect(() => { excludedPersonIdSetRef.current = excludedPersonIdSet; }, [excludedPersonIdSet]);

  // Lasso-to-label is only offered when the parent wires both people + onLabel.
  const canLabel = !stale && !!people && !!onLabel;
  const [selectMode, setSelectMode] = useState(false);
  const selectModeRef = useRef(false);
  useEffect(() => { selectModeRef.current = selectMode; }, [selectMode]);
  // The committed selection (segment ids) drives the toolbar + a highlight in draw().
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  useEffect(() => {
    if (stale) {
      cancelProjection();
      setPendingCorrection(null);
      setSelectMode(false);
      setSelectedIds(new Set());
      setArmedClearKey(null);
    }
  }, [stale, cancelProjection]);
  const selectedIdsRef = useRef<Set<string>>(selectedIds);
  useEffect(() => { selectedIdsRef.current = selectedIds; }, [selectedIds]);
  const onSelectionChangeRef = useRef(onSelectionChange);
  useEffect(() => { onSelectionChangeRef.current = onSelectionChange; }, [onSelectionChange]);
  useEffect(() => { onSelectionChangeRef.current?.(selectedIds.size); }, [selectedIds.size]);
  const [labelPersonId, setLabelPersonId] = useState("");
  const labelInFlight = useRef(false);
  const labelOptions = useMemo(() => personOptions(people ?? []), [people]);
  useEffect(() => {
    if (labelPersonId && people && !people.some((p) => p.person_id === labelPersonId)) setLabelPersonId("");
  }, [people, labelPersonId]);
  const quickPeople = useMemo(() => {
    const ids = new Set((points ?? []).map((p) => p.person_id).filter(Boolean));
    if (sessionCandidates && (request?.session_ids?.includes(sessionCandidates.session_id) ||
      points?.some((p) => p.session_id === sessionCandidates.session_id))) {
      sessionCandidates.person_ids.forEach((id) => ids.add(id));
    }
    return labelOptions.filter((p) => ids.has(p.value) && !excludedPersonIdSet.has(p.value));
  }, [points, labelOptions, excludedPersonIdSet, sessionCandidates, request]);
  // Live rubber-band rectangle in canvas pixels while dragging a selection.
  const rectRef = useRef<{ x0: number; y0: number; x1: number; y1: number } | null>(null);
  const [rect, setRect] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null);

  // Imperative interaction state lives in refs (mutated on every pointer/wheel event); React
  // state only carries what the DOM (legend/tooltip) renders, so we don't re-render per frame.
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const boxRef = useRef<HTMLDivElement | null>(null);
  const viewRef = useRef<View>({ ...IDENTITY });
  const sizeRef = useRef<{ w: number; h: number }>({ w: 0, h: 0 });
  const dragRef = useRef<{ x: number; y: number } | null>(null);

  const [focusKey, setFocusKey] = useState<string | null>(null);
  const focusRef = useRef<string | null>(null);
  useEffect(() => { focusRef.current = focusKey; }, [focusKey]);

  // hover + playingId drive a per-frame ring in draw(); mirror them into refs so draw() can
  // read the latest value WITHOUT being in its dependency array (keeping draw referentially
  // stable, so resize() and the ResizeObserver effect don't churn on every mouse move).
  const [hover, setHover] = useState<{ point: ProjectionPoint; x: number; y: number } | null>(null);
  const hoverRef = useRef(hover);
  useEffect(() => { hoverRef.current = hover; }, [hover]);
  const [playingId, setPlayingId] = useState<string | null>(null);
  const playingIdRef = useRef(playingId);
  useEffect(() => { playingIdRef.current = playingId; }, [playingId]);

  // A stable scope signature so the emotion-labels effect (and any memo) only re-runs when the
  // actual session/day union changes — not on every new request object identity.
  const scopeKey = useMemo(() => {
    if (!request) return "";
    const s = [...(request.session_ids ?? [])].sort();
    const d = [...(request.days ?? [])].sort();
    return `s:${s.join(",")}|d:${d.join(",")}`;
  }, [request]);
  useEffect(() => { setLabelPersonId(""); }, [scopeKey]);

  // --- fetch the projection whenever the request changes (parent rebuilds it on 投射/scope/
  //     method — never on a slider drag, so this stays cheap). `null` → empty pick state. ---
  useEffect(() => {
    if (suppressOwnRefresh.current && lastFetchedRequest.current === request) {
      suppressOwnRefresh.current = false;
      return;
    }
    suppressOwnRefresh.current = false;
    lastFetchedRequest.current = request;
    projectionGeneration.current++;
    setHover(null);
    setFocusKey(null);
    setSelectedIds(new Set());
    rectRef.current = null;
    setRect(null);
    setCorrectionNote(null);
    setActionError(null);
    setArmedClearKey(null);
    setPendingCorrection(null);
    setPoints(null);
    setProjectionId(null);
    viewRef.current = { ...IDENTITY };
    if (!request) {
      setPoints(null);
      setProjectionId(null);
      setError(null);
      setCapped(null);
      onResultRef.current?.(null);
      setLoading(false);
      reportState({ status: "idle" });
      return;
    }
    const id = globalThis.crypto?.randomUUID?.() ?? `projection_${Date.now()}_${Math.random().toString(36).slice(2)}`;
    const active = { id, controller: new AbortController(), cancelled: false };
    activeProjection.current = active;
    setLoading(true);
    setProjectionCancelled(false);
    setError(null);
    reportState({ status: "loading" });
    api
      .projection({ ...request, projection_job_id: id }, active.controller.signal)
      .then((res) => {
        if (active.cancelled) return;
        if (activeProjection.current === active) activeProjection.current = null;
        const pts = res.points ?? [];
        const n = res.n ?? pts.length;
        const total = res.total_in_scope ?? 0;
        setProjectionId((res as ProjectionResult & { projection_id?: string }).projection_id ?? null);
        setSelectedIds(new Set());
        setPoints(pts);
        setCapped(res.capped ? { n, total } : null);
        onResultRef.current?.({ capped: !!res.capped, n, total });
        setLoading(false);
        if (pts.length === 0) reportState({ status: "empty" });
        else reportState({ status: "ready", pointCount: pts.length, capped: !!res.capped, total });
      })
      .catch((err) => {
        if (active.cancelled) return;
        if (activeProjection.current === active) activeProjection.current = null;
        const message = err instanceof Error ? err.message : "投影失败";
        setError(message);
        setPoints([]);
        setProjectionId(null);
        setCapped(null);
        onResultRef.current?.(null);
        setLoading(false);
        reportState({ status: "error", message });
      });
    return () => {
      active.cancelled = true;
      if (activeProjection.current === active) {
        activeProjection.current = null;
        active.controller.abort();
        void api.cancelProjection(active.id).catch(() => undefined);
      }
    };
  }, [request, reportState, refreshVersion]);

  // --- fetch per-segment emotion labels when in 情绪 mode (lazily, on scope/mode change) ---
  // The labels endpoint is single-scope, so over a multi-scope request we fetch per session +
  // per day and merge the maps. Keyed off scopeKey so it doesn't re-run on param-only changes.
  useEffect(() => {
    if (colorMode !== "emotion" || !request) return;
    let cancelled = false;
    const scopes: Array<{ session_id?: string | null; day?: string | null }> = [
      ...(request.session_ids ?? []).map((id) => ({ session_id: id })),
      ...(request.days ?? []).map((d) => ({ day: d }))
    ];
    if (scopes.length === 0) scopes.push({});
    Promise.all(scopes.map((s) => api.emotionLabels(s).then((r) => r.labels ?? {}).catch(() => ({}))))
      .then((maps) => {
        if (cancelled) return;
        const merged: Record<string, string> = {};
        for (const m of maps) Object.assign(merged, m);
        setEmotionLabels(merged);
      });
    return () => { cancelled = true; };
  }, [colorMode, scopeKey, request]);

  // The focus/colour key for a point: emotion class in 情绪 mode, session id in 会话 mode, else
  // the person/speaker cluster.
  const keyOf = useCallback(
    (p: ProjectionPoint): string =>
      colorMode === "emotion"
        ? (emotionLabels[p.segment_id] ?? DEFAULT_EMOTION)
        : colorMode === "session"
          ? sessionKey(p)
          : reviewKey(p, excludedPersonIdSet),
    [colorMode, emotionLabels, excludedPersonIdSet]
  );

  // --- legend: distinct cluster keys (人物) / emotion classes (情绪) / session ids (会话) ---
  const legend = useMemo(() => {
    if (colorMode === "emotion") {
      const by = new Map<string, { key: string; label: string; color: string; emoji: string; count: number }>();
      for (const p of points ?? []) {
        const label = emotionLabels[p.segment_id] ?? DEFAULT_EMOTION;
        const meta = emotionMeta(label);
        const entry = by.get(label) ?? { key: label, label: meta.zh, color: meta.color, emoji: meta.emoji, count: 0 };
        entry.count += 1;
        by.set(label, entry);
      }
      return Array.from(by.values()).sort((a, b) => b.count - a.count);
    }
    if (colorMode === "session") {
      const by = new Map<string, { key: string; label: string; color: string; emoji: string; count: number }>();
      for (const p of points ?? []) {
        const key = sessionKey(p);
        const entry = by.get(key) ?? { key, label: key, color: speakerColor(key), emoji: "", count: 0 };
        entry.count += 1;
        by.set(key, entry);
      }
      return Array.from(by.values()).sort((a, b) => b.count - a.count);
    }
    const by = new Map<string, { key: string; label: string; color: string; emoji: string; count: number }>();
    for (const p of points ?? []) {
      const key = reviewKey(p, excludedPersonIdSet);
      const entry = by.get(key) ?? { key, label: reviewLabel(p, excludedPersonIdSet), color: keyColor(key, selfPersonIds), emoji: "", count: 0 };
      entry.count += 1;
      by.set(key, entry);
    }
    return Array.from(by.values()).sort((a, b) => b.count - a.count);
  }, [points, colorMode, emotionLabels, excludedPersonIdSet, selfPersonIds]);

  // --- canvas drawing ---
  const draw = useCallback(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    // jsdom has no real 2D backend: getContext returns null (and logs "Not implemented"). Guard
    // both the null and a throw so the component renders headless in tests without noise.
    let ctx: CanvasRenderingContext2D | null = null;
    try {
      ctx = canvas.getContext("2d");
    } catch {
      return;
    }
    if (!ctx) return;
    const { w, h } = sizeRef.current;
    if (w === 0 || h === 0) return;
    const dpr = window.devicePixelRatio || 1;
    const view = viewRef.current;
    const focus = focusRef.current;
    const pts = points ?? [];

    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const isDark = document.documentElement.dataset.theme === "dark";

    // subtle cartographic grid (warm sepia ink on paper / warm graphite on ink-stone)
    ctx.save();
    ctx.strokeStyle = isDark ? "rgba(237, 232, 223, 0.05)" : "rgba(31, 29, 26, 0.055)";
    ctx.lineWidth = 1;
    const step = 48;
    for (let gx = (view.tx % step + step) % step; gx < w; gx += step) {
      ctx.beginPath();
      ctx.moveTo(gx, 0);
      ctx.lineTo(gx, h);
      ctx.stroke();
    }
    for (let gy = (view.ty % step + step) % step; gy < h; gy += step) {
      ctx.beginPath();
      ctx.moveTo(0, gy);
      ctx.lineTo(w, gy);
      ctx.stroke();
    }
    ctx.restore();

    // map a normalized point [0,1] to view-space pixels (flip Y), with the {scale,tx,ty} transform.
    const project = (p: ProjectionPoint) => projectPoint(p, w, h, view);

    const selected = selectedIdsRef.current;
    const mode = colorModeRef.current;
    const emoLabels = emotionLabelsRef.current;
    const excluded = excludedPersonIdSetRef.current;
    const r = 3.4;
    for (const p of pts) {
      const { px, py } = project(p);
      // The "key" governs both colour and focus; emotion class in 情绪, session id in 会话.
      const key = mode === "emotion" ? (emoLabels[p.segment_id] ?? DEFAULT_EMOTION) : mode === "session" ? sessionKey(p) : reviewKey(p, excluded);
      const dim = focus !== null && key !== focus;
      const color = mode === "emotion" ? emotionColor(key) : mode === "session" ? speakerColor(key) : keyColor(key, selfPersonIdsRef.current);
      const isSel = selected.has(p.segment_id);
      ctx.globalAlpha = dim ? 0.08 : isSel ? 0.95 : 0.78;
      // 设计稿:已识别人物 = 实心彩点;未分配 = 空心描边点(身份配色模式下)。
      const hollow = mode !== "emotion" && mode !== "session" && !p.person_id;
      ctx.beginPath();
      ctx.arc(px, py, isSel ? r + 1.2 : r, 0, Math.PI * 2);
      if (hollow) {
        ctx.strokeStyle = color;
        ctx.lineWidth = 1.2;
        ctx.stroke();
      } else {
        ctx.fillStyle = color;
        ctx.fill();
      }
      if (isSel) {
        ctx.globalAlpha = 1;
        ctx.strokeStyle = isDark ? "rgba(237, 232, 223, 0.92)" : "rgba(31, 29, 26, 0.82)";
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.arc(px, py, r + 3, 0, Math.PI * 2);
        ctx.stroke();
      }
    }
    ctx.globalAlpha = 1;

    // highlight the playing + hovered point with a ring on top.
    const ring = (id: string | null, stroke: string, width: number) => {
      if (!id) return;
      const p = pts.find((q) => q.segment_id === id);
      if (!p) return;
      const { px, py } = project(p);
      ctx.strokeStyle = stroke;
      ctx.lineWidth = width;
      ctx.beginPath();
      ctx.arc(px, py, r + 4, 0, Math.PI * 2);
      ctx.stroke();
    };
    ring(playingIdRef.current, isDark ? "rgba(212, 83, 66, 0.95)" : "rgba(184, 59, 42, 0.92)", 2.2);
    ring(hoverRef.current?.point.segment_id ?? null, isDark ? "rgba(237, 232, 223, 0.85)" : "rgba(31, 29, 26, 0.72)", 1.6);

    // live rubber-band selection rectangle.
    const rb = rectRef.current;
    if (rb) {
      const x = Math.min(rb.x0, rb.x1);
      const y = Math.min(rb.y0, rb.y1);
      const rw = Math.abs(rb.x1 - rb.x0);
      const rh = Math.abs(rb.y1 - rb.y0);
      ctx.save();
      ctx.fillStyle = isDark ? "rgba(76, 140, 118, 0.14)" : "rgba(46, 90, 76, 0.10)";
      ctx.strokeStyle = isDark ? "rgba(110, 176, 153, 0.88)" : "rgba(46, 90, 76, 0.85)";
      ctx.lineWidth = 1.2;
      ctx.fillRect(x, y, rw, rh);
      ctx.strokeRect(x, y, rw, rh);
      ctx.restore();
    }
    // draw() reads all transient/per-frame state (hover, playingId, selectedIds, rect,
    // colorMode, emotionLabels, view, focus) from refs, so only `points` belongs here. This
    // keeps draw()/resize() referentially stable across pointer moves; redraws are triggered
    // imperatively from the pointer/zoom/pan handlers and the state-mirroring effect below.
  }, [points]);

  // Resize the canvas backing store to its container (devicePixelRatio-scaled) and redraw.
  const resize = useCallback(() => {
    const canvas = canvasRef.current;
    const box = boxRef.current;
    if (!canvas || !box) return;
    const rect = box.getBoundingClientRect();
    const w = rect.width || 640;
    const h = rect.height || 420;
    const dpr = window.devicePixelRatio || 1;
    sizeRef.current = { w, h };
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    canvas.style.width = `${w}px`;
    canvas.style.height = `${h}px`;
    draw();
  }, [draw]);

  useEffect(() => {
    resize();
    const box = boxRef.current;
    if (!box || typeof ResizeObserver === "undefined") return;
    // Subscribe ONCE (resize is stable) and only reassign the backing store on an ACTUAL
    // size change — otherwise a stale observer fire would needlessly realloc + clear the canvas.
    const ro = new ResizeObserver(() => {
      const box2 = boxRef.current;
      if (!box2) return;
      const r = box2.getBoundingClientRect();
      const w = r.width || 640;
      const h = r.height || 420;
      if (w === sizeRef.current.w && h === sizeRef.current.h) { draw(); return; }
      resize();
    });
    ro.observe(box);
    return () => ro.disconnect();
  }, [resize, draw]);

  // Redraw whenever rendered state changes. draw() is referentially stable (reads transient
  // state from refs), so we list the state values here to schedule a redraw without ever
  // reallocating the canvas. Per-frame interactions (hover/pan/zoom/lasso) redraw imperatively
  // from their handlers; this covers state-driven changes (focus, colour mode, selection, …).
  const hoveredId = hover?.point.segment_id ?? null;
  useEffect(() => {
    draw();
  }, [draw, focusKey, colorMode, emotionLabels, selectedIds, rect, hoveredId, playingId]);

  // --- hit-testing: nearest point within a few px of the cursor (linear scan) ---
  const hitTest = useCallback((cx: number, cy: number): ProjectionPoint | null => {
    const { w, h } = sizeRef.current;
    const view = viewRef.current;
    const pts = points ?? [];
    const focus = focusRef.current;
    let best: ProjectionPoint | null = null;
    let bestD = 10 * 10; // within ~10px
    for (const p of pts) {
      if (focus !== null && keyOf(p) !== focus) continue;
      const { px, py } = projectPoint(p, w, h, view);
      const d = (px - cx) * (px - cx) + (py - cy) * (py - cy);
      if (d < bestD) { bestD = d; best = p; }
    }
    return best;
  }, [points, keyOf]);

  // All points whose projected pixel falls inside the (canvas-space) rectangle.
  const pointsInRect = useCallback((box: { x0: number; y0: number; x1: number; y1: number }): string[] => {
    const { w, h } = sizeRef.current;
    const view = viewRef.current;
    const focus = focusRef.current;
    const minX = Math.min(box.x0, box.x1);
    const maxX = Math.max(box.x0, box.x1);
    const minY = Math.min(box.y0, box.y1);
    const maxY = Math.max(box.y0, box.y1);
    const ids: string[] = [];
    for (const p of points ?? []) {
      if (focus !== null && keyOf(p) !== focus) continue; // respect an active focus
      const { px, py } = projectPoint(p, w, h, view);
      if (px >= minX && px <= maxX && py >= minY && py <= maxY) ids.push(p.segment_id);
    }
    return ids;
  }, [points, keyOf]);

  const onPointerMove = useCallback((e: React.PointerEvent<HTMLCanvasElement>) => {
    const rect = canvasRef.current?.getBoundingClientRect();
    if (!rect) return;
    const cx = e.clientX - rect.left;
    const cy = e.clientY - rect.top;
    // Select mode: extend the rubber-band rectangle while dragging.
    if (selectModeRef.current && rectRef.current) {
      rectRef.current = { ...rectRef.current, x1: cx, y1: cy };
      setRect(rectRef.current);
      draw();
      return;
    }
    if (dragRef.current) {
      viewRef.current.tx += cx - dragRef.current.x;
      viewRef.current.ty += cy - dragRef.current.y;
      dragRef.current = { x: cx, y: cy };
      setHover(null);
      draw();
      return;
    }
    const hit = hitTest(cx, cy);
    const prev = hoverRef.current;
    if (!hit && !prev) return;
    if (hit && prev && prev.point.segment_id === hit.segment_id && Math.hypot(prev.x - cx, prev.y - cy) < 4) return;
    setHover(hit ? { point: hit, x: cx, y: cy } : null);
  }, [draw, hitTest]);

  const onPointerDown = useCallback((e: React.PointerEvent<HTMLCanvasElement>) => {
    if (loading || error || labelInFlight.current) return;
    const rect = canvasRef.current?.getBoundingClientRect();
    if (!rect) return;
    const cx = e.clientX - rect.left;
    const cy = e.clientY - rect.top;
    // Select mode: begin a rubber-band rectangle (no play/pan).
    if (selectModeRef.current) {
      rectRef.current = { x0: cx, y0: cy, x1: cx, y1: cy };
      setRect(rectRef.current);
      setHover(null);
      canvasRef.current?.setPointerCapture?.(e.pointerId);
      return;
    }
    // A click on a point plays it; otherwise begin a pan drag.
    const hit = hitTest(cx, cy);
    if (hit) {
      setPlayingId(hit.segment_id);
      void audio
        .play(hit.segment_id, {
          speaker: clusterLabel(hit),
          text: hit.text || "",
          timestamp: hit.session_id ? `会话 ${hit.session_id.slice(-6)}` : undefined,
        })
        .catch((err) => {
          setPlayingId((id) => (id === hit.segment_id ? null : id));
          onPlaybackError?.(err instanceof Error ? err.message : "音频播放失败");
        });
      return;
    }
    dragRef.current = { x: cx, y: cy };
    canvasRef.current?.setPointerCapture?.(e.pointerId);
  }, [audio, hitTest, onPlaybackError, loading, error]);

  const endDrag = useCallback((e: React.PointerEvent<HTMLCanvasElement>) => {
    // Select mode: commit the rectangle to a selection, then clear the rubber-band.
    if (selectModeRef.current && rectRef.current) {
      const ids = pointsInRect(rectRef.current);
      setSelectedIds(new Set(ids));
      rectRef.current = null;
      setRect(null);
      canvasRef.current?.releasePointerCapture?.(e.pointerId);
      return;
    }
    dragRef.current = null;
    canvasRef.current?.releasePointerCapture?.(e.pointerId);
  }, [pointsInRect]);

  // Wheel = zoom the map ONLY. React's onWheel is registered passive (preventDefault is a no-op,
  // so the page/column also scrolled — the "four meanings" bug), so bind a NATIVE non-passive
  // listener that can actually preventDefault and stop the scroll from bubbling.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const rect = canvas.getBoundingClientRect();
      const cx = e.clientX - rect.left;
      const cy = e.clientY - rect.top;
      const view = viewRef.current;
      const factor = Math.exp(-e.deltaY * 0.0015);
      const next = Math.min(20, Math.max(0.4, view.scale * factor));
      const k = next / view.scale;
      // zoom toward the cursor: keep the point under the cursor fixed.
      view.tx = cx - (cx - view.tx) * k;
      view.ty = cy - (cy - view.ty) * k;
      view.scale = next;
      setHover(null);
      draw();
    };
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", onWheel);
  }, [draw]);

  const resetView = useCallback(() => {
    viewRef.current = { ...IDENTITY };
    setHover(null);
    draw();
  }, [draw]);

  const toggleFocus = (key: string) => setFocusKey((cur) => (cur === key ? null : key));

  useEffect(() => {
    setFocusKey(null);
    setHover(null);
  }, [excludedPersonIdSet]);

  // Switching colour mode changes what the legend keys mean, so any active focus is cleared.
  const switchColorMode = (mode: ColorMode) => {
    setArmedClearKey(null);
    setColorMode((cur) => {
      if (cur !== mode) setFocusKey(null);
      return mode;
    });
    setHover(null);
  };

  const clearSelection = useCallback(() => {
    setSelectedIds(new Set());
    setAcousticCandidates([]);
    setSelectionMixedRisk(false);
    setPendingGuard(null);
    rectRef.current = null;
    setRect(null);
  }, []);

  // Fetch real-time Top-3 acoustic candidates & mixed-selection hint whenever the lasso changes.
  useEffect(() => {
    if (!selectMode || selectedIds.size === 0 || typeof api.suggestForSegments !== "function") {
      setAcousticCandidates([]);
      setSelectionMixedRisk(false);
      return;
    }
    let alive = true;
    const ids = Array.from(selectedIds);
    const sid = sessionCandidates?.session_id ?? request?.session_ids?.[0] ?? null;
    void api
      .suggestForSegments({ segment_ids: ids, session_id: sid, top_k: 3 })
      .then((res) => {
        if (!alive || !res) return;
        setAcousticCandidates(res.candidates ?? []);
        setSelectionMixedRisk(!!res.mixed_risk);
      })
      .catch(() => {
        if (alive) {
          setAcousticCandidates([]);
          setSelectionMixedRisk(false);
        }
      });
    return () => {
      alive = false;
    };
  }, [selectMode, selectedIds, sessionCandidates?.session_id, request]);

  const [labeling, setLabeling] = useState(false);
  const executeLabel = useCallback(async (targetPersonId: string, segmentIds: string[]) => {
    if (!onLabel || !targetPersonId || segmentIds.length === 0 || labelInFlight.current) return;
    labelInFlight.current = true;
    setLabeling(true);
    setActionError(null);
    let saved = false;
    try {
      await onLabel(targetPersonId, segmentIds);
      saved = true;
      if (currentRequest.current === request) clearSelection();
      // Refetch the projection so the just-labelled points recolour to the person.
      await refetchProjection();
      suppressOwnRefresh.current = true;
    } catch (err) {
      if (mounted.current && currentRequest.current === request)
        setActionError(`${saved ? "标注已保存，但云图刷新失败" : "标注失败，请重试"}：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      if (saved) onChanged?.();
      labelInFlight.current = false;
      setLabeling(false);
    }
  }, [onLabel, clearSelection, refetchProjection, onChanged, request]);

  const commitLabel = useCallback(async (overridePersonId?: string) => {
    const targetId = overridePersonId ?? labelPersonId;
    if (!onLabel || !targetId || selectedIds.size === 0 || labelInFlight.current || loading || peopleLoading) return;
    const ids = Array.from(selectedIds);
    const sid = sessionCandidates?.session_id ?? request?.session_ids?.[0] ?? null;
    if (typeof api.suggestForSegments === "function") {
      try {
        const check = await api.suggestForSegments({
          segment_ids: ids,
          session_id: sid,
          target_person_id: targetId,
          top_k: 3,
        });
        if (mounted.current && currentRequest.current === request && check?.warning) {
          const targetLabel =
            (people ?? []).find((p) => p.person_id === targetId)?.display_name ?? targetId;
          setPendingGuard({
            warning: check.warning,
            targetPersonId: targetId,
            targetLabel,
            segmentIds: ids,
          });
          return;
        }
      } catch {
        // Guard endpoint unavailable (e.g. unit test mock) -> proceed with normal commit.
      }
    }
    await executeLabel(targetId, ids);
  }, [onLabel, labelPersonId, selectedIds, loading, peopleLoading, sessionCandidates?.session_id, request, people, executeLabel]);

  const segmentIdsForPersonKey = useCallback((key: string): string[] => {
    return (points ?? []).filter((p) => clusterKey(p) === key).map((p) => p.segment_id);
  }, [points]);

  const clearLegendAttributions = useCallback(async (key: string, label: string) => {
    if (!onClearAttributions) return;
    const segmentIds = segmentIdsForPersonKey(key);
    if (segmentIds.length === 0) return;
    if (armedClearKey !== key) {
      setArmedClearKey(key);
      setActionError(null);
      setCorrectionNote(null);
      return;
    }
    setClearingKey(key);
    setArmedClearKey(null);
    setActionError(null);
    setCorrectionNote(null);
    try {
      await onClearAttributions(segmentIds);
      if (focusRef.current === key) setFocusKey(null);
      await refetchProjection();
      suppressOwnRefresh.current = true;
      onChanged?.();
    } catch (err) {
      const message = err instanceof Error ? err.message : "未知错误";
      setActionError(`取消识别失败：${message}`);
    } finally {
      setClearingKey(null);
    }
  }, [armedClearKey, onClearAttributions, onChanged, refetchProjection, segmentIdsForPersonKey]);

  const canRunNeighborCorrection =
    !!request && !!projectionId && !!onPreviewNeighborCorrection && !!onApplyNeighborCorrection;
  const runNeighborCorrection = useCallback(async () => {
    if (stale || !request || !projectionId || !onPreviewNeighborCorrection || !onApplyNeighborCorrection) return;
    setCorrecting(true);
    setActionError(null);
    setCorrectionNote(null);
    try {
      const padding = Math.min(12, sizeRef.current.w / 4, sizeRef.current.h / 4);
      const correctionRequest = {
        ...request,
        projection_id: projectionId,
        exclude_person_ids: sessionExcludedPersonIds ?? [],
        viewport_aspect: sizeRef.current.h > 2 * padding ?
          Math.min(10, Math.max(0.1, (sizeRef.current.w - 2 * padding) / (sizeRef.current.h - 2 * padding))) : 1
      };
      const preview = await onPreviewNeighborCorrection(correctionRequest);
      if (!mounted.current || currentRequest.current !== request || staleRef.current) return;
      if (preview.changed === 0 && !(preview.protected_conflicts?.length)) {
        setCorrectionNote("没有发现可安全纠正的声纹标注。");
        return;
      }
      setPendingCorrection({ preview, request: correctionRequest });
    } catch (err) {
      const message = err instanceof Error ? err.message : "未知错误";
      setActionError(`邻域纠偏失败：${message}`);
    } finally {
      setCorrecting(false);
    }
  }, [
    onPreviewNeighborCorrection,
    projectionId,
    request,
    sessionExcludedPersonIds,
    stale
  ]);

  const applyPendingCorrection = useCallback(async () => {
    if (stale || !pendingCorrection || !onApplyNeighborCorrection) return;
    setCorrecting(true);
    setActionError(null);
    try {
      const result = await onApplyNeighborCorrection({
        ...pendingCorrection.request,
        preview_token: (pendingCorrection.preview as NeighborCorrectionPreview & { preview_token?: string }).preview_token
      });
      setPendingCorrection(null);
      setCorrectionNote(`已邻域纠偏 ${result.applied ?? result.changed} 段。`);
      await refetchProjection();
      suppressOwnRefresh.current = true;
      onChanged?.();
    } catch (err) {
      const message = err instanceof Error ? err.message : "未知错误";
      setActionError(`邻域纠偏失败：${message}`);
    } finally {
      setCorrecting(false);
    }
  }, [onApplyNeighborCorrection, onChanged, pendingCorrection, refetchProjection, stale]);

  const n = points?.length ?? 0;
  const showSelectToolbar = canLabel && selectMode;

  return (
    <section className={`voiceprint-map card${showSelectToolbar ? " has-select-toolbar" : ""}`}>
      <div className="vmap-toolbar">
        <div className="section-title" style={{ margin: 0 }}>
          <Icon name="mic" /> 声纹云图
        </div>
        <div className="vmap-actions">
          <div className="vmap-colormode" role="group" aria-label="着色">
            <span className="vmap-colormode-label">着色:</span>
            <button
              type="button"
              className={colorMode === "person" ? "active" : ""}
              aria-pressed={colorMode === "person"}
              onClick={() => switchColorMode("person")}
            >
              人物
            </button>
            <button
              type="button"
              className={colorMode === "session" ? "active" : ""}
              aria-pressed={colorMode === "session"}
              title="按会话着色 — 跨会话对比"
              onClick={() => switchColorMode("session")}
            >
              会话
            </button>
            <button
              type="button"
              className={colorMode === "emotion" ? "active" : ""}
              aria-pressed={colorMode === "emotion"}
              title="按情绪着色"
              onClick={() => switchColorMode("emotion")}
            >
              情绪
            </button>
          </div>
          {canLabel ? (
            <button
              type="button"
              className={`ghost${selectMode ? " active" : ""}`}
              aria-pressed={selectMode}
              onClick={() => {
                setSelectMode((v) => {
                  const next = !v;
                  if (!next) clearSelection();
                  return next;
                });
                setHover(null);
              }}
              title="框选地图上的点以标注为某人"
            >
              <Icon name="person" /> 框选
            </button>
          ) : null}
          {canRunNeighborCorrection ? (
            <button
              type="button"
              className="ghost"
              onClick={() => void runNeighborCorrection()}
              disabled={stale || correcting || loading || !!pendingCorrection}
              aria-busy={correcting}
              title="根据周围近邻预览并统一零星错误识别"
            >
              {correcting ? <span className="spinner" aria-hidden /> : <Icon name="viewpoint" />}
              邻域纠偏
            </button>
          ) : null}
          <button type="button" className="ghost" onClick={resetView} title="重置视图">
            <Icon name="refresh" /> 重置视图
          </button>
        </div>
      </div>

        {showSelectToolbar ? (
          <div className="vmap-select-toolbar" role="group" aria-label="标注选中">
            {peopleError ? <div role="alert">人物名单读取失败：{peopleError}
              <button type="button" className="ghost" onClick={onReloadPeople}>重试读取人物</button>
            </div> : null}
            {peopleLoading ? <span role="status">正在读取人物名单…</span> : null}
            <span className="vmap-select-count num">{`已选 ${selectedIds.size} 点`}</span>
            <Select
              ariaLabel="标注为"
              value={labelPersonId}
              disabled={labeling || peopleLoading || (!!peopleError && !labelOptions.length)}
              placeholder={peopleLoading ? "正在读取人物…" : "选择人物…"}
              searchable
              options={labelOptions}
              onChange={(v) => setLabelPersonId(v)}
            />
            <button
              type="button"
              className="primary"
              onClick={() => void commitLabel()}
              disabled={labeling || loading || peopleLoading || selectedIds.size === 0 || !labelPersonId}
              aria-busy={labeling}
            >
              {labeling ? <span className="spinner" aria-hidden /> : <Icon name="accept" />}
              标注
            </button>
            <button
              type="button"
              className="ghost"
              onClick={clearSelection}
              disabled={labeling || selectedIds.size === 0}
            >
              清除选择
            </button>
            {acousticCandidates.length > 0 ? (
              <div className="vmap-acoustic-cands" role="group" aria-label="声纹最像候选">
                <span>声纹最像</span>
                {acousticCandidates.map((cand) => (
                  <button
                    key={cand.person_id}
                    type="button"
                    className={`ghost vmap-acoustic-pill is-${cand.confidence}${labelPersonId === cand.person_id ? " active" : ""}`}
                    disabled={labeling || peopleLoading}
                    onClick={() => {
                      setLabelPersonId(cand.person_id);
                    }}
                    title={`点选 ${cand.display_name}（${cand.confidence_label}）`}
                  >
                    <strong>{cand.display_name}</strong>
                    <small>{cand.confidence_label}</small>
                  </button>
                ))}
              </div>
            ) : null}
            {selectionMixedRisk ? (
              <div className="vmap-mixed-badge" role="status">
                所选范围可能混入了多位说话人，建议缩小框选分开标注
              </div>
            ) : null}
            <div className="vmap-quick-people" role="group" aria-label="当前范围候选人物">
              <span>候选人物</span>
              {quickPeople.map((p) => <button
                key={p.value}
                type="button"
                className={`ghost${labelPersonId === p.value ? " active" : ""}`}
                aria-pressed={labelPersonId === p.value}
                disabled={labeling || peopleLoading}
                title={`选择${p.label}，框选后点标注`}
                onClick={() => setLabelPersonId(p.value)}
              >{p.label}</button>)}
              {!quickPeople.length && !peopleLoading && !peopleError ? <small>暂无候选，可搜索选择人物</small> : null}
            </div>
          </div>
        ) : null}
      <div className="vmap-stage" ref={boxRef}>
        {pendingCorrection ? (
          <Portal><div className="dialog-overlay" onMouseDown={() => { if (!correcting) setPendingCorrection(null); }}>
          <div ref={correctionDialogRef} className="vmap-correction-confirm" role="dialog" aria-modal="true" aria-label="确认邻域纠偏" tabIndex={-1} onMouseDown={(e) => e.stopPropagation()}>
            <div className="vmap-correction-confirm-head">
              <strong>确认邻域纠偏</strong>
              <span className="num">{pendingCorrection.preview.changed} 段</span>
            </div>
            <p>已检测 {pendingCorrection.preview.total} 段；可应用 {pendingCorrection.preview.changed} 段，人工标签待核对 {pendingCorrection.preview.protected_conflicts?.length ?? 0} 段。</p>
            {pendingCorrection.preview.no_suggestion !== undefined ? <p>其余 {pendingCorrection.preview.no_suggestion} 段未产生改归建议。</p> : null}
            <ul>
              {pendingCorrection.preview.groups.map((group) => (
                <li key={`${group.from_person_id ?? "unknown"}-${group.to_person_id ?? "unknown"}`}>
                  <span>{correctionPersonLabel(group.from_person_label, group.from_person_id)}</span>
                  <span aria-hidden>→</span>
                  <strong>{correctionPersonLabel(group.to_person_label, group.to_person_id)}</strong>
                  <span className="num">{group.count}</span>
                </li>
              ))}
            </ul>
            {(pendingCorrection.preview.protected_groups?.length ?? 0) > 0 ? (
              <div className="vmap-protected-conflicts">
                <strong>人工标签待核对（不会自动修改）</strong>
                <ul>{pendingCorrection.preview.protected_groups?.map((group) => (
                  <li key={`${group.from_person_id ?? "unknown"}-${group.to_person_id ?? "unknown"}`}>
                    <span>{correctionPersonLabel(group.from_person_label, group.from_person_id)}</span><span aria-hidden>→</span>
                    <strong>{correctionPersonLabel(group.to_person_label, group.to_person_id)}</strong><span className="num">{group.count}</span>
                  </li>
                ))}</ul>
              </div>
            ) : null}
            <div className="vmap-correction-confirm-actions">
              <button type="button" className="ghost" disabled={correcting} onClick={() => setPendingCorrection(null)}>
                取消
              </button>
              <button type="button" className="primary" disabled={correcting || pendingCorrection.preview.changed === 0} onClick={() => void applyPendingCorrection()}>
                {correcting ? <span className="spinner" aria-hidden /> : null}
                确认纠偏
              </button>
            </div>
          </div></div></Portal>
        ) : null}
        <canvas
          ref={canvasRef}
          className="vmap-canvas"
          onPointerMove={onPointerMove}
          onPointerDown={onPointerDown}
          onPointerUp={endDrag}
          onPointerLeave={(e) => { endDrag(e); setHover(null); }}
        />

        {stale ? (
          <div className="vmap-overlay stale" role="status">范围或参数已变更，请重新生成云图</div>
        ) : loading ? (
          <div className="vmap-overlay loading" role="status">
            <span className="spinner" aria-hidden /> 正在投影声纹… 首次较慢
            <button type="button" className="ghost" onClick={cancelProjection}>取消投射</button>
          </div>
        ) : error ? (
          <div className="vmap-overlay error" role="alert">投影失败:{error}</div>
        ) : projectionCancelled ? (
          <div className="vmap-overlay" role="status">已取消投射，可重新生成云图</div>
        ) : !request ? (
          <div className="vmap-overlay" role="status">选择日期/会话后点「投射」</div>
        ) : n === 0 ? (
          <div className="vmap-overlay" role="status">该范围没有可投射的声纹</div>
        ) : null}

        {capped && !loading ? (
          <div className="vmap-capped-note num" role="note" title="点数过多,已均匀采样以保持流畅">
            已采样 {capped.n}/{capped.total}
          </div>
        ) : null}

        {correctionNote && !loading ? (
          <div className="vmap-correction-note" role="status">{correctionNote}</div>
        ) : null}

        {actionError && !loading ? (
          <div className="vmap-correction-note error" role="alert">{actionError}</div>
        ) : null}

        {hover && !loading ? (
          <div
            className="vmap-tooltip"
            style={{ left: hover.x, top: hover.y }}
            role="tooltip"
          >
            <div className="vmap-tip-head">
              <span
                className="vmap-swatch"
                style={{
                  background:
                    colorMode === "emotion"
                      ? emotionColor(emotionLabels[hover.point.segment_id] ?? DEFAULT_EMOTION)
                      : colorMode === "session"
                        ? speakerColor(sessionKey(hover.point))
                        : keyColor(reviewKey(hover.point, excludedPersonIdSet), selfPersonIds)
                }}
              />
              {colorMode === "emotion"
                ? `${emotionMeta(emotionLabels[hover.point.segment_id] ?? DEFAULT_EMOTION).emoji} ${reviewLabel(hover.point, excludedPersonIdSet)}`
                : reviewLabel(hover.point, excludedPersonIdSet)}
            </div>
            {colorMode === "session" && hover.point.session_id ? (
              <div className="vmap-tip-meta muted">{sessionKey(hover.point)}</div>
            ) : null}
            {hover.point.text ? <div className="vmap-tip-text">{hover.point.text}</div> : null}
          </div>
        ) : null}
      </div>

      {legend.length > 0 ? (
        <div className="vmap-legend-wrap">
          {colorMode === "person" ? (
            <p className="vmap-legend-note">
              图例显示当前范围的全局归属。框选标注实名后，会同步确认其在所选片段所属会话出现；其他会话的名单不变。
              {excludedPersonIdSet.size ? ` 已把 ${excludedPersonIdSet.size} 个本场未出现的人折叠为「本场已排除」。` : ""}
            </p>
          ) : null}
          <ul className="vmap-legend" role="list" aria-label="图例 — 按聚类聚焦">
            {legend.map((c) => {
              const focused = focusKey === c.key;
              const dimmed = focusKey !== null && !focused;
              const canClearLegend =
                colorMode === "person" &&
                c.key !== UNASSIGNED_KEY &&
                c.key !== SESSION_EXCLUDED_KEY &&
                !!onClearAttributions && !stale;
              const clearing = clearingKey === c.key;
              const armed = armedClearKey === c.key;
              const personLegendTitle =
                colorMode === "person"
                  ? `${c.label}: 全局归属图例,不会自动进入本场总结名单; 点击只是在图上聚焦。`
                  : focused
                    ? "取消聚焦"
                    : "聚焦此聚类";
              return (
                <li key={c.key} className={`vmap-legend-li${canClearLegend ? " has-clear" : ""}`} role="listitem">
                  <button
                    type="button"
                    className={`vmap-legend-item${focused ? " focused" : ""}${dimmed ? " dimmed" : ""}`}
                    aria-pressed={focused}
                    onClick={() => toggleFocus(c.key)}
                    title={personLegendTitle}
                  >
                    <span className="vmap-swatch" style={{ background: c.color }} />
                    {c.emoji ? <span className="vmap-legend-emoji" aria-hidden>{c.emoji}</span> : null}
                    <span className="vmap-legend-label">{c.label}</span>
                    <span className="vmap-legend-count num">{c.count}</span>
                  </button>
                  {canClearLegend ? (
                    <button
                      type="button"
                    className={`vmap-legend-clear${armed ? " confirming" : ""}`}
                    aria-label={armed ? `确认取消${c.label}的识别` : `取消${c.label}的识别`}
                    title={armed ? `再次点击确认：将 ${c.count} 段回到未识别` : `取消${c.label}的识别归属`}
                    disabled={clearingKey !== null}
                    aria-busy={clearing}
                    onClick={() => void clearLegendAttributions(c.key, c.label)}
                  >
                    {clearing ? (
                      <span className="spinner" aria-hidden />
                    ) : armed ? (
                      <span className="vmap-legend-clear-x" aria-hidden>×</span>
                    ) : (
                      <Icon name="trash" />
                    )}
                  </button>
                  ) : null}
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}
      <LabelGuardDialog
        warning={pendingGuard?.warning ?? null}
        chosenLabel={pendingGuard?.targetLabel ?? ""}
        busy={labeling}
        onUseRecommended={(recId) => {
          const segs = pendingGuard?.segmentIds ?? [];
          setPendingGuard(null);
          setLabelPersonId(recId);
          void executeLabel(recId, segs);
        }}
        onConfirmOriginal={() => {
          const targetId = pendingGuard?.targetPersonId ?? "";
          const segs = pendingGuard?.segmentIds ?? [];
          setPendingGuard(null);
          void executeLabel(targetId, segs);
        }}
        onCancel={() => setPendingGuard(null)}
      />
    </section>
  );
}
