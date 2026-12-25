---
name: agy-codex
description: 使用 AGY Codex MCP 或本机 Codex CLI 完成大型代码实现、复杂决策、重构与 Code Review，配合 Gemini 统筹进度与成果验收。
---

# AGY Codex v3.6.0

## Orchestrator 自主调度原则（默认首选 HTTP API 通道）

主 Agent 作为总控，根据任务复杂度与并行度自主选择最优执行通道（无需用户手动指定）：

- **默认首选 · 快速读码 / 单模块修改与自测** → `gpt_api_agent(cwd, prompt, mode="ask"|"edit")`（HTTP Responses API，秒级响应）。
- **默认首选 · 多模块并行调研 / 多视角审查 / 互不重叠文件并发修改（类 `/swarm`）** → `gpt_api_swarm(cwd, tasks=[...])` 并发调度多路子 Agent 并聚合结果（并发 `edit` 须切分文件所有权）。
- **备选（仅超长程重构 / 需持久化 `thread_id` 续跑 / 独立 Git Review）** → `gpt_edit` / `gpt_ask` / `gpt_review`。
- **长文档 / 大文件分析** → `gemini_ask`。
- **Gemini 统筹验收**：负责需求拆解、局部小改、进度巡检（`gpt_job_status`）以及最终核对 `git diff` 与测试。
- 默认关闭强制自动路由（`enforce_codex_edit=false`），默认模型 `gpt-6.3-astra`、`effort="low"`。

## 工具速查

| 工具 | 用途 |
|---|---|
| `gpt_api_agent(cwd, prompt, mode?)` | 极速 HTTP API 单路 Coding Agent（`ask` 只读 / `edit` 可改写与跑命令） |
| `gpt_api_swarm(cwd, tasks)` | 类 `/swarm` 并发调度 1~8 个 HTTP API 子 Agent 并聚合结果 |
| `gpt_ask(cwd, prompt)` | Codex CLI 只读调研、方案设计、故障定位 |
| `gpt_edit(cwd, prompt, worktree?)` | 代码实现、重构、补测并自测修复（同仓并发写设 `worktree=true`） |
| `gpt_review(cwd, base?, commit?, prompt?)` | 独立只读 Code Review |
| `gpt_job_status(job_id?, wait_seconds?)` | 查单个任务进度，或无参列出活跃任务、`scope` 与 `output_file` |
| `gpt_job_output(job_id, offset?, limit?)` | 分页读取已落盘完整输出 |
| `gpt_job_cancel(job_id)` | 终止跑偏或卡住的任务 |
| `gpt_quota(force?)` / `gpt_models()` | 查额度缓存（`force=true` 即时探测）与可用模型 |
| `gemini_ask(prompt, files?, model?)` | 使用个人 Gemini API Key 处理长文档/大文件分析 |

## 并发护栏与进度恢复

- **防重复与并发管控**：服务端自动拦截重复任务（同 `prompt_hash` 或同 `resume`/`thread_id`）、同仓无 `worktree` 写冲突，以及超过 `max_concurrent_jobs`（默认 3）的并发派单。
- **巡检与恢复**：RUNNING 时每 30 秒用 `gpt_job_status(job_id, wait_seconds=30)` 巡检（长任务用 `schedule`）；断线后先调 `gpt_job_status()` 找回，再用 `gpt_job_output()` 读结果或 `resume=thread_id` 原地续跑。

## CLI 回退

```powershell
$job = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
python scripts/gpt_worker.py --mode edit --cwd "C:\project" --prompt-file "C:\task.md" --model gpt-6.3-astra --effort low --timeout 0 --idle-timeout 300 --check-interval 30 --job-dir $job --persist --json
```
