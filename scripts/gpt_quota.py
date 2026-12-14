#!/usr/bin/env python3
"""Convenience entrypoint for the zero-token GPT/Codex quota probe."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gpt_worker  # noqa: E402

if __name__ == "__main__":
    sys.argv = [sys.argv[0], "--quota", *sys.argv[1:]]
    raise SystemExit(gpt_worker.main())
