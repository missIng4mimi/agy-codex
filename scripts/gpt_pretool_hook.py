"""Fail-open Antigravity PreToolUse hook that routes code edits to GPT/Codex."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import gpt_job_store as store

CODE_EXTS = {
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte",
    ".html", ".css", ".scss", ".less", ".sql", ".sh", ".ps1", ".bat", ".cmd",
    ".go", ".rs", ".java", ".kt", ".c", ".cpp", ".h", ".hpp", ".cs", ".php",
    ".rb", ".swift", ".dart", ".json", ".yaml", ".yml", ".toml", ".xml",
}


def _is_under_internal_dir(path_str: str, artifact_dir: str) -> bool:
    norm = path_str.replace("\\", "/").lower()
    if "/.gemini/" in norm or "/.agents/" in norm or "/.agent/" in norm:
        return True
    if artifact_dir:
        try:
            p = Path(path_str).resolve()
            art = Path(artifact_dir).resolve()
            if p == art or art in p.parents:
                return True
        except OSError:
            pass
    return False


def _is_tiny_one_line_hotfix(tool_name: str, args: dict[str, Any]) -> bool:
    if tool_name != "edit_file":
        return False
    if args.get("Edits"):
        return False
    target = args.get("Target")
    repl = args.get("Replacement")
    if not isinstance(target, str) or not isinstance(repl, str):
        return False
    return (
        "\n" not in target
        and "\n" not in repl
        and len(target) <= 120
        and len(repl) <= 120
    )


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
    if min_rem <= 0.0:
        return True
    if hard_stop > 0 and min_rem < hard_stop:
        return True
    return False


def decide(payload: dict[str, Any]) -> dict[str, str]:
    cfg = store.load_usage_config()
    if not cfg.get("enforce_codex_edit", True):
        return {"decision": "allow"}
    if _quota_exhausted(cfg):
        return {"decision": "allow"}

    tool = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = str(tool.get("name") or "")
    if tool_name not in ("edit_file", "write_file"):
        return {"decision": "allow"}

    args = tool.get("args") if isinstance(tool.get("args"), dict) else {}
    if args.get("ArtifactMetadata"):
        return {"decision": "allow"}

    path_str = str(args.get("Path") or "").strip()
    if not path_str:
        return {"decision": "allow"}

    artifact_dir = str(payload.get("artifactDirectoryPath") or "").strip()
    if _is_under_internal_dir(path_str, artifact_dir):
        return {"decision": "allow"}

    ext = Path(path_str).suffix.lower()
    if ext not in CODE_EXTS:
        return {"decision": "allow"}

    if _is_tiny_one_line_hotfix(tool_name, args):
        return {"decision": "allow"}

    filename = Path(path_str).name or path_str
    return {
        "decision": "deny",
        "reason": (
            f"[AGY Codex 自动路由] 检测到直接修改代码文件 ({filename})。"
            "请改用 MCP 工具 gpt_edit(cwd=..., prompt=...) 派给 Codex 执行编码与自测；"
            "如需临时关闭，可在 AGY Codex 侧栏「策略设置」中关闭「代码自动路由」。"
        ),
    }


if __name__ == "__main__":
    try:
        print(json.dumps(decide(json.load(sys.stdin.buffer)), ensure_ascii=False))
    except Exception:
        print('{"decision": "allow"}')
