// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../../api/client";
import type { Person } from "../../api/types";
import { Select } from "../../components/ui/Select";
import { useSegmentAudio } from "../../hooks/useSegmentAudio";
import { personOptions } from "../../lib/personSearch";
import "./batch.css";
import { CalibrationSpotlight } from "./CalibrationSpotlight";
import { KnowledgePanel } from "./KnowledgePanel";
import { ObsidianGatePanel } from "./ObsidianGatePanel";

type Push = (title: string, message?: string, tone?: "success" | "error") => void;
type Issue = { type: string; count?: number; detail?: string };
type Session = {
  session_id: string;
  date: string;
  started_at: string;
  status: string;
  segment_count: number;
  speech_ms: number;
  anonymous_groups: number;
  issues: Issue[];
};
type Voice = {
  voice_id: string;
  date: string;
  anchors: string[];
  candidate_name: string | null;
  score: number;
  session_id: string;
};
type Group = {
  group_id: string;
  session_count: number;
  speech_ms: number;
  voices: Voice[];
  entity_id?: string;
  display_label?: string;
  requires_regrouping_review?: boolean;
};
type State = {
  counts: Record<string, number>;
  anonymous_inventory?: Group[] | null;
  audio_coverage?: Record<string, number>;
  inventory: { total: number; finalized: number; unprocessed: number };
  sessions: Session[];
  latest: null | {
    status: string;
    error: string | null;
    progress: { phase: string; done?: number; total?: number };
    result: null | { anonymous_groups: Group[] };
  };
};
type Segment = {
  segment_id: string;
  speaker: string;
  time: string | null;
  text: string;
  audio_url: string;
  identity_status: string;
};
type Artifact = { segments: Segment[]; status: string };

const statusLabel: Record<string, string> = {
  completed: "已定稿",
  completed_fragment: "短片段已整理",
  anonymous_pending: "已整理 · 含匿名声音",
  material_issue: "已整理 · 存在质量问题",
};
const phaseLabel: Record<string, string> = {
  starting: "准备处理",
  repair: "修复语音边界",
  embeddings: "提取声纹",
  identity: "核对身份与整理原文",
  completed: "本轮处理完成",
  interrupted: "上次整理已中断，可重新运行",
};
const issueLabel: Record<string, string> = {
  audio_quality: "重新识别差异较大，已保留原文",
  missing_voice_evidence: "部分片段缺少有效声纹",
  anonymous_speaker: "存在尚未命名的声音",
  unresolved_content: "存在归属不确定的发言",
  ambiguity_budget: "归属不确定的发言超过自动忽略限额",
  attendance_conflict: "声纹与出席记录冲突",
  human_identity_conflict: "人工身份记录存在冲突",
  embedding_error: "部分声纹提取失败",
  processing_error: "整理遇到错误",
  identity_gate: "身份仍需核实",
};

async function read<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail || `请求失败 (${response.status})`);
  }
  return response.json() as Promise<T>;
}

