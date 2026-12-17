# <img src="docs/assets/wenjun-icon.svg" width="44" height="44" align="absmiddle" alt="闻君图标" /> 闻君 · WenJun

> **「此时相望不相闻，愿逐月华流照君。」** —— 张若虚《春江花月夜》
>
> 本地优先的个人音频上下文与声纹记忆工作台：网页多格式拖拽入库、FunASR / faster-whisper / mlx-whisper 多引擎本地转写、CAM++ 声纹星图与主动校准、通用 `.ics`/CalDAV 日程先验、`#play=` 原声锚点溯源、零依赖原生 MCP Server，以及带 Diff/Lint 人工签字门禁的 Obsidian 知识沉淀。

[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/License-PolyForm--Noncommercial--1.0.0-blue.svg)](LICENSE)
[![Commercial License](https://img.shields.io/badge/Commercial%20Use-Separate%20License%20Required-orange.svg)](COMMERCIAL_LICENSE.md)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)

[English](README.md) | 简体中文 | [高清页面宣传片 (MP4)](docs/assets/wenjun-promo.mp4) | [独立交互宣传页](docs/showcase.html)

<p align="center">
  <img src="docs/assets/wenjun-demo.gif" alt="闻君高效商务工作台核心交互流程演示" width="100%" />
</p>

> 完整 37 秒 1440×810 高清页面宣传片：**[docs/assets/wenjun-promo.mp4](docs/assets/wenjun-promo.mp4)** · 直接用浏览器打开 **[docs/showcase.html](docs/showcase.html)** 可体验章节跳转播放与深/亮双商务主题对比。

---

## 界面预览

| 纸墨档案编辑风（默认 · 宣纸暖白 · 朱砂方印 · 松烟青绿） | 徽墨夜读暗色（无蓝紫偏色纯炭黑） |
| --- | --- |
| ![收件箱纸墨主题](docs/assets/inbox-light.png) | ![收件箱徽墨暗色](docs/assets/inbox-dark.png) |

| CAM++ 192D 声纹星图与出席身份闸机 | Obsidian 人机共治 Diff 人工签字台 |
| --- | --- |
| ![声纹云图](docs/assets/voiceprint-map.png) | ![Obsidian 签字门禁](docs/assets/obsidian-gate.png) |

<details>
<summary>查看 14 工具原生 MCP Server 配置与知识库实时领域词典反哺</summary>

![MCP 与领域词典设置页](docs/assets/mcp-settings.png)

</details>

---

## 核心特性

- **100% 本地音频与声纹隐私**：原始录音、VAD 切分、ASR 转写、192 维 CAM++ 声纹向量、情绪特征与 SQLite 数据库全部留在本地；可选 LLM 接口仅接收剥离路径后的纯文本。
- **零硬件网页拖拽上传（11 种音视频格式）**：不再绑定专用麦克风硬件，支持 `.wav` / `.m4a` / `.mp3` / `.ogg` / `.opus` / `.flac` / `.webm` / `.mp4` / `.mov` / `.aac` 全窗口拖拽或顶栏一键上传，后端按 1 MiB 分片流式落盘并经 `ffmpeg` 自动标准化为 16 kHz 单声道。
- **多引擎本地转写（中英日多语种）**：同一 `ASRPort` 下同时支持 **FunASR**（中文高精度 + CAM++ 声纹分离）、**`faster-whisper`**（Linux / CUDA / CPU 多语种）与 **`mlx-whisper`**（Apple Silicon 原生加速）。
- **通用 `.ics` / CalDAV 日历先验**：零外部依赖标准 RFC 5545 解析器，兼容 Google Calendar、Apple Calendar、Outlook、Nextcloud 等日历导出与订阅源，支持顶栏一键「导入日程」或 `wenjun priors sync-ics`，摆脱专有办公软件绑定。
- **持续演进的声纹识人与主动学习**：通过 UMAP 2D 声纹图谱、匿名声源聚类和 **2 分钟高杠杆校准队列**，人工确认 1 个声源即可批量解锁多场会话归属，并记录人物 SCD Type 2 角色履历。
- **`#play=seg_xxx` 音频锚点溯源**：会议上下文包、FTS5 全文检索结果与 Obsidian 笔记中的关键引文均附带可点击锚点，一键跳转并回放对应原声片段。
- **零依赖原生 MCP Server（`wenjun-mcp`）**：内置标准 JSON-RPC 2.0 stdio MCP 服务（14 个工具），可直接接入 Claude Code、Cursor、Antigravity、Codex 等 AI Agent。
- **人机签字门禁写入 Obsidian**：AI Agent 仅提交结构化写入提案，系统在隔离临时目录生成统一 Diff 并可选运行知识库自带 `tools/vault_lint.py` 预检，经人工在 Web 控制台点击签字后才原子落盘。
- **纸墨档案编辑工作台**：默认宣纸暖白、宋体标题与朱砂/松烟青绿克制配色，支持一键切换无蓝紫偏色的「徽墨夜读」暗色；所有上传、同步、复制与主题切换操作均提供明确即时反馈。

---

## 开源协议与禁止商用边界

**闻君（WenJun）** 采用 **源码可用（Source-Available）+ 商业双授权** 模式：

- **非商用免费协议**：[PolyForm Noncommercial License 1.0.0](LICENSE)（`PolyForm-Noncommercial-1.0.0`）
  - **允许**：个人日常录音整理与个人知识库使用、学术研究、学习修改、非营利组织内部非商用使用。
  - **禁止**：任何盈利性公司/企业内部生产部署、对外提供商业托管服务（SaaS/API）、捆绑商业软硬件（OEM）销售、商业白标或付费交付集成。
- **商业授权**：上述商业场景须先获取书面商业授权，详见 [COMMERCIAL_LICENSE.md](COMMERCIAL_LICENSE.md)。
- **第三方依赖声明**：所有引入的第三方库与预训练模型权重均保持其各自原协议（MIT / BSD / Apache-2.0 / MPL-2.0 / LGPL-2.1），不受本项目非商用条款覆盖；详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

> 关于 FFmpeg：处理 `.m4a` / `.mp3` / `.mp4` 等非 WAV 音视频时，系统优先调用宿主机安装的 `ffmpeg`（`brew install ffmpeg` 或 `apt install ffmpeg`）。由于 `imageio-ffmpeg` 内嵌 GPL 编译版 `ffmpeg`，本项目已将其移出默认依赖，仅作为可选 extra（`--extra ffmpeg-bundled`）保留。

---

## 环境要求

- macOS 或 Linux（核心 CLI 与 Web 控制台跨平台；`launchd` 定时服务与 `macos/ZhiJiStatus` 菜单栏伴侣仅面向 macOS）
- Python **3.11+** 与 [uv](https://docs.astral.sh/uv/)
- Node.js **18+**（构建 Web 控制台时需要）
- 推荐安装系统 `ffmpeg`（用于自动转码 `.mp3` / `.m4a` / `.ogg` / `.mp4` 等格式）
- 可选本地引擎：`--extra funasr`（中文 + 声纹分离）、`--extra whisper`（`faster-whisper`）或 `--extra mlx-whisper`（Apple Silicon）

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

## 本地真实部署（多引擎 ASR 与通用日历先验）

### 方案 A：FunASR + CAM++ 声纹分离（中文会议推荐）

```bash
uv sync --extra funasr
cp config/local.example.toml config/local.toml
uv run wenjun init --data-dir data --obsidian-vault ~/Documents/WenJun/PersonalContext
uv run wenjun doctor --config config/local.toml
./scripts/start-web.sh config/local.toml
```

### 方案 B：多语种 Whisper（`faster-whisper` / Apple Silicon `mlx-whisper`）

```bash
# Linux / CUDA / CPU：
uv sync --extra whisper
# 或 Apple Silicon macOS（原生 MLX 加速）：
uv sync --extra mlx-whisper

cp config/whisper.example.toml config/local.toml
# 在 config/local.toml 中选择 backend = "faster_whisper" / "mlx_whisper" / "whisper"
./scripts/start-web.sh config/local.toml
```

### 导入通用 `.ics` / CalDAV 日历先验

可直接在 Web 控制台顶栏点击「**导入日程**」上传任意 `.ics` 文件，或使用 CLI / `[priors]` 配置定期同步：

```bash
uv run wenjun priors sync-ics --config config/local.toml --path ~/Downloads/calendar.ics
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
# 后端全量测试（含网页上传、Whisper、ICS 日历、协议、SPDX 头与脱敏回归门禁）
uv run pytest -q

# 前端测试与构建
cd web && npm ci && npm test && npm run build
```

提交 PR 前请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md)、[CLA.md](CLA.md) 与 [SECURITY.md](SECURITY.md)。
