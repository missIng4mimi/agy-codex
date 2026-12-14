# GPT Commander v3.0.0

- **Codex-First 铁律**。工程执行目标 80%–90%+ 交给 Codex。读仓、定位、设计先派 `gpt_ask`，完整实现与自测派 `gpt_edit`，实质性改动（多文件或超过 30 行逻辑）再派 `gpt_review`。Gemini 负责澄清、编排、UI 联调、验收和汇报，避免批量读写源码。仅单行热修或 Codex 确实不可用、耗尽时兜底。MCP 不可用先回退 CLI。
- 默认 `model="gpt-6.3-astra"`、`effort="low"`、`quota_guard=0`。复杂任务按需升至 medium、high、xhigh。要求自行读码、实现、运行检查并修复，返回精炼结果，不启动常驻服务。并发用 `wait_seconds=0`，隔离 worktree 或文件范围。
- 默认 `timeout=0`、`idle_timeout=300`、`wait_seconds=30`、`check_interval=30`。**每 30 秒巡检进度直至完成**。RUNNING 时重复 `gpt_job_status(job_id, wait_seconds=30)`。长任务用 `schedule(DurationSeconds=30, ...)`，唤醒后立即查状态，未结束则再次安排。跑偏用 `gpt_job_cancel(job_id)`。
- **零丢失恢复**。断线先用 `gpt_job_status()` 找回任务，用 `gpt_job_output` 分页读完已落盘回复。仍在运行就继续跟进。中断或返工先核对 diff，再用 `resume=thread_id` 续跑持久会话。核对测试与改动后汇报。
- 禁传密码、私钥或 Token。未授权不得 SSH 或修改生产库。
