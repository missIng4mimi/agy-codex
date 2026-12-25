<p align="center">
  <img src="assets/logo.svg" width="84" height="84" alt="AGY Codex Logo" />
</p>

<h1 align="center">AGY Codex (v3.5.0)</h1>

<p align="center">
  Antigravity 原生插件：Codex 精细高频自动路由 · 额度重置券一键核销 · Gemini API Key 分流 · 双通道自然日/周/月统计 · Codex GUI 分步流式渲染
</p>

---

## 核心特性

- **Gemini API Key 分流与双通道周期统计（v3.5.0）**：
  - 新增 `gemini_ask` MCP 工具与零依赖 REST 客户端（`scripts/gemini_key_client.py`），支持侧栏「策略设置」配置个人 Gemini API Key / 默认模型 / Base URL，并将调用 Token 自动持久化至 `gemini_usage.jsonl`。
  - 侧栏新增顶部 **「监控 / 统计」** 页签切换，统计页独立展示 **Codex (GPT)** 与 **Gemini API Key** 两份完整统计（当日 / 当周自然周 / 当月自然月 + 本月每日明细，支持双份总览与单通道筛选）。
  - 接入 Codex 官方 `account/rateLimitResetCredit/consume` 协议，新增 `gpt_reset_quota(confirm=true)` 与侧栏醒目「使用重置券」高亮按钮。
  - 强化精细派单与全链路自动路由：新增 `run_command` 搜代码/跑测拦截、收紧直读上限为 1 与单行热修为 <=20 字。
- **内置 `huddle` 多 Agent 协作 Skill**：集成 `DevriesL/huddle` (v2.3.1) Skill 文档、默认配置及跨平台一键安装脚本（`skills/huddle/install_huddle.py`），支持在 `herdr-app` / `herdr` 中进行跨项目 Agent 对话与跨 CLI 子 Agent 调度。
- **内置 `brood` Codex 子 Agent 编排 Skill**：集成 `DevriesL/brood`（`skills/brood/`，同步至 `~/.codex/skills/brood/`），优化 Codex Ultra 模式下的 Subagent 调度，减少冗余 Fork 额度消耗并提升长会话产出质量。

- **Codex GUI 级分步实时流式渲染（v3.4.0）**：
  - `gpt_worker.py` 完整落盘每一步结构化事件（思考过程、终端命令 + 退出码 + 控制台完整输出、文件增删改、Markdown 回复气泡、网络重连状态）。
  - 侧栏「执行流」自动合并同一步骤的开始/结束态，支持思考过程折叠、暗色终端命令输出滚动、代码段一键复制与完整输出 Markdown 渲染视图。
- **三层代码级自动触发（v3.3.0）**：
  - **`PreInvocation` Hook**：只要处于工程工作区且非纯确认短语，首轮即自动注入全链路 Codex 调度信号，若已有活跃后台任务则提醒复用 `job_id`。
  - **`PreToolUse` Hook**：单轮直读源码超上限（默认 2 个）自动拦截转派 `gpt_ask`，直接修改源码文件自动拦截转派 `gpt_edit`（自动放行文档、<=40 字单行热修及额度耗尽兜底，侧栏可一键调整）。
  - **`Stop` Hook**：后台任务未完时拦截提前退出，确保每 30 秒巡检直到完成。
- **Codex-First 高频主动派单**：调研定位（`gpt_ask`）、功能实现与自测（`gpt_edit`）、独立审查（`gpt_review`）第一时间交由本机 Codex CLI 执行，鼓励多路并发与 `resume=thread_id` 多轮打磨。
- **磁盘额度缓存与定时轮询（v3.1.0）**：
  - 额度信息持久化在 `<DATA_DIR>/quota_cache.json`，打开侧栏或调用 `gpt_quota` 优先秒读缓存，**不再每次点开都重复拉取 Codex**。
  - 侧栏后台按设定间隔（默认每 **5 分钟**）静默轮询一次，也支持点击「立即拉取」或 `gpt_quota(force=true)` 手动刷新。
- **用量统计与灵活管控（v3.1.0）**：
  - 实时统计今日任务数、今日输入/输出 Token 消耗与累计任务数。
  - 支持配置软预警阈值（默认 20%）、硬熔断阈值（默认 0% 不限制，放开用）以及低额度自动降档（`xhigh → high → medium`）。
- **永不超时丢内容 + 每 30 秒巡检**：
  - 默认 `timeout=0`（活动期间永不硬杀），`idle_timeout=300`；Worker 独立运行，逐条增量落盘 `output.md` 与 `events.jsonl`。
  - `wait_seconds=30`、`check_interval=30`，配合 `schedule(DurationSeconds=30)` 与 Stop Hook 护航，直到任务完成。

## 安装

将仓库克隆到 Antigravity 全局插件目录即可（`mcp_config.json` 已通过 `PLUGIN_ROOT` 自动定位脚本）：

```bash
git clone https://github.com/missIng4mimi/agy-codex.git ~/.gemini/config/plugins/agy-codex
```

### 环境依赖

- Python 3.11+
- 已安装并登录的 Codex CLI（`codex.exe` / `codex`，支持 `CODEX_CLI_PATH` 指定路径）
- Node.js 20+（用于侧栏监控面板）

## 目录结构

```text
agy-codex/
├── plugin.json                 # 插件清单 (v3.5.0)
├── mcp_config.json             # MCP Server 配置 (PLUGIN_ROOT 可移植入口)
├── hooks.json                  # PreToolUse / PreInvocation / Stop 三层 Hook 配置
├── assets/logo.svg             # 插件矢量图标
├── rules/AGENTS.md             # Codex-First 高频主动调度与 30s 巡检规则
├── skills/
│   ├── agy-codex/SKILL.md      # 完整调度工作流与 CLI 回退指南
│   ├── brood/                  # 内置 brood Codex 子 Agent 编排提效 Skill
│   └── huddle/                 # 内置 huddle 多 Agent 协作 Skill 与一键安装脚本
├── scripts/
│   ├── gpt_job_store.py        # 磁盘状态、额度缓存、用量配置与分页输出读取
│   ├── gpt_worker.py           # 独立 Worker 与断点续跑封装
│   ├── gpt_mcp_server.py       # Stdio MCP 服务端
│   ├── gpt_pretool_hook.py     # PreToolUse 代码自动路由脚本
│   ├── gpt_preinvocation_hook.py # PreInvocation 首轮路由脚本
│   ├── gpt_stop_hook.py        # Stop Hook 守护脚本
│   └── gpt_quota.py            # 0-Token 订阅额度探针
└── sidecars/gpt_monitor/       # Antigravity 侧栏监控面板（含定时轮询与用量管控）
```

## 排障说明

- 找不到 Codex 时运行 `python scripts/gpt_worker.py --check`，或设置 `CODEX_CLI_PATH`。
- 数据默认保存在 `~/.gemini/antigravity/plugin_data/gpt-commander/`（可通过 `GPT_COMMANDER_DATA_DIR` 或 `PLUGIN_DATA` 覆盖）。请勿向任务指令中传入密码、私钥或 Token。
