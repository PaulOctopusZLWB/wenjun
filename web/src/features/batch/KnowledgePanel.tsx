// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../api/client";
import "./knowledge.css";

type Push = (title: string, message?: string, tone?: "success" | "error") => void;
type Job = { job_id: string; session_id: string; status: string; error: string | null };
type Coverage = {
  counts: Record<string, number>;
  sessions: { session_id: string; date_key: string; started_at: string; state: string }[];
  current_jobs: Job[];
  inventory_worker?: {
    enabled: boolean;
    running: boolean;
    last_error: string | null;
    last_result: { errors?: unknown[] } | null;
  };
};
type Detail = {
  status: string;
  error: string | null;
  result: null | {
    proposal: {
      title: string;
      parts: { title: string; claims: { kind: string; text: string }[] }[];
      unresolved_questions?: string[];
    };
    review?: { missing_topics: { text: string }[]; overall_reason: string };
  };
};

const labels: Record<string, string> = {
  published: "已归档并核验",
  partially_published: "部分已归档 · 仍有未处理内容",
  superseded: "旧版本 · 待更新",
  pending: "等待整理",
  running: "正在整理",
  reviewing: "正在复核",
  draft_ready: "草稿待复核",
  semantic_reviewed: "复核通过 · 待归档",
  needs_revision: "待修订",
  failed: "处理失败",
  interrupted: "处理已中断",
  waiting_route_resolution: "用途分类待核对",
  excluded: "明确排除",
  referenced_unverified: "已有笔记引用 · 待核验",
  needs_reconstruction: "待整理",
  source_changed: "证据已变化 · 待更新",
};

async function get<T>(url: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(url, { signal });
  if (!response.ok) throw new Error(`读取知识处理状态失败 (${response.status})`);
  return response.json() as Promise<T>;
}

