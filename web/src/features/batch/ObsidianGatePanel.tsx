// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useCallback, useEffect, useState } from "react";
import { api } from "../../api/client";
import type { ObsidianProposal, ObsidianProposalDiff } from "../../api/types";

type Push = (title: string, message?: string, tone?: "success" | "error") => void;

const STATUS_META: Record<ObsidianProposal["status"], { label: string; cls: string }> = {
  pending_review: { label: "待签字", cls: "is-pending" },
  approved: { label: "已写入 Obsidian", cls: "is-approved" },
  rejected: { label: "已退回修改", cls: "is-rejected" },
};

const LAYER_LABEL: Record<ObsidianProposalDiff["layer"], string> = {
  episodic: "情景层 · 只追加",
  semantic: "语义层 · 原位更新",
  index: "索引层",
};

/**
 * Human-in-the-Loop Obsidian Deposit Gate.
 * AI Agents submit staged Markdown proposals via MCP (`v2c_submit_obsidian_proposal`).
 * Every proposal is dry-run verified by `tools/vault_lint.py` in an isolated staging dir
 * before a human reviews the exact unified diff and signs off to write into the Knowledge Vault.
 */
export function ObsidianGatePanel({
  push,
  onApproved,
}: {
  push?: Push;
  onApproved?: () => void;
}) {
  const [proposals, setProposals] = useState<ObsidianProposal[] | null>(null);
  const [pendingCount, setPendingCount] = useState(0);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [feedbackDrafts, setFeedbackDrafts] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    try {
      const res = await api.obsidianProposals();
      if (res && Array.isArray(res.proposals)) {
        setProposals(res.proposals);
        setPendingCount(typeof res.pending === "number" ? res.pending : 0);
      }
    } catch {
      /* graceful degradation in minimal tests */
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (proposals === null) return null;

  const approve = async (proposal: ObsidianProposal) => {
    setBusyId(proposal.proposal_id);
    try {
      const updated = await api.approveObsidianProposal(proposal.proposal_id);
      push?.(
        "已签字并写入 Obsidian",
        `回执 ${updated.receipt_id || proposal.proposal_id} · 共写入 ${proposal.diffs.length} 份笔记`,
        "success"
      );
      await load();
      onApproved?.();
    } catch (err) {
      push?.("批准写入失败", err instanceof Error ? err.message : String(err), "error");
    } finally {
      setBusyId(null);
    }
  };

  const reject = async (proposal: ObsidianProposal) => {
    setBusyId(proposal.proposal_id);
    try {
      const fb = (feedbackDrafts[proposal.proposal_id] || "").trim();
      await api.rejectObsidianProposal(proposal.proposal_id, fb);
      push?.("已退回提案", fb || "已标记为需 AI 修改后重新提交", "success");
      await load();
    } catch (err) {
      push?.("退回失败", err instanceof Error ? err.message : String(err), "error");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <section className="obsidian-gate card" aria-label="Obsidian 知识签字台">
      <header className="obsidian-gate-head">
        <div>
          <span className="obsidian-gate-eyebrow num">HUMAN-IN-THE-LOOP GATE · 人机共治闸门</span>
          <h2>
            Obsidian 知识签字台{" "}
            <span className={`obsidian-gate-badge num ${pendingCount > 0 ? "is-pending" : "is-clear"}`}>
              {pendingCount > 0 ? `${pendingCount} 待签字` : "0 待签字"}
            </span>
          </h2>
          <p className="dim">
            AI Agent（Antigravity / MCP）提交的所有知识沉淀提案均先经 <code>AGENTS.md §8</code> 护栏与隔离{" "}
            <code>vault_lint.py</code> 预检，由你核对 Diff 签字后才真正写入 Obsidian 知识库并登记回执。
          </p>
        </div>
        <button type="button" className="ghost ghost-sm" onClick={() => void load()}>
          刷新提案
        </button>
      </header>

      {proposals.length === 0 ? (
        <div className="obsidian-gate-empty">
          <span>当前没有待签字的 Obsidian 写入提案。</span>
          <small className="dim">
            当 Antigravity 通过 MCP 工具 <code>v2c_submit_obsidian_proposal</code> 提交会议笔记或人物模型更新时，Diff 与 Lint 检查报告会自动出现在这里等你签字放行。
          </small>
        </div>
      ) : (
        <div className="obsidian-gate-list">
          {proposals.map((proposal) => {
            const status = STATUS_META[proposal.status] || STATUS_META.pending_review;
            const busy = busyId === proposal.proposal_id;
            const hasLintErrors = proposal.lint_error_count > 0;
            const lintErrors = proposal.lint?.errors ?? [];
            const lintWarnings = proposal.lint?.warnings ?? [];

            return (
              <article key={proposal.proposal_id} className={`obsidian-proposal ${status.cls}`}>
                <div className="obsidian-proposal-top">
                  <div className="obsidian-proposal-title">
                    <strong>{proposal.title}</strong>
                    <span className={`obsidian-status-pill ${status.cls}`}>{status.label}</span>
                    <span
                      className={`obsidian-lint-pill num ${hasLintErrors ? "is-error" : "is-ok"}`}
                      title="由知识库 tools/vault_lint.py 隔离预检生成"
                    >
                      {hasLintErrors
                        ? `✕ Lint ${proposal.lint_error_count} ERROR`
                        : `✓ Lint 0 ERROR${proposal.lint_warn_count > 0 ? ` · ${proposal.lint_warn_count} WARN` : ""}`}
                    </span>
                  </div>
                  <div className="obsidian-proposal-meta dim num">
                    <span>提交方：{proposal.submitted_by}</span>
                    <span>· {proposal.diffs.length} 份笔记变更</span>
                    <span>· {proposal.created_at.slice(0, 16).replace("T", " ")}</span>
                  </div>
                </div>

                {proposal.summary ? <p className="obsidian-proposal-summary">{proposal.summary}</p> : null}

                {lintErrors.length > 0 ? (
                  <div className="obsidian-lint-issues is-error" role="alert">
                    <strong>vault_lint.py 阻断项（须由 AI 修复后重提）：</strong>
                    <ul>
                      {lintErrors.slice(0, 6).map((issue, idx) => (
                        <li key={idx}>
                          <code>{issue.path}</code> [{issue.code}] {issue.message}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                {lintWarnings.length > 0 && lintErrors.length === 0 ? (
                  <div className="obsidian-lint-issues is-warn">
                    <strong>vault_lint.py 提示（不阻断签字）：</strong>
                    <ul>
                      {lintWarnings.slice(0, 4).map((issue, idx) => (
                        <li key={idx}>
                          <code>{issue.path}</code> [{issue.code}] {issue.message}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                <details className="obsidian-diff-details" open={proposal.status === "pending_review"}>
                  <summary>
                    查看精确变更 Diff（{proposal.diffs.length} 个文件）
                  </summary>
                  <div className="obsidian-diff-list">
                    {proposal.diffs.map((d) => (
                      <div key={d.path} className="obsidian-diff-file">
                        <div className="obsidian-diff-file-head">
                          <div className="obsidian-diff-file-path">
                            <span className={`obsidian-kind-pill is-${d.kind}`}>
                              {d.kind === "create" ? "新建" : "更新"}
                            </span>
                            <code className="num">{d.path}</code>
                            <span className="obsidian-layer-pill">{LAYER_LABEL[d.layer] || d.layer}</span>
                          </div>
                          <div className="obsidian-diff-file-stats num">
                            <span className="ok">+{d.added_lines}</span>
                            <span className="err">-{d.removed_lines}</span>
                            {d.obsidian_uri ? (
                              <a href={d.obsidian_uri} title="在 Obsidian 中打开">
                                Obsidian ↗
                              </a>
                            ) : null}
                          </div>
                        </div>
                        {d.reason ? <div className="obsidian-diff-reason dim">{d.reason}</div> : null}
                        <pre className="obsidian-diff-code">
                          {d.diff.split("\n").map((line, i) => {
                            const lineCls =
                              line.startsWith("+++") || line.startsWith("---")
                                ? "diff-meta"
                                : line.startsWith("@@")
                                  ? "diff-hunk"
                                  : line.startsWith("+")
                                    ? "diff-add"
                                    : line.startsWith("-")
                                      ? "diff-del"
                                      : "diff-ctx";
                            return (
                              <span key={i} className={`diff-line ${lineCls}`}>
                                {line}
                              </span>
                            );
                          })}
                        </pre>
                      </div>
                    ))}
                  </div>
                </details>

                {proposal.status === "pending_review" ? (
                  <footer className="obsidian-proposal-actions">
                    <button
                      type="button"
                      className="primary"
                      disabled={busy || hasLintErrors}
                      title={hasLintErrors ? "存在 vault_lint.py ERROR，禁止写入知识库" : "原子写入 Obsidian 知识库并登记发布回执"}
                      onClick={() => void approve(proposal)}
                    >
                      {busy ? "正在写入…" : "批准写入 Obsidian 并登记回执"}
                    </button>
                    <input
                      type="text"
                      aria-label={`${proposal.title} 退回修改意见`}
                      placeholder="退回修改意见（可选）…"
                      value={feedbackDrafts[proposal.proposal_id] || ""}
                      disabled={busy}
                      onChange={(e) =>
                        setFeedbackDrafts((prev) => ({ ...prev, [proposal.proposal_id]: e.target.value }))
                      }
                    />
                    <button type="button" className="ghost" disabled={busy} onClick={() => void reject(proposal)}>
                      退回修改
                    </button>
                  </footer>
                ) : proposal.status === "approved" ? (
                  <footer className="obsidian-proposal-receipt ok num">
                    ✓ 已原子写入 Obsidian · 发布回执：{proposal.receipt_id || "已登记"}
                    {proposal.decided_at ? ` · ${proposal.decided_at.slice(0, 16).replace("T", " ")}` : ""}
                  </footer>
                ) : (
                  <footer className="obsidian-proposal-receipt dim">
                    已退回修改{proposal.feedback ? `：${proposal.feedback}` : ""}
                  </footer>
                )}
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
