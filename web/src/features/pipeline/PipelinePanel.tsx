// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api } from "../../api/client";
import type { ContextCoverageOverview, ImportProgress, StatusSummary } from "../../api/types";
import { pipelineStages } from "../../lib/pipelineStages";
import { usePipelineFeed } from "../../hooks/usePipelineFeed";
import { usePipelineMetricsQuery } from "../../api/hooks";
import { speakerColor } from "../../lib/speakerColors";
import { timeOfDay } from "../../lib/format";
import { StageDurationsPanel } from "./StageDurationsPanel";

type Push = (title: string, message?: string, tone?: "success" | "error") => void;

export const AUTO_REVIEW_KEY = "pcn-auto-review";

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 MB";
  const gb = bytes / (1024 * 1024 * 1024);
  if (gb >= 1) return `${gb.toFixed(2)} GB`;
  return `${Math.round(bytes / (1024 * 1024))} MB`;
}

function ImportBatchManifest({ progress }: { progress?: ImportProgress | null }) {
  if (!progress?.phase) return null;
  const scanning = progress.active && progress.phase === "scanning";
  if (scanning) {
    return (
      <section className="import-manifest is-scanning" aria-label="本次导入判定">
        <span className="breathe-dot" aria-hidden />
        <div>
          <b>正在扫描源文件</b>
          <span className="dim">建立清单后再计算新增量，暂不显示百分比。</span>
        </div>
      </section>
    );
  }
  const scanned = progress.scanned_files ?? (progress.duplicate_files ?? 0) + (progress.new_files ?? progress.total);
  const duplicates = progress.duplicate_files ?? Math.max(0, scanned - (progress.new_files ?? progress.total));
  const newFiles = progress.new_files ?? progress.total;
  const imported = progress.imported_files ?? progress.done;
  return (
    <section className="import-manifest" aria-label="本次导入判定">
      <div className="import-manifest-head">
        <span className="today-card-label">本次导入</span>
        <span className={progress.active ? "is-live" : "ok"}>
          {progress.active ? `正在导入新增 ${progress.done}/${newFiles}` : "扫描与去重完成"}
        </span>
      </div>
      <div className="import-manifest-ledger">
        <span>
          <small>扫描</small>
          <b className="num">{scanned}</b>
        </span>
        <span className="is-duplicate">
          <small>已存在</small>
          <b className="num">{duplicates}</b>
        </span>
        <span className="is-new">
          <small>新增</small>
          <b className="num">{newFiles}</b>
        </span>
        <span>
          <small>已入库</small>
          <b className="num">
            {imported}/{newFiles}
          </b>
        </span>
      </div>
      <p className="dim">
        <span className="num">{duplicates}</span> 个已存在文件已跳过，不进入导入百分比与 ETA。
      </p>
    </section>
  );
}

