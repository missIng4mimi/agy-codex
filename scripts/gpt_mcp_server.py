#!/usr/bin/env python3
"""Multithreaded Stdio MCP server for durable GPT jobs for Antigravity."""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import gpt_job_store as store
import gpt_worker
import gemini_key_client  # noqa: E402
import gpt_api_agent  # noqa: E402

SERVER_NAME = "agy-codex"
SERVER_VERSION = "3.1.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"

_STDOUT_LOCK = threading.Lock()
_WAITS_LOCK = threading.Lock()
_ACTIVE_WAITS: dict[Any, threading.Event] = {}

WAIT = dict(type="integer", default=30, minimum=0, maximum=60,
            description="Seconds to wait for completion. Zero returns immediately.")
JOB_ID = dict(type="string", pattern="^[a-zA-Z0-9_-]+$")
COMMON = {
    "scope": dict(type="string", description="Gemini 划定的本次单任务范围边界（文件/模块/函数）。"),
    "acceptance": dict(type="string", description="本次单任务的验收标准（测试命令/预期输出）。"),
    "allow_large_task": dict(type="boolean", default=False,
                             description="仅在确实无法拆分时，由 Gemini 显式豁免大任务拦截。"),
    "cwd": dict(type="string", description="Absolute working directory"),
    "prompt": dict(type="string", description="Task instructions or optional review focus"),
    "model": dict(type="string", default="default",
                 description="Codex model slug, or 'default' / omit to use configured default_model."),
    "effort": dict(type="string", enum=["low", "medium", "high", "xhigh", "default"], default="default",
                  description="Reasoning effort level ('default' / omit uses configured default_effort; AGY may still pass a higher effort when needed)."),
    "quota_guard": dict(type="number", default=0, description="Minimum remaining quota percentage"),
    "timeout": dict(type="integer", minimum=0, default=0, description="Hard runtime cap in seconds, 0 unlimited"),
    "idle_timeout": dict(type="integer", minimum=0, default=300, description="Idle seconds before abort, 0 disables"),
    "wait_seconds": WAIT,
    "check_interval": dict(type="integer", default=30, minimum=10, maximum=60,
                           description="Recommended progress-check interval in seconds until completion."),
}
SESSION = {
    "persist": dict(type="boolean", default=True),
    "resume": dict(type="string", description="Codex thread_id to resume"),
    "resume_last": dict(type="boolean"),
    "images": dict(type="array", items=dict(type="string")),
}


def _tool(name, description, properties, *required):
    return dict(name=name, description=description, inputSchema=dict(
        type="object", properties=properties, required=list(required), additionalProperties=False))


