# AGY Codex v3.6.0

- **Orchestrator 自主调度（无需用户指定工具）**：主 Agent 作为总控，按任务特征自动选择执行通道：
  - **快速读码 / 单模块修改与自测** → 自动调 `gpt_api_agent(cwd, prompt, mode="ask"|"edit")`（HTTP Responses API，秒级启动，无 CLI 冷启动开销）。
  - **多模块并行调研 / 多视角审查 / 互不重叠文件并发修改（类 `/swarm`）** → 自动调 `gpt_api_swarm(cwd, tasks=[...])` 并发拉起多路子 Agent 并聚合验收；并发 `edit` 必须按文件或模块切分所有权，严禁多路写同一文件。
  - **超长程重构 / 需持久化 `thread_id` 续跑 / 独立 Git Review** → 自动调 `gpt_edit` / `gpt_ask` / `gpt_review`（支持 `wait_seconds=0` 并发或 `resume=thread_id` 多轮推进）。
  - **长文档 / 大文件分析** → 自动调 `gemini_ask`。
  - **Gemini 负责**：日常沟通、需求拆解、局部小改动、命令验收、进度管理（`gpt_job_status`）以及最终核对 `git diff` 与测试结果。
  - **默认不硬拦截（`enforce_codex_edit=false`）**：Gemini 可自由读文件、跑命令与处理小改动；如需强制将代码修改路由到 Codex，可在侧栏「策略设置」中按需开启。
- **自主判断任务拆分与颗粒度**：拆不拆需求、按整块还是分多路并发派单，由 AI 根据任务复杂度自主决定，不做强制拆分限制；由 Codex 自主读码、做技术决策、实现、运行检查并修复，返回精炼结果。
- **并发与防重复提交护栏**：服务端内置并发管控（默认 `max_concurrent_jobs=3`）、同任务/同会话（`prompt_hash` / `resume`）防重复提交拦截，以及同工作区无 `worktree` 写互斥保护；同仓并发写需设 `worktree=true` 或隔离 `cwd`。派单前先用 `gpt_job_status()` 核对活跃任务，避免重复起 GPT。
- **模型与思考强度**：可在侧栏「策略设置」配置（默认 `default_model="gpt-6.3-astra"`、`default_effort="low"`、`quota_guard=0`）。不对模型版本设硬性限制，可按需选择任意可用模型；省略或传 `"default"` 即采用默认档，复杂任务可自行上调 `effort`（`medium` / `high` / `xhigh`）。
- **额度缓存与重置券**：`gpt_quota` 默认读磁盘缓存，`gpt_quota(force=true)` 即时刷新；核销重置券必须经用户明确确认并传 `gpt_reset_quota(confirm=true)`。
- **进度巡检与零丢失恢复**：默认 `timeout=0`、`idle_timeout=300`、`wait_seconds=30`；RUNNING 时每 30 秒用 `gpt_job_status(job_id, wait_seconds=30)` 巡检（长任务配合 `schedule`），断线用 `gpt_job_status()` + `gpt_job_output()` 找回，中断返工用 `resume=thread_id` 续跑。
- **Gemini API Key 分流（`gemini_ask`）**：可直接用个人 Gemini API Key 处理长文档总结、大文件分析或方案对比。
- **多 Agent 跨会话协作（`huddle` Skill）**：在 `herdr-app` / `herdr` 环境中需要跨项目 Agent 对话或跨 CLI（Claude Code / Codex / Kimi / Grok / agy）拉起子 Agent 时，加载内置 `skills/huddle/SKILL.md`（未安装时可用 `skills/huddle/install_huddle.py` 一键下载安装）；单项目内直接派单给本机 Codex 仍优先使用 `gpt_ask` / `gpt_edit` / `gpt_review`。
- **Codex 子 Agent 编排提效（`brood` Skill）**：内置 `skills/brood/SKILL.md`（并同步至 `~/.codex/skills/brood/`），用于优化 Codex Ultra 模式下的 Subagent 调度（薄协调者、按模块边界归属、按需 `fork_turns`、产物路径交接、`<module>_v<gen>_<state>` 命名与压缩恢复），减少无效 Fork 导致的额度消耗并提升产出质量；向 Codex 派发大型多模块任务时可在提示词中引用 `$brood`。
- 禁传密码、私钥或 Token。未授权不得 SSH 或修改生产库。
