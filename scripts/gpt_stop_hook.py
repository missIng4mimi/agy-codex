"""Fail-open Antigravity Stop hook."""
import json
import sys
import time
from pathlib import Path

import gpt_job_store as store

GPT_TOOLS = ("gpt_ask", "gpt_edit", "gpt_review", "gpt_job_status")


def _gpt_tool(call):
    name = str(call.get("name") or "").strip().lower()
    if name == "call_mcp_tool":
        for key, value in (call.get("args") or {}).items():
            if key.lower().replace("_", "") == "toolname":
                tool = str(value).strip().lower()
                return tool if tool in GPT_TOOLS else None
        return None
    return next((tool for tool in GPT_TOOLS if name.endswith(tool)), None)


def _load_owners(path, now):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    owners = data.get("owners") if isinstance(data, dict) else None
    if not isinstance(owners, dict):
        return {}
    valid = {}
    for conv_id, owner in owners.items():
        seen = owner.get("last_seen") if isinstance(owner, dict) else None
        if isinstance(seen, (int, float)) and seen >= now - 86400:
            if not isinstance(owner.get("block_counts"), dict):
                owner["block_counts"] = {}
            valid[conv_id] = owner
    return valid


def track_owner(payload):
    try:
        conv_id = str(payload.get("conversationId") or "").strip()
        tool = _gpt_tool(payload.get("toolCall") or {})
        if not conv_id or not tool:
            return {}
        path = store.get_data_dir() / "stop_guard_owners.json"
        now = time.time()
        owners = _load_owners(path, now)
        owner = owners.setdefault(conv_id, {"block_counts": {}})
        owner["last_seen"] = now
        if tool == "gpt_job_status":
            owner["block_counts"] = {}
        store.atomic_write_json(path, {"owners": owners})
    except Exception:
        return {}
    return {}


def decide(payload):
    if (payload.get("terminationReason") != "NO_TOOL_CALL" or payload.get("fullyIdle") is not True
            or int(payload.get("executionNum") or 0) >= 12):
        return {}
    roots = [Path(p).resolve() for p in payload.get("workspacePaths") or [] if p]
    if not roots:
        return {}
    conv_id = str(payload.get("conversationId") or "").strip()
    if not conv_id:
        return {}
    path = store.get_data_dir() / "stop_guard_owners.json"
    owners = _load_owners(path, time.time())
    if conv_id not in owners:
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
    key = ",".join(sorted(matches))
    counts = owners[conv_id]["block_counts"]
    count = counts.get(key, 0)
    if type(count) is not int or count < 0 or count >= 3:
        return {}
    counts[key] = count + 1
    store.atomic_write_json(path, {"owners": owners})
    return dict(decision="continue", reason=(
        f"检测到 GPT 后台任务仍在运行（{', '.join(matches)}）。请勿提前结束本轮，立即调用 "
        f'gpt_job_status(job_id="{matches[0]}", wait_seconds=30) 持续查看进度'
        "（或使用 schedule(DurationSeconds=30, ...) 定时巡检），直到任务完成并汇报完整结果。"
    ))


def handle_hook(payload):
    event = payload.get("hookEventName", "Stop")
    if event == "PreToolUse":
        return track_owner(payload)
    if event == "Stop":
        return decide(payload)
    return {}


if __name__ == "__main__":
    try:
        print(json.dumps(handle_hook(json.load(sys.stdin.buffer))))
    except Exception:
        print("{}")
