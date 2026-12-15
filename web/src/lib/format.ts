// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Human-readable label helpers — no raw ids / task types / status codes in the UI.
import type { ReviewStatus, TranscriptSegment } from "../api/types";

export function clock(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

/** "14:32" from an ISO timestamp; "" if unparseable. */
export function timeOfDay(iso: string | null | undefined): string {
  if (!iso) return "";
  const m = /T(\d{2}):(\d{2})/.exec(iso);
  return m ? `${m[1]}:${m[2]}` : "";
}

/** "14:32:07" (with seconds) from an ISO timestamp; "" if unparseable. Used for per-utterance
 *  rows where seconds-level granularity matters. */
export function clockOfDay(iso: string | null | undefined): string {
  if (!iso) return "";
  const m = /T(\d{2}):(\d{2}):(\d{2})/.exec(iso);
  return m ? `${m[1]}:${m[2]}:${m[3]}` : "";
}

const TASK_STATUS_ZH: Record<string, string> = {
  pending: "待处理",
  pending_asr: "待转写",
  claimed: "已认领",
  running: "处理中",
  succeeded: "完成",
  failed: "失败",
  failed_retryable: "失败·可重试",
  failed_terminal: "失败",
};
export function taskStatusZh(status: string): string {
  return TASK_STATUS_ZH[status] ?? status;
}

const TASK_TYPE_ZH: Record<string, string> = {
  vad: "预处理",
  asr: "转写",
  transcribe_diarize: "转写分离",
  session_derive: "会话归并",
  extract_features: "声纹/情绪提取",
  identify_speakers: "说话人识别",
  summarize_session: "会话摘要",
  daily_generate: "日报生成",
  obsidian_publish: "发布",
  archive: "归档",
};
export function taskTypeZh(type: string): string {
  return TASK_TYPE_ZH[type] ?? type;
}

const REVIEW_STATUS_ZH: Record<ReviewStatus | "blocked", string> = {
  pending_review: "待审",
  accepted: "接受",
  rejected: "拒绝",
  needs_fix: "存疑",
  blocked: "受阻",
};
export function reviewStatusZh(status: ReviewStatus | "blocked"): string {
  return REVIEW_STATUS_ZH[status] ?? status;
}

/** Session list label from the days/sessions endpoint row: the user-chosen name when set,
 *  else the time label. */
export function sessionListLabel(s: { started_at: string; segment_count: number; name?: string | null }): string {
  const name = s.name?.trim();
  if (name) return `${name} · ${s.segment_count}段`;
  const t = timeOfDay(s.started_at);
  return `${t || "会话"} · ${s.segment_count}段`;
}

/** Open-session header derived from its segments: "14:32–14:48 · 12段 · 2人".
 *  Prefer the absolute wall-clock span (segments fan in across files); fall back to per-file
 *  mm:ss for legacy chunk-mode rows that carry no absolute timestamp. */
export function sessionHeader(segments: TranscriptSegment[]): { time: string; segs: number; speakers: number } {
  const segs = segments.length;
  const speakers = new Set(segments.map((x) => x.speaker)).size;
  if (segs === 0) return { time: "", segs: 0, speakers: 0 };
  const first = timeOfDay(segments[0].absolute_start_at) || clock(segments[0].start_ms);
  const last = timeOfDay(segments[segs - 1].absolute_end_at) || clock(segments[segs - 1].end_ms);
  return { time: `${first}–${last}`, segs, speakers };
}

/** Humanize a duration in milliseconds for the 阶段耗时 panel: <1s → "420ms",
 *  <60s → "3.2s", else → "1m 05s". Negative/NaN inputs clamp to 0. */
export function humanizeDuration(ms: number): string {
  const v = Number.isFinite(ms) ? Math.max(0, ms) : 0;
  if (v < 1000) return `${Math.round(v)}ms`;
  const totalSeconds = v / 1000;
  if (totalSeconds < 60) {
    const s = Math.round(totalSeconds * 10) / 10;
    return `${s}s`;
  }
  const totalWholeSeconds = Math.round(totalSeconds);
  const m = Math.floor(totalWholeSeconds / 60);
  const s = totalWholeSeconds % 60;
  return `${m}m ${String(s).padStart(2, "0")}s`;
}

/** Day label: keep the date, add weekday for scanability. */
export function dayLabel(day: string): string {
  const wd = ["日", "一", "二", "三", "四", "五", "六"];
  const d = new Date(`${day}T00:00:00`);
  const w = Number.isNaN(d.getTime()) ? "" : ` 周${wd[d.getDay()]}`;
  return `${day}${w}`;
}
