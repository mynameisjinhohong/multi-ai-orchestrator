"""Claude CLI runtime for planning and code implementation."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from ..config import AppConfig
from ..exceptions import CommandError, RetriableIntegrationError
from ..gitops import build_execution_env
from ..json_utils import extract_json_object, extract_structured_json_payload
from ..models import PlanBundle, SubtaskPlan, TicketEnvelope, WorkerReport
from ..prompts import render_planner_prompt, render_worker_prompt


@dataclass
class ClaudeExecution:
    stdout: str
    stderr: str
    exit_code: int


class ClaudeRunner:
    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def which(self) -> Optional[str]:
        return shutil.which(self.config.claude_cmd, path=self._execution_env().get("PATH", ""))

    def auth_status(self) -> dict:
        result = subprocess.run(
            [self.config.claude_cmd, "auth", "status"],
            cwd=str(self.config.repo_root),
            capture_output=True,
            text=True,
            env=self._execution_env(),
        )
        payload = (result.stdout or result.stderr).strip()
        if not payload:
            raise CommandError("Claude auth status returned no output")
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise CommandError(f"Claude auth status returned invalid JSON: {payload[:500]}") from exc
        if not isinstance(data, dict):
            raise CommandError(f"Claude auth status returned unexpected payload: {payload[:500]}")
        return data

    def build_plan(
        self,
        ticket: TicketEnvelope,
        cwd: Path,
        workspace_snapshot: str = "",
        project_context: str = "",
        linked_source_context: str = "",
    ) -> tuple[PlanBundle, ClaudeExecution]:
        execution = self._run_prompt_with_options(
            render_planner_prompt(
                ticket,
                workspace_snapshot=workspace_snapshot,
                project_context=project_context,
                linked_source_context=linked_source_context,
                project_adapter=self.config.project_adapter,
            ),
            cwd,
            add_dir=False,
            permission_mode="plan",
            tools="",
            no_session_persistence=True,
        )
        return PlanBundle.from_dict(extract_json_object(execution.stdout)), execution

    def implement_subtask(
        self,
        ticket: TicketEnvelope,
        subtask_key: str,
        subtask: SubtaskPlan,
        cwd: Path,
        project_context: str = "",
        linked_source_context: str = "",
        review_feedback: str = "",
    ) -> tuple[WorkerReport, ClaudeExecution]:
        execution = self._run_prompt(
            render_worker_prompt(
                ticket,
                subtask_key,
                subtask,
                project_context=project_context,
                linked_source_context=linked_source_context,
                review_feedback=review_feedback,
                project_adapter=self.config.project_adapter,
            ),
            cwd,
        )
        return self._parse_worker_report(execution.stdout), execution

    def _parse_worker_report(self, text: str) -> WorkerReport:
        try:
            payload = extract_structured_json_payload(
                text,
                required_keys=("status", "summary", "changed_files"),
            )
            return WorkerReport.from_dict(payload)
        except ValueError as exc:
            if "Unsupported content type:" in str(exc):
                raise RetriableIntegrationError(
                    f"Worker output normalization needed: {exc}"
                ) from exc
            raise

    def _run_prompt(self, prompt: str, cwd: Path) -> ClaudeExecution:
        return self._run_prompt_with_options(prompt, cwd)

    def _run_prompt_with_options(
        self,
        prompt: str,
        cwd: Path,
        add_dir: bool = True,
        permission_mode: str = "",
        tools: Optional[str] = None,
        no_session_persistence: bool = False,
    ) -> ClaudeExecution:
        command: List[str] = [
            self.config.claude_cmd,
            "--print",
            "--output-format",
            "text",
            "--permission-mode",
            permission_mode or self.config.claude_permission_mode,
            "--dangerously-skip-permissions",
        ]
        if no_session_persistence:
            command.append("--no-session-persistence")
        if add_dir:
            command.extend(["--add-dir", str(cwd)])
        if tools is not None:
            command.extend(["--tools", tools])
        if self.config.claude_model:
            command.extend(["--model", self.config.claude_model])
        command.extend(self.config.claude_extra_args)
        result = subprocess.run(
            command,
            cwd=str(cwd),
            input=prompt,
            capture_output=True,
            text=True,
            env=self._execution_env(),
        )
        execution = ClaudeExecution(
            stdout=result.stdout.strip(),
            stderr=result.stderr.strip(),
            exit_code=result.returncode,
        )
        if result.returncode != 0:
            detail = execution.stderr or execution.stdout or "no output"
            raise CommandError(f"Claude command failed ({result.returncode}): {detail}")
        return execution

    def _execution_env(self) -> dict[str, str]:
        return build_execution_env()
