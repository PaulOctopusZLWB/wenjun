// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { AsrMode, Health, McpConfigInfo, ObsidianGlossary, Settings } from "../api/types";
import { t } from "../i18n";
import { useAsyncAction } from "../hooks/useAsyncAction";
import { Icon } from "./Icon";
import { Select } from "./ui/Select";

const GLM_PRESETS = ["glm-5.1", "glm-4-flash"] as const;
const RUNNER_LABELS: Record<string, string> = {
  external_agent: "外部 Agent 协议（Antigravity / Context Pack）",
  api: "OpenAI 兼容 API（直连重构）",
  codex_cli: "Codex CLI 子进程",
};

/**
 * 模型设置 — edit the web-settable model/runtime overrides (ASR mode, preset speaker
 * count, GLM model/endpoint/thinking). Loads the effective settings, and on save PUTs
 * only the fields the user changed. Changes take effect on the next run, not immediately.
 * `GLM_API_KEY` is intentionally absent — it stays env-managed.
 */
export function SettingsPanel({ onSaved }: { onSaved?: () => void } = {}) {
  // The last-loaded server state, used to diff which fields actually changed.
  const [saved, setSaved] = useState<Settings | null>(null);
  // The working draft the form edits.
  const [draft, setDraft] = useState<Settings | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [glossary, setGlossary] = useState<ObsidianGlossary | null>(null);
  const [mcp, setMcp] = useState<McpConfigInfo | null>(null);
  const [refreshingGlossary, setRefreshingGlossary] = useState(false);
  const [mcpCopied, setMcpCopied] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [savedNotice, setSavedNotice] = useState(false);

  async function load() {
    setLoadError(null);
    try {
      const [s, h, g, m] = await Promise.all([
        api.settings(),
        api.health().catch(() => null),
        api.obsidianGlossary().catch(() => null),
        api.mcpConfig().catch(() => null),
      ]);
      setSaved(s);
      setDraft(s);
      setHealth(h);
      if (g && typeof g.vault_configured === "boolean") setGlossary(g);
      if (m && typeof m.server_name === "string") setMcp(m);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "加载失败");
    }
  }

  async function refreshGlossary() {
    setRefreshingGlossary(true);
    try {
      const g = await api.obsidianGlossary(true);
      if (g && typeof g.vault_configured === "boolean") setGlossary(g);
    } catch {
      /* ignore transient vault read errors */
    } finally {
      setRefreshingGlossary(false);
    }
  }

  async function copyMcpSnippet() {
    if (!mcp) return;
    try {
      await navigator.clipboard.writeText(JSON.stringify(mcp.snippet, null, 2));
      setMcpCopied(true);
      window.setTimeout(() => setMcpCopied(false), 1800);
    } catch {
      /* ignore clipboard restrictions */
    }
  }

  useEffect(() => {
    void load();
  }, []);

  const save = useAsyncAction(async () => {
    if (!draft || !saved) return;
    setSaveError(null);
    setSavedNotice(false);
    // Only send the fields that differ from the last-loaded server state.
    const patch: Partial<Settings> = {};
    if (draft.asr_mode !== saved.asr_mode) patch.asr_mode = draft.asr_mode;
    if (draft.asr_preset_spk_num !== saved.asr_preset_spk_num) patch.asr_preset_spk_num = draft.asr_preset_spk_num;
    if (draft.glm_model !== saved.glm_model) patch.glm_model = draft.glm_model;
    if (draft.glm_base_url !== saved.glm_base_url) patch.glm_base_url = draft.glm_base_url;
    if (draft.glm_thinking !== saved.glm_thinking) patch.glm_thinking = draft.glm_thinking;
    try {
      const next = await api.updateSettings(patch);
      setSaved(next);
      setDraft(next);
      setSavedNotice(true);
      onSaved?.();
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "保存失败");
    }
  });

  if (loadError) {
    return (
      <section className="settings-panel card">
        <div className="section-title">{t.settings.title}</div>
        <p className="muted" role="alert">{loadError}</p>
      </section>
    );
  }
  if (!draft) {
    return (
      <section className="settings-panel card">
        <div className="section-title">{t.settings.title}</div>
        <p className="muted">…</p>
      </section>
    );
  }

  return (
    <section className="settings-panel card">
      <div className="section-title">{t.settings.title}</div>

      <div className="settings-grid">
        <fieldset className="settings-group">
          <legend>识别 (ASR)</legend>
          <div className="settings-field">
            <span>{t.settings.asrMode}</span>
            <Select
              ariaLabel={t.settings.asrMode}
              value={draft.asr_mode}
              disabled={save.pending}
              options={[
                { value: "chunk", label: t.settings.asrChunk },
                { value: "diarize", label: t.settings.asrDiarize },
              ]}
              onChange={(v) => setDraft({ ...draft, asr_mode: v as AsrMode })}
            />
          </div>
          <div className="settings-field">
            <span>{t.settings.presetSpkNum}</span>
            <input
              type="number"
              min={1}
              aria-label={t.settings.presetSpkNum}
              placeholder={t.settings.presetSpkNumAuto}
              value={draft.asr_preset_spk_num ?? ""}
              disabled={save.pending}
              onChange={(e) => {
                const v = e.target.value.trim();
                setDraft({ ...draft, asr_preset_spk_num: v === "" ? null : Number(v) });
              }}
            />
          </div>
        </fieldset>

        <fieldset className="settings-group">
          <legend>大模型 (GLM)</legend>
          <div className="settings-field">
            <span>{t.settings.glmModel}</span>
            <input
              type="text"
              list="glm-model-presets"
              aria-label={t.settings.glmModel}
              value={draft.glm_model}
              disabled={save.pending}
              onChange={(e) => setDraft({ ...draft, glm_model: e.target.value })}
            />
            <datalist id="glm-model-presets">
              {GLM_PRESETS.map((m) => (
                <option key={m} value={m} />
              ))}
            </datalist>
          </div>
          <div className="settings-field">
            <span>{t.settings.glmBaseUrl}</span>
            <input
              type="text"
              aria-label={t.settings.glmBaseUrl}
              value={draft.glm_base_url}
              disabled={save.pending}
              onChange={(e) => setDraft({ ...draft, glm_base_url: e.target.value })}
            />
          </div>
          <label className="settings-field settings-check">
            <input
              type="checkbox"
              aria-label={t.settings.glmThinking}
              checked={draft.glm_thinking}
              disabled={save.pending}
              onChange={(e) => setDraft({ ...draft, glm_thinking: e.target.checked })}
            />
            <span>{t.settings.glmThinking}</span>
          </label>
        </fieldset>
      </div>

      <div className="settings-actions">
        <button className="primary" onClick={() => void save.run()} disabled={save.pending} aria-busy={save.pending}>
          {save.pending ? <span className="spinner" aria-hidden /> : <Icon name="check_circle" />}
          {save.pending ? t.settings.saving : t.settings.save}
        </button>
        <span className="muted settings-hint">{t.settings.nextRunHint}</span>
        {savedNotice ? <span className="ok" role="status">✓ 已保存</span> : null}
        {saveError ? <span className="err" role="alert">{saveError}</span> : null}
      </div>

      {health?.knowledge_runner ? (
        <div className="settings-runtime" aria-label="运行引擎配置">
          <div className="settings-runtime-head">运行引擎状态（只读 · config/local.toml）</div>
          <div className="settings-runtime-grid">
            <div>
              <small>知识重构引擎</small>
              <strong>{RUNNER_LABELS[health.knowledge_runner] || health.knowledge_runner}</strong>
            </div>
            <div>
              <small>声学情绪提取</small>
              <strong>{health.enable_emotion_extraction ? "已开启 (emotion2vec)" : "按需关闭（声纹加速 2×）"}</strong>
            </div>
            {health.knowledge_vault ? (
              <div className="settings-runtime-wide">
                <small>知识沉淀库（Knowledge Vault）</small>
                <code className="num">{health.knowledge_vault}</code>
              </div>
            ) : null}
            {health.data_dir ? (
              <div className="settings-runtime-wide">
                <small>本地节点数据目录</small>
                <code className="num">{health.data_dir}</code>
              </div>
            ) : null}
          </div>
        </div>
      ) : null}

      {glossary?.vault_configured ? (
        <div className="settings-bridge" aria-label="Obsidian 领域词库反哺">
          <div className="settings-bridge-head">
            <div>
              <span className="settings-bridge-kicker num">OBSIDIAN GLOSSARY FEEDBACK · 知识库领域反哺</span>
              <h3>{glossary.vault_name || "Knowledge Vault"} 实时领域词典</h3>
            </div>
            <button
              type="button"
              className="ghost ghost-sm"
              disabled={refreshingGlossary}
              onClick={() => void refreshGlossary()}
            >
              {refreshingGlossary ? "扫描中…" : "刷新词库"}
            </button>
          </div>
          <div className="settings-bridge-metrics">
            <span>
              <b className="num">{glossary.topic_hubs.length}</b>
              <small>主题入口</small>
            </span>
            <span>
              <b className="num">{glossary.person_cards.length}</b>
              <small>人物模型卡</small>
            </span>
            <span>
              <b className="num">{glossary.hotwords.length}</b>
              <small>专有领域热词</small>
            </span>
            <span>
              <b className="num">{Object.keys(glossary.asr_confusion_hints || {}).length}</b>
              <small>ASR 纠错映射</small>
            </span>
          </div>
          {glossary.topic_hubs.length > 0 ? (
            <div className="settings-bridge-chips" aria-label="主题入口列表">
              {glossary.topic_hubs.map((hub) => (
                <a
                  key={hub.relative_path}
                  className="obsidian-chip is-hub"
                  href={hub.obsidian_uri}
                  title={hub.description || hub.relative_path}
                >
                  ◈ {hub.name} ↗
                </a>
              ))}
            </div>
          ) : null}
          {glossary.hotwords.length > 0 ? (
            <div className="settings-bridge-hotwords">
              <small className="dim">自动注入 AI 上下文包的专有词汇：</small>
              <p className="num">{glossary.hotwords.slice(0, 28).join(" · ")}</p>
            </div>
          ) : null}
        </div>
      ) : null}

      {mcp?.server_name ? (
        <div className="settings-bridge" aria-label="本地 MCP Server 接入指南">
          <div className="settings-bridge-head">
            <div>
              <span className="settings-bridge-kicker num">
                LOCAL MCP SERVER · {mcp.protocol_version} · {mcp.tool_count} TOOLS
              </span>
              <h3>AI Agent 原生桥接（{mcp.server_name}）</h3>
            </div>
            <button
              type="button"
              className={`ghost ghost-sm${mcpCopied ? " is-active" : ""}`}
              onClick={() => void copyMcpSnippet()}
            >
              {mcpCopied ? "✓ 已复制配置" : "复制 MCP 配置"}
            </button>
          </div>
          <p className="dim settings-bridge-desc">
            零外部依赖本地 stdio MCP Server，让 Antigravity / Claude Code / Codex 直接检索原声、生成带{" "}
            <code>#play=</code> 锚点的会议上下文包，并经由人机签字台安全沉淀到 Obsidian。
          </p>
          <pre className="settings-mcp-code">
            <code>{JSON.stringify(mcp.snippet, null, 2)}</code>
          </pre>
        </div>
      ) : null}

      <div className="settings-runtime" aria-label="许可与非商用声明">
        <div className="settings-runtime-head">
          {health?.product || "闻君 (WenJun)"} · {health?.license || "PolyForm-Noncommercial-1.0.0"}
        </div>
        <p className="dim settings-bridge-desc">
          源码可用 · 仅限个人自用、学术研究及非营利用途免费使用；企业部署、商业托管（SaaS）或商业集成须另行获得书面商业授权（详见仓库{" "}
          <code>LICENSE</code> 与 <code>COMMERCIAL_LICENSE.md</code>）。
        </p>
      </div>
    </section>
  );
}
