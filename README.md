# AGY Codex v3.0.0

在 Antigravity 中通过本机 Codex 做只读调研、工作区编辑和 Git 审查。需要 Python 3.11+、已登录的 Codex 和用于侧栏的 Node.js。`mcp_config.json` 已使用 `PLUGIN_ROOT` 自动定位入口脚本，克隆或安装到任意插件目录即可直接使用。

## 启动与跟进

1. 用 `gpt_models()` 检查环境，按需用 `gpt_quota()` 查额度。向 `gpt_ask`、`gpt_edit` 或 `gpt_review` 传入绝对路径 `cwd`。前两者还需要 `prompt`。
2. MCP 启动独立 Python worker，由它运行 Codex CLI。默认 `timeout=0`，总时长不限。连续 300 秒无活动才触发空闲超时。MCP 退出不会主动取消 worker。
3. 默认 `wait_seconds=30`、`check_interval=30`。看到 `STATUS: RUNNING` 就重复调用 `gpt_job_status(job_id, wait_seconds=30)`。长任务可用宿主的 `schedule(DurationSeconds=30, ...)` 每次唤醒后立即查询，直到结束。取消用 `gpt_job_cancel(job_id)`。

## 输出与恢复

每个任务在 `<数据目录>/jobs/<job_id>/` 保存指令 prompt.md、状态 state.json、事件摘要 events.jsonl 和完整回复 output.md。每收到一条完整回复就原子更新输出，5 秒心跳只更新状态。重启后用 `gpt_job_status()` 找回编号，调用 `gpt_job_output(job_id, offset=0, include_events=true)`，按返回的字符数翻页。已落盘内容在中断后仍可读取，尚未收到的内容无法恢复。新任务启动前保留最近 100 个已结束任务，重要结果请另存。

数据目录依次取 `GPT_COMMANDER_DATA_DIR`、`PLUGIN_DATA`、`~/.gemini/antigravity/plugin_data/gpt-commander`。指令和输出以明文保存在本机，勿传入密钥。

## 侧栏与排障

- 打开辅助面板 **AGY Codex**。任务每 3 秒更新，额度缓存 30 秒，可手动刷新。选中任务查看时间线和全文、复制 thread_id 或取消。
- Stop hook 在同工作区仍有活跃 worker 且宿主完全空闲、因 NO_TOOL_CALL 停止时提醒继续巡检。达到 12 次后放行。它不能代替定时巡检。
- 面板为空时核对 MCP、hook 和侧栏的数据目录。找不到 Codex 时运行 `python scripts/gpt_worker.py --check`，按需设置 `CODEX_CLI_PATH`。额度显示历史缓存时检查登录和网络。
- 中断后先检查磁盘输出与实际 diff。持久化会话可用 `gpt_edit(cwd=原目录, prompt=剩余任务, resume=thread_id)` 续跑。Windows 编辑沿用 Codex 的 Windows 沙箱后端。若仍只读，请检查该后端已完成配置及工作区权限。