export function BatchPanel({
  push,
  onPeopleChanged,
}: {
  push?: Push;
  onPeopleChanged?: () => void;
} = {}) {
  const [state, setState] = useState<State | null>(null);
  const [persons, setPersons] = useState<Person[]>([]);
  const [error, setError] = useState("");
  const [starting, setStarting] = useState(false);
  const [selected, setSelected] = useState<Session | null>(null);
  const [artifact, setArtifact] = useState<Artifact | null>(null);
  const [limit, setLimit] = useState(40);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const [calibrationKey, setCalibrationKey] = useState(0);
  const audio = useSegmentAudio();

  const load = useCallback(async () => {
    setState(await read<State>("/api/batch/status"));
  }, []);

  const loadPersons = useCallback(async () => {
    try {
      const res = await api.persons();
      if (Array.isArray(res?.persons)) setPersons(res.persons);
    } catch {
      /* optional in minimal tests */
    }
  }, []);

  const running = starting || state?.latest?.status === "running";

  useEffect(() => {
    let stopped = false;
    const poll = () => {
      if (document.visibilityState === "hidden") return;
      void read<State>("/api/batch/status")
        .then((s) => {
          if (!stopped) setState(s);
        })
        .catch((e) => {
          if (!stopped) setError(String(e));
        });
    };
    void poll();
    void loadPersons();
    const intervalMs = running ? 5000 : 30000;
    const timer = window.setInterval(poll, intervalMs);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, [loadPersons, running]);

  useEffect(() => {
    setArtifact(null);
    setLimit(40);
    setQuery("");
    if (!selected) return;
    const abort = new AbortController();
    void read<Artifact>(`/api/batch/sessions/${selected.session_id}`, { signal: abort.signal })
      .then(setArtifact)
      .catch((e) => {
        if (!abort.signal.aborted) setError(String(e));
      });
    return () => abort.abort();
  }, [selected]);

  const start = async () => {
    setStarting(true);
    setError("");
    try {
      await read("/api/batch/run", { method: "POST" });
      await load();
    } catch (e) {
      setError(String(e));
    } finally {
      setStarting(false);
    }
  };

  const contactOptions = useMemo(
    () =>
      personOptions(
        persons
          .filter((p) => p.person_type === "contact" || p.person_type === "self")
          .map((p) => ({ ...p, enrolled: false, attributed_count: 0, manual_count: 0 }))
      ),
    [persons]
  );

  const sessions =
    state?.sessions
      .filter((s) => filter === "all" || s.status === filter)
      .sort((a, b) => b.started_at.localeCompare(a.started_at)) ?? [];
  const groups = state?.anonymous_inventory ?? state?.latest?.result?.anonymous_groups ?? [];
  const segments = artifact?.segments.filter((s) => !query || `${s.text} ${s.speaker}`.includes(query)) ?? [];

  return (
    <div className="tab-page batch-scroll-shell">
      <section className="batch-page">
        <header className="batch-heading">
          <div>
            <div className="batch-eyebrow num">CORPUS &amp; KNOWLEDGE STUDIO · 全库整理</div>
            <h1>让每段对话都有去处</h1>
            <p>
              自动修复长句、核对已知声音、追踪知识沉淀。跨会议反复出现的匿名声源可在此一次性命名并全局回溯。
            </p>
          </div>
          <button type="button" className="primary" disabled={running} onClick={() => void start()}>
            {running ? "正在整理…" : "整理全部待处理对话"}
          </button>
        </header>

        {error && (
          <p role="alert" className="batch-notice is-error">
            {error}
          </p>
        )}

        {!state ? (
          <p className="dim">读取处理记录…</p>
        ) : (
          <>
            <div className="batch-metrics">
              <div>
                <strong className="num">{state.inventory.total}</strong>
                <span>全库会话</span>
              </div>
              <div>
                <strong className="num">{state.inventory.finalized}</strong>
                <span>已有定稿</span>
              </div>
              <div>
                <strong className="num">{state.sessions.length}</strong>
                <span>已有批量整理结果</span>
              </div>
              <div>
                <strong className="num">{state.inventory.unprocessed}</strong>
                <span>原文尚未整理</span>
              </div>
            </div>

            {state.audio_coverage && (
              <p className="batch-coverage-line dim">
                录音覆盖：<b className="num">{state.audio_coverage.transcribed || 0}</b> 份有转写；
                <b className="num">{state.audio_coverage.short_clip_retained || 0}</b> 份不超过 10 秒的无转写短音频已保留；
                <b className="num">
                  {(state.audio_coverage.digital_silence || 0) + (state.audio_coverage.no_speech_detected || 0)}
                </b>{" "}
                份检测为静音或未识别出语音；
                <b className="num">{state.audio_coverage.unresolved || 0}</b> 份仍待检查。未检出语音是模型结论，原音频保留。
              </p>
            )}

            {state.latest && (
              <div className="batch-progress" role="status">
                <span>
                  {state.latest.status === "failed" ? "处理遇到问题" : phaseLabel[state.latest.progress.phase] || "处理中"}
                </span>
                <span className="num">
                  {state.latest.progress.done ?? 0} / {state.latest.progress.total ?? 0}{" "}
                  {state.latest.progress.phase === "repair" ? "段" : "会话"}
                </span>
                {state.latest.error && <span className="warn">{state.latest.error}</span>}
              </div>
            )}

            <CalibrationSpotlight
              push={push}
              refreshKey={calibrationKey}
              onResolved={() => {
                void load();
                void loadPersons();
                setCalibrationKey((k) => k + 1);
                onPeopleChanged?.();
              }}
            />

            <ObsidianGatePanel
              push={push}
              onApproved={() => {
                void load();
              }}
            />

            <KnowledgePanel push={push} />

            <div className="batch-body">
              <div className="batch-sessions panel-scroll">
                <div className="batch-list-head">
                  <h2>整理结果</h2>
                  <select aria-label="筛选整理结果" value={filter} onChange={(e) => setFilter(e.target.value)}>
                    <option value="all">全部状态</option>
                    {Object.entries(statusLabel).map(([key, label]) => (
                      <option key={key} value={key}>
                        {label}
                      </option>
                    ))}
                  </select>
                </div>
                {sessions.length === 0 && <p className="dim">此状态下暂无整理记录。</p>}
                {sessions.map((s) => (
                  <button
                    type="button"
                    className={`batch-session ${selected?.session_id === s.session_id ? "selected" : ""}`}
                    key={s.session_id}
                    onClick={() => setSelected(s)}
                  >
                    <span className="batch-session-date num">
                      {s.date} <small>{s.started_at.slice(11, 16)}</small>
                    </span>
                    <span className={`batch-tag ${s.status}`}>{statusLabel[s.status] || s.status}</span>
                    <span className="dim num">
                      {s.segment_count} 段 · {Math.round(s.speech_ms / 60000)} 分钟发言
                    </span>
                  </button>
                ))}
              </div>

              <div className="batch-detail panel-scroll">
                {!selected ? (
                  <div className="batch-welcome">
                    <h2>已知身份保留，未知声音集中管理</h2>
                    <p>选择左侧会话即可阅读完整原文并接入顶部/底部声学播放器试听。候选姓名明确标注，不会直接写入人物记忆。</p>
                    <p>质量问题和跨会议匿名声音集中在下方处理，不再要求逐场重复验收。</p>
                  </div>
                ) : (
                  <>
                    <div className="batch-list-head">
                      <h2 className="num">
                        {selected.date} · {selected.started_at.slice(11, 16)}
                      </h2>
                      <a href={`/api/batch/sessions/${selected.session_id}?format=md`}>下载原文</a>
                    </div>
                    <p className="dim">{statusLabel[selected.status]}</p>
                    {!!selected.issues.length && (
                      <div className="batch-notice">
                        {Array.from(new Set(selected.issues.map((i) => issueLabel[i.type] || "待核对问题"))).join("；")}。
                      </div>
                    )}
                    <input
                      className="batch-search"
                      aria-label="搜索会话原文"
                      placeholder="搜索原文或说话人"
                      value={query}
                      onChange={(e) => {
                        setQuery(e.target.value);
                        setLimit(40);
                      }}
                    />
                    {!artifact ? (
                      <p className="dim">读取原文…</p>
                    ) : (
                      <>
                        <div className="batch-transcript">
                          {segments.slice(0, limit).map((s) => {
                            const label = s.speaker.startsWith("voice_") ? `匿名声音 ${s.speaker.slice(-4)}` : s.speaker;
                            const isPlaying = audio.playing === s.segment_id;
                            return (
                              <article key={s.segment_id} className={isPlaying ? "is-playing" : undefined}>
                                <div>
                                  <time className="num">{s.time?.slice(11, 19)}</time>
                                  <strong>{label}</strong>
                                  <button
                                    type="button"
                                    className="ghost ghost-sm batch-play-btn"
                                    aria-label={`试听 ${label}`}
                                    onClick={() => {
                                      if (isPlaying) {
                                        audio.stop?.();
                                        return;
                                      }
                                      void audio
                                        .play(s.segment_id, {
                                          speaker: label,
                                          text: s.text,
                                          timestamp: s.time?.slice(11, 19),
                                        })
                                        .catch((err: unknown) =>
                                          push?.("音频播放失败", err instanceof Error ? err.message : undefined, "error")
                                        );
                                    }}
                                  >
                                    {isPlaying ? "■ 停止" : "▶ 试听"}
                                  </button>
                                </div>
                                <p>{s.text}</p>
                              </article>
                            );
                          })}
                        </div>
                        {segments.length > limit && (
                          <button type="button" onClick={() => setLimit(limit + 40)}>
                            继续阅读（剩余 {segments.length - limit} 段）
                          </button>
                        )}
                      </>
                    )}
                  </>
                )}
              </div>
            </div>

            <details className="batch-unknowns" open={groups.length > 0 && groups.length <= 12}>
              <summary>
                <span>匿名声音集中查看 · {groups.length} 组</span>
                <span className="dim">跨会议一次命名，自动回溯所有关联录音</span>
              </summary>
              <p className="dim">
                按声纹相似性汇总，可能包含同一人的不同录音条件，不代表新增人数。试听确认后可直接绑定已有人物、建新人物、标为噪音或作为一次性外部访客忽略。
              </p>
              <div className="batch-voice-grid">
                {groups.map((g, i) => (
                  <AnonymousVoiceCard
                    key={g.entity_id || g.group_id}
                    group={g}
                    index={i}
                    contactOptions={contactOptions}
                    audio={audio}
                    push={push}
                    onResolved={() => {
                      void load();
                      void loadPersons();
                      setCalibrationKey((k) => k + 1);
                      onPeopleChanged?.();
                    }}
                  />
                ))}
              </div>
            </details>
          </>
        )}
      </section>
    </div>
  );
}

function AnonymousVoiceCard({
  group,
  index,
  contactOptions,
  audio,
  push,
  onResolved,
}: {
  group: Group;
  index: number;
  contactOptions: ReturnType<typeof personOptions>;
  audio: ReturnType<typeof useSegmentAudio>;
  push?: Push;
  onResolved: () => void;
}) {
  const [personId, setPersonId] = useState("");
  const [newName, setNewName] = useState("");
  const [busy, setBusy] = useState(false);
  const label = group.display_label || `待命名声音 ${index + 1}`;
  const entityId = group.entity_id || group.group_id;

  const resolve = async (
    action: "known_person" | "new_person" | "noise" | "dismiss_guest",
    opts?: { person_id?: string; display_name?: string }
  ) => {
    setBusy(true);
    try {
      const res = await api.resolveAnonymousVoice(entityId, {
        action,
        person_id: opts?.person_id,
        display_name: opts?.display_name,
      });
      const actionMsg =
        action === "dismiss_guest"
          ? "已标记为外部访客并忽略"
          : action === "noise"
            ? `已将 ${res.labeled_segments} 段标为噪音`
            : `已归属 ${res.labeled_segments} 段发言（涉及 ${(res.affected_session_ids ?? []).length} 场会话）`;
      push?.(`${label} 处理完成`, actionMsg, "success");
      setPersonId("");
      setNewName("");
      onResolved();
    } catch (err) {
      push?.("处理匿名声音失败", err instanceof Error ? err.message : String(err), "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <article className="batch-voice-card">
      <div className="batch-voice-card-head">
        <h3>{label}</h3>
        <span className="num dim">
          {group.session_count} 场 · {Math.round(group.speech_ms / 1000)}s
        </span>
      </div>
      {group.requires_regrouping_review && (
        <p className="batch-notice">分组发生合并，尚不能视为同一个人。</p>
      )}
      <div className="batch-voice-samples">
        {group.voices.slice(0, 3).map((v) => {
          const anchor = v.anchors[0];
          const isPlaying = !!anchor && audio.playing === anchor;
          return (
            <div key={v.voice_id} className="batch-voice-sample-row">
              <small>
                <span className="num">{v.date}</span> · 参考候选：{v.candidate_name || "暂无"}
                {v.score > 0 ? ` (${v.score.toFixed(2)})` : ""}（未确认）
              </small>
              {anchor ? (
                <button
                  type="button"
                  className="ghost ghost-sm"
                  onClick={() => {
                    if (isPlaying) {
                      audio.stop?.();
                      return;
                    }
                    void audio
                      .play(anchor, {
                        speaker: label,
                        text: v.candidate_name ? `参考候选：${v.candidate_name}` : `${v.date} 匿名声源`,
                        timestamp: v.date,
                      })
                      .catch((err: unknown) =>
                        push?.("音频播放失败", err instanceof Error ? err.message : undefined, "error")
                      );
                  }}
                >
                  {isPlaying ? "■ 停止" : "▶ 试听"}
                </button>
              ) : null}
            </div>
          );
        })}
      </div>

      {group.entity_id ? (
        <div className="batch-voice-resolver">
          <div className="batch-voice-resolver-row">
            <Select
              ariaLabel={`${label} 分配给已有人物`}
              placeholder="搜索已有人物…"
              value={personId}
              searchable
              disabled={busy}
              options={contactOptions}
              onChange={setPersonId}
            />
            <button
              type="button"
              className="primary"
              disabled={busy || !personId}
              onClick={() => void resolve("known_person", { person_id: personId })}
            >
              分配
            </button>
          </div>
          <div className="batch-voice-resolver-row">
            <input
              aria-label={`${label} 新人物姓名`}
              placeholder="或输入新人物姓名…"
              value={newName}
              disabled={busy}
              onChange={(e) => setNewName(e.target.value)}
            />
            <button
              type="button"
              disabled={busy || !newName.trim()}
              onClick={() => void resolve("new_person", { display_name: newName.trim() })}
            >
              创建并命名
            </button>
          </div>
          <div className="batch-voice-resolver-actions">
            <button type="button" className="ghost ghost-sm" disabled={busy} onClick={() => void resolve("noise")}>
              标为噪音
            </button>
            <button
              type="button"
              className="ghost ghost-sm"
              disabled={busy}
              onClick={() => void resolve("dismiss_guest")}
            >
              外部访客忽略
            </button>
          </div>
        </div>
      ) : null}
    </article>
  );
}
