---
name: gpt-commander
description: 使用 GPT Commander MCP 或本机 Codex CLI 完成代码库调研、设计、开发、自测、审查、后台进度巡检与中断恢复。适用于 GPT 或 Codex 工程任务。
---

# GPT Commander v3.0.0

## Codex-First 派单

工程执行目标 80%–90%+ 交给 Codex。Gemini 澄清需求、编排、联调 UI、核对 diff 和测试并汇报。不要批量读取源码或接管实现。MCP 不可用先用 CLI，只有 Codex 确实不可用、额度耗尽或单行热修时才自行兜底。

默认 `model="gpt-6.3-astra"`、`effort="low"`、`quota_guard=0`。复杂改造、疑难排障或深度审查按需升到 medium、high、xhigh。用 `gpt_models()` 检查环境，额度排障用 `gpt_quota()`。禁传密钥和 Token，未授权不得 SSH 或改生产库。

| 工具 | 用法 |
|---|---|
| `gpt_ask(cwd, prompt)` | 只读调研，返回文件位置、根因和建议 |
| `gpt_edit(cwd, prompt)` | 按完整模块派单，明确边界与验收命令。要求自行阅读、实现、测试和修复，避免常驻服务 |
| `gpt_review(cwd)` | 多文件或超过 30 行逻辑改动后做独立只读审查。默认未提交变更，可指定 base 或 commit，prompt 可补充重点 |

传绝对路径 cwd。ask/edit 默认 `persist=true`，可传 images 或 resume。独立任务用 `wait_seconds=0` 并发启动，写入范围须分离或使用 `worktree=true`。核对实际工作树的 `git diff --stat` 和测试摘要。

## 每 30 秒巡检进度直至完成

三个工具默认 `timeout=0`（不限总时长）、`idle_timeout=300`（连续无活动上限）、`wait_seconds=30`（单次等待）、`check_interval=30`（建议巡检周期）。worker 每 5 秒写心跳，空闲计时独立。

1. 保存 job_id。收到 RUNNING 就重复 `gpt_job_status(job_id, wait_seconds=30)`，直到返回结果或异常终态。
2. 长任务可改用宿主 `schedule(DurationSeconds=30, ...)`，在唤醒指令中写明 job_id、验收要求和后续动作。唤醒后用 `gpt_job_status(job_id, wait_seconds=0)`，仍运行就再安排一次，终态停止调度。没有 schedule 时继续长轮询。
3. Stop hook 仅在 NO_TOOL_CALL、fullyIdle 为真、executionNum 小于 12 且当前工作区有活跃 worker 时提示继续。不要依赖 hook 自动安排下一轮。
4. 用辅助面板 GPT Commander 查看 5h/7d 剩余额度、最近任务、指令、变更、事件和输出，或复制 thread_id。面板每 3 秒更新任务。跑偏时点取消或调用 `gpt_job_cancel(job_id)`，检查已写入的改动。

## 零丢失恢复

MCP 断开后 worker 独立运行。先用 `gpt_job_status()` 找回任务，避免重复派单。调用 `gpt_job_output(job_id, offset=0, limit=20000, include_events=true)` 读取 content 与最近 40 条事件。只要 has_more 为真，就将 offset 加上 returned_chars 再读。也可直接打开 output_file 或同目录 events.jsonl。每条完整回复都会落盘，尚未产生的内容无法找回。

超时、失败、取消或需要返工时先核对工作区和最后事件，再向 ask/edit 传原 cwd、`resume=thread_id` 和剩余指令。job_id 用于取回输出，thread_id 用于续会话。review 或临时会话需重新派单并带上必要上下文。

## CLI 回退

在插件目录运行，替换项目和任务路径。CLI 默认前台执行，例中用独立目录保留输出。

```powershell
$job = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
python scripts/gpt_worker.py --mode edit --cwd "C:\project" --prompt-file "C:\task.md" --model gpt-6.3-astra --effort low --timeout 0 --idle-timeout 300 --check-interval 30 --job-dir $job --persist --json
```

只读调研改用 `--mode ask`。审查用 `--mode review`，可省略指令文件。续跑用新任务目录并加 `--resume <thread_id>`。临时目录可直接读 output.md，若要让面板发现任务，请将目录建在共享数据目录的 jobs 下。
