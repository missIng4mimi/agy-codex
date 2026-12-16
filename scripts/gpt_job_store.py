"""Durable job records shared by the worker, MCP server and Stop hook."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from collections import deque
from contextlib import suppress
from pathlib import Path
from typing import Any

ACTIVE = ("pending", "running")


def get_data_dir() -> Path:
    root = Path(os.getenv("GPT_COMMANDER_DATA_DIR") or os.getenv("PLUGIN_DATA")
                or Path.home() / ".gemini" / "antigravity" / "plugin_data" / "agy-codex").resolve()
    (root / "jobs").mkdir(parents=True, exist_ok=True)
    return root


def get_jobs_dir() -> Path:
    return get_data_dir() / "jobs"


def _directory(job_id: str) -> Path | None:
    if not isinstance(job_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", job_id):
        return None
    path = get_jobs_dir() / job_id
    try:
        if path.resolve() != path:
            return None
        for name in ("state.json", "output.md", "events.jsonl", "prompt.md", "cancel.flag"):
            if (path / name).is_symlink():
                return None
    except (OSError, RuntimeError):
        return None
    return path


def is_pid_alive(pid: int | None) -> bool:
    if type(pid) is not int or not 0 < pid <= 0x7fffffff:
        return False
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            code = ctypes.c_ulong()
            if not kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
                return ctypes.get_last_error() == 5
            return code.value == 259
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def kill_pid_tree(pid: int | None) -> None:
    if not pid or pid <= 0 or pid == os.getpid():
        return
    with suppress(OSError, subprocess.TimeoutExpired):
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], timeout=5,
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            target = -pid if os.getpgid(pid) == pid else pid
            os.kill(target, signal.SIGTERM)
            time.sleep(0.15)
            os.kill(target, signal.SIGKILL)


def atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline="") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        for attempt in range(7):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 6:
                    raise
                time.sleep(0.02)
    finally:
        tmp.unlink(missing_ok=True)


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False))


def append_event_jsonl(
    events_path: Path,
    elapsed_s: float,
    text: str,
    detail: dict[str, Any] | None = None,
) -> None:
    event: dict[str, Any] = dict(ts=time.time(), elapsed_s=round(elapsed_s, 1), text=text)
    if detail:
        event["detail"] = detail
    with events_path.open("a", encoding="utf-8") as out:
        out.write(json.dumps(event, ensure_ascii=False) + "\n")
        out.flush()


def _normalize_cwd_key(cwd: str) -> str:
    try:
        resolved = str(Path(cwd).resolve())
    except OSError:
        resolved = str(cwd)
    norm = resolved.replace("\\", "/").rstrip("/")
    return norm.lower() if os.name == "nt" else norm


def compute_prompt_hash(
    mode: str,
    cwd: str,
    prompt: str,
    scope: str = "",
    resume: str = "",
) -> str:
    payload = "\n".join([
        mode.strip().lower(),
        _normalize_cwd_key(cwd),
        " ".join(prompt.split()),
        " ".join(scope.split()),
        resume.strip(),
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def check_active_job_conflicts(
    mode: str,
    cwd: str,
    prompt: str,
    *,
    scope: str = "",
    worktree: bool = False,
    resume: str = "",
    max_concurrent: int = 3,
) -> dict[str, Any] | None:
    target_hash = compute_prompt_hash(mode, cwd, prompt, scope=scope, resume=resume)
    target_cwd = _normalize_cwd_key(cwd)
    target_resume = resume.strip()
    active_jobs: list[dict[str, Any]] = []
    for job in list_job_states(limit=50, reconcile=True):
        if job.get("status") not in ACTIVE:
            continue
        pid = job.get("worker_pid")
        if pid is not None and not is_pid_alive(pid):
            continue
        active_jobs.append(job)

    for job in active_jobs:
        if target_hash and job.get("prompt_hash") == target_hash:
            return {"conflict": "duplicate", "existing": job}
        if target_resume and (
            job.get("resume") == target_resume or job.get("thread_id") == target_resume
        ):
            return {"conflict": "duplicate", "existing": job}

    if mode == "edit" and not worktree:
        for job in active_jobs:
            if (
                job.get("mode") == "edit"
                and not job.get("worktree")
                and _normalize_cwd_key(str(job.get("cwd") or "")) == target_cwd
            ):
                return {"conflict": "workspace_write_conflict", "existing": job}

    if len(active_jobs) >= max(1, int(max_concurrent)):
        return {
            "conflict": "concurrency_limit",
            "active_jobs": active_jobs,
            "limit": max(1, int(max_concurrent)),
        }
    return None


def create_job_dir(mode: str, cwd: str, prompt: str, model: str = "", effort: str = "low",
                   timeout: int = 0, idle_timeout: int = 300,
                   check_interval: int = 30, *, scope: str = "", worktree: bool = False,
                   resume: str = "", prompt_hash: str = "") -> tuple[str, Path, dict[str, Any]]:
    job_id = "gpt-" + uuid.uuid4().hex[:16]
    directory = get_jobs_dir() / job_id
    directory.mkdir(mode=0o700)
    atomic_write_text(directory / "prompt.md", prompt)
    now = time.time()
    effective_hash = prompt_hash or compute_prompt_hash(mode, cwd, prompt, scope=scope, resume=resume)
    state = dict(
        job_id=job_id, ok=False, status="pending", returncode=None, mode=mode, cwd=str(cwd),
        model=model, effort=effort, timeout=timeout, idle_timeout=idle_timeout,
        check_interval=check_interval, created_at=now, updated_at=now, started_at=None,
        finished_at=None, last_activity_at=None, elapsed_s=0.0, idle_s=0.0,
        worker_pid=None, codex_pid=None, thread_id="", prompt_preview=" ".join(prompt.split())[:240],
        scope=scope, worktree=bool(worktree), resume=resume, prompt_hash=effective_hash,
        recent_events=[], files_changed=[], errors=[], usage={}, response_chars=0, response_preview="",
        response_file=str(directory / "output.md"), events_file=str(directory / "events.jsonl"),
        prompt_file=str(directory / "prompt.md"),
    )
    atomic_write_json(directory / "state.json", state)
    return job_id, directory, state


def _read(directory: Path) -> dict[str, Any] | None:
    try:
        state = json.loads((directory / "state.json").read_text(encoding="utf-8"))
        if isinstance(state, dict) and state.get("job_id") == directory.name and state.get("status"):
            return state
    except (OSError, ValueError):
        pass
    return None


def _times(state, now):
    start = state.get("started_at")
    if start:
        state["elapsed_s"] = round(max(0., now - float(start)), 1)
        state["idle_s"] = round(max(0., now - float(state.get("last_activity_at") or start)), 1)


def finish(directory, state, status, error=""):
    now = time.time()
    _times(state, now)
    state.update(status=status, ok=status == "completed", finished_at=now, updated_at=now)
    if error:
        state.setdefault("errors", []).append(error)
    atomic_write_json(directory / "state.json", state)
    return state


def load_job_state(job_id: str, *, reconcile: bool = True) -> dict[str, Any] | None:
    directory = _directory(job_id)
    state = _read(directory) if directory else None
    if not reconcile or not state or state["status"] not in ACTIVE:
        return state
    now = time.time()
    _times(state, now)
    pid = state.get("worker_pid")
    created = float(state.get("created_at") or 0)
    if pid and now - float(state.get("started_at") or created) > 3 and not is_pid_alive(pid):
        state = _read(directory)
        if not state or state["status"] not in ACTIVE or state.get("worker_pid") != pid:
            return state
        if (directory / "cancel.flag").exists():
            return finish(directory, state, "cancelled", "" if state.get("errors") else "任务已取消（worker 已退出）")
        if state.get("returncode") == 0:
            return finish(directory, state, "completed")
        return finish(directory, state, "failed", "" if state.get("errors") else
                      "Worker 进程已意外退出，已从磁盘保留已生成内容。")
    if pid is None and now - created > 15:
        state = _read(directory)
        if state and state["status"] in ACTIVE and state.get("worker_pid") is None:
            return finish(directory, state, "failed", "Worker 启动超时（未上报 PID）。")
    return state


def list_job_states(limit: int = 50, *, reconcile: bool = True) -> list[dict[str, Any]]:
    states = [s for path in get_jobs_dir().iterdir() if path.is_dir()
              if (s := load_job_state(path.name, reconcile=reconcile))]
    return sorted(states, key=lambda s: s.get("created_at", 0), reverse=True)[:max(0, limit)]


def read_job_output(job_id: str, offset: int = 0, limit: int = 24000) -> dict[str, Any]:
    directory = _directory(job_id)
    if not directory or not _read(directory):
        return dict(ok=False, job_id=job_id, error="Unknown job_id")
    path = directory / "output.md"
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    offset = max(0, offset)
    content = text[offset:offset + max(1, limit)]
    return dict(ok=True, job_id=job_id, total_chars=len(text), offset=offset,
                returned_chars=len(content), has_more=offset + len(content) < len(text),
                content=content, output_file=str(path))


def read_job_events(job_id: str, tail: int = 50) -> list[dict[str, Any]]:
    directory = _directory(job_id)
    events = deque(maxlen=max(0, tail))
    if directory:
        with suppress(FileNotFoundError):
            with (directory / "events.jsonl").open(encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    with suppress(ValueError):
                        event = json.loads(line)
                        if isinstance(event, dict):
                            events.append(event)
    return list(events)


def cancel_job(job_id: str, reason: str = "用户主动终止任务。") -> dict[str, Any] | None:
    state = load_job_state(job_id)
    if not state or state["status"] not in ACTIVE:
        return state
    directory = _directory(job_id)
    atomic_write_text(directory / "cancel.flag", reason)
    # Let the worker terminate its own child and drain the output pipe first.
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        state = _read(directory) or state
        if state["status"] not in ACTIVE:
            return state
        if state.get("worker_pid") and not is_pid_alive(state["worker_pid"]):
            break
        time.sleep(.05)
    if is_pid_alive(state.get("worker_pid")):
        if os.name != "nt" and is_pid_alive(state.get("codex_pid")):
            kill_pid_tree(state["codex_pid"])
        kill_pid_tree(state["worker_pid"])
        if is_pid_alive(state["worker_pid"]):
            return load_job_state(job_id)
    state = _read(directory) or state
    if state["status"] in ACTIVE:
        return finish(directory, state, "cancelled", reason)
    return state


def prune_old_jobs(max_keep: int = 100) -> None:
    finished = [s for s in list_job_states(2**31) if s["status"] not in ACTIVE]
    finished.sort(key=lambda s: s.get("finished_at") or s["created_at"], reverse=True)
    for state in finished[max(0, max_keep):]:
        directory = _directory(state["job_id"])
        if directory and directory.parent == get_jobs_dir():
            shutil.rmtree(directory, ignore_errors=True)


DEFAULT_MODEL = "gpt-6.3-astra"
DEFAULT_EFFORT = "low"
VALID_EFFORTS = ("low", "medium", "high", "xhigh")

DEFAULT_USAGE_CONFIG: dict[str, Any] = {
    "quota_poll_interval_s": 300,
    "soft_warn_percent": 20,
    "hard_stop_percent": 0,
    "auto_downgrade_effort": False,
    "enforce_codex_edit": False,
    "enforce_codex_read": False,
    "enforce_codex_cmd": False,
    "max_direct_reads": 0,
    "max_hotfix_chars": 12,
    "granularity_mode": "warn",  # "off" | "warn" | "strict"
    "max_prompt_chars": 1800,
    "max_subtasks_per_call": 3,
    "max_concurrent_jobs": 3,
    "default_model": DEFAULT_MODEL,
    "default_effort": DEFAULT_EFFORT,
}


def _clamp_num(raw: Any, default: int, lo: int, hi: int) -> int:
    if raw is None or isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return default
    return max(lo, min(hi, int(raw)))


def is_allowed_model(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    cleaned = value.strip()
    return bool(cleaned) and cleaned.lower() != "default"


def filter_allowed_models(models: list[str]) -> list[str]:
    return list(dict.fromkeys(m.strip() for m in models if is_allowed_model(m))) or [DEFAULT_MODEL]


def _normalize_model(value: Any) -> str:
    return value.strip() if is_allowed_model(value) else DEFAULT_MODEL


def _normalize_effort(raw: Any) -> str:
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in VALID_EFFORTS:
            return val
    return DEFAULT_EFFORT


def _normalize_config_int(raw: Any, default: int, minimum: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < minimum:
        return default
    return raw


def normalize_usage_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    return {
        **DEFAULT_USAGE_CONFIG,
        **src,
        "quota_poll_interval_s": _clamp_num(src.get("quota_poll_interval_s"), 300, 60, 3600),
        "soft_warn_percent": _clamp_num(src.get("soft_warn_percent"), 20, 0, 80),
        "hard_stop_percent": _clamp_num(src.get("hard_stop_percent"), 0, 0, 50),
        "auto_downgrade_effort": bool(src.get("auto_downgrade_effort", False)),
        "enforce_codex_edit": bool(src.get("enforce_codex_edit", False)),
        "enforce_codex_read": bool(src.get("enforce_codex_read", False)),
        "enforce_codex_cmd": bool(src.get("enforce_codex_cmd", False)),
        "max_direct_reads": _normalize_config_int(src.get("max_direct_reads"), 0, 0),
        "max_hotfix_chars": _normalize_config_int(src.get("max_hotfix_chars"), 12, 0),
        "granularity_mode": src.get("granularity_mode")
        if src.get("granularity_mode") in ("off", "warn", "strict") else "warn",
        "max_prompt_chars": _normalize_config_int(src.get("max_prompt_chars"), 1800, 1),
        "max_subtasks_per_call": _normalize_config_int(src.get("max_subtasks_per_call"), 3, 1),
        "max_concurrent_jobs": _clamp_num(src.get("max_concurrent_jobs"), 3, 1, 10),
        "default_model": _normalize_model(src.get("default_model")),
        "default_effort": _normalize_effort(src.get("default_effort")),
    }


def load_usage_config() -> dict[str, Any]:
    path = get_data_dir() / "usage_config.json"
    with suppress(OSError, ValueError):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return normalize_usage_config(data)
    return dict(DEFAULT_USAGE_CONFIG)


def save_usage_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    cfg = normalize_usage_config(raw)
    atomic_write_json(get_data_dir() / "usage_config.json", cfg)
    return cfg


def load_quota_cache() -> dict[str, Any] | None:
    path = get_data_dir() / "quota_cache.json"
    with suppress(OSError, ValueError):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("quota"), dict):
            return data
    return None


def save_quota_cache(quota: dict[str, Any], poll_interval_s: int | None = None) -> dict[str, Any]:
    now = time.time()
    interval = _clamp_num(poll_interval_s, load_usage_config()["quota_poll_interval_s"], 60, 3600)
    prev = load_quota_cache() or {}
    history = list(prev.get("history") or []) if isinstance(prev.get("history"), list) else []
    wins = quota.get("windows") if isinstance(quota.get("windows"), list) else []
    w5 = next((w for w in wins if isinstance(w, dict) and w.get("window_minutes") == 300), None)
    w7 = next((w for w in wins if isinstance(w, dict) and w.get("window_minutes") == 10080), None)
    if quota.get("ok") and (w5 or w7):
        history.append({
            "ts": round(now, 1),
            "rem_5h": w5.get("remaining_percent") if w5 else None,
            "rem_7d": w7.get("remaining_percent") if w7 else None,
        })
        history = history[-48:]
    payload = {
        "quota": quota,
        "fetched_at": round(now, 1),
        "next_poll_at": round(now + interval, 1),
        "poll_interval_s": interval,
        "history": history,
    }
    atomic_write_json(get_data_dir() / "quota_cache.json", payload)
    return payload


def compute_usage_summary(limit: int = 200) -> dict[str, Any]:
    now_lt = time.localtime()
    day_start = time.mktime((now_lt.tm_year, now_lt.tm_mon, now_lt.tm_mday, 0, 0, 0, 0, 0, -1))
    states = list_job_states(limit=limit, reconcile=False)
    today_jobs = running_jobs = 0
    today_in = today_out = total_in = total_out = 0
    for s in states:
        if s.get("status") in ACTIVE:
            running_jobs += 1
        created = float(s.get("created_at") or 0)
        usage = s.get("usage") if isinstance(s.get("usage"), dict) else {}
        in_tok = int(usage.get("input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or 0)
        total_in += in_tok
        total_out += out_tok
        if created >= day_start:
            today_jobs += 1
            today_in += in_tok
            today_out += out_tok
    return {
        "today_jobs": today_jobs,
        "total_jobs": len(states),
        "running_jobs": running_jobs,
        "today_input_tokens": today_in,
        "today_output_tokens": today_out,
        "total_input_tokens": total_in,
        "total_output_tokens": total_out,
    }


def _load_hook_state() -> dict[str, Any]:
    path = get_data_dir() / "hook_state.json"
    now = time.time()
    with suppress(OSError, ValueError):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                k: v for k, v in data.items()
                if isinstance(v, dict) and (now - float(v.get("ts") or 0)) < 7200
            }
    return {}


def reset_turn_read_count(conv_id: str) -> None:
    cid = (conv_id or "default").strip() or "default"
    state = _load_hook_state()
    state[cid] = {"ts": time.time(), "reads": []}
    atomic_write_json(get_data_dir() / "hook_state.json", state)


def increment_turn_read_count(conv_id: str, path: str) -> int:
    cid = (conv_id or "default").strip() or "default"
    norm = path.replace("\\", "/").lower()
    state = _load_hook_state()
    entry = state.get(cid) if isinstance(state.get(cid), dict) else {"ts": time.time(), "reads": []}
    reads = list(entry.get("reads") or [])
    if norm not in reads:
        reads.append(norm)
    state[cid] = {"ts": time.time(), "reads": reads[-50:]}
    atomic_write_json(get_data_dir() / "hook_state.json", state)
    return len(reads)


if __name__ == "__main__":
    import sys

    action = sys.argv[1]
    if action == "stats":
        print(json.dumps(compute_usage_summary()))
    else:
        job_id = sys.argv[2]
        handler = {"cancel": cancel_job, "status": load_job_state}[action]
        print(json.dumps(handler(job_id)))
