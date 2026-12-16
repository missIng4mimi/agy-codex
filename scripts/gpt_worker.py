#!/usr/bin/env python3
"""Antigravity -> OpenAI Codex CLI (GPT quota) worker wrapper.

Discovers local codex.exe dynamically, handles proxy/UTF-8 stdin cleanly without
hanging, and supports ask (read-only), edit (workspace-write), review, and resume modes.
"""

from __future__ import annotations

import argparse
import collections
import glob
import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

if __package__:
    from . import gpt_job_store as store
else:
    import gpt_job_store as store

_CODEX_BINARY_CACHE: str | None = None
_CODEX_CACHE_LOCK = threading.Lock()


def _is_port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def find_codex_binary(use_cache: bool = False) -> str | None:
    global _CODEX_BINARY_CACHE
    if use_cache:
        with _CODEX_CACHE_LOCK:
            if _CODEX_BINARY_CACHE and os.path.isfile(_CODEX_BINARY_CACHE):
                return _CODEX_BINARY_CACHE

    found: str | None = None
    env_path = os.environ.get("CODEX_CLI_PATH", "").strip()
    if env_path and os.path.isfile(env_path):
        found = env_path
    else:
        which = shutil.which("codex")
        if which and os.path.isfile(which):
            found = which
        elif os.name == "nt":
            matches = sorted(
                glob.glob(r"C:\Program Files\WindowsApps\OpenAI.Codex_*\app\resources\codex.exe"),
                reverse=True,
            )
            for m in matches:
                if os.path.isfile(m):
                    found = m
                    break
            if not found:
                try:
                    proc = subprocess.run(
                        [
                            "powershell",
                            "-NoProfile",
                            "-Command",
                            "(Get-AppxPackage -Name '*Codex*' -ErrorAction SilentlyContinue | "
                            "Sort-Object Version -Descending | "
                            "ForEach-Object { Join-Path $_.InstallLocation 'app\\resources\\codex.exe' } | "
                            "Where-Object { Test-Path $_ } | Select-Object -First 1)",
                        ],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        timeout=10,
                    )
                    candidate = proc.stdout.strip()
                    if candidate and os.path.isfile(candidate):
                        found = candidate
                except Exception:
                    pass

    if found:
        with _CODEX_CACHE_LOCK:
            _CODEX_BINARY_CACHE = found
    return found


def kill_process_tree(proc: subprocess.Popen[Any] | None) -> None:
    """Terminate a process and all of its descendant child processes."""
    if proc is None or proc.poll() is not None:
        return
    store.kill_pid_tree(proc.pid)
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=2)
    except Exception:
        pass


def list_cached_models() -> list[str]:
    cache_path = Path.home() / ".codex" / "models_cache.json"
    if not cache_path.is_file():
        return []
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        items = data if isinstance(data, list) else data.get("models", [])
        out: list[str] = []
        for item in items:
            if isinstance(item, dict):
                slug = item.get("slug") or item.get("id")
                if isinstance(slug, str) and slug:
                    out.append(slug)
        return store.filter_allowed_models(out)
    except Exception:
        return []


def build_env(proxy: str | None, no_proxy: bool) -> dict[str, str]:
    env = os.environ.copy()
    if no_proxy:
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
            env.pop(k, None)
        return env

    effective = proxy
    if not effective and not env.get("HTTPS_PROXY") and not env.get("https_proxy"):
        if _is_port_open("127.0.0.1", 7890):
            effective = "http://127.0.0.1:7890"
    if effective:
        env["HTTP_PROXY"] = effective
        env["HTTPS_PROXY"] = effective
        env.setdefault("NO_PROXY", "127.0.0.1,localhost")
    return env


def read_prompt(args: argparse.Namespace) -> str:
    if args.prompt_file:
        return Path(args.prompt_file).read_text(encoding="utf-8").strip()
    if args.prompt == "-":
        return sys.stdin.read().strip()
    if args.prompt:
        return args.prompt.strip()
    return ""


def _window_label(minutes: int | None) -> str:
    if not minutes:
        return "限额窗口"
    if minutes == 300:
        return "5小时窗口"
    if minutes == 10080:
        return "7天窗口"
    if minutes % 1440 == 0:
        return f"{minutes // 1440}天窗口"
    if minutes % 60 == 0:
        return f"{minutes // 60}小时窗口"
    return f"{minutes}分钟窗口"


def _format_duration_human(seconds: float) -> str:
    secs = max(0, int(seconds))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    parts: list[str] = []
    if days:
        parts.append(f"{days}天")
    if hours:
        parts.append(f"{hours}小时")
    if mins or not parts:
        parts.append(f"{mins}分")
    return "".join(parts)


def _normalize_window(raw: dict | None, now_ts: float) -> dict[str, object] | None:
    if not isinstance(raw, dict):
        return None
    used = raw.get("usedPercent")
    if used is None:
        used = raw.get("used_percent")
    if used is None:
        return None
    used_f = float(used)
    mins = raw.get("windowDurationMins")
    if mins is None:
        mins = raw.get("window_minutes")
    mins_i = int(mins) if mins is not None else None
    resets_at = raw.get("resetsAt")
    if resets_at is None:
        resets_at = raw.get("resets_at")
    resets_i = int(resets_at) if resets_at is not None else None
    remaining = round(max(0.0, 100.0 - used_f), 1)
    resets_local = (
        datetime.fromtimestamp(resets_i).strftime("%Y-%m-%d %H:%M:%S")
        if resets_i is not None
        else None
    )
    resets_human = _format_duration_human(resets_i - now_ts) if resets_i is not None else None
    return {
        "label": _window_label(mins_i),
        "window_minutes": mins_i,
        "used_percent": round(used_f, 1),
        "remaining_percent": remaining,
        "resets_at": resets_i,
        "resets_at_local": resets_local,
        "resets_in_human": resets_human,
    }