TOOLS = [
    _tool("gpt_quota", "Check Codex OAuth quota and reset windows (uses disk cache unless force=true).",
          {"min_remaining": dict(type="number"),
           "force": dict(type="boolean", default=False, description="Bypass disk cache and query live Codex quota.")}),
    _tool("gpt_reset_quota", "Redeem one Codex banked rate-limit reset credit (requires confirm=true).",
          {"confirm": dict(type="boolean", default=False, description="Must be true to actually consume a banked reset credit."),
           "credit_id": dict(type="string", description="Optional specific reset credit ID.")}),
    _tool("gpt_models", "Check local Codex availability, authentication file and cached models.", {}),
    _tool("gpt_ask", "Delegate read-only analysis or debugging. Poll running jobs until completion.",
          {**COMMON, **SESSION}, "cwd", "prompt"),
    _tool("gpt_edit", "Delegate workspace edits and testing. Poll until completion and verify the diff.",
          {**COMMON, **SESSION, "worktree": dict(type="boolean", default=False)}, "cwd", "prompt"),
    _tool("gpt_review", "Review uncommitted changes, a base branch diff or commit read-only.",
          {**COMMON, "base": dict(type="string"), "commit": dict(type="string")}, "cwd"),
    _tool("gpt_job_status", "Wait for a job or omit job_id to list active and recent jobs on disk.",
          dict(job_id=JOB_ID, wait_seconds=WAIT, full_output=dict(type="boolean", default=False,
               description="Include up to 24000 output characters for finished jobs."))),
    _tool("gpt_job_output", "Read saved output by character offset and optionally the last 40 events.",
          dict(job_id=JOB_ID, offset=dict(type="integer", minimum=0, default=0),
               limit=dict(type="integer", minimum=1, default=20000),
               include_events=dict(type="boolean", default=False)), "job_id"),
    _tool("gpt_job_cancel", "Cancel a job and its process tree, preserving saved output.",
          dict(job_id=JOB_ID), "job_id"),
    _tool("gemini_ask", "Call user's own Gemini API Key directly to offload heavy reading, summarization, or analysis without consuming Antigravity account quota.",
          {
              "prompt": dict(type="string", description="Task prompt or question for Gemini API Key"),
              "files": dict(type="array", items=dict(type="string"), description="Optional list of local file paths to attach as context"),
              "model": dict(type="string", description="Optional Gemini model override, e.g. gemini-2.5-flash or gemini-2.5-pro"),
              "system_instruction": dict(type="string", description="Optional system instruction"),
              "temperature": dict(type="number", minimum=0, maximum=2),
          }, "prompt"),
    _tool("gpt_api_agent", "Run fast HTTP Responses API coding agent directly (read/search/edit/write/run_command) without Codex CLI startup overhead.",
          {
              "cwd": dict(type="string", description="Absolute working directory"),
              "prompt": dict(type="string", description="Task prompt for the coding agent"),
              "mode": dict(type="string", enum=["ask", "edit"], default="ask",
                           description="'ask' for read-only inspection, 'edit' for file edits and commands"),
              "model": dict(type="string", description="Optional model override (default from gpt_api_config.json)"),
              "max_turns": dict(type="integer", minimum=1, maximum=30, default=15,
                                description="Max tool-calling turns (1..30, default 15)"),
          }, "cwd", "prompt"),
    _tool("gpt_api_swarm", "Spawn multiple parallel HTTP Responses API coding agents (like /swarm) for concurrent research, review, or non-overlapping file edits.",
          {
              "cwd": dict(type="string", description="Default absolute working directory"),
              "tasks": dict(
                  type="array",
                  minItems=1,
                  maxItems=8,
                  description="List of independent worker tasks to run in parallel",
                  items=dict(
                      type="object",
                      properties=dict(
                          role=dict(type="string", description="Short worker role name"),
                          prompt=dict(type="string", description="Task prompt and ownership boundaries"),
                          mode=dict(type="string", enum=["ask", "edit"], default="ask"),
                          model=dict(type="string", description="Optional model override"),
                          max_turns=dict(type="integer", minimum=1, maximum=30),
                          cwd=dict(type="string", description="Optional per-task working directory"),
                      ),
                      required=["role", "prompt"],
                      additionalProperties=False,
                  ),
              ),
          }, "cwd", "tasks"),
]


def _log(msg: str) -> None:
    sys.stderr.write(f"[gpt-commander-mcp] {msg}\n")
    sys.stderr.flush()


def _write_message(payload: dict[str, Any]) -> None:
    raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    with _STDOUT_LOCK:
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()


def _send_progress(progress_token: Any, progress: int, message: str) -> None:
    if progress_token is None:
        return
    _write_message(
        {
            "jsonrpc": "2.0",
            "method": "notifications/progress",
            "params": {
                "progressToken": progress_token,
                "progress": progress,
                "message": message,
            },
        }
    )


def _jsonrpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _text_result(text: str, is_error: bool) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


def _compact_json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _tool_result(data: dict[str, Any], is_error: bool) -> dict[str, Any]:
    return _text_result(_compact_json(data), is_error=is_error)


def _clamp_int(raw: Any, default: int, minimum: int, maximum: int) -> int:
    if raw is None or isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return default
    val = int(raw)
    return max(minimum, min(maximum, val))


def _nonneg_int(raw: Any, default: int) -> int:
    if raw is None or isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return default
    return max(0, int(raw))


def _wait_disk_job_with_progress(job_id, wait_seconds, req_id, progress_token):
    with _WAITS_LOCK:
        stop = _ACTIVE_WAITS.setdefault(req_id, threading.Event())
    try:
        last = time.monotonic()
        deadline = last + wait_seconds
        previous = None
        step = 0
        while True:
            snap = store.load_job_state(job_id)
            now = time.monotonic()
            if not snap or snap["status"] not in store.ACTIVE or stop.is_set():
                return snap
            events = snap.get("recent_events") or []
            marker = (snap.get("last_activity_at"), events)
            changed = previous is not None and events and marker != previous
            if changed or now - last >= 10:
                step += 1
                msg = events[-1] if changed else f"[{job_id}] running {snap['elapsed_s']}s idle {snap['idle_s']}s"
                _send_progress(progress_token, step, msg)
                last = now
            previous = marker
            if now >= deadline or stop.wait(min(.5, deadline - now)):
                return snap
    finally:
        with _WAITS_LOCK:
            _ACTIVE_WAITS.pop(req_id, None)


