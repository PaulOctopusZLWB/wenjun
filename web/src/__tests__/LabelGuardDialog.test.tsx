// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { LabelGuardDialog } from "../features/speakers/LabelGuardDialog";

describe("LabelGuardDialog", () => {
  it("offers switching to the recommended person or keeping the original selection", async () => {
    const onUseRecommended = vi.fn();
    const onConfirmOriginal = vi.fn();
    const onCancel = vi.fn();
    render(
      <LabelGuardDialog
        warning={{
          type: "stronger_other_candidate",
          severity: "high",
          title: "这段声音更像「张浩琨」",
          message: "与库中「张浩琨」的历史声纹高度一致，但与「范英杰」差异较大。",
          recommended_person_id: "per_zhk",
          recommended_display_name: "张浩琨",
        }}
        chosenLabel="范英杰"
        onUseRecommended={onUseRecommended}
        onConfirmOriginal={onConfirmOriginal}
        onCancel={onCancel}
      />
    );

    expect(screen.getByRole("dialog", { name: "声纹核查提醒" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "改标为「张浩琨」" }));
    expect(onUseRecommended).toHaveBeenCalledWith("per_zhk", "张浩琨");

    await userEvent.click(screen.getByRole("button", { name: "仍标为「范英杰」" }));
    expect(onConfirmOriginal).toHaveBeenCalledTimes(1);

    await userEvent.click(screen.getByRole("button", { name: "取消返回" }));
    expect(onCancel).toHaveBeenCalledTimes(1);
  });
});
