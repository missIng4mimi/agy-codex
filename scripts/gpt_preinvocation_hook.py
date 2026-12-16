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
                            "Gemini 负责需求拆解、颗粒度管控（单任务单目标、1–3 个关联文件、写明 scope 与 acceptance）、并发调度与验收；Codex 承接 95%+ 代码调研、实现、测试、排障与 Review。大需求必须拆成多个小任务，并用 wait_seconds=0 并发派单。"
                            f"[AGY Codex 自动路由] 当前工作区已有运行中的 GPT 后台任务 ({', '.join(active_ids)})，"
                            f'优先调用 gpt_job_status(job_id="{active_ids[0]}", wait_seconds=30) 查看进度，避免重复派单。'
                        )
                    }
                }
            ]
        }

    cfg = store.load_usage_config()
    if not (cfg.get("enforce_codex_edit", False) or cfg.get("enforce_codex_read", False) or cfg.get("enforce_codex_cmd", False)):
        return {}
    if _quota_exhausted(cfg):
        return {}

    user_input = str(payload.get("lastUserInput") or "").strip()
    if not user_input or ACK_ONLY_PATTERN.match(user_input):
        return {}

    def_model = cfg.get("default_model", store.DEFAULT_MODEL)
    def_effort = cfg.get("default_effort", store.DEFAULT_EFFORT)

    if not workspace_paths:
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": (
                            "Gemini 负责需求拆解、颗粒度管控（单任务单目标、1–3 个关联文件、写明 scope 与 acceptance）、并发调度与验收；Codex 承接 95%+ 代码调研、实现、测试、排障与 Review。大需求必须拆成多个小任务，并用 wait_seconds=0 并发派单。"
                            "[AGY Codex 强力自动路由] 凡涉及代码分析、架构设计、排障、脚本编写或技术方案评估，"
                            f"第一步优先派给 gpt_ask / gpt_edit / gpt_review（当前默认模型={def_model}，默认思考={def_effort}，"
                            "支持 wait_seconds=0 并发与 resume=thread_id 续跑）。"
                        )
                    }
                }
            ]
        }
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": (
                            "Gemini 负责需求拆解、颗粒度管控（单任务单目标、1–3 个关联文件、写明 scope 与 acceptance）、并发调度与验收；Codex 承接 95%+ 代码调研、实现、测试、排障与 Review。大需求必须拆成多个小任务，并用 wait_seconds=0 并发派单。"
                        "[AGY Codex 强力自动路由] 默认第一步直接把本轮代码调研、实现、重构、排障、测试、脚本或 Review "
                        "派给 gpt_ask / gpt_edit / gpt_review（支持 wait_seconds=0 多路并发与 resume=thread_id 续跑；"
                        f"当前默认模型={def_model}，默认思考={def_effort}，省略或传 default 即使用默认档，复杂任务可自行上调 effort）。"
                        "注意控制任务颗粒度：单次聚焦单一明确目标并写清范围边界与验收标准，大需求先拆成多个小任务再派单。"
                        "不要自己连续 read_file、不要用 run_command 搜代码/跑测试、不要手改源码；派单后每 30 秒巡检进度直至完成。"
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
