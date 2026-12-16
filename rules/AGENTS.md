# AGY Codex v3.6.0

- **清晰分工与 Gemini 统筹管控**：
  - **Gemini 负责**：小任务、文件检索/目录浏览、局部读改、状态查询、进度管理（每 30 秒巡检 `gpt_job_status`）、需求拆解与最终成果验收（核对 `git diff` 与测试结果）。
  - **GPT/Codex 负责**：大型执行类任务、需要复杂技术决策、多文件实现/重构、复杂排障及独立 Code Review；可用 `wait_seconds=0` 并发拆路或 `resume=thread_id` 多轮打磨。
  - **默认不开启 `PreToolUse` 硬拦截**（侧栏「策略设置」中仍保留可选开关），由 Gemini 按上述分工自主判断执行还是派发给 Codex。
- **并发与防重复提交护栏**：服务端内置并发管控（默认 `max_concurrent_jobs=3`）、同任务/同会话（`prompt_hash` / `resume`）防重复提交拦截，以及同工作区无 `worktree` 写互斥保护；同仓并发写需设 `worktree=true` 或隔离 `cwd`。派单前先用 `gpt_job_status()` 核对活跃任务，避免重复起 GPT。
- **严格控制 GPT 任务颗粒度（精细派单）**。不要把多个不相关需求或整个大模块打包成一条巨型 prompt 扔给 Codex；每次派单应**聚焦单一明确目标**（例如单个功能点、单个 Bug、单个模块或一组紧密关联的文件），明确写出**范围边界、输入输出与验收标准**。复杂大需求先由 AGY 拆解为多个小而精的子任务，再用 `wait_seconds=0` 并发派单（同仓并发改不同文件或设 `worktree=true`），或用 `resume=thread_id` 分阶段推进。
- 默认模型与思考强度可在侧栏「策略设置」配置（默认 `default_model="gpt-6.3-astra"`、`default_effort="low"`、`quota_guard=0`）。不对模型版本设硬性限制，可按需选择任意可用模型；调用 `gpt_ask` / `gpt_edit` / `gpt_review` 时省略或传 `"default"` 即采用用户配置的默认档；复杂任务 AGY 仍可自行上调 `effort` 为 `medium` / `high` / `xhigh`（不会被配置锁死）。要求 Codex 自行读码、实现、运行检查并修复，返回精炼结果，不启动常驻服务。并发改同仓设 `worktree=true` 或隔离文件范围。
- **额度缓存与重置券管控**。`gpt_quota` 与侧栏面板默认读取磁盘缓存（`quota_cache.json`）并按 `usage_config.json` 定时后台轮询（默认 5 分钟），打开面板不重复探测 Codex；只有面板点「立即拉取」或 `gpt_quota(force=true)` 时才即时刷新。当账号有可用额度重置券（Banked Reset）且用户明确要求使用时，可通过 `gpt_reset_quota(confirm=true)` 或侧栏面板「使用重置券」按钮一键核销重置（严禁未经用户明确确认擅自消耗重置券）。
- **Gemini 严格管控单次任务颗粒度**：`gpt_ask` / `gpt_edit` / `gpt_review` 均支持 `scope`（范围边界）、`acceptance`（验收标准）和 `allow_large_task`（显式允许大任务）参数。Gemini 派单时明确填写范围与验收标准，优先拆分大任务；颗粒度策略 `granularity_mode` 支持 `warn` / `strict` / `off`，默认 `warn`，上限为 `max_prompt_chars=1800`、`max_subtasks_per_call=3`。`warn` 提示颗粒度问题，`strict` 严格拦截，`off` 关闭检查；确需大任务时显式使用 `allow_large_task=true`。
- **可选 Hook 护栏（`hooks.json`）**：插件内置 `PreInvocation`、`PreToolUse` 和 `Stop` Hook。默认均关闭硬性拦截（`enforce_codex_edit=false`、`enforce_codex_read=false`、`enforce_codex_cmd=false`），由 Gemini 自主判断是否触发 Codex；仅当用户在侧栏手动开启对应开关且额度充足时，才会在 `PreToolUse` / `PreInvocation` 进行拦截提示或强制转派。
- 默认 `timeout=0`、`idle_timeout=300`、`wait_seconds=30`、`check_interval=30`。**每 30 秒巡检进度直至完成**。RUNNING 时重复 `gpt_job_status(job_id, wait_seconds=30)`。长任务用 `schedule(DurationSeconds=30, ...)`，唤醒后立即查状态，未结束则再次安排。跑偏用 `gpt_job_cancel(job_id)`。
- **零丢失恢复**。断线先用 `gpt_job_status()` 找回任务，用 `gpt_job_output` 分页读完已落盘回复。中断或返工先核对 diff，再用 `resume=thread_id` 续跑持久会话。核对测试与改动后汇报。
- **Gemini API Key 分流（`gemini_ask`）**：插件内置 `gemini_ask(prompt, files=[...], model=...)` 工具，直接调用用户个人 Gemini API Key（可在侧栏「策略设置」中填写 Key 或通过 `GEMINI_API_KEY` 环境变量配置），用于承接长文档总结、大文件分析或方案对比等重任务，减少 Antigravity 账号额度消耗。
- 禁传密码、私钥或 Token。未授权不得 SSH 或修改生产库。