def _normalize_rate_limit_payload(
    rate_limits: dict,
    *,
    source: str,
    allowed: bool,
    reset_credits_available: int = 0,
    buckets_raw: dict | None = None,
    live_error: str | None = None,
) -> dict[str, object]:
    now_ts = time.time()
    windows: list[dict[str, object]] = []
    for key in ("primary", "secondary"):
        win = _normalize_window(rate_limits.get(key), now_ts)
        if win is not None:
            windows.append(win)

    spend_reached = bool(rate_limits.get("spendControlReached") or rate_limits.get("spend_control_reached"))
    reached_type = rate_limits.get("rateLimitReachedType") or rate_limits.get("rate_limit_reached_type")
    effective_allowed = bool(allowed) and not spend_reached and reached_type is None

    min_rem = min((float(w["remaining_percent"]) for w in windows), default=(100.0 if effective_allowed else 0.0))
    if not effective_allowed or min_rem <= 0.0:
        recommendation = "exhausted"
    elif min_rem < 20.0:
        recommendation = "low"
    else:
        recommendation = "ready"

    raw_credits = rate_limits.get("credits")
    credits = {
        "has_credits": bool(raw_credits.get("hasCredits") if isinstance(raw_credits, dict) and "hasCredits" in raw_credits else (raw_credits.get("has_credits") if isinstance(raw_credits, dict) else False)),
        "unlimited": bool(raw_credits.get("unlimited") if isinstance(raw_credits, dict) else False),
        "balance": str(raw_credits.get("balance", "0")) if isinstance(raw_credits, dict) else "0",
    }

    buckets: dict[str, object] = {}
    if isinstance(buckets_raw, dict):
        for b_id, b_obj in buckets_raw.items():
            if not isinstance(b_obj, dict):
                continue
            b_wins = []
            for key in ("primary", "secondary"):
                w = _normalize_window(b_obj.get(key), now_ts)
                if w is not None:
                    b_wins.append(w)
            buckets[str(b_id)] = {
                "limit_name": b_obj.get("limitName") or b_obj.get("limit_name"),
                "plan_type": b_obj.get("planType") or b_obj.get("plan_type"),
                "windows": b_wins,
            }

    out: dict[str, object] = {
        "ok": True,
        "source": source,
        "plan_type": rate_limits.get("planType") or rate_limits.get("plan_type"),
        "allowed": effective_allowed,
        "rate_limit_reached_type": reached_type,
        "min_remaining_percent": min_rem,
        "windows": windows,
        "credits": credits,
        "reset_credits_available": reset_credits_available,
        "recommendation": recommendation,
    }
    if len(buckets) > 1:
        out["buckets"] = buckets
    if live_error:
        out["live_error"] = live_error
    return out


