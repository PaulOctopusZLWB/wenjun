// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
/* Refined mineral-pigment 12-color palette so multi-speaker meetings read
   cleanly on both Warm Ivory Paper (Light) and Matte Ink-Stone (Dark) without neon glare. */
const PALETTE = [
  "#3b7a6c", // 松烟青 celadon teal
  "#b85c3a", // 朱磦 warm cinnabar ochre
  "#476d8c", // 石青 mineral slate blue
  "#b68635", // 藤黄 muted ochre gold
  "#7b628f", // 紫棠 muted plum slate
  "#5a7d4c", // 竹青 bamboo sage
  "#a65364", // 胭脂 muted rose
  "#3d7a82", // 黛青 deep river teal
  "#9a6c40", // 檀褐 warm bronze
  "#556b8f", // 花青 indigo stone
  "#8f5e52", // 绛红 terracotta ink
  "#667d62", // 苍绿 moss slate
];

export const SELF_SPEAKER_COLOR = "#7fd1a8"; // 我 (--spk-self)

export function speakerColor(speaker: string, isSelf = false): string {
  if (isSelf || speaker === "self" || speaker === "我") return SELF_SPEAKER_COLOR;
  let hash = 0;
  for (let i = 0; i < speaker.length; i++) hash = (hash * 31 + speaker.charCodeAt(i)) >>> 0;
  return PALETTE[hash % PALETTE.length];
}
