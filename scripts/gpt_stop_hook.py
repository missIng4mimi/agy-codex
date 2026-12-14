"""Fail-open Antigravity Stop hook."""
import json
import sys
from pathlib import Path

import gpt_job_store as store


def decide(payload):
    if (payload.get("terminationReason") != "NO_TOOL_CALL" or payload.get("fullyIdle") is not True
            or int(payload.get("executionNum") or 0) >= 12):
        return {}
    roots = [Path(p).resolve() for p in payload.get("workspacePaths") or [] if p]
    if not roots:
        return {}
    matches = []
    for job in store.list_job_states(limit=2**31, reconcile=True):
        if job["status"] not in store.ACTIVE or not store.is_pid_alive(job.get("worker_pid")):
            continue
        cwd = Path(job["cwd"]).resolve()
        if not any(cwd == root or root in cwd.parents for root in roots):
            continue
        matches.append(job["job_id"])
    if not matches:
        return {}
    return dict(decision="continue", reason=(
        f"检测到 GPT 后台任务仍在运行（{', '.join(matches)}）。请勿提前结束本轮，立即调用 "
        f'gpt_job_status(job_id="{matches[0]}", wait_seconds=30) 持续查看进度'
        "（或使用 schedule(DurationSeconds=30, ...) 定时巡检），直到任务完成并汇报完整结果。"
    ))


if __name__ == "__main__":
    try:
        print(json.dumps(decide(json.load(sys.stdin.buffer))))
    except Exception:
        print("{}")
