"""CLI entrypoint for the orchestrator."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from .config import AppConfig
from .event_log import EventLogger
from .exceptions import ConfigurationError, OrchestratorError
from .pipeline import Orchestrator
from .state import StateStore


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local AI Office for multi-agent orchestration")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init-db", help="Create runtime directories and initialize the SQLite state DB")
    subparsers.add_parser("doctor", help="Print local readiness checks as JSON")
    subparsers.add_parser("check-jira", help="Verify Jira credentials by calling the current-user endpoint")
    subparsers.add_parser("check-claude", help="Show Claude CLI authentication status")
    check_slack = subparsers.add_parser("check-slack", help="Send a test message through the configured Slack webhook")
    check_slack.add_argument(
        "--message",
        default="",
        help="Optional custom test message",
    )
    gui_parser = subparsers.add_parser("gui", help="Start the localhost admin GUI")
    gui_parser.add_argument("--host", default="127.0.0.1", help="Host interface for the GUI server")
    gui_parser.add_argument("--port", type=int, default=8765, help="Port for the GUI server")
    subparsers.add_parser("run-once", help="Run one orchestration cycle")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = AppConfig.from_env()
    state = StateStore(config.state_db_path)
    try:
        if args.command == "init-db":
            config.ensure_directories()
            state.ensure_schema()
            print(json.dumps({"state_db_path": str(config.state_db_path)}, indent=2))
            return 0
        if args.command == "doctor":
            orchestrator = Orchestrator(config)
            print(json.dumps(orchestrator.doctor(), indent=2))
            return 0
        if args.command == "check-jira":
            orchestrator = Orchestrator(config)
            print(json.dumps(orchestrator.check_jira(), indent=2))
            return 0
        if args.command == "check-claude":
            orchestrator = Orchestrator(config)
            print(json.dumps(orchestrator.check_claude(), indent=2))
            return 0
        if args.command == "check-slack":
            orchestrator = Orchestrator(config)
            print(json.dumps(orchestrator.check_slack(args.message), indent=2))
            return 0
        if args.command == "gui":
            try:
                from .gui import main as gui_main
            except ModuleNotFoundError as exc:
                missing = str(exc).split("'")[-2] if "'" in str(exc) else str(exc)
                print(
                    "\n".join(
                        [
                            f"GUI 실행에 필요한 Python 패키지가 없습니다: {missing}",
                            "프로젝트 루트에서 아래 명령으로 의존성을 설치한 뒤 다시 시도해주십시오.",
                            "python3 -m pip install --user --break-system-packages -e .",
                        ]
                    ),
                    file=sys.stderr,
                )
                return 1

            gui_main(host=args.host, port=args.port)
            return 0
        if args.command == "run-once":
            config.ensure_directories()
            state.ensure_schema()
            source = (os.getenv("ORCHESTRATOR_RUN_SOURCE", "") or "cli").strip() or "cli"
            pid = os.getpid()
            run_row = None
            for _ in range(20):
                run_row = state.get_active_orchestrator_run_by_pid(pid)
                if run_row is not None:
                    break
                if source == "gui":
                    time.sleep(0.05)
                else:
                    break
            if run_row is None:
                stamp = datetime.utcnow().strftime("%Y%m%d-%H%M%S")
                event_log_path = config.event_log_dir / f"run-{stamp}-{pid}.jsonl"
                run_id = state.start_orchestrator_run(
                    command=f"{sys.executable} -m multi_ai_orchestrator.cli run-once",
                    pid=pid,
                    stdout_path="",
                    stderr_path="",
                    created_by=source,
                    event_log_path=str(event_log_path),
                )
                run_row = state.get_orchestrator_run(run_id)
            assert run_row is not None
            event_log_path = Path(str(run_row["event_log_path"] or config.event_log_dir / f"run-{run_row['id']}-{pid}.jsonl"))
            run_id = int(run_row["id"])
            logger = EventLogger(event_log_path, run_id, source)
            logger.log("run_once", "started", "run-once 실행을 시작했습니다.")
            orchestrator = Orchestrator(config, event_logger=logger)
            try:
                summary = orchestrator.run_once()
            except Exception as exc:
                logger.log("run_once", "failed", "run-once 실행이 실패했습니다.", details={"error": str(exc)})
                state.finish_orchestrator_run(run_id, status="failed", summary=None, error=str(exc))
                raise
            logger.log("run_once", "completed", "run-once 실행이 완료되었습니다.", details=summary)
            state.finish_orchestrator_run(run_id, status="completed", summary=summary, error="")
            print(json.dumps(summary, indent=2))
            return 0
    except (ConfigurationError, OrchestratorError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