function SystemHealthCard({ push }: { push?: Push }) {
  const [coverage, setCoverage] = useState<ContextCoverageOverview | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);

  const load = useCallback(async (rescan = false) => {
    try {
      const data = await api.contextCoverage(rescan);
      if (data && data.health && data.corpus && data.audio) {
        setCoverage(data);
      }
    } catch {
      /* optional in isolated tests */
    }
  }, []);

  useEffect(() => {
    void load(false);
  }, [load]);

  if (!coverage) return null;

  const runAction = async (key: string, fn: () => Promise<void>) => {
    setBusyAction(key);
    try {
      await fn();
      await load(false);
    } catch (err) {
      push?.("维护操作失败", err instanceof Error ? err.message : String(err), "error");
    } finally {
      setBusyAction(null);
    }
  };

  const audioCounts = coverage.audio.counts || {};
  const recoverable = coverage.audio.recoverable_files ?? [];
  const poisonedTotal =
    (coverage.health.poisoned_unknown_centroids || 0) + (coverage.health.poisoned_unknown_overrides || 0);

  return (
    <section className="health-card card" aria-label="系统健康与自愈">
      <div className="health-card-head">
        <span className="section-title">健康与自愈</span>
        <button
          type="button"
          className="ghost ghost-sm"
          disabled={!!busyAction}
          onClick={() =>
            void runAction("rescan", async () => {
              await load(true);
              push?.("录音覆盖率已重扫", `共审计 ${coverage.audio.total_audio_files} 份原始录音`, "success");
            })
          }
        >
          {busyAction === "rescan" ? "扫描中…" : "重扫"}
        </button>
      </div>

      <div className="health-metrics">
        <div>
          <small>原始录音覆盖</small>
          <b className="num">
            {audioCounts.transcribed || 0}/{coverage.audio.total_audio_files}
          </b>
        </div>
        <div className={coverage.corpus.missing_embeddings > 0 ? "is-warn" : "is-ok"}>
          <small>缺失声纹段</small>
          <b className="num">{coverage.corpus.missing_embeddings.toLocaleString()}</b>
        </div>
        <div>
          <small>数据库体积</small>
          <b className="num">{formatBytes(coverage.health.db_bytes)}</b>
        </div>
        <div className={coverage.health.segment_cache_bytes > 2.5 * 1024 * 1024 * 1024 ? "is-warn" : ""}>
          <small>切片缓存</small>
          <b className="num">{formatBytes(coverage.health.segment_cache_bytes)}</b>
        </div>
      </div>

      {poisonedTotal > 0 ? (
        <div className="health-alert">
          <span>
            检测到未知声音误入声纹库（{coverage.health.poisoned_unknown_centroids} 中心 /{" "}
            {coverage.health.poisoned_unknown_overrides} 自动归属）
          </span>
          <button
            type="button"
            className="ghost ghost-sm"
            disabled={!!busyAction}
            onClick={() =>
              void runAction("clean", async () => {
                const res = await api.cleanPoisonedVoiceprints();
                push?.(
                  "声纹库污染已清洗",
                  `清除 ${res.deleted_centroids} 中心与 ${res.deleted_voiceprint_overrides} 条自动归属`,
                  "success"
                );
              })
            }
          >
            {busyAction === "clean" ? "清洗中…" : "立即清洗"}
          </button>
        </div>
      ) : null}

      {recoverable.length > 0 ? (
        <div className="health-recoverable">
          <small className="dim">待滑窗恢复录音（{recoverable.length}）</small>
          {recoverable.slice(0, 4).map((f) => (
            <div key={f.audio_file_id} className="health-recoverable-row">
              <span title={f.file_name}>{f.file_name}</span>
              <button
                type="button"
                className="ghost ghost-sm"
                disabled={!!busyAction}
                onClick={() =>
                  void runAction(`rec-${f.audio_file_id}`, async () => {
                    const res = await api.recoverAudio(f.audio_file_id);
                    push?.(
                      "滑窗恢复已执行",
                      `${f.file_name} → ${res.status}${res.segments_created ? ` (${res.segments_created} 段)` : ""}`,
                      "success"
                    );
                  })
                }
              >
                {busyAction === `rec-${f.audio_file_id}` ? "恢复中…" : "滑窗恢复"}
              </button>
            </div>
          ))}
        </div>
      ) : null}

      <div className="health-actions">
        {coverage.corpus.missing_embeddings > 0 ? (
          <button
            type="button"
            className="primary"
            disabled={!!busyAction}
            onClick={() =>
              void runAction("embed", async () => {
                const res = await api.enqueueMissingEmbeddings();
                push?.(
                  "已排入声纹补提队列",
                  `${res.enqueued_files} 份录音 · ${res.total_missing_embeddings} 段待提取`,
                  "success"
                );
              })
            }
          >
            {busyAction === "embed" ? "排入中…" : `补提 ${coverage.corpus.missing_embeddings} 段声纹`}
          </button>
        ) : null}
        <button
          type="button"
          className="ghost ghost-sm"
          disabled={!!busyAction}
          onClick={() =>
            void runAction("prune", async () => {
              const res = await api.pruneSegmentCache(2048);
              push?.(
                "音频切片缓存已清理",
                `清理 ${res.files_deleted} 文件 · 释放 ${formatBytes(res.bytes_freed)}`,
                "success"
              );
            })
          }
        >
          {busyAction === "prune" ? "清理中…" : "清理切片缓存 (≤2GB)"}
        </button>
        {coverage.health.evidence_revisions_uncompressed > 0 ? (
          <button
            type="button"
            className="ghost ghost-sm"
            disabled={!!busyAction}
            onClick={() =>
              void runAction("compact", async () => {
                const res = await api.compactDb({ prune_unreferenced: true, vacuum: false });
                push?.(
                  "证据账本已压缩",
                  `压缩 ${res.compressed} 条 · 清理 ${res.pruned} 条未引用记录`,
                  "success"
                );
              })
            }
          >
            {busyAction === "compact" ? "压缩中…" : "压缩账本"}
          </button>
        ) : null}
      </div>
    </section>
  );
}

export function readAutoReview(): boolean {
  try {
    return localStorage.getItem(AUTO_REVIEW_KEY) === "1";
  } catch {
    return false;
  }
}

