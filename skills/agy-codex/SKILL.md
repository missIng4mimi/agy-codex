---
name: agy-codex
description: 使用 AGY Codex MCP 或本机 Codex CLI 完成大型代码实现、复杂决策、重构与 Code Review，配合 Gemini 统筹进度与成果验收。
---

# AGY Codex v3.6.0

## 核心分工

- **GPT/Codex（默认优先派单）**：凡涉及代码编写、修改、重构、大范围调研、复杂排障与独立 Review，必须优先调用 `gpt_edit` / `gpt_ask` / `gpt_review`（不要因 `gpt_*` 为 Lazy MCP 工具而跳过派单）。按完整目标整块派单，充分发挥 GPT 自主调研、决策与自测修复的主动性。
- **Gemini（极小热修与统筹）**：极小单行热修（≤12 字符）、搜文件、局部读改、状态查询、进度巡检（`gpt_job_status`）与最终成果验收（`git diff` / 测试）。
- 默认开启 `enforce_codex_edit=true`（代码修改自动路由），读文件与命令默认不硬拦截（侧栏「策略设置」可按需调整）；默认模型 `gpt-6.3-astra`、`effort="low"`，不限制模型版本，可按需切换或上调 `effort`。

## 工具速查

| 工具 | 用途 |
|---|---|
| `gpt_ask(cwd, prompt)` | 只读调研、方案设计、故障定位 |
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