export function KnowledgePanel({ push }: { push?: Push } = {}) {
  const [state, setState] = useState<Coverage | null>(null);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [detailError, setDetailError] = useState("");
  const [reconciling, setReconciling] = useState(false);
  const detailRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (selected) detailRef.current?.scrollIntoView?.({ block: "start" });
  }, [selected]);

  const loadStatus = useCallback(async (signal?: AbortSignal) => {
    try {
      const result = await get<Coverage>("/api/knowledge/status", signal);
      if (!signal?.aborted) {
        setState(result);
        setError("");
      }
    } catch (e) {
      if (!signal?.aborted) setError(String(e));
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadStatus(controller.signal);
    const timer = window.setInterval(() => {
      if (document.visibilityState !== "hidden") void loadStatus(controller.signal);
    }, 10000);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [loadStatus]);

  const selectedStatus = state?.current_jobs?.find((j) => j.job_id === selected)?.status;
  useEffect(() => {
    setDetail(null);
    setDetailError("");
    if (!selected) return;
    const controller = new AbortController();
    void get<Detail>(`/api/knowledge/jobs/${selected}`, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) setDetail(result);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setDetailError(String(e));
      });
    return () => controller.abort();
  }, [selected, selectedStatus]);

  const reconcile = async () => {
    setReconciling(true);
    try {
      await api.reconcileKnowledge();
      await loadStatus();
      push?.("知识台账核对完成", "已同步最新会议与身份变更至知识覆写索引", "success");
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setError(msg);
      push?.("知识台账核对失败", msg, "error");
    } finally {
      setReconciling(false);
    }
  };

  const jobs = new Map(state?.current_jobs?.map((j) => [j.session_id, j]) ?? []);
  return (
    <section className="knowledge-panel" aria-label="知识整理与归档">
      <div className="knowledge-panel-head">
        <div>
          <h2>知识整理与归档</h2>
          <p className="dim">
            定稿之后，继续核对既有笔记、整理新增内容并复核结论。笔记中有引用，不代表已经完成内容核验。
          </p>
        </div>
        <button type="button" className="ghost ghost-sm" disabled={reconciling} onClick={() => void reconcile()}>
          {reconciling ? "核对中…" : "立即核对知识台账"}
        </button>
      </div>
      {state?.inventory_worker?.enabled && (
        <p className="dim">
          {state.inventory_worker.last_error
            ? state.inventory_worker.running
              ? "自动核对暂时失败，保留变更等待重试。"
              : "自动核对已停止，请检查处理状态。"
            : state.inventory_worker.running
              ? "正在自动跟踪会话与身份变更。"
              : "自动核对尚未启动。"}
          {!!state.inventory_worker.last_result?.errors?.length &&
            ` ${state.inventory_worker.last_result.errors.length} 场变更待重试。`}
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      {!state ? (
        <p className="dim">读取归档覆盖记录…</p>
      ) : (
        <>
          <div className="batch-metrics">
            <div>
              <strong className="num">{state.counts.referenced_unverified || 0}</strong>
              <span>已有笔记引用 · 待核验</span>
            </div>
            <div>
              <strong className="num">{state.counts.needs_reconstruction || 0}</strong>
              <span>需要整理的会话</span>
            </div>
            <div>
              <strong className="num">{state.counts.excluded || 0}</strong>
              <span>明确排除</span>
            </div>
            <div>
              <strong className="num">
                {state.current_jobs?.filter((j) => ["running", "reviewing"].includes(j.status)).length || 0}
              </strong>
              <span>正在处理</span>
            </div>
          </div>
          {!!state.counts.published && <p className="knowledge-note ok">已核验知识归档：{state.counts.published} 场。</p>}
          {!!state.counts.partially_published && (
            <p className="knowledge-note warn">
              部分范围已归档：{state.counts.partially_published} 场；其余内容仍待处理。
            </p>
          )}
          <details className="knowledge-list">
            <summary>查看全部会话的知识处理状态</summary>
            {[...(state.sessions || [])].reverse().map((s) => {
              const job = jobs.get(s.session_id);
              return (
                <div className="knowledge-row" key={s.session_id}>
                  <span className="num">
                    {s.date_key} {s.started_at?.slice(11, 16)}
                  </span>
                  <span>{labels[s.state === "partially_published" ? s.state : job?.status || s.state] || "待核对"}</span>
                  {job && (
                    <button
                      type="button"
                      className="ghost ghost-sm"
                      aria-label={`查看 ${s.date_key} ${s.started_at?.slice(11, 16)} 整理详情`}
                      onClick={() => setSelected(job.job_id)}
                    >
                      查看详情
                    </button>
                  )}
                </div>
              );
            })}
          </details>
          {selected && (
            <div className="knowledge-draft" ref={detailRef}>
              <button type="button" className="ghost ghost-sm" onClick={() => setSelected(null)}>
                收起详情
              </button>
              {detailError && <p role="alert">{detailError}</p>}
              {!detail && !detailError && <p className="dim">读取整理详情…</p>}
              {detail && (
                <>
                  <p>
                    <strong>{labels[detail.status] || detail.status}</strong>
                    {detail.status !== "published" && " · 尚未完成知识归档"}
                  </p>
                  {detail.error && <p className="batch-notice">{detail.error}</p>}
                  {!detail.result ? (
                    <p className="dim">尚未生成可查看的草稿。</p>
                  ) : (
                    <>
                      {detail.status === "running" && (
                        <p className="batch-notice">正在生成新版，下方是上一版草稿及复核意见。</p>
                      )}
                      {["source_changed", "superseded"].includes(detail.status) && (
                        <p className="batch-notice">源证据发生变化，下方为旧版本，等待重新核对。</p>
                      )}
                      <h3>{detail.result.proposal.title}</h3>
                      {detail.result.review && (
                        <div className="batch-notice">
                          <p>
                            {detail.result.review.overall_reason
                              .replace(/\bclaims?\b/g, "结论")
                              .replace(/\bproposal\b/g, "草稿")
                              .replace(/\bparts?\b/g, "议题")}
                          </p>
                          {detail.result.review.missing_topics.map((m, i) => (
                            <p key={i}>待补齐：{m.text}</p>
                          ))}
                        </div>
                      )}
                      {detail.result.proposal.parts.map((p, i) => (
                        <details key={i}>
                          <summary>
                            {p.title} · {p.claims.length} 条
                          </summary>
                          <ul>
                            {p.claims.map((c, j) => (
                              <li key={j}>{c.text}</li>
                            ))}
                          </ul>
                        </details>
                      ))}
                      {!!detail.result.proposal.unresolved_questions?.length && (
                        <details>
                          <summary>未决问题与待核证据</summary>
                          <ul>
                            {detail.result.proposal.unresolved_questions.map((q, i) => (
                              <li key={i}>{q}</li>
                            ))}
                          </ul>
                        </details>
                      )}
                    </>
                  )}
                </>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}
