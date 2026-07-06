"""Codex CLI runtime for planning."""

from __future__ import annotations

import os
import signal
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from ..config import AppConfig
from ..exceptions import CommandError, RetriableIntegrationError
from ..gitops import build_execution_env
from ..json_utils import extract_json_object, extract_structured_json_payload
from ..models import ParentDependencySuggestionBundle, PlanBundle, PullRequestReview, SubtaskPlan, TicketEnvelope, WorkerReport
from ..prompts import (
    render_image_task_prompt,
    render_office_secretary_manager_prompt,
    render_office_secretary_prompt,
    render_parent_dependency_review_prompt,
    render_planner_prompt,
    render_pull_request_review_prompt,
    render_review_translation_prompt,
    render_worker_prompt,
)


@dataclass
class CodexExecution:
    stdout: str
    stderr: str
    exit_code: int


class CodexPlanner:
    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def which(self) -> Optional[str]:
        return shutil.which(self.config.codex_cmd, path=self._execution_env().get("PATH", ""))

    def build_plan(
        self,
        ticket: TicketEnvelope,
        cwd: Path,
        workspace_snapshot: str = "",
        project_context: str = "",
        linked_source_context: str = "",
        jira_ticket_generation: bool = False,
    ) -> tuple[PlanBundle, CodexExecution]:
        prompt = render_planner_prompt(
            ticket,
            workspace_snapshot=workspace_snapshot,
            project_context=project_context,
            linked_source_context=linked_source_context,
            jira_ticket_generation=jira_ticket_generation,
            project_adapter=self.config.project_adapter,
        )
        execution = self._run_prompt(prompt, cwd)
        return PlanBundle.from_dict(extract_json_object(execution.stdout)), execution

    def review_parent_dependencies(
        self,
        tickets: List[TicketEnvelope],
        cwd: Path,
        project_context: str = "",
    ) -> tuple[ParentDependencySuggestionBundle, CodexExecution]:
        prompt = render_parent_dependency_review_prompt(tickets, project_context=project_context)
        execution = self._run_prompt(
            prompt,
            cwd,
            model_override=self.config.codex_review_model or self.config.codex_model,
        )
        return ParentDependencySuggestionBundle.from_dict(extract_json_object(execution.stdout)), execution

    def review_pull_request(
        self,
        ticket: TicketEnvelope,
        subtask_key: str,
        subtask: SubtaskPlan,
        pr_context: dict,
        diff_snapshot: str,
        cwd: Path,
        project_context: str = "",
    ) -> tuple[PullRequestReview, CodexExecution]:
        prompt = render_pull_request_review_prompt(
            ticket,
            subtask_key,
            subtask,
            pr_context,
            diff_snapshot,
            reviewer_name="Codex",
            project_context=project_context,
        )
        last_exc: Optional[CommandError] = None
        for model_name in self._review_model_candidates():
            try:
                execution = self._run_prompt(prompt, cwd, model_override=model_name)
                return PullRequestReview.from_dict(extract_json_object(execution.stdout)), execution
            except CommandError as exc:
                last_exc = exc
                if not self._is_usage_limit_error(exc):
                    raise
        if last_exc is not None:
            raise last_exc
        raise CommandError("Codex pull request review failed before execution")

    def implement_image_subtask(
        self,
        ticket: TicketEnvelope,
        subtask_key: str,
        subtask: SubtaskPlan,
        cwd: Path,
        project_context: str = "",
        review_feedback: str = "",
        replace_existing_assets: bool = False,
        rework_scope_guidance: str = "",
        timeout_seconds: Optional[int] = None,
    ) -> tuple[WorkerReport, CodexExecution]:
        execution = self._run_prompt_with_options(
            render_image_task_prompt(
                ticket,
                subtask_key,
                subtask,
                project_context=project_context,
                review_feedback=review_feedback,
                replace_existing_assets=replace_existing_assets,
                rework_scope_guidance=rework_scope_guidance,
                project_adapter=self.config.project_adapter,
            ),
            cwd,
            sandbox_mode="workspace-write",
            add_dirs=[self.config.codex_home],
            enabled_features=["image_generation"],
            timeout_seconds=timeout_seconds or self.config.codex_image_exec_timeout_seconds,
        )
        return self._parse_worker_report(execution.stdout), execution

    def implement_subtask(
        self,
        ticket: TicketEnvelope,
        subtask_key: str,
        subtask: SubtaskPlan,
        cwd: Path,
        project_context: str = "",
        linked_source_context: str = "",
        review_feedback: str = "",
    ) -> tuple[WorkerReport, CodexExecution]:
        execution = self._run_prompt_with_options(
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
            sandbox_mode="workspace-write",
            timeout_seconds=self.config.codex_exec_timeout_seconds,
        )
        return self._parse_worker_report(execution.stdout), execution

    def answer_office_secretary(
        self,
        user_message: str,
        office_context: dict,
        cwd: Path,
        timeout_seconds: Optional[int] = None,
    ) -> tuple[str, CodexExecution]:
        execution = self._run_prompt_with_options(
            render_office_secretary_prompt(user_message, office_context),
            cwd,
            sandbox_mode="read-only",
            model_override=self.config.office_secretary_effective_model(),
            reasoning_effort=self.config.office_secretary_effective_reasoning_effort(),
            timeout_seconds=timeout_seconds or self.config.office_secretary_effective_timeout_seconds(manager=False),
        )
        return execution.stdout.strip(), execution

    def manage_office_secretary(
        self,
        user_message: str,
        office_context: dict,
        cwd: Path,
        timeout_seconds: Optional[int] = None,
    ) -> tuple[dict, CodexExecution]:
        execution = self._run_prompt_with_options(
            render_office_secretary_manager_prompt(user_message, office_context),
            cwd,
            sandbox_mode="read-only",
            model_override=self.config.office_secretary_effective_model(),
            reasoning_effort=self.config.office_secretary_effective_reasoning_effort(),
            timeout_seconds=timeout_seconds or self.config.office_secretary_effective_timeout_seconds(manager=True),
        )
        return extract_json_object(execution.stdout), execution

    def normalize_pull_request_review_korean(
        self,
        review: PullRequestReview,
        cwd: Path,
    ) -> tuple[PullRequestReview, CodexExecution]:
        execution = self._run_prompt(
            render_review_translation_prompt(review),
            cwd,
            model_override=self.config.codex_review_model,
        )
        return PullRequestReview.from_dict(extract_json_object(execution.stdout)), execution

    def _run_prompt(self, prompt: str, cwd: Path, model_override: str = "") -> CodexExecution:
        return self._run_prompt_with_options(
            prompt,
            cwd,
            model_override=model_override,
            timeout_seconds=self.config.codex_exec_timeout_seconds,
        )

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

    def _run_prompt_with_options(
        self,
        prompt: str,
        cwd: Path,
        sandbox_mode: str = "read-only",
        add_dirs: Optional[List[Path]] = None,
        enabled_features: Optional[List[str]] = None,
        model_override: str = "",
        reasoning_effort: str = "low",
        timeout_seconds: Optional[int] = None,
    ) -> CodexExecution:
        with tempfile.NamedTemporaryFile(prefix="codex-run-", suffix=".txt", delete=False) as temp_file:
            output_path = Path(temp_file.name)
        command = [
            self.config.codex_cmd,
            "exec",
            "-C",
            str(cwd),
            "--sandbox",
            sandbox_mode,
            "--skip-git-repo-check",
            "--ephemeral",
            "--color",
            "never",
            "-c",
            f'model_reasoning_effort="{reasoning_effort or "low"}"',
            "-c",
            f'service_tier="{self.config.codex_service_tier}"',
            "-o",
            str(output_path),
        ]
        for feature in enabled_features or []:
            command.extend(["--enable", feature])
        for directory in add_dirs or []:
            command.extend(["--add-dir", str(directory)])
        selected_model = (model_override or self.config.codex_model).strip()
        if selected_model:
            command.extend(["-m", selected_model])
        command.append("-")
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
            env=self._execution_env(),
        )
        timed_out = False
        try:
            stdout_text, stderr_text = process.communicate(prompt, timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._terminate_process_group(process)
            stdout_text, stderr_text = process.communicate()
        last_message = ""
        if output_path.exists():
            last_message = output_path.read_text(encoding="utf-8").strip()
            output_path.unlink(missing_ok=True)
        if timed_out:
            detail = (stdout_text or "").strip()
            if stderr_text:
                detail = (detail + ("\n" if detail else "") + stderr_text.strip()).strip()
            if last_message:
                detail = (detail + ("\n" if detail else "") + last_message).strip()
            detail = self._compact_execution_detail(detail)
            raise CommandError(
                f"Codex planner command timed out after {timeout_seconds}s: {detail or 'no output'}"
            )
        execution = CodexExecution(
            stdout=last_message,
            stderr=((stdout_text or "") + ("\n" if stdout_text and stderr_text else "") + (stderr_text or "")).strip(),
            exit_code=process.returncode,
        )
        if process.returncode != 0:
            detail = self._compact_execution_detail(execution.stderr or execution.stdout) or "no output"
            raise CommandError(f"Codex planner command failed ({process.returncode}): {detail}")
        if not execution.stdout:
            raise CommandError("Codex planner returned no final message output")
        return execution

    def _review_model_candidates(self) -> List[str]:
        primary = self.config.codex_review_model.strip() or self.config.codex_model.strip()
        fallback = "gpt-5.4-mini"
        candidates = [primary] if primary else [""]
        if fallback not in candidates:
            candidates.append(fallback)
        return [item for item in candidates if item or item == ""]

    def _is_usage_limit_error(self, exc: CommandError) -> bool:
        message = str(exc).lower()
        markers = (
            "usage limit",
            "purchase more credits",
            "upgrade to pro",
            "hit your usage limit",
        )
        return any(marker in message for marker in markers)

    def _terminate_process_group(self, process: subprocess.Popen) -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return

    def _compact_execution_detail(self, text: str, limit: int = 12000) -> str:
        detail = str(text or "").strip()
        if len(detail) <= limit:
            return detail
        head_limit = 3000
        tail_limit = limit - head_limit
        return detail[:head_limit].rstrip() + "\n...[execution log truncated]...\n" + detail[-tail_limit:].lstrip()

    def _execution_env(self) -> dict[str, str]:
        return build_execution_env()
