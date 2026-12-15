---
name: agy-codex
description: 使用 AGY Codex MCP 或本机 Codex CLI 高频主动完成代码库调研、设计、开发、自测、审查、后台进度巡检、用量管控与中断恢复。适用于所有工程与 GPT/Codex 任务。
---

# AGY Codex v3.5.0

## Codex-First 高频主动派单（不要拘束）

工程执行目标 80%–90%+ 交给 Codex，**只要能交给 GPT 的工程活就果断派单，不要拘束**：
- **不要省额度**：不要因为担心额度而跳过 Codex；默认 `hard_stop_percent=0` 放开使用，只有在 `allowed==false` 或用户显式设了熔断阈值且低于阈值时才拦截。
- **主动多路并发 & 连续打磨**：调研/方案/实现/测试拆分时直接用 `wait_seconds=0` 并发派多路；需要多轮深化或返工直接传 `resume=thread_id` 原地续聊；实质性改动（>1 文件或 >30 行）完成后主动补一次 `gpt_review`。
- Gemini 只做澄清、拆单编排、UI/浏览器联调、核对 `git diff --stat` 与测试摘要并汇报，不要抢着批量 `read_file` 或手写业务代码（仅 1 行拼写热修或 Codex 不可用时兜底）。

默认 `model` 与 `effort` 可在侧栏「策略设置」配置（初始默认 `default_model="gpt-6-astra"`、`default_effort="low"`、`quota_guard=0`）。调用时省略或传 `"default"` 即采用配置默认档；复杂改造、疑难排障或深度审查时 AGY 仍可自行上调 `effort` 为 `medium` / `high` / `xhigh`。禁传密钥和 Token，未授权不得 SSH 或改生产库。

| 工具 | 用法 |
|---|---|
| `gpt_ask(cwd, prompt)` | 只读调研、调用链分析、方案对比、故障定位 |
| `gpt_edit(cwd, prompt)` | 完整模块实现、重构、补单测并自行跑通构建/测试（同仓并发设 `worktree=true`） |
| `gpt_review(cwd)` | 独立只读审查（默认未提交变更，可指定 `base` / `commit` / `prompt`） |
| `gpt_quota(force?)` | 查 5h/7d 剩余额度与重置券数量（默认读磁盘缓存，仅 `force=true` 时即时探测） |
| `gpt_reset_quota(confirm?)` | 核销 1 张 Codex 额度重置券（Banked Reset），必须经用户确认并传 `confirm=true` |
| `gemini_ask(prompt, files?, model?)` | 通过个人 Gemini API Key 直连调用，分流长文档/大文件分析并自动累计用量 |
| `gpt_models()` | 检查本机 Codex CLI、登录态与可用模型 |

## 精细派单与三层代码级自动路由（v3.5.0 Hooks）

- **控制任务颗粒度**：每次派单聚焦单一明确目标，写清范围边界与验收标准；复杂大需求先拆成多个小而精的子任务，再并发（`wait_seconds=0`）或分阶段（`resume=thread_id`）推进。
- 插件通过 [hooks.json](../../hooks.json) 在代码层自动触发：
  1. **`PreInvocation`（`gpt_preinvocation_hook.py`）**：每轮首步自动注入强力 Codex 路由信号与精细派单提醒（有活跃任务时提示复用 `job_id`）。
  2. **`PreToolUse`（`gpt_pretool_hook.py`）**：拦截源码直接改写（仅放行 <=20 字单行拼写热修）、超 1 个源码文件直读（转派 `gpt_ask`），以及通过 `run_command` 搜代码/跑测试/构建（转派 `gpt_ask`/`gpt_edit`）；自动放行文档、内部目录与额度耗尽兜底。
  3. **`Stop`（`gpt_stop_hook.py`）**：工作区仍有活跃后台任务且未设置 `schedule` 时拦截提前结束并提醒继续巡检。

## 额度缓存与用量管控（v3.1.0+）

- **不反复拉取**：侧栏面板与 `gpt_quota` 默认读取 `<DATA_DIR>/quota_cache.json` 磁盘缓存；侧栏仅按设定的定时间隔（默认 **5 分钟**）在后台静默轮询一次，每次打开面板秒开缓存、不重复调用 Codex。
- **用量统计与策略控制**：侧栏「用量统计与管控」展示今日任务数、今日输入/输出 Token 与累计任务数，可在面板内直接调整：
  - `quota_poll_interval_s`（定时拉取周期：2~30 分钟）
  - `soft_warn_percent`（低额度软预警，默认 20%，仅提示不拦截）
  - `hard_stop_percent`（硬熔断，默认 0% 不限制）
  - `auto_downgrade_effort`（低额度时将 `xhigh`/`high` 温和降一档）

## 每 30 秒巡检进度直至完成

三个执行工具默认 `timeout=0`（活动期间永不超时）、`idle_timeout=300`、`wait_seconds=30`、`check_interval=30`。worker 每 5 秒写心跳，空闲计时独立。

1. 保存 `job_id`。收到 `STATUS: RUNNING` 就重复 `gpt_job_status(job_id, wait_seconds=30)`，直到返回结果或异常终态。
2. 长任务改用宿主 `schedule(DurationSeconds=30, ...)`，唤醒后用 `gpt_job_status(job_id, wait_seconds=0)` 查看，仍运行就继续安排，终态停止调度。
3. Stop hook 仅在 `NO_TOOL_CALL`、`fullyIdle` 为真、`executionNum < 12` 且同工作区仍有活跃 worker 时拦截并提醒继续巡检。
4. 辅助面板 **AGY Codex** 每 3 秒刷新任务列表与事件流，支持一键停止与复制 `thread_id` / 完整输出。

## 零丢失恢复

MCP 断开后 worker 独立运行。先用 `gpt_job_status()` 找回任务，再用 `gpt_job_output(job_id, offset=0, limit=20000, include_events=true)` 分页读取落盘回复（`has_more` 为真时累加 `offset += returned_chars`）。中断或返工先核对工作区 diff，再传 `resume=thread_id` 原地续跑。

## CLI 回退

```powershell
$job = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
python scripts/gpt_worker.py --mode edit --cwd "C:\project" --prompt-file "C:\task.md" --model gpt-6.3-astra --effort low --timeout 0 --idle-timeout 300 --check-interval 30 --job-dir $job --persist --json
```
