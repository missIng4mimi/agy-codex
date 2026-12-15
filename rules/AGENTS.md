# AGY Codex v3.5.0

- **Codex-First 高频主动派单（不要拘束，放开用）**。只要涉及代码库调研、调用链分析、方案设计、写/改代码（无论大小改动）、写单测、运行排障、脚本编写或 Code Review，**第一时间主动派给 GPT/Codex**（80%–90%+ 执行交由 Codex）。不要为了“省额度”或怕麻烦而由 Gemini 自己批量读源码、自己改代码；鼓励多用 `wait_seconds=0` 并发拆路派单、用 `resume=thread_id` 多轮打磨、改完补派 `gpt_review`。仅在单行拼写热修或 Codex 真实耗尽（`allowed==false`）时由 Gemini 兜底。
- **严格控制 GPT 任务颗粒度（精细派单）**。不要把多个不相关需求或整个大模块打包成一条巨型 prompt 扔给 Codex；每次派单应**聚焦单一明确目标**（例如单个功能点、单个 Bug、单个模块或一组紧密关联的文件），明确写出**范围边界、输入输出与验收标准**。复杂大需求先由 AGY 拆解为多个小而精的子任务，再用 `wait_seconds=0` 并发派单（同仓并发改不同文件或设 `worktree=true`），或用 `resume=thread_id` 分阶段推进。
- 默认模型与思考强度可在侧栏「策略设置」配置（默认 `default_model="gpt-6-astra"`、`default_effort="low"`、`quota_guard=0`）。调用 `gpt_ask` / `gpt_edit` / `gpt_review` 时省略或传 `"default"` 即采用用户配置的默认档；复杂任务 AGY 仍可自行上调 `effort` 为 `medium` / `high` / `xhigh`（不会被配置锁死）。要求 Codex 自行读码、实现、运行检查并修复，返回精炼结果，不启动常驻服务。并发改同仓设 `worktree=true` 或隔离文件范围。
- **额度缓存与重置券管控**。`gpt_quota` 与侧栏面板默认读取磁盘缓存（`quota_cache.json`）并按 `usage_config.json` 定时后台轮询（默认 5 分钟），打开面板不重复探测 Codex；只有面板点「立即拉取」或 `gpt_quota(force=true)` 时才即时刷新。当账号有可用额度重置券（Banked Reset）且用户明确要求使用时，可通过 `gpt_reset_quota(confirm=true)` 或侧栏面板「使用重置券」按钮一键核销重置（严禁未经用户明确确认擅自消耗重置券）。
- **三层代码级自动触发（`hooks.json`）**：插件内置 `PreInvocation`（每轮开始自动注入强力 GPT 路由信号与活跃任务提醒）、`PreToolUse`（`read_file` 超 1 个源码文件自动拦截转派 `gpt_ask`，直改代码自动拦截转派 `gpt_edit`，`run_command` 搜代码/跑测试/构建自动拦截转派 `gpt_ask`/`gpt_edit`，自动放行 `.md`/文档与 <=20 字单行拼写热修，额度耗尽或侧栏关闭对应开关时自动降级放行）以及 `Stop` Hook（防提前结束）。
- 默认 `timeout=0`、`idle_timeout=300`、`wait_seconds=30`、`check_interval=30`。**每 30 秒巡检进度直至完成**。RUNNING 时重复 `gpt_job_status(job_id, wait_seconds=30)`。长任务用 `schedule(DurationSeconds=30, ...)`，唤醒后立即查状态，未结束则再次安排。跑偏用 `gpt_job_cancel(job_id)`。
- **零丢失恢复**。断线先用 `gpt_job_status()` 找回任务，用 `gpt_job_output` 分页读完已落盘回复。中断或返工先核对 diff，再用 `resume=thread_id` 续跑持久会话。核对测试与改动后汇报。
- **Gemini API Key 分流（`gemini_ask`）**：插件内置 `gemini_ask(prompt, files=[...], model=...)` 工具，直接调用用户个人 Gemini API Key（可在侧栏「策略设置」中填写 Key 或通过 `GEMINI_API_KEY` 环境变量配置），用于承接长文档总结、大文件分析或方案对比等重任务，减少 Antigravity 账号额度消耗。
- 禁传密码、私钥或 Token。未授权不得 SSH 或修改生产库。
