// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AudioUploadDropzone } from "../components/AudioUploadDropzone";

describe("AudioUploadDropzone", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("uploads picked audio file and surfaces immediate inline confirmation", async () => {
    const onUploaded = vi.fn();
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            status: "ok",
            uploaded_files: ["briefing.mp3"],
            imported_files: 1,
            duplicate_files: 0,
            rejected_files: [],
            worker_started: true,
            worker_running: true,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
      )
    );

    render(<AudioUploadDropzone onUploaded={onUploaded} />);
    const input = screen.getByLabelText("选择音视频文件上传") as HTMLInputElement;
    const file = new File([new Uint8Array([1, 2, 3])], "briefing.mp3", { type: "audio/mpeg" });
    fireEvent.change(input, { target: { files: [file] } });

    await waitFor(() => expect(onUploaded).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("status")).toHaveTextContent("已导入 1 份录音");
    expect(screen.getByRole("status")).toHaveTextContent("后台流水线已自动启动");
  });

  it("surfaces clear error feedback when upload is rejected", async () => {
    const onError = vi.fn();
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({ detail: { message: "没有可导入的有效音视频文件" } }),
          { status: 400, headers: { "Content-Type": "application/json" } }
        )
      )
    );

    render(<AudioUploadDropzone onError={onError} />);
    const zone = screen.getByLabelText("拖放或上传本地音视频文件");
    const badFile = new File(["plain"], "notes.txt", { type: "text/plain" });
    fireEvent.drop(zone, { dataTransfer: { files: [badFile] } });

    await waitFor(() => expect(onError).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("alert")).toHaveTextContent("没有可导入的有效音视频文件");
  });
});