def _format_job_result(snap, *, from_cancel=False, full_output=False):
    if not snap:
        return _text_result("ERROR: Unknown job_id or missing state.json", True)
    jid, status = snap["job_id"], snap["status"]
    tid = snap.get("thread_id") or "-"
    elapsed = snap["elapsed_s"]
    path = snap["response_file"]
    if status == "completed" and snap["ok"]:
        page = store.read_job_output(jid, 0, 24000)
        body = page["content"]
        if page["has_more"]:
            end = 24000 if full_output else 20000
            body = (body[:end] + f'\n[Showing {end}/{page["total_chars"]} characters. '
                    f'Full output_file: {path}. Continue with gpt_job_output(job_id="{jid}", offset={end})]')
        if not body:
            body = "Warning: no response text saved. Check " + snap["events_file"]
        return _text_result(f"{body}\n[job_id:{jid} thread_id:{tid} elapsed:{elapsed}s output_file:{path}]", False)

    running = status in store.ACTIVE
    lines = [
        "STATUS: RUNNING" if running else f"STATUS: {status.upper()}",
        f"job_id: {jid} | mode: {snap['mode']} | elapsed: {elapsed}s | idle: {snap['idle_s']}s/{snap['idle_timeout']}s",
        f"thread_id: {tid}" + (f' (resume="{tid}")' if not running and tid != "-" else ""),
        f"output_file: {path}",
    ]
    if not running:
        lines.append("events_file: " + snap["events_file"])
        lines.append("ERROR: " + " | ".join(snap["errors"] or [f"exit={snap['returncode']}"]))
    if snap.get("files_changed") or not running:
        lines.append("files_changed: " + ", ".join(snap.get("files_changed", [])))
    lines.append("recent_events:")
    lines.extend(f"- {event}" for event in snap["recent_events"][-8:])
    if running:
        n = snap.get("check_interval", 30)
        lines.append(f'next: Check every {n}s until completion with gpt_job_status(job_id="{jid}", wait_seconds={n}) '
                     f'or schedule(DurationSeconds={n}, ...) for long tasks.')
    else:
        page = store.read_job_output(jid, 0, 24000 if full_output else 2000)
        lines.append("partial_response:\n" + page["content"])
        if page["has_more"]:
            lines.append(f'Continue with gpt_job_output(job_id="{jid}", offset={page["returned_chars"]})')
    return _text_result("\n".join(lines), not running and not (from_cancel and status == "cancelled"))


def _format_quota_result(quota: dict[str, Any]) -> dict[str, Any]:
    ok = bool(quota.get("ok"))
    allowed = bool(quota.get("allowed"))
    compact: dict[str, Any] = {
        "ok": ok,
        "allowed": allowed,
        "min_rem": quota.get("min_remaining_percent"),
        "rec": quota.get("recommendation"),
    }
    wins = quota.get("windows")
    if isinstance(wins, list) and wins:
        compact["win"] = [
            f"{w.get('label', '')}:{w.get('remaining_percent')}%"
            + (f"({w.get('resets_in_human')})" if w.get("resets_in_human") else "")
            for w in wins
            if isinstance(w, dict)
        ]
    if not ok and quota.get("error"):
        compact["error"] = str(quota["error"])[:300]
    return _text_result(_compact_json(compact), is_error=not (ok and allowed))


def _handle_quota(arguments: dict[str, Any]) -> dict[str, Any]:
    force = bool(arguments.get("force", False))
    cfg = store.load_usage_config()
    quota: dict[str, Any] | None = None
    if not force:
        cached = store.load_quota_cache()
        if cached and time.time() < float(cached.get("next_poll_at") or 0):
            quota = dict(cached["quota"])
            quota["from_disk_cache"] = True

    if quota is None:
        codex = gpt_worker.find_codex_binary(use_cache=True)
        if not codex:
            return _text_result("ERROR: 未找到 codex.exe。", is_error=True)
        env = gpt_worker.build_env(None, False)
        quota = gpt_worker.probe_quota(codex, env, timeout=20)
        if quota.get("ok"):
            store.save_quota_cache(quota, cfg["quota_poll_interval_s"])

    res = _format_quota_result(quota)
    min_rem = arguments.get("min_remaining")
    if isinstance(min_rem, (int, float)) and not isinstance(min_rem, bool):
        if float(quota.get("min_remaining_percent", 0.0)) < float(min_rem):
            res["isError"] = True
    return res


