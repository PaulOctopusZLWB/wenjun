// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useSyncExternalStore } from "react";
import { api } from "../api/client";

export interface SegmentAudioMeta {
  speaker?: string;
  text?: string;
  timestamp?: string;
}

export const PLAYBACK_RATES = [1, 1.25, 1.5, 2] as const;
export type PlaybackRate = (typeof PLAYBACK_RATES)[number];

// One clip plays at a time, app-wide.
const listeners = new Set<() => void>();
let playingId: string | null = null;
let playingMeta: SegmentAudioMeta | null = null;
let ctx: AudioContext | null = null;
let currentSource: AudioBufferSourceNode | null = null;
let currentEl: HTMLAudioElement | null = null;
let currentUrl: string | null = null;

// Loudness leveling: peak-normalize each clip to TARGET_PEAK so quiet speakers stay audible.
const TARGET_PEAK = 0.92;
const MAX_GAIN = 18;
const LEVELING_KEY = "pcn.audio.leveling";
const RATE_KEY = "pcn.audio.rate";

let leveling = readLeveling();
let playbackRate: PlaybackRate = readRate();

function notify(): void {
  listeners.forEach((l) => l());
}

function readLeveling(): boolean {
  try {
    return localStorage.getItem(LEVELING_KEY) !== "off";
  } catch {
    return true;
  }
}

function readRate(): PlaybackRate {
  try {
    const parsed = Number(localStorage.getItem(RATE_KEY));
    if (PLAYBACK_RATES.includes(parsed as PlaybackRate)) return parsed as PlaybackRate;
  } catch {
    /* ignore */
  }
  return 1;
}

export function setLoudnessLeveling(on: boolean): void {
  leveling = on;
  try {
    localStorage.setItem(LEVELING_KEY, on ? "on" : "off");
  } catch {
    /* ignore */
  }
  notify();
}

export function setPlaybackRate(rate: PlaybackRate): void {
  playbackRate = rate;
  try {
    localStorage.setItem(RATE_KEY, String(rate));
  } catch {
    /* ignore */
  }
  if (currentSource) {
    try {
      currentSource.playbackRate.value = rate;
    } catch {
      /* ignore */
    }
  }
  if (currentEl) {
    try {
      currentEl.playbackRate = rate;
    } catch {
      /* ignore */
    }
  }
  notify();
}

export function clipGain(buf: Pick<AudioBuffer, "numberOfChannels" | "getChannelData">): number {
  if (!leveling) return 1;
  let peak = 0;
  for (let ch = 0; ch < buf.numberOfChannels; ch++) {
    const data = buf.getChannelData(ch);
    const step = Math.max(1, Math.floor(data.length / 8000));
    for (let i = 0; i < data.length; i += step) {
      const a = Math.abs(data[i]);
      if (a > peak) peak = a;
    }
  }
  if (peak < 1e-4) return 1;
  return Math.min(MAX_GAIN, TARGET_PEAK / peak);
}

let token = 0;

function setPlaying(id: string | null, meta: SegmentAudioMeta | null = null): void {
  if (id === playingId && meta === playingMeta) return;
  playingId = id;
  playingMeta = id ? meta : null;
  notify();
}

function teardown(): void {
  if (currentSource) {
    currentSource.onended = null;
    try {
      currentSource.stop();
    } catch {
      /* already stopped */
    }
    try {
      currentSource.disconnect();
    } catch {
      /* noop */
    }
    currentSource = null;
  }
  if (currentEl) {
    try {
      currentEl.pause();
    } catch {
      /* noop */
    }
    currentEl = null;
  }
  if (currentUrl) {
    URL.revokeObjectURL(currentUrl);
    currentUrl = null;
  }
}

export function stopAudio(): void {
  token++;
  teardown();
  setPlaying(null, null);
}

async function play(segmentId: string, meta?: SegmentAudioMeta): Promise<number[]> {
  const my = ++token;
  teardown();
  setPlaying(segmentId, meta ?? null);

  let response: Response;
  try {
    response = await fetch(api.audioUrl(segmentId));
    if (!response.ok) throw new Error(`audio request failed: ${response.status}`);
  } catch (err) {
    if (my === token) setPlaying(null, null);
    throw err;
  }

  const Ctx =
    window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!Ctx) {
    const blob = await response.blob();
    if (my !== token) return [];
    const url = URL.createObjectURL(blob);
    const el = new Audio(url);
    el.playbackRate = playbackRate;
    currentEl = el;
    currentUrl = url;
    el.addEventListener("ended", () => {
      if (my === token) {
        teardown();
        setPlaying(null, null);
      }
    });
    try {
      await el.play();
    } catch (err) {
      if (my === token) {
        teardown();
        setPlaying(null, null);
      }
      throw err;
    }
    return [];
  }

  ctx ??= new Ctx();
  if (ctx.state === "suspended") {
    try {
      await ctx.resume();
    } catch {
      /* best-effort resume */
    }
  }
  let decoded: AudioBuffer;
  try {
    decoded = await ctx.decodeAudioData(await response.arrayBuffer());
  } catch (err) {
    if (my === token) setPlaying(null, null);
    throw err;
  }
  if (my !== token) return [];
  const src = ctx.createBufferSource();
  src.buffer = decoded;
  src.playbackRate.value = playbackRate;
  const gain = ctx.createGain();
  gain.gain.value = clipGain(decoded);
  src.connect(gain).connect(ctx.destination);
  currentSource = src;
  src.onended = () => {
    if (my === token) {
      currentSource = null;
      setPlaying(null, null);
    }
  };
  src.start();
  return peaks(decoded, 32);
}

export function useSegmentAudio() {
  const subscribe = (cb: () => void) => {
    listeners.add(cb);
    return () => listeners.delete(cb);
  };
  const playing = useSyncExternalStore(subscribe, () => playingId, () => null);
  const meta = useSyncExternalStore(subscribe, () => playingMeta, () => null);
  const levelingOn = useSyncExternalStore(subscribe, () => leveling, () => true);
  const rate = useSyncExternalStore(subscribe, () => playbackRate, () => 1 as PlaybackRate);
  return {
    play,
    stop: stopAudio,
    playing,
    meta,
    leveling: levelingOn,
    setLeveling: setLoudnessLeveling,
    rate,
    setRate: setPlaybackRate,
  };
}

/** Reset the shared audio state — for tests, so module state doesn't leak between cases. */
export function __resetAudioForTests(): void {
  token++;
  teardown();
  playingId = null;
  playingMeta = null;
  ctx = null;
}

function peaks(buf: AudioBuffer, n: number): number[] {
  const data = buf.getChannelData(0);
  const block = Math.floor(data.length / n) || 1;
  const out: number[] = [];
  for (let i = 0; i < n; i++) {
    let max = 0;
    for (let j = i * block; j < (i + 1) * block && j < data.length; j++) max = Math.max(max, Math.abs(data[j]));
    out.push(max);
  }
  return out;
}
