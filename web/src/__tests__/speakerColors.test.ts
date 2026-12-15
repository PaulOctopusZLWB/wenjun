// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { describe, expect, it } from "vitest";
import { speakerColor } from "../lib/speakerColors";

describe("speakerColor", () => {
  it("is stable per speaker label and differs across speakers", () => {
    expect(speakerColor("spk_1")).toBe(speakerColor("spk_1"));
    expect(speakerColor("spk_1")).not.toBe(speakerColor("spk_2"));
  });
  it("maps the self speaker to the fixed --spk-self green", () => {
    expect(speakerColor("self")).toBe("#7fd1a8");
    expect(speakerColor("我")).toBe("#7fd1a8");
    expect(speakerColor("per_owner_123", true)).toBe("#7fd1a8");
  });
  it("uses a 12-color palette so diverse speakers spread beyond 4 hues", () => {
    const colors = new Set(Array.from({ length: 40 }, (_, i) => speakerColor(`per_${i}_voice`)));
    expect(colors.size).toBeGreaterThanOrEqual(8);
  });
});
