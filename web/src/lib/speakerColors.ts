// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
/* Perceptually distinct 12-color mid-bright palette so multi-speaker meetings
   (up to 12+ participants) do not collide into identical hues on the 2D Voiceprint Map.
   Chip text stays --chip-fg dark ink, so every fill remains legible in both Light & Dark themes. */
const PALETTE = [
  "#5fb8d4", // sky cyan
  "#d4a75f", // warm amber
  "#b48ce0", // soft violet
  "#e08b7a", // coral terracotta
  "#6fc2b0", // teal mint
  "#e2b857", // golden ochre
  "#7b9be6", // periwinkle blue
  "#d98ab8", // rose pink
  "#9bc46c", // sage olive
  "#e09c69", // apricot orange
  "#8b7ae8", // iris purple
  "#6aaed6", // steel blue
];

export const SELF_SPEAKER_COLOR = "#7fd1a8"; // 我 (--spk-self)

export function speakerColor(speaker: string, isSelf = false): string {
  if (isSelf || speaker === "self" || speaker === "我") return SELF_SPEAKER_COLOR;
  let hash = 0;
  for (let i = 0; i < speaker.length; i++) hash = (hash * 31 + speaker.charCodeAt(i)) >>> 0;
  return PALETTE[hash % PALETTE.length];
}
