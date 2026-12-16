# AGY Codex v3.6.0

- **清晰分工与 Gemini 统筹管控**：
  - **Gemini 负责**：小任务、文件检索/目录浏览、局部读改、状态查询、进度管理（每 30 秒巡检 `gpt_job_status`）、需求梳理与最终成果验收（核对 `git diff` 与测试结果）。
  - **GPT/Codex 负责**：大型执行类任务、需要复杂技术决策、多文件实现/重构、复杂排障及独立 Code Review；可用 `wait_seconds=0` 并发或 `resume=thread_id` 多轮推进。
  - **默认不开启 `PreToolUse` 硬拦截**（侧栏「策略设置」中仍保留可选开关），由 Gemini 按上述分工自主判断执行还是派发给 Codex。
- **粗颗粒度派单，发挥 GPT 自主性**：按模块或完整业务目标整块派单即可，无需过度拆碎或限制过死；由 Codex 自主读码、做技术决策、实现、运行检查并修复，返回精炼结果。
- **并发与防重复提交护栏**：服务端内置并发管控（默认 `max_concurrent_jobs=3`）、同任务/同会话（`prompt_hash` / `resume`）防重复提交拦截，以及同工作区无 `worktree` 写互斥保护；同仓并发写需设 `worktree=true` 或隔离 `cwd`。派单前先用 `gpt_job_status()` 核对活跃任务，避免重复起 GPT。
- **模型与思考强度**：可在侧栏「策略设置」配置（默认 `default_model="gpt-6.3-astra"`、`default_effort="low"`、`quota_guard=0`）。不对模型版本设硬性限制，可按需选择任意可用模型；省略或传 `"default"` 即采用默认档，复杂任务可自行上调 `effort`（`medium` / `high` / `xhigh`）。
- **额度缓存与重置券**：`gpt_quota` 默认读磁盘缓存，`gpt_quota(force=true)` 即时刷新；核销重置券必须经用户明确确认并传 `gpt_reset_quota(confirm=true)`。
- **进度巡检与零丢失恢复**：默认 `timeout=0`、`idle_timeout=300`、`wait_seconds=30`；RUNNING 时每 30 秒用 `gpt_job_status(job_id, wait_seconds=30)` 巡检（长任务配合 `schedule`），断线用 `gpt_job_status()` + `gpt_job_output()` 找回，中断返工用 `resume=thread_id` 续跑。
- **Gemini API Key 分流（`gemini_ask`）**：可直接用个人 Gemini API Key 处理长文档总结、大文件分析或方案对比。
- 禁传密码、私钥或 Token。未授权不得 SSH 或修改生产库。