export function PipelinePanel({
  summary,
  importProgress,
  running,
  onGoReview,
  push,
  progress,
  runInspector,
  devicePanel,
  taskList,
}: {
  summary: StatusSummary | null;
  importProgress?: ImportProgress | null;
  running: boolean;
  onGoReview: () => void;
  push?: Push;
  progress?: ReactNode;
  runInspector?: ReactNode;
  devicePanel?: ReactNode;
  taskList?: ReactNode;
}) {
  const { segments, tail, completed } = usePipelineFeed();
  const stages = pipelineStages(summary, importProgress);
  const { data: metrics } = usePipelineMetricsQuery();
  const [autoReview, setAutoReview] = useState(readAutoReview);
  const setAuto = (on: boolean) => {
    setAutoReview(on);
    try {
      localStorage.setItem(AUTO_REVIEW_KEY, on ? "1" : "0");
    } catch {
      /* private mode */
    }
  };

  const feedRef = useRef<HTMLDivElement>(null);
  const lastSegmentId = segments.length ? segments[segments.length - 1].segment_id : null;
  useEffect(() => {
    feedRef.current?.scrollTo?.({ top: feedRef.current.scrollHeight });
  }, [lastSegmentId]);

  return (
    <div className="tab-page pipeline-layout">
      {/* 左:阶段栈。 */}
      <aside className="pipe-stages" aria-label="管道阶段">
        {stages.map((stage) => (
          <div key={stage.label} className={`pipe-stage is-${stage.state}`}>
            <div className="pipe-stage-head">
              {stage.state === "done" ? <span className="pipe-stage-mark ok" aria-hidden>✓</span> : null}
              {stage.state === "running" ? <span className="breathe-dot" aria-hidden /> : null}
              {stage.state === "pending" ? <span className="pipe-stage-mark dim" aria-hidden>○</span> : null}
              <span className="pipe-stage-name">{stage.label}</span>
              {stage.total > 0 ? (
                <span className="pipe-stage-count num">
                  {stage.done}/{stage.total}
                </span>
              ) : null}
            </div>
            {stage.state === "running" ? (
              <span className="pipe-stage-track">
                <span className="pipe-stage-fill" style={{ width: `${stage.pct ?? 0}%` }} />
              </span>
            ) : null}
          </div>
        ))}
        <label className="pipe-auto rf-toggle">
          <input type="checkbox" checked={autoReview} onChange={(e) => setAuto(e.target.checked)} />
          <span>完成后自动跳转审核</span>
        </label>
      </aside>

      {/* 中:实时转写流。 */}
      <section className="pipe-feed-col" aria-label="实时转写">
        <div className="pipe-feed-head">
          <span className={running ? "pipe-live num" : "pipe-live num dim"}>
            实时转写 {running ? "LIVE" : ""}
          </span>
          {progress}
        </div>
        <ImportBatchManifest progress={importProgress} />
        <div className="pipe-feed panel-scroll" ref={feedRef}>
          {segments.length === 0 ? (
            <p className="pipe-feed-empty dim">
              {running ? "等待新转写段…" : "管道空闲 — 在右侧导入音频并运行后,这里会实时滚动转写结果。"}
            </p>
          ) : (
            segments.map((seg, i) => {
              const isNewest = i === segments.length - 1;
              return (
                <div
                  className={`pipe-row segment-enter${isNewest && running ? " is-live" : ""}`}
                  key={seg.segment_id}
                  style={{ opacity: 0.35 + 0.65 * ((i + 1) / segments.length) }}
                >
                  <span className="pipe-row-time num">
                    {timeOfDay(seg.absolute_start_at) || `${Math.round(seg.start_ms / 1000)}s`}
                  </span>
                  <span className="chip" style={{ background: speakerColor(seg.speaker) }}>
                    {seg.speaker}
                  </span>
                  <span className="pipe-row-text">
                    {seg.text}
                    {isNewest && running ? <span className="pipe-caret" aria-hidden /> : null}
                  </span>
                </div>
              );
            })
          )}
        </div>
        {completed ? (
          <div className="pipe-complete">
            <span className="pipe-complete-copy">
              ✓ 转写完成 · <span className="num">{completed.done_total}/{completed.total}</span>
              {completed.failed_total ? <span className="warn"> · 失败 {completed.failed_total}</span> : null}
            </span>
            <button type="button" className="primary" onClick={onGoReview}>
              立即审核 <kbd className="key-hint">↵</kbd>
            </button>
          </div>
        ) : null}
      </section>

      {/* 右:任务栏 + 系统健康与自愈中心。 */}
      <aside className="pipe-tasks" aria-label="任务栏">
        {runInspector}
        {devicePanel}
        <SystemHealthCard push={push} />
        {taskList}
        <StageDurationsPanel metrics={metrics?.task_types} />
        {tail.length ? (
          <div className="pipe-tail num" aria-label="事件流">
            {tail.slice(-12).map((entry) => (
              <div key={entry.id} className={`pipe-tail-row is-${entry.kind}`}>
                {entry.label}
              </div>
            ))}
          </div>
        ) : null}
      </aside>
    </div>
  );
}
