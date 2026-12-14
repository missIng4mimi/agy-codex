<p align="center">
  <img src="assets/logo.svg" width="84" height="84" alt="AGY Codex Logo" />
</p>

<h1 align="center">AGY Codex (v3.0.0)</h1>

<p align="center">
  Antigravity 原生插件：Codex-First 工程调度 · 每 30 秒巡检进度 · 零超时磁盘持久化 · Stop Hook 护航 · 实时侧栏监控面板
</p>

---

## 核心特性

- **Codex-First 分工**：调研定位（`gpt_ask`）、功能实现与自测（`gpt_edit`）、独立审查（`gpt_review`）交由本机 Codex CLI 执行，Gemini 负责澄清、编排与最终验收。
- **永不超时丢内容**：
  - 默认 `timeout=0`（只要 GPT 仍在持续活动就永不硬杀），`idle_timeout=300`（连续 5 分钟无输出才判定卡死）。
  - Worker 以独立进程运行，MCP 重启或断线后后台任务继续执行。
  - 每条完整回复实时写入 `<DATA_DIR>/jobs/<job_id>/output.md`，事件流落盘到 `events.jsonl`，支持 `gpt_job_output` 分页读取与 `resume=thread_id` 无缝续跑。
- **每 30 秒巡检直至完成**：
  - `wait_seconds=30`、`check_interval=30`，短轮询或通过 `schedule(DurationSeconds=30, ...)` 定时唤醒，直到任务进入终态。
  - **Stop Hook 防提前结束**：同工作区仍有活跃 Worker 且尚未安排定时唤醒时，自动拦截提前结束并提示继续巡检。
- **AGY Codex 侧栏实时监控面板**：
  - 自动适配 Antigravity 明暗主题，每 3 秒刷新任务队列与事件流，每 30 秒探测 5 小时 / 7 天订阅额度，支持一键停止、复制 `thread_id` 与完整输出。

## 安装

将仓库克隆到 Antigravity 全局插件目录即可（`mcp_config.json` 已通过 `PLUGIN_ROOT` 自动定位脚本）：

```bash
git clone https://github.com/yoursmistery-ui/agy-codex.git ~/.gemini/config/plugins/agy-codex
```

### 环境依赖

- Python 3.11+
- 已安装并登录的 Codex CLI（`codex.exe` / `codex`，支持 `CODEX_CLI_PATH` 指定路径）
- Node.js 20+（用于侧栏监控面板）

## 目录结构

```text
agy-codex/
├── plugin.json                 # 插件清单 (v3.0.0)
├── mcp_config.json             # MCP Server 配置 (PLUGIN_ROOT 可移植入口)
├── hooks.json                  # Stop Hook 护航配置
├── assets/logo.svg             # 插件矢量图标
├── rules/AGENTS.md             # Codex-First 与 30s 巡检全局规则
├── skills/agy-codex/SKILL.md   # 完整调度工作流与 CLI 回退指南
├── scripts/
│   ├── gpt_job_store.py        # 原子磁盘状态、PID 存活检测、分页输出读取
│   ├── gpt_worker.py           # 独立 Worker 与断点续跑封装
│   ├── gpt_mcp_server.py       # Stdio MCP 服务端
│   ├── gpt_stop_hook.py        # Stop Hook 守护脚本
│   └── gpt_quota.py            # 0-Token 订阅额度探针
└── sidecars/gpt_monitor/       # Antigravity 侧栏监控面板
```

## 排障说明

- 找不到 Codex 时运行 `python scripts/gpt_worker.py --check`，或设置 `CODEX_CLI_PATH`。
- 额度显示「缓存」时检查本机 Codex 登录状态（`~/.codex/auth.json`）及网络代理。
- 数据默认保存在 `~/.gemini/antigravity/plugin_data/gpt-commander/jobs/`（可通过 `GPT_COMMANDER_DATA_DIR` 或 `PLUGIN_DATA` 覆盖）。请勿向任务指令中传入密码、私钥或 Token。
