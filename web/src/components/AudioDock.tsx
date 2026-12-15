// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useState } from "react";
import { PLAYBACK_RATES, useSegmentAudio } from "../hooks/useSegmentAudio";
import { speakerColor } from "../lib/speakerColors";

/**
 * Persistent bottom Acoustic Player Dock — surfaces whenever any audio clip plays
 * across Meetings, Voiceprint Map, or Anonymous Voice resolution. Offers speaker/excerpt
 * context, 1×–2× playback speed, loudness leveling toggle, Obsidian audio-anchor copy,
 * and instant stop.
 */
export function AudioDock() {
  const { playing, meta, stop, leveling, setLeveling, rate, setRate } = useSegmentAudio();
  const [copied, setCopied] = useState(false);
  if (!playing) return null;

  const speaker = meta?.speaker || "音频片段";
  const excerpt = meta?.text ? (meta.text.length > 96 ? `${meta.text.slice(0, 96)}…` : meta.text) : playing;

  const copyAnchor = async () => {
    const origin = typeof window !== "undefined" && window.location?.origin ? window.location.origin : "http://127.0.0.1:8765";
    const label = meta?.timestamp || "原声";
    const citation = `[🎧 ${label}](${origin}/app/#play=${playing})`;
    try {
      await navigator.clipboard.writeText(citation);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      /* clipboard may be unavailable in non-secure contexts */
    }
  };

  return (
    <div className="audio-dock" role="region" aria-label="正在播放音频">
      <span className="audio-dock-eq" aria-hidden>
        <i /><i /><i />
      </span>
      <span
        className="chip audio-dock-speaker"
        style={meta?.speaker ? { background: speakerColor(meta.speaker) } : undefined}
      >
        {speaker}
      </span>
      {meta?.timestamp ? <span className="audio-dock-time num">{meta.timestamp}</span> : null}
      <span className="audio-dock-text" title={meta?.text || playing}>{excerpt}</span>
      <div className="audio-dock-controls">
        <div className="audio-dock-rates" role="group" aria-label="倍速">
          {PLAYBACK_RATES.map((r) => (
            <button
              key={r}
              type="button"
              className={`ghost ghost-sm${rate === r ? " is-active" : ""}`}
              aria-pressed={rate === r}
              onClick={() => setRate(r)}
            >
              {r}×
            </button>
          ))}
        </div>
        <button
          type="button"
          className={`ghost ghost-sm${copied ? " is-active" : ""}`}
          aria-label="复制原声锚点"
          title="复制 Markdown 原声锚点链接，粘贴到 Obsidian 后点击可直接回放定位"
          onClick={() => void copyAnchor()}
        >
          {copied ? "✓ 已复制锚点" : "🔗 复制锚点"}
        </button>
        <button
          type="button"
          className={`ghost ghost-sm${leveling ? " is-active" : ""}`}
          aria-pressed={leveling}
          title="自动放大轻声说话片段，避免听不清"
          onClick={() => setLeveling(!leveling)}
        >
          响度均衡 {leveling ? "开" : "关"}
        </button>
        <button type="button" className="ghost ghost-sm" aria-label="停止播放" onClick={() => stop()}>
          ■ 停止
        </button>
      </div>
    </div>
  );
}
