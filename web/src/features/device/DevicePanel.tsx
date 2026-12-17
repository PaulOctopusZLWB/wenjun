// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useEffect, useState } from "react";
import { api } from "../../api/client";
import type { AutoIngestStatus, ImportSource } from "../../api/types";
import { t } from "../../i18n";
import { useAsyncAction } from "../../hooks/useAsyncAction";
import { AudioUploadDropzone } from "../../components/AudioUploadDropzone";
import { Icon } from "../../components/Icon";

function DeviceCard({ source, onImport }: { source: ImportSource; onImport: (rootPath: string) => Promise<unknown> | void }) {
  const imp = useAsyncAction(async (root: string) => { await onImport(root); });
  const isDevice = source.kind === "device";
  const blocked = !!source.access_status && source.access_status !== "ok";
  return (
    <div className={`device-card ${source.kind}${blocked ? " is-blocked" : ""}`}>
      <span className={`dev-head ${isDevice ? "live" : "dim"}`}>
        <Icon name={isDevice ? "device" : "person"} />
        {isDevice ? t.device.detected : t.device.known}
      </span>
      <strong>{source.label}</strong>
      <code className="path">{source.root_path}</code>
      {blocked ? (
        <div className="device-access-warn" role="status">
          <strong>等待 macOS 可移动宗卷权限</strong>
          {source.access_hint ? <small>{source.access_hint}</small> : null}
        </div>
      ) : (
        <span className="num dim">{source.audio_count} {t.device.newAudio}</span>
      )}
      <button
        className="primary"
        onClick={() => void imp.run(source.root_path)}
        disabled={imp.pending || blocked}
        aria-busy={imp.pending}
      >
        {imp.pending ? <span className="spinner" aria-hidden /> : <Icon name="import" />}
        {imp.pending ? "正在导入…" : blocked ? "授权后自动导入" : t.device.import}
      </button>
    </div>
  );
}

export function DevicePanel({
  sources,
  onImport,
  onRefresh
}: {
  sources: ImportSource[];
  onImport: (rootPath: string) => Promise<unknown> | void;
  onRefresh: () => void;
}) {
  const [autoState, setAutoState] = useState<AutoIngestStatus | null>(null);
  const [toggling, setToggling] = useState(false);

  useEffect(() => {
    let alive = true;
    void api
      .autoIngestStatus()
      .then((res) => {
        if (alive && res && typeof res.enabled === "boolean") setAutoState(res);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [sources]);

  const toggleAuto = async () => {
    if (!autoState || toggling) return;
    setToggling(true);
    try {
      setAutoState(await api.setAutoIngest(!autoState.enabled));
    } catch {
      /* ignore */
    } finally {
      setToggling(false);
    }
  };

  return (
    <section className="device-panel">
      <div className="section-title">
        <Icon name="device" /> {t.nav.device}
        <button className="icon-btn ghost" aria-label={t.device.refresh} title={t.device.refresh} onClick={onRefresh}>
          <Icon name="refresh" />
        </button>
      </div>
      <AudioUploadDropzone
        compact
        onUploaded={() => {
          onRefresh();
        }}
      />
      {autoState ? (
        <div className={`device-auto-banner${autoState.enabled ? " is-on" : ""}`}>
          <div className="device-auto-head">
            <span>
              <strong>插麦自动处理</strong>
              <small className="dim">
                {autoState.enabled
                  ? autoState.phase === "idle"
                    ? "已开启 · 接入 Mic 自动导入转写，仅新声源提醒"
                    : "正在自动处理新录音…"
                  : "已暂停 · 需手动点击导入"}
              </small>
            </span>
            <button
              type="button"
              className={`ghost ghost-sm${autoState.enabled ? " is-active" : ""}`}
              disabled={toggling}
              onClick={() => void toggleAuto()}
            >
              {autoState.enabled ? "已开启" : "已关闭"}
            </button>
          </div>
          {autoState.last_run ? (
            <div className="device-auto-last num">
              {autoState.last_run.needs_human_attention
                ? `待辨识：新增 ${autoState.last_run.new_unknown_voices} 组新声音（${autoState.last_run.new_unattributed_segments} 段）`
                : `上次自动完成：导入 ${autoState.last_run.imported_files} 份，无需人工介入`}
            </div>
          ) : null}
        </div>
      ) : null}
      {sources.length === 0 ? (
        <div className="empty">
          <Icon name="device" className="empty-icon" />
          <p>{t.device.none}</p>
        </div>
      ) : null}
      {sources.map((s) => (
        <DeviceCard key={s.device_id} source={s} onImport={onImport} />
      ))}
    </section>
  );
}
