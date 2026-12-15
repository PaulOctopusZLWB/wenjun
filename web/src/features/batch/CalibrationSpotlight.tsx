// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useCallback, useEffect, useState } from "react";
import { api } from "../../api/client";
import type { CalibrationQueue, CalibrationVoiceItem } from "../../api/types";
import { useSegmentAudio } from "../../hooks/useSegmentAudio";

type Push = (title: string, message?: string, tone?: "success" | "error") => void;

const TIER_META: Record<CalibrationVoiceItem["tier"], { label: string; cls: string }> = {
  high_confidence: { label: "高置信推荐", cls: "is-high" },
  external_guest: { label: "疑似外部访客", cls: "is-guest" },
  needs_listening: { label: "高频待试听", cls: "is-listen" },
};

function formatShortTs(raw: string | null | undefined): string {
  if (!raw) return "";
  if (raw.length >= 16 && raw[4] === "-" && raw[10] === "T") {
    return `${raw.slice(5, 10)} ${raw.slice(11, 16)}`;
  }
  return raw;
}

/**
 * Active-Learning 2-Minute Calibration Spotlight.
 * Surfaces the Top-5 highest-leverage anonymous voice groups across the entire corpus,
 * letting human ears confirm or dismiss them in seconds before any voiceprint is updated.
 */
export function CalibrationSpotlight({
  push,
  onResolved,
  refreshKey = 0,
}: {
  push?: Push;
  onResolved: () => void;
  refreshKey?: number;
}) {
  const [queue, setQueue] = useState<CalibrationQueue | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const audio = useSegmentAudio();

  const load = useCallback(async () => {
    try {
      const res = await api.calibrationQueue(5);
      if (res && Array.isArray(res.voice_items)) {
        setQueue(res);
      }
    } catch {
      /* graceful degradation in offline/minimal test setups */
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load, refreshKey]);

  if (!queue || queue.voice_items.length === 0) return null;

  const resolve = async (
    item: CalibrationVoiceItem,
    action: "known_person" | "noise" | "dismiss_guest",
    personId?: string | null
  ) => {
    setBusyId(item.entity_id);
    try {
      const res = await api.resolveAnonymousVoice(item.entity_id, {
        action,
        person_id: personId ?? undefined,
      });
      const detail =
        action === "known_person"
          ? `已归属给「${item.top_candidate_name}」，解锁 ${res.labeled_segments} 段跨会议发言`
          : action === "noise"
            ? `已将 ${res.labeled_segments} 段标为噪音`
            : "已标记为外部访客并移出待校准队列";
      push?.(`${item.display_label} 校准完成`, detail, "success");
      await load();
      onResolved();
    } catch (err) {
      push?.("校准操作失败", err instanceof Error ? err.message : String(err), "error");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <section className="calibration-spotlight card" aria-label="每日 2 分钟高杠杆校准">
      <header className="calibration-head">
        <div>
          <span className="calibration-eyebrow num">ACTIVE LEARNING · 每日 2 分钟高杠杆校准</span>
          <h2>
            优先核对这 {queue.voice_items.length} 段声源，可解锁{" "}
            <span className="num">{queue.top_unlockable_segments.toLocaleString()}</span> 段跨会议发言
          </h2>
          <p className="dim">
            全库共 <b className="num">{queue.total_unresolved_entities}</b> 组未命名声源，按跨会议杠杆值自动排序。始终由人耳试听确认后再写入声纹记忆。
          </p>
        </div>
        <button type="button" className="ghost ghost-sm" onClick={() => void load()}>
          刷新推荐
        </button>
      </header>

      <div className="calibration-list">
        {queue.voice_items.map((item) => {
          const tier = TIER_META[item.tier] || TIER_META.needs_listening;
          const isPlaying = !!item.sample_segment_id && audio.playing === item.sample_segment_id;
          const busy = busyId === item.entity_id;

          return (
            <article key={item.entity_id} className="calibration-item">
              <div className="calibration-item-main">
                <div className="calibration-item-top">
                  <strong>{item.display_label}</strong>
                  <span className={`calibration-tier ${tier.cls}`}>{tier.label}</span>
                  <span className="dim num">
                    {item.segment_count.toLocaleString()} 段 · {item.session_count} 场 · {Math.round(item.speech_seconds)}s
                  </span>
                  {item.dates.length > 0 ? (
                    <span className="dim num">
                      {item.dates[0]}
                      {item.dates.length > 1 ? ` 等 ${item.dates.length} 天` : ""}
                    </span>
                  ) : null}
                </div>
                <p className="calibration-reason">{item.reason}</p>
                {item.sample_text ? (
                  <blockquote className="calibration-quote">
                    {item.sample_timestamp ? <span className="dim num">{formatShortTs(item.sample_timestamp)} · </span> : null}
                    「{item.sample_text}」
                  </blockquote>
                ) : null}
              </div>

              <div className="calibration-item-actions">
                {item.sample_segment_id ? (
                  <button
                    type="button"
                    className={`ghost ghost-sm${isPlaying ? " is-active" : ""}`}
                    onClick={() => {
                      if (isPlaying) {
                        audio.stop?.();
                        return;
                      }
                      void audio
                        .play(item.sample_segment_id, {
                          speaker: item.display_label,
                          text: item.sample_text || item.reason,
                          timestamp: item.sample_timestamp || item.dates[0] || "",
                        })
                        .catch((err: unknown) =>
                          push?.("音频播放失败", err instanceof Error ? err.message : undefined, "error")
                        );
                    }}
                  >
                    {isPlaying ? "■ 停止" : "▶ 试听"}
                  </button>
                ) : null}

                {item.tier === "high_confidence" && item.top_candidate_id && item.top_candidate_name ? (
                  <button
                    type="button"
                    className="primary"
                    disabled={busy}
                    onClick={() => void resolve(item, "known_person", item.top_candidate_id)}
                  >
                    {busy ? "处理中…" : `确认是「${item.top_candidate_name}」`}
                  </button>
                ) : item.tier === "external_guest" ? (
                  <button
                    type="button"
                    className="primary"
                    disabled={busy}
                    onClick={() => void resolve(item, "dismiss_guest")}
                  >
                    {busy ? "处理中…" : "外部访客忽略"}
                  </button>
                ) : null}

                {item.tier !== "external_guest" ? (
                  <button
                    type="button"
                    className="ghost ghost-sm"
                    disabled={busy}
                    onClick={() => void resolve(item, "dismiss_guest")}
                  >
                    访客忽略
                  </button>
                ) : null}

                <button
                  type="button"
                  className="ghost ghost-sm"
                  disabled={busy}
                  onClick={() => void resolve(item, "noise")}
                >
                  噪音
                </button>
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}
