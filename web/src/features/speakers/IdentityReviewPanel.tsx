// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../api/client";
import type { IdentityCandidate, IdentityReview } from "../../api/types";
import { Icon } from "../../components/Icon";

const STATUS_ZH: Record<string, string> = {
  trusted: "已信任",
  suggested: "待确认",
  excluded: "已排除",
  unknown: "未知",
  noise: "噪音",
  present: "出现",
  absent: "未出现",
  uncertain: "不确定"
};

export function IdentityReviewPanel({
  sessionId,
  refreshVersion = 0,
  showAdvancedTools = true,
  onChanged,
  onReviewChange,
  onOpenSummary,
  onOpenLabelSegments,
  onOpenInbox,
  push
}: {
  sessionId?: string | null;
  refreshVersion?: number;
  showAdvancedTools?: boolean;
  onChanged: () => void;
  onReviewChange?: (review: IdentityReview | null) => void;
  onOpenSummary?: () => void;
  onOpenLabelSegments?: () => void;
  onOpenInbox?: () => void;
  push: (title: string, message?: string) => void;
}) {
  const [review, setReview] = useState<IdentityReview | null>(null);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const sequence = useRef(0);
  const alive = useRef(false);
  const currentSession = useRef(sessionId);
  currentSession.current = sessionId;
  const onReviewRef = useRef(onReviewChange);
  onReviewRef.current = onReviewChange;

  const publishReview = useCallback((next: IdentityReview | null) => {
    setReview(next);
    onReviewRef.current?.(next);
  }, []);

  const load = useCallback(async () => {
    if (!alive.current || currentSession.current !== sessionId) return;
    const requestNumber = ++sequence.current;
    setLoadError(null);
    publishReview(null);
    if (!sessionId) {
      return;
    }
    try {
      const next = await api.identityReview(sessionId);
      if (requestNumber === sequence.current && currentSession.current === sessionId) publishReview(next);
    } catch (err) {
      if (requestNumber === sequence.current && currentSession.current === sessionId)
        setLoadError(err instanceof Error ? err.message : "身份读取失败");
    }
  }, [sessionId, publishReview]);

  useEffect(() => {
    alive.current = true;
    void load();
    return () => { alive.current = false; sequence.current++; };
  }, [load, refreshVersion]);

  const markParticipant = async (candidate: IdentityCandidate, status: "present" | "absent" | "uncertain") => {
    if (!sessionId || !candidate.person_id) return;
    setBusy(true);
    try {
      const res = await api.setSessionParticipant(sessionId, candidate.person_id, status);
      // 审核结论直接驱动数据:absent 会级联清归属并重新识别;首个 present 自动排队总结。
      if (res.cascade?.cascade === "absent") {
        const cleared = res.cascade.cleared ?? 0;
        push(`已排除 ${candidate.display_name}`, cleared > 0 ? `清除 ${cleared} 段推断归属并已重新识别本场` : "已重新识别本场");
      } else if (res.summary_enqueued) {
        push("总结已自动排队", "首位出席确认后,本场总结在后台生成");
      }
      await load();
      onChanged();
    } catch (err) {
      push("身份标记失败", err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const reidentify = async () => {
    if (!sessionId) return;
    setBusy(true);
    try {
      const res = await api.identifySession(sessionId);
      const prunedCount = Object.values(res.pruned.pruned).reduce((a, b) => a + b, 0);
      const shortN = res.short_resolved?.resolved ?? 0;
      const shortPart = shortN > 0 ? ` · 短段处理 ${shortN}` : "";
      push(
        "已重新识别本场",
        `归属 ${res.attributed.assigned}/${res.attributed.total} 段 · 剔除 ${prunedCount} · 纠偏 ${res.corrections_applied}${shortPart}`
      );
      await load();
      onChanged();
    } catch (err) {
      push("重新识别失败", err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const resolveShort = async () => {
    if (!sessionId) return;
    setBusy(true);
    try {
      const res = await api.resolveShortSegments(sessionId);
      push(
        res.resolved > 0 ? `已处理 ${res.resolved} 条短段/语气词` : "没有可自动处理的短段",
        res.resolved > 0
          ? `同轨继承 ${res.inherited} · 声纹近邻 ${res.centroid_matched} · 语气词归噪 ${res.marked_noise} · 剩余未标 ${res.remaining_unassigned}`
          : `当前剩余未标 ${res.remaining_unassigned} 段均为有效长句或尚无高纯度归属`
      );
      if (res.resolved > 0) {
        await load();
        onChanged();
      }
    } catch (err) {
      push("短段处理失败", err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const notPerson = async (candidate: IdentityCandidate) => {
    if (!sessionId || !candidate.person_id || candidate.segment_ids.length === 0) return;
    setBusy(true);
    try {
      await api.notPerson({ session_id: sessionId, segment_ids: candidate.segment_ids, person_id: candidate.person_id });
      await load();
      onChanged();
    } catch (err) {
      push("负反馈失败", err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const finalize = async () => {
    if (!sessionId || !review?.can_finalize) return;
    setBusy(true);
    try {
      const result = await api.finalizeSession(sessionId);
      push("当前录音段已定稿并导出", `${result.segment_count} 段已导出`);
      await load();
      onChanged();
    } catch (err) {
      push("定稿失败", err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  if (!sessionId) {
    return (
      <section className="card identity-review identity-review-empty">
        <div className="identity-gate-head">
          <span className="identity-kicker">身份闸机</span>
          <h2>先选一个会话</h2>
          <p>在左侧展开日期，点击会话行的「审核身份」。选中后这里会显示本场参与人、候选归属和“不是 TA”的负反馈入口。</p>
        </div>
      </section>
    );
  }
  if (loadError) return <section className="card identity-review">
    <p role="alert">身份读取失败：{loadError}</p>
    <button type="button" onClick={() => void load()}>重新读取身份</button>
  </section>;
  if (!review || review.session_id !== sessionId) {
    return (
      <section className="card identity-review">
        <div className="identity-gate-head">
          <span className="identity-kicker">身份闸机</span>
          <h2>读取身份状态…</h2>
        </div>
      </section>
    );
  }

  const present = review.participants.filter((p) => p.status === "present");
  const absent = review.participants.filter((p) => p.status === "absent");
  const activeCandidates = review.candidates.filter((candidate) => candidate.status === "suggested" || candidate.status === "unknown");
  const unknownCandidates = (review.new_person_candidates ?? []).filter((candidate) =>
    !activeCandidates.some((other) => other.safe_label === candidate.safe_label));
  const candidateCount = activeCandidates.length + unknownCandidates.length;
  const excludedCandidates = review.candidates.filter((candidate) => candidate.status === "excluded");
  const gateText = review.can_summarize ? "总结已放行" : "总结未放行";
  const nextStep = nextStepForReview({
    canSummarize: review.can_summarize,
    activeCandidateCount: candidateCount,
    unknownCandidateCount: unknownCandidates.length,
    presentCount: present.length,
    absentCount: absent.length,
    excludedCount: excludedCandidates.length
  });

  return (
    <section className={`card identity-review ${review.can_summarize ? "is-open" : "is-blocked"}`}>
      <div className="identity-gate-head">
        <span className="identity-kicker">身份闸机</span>
        <h2>确认本场出现的人</h2>
        <p>只有这里标记为“出现”的人物姓名会进入总结。其他归属会在 LLM 前替换成未确认说话人。</p>
        <div className="identity-gate-status" aria-label="身份总结状态">
          <span className="identity-signal" aria-hidden>
            <Icon name="mic" />
          </span>
          <strong>{gateText}</strong>
          <span>{present.length} 位已确认 · {review.negative_feedback_count} 条负反馈</span>
          <button
            type="button"
            className="ghost identity-inline-action"
            disabled={busy}
            onClick={() => void reidentify()}
            title="按最新声纹库重新匹配本场说话人"
          >
            重新识别
          </button>
          {showAdvancedTools ? (
            <button
              type="button"
              className="ghost identity-inline-action"
              disabled={busy}
              onClick={() => void resolveShort()}
              title="自动处理“嗯/啊/对”等短段：高纯度同轨直接归回原说话人，无法分辨的纯语气词/极短段归入噪音/多人（可逆，不污染声纹）"
            >
              清理短段
            </button>
          ) : null}
        </div>
      </div>

      <div className="identity-next-step">
        <span>下一步</span>
        <strong>{nextStep.title}</strong>
        <p>{nextStep.detail}</p>
        {nextStep.action === "summary" && onOpenSummary ? (
          <button type="button" className="primary identity-inline-action" onClick={onOpenSummary}>
            去总结
          </button>
        ) : null}
      </div>

      <div className="identity-section identity-participants">
        <div className="identity-section-title">
          <h3>本场参与人</h3>
          <span>{review.participants.length ? `${review.participants.length} 条确认记录` : "尚未确认"}</span>
        </div>
        {review.participants.length ? (
          <div className="identity-chip-row">
            {review.participants.map((p) => (
              <span className={`identity-chip s-${p.status}`} key={p.person_id}>
                <strong>{p.display_name}</strong>
                <span>{STATUS_ZH[p.status]}</span>
              </span>
            ))}
          </div>
        ) : (
          <p className="identity-empty">先从候选队列点击“出现了 X”。没有确认参与人时，总结按钮会保持禁用。</p>
        )}
      </div>

      <div className="identity-section">
        <div className="identity-section-title">
          <h3>候选队列</h3>
          <span>{candidateCount} 个待确认</span>
        </div>
        {activeCandidates.map((candidate) => (
          <article className="identity-candidate" key={candidate.person_id ?? candidate.speaker ?? candidate.safe_label}>
            <div className="identity-candidate-head">
              <strong>{candidate.display_name ?? candidate.speaker ?? candidate.safe_label}</strong>
              <span className={`identity-status s-${candidate.status}`}>{STATUS_ZH[candidate.status] ?? candidate.status}</span>
            </div>
            <p className="identity-candidate-meta">{candidate.segment_count} 段证据 · 安全标签 {candidate.safe_label}</p>
            {candidate.sample_text ? <p className="identity-sample">{candidate.sample_text}</p> : null}
            {candidate.person_id ? (
              <div className="identity-actions">
                <button type="button" disabled={busy} onClick={() => void markParticipant(candidate, "present")}>
                  出现了 {candidate.display_name}
                </button>
                <button type="button" disabled={busy} onClick={() => void markParticipant(candidate, "absent")}>
                  本场没出现
                </button>
                <button type="button" disabled={busy} onClick={() => void notPerson(candidate)}>
                  不是 {candidate.display_name}
                </button>
              </div>
            ) : null}
          </article>
        ))}
        {unknownCandidates.map((candidate, index) => (
          <article className="identity-candidate" key={candidate.speaker ?? candidate.safe_label}>
            <div className="identity-candidate-head"><strong>未知声音 {index + 1}</strong><span className="identity-status s-unknown">待补标</span></div>
            <p className="identity-candidate-meta">{candidate.segment_count} 段发言</p>
            {candidate.sample_text ? <p className="identity-sample">{candidate.sample_text}</p> : null}
            {onOpenLabelSegments ? <button type="button" onClick={onOpenLabelSegments}>试听并补标</button> : null}
          </article>
        ))}
        {candidateCount === 0 ? (
          <div className="identity-empty-block">
            <p className="identity-empty">没有待确认候选。被标为“本场没出现”的人已从本场白名单里排除，不会以真实姓名进入总结。</p>
          </div>
        ) : null}
        {excludedCandidates.length ? (
          <details className="identity-excluded">
            <summary>已排除 {excludedCandidates.length} 个候选</summary>
            <div className="identity-chip-row">
              {excludedCandidates.map((candidate) => (
                <span className="identity-chip s-absent" key={candidate.person_id ?? candidate.safe_label}>
                  <strong>{candidate.display_name ?? candidate.safe_label}</strong>
                  <span>不会进入总结姓名白名单</span>
                </span>
              ))}
            </div>
          </details>
        ) : null}
      </div>
      <div className="identity-section identity-export">
        <div className="identity-section-title"><h3>当前录音段定稿</h3></div>
        <button type="button" className="primary" disabled={busy || !review.can_finalize} onClick={() => void finalize()}>
          {review.finalized ? "重新定稿并导出当前段" : "定稿并导出当前段"}
        </button>
        {!review.can_finalize ? <p className="identity-empty">{(review.gate?.present_count ?? 0) === 0
          ? "先标注至少一位实际发言人。" : `还有 ${review.gate?.unresolved_candidate_count ?? 0} 组有效声音需要处理。`}</p> : null}
        {onOpenInbox && !review.can_finalize ? <button type="button" className="ghost identity-inline-action" onClick={onOpenInbox}>去收件箱处理剩余声音</button> : null}
      </div>
    </section>
  );
}

function nextStepForReview({
  canSummarize,
  activeCandidateCount,
  unknownCandidateCount,
  presentCount,
  absentCount,
  excludedCount
}: {
  canSummarize: boolean;
  activeCandidateCount: number;
  unknownCandidateCount: number;
  presentCount: number;
  absentCount: number;
  excludedCount: number;
}): { title: string; detail: string; action: "summary" | null } {
  if (unknownCandidateCount > 0) {
    return {
      title: `还有 ${unknownCandidateCount} 组未知声音`,
      detail: "可到补标发言试听并选择姓名；仍不确定的声音可在收件箱选择保留未知。",
      action: null
    };
  }
  if (activeCandidateCount > 0 && presentCount === 0) {
    return {
      title: "继续确认谁出现了",
      detail: `你已排除 ${absentCount + excludedCount} 个未出现候选。下一步从候选队列点“出现了 X”，建立本场白名单。`,
      action: null
    };
  }
  if (activeCandidateCount > 0) {
    return {
      title: `继续清理 ${activeCandidateCount} 个候选`,
      detail: "已经有出现者，剩下的候选只需要继续标“出现了”或“本场没出现”。未知说话人可以保留，不阻塞总结。",
      action: null
    };
  }
  if (canSummarize) {
    return {
      title: "身份足够，去总结",
      detail: "本场白名单已建立。已排除的人名会在 LLM 前替换为未确认说话人，不会污染总结。",
      action: "summary"
    };
  }
  return {
    title: "还缺一个出现者",
    detail: "本场还没有确认出现的人。请在会话身份中检查待确认声音，或在云图中标注后再确认。",
    action: null
  };
}
