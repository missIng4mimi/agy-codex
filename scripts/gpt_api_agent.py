#!/usr/bin/env python3
"""Zero-dependency HTTP Responses API Coding Agent for agy-codex."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import gpt_job_store as store

DEFAULT_MODEL = "gpt-6.3-astra"
DEFAULT_TIMEOUT_S = 120
DEFAULT_MAX_TURNS = 15
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}


def get_api_config_path() -> Path:
    return store.get_data_dir() / "gpt_api_config.json"


def _normalize_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    timeout_s = int(src.get("timeout_s") or DEFAULT_TIMEOUT_S)
    max_turns = int(src.get("max_turns") or DEFAULT_MAX_TURNS)
    return {
        "base_url": str(src.get("base_url") or "").strip().rstrip("/"),
        "api_key": str(src.get("api_key") or "").strip(),
        "model": str(src.get("model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL,
        "timeout_s": max(15, min(600, timeout_s)),
        "max_turns": max(1, min(30, max_turns)),
    }


def load_api_config() -> dict[str, Any]:
    saved: dict[str, Any] = {}
    with suppress(OSError, ValueError):
        raw = json.loads(get_api_config_path().read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            saved = raw
    cfg = _normalize_config(saved)
    if not cfg["base_url"]:
        cfg["base_url"] = str(os.getenv("GPT_API_BASE_URL") or "").strip().rstrip("/")
    if not cfg["api_key"]:
        cfg["api_key"] = str(os.getenv("GPT_API_KEY") or os.getenv("GPTCH_API_KEY") or "").strip()
    return cfg


def save_api_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    cfg = _normalize_config(raw)
    store.atomic_write_json(get_api_config_path(), cfg)
    return cfg


def get_api_usage_path() -> Path:
    return store.get_data_dir() / "gpt_api_usage.jsonl"


def _append_api_usage(
    *,
    model: str,
    mode: str,
    ok: bool,
    turns: int,
    tool_calls: int,
    input_tokens: int,
    output_tokens: int,
    latency_ms: int,
    prompt: str = "",
    error: str = "",
) -> None:
    now = time.time()
    rec: dict[str, Any] = {
        "ts": round(now, 3),
        "date": datetime.fromtimestamp(now).strftime("%Y-%m-%d"),
        "model": model,
        "mode": mode,
        "ok": bool(ok),
        "turns": int(turns),
        "tool_calls": int(tool_calls),
        "input_tokens": int(input_tokens),
        "output_tokens": int(output_tokens),
        "total_tokens": int(input_tokens) + int(output_tokens),
        "latency_ms": max(0, int(latency_ms)),
        "prompt_preview": " ".join((prompt or "").split())[:120],
    }
    if error:
        rec["error"] = error[:240]
    path = get_api_usage_path()
    with suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _resolve_in_cwd(cwd: Path, rel_or_abs: str) -> Path:
    root = cwd.resolve()
    raw = Path(rel_or_abs or ".")
    target = (raw if raw.is_absolute() else (root / raw)).resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"Path escapes workspace cwd: {rel_or_abs}")
    return target


def _tool_read_file(cwd: Path, args: dict[str, Any]) -> str:
    path = _resolve_in_cwd(cwd, str(args.get("path") or ""))
    if not path.is_file():
        return f"ERROR: File not found: {args.get('path')}"
    start = max(1, int(args.get("start_line") or 1))
    end = max(start, int(args.get("end_line") or (start + 199)))
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(lines)
    slice_lines = lines[start - 1 : end]
    out_lines = [f"{idx}: {line}" for idx, line in enumerate(slice_lines, start=start)]
    header = f"[{path.relative_to(cwd.resolve()).as_posix()} | lines {start}-{min(end, total)} of {total}]\n"
    body = "\n".join(out_lines)
    if len(body) > 16000:
        body = body[:16000] + "\n... [truncated at 16000 chars]"
    return header + body


def _tool_list_dir(cwd: Path, args: dict[str, Any]) -> str:
    target = _resolve_in_cwd(cwd, str(args.get("path") or "."))
    if not target.is_dir():
        return f"ERROR: Directory not found: {args.get('path') or '.'}"
    max_entries = max(1, min(500, int(args.get("max_entries") or 100)))
    entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    lines: list[str] = []
    for entry in entries[:max_entries]:
        tag = "[dir]" if entry.is_dir() else "[file]"
        lines.append(f"{tag} {entry.name}")
    if len(entries) > max_entries:
        lines.append(f"... ({len(entries) - max_entries} more entries)")
    return "\n".join(lines) if lines else "(empty directory)"


def _tool_search_text(cwd: Path, args: dict[str, Any]) -> str:
    pattern = str(args.get("pattern") or "")
    if not pattern:
        return "ERROR: pattern is required"
    base = _resolve_in_cwd(cwd, str(args.get("path") or "."))
    max_matches = max(1, min(200, int(args.get("max_matches") or 40)))
    try:
        regex = re.compile(pattern)
    except re.error:
        regex = re.compile(re.escape(pattern))

    matches: list[str] = []
    root = cwd.resolve()

    def _scan_file(fpath: Path) -> None:
        if len(matches) >= max_matches:
            return
        with suppress(OSError):
            if fpath.stat().st_size > 1_000_000:
                return
            for idx, line in enumerate(fpath.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
                if regex.search(line):
                    rel = fpath.relative_to(root).as_posix()
                    matches.append(f"{rel}:{idx}: {line.strip()[:200]}")
                    if len(matches) >= max_matches:
                        return

    if base.is_file():
        _scan_file(base)
    elif base.is_dir():
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for fname in sorted(filenames):
                _scan_file(Path(dirpath) / fname)
                if len(matches) >= max_matches:
                    break
            if len(matches) >= max_matches:
                break
    else:
        return f"ERROR: Path not found: {args.get('path') or '.'}"

    return "\n".join(matches) if matches else "No matches found."


def _tool_edit_file(cwd: Path, args: dict[str, Any], modified: list[str]) -> str:
    path = _resolve_in_cwd(cwd, str(args.get("path") or ""))
    if not path.is_file():
        return f"ERROR: File not found: {args.get('path')}"
    target = str(args.get("target") or "")
    replacement = str(args.get("replacement") or "")
    if not target:
        return "ERROR: target must be non-empty"
    content = path.read_text(encoding="utf-8", errors="replace")
    count = content.count(target)
    if count == 0:
        return "ERROR: target text not found in file"
    if count > 1:
        return f"ERROR: target text matched {count} times; provide more surrounding context"
    new_content = content.replace(target, replacement, 1)
    path.write_text(new_content, encoding="utf-8")
    rel = path.relative_to(cwd.resolve()).as_posix()
    if rel not in modified:
        modified.append(rel)
    return f"OK: edited {rel}"


def _tool_write_file(cwd: Path, args: dict[str, Any], modified: list[str]) -> str:
    path = _resolve_in_cwd(cwd, str(args.get("path") or ""))
    content = str(args.get("content") or "")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    rel = path.relative_to(cwd.resolve()).as_posix()
    if rel not in modified:
        modified.append(rel)
    return f"OK: wrote {rel} ({len(content)} chars)"


def _tool_run_command(cwd: Path, args: dict[str, Any]) -> str:
    command = str(args.get("command") or "").strip()
    if not command:
        return "ERROR: command is required"
    timeout_s = max(1, min(120, int(args.get("timeout_s") or 30)))
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=str(cwd.resolve()),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
        out = (proc.stdout or "")
        err = (proc.stderr or "")
        if len(out) > 8000:
            out = out[:8000] + "\n... [stdout truncated]"
        if len(err) > 8000:
            err = err[:8000] + "\n... [stderr truncated]"
        return json.dumps(
            {"returncode": proc.returncode, "stdout": out, "stderr": err},
            ensure_ascii=False,
        )
    except subprocess.TimeoutExpired:
        return f"ERROR: Command timed out after {timeout_s}s"
    except Exception as exc:
        return f"ERROR: {exc}"


def _tool_schemas(mode: str) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = [
        {
            "type": "function",
            "name": "read_file",
            "description": "Read a file in the workspace with line numbers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative or absolute path inside workspace"},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)"},
                    "end_line": {"type": "integer", "description": "1-based inclusive end line (default start_line+199)"},
                },
                "required": ["path"],
            },
        },
        {
            "type": "function",
            "name": "list_dir",
            "description": "List files and subdirectories in a workspace directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory path (default '.')"},
                    "max_entries": {"type": "integer", "description": "Max entries to return (default 100)"},
                },
            },
        },
        {
            "type": "function",
            "name": "search_text",
            "description": "Search for a regex or literal text pattern across workspace files.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Regex or literal text pattern"},
                    "path": {"type": "string", "description": "Subdirectory or file path (default '.')"},
                    "max_matches": {"type": "integer", "description": "Max matches to return (default 40)"},
                },
                "required": ["pattern"],
            },
        },
    ]
    if mode == "edit":
        tools.extend([
            {
                "type": "function",
                "name": "edit_file",
                "description": "Replace a unique exact target text block in an existing file.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "File path inside workspace"},
                        "target": {"type": "string", "description": "Exact unique text to replace"},
                        "replacement": {"type": "string", "description": "Replacement text"},
                    },
                    "required": ["path", "target", "replacement"],
                },
            },
            {
                "type": "function",
                "name": "write_file",
                "description": "Create or overwrite a file in the workspace.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "File path inside workspace"},
                        "content": {"type": "string", "description": "Full file content"},
                    },
                    "required": ["path", "content"],
                },
            },
            {
                "type": "function",
                "name": "run_command",
                "description": "Run a shell command in the workspace directory.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "command": {"type": "string", "description": "Shell command to execute"},
                        "timeout_s": {"type": "integer", "description": "Timeout in seconds (default 30, max 120)"},
                    },
                    "required": ["command"],
                },
            },
        ])
    return tools


def _post_responses(
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    timeout_s: int,
) -> dict[str, Any]:
    url = f"{base_url}/responses"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "codex-cli/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {body[:400]}") from exc


def _extract_message_text(output_items: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for item in output_items:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for c in item.get("content") or []:
            if isinstance(c, dict) and c.get("type") in ("output_text", "text"):
                txt = c.get("text")
                if isinstance(txt, str) and txt:
                    parts.append(txt)
    return "\n".join(parts).strip()


def run_agent(
    *,
    cwd: str,
    prompt: str,
    mode: str = "ask",
    model: str | None = None,
    max_turns: int | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    cfg = load_api_config()
    base_url = cfg["base_url"]
    api_key = cfg["api_key"]
    if not base_url or not api_key:
        return {"ok": False, "error": "Missing base_url or api_key in gpt_api_config.json / env"}

    eff_mode = "edit" if str(mode).strip().lower() == "edit" else "ask"
    eff_model = (model or "").strip()
    if not eff_model or eff_model.lower() == "default":
        eff_model = cfg["model"]
    eff_turns = max(1, min(30, int(max_turns or cfg["max_turns"])))
    root = Path(cwd).resolve()
    if not root.is_dir():
        return {"ok": False, "error": f"Invalid cwd: {cwd}"}

    instructions = (
        f"You are a fast, precise coding agent working in workspace `{root}`.\n"
        f"Mode: `{eff_mode}` ({'read-only inspection' if eff_mode == 'ask' else 'can read, edit, write files and run commands'}).\n"
        "Use the provided tools to inspect or modify files directly instead of guessing. "
        "Keep your final response concise and factual."
    )
    tools = _tool_schemas(eff_mode)

    total_in = 0
    total_out = 0
    tool_calls_count = 0
    modified_files: list[str] = []
    history: list[Any] = [{"role": "user", "content": prompt}]
    last_text = ""
    turns_used = 0

    try:
        for turn in range(1, eff_turns + 1):
            turns_used = turn
            payload: dict[str, Any] = {
                "model": eff_model,
                "instructions": instructions,
                "tools": tools,
                "input": history,
            }

            resp = _post_responses(base_url, api_key, payload, cfg["timeout_s"])
            usage = resp.get("usage") if isinstance(resp.get("usage"), dict) else {}
            total_in += int(usage.get("input_tokens") or 0)
            total_out += int(usage.get("output_tokens") or 0)

            output_items = resp.get("output") if isinstance(resp.get("output"), list) else []
            msg_text = _extract_message_text(output_items)
            if msg_text:
                last_text = msg_text

            fcalls = [it for it in output_items if isinstance(it, dict) and it.get("type") == "function_call"]
            if not fcalls:
                break

            for fc in fcalls:
                tool_calls_count += 1
                fname = str(fc.get("name") or "")
                call_id = str(fc.get("call_id") or "")
                raw_args = fc.get("arguments")
                args_str = raw_args if isinstance(raw_args, str) else json.dumps(raw_args or {}, ensure_ascii=False)
                try:
                    fargs = json.loads(args_str or "{}")
                    if not isinstance(fargs, dict):
                        fargs = {}
                except json.JSONDecodeError:
                    fargs = {}

                try:
                    if fname == "read_file":
                        res_str = _tool_read_file(root, fargs)
                    elif fname == "list_dir":
                        res_str = _tool_list_dir(root, fargs)
                    elif fname == "search_text":
                        res_str = _tool_search_text(root, fargs)
                    elif fname == "edit_file" and eff_mode == "edit":
                        res_str = _tool_edit_file(root, fargs, modified_files)
                    elif fname == "write_file" and eff_mode == "edit":
                        res_str = _tool_write_file(root, fargs, modified_files)
                    elif fname == "run_command" and eff_mode == "edit":
                        res_str = _tool_run_command(root, fargs)
                    else:
                        res_str = f"ERROR: Unknown or disallowed tool '{fname}' in mode={eff_mode}"
                except Exception as exc:
                    res_str = f"ERROR: {exc}"

                history.append({
                    "type": "function_call",
                    "call_id": call_id,
                    "name": fname,
                    "arguments": args_str or "{}",
                })
                history.append({
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": res_str,
                })

        latency_ms = int((time.monotonic() - t0) * 1000)
        _append_api_usage(
            model=eff_model,
            mode=eff_mode,
            ok=True,
            turns=turns_used,
            tool_calls=tool_calls_count,
            input_tokens=total_in,
            output_tokens=total_out,
            latency_ms=latency_ms,
            prompt=prompt,
        )
        return {
            "ok": True,
            "model": eff_model,
            "mode": eff_mode,
            "text": last_text,
            "turns": turns_used,
            "tool_calls": tool_calls_count,
            "modified_files": modified_files,
            "usage": {"input_tokens": total_in, "output_tokens": total_out},
            "latency_ms": latency_ms,
        }
    except Exception as exc:
        latency_ms = int((time.monotonic() - t0) * 1000)
        _append_api_usage(
            model=eff_model,
            mode=eff_mode,
            ok=False,
            turns=turns_used,
            tool_calls=tool_calls_count,
            input_tokens=total_in,
            output_tokens=total_out,
            latency_ms=latency_ms,
            prompt=prompt,
            error=str(exc),
        )
        return {
            "ok": False,
            "model": eff_model,
            "mode": eff_mode,
            "error": str(exc),
            "turns": turns_used,
            "tool_calls": tool_calls_count,
            "modified_files": modified_files,
            "usage": {"input_tokens": total_in, "output_tokens": total_out},
            "latency_ms": latency_ms,
        }


def run_swarm(
    *,
    cwd: str,
    tasks: list[dict[str, Any]],
    max_workers: int = 5,
) -> dict[str, Any]:
    """Run multiple independent API coding agents in parallel, preserving task order."""
    t0 = time.monotonic()
    if not tasks:
        return {"ok": False, "error": "tasks must be a non-empty list"}

    default_cwd = str(Path(cwd).resolve())
    worker_count = min(max(1, len(tasks)), max(1, max_workers))
    ordered_results: list[dict[str, Any] | None] = [None] * len(tasks)

    def _exec_one(idx: int, task: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        role = str(task.get("role") or f"worker-{idx + 1}").strip() or f"worker-{idx + 1}"
        t_cwd = str(task.get("cwd") or default_cwd).strip() or default_cwd
        t_prompt = str(task.get("prompt") or "").strip()
        if not t_prompt:
            return idx, {"role": role, "ok": False, "error": "empty prompt"}
        res = run_agent(
            cwd=t_cwd,
            prompt=t_prompt,
            mode=str(task.get("mode") or "ask"),
            model=str(task.get("model") or "").strip() or None,
            max_turns=task.get("max_turns") if isinstance(task.get("max_turns"), int) else None,
        )
        return idx, {"role": role, **res}

    with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
        futures = [pool.submit(_exec_one, i, t) for i, t in enumerate(tasks)]
        for fut in concurrent.futures.as_completed(futures):
            idx, item = fut.result()
            ordered_results[idx] = item

    results = [r for r in ordered_results if r is not None]
    succeeded = sum(1 for r in results if r.get("ok"))
    failed = len(results) - succeeded
    total_in = sum(int((r.get("usage") or {}).get("input_tokens") or 0) for r in results)
    total_out = sum(int((r.get("usage") or {}).get("output_tokens") or 0) for r in results)
    modified_files: list[str] = []
    for r in results:
        for f in r.get("modified_files") or []:
            if f not in modified_files:
                modified_files.append(f)

    return {
        "ok": failed == 0,
        "total_tasks": len(results),
        "succeeded": succeeded,
        "failed": failed,
        "modified_files": modified_files,
        "usage": {"input_tokens": total_in, "output_tokens": total_out},
        "latency_ms": int((time.monotonic() - t0) * 1000),
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="HTTP Responses API Coding Agent")
    parser.add_argument("--mode", choices=("ask", "edit"), default="ask")
    parser.add_argument("--cwd", default=".")
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--model", default=None)
    parser.add_argument("--max-turns", type=int, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    res = run_agent(
        cwd=args.cwd,
        prompt=args.prompt,
        mode=args.mode,
        model=args.model,
        max_turns=args.max_turns,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        if res.get("ok"):
            u = res.get("usage") or {}
            print(
                f"[{res['model']} | {res['mode']} | turns={res['turns']} | tools={res['tool_calls']} | "
                f"{res['latency_ms']}ms | in={u.get('input_tokens', 0)} out={u.get('output_tokens', 0)}]"
            )
            if res.get("modified_files"):
                print("Modified:", ", ".join(res["modified_files"]))
            print()
            print(res.get("text") or "")
        else:
            print(f"ERROR: {res.get('error')}", file=sys.stderr)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
