"""Zero-dependency Gemini API Key client for offloading heavy tasks from AGY."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any

import gpt_job_store as store

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
MAX_FILES = 10
MAX_FILE_BYTES = 200_000


def get_gemini_config_path() -> Path:
    return store.get_data_dir() / "gemini_config.json"


def get_gemini_usage_path() -> Path:
    return store.get_data_dir() / "gemini_usage.jsonl"


def append_gemini_usage(model: str, usage: dict[str, int], *, ok: bool = True) -> None:
    now = time.time()
    rec = {
        "ts": round(now, 3),
        "date": datetime.fromtimestamp(now).strftime("%Y-%m-%d"),
        "model": model,
        "ok": bool(ok),
        "input_tokens": int(usage.get("input_tokens") or 0),
        "cached_input_tokens": int(usage.get("cached_input_tokens") or 0),
        "output_tokens": int(usage.get("output_tokens") or 0),
        "reasoning_output_tokens": int(usage.get("reasoning_output_tokens") or 0),
        "total_tokens": int(usage.get("total_tokens") or 0),
    }
    if rec["total_tokens"] == 0:
        rec["total_tokens"] = rec["input_tokens"] + rec["output_tokens"]
    path = get_gemini_usage_path()
    with suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def load_gemini_config() -> dict[str, Any]:
    path = get_gemini_config_path()
    saved: dict[str, Any] = {}
    with suppress(OSError, ValueError):
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            saved = raw

    file_key = str(saved.get("api_key") or "").strip()
    env_key = str(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    api_key = file_key or env_key
    source = "local" if file_key else ("env" if env_key else "none")
    model = str(saved.get("model") or os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    base_url = str(saved.get("base_url") or os.getenv("GEMINI_BASE_URL") or DEFAULT_GEMINI_BASE_URL).strip().rstrip("/")
    if not base_url:
        base_url = DEFAULT_GEMINI_BASE_URL
    return {
        "api_key": api_key,
        "source": source,
        "model": model,
        "base_url": base_url,
    }


def _read_attached_files(files: list[str] | None) -> tuple[str, list[str]]:
    if not files:
        return "", []
    blocks: list[str] = []
    warnings: list[str] = []
    for raw_path in files[:MAX_FILES]:
        p_str = str(raw_path or "").strip()
        if not p_str:
            continue
        p = Path(p_str)
        if not p.is_file():
            warnings.append(f"文件不存在: {p_str}")
            continue
        try:
            data = p.read_bytes()
            truncated = len(data) > MAX_FILE_BYTES
            text = data[:MAX_FILE_BYTES].decode("utf-8", errors="replace")
            suffix = "\n... [truncated]" if truncated else ""
            blocks.append(f"=== FILE: {p_str} ===\n{text}{suffix}")
        except OSError as exc:
            warnings.append(f"读取失败 {p_str}: {exc}")
    if len(files) > MAX_FILES:
        warnings.append(f"仅附加前 {MAX_FILES} 个文件（共传入 {len(files)} 个）")
    return "\n\n".join(blocks), warnings


def call_gemini_ask(
    prompt: str,
    *,
    files: list[str] | None = None,
    model: str | None = None,
    system_instruction: str | None = None,
    temperature: float | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    cfg = load_gemini_config()
    api_key = cfg["api_key"]
    if not api_key:
        return {
            "ok": False,
            "error": (
                "未配置 Gemini API Key。请在 AGY Codex 侧栏「策略设置」中填写 Gemini API Key，"
                "或设置系统环境变量 GEMINI_API_KEY。"
            ),
        }

    use_model = (model or "").strip() or cfg["model"]
    if use_model.startswith("models/"):
        use_model = use_model[len("models/"):]

    file_context, warnings = _read_attached_files(files)
    full_prompt = f"{file_context}\n\n{prompt}" if file_context else prompt

    body: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": full_prompt}]}],
    }
    if system_instruction and system_instruction.strip():
        body["systemInstruction"] = {"parts": [{"text": system_instruction.strip()}]}
    if temperature is not None:
        body["generationConfig"] = {"temperature": float(temperature)}

    url = f"{cfg['base_url']}/models/{urllib.parse.quote(use_model, safe='')}:generateContent?key={urllib.parse.quote(api_key, safe='')}"
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=max(10, int(timeout))) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
    except urllib.error.HTTPError as exc:
        err_body = ""
        with suppress(Exception):
            err_body = exc.read().decode("utf-8", errors="replace")[:600]
        err_body = err_body.replace(api_key, "***")
        return {"ok": False, "model": use_model, "error": f"HTTP {exc.code}: {err_body or exc.reason}"}
    except Exception as exc:
        return {"ok": False, "model": use_model, "error": str(exc).replace(api_key, "***")}

    candidates = data.get("candidates") if isinstance(data, dict) else None
    text_parts: list[str] = []
    if isinstance(candidates, list) and candidates:
        parts = ((candidates[0] or {}).get("content") or {}).get("parts") or []
        for part in parts:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                text_parts.append(part["text"])

    usage_raw = data.get("usageMetadata") if isinstance(data, dict) else {}
    in_tok = int((usage_raw or {}).get("promptTokenCount") or 0)
    cached_tok = int((usage_raw or {}).get("cachedContentTokenCount") or 0)
    out_tok = int((usage_raw or {}).get("candidatesTokenCount") or 0)
    thought_tok = int((usage_raw or {}).get("thoughtsTokenCount") or 0)
    tot_tok = int((usage_raw or {}).get("totalTokenCount") or (in_tok + out_tok))
    usage = {
        "input_tokens": in_tok,
        "cached_input_tokens": cached_tok,
        "output_tokens": out_tok,
        "reasoning_output_tokens": thought_tok,
        "total_tokens": tot_tok,
    }
    append_gemini_usage(use_model, usage, ok=True)

    result: dict[str, Any] = {
        "ok": True,
        "model": use_model,
        "text": "\n".join(text_parts).strip(),
        "usage": usage,
    }
    if warnings:
        result["warnings"] = warnings
    return result
