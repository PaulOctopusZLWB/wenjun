// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useRef, useState, type DragEvent } from "react";
import { api } from "../api/client";
import type { UploadAudioResult } from "../api/types";
import { Icon } from "./Icon";

export const SUPPORTED_AUDIO_ACCEPT = ".wav,.wave,.m4a,.mp3,.ogg,.opus,.flac,.webm,.mp4,.mov,.aac";

export function AudioUploadDropzone({
  compact = false,
  onUploaded,
  onError,
}: {
  compact?: boolean;
  onUploaded?: (result: UploadAudioResult) => void;
  onError?: (message: string) => void;
}) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [activeNames, setActiveNames] = useState<string[]>([]);
  const [lastResult, setLastResult] = useState<UploadAudioResult | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  async function submitFiles(fileList: FileList | File[]) {
    const files = Array.from(fileList);
    if (files.length === 0 || uploading) return;
    setUploading(true);
    setErrorMsg(null);
    setLastResult(null);
    setActiveNames(files.map((f) => f.name));
    try {
      const res = await api.uploadAudioFiles(files, true);
      setLastResult(res);
      onUploaded?.(res);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setErrorMsg(msg);
      onError?.(msg);
    } finally {
      setUploading(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  }

  function handleDragOver(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    e.stopPropagation();
    if (!dragging) setDragging(true);
  }

  function handleDragLeave(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    e.stopPropagation();
    setDragging(false);
  }

  function handleDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    e.stopPropagation();
    setDragging(false);
    if (e.dataTransfer?.files?.length) {
      void submitFiles(e.dataTransfer.files);
    }
  }

  return (
    <div
      className={`upload-dropzone${compact ? " is-compact" : ""}${dragging ? " is-dragging" : ""}${uploading ? " is-uploading" : ""}`}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
      aria-label="拖放或上传本地音视频文件"
    >
      <input
        ref={inputRef}
        type="file"
        multiple
        accept={SUPPORTED_AUDIO_ACCEPT}
        className="sr-only"
        aria-label="选择音视频文件上传"
        onChange={(e) => {
          if (e.target.files?.length) {
            void submitFiles(e.target.files);
          }
        }}
      />
      <div className="upload-dropzone-main">
        <div className="upload-dropzone-icon" aria-hidden>
          {uploading ? <span className="spinner" /> : <Icon name="import" />}
        </div>
        <div className="upload-dropzone-copy">
          <strong>
            {uploading
              ? `正在导入 ${activeNames.length} 份音视频…`
              : dragging
                ? "松开即可开始本地转写"
                : "拖拽或点击上传本地音视频"}
          </strong>
          <small className="dim">
            {uploading
              ? activeNames.slice(0, 2).join(" · ")
              : "支持 WAV / M4A / MP3 / OGG / FLAC / MP4 · 仅本机处理，绝不上传云端"}
          </small>
        </div>
        <button
          type="button"
          className="primary upload-dropzone-btn"
          disabled={uploading}
          aria-busy={uploading}
          onClick={() => inputRef.current?.click()}
        >
          {uploading ? <span className="spinner" aria-hidden /> : <Icon name="import" />}
          {uploading ? "上传处理中…" : "选择文件"}
        </button>
      </div>

      {lastResult ? (
        <div className="upload-dropzone-feedback is-ok" role="status">
          <span aria-hidden>✓</span>
          <span>
            已导入 <b className="num">{lastResult.imported_files}</b> 份录音
            {lastResult.duplicate_files > 0 ? `（跳过重复 ${lastResult.duplicate_files} 份）` : ""}
            {lastResult.worker_started ? "，后台流水线已自动启动" : ""}
          </span>
        </div>
      ) : null}

      {errorMsg ? (
        <div className="upload-dropzone-feedback is-err" role="alert">
          <span aria-hidden>!</span>
          <span>{errorMsg}</span>
        </div>
      ) : null}
    </div>
  );
}