def _probe_quota_from_sessions(live_error: str | None = None) -> dict[str, object]:
    sessions_dir = Path.home() / ".codex" / "sessions"
    files = sorted(sessions_dir.glob("**/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True) if sessions_dir.is_dir() else []
    for path in files[:10]:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            if "rate_limits" not in line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            payload = obj.get("payload")
            if isinstance(payload, dict) and isinstance(payload.get("rate_limits"), dict):
                rl = payload["rate_limits"]
                return _normalize_rate_limit_payload(
                    rl,
                    source="local_session_cache",
                    allowed=rl.get("rate_limit_reached_type") is None,
                    live_error=live_error,
                )
    return {
        "ok": False,
        "source": "unavailable",
        "allowed": False,
        "min_remaining_percent": 0.0,
        "windows": [],
        "recommendation": "exhausted",
        "error": live_error or "未获取到实时或缓存额度信息，请先检查 Codex 登录与网络代理。",
    }


def probe_quota(codex: str, env: dict[str, str], timeout: int = 15) -> dict[str, object]:
    """Query Codex rate limits using 0 tokens via codex app-server stdio JSON-RPC."""
    msgs = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"clientInfo": {"name": "gpt-commander-probe", "version": "1.0.0"}},
        },
        {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": {}},
    ]
    payload = "\n".join(json.dumps(m) for m in msgs) + "\n"

    proc: subprocess.Popen[str] | None = None
    live_error: str | None = None
    try:
        proc = subprocess.Popen(
            [codex, "app-server", "--listen", "stdio://"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(payload)
        proc.stdin.flush()

        q: queue.Queue[str | None] = queue.Queue()

        def _reader() -> None:
            try:
                assert proc.stdout is not None
                for raw in proc.stdout:
                    q.put(raw)
            finally:
                q.put(None)

        threading.Thread(target=_reader, daemon=True).start()
        deadline = time.monotonic() + max(3, timeout)
        while time.monotonic() < deadline:
            remaining = max(0.1, deadline - time.monotonic())
            try:
                line = q.get(timeout=remaining)
            except queue.Empty:
                live_error = f"codex app-server 探针超时（>{timeout}s）"
                break
            if line is None:
                break
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == 2:
                if isinstance(msg.get("error"), dict):
                    live_error = str(msg["error"].get("message") or msg["error"])
                    break
                result = msg.get("result")
                if isinstance(result, dict) and isinstance(result.get("rateLimits"), dict):
                    reset_credits = result.get("rateLimitResetCredits")
                    reset_count = (
                        int(reset_credits.get("availableCount", 0))
                        if isinstance(reset_credits, dict) and reset_credits.get("availableCount") is not None
                        else 0
                    )
                    return _normalize_rate_limit_payload(
                        result["rateLimits"],
                        source="live_app_server",
                        allowed=bool(result.get("ordinaryUsageAllowed", True)),
                        reset_credits_available=reset_count,
                        buckets_raw=result.get("rateLimitsByLimitId"),
                    )
                live_error = "codex app-server 返回缺少 rateLimits 字段"
                break
    except Exception as exc:
        live_error = str(exc)
    finally:
        kill_process_tree(proc)

    return _probe_quota_from_sessions(live_error=live_error)


RESET_OUTCOME_MESSAGES: dict[str, str] = {
    "reset": "已成功使用 1 张额度重置券，可用额度窗口已重置。",
    "nothingToReset": "当前额度窗口暂不符合重置条件（无需重置或剩余额度过高）。",
    "noCredit": "当前账号没有可用的额度重置券。",
    "alreadyRedeemed": "该幂等键对应的重置请求已完成，无需重复提交。",
}


def consume_reset_credit(
    codex: str,
    env: dict[str, str],
    *,
    credit_id: str | None = None,
    idempotency_key: str | None = None,
    timeout: int = 20,
) -> dict[str, object]:
    """Redeem one Codex banked rate-limit reset credit via codex app-server stdio JSON-RPC."""
    import uuid as _uuid

    idem = (idempotency_key or "").strip() or str(_uuid.uuid4())
    params: dict[str, object] = {"idempotencyKey": idem}
    if credit_id:
        params["creditId"] = credit_id

    msgs = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"clientInfo": {"name": "gpt-commander-reset", "version": "1.0.0"}},
        },
        {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimitResetCredit/consume", "params": params},
    ]
    payload = "\n".join(json.dumps(m) for m in msgs) + "\n"

    proc: subprocess.Popen[str] | None = None
    try:
        proc = subprocess.Popen(
            [codex, "app-server", "--listen", "stdio://"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(payload)
        proc.stdin.flush()

        q: queue.Queue[str | None] = queue.Queue()

        def _reader() -> None:
            try:
                assert proc.stdout is not None
                for raw in proc.stdout:
                    q.put(raw)
            finally:
                q.put(None)

        threading.Thread(target=_reader, daemon=True).start()
        deadline = time.monotonic() + max(5, timeout)
        while time.monotonic() < deadline:
            remaining = max(0.1, deadline - time.monotonic())
            try:
                line = q.get(timeout=remaining)
            except queue.Empty:
                return {"ok": False, "error": f"codex app-server 重置请求超时（>{timeout}s）", "idempotency_key": idem}
            if line is None:
                break
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == 2:
                if isinstance(msg.get("error"), dict):
                    return {
                        "ok": False,
                        "error": str(msg["error"].get("message") or msg["error"]),
                        "idempotency_key": idem,
                    }
                result = msg.get("result")
                if isinstance(result, dict) and isinstance(result.get("outcome"), str):
                    outcome = result["outcome"]
                    out: dict[str, object] = {
                        "ok": outcome in ("reset", "alreadyRedeemed"),
                        "outcome": outcome,
                        "message": RESET_OUTCOME_MESSAGES.get(outcome, f"重置返回状态：{outcome}"),
                        "idempotency_key": idem,
                    }
                    if outcome == "reset":
                        out["quota"] = probe_quota(codex, env, timeout=min(timeout, 20))
                    return out
                return {"ok": False, "error": "codex app-server 返回缺少 outcome 字段", "idempotency_key": idem}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "idempotency_key": idem}
    finally:
        kill_process_tree(proc)

    return {"ok": False, "error": "codex app-server 提前退出，未收到重置响应", "idempotency_key": idem}


def format_quota_text(quota: dict[str, object]) -> str:
    if not quota.get("ok"):
        return f"GPT 额度探测失败：{quota.get('error', '未知错误')}"
    source_tag = "实时官方探针 (0 Token)" if quota.get("source") == "live_app_server" else "本机历史会话缓存"
    plan = quota.get("plan_type") or "unknown"
    status = "可用" if quota.get("allowed") else f"受限 ({quota.get('rate_limit_reached_type') or 'limit'})"
    lines = [
        f"GPT/Codex 额度状态 [{source_tag}] | 订阅: {plan} | 状态: {status} | 建议: {quota.get('recommendation')}"
    ]
    for w in quota.get("windows", []):  # type: ignore[union-attr]
        lines.append(
            f"- {w['label']}: 剩余 {w['remaining_percent']}% (已用 {w['used_percent']}%) | "
            f"重置: {w['resets_at_local']} (约 {w['resets_in_human']} 后)"
        )
    if quota.get("reset_credits_available"):
        lines.append(f"- 可用额度重置券: {quota['reset_credits_available']}")
    if quota.get("live_error"):
        lines.append(f"- 回退说明: {quota['live_error']}")
    return "\n".join(lines)


def run_check(codex: str | None) -> int:
    auth_file = Path.home() / ".codex" / "auth.json"
    info: dict[str, object] = {
        "codex_binary": codex,
        "codex_found": bool(codex),
        "auth_file_exists": auth_file.is_file(),
        "local_clash_proxy_7890": _is_port_open("127.0.0.1", 7890),
        "cached_models": list_cached_models(),
        "quota_hint": "运行 --quota 或 gpt_quota.py 可 0 Token 实时查询剩余额度",
    }
    if codex:
        try:
            ver = subprocess.run(
                [codex, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=10,
            )
            info["codex_version"] = ver.stdout.strip()
        except Exception as exc:
            info["codex_version_error"] = str(exc)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0 if (codex and auth_file.is_file()) else 1


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Run OpenAI Codex CLI (GPT quota) as an Antigravity worker.")
    p.add_argument("--check", action="store_true", help="Check Codex binary, auth file, proxy, and models.")
    p.add_argument("--list-models", action="store_true", help="Print cached model slugs and exit.")
    p.add_argument("--quota", action="store_true", help="Probe real-time GPT/Codex quota using 0 tokens and exit.")
    p.add_argument("--reset-quota", action="store_true", help="Consume one banked Codex rate-limit reset credit and exit.")
    p.add_argument("--credit-id", help="Optional specific reset credit ID to consume with --reset-quota.")
    p.add_argument(
        "--min-remaining",
        type=float,
        default=0.0,
        help="With --quota, exit with code 3 if not allowed or min_remaining_percent < threshold.",
    )
    p.add_argument(
        "--quota-guard",
        type=float,
        default=None,
        help="Pre-flight quota check before invoking GPT; exits 3 if remaining %% is below threshold.",
    )
    p.add_argument(
        "--mode",
        choices=("ask", "edit", "review"),
        default="ask",
        help="ask=read-only analysis, edit=workspace-write coding, review=git code review.",
    )
    p.add_argument("--prompt", default="", help="Prompt text for GPT.")
    p.add_argument("--prompt-file", default="", help="UTF-8 file containing the prompt.")
    p.add_argument("--cwd", default=os.getcwd(), help="Working directory for GPT.")
    p.add_argument("--model", default="", help="Optional GPT model slug.")
    p.add_argument(
        "--effort",
        choices=("low", "medium", "high", "xhigh", "default"),
        default="low",
        help="Reasoning effort level (default: low; escalate to medium/high/xhigh when needed; pass 'default' for model default).",
    )
    p.add_argument("--image", action="append", default=[], help="Attach image file(s) (repeatable).")
    p.add_argument("--worktree", action="store_true", help="Run edit mode in an isolated git worktree.")
    p.add_argument("--persist", action="store_true", help="Persist Codex session for later --resume.")
    p.add_argument("--resume", default="", help="Resume a previous Codex session ID.")
    p.add_argument("--resume-last", action="store_true", help="Resume the most recent Codex session.")
    p.add_argument("--base", default="", help="Base branch for --mode review (e.g. main).")
    p.add_argument("--commit", default="", help="Commit SHA/ref for --mode review (e.g. HEAD).")
    p.add_argument("--use-user-config", action="store_true", help="Load ~/.codex/config.toml instead of ignoring it.")
    p.add_argument("--proxy", default="", help="Explicit HTTP/HTTPS proxy URL.")
    p.add_argument("--no-proxy", action="store_true", help="Disable proxy environment variables.")
    p.add_argument("--job-dir", help="Optional durable job directory.")
    p.add_argument("--check-interval", type=int, default=30)
    p.add_argument("--timeout", type=int, default=0, help="Hard runtime cap in seconds (0 disables).")
    p.add_argument("--idle-timeout", type=int, default=300, help="Idle cap in seconds (0 disables).")
    p.add_argument("--json", dest="json_output", action="store_true", help="Print structured JSON summary.")
    p.add_argument("--quiet", action="store_true", help="Suppress real-time GPT streaming logs on stderr.")
    p.add_argument("--save-output", default="", help="Optional path to save GPT's final response.")
    return p.parse_args()


def _run_git(cwd: str, git_args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *git_args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )


def collect_review_diff(
    cwd: str, base: str, commit: str, max_chars: int = 80000
) -> tuple[str, str]:
    """Collect target git diff/commit patch cleanly for read-only GPT review."""
    if commit:
        label = f"commit {commit}"
        proc = _run_git(cwd, ["show", "--stat", "--patch", commit])
        content = proc.stdout if proc.returncode == 0 else proc.stderr
    elif base:
        label = f"diff {base}...HEAD"
        proc = _run_git(cwd, ["diff", "--stat", "--patch", f"{base}...HEAD"])
        content = proc.stdout if proc.returncode == 0 else proc.stderr
    else:
        label = "uncommitted changes"
        status = _run_git(cwd, ["status", "-s"]).stdout.strip()
        head_check = _run_git(cwd, ["rev-parse", "--verify", "HEAD"])
        if head_check.returncode == 0:
            diff_out = _run_git(cwd, ["diff", "HEAD"]).stdout
        else:
            diff_out = _run_git(cwd, ["diff", "--cached"]).stdout + "\n" + _run_git(cwd, ["diff"]).stdout
        parts = []
        if status:
            parts.append(f"## git status -s\n{status}")
        if diff_out.strip():
            parts.append(f"## git diff\n{diff_out}")
        content = "\n\n".join(parts)

    text = content.strip()
    if len(text) > max_chars:
        text = text[:max_chars] + "\n\n[... diff truncated due to size limit ...]"
    return label, text


def _windows_sandbox_flags(env: dict[str, str]) -> list[str]:
    # 0.177.4 can downgrade workspace-write when --ignore-user-config
    # also drops the Windows sandbox backend. Preserve only that setting.
    home = Path(env.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        import tomllib
        settings = tomllib.loads((home / "config.toml").read_text(encoding="utf-8-sig"))
        backend = settings.get("windows", {}).get("sandbox")
    except (ImportError, OSError, ValueError, AttributeError):
        backend = None
    if backend not in ("elevated", "unelevated"):
        backend = "unelevated"
    return ["-c", f'windows.sandbox="{backend}"']


def _build_exec_flags(
    *,
    model: str,
    effort: str,
    persist: bool,
    resume: str,
    resume_last: bool,
    use_user_config: bool,
    last_msg_path: str,
) -> list[str]:
    flags: list[str] = []
    if not use_user_config:
        flags.append("--ignore-user-config")
    if not persist and not resume and not resume_last:
        flags.append("--ephemeral")
    if model:
        flags.extend(["-m", model])
    if effort and effort != "default":
        flags.extend(["-c", f'model_reasoning_effort="{effort}"'])
    flags.extend(["--skip-git-repo-check", "-o", last_msg_path, "--json"])
    return flags


def _common_exec_flags(args: argparse.Namespace, last_msg_path: str) -> list[str]:
    return _build_exec_flags(
        model=args.model,
        effort=args.effort,
        persist=args.persist,
        resume=args.resume,
        resume_last=args.resume_last,
        use_user_config=args.use_user_config,
        last_msg_path=last_msg_path,
    )


def _truncate_text(text: str, limit: int = 220) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 3] + "..."


def _format_stream_event(evt: dict) -> str | None:
    etype = evt.get("type")
    if etype == "thread.started":
        tid = evt.get("thread_id", "")
        return f"[GPT] 会话已启动 (thread_id={tid})" if tid else "[GPT] 会话已启动"

    if etype in ("item.started", "item.completed"):
        item = evt.get("item")
        if not isinstance(item, dict):
            return None
        itype = item.get("type")
        if itype == "command_execution":
            cmd_str = _truncate_text(str(item.get("command") or ""), 140)
            if etype == "item.started":
                return f"[GPT cmd] $ {cmd_str}"
            exit_code = item.get("exit_code")
            out_preview = _truncate_text(str(item.get("aggregated_output") or ""), 200)
            suffix = f" -> {out_preview}" if out_preview else ""
            return f"[GPT cmd done (exit={exit_code})] $ {cmd_str}{suffix}"
        if itype == "file_change" and etype == "item.completed":
            changes = item.get("changes")
            if isinstance(changes, list) and changes:
                parts = []
                for ch in changes[:8]:
                    if isinstance(ch, dict):
                        parts.append(f"{ch.get('kind', 'update')}:{ch.get('path', '')}")
                more = f" (+{len(changes) - 8})" if len(changes) > 8 else ""
                return f"[GPT file] {', '.join(parts)}{more}"
            return "[GPT file] 已修改文件"
        if itype == "reasoning" and etype == "item.completed":
            text = _truncate_text(str(item.get("text") or ""), 160)
            return f"[GPT 思考] {text}" if text else None
        if itype == "agent_message" and etype == "item.completed":
            text = _truncate_text(str(item.get("text") or ""), 180)
            return f"[GPT 回复] {text}" if text else None
        return None

    if etype == "turn.started":
        return "[GPT] 开始思考与执行"

    if etype == "turn.completed":
        usage = evt.get("usage")
        if isinstance(usage, dict):
            in_tok = usage.get("input_tokens", 0)
            out_tok = usage.get("output_tokens", 0)
            return f"[GPT] 本轮完成 (input_tokens={in_tok}, output_tokens={out_tok})"
        return "[GPT] 本轮完成"

    if etype in ("error", "turn.failed"):
        err_obj = evt.get("error")
        msg = evt.get("message") or (err_obj.get("message") if isinstance(err_obj, dict) else None)
        return f"[GPT ERROR] {msg}" if msg else "[GPT ERROR]"

    return None


def _extract_event_detail(evt: dict) -> dict[str, Any] | None:
    etype = str(evt.get("type") or "")
    if etype == "thread.started":
        return {"kind": "session", "thread_id": str(evt.get("thread_id") or "")}
    if etype == "turn.started":
        return {"kind": "turn", "phase": "started"}
    if etype == "turn.completed":
        usage = evt.get("usage")
        return {"kind": "turn", "phase": "completed", "usage": dict(usage) if isinstance(usage, dict) else {}}
    if etype in ("error", "turn.failed"):
        err_obj = evt.get("error")
        msg = str(evt.get("message") or (err_obj.get("message") if isinstance(err_obj, dict) else "") or "")
        return {"kind": "error", "message": msg, "is_reconnect": "reconnecting" in msg.lower()}
    if etype in ("item.started", "item.completed"):
        phase = "started" if etype == "item.started" else "completed"
        item = evt.get("item")
        if not isinstance(item, dict):
            return None
        itype = str(item.get("type") or "")
        item_id = str(item.get("id") or "")
        if itype == "command_execution":
            return {
                "kind": "command",
                "phase": phase,
                "item_id": item_id,
                "command": str(item.get("command") or ""),
                "exit_code": item.get("exit_code"),
                "output": str(item.get("aggregated_output") or "")[:16000],
            }
        if itype == "file_change":
            changes = [
                {"kind": str(c.get("kind") or "update"), "path": str(c.get("path") or "")}
                for c in (item.get("changes") or [])
                if isinstance(c, dict)
            ]
            return {"kind": "file_change", "phase": phase, "item_id": item_id, "changes": changes}
        if itype == "reasoning":
            return {"kind": "reasoning", "phase": phase, "item_id": item_id, "text": str(item.get("text") or "")[:12000]}
        if itype == "agent_message":
            return {"kind": "message", "phase": phase, "item_id": item_id, "text": str(item.get("text") or "")[:32000]}
        return {
            "kind": "tool",
            "phase": phase,
            "item_id": item_id,
            "tool_type": itype,
            "text": json.dumps(item, ensure_ascii=False)[:4000],
        }
    return None


class CodexJob:
    """Managed async Codex CLI execution with dual timeouts and process-tree cleanup."""

    def __init__(
        self,
        *,
        codex: str,
        env: dict[str, str],
        mode: str,
        cwd: str,
        prompt: str,
        model: str = "",
        effort: str = "low",
        persist: bool = False,
        resume: str = "",
        resume_last: bool = False,
        worktree: bool = False,
        images: list[str] | None = None,
        base: str = "",
        commit: str = "",
        use_user_config: bool = False,
        timeout: int = 0,
        idle_timeout: int = 300,
        job_dir: str | Path | None = None,
        check_interval: int = 30,
        on_event: Callable[[str], None] | None = None,
        job_id: str = "",
    ) -> None:
        self.codex = codex
        self.env = env
        self.mode = mode
        self.cwd = cwd
        self.prompt = prompt
        self.model = model
        self.effort = effort or "low"
        self.persist = persist
        self.resume = resume
        self.resume_last = resume_last
        self.worktree = worktree
        self.images = list(images or [])
        self.base = base
        self.commit = commit
        self.use_user_config = use_user_config
        self.timeout = max(0, int(timeout))
        self.idle_timeout = max(0, int(idle_timeout))
        self.on_event = on_event
        self.job_id = job_id or f"gpt-{uuid.uuid4().hex[:8]}"

        self._lock = threading.RLock()
        self._cancel_event = threading.Event()
        self._done_event = threading.Event()
        self._proc: subprocess.Popen[str] | None = None
        self._runner_thread: threading.Thread | None = None

        self._status = "pending"
        self._returncode: int | None = None
        self._thread_id = ""
        self._usage: dict[str, object] = {}
        self._errors: list[str] = []
        self._response = ""
        self._all_agent_messages: list[str] = []
        self._files_changed: list[str] = []
        self._cancel_reason = ""
        self._recent_events: collections.deque[str] = collections.deque(maxlen=30)
        self._started_mono = 0.0
        self._finished_mono: float | None = None
        self._last_activity_mono = 0.0

        self._created_at = time.time()
        self._started_at = self._last_activity_at = self._finished_at = None
        self._job_dir = Path(job_dir) if job_dir else None
        self.check_interval = check_interval
        self._preview = " ".join(prompt.split())[:240]
        if self._job_dir:
            self._job_dir.mkdir(parents=True, exist_ok=True)
            self.job_id = self._job_dir.name
            path = self._job_dir / "state.json"
            if path.exists():
                state = json.loads(path.read_text(encoding="utf-8"))
                self._created_at = state.get("created_at", self._created_at)
                self._preview = state.get("prompt_preview", self._preview)
            else:
                store.atomic_write_text(self._job_dir / "prompt.md", prompt)
            self._started_at = self._last_activity_at = time.time()
            self._started_mono = self._last_activity_mono = time.monotonic()
            self._status = "running"
            self._flush()

    def _flush(self, *, output=False):
        directory = self._job_dir
        if not directory:
            return
        with self._lock:
            state = self.snapshot()
            text = state.pop("response")
            if output:
                store.atomic_write_text(directory / "output.md", text)
            state.update(
                worker_pid=os.getpid(), codex_pid=self._proc.pid if self._proc else None,
                created_at=self._created_at, updated_at=time.time(), started_at=self._started_at,
                finished_at=self._finished_at, last_activity_at=self._last_activity_at,
                check_interval=self.check_interval, files_changed=self._files_changed,
                prompt_preview=self._preview, response_preview=text[:500], response_chars=len(text),
                response_file=str(directory / "output.md"), events_file=str(directory / "events.jsonl"),
                prompt_file=str(directory / "prompt.md"),
            )
            store.atomic_write_json(directory / "state.json", state)

    def _cancelled(self):
        return self._cancel_event.is_set() or bool(self._job_dir and (self._job_dir / "cancel.flag").exists())

    def _emit_event(
        self,
        text: str,
        *,
        record_recent: bool = True,
        detail: dict[str, Any] | None = None,
    ) -> None:
        if not text:
            return
        if record_recent:
            with self._lock:
                elapsed = max(0.0, time.monotonic() - self._started_mono) if self._started_mono else 0.0
                self._recent_events.append(f"[{elapsed:.0f}s] {text}")
                if self._job_dir:
                    store.append_event_jsonl(self._job_dir / "events.jsonl", elapsed, text, detail=detail)
                    self._flush()
        if self.on_event is not None:
            try:
                self.on_event(text)
            except Exception:
                pass

    def start(self) -> None:
        with self._lock:
            if self._runner_thread is not None:
                return
            if self._status == "pending":
                self._status = "running"
                self._started_at = self._last_activity_at = time.time()
                self._started_mono = self._last_activity_mono = time.monotonic()
            self._runner_thread = threading.Thread(target=self._run, daemon=True)
        self._runner_thread.start()

    def wait(self, seconds: float | None = None) -> bool:
        return self._done_event.wait(timeout=seconds)

    def cancel(self, reason: str = "") -> dict[str, Any]:
        with self._lock:
            if reason and not self._cancel_reason:
                self._cancel_reason = reason
            proc = self._proc
        self._cancel_event.set()
        if proc is not None and proc.poll() is None:
            kill_process_tree(proc)
        self._done_event.wait(timeout=5)
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            if self._status == "pending":
                elapsed_s = 0.0
                idle_s = 0.0
            elif self._finished_mono is not None:
                elapsed_s = round(max(0.0, self._finished_mono - self._started_mono), 1)
                idle_s = round(max(0.0, self._finished_mono - self._last_activity_mono), 1)
            else:
                now = time.monotonic()
                elapsed_s = round(max(0.0, now - self._started_mono), 1)
                idle_s = round(max(0.0, now - self._last_activity_mono), 1)
            return {
                "job_id": self.job_id,
                "ok": self._status == "completed" and self._returncode == 0,
                "status": self._status,
                "returncode": self._returncode,
                "mode": self.mode,
                "cwd": self.cwd,
                "model": self.model,
                "effort": self.effort,
                "elapsed_s": elapsed_s,
                "idle_s": idle_s,
                "timeout": self.timeout,
                "idle_timeout": self.idle_timeout,
                "thread_id": self._thread_id,
                "usage": dict(self._usage),
                "recent_events": list(self._recent_events),
                "errors": list(self._errors),
                "response": self._response,
            }

    def _run(self) -> None:
        tmpdir = tempfile.mkdtemp(prefix="agy_gpt_worker_")
        proc: subprocess.Popen[str] | None = None
        try:
            if self._cancelled():
                return
            last_msg_path = os.path.join(tmpdir, "last_message.txt")
            cmd: list[str] = [self.codex, "exec"]
            stdin_text: str | None = self.prompt if self.prompt else None

            # Sandbox and cwd belong to exec, including when resuming a thread.
            cmd.extend(["-C", self.cwd])
            if self.mode == "edit":
                cmd.append("--approve-for-me")
                if os.name == "nt" and not self.use_user_config:
                    cmd.extend(_windows_sandbox_flags(self.env))
                if self.worktree:
                    cmd.append("--worktree")
            else:
                cmd.extend(["-s", "read-only"])
            resuming = bool(self.resume or self.resume_last)
            if resuming:
                if self.resume.startswith("-"):
                    raise ValueError("Invalid resume ID")
                cmd.append("resume")
            elif self.mode == "review":
                label, diff_text = collect_review_diff(self.cwd, self.base, self.commit)
                if not diff_text and not self.prompt:
                    with self._lock:
                        self._status = "completed"
                        self._returncode = 0
                        self._response = "未检测到需要审阅的 Git 变更。"
                        self._finished_mono = time.monotonic()
                    return
                review_sections = [
                    f"请作为独立 Code Reviewer 审阅以下 Git 变更（目标：`{label}`，工作区：`{self.cwd}`）。",
                    "要求：只读审阅，不要修改任何文件；按严重程度（Critical / High / Medium / Low）列出潜在 Bug、边界条件、安全风险与回归问题，给出具体行号与修复建议。",
                ]
                if self.prompt:
                    review_sections.append(f"额外审阅重点：\n{self.prompt}")
                if diff_text:
                    review_sections.append(f"变更内容：\n```diff\n{diff_text}\n```")
                stdin_text = "\n\n".join(review_sections)
            for img in self.images:
                cmd.extend(["-i", os.path.abspath(img)])
            cmd.extend(_build_exec_flags(
                model=self.model, effort=self.effort, persist=self.persist,
                resume=self.resume, resume_last=self.resume_last,
                use_user_config=self.use_user_config, last_msg_path=last_msg_path,
            ))
            if resuming:
                cmd.append("--last" if self.resume_last else self.resume)
            cmd.append("-")

            model_desc = self.model or "default"
            effort_desc = self.effort or "default"
            self._emit_event(
                f"[gpt-commander] 启动 GPT (mode={self.mode}, model={model_desc}, effort={effort_desc})",
                record_recent=False,
            )

            stderr_chunks: list[str] = []
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=os.name != "nt",
                env=self.env,
                cwd=self.cwd,
                bufsize=1,
            )
            with self._lock:
                self._proc = proc
                self._flush()

            def _touch_activity() -> None:
                with self._lock:
                    self._last_activity_mono = time.monotonic()
                    self._last_activity_at = time.time()

            def _read_stdout() -> None:
                if proc.stdout is None:
                    return
                for raw_line in proc.stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    _touch_activity()
                    if not line.startswith("{"):
                        self._emit_event(f"[GPT] {line}")
                        continue
                    try:
                        evt = json.loads(line)
                    except json.JSONDecodeError:
                        self._emit_event(f"[GPT] {line}")
                        continue

                    etype = evt.get("type")
                    if evt.get("thread_id"):
                        with self._lock:
                            self._thread_id = str(evt["thread_id"])
                            self._flush()
                    if etype == "turn.completed" and isinstance(evt.get("usage"), dict):
                        with self._lock:
                            self._usage = dict(evt["usage"])
                    elif etype in ("error", "turn.failed"):
                        err_obj = evt.get("error")
                        msg = evt.get("message") or (err_obj.get("message") if isinstance(err_obj, dict) else None)
                        if msg:
                            with self._lock:
                                self._errors.append(str(msg))
                    elif etype == "item.completed":
                        item = evt.get("item")
                        if isinstance(item, dict) and item.get("type") == "agent_message":
                            msg_text = str(item.get("text") or "").strip()
                            if msg_text:
                                with self._lock:
                                    self._all_agent_messages.append(msg_text)
                                    if self._job_dir:
                                        self._response = "\n\n".join(self._all_agent_messages)
                                        self._flush(output=True)
                        elif isinstance(item, dict) and item.get("type") == "file_change":
                            with self._lock:
                                for change in item.get("changes") or []:
                                    path = change.get("path") if isinstance(change, dict) else None
                                    if path and path not in self._files_changed:
                                        self._files_changed.append(path)

                    formatted = _format_stream_event(evt)
                    detail = _extract_event_detail(evt)
                    if formatted or (self._job_dir and detail):
                        self._emit_event(formatted or f"[GPT] {etype}", detail=detail)

            def _read_stderr() -> None:
                if proc.stderr is None:
                    return
                for raw_line in proc.stderr:
                    stderr_chunks.append(raw_line)
                    line = raw_line.strip()
                    if line:
                        _touch_activity()
                        self._emit_event(f"[GPT stderr] {line}", record_recent=False)

            def _drain_stdout():
                try:
                    _read_stdout()
                except Exception as exc:
                    with self._lock:
                        self._errors.append(f"Reading Codex events failed: {exc}")
                    kill_process_tree(proc)

            stdout_thread = threading.Thread(target=_drain_stdout, daemon=True)
            stderr_thread = threading.Thread(target=_read_stderr, daemon=True)
            stdout_thread.start()
            stderr_thread.start()

            def _feed_prompt():
                try:
                    with proc.stdin:
                        proc.stdin.write(stdin_text)
                except OSError:
                    pass

            if stdin_text is not None and proc.stdin is not None:
                threading.Thread(target=_feed_prompt, daemon=True).start()

            heartbeat = time.monotonic()
            abort_kind: str | None = None
            elapsed_at_abort = 0.0
            while True:
                if proc.poll() is not None:
                    break
                if self._cancelled():
                    abort_kind = "cancelled"
                    kill_process_tree(proc)
                    break
                now = time.monotonic()
                with self._lock:
                    elapsed = now - self._started_mono
                    idle = now - self._last_activity_mono
                if now - heartbeat >= 5:
                    self._flush()
                    heartbeat = now
                if self.timeout > 0 and elapsed >= self.timeout:
                    abort_kind = "timeout"
                    elapsed_at_abort = elapsed
                    kill_process_tree(proc)
                    break
                if self.idle_timeout > 0 and idle >= self.idle_timeout:
                    abort_kind = "idle_timeout"
                    elapsed_at_abort = elapsed
                    kill_process_tree(proc)
                    break
                self._cancel_event.wait(0.25)

            stdout_thread.join()
            stderr_thread.join(timeout=3)
            stderr_text = "".join(stderr_chunks)

            final_text = ""
            if os.path.isfile(last_msg_path):
                final_text = Path(last_msg_path).read_text(encoding="utf-8", errors="replace").strip()

            with self._lock:
                if self._job_dir and self._all_agent_messages:
                    if final_text and final_text != self._all_agent_messages[-1]:
                        self._all_agent_messages.append(final_text)
                    final_text = "\n\n".join(self._all_agent_messages)
                elif not final_text:
                    final_text = "\n\n".join(self._all_agent_messages)
                if self._cancelled():
                    abort_kind = "cancelled"
                self._response = final_text

                if abort_kind == "cancelled":
                    self._status = "cancelled"
                    self._returncode = 130
                    if self._cancel_reason:
                        self._errors.append(self._cancel_reason)
                    elif not self._errors:
                        self._errors.append("任务已手动取消并终止进程树。")
                elif abort_kind == "idle_timeout":
                    self._status = "idle_timeout"
                    self._returncode = 124
                    self._errors.append(
                        f"GPT 无事件/输出超过 {self.idle_timeout}s（已运行 {elapsed_at_abort:.1f}s），"
                        "疑似网络断流或子命令卡死，已终止进程树。"
                    )
                elif abort_kind == "timeout":
                    self._status = "timeout"
                    self._returncode = 124
                    self._errors.append(
                        f"GPT 执行超过总时长上限 {self.timeout}s，已终止进程树。"
                    )
                else:
                    rc = proc.returncode if proc.returncode is not None else 1
                    self._returncode = rc
                    self._status = "completed" if rc == 0 else "failed"
                    if rc != 0 and not self._errors and stderr_text.strip():
                        self._errors.append(stderr_text.strip()[-1500:])
                self._finished_mono = time.monotonic()
        except Exception as exc:
            kill_process_tree(proc)
            with self._lock:
                self._status = "failed"
                self._returncode = 1
                self._errors.append(str(exc))
                if self._finished_mono is None:
                    self._finished_mono = time.monotonic()
        finally:
            with self._lock:
                if self._finished_mono is None:
                    self._finished_mono = time.monotonic()
                self._finished_at = time.time()
                if self._cancelled():
                    self._status = "cancelled"
                    self._returncode = 130
                    flag = self._job_dir / "cancel.flag" if self._job_dir else None
                    if flag and flag.exists():
                        reason = flag.read_text(encoding="utf-8", errors="replace") or "任务已取消。"
                        if reason not in self._errors:
                            self._errors.append(reason)
            try:
                self._flush(output=True)
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)
                self._done_event.set()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    args = parse_args()

    if args.list_models:
        print("\n".join(list_cached_models()))
        return 0

    codex = find_codex_binary()
    if args.check:
        return run_check(codex)

    if not codex:
        print(
            "ERROR: 未找到 codex.exe。请安装 Codex Desktop 或 @openai/codex CLI，或设置 CODEX_CLI_PATH。",
            file=sys.stderr,
        )
        return 2

    env = build_env(args.proxy or None, args.no_proxy)

    if args.reset_quota:
        res = consume_reset_credit(codex, env, credit_id=args.credit_id, timeout=min(args.timeout or 20, 20))
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(res.get("message") or res.get("error") or json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.quota:
        quota = probe_quota(codex, env, timeout=min(args.timeout or 20, 20))
        if args.json_output:
            print(json.dumps(quota, ensure_ascii=False, indent=2))
        else:
            print(format_quota_text(quota))
        if not quota.get("ok") or not quota.get("allowed"):
            return 3
        if float(quota.get("min_remaining_percent", 0.0)) < args.min_remaining:
            return 3
        return 0

    prompt = read_prompt(args)
    if not prompt and args.mode != "review":
        print("ERROR: 请通过 --prompt、--prompt-file 或 stdin 提供任务指令。", file=sys.stderr)
        return 2

    cwd = os.path.abspath(args.cwd)
    if not os.path.isdir(cwd):
        print(f"ERROR: 工作目录不存在: {cwd}", file=sys.stderr)
        return 2

    if args.quota_guard is not None and args.quota_guard > 0:
        quota = probe_quota(codex, env, timeout=min(args.timeout or 20, 20))
        min_rem = float(quota.get("min_remaining_percent", 0.0))
        if not quota.get("ok") or not quota.get("allowed") or min_rem < args.quota_guard:
            msg = f"额度熔断拦截（要求剩余 >= {args.quota_guard}%）：\n{format_quota_text(quota)}"
            if args.json_output:
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "returncode": 3,
                            "blocked_by_quota_guard": True,
                            "quota": quota,
                            "errors": [msg],
                            "response": "",
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                print(msg, file=sys.stderr)
            return 3

    stream_live = not args.json_output and not args.quiet
    print_lock = threading.Lock()

    def _emit_live(text: str) -> None:
        if not stream_live or not text:
            return
        with print_lock:
            print(text, file=sys.stderr, flush=True)

    job = CodexJob(
        codex=codex,
        env=env,
        mode=args.mode,
        cwd=cwd,
        prompt=prompt,
        model=args.model,
        effort=args.effort,
        persist=args.persist,
        resume=args.resume,
        resume_last=args.resume_last,
        worktree=args.worktree,
        images=args.image,
        base=args.base,
        commit=args.commit,
        use_user_config=args.use_user_config,
        timeout=args.timeout,
        idle_timeout=args.idle_timeout,
        job_dir=args.job_dir,
        check_interval=args.check_interval,
        on_event=_emit_live if stream_live else None,
    )
    job.start()
    job.wait(None)
    snap = job.snapshot()

    final_text = str(snap.get("response") or "")
    if args.save_output and final_text:
        out_path = Path(args.save_output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(final_text + "\n", encoding="utf-8")

    rc = int(snap["returncode"]) if snap["returncode"] is not None else 1
    if args.json_output:
        print(json.dumps(snap, ensure_ascii=False, indent=2))
    else:
        if final_text:
            print(final_text)
        tid = str(snap.get("thread_id") or "")
        if tid and args.persist:
            print(f"\n[gpt-commander] thread_id={tid}", file=sys.stderr)
        errs = snap.get("errors") or []
        if rc != 0 and errs:
            print("\n".join(str(e) for e in errs), file=sys.stderr)

    return rc


if __name__ == "__main__":
    raise SystemExit(main())
