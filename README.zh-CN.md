# 闻君 · WenJun

> **「此时相望不相闻，愿逐月华流照君。」** —— 张若虚《春江花月夜》
>
> 本地优先的个人语音上下文与声纹记忆节点：本地转写与声纹识人、`#play=` 原声锚点溯源、零依赖原生 MCP Server、以及带 Diff/Lint 人工签字门禁的 Obsidian 知识沉淀。

[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/License-PolyForm--Noncommercial--1.0.0-blue.svg)](LICENSE)
[![Commercial License](https://img.shields.io/badge/Commercial%20Use-Separate%20License%20Required-orange.svg)](COMMERCIAL_LICENSE.md)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)

[English](README.md) | 简体中文

---

## 核心特性

- **100% 本地音频与声纹隐私**：原始录音、VAD 切分、ASR 转写、192 维 CAM++ 声纹向量、情绪特征与 SQLite 数据库全部留在本地；可选 LLM 接口仅接收剥离路径后的纯文本。
- **持续演进的声纹识人与主动学习**：通过 UMAP 2D 声纹图谱、匿名声源聚类和 **2 分钟高杠杆校准队列**，人工确认 1 个声源即可批量解锁多场会话归属，并记录人物 SCD Type 2 角色履历。
- **`#play=seg_xxx` 音频锚点溯源**：会议上下文包、FTS5 全文检索结果与 Obsidian 笔记中的关键引文均附带可点击锚点，一键跳转并回放对应原声片段。
- **零依赖原生 MCP Server（`wenjun-mcp`）**：内置标准 JSON-RPC 2.0 stdio MCP 服务（14 个工具），可直接接入 Claude Code、Cursor、Antigravity、Codex 等 AI Agent。
- **人机签字门禁写入 Obsidian**：AI Agent 仅提交结构化写入提案，系统在隔离临时目录生成统一 Diff 并可选运行知识库自带 `tools/vault_lint.py` 预检，经人工在 Web 控制台点击签字后才原子落盘。
- **Ed25519 签名记忆链**：人工确认的个人记忆卡片由本地 `0600` 权限 Ed25519 私钥签名并形成可验证哈希链。

---

## 开源协议与禁止商用边界

**闻君（WenJun）** 采用 **源码可用（Source-Available）+ 商业双授权** 模式：

- **非商用免费协议**：[PolyForm Noncommercial License 1.0.0](LICENSE)（`PolyForm-Noncommercial-1.0.0`）
  - **允许**：个人日常录音整理与个人知识库使用、学术研究、学习修改、非营利组织内部非商用使用。
  - **禁止**：任何盈利性公司/企业内部生产部署、对外提供商业托管服务（SaaS/API）、捆绑商业软硬件（OEM）销售、商业白标或付费交付集成。
- **商业授权**：上述商业场景须先获取书面商业授权，详见 [COMMERCIAL_LICENSE.md](COMMERCIAL_LICENSE.md)。
- **第三方依赖声明**：所有引入的第三方库与预训练模型权重均保持其各自原协议（MIT / BSD / Apache-2.0 / MPL-2.0 / LGPL-2.1），不受本项目非商用条款覆盖；详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

> 关于 FFmpeg：处理 `.m4a` 等非 WAV 音频时，系统优先调用宿主机安装的 `ffmpeg`（`brew install ffmpeg` 或 `apt install ffmpeg`）。由于 `imageio-ffmpeg` 内嵌 GPL 编译版 `ffmpeg`，本项目已将其移出默认依赖，仅作为可选 extra（`--extra ffmpeg-bundled`）保留。

---

## 环境要求

- macOS 或 Linux（核心 CLI 与 Web 控制台跨平台；`launchd` 定时服务与 `macos/ZhiJiStatus` 菜单栏伴侣仅面向 macOS）
- Python **3.11+** 与 [uv](https://docs.astral.sh/uv/)
- Node.js **18+**（构建 Web 控制台时需要）
- 推荐安装系统 `ffmpeg`（用于导入 `.m4a` 等非 WAV 音频）
- 可选：`uv sync --extra funasr`（启用本地真实中文/多语种 ASR、声纹与情绪推理）

---

## 1 分钟零硬件离线体验（Demo）

无需录音笔、无需 API Key，一条命令自动生成演示 WAV、数据库、配置文件与示例 Obsidian Vault：

```bash
# 1. 克隆并安装基础依赖
git clone https://github.com/PaulOctopusZLWB/wenjun.git
cd wenjun
uv sync

# 2. 查看版本与许可声明
uv run wenjun version
uv run wenjun license

# 3. 运行内置离线 Demo 流水线
uv run wenjun demo

# 4. 启动本地 Web 控制台（http://127.0.0.1:8765/app/）
./scripts/start-web.sh .tmp/wenjun-demo/demo.toml
```

---

## 本地真实部署（FunASR + CAM++ 声纹分离）

```bash
# 1. 安装本地 FunASR 推理运行时（torch / torchaudio / modelscope）
uv sync --extra funasr

# 2. 复制并编辑本地配置
cp config/local.example.toml config/local.toml
# 按需配置：
#   [paths].obsidian_vault      -> 专用个人流水库（勿指向手工维护的主知识库）
#   [obsidian].protected_vaults -> 写入保护清单，防止误写入重要知识库
#   [knowledge].vault           -> 只读领域词典反哺 + 人工签字沉淀的目标 Obsidian 库
#   [knowledge].topic_dirs      -> 需要提取领域热词的主题目录名
#   [asr]                       -> backend = "funasr_server", mode = "diarize"

# 3. 初始化工作区与健康检查
uv run wenjun init --data-dir data --obsidian-vault ~/Documents/WenJun/PersonalContext
uv run wenjun doctor --config config/local.toml

# 4. 启动 Web 控制台（仅监听 127.0.0.1）
./scripts/start-web.sh config/local.toml
```

> CLI 同时提供 `wenjun` 与 `pcn`（兼容别名），以及 `wenjun-mcp` 与 `pcn-mcp`。

---

## 接入 AI Agent（本地 MCP Server）

在 Web 控制台「设置 → 本地 MCP Server」可直接一键复制配置，也可手动填入 Claude Code / Cursor / Antigravity / Codex 的 MCP 配置文件：

```json
{
  "mcpServers": {
    "wenjun-context": {
      "command": "/绝对路径/wenjun/.venv/bin/python",
      "args": [
        "-m",
        "personal_context_node.mcp_server",
        "--config",
        "/绝对路径/wenjun/config/local.toml"
      ]
    }
  }
}
```

---

## Docker 远程自托管部署

```bash
mkdir -p runtime/{input,data,obsidian,archive}
docker compose up -d --build
curl --fail http://127.0.0.1:8765/api/health
```

`compose.yaml` 默认仅绑定宿主机 `127.0.0.1:8765`（当前无内置 HTTP 登录认证，**请勿直接暴露到公网 `0.0.0.0`**），远程请通过 SSH 隧道（`ssh -N -L 8765:127.0.0.1:8765 user@server`）或 Tailscale 访问。

启用真实 FunASR 镜像构建与诊断：

```bash
PCN_INSTALL_FUNASR=true docker compose build personal-context-node
PCN_INSTALL_FUNASR=true docker compose run --rm personal-context-node doctor --config config/funasr.example.toml
```

---

## 开发、测试与贡献

```bash
# 后端全量测试（含协议、SPDX 头与脱敏回归门禁）
uv run pytest -q

# 前端测试与构建
cd web && npm ci && npm test && npm run build
```

提交 PR 前请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md)、[CLA.md](CLA.md) 与 [SECURITY.md](SECURITY.md)。
