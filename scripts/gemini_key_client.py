"""Zero-dependency Gemini API Key client supporting AI Studio (AIza...) & Vertex AI Express (AQ....)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any

import gpt_job_store as store

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
AI_STUDIO_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
VERTEX_EXPRESS_BASE_URL = "https://aiplatform.googleapis.com/v1/publishers/google"
FALLBACK_GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.5-pro",
    "gemini-2.5-pro",
]
VALID_API_MODES = ("ai_studio", "vertex_express")
MAX_FILES = 10
MAX_FILE_BYTES = 200_000


def get_gemini_config_path() -> Path:
    return store.get_data_dir() / "gemini_config.json"


def get_gemini_usage_path() -> Path:
    return store.get_data_dir() / "gemini_usage.jsonl"


def detect_api_mode(api_key: str, configured_mode: str = "ai_studio") -> str:
    mode = (configured_mode or "ai_studio").strip().lower()
    if mode == "vertex_express":
        return "vertex_express"
    return "ai_studio"


def load_gemini_config() -> dict[str, Any]:
    path = get_gemini_config_path()
    saved: dict[str, Any] = {}
    with suppress(OSError, ValueError):
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            saved = raw

    file_key = str(saved.get("api_key") or "").strip()
    env_key = str(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    api_key = file_key or env_key
    source = "local" if file_key else ("env" if env_key else "none")
    model = str(saved.get("model") or os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    configured_mode = str(saved.get("api_mode") or "ai_studio").strip().lower()
    if configured_mode not in VALID_API_MODES:
        configured_mode = "ai_studio"
    effective_mode = detect_api_mode(api_key, configured_mode)
    custom_base = str(saved.get("base_url") or os.getenv("GEMINI_BASE_URL") or "").strip().rstrip("/")
    default_base = VERTEX_EXPRESS_BASE_URL if effective_mode == "vertex_express" else AI_STUDIO_BASE_URL
    base_url = custom_base or default_base
    timeout_s = int(saved.get("timeout_s") or 120)
    timeout_s = max(15, min(600, timeout_s))
    return {
        "api_key": api_key,
        "source": source,
        "model": model,
        "api_mode": configured_mode,
        "effective_mode": effective_mode,
        "base_url": base_url,
        "custom_base_url": custom_base,
        "timeout_s": timeout_s,
    }


def append_gemini_usage(
    model: str,
    usage: dict[str, int],
    *,
    ok: bool = True,
    api_mode: str = "",
    latency_ms: int = 0,
    prompt_preview: str = "",
    error: str = "",
) -> None:
    now = time.time()
    in_tok = int(usage.get("input_tokens") or 0)
    out_tok = int(usage.get("output_tokens") or 0)
    tot_tok = int(usage.get("total_tokens") or (in_tok + out_tok))
    preview = " ".join((prompt_preview or "").split())[:120]
    rec: dict[str, Any] = {
        "ts": round(now, 3),
        "date": datetime.fromtimestamp(now).strftime("%Y-%m-%d"),
        "model": model,
        "api_mode": api_mode,
        "ok": bool(ok),
        "latency_ms": max(0, int(latency_ms)),
        "input_tokens": in_tok,
        "cached_input_tokens": int(usage.get("cached_input_tokens") or 0),
        "output_tokens": out_tok,
        "reasoning_output_tokens": int(usage.get("reasoning_output_tokens") or 0),
        "total_tokens": tot_tok,
        "prompt_preview": preview,
    }
    if error:
        rec["error"] = error[:240]
    path = get_gemini_usage_path()
    with suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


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


def _build_generate_url(base_url: str, model: str) -> str:
    clean_base = base_url.rstrip("/")
    clean_model = model[len("models/"):] if model.startswith("models/") else model
    encoded = urllib.parse.quote(clean_model, safe="")
    return f"{clean_base}/models/{encoded}:generateContent"


def call_gemini_ask(
    prompt: str,
    *,
    files: list[str] | None = None,
    model: str | None = None,
    system_instruction: str | None = None,
    temperature: float | None = None,
    timeout: int | None = None,
    record_usage: bool = True,
) -> dict[str, Any]:
    cfg = load_gemini_config()
    api_key = cfg["api_key"]
    if not api_key:
        return {
            "ok": False,
            "error": (
                "未配置 Gemini API Key。请在 AGY Codex 侧栏「Gemini」页签中填写 API Key，"
                "或设置系统环境变量 GEMINI_API_KEY。"
            ),
        }

    use_model = (model or "").strip() or cfg["model"]
    if use_model.startswith("models/"):
        use_model = use_model[len("models/"):]
    use_timeout = max(10, int(timeout or cfg["timeout_s"] or 120))
    eff_mode = cfg["effective_mode"]

    file_context, warnings = _read_attached_files(files)
    full_prompt = f"{file_context}\n\n{prompt}" if file_context else prompt

    body: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": full_prompt}]}],
    }
    if system_instruction and system_instruction.strip():
        body["systemInstruction"] = {"parts": [{"text": system_instruction.strip()}]}
    if temperature is not None:
        body["generationConfig"] = {"temperature": float(temperature)}

    url = _build_generate_url(cfg["base_url"], use_model)
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )

    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=use_timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
    except urllib.error.HTTPError as exc:
        latency_ms = int((time.monotonic() - t0) * 1000)
        err_body = ""
        with suppress(Exception):
            err_body = exc.read().decode("utf-8", errors="replace")[:600]
        err_msg = f"HTTP {exc.code}: {(err_body or exc.reason)}".replace(api_key, "***")
        if record_usage:
            append_gemini_usage(
                use_model, {}, ok=False, api_mode=eff_mode,
                latency_ms=latency_ms, prompt_preview=prompt, error=err_msg,
            )
        return {"ok": False, "model": use_model, "api_mode": eff_mode, "latency_ms": latency_ms, "error": err_msg}
    except Exception as exc:
        latency_ms = int((time.monotonic() - t0) * 1000)
        err_msg = str(exc).replace(api_key, "***")
        if record_usage:
            append_gemini_usage(
                use_model, {}, ok=False, api_mode=eff_mode,
                latency_ms=latency_ms, prompt_preview=prompt, error=err_msg,
            )
        return {"ok": False, "model": use_model, "api_mode": eff_mode, "latency_ms": latency_ms, "error": err_msg}

    latency_ms = int((time.monotonic() - t0) * 1000)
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
    if record_usage:
        append_gemini_usage(
            use_model, usage, ok=True, api_mode=eff_mode,
            latency_ms=latency_ms, prompt_preview=prompt,
        )

    result: dict[str, Any] = {
        "ok": True,
        "model": use_model,
        "api_mode": eff_mode,
        "latency_ms": latency_ms,
        "text": "\n".join(text_parts).strip(),
        "usage": usage,
    }
    if warnings:
        result["warnings"] = warnings
    return result


def list_gemini_models(timeout: int = 20) -> dict[str, Any]:
    cfg = load_gemini_config()
    api_key = cfg["api_key"]
    if not api_key:
        return {"ok": False, "models": list(FALLBACK_GEMINI_MODELS), "error": "未配置 Gemini API Key"}
    if cfg["effective_mode"] == "vertex_express":
        return {"ok": True, "models": list(FALLBACK_GEMINI_MODELS), "source": "fallback_vertex"}

    url = f"{cfg['base_url'].rstrip('/')}/models?pageSize=100"
    req = urllib.request.Request(url, headers={"x-goog-api-key": api_key}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=max(5, int(timeout))) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        return {"ok": False, "models": list(FALLBACK_GEMINI_MODELS), "error": str(exc).replace(api_key, "***")}

    models: list[str] = []
    for item in (data.get("models") if isinstance(data, dict) else []) or []:
        if not isinstance(item, dict):
            continue
        methods = item.get("supportedGenerationMethods") or []
        if "generateContent" not in methods:
            continue
        name = str(item.get("name") or "")
        if name.startswith("models/"):
            name = name[len("models/"):]
        if name and name.startswith("gemini") and name not in models:
            models.append(name)
    return {"ok": True, "models": models or list(FALLBACK_GEMINI_MODELS), "source": "live"}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Gemini API Key helper CLI")
    p.add_argument("--test", action="store_true", help="Run a lightweight connectivity test against configured Gemini Key.")
    p.add_argument("--models", action="store_true", help="List available Gemini models for configured key.")
    p.add_argument("--prompt", help="Send a prompt via Gemini API Key.")
    p.add_argument("--model", help="Optional model override.")
    p.add_argument("--json", action="store_true", help="Print JSON output.")
    args = p.parse_args(argv)

    if args.models:
        res = list_gemini_models()
    elif args.test:
        res = call_gemini_ask(
            "Reply with exactly: OK",
            model=args.model,
            temperature=0.0,
            timeout=30,
            record_usage=True,
        )
    elif args.prompt:
        res = call_gemini_ask(args.prompt, model=args.model, record_usage=True)
    else:
        cfg = load_gemini_config()
        res = {
            "ok": bool(cfg["api_key"]),
            "source": cfg["source"],
            "model": cfg["model"],
            "api_mode": cfg["api_mode"],
            "effective_mode": cfg["effective_mode"],
            "base_url": cfg["base_url"],
        }

    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
