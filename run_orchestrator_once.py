#!/usr/bin/env python3
"""Stable launchd bootstrap for one orchestration run."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def main() -> int:
    repo_root = Path(__file__).resolve().parent
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    os.environ.setdefault("ORCHESTRATOR_RUN_SOURCE", "launchd")
    from multi_ai_orchestrator.cli import main as cli_main

    return cli_main(["run-once"])


if __name__ == "__main__":
    raise SystemExit(main())
