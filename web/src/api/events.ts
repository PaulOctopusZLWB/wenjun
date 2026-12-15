// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import type { LiveSegment, RunCompleted, StageChanged, StatusSummary, TaskFailed, TaskProgress } from "./types";

/* /api/events?keepalive=1 SSE: shared app-wide multiplexer so multiple subscribers
 * (StatusBar / PipelinePanel) reuse ONE EventSource instead of opening duplicate streams
 * or reconnecting every 3s when idle. Closes immediately when the last subscriber leaves. */

export interface PipelineEventHandlers {
  "status.summary"?: (summary: StatusSummary) => void;
  "segment.transcribed"?: (segment: LiveSegment) => void;
  "stage.changed"?: (event: StageChanged) => void;
  "task.failed"?: (event: TaskFailed) => void;
  "task.progress"?: (event: TaskProgress) => void;
  "run.completed"?: (event: RunCompleted) => void;
}

type EventName = keyof PipelineEventHandlers;
const EVENT_NAMES: EventName[] = [
  "status.summary",
  "segment.transcribed",
  "stage.changed",
  "task.failed",
  "task.progress",
  "run.completed",
];

let sharedSource: EventSource | null = null;
const subscribers = new Set<PipelineEventHandlers>();

function ensureSource(): void {
  if (sharedSource) return;
  const source = new EventSource("/api/events?keepalive=1");
  for (const name of EVENT_NAMES) {
    source.addEventListener(name, (event) => {
      let payload: unknown;
      try {
        payload = JSON.parse((event as MessageEvent).data);
      } catch {
        return;
      }
      for (const sub of [...subscribers]) {
        const fn = sub[name] as ((p: unknown) => void) | undefined;
        fn?.(payload);
      }
    });
  }
  sharedSource = source;
}

function releaseIfUnused(): void {
  if (subscribers.size === 0 && sharedSource) {
    sharedSource.close();
    sharedSource = null;
  }
}

/** Subscribe to any subset of the pipeline event stream; returns an unsubscribe. */
export function subscribePipeline(handlers: PipelineEventHandlers): () => void {
  subscribers.add(handlers);
  ensureSource();
  return () => {
    subscribers.delete(handlers);
    releaseIfUnused();
  };
}

/**
 * Subscribe to the live pipeline status. The backend pushes a compact
 * `status.summary` event (counts/total/active_stage/...) every tick; the full
 * task list is fetched lazily on demand via `GET /api/status/tasks`.
 */
export function subscribeStatus(onSummary: (summary: StatusSummary) => void): () => void {
  return subscribePipeline({ "status.summary": onSummary });
}
