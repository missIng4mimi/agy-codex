"""Fail-open Antigravity PreInvocation hook for high-frequency GPT/Codex routing."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import gpt_job_store as store

ACK_ONLY_PATTERN = re.compile(
    r"^\s*(?:好|好的|好哒|行|行吧|嗯|嗯嗯|ok|okay|yes|yep|sure|thanks|thank you|thx|谢谢|收到|明白)[!！。.,，\s]*$",
    re.IGNORECASE,
)

CODE_INTENT_PATTERN = re.compile(
    r"(?:gpt|codex|代码|编码|改代码|重构|修复|排障|报错|bug|debug|review|审查|测试|单测|"
    r"脚本|实现|接口|组件|函数|构建|编译|优化|diff|commit|\bpr\b)",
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

    conv_id = str(payload.get("conversationId") or "default")
    store.reset_turn_read_count(conv_id)

    workspace_paths = [str(p) for p in (payload.get("workspacePaths") or []) if p]
    active_ids = _matching_active_jobs(workspace_paths)
    if active_ids:
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": (
                            f"[AGY Codex] 当前工作区已有运行中的 GPT 后台任务 ({', '.join(active_ids)})，"
                            f'可调用 gpt_job_status(job_id="{active_ids[0]}", wait_seconds=30) 查看进度，避免重复派单。'
                        )
                    }
                }
            ]
        }

    cfg = store.load_usage_config()
    if _quota_exhausted(cfg):
        return {}

    user_input = str(payload.get("lastUserInput") or "").strip()
    if not user_input or ACK_ONLY_PATTERN.match(user_input) or not CODE_INTENT_PATTERN.search(user_input):
        return {}

    def_model = cfg.get("default_model", store.DEFAULT_MODEL)
    def_effort = cfg.get("default_effort", store.DEFAULT_EFFORT)

    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": (
                        "[AGY Codex] 涉及代码调研、实现、重构、排障或 Review 时，优先使用极速 HTTP 通道 "
                        f"gpt_api_agent(cwd, prompt, mode='ask'|'edit') 或并发通道 gpt_api_swarm(cwd, tasks=[...])"
                        f"（默认模型={def_model}，默认思考={def_effort}）；仅超长程重构/需持久化 thread_id 续跑/"
                        "独立 Git Review 时再使用 gpt_ask / gpt_edit / gpt_review；是否拆分子任务由 AI 根据任务复杂度自主判断。"
                    )
                }
            }
        ]
    }


if __name__ == "__main__":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        print(json.dumps(decide(json.load(sys.stdin.buffer)), ensure_ascii=False))
    except Exception:
        print("{}")
