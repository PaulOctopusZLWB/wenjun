// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useRef, useState, type ReactNode } from "react";
import type { ImportProgress, StatusSummary } from "../../api/types";
import { SUPPORTED_AUDIO_ACCEPT } from "../../components/AudioUploadDropzone";
import { Icon } from "../../components/Icon";
import { taskTypeZh } from "../../lib/format";
import { ThemeToggle } from "./ThemeToggle";
import type { Theme } from "./useTheme";

/* 52px 商务快捷状态条:左侧当前页名,右侧快速操作(上传音频 · 导入日程 · 管道状态胶囊 · 主题切换)。 */

/** 剩余时间(数字走 mono/.num,避免逐秒跳动时胶囊宽度抖动)。 */
function etaZh(seconds: number): ReactNode {
  if (seconds < 90) return <>剩约 <span className="num">1</span> 分</>;
  const mins = Math.round(seconds / 60);
  if (mins < 60) return <>剩约 <span className="num">{mins}</span> 分</>;
  return <>剩约 <span className="num">{Math.round(mins / 60)}</span> 小时</>;
}

export function StatusBar({
  pageTitle,
  summary,
  importProgress,
  running,
  onGoPipeline,
  onUploadFiles,
  onImportIcsFile,
  uploading = false,
  theme,
  onToggleTheme
}: {
  pageTitle: string;
  summary: StatusSummary | null;
  importProgress?: ImportProgress | null;
  running: boolean;
  onGoPipeline: () => void;
  onUploadFiles?: (files: File[]) => Promise<void> | void;
  onImportIcsFile?: (file: File) => Promise<void> | void;
  uploading?: boolean;
  theme: Theme;
  onToggleTheme: () => void;
}) {
  const audioInputRef = useRef<HTMLInputElement | null>(null);
  const icsInputRef = useRef<HTMLInputElement | null>(null);
  const [syncingIcs, setSyncingIcs] = useState(false);

  const importing = !!importProgress?.active;
  const featureProgress = summary?.feature_progress?.active ? summary.feature_progress : null;
  const total = importing ? importProgress!.total : featureProgress?.total ?? summary?.total ?? 0;
  const done = importing ? importProgress!.done : featureProgress?.done ?? summary?.done_total ?? 0;
  const pct = total > 0 ? Math.round((done / total) * 100) : 0;

  // 数字/ID 一律走 .num(mono + tabular-nums),百分比逐秒变化时胶囊不抖。
  let pillContent: ReactNode;
  if (importing) {
    pillContent = importProgress?.phase === "scanning"
      ? <>正在扫描源文件</>
      : <>导入新增 · <span className="num">{importProgress!.done}/{importProgress!.total} {pct}%</span></>;
  } else if (running && featureProgress) {
    pillContent = (
      <>
        声纹/情绪提取 · <span className="num">{featureProgress.current || featureProgress.target_id} {pct}%</span>
      </>
    );
  } else if (running && summary?.active_stage) {
    pillContent = (
      <>
        {taskTypeZh(summary.active_stage)}中 ·
        {summary.current_target ? <span className="num"> {summary.current_target}</span> : null}
        <span className="num"> {pct}%</span>
        {summary.eta_seconds != null ? <> · {etaZh(summary.eta_seconds)}</> : null}
      </>
    );
  } else if (running) {
    pillContent = <>运行中 · <span className="num">{pct}%</span></>;
  } else {
    pillContent = "管道空闲";
  }
  const live = importing || running;

  return (
    <header className="statusbar">
      <div className="statusbar-start">
        <span className="statusbar-title">{pageTitle}</span>
      </div>
      <div className="statusbar-end">
        {onUploadFiles ? (
          <>
            <input
              ref={audioInputRef}
              type="file"
              multiple
              accept={SUPPORTED_AUDIO_ACCEPT}
              className="sr-only"
              aria-label="快捷上传音视频"
              onChange={(e) => {
                const picked = e.target.files ? Array.from(e.target.files) : [];
                e.currentTarget.value = "";
                if (picked.length) void onUploadFiles(picked);
              }}
            />
            <button
              type="button"
              className="primary statusbar-upload-btn"
              disabled={uploading}
              aria-busy={uploading}
              onClick={() => audioInputRef.current?.click()}
              title="上传本地音视频（WAV/M4A/MP3/OGG/FLAC/MP4）"
            >
              {uploading ? <span className="spinner" aria-hidden /> : <Icon name="import" />}
              <span>{uploading ? "上传处理中…" : "上传音频"}</span>
            </button>
          </>
        ) : null}
        {onImportIcsFile ? (
          <>
            <input
              ref={icsInputRef}
              type="file"
              accept=".ics,text/calendar"
              className="sr-only"
              aria-label="导入 ICS 日程文件"
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.currentTarget.value = "";
                if (!file) return;
                setSyncingIcs(true);
                void Promise.resolve(onImportIcsFile(file)).finally(() => setSyncingIcs(false));
              }}
            />
            <button
              type="button"
              className="ghost statusbar-ics-btn"
              disabled={syncingIcs}
              aria-busy={syncingIcs}
              onClick={() => icsInputRef.current?.click()}
              title="导入 .ics 日历文件作为会议主题与参会人先验"
            >
              {syncingIcs ? <span className="spinner" aria-hidden /> : <Icon name="calendar" />}
              <span>{syncingIcs ? "同步中…" : "导入日程"}</span>
            </button>
          </>
        ) : null}
        <button
          type="button"
          className={live ? "statusbar-pill live" : "statusbar-pill"}
          onClick={onGoPipeline}
          title="打开管道页"
        >
          {live ? <span className="breathe-dot" aria-hidden /> : <span className="statusbar-idle-dot" aria-hidden />}
          <span className={live ? "" : "dim"}>{pillContent}</span>
        </button>
        <ThemeToggle theme={theme} onToggle={onToggleTheme} />
      </div>
    </header>
  );
}
