"""Fail-open Antigravity PreToolUse hook that routes code reads & edits to GPT/Codex."""
from __future__ import annotations

import json
import re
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

ALWAYS_ALLOW_BASENAMES = {"skill.md", "agents.md", "gemini.md", "readme.md"}

CMD_SEARCH_PATTERN = re.compile(
    r"(?:^|[;&|\s])(?:get-content|gc|select-string|sls|rg|grep|egrep|fgrep|findstr|cat|type|head|tail|awk|sed|find|fd)\b",
    re.IGNORECASE,
)

CMD_DEV_PATTERN = re.compile(
    r"(?:^|[;&|\s])(?:pytest|unittest|npm\s+(?:test|run)|pnpm\s+(?:test|run)|yarn\s+(?:test|run)|"
    r"cargo\s+(?:test|build|check)|go\s+(?:test|build)|mvn\b|gradle\b|tsc\b|eslint\b|ruff\b|"
    r"flake8\b|mypy\b|python\s+-c\b|node\s+-e\b)",
    re.IGNORECASE,
)


def _is_under_internal_dir(path_str: str, artifact_dir: str) -> bool:
    norm = "/" + path_str.replace("\\", "/").lower().strip("/") + "/"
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


def _is_tiny_one_line_hotfix(tool_name: str, args: dict[str, Any], cfg: dict[str, Any]) -> bool:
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
        and len(target) <= int(cfg.get("max_hotfix_chars", 200))
        and len(repl) <= int(cfg.get("max_hotfix_chars", 200))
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
    if _quota_exhausted(cfg):
        return {"decision": "allow"}

    tool = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = str(tool.get("name") or "")
    if tool_name not in ("edit_file", "write_file", "read_file", "run_command", "grep_search", "find_by_name"):
        return {"decision": "allow"}

    args = tool.get("args") if isinstance(tool.get("args"), dict) else {}

    if tool_name == "run_command":
        if not cfg.get("enforce_codex_cmd", False):
            return {"decision": "allow"}
        cmd = str(args.get("CommandLine") or args.get("command") or "").strip()
        if not cmd:
            return {"decision": "allow"}
        if "/.gemini/" in cmd.replace("\\", "/").lower():
            return {"decision": "allow"}
        if CMD_SEARCH_PATTERN.search(cmd):
            return {
                "decision": "deny",
                "reason": (
                    "[AGY Codex 自动路由] 检测到通过 run_command 搜索或读取代码文件。"
                    "请优先改用 gpt_api_agent(cwd=..., prompt=..., mode=\"ask\") 或 gpt_api_swarm(...) 极速完成代码检索与分析（长程任务可用 gpt_ask）。"
                ),
            }
        if CMD_DEV_PATTERN.search(cmd):
            return {
                "decision": "deny",
                "reason": (
                    "[AGY Codex 自动路由] 检测到通过 run_command 执行测试/构建/检查或内联脚本。"
                    "请优先通过 gpt_api_agent(cwd=..., prompt=..., mode=\"edit\") 或 gpt_api_swarm(...) 执行并自测修复（长程任务可用 gpt_edit）。"
                ),
            }
        return {"decision": "allow"}

    if args.get("ArtifactMetadata"):
        return {"decision": "allow"}

    path_str = str(args.get("Path") or args.get("SearchPath") or args.get("SearchDirectory") or "").strip()
    if tool_name in ("grep_search", "find_by_name"):
        if not cfg.get("enforce_codex_read", False):
            return {"decision": "allow"}
        artifact_dir = str(payload.get("artifactDirectoryPath") or "").strip()
        if path_str and _is_under_internal_dir(path_str, artifact_dir):
            return {"decision": "allow"}
        doc_exts = {".md", ".mdx", ".rst", ".txt"}
        filters = args.get("Includes") or []
        if isinstance(filters, str):
            filters = [filters]
        if tool_name == "find_by_name":
            filters = [args.get("Pattern") or ""]
        if Path(path_str).suffix.lower() in doc_exts or (
            filters and all(Path(str(item)).suffix.lower() in doc_exts for item in filters)
        ):
            return {"decision": "allow"}
        return {
            "decision": "deny",
            "reason": "[AGY Codex 自动路由] 请优先使用 gpt_api_agent(cwd=..., prompt=..., mode=\"ask\") 或 gpt_api_swarm(...) 完成源码检索（备选 gpt_ask）。",
        }

    if not path_str:
        return {"decision": "allow"}

    artifact_dir = str(payload.get("artifactDirectoryPath") or "").strip()
    if _is_under_internal_dir(path_str, artifact_dir):
        return {"decision": "allow"}

    p_obj = Path(path_str)
    if p_obj.name.lower() in ALWAYS_ALLOW_BASENAMES or p_obj.suffix.lower() not in CODE_EXTS:
        return {"decision": "allow"}

    if tool_name == "read_file":
        if not cfg.get("enforce_codex_read", False):
            return {"decision": "allow"}
        conv_id = str(payload.get("conversationId") or "default")
        limit = int(cfg.get("max_direct_reads", 0))
        count = store.increment_turn_read_count(conv_id, path_str)
        if count > limit:
            return {
                "decision": "deny",
                "reason": (
                    f"[AGY Codex 自动路由] 本轮已直接读取 {count} 个源码文件（上限 {limit} 个），"
                    "禁止继续批量 read_file！请立即调用 gpt_api_agent(cwd=..., prompt=..., mode=\"ask\") 或 gpt_api_swarm(...) "
                    "一次性完成读仓调研并返回精炼结论（备选 gpt_ask）。"
                ),
            }
        return {"decision": "allow"}

    if not cfg.get("enforce_codex_edit", False):
        return {"decision": "allow"}

    if _is_tiny_one_line_hotfix(tool_name, args, cfg):
        return {"decision": "allow"}

    filename = p_obj.name or path_str
    return {
        "decision": "deny",
        "reason": (
            f"[AGY Codex 自动路由] 检测到直接修改代码文件 ({filename})。"
            "请优先改用 MCP 工具 gpt_api_agent(cwd=..., prompt=..., mode=\"edit\") 或 gpt_api_swarm(...) 执行编码与自测（超长程备选 gpt_edit）；"
            "如需临时关闭，可在 AGY Codex 侧栏「策略设置」中关闭「代码自动路由」。"
        ),
    }


if __name__ == "__main__":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        print(json.dumps(decide(json.load(sys.stdin.buffer)), ensure_ascii=False))
    except Exception:
        print('{"decision": "allow"}')
