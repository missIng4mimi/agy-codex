"""Fail-open Antigravity PreInvocation hook for automatic GPT/Codex routing."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import gpt_job_store as store

ENG_PATTERN = re.compile(
    r"(?:写|改|修|重构|优化|排查|调试|测试|分析|源码|脚本|review|bug|fix|implement|refactor|debug|test|codex|gpt)",
    re.IGNORECASE,
)


def _matching_active_jobs(workspace_paths: list[str]) -> list[str]:
    roots = [Path(p).resolve() for p in workspace_paths if p]
    if not roots:
        return []
    matches: list[str] = []
    for job in store.list_job_states(limit=30, reconcile=True):
        if job.get("status") not in store.ACTIVE or not store.is_pid_alive(job.get("worker_pid")):
            continue
        cwd = Path(job["cwd"]).resolve()
        if any(cwd == root or root in cwd.parents for root in roots):
            matches.append(str(job["job_id"]))
    return matches


def _quota_exhausted(cfg: dict[str, Any]) -> bool:
    cached = store.load_quota_cache()
    if not isinstance(cached, dict):
        return False
    quota = cached.get("quota")
    if not isinstance(quota, dict) or not quota.get("ok"):
        return False
    if not quota.get("allowed", True):
        return True
    min_rem = float(quota.get("min_remaining_percent", 100.0))
    hard_stop = float(cfg.get("hard_stop_percent", 0))
    return min_rem <= 0.0 or (hard_stop > 0 and min_rem < hard_stop)


def decide(payload: dict[str, Any]) -> dict[str, Any]:
    if int(payload.get("invocationNum") or 0) != 0:
        return {}

    workspace_paths = [str(p) for p in (payload.get("workspacePaths") or []) if p]
    active_ids = _matching_active_jobs(workspace_paths)
    if active_ids:
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": (
                            f"[AGY Codex 自动路由] 当前工作区已有运行中的 GPT 后台任务 ({', '.join(active_ids)})，"
                            f'优先调用 gpt_job_status(job_id="{active_ids[0]}", wait_seconds=30) 查看进度，避免重复派单。'
                        )
                    }
                }
            ]
        }

    cfg = store.load_usage_config()
    if not cfg.get("enforce_codex_edit", True) or _quota_exhausted(cfg):
        return {}

    user_input = str(payload.get("lastUserInput") or "")
    if ENG_PATTERN.search(user_input):
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": (
                            "[AGY Codex 自动路由] 本轮属于工程开发/调研/排查任务，"
                            "请优先调用 gpt_ask / gpt_edit / gpt_review 派给 Codex 执行，并每 30 秒巡检进度直至完成。"
                        )
                    }
                }
            ]
        }
    return {}


if __name__ == "__main__":
    try:
        print(json.dumps(decide(json.load(sys.stdin.buffer)), ensure_ascii=False))
    except Exception:
        print("{}")
