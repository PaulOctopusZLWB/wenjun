// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api/client";
import type { PersonRow, TranscriptSegment, TranscriptSession } from "../../api/types";
import { Select } from "../../components/ui/Select";
import { useSegmentAudio } from "../../hooks/useSegmentAudio";
import { clockOfDay } from "../../lib/format";
import { personOptions } from "../../lib/personSearch";
import { Icon } from "../../components/Icon";

const PAGE_SIZE = 30;

/** Review and assign only the transcript segments explicitly selected by the user. */
export function SegmentLabelPanel({ sessionId, people, peopleLoading, refreshVersion, onChanged, onPlaybackError, onOpenIdentity, onReady, push }: {
  sessionId: string | null;
  people: PersonRow[];
  peopleLoading: boolean;
  refreshVersion: number;
  onChanged: () => void;
  onPlaybackError: (message: string) => void;
  onOpenIdentity: () => void;
  onReady?: () => void;
  push: (title: string, message?: string) => void;
}) {
  const [session, setSession] = useState<TranscriptSession | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [personId, setPersonId] = useState("");
  const [onlyUnlabeled, setOnlyUnlabeled] = useState(true);
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);
  const [busy, setBusy] = useState(false);
  const currentSession = useRef(sessionId);
  currentSession.current = sessionId;
  const readyRef = useRef(onReady);
  readyRef.current = onReady;
  const audio = useSegmentAudio();

  useEffect(() => {
    setSession(null);
    setSelected(new Set());
    setPage(0);
    setQuery("");
    setOnlyUnlabeled(true);
    setBusy(false);
  }, [sessionId]);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    if (!sessionId) { setLoading(false); return; }
    setLoading(true);
    void api.session(sessionId).then((data) => {
      if (!cancelled && currentSession.current === sessionId) setSession(data);
    }).catch((err: unknown) => {
      if (!cancelled && currentSession.current === sessionId) setError(err instanceof Error ? err.message : "读取失败");
    }).finally(() => { if (!cancelled && currentSession.current === sessionId) setLoading(false); });
    return () => { cancelled = true; };
  }, [sessionId, refreshVersion]);

  useEffect(() => {
    if (session && session.session_id === sessionId) readyRef.current?.();
  }, [session, sessionId]);

  const unknownIds = useMemo(() => new Set(people.filter((p) => p.person_type === "unknown_voice").map((p) => p.person_id)), [people]);
  const isUnlabeled = (segment: TranscriptSegment) => !segment.person_id || unknownIds.has(segment.person_id) || segment.person_label === "未知声音";
  const segments = session?.session_id === sessionId ? session.segments : [];
  const waiting = segments.filter(isUnlabeled).length;
  const filtered = segments.filter((segment) => (!onlyUnlabeled || isUnlabeled(segment)) &&
    `${clockOfDay(segment.absolute_start_at)} ${segment.text}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  const pages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const currentPage = Math.min(page, pages - 1);
  const visible = filtered.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE);
  const options = useMemo(() => personOptions(people), [people]);

  const setFilter = (unknownOnly: boolean) => {
    setOnlyUnlabeled(unknownOnly);
    setPage(0);
    setSelected(new Set());
  };
  const toggle = (id: string) => setSelected((previous) => {
    const next = new Set(previous);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });
  const assign = async () => {
    if (!sessionId || !personId || selected.size === 0 || busy || loading) return;
    const targetSession = sessionId;
    const ids = Array.from(selected);
    setBusy(true);
    setError(null);
    try {
      const result = await api.labelSegments(personId, ids);
      push(`已标注 ${result.labeled} 段`);
      if (currentSession.current === targetSession) setSelected(new Set());
      onChanged();
    } catch (err) {
      if (currentSession.current === targetSession) setError(err instanceof Error ? err.message : "标注失败");
    } finally {
      if (currentSession.current === targetSession) setBusy(false);
    }
  };

  if (!sessionId) return <section className="card segment-label-panel"><h2>逐段补标</h2><p>先从左侧选择需要补标的录音段。</p></section>;
  const start = clockOfDay(segments[0]?.absolute_start_at);
  const end = clockOfDay(segments[segments.length - 1]?.absolute_end_at);
  return (
    <section className="card segment-label-panel" aria-label="逐段补标">
      <div className="segment-label-heading">
        <div><h2>逐段补标</h2><p>{start && end ? `${start}–${end} · ` : ""}{segments.length} 段 · {waiting} 段未标注</p></div>
        <button type="button" className="ghost ghost-sm" onClick={onOpenIdentity}>身份与导出</button>
      </div>
      <p className="segment-label-help">可先试听，再勾选同一人的发言并选择姓名。只会修改你选中的片段。</p>
      {error ? <p role="alert" className="segment-label-error">{error}</p> : null}
      <div className="segment-label-filters" role="group" aria-label="筛选发言">
        <button type="button" className={onlyUnlabeled ? "active" : ""} aria-pressed={onlyUnlabeled} onClick={() => setFilter(true)}>未标注</button>
        <button type="button" className={!onlyUnlabeled ? "active" : ""} aria-pressed={!onlyUnlabeled} onClick={() => setFilter(false)}>全部</button>
        <input aria-label="搜索发言" type="search" value={query} placeholder="搜索时间或内容" onChange={(e) => { setQuery(e.target.value); setPage(0); setSelected(new Set()); }} />
      </div>
      <div className="segment-label-assignment">
        <Select ariaLabel="补标人物" value={personId} options={options} searchable placeholder={peopleLoading ? "读取人物…" : "选择人物…"}
          disabled={busy || peopleLoading} onChange={setPersonId} />
        <button type="button" className="primary" disabled={busy || loading || !personId || selected.size === 0} onClick={() => void assign()}>
          {busy ? "正在保存…" : `标注 ${selected.size} 段`}
        </button>
        <button type="button" className="ghost ghost-sm" disabled={busy || !selected.size} onClick={() => setSelected(new Set())}>清空选择</button>
      </div>
      {loading && !session ? <p role="status">正在读取发言…</p> : null}
      {!loading && !error && filtered.length === 0 ? <p className="muted">{onlyUnlabeled ? "没有符合条件的未标注发言。" : "没有符合条件的发言。"}</p> : null}
      {visible.length ? <>
        <div className="segment-label-page">
          <button type="button" className="ghost ghost-sm" disabled={busy} onClick={() => setSelected((previous) => new Set([...previous, ...visible.map((s) => s.segment_id)]))}>选中本页</button>
          <span className="num">{currentPage + 1} / {pages} 页 · {filtered.length} 段</span>
          <button type="button" className="ghost ghost-sm" disabled={busy || currentPage === 0} onClick={() => setPage(currentPage - 1)}>上一页</button>
          <button type="button" className="ghost ghost-sm" disabled={busy || currentPage + 1 >= pages} onClick={() => setPage(currentPage + 1)}>下一页</button>
        </div>
        <ul className="segment-label-list">
          {visible.map((segment) => {
            const time = clockOfDay(segment.absolute_start_at);
            return <li key={segment.segment_id}>
              <label className="segment-label-row">
                <input type="checkbox" checked={selected.has(segment.segment_id)} disabled={busy}
                  aria-label={`选择 ${time} ${segment.text}`} onChange={() => toggle(segment.segment_id)} />
                <span className="segment-label-copy"><span className="segment-label-meta"><strong className="num">{time || "时间未知"}</strong> · {isUnlabeled(segment) ? "未标注" : segment.person_label || "已标注"}</span><span>{segment.text}</span></span>
              </label>
              <button type="button" className={`icon-btn ghost${audio.playing === segment.segment_id ? " playing" : ""}`}
                aria-label={`试听 ${time} ${segment.text}`} title="试听" onClick={() => void audio.play(segment.segment_id).catch((err: unknown) => onPlaybackError(err instanceof Error ? err.message : "音频播放失败"))}>
                <Icon name="play" />
              </button>
            </li>;
          })}
        </ul>
      </> : null}
    </section>
  );
}