def _handle_reset_quota(arguments: dict[str, Any]) -> dict[str, Any]:
    codex = gpt_worker.find_codex_binary(use_cache=True)
    if not codex:
        return _text_result("ERROR: 未找到 codex.exe。", is_error=True)
    env = gpt_worker.build_env(None, False)

    if not arguments.get("confirm", False):
        quota = gpt_worker.probe_quota(codex, env, timeout=20)
        cnt = int(quota.get("reset_credits_available") or 0) if isinstance(quota, dict) else 0
        return _text_result(
            f"安全确认：当前可用额度重置券 {cnt} 张。如确认消耗 1 张重置券以重置 Codex 额度窗口，请传入 confirm=true。",
            is_error=False,
        )

    credit_id = str(arguments.get("credit_id") or "").strip() or None
    res = gpt_worker.consume_reset_credit(codex, env, credit_id=credit_id, timeout=20)
    if res.get("ok") and isinstance(res.get("quota"), dict) and res["quota"].get("ok"):
        cfg = store.load_usage_config()
        store.save_quota_cache(res["quota"], cfg["quota_poll_interval_s"])
    return _tool_result(res, is_error=not bool(res.get("ok")))


def _handle_models() -> dict[str, Any]:
    codex = gpt_worker.find_codex_binary(use_cache=True)
    auth_file = Path.home() / ".codex" / "auth.json"
    codex_found = bool(codex)
    auth_ok = auth_file.is_file()
    compact: dict[str, Any] = {
        "ok": codex_found and auth_ok,
        "models": store.filter_allowed_models(gpt_worker.list_cached_models()),
    }
    if not codex_found:
        compact["codex_found"] = False
    if not auth_ok:
        compact["auth_file_exists"] = False
    return _text_result(_compact_json(compact), is_error=not (codex_found and auth_ok))


EFFORT_RANK = {"low": 1, "medium": 2, "high": 3, "xhigh": 4}


