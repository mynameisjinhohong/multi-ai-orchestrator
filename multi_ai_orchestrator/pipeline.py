"""High-level orchestration pipeline."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
import re
from datetime import datetime, timedelta
from urllib.parse import urlparse

from .config import AppConfig
from .evaluator import DeterministicEvaluator
from .event_log import EventLogger
from .exceptions import CommandError, IntegrationError, LockBusyError, RetriableIntegrationError, ValidationError
from .gitops import GitWorktreeManager, build_execution_env, resolve_executable, sanitize_branch_component
from .json_utils import digest_json
from .locks import FileLock
from .models import (
    AdditionalSubtaskRequest,
    CriterionEvidence,
    OperatorSuggestion,
    PRPayload,
    PlanBundle,
    PullRequestReview,
    SensitiveOutputRequest,
    SubtaskPlan,
    TicketEnvelope,
    WorkerReport,
)
from .preview import reserve_local_port, stop_preview_process, wait_for_preview_ready
from .project_direction import PROJECT_DIRECTION_PATH
from .runners.claude import ClaudeRunner
from .runners.codex import CodexPlanner
from .source_context import build_linked_source_context
from .state import StateStore
from .task_policy import build_task_execution_policy
from .task_scope import TaskOverlapAlert, TaskScope, detect_scope_overlap, infer_task_scope
from .task_strategies import (
    FRONTEND_PREVIEW_DESKTOP_NAME,
    FRONTEND_PREVIEW_MOBILE_NAME,
    resolve_adapter_strategies,
)
from .task_profiles import (
    DEFAULT_TASK_PROFILE,
    DEFAULT_TASK_PROFILE_VERSION,
    default_deliverable_type_for,
    get_task_profile_definition,
    infer_task_profile,
    normalize_task_profile,
)
from .clients.gemini import GeminiReviewer
from .clients.github import AUTOMATED_REVIEW_MARKER, REWORK_COMPLETED_MARKER, GitHubClient
from .clients.jira import JiraClient
from .clients.slack import SlackNotifier

JIRA_KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")
PR_REVIEW_FAILURE_COOLDOWN = timedelta(minutes=30)
AUTOMATED_REWORK_RECOMMENDATIONS = {"revise"}
BLOCKED_REVIEW_FEEDBACK_AUTO_RETRY_LIMIT = 2
TASK_SCOPE_OVERLAP_MARKER = "Soft scope overlap detected"
BRANCH_POLLUTION_RETRY_MARKERS = (
    "Changed file outside allowed paths:",
    "Generated files outside allowed paths:",
    "Claude-reported changed_files did not match git status output.",
)
PARENT_DEPENDENCY_AUTO_APPLY_CONFIDENCE = 0.85
PARENT_DEPENDENCY_PENDING_CONFIDENCE = 0.60
FOUNDATION_DEPENDENCY_KEYWORDS = (
    "구조",
    "폴더",
    "디렉터리",
    "초안",
    "foundation",
    "bootstrap",
    "scaffold",
    "skeleton",
    "setup",
    "shell",
    "layout",
)
RELOCATION_DEPENDENCY_KEYWORDS = (
    "이동",
    "재배치",
    "분리 배치",
    "분리",
    "move",
    "migrate",
    "relocate",
    "reorganize",
    "restructure",
)
DOCUMENTATION_DEPENDENCY_KEYWORDS = (
    "문서",
    "문서화",
    "가이드",
    "guide",
    "documentation",
    "document",
    "readme",
    "운영",
)
RESEARCH_DEPENDENCY_KEYWORDS = (
    "데이터 수집",
    "자료 조사",
    "조사",
    "수집",
    "리서치",
    "research",
    "정보 정리",
    "콘텐츠 정리",
    "자료 정리",
    "어필",
)
MERGED_DEPENDENCY_HINTS = (
    "기반으로",
    "바탕으로",
    "정리된",
    "조사 문서를",
    "조사 결과를",
    "요약 문서를",
    "수집된 데이터를",
    "정리된 강점",
    "위 문서를 바탕으로",
    "산출물을 바탕으로",
    "using the research",
    "based on the document",
    "based on the research",
    "using the collected data",
)
IMPLEMENTATION_DEPENDENCY_KEYWORDS = (
    "구현",
    "페이지",
    "컴포넌트",
    "화면",
    "ui",
    "ux",
    "hero",
    "gallery",
    "card",
)
RELEASE_DEPENDENCY_KEYWORDS = (
    "배포",
    "deploy",
    "vercel",
    "호스팅",
    "도메인",
    "출시",
)
FRONTEND_SCAFFOLD_KEYWORDS = (
    "기본 골격",
    "앱 골격",
    "애플리케이션 기본 골격",
    "application skeleton",
    "frontend app",
    "프로젝트 기본 골격",
    "next.js 앱",
    "vite 앱",
    "routing",
    "공통 레이아웃",
)
DEPENDENCY_PHRASE_HINTS = (
    "기반으로",
    "바탕으로",
    "완료 후",
    "이후",
    "선행",
    "후속",
    "after",
    "depends on",
    "blocked by",
)
DEPENDENCY_TOKEN_STOPWORDS = {
    "작업",
    "티켓",
    "정리",
    "구현",
    "작성",
    "추가",
    "설정",
    "현재",
    "기존",
    "전체",
    "initial",
    "page",
    "task",
    "ticket",
}
IMAGE_REWORK_FILE_ONLY_HINTS = (
    ".codex-image.json",
    "메타데이터",
    "metadata",
    "sidecar",
    "generation_notes",
    "summary",
    "프롬프트",
    "prompt",
    "파일 번호",
    "file number",
    "역순",
    "경로",
    "path",
    "링크",
    "reference",
    "참조",
    "문서",
    "markdown",
    "분석 문서",
    "json",
)
IMAGE_REWORK_SELECTION_ONLY_HINTS = (
    "나머지 이미지는 제거",
    "나머지 이미지를 제거",
    "나머지 이미지는 삭제",
    "나머지 이미지를 삭제",
    "나머지 이미지는 빼",
    "나머지 시안은 제거",
    "1번만 유지",
    "1번만 남기",
    "첫 번째만 유지",
    "첫 번째만 남기",
    "keep only",
    "remove the rest",
    "remove the others",
    "delete the rest",
    "delete the others",
)
IMAGE_REWORK_REGENERATE_HINTS = (
    "다시 생성",
    "재생성",
    "새 이미지",
    "새 시안",
    "이미지를 바꿔",
    "image again",
    "regenerate",
    "replace image",
    "replace the image",
    "색감",
    "색상",
    "palette",
    "구도",
    "composition",
    "레이아웃을 바꿔",
    "layout change",
    "스타일을 바꿔",
)
IMAGE_REWORK_FIRST_ASSET_HINTS = (
    "초기 이미지",
    "첫 이미지",
    "첫인상",
    "메인 이미지",
    "hero image",
    "first image",
    "initial image",
    "main image",
)
IMAGE_REWORK_BROAD_SCOPE_HINTS = (
    "모든 이미지",
    "전체 이미지",
    "전체 시안",
    "all images",
    "entire set",
    "all concepts",
    "every concept",
)
DOCUMENT_SPLIT_REWORK_HINTS = (
    "각 시안마다 문서를 하나씩",
    "각 시안마다 문서 하나씩",
    "시안마다 문서를 하나씩",
    "시안마다 문서 하나씩",
    "각 시안마다 문서를 하나씩",
    "각 시안마다 문서 하나씩",
    "문서를 하나씩",
    "개별 문서",
    "문서 하나씩",
    "one document per",
    "one doc per",
    "separate document",
    "separate documents",
    "document for each",
    "per concept document",
    "each concept",
)
DOCUMENT_CLEANUP_REWORK_HINTS = (
    "사용하지 않게 된 시안은 제거",
    "사용하지 않게 된 시안은 삭제",
    "사용하지 않게 된 시안은 빼",
    "사용하지 않는 시안은 제거",
    "사용하지 않는 시안은 삭제",
    "사용하지 않는 시안은 빼",
    "후보로 선택한 시안들에 대해서만",
    "선택한 시안들에 대해서만",
    "선정된 시안들에 대해서만",
    "merged된 시안들에 대해서만",
    "병합된 시안들에 대해서만",
    "나머지 문서는 제거",
    "나머지 문서는 삭제",
    "나머지 문서는 빼",
    "문서는 전부 제거",
    "문서를 전부 제거",
    "unused concept",
    "remove unused",
    "delete unused",
    "only the merged concepts",
    "only selected concepts",
    "remove the unused docs",
    "delete the unused docs",
)
JIRA_AUTOMATED_COMMENT_PREFIXES = (
    "[재작업 요청]",
    "[운영자 재작업 요청]",
    "Subtask failed deterministic evaluation:",
    "Subtask execution failed:",
    "자동 재시도:",
    "PR created:",
    "Gemini PR 자동 코멘트 등록에 실패했습니다:",
    "Codex PR 자동 코멘트 등록에 실패했습니다:",
    "PR 자동 검토 단계에서 오류가 발생했습니다:",
)
AI_CAPACITY_ERROR_MARKERS = (
    "usage limit",
    "hit your usage limit",
    "hit your limit",
    "you've hit your limit",
    "selected model is at capacity",
    "model is at capacity",
    "upgrade to pro",
    "purchase more credits",
    "quota",
    "resource_exhausted",
    "spending cap",
    "billing",
    "credit balance",
    "subscription to power your claude code usage",
    "ineligibletiererror",
    "ineligible tier",
    "ineligibletiers",
    "client is no longer supported",
    "no longer supported for gemini code assist",
    "migrate to the antigravity",
)
AI_PROVIDER_AUTH_ERROR_MARKERS = (
    "failed to authenticate",
    "invalid authentication credentials",
    "authentication_error",
    "api error: 401",
    "http 401",
    "401 unauthorized",
)
WORKER_PROVIDER_NAMES = ("claude", "codex", "gemini")


class Orchestrator:
    def __init__(self, config: AppConfig, event_logger: Optional[EventLogger] = None) -> None:
        self.config = config
        self.event_logger = event_logger
        self.state = StateStore(config.state_db_path)
        self.jira = JiraClient(config)
        self.gemini = GeminiReviewer(config)
        self.github = GitHubClient(config)
        self.slack = SlackNotifier(config)
        self.planner = CodexPlanner(config)
        self.claude = ClaudeRunner(config)
        self.git = GitWorktreeManager(
            config.repo_root,
            config.worktree_root,
            config.push_remote,
            allow_shell_test_commands=config.allow_shell_test_commands,
            retry_attempts=config.http_retry_attempts,
            retry_backoff_seconds=config.http_retry_backoff_seconds,
        )
        self.evaluator = DeterministicEvaluator()
        self._slack_notifications_sent = 0
        self._pending_run_started_notification: Optional[Dict[str, Any]] = None
        self._run_activity: Dict[str, List[Dict[str, Any]]] = {}
        self._reference_snapshots: Dict[str, Path] = {}
        self._worker_provider_used: Dict[str, str] = {}

    def _log_event(
        self,
        stage: str,
        status: str,
        message: str,
        *,
        parent_key: str = "",
        subtask_key: str = "",
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        if self.event_logger is None:
            return
        self.event_logger.log(
            stage,
            status,
            message,
            parent_key=parent_key,
            subtask_key=subtask_key,
            details=details or {},
        )

    def _reset_run_activity(self) -> None:
        self._run_activity = {
            "planning": [],
            "generated_issues": [],
            "reworks": [],
            "workers": [],
            "pr_reviews": [],
            "state_sync": [],
            "preview_captures": [],
            "preview_failures": [],
        }

    def _reset_reference_snapshots(self) -> None:
        self._reference_snapshots = {}

    def _record_run_activity(self, kind: str, payload: Dict[str, Any]) -> None:
        bucket = self._run_activity.setdefault(kind, [])
        bucket.append(payload)

    def _has_run_activity(self) -> bool:
        return any(self._run_activity.get(key) for key in self._run_activity)

    def _record_run_count_activity(self, kind: str, label: str, count: int) -> None:
        if count <= 0:
            return
        self._record_run_activity(kind, {"label": label, "count": count})

    def doctor(self) -> Dict[str, object]:
        self.config.ensure_directories()
        self.state.ensure_schema()
        checks = {
            "repo_exists": self.config.repo_root.exists(),
            "repo_is_git": False,
            "codex_available": bool(self.planner.which()),
            "claude_available": bool(self.claude.which()),
            "claude_authenticated": False,
            "git_available": bool(shutil.which("git")),
            "gh_available": bool(shutil.which("gh")),
            "jira_configured": bool(
                self.config.jira_rest_base_url and self.config.jira_user_email and self.config.jira_api_token
            ),
            "jira_rest_base_url": self.config.jira_rest_base_url,
            "gemini_configured": self.config.gemini_configured,
            "slack_configured": self.config.slack_configured,
            "github_repository": self.config.github_repository,
            "state_db_path": str(self.config.state_db_path),
            "worktree_root": str(self.config.worktree_root),
        }
        try:
            self.git.ensure_repo()
            checks["repo_is_git"] = True
        except CommandError:
            checks["repo_is_git"] = False
        if checks["claude_available"]:
            try:
                auth_status = self.claude.auth_status()
                checks["claude_authenticated"] = bool(auth_status.get("loggedIn"))
                checks["claude_auth_method"] = auth_status.get("authMethod", "")
                checks["claude_api_provider"] = auth_status.get("apiProvider", "")
            except CommandError:
                checks["claude_authenticated"] = False
        return checks

    def check_jira(self) -> Dict[str, object]:
        self.config.assert_valid("check-jira")
        current_user = self.jira.get_current_user()
        return {
            "jira_rest_base_url": self.config.jira_rest_base_url,
            "account_id": current_user.get("accountId", ""),
            "display_name": current_user.get("displayName", ""),
            "email_address": current_user.get("emailAddress", ""),
            "active": bool(current_user.get("active", False)),
        }

    def check_slack(self, message: str = "") -> Dict[str, object]:
        self.config.assert_valid("check-slack")
        text = message.strip() or "Multi AI Orchestrator test notification."
        response = self.slack.send_text(text)
        return {
            "webhook_host": urlparse(self.config.slack_webhook_url).netloc,
            "response_text": response.get("text", ""),
            "message": text,
        }

    def check_claude(self) -> Dict[str, object]:
        return self.claude.auth_status()

    def run_once(self) -> Dict[str, int]:
        self.config.assert_valid("run-once")
        self.config.ensure_directories()
        self.state.ensure_schema()
        self.git.ensure_repo()
        self._log_event("run_cycle", "started", "오케스트레이션 실행 사이클을 시작했습니다.")
        summary = {
            "planned": 0,
            "subtasks_created": 0,
            "subtasks_imported": 0,
            "reworks_queued": 0,
            "workers_run": 0,
            "prs_opened": 0,
            "pr_reviews_posted": 0,
            "notifications_sent": 0,
        }
        self._slack_notifications_sent = 0
        self._reset_run_activity()
        self._reset_reference_snapshots()
        try:
            with FileLock(self.config.lock_dir / "global.lock"):
                self._log_event("global_lock", "started", "전역 실행 락을 획득했습니다.")
                self._notify_run_started()
                recovered = self._recover_stale_running_subtasks()
                self._log_event("stale_recovery", "completed", "stale running 복구 단계를 마쳤습니다.", details={"recovered": recovered})
                self._record_run_count_activity("state_sync", "stale running 복구", recovered)
                merged = self._sync_merged_pull_requests()
                self._log_event("merged_pr_sync", "completed", "병합된 PR 동기화 단계를 마쳤습니다.", details={"synced": merged})
                self._record_run_count_activity("state_sync", "병합 PR 동기화", merged)
                completed_parents = self._sync_completed_parent_tickets()
                self._log_event("parent_completion_sync", "completed", "완료된 부모 티켓 동기화 단계를 마쳤습니다.", details={"synced": completed_parents})
                self._record_run_count_activity("state_sync", "부모 티켓 완료 동기화", completed_parents)
                provider_recovered = self._recover_provider_unavailable_blocked_subtasks()
                self._log_event(
                    "provider_block_recovery",
                    "completed",
                    "대체 공급자로 재시도 가능한 인증 차단 복구 단계를 마쳤습니다.",
                    details={"recovered": provider_recovered},
                )
                self._record_run_count_activity("state_sync", "작업자 인증 차단 복구", provider_recovered)
                dependency_recovered = self._recover_dependency_blocked_subtasks()
                self._log_event(
                    "dependency_block_recovery",
                    "completed",
                    "의존성 차단 해소 복구 단계를 마쳤습니다.",
                    details={"recovered": dependency_recovered},
                )
                self._record_run_count_activity("state_sync", "의존성 차단 해소", dependency_recovered)
                scope_overlap_recovered = self._recover_scope_overlap_blocked_subtasks()
                self._log_event(
                    "scope_overlap_recovery",
                    "completed",
                    "작업 범위 충돌 해소 복구 단계를 마쳤습니다.",
                    details={"recovered": scope_overlap_recovered},
                )
                self._record_run_count_activity("state_sync", "작업 범위 충돌 해소", scope_overlap_recovered)
                wait_synced = self._sync_waiting_jira_states()
                self._log_event(
                    "wait_state_sync",
                    "completed",
                    "실행 대기 상태 Jira 동기화 단계를 마쳤습니다.",
                    details={"synced": wait_synced},
                )
                self._record_run_count_activity("state_sync", "Wait 상태 Jira 동기화", wait_synced)
                summary["planned"], summary["subtasks_created"] = self._process_parent_tickets()
                summary["subtasks_imported"] = self._sync_jira_subtasks_for_known_parents()
                self._record_run_count_activity("state_sync", "Jira 서브태스크 가져오기", summary["subtasks_imported"])
                review_reworks = self._process_review_feedback()
                summary["reworks_queued"] = max(
                    review_reworks,
                    len(self._run_activity.get("reworks", [])),
                )
                worker_summary = self._process_queued_subtasks()
                summary["workers_run"] = worker_summary["workers_run"]
                summary["prs_opened"] = worker_summary["prs_opened"]
                self._capture_missing_frontend_pr_screenshots()
                ready_notifications = self._notify_ready_parents()
                completed_notifications = self._notify_completed_parents()
                self._flush_pending_run_started_notification()
                summary["notifications_sent"] = max(
                    self._slack_notifications_sent,
                    ready_notifications + completed_notifications,
                )
            summary["pr_reviews_posted"] = self._post_missing_pr_reviews()
            self._notify_run_activity_summary(summary)
            summary["notifications_sent"] = max(summary["notifications_sent"], self._slack_notifications_sent)
            self._log_event("run_cycle", "completed", "오케스트레이션 실행 사이클을 마쳤습니다.", details=summary)
            return summary
        except Exception as exc:
            self._notify_run_failure(self._summarize_exception(exc))
            raise

    def _recover_stale_running_subtasks(self) -> int:
        stale_after = timedelta(minutes=max(1, int(self.config.stale_running_recovery_minutes)))
        rows = self.state.list_subtasks_by_status([self.config.jira_subtask_running_status])
        now = datetime.utcnow()
        recovered = 0
        for row in rows:
            if self._row_is_blocked(row):
                continue
            latest_run = self.state.get_latest_worker_run(str(row["jira_key"]))
            if latest_run is None or str(latest_run["status"] or "") != "running":
                continue
            updated_at = str(latest_run["updated_at"] or latest_run["created_at"] or "").strip()
            if not updated_at:
                continue
            try:
                updated_dt = datetime.strptime(updated_at, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            if now - updated_dt < stale_after:
                continue
            jira_key = str(row["jira_key"])
            reason = (
                f"오케스트레이터가 {self.config.stale_running_recovery_minutes}분 이상 갱신되지 않은 실행 흔적을 감지해 "
                "서브태스크를 대기열로 복구했습니다."
            )
            self.state.update_subtask_status(
                jira_key,
                self.config.jira_subtask_queued_status,
                last_error="",
            )
            self.state.mark_latest_worker_run(jira_key, "interrupted")
            try:
                self.jira.transition_issue(jira_key, self.config.jira_subtask_queued_status)
            except Exception:
                pass
            try:
                self.jira.add_comment(jira_key, reason)
            except IntegrationError:
                pass
            recovered += 1
            self._log_event(
                "stale_subtask_recovered",
                "completed",
                "오래 멈춘 서브태스크를 대기열로 복구했습니다.",
                parent_key=str(row["parent_jira_key"]),
                subtask_key=jira_key,
                details={"reason": reason},
            )
        return recovered

    def _sync_merged_pull_requests(self) -> int:
        synced = 0
        for row in self.state.list_subtasks():
            if not row["pr_number"]:
                continue
            if str(row["status"]) == self.config.jira_subtask_done_status:
                continue
            lock_path = self.config.lock_dir / f"subtask-{row['jira_key']}.lock"
            try:
                with FileLock(lock_path):
                    fresh = self.state.get_subtask(str(row["jira_key"]))
                    if fresh is None or not fresh["pr_number"]:
                        continue
                    if str(fresh["status"]) == self.config.jira_subtask_done_status:
                        continue
                    if self._sync_merged_pull_request_for_subtask(dict(fresh)):
                        synced += 1
            except RetriableIntegrationError:
                continue
            except (IntegrationError, CommandError, ValidationError):
                continue
            except Exception:
                continue
        return synced

    def _recover_dependency_blocked_subtasks(self) -> int:
        recovered = 0
        while True:
            iteration_recovered = 0
            rows = self.state.list_subtasks_by_status([self.config.jira_subtask_blocked_status])
            for row in rows:
                jira_key = str(row["jira_key"])
                reason = str(row["last_error"] or "").strip()
                if not reason.startswith("Dependency gate failed:"):
                    continue
                gate = self._dependency_gate(row)
                if gate and gate.startswith("blocked:"):
                    continue
                self.state.update_subtask_status(
                    jira_key,
                    self.config.jira_subtask_queued_status,
                    last_error="",
                )
                try:
                    self.jira.transition_issue(jira_key, self.config.jira_subtask_queued_status)
                except Exception:
                    pass
                try:
                    self.jira.add_comment(
                        jira_key,
                        "\n".join(
                            [
                                "선행 서브태스크의 차단이 해소되어 이 작업을 다시 대기열로 복구했습니다.",
                                f"이전 차단 사유: {reason}",
                                "다음 실행에서 다시 조건을 평가하고 작업을 이어갑니다.",
                            ]
                        ),
                    )
                except IntegrationError:
                    pass
                iteration_recovered += 1
                recovered += 1
                self._log_event(
                    "dependency_block_recovered",
                    "completed",
                    "선행 서브태스크 차단이 해소되어 작업을 다시 대기열로 복구했습니다.",
                    parent_key=str(row["parent_jira_key"]),
                    subtask_key=jira_key,
                    details={"previous_reason": reason, "next_gate": gate or "ready"},
                )
            if iteration_recovered == 0:
                break
        return recovered

    def _recover_provider_unavailable_blocked_subtasks(self) -> int:
        statuses = list(
            dict.fromkeys(
                [
                    self.config.jira_subtask_blocked_status,
                    self.config.jira_subtask_running_status,
                ]
            )
        )
        recovered = 0
        for row in self.state.list_subtasks_by_status(statuses):
            reason = str(row["last_error"] or "").strip()
            if not self._is_ai_provider_auth_error(CommandError(reason)):
                continue
            latest_run = self.state.get_latest_worker_run(str(row["jira_key"]))
            if latest_run is not None and str(latest_run["status"] or "").strip() == "running":
                continue
            failed_provider = self._capacity_provider_for_exception(CommandError(reason), "claude")
            candidates = self._worker_provider_candidates_for_row(dict(row))
            fallback_candidates = [
                provider
                for provider in candidates
                if provider != failed_provider
                and not self._provider_in_cooldown(provider)
                and self._worker_provider_available(provider)
            ]
            if not fallback_candidates:
                continue
            jira_key = str(row["jira_key"])
            self._activate_provider_cooldown(failed_provider, CommandError(reason))
            recovery_reason = (
                f"대체 공급자 {fallback_candidates[0]} 재시도 대기: "
                f"{self._summarize_exception(CommandError(reason))}"
            )
            self.state.clear_subtask_defer(jira_key)
            self.state.update_subtask_status(
                jira_key,
                self.config.jira_subtask_queued_status,
                last_error=recovery_reason,
            )
            self.state.mark_latest_worker_run(jira_key, "interrupted")
            try:
                self.jira.transition_issue(jira_key, self.config.jira_subtask_queued_status)
            except Exception:
                pass
            try:
                self.jira.add_comment(
                    jira_key,
                    "\n".join(
                        [
                            f"{failed_provider} 인증 실패를 감지해 {fallback_candidates[0]} 작업자로 전환합니다.",
                            f"사유: {self._short_text(reason, 500)}",
                            "서브태스크를 재작업 대기열로 복구했으며 다음 실행에서 이어갑니다.",
                        ]
                    ),
                )
            except IntegrationError:
                pass
            self._record_run_activity(
                "reworks",
                {
                    "parent_key": str(row["parent_jira_key"]),
                    "subtask_key": jira_key,
                    "feedback_summary": self._short_text(reason, 120),
                    "reason_label": f"{failed_provider} 인증 실패 공급자 폴백",
                },
            )
            self._log_event(
                "provider_block_recovered",
                "waiting",
                "인증에 실패한 작업자를 건너뛰고 대체 공급자로 재큐잉했습니다.",
                parent_key=str(row["parent_jira_key"]),
                subtask_key=jira_key,
                details={
                    "failed_provider": failed_provider,
                    "fallback_provider": fallback_candidates[0],
                    "reason": reason,
                },
            )
            recovered += 1
        return recovered

    def _recover_scope_overlap_blocked_subtasks(self) -> int:
        recovered = 0
        rows = self.state.list_subtasks_by_status([self.config.jira_subtask_blocked_status])
        for row in rows:
            jira_key = str(row["jira_key"])
            reason = str(row["last_error"] or "").strip()
            if TASK_SCOPE_OVERLAP_MARKER not in reason:
                continue
            overlap_gate = self._scope_overlap_gate(row)
            if overlap_gate is not None:
                continue
            self.state.update_subtask_status(
                jira_key,
                self.config.jira_subtask_queued_status,
                last_error="",
            )
            try:
                self.jira.transition_issue(jira_key, self.config.jira_subtask_queued_status)
            except Exception:
                pass
            try:
                self.jira.add_comment(
                    jira_key,
                    "\n".join(
                        [
                            "작업 범위 충돌이 해소되어 이 작업을 다시 대기열로 복구했습니다.",
                            f"이전 충돌 사유: {reason}",
                            "다음 실행에서 다시 조건을 평가하고 작업을 이어갑니다.",
                        ]
                    ),
                )
            except IntegrationError:
                pass
            recovered += 1
            self._log_event(
                "scope_overlap_recovered",
                "completed",
                "작업 범위 충돌이 해소되어 작업을 다시 대기열로 복구했습니다.",
                parent_key=str(row["parent_jira_key"]),
                subtask_key=jira_key,
                details={"previous_reason": reason},
            )
        return recovered

    def _sync_waiting_jira_states(self) -> int:
        synced = 0
        for row in self.state.list_tickets():
            phase = str(row["phase"] or "").strip()
            if phase in {"waiting_on_dependencies", "waiting_on_dependency_approval", "planning_deferred"}:
                if self._transition_parent_to_wait(str(row["jira_key"])):
                    synced += 1
        for row in self.state.list_subtasks():
            deferred_until = str(row["deferred_until"] or "").strip()
            if self._row_is_blocked(row) or deferred_until:
                if self._transition_subtask_to_wait(str(row["jira_key"])):
                    synced += 1
        return synced

    def _transition_parent_to_wait(self, jira_key: str) -> bool:
        target_status = self.config.jira_parent_wait_status.strip()
        if not target_status:
            return False
        try:
            self.jira.transition_issue(jira_key, target_status)
            return True
        except Exception:
            return False

    def _transition_subtask_to_wait(self, jira_key: str) -> bool:
        target_status = self.config.jira_subtask_wait_status.strip()
        if not target_status:
            return False
        try:
            self.jira.transition_issue(jira_key, target_status)
            return True
        except Exception:
            return False

    def _sync_merged_pull_request_for_subtask(self, row: Dict[str, object]) -> bool:
        pr_number = row["pr_number"]
        if not pr_number:
            return False
        pr = self.github.get_pull_request(int(pr_number))
        pr_url = str(pr.get("html_url") or pr.get("url", "")).strip()
        self.state.save_pull_request(
            repository=str(row["repo"]),
            pr_number=int(pr_number),
            subtask_key=str(row["jira_key"]),
            title=str(pr.get("title") or row["title"]),
            url=pr_url,
            body=str(pr.get("body") or ""),
            status="merged" if pr.get("merged") else str(pr.get("state") or "open"),
        )
        if not pr.get("merged"):
            return False
        jira_key = str(row["jira_key"])
        try:
            self.jira.transition_issue(jira_key, self.config.jira_subtask_done_status)
        except Exception as exc:
            self.state.update_subtask_status(
                jira_key,
                str(row["status"]),
                last_error=(
                    f"PR은 병합되었지만 Jira 이슈를 {self.config.jira_subtask_done_status} 상태로 옮기지 못했습니다: {exc}"
                ),
                pr_number=int(pr_number),
                pr_url=pr_url,
            )
            return False
        self.state.update_subtask_status(
            jira_key,
            self.config.jira_subtask_done_status,
            last_error="",
            pr_number=int(pr_number),
            pr_url=pr_url,
        )
        merged_at = str(pr.get("merged_at") or pr.get("closed_at") or "").strip()
        message_lines = [
            "PR이 병합되어 서브태스크 상태를 End로 동기화했습니다.",
            f"PR: {pr_url}",
        ]
        if merged_at:
            message_lines.append(f"병합 시각: {merged_at}")
        try:
            self.jira.add_comment(jira_key, "\n".join(message_lines))
        except IntegrationError:
            pass
        return True

    def _sync_completed_parent_tickets(self) -> int:
        synced = 0
        for parent_key in self.state.list_parent_keys():
            lock_path = self.config.lock_dir / f"ticket-{parent_key}.lock"
            try:
                with FileLock(lock_path):
                    if self._sync_completed_parent_ticket(parent_key):
                        synced += 1
            except RetriableIntegrationError:
                continue
            except (IntegrationError, CommandError, ValidationError):
                continue
            except Exception:
                continue
        return synced

    def _sync_completed_parent_ticket(self, parent_key: str) -> bool:
        subtasks = self.state.list_subtasks_for_parent(parent_key)
        if not subtasks:
            return False
        if any(str(row["status"]) != self.config.jira_subtask_done_status for row in subtasks):
            return False
        ticket_row = self.state.get_ticket(parent_key)
        if ticket_row is None:
            return False
        current_phase = str(ticket_row["phase"] or "").strip()
        if current_phase == self.config.jira_parent_done_status:
            return False
        try:
            self.jira.transition_issue(parent_key, self.config.jira_parent_done_status)
        except Exception as exc:
            self.state.upsert_ticket(
                parent_key,
                ticket_row["issue_id"],
                ticket_row["summary"],
                phase=current_phase or self.config.jira_parent_review_status,
                repo=ticket_row["repo"],
                base_branch=ticket_row["base_branch"],
                labels=json.loads(ticket_row["labels_json"]),
                last_plan_hash=ticket_row["last_plan_hash"],
                last_event=ticket_row["last_event"] or "",
                last_error=(
                    f"모든 subtask는 완료되었지만 부모 Jira 이슈를 {self.config.jira_parent_done_status} 상태로 옮기지 못했습니다: {exc}"
                ),
            )
            return False
        self.state.upsert_ticket(
            parent_key,
            ticket_row["issue_id"],
            ticket_row["summary"],
            phase=self.config.jira_parent_done_status,
            repo=ticket_row["repo"],
            base_branch=ticket_row["base_branch"],
            labels=json.loads(ticket_row["labels_json"]),
            last_plan_hash=ticket_row["last_plan_hash"],
            last_event="All subtasks reached End.",
            last_error="",
        )
        lines = [
            "모든 subtask의 PR이 병합되어 부모 티켓 상태를 End로 동기화했습니다.",
            "완료된 subtask:",
        ]
        for row in subtasks:
            pr_url = str(row["pr_url"] or "").strip()
            if pr_url:
                lines.append(f"- {row['jira_key']} ({pr_url})")
            else:
                lines.append(f"- {row['jira_key']}")
        try:
            self.jira.add_comment(parent_key, "\n".join(lines))
        except IntegrationError:
            pass
        return True

    def _process_parent_tickets(self) -> tuple[int, int]:
        if not self.config.planner_enabled:
            self._log_event("parent_planning", "skipped", "플래너가 비활성화되어 부모 티켓 플래닝을 건너뜁니다.")
            return 0, 0
        if not self._planning_providers_available():
            self._defer_parent_tickets_for_provider_cooldown()
            self._log_event("parent_planning", "waiting", "플래닝 공급자 cooldown으로 부모 티켓 플래닝을 건너뜁니다.")
            return 0, 0
        planned_count = 0
        created_count = 0
        try:
            tickets = self.jira.search_parent_tickets()
        except RetriableIntegrationError:
            self._log_event("parent_discovery", "failed", "부모 티켓 조회가 일시 오류로 실패했습니다.")
            return 0, 0
        dependency_review_stats = self._review_parent_dependencies(tickets)
        if any(dependency_review_stats.values()):
            self._log_event(
                "parent_dependency_review",
                "completed",
                "AI 기반 부모 티켓 dependency 검토를 마쳤습니다.",
                details=dependency_review_stats,
            )
        inferred_links = self._auto_link_parent_dependencies(tickets)
        if inferred_links:
            self._log_event(
                "parent_dependency_inference",
                "completed",
                "실행 후보 부모 티켓들 사이의 선행 관계를 자동 추론해 Jira 링크를 생성했습니다.",
                details={"created": inferred_links},
            )
        for ticket in tickets:
            self._log_event(
                "parent_discovered",
                "started",
                "부모 티켓을 실행 후보로 확인했습니다.",
                parent_key=ticket.jira_key,
                details={"summary": ticket.summary, "dependencies": ticket.dependencies},
            )
            lock_path = self.config.lock_dir / f"ticket-{ticket.jira_key}.lock"
            try:
                with FileLock(lock_path):
                    if self._ticket_is_deferred(ticket.jira_key):
                        self._log_event("parent_deferred", "waiting", "부모 티켓이 defer 상태라 이번 실행에서 건너뜁니다.", parent_key=ticket.jira_key)
                        continue
                    pending_dependency_approvals = self._parent_dependency_approval_gate(ticket)
                    if pending_dependency_approvals:
                        self._handle_parent_dependency_approval_wait(ticket, pending_dependency_approvals)
                        continue
                    waiting_dependencies = self._parent_dependency_gate(ticket)
                    if waiting_dependencies:
                        self._handle_parent_dependency_wait(ticket, waiting_dependencies)
                        continue
                    planned, created = self._plan_ticket(ticket)
                    planned_count += planned
                    created_count += created
            except LockBusyError:
                self._log_event(
                    "parent_lock_busy",
                    "waiting",
                    "다른 작업이 이 부모 티켓을 처리 중이라 이번 실행에서는 건너뜁니다.",
                    parent_key=ticket.jira_key,
                )
                continue
            except RetriableIntegrationError as exc:
                self._handle_planning_failure(ticket, exc, phase="planning_retry")
                if self._planning_providers_available():
                    continue
                break
            except Exception as exc:
                self._handle_planning_failure(ticket, exc, phase="planning_failed")
                if self._planning_providers_available():
                    continue
                break
        return planned_count, created_count

    def _sync_jira_subtasks_for_known_parents(self) -> int:
        imported = 0
        skip_phases = {self.config.jira_parent_done_status, "completed_by_issue_generation"}
        for parent_row in self.state.list_tickets():
            parent_key = str(parent_row["jira_key"])
            phase = str(parent_row["phase"] or "").strip()
            if phase in skip_phases:
                continue
            lock_path = self.config.lock_dir / f"ticket-{parent_key}.lock"
            try:
                with FileLock(lock_path):
                    imported += self._import_missing_jira_subtasks_for_parent(parent_row)
            except LockBusyError:
                self._log_event(
                    "jira_subtask_import",
                    "waiting",
                    "부모 티켓 락이 사용 중이라 Jira 서브태스크 동기화를 건너뜁니다.",
                    parent_key=parent_key,
                )
            except RetriableIntegrationError as exc:
                self._log_event(
                    "jira_subtask_import",
                    "failed",
                    "Jira 서브태스크 동기화가 일시 오류로 실패했습니다.",
                    parent_key=parent_key,
                    details={"error": self._summarize_exception(exc)},
                )
            except Exception as exc:
                self._log_event(
                    "jira_subtask_import",
                    "failed",
                    "Jira 서브태스크 동기화 중 오류가 발생해 해당 부모 티켓을 건너뜁니다.",
                    parent_key=parent_key,
                    details={"error": self._summarize_exception(exc)},
                )
        return imported

    def _import_missing_jira_subtasks_for_parent(self, parent_row: Dict[str, object]) -> int:
        parent_key = str(parent_row["jira_key"])
        jira_subtasks = self.jira.list_subtasks_for_parent(parent_key)
        existing_rows = self.state.list_subtasks_for_parent(parent_key)
        title_to_key = {
            str(row["title"]).strip(): str(row["jira_key"])
            for row in existing_rows
            if str(row["title"]).strip()
        }
        next_position = max((int(row["plan_position"]) for row in existing_rows), default=0) + 1
        imported = 0
        for ticket in jira_subtasks:
            if self.state.get_subtask(ticket.jira_key) is not None:
                continue
            if ticket.parent_key and ticket.parent_key != parent_key:
                self._log_event(
                    "jira_subtask_import",
                    "skipped",
                    "Jira 서브태스크 parent가 예상 부모 티켓과 달라 가져오지 않았습니다.",
                    parent_key=parent_key,
                    subtask_key=ticket.jira_key,
                    details={"actual_parent": ticket.parent_key},
                )
                continue
            plan = self._subtask_plan_from_jira_subtask(ticket, parent_key, title_to_key)
            branch_name = self._branch_name(ticket.jira_key, plan.title)
            worktree_path = str(self.git.worktree_path_for(branch_name))
            self.state.save_subtask(
                jira_key=ticket.jira_key,
                parent_jira_key=parent_key,
                title=plan.title,
                description=self._encode_subtask_storage(plan),
                status=self.config.jira_subtask_queued_status,
                repo=str(parent_row["repo"] or ticket.target_repo or self.config.github_repository),
                base_branch=str(parent_row["base_branch"] or ticket.base_branch or self.config.default_base_branch),
                branch_name=branch_name,
                worktree_path=worktree_path,
                allowed_paths=plan.allowed_paths,
                tests=plan.test_commands,
                acceptance=plan.acceptance_criteria,
                dependencies=plan.dependencies,
                plan_position=next_position,
            )
            try:
                self.jira.transition_issue(ticket.jira_key, self.config.jira_subtask_queued_status)
            except Exception:
                pass
            try:
                self.jira.add_comment(
                    ticket.jira_key,
                    "기존 Jira Subtask를 오케스트레이터 실행 큐로 가져왔습니다. 다음 실행 대상 평가에 포함됩니다.",
                )
            except IntegrationError:
                pass
            title_to_key[plan.title] = ticket.jira_key
            imported += 1
            next_position += 1
            self._record_run_activity(
                "imported_subtasks",
                {
                    "parent_key": parent_key,
                    "subtask_key": ticket.jira_key,
                    "title": plan.title,
                },
            )
            self._log_event(
                "jira_subtask_import",
                "completed",
                "로컬 DB에 없는 Jira 서브태스크를 실행 큐로 가져왔습니다.",
                parent_key=parent_key,
                subtask_key=ticket.jira_key,
                details={"title": plan.title, "dependencies": plan.dependencies},
            )
        return imported

    def _subtask_plan_from_jira_subtask(
        self,
        ticket: TicketEnvelope,
        parent_key: str,
        title_to_key: Dict[str, str],
    ) -> SubtaskPlan:
        description_text = ticket.description.strip()
        base_description = self._base_description_from_jira_subtask_description(description_text, parent_key)
        if not base_description:
            base_description = ticket.summary
        acceptance = (
            ticket.acceptance_criteria
            or self._extract_jira_description_list(
                description_text,
                ("완료 기준", "Acceptance Criteria", "Definition of Done", "Done Criteria"),
            )
            or ["요청된 변경이 반영되고 변경사항이 PR로 제출된다."]
        )
        dependencies = self._dedupe_strings(
            [
                *ticket.dependencies,
                *self._extract_jira_description_list(
                    description_text,
                    ("선행 작업", "선행 이슈", "Dependencies", "Depends On"),
                ),
            ]
        )
        execution_mode = (
            self._extract_jira_description_field(description_text, ("실행 모드", "Execution Mode"))
            or "claude_code"
        ).strip()
        if execution_mode == "openai_image":
            execution_mode = "codex_imagegen"
        if execution_mode not in {"claude_code", "codex_imagegen"}:
            execution_mode = "claude_code"
        task_profile = self._extract_jira_description_field(description_text, ("작업 프로파일", "Task Profile"))
        image_prompt = self._extract_jira_description_field(description_text, ("이미지 프롬프트", "Image Prompt")) or None
        image_output_path = (
            self._extract_jira_description_field(description_text, ("이미지 출력 경로", "Image Output Path")) or None
        )
        subtask = SubtaskPlan(
            title=ticket.summary or ticket.jira_key,
            description=base_description,
            acceptance_criteria=acceptance,
            task_profile=task_profile or DEFAULT_TASK_PROFILE,
            deliverable_type=self._extract_jira_description_field(
                description_text,
                ("산출물 유형", "Deliverable Type"),
            )
            or None,
            allowed_paths=self._extract_jira_description_list(
                description_text,
                ("허용 경로", "Allowed Paths", "권장 작업 범위"),
            ),
            test_commands=self._extract_jira_description_list(
                description_text,
                ("테스트 명령", "Test Commands", "Validation Commands"),
            ),
            dependencies=self._resolve_imported_subtask_dependencies(parent_key, dependencies, title_to_key),
            dependency_completion_mode=self._dependency_completion_mode_from_jira_description(description_text),
            execution_mode=execution_mode,
            image_prompt=image_prompt,
            image_output_path=image_output_path,
            image_size=self._extract_jira_description_field(description_text, ("이미지 크기", "Image Size")) or "auto",
            image_quality=self._extract_jira_description_field(description_text, ("이미지 품질", "Image Quality")) or "auto",
            image_background=self._extract_jira_description_field(description_text, ("이미지 배경", "Image Background")) or "auto",
            image_output_format=self._extract_jira_description_field(
                description_text,
                ("이미지 출력 형식", "Image Output Format"),
            )
            or "png",
        )
        normalized = self._normalize_subtask_plan(subtask)
        if normalized.task_scope.is_empty():
            normalized = replace(
                normalized,
                task_scope=infer_task_scope(
                    task_profile=normalized.task_profile,
                    project_adapter=self.config.project_adapter,
                    title=normalized.title,
                    description=normalized.description,
                    allowed_paths=normalized.allowed_paths,
                    test_commands=normalized.test_commands,
                    deliverable_type=str(normalized.deliverable_type or ""),
                ),
            )
        return normalized

    def _base_description_from_jira_subtask_description(self, text: str, parent_key: str) -> str:
        lines = text.splitlines()
        if lines and lines[0].strip() == f"부모 티켓: {parent_key}":
            lines = lines[1:]
            if lines and not lines[0].strip():
                lines = lines[1:]
        stop_headings = {
            "작업 프로파일",
            "산출물 유형",
            "실행 모드",
            "이미지 프롬프트",
            "이미지 출력 경로",
            "이미지 크기",
            "이미지 품질",
            "이미지 배경",
            "이미지 출력 형식",
            "완료 기준",
            "허용 경로",
            "테스트 명령",
            "선행 작업",
            "의존성 해제 조건",
            "Task Profile",
            "Deliverable Type",
            "Execution Mode",
            "Image Prompt",
            "Image Output Path",
            "Image Size",
            "Image Quality",
            "Image Background",
            "Image Output Format",
            "Acceptance Criteria",
            "Allowed Paths",
            "Test Commands",
            "Validation Commands",
            "Dependencies",
            "Depends On",
        }
        kept: List[str] = []
        for line in lines:
            normalized = line.strip().strip(":").lstrip("#").strip()
            if normalized in stop_headings:
                break
            if any(normalized.startswith(f"{heading}:") for heading in stop_headings):
                break
            kept.append(line)
        return "\n".join(kept).strip()

    def _dependency_completion_mode_from_jira_description(self, text: str) -> str:
        value = self._extract_jira_description_field(text, ("의존성 해제 조건", "Dependency Completion Mode")).lower()
        if value in {"merged", "merge", "병합 후"} or "병합" in value:
            return "merged"
        return "review"

    def _resolve_imported_subtask_dependencies(
        self,
        parent_key: str,
        dependencies: List[str],
        title_to_key: Dict[str, str],
    ) -> List[str]:
        resolved: List[str] = []
        sibling_titles = dict(title_to_key)
        if not sibling_titles:
            sibling_titles = {
                str(row["title"]).strip(): str(row["jira_key"])
                for row in self.state.list_subtasks_for_parent(parent_key)
                if str(row["title"]).strip()
            }
        for dependency in dependencies:
            value = dependency.strip()
            if not value:
                continue
            resolved_value = sibling_titles.get(value, value)
            if resolved_value not in resolved:
                resolved.append(resolved_value)
        return resolved

    def _extract_jira_description_field(self, text: str, labels: Iterable[str]) -> str:
        for label in labels:
            pattern = rf"(?mi)^\s*{re.escape(label)}\s*:\s*(.+?)\s*$"
            match = re.search(pattern, text)
            if match:
                return match.group(1).strip()
        return ""

    def _extract_jira_description_list(self, text: str, headings: Iterable[str]) -> List[str]:
        heading_names = {heading.strip().lower() for heading in headings}
        capture = False
        results: List[str] = []
        for raw_line in text.splitlines():
            line = raw_line.rstrip()
            normalized = line.strip().strip(":").lstrip("#").strip().lower()
            if normalized in heading_names:
                capture = True
                continue
            if capture and normalized and self._jira_description_line_is_heading(line, heading_names):
                break
            if not capture:
                continue
            stripped = line.strip()
            if not stripped:
                if results:
                    continue
                continue
            if stripped.startswith(("- [ ]", "- [x]", "- ", "* ")):
                parts = stripped.split(" ", 1)
                if len(parts) == 2:
                    results.append(parts[1].strip())
            elif re.match(r"^\d+\.\s+", stripped):
                results.append(re.sub(r"^\d+\.\s+", "", stripped))
            else:
                if results:
                    break
                results.append(stripped)
        return self._dedupe_strings(results)

    def _jira_description_line_is_heading(self, line: str, current_headings: set[str]) -> bool:
        stripped = line.strip()
        normalized = stripped.strip(":").lstrip("#").strip().lower()
        if normalized in current_headings:
            return False
        if stripped.endswith(":"):
            return True
        return bool(re.match(r"^\s{0,3}#{1,6}\s+", line))

    def _dedupe_strings(self, values: Iterable[str]) -> List[str]:
        deduped: List[str] = []
        for value in values:
            item = str(value).strip()
            if item and item not in deduped:
                deduped.append(item)
        return deduped

    def _plan_ticket(self, ticket: TicketEnvelope) -> tuple[int, int]:
        self._log_event("planning", "started", "부모 티켓 플래닝을 시작했습니다.", parent_key=ticket.jira_key)
        self.state.upsert_ticket(
            ticket.jira_key,
            ticket.issue_id,
            ticket.summary,
            phase="planning",
            repo=ticket.target_repo,
            base_branch=ticket.base_branch,
            labels=ticket.labels,
        )
        linked_source_context = self._linked_source_context(ticket)
        planning_revision_context = self._planning_revision_context(ticket.jira_key)
        if planning_revision_context:
            linked_source_context = self._join_context_sections(
                linked_source_context,
                planning_revision_context,
            )
        try:
            reference_root = self._reference_source_root(ticket.base_branch)
            reference_context = self._reference_guidance_context(ticket.base_branch, reference_root)
            plan, execution = self.planner.build_plan(
                ticket,
                reference_root,
                workspace_snapshot=self._planner_workspace_snapshot(reference_root),
                project_context=reference_context,
                linked_source_context=linked_source_context,
                jira_ticket_generation=self._is_jira_ticket_generation_request(ticket),
            )
        except Exception as exc:
            if self._is_ai_capacity_error(exc):
                self._activate_provider_cooldown("codex", exc)
            raise
        plan_hash = digest_json(plan.to_dict())
        existing_plan_run = self.state.get_plan_run(ticket.jira_key, plan_hash)
        if existing_plan_run is not None:
            existing_status = str(existing_plan_run["status"] or "").strip()
            if existing_status == "approved":
                self._log_event("planning", "skipped", "동일한 승인 플랜 해시가 이미 존재해 플래닝을 건너뜁니다.", parent_key=ticket.jira_key)
                return 0, 0
            self._log_event(
                "planning",
                "revision_retry",
                "동일한 플랜 해시가 이전에 승인되지 않았으므로 리뷰 수정 루프를 계속 진행합니다.",
                parent_key=ticket.jira_key,
                details={"existing_status": existing_status, "plan_hash": plan_hash},
            )
        self.jira.transition_issue(ticket.jira_key, self.config.jira_parent_planned_status)
        try:
            review = self.gemini.review_plan(ticket, plan, project_context=reference_context)
        except Exception as exc:
            if self._is_ai_capacity_error(exc):
                self._activate_provider_cooldown("gemini", exc)
            raise
        self.state.save_plan_run(ticket.jira_key, plan_hash, review.status, plan.to_dict(), review.to_dict())
        if review.status != "approved":
            self._log_event(
                "planning_review",
                "failed",
                "Gemini 플랜 검토에서 승인되지 않았습니다.",
                parent_key=ticket.jira_key,
                details={"reason": review.reason, "status": review.status},
            )
            self._restore_ticket_status(ticket)
            self.state.upsert_ticket(
                ticket.jira_key,
                ticket.issue_id,
                ticket.summary,
                phase="needs_revision",
                repo=ticket.target_repo,
                base_branch=ticket.base_branch,
                labels=ticket.labels,
                last_plan_hash=plan_hash,
                last_event=execution.stdout[:500],
                last_error=review.reason,
            )
            review_lines = ["Gemini 검토에서 이 플랜이 승인되지 않아 티켓 상태를 원래 단계로 되돌렸습니다.", f"사유: {review.reason}"]
            if review.revision_instructions:
                review_lines.append("")
                review_lines.append("수정 지시:")
                review_lines.extend(f"- {item}" for item in review.revision_instructions)
            self.jira.add_comment(ticket.jira_key, "\n".join(review_lines))
            return 1, 0
        effective_plan = self._augment_plan_dependencies(plan)
        if self._is_jira_ticket_generation_request(ticket):
            created_issues = self._create_jira_issues_from_plan(ticket, effective_plan)
            completed_phase = self._complete_generated_ticket_parent(ticket)
            self._record_run_activity(
                "generated_issues",
                {
                    "parent_key": ticket.jira_key,
                    "ticket_summary": ticket.summary,
                    "count": len(created_issues),
                    "issue_keys": [item["jira_key"] for item in created_issues],
                },
            )
            self.jira.add_comment(
                ticket.jira_key,
                self._format_generated_issue_comment(ticket, effective_plan, created_issues, completed_phase),
            )
            self.state.upsert_ticket(
                ticket.jira_key,
                ticket.issue_id,
                ticket.summary,
                phase=completed_phase,
                repo=ticket.target_repo,
                base_branch=ticket.base_branch,
                labels=ticket.labels,
                last_plan_hash=plan_hash,
                last_event=execution.stdout[:500],
            )
            self._log_event(
                "jira_issue_generation",
                "completed",
                "플랜을 기반으로 일반 Jira 작업 티켓을 생성했습니다.",
                parent_key=ticket.jira_key,
                details={"created_issues": [item["jira_key"] for item in created_issues]},
            )
            return 1, len(created_issues)
        created = 0
        if not self.state.parent_has_subtasks(ticket.jira_key):
            created_subtasks: List[Tuple[int, SubtaskPlan, str, str, str]] = []
            title_to_key: Dict[str, str] = {}
            for index, subtask in enumerate(effective_plan.subtasks, start=1):
                subtask_key = self.jira.create_subtask(ticket.jira_key, subtask, ticket.labels)
                title_to_key[subtask.title] = subtask_key
                branch_name = self._branch_name(subtask_key, subtask.title)
                worktree_path = str(self.git.worktree_path_for(branch_name))
                created_subtasks.append((index, subtask, subtask_key, branch_name, worktree_path))
            for index, subtask, subtask_key, branch_name, worktree_path in created_subtasks:
                self.state.save_subtask(
                    jira_key=subtask_key,
                    parent_jira_key=ticket.jira_key,
                    title=subtask.title,
                    description=self._encode_subtask_storage(subtask),
                    status=self.config.jira_subtask_queued_status,
                    repo=ticket.target_repo,
                    base_branch=ticket.base_branch,
                    branch_name=branch_name,
                    worktree_path=worktree_path,
                    allowed_paths=subtask.allowed_paths,
                    tests=subtask.test_commands,
                    acceptance=subtask.acceptance_criteria,
                    dependencies=self._resolve_dependency_references(subtask, title_to_key),
                    plan_position=index,
                )
                created += 1
            self._log_event(
                "subtasks_created",
                "completed",
                "플랜을 기반으로 Jira 서브태스크를 생성했습니다.",
                parent_key=ticket.jira_key,
                details={"created": created},
            )
        self.jira.transition_issue(ticket.jira_key, self.config.jira_parent_in_execution_status)
        self.jira.add_comment(ticket.jira_key, self._format_plan_comment(effective_plan, review.reason))
        self.state.upsert_ticket(
            ticket.jira_key,
            ticket.issue_id,
            ticket.summary,
            phase="in_execution",
            repo=ticket.target_repo,
            base_branch=ticket.base_branch,
            labels=ticket.labels,
            last_plan_hash=plan_hash,
            last_event=execution.stdout[:500],
        )
        self._record_run_activity(
            "planning",
            {
                "parent_key": ticket.jira_key,
                "ticket_summary": ticket.summary,
                "created_subtasks": created,
            },
        )
        self._log_event(
            "planning",
            "completed",
            "부모 티켓 플래닝과 검토가 완료되어 실행 단계로 전환했습니다.",
            parent_key=ticket.jira_key,
            details={"created_subtasks": created},
        )
        return 1, created

    def _is_jira_ticket_generation_request(self, ticket: TicketEnvelope) -> bool:
        text = f"{ticket.summary}\n{ticket.description}".lower()
        intent_terms = (
            "jira 티켓 생성",
            "jira 티켓 제작",
            "지라 티켓 생성",
            "지라 티켓 제작",
            "작업 티켓 생성",
            "작업 티켓 제작",
            "후속 작업 티켓 생성",
            "후속 작업 티켓 제작",
        )
        return any(term in text for term in intent_terms)

    def _generated_issue_base_branch(self, ticket: TicketEnvelope) -> str:
        text = f"{ticket.summary}\n{ticket.description}".lower()
        if "develop" in text or "develp" in text:
            return "develop"
        return ticket.base_branch

    def _create_jira_issues_from_plan(
        self,
        ticket: TicketEnvelope,
        plan: PlanBundle,
    ) -> List[Dict[str, str]]:
        project_key = ticket.jira_key.split("-", 1)[0]
        base_branch = self._generated_issue_base_branch(ticket)
        created: List[Dict[str, str]] = []
        title_to_key: Dict[str, str] = {}
        labels = sorted(set([*ticket.labels, "codex-generated", "codex-ready"]))
        for subtask in plan.subtasks:
            issue_key = self.jira.create_issue(
                project_key=project_key,
                summary=subtask.title,
                description=self.jira.render_generated_issue_description(
                    ticket.jira_key,
                    subtask,
                    ticket.target_repo,
                    base_branch,
                ),
                labels=labels,
                issue_type=self.config.jira_generated_issue_type,
            )
            created.append({"jira_key": issue_key, "title": subtask.title})
            title_to_key[subtask.title] = issue_key
        for subtask in plan.subtasks:
            issue_key = title_to_key[subtask.title]
            for dependency in self._resolve_dependency_references(subtask, title_to_key):
                if dependency == issue_key:
                    continue
                self.jira.create_issue_link(issue_key, dependency)
        return created

    def _auto_link_parent_dependencies(self, tickets: List[TicketEnvelope]) -> int:
        created = 0
        existing_suggestions = {
            (str(row["blocked_issue"]), str(row["blocking_issue"])): str(row["status"])
            for row in self.state.list_parent_dependency_suggestions(limit=2000)
        }
        for downstream in tickets:
            for upstream in tickets:
                if upstream.jira_key == downstream.jira_key:
                    continue
                if upstream.jira_key in downstream.dependencies:
                    continue
                if downstream.jira_key in upstream.dependencies:
                    continue
                if existing_suggestions.get((downstream.jira_key, upstream.jira_key)) in {"pending", "rejected"}:
                    continue
                if not self._should_infer_parent_dependency(upstream, downstream):
                    continue
                try:
                    self.jira.create_issue_link(downstream.jira_key, upstream.jira_key)
                except (IntegrationError, CommandError, ValidationError):
                    continue
                downstream.dependencies.append(upstream.jira_key)
                downstream.dependencies.sort()
                created += 1
        return created

    def _review_parent_dependencies(self, tickets: List[TicketEnvelope]) -> Dict[str, int]:
        stats = {"suggested": 0, "applied": 0, "pending": 0, "skipped": 0}
        if len(tickets) < 2:
            return stats
        try:
            reference_root = self._reference_source_root(tickets[0].base_branch if tickets else self.config.default_base_branch)
            reference_context = self._reference_guidance_context(
                tickets[0].base_branch if tickets else self.config.default_base_branch,
                reference_root,
            )
            bundle, _ = self.planner.review_parent_dependencies(
                tickets,
                reference_root,
                project_context=reference_context,
            )
        except Exception as exc:
            reason = self._summarize_exception(exc)
            if self._is_ai_capacity_error(exc):
                self._activate_provider_cooldown("codex", exc)
            self._log_event(
                "parent_dependency_review",
                "failed",
                "AI 기반 부모 dependency 검토가 실패해 기존 휴리스틱만 사용합니다.",
                details={"error": reason},
            )
            return stats
        ticket_map = {ticket.jira_key: ticket for ticket in tickets}
        existing_rows = self.state.list_parent_dependency_suggestions(limit=2000)
        existing_map = {
            (str(row["blocked_issue"]), str(row["blocking_issue"])): row
            for row in existing_rows
        }
        graph: Dict[str, set[str]] = {ticket.jira_key: set(ticket.dependencies) for ticket in tickets}
        seen_pairs: set[tuple[str, str]] = set()
        suggestions = sorted(bundle.suggestions, key=lambda item: item.confidence, reverse=True)
        stats["suggested"] = len(suggestions)
        for suggestion in suggestions:
            blocked_issue = suggestion.blocked_issue
            blocking_issue = suggestion.blocking_issue
            pair = (blocked_issue, blocking_issue)
            if pair in seen_pairs:
                stats["skipped"] += 1
                continue
            seen_pairs.add(pair)
            existing_row = existing_map.get(pair)
            if existing_row is not None and str(existing_row["status"]) == "rejected":
                stats["skipped"] += 1
                continue
            if suggestion.confidence < PARENT_DEPENDENCY_PENDING_CONFIDENCE:
                self.state.save_parent_dependency_suggestion(
                    blocked_issue=blocked_issue,
                    blocking_issue=blocking_issue,
                    reason=suggestion.reason,
                    confidence=suggestion.confidence,
                    source_model=self.config.codex_review_model or self.config.codex_model or self.config.codex_cmd,
                    status="skipped_validation",
                    validation_error="confidence below pending threshold",
                )
                stats["skipped"] += 1
                continue
            valid, validation_error = self._validate_parent_dependency_suggestion(suggestion, ticket_map, graph)
            if not valid:
                self.state.save_parent_dependency_suggestion(
                    blocked_issue=blocked_issue,
                    blocking_issue=blocking_issue,
                    reason=suggestion.reason,
                    confidence=suggestion.confidence,
                    source_model=self.config.codex_review_model or self.config.codex_model or self.config.codex_cmd,
                    status="skipped_validation",
                    validation_error=validation_error,
                )
                self._log_event(
                    "parent_dependency_suggestion_rejected",
                    "skipped",
                    "AI dependency 제안을 검증 단계에서 제외했습니다.",
                    parent_key=blocked_issue,
                    details={
                        "blocked_issue": blocked_issue,
                        "blocking_issue": blocking_issue,
                        "reason": validation_error,
                    },
                )
                stats["skipped"] += 1
                continue
            if suggestion.confidence >= PARENT_DEPENDENCY_AUTO_APPLY_CONFIDENCE:
                try:
                    if blocking_issue not in graph.setdefault(blocked_issue, set()):
                        self.jira.create_issue_link(blocked_issue, blocking_issue)
                except (IntegrationError, CommandError, ValidationError) as exc:
                    validation_error = self._summarize_exception(exc)
                    self.state.save_parent_dependency_suggestion(
                        blocked_issue=blocked_issue,
                        blocking_issue=blocking_issue,
                        reason=suggestion.reason,
                        confidence=suggestion.confidence,
                        source_model=self.config.codex_review_model or self.config.codex_model or self.config.codex_cmd,
                        status="skipped_validation",
                        validation_error=validation_error,
                    )
                    stats["skipped"] += 1
                    continue
                graph.setdefault(blocked_issue, set()).add(blocking_issue)
                blocked_ticket = ticket_map[blocked_issue]
                if blocking_issue not in blocked_ticket.dependencies:
                    blocked_ticket.dependencies.append(blocking_issue)
                    blocked_ticket.dependencies.sort()
                self.state.save_parent_dependency_suggestion(
                    blocked_issue=blocked_issue,
                    blocking_issue=blocking_issue,
                    reason=suggestion.reason,
                    confidence=suggestion.confidence,
                    source_model=self.config.codex_review_model or self.config.codex_model or self.config.codex_cmd,
                    status="applied",
                    validation_error="",
                )
                self._log_event(
                    "parent_dependency_applied",
                    "completed",
                    "AI dependency 제안을 자동 반영해 Jira blocked-by 링크를 생성했습니다.",
                    parent_key=blocked_issue,
                    details={
                        "blocked_issue": blocked_issue,
                        "blocking_issue": blocking_issue,
                        "confidence": suggestion.confidence,
                        "reason": suggestion.reason,
                    },
                )
                stats["applied"] += 1
                continue
            graph.setdefault(blocked_issue, set()).add(blocking_issue)
            self.state.save_parent_dependency_suggestion(
                blocked_issue=blocked_issue,
                blocking_issue=blocking_issue,
                reason=suggestion.reason,
                confidence=suggestion.confidence,
                source_model=self.config.codex_review_model or self.config.codex_model or self.config.codex_cmd,
                status="pending",
                validation_error="",
            )
            self._log_event(
                "parent_dependency_pending",
                "waiting",
                "AI dependency 제안이 사람 승인 대기로 등록되었습니다.",
                parent_key=blocked_issue,
                details={
                    "blocked_issue": blocked_issue,
                    "blocking_issue": blocking_issue,
                    "confidence": suggestion.confidence,
                    "reason": suggestion.reason,
                },
            )
            stats["pending"] += 1
        return stats

    def _validate_parent_dependency_suggestion(
        self,
        suggestion,
        ticket_map: Dict[str, TicketEnvelope],
        graph: Dict[str, set[str]],
    ) -> Tuple[bool, str]:
        blocked_issue = suggestion.blocked_issue.strip()
        blocking_issue = suggestion.blocking_issue.strip()
        if blocked_issue == blocking_issue:
            return False, "self dependency is not allowed"
        blocked_ticket = ticket_map.get(blocked_issue)
        blocking_ticket = ticket_map.get(blocking_issue)
        if blocked_ticket is None or blocking_ticket is None:
            return False, "unknown Jira key"
        if blocked_ticket.target_repo != blocking_ticket.target_repo:
            return False, "different target repo"
        if blocked_ticket.base_branch != blocking_ticket.base_branch:
            return False, "different base branch"
        if self._issue_status_is_done(blocked_ticket.current_status):
            return False, "blocked issue already done"
        if self._issue_status_is_done(blocking_ticket.current_status):
            return False, "blocking issue already done"
        if blocking_issue in graph.get(blocked_issue, set()):
            return False, "dependency already exists"
        if blocked_issue in graph.get(blocking_issue, set()):
            return False, "reverse dependency already exists"
        if self._would_create_parent_dependency_cycle(graph, blocked_issue, blocking_issue):
            return False, "cycle detected"
        return True, ""

    def _would_create_parent_dependency_cycle(
        self,
        graph: Dict[str, set[str]],
        blocked_issue: str,
        blocking_issue: str,
    ) -> bool:
        pending_graph = {key: set(value) for key, value in graph.items()}
        pending_graph.setdefault(blocked_issue, set()).add(blocking_issue)
        stack = [blocking_issue]
        seen: set[str] = set()
        while stack:
            current = stack.pop()
            if current == blocked_issue:
                return True
            if current in seen:
                continue
            seen.add(current)
            stack.extend(item for item in pending_graph.get(current, set()) if item not in seen)
        return False

    def _should_infer_parent_dependency(self, upstream: TicketEnvelope, downstream: TicketEnvelope) -> bool:
        if upstream.jira_key == downstream.jira_key:
            return False
        if upstream.target_repo != downstream.target_repo:
            return False
        if upstream.base_branch != downstream.base_branch:
            return False
        if self._issue_status_is_done(upstream.current_status):
            return False
        if not self._tickets_share_dependency_context(upstream, downstream):
            return False
        upstream_roles = self._dependency_roles_for_ticket(upstream)
        downstream_roles = self._dependency_roles_for_ticket(downstream)
        upstream_stage = self._dependency_stage_priority(upstream_roles)
        downstream_stage = self._dependency_stage_priority(downstream_roles)
        if upstream_stage is not None and downstream_stage is not None and upstream_stage >= downstream_stage:
            return False
        if "research" in upstream_roles and "implementation" in downstream_roles:
            return True
        if "research" in upstream_roles and "documentation" in downstream_roles:
            return True
        if "research" in upstream_roles and "release" in downstream_roles:
            return True
        if "foundation" in upstream_roles and "relocation" in downstream_roles:
            return True
        if "foundation" in upstream_roles and "implementation" in downstream_roles:
            return True
        if "foundation" in upstream_roles and "documentation" in downstream_roles:
            return True
        if "foundation" in upstream_roles and "release" in downstream_roles:
            return True
        if "implementation" in upstream_roles and "documentation" in downstream_roles:
            return True
        if "implementation" in upstream_roles and "release" in downstream_roles:
            return True
        if "relocation" in upstream_roles and "documentation" in downstream_roles:
            return True
        if "relocation" in upstream_roles and "release" in downstream_roles:
            return True
        if "documentation" in upstream_roles and "release" in downstream_roles:
            return True
        if self._downstream_explicitly_refers_to_upstream(upstream, downstream):
            return True
        return False

    def _issue_status_is_done(self, status: str) -> bool:
        normalized = status.strip().lower()
        return normalized in {
            self.config.jira_parent_done_status.strip().lower(),
            self.config.jira_subtask_done_status.strip().lower(),
        }

    def _tickets_share_dependency_context(self, upstream: TicketEnvelope, downstream: TicketEnvelope) -> bool:
        upstream_text = self._dependency_text_for_ticket(upstream)
        downstream_text = self._dependency_text_for_ticket(downstream)
        shared_markers = ("workspace", "archive", "폴더", "구조", "디렉터리", "a-04", "컨셉", "concept")
        if any(marker in upstream_text and marker in downstream_text for marker in shared_markers):
            return True
        upstream_tokens = self._significant_dependency_tokens(upstream_text)
        downstream_tokens = self._significant_dependency_tokens(downstream_text)
        return len(upstream_tokens & downstream_tokens) >= 2

    def _dependency_roles_for_ticket(self, ticket: TicketEnvelope) -> set[str]:
        text = self._dependency_text_for_ticket(ticket)
        roles: set[str] = set()
        if any(keyword in text for keyword in RESEARCH_DEPENDENCY_KEYWORDS):
            roles.add("research")
        if any(keyword in text for keyword in FOUNDATION_DEPENDENCY_KEYWORDS):
            roles.add("foundation")
        if any(keyword in text for keyword in IMPLEMENTATION_DEPENDENCY_KEYWORDS):
            roles.add("implementation")
        if any(keyword in text for keyword in RELOCATION_DEPENDENCY_KEYWORDS):
            roles.add("relocation")
        if any(keyword in text for keyword in DOCUMENTATION_DEPENDENCY_KEYWORDS):
            roles.add("documentation")
        if any(keyword in text for keyword in RELEASE_DEPENDENCY_KEYWORDS):
            roles.add("release")
        return roles

    def _dependency_text_for_ticket(self, ticket: TicketEnvelope) -> str:
        return " ".join(
            [
                ticket.summary,
                ticket.description,
                " ".join(ticket.acceptance_criteria),
                " ".join(ticket.linked_docs),
                ticket.target_repo,
                ticket.base_branch,
            ]
        ).lower()

    def _downstream_explicitly_refers_to_upstream(self, upstream: TicketEnvelope, downstream: TicketEnvelope) -> bool:
        downstream_reference_text = " ".join(
            [downstream.description, " ".join(downstream.acceptance_criteria)]
        ).lower()
        if not any(phrase in downstream_reference_text for phrase in DEPENDENCY_PHRASE_HINTS):
            return False
        upstream_roles = self._dependency_roles_for_ticket(upstream)
        downstream_roles = self._dependency_roles_for_ticket(downstream)
        upstream_stage = self._dependency_stage_priority(upstream_roles)
        downstream_stage = self._dependency_stage_priority(downstream_roles)
        if upstream_stage is None or downstream_stage is None or upstream_stage >= downstream_stage:
            return False
        return upstream.jira_key.lower() in downstream_reference_text

    def _dependency_stage_priority(self, roles: set[str]) -> Optional[int]:
        stage_order = (
            ("research", 0),
            ("foundation", 0),
            ("implementation", 1),
            ("relocation", 1),
            ("documentation", 2),
            ("release", 3),
        )
        priorities = [priority for role, priority in stage_order if role in roles]
        if not priorities:
            return None
        return min(priorities)

    def _significant_dependency_tokens(self, text: str) -> set[str]:
        tokens = set(re.findall(r"[a-z0-9가-힣]{2,}", text.lower()))
        return {token for token in tokens if token not in DEPENDENCY_TOKEN_STOPWORDS}

    def _normalize_subtask_plan(self, subtask: SubtaskPlan) -> SubtaskPlan:
        task_profile = self._resolve_task_profile(
            subtask.task_profile,
            title=subtask.title,
            description=subtask.description,
            allowed_paths=subtask.allowed_paths,
            test_commands=subtask.test_commands,
            execution_mode=subtask.execution_mode,
        )
        profile = get_task_profile_definition(task_profile)
        dependency_completion_mode = subtask.dependency_completion_mode or profile.default_dependency_completion_mode
        execution_mode = subtask.execution_mode
        if task_profile == "asset_creation" and execution_mode == "claude_code" and subtask.image_prompt:
            execution_mode = profile.default_execution_mode
        deliverable_type = (subtask.deliverable_type or "").strip() or default_deliverable_type_for(task_profile)
        version = int(subtask.task_profile_version or DEFAULT_TASK_PROFILE_VERSION)
        if version < 1:
            version = DEFAULT_TASK_PROFILE_VERSION
        return replace(
            subtask,
            task_profile=task_profile,
            task_profile_version=version,
            deliverable_type=deliverable_type,
            dependency_completion_mode=dependency_completion_mode,
            execution_mode=execution_mode,
        )

    def _augment_plan_dependencies(self, plan: PlanBundle) -> PlanBundle:
        normalized_subtasks = [self._normalize_subtask_plan(subtask) for subtask in plan.subtasks]
        dependency_graph_input = getattr(plan, "dependency_graph", {}) or {}
        title_to_subtask = {subtask.title: subtask for subtask in normalized_subtasks}
        dependency_map: Dict[str, List[str]] = {subtask.title: [] for subtask in normalized_subtasks}
        for subtask in normalized_subtasks:
            merged = dependency_map[subtask.title]
            for dependency in [*subtask.dependencies, *dependency_graph_input.get(subtask.title, [])]:
                normalized = dependency.strip()
                if not normalized or normalized == subtask.title or normalized in merged:
                    continue
                merged.append(normalized)
        for index, downstream in enumerate(normalized_subtasks):
            for upstream in normalized_subtasks[:index]:
                if upstream.title in dependency_map[downstream.title]:
                    continue
                if self._should_infer_subtask_dependency(upstream, downstream):
                    dependency_map[downstream.title].append(upstream.title)
        subtasks: List[SubtaskPlan] = []
        for subtask in normalized_subtasks:
            dependencies = list(dependency_map[subtask.title])
            dependency_completion_mode = subtask.dependency_completion_mode
            if (
                dependency_completion_mode == "review"
                and self._should_require_merged_dependency(subtask, dependencies, title_to_subtask)
            ):
                dependency_completion_mode = "merged"
            subtasks.append(
                replace(
                    subtask,
                    dependencies=dependencies,
                    dependency_completion_mode=dependency_completion_mode,
                )
            )
        dependency_graph = {
            title: deps
            for title, deps in dependency_map.items()
            if deps
        }
        return PlanBundle(
            parent_key=str(getattr(plan, "parent_key", "")),
            objective=str(getattr(plan, "objective", "")),
            summary=str(getattr(plan, "summary", "")),
            subtasks=subtasks,
            dependency_graph=dependency_graph,
        )

    def _should_infer_subtask_dependency(self, upstream: SubtaskPlan, downstream: SubtaskPlan) -> bool:
        if upstream.title == downstream.title:
            return False
        if not self._subtasks_share_dependency_context(upstream, downstream):
            return False
        upstream_roles = self._dependency_roles_for_subtask(upstream)
        downstream_roles = self._dependency_roles_for_subtask(downstream)
        if "foundation" in upstream_roles and "relocation" in downstream_roles:
            return True
        if "foundation" in upstream_roles and "documentation" in downstream_roles:
            return True
        if "relocation" in upstream_roles and "documentation" in downstream_roles:
            return True
        if "foundation" in upstream_roles and "foundation" not in downstream_roles:
            return True
        return False

    def _should_require_merged_dependency(
        self,
        subtask: SubtaskPlan,
        dependencies: List[str],
        title_to_subtask: Dict[str, SubtaskPlan],
    ) -> bool:
        if not dependencies:
            return False
        text = self._dependency_text_for_subtask(subtask)
        if any(keyword in text for keyword in MERGED_DEPENDENCY_HINTS):
            return True
        downstream_roles = self._dependency_roles_for_subtask(subtask)
        upstream_roles: set[str] = set()
        for dependency in dependencies:
            upstream = title_to_subtask.get(dependency)
            if upstream is None:
                continue
            upstream_roles.update(self._dependency_roles_for_subtask(upstream))
        followup_keywords = ("요약", "정리", "포지셔닝", "콘텐츠", "배치", "문구", "섹션", "강점")
        if "research" in upstream_roles and ("documentation" in downstream_roles or "implementation" in downstream_roles):
            return True
        if (
            "documentation" in upstream_roles
            and "documentation" in downstream_roles
            and any(keyword in text for keyword in followup_keywords)
        ):
            return True
        return False

    def _subtasks_share_dependency_context(self, upstream: SubtaskPlan, downstream: SubtaskPlan) -> bool:
        if self._allowed_paths_overlap(upstream.allowed_paths, downstream.allowed_paths):
            return True
        upstream_text = self._dependency_text_for_subtask(upstream)
        downstream_text = self._dependency_text_for_subtask(downstream)
        shared_markers = ("workspace", "archive", "폴더", "구조", "디렉터리", "a-04")
        return any(marker in upstream_text and marker in downstream_text for marker in shared_markers)

    def _dependency_roles_for_subtask(self, subtask: SubtaskPlan) -> set[str]:
        text = self._dependency_text_for_subtask(subtask)
        roles: set[str] = set()
        if any(keyword in text for keyword in RESEARCH_DEPENDENCY_KEYWORDS):
            roles.add("research")
        if any(keyword in text for keyword in FOUNDATION_DEPENDENCY_KEYWORDS):
            roles.add("foundation")
        if any(keyword in text for keyword in IMPLEMENTATION_DEPENDENCY_KEYWORDS):
            roles.add("implementation")
        if any(keyword in text for keyword in RELOCATION_DEPENDENCY_KEYWORDS):
            roles.add("relocation")
        if any(keyword in text for keyword in DOCUMENTATION_DEPENDENCY_KEYWORDS):
            roles.add("documentation")
        return roles

    def _dependency_text_for_subtask(self, subtask: SubtaskPlan) -> str:
        return " ".join(
            [
                subtask.title,
                subtask.description,
                " ".join(subtask.acceptance_criteria),
                " ".join(subtask.allowed_paths),
            ]
        ).lower()

    def _allowed_paths_overlap(self, left: List[str], right: List[str]) -> bool:
        left_paths = [item.strip().strip("/") for item in left if item.strip()]
        right_paths = [item.strip().strip("/") for item in right if item.strip()]
        if not left_paths or not right_paths:
            return False
        if "." in left_paths or "." in right_paths:
            return True
        for left_path in left_paths:
            for right_path in right_paths:
                if left_path == right_path:
                    return True
                if left_path.startswith(f"{right_path}/") or right_path.startswith(f"{left_path}/"):
                    return True
        return False

    def _complete_generated_ticket_parent(self, ticket: TicketEnvelope) -> str:
        try:
            self.jira.transition_issue(ticket.jira_key, self.config.jira_parent_done_status)
            return self.config.jira_parent_done_status
        except Exception:
            self.jira.transition_issue(ticket.jira_key, self.config.jira_parent_review_status)
            return self.config.jira_parent_review_status

    def _format_generated_issue_comment(
        self,
        ticket: TicketEnvelope,
        plan: PlanBundle,
        created_issues: List[Dict[str, str]],
        final_phase: str,
    ) -> str:
        lines = [
            "계획서를 바탕으로 후속 작업용 Jira 티켓 생성을 완료했습니다.",
            f"요약: {plan.summary}",
            f"상태 전환: {final_phase}",
            "",
            "생성된 티켓:",
        ]
        for item in created_issues:
            lines.append(f"- {item['jira_key']}: {item['title']}")
        if ticket.dependencies:
            lines.extend(["", "참고: 기존 선행 이슈 및 생성된 티켓 간 의존성 링크도 함께 반영했습니다."])
        return "\n".join(lines)

    def _handle_planning_failure(self, ticket: TicketEnvelope, exc: Exception, phase: str) -> None:
        reason = self._summarize_exception(exc)
        self._log_event(
            "planning",
            "failed",
            "부모 티켓 플래닝 중 오류가 발생했습니다.",
            parent_key=ticket.jira_key,
            details={"phase": phase, "error": reason},
        )
        self._restore_ticket_status(ticket)
        self.state.upsert_ticket(
            ticket.jira_key,
            ticket.issue_id,
            ticket.summary,
            phase=phase,
            repo=ticket.target_repo,
            base_branch=ticket.base_branch,
            labels=ticket.labels,
            last_error=reason,
        )
        if self._is_ai_capacity_error(exc):
            retry_at = self._deferred_until_utc()
            self.state.defer_ticket(ticket.jira_key, "planning_deferred", retry_at, reason)
            self._transition_parent_to_wait(ticket.jira_key)
            try:
                self.jira.add_comment(
                    ticket.jira_key,
                    "\n".join(
                        [
                            "AI 사용 한도 문제로 이번 플래닝을 완료하지 못했습니다.",
                            f"사유: {reason}",
                            f"다음 자동 재시도: {self._display_time_from_utc_text(retry_at)}",
                            "티켓 상태는 플래닝 전 단계로 되돌렸습니다.",
                        ]
                    ),
                )
            except IntegrationError:
                pass
            return
        try:
            self.jira.add_comment(
                ticket.jira_key,
                f"플래닝 중 오류가 발생해 티켓 상태를 이전 단계로 되돌렸습니다.\n사유: {reason}",
            )
        except IntegrationError:
            pass

    def _restore_ticket_status(self, ticket: TicketEnvelope) -> None:
        target_status = ticket.current_status.strip()
        if not target_status:
            return
        try:
            self.jira.transition_issue(ticket.jira_key, target_status)
        except Exception:
            return

    def _ticket_is_deferred(self, jira_key: str) -> bool:
        row = self.state.get_ticket(jira_key)
        if row is None:
            return False
        deferred_until = self._parse_db_timestamp(str(row["deferred_until"] or ""))
        if deferred_until is None:
            return False
        if deferred_until > datetime.utcnow():
            return True
        self.state.clear_ticket_defer(jira_key)
        return False

    def _planning_providers_available(self) -> bool:
        return not self._provider_in_cooldown("codex") and not self._provider_in_cooldown("gemini")

    def _parent_dependency_gate(self, ticket: TicketEnvelope) -> List[Dict[str, str]]:
        waiting: List[Dict[str, str]] = []
        for dependency in ticket.dependencies:
            dependency_key = dependency.strip()
            if not dependency_key or dependency_key == ticket.jira_key:
                continue
            status = self._issue_status_for_dependency(dependency_key)
            if status in self._completed_issue_statuses():
                continue
            waiting.append({"jira_key": dependency_key, "status": status})
        return waiting

    def _parent_dependency_approval_gate(self, ticket: TicketEnvelope) -> List[Dict[str, Any]]:
        waiting: List[Dict[str, Any]] = []
        for row in self.state.list_parent_dependency_suggestions_for_issue(ticket.jira_key):
            if str(row["status"]) != "pending":
                continue
            if str(row["blocked_issue"]) != ticket.jira_key:
                continue
            blocking_issue = str(row["blocking_issue"]).strip()
            if not blocking_issue or blocking_issue == ticket.jira_key:
                continue
            try:
                blocking_status = self._issue_status_for_dependency(blocking_issue)
            except IntegrationError:
                blocking_status = "Unknown"
            waiting.append(
                {
                    "suggestion_id": int(row["id"]),
                    "jira_key": blocking_issue,
                    "status": blocking_status,
                    "reason": str(row["reason"] or ""),
                    "confidence": float(row["confidence"]),
                }
            )
        return waiting

    def _issue_status_for_dependency(self, jira_key: str) -> str:
        ticket_row = self.state.get_ticket(jira_key)
        if ticket_row is not None:
            phase = str(ticket_row["phase"] or "").strip()
            if phase:
                if phase == self.config.jira_parent_done_status:
                    return self.config.jira_parent_done_status
                if phase == self.config.jira_subtask_done_status:
                    return self.config.jira_subtask_done_status
        subtask_row = self.state.get_subtask(jira_key)
        if subtask_row is not None:
            status = str(subtask_row["status"] or "").strip()
            if status:
                return status
        return self.jira.get_issue_status(jira_key)

    def _completed_issue_statuses(self) -> set[str]:
        return {
            self.config.jira_parent_done_status,
            self.config.jira_subtask_done_status,
        }

    def _handle_parent_dependency_wait(self, ticket: TicketEnvelope, waiting_dependencies: List[Dict[str, str]]) -> None:
        self.state.upsert_ticket(
            ticket.jira_key,
            ticket.issue_id,
            ticket.summary,
            phase="waiting_on_dependencies",
            repo=ticket.target_repo,
            base_branch=ticket.base_branch,
            labels=ticket.labels,
            last_event="Waiting on linked Jira issues before planning.",
            last_error="",
        )
        dependency_digest = digest_json(
            [
                {
                    "jira_key": item["jira_key"],
                    "status": item["status"],
                }
                for item in waiting_dependencies
            ]
        )
        message = self._build_parent_dependency_wait_message(ticket, waiting_dependencies)
        jira_dedup_key = f"parent-dependency-wait::{ticket.jira_key}::{dependency_digest}"
        if not self.state.notification_exists(jira_dedup_key):
            self.state.save_notification(
                jira_dedup_key,
                ticket.jira_key,
                "jira",
                "parent_dependency_wait",
                {"dependencies": waiting_dependencies, "message": message},
            )
            try:
                self.jira.add_comment(ticket.jira_key, message)
            except IntegrationError:
                pass
        self._log_event(
            "parent_dependency_wait",
            "waiting",
            "선행 이슈가 완료되지 않아 부모 티켓 플래닝을 보류했습니다.",
            parent_key=ticket.jira_key,
            details={"dependencies": waiting_dependencies},
        )
        self._transition_parent_to_wait(ticket.jira_key)

    def _handle_parent_dependency_approval_wait(
        self,
        ticket: TicketEnvelope,
        pending_suggestions: List[Dict[str, Any]],
    ) -> None:
        self.state.upsert_ticket(
            ticket.jira_key,
            ticket.issue_id,
            ticket.summary,
            phase="waiting_on_dependency_approval",
            repo=ticket.target_repo,
            base_branch=ticket.base_branch,
            labels=ticket.labels,
            last_event="Waiting on human approval for AI-suggested parent dependencies.",
            last_error="",
        )
        approval_digest = digest_json(
            [
                {
                    "suggestion_id": item["suggestion_id"],
                    "jira_key": item["jira_key"],
                    "confidence": item["confidence"],
                }
                for item in pending_suggestions
            ]
        )
        jira_dedup_key = f"parent-dependency-approval::{ticket.jira_key}::{approval_digest}"
        message = self._build_parent_dependency_approval_wait_message(ticket, pending_suggestions)
        if not self.state.notification_exists(jira_dedup_key):
            self.state.save_notification(
                jira_dedup_key,
                ticket.jira_key,
                "jira",
                "parent_dependency_approval_wait",
                {"suggestions": pending_suggestions, "message": message},
            )
            try:
                self.jira.add_comment(ticket.jira_key, message)
            except IntegrationError:
                pass
        slack_dedup_key = f"slack-parent-dependency-approval::{ticket.jira_key}::{approval_digest}"
        if not self.state.notification_exists(slack_dedup_key):
            slack_message = self._build_parent_dependency_approval_wait_slack_message(ticket, pending_suggestions)
            try:
                self._flush_pending_run_started_notification()
                self.slack.send_text(slack_message)
                self._slack_notifications_sent += 1
                self.state.save_notification(
                    slack_dedup_key,
                    ticket.jira_key,
                    "slack",
                    "parent_dependency_approval_wait",
                    {"suggestions": pending_suggestions, "message": slack_message},
                )
                self._log_event(
                    "slack_parent_dependency_approval_wait",
                    "completed",
                    "부모 dependency 승인 대기 Slack 알림을 전송했습니다.",
                    parent_key=ticket.jira_key,
                    details={"suggestions": pending_suggestions},
                )
            except IntegrationError:
                pass
        self._log_event(
            "parent_dependency_approval_wait",
            "waiting",
            "AI가 제안한 부모 dependency가 사람 승인 대기 중이라 플래닝을 보류했습니다.",
            parent_key=ticket.jira_key,
            details={"suggestions": pending_suggestions},
        )
        self._transition_parent_to_wait(ticket.jira_key)

    def _provider_in_cooldown(self, provider: str) -> bool:
        row = self.state.get_provider_cooldown(provider)
        if row is None:
            return False
        deferred_until = self._parse_db_timestamp(str(row["deferred_until"] or ""))
        if deferred_until is None:
            self.state.clear_provider_cooldown(provider)
            return False
        if deferred_until > datetime.utcnow():
            return True
        self.state.clear_provider_cooldown(provider)
        return False

    def _activate_provider_cooldown(self, provider: str, exc: Exception) -> None:
        retry_at = self._deferred_until_utc()
        self.state.set_provider_cooldown(provider, retry_at, self._summarize_exception(exc))

    def _worker_provider_candidates_for_row(self, row: Dict[str, object]) -> Tuple[str, ...]:
        description, metadata = self._decode_subtask_storage(str(row["description"]))
        execution_mode = str(metadata.get("execution_mode") or self._infer_execution_mode(description))
        if execution_mode == "openai_image":
            execution_mode = "codex_imagegen"
        return self._worker_provider_candidates(execution_mode)

    def _worker_provider_candidates(self, execution_mode: str) -> Tuple[str, ...]:
        if execution_mode == "codex_imagegen":
            return ("codex",)
        configured = self.config.worker_provider_priority or WORKER_PROVIDER_NAMES
        candidates: List[str] = []
        for raw_provider in configured:
            provider = str(raw_provider).strip().lower()
            if provider in WORKER_PROVIDER_NAMES and provider not in candidates:
                candidates.append(provider)
        return tuple(candidates or WORKER_PROVIDER_NAMES)

    def _provider_for_subtask_row(self, row: Dict[str, object]) -> str:
        return self._worker_provider_candidates_for_row(row)[0]

    def _task_profile_from_row(self, row: Dict[str, object]) -> str:
        description, metadata = self._decode_subtask_storage(str(row["description"]))
        execution_mode = str(metadata.get("execution_mode") or self._infer_execution_mode(description))
        return self._resolve_task_profile(
            metadata.get("task_profile"),
            title=str(row["title"]),
            description=description,
            allowed_paths=json.loads(row["allowed_paths_json"]),
            test_commands=json.loads(row["tests_json"]),
            execution_mode=execution_mode,
        )

    def _task_scope_from_row(self, row: Dict[str, object]) -> TaskScope:
        description, metadata = self._decode_subtask_storage(str(row["description"]))
        stored_scope = TaskScope.from_dict(metadata.get("task_scope") or {})
        if not stored_scope.is_empty():
            return stored_scope
        task_profile = self._task_profile_from_row(row)
        deliverable_type = str(metadata.get("deliverable_type") or default_deliverable_type_for(task_profile))
        worktree_path = Path(str(row["worktree_path"] or ""))
        return infer_task_scope(
            task_profile=task_profile,
            project_adapter=self.config.project_adapter,
            title=str(row["title"]),
            description=description,
            allowed_paths=json.loads(row["allowed_paths_json"]),
            test_commands=json.loads(row["tests_json"]),
            deliverable_type=deliverable_type,
            worktree_path=worktree_path if worktree_path.exists() else None,
        )

    def _scope_overlap_gate(self, row: Dict[str, object]) -> Optional[Tuple[str, TaskOverlapAlert]]:
        subtask_key = str(row["jira_key"])
        explicit_dependencies = set(json.loads(row["dependencies_json"] or "[]"))
        current_scope = self._task_scope_from_row(row)
        current_profile = self._task_profile_from_row(row)
        active_conflicts: set[tuple[str, str]] = set()
        pending_conflicts: list[tuple[str, TaskOverlapAlert]] = []
        for other in self.state.list_subtasks():
            other_key = str(other["jira_key"])
            if other_key == subtask_key:
                continue
            if str(other["repo"]) != str(row["repo"]) or str(other["base_branch"]) != str(row["base_branch"]):
                continue
            if str(other["status"]) == self.config.jira_subtask_done_status:
                continue
            if other_key in explicit_dependencies:
                continue
            other_dependencies = set(json.loads(other["dependencies_json"] or "[]"))
            if subtask_key in other_dependencies:
                continue
            conflict = detect_scope_overlap(
                current_key=subtask_key,
                current_scope=current_scope,
                current_profile=current_profile,
                conflicting_key=other_key,
                conflicting_scope=self._task_scope_from_row(other),
                conflicting_profile=self._task_profile_from_row(other),
            )
            if conflict is None:
                continue
            if self._scope_overlap_current_has_precedence(row, current_scope, other, self._task_scope_from_row(other), conflict):
                continue
            active_conflicts.add((subtask_key, other_key))
            self.state.save_task_overlap_alert(
                subtask_key=subtask_key,
                conflicting_subtask_key=other_key,
                severity=conflict.severity,
                reason=conflict.reason,
                details=conflict.to_dict(),
                status="pending",
            )
            pending_conflicts.append((other_key, conflict))
        for alert_row in self.state.list_task_overlap_alerts_for_subtask(subtask_key, limit=500):
            pair = (str(alert_row["subtask_key"]), str(alert_row["conflicting_subtask_key"]))
            if pair not in active_conflicts and str(alert_row["status"] or "") in {"pending", "approved"}:
                self.state.update_task_overlap_alert_status(int(alert_row["id"]), "resolved")
        if not pending_conflicts:
            return None
        pending_conflicts.sort(key=lambda item: (0 if item[1].severity == "hard_conflict" else 1, item[0]))
        return pending_conflicts[0]

    def _scope_overlap_current_has_precedence(
        self,
        current_row: Dict[str, object],
        current_scope: TaskScope,
        other_row: Dict[str, object],
        other_scope: TaskScope,
        conflict: TaskOverlapAlert,
    ) -> bool:
        if conflict.severity != "hard_conflict":
            return False
        current_priority = self._scope_overlap_priority_key(current_row, current_scope)
        other_priority = self._scope_overlap_priority_key(other_row, other_scope)
        return current_priority < other_priority

    def _scope_overlap_priority_key(
        self,
        row: Dict[str, object],
        scope: TaskScope,
    ) -> tuple[int, int, int, int]:
        pr_number = self._as_int(self._row_value(row, "pr_number"))
        has_pr_rank = 0 if pr_number > 0 else 1
        mutation_rank = {
            "scaffold": 0,
            "setup": 1,
            "feature": 2,
            "refactor": 3,
            "verification": 4,
        }.get(scope.mutation_level, 5)
        jira_rank = self._jira_key_sort_value(str(self._row_value(row, "jira_key") or ""))
        plan_position = self._as_int(self._row_value(row, "plan_position")) or 10_000
        return (has_pr_rank, mutation_rank, jira_rank, plan_position)

    def _as_int(self, value: object) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    def _row_value(self, row: Dict[str, object], key: str) -> object:
        if isinstance(row, dict):
            return row.get(key)
        try:
            return row[key]
        except (KeyError, IndexError, TypeError):
            return None

    def _jira_key_sort_value(self, jira_key: str) -> int:
        try:
            return int(jira_key.split("-")[-1])
        except (TypeError, ValueError):
            return 10_000_000

    def _note_scope_overlap_wait(self, row: Dict[str, object], conflicting_key: str, conflict: TaskOverlapAlert) -> None:
        jira_key = str(row["jira_key"])
        dedup_key = f"task-scope-overlap::{jira_key}::{conflicting_key}::{conflict.severity}"
        if self.state.notification_exists(dedup_key):
            return
        message = "\n".join(
            [
                "다른 서브태스크와 작업 범위가 많이 겹쳐 이번 실행에서는 자동으로 대기 상태로 돌렸습니다.",
                conflict.reason,
                f"겹치는 서브태스크: {conflicting_key}",
                "이 충돌은 예외 승인으로 우회하지 않고, 선행 작업 정리나 재플래닝으로 해결하는 편이 안전합니다.",
            ]
        )
        try:
            self.jira.add_comment(jira_key, message)
        except IntegrationError:
            pass
        self.state.save_notification(
            dedup_key,
            jira_key,
            "jira",
            "task_scope_overlap_wait",
            {
                "subtask_key": jira_key,
                "conflicting_subtask_key": conflicting_key,
                "severity": conflict.severity,
                "reason": conflict.reason,
            },
        )

    def _process_queued_subtasks(self) -> Dict[str, int]:
        if not self.config.worker_enabled:
            self._log_event("worker_queue", "skipped", "워커가 비활성화되어 서브태스크 실행을 건너뜁니다.")
            return {"workers_run": 0, "prs_opened": 0}
        workers_run = 0
        prs_opened = 0
        max_workers = int(self.config.max_subtasks_per_run)
        rows = self.state.list_subtasks_by_status(
            [self.config.jira_subtask_queued_status, self.config.jira_subtask_running_status],
        )
        rows = self._prioritize_subtask_queue_rows(rows)
        for row in rows:
            if max_workers > 0 and workers_run >= max_workers:
                self._log_event("worker_queue", "waiting", "이번 실행의 서브태스크 처리 상한에 도달했습니다.", details={"max_subtasks_per_run": max_workers})
                break
            if self._row_is_blocked(row):
                continue
            providers = self._worker_provider_candidates_for_row(row)
            available_providers = [provider for provider in providers if not self._provider_in_cooldown(provider)]
            if not available_providers:
                self._defer_subtask_for_provider_cooldown_skip(row, providers)
                self._log_event(
                    "subtask_wait",
                    "waiting",
                    "모든 작업자 후보가 cooldown 상태라 서브태스크 실행을 건너뜁니다.",
                    parent_key=str(row["parent_jira_key"]),
                    subtask_key=str(row["jira_key"]),
                    details={"providers": list(providers)},
                )
                continue
            provider = available_providers[0]
            overlap_gate = self._scope_overlap_gate(row)
            if overlap_gate is not None:
                conflicting_key, conflict = overlap_gate
                reason = f"{conflict.reason} | 겹치는 서브태스크: {conflicting_key}"
                self.state.update_subtask_status(
                    str(row["jira_key"]),
                    self.config.jira_subtask_blocked_status,
                    last_error=reason,
                )
                self._transition_subtask_to_wait(str(row["jira_key"]))
                self._note_scope_overlap_wait(row, conflicting_key, conflict)
                self._log_event(
                    "subtask_scope_overlap_wait",
                    "waiting",
                    "다른 서브태스크와 작업 범위가 크게 겹쳐 자동으로 대기 상태로 전환했습니다.",
                    parent_key=str(row["parent_jira_key"]),
                    subtask_key=str(row["jira_key"]),
                    details={
                        "conflicting_subtask_key": conflicting_key,
                        "severity": conflict.severity,
                        "reason": conflict.reason,
                    },
                )
                continue
            dependency_gate = self._dependency_gate(row)
            if dependency_gate == "waiting":
                self._transition_subtask_to_wait(str(row["jira_key"]))
                self._log_event("subtask_wait", "waiting", "선행 서브태스크 완료를 기다리고 있습니다.", parent_key=str(row["parent_jira_key"]), subtask_key=str(row["jira_key"]))
                continue
            lock_path = self.config.lock_dir / f"subtask-{row['jira_key']}.lock"
            try:
                with FileLock(lock_path):
                    overlap_gate = self._scope_overlap_gate(row)
                    if overlap_gate is not None:
                        conflicting_key, conflict = overlap_gate
                        reason = f"{conflict.reason} | 겹치는 서브태스크: {conflicting_key}"
                        self.state.update_subtask_status(
                            str(row["jira_key"]),
                            self.config.jira_subtask_blocked_status,
                            last_error=reason,
                        )
                        self._transition_subtask_to_wait(str(row["jira_key"]))
                        self._note_scope_overlap_wait(row, conflicting_key, conflict)
                        self._log_event(
                            "subtask_scope_overlap_wait",
                            "waiting",
                            "락 획득 후 재검사에서도 작업 범위 충돌이 남아 있어 대기합니다.",
                            parent_key=str(row["parent_jira_key"]),
                            subtask_key=str(row["jira_key"]),
                            details={
                                "conflicting_subtask_key": conflicting_key,
                                "severity": conflict.severity,
                                "reason": conflict.reason,
                            },
                        )
                        continue
                    dependency_gate = self._dependency_gate(row)
                    if dependency_gate == "waiting":
                        self._transition_subtask_to_wait(str(row["jira_key"]))
                        self._log_event("subtask_wait", "waiting", "선행 서브태스크 완료를 기다리고 있습니다.", parent_key=str(row["parent_jira_key"]), subtask_key=str(row["jira_key"]))
                        continue
                    if dependency_gate and dependency_gate.startswith("blocked:"):
                        reason = dependency_gate.split(":", 1)[1].strip()
                        self.state.update_subtask_status(
                            row["jira_key"],
                            self.config.jira_subtask_queued_status,
                            last_error=reason,
                        )
                        self._transition_subtask_to_wait(str(row["jira_key"]))
                        self._log_event(
                            "subtask_dependency_wait",
                            "waiting",
                            "선행 서브태스크 복구를 기다리며 현재 작업을 실행 대기 상태로 유지합니다.",
                            parent_key=str(row["parent_jira_key"]),
                            subtask_key=str(row["jira_key"]),
                            details={"reason": reason},
                        )
                        continue
                    workers_run += 1
                    if self._run_subtask(row):
                        prs_opened += 1
            except LockBusyError:
                self._log_event(
                    "subtask_lock_busy",
                    "waiting",
                    "다른 작업이 이 서브태스크를 처리 중이라 이번 실행에서는 건너뜁니다.",
                    parent_key=str(row["parent_jira_key"]),
                    subtask_key=str(row["jira_key"]),
                )
                continue
            except RetriableIntegrationError as exc:
                if self._is_ai_capacity_error(exc):
                    self._activate_provider_cooldown(self._capacity_provider_for_exception(exc, provider), exc)
                    self._defer_subtask_for_ai_capacity(row, exc)
                else:
                    reason = self._summarize_exception(exc)
                    self.state.update_subtask_status(
                        row["jira_key"],
                        self.config.jira_subtask_queued_status,
                        last_error=reason,
                    )
                    self._transition_subtask_to_wait(str(row["jira_key"]))
                    self._log_event("subtask_retry", "waiting", "일시 오류로 서브태스크를 큐 상태로 유지합니다.", parent_key=str(row["parent_jira_key"]), subtask_key=str(row["jira_key"]), details={"error": reason})
            except Exception as exc:
                if self._is_ai_capacity_error(exc):
                    self._activate_provider_cooldown(self._capacity_provider_for_exception(exc, provider), exc)
                    self._defer_subtask_for_ai_capacity(row, exc)
                elif self._is_timeout_error(exc):
                    self._requeue_subtask_after_timeout(row, exc)
                else:
                    reason = self._summarize_exception(exc)
                    self.state.update_subtask_status(
                        row["jira_key"],
                        self.config.jira_subtask_blocked_status,
                        last_error=reason,
                    )
                    self.state.mark_latest_worker_run(str(row["jira_key"]), "failed")
                    self._transition_subtask_to_wait(str(row["jira_key"]))
                    try:
                        self.jira.add_comment(row["jira_key"], f"Subtask execution failed: {reason}")
                    except IntegrationError as comment_exc:
                        self._log_event(
                            "subtask_failure_comment",
                            "failed",
                            "서브태스크 실패 기록용 Jira 코멘트를 남기지 못했지만 큐 처리는 계속합니다.",
                            parent_key=str(row["parent_jira_key"]),
                            subtask_key=str(row["jira_key"]),
                            details={"error": self._summarize_exception(comment_exc)},
                        )
                    self._notify_failure(row["parent_jira_key"], row["jira_key"], reason)
                    self._log_event("subtask_failed", "failed", "서브태스크 실행이 실패했습니다.", parent_key=str(row["parent_jira_key"]), subtask_key=str(row["jira_key"]), details={"error": reason})
        return {"workers_run": workers_run, "prs_opened": prs_opened}

    def _prioritize_subtask_queue_rows(self, rows: List[Dict[str, object]]) -> List[Dict[str, object]]:
        feedback_cache: dict[str, bool] = {}

        def has_feedback(row: Dict[str, object]) -> bool:
            jira_key = str(row["jira_key"])
            if jira_key in feedback_cache:
                return feedback_cache[jira_key]
            try:
                feedback_cache[jira_key] = self._feedback_payload_for_subtask(row) is not None
            except IntegrationError:
                feedback_cache[jira_key] = False
            return feedback_cache[jira_key]

        def sort_key(row: Dict[str, object]) -> tuple[int, int, float, int, str]:
            status_rank = 0 if str(row["status"]) == self.config.jira_subtask_running_status else 1
            feedback_rank = 0 if has_feedback(row) else 1
            updated = self._parse_db_timestamp(str(row["updated_at"] or ""))
            updated_ts = updated.timestamp() if updated is not None else 0.0
            time_rank = -updated_ts if feedback_rank == 0 else updated_ts
            plan_position = self._as_int(self._row_value(row, "plan_position")) or 10_000
            return (status_rank, feedback_rank, time_rank, plan_position, str(row["jira_key"]))

        return sorted(rows, key=sort_key)

    def _process_review_feedback(self) -> int:
        if not self.config.worker_enabled:
            return 0
        queued = 0
        rows = [
            row
            for row in self.state.list_subtasks()
            if row["pr_number"] and str(row["status"]) != self.config.jira_subtask_done_status
        ]
        for row in rows:
            lock_path = self.config.lock_dir / f"subtask-{row['jira_key']}.lock"
            try:
                with FileLock(lock_path):
                    fresh = self.state.get_subtask(str(row["jira_key"]))
                    if fresh is None:
                        continue
                    if not fresh["pr_number"] or str(fresh["status"]) == self.config.jira_subtask_done_status:
                        continue
                    if self._queue_subtask_for_review_feedback(fresh):
                        queued += 1
            except LockBusyError:
                self._log_event(
                    "review_feedback_lock_busy",
                    "waiting",
                    "다른 작업이 이 서브태스크를 처리 중이라 PR 피드백 재큐잉을 건너뜁니다.",
                    parent_key=str(row["parent_jira_key"]),
                    subtask_key=str(row["jira_key"]),
                )
                continue
            except RetriableIntegrationError:
                continue
        if queued:
            self._log_event("review_feedback_scan", "completed", "PR 재작업 피드백을 큐로 되돌렸습니다.", details={"queued": queued})
        return queued

    def _defer_subtask_for_ai_capacity(self, row: Dict[str, object], exc: Exception) -> None:
        jira_key = str(row["jira_key"])
        retry_at = self._deferred_until_utc()
        reason = self._summarize_exception(exc)
        self.state.defer_subtask(
            jira_key,
            self.config.jira_subtask_queued_status,
            retry_at,
            reason,
        )
        self.state.mark_latest_worker_run(jira_key, "deferred")
        self._transition_subtask_to_wait(jira_key)
        try:
            self.jira.add_comment(
                jira_key,
                "\n".join(
                        [
                            "AI 사용 한도 문제로 이번 실행에서는 작업을 진행하지 못했습니다.",
                            f"사유: {reason}",
                            f"다음 자동 재시도: {self._display_time_from_utc_text(retry_at)}",
                            "서브태스크는 대기열에서 잠시 제외했고, 지정 시각 이후 다시 큐에 복귀합니다.",
                        ]
                ),
            )
        except IntegrationError:
            pass
        self._log_event("subtask_deferred", "waiting", "AI 사용 한도 문제로 서브태스크를 defer 처리했습니다.", parent_key=str(row["parent_jira_key"]), subtask_key=jira_key, details={"error": reason, "retry_at": retry_at})

    def _defer_subtask_for_provider_cooldown_skip(self, row: Dict[str, object], providers: List[str]) -> None:
        jira_key = str(row["jira_key"])
        retry_at = self._next_provider_cooldown_retry_at(providers) or self._deferred_until_utc()
        reason = self._provider_cooldown_wait_reason(providers)
        self.state.defer_subtask(
            jira_key,
            self.config.jira_subtask_queued_status,
            retry_at,
            reason,
        )
        self._transition_subtask_to_wait(jira_key)
        try:
            self.jira.add_comment(
                jira_key,
                "\n".join(
                    [
                        "작업자 공급자 cooldown 때문에 이번 실행에서는 서브태스크를 시작하지 못했습니다.",
                        f"사유: {reason}",
                        f"다음 자동 재시도: {self._display_time_from_utc_text(retry_at)}",
                        "cooldown이 해제되면 다음 유효 실행에서 다시 대기열로 복귀합니다.",
                    ]
                ),
            )
        except IntegrationError:
            pass

    def _defer_parent_tickets_for_provider_cooldown(self) -> None:
        retry_at = self._next_provider_cooldown_retry_at(["codex", "gemini"]) or self._deferred_until_utc()
        reason = self._provider_cooldown_wait_reason(["codex", "gemini"])
        for row in self.state.list_tickets():
            jira_key = str(row["jira_key"] or "").strip()
            phase = str(row["phase"] or "").strip().lower()
            if not jira_key:
                continue
            if phase in {
                self.config.jira_parent_done_status.lower(),
                "done",
                "end",
                "complete",
                "completed",
                "waiting_on_dependencies",
                "waiting_on_dependency_approval",
            }:
                continue
            if self._ticket_is_deferred(jira_key):
                continue
            self.state.defer_ticket(jira_key, "planning_deferred", retry_at, reason)
            self._transition_parent_to_wait(jira_key)
            try:
                self.jira.add_comment(
                    jira_key,
                    "\n".join(
                        [
                            "플래닝 공급자 cooldown 때문에 이번 실행에서는 부모 티켓 플래닝을 시작하지 못했습니다.",
                            f"사유: {reason}",
                            f"다음 자동 재시도: {self._display_time_from_utc_text(retry_at)}",
                            "cooldown이 해제되면 다음 유효 실행에서 다시 플래닝 큐에 올립니다.",
                        ]
                    ),
                )
            except IntegrationError:
                pass

    def _next_provider_cooldown_retry_at(self, providers: Iterable[str]) -> str:
        timestamps: List[datetime] = []
        for provider in providers:
            row = self.state.get_provider_cooldown(str(provider))
            if row is None:
                continue
            deferred_until = self._parse_db_timestamp(str(row["deferred_until"] or ""))
            if deferred_until is not None and deferred_until > datetime.utcnow():
                timestamps.append(deferred_until)
        if not timestamps:
            return ""
        return min(timestamps).strftime("%Y-%m-%d %H:%M:%S")

    def _provider_cooldown_wait_reason(self, providers: Iterable[str]) -> str:
        reasons: List[str] = []
        for provider in providers:
            row = self.state.get_provider_cooldown(str(provider))
            if row is None:
                continue
            reason = self._summarize_exception(CommandError(str(row["reason"] or "")))
            if reason and f"{provider}: {reason}" not in reasons:
                reasons.append(f"{provider}: {reason}")
        if reasons:
            return "provider cooldown으로 자동 재시도 대기 중입니다. " + " | ".join(reasons)
        return "provider cooldown으로 자동 재시도 대기 중입니다."

    def _requeue_subtask_after_timeout(self, row: Dict[str, object], exc: Exception) -> None:
        jira_key = str(row["jira_key"])
        reason = self._summarize_exception(exc)
        self._discard_subtask_worktree(row, "timeout")
        self.state.update_subtask_status(
            jira_key,
            self.config.jira_subtask_queued_status,
            last_error=reason,
        )
        self.state.mark_latest_worker_run(jira_key, "timed_out")
        self._transition_subtask_to_wait(jira_key)
        try:
            self.jira.add_comment(
                jira_key,
                "\n".join(
                        [
                            "작업 실행이 시간 제한에 도달해 이번 런에서는 완료되지 않았습니다.",
                            f"사유: {self._short_text(reason, 500)}",
                            "서브태스크를 다시 대기열로 되돌렸습니다. 다음 실행에서 재시도할 수 있습니다.",
                        ]
                ),
            )
        except IntegrationError:
            pass
        self._notify_failure(str(row["parent_jira_key"]), jira_key, reason)
        self._log_event("subtask_timeout", "waiting", "서브태스크가 timeout으로 다시 큐에 들어갔습니다.", parent_key=str(row["parent_jira_key"]), subtask_key=jira_key, details={"error": reason})

    def _discard_subtask_worktree(self, row: Dict[str, object], reason: str) -> None:
        branch_name = str(row["branch_name"] or "").strip()
        if not branch_name:
            return
        try:
            self.git.discard_worktree(branch_name)
            self._log_event(
                "subtask_worktree_discarded",
                "completed",
                "재시도를 위해 에이전트 워크트리를 폐기했습니다.",
                parent_key=str(row["parent_jira_key"] or ""),
                subtask_key=str(row["jira_key"] or ""),
                details={"branch_name": branch_name, "reason": reason},
            )
        except CommandError as exc:
            self._log_event(
                "subtask_worktree_discard_failed",
                "failed",
                "에이전트 워크트리 폐기에 실패했습니다.",
                parent_key=str(row["parent_jira_key"] or ""),
                subtask_key=str(row["jira_key"] or ""),
                details={"branch_name": branch_name, "reason": reason, "error": self._summarize_exception(exc)},
            )

    def _requeue_subtask_after_unresolved_merge_conflict(
        self,
        row: Dict[str, object],
        *,
        base_ref: str,
        branch_name: str,
    ) -> bool:
        jira_key = str(row["jira_key"])
        parent_key = str(row["parent_jira_key"])
        reason = (
            f"PR conflict repair did not integrate latest base branch. "
            f"Expected {base_ref} to be an ancestor of {branch_name}."
        )
        self.state.update_subtask_status(
            jira_key,
            self.config.jira_subtask_queued_status,
            last_error=reason,
        )
        self.state.mark_latest_worker_run(jira_key, "merge_conflict_unresolved")
        self._transition_subtask_to_wait(jira_key)
        try:
            self.jira.add_comment(
                jira_key,
                "\n".join(
                    [
                        "PR 충돌 복구가 아직 완료되지 않아 서브태스크를 다시 대기열로 되돌렸습니다.",
                        f"사유: {reason}",
                        "다음 실행에서는 최신 기본 브랜치를 PR 브랜치에 반영하고 충돌을 해결하는 작업을 우선 수행합니다.",
                    ]
                ),
            )
        except IntegrationError:
            pass
        self._record_run_activity(
            "reworks",
            {
                "parent_key": parent_key,
                "subtask_key": jira_key,
                "feedback_summary": "PR conflict repair remained unresolved after worker run.",
            },
        )
        self._log_event(
            "merge_conflict_rework_incomplete",
            "waiting",
            "PR 충돌 복구가 완료되지 않아 서브태스크를 다시 큐에 넣었습니다.",
            parent_key=parent_key,
            subtask_key=jira_key,
            details={"base_ref": base_ref, "branch_name": branch_name},
        )
        return False

    def _post_missing_pr_reviews(self) -> int:
        posted = 0
        rows = self.state.list_subtasks_by_status([self.config.jira_subtask_pr_opened_status])
        for row in rows:
            if not row["pr_number"]:
                continue
            lock_path = self.config.lock_dir / f"subtask-{row['jira_key']}.lock"
            try:
                with FileLock(lock_path):
                    fresh = self.state.get_subtask(str(row["jira_key"]))
                    if fresh is None or fresh["status"] != self.config.jira_subtask_pr_opened_status:
                        continue
                    posted += self._post_pr_reviews_for_subtask(fresh)
            except LockBusyError:
                self._log_event(
                    "pr_review_lock_busy",
                    "waiting",
                    "다른 작업이 이 서브태스크를 처리 중이라 자동 PR 리뷰를 이번 실행에서는 건너뜁니다.",
                    parent_key=str(row["parent_jira_key"]),
                    subtask_key=str(row["jira_key"]),
                )
                continue
            except RetriableIntegrationError:
                continue
            except (IntegrationError, CommandError, ValidationError) as exc:
                self._note_pr_review_scan_failure(str(row["jira_key"]), exc)
                continue
        if posted:
            self._log_event("pr_review_backfill", "completed", "누락된 자동 PR 리뷰를 보충했습니다.", details={"posted": posted})
        return posted

    def _post_pr_reviews_for_subtask(self, row: Dict[str, object]) -> int:
        pr_number = row["pr_number"]
        if not pr_number:
            return 0
        pr = self.github.get_pull_request(int(pr_number))
        if pr.get("state") != "open" or pr.get("merged"):
            return 0
        head_sha = str(((pr.get("head") or {}).get("sha")) or "").strip()
        if not head_sha:
            return 0
        ticket, subtask = self._ticket_and_subtask_for_row(row)
        pr_context = self._pull_request_context(row, pr)
        diff_snapshot = self._pull_request_diff_snapshot(int(pr_number))
        posted = 0
        for reviewer in ("codex", "gemini"):
            if self._provider_in_cooldown(reviewer):
                continue
            dedup_key = f"pr-review::{reviewer}::{row['jira_key']}::{head_sha}"
            if self.state.notification_exists(dedup_key):
                continue
            if self._review_failure_in_cooldown(str(row["jira_key"]), reviewer, head_sha):
                continue
            try:
                review = self._generate_pr_review(
                    reviewer,
                    ticket,
                    str(row["jira_key"]),
                    subtask,
                    pr_context,
                    diff_snapshot,
                )
                response = self.github.add_issue_comment(
                    int(pr_number),
                    self._format_pr_review_comment(
                        reviewer,
                        str(row["jira_key"]),
                        int(pr_number),
                        pr.get("html_url") or pr.get("url", ""),
                        review,
                    ),
                )
                payload = {
                    "pr_number": int(pr_number),
                    "head_sha": head_sha,
                    "comment_id": response.get("id"),
                    "comment_url": response.get("html_url") or response.get("url", ""),
                    "review": review.to_dict(),
                }
                self.state.save_notification(dedup_key, str(row["jira_key"]), "github", f"pr_review_{reviewer}", payload)
                self._record_run_activity(
                    "pr_reviews",
                    {
                        "subtask_key": str(row["jira_key"]),
                        "reviewer": reviewer,
                        "pr_number": int(pr_number),
                        "pr_url": pr.get("html_url") or pr.get("url", ""),
                    },
                )
                posted += 1
            except (CommandError, IntegrationError, ValidationError) as exc:
                if self._is_ai_capacity_error(exc):
                    self._activate_provider_cooldown(reviewer, exc)
                self._note_pr_review_failure(str(row["jira_key"]), reviewer, head_sha, exc)
        return posted

    def _review_failure_in_cooldown(self, jira_key: str, reviewer: str, head_sha: str) -> bool:
        dedup_key = f"pr-review-failure::{reviewer}::{jira_key}::{head_sha}"
        row = self.state.get_notification(dedup_key)
        if row is None:
            return False
        sent_at = str(row["sent_at"] or "").strip()
        if not sent_at:
            return False
        try:
            timestamp = datetime.fromisoformat(sent_at)
        except ValueError:
            return False
        return datetime.utcnow() - timestamp < PR_REVIEW_FAILURE_COOLDOWN

    def _queue_subtask_for_review_feedback(self, row: Dict[str, object]) -> bool:
        pr_number = row["pr_number"]
        if not pr_number:
            return False
        feedback = self._collect_subtask_feedback(row)
        if feedback["merged"] or feedback["state"] != "open" or not feedback["items"]:
            return False
        jira_key = str(row["jira_key"])
        dedup_key = f"review-feedback::{jira_key}::{feedback['digest']}"
        if self.state.notification_exists(dedup_key):
            retry_dedup_key = self._blocked_review_feedback_retry_dedup_key(row, feedback)
            if not retry_dedup_key or self.state.notification_exists(retry_dedup_key):
                return False
            dedup_key = retry_dedup_key
        parent_key = str(row["parent_jira_key"])
        self.state.update_subtask_status(jira_key, self.config.jira_subtask_queued_status, last_error="")
        self.jira.transition_issue(jira_key, self.config.jira_subtask_queued_status)
        self.jira.add_comment(jira_key, self._build_rework_request_message(parent_key, row, feedback))
        self.state.save_notification(dedup_key, jira_key, "github", "review_feedback_detected", feedback)

        ticket_row = self.state.get_ticket(parent_key)
        if ticket_row is not None:
            self.state.upsert_ticket(
                parent_key,
                ticket_row["issue_id"],
                ticket_row["summary"],
                phase="in_execution",
                repo=ticket_row["repo"],
                base_branch=ticket_row["base_branch"],
                labels=json.loads(ticket_row["labels_json"]),
                last_plan_hash=ticket_row["last_plan_hash"],
                last_event=f"Queued rework for {jira_key} from PR feedback.",
                last_error="",
            )
        self.jira.transition_issue(parent_key, self.config.jira_parent_in_execution_status)
        self.jira.add_comment(
            parent_key,
            f"{jira_key} PR에서 새 피드백이 감지되어 재작업 큐로 되돌렸습니다.\n"
            f"PR: {feedback['url']}\n"
            f"{self._short_text(self._latest_feedback_summary(feedback), 200)}",
        )
        self._record_run_activity(
            "reworks",
            {
                "parent_key": parent_key,
                "subtask_key": jira_key,
                "pr_url": feedback["url"],
                "feedback_summary": self._short_text(self._latest_feedback_summary(feedback), 120),
            },
        )
        self._log_event(
            "review_feedback_detected",
            "completed",
            "PR 피드백을 감지해 서브태스크를 재작업 큐로 되돌렸습니다.",
            parent_key=parent_key,
            subtask_key=jira_key,
            details={"pr_url": feedback["url"], "digest": feedback["digest"]},
        )
        return True

    def _blocked_review_feedback_retry_dedup_key(
        self,
        row: Dict[str, object],
        feedback: Dict[str, Any],
    ) -> str:
        if not self._row_is_blocked(row):
            return ""
        latest_run = self.state.get_latest_worker_run(str(row["jira_key"]))
        if latest_run is None or str(latest_run["status"] or "") != "blocked":
            return ""
        latest_feedback_at = self._latest_feedback_timestamp(feedback)
        if latest_feedback_at is None:
            return ""
        runs_since_feedback = self._worker_runs_since_feedback(str(row["jira_key"]), latest_feedback_at)
        if runs_since_feedback >= BLOCKED_REVIEW_FEEDBACK_AUTO_RETRY_LIMIT:
            return ""
        return f"review-feedback-retry::{row['jira_key']}::{feedback['digest']}::{latest_run['id']}"

    def _latest_feedback_timestamp(self, feedback: Dict[str, Any]) -> Optional[datetime]:
        latest: Optional[datetime] = None
        for item in feedback.get("items", []):
            parsed = self._parse_any_timestamp(str(item.get("timestamp") or ""))
            if parsed is None:
                continue
            if latest is None or parsed > latest:
                latest = parsed
        return latest

    def _worker_runs_since_feedback(self, jira_key: str, latest_feedback_at: datetime) -> int:
        count = 0
        for row in self.state.list_worker_runs_for_subtask(jira_key, limit=20):
            created_at = self._parse_any_timestamp(str(row["created_at"] or ""))
            if created_at is None:
                continue
            if created_at >= latest_feedback_at:
                count += 1
        return count

    def _should_reset_branch_to_base_for_rework(self, row: Dict[str, object]) -> bool:
        latest_run = self.state.get_latest_worker_run(str(row["jira_key"]))
        if latest_run is None or str(latest_run["status"] or "") != "blocked":
            return False
        combined = str(row["last_error"] or "")
        try:
            evaluator_payload = json.loads(str(latest_run["evaluator_json"] or "{}"))
        except json.JSONDecodeError:
            evaluator_payload = {}
        if isinstance(evaluator_payload, dict):
            reasons = evaluator_payload.get("reasons")
            if isinstance(reasons, list):
                combined += "\n" + "\n".join(str(item) for item in reasons)
        return any(marker in combined for marker in BRANCH_POLLUTION_RETRY_MARKERS)

    def _run_subtask(self, row: Dict[str, object]) -> bool:
        jira_key = str(row["jira_key"])
        parent_key = str(row["parent_jira_key"])
        existing_pr_number = int(row["pr_number"] or 0)
        ticket, subtask = self._ticket_and_subtask_for_row(row)
        self._log_event("subtask_execution", "started", "서브태스크 작업을 시작했습니다.", parent_key=parent_key, subtask_key=jira_key, details={"title": subtask.title})
        branch_name = str(row["branch_name"])
        base_branch = str(row["base_branch"] or self.config.default_base_branch)
        reset_branch_to_base = self._should_reset_branch_to_base_for_rework(row)
        worktree_path = self.git.prepare_worktree(
            branch_name,
            base_branch,
            reset_to_base=reset_branch_to_base,
        )
        if reset_branch_to_base:
            self._log_event(
                "subtask_branch_recovery",
                "started",
                "이전 평가 차단 이력으로 작업 브랜치를 base에서 깨끗하게 다시 시작했습니다.",
                parent_key=parent_key,
                subtask_key=jira_key,
                details={"branch_name": branch_name, "base_branch": base_branch},
            )
        self._overlay_managed_sensitive_outputs_into_worktree(worktree_path, base_branch)
        base_ref = f"{self.config.push_remote}/{base_branch}"
        pre_existing_branch_changes: List[str] = []
        if existing_pr_number:
            try:
                pre_existing_branch_changes = self.git.changed_files_against(worktree_path, base_ref)
            except CommandError:
                pre_existing_branch_changes = []
        feedback = self._feedback_payload_for_subtask(row)
        review_feedback = self._format_review_feedback_for_worker(feedback) if feedback is not None else ""
        merge_conflict_feedback = self._feedback_has_merge_conflict(feedback)
        if merge_conflict_feedback:
            review_feedback = self._with_merge_conflict_repair_guidance(
                review_feedback,
                base_branch=base_branch,
                branch_name=branch_name,
                pre_existing_branch_changes=pre_existing_branch_changes,
            )
        worker_subtask = self._subtask_for_worker_run(subtask, feedback)
        linked_source_context = self._linked_source_context(ticket)
        self.state.update_subtask_status(jira_key, self.config.jira_subtask_running_status)
        self.jira.transition_issue(jira_key, self.config.jira_subtask_running_status)
        run_id = self.state.start_worker_run(jira_key, branch_name, str(worktree_path))
        artifacts_dir = self._artifacts_dir(jira_key, run_id)
        report, stdout_text, stderr_text = self._execute_subtask_worker(
            ticket,
            jira_key,
            worker_subtask,
            worktree_path,
            artifacts_dir,
            linked_source_context=linked_source_context,
            review_feedback=review_feedback,
        )
        self._promote_template_backed_sensitive_requests(
            report=report,
            worktree_path=worktree_path,
        )
        stdout_path = artifacts_dir / "worker_stdout.txt"
        stderr_path = artifacts_dir / "worker_stderr.txt"
        transcript_path = artifacts_dir / "transcript.json"
        stdout_path.write_text(stdout_text, encoding="utf-8")
        stderr_path.write_text(stderr_text, encoding="utf-8")
        staged_sensitive_requests = self._stage_sensitive_output_requests(
            row=row,
            report=report,
            artifacts_dir=artifacts_dir,
        )
        self._stage_operator_suggestions(
            row=row,
            report=report,
            artifacts_dir=artifacts_dir,
        )
        if report.status == "blocked":
            return self._handle_blocked_worker_report(
                row=row,
                ticket=ticket,
                subtask_key=jira_key,
                subtask=subtask,
                worker_subtask=worker_subtask,
                worktree_path=worktree_path,
                artifacts_dir=artifacts_dir,
                run_id=run_id,
                report=report,
                stdout_path=stdout_path,
                stderr_path=stderr_path,
                transcript_path=transcript_path,
                staged_sensitive_requests=staged_sensitive_requests,
            )
        if self._sensitive_output_requests_require_approval_before_verification(staged_sensitive_requests):
            return self._handle_sensitive_output_approval_wait(
                row=row,
                subtask_key=jira_key,
                worktree_path=worktree_path,
                base_branch=base_branch,
                artifacts_dir=artifacts_dir,
                run_id=run_id,
                report=report,
                stdout_path=stdout_path,
                stderr_path=stderr_path,
                transcript_path=transcript_path,
                staged_sensitive_requests=staged_sensitive_requests,
            )
        reported_changed_files = list(report.changed_files)
        verification_commands = self._normalize_verification_test_commands(subtask, worktree_path)
        test_results = self.git.run_commands(worktree_path, verification_commands)
        self._capture_frontend_preview_screenshots(
            jira_key,
            worker_subtask,
            worktree_path,
            artifacts_dir,
            ensure_dependencies=False,
        )
        self._sanitize_frontend_generated_artifacts(worker_subtask, worktree_path)
        self._restore_managed_sensitive_outputs_in_worktree(
            worktree_path,
            str(row["base_branch"] or self.config.default_base_branch),
        )
        working_tree_changes = self.git.changed_files(worktree_path)
        committed_changes = self.git.changed_files_against(worktree_path, base_ref)
        changed_files = self._effective_changed_files(working_tree_changes, committed_changes)
        report = self._normalize_worker_report(report, changed_files, worktree_path)
        evaluation_subtask = self._expand_allowed_paths_for_runtime_package_dirs(worker_subtask, worktree_path)
        if merge_conflict_feedback:
            evaluation_subtask = self._expand_allowed_paths_for_merge_conflict_rework(
                evaluation_subtask,
                pre_existing_branch_changes,
            )
        evaluation_subtask = replace(evaluation_subtask, test_commands=verification_commands)
        test_results = self._normalize_test_results_for_setup_tasks(
            evaluation_subtask,
            reported_changed_files,
            worktree_path,
            test_results,
        )
        transcript_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        diff_path = artifacts_dir / "changes.diff"
        diff_text = self.git.diff_against(worktree_path, base_ref)
        working_tree_diff = self.git.diff(worktree_path)
        if working_tree_diff.strip():
            diff_text = (diff_text.rstrip() + "\n\n" if diff_text.strip() else "") + working_tree_diff
        diff_path.write_text(diff_text, encoding="utf-8")
        evaluation = self.evaluator.evaluate(
            evaluation_subtask,
            report,
            changed_files,
            test_results,
            repo_root=worktree_path,
            project_adapter=self.config.project_adapter,
            direction_changed_files=working_tree_changes,
        )
        self.state.finish_worker_run(
            run_id=run_id,
            status=evaluation.verdict,
            transcript_path=str(transcript_path),
            stdout_path=str(stdout_path),
            stderr_path=str(stderr_path),
            diff_path=str(diff_path),
            changed_files=changed_files,
            tests_json=[item.to_dict() for item in test_results],
            evaluator_json=evaluation.to_dict(),
        )
        if not evaluation.passed:
            reason = "\n".join(evaluation.reasons)
            self.state.update_subtask_status(jira_key, self.config.jira_subtask_blocked_status, last_error=reason)
            self._transition_subtask_to_wait(jira_key)
            self.jira.add_comment(jira_key, "Subtask failed deterministic evaluation:\n" + reason)
            self._notify_failure(parent_key, jira_key, reason)
            self._log_event("subtask_execution", "failed", "결정적 평가 단계에서 서브태스크가 차단되었습니다.", parent_key=parent_key, subtask_key=jira_key, details={"reason": reason})
            return False
        commit_message = f"{jira_key}: {subtask.title}"
        if working_tree_changes:
            self.git.add_and_commit(worktree_path, commit_message)
        elif not changed_files:
            raise CommandError("No repository changes to commit or push")
        self.git.ensure_clean(worktree_path)
        if merge_conflict_feedback and not self.git.is_ancestor(worktree_path, base_ref, "HEAD"):
            return self._requeue_subtask_after_unresolved_merge_conflict(
                row,
                base_ref=base_ref,
                branch_name=branch_name,
            )
        self.git.push_branch(
            worktree_path,
            branch_name,
            force_with_lease=bool(row["pr_number"]) or reset_branch_to_base,
        )
        payload = self._build_pr_payload(ticket, jira_key, subtask, report, evaluation)
        pr = self.github.ensure_pull_request(branch_name, ticket.base_branch, payload)
        pr_number = int(pr["number"])
        pr_url = pr.get("html_url") or pr.get("url", "")
        if review_feedback.strip():
            completion_comment = self._build_rework_completion_comment(
                jira_key,
                pr_number,
                pr_url,
                report,
            )
            self.github.add_issue_comment(
                pr_number,
                completion_comment,
            )
            self.jira.add_comment(jira_key, completion_comment)
        self.state.save_pull_request(
            repository=ticket.target_repo,
            pr_number=pr_number,
            subtask_key=jira_key,
            title=payload.title,
            url=pr_url,
            body=payload.body,
            status="open",
        )
        self.state.update_subtask_status(
            jira_key,
            self.config.jira_subtask_pr_opened_status,
            pr_number=pr_number,
            pr_url=pr_url,
        )
        self.jira.transition_issue(jira_key, self.config.jira_subtask_pr_opened_status)
        self.jira.add_comment(jira_key, f"PR created: {pr_url}")
        if staged_sensitive_requests:
            self.jira.add_comment(
                jira_key,
                self._build_sensitive_output_review_message(staged_sensitive_requests),
            )
        self._record_run_activity(
            "workers",
            {
                "parent_key": parent_key,
                "subtask_key": jira_key,
                "title": subtask.title,
                "agent": self._worker_agent_label(subtask, jira_key),
                "pr_number": pr_number,
                "pr_url": pr_url,
                "pr_action": "updated" if existing_pr_number else "opened",
                "summary": self._short_text(report.summary, 120),
            },
        )
        self._notify_recovery_if_needed(parent_key, jira_key, pr_url, report)
        self._log_event("subtask_execution", "completed", "서브태스크 작업이 끝나고 PR이 열렸습니다.", parent_key=parent_key, subtask_key=jira_key, details={"pr_number": pr_number, "pr_url": pr_url})
        return True

    def _sensitive_output_requests_require_approval_before_verification(self, staged_requests: List[Dict[str, Any]]) -> bool:
        for request in staged_requests:
            status = str(request.get("status") or "").strip()
            if status not in {"pending", "merge_required"}:
                continue
            if self._is_env_like_sensitive_target(str(request.get("target_path") or "")):
                return True
        return False

    def _handle_sensitive_output_approval_wait(
        self,
        *,
        row: Dict[str, object],
        subtask_key: str,
        worktree_path: Path,
        base_branch: str,
        artifacts_dir: Path,
        run_id: int,
        report: WorkerReport,
        stdout_path: Path,
        stderr_path: Path,
        transcript_path: Path,
        staged_sensitive_requests: List[Dict[str, Any]],
    ) -> bool:
        transcript_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        self._restore_managed_sensitive_outputs_in_worktree(worktree_path, base_branch)
        diff_path = artifacts_dir / "changes.diff"
        diff_path.write_text(self.git.diff(worktree_path), encoding="utf-8")
        changed_files = self.git.changed_files(worktree_path)
        message = self._build_sensitive_output_wait_message(staged_sensitive_requests)
        evaluator_payload = {
            "passed": False,
            "verdict": "waiting_sensitive_output",
            "reasons": [message],
            "changed_files": changed_files,
            "test_results": [],
        }
        self.state.finish_worker_run(
            run_id=run_id,
            status="waiting_sensitive_output",
            transcript_path=str(transcript_path),
            stdout_path=str(stdout_path),
            stderr_path=str(stderr_path),
            diff_path=str(diff_path),
            changed_files=changed_files,
            tests_json=[],
            evaluator_json=evaluator_payload,
        )
        self.state.update_subtask_status(
            subtask_key,
            self.config.jira_subtask_wait_status or self.config.jira_subtask_queued_status,
            last_error=message,
        )
        try:
            self.jira.transition_issue(subtask_key, self.config.jira_subtask_wait_status)
            self.jira.add_comment(subtask_key, message)
        except Exception:
            pass
        self._log_event(
            "sensitive_output_approval_wait",
            "waiting",
            "민감 산출물 초안 승인 대기 상태로 전환했습니다.",
            parent_key=str(row["parent_jira_key"]),
            subtask_key=subtask_key,
            details={"request_count": len(staged_sensitive_requests), "before_verification": True},
        )
        return False

    def _handle_blocked_worker_report(
        self,
        *,
        row: Dict[str, object],
        ticket: TicketEnvelope,
        subtask_key: str,
        subtask: SubtaskPlan,
        worker_subtask: SubtaskPlan,
        worktree_path: Path,
        artifacts_dir: Path,
        run_id: int,
        report: WorkerReport,
        stdout_path: Path,
        stderr_path: Path,
        transcript_path: Path,
        staged_sensitive_requests: List[Dict[str, Any]],
    ) -> bool:
        transcript_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        diff_path = artifacts_dir / "changes.diff"
        diff_path.write_text(self.git.diff(worktree_path), encoding="utf-8")
        changed_files = self.git.changed_files(worktree_path)
        replan_request, remaining_requests = self._split_current_subtask_replan_requests(
            row=row,
            current_subtask=subtask,
            requests=report.additional_subtasks,
        )
        branch_repair_requests = [
            request
            for request in remaining_requests
            if self._additional_request_repairs_current_pr_branch(
                row=row,
                requested_subtask=request.subtask,
            )
        ]
        if branch_repair_requests:
            branch_repair_ids = {id(request) for request in branch_repair_requests}
            remaining_requests = [
                request for request in remaining_requests if id(request) not in branch_repair_ids
            ]
        created_keys = self._create_additional_subtasks_from_worker_request(
            ticket=ticket,
            row=row,
            requests=remaining_requests,
        )
        reasons = list(report.blockers) or ["워커가 현재 서브태스크를 완료할 수 없다고 보고했습니다."]
        evaluator_payload = {
            "passed": False,
            "verdict": "blocked",
            "reasons": reasons,
            "changed_files": changed_files,
            "test_results": [],
        }
        self.state.finish_worker_run(
            run_id=run_id,
            status="blocked",
            transcript_path=str(transcript_path),
            stdout_path=str(stdout_path),
            stderr_path=str(stderr_path),
            diff_path=str(diff_path),
            changed_files=changed_files,
            tests_json=[],
            evaluator_json=evaluator_payload,
        )
        if replan_request is not None:
            message = self._apply_current_subtask_replan_request(
                row=row,
                ticket=ticket,
                current_subtask=subtask,
                request=replan_request,
                created_dependency_keys=created_keys,
            )
            if staged_sensitive_requests:
                message += "\n\n" + self._build_sensitive_output_review_message(staged_sensitive_requests)
            self.state.update_subtask_status(
                subtask_key,
                self.config.jira_subtask_queued_status,
                last_error=message,
            )
            if created_keys:
                self._transition_subtask_to_wait(subtask_key)
            else:
                self.jira.transition_issue(subtask_key, self.config.jira_subtask_queued_status)
            self.jira.add_comment(subtask_key, message)
            self._log_event(
                "subtask_self_replanned",
                "waiting" if created_keys else "queued",
                "추가 서브태스크 대신 현재 서브태스크를 새 계획으로 갱신했습니다.",
                parent_key=str(row["parent_jira_key"]),
                subtask_key=subtask_key,
                details={
                    "created_dependency_keys": created_keys,
                    "requested_title": replan_request.subtask.title,
                },
            )
            return False
        if created_keys:
            message = self._build_additional_subtasks_wait_message(report, created_keys)
            if staged_sensitive_requests:
                message += "\n\n" + self._build_sensitive_output_review_message(staged_sensitive_requests)
            current_dependencies = json.loads(row["dependencies_json"])
            merged_dependencies = list(dict.fromkeys([*current_dependencies, *created_keys]))
            waiting_subtask = replace(
                subtask,
                dependencies=merged_dependencies,
                dependency_completion_mode="merged",
            )
            self.state.update_subtask_dependencies(subtask_key, merged_dependencies)
            self.state.update_subtask_description(subtask_key, self._encode_subtask_storage(waiting_subtask))
            self.state.update_subtask_status(
                subtask_key,
                self.config.jira_subtask_queued_status,
                last_error=message,
            )
            self._transition_subtask_to_wait(subtask_key)
            self.jira.add_comment(subtask_key, message)
            self._log_event(
                "subtask_escalated",
                "waiting",
                "추가 서브태스크가 생성되어 현재 작업을 대기 상태로 전환했습니다.",
                parent_key=str(row["parent_jira_key"]),
                subtask_key=subtask_key,
                details={"created_subtasks": created_keys},
            )
            return False
        if branch_repair_requests:
            message = self._build_current_branch_repair_requeue_message(report, branch_repair_requests)
            if staged_sensitive_requests:
                message += "\n\n" + self._build_sensitive_output_review_message(staged_sensitive_requests)
            self.state.update_subtask_status(
                subtask_key,
                self.config.jira_subtask_queued_status,
                last_error=message,
            )
            self.jira.transition_issue(subtask_key, self.config.jira_subtask_queued_status)
            self.jira.add_comment(subtask_key, message)
            self._log_event(
                "subtask_branch_repair_requeued",
                "queued",
                "현재 PR 브랜치 복구 요청을 별도 서브태스크로 만들지 않고 원 서브태스크 재작업으로 처리했습니다.",
                parent_key=str(row["parent_jira_key"]),
                subtask_key=subtask_key,
                details={
                    "requested_titles": [request.subtask.title for request in branch_repair_requests],
                },
            )
            return False
        if staged_sensitive_requests:
            message = self._build_sensitive_output_wait_message(staged_sensitive_requests)
            self.state.update_subtask_status(
                subtask_key,
                self.config.jira_subtask_queued_status,
                last_error=message,
            )
            self._transition_subtask_to_wait(subtask_key)
            self.jira.add_comment(subtask_key, message)
            self._log_event(
                "sensitive_output_approval_wait",
                "waiting",
                "민감 산출물 초안 승인 대기 상태로 전환했습니다.",
                parent_key=str(row["parent_jira_key"]),
                subtask_key=subtask_key,
                details={"request_count": len(staged_sensitive_requests)},
            )
            return False
        reason = "\n".join(reasons)
        self.state.update_subtask_status(
            subtask_key,
            self.config.jira_subtask_blocked_status,
            last_error=reason,
        )
        self._transition_subtask_to_wait(subtask_key)
        self.jira.add_comment(subtask_key, "Subtask execution blocked:\n" + reason)
        self._notify_failure(row["parent_jira_key"], subtask_key, reason)
        self._log_event(
            "subtask_blocked",
            "blocked",
            "워커가 현재 서브태스크를 완료할 수 없어 차단했습니다.",
            parent_key=str(row["parent_jira_key"]),
            subtask_key=subtask_key,
            details={"reason": reason},
        )
        return False

    def _normalize_worker_report(self, report: WorkerReport, changed_files: List[str], repo_root: Path) -> WorkerReport:
        changed_set = set(changed_files)
        normalized_criteria: List[CriterionEvidence] = []
        for evidence in report.completed_criteria:
            candidate_files = [
                normalized
                for normalized in (
                    self._normalize_report_evidence_path(path, repo_root)
                    for path in evidence.evidence_files
                )
                if normalized
            ]
            inferred_existing_state = False
            if not candidate_files:
                candidate_files = self._infer_evidence_files_for_criterion(
                    evidence.criterion,
                    evidence.notes,
                    changed_files,
                    repo_root=repo_root,
                )
                inferred_existing_state = bool(candidate_files)
            changed_candidate_files = [path for path in candidate_files if path in changed_set]
            normalized_files: List[str] = list(changed_candidate_files)
            if not changed_candidate_files:
                for path in candidate_files:
                    if self._criterion_can_use_existing_state(path, evidence.criterion, evidence.notes, repo_root):
                        normalized_files.append(path)
                        continue
                    if self._frontend_criterion_can_use_existing_state(evidence.criterion) and (repo_root / path).exists():
                        normalized_files.append(path)
            normalized_notes = evidence.notes
            if (
                normalized_files
                and not any(path in changed_set for path in normalized_files)
                and (
                    self._frontend_criterion_can_use_existing_state(evidence.criterion)
                    or self._asset_criterion_can_use_existing_state(evidence.criterion, evidence.notes)
                )
            ):
                normalized_notes = self._append_existing_state_note_marker(normalized_notes)
            normalized_criteria.append(
                replace(
                    evidence,
                    evidence_files=normalized_files,
                    notes=normalized_notes,
                )
            )
        normalized = replace(
            report,
            changed_files=list(changed_files),
            completed_criteria=normalized_criteria,
        )
        if set(report.changed_files) != changed_set:
            self._log_event(
                "worker_report_normalized",
                "completed",
                "실제 git 변경 파일 기준으로 워커 보고서를 정규화했습니다.",
                details={
                    "reported_count": len(report.changed_files),
                    "actual_count": len(changed_files),
                },
        )
        return normalized

    def _infer_evidence_files_for_criterion(
        self,
        criterion: str,
        notes: str,
        changed_files: List[str],
        repo_root: Optional[Path] = None,
    ) -> List[str]:
        text = f"{criterion}\n{notes}".lower()
        ordered: List[str] = []
        seen: set[str] = set()

        def add_matches(predicate: Callable[[str], bool], limit: int = 4) -> None:
            for path in changed_files:
                normalized = str(path or "").strip()
                if not normalized or normalized in seen or not predicate(normalized):
                    continue
                seen.add(normalized)
                ordered.append(normalized)
                if len(ordered) >= limit:
                    return

        def is_package_or_config(path: str) -> bool:
            name = Path(path).name
            return name in {
                "package.json",
                "package-lock.json",
                "pnpm-lock.yaml",
                "yarn.lock",
                "bun.lockb",
                "npm-shrinkwrap.json",
                "tsconfig.json",
            } or name.startswith(("next.config.", "vite.config.", "eslint.config.", "postcss.config."))

        def is_layout_or_page(path: str) -> bool:
            normalized = path.replace("\\", "/")
            name = Path(normalized).name.lower()
            return (
                "/app/" in normalized
                or normalized.startswith("app/")
                or "/pages/" in normalized
                or normalized.startswith("pages/")
                or "/components/" in normalized
                or normalized.startswith("components/")
                or name in {"layout.tsx", "layout.jsx", "page.tsx", "page.jsx", "header.tsx", "header.jsx", "footer.tsx", "footer.jsx"}
            )

        def is_ui_component_or_type(path: str) -> bool:
            normalized = path.replace("\\", "/")
            return (
                "/components/" in normalized
                or normalized.startswith("components/")
                or "/types/" in normalized
                or normalized.startswith("types/")
                or normalized.endswith("/chatbot.ts")
            )

        if any(marker in text for marker in ("패키지", "매니저", "npm", "pnpm", "yarn", "bun", "install", "개발 서버", "dev server")):
            add_matches(is_package_or_config)
        if any(marker in text for marker in ("홈 화면", "레이아웃", "골격", "앱 골격", "애플리케이션 골격", "layout", "home", "skeleton", "header", "footer", "라우트", "route")):
            add_matches(is_layout_or_page)
        if any(
            marker in text
            for marker in (
                "제목",
                "안내 문구",
                "대화 영역",
                "입력 영역",
                "메시지 목록",
                "견본 질문",
                "샘플 질문",
                "ui",
                "인터페이스",
                "배치",
            )
        ):
            add_matches(is_ui_component_or_type, limit=5)
        if any(marker in text for marker in ("빌드", "build", "배포용", "production build", "static")):
            add_matches(is_package_or_config)

        if repo_root is not None and not ordered and (
            self._frontend_existing_state_hint(criterion, notes)
            or self._frontend_criterion_can_use_existing_state(criterion)
        ):
            for package_dir in self._frontend_package_dirs(repo_root):
                package_relative = package_dir.relative_to(repo_root).as_posix()
                package_candidates: List[str] = []
                if any(marker in text for marker in ("패키지", "매니저", "npm", "pnpm", "yarn", "bun", "install", "개발 서버", "dev server", "빌드", "build", "배포용", "production build", "static")):
                    for name in (
                        "package.json",
                        "package-lock.json",
                        "pnpm-lock.yaml",
                        "yarn.lock",
                        "bun.lockb",
                        "npm-shrinkwrap.json",
                        "tsconfig.json",
                        "next.config.ts",
                        "next.config.js",
                        "next.config.mjs",
                        "vite.config.ts",
                        "vite.config.js",
                        "eslint.config.js",
                        "eslint.config.mjs",
                        "postcss.config.js",
                        "postcss.config.mjs",
                    ):
                        candidate = package_dir / name
                        if candidate.exists():
                            package_candidates.append(f"{package_relative}/{name}")
                if any(marker in text for marker in ("홈 화면", "레이아웃", "골격", "앱 골격", "애플리케이션 골격", "layout", "home", "skeleton", "header", "footer", "라우트", "route", "제목", "안내 문구", "대화 영역", "입력 영역", "메시지 목록", "견본 질문", "샘플 질문", "ui", "인터페이스", "배치")):
                    for relative in (
                        "src/app/layout.tsx",
                        "src/app/layout.jsx",
                        "src/app/page.tsx",
                        "src/app/page.jsx",
                        "app/layout.tsx",
                        "app/layout.jsx",
                        "app/page.tsx",
                        "app/page.jsx",
                        "src/components/ThemeToggle.tsx",
                        "src/components/ThemeToggle.jsx",
                        "src/lib/ThemeProvider.tsx",
                        "src/lib/ThemeProvider.jsx",
                        "src/styles/globals.css",
                        "app/globals.css",
                        "types/chatbot.ts",
                    ):
                        candidate = package_dir / relative
                        if candidate.exists():
                            package_candidates.append(f"{package_relative}/{relative}")
                    for base_dir in ("components", "src/components", "types", "src/types"):
                        candidate_dir = package_dir / base_dir
                        if not candidate_dir.exists():
                            continue
                        for candidate in sorted(candidate_dir.rglob("*")):
                            if not candidate.is_file():
                                continue
                            if candidate.suffix.lower() not in {".ts", ".tsx", ".js", ".jsx", ".css"}:
                                continue
                            try:
                                package_candidates.append(candidate.relative_to(repo_root).as_posix())
                            except ValueError:
                                continue
                for normalized in package_candidates:
                    if normalized in seen:
                        continue
                    seen.add(normalized)
                    ordered.append(normalized)
                    if len(ordered) >= 5:
                        return ordered

        if repo_root is not None and not ordered:
            for normalized in self._asset_snapshot_candidates(repo_root, criterion, notes):
                if normalized in seen:
                    continue
                seen.add(normalized)
                ordered.append(normalized)
                if len(ordered) >= 8:
                    return ordered

        return ordered

    def _normalize_report_evidence_path(self, path: str, repo_root: Path) -> str:
        normalized = str(path or "").strip().replace("\\", "/")
        if not normalized:
            return ""
        if (repo_root / normalized).exists():
            return normalized
        for package_dir in self._frontend_package_dirs(repo_root):
            candidate = package_dir / normalized
            if not candidate.exists():
                continue
            try:
                return candidate.relative_to(repo_root).as_posix()
            except ValueError:
                continue
        return normalized

    def _frontend_criterion_can_use_existing_state(self, criterion: str) -> bool:
        lowered = criterion.lower()
        return any(
            marker in lowered
            for marker in (
                "패키지",
                "매니저",
                "npm",
                "pnpm",
                "yarn",
                "bun",
                "install",
                "개발 서버",
                "dev server",
                "홈 화면",
                "레이아웃",
                "골격",
                "앱 골격",
                "애플리케이션 골격",
                "layout",
                "home",
                "skeleton",
                "빌드",
                "build",
                "배포용",
                "production build",
                "static",
                "제목",
                "안내 문구",
                "대화 영역",
                "입력 영역",
                "메시지 목록",
                "견본 질문",
                "샘플 질문",
                "ui",
                "인터페이스",
                "배치",
            )
        )

    def _append_existing_state_note_marker(self, notes: str) -> str:
        marker = "기존 구조가 이미 존재하며 현재 상태로 검증됨"
        cleaned = notes.strip()
        if marker in cleaned:
            return cleaned
        if not cleaned:
            return marker
        return f"{cleaned}. {marker}"

    def _frontend_existing_state_hint(self, criterion: str, notes: str) -> bool:
        combined = f"{criterion}\n{notes}".lower()
        if not any(
            marker in combined
            for marker in (
                "이미",
                "존재",
                "정상 완료",
                "성공",
                "실행 가능",
                "구성되어 있",
                "exists",
                "already",
                "success",
                "available",
                "ready",
            )
        ):
            return False
        return any(
            marker in combined
            for marker in (
                "패키지",
                "매니저",
                "npm",
                "pnpm",
                "yarn",
                "bun",
                "install",
                "개발 서버",
                "dev server",
                "홈 화면",
                "레이아웃",
                "골격",
                "앱 골격",
                "애플리케이션 골격",
                "layout",
                "home",
                "skeleton",
                "빌드",
                "build",
                "배포용",
                "production build",
                "static",
            )
        )

    def _asset_criterion_can_use_existing_state(self, criterion: str, notes: str) -> bool:
        combined = f"{criterion}\n{notes}".lower()
        if not any(
            marker in combined
            for marker in (
                "asset",
                "png",
                "image",
                "json",
                "sidecar",
                "background",
                "decor",
                "배경",
                "장식",
                "자산",
                "산출물",
                "사이드카",
            )
        ):
            return False
        return any(
            marker in combined
            for marker in (
                "보존",
                "유지",
                "존재",
                "검증",
                "already",
                "exists",
                "preserved",
                "retained",
                "verified",
                "available",
            )
        )

    def _asset_snapshot_candidates(self, repo_root: Path, criterion: str, notes: str) -> List[str]:
        if not self._asset_criterion_can_use_existing_state(criterion, notes):
            return []
        ordered: List[str] = []
        for root in (repo_root / "workspace" / "assets", repo_root / "assets"):
            if not root.exists():
                continue
            for png in sorted(root.rglob("*.png")):
                try:
                    ordered.append(png.relative_to(repo_root).as_posix())
                except ValueError:
                    continue
                sidecar = Path(f"{png}.codex-image.json")
                if sidecar.exists():
                    try:
                        ordered.append(sidecar.relative_to(repo_root).as_posix())
                    except ValueError:
                        continue
                if len(ordered) >= 8:
                    return ordered
        return ordered

    def _criterion_can_use_existing_state(self, path: str, criterion: str, notes: str, repo_root: Path) -> bool:
        if not notes.strip():
            return False
        lowered = criterion.lower()
        note_lowered = notes.lower()
        if any(
            marker in lowered
            for marker in (
                "패키지",
                "매니저",
                "npm",
                "pnpm",
                "yarn",
                "bun",
                "install",
                "개발 서버",
                "dev server",
                "홈 화면",
                "레이아웃",
                "골격",
                "앱 골격",
                "애플리케이션 골격",
                "layout",
                "home",
                "skeleton",
                "빌드",
                "build",
                "배포용",
                "production build",
                "static",
            )
        ):
            if not any(
                marker in note_lowered
                for marker in (
                    "이미",
                    "존재",
                    "정상 완료",
                    "성공",
                    "실행 가능",
                    "구성되어 있",
                    "exists",
                    "already",
                    "success",
                    "available",
                    "ready",
                )
            ):
                return False
            return (repo_root / path).exists()
        if self._asset_criterion_can_use_existing_state(criterion, notes):
            return (repo_root / path).exists()
        if not any(
            marker in lowered
            for marker in (
                "모여 있",
                "이동되어 있",
                "이동되었",
                "분리된",
                "분리 배치",
                "위치",
                "배치",
                "정리되",
                "exists",
                "located",
                "moved",
                "organized",
            )
        ):
            return False
        return (repo_root / path).exists()

    def _execute_subtask_worker(
        self,
        ticket: TicketEnvelope,
        subtask_key: str,
        subtask: SubtaskPlan,
        worktree_path: Path,
        artifacts_dir: Path,
        linked_source_context: str = "",
        review_feedback: str = "",
    ) -> Tuple[WorkerReport, str, str]:
        if subtask.execution_mode == "codex_imagegen":
            result = self._run_codex_image_subtask(
                ticket,
                subtask_key,
                subtask,
                worktree_path,
                artifacts_dir,
                review_feedback=review_feedback,
            )
            self._worker_provider_used[subtask_key] = "codex"
            return result
        reference_root = self._reference_source_root(ticket.base_branch)
        project_context = self._reference_guidance_context(ticket.base_branch, reference_root)
        candidates = self._worker_provider_candidates(subtask.execution_mode)
        last_fallback_error: Optional[Exception] = None
        for index, provider in enumerate(candidates):
            if self._provider_in_cooldown(provider):
                self._log_event(
                    "worker_provider_fallback",
                    "waiting",
                    "작업자 공급자가 cooldown 상태라 다음 후보를 시도합니다.",
                    parent_key=ticket.jira_key,
                    subtask_key=subtask_key,
                    details={"provider": provider, "remaining_candidates": list(candidates[index + 1 :])},
                )
                continue
            if not self._worker_provider_available(provider):
                self._log_event(
                    "worker_provider_fallback",
                    "waiting",
                    "작업자 공급자 CLI를 사용할 수 없어 다음 후보를 시도합니다.",
                    parent_key=ticket.jira_key,
                    subtask_key=subtask_key,
                    details={"provider": provider, "remaining_candidates": list(candidates[index + 1 :])},
                )
                continue
            try:
                report, execution = self._run_worker_with_provider(
                    provider,
                    ticket,
                    subtask_key,
                    subtask,
                    worktree_path,
                    project_context=project_context,
                    linked_source_context=linked_source_context,
                    review_feedback=review_feedback,
                )
            except Exception as exc:
                if not self._is_worker_provider_fallback_error(exc):
                    raise
                self._activate_provider_cooldown(provider, exc)
                last_fallback_error = exc
                failure_kind = "인증 실패" if self._is_ai_provider_auth_error(exc) else "사용량 또는 capacity 제한"
                self._log_event(
                    "worker_provider_fallback",
                    "waiting",
                    f"AI {failure_kind}으로 다음 작업자 후보를 시도합니다.",
                    parent_key=ticket.jira_key,
                    subtask_key=subtask_key,
                    details={
                        "provider": provider,
                        "error": self._summarize_exception(exc),
                        "remaining_candidates": list(candidates[index + 1 :]),
                    },
                )
                continue
            self._worker_provider_used[subtask_key] = provider
            if index > 0:
                self._log_event(
                    "worker_provider_fallback",
                    "completed",
                    "대체 작업자 공급자가 서브태스크 실행을 완료했습니다.",
                    parent_key=ticket.jira_key,
                    subtask_key=subtask_key,
                    details={"provider": provider},
                )
            return report, execution.stdout, execution.stderr
        if last_fallback_error is not None:
            raise last_fallback_error
        raise CommandError(
            "No usable worker provider is available from priority list: " + ", ".join(candidates)
        )

    def _worker_provider_available(self, provider: str) -> bool:
        if provider == "claude":
            return bool(self.claude.which())
        if provider == "codex":
            return bool(self.planner.which())
        if provider == "gemini":
            return bool(self.gemini.which())
        return False

    def _run_worker_with_provider(
        self,
        provider: str,
        ticket: TicketEnvelope,
        subtask_key: str,
        subtask: SubtaskPlan,
        worktree_path: Path,
        *,
        project_context: str,
        linked_source_context: str,
        review_feedback: str,
    ) -> Tuple[WorkerReport, Any]:
        if provider == "claude":
            return self.claude.implement_subtask(
                ticket,
                subtask_key,
                subtask,
                worktree_path,
                project_context=project_context,
                linked_source_context=linked_source_context,
                review_feedback=review_feedback,
            )
        if provider == "codex":
            return self.planner.implement_subtask(
                ticket,
                subtask_key,
                subtask,
                worktree_path,
                project_context=project_context,
                linked_source_context=linked_source_context,
                review_feedback=review_feedback,
            )
        if provider == "gemini":
            return self.gemini.implement_subtask(
                ticket,
                subtask_key,
                subtask,
                worktree_path,
                project_context=project_context,
                linked_source_context=linked_source_context,
                review_feedback=review_feedback,
            )
        raise ValidationError(f"Unsupported worker provider: {provider}")

    def _effective_changed_files(
        self,
        working_tree_changes: List[str],
        committed_changes: List[str],
    ) -> List[str]:
        ordered: List[str] = []
        seen: set[str] = set()
        for path in [*committed_changes, *working_tree_changes]:
            normalized = str(path or "").strip()
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            ordered.append(normalized)
        return ordered

    def _run_codex_image_subtask(
        self,
        ticket: TicketEnvelope,
        subtask_key: str,
        subtask: SubtaskPlan,
        worktree_path: Path,
        artifacts_dir: Path,
        review_feedback: str = "",
    ) -> Tuple[WorkerReport, str, str]:
        replace_existing_assets = self._should_replace_existing_image_set(
            worktree_path,
            subtask,
            review_feedback,
        )
        rework_scope_guidance = self._image_rework_scope_guidance(
            worktree_path,
            subtask,
            review_feedback,
            replace_existing_assets,
        )
        timeout_seconds = self._image_exec_timeout_seconds(subtask, review_feedback, replace_existing_assets)
        try:
            reference_root = self._reference_source_root(ticket.base_branch)
            report, execution = self.planner.implement_image_subtask(
                ticket,
                subtask_key,
                subtask,
                worktree_path,
                project_context=self._reference_guidance_context(ticket.base_branch, reference_root),
                review_feedback=review_feedback,
                replace_existing_assets=replace_existing_assets,
                rework_scope_guidance=rework_scope_guidance,
                timeout_seconds=timeout_seconds,
            )
        except Exception as exc:
            if self._is_ai_capacity_error(exc):
                self._activate_provider_cooldown("codex", exc)
            raise
        transcript_path = artifacts_dir / "codex_image_report.json"
        transcript_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return report, execution.stdout, execution.stderr

    def _should_replace_existing_image_set(
        self,
        worktree_path: Path,
        subtask: SubtaskPlan,
        review_feedback: str,
    ) -> bool:
        if subtask.execution_mode != "codex_imagegen":
            return False
        if not review_feedback.strip():
            return False
        output_path = (subtask.image_output_path or "").strip()
        if not output_path:
            return False
        relative = Path(output_path)
        candidate = worktree_path / relative
        if candidate.exists():
            return True
        stem = relative.stem
        suffix = relative.suffix
        parent = candidate.parent
        if not parent.exists():
            return False
        numbered = list(parent.glob(f"{stem}-*{suffix}"))
        return bool(numbered)

    def _image_rework_scope_guidance(
        self,
        worktree_path: Path,
        subtask: SubtaskPlan,
        review_feedback: str,
        replace_existing_assets: bool,
    ) -> str:
        if not replace_existing_assets:
            return ""
        existing_assets = self._existing_image_asset_names(worktree_path, subtask)
        if not existing_assets:
            return ""
        feedback_text = review_feedback.lower()
        broad_scope = any(term.lower() in feedback_text for term in IMAGE_REWORK_BROAD_SCOPE_HINTS)
        first_asset_scope = any(term.lower() in feedback_text for term in IMAGE_REWORK_FIRST_ASSET_HINTS)
        lines = [
            "Prefer the smallest rework that fully satisfies the feedback. Reuse unchanged existing assets instead of regenerating the whole set.",
            "Existing assets in this set:",
            *[f"- {name}" for name in existing_assets],
        ]
        if first_asset_scope and not broad_scope:
            lines.extend(
                [
                    "The feedback is about the initial or first-impression image.",
                    f"Regenerate only `{existing_assets[0]}` and its sidecar unless the feedback clearly requires broader changes.",
                    "Keep the remaining numbered assets unchanged if they still support the set.",
                ]
            )
        else:
            lines.extend(
                [
                    "Only regenerate the minimum subset of numbered assets required by the feedback.",
                    "Keep any unaffected existing numbered assets and sidecars as-is.",
                ]
            )
        return " ".join(lines)

    def _existing_image_asset_names(self, worktree_path: Path, subtask: SubtaskPlan) -> List[str]:
        output_path = (subtask.image_output_path or "").strip()
        if not output_path:
            return []
        relative = Path(output_path)
        candidate = worktree_path / relative
        stem = relative.stem
        suffix = relative.suffix
        parent = candidate.parent
        if not parent.exists():
            return []
        if candidate.exists():
            names = [candidate.name]
        else:
            names = []
        names.extend(
            path.name
            for path in sorted(parent.glob(f"{stem}-*{suffix}"))
            if path.is_file()
        )
        seen = set()
        ordered: List[str] = []
        for name in names:
            if name in seen:
                continue
            seen.add(name)
            ordered.append(name)
        return ordered

    def _image_exec_timeout_seconds(
        self,
        subtask: SubtaskPlan,
        review_feedback: str,
        replace_existing_assets: bool,
    ) -> int:
        base = int(self.config.codex_image_exec_timeout_seconds)
        if replace_existing_assets:
            return max(base, 900)
        if subtask.execution_mode == "codex_imagegen" and review_feedback.strip():
            return max(base, 900)
        return max(base, 600)

    def _dependency_gate(self, row: Dict[str, object]) -> Optional[str]:
        dependencies = json.loads(row["dependencies_json"])
        _, metadata = self._decode_subtask_storage(str(row["description"]))
        dependency_completion_mode = str(metadata.get("dependency_completion_mode") or "review").strip().lower()
        siblings = {
            item["jira_key"]: item
            for item in self.state.list_subtasks_for_parent(str(row["parent_jira_key"]))
        }
        blocked_dependencies: List[str] = []
        waiting_dependencies: List[str] = []
        for dependency in dependencies:
            sibling = siblings.get(dependency)
            if sibling is None:
                sibling = self.state.get_subtask(dependency)
            if sibling is None:
                continue
            status = sibling["status"]
            if self._row_is_blocked(sibling):
                blocked_dependencies.append(f"{dependency} is blocked")
            elif dependency_completion_mode == "merged":
                merge_state = self._merged_dependency_completion_state(sibling)
                if merge_state == "merge_needed":
                    blocked_dependencies.append(f"{dependency} needs merge")
                elif merge_state != "complete":
                    waiting_dependencies.append(f"{dependency} is not merged yet ({status})")
            elif status not in self._completed_subtask_statuses(dependency_completion_mode):
                waiting_dependencies.append(f"{dependency} is not complete yet ({status})")
        if blocked_dependencies:
            return "blocked:Dependency gate failed: " + "; ".join(blocked_dependencies)
        if waiting_dependencies:
            return "waiting"
        frontend_scaffold_gate = self._frontend_scaffold_gate(row)
        if frontend_scaffold_gate:
            return frontend_scaffold_gate
        return None

    def _frontend_scaffold_gate(self, row: Dict[str, object]) -> Optional[str]:
        if not self._requires_frontend_scaffold(row):
            return None
        worktree_path = Path(str(row["worktree_path"]))
        if any(worktree_path.rglob("package.json")):
            return None
        candidate = self._find_frontend_scaffold_subtask(row)
        if candidate is None:
            return None
        if self._row_is_blocked(candidate):
            return f"blocked:Dependency gate failed: {candidate['jira_key']} is blocked"
        if str(candidate["status"]) != self.config.jira_subtask_done_status:
            return "waiting"
        return None

    def _task_policy_for_row(self, row: Dict[str, object]) -> Any:
        return build_task_execution_policy(
            task_profile=self._task_profile_from_row(row),
            project_adapter=self.config.project_adapter,
            title=str(row["title"]),
            description=str(row["description"]),
            allowed_paths=json.loads(row["allowed_paths_json"]),
            test_commands=json.loads(row["tests_json"]),
            execution_mode=self._infer_execution_mode(str(row["description"])),
        )

    def _task_policy_for_subtask(self, subtask: SubtaskPlan) -> Any:
        return build_task_execution_policy(
            task_profile=subtask.task_profile,
            project_adapter=self.config.project_adapter,
            title=subtask.title,
            description=subtask.description,
            allowed_paths=subtask.allowed_paths,
            test_commands=subtask.test_commands,
            execution_mode=subtask.execution_mode,
        )

    def _adapter_strategy_bundle(self) -> Any:
        return resolve_adapter_strategies(self.config.project_adapter)

    def _requires_frontend_scaffold(self, row: Dict[str, object]) -> bool:
        return bool(self._task_policy_for_row(row).requires_runtime_scaffold)

    def _find_frontend_scaffold_subtask(self, row: Dict[str, object]) -> Optional[Dict[str, object]]:
        repo = str(row["repo"])
        current_key = str(row["jira_key"])
        candidates: List[Dict[str, object]] = []
        for item in self.state.list_subtasks():
            if str(item["jira_key"]) == current_key:
                continue
            if str(item["repo"]) != repo:
                continue
            if not self._is_frontend_scaffold_subtask(item):
                continue
            candidates.append(dict(item))
        if not candidates:
            return None
        candidates.sort(key=self._frontend_scaffold_candidate_sort_key)
        return candidates[0]

    def _is_frontend_scaffold_subtask(self, row: Dict[str, object]) -> bool:
        if self._task_profile_from_row(row) != "runtime_feature":
            return False
        allowed_paths = [str(item).strip().lower() for item in json.loads(row["allowed_paths_json"])]
        tests = [str(item).strip().lower() for item in json.loads(row["tests_json"])]
        text = f"{row['title']}\n{row['description']}".lower()
        has_manifest_paths = any(
            path in {"package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lockb"}
            for path in allowed_paths
        )
        has_install_test = any(command in {"npm install", "pnpm install", "yarn install", "bun install"} for command in tests)
        has_scaffold_keyword = any(keyword in text for keyword in FRONTEND_SCAFFOLD_KEYWORDS)
        return has_manifest_paths or has_install_test or has_scaffold_keyword

    def _frontend_scaffold_candidate_sort_key(self, row: Dict[str, object]) -> tuple[int, str, str]:
        status = str(row["status"] or "")
        if status == self.config.jira_subtask_done_status:
            priority = 0
        elif status == self.config.jira_subtask_pr_opened_status:
            priority = 1
        elif self._row_is_blocked(row):
            priority = 3
        else:
            priority = 2
        return (
            priority,
            str(row["updated_at"] or ""),
            str(row["jira_key"] or ""),
        )

    def _completed_subtask_statuses(self, mode: str = "review") -> set[str]:
        if mode == "merged":
            return {self.config.jira_subtask_done_status}
        return {
            self.config.jira_subtask_pr_opened_status,
            self.config.jira_subtask_done_status,
        }

    def _merged_dependency_completion_state(self, row: Dict[str, object]) -> str:
        if str(row["status"] or "") == self.config.jira_subtask_done_status:
            return "complete"
        pr_row = self.state.get_pull_request_for_subtask(str(row["jira_key"]))
        pr_status = str(pr_row["status"] or "").strip().lower() if pr_row is not None else ""
        if pr_status == "merged":
            return "complete"
        if self._latest_worker_run_is_approved(str(row["jira_key"])):
            return "merge_needed"
        return "waiting"

    def _latest_worker_run_is_approved(self, jira_key: str) -> bool:
        latest_run = self.state.get_latest_worker_run(jira_key)
        if latest_run is None:
            return False
        if str(latest_run["status"] or "").strip().lower() == "approved":
            return True
        try:
            evaluator = json.loads(str(latest_run["evaluator_json"] or "{}"))
        except json.JSONDecodeError:
            evaluator = {}
        verdict = ""
        if isinstance(evaluator, dict):
            verdict = str(evaluator.get("verdict") or evaluator.get("status") or "").strip().lower()
        return verdict == "approved"

    def _row_is_blocked(self, row: Dict[str, object]) -> bool:
        if row["status"] != self.config.jira_subtask_blocked_status:
            return False
        if self.config.jira_subtask_blocked_status != self.config.jira_subtask_running_status:
            return True
        return bool(str(row["last_error"] or "").strip())

    def _resolve_dependency_references(
        self,
        subtask: SubtaskPlan,
        title_to_key: Dict[str, str],
    ) -> List[str]:
        resolved: List[str] = []
        for dependency in subtask.dependencies:
            if dependency in title_to_key:
                resolved.append(title_to_key[dependency])
                continue
            if JIRA_KEY_PATTERN.match(dependency):
                resolved.append(dependency)
                continue
            raise ValidationError(
                f"Subtask '{subtask.title}' referenced unknown dependency '{dependency}'. "
                "Dependencies must match an exact subtask title or an external Jira key."
            )
        return resolved

    def _split_current_subtask_replan_requests(
        self,
        *,
        row: Dict[str, object],
        current_subtask: SubtaskPlan,
        requests: List[AdditionalSubtaskRequest],
    ) -> Tuple[Optional[AdditionalSubtaskRequest], List[AdditionalSubtaskRequest]]:
        replan_request: Optional[AdditionalSubtaskRequest] = None
        remaining: List[AdditionalSubtaskRequest] = []
        for request in requests:
            if replan_request is None and self._additional_request_replans_current_subtask(
                row=row,
                current_subtask=current_subtask,
                requested_subtask=request.subtask,
            ):
                replan_request = request
                continue
            remaining.append(request)
        return replan_request, remaining

    def _additional_request_replans_current_subtask(
        self,
        *,
        row: Dict[str, object],
        current_subtask: SubtaskPlan,
        requested_subtask: SubtaskPlan,
    ) -> bool:
        if current_subtask.execution_mode != "codex_imagegen" or requested_subtask.execution_mode != "codex_imagegen":
            return False
        current_output = self._canonical_task_artifact_path(current_subtask.image_output_path or "")
        requested_output = self._canonical_task_artifact_path(requested_subtask.image_output_path or "")
        if current_output and requested_output and current_output == requested_output:
            return True
        current_scope = self._canonical_task_path_set(
            [
                *current_subtask.allowed_paths,
                *current_subtask.task_scope.owned_paths,
                str(row["title"]),
            ]
        )
        requested_scope = self._canonical_task_path_set(
            [
                *requested_subtask.allowed_paths,
                *requested_subtask.task_scope.owned_paths,
                requested_subtask.title,
            ]
        )
        return bool(current_output and requested_output and current_scope & requested_scope and Path(current_output).name == Path(requested_output).name)

    def _additional_request_repairs_current_pr_branch(
        self,
        *,
        row: Dict[str, object],
        requested_subtask: SubtaskPlan,
    ) -> bool:
        if not int(self._row_value(row, "pr_number") or 0):
            return False
        deliverable_type = str(requested_subtask.deliverable_type or "").strip().lower()
        text = "\n".join(
            [
                requested_subtask.title,
                requested_subtask.description,
                "\n".join(requested_subtask.acceptance_criteria),
                "\n".join(requested_subtask.test_commands),
                "\n".join(requested_subtask.dependencies),
            ]
        ).lower()
        current_key = str(self._row_value(row, "jira_key") or "").strip().lower()
        branch_name = str(self._row_value(row, "branch_name") or "").strip().lower()
        targets_current_branch = bool(
            (current_key and current_key in text)
            or (branch_name and branch_name in text)
            or (current_key and current_key in {dependency.lower() for dependency in requested_subtask.dependencies})
        )
        if not targets_current_branch:
            return False
        repair_markers = (
            "git_conflict_resolution",
            "merge-base --is-ancestor",
            "git merge",
            "git rebase",
            "origin/",
            "pr 브랜치",
            "현재 브랜치",
            "충돌",
            "conflict",
        )
        if deliverable_type == "git_conflict_resolution":
            return True
        return any(marker in text for marker in repair_markers)

    def _build_current_branch_repair_requeue_message(
        self,
        report: WorkerReport,
        branch_repair_requests: List[AdditionalSubtaskRequest],
    ) -> str:
        lines = [
            "현재 PR 브랜치의 충돌/기본 브랜치 반영 문제는 별도 서브태스크나 별도 PR로 만들지 않고 원 서브태스크 재작업으로 처리합니다.",
            "이 서브태스크를 다시 대기열로 돌렸습니다. 다음 실행에서는 기존 PR 브랜치 안에서 최신 기본 브랜치를 반영하고, 사용자 피드백 작업과 충돌 해결을 함께 수행해야 합니다.",
        ]
        if report.blockers:
            lines.append("")
            lines.append("차단 사유:")
            lines.extend(f"- {reason}" for reason in report.blockers)
        lines.append("")
        lines.append("별도 생성하지 않은 브랜치 복구 요청:")
        for request in branch_repair_requests:
            lines.append(f"- {request.subtask.title}: {request.request_reason}")
        return "\n".join(lines)

    def _canonical_task_path_set(self, values: List[str]) -> set[str]:
        return {normalized for value in values if (normalized := self._canonical_task_artifact_path(value))}

    def _canonical_task_artifact_path(self, value: str) -> str:
        normalized = str(value or "").strip().replace("\\", "/")
        while normalized.startswith("./"):
            normalized = normalized[2:]
        normalized = normalized.strip("/")
        for prefix in ("workspace/portfolio/", "workspace/"):
            if normalized.startswith(prefix):
                normalized = normalized[len(prefix) :]
                break
        return normalized

    def _apply_current_subtask_replan_request(
        self,
        *,
        row: Dict[str, object],
        ticket: TicketEnvelope,
        current_subtask: SubtaskPlan,
        request: AdditionalSubtaskRequest,
        created_dependency_keys: List[str],
    ) -> str:
        sibling_rows = self.state.list_subtasks_for_parent(ticket.jira_key)
        title_to_key = {str(item["title"]): str(item["jira_key"]) for item in sibling_rows}
        requested_subtask = self._normalize_subtask_plan(request.subtask)
        requested_dependencies = self._resolve_dependency_references(requested_subtask, title_to_key)
        existing_dependencies = json.loads(row["dependencies_json"])
        merged_dependencies = [
            dependency
            for dependency in dict.fromkeys([*existing_dependencies, *requested_dependencies, *created_dependency_keys])
            if dependency != str(row["jira_key"])
        ]
        replanned_subtask = replace(
            requested_subtask,
            title=current_subtask.title,
            dependencies=merged_dependencies,
        )
        self.state.update_subtask_plan(
            str(row["jira_key"]),
            title=current_subtask.title,
            description=self._encode_subtask_storage(replanned_subtask),
            allowed_paths=replanned_subtask.allowed_paths,
            tests=replanned_subtask.test_commands,
            acceptance=replanned_subtask.acceptance_criteria,
            dependencies=merged_dependencies,
        )
        lines = [
            "추가 서브태스크 요청이 현재 서브태스크와 같은 산출물을 대상으로 하므로 새 티켓을 만들지 않고 현재 서브태스크를 재계획했습니다.",
            f"요청 제목: {request.subtask.title}",
            f"요청 사유: {request.request_reason}",
            f"적용된 출력 경로: {replanned_subtask.image_output_path or '-'}",
        ]
        if created_dependency_keys:
            lines.append("함께 생성된 선행 작업: " + ", ".join(created_dependency_keys))
        return "\n".join(lines)

    def _create_additional_subtasks_from_worker_request(
        self,
        *,
        ticket: TicketEnvelope,
        row: Dict[str, object],
        requests: List[AdditionalSubtaskRequest],
    ) -> List[str]:
        if not requests:
            return []
        request_digest = digest_json([item.to_dict() for item in requests])
        dedup_key = f"additional-subtasks::{row['jira_key']}::{request_digest}"
        existing = self.state.get_notification(dedup_key)
        if existing is not None:
            try:
                payload = json.loads(existing["payload_json"] or "{}")
            except (TypeError, json.JSONDecodeError):
                payload = {}
            created_keys = [str(item).strip() for item in payload.get("created_keys", []) if str(item).strip()]
            if created_keys:
                return created_keys
        sibling_rows = self.state.list_subtasks_for_parent(ticket.jira_key)
        existing_title_to_key = {str(item["title"]): str(item["jira_key"]) for item in sibling_rows}
        duplicate_titles = [item.subtask.title for item in requests if item.subtask.title in existing_title_to_key]
        if duplicate_titles:
            raise ValidationError(
                "Additional subtask request reused an existing sibling title: "
                + ", ".join(sorted(set(duplicate_titles)))
            )
        seen_titles: set[str] = set()
        for item in requests:
            title = item.subtask.title.strip()
            if title in seen_titles:
                raise ValidationError(f"Additional subtask request repeated title '{title}'")
            seen_titles.add(title)
        next_position = 1
        if sibling_rows:
            next_position = max(int(item["plan_position"] or 0) for item in sibling_rows) + 1
        created: List[Tuple[AdditionalSubtaskRequest, str, str, str, int]] = []
        title_to_key = dict(existing_title_to_key)
        for index, item in enumerate(requests, start=0):
            requested_subtask = item.subtask
            subtask_key = self.jira.create_subtask(ticket.jira_key, requested_subtask, ticket.labels)
            branch_name = self._branch_name(subtask_key, requested_subtask.title)
            worktree_path = str(self.git.worktree_path_for(branch_name))
            created.append((item, subtask_key, branch_name, worktree_path, next_position + index))
            title_to_key[requested_subtask.title] = subtask_key
        for item, subtask_key, branch_name, worktree_path, plan_position in created:
            requested_subtask = item.subtask
            resolved_dependencies = [
                dependency
                for dependency in self._resolve_dependency_references(requested_subtask, title_to_key)
                if dependency != str(row["jira_key"])
            ]
            persisted_subtask = replace(requested_subtask, dependencies=resolved_dependencies)
            self.state.save_subtask(
                jira_key=subtask_key,
                parent_jira_key=ticket.jira_key,
                title=requested_subtask.title,
                description=self._encode_subtask_storage(persisted_subtask),
                status=self.config.jira_subtask_queued_status,
                repo=ticket.target_repo,
                base_branch=ticket.base_branch,
                branch_name=branch_name,
                worktree_path=worktree_path,
                allowed_paths=requested_subtask.allowed_paths,
                tests=requested_subtask.test_commands,
                acceptance=requested_subtask.acceptance_criteria,
                dependencies=resolved_dependencies,
                plan_position=plan_position,
            )
            self.jira.add_comment(
                subtask_key,
                "\n".join(
                    [
                        "이 서브태스크는 진행 중인 자동 작업에서 추가 요구 사항이 발견되어 생성되었습니다.",
                        f"요청 원본: {row['jira_key']}",
                        f"요청 사유: {item.request_reason}",
                    ]
                ),
            )
        created_keys = [subtask_key for _, subtask_key, _, _, _ in created]
        self.state.save_notification(
            dedup_key,
            str(row["jira_key"]),
            "orchestrator",
            "additional_subtasks_created",
            {
                "created_keys": created_keys,
                "requested_titles": [item.subtask.title for item in requests],
            },
        )
        return created_keys

    def _build_additional_subtasks_wait_message(
        self,
        report: WorkerReport,
        created_keys: List[str],
    ) -> str:
        lines = [
            "진행 중 새 선행 작업이 필요하다고 판단되어 추가 서브태스크를 생성했습니다.",
        ]
        if report.blockers:
            lines.append("")
            lines.append("판단 사유:")
            lines.extend(f"- {item}" for item in report.blockers[:5])
        if report.additional_subtasks:
            lines.append("")
            lines.append("생성된 추가 서브태스크:")
            for request, jira_key in zip(report.additional_subtasks, created_keys):
                lines.append(f"- {jira_key}: {request.subtask.title}")
                lines.append(f"  사유: {request.request_reason}")
        lines.append("")
        lines.append("현재 서브태스크는 위 추가 작업이 완료될 때까지 대기합니다.")
        return "\n".join(lines)

    def _stage_sensitive_output_requests(
        self,
        *,
        row: Dict[str, object],
        report: WorkerReport,
        artifacts_dir: Path,
    ) -> List[Dict[str, Any]]:
        if not report.approval_requests:
            return []
        approval_dir = self.config.runtime_dir / "approval-drafts" / str(row["jira_key"])
        approval_dir.mkdir(parents=True, exist_ok=True)
        staged: List[Dict[str, Any]] = []
        for index, request in enumerate(report.approval_requests, start=1):
            target_path = self._normalize_sensitive_output_target_path(request.target_path)
            draft_content, carried_forward_local = self._prepare_sensitive_output_draft(
                target_path=target_path,
                draft_content=request.draft_content,
            )
            target_name = sanitize_branch_component(target_path.replace("/", "-").replace(".", "-")) or f"draft-{index}"
            draft_filename = f"{index:02d}-{target_name}.draft.txt"
            draft_path = approval_dir / draft_filename
            draft_path.write_text(draft_content, encoding="utf-8")
            status = "pending"
            base_applied_content_hash = ""
            latest_applied = self.state.get_latest_applied_sensitive_output_request_for_target(
                base_branch=str(row["base_branch"] or self.config.default_base_branch),
                target_path=target_path,
            )
            current_local_hash = self._local_sensitive_output_content_hash(target_path)
            if latest_applied is not None:
                base_applied_content_hash = str(latest_applied["applied_content_hash"] or "")
                if (
                    current_local_hash
                    and base_applied_content_hash
                    and current_local_hash != base_applied_content_hash
                    and not carried_forward_local
                ):
                    status = "merge_required"
            draft_description = request.draft_description
            if carried_forward_local:
                draft_description = f"{draft_description} (현재 로컬 값 자동 반영)".strip()
            request_id = self.state.save_sensitive_output_request(
                subtask_key=str(row["jira_key"]),
                parent_jira_key=str(row["parent_jira_key"]),
                target_path=target_path,
                draft_path=str(draft_path),
                request_reason=request.request_reason,
                draft_description=draft_description,
                base_applied_content_hash=base_applied_content_hash,
                status=status,
            )
            staged.append(
                {
                    "request_id": request_id,
                    "subtask_key": str(row["jira_key"]),
                    "parent_jira_key": str(row["parent_jira_key"]),
                    "target_path": target_path,
                    "draft_path": str(draft_path),
                    "request_reason": request.request_reason,
                    "draft_description": draft_description,
                    "status": status,
                }
            )
        (artifacts_dir / "sensitive-output-requests.json").write_text(
            json.dumps(staged, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self._log_event(
            "sensitive_output_requests",
            "completed",
            "민감 산출물 승인 요청 초안을 저장했습니다.",
            parent_key=str(row["parent_jira_key"]),
            subtask_key=str(row["jira_key"]),
            details={"request_count": len(staged)},
        )
        return staged

    def _prepare_sensitive_output_draft(self, *, target_path: str, draft_content: str) -> tuple[str, bool]:
        if not self._is_env_like_sensitive_target(target_path):
            return draft_content, False
        prepared = self._inject_detected_local_llm_model_values(draft_content)
        current_local = (self.config.repo_root / target_path).resolve()
        root = self.config.repo_root.resolve()
        try:
            current_local.relative_to(root)
        except ValueError:
            return prepared, False
        if not current_local.exists() or not current_local.is_file():
            return prepared, False
        local_content = current_local.read_text(encoding="utf-8")
        merged = self._merge_env_template_with_local_values(prepared, local_content)
        merged = self._inject_detected_local_llm_model_values(merged)
        return merged, True

    def _is_env_like_sensitive_target(self, target_path: str) -> bool:
        name = Path(target_path).name
        return name.startswith(".env")

    def _merge_env_template_with_local_values(self, template_text: str, local_text: str) -> str:
        line_pattern = re.compile(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)(\s*=\s*)(.*)$")
        local_entries: Dict[str, Dict[str, str]] = {}
        for line in local_text.splitlines():
            match = line_pattern.match(line)
            if match is None:
                continue
            prefix, key, separator, value = match.groups()
            local_entries[key] = {
                "prefix": prefix,
                "separator": separator,
                "value": value,
                "raw_line": line,
            }
        if not local_entries:
            return template_text
        seen_keys: set[str] = set()
        merged_lines: List[str] = []
        for line in template_text.splitlines():
            match = line_pattern.match(line)
            if match is None:
                merged_lines.append(line)
                continue
            prefix, key, separator, value = match.groups()
            local_entry = local_entries.get(key)
            if local_entry is None:
                merged_lines.append(line)
                continue
            seen_keys.add(key)
            local_value = str(local_entry["value"])
            if local_value.strip() and self._env_carry_forward_value_is_sensitive(key):
                merged_lines.append(f"{prefix}{key}{separator}{local_value}")
            else:
                merged_lines.append(f"{prefix}{key}{separator}{value}")
        extra_lines = [
            str(entry["raw_line"])
            for key, entry in local_entries.items()
            if key not in seen_keys
            and str(entry["value"]).strip()
            and self._env_carry_forward_value_is_sensitive(key)
        ]
        if extra_lines:
            if merged_lines and merged_lines[-1].strip():
                merged_lines.append("")
            merged_lines.append("# Preserved from current local file")
            merged_lines.extend(extra_lines)
        if template_text.endswith("\n") or local_text.endswith("\n"):
            return "\n".join(merged_lines) + "\n"
        return "\n".join(merged_lines)

    def _env_carry_forward_value_is_sensitive(self, key: str) -> bool:
        upper = key.upper()
        if upper.startswith("NEXT_PUBLIC_"):
            return False
        if any(token in upper for token in ("URL", "HOST", "MODEL", "PORT")):
            return False
        return True

    def _inject_detected_local_llm_model_values(self, env_text: str) -> str:
        detected_model = self._detect_installed_local_llm_model()
        if not detected_model:
            return env_text
        line_pattern = re.compile(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)(\s*=\s*)(.*)$")
        target_keys = {
            "NEXT_PUBLIC_CHATBOT_MODEL",
            "LOCAL_LLM_MODEL",
            "LLM_MODEL",
        }
        updated_lines: List[str] = []
        for line in env_text.splitlines():
            match = line_pattern.match(line)
            if match is None:
                updated_lines.append(line)
                continue
            prefix, key, separator, value = match.groups()
            if key in target_keys and self._should_inject_detected_local_llm_model(value, detected_model):
                updated_lines.append(f"{prefix}{key}{separator}{detected_model}")
            else:
                updated_lines.append(line)
        if env_text.endswith("\n"):
            return "\n".join(updated_lines) + "\n"
        return "\n".join(updated_lines)

    def _should_inject_detected_local_llm_model(self, current_value: str, detected_model: str) -> bool:
        value = str(current_value or "").strip().strip('"').strip("'")
        if not value:
            return True
        if value == detected_model:
            return True
        placeholders = {
            "model",
            "model-name",
            "your-model",
            "your_model",
            "ollama-model",
            "ollama_model",
            "placeholder",
            "<model>",
            "<model-name>",
        }
        legacy_defaults = {
            "llama3",
            "llama3:latest",
        }
        return value.lower() in placeholders or value in legacy_defaults

    def _detect_installed_local_llm_model(self) -> str:
        execution_env = build_execution_env()
        ollama_path = resolve_executable("ollama", execution_env)
        if ollama_path is None:
            return ""
        try:
            completed = subprocess.run(
                [ollama_path, "list"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                env=execution_env,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        if completed.returncode != 0:
            return ""
        model_names: List[str] = []
        for raw_line in completed.stdout.splitlines():
            line = raw_line.strip()
            if not line or line.upper().startswith("NAME "):
                continue
            model_name = line.split()[0].strip()
            if not model_name or model_name in model_names:
                continue
            model_names.append(model_name)
        if len(model_names) == 1:
            return model_names[0]
        return ""

    def _promote_template_backed_sensitive_requests(
        self,
        *,
        report: WorkerReport,
        worktree_path: Path,
    ) -> None:
        if not report.operator_suggestions:
            return
        promoted_requests: List[SensitiveOutputRequest] = []
        remaining_suggestions: List[OperatorSuggestion] = []
        existing_targets = {
            self._normalize_sensitive_output_target_path(item.target_path)
            for item in report.approval_requests
        }
        for suggestion in report.operator_suggestions:
            promoted = self._sensitive_output_request_from_suggestion(
                suggestion=suggestion,
                worktree_path=worktree_path,
            )
            if promoted is None:
                remaining_suggestions.append(suggestion)
                continue
            normalized_target = self._normalize_sensitive_output_target_path(promoted.target_path)
            if normalized_target in existing_targets:
                remaining_suggestions.append(suggestion)
                continue
            existing_targets.add(normalized_target)
            promoted_requests.append(promoted)
        if promoted_requests:
            report.approval_requests.extend(promoted_requests)
        report.operator_suggestions = remaining_suggestions

    def _sensitive_output_request_from_suggestion(
        self,
        *,
        suggestion: OperatorSuggestion,
        worktree_path: Path,
    ) -> Optional[SensitiveOutputRequest]:
        if suggestion.category != "manual_input":
            return None
        action = str(suggestion.suggested_action or "").strip()
        if not action:
            return None
        match = re.search(r"\bcp\s+(\S+)\s+(\S+)", action)
        if match is None:
            return None
        source_path_raw = match.group(1).strip()
        target_path_raw = match.group(2).strip()
        if not source_path_raw.endswith(".example"):
            return None
        if not target_path_raw.endswith(".local"):
            return None
        try:
            target_path = self._normalize_sensitive_output_target_path(target_path_raw)
        except ValidationError:
            return None
        source_path = (worktree_path / source_path_raw).resolve()
        try:
            source_path.relative_to(worktree_path.resolve())
        except ValueError:
            return None
        if not source_path.exists() or not source_path.is_file():
            return None
        draft_content = source_path.read_text(encoding="utf-8")
        if not draft_content.strip():
            return None
        description = str(suggestion.title or "").strip() or "로컬 전용 설정 초안"
        reason = str(suggestion.details or "").strip() or str(suggestion.suggested_action or "").strip()
        return SensitiveOutputRequest(
            request_reason=reason,
            target_path=target_path,
            draft_content=draft_content,
            draft_description=description,
        )

    def _local_sensitive_output_content_hash(self, target_path: str) -> str:
        path = (self.config.repo_root / target_path).resolve()
        root = self.config.repo_root.resolve()
        try:
            path.relative_to(root)
        except ValueError:
            return ""
        if not path.exists() or not path.is_file():
            return ""
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def _stage_operator_suggestions(
        self,
        *,
        row: Dict[str, object],
        report: WorkerReport,
        artifacts_dir: Path,
    ) -> List[Dict[str, Any]]:
        if not report.operator_suggestions:
            return []
        suggestion_draft_dir = artifacts_dir / "operator-suggestion-drafts"
        suggestion_draft_dir.mkdir(parents=True, exist_ok=True)
        staged: List[Dict[str, Any]] = []
        for index, suggestion in enumerate(report.operator_suggestions, start=1):
            related_path = str(suggestion.related_path or "").strip()
            proposal_kind = str(suggestion.proposal_kind or "").strip()
            proposal_target_path = str(suggestion.proposal_target_path or "").strip()
            proposal_description = str(suggestion.proposal_description or "").strip()
            proposal_content = suggestion.proposal_content or ""
            proposal_draft_path = ""
            if proposal_content.strip():
                path_hint = proposal_target_path or related_path or suggestion.title
                target_name = sanitize_branch_component(path_hint.replace("/", "-").replace(".", "-")) or f"suggestion-{index}"
                if proposal_kind == "patch":
                    draft_filename = f"{index:02d}-{target_name}.patch"
                else:
                    suffix = Path(proposal_target_path or related_path or "").suffix
                    normalized_suffix = suffix if suffix and len(suffix) <= 10 else ".txt"
                    draft_filename = f"{index:02d}-{target_name}.draft{normalized_suffix}"
                draft_path = suggestion_draft_dir / draft_filename
                draft_path.write_text(proposal_content, encoding="utf-8")
                proposal_draft_path = str(draft_path)
            dedupe_key = digest_json(
                {
                    "subtask_key": str(row["jira_key"]),
                    "title": suggestion.title,
                    "details": suggestion.details,
                    "suggested_action": suggestion.suggested_action,
                    "category": suggestion.category,
                    "related_path": related_path,
                    "proposal_kind": proposal_kind,
                    "proposal_target_path": proposal_target_path,
                    "proposal_description": proposal_description,
                    "proposal_content": proposal_content,
                }
            )
            suggestion_id = self.state.save_operator_suggestion(
                subtask_key=str(row["jira_key"]),
                parent_jira_key=str(row["parent_jira_key"]),
                title=suggestion.title,
                details=suggestion.details,
                suggested_action=suggestion.suggested_action,
                category=suggestion.category,
                related_path=related_path,
                proposal_kind=proposal_kind,
                proposal_target_path=proposal_target_path,
                proposal_description=proposal_description,
                proposal_draft_path=proposal_draft_path,
                dedupe_key=dedupe_key,
                status="pending",
            )
            staged.append(
                {
                    "suggestion_id": suggestion_id,
                    "subtask_key": str(row["jira_key"]),
                    "parent_jira_key": str(row["parent_jira_key"]),
                    "title": suggestion.title,
                    "details": suggestion.details,
                    "suggested_action": suggestion.suggested_action,
                    "category": suggestion.category,
                    "related_path": related_path,
                    "proposal_kind": proposal_kind,
                    "proposal_target_path": proposal_target_path,
                    "proposal_description": proposal_description,
                    "proposal_draft_path": proposal_draft_path,
                }
            )
        (artifacts_dir / "operator-suggestions.json").write_text(
            json.dumps(staged, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self._log_event(
            "operator_suggestions",
            "completed",
            "에이전트가 사람 확인용 제안 사항을 남겼습니다.",
            parent_key=str(row["parent_jira_key"]),
            subtask_key=str(row["jira_key"]),
            details={"suggestion_count": len(staged)},
        )
        return staged

    def _normalize_sensitive_output_target_path(self, raw_path: str) -> str:
        candidate = Path(str(raw_path or "").strip())
        if not str(candidate).strip():
            raise ValidationError("Sensitive output request target_path must not be empty")
        if candidate.is_absolute():
            raise ValidationError("Sensitive output request target_path must be repository-relative")
        if ".." in candidate.parts:
            raise ValidationError("Sensitive output request target_path must not escape the repository root")
        return candidate.as_posix()

    def _build_sensitive_output_review_message(self, staged_requests: List[Dict[str, Any]]) -> str:
        lines = [
            "민감 산출물 초안을 별도 승인 대상으로 저장했습니다.",
            "관리 콘솔의 Request Task List에서 내용을 확인한 뒤 적용 승인 또는 거절해주십시오.",
            "",
            "승인 요청 목록:",
        ]
        for item in staged_requests:
            description = str(item.get("draft_description") or "").strip()
            target_path = str(item.get("target_path") or "").strip()
            reason = str(item.get("request_reason") or "").strip()
            status = str(item.get("status") or "").strip()
            lines.append(f"- {target_path}")
            if description:
                lines.append(f"  설명: {description}")
            if reason:
                lines.append(f"  사유: {reason}")
            if status == "merge_required":
                lines.append("  처리: 현재 로컬 파일이 이전 승인본과 달라 수동 병합 검토가 필요합니다.")
        return "\n".join(lines)

    def _build_sensitive_output_wait_message(self, staged_requests: List[Dict[str, Any]]) -> str:
        lines = [
            "민감 산출물 초안이 생성되어 사람 승인 전까지 이 작업을 대기 상태로 전환했습니다.",
            "관리 콘솔의 Request Task List에서 초안을 확인하고 적용 승인 또는 거절해주십시오.",
            "",
            "승인 요청 목록:",
        ]
        for item in staged_requests:
            if str(item.get("status") or "") == "merge_required":
                lines.append(f"- {item['target_path']}: {item['request_reason']} (수동 병합 필요)")
            else:
                lines.append(f"- {item['target_path']}: {item['request_reason']}")
        return "\n".join(lines)

    def _reference_source_root(self, base_branch: str) -> Path:
        normalized = str(base_branch or self.config.default_base_branch).strip() or self.config.default_base_branch
        cached = self._reference_snapshots.get(normalized)
        if cached is not None and cached.exists():
            return cached
        try:
            snapshot = self.git.prepare_reference_workspace(
                base_branch=normalized,
                reference_workspace_root=self.config.reference_workspace_root,
                overlay_entries=self._reference_workspace_overlay_entries(normalized),
            )
        except Exception as exc:
            self._log_event(
                "reference_snapshot",
                "failed",
                "origin 기준 참조 스냅샷 준비에 실패해 현재 repo_root를 사용합니다.",
                details={"base_branch": normalized, "error": str(exc)},
            )
            return self.config.repo_root
        self._reference_snapshots[normalized] = snapshot
        return snapshot

    def _overlay_managed_sensitive_outputs_into_worktree(self, worktree_path: Path, base_branch: str) -> None:
        root = self.config.repo_root.resolve()
        for row in self.state.list_managed_sensitive_output_requests_for_base_branch(base_branch, limit=1000):
            relative_path = self._normalize_sensitive_output_target_path(str(row["target_path"] or ""))
            source_path = (root / relative_path).resolve()
            try:
                source_path.relative_to(root)
            except ValueError:
                continue
            if not source_path.exists() or not source_path.is_file():
                continue
            destination = (worktree_path / relative_path).resolve()
            try:
                destination.relative_to(worktree_path.resolve())
            except ValueError:
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(source_path.read_text(encoding="utf-8"), encoding="utf-8")

    def _restore_managed_sensitive_outputs_in_worktree(self, worktree_path: Path, base_branch: str) -> None:
        relative_paths: List[str] = []
        for row in self.state.list_managed_sensitive_output_requests_for_base_branch(base_branch, limit=1000):
            relative_path = self._normalize_sensitive_output_target_path(str(row["target_path"] or ""))
            if relative_path and relative_path not in relative_paths:
                relative_paths.append(relative_path)
        if not relative_paths:
            return
        self.git.restore_paths(worktree_path, relative_paths)

    def _reference_workspace_overlay_entries(self, base_branch: str) -> List[tuple[str, Path]]:
        root = self.config.repo_root.resolve()
        overlay_rows = self.state.list_managed_sensitive_output_requests_for_base_branch(base_branch, limit=1000)
        overlay_map: Dict[str, Path] = {}
        for row in overlay_rows:
            relative_path = self._normalize_sensitive_output_target_path(str(row["target_path"] or ""))
            if relative_path in overlay_map:
                continue
            source_path = (root / relative_path).resolve()
            try:
                source_path.relative_to(root)
            except ValueError:
                continue
            if not source_path.exists():
                continue
            overlay_map[relative_path] = source_path
        return list(overlay_map.items())

    def _reference_guidance_context(self, base_branch: str, source_root: Path) -> str:
        header = "\n".join(
            [
                "[Agent Reference Workspace]",
                f"- base_branch: {base_branch}",
                f"- path: {source_root}",
                "- 이 작업공간은 매 실행 전에 origin 기준 최신 상태로 재생성되며, 승인된 로컬 전용 산출물이 함께 반영됩니다.",
                "- 현재 작업 worktree와 별개로, 공용 문서·폴더 규칙·로컬 전용 참고 파일을 확인할 때 이 경로를 기준으로 삼으십시오.",
                f"- {PROJECT_DIRECTION_PATH}가 있으면 모든 에이전트가 작업 전에 읽어야 하는 프로젝트 방향성 정본입니다.",
                f"- 장기적인 제품·디자인·아키텍처·운영 방향을 새로 정하거나 변경한 작업만 {PROJECT_DIRECTION_PATH}와 Direction Change Log를 함께 갱신하십시오.",
            ]
        )
        sections: List[str] = []
        remaining = 26000
        for relative_path in (
            PROJECT_DIRECTION_PATH,
            "PROJECT_CONTEXT.md",
            "FOLDER_GUIDE.md",
            "docs/FOLDER_GUIDE.md",
        ):
            path = source_root / relative_path
            if not path.exists() or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8").strip()
            if not text:
                continue
            max_section_budget = 14000 if relative_path == PROJECT_DIRECTION_PATH else 4000
            budget = max(1200, min(remaining, max_section_budget))
            if len(text) > budget:
                text = text[: budget - 13].rstrip() + "\n\n[truncated]"
            sections.append(f"[{relative_path}]\n{text}")
            remaining -= len(text)
            if remaining <= 0:
                break
        if not sections:
            return header
        return header + "\n\nReference Guidance:\n" + "\n\n".join(sections)

    def _planner_workspace_snapshot(self, source_root: Optional[Path] = None) -> str:
        root = source_root or self.config.repo_root
        excluded = {".git", ".hg", ".svn", "node_modules", ".venv", "build", "dist", "var"}
        entries: List[str] = []
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root)
            parts = rel.parts
            if not parts:
                continue
            if any(part in excluded for part in parts):
                continue
            if len(parts) > 4:
                continue
            entries.append(str(rel) + ("/" if path.is_dir() else ""))
            if len(entries) >= 150:
                break
        if not entries:
            return "(workspace appears empty)"
        return "\n".join(entries)

    def _project_context(self, source_root: Optional[Path] = None) -> str:
        root = source_root or self.config.repo_root
        context_path = root / "PROJECT_CONTEXT.md"
        if not context_path.exists() or not context_path.is_file():
            return ""
        text = context_path.read_text(encoding="utf-8").strip()
        if not text:
            return ""
        limit = 12000
        if len(text) <= limit:
            return text
        return text[:limit].rstrip() + "\n\n[truncated]"

    def _linked_source_context(self, ticket: TicketEnvelope) -> str:
        try:
            return build_linked_source_context(ticket.linked_docs)
        except Exception as exc:
            self._log_event(
                "linked_source_context",
                "failed",
                "외부 링크 보조 컨텍스트 생성에 실패했습니다.",
                parent_key=ticket.jira_key,
                details={"error": str(exc)},
            )
            return ""

    def _planning_revision_context(self, jira_key: str) -> str:
        latest = self.state.get_latest_plan_run(jira_key)
        if latest is None:
            return ""
        if str(latest["status"] or "").strip() != "needs_revision":
            return ""
        try:
            review = json.loads(str(latest["review_json"] or "{}"))
        except json.JSONDecodeError:
            review = {}
        reason = str(review.get("reason") or "").strip()
        instructions = review.get("revision_instructions") or []
        if not reason and not instructions:
            return ""
        lines = [
            "[Previous Planning Review Feedback]",
            "Gemini rejected the previous plan. The next plan must address this feedback before outputting JSON.",
        ]
        if reason:
            lines.append(f"- Reason: {reason}")
        if isinstance(instructions, list) and instructions:
            lines.append("- Revision Instructions:")
            for item in instructions:
                text = str(item).strip()
                if text:
                    lines.append(f"  - {text}")
        return "\n".join(lines)

    def _join_context_sections(self, *sections: str) -> str:
        return "\n\n".join(section.strip() for section in sections if section and section.strip())

    def _notify_ready_parents(self) -> int:
        count = 0
        reviewable_statuses = {
            self.config.jira_subtask_pr_opened_status,
            self.config.jira_subtask_done_status,
        }
        for parent_key in self.state.list_parent_keys():
            subtasks = self.state.list_subtasks_for_parent(parent_key)
            if not subtasks:
                continue
            if any(str(row["status"]) not in reviewable_statuses for row in subtasks):
                continue
            review_rows = [row for row in subtasks if str(row["status"]) == self.config.jira_subtask_pr_opened_status]
            if not review_rows:
                continue
            ready_digest = digest_json(
                [
                    {
                        "jira_key": row["jira_key"],
                        "status": row["status"],
                        "pr_url": row["pr_url"],
                        "updated_at": row["updated_at"],
                    }
                    for row in subtasks
                ]
            )
            dedup_key = f"parent-ready::{parent_key}::{ready_digest}"
            if self.state.notification_exists(dedup_key):
                continue
            ticket_row = self.state.get_ticket(parent_key)
            ticket_summary = ticket_row["summary"] if ticket_row is not None else parent_key
            message = self._build_parent_ready_message(parent_key, ticket_summary, subtasks)
            self._flush_pending_run_started_notification()
            self.slack.send_text(message)
            self._slack_notifications_sent += 1
            self.state.save_notification(dedup_key, parent_key, "slack", "parent_ready", {"message": message})
            if ticket_row is not None:
                self.state.upsert_ticket(
                    parent_key,
                    ticket_row["issue_id"],
                    ticket_row["summary"],
                    phase="ready_for_human_review",
                    repo=ticket_row["repo"],
                    base_branch=ticket_row["base_branch"],
                    labels=json.loads(ticket_row["labels_json"]),
                    last_plan_hash=ticket_row["last_plan_hash"],
                    last_event="All subtasks reached PR Opened.",
                )
            self.jira.transition_issue(parent_key, self.config.jira_parent_review_status)
            self.jira.add_comment(parent_key, message)
            count += 1
            review_count = sum(1 for row in subtasks if str(row["status"]) == self.config.jira_subtask_pr_opened_status)
            done_count = sum(1 for row in subtasks if str(row["status"]) == self.config.jira_subtask_done_status)
            self._log_event("slack_parent_ready", "completed", "부모 티켓 검토 요청 Slack 알림을 전송했습니다.", parent_key=parent_key, details={"review_count": review_count, "done_count": done_count})
        return count

    def _notify_completed_parents(self) -> int:
        count = 0
        for parent_key in self.state.list_parent_keys():
            ticket_row = self.state.get_ticket(parent_key)
            if ticket_row is None:
                continue
            if str(ticket_row["phase"] or "") != self.config.jira_parent_done_status:
                continue
            subtasks = self.state.list_subtasks_for_parent(parent_key)
            if not subtasks:
                continue
            if any(str(row["status"]) != self.config.jira_subtask_done_status for row in subtasks):
                continue
            completion_digest = digest_json(
                [
                    {
                        "jira_key": row["jira_key"],
                        "status": row["status"],
                        "pr_url": row["pr_url"],
                        "updated_at": row["updated_at"],
                    }
                    for row in subtasks
                ]
            )
            dedup_key = f"parent-completed::{parent_key}::{completion_digest}"
            if self.state.notification_exists(dedup_key):
                continue
            message = self._build_parent_completed_message(parent_key, str(ticket_row["summary"]), subtasks)
            self._flush_pending_run_started_notification()
            self.slack.send_text(message)
            self._slack_notifications_sent += 1
            self.state.save_notification(dedup_key, parent_key, "slack", "parent_completed", {"message": message})
            try:
                self.jira.add_comment(parent_key, message)
            except IntegrationError:
                pass
            count += 1
            self._log_event("slack_parent_completed", "completed", "부모 티켓 완료 Slack 알림을 전송했습니다.", parent_key=parent_key, details={"subtask_count": len(subtasks)})
        return count

    def _notify_failure(self, parent_key: str, subtask_key: str, reason: str) -> None:
        dedup_key = f"subtask-failure::{subtask_key}::{digest_json(reason)}"
        if self.state.notification_exists(dedup_key):
            return
        message = self._build_failure_message(parent_key, subtask_key, reason)
        try:
            self._flush_pending_run_started_notification()
            self.slack.send_text(message)
            self._slack_notifications_sent += 1
            self.state.save_notification(dedup_key, subtask_key, "slack", "subtask_failure", {"message": message})
            self._log_event("slack_subtask_failure", "completed", "서브태스크 실패 Slack 알림을 전송했습니다.", parent_key=parent_key, subtask_key=subtask_key, details={"reason": reason})
        except IntegrationError:
            pass

    def _notify_recovery_if_needed(
        self,
        parent_key: str,
        subtask_key: str,
        pr_url: str,
        report: WorkerReport,
    ) -> None:
        latest_failure_at = self._latest_notification_timestamp(subtask_key, "subtask_failure")
        if not latest_failure_at:
            return
        latest_recovery_at = self._latest_notification_timestamp(subtask_key, "subtask_recovered")
        if latest_recovery_at and latest_recovery_at >= latest_failure_at:
            return
        dedup_key = f"subtask-recovered::{subtask_key}::{latest_failure_at}"
        if self.state.notification_exists(dedup_key):
            return
        message = self._build_recovery_message(parent_key, subtask_key, pr_url, report, latest_failure_at)
        try:
            self._flush_pending_run_started_notification()
            self.slack.send_text(message)
            self._slack_notifications_sent += 1
            self.state.save_notification(
                dedup_key,
                subtask_key,
                "slack",
                "subtask_recovered",
                {"message": message, "resolved_failure_at": latest_failure_at},
            )
            self._log_event("slack_subtask_recovered", "completed", "서브태스크 복구 Slack 알림을 전송했습니다.", parent_key=parent_key, subtask_key=subtask_key, details={"pr_url": pr_url})
        except IntegrationError:
            pass

    def _notify_run_failure(self, reason: str) -> None:
        run_id = getattr(self.event_logger, "run_id", 0) if self.event_logger is not None else 0
        timestamp = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        dedup_key = f"run-failure::{run_id or timestamp}::{digest_json(reason)}"
        if self.state.notification_exists(dedup_key):
            return
        message = self._build_run_failure_message(reason)
        try:
            self._flush_pending_run_started_notification()
            self.slack.send_text(message)
            self._slack_notifications_sent += 1
            self.state.save_notification(
                dedup_key,
                "__run__",
                "slack",
                "run_failure",
                {"message": message, "run_id": run_id, "reason": reason},
            )
            self._log_event(
                "slack_run_failure",
                "completed",
                "오케스트레이션 실행 실패 Slack 알림을 전송했습니다.",
                details={"run_id": run_id, "reason": reason},
            )
        except IntegrationError:
            pass

    def _notify_run_activity_summary(self, summary: Dict[str, int]) -> None:
        if not self.config.slack_configured:
            return
        run_id = getattr(self.event_logger, "run_id", 0) if self.event_logger is not None else 0
        source = getattr(self.event_logger, "source", "") if self.event_logger is not None else ""
        timestamp = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        dedup_key = f"run-activity-summary::{run_id or timestamp}"
        if self.state.notification_exists(dedup_key):
            return
        message = self._build_run_activity_summary_message(summary, run_id=run_id, source=source)
        try:
            self._flush_pending_run_started_notification()
            self.slack.send_text(message)
            self._slack_notifications_sent += 1
            self.state.save_notification(
                dedup_key,
                "__run__",
                "slack",
                "run_activity_summary",
                {"message": message, "run_id": run_id, "source": source or "unknown", "summary": summary},
            )
            self._log_event(
                "slack_run_activity_summary",
                "completed",
                "오케스트레이션 작업 요약 Slack 알림을 전송했습니다.",
                details={"run_id": run_id, "source": source or "unknown", "summary": summary},
            )
        except IntegrationError:
            pass

    def _notify_run_started(self) -> None:
        if not self.config.slack_configured:
            return
        run_id = getattr(self.event_logger, "run_id", 0) if self.event_logger is not None else 0
        source = getattr(self.event_logger, "source", "") if self.event_logger is not None else ""
        timestamp = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        dedup_key = f"run-started::{run_id or timestamp}"
        if self.state.notification_exists(dedup_key):
            return
        message = self._build_run_started_message(run_id=run_id, source=source)
        try:
            self.slack.send_text(message)
            self._slack_notifications_sent += 1
            self.state.save_notification(
                dedup_key,
                "__run__",
                "slack",
                "run_started",
                {"message": message, "run_id": run_id, "source": source or "unknown"},
            )
            self._log_event(
                "slack_run_started",
                "completed",
                "오케스트레이션 시작 Slack 알림을 전송했습니다.",
                details={"run_id": run_id, "source": source or "unknown"},
            )
        except IntegrationError:
            self._pending_run_started_notification = {
                "dedup_key": dedup_key,
                "message": message,
                "run_id": run_id,
                "source": source or "unknown",
            }
            self._log_event(
                "slack_run_started",
                "failed",
                "오케스트레이션 시작 Slack 알림 전송에 실패했습니다.",
                details={"run_id": run_id, "source": source or "unknown"},
            )

    def _flush_pending_run_started_notification(self) -> None:
        pending = self._pending_run_started_notification
        if pending is None or not self.config.slack_configured:
            return
        dedup_key = str(pending.get("dedup_key") or "").strip()
        if dedup_key and self.state.notification_exists(dedup_key):
            self._pending_run_started_notification = None
            return
        message = str(pending.get("message") or "").strip()
        run_id = int(pending.get("run_id") or 0)
        source = str(pending.get("source") or "unknown").strip() or "unknown"
        try:
            self.slack.send_text(message)
            self._slack_notifications_sent += 1
            self.state.save_notification(
                dedup_key,
                "__run__",
                "slack",
                "run_started",
                {"message": message, "run_id": run_id, "source": source},
            )
            self._log_event(
                "slack_run_started",
                "completed",
                "오케스트레이션 시작 Slack 알림을 재시도 후 전송했습니다.",
                details={"run_id": run_id, "source": source},
            )
            self._pending_run_started_notification = None
        except IntegrationError:
            self._log_event(
                "slack_run_started",
                "failed",
                "오케스트레이션 시작 Slack 알림 재시도에 실패했습니다.",
                details={"run_id": run_id, "source": source},
            )

    def _latest_notification_timestamp(self, jira_key: str, kind: str) -> str:
        latest = ""
        for row in self.state.list_notifications_for_jira(jira_key):
            if str(row["kind"] or "") != kind:
                continue
            sent_at = str(row["sent_at"] or "").strip()
            if sent_at and sent_at > latest:
                latest = sent_at
        return latest

    def _build_parent_ready_message(
        self,
        parent_key: str,
        ticket_summary: str,
        subtasks: List[Dict[str, Any]],
    ) -> str:
        review_count = sum(1 for row in subtasks if str(row["status"]) == self.config.jira_subtask_pr_opened_status)
        done_count = sum(1 for row in subtasks if str(row["status"]) == self.config.jira_subtask_done_status)
        lines = [
            f"[자동 보고] {parent_key} 검토 요청",
            f"부모 작업: {ticket_summary}",
            f"상태: 검토 대기 {review_count}건, 완료 {done_count}건입니다.",
            "",
        ]
        for row in subtasks:
            description, _ = self._decode_subtask_storage(str(row["description"]))
            what = self._short_text(str(row["title"]), 60)
            how = self._short_text(self._worker_summary(str(row["jira_key"])) or description, 90)
            why = self._short_text(description, 70)
            pr_url = str(row["pr_url"] or "")
            status_label = "검토 대기" if str(row["status"]) == self.config.jira_subtask_pr_opened_status else "완료"
            lines.append(
                f"- {row['jira_key']} ({status_label}) | 무엇: {what} | 어떻게: {how} | 왜: {why} | PR: {pr_url}"
            )
        lines.extend(
            [
                "",
                f"다음 액션: 열려 있는 PR {review_count}건을 검토하고 승인해주십시오.",
            ]
        )
        return "\n".join(lines)

    def _build_run_started_message(self, run_id: int, source: str) -> str:
        lines = [
            "[자동 보고] 오케스트레이터가 작동했습니다.",
        ]
        if run_id:
            lines.append(f"실행 ID: {run_id}")
        lines.append(f"실행 경로: {source or 'unknown'}")
        lines.append("상태: 작업 가능 티켓과 재작업 대상을 점검하기 시작합니다.")
        lines.append("다음 액션: 완료, 대기, 실패 등 중요한 변화가 있으면 후속 보고를 전송합니다.")
        return "\n".join(lines)

    def _build_run_activity_summary_message(self, summary: Dict[str, int], *, run_id: int, source: str) -> str:
        lines = ["[자동 보고] 오케스트레이션 작업 요약"]
        if run_id:
            lines.append(f"실행 ID: {run_id}")
        lines.append(f"실행 경로: {source or 'unknown'}")
        counts: List[str] = []
        if summary.get("planned"):
            counts.append(f"플래닝 {summary['planned']}건")
        if summary.get("subtasks_created"):
            counts.append(f"서브태스크 생성 {summary['subtasks_created']}건")
        if summary.get("reworks_queued"):
            counts.append(f"재작업 큐 {summary['reworks_queued']}건")
        if summary.get("workers_run"):
            counts.append(f"작업 수행 {summary['workers_run']}건")
        if summary.get("prs_opened"):
            counts.append(f"PR 갱신/생성 {summary['prs_opened']}건")
        if summary.get("pr_reviews_posted"):
            counts.append(f"자동 PR 리뷰 {summary['pr_reviews_posted']}건")
        state_sync_items = self._run_activity.get("state_sync", [])
        state_sync_total = sum(int(item.get("count") or 0) for item in state_sync_items)
        if state_sync_total:
            counts.append(f"상태 동기화/복구 {state_sync_total}건")
        preview_capture_items = self._run_activity.get("preview_captures", [])
        preview_capture_total = sum(int(item.get("captured") or 0) for item in preview_capture_items)
        if preview_capture_total:
            counts.append(f"프리뷰 스크린샷 {preview_capture_total}장")
        preview_failure_items = self._run_activity.get("preview_failures", [])
        if preview_failure_items:
            counts.append(f"프리뷰 실패 {len(preview_failure_items)}건")
        lines.append(
            f"요약: {', '.join(counts) if counts else '작업 수행하지 않음 - 이번 실행에서 처리할 새 작업 변화가 없습니다.'}"
        )

        if state_sync_items:
            lines.extend(["", "상태 동기화/복구:"])
            for item in state_sync_items[:6]:
                lines.append(f"- {item['label']} {int(item['count'])}건")

        planning_items = self._run_activity.get("planning", [])
        if planning_items:
            lines.extend(["", "플래닝:"])
            for item in planning_items[:5]:
                lines.append(
                    f"- {item['parent_key']} | {self._short_text(str(item['ticket_summary']), 70)} | 서브태스크 {int(item['created_subtasks'])}건 생성"
                )

        generated_items = self._run_activity.get("generated_issues", [])
        if generated_items:
            lines.extend(["", "티켓 생성:"])
            for item in generated_items[:5]:
                keys = ", ".join(item.get("issue_keys", [])[:4])
                more = ""
                if len(item.get("issue_keys", [])) > 4:
                    more = " ..."
                lines.append(
                    f"- {item['parent_key']} | {self._short_text(str(item['ticket_summary']), 70)} | 생성 {int(item['count'])}건 ({keys}{more})"
                )

        rework_items = self._run_activity.get("reworks", [])
        if rework_items:
            lines.extend(["", "재작업 큐:"])
            for item in rework_items[:5]:
                detail = self._short_text(str(item.get("feedback_summary") or ""), 90)
                lines.append(
                    f"- {item['subtask_key']} | PR 피드백 감지 | {detail or '새 코멘트를 반영하도록 다시 큐에 넣었습니다.'}"
                )

        worker_items = self._run_activity.get("workers", [])
        if worker_items:
            lines.extend(["", "실제 작업 수행:"])
            for item in worker_items[:5]:
                action_label = "PR 갱신" if item.get("pr_action") == "updated" else "새 PR 생성"
                lines.append(
                    f"- {item['agent']} | {item['subtask_key']} | {action_label} #{int(item['pr_number'])} | {self._short_text(str(item.get('summary') or item.get('title') or ''), 100)}"
                )

        review_items = self._run_activity.get("pr_reviews", [])
        if review_items:
            lines.extend(["", "자동 PR 리뷰:"])
            for item in review_items[:6]:
                reviewer = "Codex" if str(item["reviewer"]) == "codex" else "Gemini"
                lines.append(f"- {reviewer} | {item['subtask_key']} | PR #{int(item['pr_number'])}")

        if preview_capture_items:
            lines.extend(["", "프리뷰 스크린샷:"])
            for item in preview_capture_items[:6]:
                lines.append(f"- {item['subtask_key']} | 생성 {int(item.get('captured') or 0)}장")

        if preview_failure_items:
            lines.extend(["", "프리뷰 확인 필요:"])
            for item in preview_failure_items[:6]:
                error = self._short_text(str(item.get("error") or item.get("message") or ""), 90)
                lines.append(f"- {item['subtask_key']} | 실패 | {error}")

        next_action = "GUI와 GitHub PR 목록에서 새 커밋 또는 새 자동 리뷰가 올라온 작업을 확인해주십시오."
        if worker_items:
            next_action = "새 커밋이 반영된 PR을 우선 확인하고, 필요하면 바로 검토/승인해주십시오."
        elif planning_items or generated_items:
            next_action = "새로 생성된 작업 항목과 서브태스크를 확인해주십시오."
        elif preview_failure_items:
            next_action = "프리뷰 실패가 표시된 PR은 GUI의 프리뷰/스크린샷 로그를 확인해주십시오."
        elif state_sync_items:
            next_action = "상태가 동기화된 티켓이 의도한 상태인지 GUI와 Jira에서 가볍게 확인해주십시오."
        elif not counts:
            next_action = "별도 조치가 없습니다. 다음 자동 실행을 기다리면 됩니다."
        lines.extend(["", f"다음 액션: {next_action}"])
        return "\n".join(lines)

    def _worker_agent_label(self, subtask: SubtaskPlan, subtask_key: str = "") -> str:
        if str(subtask.execution_mode) == "codex_imagegen":
            return "Codex Image"
        provider = self._worker_provider_used.get(subtask_key, "claude")
        return {
            "claude": "Claude",
            "codex": "Codex",
            "gemini": "Gemini",
        }.get(provider, provider.title())

    def _build_parent_completed_message(
        self,
        parent_key: str,
        ticket_summary: str,
        subtasks: List[Dict[str, Any]],
    ) -> str:
        lines = [
            f"[자동 보고] {parent_key} 작업 완료",
            f"부모 작업: {ticket_summary}",
            f"상태: 하위 작업 {len(subtasks)}건의 PR이 모두 병합되어 완료되었습니다.",
            "",
        ]
        for row in subtasks:
            description, _ = self._decode_subtask_storage(str(row["description"]))
            what = self._short_text(str(row["title"]), 60)
            why = self._short_text(description, 70)
            pr_url = str(row["pr_url"] or "")
            lines.append(
                f"- {row['jira_key']} | 무엇: {what} | 왜: {why} | PR: {pr_url}"
            )
        lines.extend(
            [
                "",
                "다음 액션: 최종 결과를 확인하고 후속 작업 또는 배포 여부를 판단해주십시오.",
            ]
        )
        return "\n".join(lines)

    def _build_parent_dependency_wait_message(
        self,
        ticket: TicketEnvelope,
        waiting_dependencies: List[Dict[str, str]],
    ) -> str:
        lines = [
            "연결된 선행 Jira 이슈가 아직 완료되지 않아 이 티켓의 플래닝을 보류했습니다.",
            "완료가 필요한 이슈:",
        ]
        for item in waiting_dependencies:
            lines.append(f"- {item['jira_key']} ({item['status']})")
        lines.extend(
            [
                "",
                f"선행 이슈가 {self.config.jira_parent_done_status} 상태가 되면 다음 자동 실행에서 다시 착수합니다.",
            ]
        )
        return "\n".join(lines)

    def _build_parent_dependency_wait_slack_message(
        self,
        ticket: TicketEnvelope,
        waiting_dependencies: List[Dict[str, str]],
    ) -> str:
        lines = [
            f"[자동 보고] {ticket.jira_key} 작업 대기",
            f"부모 작업: {ticket.summary}",
            "대기 사유: 연결된 선행 Jira 이슈가 아직 완료되지 않았습니다.",
            "필요한 선행 완료:",
        ]
        for item in waiting_dependencies:
            lines.append(f"- {item['jira_key']} ({item['status']})")
        lines.extend(
            [
                "",
                f"다음 액션: 선행 이슈가 {self.config.jira_parent_done_status} 상태가 되면 다음 자동 실행에서 이 작업을 다시 시도합니다.",
            ]
        )
        return "\n".join(lines)

    def _build_parent_dependency_approval_wait_message(
        self,
        ticket: TicketEnvelope,
        pending_suggestions: List[Dict[str, Any]],
    ) -> str:
        lines = [
            "AI가 부모 티켓 간 선행 관계를 제안했고, 현재 사람 승인 대기 상태라 플래닝을 보류했습니다.",
            "검토가 필요한 제안:",
        ]
        for item in pending_suggestions:
            lines.append(
                f"- {ticket.jira_key} blocked by {item['jira_key']} (confidence={item['confidence']:.2f})"
            )
            lines.append(f"  사유: {item['reason']}")
        lines.extend(
            [
                "",
                "관리 콘솔의 Request Task List 화면에서 승인하거나 거절해주십시오.",
            ]
        )
        return "\n".join(lines)

    def _build_parent_dependency_approval_wait_slack_message(
        self,
        ticket: TicketEnvelope,
        pending_suggestions: List[Dict[str, Any]],
    ) -> str:
        lines = [
            f"[자동 보고] {ticket.jira_key} dependency 승인 대기",
            f"부모 작업: {ticket.summary}",
            "대기 사유: AI가 선행 관계를 제안했고 사람 승인 전까지 플래닝을 보류했습니다.",
            "검토 대상:",
        ]
        for item in pending_suggestions:
            lines.append(
                f"- {ticket.jira_key} blocked by {item['jira_key']} | confidence: {item['confidence']:.2f}"
            )
            lines.append(f"  사유: {item['reason']}")
        lines.extend(
            [
                "",
                "다음 액션: 관리 콘솔의 Request Task List 화면에서 승인 또는 거절해주십시오.",
            ]
        )
        return "\n".join(lines)

    def _build_failure_message(self, parent_key: str, subtask_key: str, reason: str) -> str:
        row = self.state.get_subtask(subtask_key)
        what = subtask_key
        why = parent_key
        if row is not None:
            description, _ = self._decode_subtask_storage(str(row["description"]))
            what = self._short_text(str(row["title"]), 80)
            why = self._short_text(description, 120)
        lines = [
            f"[자동 보고] {subtask_key} 작업 중단",
            f"부모 작업: {parent_key}",
            f"무엇: {what}",
            f"왜: {why}",
            f"중단 사유: {self._short_text(reason, 220)}",
            "다음 액션: Jira 코멘트와 아티팩트를 확인해주십시오.",
        ]
        return "\n".join(lines)

    def _build_run_failure_message(self, reason: str) -> str:
        run_id = getattr(self.event_logger, "run_id", 0) if self.event_logger is not None else 0
        source = getattr(self.event_logger, "source", "") if self.event_logger is not None else ""
        lines = [
            "[자동 보고] 오케스트레이션 실행 실패",
            f"실행 ID: {run_id or 'unknown'}",
            f"실행 경로: {source or 'unknown'}",
            f"실패 사유: {self._short_text(reason, 260)}",
            "다음 액션: 관리 콘솔의 Recent Runs와 이벤트 로그를 확인해주십시오.",
        ]
        return "\n".join(lines)

    def _build_recovery_message(
        self,
        parent_key: str,
        subtask_key: str,
        pr_url: str,
        report: WorkerReport,
        failed_at: str,
    ) -> str:
        row = self.state.get_subtask(subtask_key)
        what = subtask_key
        why = parent_key
        if row is not None:
            description, _ = self._decode_subtask_storage(str(row["description"]))
            what = self._short_text(str(row["title"]), 80)
            why = self._short_text(description, 120)
        lines = [
            f"[자동 보고] {subtask_key} 작업 복구",
            f"부모 작업: {parent_key}",
            f"무엇: {what}",
            f"왜: {why}",
            f"직전 중단 시각: {failed_at}",
            f"복구 결과: {self._short_text(report.summary, 220)}",
            f"PR: {pr_url}",
            "상태: 재작업이 성공적으로 완료되어 검토 단계로 복귀했습니다.",
        ]
        return "\n".join(lines)

    def _build_rework_request_message(
        self,
        parent_key: str,
        row: Dict[str, object],
        feedback: Dict[str, Any],
    ) -> str:
        lines = [
            f"[재작업 요청] {row['jira_key']}",
            f"부모 작업: {parent_key}",
            f"무엇: {row['title']}",
            f"왜: PR 검토 중 새 피드백이 추가되었습니다.",
            f"PR: {feedback['url']}",
            "반영할 피드백:",
        ]
        lines.extend(self._feedback_lines(feedback, limit=4))
        lines.append("다음 액션: 위 피드백을 반영한 뒤 같은 PR 브랜치로 다시 작업하십시오.")
        return "\n".join(lines)

    def _build_rework_completion_comment(
        self,
        subtask_key: str,
        pr_number: int,
        pr_url: str,
        report: WorkerReport,
    ) -> str:
        lines = [
            REWORK_COMPLETED_MARKER,
            f"대상: {subtask_key} / PR #{pr_number}",
            f"링크: {pr_url}",
            "",
            f"요약: {report.summary}",
        ]
        if report.changed_files:
            lines.append("")
            lines.append("수정 파일:")
            for path in report.changed_files[:8]:
                lines.append(f"- {path}")
            remaining = len(report.changed_files) - min(len(report.changed_files), 8)
            if remaining > 0:
                lines.append(f"- 외 {remaining}개 파일")
        if report.completed_criteria:
            lines.append("")
            lines.append("반영 내용:")
            for item in report.completed_criteria[:4]:
                note = f" ({item.notes})" if item.notes else ""
                evidence = ", ".join(item.evidence_files[:3]) if item.evidence_files else "증빙 파일 없음"
                lines.append(f"- {self._short_text(item.criterion, 120)} -> {evidence}{note}")
        lines.append("")
        lines.append("추가 피드백이 있으면 이 코멘트 이후에 이어서 남겨주십시오.")
        return "\n".join(lines)

    def _feedback_payload_for_subtask(self, row: Dict[str, object]) -> Optional[Dict[str, Any]]:
        operator_items = self._collect_operator_response_feedback(row)
        pr_number = row["pr_number"]
        if not pr_number:
            if not operator_items:
                return None
            feedback = {
                "url": "",
                "state": "open",
                "merged": False,
                "items": operator_items,
            }
            feedback["digest"] = digest_json(
                [
                    {
                        "id": item["id"],
                        "timestamp": item["timestamp"],
                        "body": item["body"],
                    }
                    for item in operator_items
                ]
            )
            return feedback
        try:
            feedback = self._collect_subtask_feedback(row)
        except IntegrationError:
            if not operator_items:
                return None
            feedback = {
                "url": "",
                "state": "open",
                "merged": False,
                "items": operator_items,
            }
            feedback["digest"] = digest_json(
                [
                    {
                        "id": item["id"],
                        "timestamp": item["timestamp"],
                        "body": item["body"],
                    }
                    for item in operator_items
                ]
            )
            return feedback
        if feedback["merged"] or feedback["state"] != "open" or not feedback["items"]:
            return None
        return feedback

    def _pull_request_feedback_for_subtask(self, row: Dict[str, object]) -> str:
        feedback = self._feedback_payload_for_subtask(row)
        if feedback is None:
            return ""
        return self._format_review_feedback_for_worker(feedback)

    def _collect_subtask_feedback(self, row: Dict[str, object]) -> Dict[str, Any]:
        pr_number = row["pr_number"]
        if not pr_number:
            raise IntegrationError(f"Subtask {row['jira_key']} does not have an open PR number")
        feedback = self.github.collect_review_feedback(int(pr_number))
        mergeable = str(feedback.get("mergeable") or "").strip().upper()
        merge_state_status = str(feedback.get("merge_state_status") or "").strip().upper()
        conflict_state = merge_state_status or mergeable
        if (
            feedback.get("state") == "open"
            and not feedback.get("merged")
            and (mergeable == "CONFLICTING" or merge_state_status in {"DIRTY", "CONFLICTING"})
        ):
            head_sha = str(feedback.get("head_sha") or "").strip()
            base_sha = str(feedback.get("base_sha") or "").strip()
            feedback["items"].append(
                {
                    "kind": "merge_conflict",
                    "id": f"merge_conflict:{pr_number}:{conflict_state}:{head_sha}:{base_sha}",
                    "author": "GitHub",
                    "state": "conflict",
                    "path": "",
                    "body": "기본 브랜치의 최신 변경사항과 충돌합니다. 최신 기본 브랜치를 반영한 뒤 PR 브랜치를 다시 정리해 주십시오.",
                    "timestamp": str(feedback.get("updated_at") or ""),
                }
        )
        jira_items = self._collect_jira_review_feedback(str(row["jira_key"]))
        automated_items = self._collect_automated_review_feedback(row)
        operator_items = self._collect_operator_response_feedback(row)
        if not jira_items and not automated_items and not operator_items:
            feedback["items"].sort(key=lambda item: (item.get("timestamp", ""), item.get("id", "")))
            feedback["digest"] = digest_json(
                [
                    {
                        "id": item["id"],
                        "timestamp": item["timestamp"],
                        "body": item["body"],
                    }
                    for item in feedback["items"]
                ]
            )
            return feedback
        items = [*feedback["items"], *jira_items, *automated_items, *operator_items]
        items.sort(key=lambda item: (item.get("timestamp", ""), item.get("id", "")))
        feedback["items"] = items
        feedback["digest"] = digest_json(
            [
                {
                    "id": item["id"],
                    "timestamp": item["timestamp"],
                    "body": item["body"],
                }
                for item in items
            ]
        )
        return feedback

    def _collect_operator_response_feedback(self, row: Dict[str, object]) -> List[Dict[str, Any]]:
        jira_key = str(row["jira_key"] or "").strip()
        if not jira_key:
            return []
        items: List[Dict[str, Any]] = []
        latest_worker_run = self.state.get_latest_worker_run(jira_key)
        latest_worker_run_at = self._parse_any_timestamp(str(latest_worker_run["created_at"] or "")) if latest_worker_run is not None else None
        for action in self.state.list_operator_actions(limit=500):
            if str(action["action"] or "") != "reply_operator_suggestion":
                continue
            try:
                details = json.loads(str(action["details_json"] or "") or "{}")
            except json.JSONDecodeError:
                details = {}
            if str(details.get("subtask_key") or "").strip() != jira_key:
                continue
            action_timestamp = self._parse_any_timestamp(str(action["created_at"] or ""))
            if latest_worker_run_at is not None and action_timestamp is not None and latest_worker_run_at >= action_timestamp:
                continue
            response = str(details.get("response") or "").strip()
            if not response:
                continue
            title = str(details.get("suggestion_title") or "").strip()
            suggestion_details = str(details.get("suggestion_details") or "").strip()
            suggested_action = str(details.get("suggested_action") or "").strip()
            related_path = str(
                details.get("proposal_target_path")
                or details.get("related_path")
                or ""
            ).strip()
            source_type = str(details.get("source_type") or "").strip()
            origin_label = "Request Task List의 PR 대화 세션" if source_type == "pull_request" else "Suggestions 페이지"
            body_lines = [
                f"운영자가 {origin_label}에서 아래 지시를 남겼습니다.",
            ]
            if title:
                body_lines.append(f"원래 제안: {title}")
            if suggestion_details:
                body_lines.append(f"제안 맥락: {suggestion_details}")
            if suggested_action:
                body_lines.append(f"기존 권장 액션: {suggested_action}")
            context_path = str(details.get("context_path") or "").strip()
            if context_path:
                body_lines.append(f"대화 컨텍스트 파일: {context_path}")
            transcript_path = str(details.get("chat_transcript_path") or "").strip()
            if transcript_path:
                body_lines.append(f"대화 로그 파일: {transcript_path}")
            body_lines.extend(
                [
                    "",
                    "운영자 처리 지시:",
                    response,
                ]
            )
            items.append(
                {
                    "kind": "operator_response",
                    "id": f"operator_action:{action['id']}",
                    "author": str(action["actor"] or "").strip() or "operator",
                    "state": "",
                    "path": related_path,
                    "body": "\n".join(body_lines),
                    "timestamp": str(action["created_at"] or ""),
                }
            )
        return items

    def _collect_automated_review_feedback(self, row: Dict[str, object]) -> List[Dict[str, Any]]:
        pr_number = row["pr_number"]
        if not pr_number:
            return []
        pr = self.github.get_pull_request(int(pr_number))
        if pr.get("state") != "open" or pr.get("merged"):
            return []
        head_sha = str(((pr.get("head") or {}).get("sha")) or "").strip()
        if not head_sha:
            return []
        baseline = self._latest_github_feedback_baseline(int(pr_number))
        items: List[Dict[str, Any]] = []
        for notification in self.state.list_notifications_for_jira(str(row["jira_key"]), kind_prefix="pr_review_"):
            payload = json.loads(notification["payload_json"])
            if str(payload.get("head_sha") or "").strip() != head_sha:
                continue
            timestamp = str(notification["sent_at"] or "")
            if baseline and timestamp and timestamp <= baseline:
                continue
            review_payload = payload.get("review") or {}
            recommendation = str(review_payload.get("recommendation") or "").strip()
            if recommendation not in AUTOMATED_REWORK_RECOMMENDATIONS:
                continue
            reviewer_kind = str(notification["kind"] or "").replace("pr_review_", "")
            reviewer_label = "Codex" if reviewer_kind == "codex" else "Gemini" if reviewer_kind == "gemini" else reviewer_kind
            summary = str(review_payload.get("summary") or "").strip()
            concerns = [str(item).strip() for item in review_payload.get("concerns", []) if str(item).strip()]
            body_lines = [f"{reviewer_label} 자동 검토가 수정 후 재검토를 권장했습니다."]
            if summary:
                body_lines.append(f"요약: {summary}")
            if concerns:
                body_lines.append("우려 사항:")
                body_lines.extend(f"- {item}" for item in concerns)
            items.append(
                {
                    "kind": "automated_review",
                    "id": f"automated_review:{reviewer_kind}:{head_sha}",
                    "author": reviewer_label,
                    "state": recommendation,
                    "path": "",
                    "body": "\n".join(body_lines),
                    "timestamp": timestamp,
                }
            )
        return items

    def _latest_github_feedback_baseline(self, pr_number: int) -> str:
        timestamps: List[str] = []
        for comment in self.github.list_pull_request_issue_comments(pr_number):
            body = str(comment.get("body") or "").strip()
            if not self._is_rework_completion_marker(body):
                continue
            timestamp = str(comment.get("updated_at") or comment.get("created_at") or "")
            if timestamp:
                timestamps.append(timestamp)
        return max(timestamps) if timestamps else ""

    def _collect_jira_review_feedback(self, jira_key: str) -> List[Dict[str, Any]]:
        comments = self.jira.list_issue_comments(jira_key)
        baseline = self._latest_jira_feedback_baseline(comments)
        items: List[Dict[str, Any]] = []
        for comment in comments:
            body = str(comment.get("body") or "").strip()
            if not body:
                continue
            if self._is_rework_completion_marker(body) or self._is_automated_jira_comment(body):
                continue
            timestamp = str(comment.get("updated_at") or comment.get("created_at") or "")
            if baseline and timestamp and timestamp <= baseline:
                continue
            items.append(
                {
                    "kind": "jira_comment",
                    "id": f"jira_comment:{comment.get('id')}",
                    "author": str(comment.get("author") or "").strip(),
                    "state": "",
                    "path": "",
                    "body": body,
                    "timestamp": timestamp,
                }
            )
        return items

    def _latest_jira_feedback_baseline(self, comments: List[Dict[str, Any]]) -> str:
        completion_timestamps: List[str] = []
        pr_created_timestamps: List[str] = []
        for comment in comments:
            body = str(comment.get("body") or "").strip()
            timestamp = str(comment.get("updated_at") or comment.get("created_at") or "")
            if not timestamp:
                continue
            if self._is_rework_completion_marker(body):
                completion_timestamps.append(timestamp)
            elif body.startswith("PR created:"):
                pr_created_timestamps.append(timestamp)
        if completion_timestamps:
            return max(completion_timestamps)
        if pr_created_timestamps:
            return max(pr_created_timestamps)
        return ""

    def _is_rework_completion_marker(self, body: str) -> bool:
        return body.strip().startswith(REWORK_COMPLETED_MARKER)

    def _is_automated_jira_comment(self, body: str) -> bool:
        stripped = body.strip()
        return any(stripped.startswith(prefix) for prefix in JIRA_AUTOMATED_COMMENT_PREFIXES)

    def _format_review_feedback_for_worker(self, feedback: Dict[str, Any]) -> str:
        payload = {
            "pr_url": feedback["url"],
            "feedback_items": [
                {
                    "kind": item["kind"],
                    "author": item["author"],
                    "state": item.get("state", ""),
                    "path": item.get("path", ""),
                    "timestamp": item.get("timestamp", ""),
                    "body": item["body"],
                }
                for item in feedback["items"]
            ],
        }
        lines = [
            f"PR: {feedback['url']}",
            "아래 구조화된 리뷰 피드백 JSON을 반영하십시오.",
            "각 항목의 body는 축약하지 말고 끝까지 읽은 뒤, 실제로 수정이 필요한 문제부터 해결하십시오.",
            json.dumps(payload, ensure_ascii=False, indent=2),
        ]
        return "\n".join(lines)

    def _feedback_has_merge_conflict(self, feedback: Optional[Dict[str, Any]]) -> bool:
        if feedback is None:
            return False
        for item in feedback.get("items", []):
            kind = str(item.get("kind") or "").strip()
            state = str(item.get("state") or "").strip().lower()
            if kind == "merge_conflict" or state == "conflict":
                return True
        return False

    def _with_merge_conflict_repair_guidance(
        self,
        review_feedback: str,
        *,
        base_branch: str,
        branch_name: str,
        pre_existing_branch_changes: List[str],
    ) -> str:
        changed_files = "\n".join(f"- {path}" for path in pre_existing_branch_changes[:40])
        if not changed_files:
            changed_files = "- 기존 PR 변경 파일 목록을 가져오지 못했습니다. Git diff로 직접 확인하십시오."
        guidance = "\n".join(
            [
                "PR Merge Conflict Repair:",
                "이번 재작업의 1순위 목표는 PR이 기본 브랜치에 병합 가능하도록 충돌을 해결하는 것입니다.",
                "merge conflict 해결은 이번 작업 범위 안에 포함됩니다. 'out of scope'로 보고하지 마십시오.",
                f"대상 브랜치: {branch_name}",
                f"기본 브랜치: {self.config.push_remote}/{base_branch}",
                "필수 처리 순서:",
                f"1. `git fetch {self.config.push_remote}`로 최신 기본 브랜치를 가져오십시오.",
                f"2. 현재 PR 브랜치에 `{self.config.push_remote}/{base_branch}`를 merge 또는 rebase로 반영하십시오.",
                "3. 충돌 파일을 해결하고 충돌 마커(`<<<<<<<`, `=======`, `>>>>>>>`)가 남지 않았는지 확인하십시오.",
                "4. 기존 PR의 의도를 유지하면서 최신 기본 브랜치와 양립하도록 최소 변경만 남기십시오.",
                "5. 완료 보고 전 `git merge-base --is-ancestor "
                f"{self.config.push_remote}/{base_branch} HEAD`가 통과하는 상태여야 합니다.",
                "기존 PR에서 이미 변경된 파일:",
                changed_files,
            ]
        )
        if not review_feedback.strip():
            return guidance
        return guidance + "\n\n" + review_feedback

    def _expand_allowed_paths_for_merge_conflict_rework(
        self,
        subtask: SubtaskPlan,
        pre_existing_branch_changes: List[str],
    ) -> SubtaskPlan:
        allowed_paths = list(dict.fromkeys(path.strip() for path in subtask.allowed_paths if path.strip()))
        for changed_path in pre_existing_branch_changes:
            normalized = str(changed_path or "").strip().strip("/")
            if not normalized:
                continue
            allowed_paths.append(normalized)
            parent = Path(normalized).parent.as_posix()
            if parent and parent != ".":
                allowed_paths.append(parent)
        return replace(subtask, allowed_paths=list(dict.fromkeys(allowed_paths)))

    def _subtask_for_worker_run(
        self,
        subtask: SubtaskPlan,
        feedback: Optional[Dict[str, Any]],
    ) -> SubtaskPlan:
        def finalize(candidate: SubtaskPlan) -> SubtaskPlan:
            return self._with_project_direction_allowed_path(candidate)

        adjusted = self._normalize_subtask_plan(self._expand_allowed_path_zones(subtask))
        adjusted = self._normalize_subtask_plan(self._expand_allowed_paths_for_scaffold_tasks(adjusted))
        if feedback is None:
            return finalize(adjusted)
        if self._is_document_cleanup_rework(subtask, feedback):
            guidance = (
                "재작업 지시: 이번 피드백은 기존 대표 분석 문서를 유지하면서 같은 디렉터리에 생성된 시안별 보조 문서를 정리하거나 삭제하는 작업입니다. "
                "기존 대표 문서는 최신 선택 시안 기준의 인덱스/요약 문서로 유지하고, 같은 디렉터리 안의 불필요한 보조 문서는 제거해도 됩니다."
            )
            acceptance = [
                "리뷰 피드백에서 정리 대상으로 판단된 시안별 보조 문서가 저장소에서 제거되었다.",
            ]
            return finalize(
                replace(
                    subtask,
                    description=f"{subtask.description}\n\n{guidance}",
                    allowed_paths=self._expanded_allowed_paths_for_document_rework(subtask),
                    acceptance_criteria=acceptance,
                )
            )
        if self._should_expand_allowed_paths_for_document_rework(subtask, feedback):
            normalized = self._normalized_feedback_text(feedback)
            guidance = (
                "재작업 지시: 이번 피드백은 기존 대표 분석 문서를 유지하면서 같은 디렉터리에 시안별 보조 문서를 나누어 작성하는 작업입니다. "
                "기존 대표 문서는 인덱스/요약 문서로 갱신하고, 필요한 추가 문서는 현재 허용된 문서와 같은 디렉터리 안에서만 생성하십시오."
            )
            return finalize(
                replace(
                    subtask,
                    description=f"{subtask.description}\n\n{guidance}",
                    allowed_paths=self._expanded_allowed_paths_for_document_rework(subtask),
                )
            )
        if self._is_image_selection_only_rework(subtask, feedback):
            guidance = (
                "재작업 지시: 이번 피드백은 기존 이미지 세트에서 일부 이미지를 선택하고 나머지를 정리하는 작업입니다. "
                "새 PNG를 생성하지 말고, 유지 대상으로 지정된 기존 자산만 남기고 나머지 이미지와 sidecar 파일을 저장소에서 정리하십시오."
            )
            acceptance = [
                "리뷰 피드백에서 제거 대상으로 지정된 이미지와 관련 sidecar가 저장소에서 정리되었다.",
            ]
            return finalize(
                replace(
                    subtask,
                    description=f"{subtask.description}\n\n{guidance}",
                    acceptance_criteria=acceptance,
                    execution_mode="claude_code",
                )
            )
        if not self._should_route_image_rework_to_claude(adjusted, feedback):
            return finalize(adjusted)
        guidance = (
            "재작업 지시: 이번 피드백은 기존 이미지 자산 자체보다 메타데이터, 참조 경로, 문서화, "
            "설명 정합성 수정이 핵심입니다. 가능하면 기존 PNG 자산은 재생성하지 말고 관련 저장소 파일만 수정해 해결하십시오."
        )
        acceptance = [
            "리뷰 피드백에서 지적한 메타데이터, 참조 경로, 문서 정합성 문제가 수정되었다.",
            "수정 근거가 관련 저장소 파일 변경으로 확인된다.",
        ]
        return finalize(
            replace(
                adjusted,
                description=f"{subtask.description}\n\n{guidance}",
                acceptance_criteria=acceptance,
                execution_mode="claude_code",
            )
        )

    def _with_project_direction_allowed_path(self, subtask: SubtaskPlan) -> SubtaskPlan:
        allowed_paths = list(dict.fromkeys(path.strip() for path in subtask.allowed_paths if path.strip()))
        if not allowed_paths:
            return replace(subtask, allowed_paths=[])
        if PROJECT_DIRECTION_PATH not in allowed_paths:
            allowed_paths.append(PROJECT_DIRECTION_PATH)
        return replace(subtask, allowed_paths=allowed_paths)

    def _normalize_verification_test_commands(self, subtask: SubtaskPlan, worktree_path: Path) -> List[str]:
        return self._adapter_strategy_bundle().verification.normalize_test_commands(
            subtask,
            worktree_path,
            package_script_value=self._package_script_value,
            package_script_exists=self._package_script_exists,
        )

    def _normalize_verification_test_command(self, command: str, worktree_path: Path) -> str:
        stripped = command.strip()
        lowered = stripped.lower()
        if lowered == "npm run lint":
            lint_script = self._package_script_value(worktree_path, "lint")
            if lint_script and lint_script.strip().lower() == "next lint":
                return "./node_modules/.bin/eslint src/"
        package_check_equivalents = {
            "npm run format": "npm run format:check",
            "pnpm format": "pnpm format:check",
            "yarn format": "yarn format:check",
            "bun run format": "bun run format:check",
        }
        replacement = package_check_equivalents.get(lowered)
        if replacement and self._package_script_exists(worktree_path, "format:check"):
            return replacement
        if "prettier" in lowered and "--write" in lowered:
            return re.sub(r"--write\\b", "--check", stripped, flags=re.IGNORECASE)
        return command

    def _package_script_exists(self, worktree_path: Path, script_name: str) -> bool:
        return self._package_script_value(worktree_path, script_name) is not None

    def _package_script_value(self, worktree_path: Path, script_name: str) -> Optional[str]:
        manifests: List[Path] = []
        root_manifest = worktree_path / "package.json"
        if root_manifest.is_file():
            manifests.append(root_manifest)
        manifests.extend(package_dir / "package.json" for package_dir in self._frontend_package_dirs(worktree_path))
        seen: set[Path] = set()
        for manifest_path in manifests:
            if manifest_path in seen or not manifest_path.is_file():
                continue
            seen.add(manifest_path)
            try:
                payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            scripts = payload.get("scripts")
            if isinstance(scripts, dict) and isinstance(scripts.get(script_name), str):
                return str(scripts.get(script_name))
        return None

    def _normalize_test_results_for_setup_tasks(
        self,
        subtask: SubtaskPlan,
        reported_changed_files: List[str],
        worktree_path: Path,
        test_results: List[Any],
    ) -> List[Any]:
        if not self._is_tooling_setup_subtask(subtask):
            return test_results
        normalized: List[Any] = []
        for item in test_results:
            if self._should_tolerate_preexisting_lint_failure(item, reported_changed_files, worktree_path):
                note = "[normalized] 기존 코드 경고만 감지되어 설정 검증은 통과한 것으로 처리했습니다."
                stdout = "\n".join(part for part in [item.stdout.strip(), note] if part).strip()
                normalized.append(
                    replace(
                        item,
                        exit_code=0,
                        stdout=stdout,
                    )
                )
                continue
            normalized.append(item)
        return normalized

    def _is_tooling_setup_subtask(self, subtask: SubtaskPlan) -> bool:
        return bool(self._task_policy_for_subtask(subtask).is_tooling_setup)

    def _should_tolerate_preexisting_lint_failure(
        self,
        test_result: Any,
        reported_changed_files: List[str],
        worktree_path: Path,
    ) -> bool:
        if int(getattr(test_result, "exit_code", 0) or 0) == 0:
            return False
        command = str(getattr(test_result, "command", "") or "").lower()
        if "lint" not in command and "eslint" not in command:
            return False
        combined = "\n".join(
            [
                str(getattr(test_result, "stdout", "") or ""),
                str(getattr(test_result, "stderr", "") or ""),
            ]
        )
        lowered = combined.lower()
        if "warning" not in lowered and "error" not in lowered:
            return False
        if any(
            marker in lowered
            for marker in (
                "invalid project directory",
                "command not found",
                "no such file or directory",
                "failed to load",
                "cannot find module",
                "parsing error",
                "configuration for rule",
                "eslint couldn't find",
            )
        ):
            return False
        referenced_paths = self._extract_reported_paths_from_lint_output(combined, worktree_path)
        if not referenced_paths:
            return False
        changed_set = {path.strip() for path in reported_changed_files if path.strip()}
        return not any(path in changed_set for path in referenced_paths)

    def _extract_reported_paths_from_lint_output(self, output: str, worktree_path: Path) -> List[str]:
        pattern = re.compile(r"([A-Za-z0-9_./:@+-]+\.(?:tsx?|jsx?|mjs|cjs|css))")
        normalized: List[str] = []
        seen: set[str] = set()
        worktree_prefix = str(worktree_path.resolve()) + os.sep
        for match in pattern.findall(output):
            candidate = match.strip()
            if not candidate:
                continue
            if candidate.startswith(worktree_prefix):
                candidate = candidate[len(worktree_prefix) :]
            candidate = candidate.lstrip("./")
            if "/" not in candidate:
                continue
            if candidate in seen:
                continue
            seen.add(candidate)
            normalized.append(candidate)
        return normalized

    def _expand_allowed_paths_for_scaffold_tasks(self, subtask: SubtaskPlan) -> SubtaskPlan:
        policy = self._task_policy_for_subtask(subtask)
        return self._adapter_strategy_bundle().path.expand_scaffold_allowed_paths(subtask, policy)

    def _expand_allowed_path_zones(self, subtask: SubtaskPlan) -> SubtaskPlan:
        policy = self._task_policy_for_subtask(subtask)
        return self._adapter_strategy_bundle().path.expand_allowed_path_zones(subtask, policy)

    def _expand_allowed_paths_for_runtime_package_dirs(self, subtask: SubtaskPlan, worktree_path: Path) -> SubtaskPlan:
        package_dirs = self._frontend_package_dirs(worktree_path)
        return self._adapter_strategy_bundle().path.expand_runtime_package_dirs(
            subtask,
            worktree_path,
            self._task_policy_for_subtask(subtask),
            package_dirs,
        )

    def _sanitize_frontend_generated_artifacts(self, subtask: SubtaskPlan, worktree_path: Path) -> None:
        self._adapter_strategy_bundle().path.sanitize_generated_artifacts(
            subtask,
            worktree_path,
            self._task_policy_for_subtask(subtask),
        )

    def _frontend_package_dirs(self, worktree_path: Path) -> List[Path]:
        return self._adapter_strategy_bundle().path.frontend_package_dirs(worktree_path)

    def _should_sanitize_frontend_artifacts(self, subtask: SubtaskPlan, package_dirs: List[Path]) -> bool:
        return self._adapter_strategy_bundle().path.should_sanitize_generated_artifacts(
            subtask,
            self._task_policy_for_subtask(subtask),
            package_dirs,
        )

    def _capture_missing_frontend_pr_screenshots(self) -> int:
        captured = 0
        rows = self.state.list_subtasks_by_status([self.config.jira_subtask_pr_opened_status])
        for row in rows:
            if self._row_is_blocked(row):
                continue
            if not int(row["pr_number"] or 0):
                continue
            policy = self._task_policy_for_row(row)
            if not policy.supports_visual_preview:
                continue
            latest_run = self.state.get_latest_worker_run(str(row["jira_key"]))
            if latest_run is None:
                continue
            artifacts_dir = self._artifacts_dir_for_worker_run(latest_run)
            if artifacts_dir is None:
                continue
            if (artifacts_dir / FRONTEND_PREVIEW_DESKTOP_NAME).exists() or (artifacts_dir / FRONTEND_PREVIEW_MOBILE_NAME).exists():
                continue
            subtask = self._subtask_from_row(row)
            screenshot_count = self._capture_frontend_preview_screenshots(
                str(row["jira_key"]),
                subtask,
                Path(str(row["worktree_path"])),
                artifacts_dir,
                ensure_dependencies=True,
            )
            if screenshot_count:
                captured += screenshot_count
        if captured:
            self._log_event(
                "frontend_preview_backfill",
                "completed",
                "열린 프런트엔드 PR의 누락된 미리보기 스크린샷을 생성했습니다.",
                details={"captured": captured},
            )
        return captured

    def _artifacts_dir_for_worker_run(self, latest_run: Any) -> Optional[Path]:
        def read_value(key: str) -> str:
            if isinstance(latest_run, dict):
                return str(latest_run.get(key) or "").strip()
            try:
                return str(latest_run[key] or "").strip()
            except (KeyError, IndexError, TypeError):
                return ""

        for key in ("transcript_path", "stdout_path", "stderr_path", "diff_path"):
            raw = read_value(key)
            if not raw:
                continue
            path = Path(raw)
            if path.exists():
                return path.parent
        return None

    def _subtask_from_row(self, row: Dict[str, object]) -> SubtaskPlan:
        base_description, metadata = self._decode_subtask_storage(str(row["description"]))
        execution_mode = str(metadata.get("execution_mode") or self._infer_execution_mode(str(row["description"])))
        task_profile = self._resolve_task_profile(
            metadata.get("task_profile"),
            title=str(row["title"]),
            description=base_description,
            allowed_paths=json.loads(row["allowed_paths_json"]),
            test_commands=json.loads(row["tests_json"]),
            execution_mode=execution_mode,
        )
        subtask = SubtaskPlan(
            title=str(row["title"]),
            description=base_description,
            acceptance_criteria=json.loads(row["acceptance_json"]),
            task_profile=task_profile,
            task_profile_version=int(metadata.get("task_profile_version") or DEFAULT_TASK_PROFILE_VERSION),
            deliverable_type=str(metadata.get("deliverable_type") or default_deliverable_type_for(task_profile)),
            task_scope=TaskScope.from_dict(metadata.get("task_scope") or {}),
            allowed_paths=json.loads(row["allowed_paths_json"]),
            test_commands=json.loads(row["tests_json"]),
            dependencies=json.loads(row["dependencies_json"]),
            dependency_completion_mode=str(metadata.get("dependency_completion_mode") or "review"),
            execution_mode=execution_mode,
            image_prompt=str(metadata.get("image_prompt") or self._extract_markdown_field(str(row["description"]), "Image Prompt") or "") or None,
            image_output_path=str(metadata.get("image_output_path") or self._extract_markdown_field(str(row["description"]), "Image Output Path") or "") or None,
            image_size=str(metadata.get("image_size") or self._extract_markdown_field(str(row["description"]), "Image Size") or "auto"),
            image_quality=str(metadata.get("image_quality") or self._extract_markdown_field(str(row["description"]), "Image Quality") or "auto"),
            image_background=str(metadata.get("image_background") or self._extract_markdown_field(str(row["description"]), "Image Background") or "auto"),
            image_output_format=str(metadata.get("image_output_format") or self._extract_markdown_field(str(row["description"]), "Image Output Format") or "png"),
        )
        return self._normalize_subtask_plan(subtask)

    def _capture_frontend_preview_screenshots(
        self,
        subtask_key: str,
        subtask: SubtaskPlan,
        worktree_path: Path,
        artifacts_dir: Path,
        *,
        ensure_dependencies: bool,
    ) -> int:
        policy = self._task_policy_for_subtask(subtask)
        package_dirs = self._frontend_package_dirs(worktree_path)
        if not package_dirs or not self._should_sanitize_frontend_artifacts(subtask, package_dirs):
            return 0
        env = build_execution_env()
        try:
            captured = self._adapter_strategy_bundle().preview.capture_screenshots(
                subtask_key=subtask_key,
                subtask=subtask,
                worktree_path=worktree_path,
                artifacts_dir=artifacts_dir,
                ensure_dependencies=ensure_dependencies,
                policy=policy,
                package_dirs=package_dirs,
                env=env,
                log_event=self._log_frontend_preview_event,
                reserve_local_port=self._reserve_local_port,
                wait_for_preview_ready=self._wait_for_preview_ready,
                stop_preview_process=self._stop_preview_process,
                playwright_screenshot=self._playwright_screenshot,
            )
            return captured
        finally:
            if ensure_dependencies:
                self._sanitize_frontend_generated_artifacts(subtask, worktree_path)

    def _log_frontend_preview_event(
        self,
        stage: str,
        status: str,
        message: str,
        *,
        parent_key: str = "",
        subtask_key: str = "",
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._log_event(stage, status, message, parent_key=parent_key, subtask_key=subtask_key, details=details)
        if stage != "frontend_preview_capture":
            return
        detail_payload = details or {}
        payload = {
            "subtask_key": subtask_key,
            "message": message,
            "package_dir": str(detail_payload.get("package_dir") or ""),
        }
        if status == "completed":
            payload["captured"] = int(detail_payload.get("captured") or 0)
            self._record_run_activity("preview_captures", payload)
        elif status == "failed":
            payload["error"] = self._short_text(str(detail_payload.get("error") or message), 140)
            self._record_run_activity("preview_failures", payload)

    def _reserve_local_port(self) -> int:
        return reserve_local_port()

    def _wait_for_preview_ready(self, url: str, process: subprocess.Popen[str], timeout_seconds: int) -> bool:
        return wait_for_preview_ready(url, process, timeout_seconds)

    def _playwright_screenshot(
        self,
        url: str,
        output_path: Path,
        env: Dict[str, str],
        *,
        device: Optional[str],
        viewport: Optional[str],
    ) -> int:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        command = [
            "npx",
            "playwright",
            "screenshot",
            "--browser",
            "chromium",
            "--channel",
            "chrome",
            "--full-page",
            "--timeout",
            "30000",
            "--wait-for-timeout",
            "1500",
        ]
        if device:
            command.extend(["--device", device])
        if viewport:
            command.extend(["--viewport-size", viewport])
        command.extend([url, str(output_path)])
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                env=env,
                timeout=90,
            )
        except subprocess.TimeoutExpired:
            return 0
        return 1 if result.returncode == 0 and output_path.exists() else 0

    def _stop_preview_process(self, process: subprocess.Popen[str]) -> None:
        stop_preview_process(process)

    def _should_route_image_rework_to_claude(
        self,
        subtask: SubtaskPlan,
        feedback: Dict[str, Any],
    ) -> bool:
        if subtask.execution_mode != "codex_imagegen":
            return False
        normalized = self._normalized_feedback_text(feedback)
        if not normalized:
            return False
        if self._is_image_selection_only_rework(subtask, feedback):
            return True
        has_file_only_hint = any(term.lower() in normalized for term in IMAGE_REWORK_FILE_ONLY_HINTS)
        has_regenerate_hint = any(term.lower() in normalized for term in IMAGE_REWORK_REGENERATE_HINTS)
        return has_file_only_hint and not has_regenerate_hint

    def _should_expand_allowed_paths_for_document_rework(
        self,
        subtask: SubtaskPlan,
        feedback: Dict[str, Any],
    ) -> bool:
        if subtask.execution_mode != "claude_code":
            return False
        normalized = self._normalized_feedback_text(feedback)
        if not normalized:
            return False
        if not self._is_document_directory_rework(normalized):
            return False
        allowed_paths = [path.strip() for path in subtask.allowed_paths if path.strip()]
        if not allowed_paths:
            return False
        markdown_paths = [Path(path) for path in allowed_paths if Path(path).suffix.lower() == ".md"]
        if len(markdown_paths) != len(allowed_paths):
            return False
        parent_dirs = {str(path.parent).rstrip("/") for path in markdown_paths}
        return len(parent_dirs) == 1 and next(iter(parent_dirs), "") not in allowed_paths

    def _is_document_cleanup_rework(
        self,
        subtask: SubtaskPlan,
        feedback: Dict[str, Any],
    ) -> bool:
        if subtask.execution_mode != "claude_code":
            return False
        normalized = self._normalized_feedback_text(feedback)
        if not normalized:
            return False
        if not any(term.lower() in normalized for term in DOCUMENT_CLEANUP_REWORK_HINTS):
            return False
        allowed_paths = [path.strip() for path in subtask.allowed_paths if path.strip()]
        if not allowed_paths:
            return False
        markdown_paths = [Path(path) for path in allowed_paths if Path(path).suffix.lower() == ".md"]
        if len(markdown_paths) != len(allowed_paths):
            return False
        parent_dirs = {str(path.parent).rstrip("/") for path in markdown_paths}
        return len(parent_dirs) == 1 and next(iter(parent_dirs), "") not in allowed_paths

    def _is_document_directory_rework(self, normalized_feedback: str) -> bool:
        if any(term.lower() in normalized_feedback for term in DOCUMENT_SPLIT_REWORK_HINTS):
            return True
        return any(term.lower() in normalized_feedback for term in DOCUMENT_CLEANUP_REWORK_HINTS)

    def _expanded_allowed_paths_for_document_rework(self, subtask: SubtaskPlan) -> List[str]:
        expanded = list(dict.fromkeys(path.strip() for path in subtask.allowed_paths if path.strip()))
        parent_dirs: List[str] = []
        for path in expanded:
            candidate = Path(path)
            if candidate.suffix.lower() != ".md":
                continue
            parent_dir = str(candidate.parent).rstrip("/")
            if not parent_dir or parent_dir == ".":
                continue
            if parent_dir not in expanded and parent_dir not in parent_dirs:
                parent_dirs.append(parent_dir)
        return expanded + parent_dirs

    def _is_image_selection_only_rework(
        self,
        subtask: SubtaskPlan,
        feedback: Dict[str, Any],
    ) -> bool:
        if subtask.execution_mode != "codex_imagegen":
            return False
        normalized = self._normalized_feedback_text(feedback)
        if not normalized:
            return False
        has_selection_hint = any(term.lower() in normalized for term in IMAGE_REWORK_SELECTION_ONLY_HINTS)
        has_regenerate_hint = any(term.lower() in normalized for term in IMAGE_REWORK_REGENERATE_HINTS)
        return has_selection_hint and not has_regenerate_hint

    def _normalized_feedback_text(self, feedback: Dict[str, Any]) -> str:
        bodies = "\n".join(str(item.get("body") or "") for item in feedback.get("items", []))
        return bodies.lower().strip()

    def _feedback_lines(self, feedback: Dict[str, Any], limit: int) -> List[str]:
        lines: List[str] = []
        for item in feedback["items"][:limit]:
            source = item["kind"]
            author = item["author"]
            path = f" @ {item['path']}" if item.get("path") else ""
            state = f" [{item['state']}]" if item.get("state") else ""
            body = self._short_text(item["body"], 180)
            lines.append(f"- {source}{state} / {author}{path}: {body}")
        remaining = len(feedback["items"]) - min(len(feedback["items"]), limit)
        if remaining > 0:
            lines.append(f"- 외 {remaining}건의 피드백이 더 있습니다.")
        return lines

    def _latest_feedback_summary(self, feedback: Dict[str, Any]) -> str:
        if not feedback["items"]:
            return ""
        return " / ".join(item["body"] for item in feedback["items"][:2])

    def _worker_summary(self, subtask_key: str) -> str:
        row = self.state.get_latest_worker_run(subtask_key)
        if row is None:
            return ""
        transcript_path = row["transcript_path"]
        if not transcript_path:
            return ""
        path = Path(str(transcript_path))
        if not path.exists() or not path.is_file():
            return ""
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return ""
        if not isinstance(payload, dict):
            return ""
        summary = payload.get("summary", "")
        return str(summary).strip() if summary else ""

    def _ticket_and_subtask_for_row(self, row: Dict[str, object]) -> Tuple[TicketEnvelope, SubtaskPlan]:
        parent_key = str(row["parent_jira_key"])
        ticket = self.jira.fetch_ticket(parent_key)
        base_description, metadata = self._decode_subtask_storage(str(row["description"]))
        execution_mode = str(metadata.get("execution_mode") or self._infer_execution_mode(str(row["description"])))
        task_profile = self._resolve_task_profile(
            metadata.get("task_profile"),
            title=str(row["title"]),
            description=base_description,
            allowed_paths=json.loads(row["allowed_paths_json"]),
            test_commands=json.loads(row["tests_json"]),
            execution_mode=execution_mode,
        )
        subtask = SubtaskPlan(
            title=str(row["title"]),
            description=base_description,
            acceptance_criteria=json.loads(row["acceptance_json"]),
            task_profile=task_profile,
            task_profile_version=int(metadata.get("task_profile_version") or DEFAULT_TASK_PROFILE_VERSION),
            deliverable_type=str(metadata.get("deliverable_type") or default_deliverable_type_for(task_profile)),
            allowed_paths=json.loads(row["allowed_paths_json"]),
            test_commands=json.loads(row["tests_json"]),
            dependencies=json.loads(row["dependencies_json"]),
            dependency_completion_mode=str(metadata.get("dependency_completion_mode") or "review"),
            execution_mode=execution_mode,
            image_prompt=str(metadata.get("image_prompt") or self._extract_markdown_field(str(row["description"]), "Image Prompt") or "") or None,
            image_output_path=str(metadata.get("image_output_path") or self._extract_markdown_field(str(row["description"]), "Image Output Path") or "") or None,
            image_size=str(metadata.get("image_size") or self._extract_markdown_field(str(row["description"]), "Image Size") or "auto"),
            image_quality=str(metadata.get("image_quality") or self._extract_markdown_field(str(row["description"]), "Image Quality") or "auto"),
            image_background=str(metadata.get("image_background") or self._extract_markdown_field(str(row["description"]), "Image Background") or "auto"),
            image_output_format=str(metadata.get("image_output_format") or self._extract_markdown_field(str(row["description"]), "Image Output Format") or "png"),
        )
        normalized = self._normalize_subtask_plan(subtask)
        if normalized.task_scope.is_empty():
            normalized = replace(
                normalized,
                task_scope=self._task_scope_from_row(row),
            )
        return ticket, normalized

    def _encode_subtask_storage(self, subtask: SubtaskPlan) -> str:
        metadata = {
            "task_profile": subtask.task_profile,
            "task_profile_version": subtask.task_profile_version,
            "deliverable_type": subtask.deliverable_type,
            "task_scope": subtask.task_scope.to_dict(),
            "dependency_completion_mode": subtask.dependency_completion_mode,
            "execution_mode": subtask.execution_mode,
            "image_prompt": subtask.image_prompt,
            "image_output_path": subtask.image_output_path,
            "image_size": subtask.image_size,
            "image_quality": subtask.image_quality,
            "image_background": subtask.image_background,
            "image_output_format": subtask.image_output_format,
        }
        if (
            subtask.task_profile == "code_change"
            and int(subtask.task_profile_version or DEFAULT_TASK_PROFILE_VERSION) == DEFAULT_TASK_PROFILE_VERSION
            and (subtask.deliverable_type or default_deliverable_type_for(subtask.task_profile))
            == default_deliverable_type_for(subtask.task_profile)
            and subtask.execution_mode == "claude_code"
            and subtask.dependency_completion_mode == "review"
            and subtask.task_scope.is_empty()
            and not any(metadata[key] for key in ("image_prompt", "image_output_path"))
        ):
            return subtask.description
        return (
            subtask.description.rstrip()
            + "\n\nCodex Subtask Metadata:\n```json\n"
            + json.dumps(metadata, ensure_ascii=False, indent=2)
            + "\n```"
        )

    def _decode_subtask_storage(self, text: str) -> Tuple[str, Dict[str, Any]]:
        match = re.search(
            r"(?s)^(.*?)(?:\n\s*Codex Subtask Metadata:\s*```json\s*(\{.*?\})\s*```\s*)$",
            text.strip(),
        )
        if not match:
            return text.strip(), {}
        description = match.group(1).strip()
        raw_metadata = match.group(2).strip()
        try:
            metadata = json.loads(raw_metadata)
        except json.JSONDecodeError:
            return description, {}
        return description, metadata if isinstance(metadata, dict) else {}

    def _infer_execution_mode(self, description: str) -> str:
        match = self._extract_markdown_field(description, "Execution Mode")
        if match in {"claude_code", "codex_imagegen"}:
            return match
        if match == "openai_image":
            return "codex_imagegen"
        return "claude_code"

    def _resolve_task_profile(
        self,
        stored_task_profile: Any,
        *,
        title: str,
        description: str,
        allowed_paths: List[str],
        test_commands: List[str],
        execution_mode: str,
    ) -> str:
        inferred = infer_task_profile(
            execution_mode=execution_mode,
            allowed_paths=allowed_paths,
            test_commands=test_commands,
            title=title,
            description=description,
        )
        candidate = str(stored_task_profile or "").strip()
        if not candidate or candidate == DEFAULT_TASK_PROFILE:
            return normalize_task_profile(inferred)
        return normalize_task_profile(candidate, inferred)

    def _extract_markdown_field(self, text: str, label: str) -> str:
        pattern = rf"(?mi)^{re.escape(label)}:\s*(.+?)\s*$"
        match = re.search(pattern, text)
        return match.group(1).strip() if match else ""

    def _pull_request_context(self, row: Dict[str, object], pr: Dict[str, Any]) -> Dict[str, Any]:
        latest_run = self.state.get_latest_worker_run(str(row["jira_key"]))
        validation_summary: List[str] = []
        changed_files: List[str] = []
        if latest_run is not None:
            try:
                changed_files = json.loads(latest_run["changed_files_json"] or "[]")
            except (TypeError, json.JSONDecodeError):
                changed_files = []
            try:
                tests = json.loads(latest_run["tests_json"] or "[]")
            except (TypeError, json.JSONDecodeError):
                tests = []
            validation_summary = [
                f"{item.get('command', '')}: exit {item.get('exit_code', '')}"
                for item in tests
                if isinstance(item, dict)
            ]
        pr_body = str(pr.get("body") or "")
        implementation_summary = self._extract_markdown_section(pr_body, "## Implementation")
        risks_summary = self._extract_markdown_section(pr_body, "## Risks / Open Questions")
        return {
            "number": pr.get("number"),
            "url": pr.get("html_url") or pr.get("url", ""),
            "title": pr.get("title", ""),
            "state": pr.get("state", ""),
            "head_sha": ((pr.get("head") or {}).get("sha") or ""),
            "head_ref": ((pr.get("head") or {}).get("ref") or ""),
            "base_ref": ((pr.get("base") or {}).get("ref") or ""),
            "changed_files": changed_files[:12],
            "implementation_summary": self._short_text(implementation_summary, 400),
            "risks_open_questions": self._short_text(risks_summary, 320),
            "worker_summary": self._short_text(self._worker_summary(str(row["jira_key"])), 320),
            "validation_summary": validation_summary[:8],
        }

    def _pull_request_diff_snapshot(self, pr_number: int) -> str:
        try:
            files = self.github.list_pull_request_files(pr_number)
        except IntegrationError:
            return ""
        if not files:
            return ""
        lines: List[str] = []
        for item in files[:12]:
            filename = str(item.get("filename") or "")
            status = str(item.get("status") or "")
            additions = int(item.get("additions") or 0)
            deletions = int(item.get("deletions") or 0)
            lines.append(f"{status} {filename} (+{additions}/-{deletions})")
            patch = str(item.get("patch") or "").strip()
            if patch:
                lines.append(self._truncate_block(patch, 700))
            else:
                lines.append("[patch omitted by GitHub]")
            lines.append("")
        remaining = len(files) - min(len(files), 12)
        if remaining > 0:
            lines.append(f"... {remaining} more changed files omitted ...")
        snapshot = "\n".join(lines).strip()
        return self._truncate_block(snapshot, 4000)

    def _generate_pr_review(
        self,
        reviewer: str,
        ticket: TicketEnvelope,
        subtask_key: str,
        subtask: SubtaskPlan,
        pr_context: Dict[str, Any],
        diff_snapshot: str,
    ) -> PullRequestReview:
        if reviewer == "codex":
            reference_root = self._reference_source_root(ticket.base_branch)
            reference_context = self._reference_guidance_context(ticket.base_branch, reference_root)
            review, _ = self.planner.review_pull_request(
                ticket,
                subtask_key,
                subtask,
                pr_context,
                diff_snapshot,
                reference_root,
                project_context=reference_context,
            )
            return self._normalize_review_language(review)
        reference_root = self._reference_source_root(ticket.base_branch)
        reference_context = self._reference_guidance_context(ticket.base_branch, reference_root)
        review = self.gemini.review_pull_request(
            ticket,
            subtask_key,
            subtask,
            pr_context,
            diff_snapshot,
            project_context=reference_context,
        )
        return self._normalize_review_language(review)

    def _normalize_review_language(self, review: PullRequestReview) -> PullRequestReview:
        if not self._review_needs_korean_normalization(review):
            return review
        if self._provider_in_cooldown("codex"):
            return review
        try:
            normalized, _ = self.planner.normalize_pull_request_review_korean(review, self.config.repo_root)
            return normalized
        except (CommandError, ValidationError):
            return review

    def _review_needs_korean_normalization(self, review: PullRequestReview) -> bool:
        texts = [
            review.summary,
            *review.problem_analysis,
            *review.implementation_analysis,
            *review.concerns,
        ]
        return any(self._text_needs_korean_normalization(text) for text in texts)

    def _text_needs_korean_normalization(self, text: str) -> bool:
        stripped = text.strip()
        if not stripped:
            return False
        hangul_count = len(re.findall(r"[가-힣]", stripped))
        latin_count = len(re.findall(r"[A-Za-z]", stripped))
        if latin_count == 0:
            return False
        if hangul_count == 0:
            return True
        return latin_count > hangul_count

    def _format_pr_review_comment(
        self,
        reviewer: str,
        subtask_key: str,
        pr_number: int,
        pr_url: str,
        review: PullRequestReview,
    ) -> str:
        reviewer_label = "Codex" if reviewer == "codex" else "Gemini"
        recommendation_label = {
            "approve": "승인 가능",
            "revise": "수정 후 재검토 권장",
            "follow_up": "후속 확인 권장",
        }.get(review.recommendation, review.recommendation)
        lines = [
            f"{AUTOMATED_REVIEW_MARKER}[{reviewer_label}]",
            f"대상: {subtask_key} / PR #{pr_number}",
            f"링크: {pr_url}",
            "",
            f"요약: {review.summary}",
            "",
            "문제 인식:",
            *([f"- {item}" for item in review.problem_analysis] or ["- 명시적인 문제 이해 요약은 없지만, PR 목적과 본문은 대체로 일치합니다."]),
            "",
            "구현 방식:",
            *([f"- {item}" for item in review.implementation_analysis] or ["- 구현 방식 요약이 비어 있습니다."]),
            "",
            "우려 사항:",
            *([f"- {item}" for item in review.concerns] or ["- 현재 기준으로 뚜렷한 blocking concern은 보이지 않습니다."]),
            "",
            f"권장 상태: {recommendation_label}",
            "참고: 자동 검토 코멘트이므로 최종 판단은 사람이 수행합니다.",
        ]
        return "\n".join(lines)

    def _note_pr_review_failure(self, jira_key: str, reviewer: str, head_sha: str, exc: Exception) -> None:
        dedup_key = f"pr-review-failure::{reviewer}::{jira_key}::{head_sha}"
        if self.state.notification_exists(dedup_key):
            return
        reviewer_label = "Codex" if reviewer == "codex" else "Gemini"
        message = f"{reviewer_label} PR 자동 코멘트 등록에 실패했습니다: {exc}"
        self.state.save_notification(
            dedup_key,
            jira_key,
            "github",
            f"pr_review_failure_{reviewer}",
            {"message": message},
        )
        self.jira.add_comment(jira_key, message)

    def _note_pr_review_scan_failure(self, jira_key: str, exc: Exception) -> None:
        dedup_key = f"pr-review-scan-failure::{jira_key}::{digest_json(str(exc))}"
        if self.state.notification_exists(dedup_key):
            return
        message = f"PR 자동 검토 단계에서 오류가 발생했습니다: {exc}"
        self.state.save_notification(
            dedup_key,
            jira_key,
            "github",
            "pr_review_scan_failure",
            {"message": message},
        )
        self.jira.add_comment(jira_key, message)

    def _is_ai_capacity_error(self, exc: Exception) -> bool:
        message = str(exc).lower()
        return any(marker in message for marker in AI_CAPACITY_ERROR_MARKERS)

    def _is_ai_provider_auth_error(self, exc: Exception) -> bool:
        message = str(exc).lower()
        return any(marker in message for marker in AI_PROVIDER_AUTH_ERROR_MARKERS)

    def _is_worker_provider_fallback_error(self, exc: Exception) -> bool:
        return self._is_ai_capacity_error(exc) or self._is_ai_provider_auth_error(exc)

    def _capacity_provider_for_exception(self, exc: Exception, default_provider: str) -> str:
        message = str(exc).lower()
        provider_markers = (
            ("claude", ("claude command", "claude code")),
            ("codex", ("codex planner", "codex command")),
            ("gemini", ("gemini worker", "gemini cli")),
        )
        for provider, markers in provider_markers:
            if any(marker in message for marker in markers):
                return provider
        return default_provider

    def _summarize_exception(self, exc: Exception, limit: int = 800) -> str:
        text = str(exc).strip()
        lower = text.lower()
        if "selected model is at capacity" in lower or "model is at capacity" in lower:
            return "AI 모델 capacity 오류: Selected model is at capacity. Please try a different model."
        if self._is_ai_provider_auth_error(exc):
            auth_line = self._first_matching_line(
                text,
                AI_PROVIDER_AUTH_ERROR_MARKERS,
            )
            return "AI 공급자 인증 오류: " + self._short_text(auth_line or text, 320)
        usage_line = self._first_matching_line(text, ("usage limit", "hit your usage limit", "hit your limit", "you've hit your limit"))
        if usage_line:
            return "AI 사용 한도 오류: " + self._short_text(usage_line, 320)
        quota_line = self._first_matching_line(text, ("resource_exhausted", "quota", "spending cap", "billing"))
        if quota_line:
            return "AI 사용량/결제 한도 오류: " + self._short_text(quota_line, 320)
        unsupported_line = self._first_matching_line(
            text,
            (
                "ineligibletiererror",
                "client is no longer supported",
                "no longer supported for gemini code assist",
                "migrate to the antigravity",
            ),
        )
        if unsupported_line:
            return "AI 공급자 사용 불가 오류: " + self._short_text(unsupported_line, 320)
        content_type_line = self._first_matching_line(
            text,
            (
                "unsupported content type",
                "worker output normalization needed",
                "no supported structured json payload",
            ),
        )
        if content_type_line:
            return "워커 출력 정규화 오류: " + self._short_text(content_type_line, 320)
        trusted_line = self._first_matching_line(text, ("not inside a trusted directory",))
        if trusted_line:
            return self._short_text(trusted_line, 320)
        error_line = self._last_error_line(text)
        if error_line:
            return self._short_text(error_line, limit)
        return self._short_text(text, limit)

    def _first_matching_line(self, text: str, markers: Tuple[str, ...]) -> str:
        lowered_markers = tuple(marker.lower() for marker in markers)
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            lowered = stripped.lower()
            if any(marker in lowered for marker in lowered_markers):
                return stripped
        return ""

    def _last_error_line(self, text: str) -> str:
        for line in reversed(text.splitlines()):
            stripped = line.strip()
            if not stripped:
                continue
            lowered = stripped.lower()
            if lowered.startswith("error:") or " command failed " in lowered or lowered.startswith("http "):
                return stripped
        return ""

    def _is_timeout_error(self, exc: Exception) -> bool:
        return "timed out after" in str(exc).lower()

    def _deferred_until_utc(self) -> str:
        return (datetime.utcnow() + timedelta(hours=self.config.ai_capacity_retry_hours)).strftime("%Y-%m-%d %H:%M:%S")

    def _parse_db_timestamp(self, value: str) -> Optional[datetime]:
        if not value.strip():
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(value.strip(), fmt)
            except ValueError:
                continue
        return None

    def _parse_any_timestamp(self, value: str) -> Optional[datetime]:
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            parsed = None
        if parsed is not None:
            if parsed.tzinfo is not None:
                return parsed.astimezone(tz=None).replace(tzinfo=None)
            return parsed
        return self._parse_db_timestamp(value)

    def _display_time_from_utc_text(self, value: str) -> str:
        parsed = self._parse_db_timestamp(value)
        if parsed is None:
            return value
        local = parsed + timedelta(hours=9)
        return local.strftime("%Y-%m-%d %H:%M KST")

    def _truncate_block(self, text: str, limit: int) -> str:
        stripped = text.strip()
        if len(stripped) <= limit:
            return stripped
        return stripped[: limit - 15].rstrip() + "\n\n[truncated]"

    def _short_text(self, text: str, limit: int) -> str:
        normalized = re.sub(r"\s+", " ", text).strip()
        if len(normalized) <= limit:
            return normalized
        return normalized[: limit - 3].rstrip() + "..."

    def _extract_markdown_section(self, body: str, heading: str) -> str:
        if not body.strip():
            return ""
        pattern = re.compile(rf"(?ms)^{re.escape(heading)}\s*(.+?)(?=^##\s|\Z)")
        match = pattern.search(body.strip())
        return match.group(1).strip() if match else ""

    def _format_plan_comment(self, plan: PlanBundle, review_reason: str) -> str:
        lines = [
            "Gemini 검토를 통과한 실행 계획입니다.",
            f"요약: {plan.summary}",
            f"검토 사유: {review_reason}",
            "",
            "하위 작업:",
        ]
        lines.extend(f"- {item.title}" for item in plan.subtasks)
        return "\n".join(lines)

    def _build_pr_payload(
        self,
        ticket: TicketEnvelope,
        subtask_key: str,
        subtask: SubtaskPlan,
        report,
        evaluation,
    ) -> PRPayload:
        title = f"[{ticket.jira_key}][{subtask_key}] {subtask.title}"
        validation_lines = [f"- {item.command}: exit {item.exit_code}" for item in evaluation.test_results]
        body = "\n".join(
            [
                "## 배경",
                f"- 부모 티켓: {ticket.jira_key}",
                f"- 서브태스크: {subtask_key}",
                f"- 실행 모드: {subtask.execution_mode}",
                "",
                "## 작업 범위",
                subtask.description,
                "",
                "## 구현 내용",
                report.summary,
                "",
                "## 변경 파일",
                *[f"- `{path}`" for path in report.changed_files],
                "",
                "## 검증",
                *(validation_lines or ["- 명시적으로 설정된 테스트 명령이 없습니다."]),
                "",
                "## 리스크 / 확인 필요 사항",
                *([f"- {item}" for item in report.risks] or ["- 보고된 리스크가 없습니다."]),
            ]
        )
        return PRPayload(
            title=title,
            body=body,
            related_keys=[ticket.jira_key, subtask_key],
            validation_summary=validation_lines or ["명시적으로 설정된 테스트 명령이 없습니다."],
            risks=report.risks,
            open_questions=report.blockers,
        )

    def _artifacts_dir(self, subtask_key: str, run_id: int) -> Path:
        path = self.config.artifact_dir / subtask_key / str(run_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _branch_name(self, subtask_key: str, title: str) -> str:
        return f"codex/{sanitize_branch_component(subtask_key)}-{sanitize_branch_component(title)}"
