"""Gemini review adapter."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from ..config import AppConfig
from ..exceptions import CommandError, IntegrationError, RetriableIntegrationError
from ..gitops import build_execution_env, resolve_executable
from ..json_utils import extract_json_object
from ..models import PlanBundle, PullRequestReview, ReviewResult, SubtaskPlan, TicketEnvelope, WorkerReport
from ..prompts import render_gemini_review_prompt, render_pull_request_review_prompt, render_worker_prompt
from .http import JsonHttpClient

REVIEW_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["approved", "rejected", "needs_revision"]},
        "reason": {"type": "string"},
        "revision_instructions": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["status", "reason", "revision_instructions", "notes"],
}

PR_REVIEW_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "problem_analysis": {"type": "array", "items": {"type": "string"}},
        "implementation_analysis": {"type": "array", "items": {"type": "string"}},
        "concerns": {"type": "array", "items": {"type": "string"}},
        "recommendation": {"type": "string", "enum": ["approve", "revise", "follow_up"]},
    },
    "required": [
        "summary",
        "problem_analysis",
        "implementation_analysis",
        "concerns",
        "recommendation",
    ],
}


@dataclass
class GeminiExecution:
    stdout: str
    stderr: str
    exit_code: int


class GeminiReviewer:
    def __init__(self, config: AppConfig, http_client: Optional[JsonHttpClient] = None) -> None:
        self.config = config
        self.http = http_client or JsonHttpClient(
            max_attempts=config.http_retry_attempts,
            backoff_seconds=config.http_retry_backoff_seconds,
        )

    def which(self) -> Optional[str]:
        return resolve_executable("gemini", build_execution_env())

    def implement_subtask(
        self,
        ticket: TicketEnvelope,
        subtask_key: str,
        subtask: SubtaskPlan,
        cwd: Path,
        project_context: str = "",
        linked_source_context: str = "",
        review_feedback: str = "",
    ) -> tuple[WorkerReport, GeminiExecution]:
        prompt = render_worker_prompt(
            ticket,
            subtask_key,
            subtask,
            project_context=project_context,
            linked_source_context=linked_source_context,
            review_feedback=review_feedback,
            project_adapter=self.config.project_adapter,
        )
        execution = self._run_worker_prompt(prompt, cwd)
        return WorkerReport.from_dict(extract_json_object(execution.stdout)), execution

    def review_plan(self, ticket: TicketEnvelope, plan: PlanBundle, project_context: str = "") -> ReviewResult:
        prompt = render_gemini_review_prompt(ticket, plan, project_context=project_context)
        if self.config.gemini_api_key:
            try:
                return self._review_plan_via_api(prompt)
            except RetriableIntegrationError as exc:
                if not self._should_fallback_to_cli(exc) or not self._cli_available():
                    raise
            except IntegrationError:
                if not self._cli_available():
                    raise
        if not self._cli_available():
            raise IntegrationError("Gemini review is not configured: no usable API key and gemini CLI is unavailable")
        return self._review_plan_via_cli(prompt)

    def review_pull_request(
        self,
        ticket: TicketEnvelope,
        subtask_key: str,
        subtask: SubtaskPlan,
        pr_context: Dict[str, Any],
        diff_snapshot: str,
        project_context: str = "",
    ) -> PullRequestReview:
        prompt = render_pull_request_review_prompt(
            ticket,
            subtask_key,
            subtask,
            pr_context,
            diff_snapshot,
            reviewer_name="Gemini",
            project_context=project_context,
        )
        if self.config.gemini_api_key:
            try:
                return self._review_pull_request_via_api(prompt)
            except RetriableIntegrationError as exc:
                if not self._should_fallback_to_cli(exc) or not self._cli_available():
                    raise
            except IntegrationError:
                if not self._cli_available():
                    raise
        if not self._cli_available():
            raise IntegrationError("Gemini review is not configured: no usable API key and gemini CLI is unavailable")
        return self._review_pull_request_via_cli(prompt)

    def _review_plan_via_api(self, prompt: str) -> ReviewResult:
        return ReviewResult.from_dict(self._coerce_json_mapping(self._request_json_via_api(prompt, REVIEW_SCHEMA)))

    def _review_plan_via_cli(self, prompt: str) -> ReviewResult:
        return ReviewResult.from_dict(
            self._coerce_json_mapping(
                self._request_json_via_cli(prompt, timeout_seconds=self.config.gemini_cli_timeout_seconds)
            )
        )

    def _review_pull_request_via_api(self, prompt: str) -> PullRequestReview:
        return PullRequestReview.from_dict(
            self._coerce_json_mapping(self._request_json_via_api(prompt, PR_REVIEW_SCHEMA))
        )

    def _review_pull_request_via_cli(self, prompt: str) -> PullRequestReview:
        initial_timeout = max(self.config.gemini_pr_review_timeout_seconds, self.config.gemini_cli_timeout_seconds)
        try:
            payload = self._request_json_via_cli(prompt, timeout_seconds=initial_timeout)
        except CommandError as exc:
            if "timed out after" not in str(exc):
                raise
            retry_timeout = max(initial_timeout * 2, 300)
            payload = self._request_json_via_cli(prompt, timeout_seconds=retry_timeout)
        return PullRequestReview.from_dict(self._coerce_json_mapping(payload))

    def _request_json_via_api(self, prompt: str, schema: Dict[str, Any]) -> Dict[str, Any]:
        if not self.config.gemini_api_key:
            raise IntegrationError("GEMINI_API_KEY is not configured")
        url = (
            f"{self.config.gemini_api_base}/models/"
            f"{self.config.gemini_model}:generateContent?key={self.config.gemini_api_key}"
        )
        payload = {
            "contents": [
                {
                    "parts": [
                        {
                            "text": prompt,
                        }
                    ]
                }
            ],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": schema,
            },
        }
        response = self.http.request_json("POST", url, payload=payload)
        try:
            text = response["candidates"][0]["content"]["parts"][0]["text"]
        except (IndexError, KeyError, TypeError) as exc:
            raise IntegrationError(f"Unexpected Gemini response: {response}") from exc
        return extract_json_object(text)

    def _request_json_via_cli(self, prompt: str, timeout_seconds: int) -> Dict[str, Any]:
        execution_env = build_execution_env()
        gemini_binary = resolve_executable("gemini", execution_env) or "gemini"
        try:
            result = subprocess.run(
                [
                    gemini_binary,
                    "--skip-trust",
                    "--approval-mode",
                    "plan",
                    "--model",
                    self.config.gemini_model,
                    "--output-format",
                    "text",
                    "-p",
                    prompt,
                ],
                cwd=str(self.config.repo_root),
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                env=execution_env,
            )
        except subprocess.TimeoutExpired as exc:
            raise CommandError(f"gemini CLI timed out after {timeout_seconds}s") from exc
        if result.returncode != 0:
            raise CommandError(f"gemini CLI failed ({result.returncode}): {result.stderr.strip()}")
        return extract_json_object(result.stdout)

    def _run_worker_prompt(self, prompt: str, cwd: Path) -> GeminiExecution:
        execution_env = build_execution_env()
        gemini_binary = resolve_executable("gemini", execution_env)
        if not gemini_binary:
            raise CommandError("gemini CLI is unavailable for worker fallback")
        try:
            result = subprocess.run(
                [
                    gemini_binary,
                    "--skip-trust",
                    "--approval-mode",
                    "yolo",
                    "--model",
                    self.config.gemini_model,
                    "--output-format",
                    "text",
                    "-p",
                    prompt,
                ],
                cwd=str(cwd),
                capture_output=True,
                text=True,
                timeout=self.config.gemini_cli_timeout_seconds,
                env=execution_env,
            )
        except subprocess.TimeoutExpired as exc:
            raise CommandError(f"gemini worker CLI timed out after {self.config.gemini_cli_timeout_seconds}s") from exc
        execution = GeminiExecution(
            stdout=result.stdout.strip(),
            stderr=result.stderr.strip(),
            exit_code=result.returncode,
        )
        if result.returncode != 0:
            detail = execution.stderr or execution.stdout or "no output"
            raise CommandError(f"gemini worker CLI failed ({result.returncode}): {detail}")
        if not execution.stdout:
            raise CommandError("gemini worker CLI returned no output")
        return execution

    def _cli_available(self) -> bool:
        return bool(self.which())

    def _should_fallback_to_cli(self, exc: RetriableIntegrationError) -> bool:
        message = str(exc).lower()
        fallback_markers = (
            "monthly spending cap",
            "spend cap",
            "billing",
            "quota",
        )
        return any(marker in message for marker in fallback_markers)

    def _coerce_json_mapping(self, payload: Any) -> Dict[str, Any]:
        if isinstance(payload, dict):
            return payload
        if isinstance(payload, list):
            for item in payload:
                if isinstance(item, dict):
                    return item
        raise IntegrationError(f"Unexpected Gemini JSON payload shape: {type(payload).__name__}")