def resolve_model_and_effort(
    arguments: dict[str, Any],
    cfg: dict[str, Any],
    cached_quota: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Resolve model and effort using configured defaults while allowing higher AGY effort."""
    cfg_model = str(cfg.get("default_model") or store.DEFAULT_MODEL).strip()
    if not store.is_allowed_model(cfg_model):
        cfg_model = store.DEFAULT_MODEL

    model = cfg_model
    raw_model = str(arguments.get("model") or "").strip()
    if raw_model and raw_model.lower() != "default" and store.is_allowed_model(raw_model):
        model = raw_model

    cfg_effort = str(cfg.get("default_effort") or store.DEFAULT_EFFORT).strip().lower()
    if cfg_effort not in EFFORT_RANK:
        cfg_effort = store.DEFAULT_EFFORT

    raw_effort = str(arguments.get("effort") or "").strip().lower()
    if not raw_effort or raw_effort == "default":
        effort = cfg_effort
    elif raw_effort in EFFORT_RANK:
        effort = raw_effort if EFFORT_RANK[raw_effort] >= EFFORT_RANK[cfg_effort] else cfg_effort
    else:
        effort = cfg_effort

    if cfg.get("auto_downgrade_effort") and isinstance(cached_quota, dict) and cached_quota.get("ok"):
        if float(cached_quota.get("min_remaining_percent", 100.0)) < float(cfg.get("soft_warn_percent", 20)):
            effort = {"xhigh": "high", "high": "medium"}.get(effort, effort)
    return model, effort


def _check_granularity(prompt, scope, acceptance, allow_large_task, cfg):
    """Return (blocking MCP result or None, warning text) for the original prompt.

    Scope and acceptance are separate metadata, excluded from size accounting.
    """
    mode = cfg.get("granularity_mode", "warn")
    chars = len(prompt)
    subtasks = len(re.findall(r"^\s*(?:\d+[\.\)、]|[-*]\s+)", prompt, re.MULTILINE))
    max_chars = _nonneg_int(cfg.get("max_prompt_chars"), 1800)
    max_subtasks = _nonneg_int(cfg.get("max_subtasks_per_call"), 3)
    if mode == "off" or allow_large_task or (chars <= max_chars and subtasks <= max_subtasks):
        return None, ""
    detail = f"prompt 长度 {chars}/{max_chars}，子任务行数 {subtasks}/{max_subtasks}。"
    if mode == "strict":
        return _text_result(
            "[颗粒度拦截] " + detail
            + "请 Gemini 拆分为 2–4 个单一目标小任务并发派单；仅在确实无法拆分时显式传 allow_large_task=true。",
            True,
        ), ""
    if mode == "warn":
        return None, "[颗粒度提醒] " + detail + "请 Gemini 下次按单一目标拆分，并填写 scope / acceptance。"
    return None, ""


def _handle_start_job(
    name: str,
    arguments: dict[str, Any],
    *,
    req_id: Any,
    progress_token: Any,
) -> dict[str, Any]:
    cwd_raw = arguments.get("cwd")
    if not isinstance(cwd_raw, str) or not cwd_raw.strip():
        return _text_result("ERROR: Missing required parameter: cwd", is_error=True)
    cwd = os.path.abspath(cwd_raw.strip())
    if not os.path.isdir(cwd):
        return _text_result(f"ERROR: 工作目录不存在: {cwd}", is_error=True)

    mode = "ask" if name == "gpt_ask" else ("edit" if name == "gpt_edit" else "review")
    prompt_raw = arguments.get("prompt")
    prompt = prompt_raw.strip() if isinstance(prompt_raw, str) else ""
    if mode != "review" and not prompt:
        return _text_result("ERROR: Missing required parameter: prompt", is_error=True)

    codex = gpt_worker.find_codex_binary(use_cache=True)
    if not codex:
        return _text_result("ERROR: 未找到 codex.exe。", is_error=True)
    env = gpt_worker.build_env(None, False)

    cfg = store.load_usage_config()
    cached_entry = store.load_quota_cache()
    cached_quota = cached_entry.get("quota") if isinstance(cached_entry, dict) else None

    explicit_guard = arguments.get("quota_guard", 0)
    has_explicit_guard = isinstance(explicit_guard, (int, float)) and not isinstance(explicit_guard, bool) and explicit_guard > 0
    effective_guard = float(explicit_guard) if has_explicit_guard else float(cfg.get("hard_stop_percent", 0))

    if effective_guard > 0:
        fresh_enough = (
            not has_explicit_guard
            and cached_entry is not None
            and isinstance(cached_quota, dict)
            and cached_quota.get("ok")
            and (time.time() - float(cached_entry.get("fetched_at") or 0)) < 900
        )
        quota = cached_quota if fresh_enough else gpt_worker.probe_quota(codex, env, timeout=20)
        if not fresh_enough and isinstance(quota, dict) and quota.get("ok"):
            store.save_quota_cache(quota, cfg["quota_poll_interval_s"])
        min_rem = float((quota or {}).get("min_remaining_percent", 0.0))
        if not (quota or {}).get("ok") or not (quota or {}).get("allowed") or min_rem < effective_guard:
            msg = f"QUOTA_BLOCKED: remaining {min_rem}% < {effective_guard}%"
            return _text_result(msg[:500], is_error=True)

    timeout = _nonneg_int(arguments.get("timeout"), 0)
    idle_timeout = _nonneg_int(arguments.get("idle_timeout"), 300)
    wait_seconds = _clamp_int(arguments.get("wait_seconds"), 30, 0, 60)
    interval = _clamp_int(arguments.get("check_interval"), 30, 10, 60)
    model, effort = resolve_model_and_effort(arguments, cfg, cached_quota)
    images = [str(i).strip() for i in (arguments.get("images") or []) if isinstance(i, str) and str(i).strip()]

    persist = bool(arguments.get("persist", True)) if mode != "review" else False
    resume = str(arguments.get("resume") or "").strip() if mode != "review" else ""
    resume_last = bool(arguments.get("resume_last", False)) if mode != "review" else False
    worktree = bool(arguments.get("worktree", False)) if mode == "edit" else False
    base_ref = str(arguments.get("base") or "").strip() if mode == "review" else ""
    commit_ref = str(arguments.get("commit") or "").strip() if mode == "review" else ""
    scope_raw = arguments.get("scope")
    scope = scope_raw.strip() if isinstance(scope_raw, str) else ""
    prompt_hash = store.compute_prompt_hash(mode, cwd, prompt, scope=scope, resume=resume)

    conflict = store.check_active_job_conflicts(
        mode,
        cwd,
        prompt,
        scope=scope,
        worktree=worktree,
        resume=resume,
        max_concurrent=int(cfg.get("max_concurrent_jobs", 3)),
    )
    if conflict is not None:
        kind = conflict["conflict"]
        if kind == "duplicate":
            ex = conflict["existing"]
            return _text_result(
                f"DUPLICATE_PREVENTED: 已有相同或同会话的活跃 GPT 任务正在执行中，请勿重复提交。\n"
                f"job_id: {ex['job_id']} | status: {ex['status']} | elapsed: {ex.get('elapsed_s', 0)}s\n"
                f"output_file: {ex.get('response_file', '')}\n"
                f"next: 请调用 gpt_job_status(job_id=\"{ex['job_id']}\", wait_seconds=30) 跟踪进度。",
                is_error=False,
            )
        if kind == "workspace_write_conflict":
            ex = conflict["existing"]
            return _text_result(
                f"WORKSPACE_WRITE_CONFLICT: 工作区 {cwd} 已有活跃的写任务 {ex['job_id']} ({ex['status']})。\n"
                f"为避免并发改写冲突，请等待其完成（gpt_job_status(job_id=\"{ex['job_id']}\")）或显式传入 worktree=true 进行隔离。",
                is_error=True,
            )
        active_ids = ", ".join(j["job_id"] for j in conflict.get("active_jobs", []))
        return _text_result(
            f"CONCURRENCY_LIMIT: 当前已有 {len(conflict.get('active_jobs', []))} 个活跃 GPT 任务（上限 {conflict.get('limit', 3)}）：{active_ids}。\n"
            f"请先通过 gpt_job_status() 巡检并等待部分任务完成后再派单。",
            is_error=True,
        )

    store.prune_old_jobs(100)
    jid, directory, state = store.create_job_dir(
        mode, cwd, prompt, model, effort, timeout, idle_timeout, interval,
        scope=scope, worktree=worktree, resume=resume, prompt_hash=prompt_hash,
    )
    cmd = [sys.executable, "-u", str(SCRIPT_DIR / "gpt_worker.py"),
           "--job-dir", str(directory), "--check-interval", str(interval), "--mode", mode,
           "--cwd", cwd, "--prompt-file", state["prompt_file"], "--model", model,
           "--effort", effort, "--timeout", str(timeout), "--idle-timeout", str(idle_timeout)]
    for flag, enabled in [("--persist", persist), ("--resume-last", resume_last), ("--worktree", worktree)]:
        if enabled:
            cmd.append(flag)
    for flag, value in [("--resume", resume), ("--base", base_ref), ("--commit", commit_ref)]:
        if value:
            cmd.extend([flag, value])
    for image in images:
        cmd.extend(["--image", image])

    options = (dict(creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)
               if os.name == "nt" else dict(start_new_session=True))
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, close_fds=True, **options)
    except (OSError, ValueError) as exc:
        return _format_job_result(store.finish(directory, state, "failed", str(exc)))
    # The worker owns state.json after spawn. Never overwrite it with a stale pending snapshot.
    if os.name != "nt":
        threading.Thread(target=proc.wait, daemon=True).start()
    return _format_job_result(_wait_disk_job_with_progress(jid, wait_seconds, req_id, progress_token))


def _handle_job_status(
    arguments: dict[str, Any],
    *,
    req_id: Any,
    progress_token: Any,
) -> dict[str, Any]:
    job_id_raw = arguments.get("job_id")
    if not isinstance(job_id_raw, str) or not job_id_raw.strip():
        snaps = store.list_job_states()
        if not snaps:
            return _text_result("No jobs recorded on disk.", is_error=False)
        active_cnt = sum(1 for s in snaps if s.get("status") in store.ACTIVE)
        lines = [f"GPT Jobs (active={active_cnt}, total={len(snaps)}):"]
        for s in snaps:
            tid = s.get("thread_id") or "-"
            last_ev = (s.get("recent_events") or ["-"])[-1]
            scope_txt = f" | scope={s['scope']}" if s.get("scope") else ""
            lines.append(
                f"- {s['job_id']} | {s['status']} | mode={s['mode']} | "
                f"elapsed={s['elapsed_s']}s | idle={s['idle_s']}s | thread_id={tid}{scope_txt} | "
                f"output_file={s.get('response_file', '-')} | last={last_ev}"
            )
        return _text_result("\n".join(lines), is_error=False)

    job_id = job_id_raw.strip()
    wait_seconds = _clamp_int(arguments.get("wait_seconds"), 30, 0, 60)
    snap = _wait_disk_job_with_progress(job_id, wait_seconds, req_id, progress_token)
    return _format_job_result(snap, full_output=arguments.get("full_output", False))


def _handle_job_cancel(arguments: dict[str, Any]) -> dict[str, Any]:
    job_id_raw = arguments.get("job_id")
    if not isinstance(job_id_raw, str) or not job_id_raw.strip():
        return _text_result("ERROR: Missing required parameter: job_id", is_error=True)
    job_id = job_id_raw.strip()
    snap = store.cancel_job(job_id)
    if snap is None:
        return _text_result(f"ERROR: Unknown job_id: {job_id}", is_error=True)
    return _format_job_result(snap, from_cancel=True)


def _handle_tool_call(
    name: str,
    arguments: dict[str, Any],
    *,
    req_id: Any,
    progress_token: Any,
) -> dict[str, Any]:
    if name == "gpt_quota":
        return _handle_quota(arguments)
    if name == "gpt_reset_quota":
        return _handle_reset_quota(arguments)
    if name == "gpt_models":
        return _handle_models()
    if name in ("gpt_ask", "gpt_edit", "gpt_review"):
        raw_prompt = arguments.get("prompt")
        prompt = raw_prompt if isinstance(raw_prompt, str) else ""
        scope = arguments.get("scope")
        acceptance = arguments.get("acceptance")
        blocked, warning = _check_granularity(
            prompt, scope, acceptance, arguments.get("allow_large_task", False) is True,
            store.load_usage_config(),
        )
        if blocked is not None:
            return blocked
        headers = []
        for label, value in (("范围边界", scope), ("验收标准", acceptance)):
            if isinstance(value, str) and value.strip():
                headers.append(f"【{label}】{value.strip()}")
        # Preserve required-prompt validation for ask/edit when only metadata is supplied.
        if headers and (prompt.strip() or name == "gpt_review"):
            arguments = dict(arguments)
            arguments["prompt"] = "\n".join(headers) + "\n请严格遵守 Gemini 划定的范围边界和验收标准。\n\n" + prompt
        result = _handle_start_job(name, arguments, req_id=req_id, progress_token=progress_token)
        if warning:
            result["content"][0]["text"] = warning + "\n\n" + result["content"][0]["text"]
        return result
    if name == "gpt_job_status":
        return _handle_job_status(arguments, req_id=req_id, progress_token=progress_token)
    if name == "gpt_job_output":
        jid = arguments.get("job_id", "")
        page = store.read_job_output(jid, _nonneg_int(arguments.get("offset"), 0),
                                     _nonneg_int(arguments.get("limit"), 20000))
        if page["ok"] and arguments.get("include_events"):
            page["events"] = store.read_job_events(jid, 40)
        return _tool_result(page, not page["ok"])
    if name == "gpt_job_cancel":
        return _handle_job_cancel(arguments)
    if name == "gemini_ask":
        res = gemini_key_client.call_gemini_ask(
            prompt=str(arguments.get("prompt") or ""),
            files=arguments.get("files") if isinstance(arguments.get("files"), list) else None,
            model=str(arguments.get("model") or "").strip() or None,
            system_instruction=str(arguments.get("system_instruction") or "").strip() or None,
            temperature=arguments.get("temperature") if isinstance(arguments.get("temperature"), (int, float)) else None,
        )
        if not res.get("ok"):
            return _text_result(f"ERROR: {res.get('error', 'Gemini API Key 调用失败')}", is_error=True)
        u = res.get("usage") or {}
        header = f"[Gemini API Key | {res.get('model')} | in={u.get('input_tokens', 0)} out={u.get('output_tokens', 0)}]"
        warn = f"\nWarnings: {'; '.join(res['warnings'])}" if res.get("warnings") else ""
        return _text_result(f"{header}{warn}\n\n{res.get('text', '')}", is_error=False)
    if name == "gpt_api_agent":
        res = gpt_api_agent.run_agent(
            cwd=str(arguments.get("cwd") or ""),
            prompt=str(arguments.get("prompt") or ""),
            mode=str(arguments.get("mode") or "ask"),
            model=str(arguments.get("model") or "").strip() or None,
            max_turns=arguments.get("max_turns") if isinstance(arguments.get("max_turns"), int) else None,
        )
        if not res.get("ok"):
            return _text_result(f"ERROR: {res.get('error', 'gpt_api_agent 调用失败')}", is_error=True)
        u = res.get("usage") or {}
        header = (
            f"[GPT API Agent | {res.get('model')} | mode={res.get('mode')} | "
            f"turns={res.get('turns')} | tools={res.get('tool_calls')} | {res.get('latency_ms', 0)}ms | "
            f"in={u.get('input_tokens', 0)} out={u.get('output_tokens', 0)}]"
        )
        mods = f"\nModified: {', '.join(res['modified_files'])}" if res.get("modified_files") else ""
        return _text_result(f"{header}{mods}\n\n{res.get('text', '')}", is_error=False)
    if name == "gpt_api_swarm":
        raw_tasks = arguments.get("tasks")
        tasks = [t for t in raw_tasks if isinstance(t, dict)] if isinstance(raw_tasks, list) else []
        res = gpt_api_agent.run_swarm(cwd=str(arguments.get("cwd") or ""), tasks=tasks)
        if "error" in res and not res.get("results"):
            return _text_result(f"ERROR: {res['error']}", is_error=True)
        u = res.get("usage") or {}
        lines = [
            f"[GPT API Swarm | tasks={res.get('succeeded', 0)}/{res.get('total_tasks', 0)} ok | "
            f"{res.get('latency_ms', 0)}ms | in={u.get('input_tokens', 0)} out={u.get('output_tokens', 0)}]"
        ]
        if res.get("modified_files"):
            lines.append(f"Modified: {', '.join(res['modified_files'])}")
        for item in res.get("results") or []:
            iu = item.get("usage") or {}
            status = "OK" if item.get("ok") else f"ERR: {item.get('error', 'failed')}"
            lines.append(
                f"\n### [{item.get('role')}] ({status} | {item.get('mode', 'ask')} | "
                f"turns={item.get('turns', 0)} | tools={item.get('tool_calls', 0)} | "
                f"{item.get('latency_ms', 0)}ms | in={iu.get('input_tokens', 0)} out={iu.get('output_tokens', 0)})"
            )
            if item.get("modified_files"):
                lines.append(f"Modified: {', '.join(item['modified_files'])}")
            lines.append(item.get("text") or item.get("error") or "")
        return _text_result("\n".join(lines), is_error=not res.get("ok"))
    raise KeyError(f"Unknown tool: {name}")


def _handle_notification(method: str, params: dict[str, Any]) -> None:
    if method == "notifications/cancelled":
        req_id = params.get("requestId")
        if req_id is not None:
            with _WAITS_LOCK:
                ev = _ACTIVE_WAITS.get(req_id)
            if ev is not None:
                ev.set()


def _execute_tool_request(req_id: Any, params: dict[str, Any]) -> None:
    tool_name = params.get("name")
    arguments = params.get("arguments")
    meta = params.get("_meta")
    progress_token = meta.get("progressToken") if isinstance(meta, dict) else None

    if not isinstance(tool_name, str) or not tool_name:
        _write_message(_jsonrpc_error(req_id, -32602, "Invalid params: missing tool name"))
        return
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        _write_message(_jsonrpc_error(req_id, -32602, "Invalid params: arguments must be an object"))
        return

    try:
        result = _handle_tool_call(tool_name, arguments, req_id=req_id, progress_token=progress_token)
    except KeyError as exc:
        _write_message(_jsonrpc_error(req_id, -32602, str(exc)))
        return
    except Exception as exc:
        _write_message(_jsonrpc_result(req_id, _tool_result({"ok": False, "error": str(exc)}, is_error=True)))
        return
    _write_message(_jsonrpc_result(req_id, result))


def main() -> int:
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=16)
    try:
        while True:
            raw_line = sys.stdin.buffer.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                _log(f"JSON parse error: {exc}")
                _write_message(_jsonrpc_error(None, -32700, f"Parse error: {exc}"))
                continue

            if not isinstance(msg, dict):
                _write_message(_jsonrpc_error(None, -32600, "Invalid Request"))
                continue

            method = str(msg.get("method") or "")
            req_id = msg.get("id")
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

            if "id" not in msg or req_id is None:
                _handle_notification(method, params)
                continue

            if method == "initialize":
                proto = params.get("protocolVersion")
                protocol_version = proto if isinstance(proto, str) and proto else DEFAULT_PROTOCOL_VERSION
                _write_message(
                    _jsonrpc_result(
                        req_id,
                        {
                            "protocolVersion": protocol_version,
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                        },
                    )
                )
            elif method == "ping":
                _write_message(_jsonrpc_result(req_id, {}))
            elif method == "tools/list":
                _write_message(_jsonrpc_result(req_id, {"tools": TOOLS}))
            elif method == "tools/call":
                executor.submit(_execute_tool_request, req_id, params)
            else:
                _write_message(_jsonrpc_error(req_id, -32601, f"Method not found: {method}"))
    finally:
        executor.shutdown(wait=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
