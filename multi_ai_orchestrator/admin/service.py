"""Service layer for the admin GUI."""

from __future__ import annotations

import json
import os
import platform
import plistlib
import re
import shutil
import difflib
import hashlib
import html
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..config import AppConfig, _load_runtime_overrides
from ..evaluator import DeterministicEvaluator
from ..event_log import collect_event_logs, read_event_log
from ..exceptions import CommandError, IntegrationError, LockBusyError, OrchestratorError
from ..gitops import build_execution_env
from ..locks import FileLock
from ..models import SubtaskPlan, TestCommandResult, WorkerReport
from ..pipeline import Orchestrator
from ..preview import frontend_package_dirs, frontend_preview_command_candidates, reserve_local_port, stop_preview_process, wait_for_preview_ready
from ..provider_registry import (
    ProviderDefinition,
    list_provider_definitions,
    resolve_command_path,
    save_custom_provider,
)
from ..state import StateStore
from ..task_scope import TaskScope
from ..task_policy import build_task_execution_policy
from .models import AIOverviewEntry, AIProbeResult, DashboardSnapshot, EventTimelineEntry, MaintenanceRequestView, ManualHandoffView, OperatorActionEntry, OperatorSuggestionView, ParentDependencySuggestionView, ParentView, RunHistoryEntry, SensitiveOutputRequestView, SubtaskView, TaskOverlapAlertView

EDITABLE_RUNTIME_KEYS = (
    "PLANNER_ENABLED",
    "WORKER_ENABLED",
    "MAX_SUBTASKS_PER_RUN",
    "WORKER_PROVIDER_PRIORITY",
    "CLAUDE_MODEL",
    "CLAUDE_EXTRA_ARGS",
    "AI_CAPACITY_RETRY_HOURS",
    "STALE_RUNNING_RECOVERY_MINUTES",
    "OFFICE_SECRETARY_AUTONOMY",
    "OFFICE_SECRETARY_PROFILE",
    "OFFICE_SECRETARY_MODEL",
    "OFFICE_SECRETARY_REASONING_EFFORT",
    "OFFICE_SECRETARY_TIMEOUT_SECONDS",
    "OFFICE_SECRETARY_MANAGER_TIMEOUT_SECONDS",
    "CODEX_SERVICE_TIER",
    "CODEX_EXEC_TIMEOUT_SECONDS",
    "CODEX_IMAGE_EXEC_TIMEOUT_SECONDS",
    "GEMINI_CLI_TIMEOUT_SECONDS",
    "GEMINI_PR_REVIEW_TIMEOUT_SECONDS",
    "JIRA_PARENT_JQL",
    "DISPLAY_TIMEZONE",
)

DISPLAY_TIMEZONE_OVERRIDE_KEY = "DISPLAY_TIMEZONE"
DEFAULT_DISPLAY_TIMEZONE = "UTC"
MAINTENANCE_MIN_EXEC_TIMEOUT_SECONDS = 600
SECRETARY_MEMORY_RECENT_MESSAGE_LIMIT = 16
SECRETARY_MEMORY_MAX_CHARS = 9000
SECRETARY_RESET_RECOMMENDATION_MESSAGE_COUNT = 64
SECRETARY_AUTO_APPLY_FOLLOWUP_MARKER = "AUTO-FOLLOWUP-DEPTH:"
SECRETARY_AUTO_APPLY_FOLLOWUP_LIMIT = 1
SECRETARY_FRESH_CLOSURE_TIMEOUT_SECONDS = 45
CLAUDE_MODEL_OPTIONS = (
    ("sonnet", "Sonnet"),
    ("opus", "Opus"),
    ("haiku", "Haiku"),
)
CLAUDE_EFFORT_OPTIONS = (
    ("low", "low"),
    ("medium", "medium"),
    ("high", "high"),
    ("xhigh", "xhigh"),
    ("max", "max"),
)
CODEX_SERVICE_TIER_OPTIONS = (
    ("fast", "fast"),
    ("flex", "flex"),
)
OFFICE_SECRETARY_AUTONOMY_OPTIONS = (
    (
        "proposal",
        "제안만: 비서는 코드 변경을 바로 시작하지 않고 말 승인 대기 제안만 남깁니다.",
    ),
    (
        "draft",
        "초안 자동 생성: 제가 유지보수 패치 초안을 만들지만 적용은 사람이 승인합니다.",
    ),
    (
        "auto_apply",
        "위험: 검증 통과 시 자동 적용. 제가 만든 유지보수 패치를 사람 승인 없이 원본 코드에 적용합니다.",
    ),
)
OFFICE_SECRETARY_PROFILE_OPTIONS = (
    ("fast", "빠른 응답: 작은 모델/낮은 추론으로 상태 확인과 간단 안내에 적합합니다."),
    ("balanced", "균형: 기본 모델/중간 추론으로 일반 운영 대화에 적합합니다."),
    ("advanced", "고급 파트너: 기본 모델/높은 추론으로 장애 분석과 유지보수 판단에 적합합니다."),
    ("custom", "사용자 지정: 아래 모델명, reasoning, timeout 값을 직접 사용합니다."),
)
OFFICE_SECRETARY_REASONING_EFFORT_OPTIONS = (
    ("minimal", "minimal"),
    ("low", "low"),
    ("medium", "medium"),
    ("high", "high"),
    ("xhigh", "xhigh"),
)
DISPLAY_TIMEZONE_OPTIONS = (
    ("Asia/Seoul", "대한민국 (Asia/Seoul)"),
    ("Asia/Tokyo", "일본 (Asia/Tokyo)"),
    ("Asia/Singapore", "싱가포르 (Asia/Singapore)"),
    ("Asia/Kolkata", "인도 (Asia/Kolkata)"),
    ("Europe/London", "영국 (Europe/London)"),
    ("Europe/Berlin", "독일 (Europe/Berlin)"),
    ("America/Los_Angeles", "미국 서부 (America/Los_Angeles)"),
    ("America/Chicago", "미국 중부 (America/Chicago)"),
    ("America/New_York", "미국 동부 (America/New_York)"),
    ("Australia/Sydney", "호주 동부 (Australia/Sydney)"),
    ("UTC", "UTC"),
)
OFFICE_WORKER_PROVIDERS = ("claude", "codex", "gemini")
OFFICE_ROLE_DEFINITIONS = (
    {
        "key": "planner",
        "name": "Planner",
        "description": "부모 티켓을 분석하고 실행 계획을 세웁니다.",
        "default_employee": "codex",
        "allowed_employee_keys": ("codex",),
        "runtime_bound": False,
    },
    {
        "key": "plan_reviewer",
        "name": "Plan Reviewer",
        "description": "생성된 계획과 dependency 판단을 검토합니다.",
        "default_employee": "gemini",
        "allowed_employee_keys": ("gemini", "codex"),
        "runtime_bound": False,
    },
    {
        "key": "worker",
        "name": "Worker",
        "description": "코드/문서 작업을 수행하는 기본 작업자 우선순위를 정합니다.",
        "default_employee": "claude",
        "allowed_employee_keys": OFFICE_WORKER_PROVIDERS,
        "runtime_bound": True,
    },
    {
        "key": "pr_reviewer",
        "name": "PR Reviewer",
        "description": "열린 PR의 자동 리뷰와 보충 리뷰를 담당합니다.",
        "default_employee": "gemini",
        "allowed_employee_keys": ("gemini", "codex"),
        "runtime_bound": False,
    },
    {
        "key": "image_worker",
        "name": "Image/Asset Worker",
        "description": "이미지 생성형 subtask와 화면 리소스 작업을 담당합니다.",
        "default_employee": "codex",
        "allowed_employee_keys": ("codex",),
        "runtime_bound": False,
    },
    {
        "key": "secretary",
        "name": "Secretary",
        "description": "오피스 전체 상태를 요약하고 운영 명령을 접수합니다.",
        "default_employee": "codex",
        "allowed_employee_keys": ("codex", "claude"),
        "runtime_bound": False,
    },
)

SECRET_SETTING_KEYS = (
    "JIRA_API_TOKEN",
    "GITHUB_TOKEN",
    "GEMINI_API_KEY",
    "SLACK_WEBHOOK_URL",
)

AI_PROBE_TIMEOUT_SECONDS = {
    "codex": 15,
    "claude": 20,
    "gemini": 18,
}

PREVIEW_UNSUPPORTED_MESSAGE = "이 서브태스크는 화면형 작업이 아니어서 웹 프리뷰를 제공하지 않습니다."
PREVIEW_STARTING_TIMEOUT_MESSAGE = "프리뷰 시작 작업이 시간 초과되어 정리되었습니다."
PREVIEW_STARTING_STALE_AFTER = timedelta(minutes=5)
GUI_EXTERNAL_SYNC_TTL_SECONDS = 60.0
MAINTENANCE_ACTIVE_STATUSES = ("running", "pending_approval", "failed")
MAINTENANCE_COPY_EXCLUDED_NAMES = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "var",
}
MAINTENANCE_COPY_EXCLUDED_SUFFIXES = (".pyc", ".pyo")
SENSITIVE_OUTPUT_SATISFIED_SUGGESTION_CATEGORIES = frozenset({"manual_input", "private_context"})

LAUNCHD_INTERVAL_OVERRIDE_KEY = "LAUNCHD_START_INTERVAL_MINUTES"
DEFAULT_LAUNCHD_INTERVAL_MINUTES = 60
MIN_LAUNCHD_INTERVAL_MINUTES = 5
MAX_LAUNCHD_INTERVAL_MINUTES = 24 * 60


@dataclass
class HandoffChatMessage:
    role: str
    content: str
    created_at: str

    def to_dict(self) -> Dict[str, str]:
        return {
            "role": self.role,
            "content": self.content,
            "created_at": self.created_at,
        }


@dataclass
class HandoffChatSession:
    handoff_id: int
    provider: str = ""
    status: str = "inactive"
    messages: List[HandoffChatMessage] = field(default_factory=list)
    partial_assistant_text: str = ""
    last_error: str = ""
    transcript_path: str = ""
    updated_at: str = ""
    stop_requested: bool = False
    process: Any = None
    thread: Optional[threading.Thread] = None


class LaunchdManager:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.template_path = config.app_root / "launchd" / "com.example.multi-ai-orchestrator.plist"
        self.generated_dir = config.runtime_dir / "launchd"
        self.plist_path = self.generated_dir / self.template_path.name
        self.bootstrap_script_path = config.app_root / "run_orchestrator_once.py"
        self.label = self.template_path.stem

    def status(self) -> Dict[str, Any]:
        interval_minutes = self.desired_interval_minutes()
        if platform.system() != "Darwin":
            return {
                "supported": False,
                "label": self.label,
                "plist_path": str(self.plist_path),
                "template_path": str(self.template_path),
                "interval_minutes": interval_minutes,
                "interval_seconds": interval_minutes * 60,
                "loaded": False,
                "enabled": False,
                "details": "launchd는 macOS에서만 지원됩니다.",
            }
        domain = self._domain()
        loaded_result = self._run_launchctl(["print", f"{domain}/{self.label}"], check=False)
        disabled_result = self._run_launchctl(["print-disabled", domain], check=False)
        loaded = loaded_result.returncode == 0
        enabled = True
        disabled_text = f"{disabled_result.stdout}\n{disabled_result.stderr}"
        marker = f'"{self.label}" => true'
        if marker in disabled_text:
            enabled = False
        return {
            "supported": True,
            "label": self.label,
            "plist_path": str(self.plist_path),
            "template_path": str(self.template_path),
            "interval_minutes": interval_minutes,
            "interval_seconds": interval_minutes * 60,
            "loaded": loaded,
            "enabled": enabled,
            "details": loaded_result.stdout.strip() or loaded_result.stderr.strip(),
        }

    def enable(self, interval_minutes: Optional[int] = None) -> Dict[str, Any]:
        self._ensure_supported()
        if interval_minutes is None:
            interval_minutes = self.desired_interval_minutes()
        self.set_interval_minutes(interval_minutes)
        self._write_plist(interval_minutes)
        domain = self._domain()
        self._run_launchctl(["enable", f"{domain}/{self.label}"], check=False)
        self._run_launchctl(["bootout", f"{domain}/{self.label}"], check=False)
        result = self._run_launchctl(["bootstrap", domain, str(self.plist_path)], check=False)
        stderr = result.stderr.strip().lower()
        if result.returncode != 0 and "service already loaded" not in stderr and "in progress" not in stderr:
            raise CommandError(result.stderr.strip() or "launchctl bootstrap failed")
        return self.status()

    def disable(self) -> Dict[str, Any]:
        self._ensure_supported()
        domain = self._domain()
        self._run_launchctl(["bootout", f"{domain}/{self.label}"], check=False)
        self._run_launchctl(["disable", f"{domain}/{self.label}"], check=False)
        return self.status()

    def kickstart(self) -> Dict[str, Any]:
        self._ensure_supported()
        interval_minutes = self.desired_interval_minutes()
        self._write_plist(interval_minutes)
        domain = self._domain()
        self._run_launchctl(["kickstart", "-k", f"{domain}/{self.label}"])
        return self.status()

    def desired_interval_minutes(self) -> int:
        overrides = _load_runtime_overrides(self.config.runtime_override_path)
        value = overrides.get(LAUNCHD_INTERVAL_OVERRIDE_KEY, DEFAULT_LAUNCHD_INTERVAL_MINUTES)
        try:
            minutes = int(value)
        except (TypeError, ValueError):
            minutes = DEFAULT_LAUNCHD_INTERVAL_MINUTES
        return max(MIN_LAUNCHD_INTERVAL_MINUTES, min(MAX_LAUNCHD_INTERVAL_MINUTES, minutes))

    def set_interval_minutes(self, interval_minutes: int) -> int:
        validated = self._validate_interval_minutes(interval_minutes)
        self.generated_dir.mkdir(parents=True, exist_ok=True)
        overrides = _load_runtime_overrides(self.config.runtime_override_path)
        overrides[LAUNCHD_INTERVAL_OVERRIDE_KEY] = validated
        self.config.runtime_override_path.parent.mkdir(parents=True, exist_ok=True)
        self.config.runtime_override_path.write_text(
            json.dumps(overrides, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return validated

    def _write_plist(self, interval_minutes: int) -> None:
        validated = self._validate_interval_minutes(interval_minutes)
        self.generated_dir.mkdir(parents=True, exist_ok=True)
        launchd_path = build_execution_env().get("PATH", "")
        payload = {
            "Label": self.label,
            "ProgramArguments": [
                sys.executable,
                str(self.bootstrap_script_path),
            ],
            "WorkingDirectory": str(self.config.app_root),
            "EnvironmentVariables": {
                "PYTHONPATH": str(self.config.app_root),
                "ORCHESTRATOR_RUN_SOURCE": "launchd",
                "PATH": launchd_path,
            },
            "StartInterval": validated * 60,
            "RunAtLoad": True,
            "StandardOutPath": str(self.config.app_root / "var" / "launchd.stdout.log"),
            "StandardErrorPath": str(self.config.app_root / "var" / "launchd.stderr.log"),
        }
        with self.plist_path.open("wb") as fh:
            plistlib.dump(payload, fh, fmt=plistlib.FMT_XML, sort_keys=True)

    def _validate_interval_minutes(self, interval_minutes: int) -> int:
        if interval_minutes < MIN_LAUNCHD_INTERVAL_MINUTES or interval_minutes > MAX_LAUNCHD_INTERVAL_MINUTES:
            raise CommandError(
                f"자동 실행 간격은 {MIN_LAUNCHD_INTERVAL_MINUTES}분 이상 {MAX_LAUNCHD_INTERVAL_MINUTES}분 이하로 설정해주십시오."
            )
        return interval_minutes

    def _domain(self) -> str:
        return f"gui/{os.getuid()}"

    def _ensure_supported(self) -> None:
        if platform.system() != "Darwin":
            raise CommandError("launchd actions are only supported on macOS")

    def _run_launchctl(self, args: List[str], check: bool = True) -> subprocess.CompletedProcess:
        result = subprocess.run(
            ["launchctl", *args],
            cwd=str(self.config.app_root),
            capture_output=True,
            text=True,
        )
        if check and result.returncode != 0:
            raise CommandError(result.stderr.strip() or result.stdout.strip() or f"launchctl {' '.join(args)} failed")
        return result


class AdminService:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.state = StateStore(config.state_db_path)
        self.orchestrator = Orchestrator(config)
        self.launchd = LaunchdManager(config)
        self.gui_runs_dir = config.runtime_dir / "gui-runs"
        self.event_logs_dir = config.event_log_dir
        self.preview_dir = config.runtime_dir / "previews"
        self.approval_drafts_dir = config.runtime_dir / "approval-drafts"
        self.handoffs_dir = config.runtime_dir / "handoffs"
        self.maintenance_dir = config.runtime_dir / "maintenance"
        self.office_dir = config.runtime_dir / "office"
        self.config.ensure_directories()
        self.gui_runs_dir.mkdir(parents=True, exist_ok=True)
        self.event_logs_dir.mkdir(parents=True, exist_ok=True)
        self.preview_dir.mkdir(parents=True, exist_ok=True)
        self.approval_drafts_dir.mkdir(parents=True, exist_ok=True)
        self.handoffs_dir.mkdir(parents=True, exist_ok=True)
        self.maintenance_dir.mkdir(parents=True, exist_ok=True)
        self.office_dir.mkdir(parents=True, exist_ok=True)
        self.state.ensure_schema()
        self._handoff_chat_lock = threading.Lock()
        self._handoff_chat_sessions: Dict[int, HandoffChatSession] = {}
        self._office_secretary_session_lock = threading.Lock()
        self._external_sync_lock = threading.Lock()
        self._last_external_sync_at = 0.0

    def dashboard_snapshot(self) -> DashboardSnapshot:
        self._sync_merged_pull_request_state()
        self._sync_active_run_state()
        self._sync_preview_sessions()
        tickets = self.state.list_tickets()
        subtasks = self.state.list_subtasks()
        pending_dependency_suggestions = self.list_parent_dependency_suggestion_views(status="pending")[:8]
        pending_overlap_alerts = self.list_task_overlap_alert_views(status="pending")[:8]
        pending_sensitive_output_requests = self.list_sensitive_output_request_views(status="pending")[:8]
        merge_required_sensitive_output_requests = self.list_sensitive_output_request_views(status="merge_required")[:8]
        pending_operator_suggestions = self.list_operator_suggestion_views(status="pending", collapse_duplicates=True)[:8]
        pending_operator_suggestion_count = len(
            self.list_operator_suggestion_views(status="pending", collapse_duplicates=True)
        )
        pending_maintenance_requests = self.list_maintenance_request_views(statuses=MAINTENANCE_ACTIVE_STATUSES)[:8]
        active_manual_handoffs = [
            item
            for item in self.list_manual_handoff_views(status="active")
            if item.source_type != "sensitive_output_request"
        ][:8]
        active_manual_handoff_count = sum(
            1
            for row in self.state.list_manual_handoffs(status="active", limit=1000)
            if str(row["source_type"] or "") != "sensitive_output_request"
        )
        request_pr_reviews = self._request_pr_review_views(subtasks)[:8]
        request_parent_attention = self._request_parent_attention_views(tickets)[:8]
        request_manual_attention = self._request_manual_attention_views(subtasks)[:8]
        active_run = self._run_entry(self.state.get_active_orchestrator_run())
        latest_rows = self.state.list_orchestrator_runs(limit=1)
        latest_run = self._run_entry(latest_rows[0]) if latest_rows else None
        timeline_run = active_run or latest_run
        timeline_title = ""
        timeline_events: List[EventTimelineEntry] = []
        if timeline_run is not None:
            timeline_title = f"run #{timeline_run.run_id} 타임라인"
            timeline_events = self._timeline_entries_for_run(timeline_run, limit=14)
        launchd_status = self._launchd_dashboard_status()
        deferred_ticket_count = sum(1 for row in tickets if str(row["deferred_until"] or "").strip())
        deferred_subtask_count = sum(1 for row in subtasks if str(row["deferred_until"] or "").strip())
        stale_running_count = len(self._stale_running_rows(subtasks))
        provider_cooldowns = self._active_provider_cooldowns()
        cooldown_map = {str(row["provider"]): dict(row) for row in provider_cooldowns}
        latest_probes = self._latest_ai_probe_results()
        return DashboardSnapshot(
            active_run=active_run,
            latest_run=latest_run,
            parent_count=len(tickets),
            subtask_count=len(subtasks),
            deferred_ticket_count=deferred_ticket_count,
            deferred_subtask_count=deferred_subtask_count,
            stale_running_count=stale_running_count,
            pr_review_backlog_count=self._count_pr_review_backlog(subtasks),
            pending_dependency_suggestion_count=len(self.state.list_parent_dependency_suggestions(status="pending", limit=1000)),
            pending_overlap_alert_count=len(self.state.list_task_overlap_alerts(status="pending", limit=1000)),
            pending_operator_suggestion_count=pending_operator_suggestion_count,
            request_task_count=(
                len(self.state.list_parent_dependency_suggestions(status="pending", limit=1000))
                + len(self.state.list_sensitive_output_requests(status="pending", limit=1000))
                + len(self.state.list_sensitive_output_requests(status="merge_required", limit=1000))
                + pending_operator_suggestion_count
                + len(self.state.list_maintenance_requests(statuses=MAINTENANCE_ACTIVE_STATUSES, limit=1000))
                + active_manual_handoff_count
                + len(self._request_pr_review_views(subtasks))
                + len(self._request_parent_attention_views(tickets))
                + len(self._request_manual_attention_views(subtasks))
            ),
            ai_overview=self._build_ai_overview(cooldown_map, latest_probes),
            pending_dependency_suggestions=pending_dependency_suggestions,
            pending_overlap_alerts=pending_overlap_alerts,
            pending_sensitive_output_requests=pending_sensitive_output_requests,
            merge_required_sensitive_output_requests=merge_required_sensitive_output_requests,
            pending_operator_suggestions=pending_operator_suggestions,
            pending_maintenance_requests=pending_maintenance_requests,
            active_manual_handoffs=active_manual_handoffs,
            request_pr_reviews=request_pr_reviews,
            request_parent_attention=request_parent_attention,
            request_manual_attention=request_manual_attention,
            launchd=launchd_status,
            provider_cooldowns=provider_cooldowns,
            parent_phase_counts=self._counts_for_rows(tickets, "phase"),
            subtask_status_counts=self._counts_for_rows(subtasks, "status"),
            timeline_title=timeline_title,
            timeline_events=timeline_events,
        )

    def request_task_list(self, suggestion_order: str = "newest") -> Dict[str, Any]:
        self._sync_merged_pull_request_state()
        self._sync_preview_sessions()
        self._reconcile_recent_applied_maintenance_requests(actor="admin-service:request-task-list")
        normalized_suggestion_order = "oldest" if suggestion_order == "oldest" else "newest"
        tickets = self.state.list_tickets()
        subtasks = self.state.list_subtasks()
        dependency_approvals = self.list_parent_dependency_suggestion_views(status="pending")
        sensitive_output_approvals = [
            item
            for item in self.list_sensitive_output_request_views()
            if item.status in {"pending", "merge_required"}
        ]
        operator_suggestions = self.list_operator_suggestion_views(
            status="pending",
            order=normalized_suggestion_order,
            collapse_duplicates=True,
        )
        raw_operator_suggestion_count = len(self.state.list_operator_suggestions(status="pending", limit=1000))
        maintenance_requests = self.list_maintenance_request_views(statuses=MAINTENANCE_ACTIVE_STATUSES)
        active_manual_handoffs = [
            item
            for item in self.list_manual_handoff_views(status="active")
            if item.source_type not in {"sensitive_output_request", "pull_request"}
        ]
        pr_review_requests = self._request_pr_review_views(subtasks)
        manual_attention_parents = self._request_parent_attention_views(tickets)
        manual_attention_subtasks = self._request_manual_attention_views(subtasks)
        return {
            "dependency_approvals": dependency_approvals,
            "sensitive_output_approvals": sensitive_output_approvals,
            "operator_suggestions": operator_suggestions,
            "operator_suggestion_summary": {
                "actual_pending_count": len(operator_suggestions),
                "raw_pending_count": raw_operator_suggestion_count,
                "collapsed_duplicate_count": max(0, raw_operator_suggestion_count - len(operator_suggestions)),
            },
            "maintenance_requests": maintenance_requests,
            "secretary_autonomy": self.config.office_secretary_autonomy,
            "suggestion_order": normalized_suggestion_order,
            "active_manual_handoffs": active_manual_handoffs,
            "pr_review_requests": pr_review_requests,
            "manual_attention_parents": manual_attention_parents,
            "manual_attention_subtasks": manual_attention_subtasks,
            "has_starting_preview": any(item.preview_status == "starting" for item in pr_review_requests),
            "total_count": len(dependency_approvals) + len(sensitive_output_approvals) + len(operator_suggestions) + len(maintenance_requests) + len(active_manual_handoffs) + len(pr_review_requests) + len(manual_attention_parents) + len(manual_attention_subtasks),
        }

    def office_state(self) -> Dict[str, Any]:
        dashboard = self.dashboard_snapshot()
        request_tasks = self.request_task_list()
        employees = self._office_employee_registry(dashboard.ai_overview)
        roles = self._office_roles(employees)
        request_cards = self._office_request_cards(request_tasks)
        planning = self._office_planning_board()
        return {
            "generated_at": self._now_timestamp(),
            "display_timezone_label": self.display_timezone_label(),
            "metrics": {
                "parents": dashboard.parent_count,
                "subtasks": dashboard.subtask_count,
                "request_tasks": request_tasks["total_count"],
                "pr_review_backlog": dashboard.pr_review_backlog_count,
                "stale_running": dashboard.stale_running_count,
                "deferred_tickets": dashboard.deferred_ticket_count,
                "deferred_subtasks": dashboard.deferred_subtask_count,
                "operator_suggestions": dashboard.pending_operator_suggestion_count,
                "maintenance_requests": len(request_tasks["maintenance_requests"]),
            },
            "run": {
                "active": dashboard.active_run.to_dict() if dashboard.active_run else None,
                "latest": dashboard.latest_run.to_dict() if dashboard.latest_run else None,
            },
            "launchd": dashboard.launchd,
            "employees": employees,
            "roles": roles,
            "secretary": {
                "autonomy": self.config.office_secretary_autonomy,
                "autonomy_options": [
                    {"value": value, "label": label}
                    for value, label in OFFICE_SECRETARY_AUTONOMY_OPTIONS
                ],
                "profile": self.config.office_secretary_profile,
                "profile_options": [
                    {"value": value, "label": label}
                    for value, label in OFFICE_SECRETARY_PROFILE_OPTIONS
                ],
                "model": self.config.office_secretary_model,
                "reasoning_effort": self.config.office_secretary_reasoning_effort,
                "timeout_seconds": self.config.office_secretary_timeout_seconds,
                "manager_timeout_seconds": self.config.office_secretary_manager_timeout_seconds,
                "effective_model": self.config.office_secretary_effective_model(),
                "effective_reasoning_effort": self.config.office_secretary_effective_reasoning_effort(),
                "effective_timeout_seconds": self.config.office_secretary_effective_timeout_seconds(manager=False),
                "effective_manager_timeout_seconds": self.config.office_secretary_effective_timeout_seconds(manager=True),
            },
            "requests": {
                "total_count": request_tasks["total_count"],
                "cards": request_cards,
                "counts": self._office_request_counts(request_tasks),
            },
            "planning": planning,
            "timeline": [item.to_dict() for item in dashboard.timeline_events[:8]],
            "links": {
                "dashboard": "/dashboard",
                "planning": "/planning",
                "requests": "/requests",
                "parents": "/parents",
                "subtasks": "/subtasks",
                "runs": "/runs",
                "settings": "/settings",
            },
        }

    def request_gui_restart(self, actor: str = "gui", reason: str = "") -> Dict[str, Any]:
        restart_reason = reason.strip() or "AI Office에서 GUI 재시작을 요청했습니다."
        running_maintenance = self.state.list_maintenance_requests(statuses=("running",), limit=5)
        if running_maintenance:
            request_ids = ", ".join(f"#{int(row['id'])}" for row in running_maintenance)
            raise CommandError(
                "유지보수 패치 생성/검증이 아직 진행 중이라 GUI 재시작을 보류했습니다. "
                f"진행 중인 패치: {request_ids}. 완료 보고가 나온 뒤 다시 재시작해주십시오."
            )
        self._log_action(
            "request_gui_restart",
            "gui",
            "server",
            "scheduled",
            actor,
            {"reason": restart_reason},
        )
        return {
            "status": "executed",
            "message": (
                "GUI 서버 재시작을 예약했습니다.\n"
                "잠시 후 오피스가 자동으로 다시 연결됩니다. 화면이 바로 갱신되지 않으면 브라우저 새로고침을 한 번 눌러주세요."
            ),
            "state": self.office_state(),
        }

    def get_office_secretary_session(self) -> Dict[str, Any]:
        with self._office_secretary_session_lock:
            payload = self._read_office_secretary_session()
        payload["conversation_memory"] = self._build_office_secretary_conversation_memory(payload["messages"])
        return payload

    def save_office_secretary_session(self, messages: List[Dict[str, Any]], actor: str = "gui") -> Dict[str, Any]:
        normalized = [
            item
            for item in (
                self._normalize_office_secretary_session_message(row) for row in messages if isinstance(row, dict)
            )
            if item
        ]
        with self._office_secretary_session_lock:
            existing = self._read_office_secretary_session()["messages"]
            merged = self._merge_office_secretary_session_messages(existing, normalized)
            payload = {
                "messages": merged[-80:],
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "updated_by": actor,
            }
            self._write_json_atomic(self._office_secretary_session_path(), payload)
        return payload

    def reset_office_secretary_session(self, actor: str = "gui") -> Dict[str, Any]:
        payload = {
            "messages": [],
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "updated_by": actor,
        }
        with self._office_secretary_session_lock:
            self._write_json_atomic(self._office_secretary_session_path(), payload)
            self._clear_office_secretary_pending_maintenance()
        return payload

    def _office_secretary_session_path(self) -> Path:
        return self.office_dir / "secretary-session.json"

    def _office_secretary_pending_maintenance_path(self) -> Path:
        return self.office_dir / "secretary-pending-maintenance.json"

    def _read_office_secretary_session(self) -> Dict[str, Any]:
        path = self._office_secretary_session_path()
        if not path.exists():
            return {"messages": [], "updated_at": "", "updated_by": ""}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"messages": [], "updated_at": "", "updated_by": ""}
        messages = [
            item
            for item in (
                self._normalize_office_secretary_session_message(row)
                for row in payload.get("messages", [])
                if isinstance(row, dict)
            )
            if item
        ]
        return {
            "messages": messages[-80:],
            "updated_at": str(payload.get("updated_at") or ""),
            "updated_by": str(payload.get("updated_by") or ""),
        }

    def _normalize_office_secretary_session_message(self, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        role = str(row.get("role") or "assistant").strip().lower()
        if role not in {"assistant", "user", "error"}:
            role = "assistant"
        message = str(row.get("message") or "").strip()
        if not message:
            return None
        command = row.get("command") if isinstance(row.get("command"), dict) else None
        if command:
            command = {
                "id": str(command.get("id") or "")[:200],
                "label": str(command.get("label") or "")[:200],
            }
            if not command["id"]:
                command = None
        links: List[Dict[str, str]] = []
        if isinstance(row.get("links"), list):
            for item in row["links"][:8]:
                if not isinstance(item, dict) or not item.get("href"):
                    continue
                links.append(
                    {
                        "href": str(item.get("href") or "")[:1000],
                        "label": str(item.get("label") or item.get("href") or "")[:200],
                    }
                )
        return {
            "role": role,
            "message": message[:20000],
            "command": command,
            "link": str(row.get("link") or "")[:1000],
            "links": links,
            "created_at": str(row.get("created_at") or datetime.now(timezone.utc).isoformat()),
        }

    def _office_secretary_session_message_key(self, item: Dict[str, Any]) -> tuple[str, str, str, str]:
        return (
            str(item.get("role") or ""),
            str(item.get("message") or ""),
            str(item.get("created_at") or ""),
            str(item.get("link") or ""),
        )

    def _merge_office_secretary_session_messages(
        self,
        *message_lists: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        merged: List[Dict[str, Any]] = []
        seen: set[tuple[str, str, str, str]] = set()
        for messages in message_lists:
            for row in messages:
                if not isinstance(row, dict):
                    continue
                item = self._normalize_office_secretary_session_message(row)
                if not item:
                    continue
                key = self._office_secretary_session_message_key(item)
                if key in seen:
                    continue
                seen.add(key)
                merged.append(item)
        return merged[-80:]

    def _append_office_secretary_session_message(
        self,
        message: str,
        *,
        role: str = "assistant",
        actor: str = "system",
        link: str = "",
        links: Optional[List[Dict[str, str]]] = None,
        command: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        item = self._normalize_office_secretary_session_message(
            {
                "role": role,
                "message": message,
                "link": link,
                "links": links or [],
                "command": command or {},
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        if item is None:
            return self.get_office_secretary_session()
        with self._office_secretary_session_lock:
            existing = self._read_office_secretary_session()["messages"]
            payload = {
                "messages": self._merge_office_secretary_session_messages(existing, [item]),
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "updated_by": actor,
            }
            self._write_json_atomic(self._office_secretary_session_path(), payload)
        return payload

    def _write_json_atomic(self, path: Path, payload: Dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", encoding="utf-8", dir=str(path.parent), delete=False) as temp_file:
            json.dump(payload, temp_file, ensure_ascii=False, indent=2)
            temp_name = temp_file.name
        os.replace(temp_name, path)

    def _read_office_secretary_pending_maintenance(self) -> Dict[str, Any]:
        path = self._office_secretary_pending_maintenance_path()
        if not path.exists():
            return {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(payload, dict) or str(payload.get("status") or "") != "pending":
            return {}
        request_text = str(payload.get("request_text") or "").strip()
        if not request_text:
            return {}
        return {
            "status": "pending",
            "request_text": request_text,
            "reason": str(payload.get("reason") or "").strip(),
            "source_prompt": str(payload.get("source_prompt") or "").strip(),
            "operator_message": str(payload.get("operator_message") or "").strip(),
            "created_at": str(payload.get("created_at") or ""),
            "created_by": str(payload.get("created_by") or ""),
        }

    def _save_office_secretary_pending_maintenance(
        self,
        request_text: str,
        reason: str,
        source_prompt: str,
        operator_message: str,
        actor: str,
    ) -> Dict[str, Any]:
        payload = {
            "status": "pending",
            "request_text": request_text.strip(),
            "reason": reason.strip(),
            "source_prompt": source_prompt.strip(),
            "operator_message": operator_message.strip(),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "created_by": actor,
        }
        self._write_json_atomic(self._office_secretary_pending_maintenance_path(), payload)
        return payload

    def _clear_office_secretary_pending_maintenance(self) -> None:
        try:
            self._office_secretary_pending_maintenance_path().unlink()
        except FileNotFoundError:
            pass

    def update_office_role_assignment(
        self,
        role_key: str,
        employee_key: str,
        fallback_employee_key: str = "",
        actor: str = "gui",
    ) -> Dict[str, Any]:
        role_definition = self._office_role_definition(role_key)
        role = None
        if role_definition is not None:
            dashboard = self.dashboard_snapshot()
            employees = self._office_employee_registry(dashboard.ai_overview)
            role = next((item for item in self._office_roles(employees) if item["key"] == role_definition["key"]), None)
        if role is None:
            raise CommandError(f"Unknown office role: {role_key}")
        normalized_employee = employee_key.strip().lower()
        normalized_fallback = fallback_employee_key.strip().lower()
        allowed = set(role["allowed_employee_keys"])
        if normalized_employee not in allowed:
            allowed_label = ", ".join(sorted(allowed))
            raise CommandError(f"{role['name']} 역할에는 {allowed_label} 중 하나만 배정할 수 있습니다.")
        if normalized_fallback:
            if normalized_fallback not in allowed:
                allowed_label = ", ".join(sorted(allowed))
                raise CommandError(f"{role['name']} 유사시 담당에는 {allowed_label} 중 하나만 배정할 수 있습니다.")
            if normalized_fallback == normalized_employee:
                normalized_fallback = ""
        self.state.set_office_role_assignment(str(role["key"]), normalized_employee, normalized_fallback)
        if role["key"] == "worker":
            self._apply_worker_role_assignment(normalized_employee, normalized_fallback, actor=actor)
        self._log_action(
            "office_role_assignment",
            "office_role",
            str(role["key"]),
            "success",
            actor,
            {
                "employee_key": normalized_employee,
                "fallback_employee_key": normalized_fallback,
                "runtime_bound": bool(role["runtime_bound"]),
            },
        )
        return self.office_state()

    def register_office_provider(self, payload: Dict[str, Any], actor: str = "gui") -> Dict[str, Any]:
        try:
            provider = save_custom_provider(
                self.config.provider_registry_path,
                payload,
                allow_builtin_keys=self.config.office_provider_mode == "empty",
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self._log_action(
            "office_provider_registered",
            "office_provider",
            provider.key,
            "success",
            actor,
            {
                "provider": provider.to_dict(),
                "registry_path": str(self.config.provider_registry_path),
            },
        )
        return self.office_state()

    def update_office_secretary_autonomy(self, mode: str, confirmed: bool = False, actor: str = "gui") -> Dict[str, Any]:
        normalized = self._normalize_override_value("OFFICE_SECRETARY_AUTONOMY", mode)
        if normalized == "auto_apply" and not confirmed:
            raise CommandError("auto_apply 비서 권한은 확인 후에만 설정할 수 있습니다.")
        self._set_office_secretary_autonomy(str(normalized), actor=actor)
        return {
            "status": "executed",
            "message": self._office_secretary_autonomy_changed_message(str(normalized)),
            "state": self.office_state(),
        }

    def update_office_secretary_profile(self, profile: str, actor: str = "gui") -> Dict[str, Any]:
        normalized = self._normalize_override_value("OFFICE_SECRETARY_PROFILE", profile)
        self.update_runtime_overrides({"OFFICE_SECRETARY_PROFILE": normalized}, actor=actor)
        return {
            "status": "executed",
            "message": self._office_secretary_profile_changed_message(str(normalized)),
            "state": self.office_state(),
        }

    def office_secretary_message(self, message: str, actor: str = "gui") -> Dict[str, Any]:
        prompt = message.strip()
        if not prompt:
            raise CommandError("비서에게 전달할 메시지를 입력해주십시오.")
        lowered = prompt.lower()
        jira_keys = self._extract_jira_keys(prompt)
        jira_key = jira_keys[0] if jira_keys else ""
        pending_maintenance = self._read_office_secretary_pending_maintenance()

        autonomy_response = self._office_secretary_autonomy_response(prompt, actor=actor)
        if autonomy_response:
            return autonomy_response

        if pending_maintenance and self._is_secretary_pending_maintenance_approval(prompt):
            return self._accept_office_secretary_pending_maintenance(pending_maintenance, actor=actor)

        if pending_maintenance and self._is_secretary_pending_maintenance_cancel(prompt):
            self._clear_office_secretary_pending_maintenance()
            return {
                "status": "answered",
                "message": "대기 중이던 오케스트레이터 유지보수 변경 제안을 취소했습니다. 필요하면 다시 분석해서 새 제안을 만들겠습니다.",
                "state": self.office_state(),
            }

        failed_maintenance_retry = self._office_secretary_failed_maintenance_retry_response(prompt, actor=actor)
        if failed_maintenance_retry is not None:
            return failed_maintenance_retry

        if self._is_gui_restart_secretary_request(prompt):
            return {
                "status": "needs_confirmation",
                "message": "GUI 서버를 재시작하면 현재 브라우저가 잠깐 끊겼다가 새 코드로 다시 연결됩니다. 계속하려면 확인 버튼을 눌러주세요.",
                "command": {
                    "id": "restart-gui",
                    "label": "GUI 재시작",
                    "risk": "medium",
                },
            }

        if self._is_direct_requeue_secretary_request(prompt, jira_keys):
            view = self.requeue_subtask(jira_key, actor=f"{actor}:office-secretary")
            return {
                "status": "executed",
                "message": f"{view.jira_key}를 재작업 큐로 보냈습니다.",
                "link": f"/subtasks/{view.jira_key}",
                "state": self.office_state(),
            }

        if self._should_use_secretary_manager(prompt):
            return self._office_secretary_manager_response(prompt, actor=actor)

        if jira_key and any(keyword in lowered for keyword in ("프리뷰", "preview")):
            if any(keyword in lowered for keyword in ("중지", "stop", "종료")):
                result = self.stop_subtask_preview(jira_key, actor=f"{actor}:office-secretary")
                return {
                    "status": "executed",
                    "message": f"{jira_key} 프리뷰를 중지했습니다.",
                    "link": f"/subtasks/{jira_key}",
                    "result": result,
                    "state": self.office_state(),
                }
            result = self.start_subtask_preview_async(jira_key, actor=f"{actor}:office-secretary")
            return {
                "status": "executed",
                "message": f"{jira_key} 프리뷰 준비를 시작했습니다.",
                "link": f"/subtasks/{jira_key}",
                "result": result,
                "state": self.office_state(),
            }

        if any(keyword in lowered for keyword in ("run-once", "run once", "오케스트레이터 실행", "한번 실행", "한 번 실행", "돌려")):
            return {
                "status": "needs_confirmation",
                "message": "오케스트레이터 전체 run-once는 실제 작업과 알림을 발생시킬 수 있어 확인 후 실행합니다.",
                "command": {
                    "id": "run-once",
                    "label": "run-once 실행",
                    "risk": "high",
                },
            }

        if any(keyword in lowered for keyword in ("stale", "멈춘", "복구")):
            count = self.recover_stale_running(actor=f"{actor}:office-secretary")
            return {
                "status": "executed",
                "message": f"멈춘 작업 흔적 {count}건을 복구했습니다.",
                "link": "/requests",
                "state": self.office_state(),
            }

        if any(keyword in lowered for keyword in ("pr 리뷰", "pr review", "리뷰 백필", "backfill")):
            return {
                "status": "needs_confirmation",
                "message": "PR 리뷰 백필은 GitHub 코멘트를 추가할 수 있어 확인 후 실행합니다.",
                "command": {
                    "id": "backfill-pr-reviews",
                    "label": "PR 리뷰 백필",
                    "risk": "medium",
                },
            }

        if any(keyword in lowered for keyword in ("상태", "요약", "뭐", "현황", "summary", "status")):
            return {
                "status": "answered",
                "message": self._office_secretary_status_summary(),
                "state": self.office_state(),
            }

        return self._office_secretary_ai_answer(prompt, actor=actor)

    def _is_gui_restart_secretary_request(self, prompt: str) -> bool:
        lowered = prompt.lower()
        mentions_gui = any(keyword in lowered for keyword in ("gui", "오피스", "office", "관리 콘솔", "화면", "서버"))
        asks_restart = any(keyword in lowered for keyword in ("재시작", "다시 시작", "restart", "reboot"))
        return mentions_gui and asks_restart

    def _is_secretary_pending_maintenance_approval(self, prompt: str) -> bool:
        lowered = prompt.lower().strip()
        approval_keywords = (
            "그렇게 변경",
            "그렇게 수정",
            "그렇게 진행",
            "그대로 변경",
            "그대로 수정",
            "그대로 진행",
            "변경해주",
            "수정해주",
            "진행해주",
            "적용해주",
            "패치 초안",
            "패치 만들어",
            "초안 만들어",
            "만들어주",
            "승인",
            "좋습니다",
            "진행해",
            "go ahead",
            "approved",
            "approve",
        )
        return any(keyword in lowered for keyword in approval_keywords)

    def _is_secretary_pending_maintenance_cancel(self, prompt: str) -> bool:
        lowered = prompt.lower().strip()
        cancel_keywords = (
            "취소",
            "보류",
            "하지마",
            "하지 마",
            "안 해도",
            "진행하지",
            "cancel",
            "never mind",
        )
        return any(keyword in lowered for keyword in cancel_keywords)

    def _accept_office_secretary_pending_maintenance(self, pending: Dict[str, Any], actor: str) -> Dict[str, Any]:
        request_text = str(pending.get("request_text") or "").strip()
        if not request_text:
            self._clear_office_secretary_pending_maintenance()
            raise CommandError("승인할 유지보수 변경 제안을 찾지 못했습니다.")
        maintenance_view = self.create_maintenance_request(request_text, actor=f"{actor}:office-secretary-verbal-approval")
        self._clear_office_secretary_pending_maintenance()
        request_goal = self._maintenance_title(request_text)
        links = self._secretary_manager_links({}, maintenance_view, None)
        return {
            "status": "executed",
            "message": (
                f"말씀하신 승인으로 유지보수 패치 초안 #{maintenance_view.request_id} 생성을 시작했습니다.\n\n"
                f"초안 목표: {request_goal}\n"
                "아직 실제 오케스트레이터 코드에는 적용되지 않았습니다.\n\n"
                "다음 단계: 완료되면 오피스 서류함의 `오케스트레이터 유지보수 패치 승인` 영역에서 diff와 검증 결과를 확인한 뒤 적용할 수 있습니다."
            ),
            "link": links[0]["href"] if links else "",
            "links": links,
            "state": self.office_state(),
        }

    def _office_secretary_failed_maintenance_retry_response(self, prompt: str, actor: str) -> Optional[Dict[str, Any]]:
        if not self._is_secretary_failed_maintenance_retry_request(prompt):
            return None
        failed = self._find_secretary_failed_maintenance_retry_target(prompt)
        if failed is None:
            return None
        active_retry = self._active_retry_for_failed_maintenance(failed.request_id)
        if active_retry is not None:
            return {
                "status": "answered",
                "message": (
                    f"실패한 유지보수 패치 #{failed.request_id} 재시도는 이미 진행 중입니다.\n"
                    f"현재 재시도 패치: #{active_retry.request_id}\n"
                    "완료되면 오피스 서류함의 유지보수 패치 영역에 결과가 표시됩니다."
                ),
                "link": f"/requests#maintenance-request-{active_retry.request_id}",
                "links": [{"label": f"재시도 패치 #{active_retry.request_id}", "href": f"/requests#maintenance-request-{active_retry.request_id}"}],
                "state": self.office_state(),
            }
        retry_text = self._failed_maintenance_retry_request_text(failed, prompt)
        retry = self.create_maintenance_request(retry_text, actor=f"{actor}:office-secretary-maintenance-retry")
        auto_apply = self.config.office_secretary_autonomy == "auto_apply"
        mode_line = (
            "자동 적용 모드라서 검증이 통과하면 원본 오케스트레이터 코드에 자동 적용하고 운영 확인까지 이어갑니다."
            if auto_apply
            else "패치 생성이 끝나면 오피스 서류함에서 diff와 검증 결과를 확인한 뒤 적용할 수 있습니다."
        )
        message = "\n".join(
            [
                f"실패한 유지보수 패치 #{failed.request_id}의 다시 생성을 시작했습니다.",
                f"새 재시도 패치: #{retry.request_id}",
                f"이전 실패 이유: {self._maintenance_error_summary(failed.diagnosis)}",
                mode_line,
            ]
        )
        self._log_action(
            "retry_failed_maintenance_request",
            "maintenance_request",
            str(failed.request_id),
            "running",
            actor,
            {
                "retry_request_id": retry.request_id,
                "failed_status": failed.status,
                "failed_actor": failed.actor,
            },
        )
        return {
            "status": "executed",
            "message": message,
            "link": f"/requests#maintenance-request-{retry.request_id}",
            "links": [{"label": f"재시도 패치 #{retry.request_id}", "href": f"/requests#maintenance-request-{retry.request_id}"}],
            "state": self.office_state(),
        }

    def _is_secretary_failed_maintenance_retry_request(self, prompt: str) -> bool:
        lowered = prompt.lower().strip()
        if not lowered:
            return False
        explicit_run_once = any(
            keyword in lowered
            for keyword in (
                "run-once",
                "run once",
                "오케스트레이터 실행",
                "한번 실행",
                "한 번 실행",
                "전체 실행",
            )
        )
        if explicit_run_once and "패치" not in lowered and "유지보수" not in lowered:
            return False
        retry_intent = any(
            keyword in lowered
            for keyword in (
                "다시 작업",
                "다시 진행",
                "다시 해",
                "다시 실행",
                "재시도",
                "재개",
                "계속 진행",
                "이어 진행",
                "진행해",
                "진행해주",
                "retry",
                "rerun",
                "resume",
                "continue",
            )
        )
        if not retry_intent:
            return False
        explicit_maintenance = "패치" in lowered or "유지보수" in lowered or "maintenance" in lowered
        return explicit_maintenance or self._recent_secretary_conversation_has_failed_maintenance()

    def _recent_secretary_conversation_has_failed_maintenance(self) -> bool:
        return self._find_secretary_failed_maintenance_retry_target("") is not None

    def _find_secretary_failed_maintenance_retry_target(self, prompt: str) -> Optional[MaintenanceRequestView]:
        requested_id = self._extract_maintenance_request_id(prompt)
        if requested_id:
            row = self.state.get_maintenance_request(requested_id)
            if row is not None and str(row["status"] or "") == "failed":
                return self._maintenance_request_view(row)
            return None
        for request_id in self._recent_secretary_maintenance_request_ids():
            row = self.state.get_maintenance_request(request_id)
            if row is not None and str(row["status"] or "") == "failed":
                return self._maintenance_request_view(row)
        for view in self.list_maintenance_request_views(statuses=("failed",)):
            if "office-secretary" in view.actor:
                return view
        return None

    def _extract_maintenance_request_id(self, text: str) -> int:
        patterns = (
            r"maintenance-request-(\d+)",
            r"유지보수\s*패치\s*#?\s*(\d+)",
            r"패치\s*#?\s*(\d+)",
            r"maintenance\s*(?:request|patch)?\s*#?\s*(\d+)",
        )
        for pattern in patterns:
            match = re.search(pattern, str(text or ""), flags=re.IGNORECASE)
            if not match:
                continue
            try:
                return int(match.group(1))
            except ValueError:
                return 0
        return 0

    def _recent_secretary_maintenance_request_ids(self) -> List[int]:
        ids: List[int] = []

        def add_id(value: int) -> None:
            if value and value not in ids:
                ids.append(value)

        for item in reversed(self._office_secretary_recent_conversation(limit=12)):
            text = "\n".join(
                [
                    str(item.get("message") or ""),
                    "\n".join(
                        f"{link.get('label', '')} {link.get('href', '')}"
                        for link in item.get("links", [])
                        if isinstance(link, dict)
                    ),
                ]
            )
            for match in re.finditer(r"maintenance-request-(\d+)|유지보수\s*패치\s*#\s*(\d+)|패치\s*#\s*(\d+)", text):
                raw_id = next((group for group in match.groups() if group), "")
                try:
                    add_id(int(raw_id))
                except ValueError:
                    continue
        return ids

    def _active_retry_for_failed_maintenance(self, failed_request_id: int) -> Optional[MaintenanceRequestView]:
        marker = f"실패한 유지보수 패치 #{failed_request_id}"
        for view in self.list_maintenance_request_views(statuses=MAINTENANCE_ACTIVE_STATUSES):
            if marker in view.request_text:
                return view
        return None

    def _failed_maintenance_retry_request_text(self, failed: MaintenanceRequestView, prompt: str) -> str:
        original = failed.request_text.strip()
        planner_failure = self._failed_maintenance_retry_should_compact_context(failed)
        if planner_failure:
            original_section_label = "원래 유지보수 요청 요약:"
            original_section_body = self._failed_maintenance_retry_compact_original_request(failed)
        else:
            original_section_label = "원래 유지보수 요청:"
            original_section_body = original
        lines = [
            f"사용자가 실패한 유지보수 패치 #{failed.request_id} 재시도를 요청했습니다.",
            f"사용자 후속 지시: {prompt.strip()}",
            f"이전 실패 이유: {self._truncate(failed.diagnosis, 1200)}",
            "",
            original_section_label,
            original_section_body,
            "",
            "재시도 요구사항:",
            "- 이번 요청은 일반 run-once 재실행이 아니라 실패한 유지보수 패치 생성을 다시 시도하는 것입니다.",
            "- 이전 실패 로그를 확인하고, 필요하면 요청 범위나 검증 단계를 줄여 패치 생성을 완료하십시오.",
            "- 완료 후 관련 Request Task List 항목이 닫히거나 안전하게 재큐잉되는지 검증하는 회귀 테스트를 포함하십시오.",
        ]
        return "\n".join(lines)

    def _failed_maintenance_retry_should_compact_context(self, failed: MaintenanceRequestView) -> bool:
        diagnosis = str(failed.diagnosis or "").lower()
        return any(
            marker in diagnosis
            for marker in (
                "codex planner command failed",
                "codex planner command timed out",
                "codex planner returned no final message output",
            )
        )

    def _failed_maintenance_retry_compact_original_request(self, failed: MaintenanceRequestView) -> str:
        original = str(failed.request_text or "").strip()
        preserved_markers = [
            line.strip()
            for line in original.splitlines()
            if line.strip().upper().startswith(SECRETARY_AUTO_APPLY_FOLLOWUP_MARKER)
        ]
        related_keys = self._extract_jira_keys("\n".join([failed.title, failed.request_text, failed.diagnosis]))
        request_task_detail = self._secretary_remaining_request_task_detail(related_keys)
        summary_lines = preserved_markers + [
            f"- 이전 패치 목표: {failed.title}",
            f"- 관련 Jira 키: {', '.join(related_keys) if related_keys else '특정되지 않음'}",
            f"- 현재 운영 증상: {self._maintenance_error_summary(failed.diagnosis)}",
        ]
        if request_task_detail:
            summary_lines.append(request_task_detail)
        first_meaningful = next(
            (
                line.strip()
                for line in original.splitlines()
                if line.strip()
                and not line.strip().upper().startswith(SECRETARY_AUTO_APPLY_FOLLOWUP_MARKER)
                and not line.strip().startswith("원래 유지보수 요청")
                and not line.strip().startswith("재시도 요구사항")
            ),
            "",
        )
        if first_meaningful:
            summary_lines.append(f"- 원래 요청 핵심: {self._truncate(first_meaningful, 500)}")
        return "\n".join(summary_lines)

    def _is_maintenance_secretary_request(self, prompt: str) -> bool:
        lowered = prompt.lower()
        mentions_orchestrator = any(
            keyword in lowered
            for keyword in ("오케스트레이터", "orchestrator", "multi ai orchestrator", "관리 콘솔", "비서")
        )
        asks_for_patch = any(
            keyword in lowered
            for keyword in ("수정", "고쳐", "조치", "해결", "구현", "패치", "유지보수", "maintenance", "fix", "implement")
        )
        return mentions_orchestrator and asks_for_patch

    def _is_complex_maintenance_secretary_request(self, prompt: str) -> bool:
        lowered = prompt.lower()
        jira_keys = self._extract_jira_keys(prompt)
        if not jira_keys:
            return False
        asks_for_fix = any(
            keyword in lowered
            for keyword in ("수정", "고쳐", "조치", "해결", "구현", "패치", "fix", "resolve", "implement")
        )
        if not asks_for_fix:
            return False
        asks_for_diagnosis = any(keyword in lowered for keyword in ("분석", "원인", "이유", "왜", "파악", "확인"))
        operational_problem = any(
            keyword in lowered
            for keyword in (
                "재작업큐",
                "재작업 큐",
                "진행되지",
                "진행이 안",
                "컨플릭트",
                "충돌",
                "반복",
                "지속",
                "최신 변경사항",
                "실질적으로",
                "실패",
            )
        )
        return len(jira_keys) > 1 or asks_for_diagnosis or operational_problem

    def _should_use_secretary_manager(self, prompt: str) -> bool:
        lowered = prompt.lower()
        suggestion_related = self._secretary_prompt_mentions_operator_suggestions(prompt, include_recent=True)
        if self._is_maintenance_secretary_request(prompt) or self._is_complex_maintenance_secretary_request(prompt):
            return True
        if self._secretary_user_requested_operational_change(prompt):
            return True
        if self._secretary_prompt_requests_contextual_action(prompt) and self._office_secretary_conversation_memory()["message_count"] > 1:
            return True
        if suggestion_related and any(
            keyword in lowered
            for keyword in (
                "검토",
                "정리",
                "중복",
                "유사",
                "비슷",
                "적용되",
                "의미",
                "cleanup",
                "dedupe",
                "review",
            )
        ):
            return True
        if self._extract_jira_keys(prompt) and any(
            keyword in lowered
            for keyword in (
                "분석",
                "원인",
                "이유",
                "왜",
                "파악",
                "해결",
                "조치",
                "컨플릭트",
                "충돌",
                "진행되지",
                "반복",
                "지속",
                "실패",
                "재작업큐",
                "재작업 큐",
            )
        ):
            return True
        return any(
            keyword in lowered
            for keyword in (
                "오피스 관리자",
                "회사 관리",
                "관리자 역할",
                "운영 비서",
                "office manager",
                "secretary manager",
            )
        )

    def _secretary_prompt_mentions_operator_suggestions(self, prompt: str, include_recent: bool = False) -> bool:
        if self._text_mentions_operator_suggestions(prompt):
            return True
        if include_recent and self._secretary_prompt_is_followup(prompt):
            return self._recent_secretary_conversation_mentions_operator_suggestions()
        return False

    def _text_mentions_operator_suggestions(self, text: str) -> bool:
        lowered = text.lower()
        return any(
            keyword in lowered
            for keyword in (
                "에이전트 제안",
                "제안사항",
                "제안 사항",
                "operator suggestion",
                "operator suggestions",
                "suggestion",
                "suggestions",
            )
        )

    def _secretary_prompt_is_followup(self, prompt: str) -> bool:
        lowered = prompt.lower().strip()
        if not lowered:
            return False
        return any(
            keyword in lowered
            for keyword in (
                "그렇게",
                "판단한대로",
                "판단한 대로",
                "말한대로",
                "말한 대로",
                "위 기준",
                "그 기준",
                "방금",
                "앞서",
                "이어서",
                "계속",
                "정리해",
                "처리해",
                "진행해",
                "적용해",
                "해줘",
                "해주세요",
                "좋습니다",
                "go ahead",
                "as discussed",
                "as you said",
                "same way",
            )
        )

    def _secretary_prompt_requests_contextual_action(self, prompt: str) -> bool:
        lowered = prompt.lower().strip()
        if not lowered:
            return False
        return any(
            keyword in lowered
            for keyword in (
                "검토",
                "정리",
                "처리",
                "진행",
                "적용",
                "수행",
                "해결",
                "조치",
                "수정",
                "고쳐",
                "계속",
                "판단",
                "clean",
                "cleanup",
                "dedupe",
                "continue",
                "proceed",
                "apply",
                "resolve",
            )
        )

    def _secretary_user_requested_operational_change(self, prompt: str) -> bool:
        lowered = prompt.lower()
        action_intent = any(
            keyword in lowered
            for keyword in (
                "삭제",
                "제거",
                "폐기",
                "닫아",
                "닫고",
                "종료",
                "완료 처리",
                "정리",
                "무시",
                "보관",
                "archive",
                "retire",
                "delete",
                "remove",
                "close",
                "discard",
            )
        )
        target_intent = bool(self._extract_jira_keys(prompt)) or any(
            keyword in lowered
            for keyword in (
                "티켓",
                "서브태스크",
                "작업",
                "제안",
                "민감 산출물",
                "request task",
                "suggestion",
                "subtask",
                "ticket",
            )
        )
        return action_intent and target_intent

    def _recent_secretary_conversation_mentions_operator_suggestions(self, limit: int = 8) -> bool:
        memory = self._office_secretary_conversation_memory(recent_limit=max(limit, SECRETARY_MEMORY_RECENT_MESSAGE_LIMIT))
        return self._text_mentions_operator_suggestions(str(memory.get("compressed_context") or ""))

    def _is_direct_requeue_secretary_request(self, prompt: str, jira_keys: List[str]) -> bool:
        if len(jira_keys) != 1:
            return False
        lowered = prompt.lower()
        has_requeue_intent = any(keyword in lowered for keyword in ("재작업", "requeue", "다시 작업", "다시 진행"))
        if not has_requeue_intent:
            return False
        analysis_or_fix_keywords = (
            "분석",
            "원인",
            "이유",
            "왜",
            "파악",
            "확인",
            "해결",
            "조치",
            "수정",
            "고쳐",
            "문제",
            "컨플릭트",
            "충돌",
            "진행되지",
            "반복",
            "지속",
            "최신 변경사항",
            "실질적으로",
        )
        return not any(keyword in lowered for keyword in analysis_or_fix_keywords)

    def confirm_office_command(self, command_id: str, actor: str = "gui") -> Dict[str, Any]:
        normalized = command_id.strip().lower()
        office_actor = f"{actor}:office-secretary"
        if normalized == "run-once":
            run = self.start_run_once(actor=office_actor)
            return {
                "status": "executed",
                "message": f"run-once를 시작했습니다. run #{run.run_id}",
                "link": f"/runs/{run.run_id}",
                "state": self.office_state(),
            }
        if normalized == "backfill-pr-reviews":
            posted = self.backfill_pr_reviews(actor=office_actor)
            return {
                "status": "executed",
                "message": f"PR 리뷰 백필을 완료했습니다. 게시된 리뷰: {posted}건",
                "link": "/requests",
                "state": self.office_state(),
            }
        if normalized == "recover-stale":
            count = self.recover_stale_running(actor=office_actor)
            return {
                "status": "executed",
                "message": f"멈춘 작업 흔적 {count}건을 복구했습니다.",
                "link": "/requests",
                "state": self.office_state(),
            }
        raise CommandError(f"Unknown office command: {command_id}")

    def _office_secretary_autonomy_response(self, prompt: str, actor: str) -> Optional[Dict[str, Any]]:
        if not self._looks_like_secretary_autonomy_request(prompt):
            return None
        mode = self._parse_secretary_autonomy_mode(prompt)
        return {
            "status": "answered",
            "message": (
                f"현재 비서 권한은 `{self.config.office_secretary_autonomy}`입니다.\n\n"
                "권한 변경은 대화 명령이 아니라 비서 패널 상단의 `비서 권한` 드롭다운에서 처리합니다. "
                "`auto_apply`를 선택하면 적용 전 경고 확인이 한 번 더 표시됩니다."
                + (f"\n\n선택하려던 권한: `{mode}`" if mode else "")
            ),
            "state": self.office_state(),
        }

    def _looks_like_secretary_autonomy_request(self, prompt: str) -> bool:
        lowered = prompt.lower()
        mentions_secretary = any(keyword in lowered for keyword in ("비서", "secretary"))
        mentions_autonomy = any(keyword in lowered for keyword in ("권한", "자율", "autonomy", "auto_apply", "자동 적용"))
        if not mentions_secretary or not mentions_autonomy:
            return False
        return any(
            keyword in lowered
            for keyword in (
                "설정",
                "변경",
                "바꿔",
                "올려",
                "낮춰",
                "켜",
                "꺼",
                "현재",
                "뭐",
                "알려",
                "set",
                "change",
            )
        )

    def _parse_secretary_autonomy_mode(self, prompt: str) -> str:
        lowered = prompt.lower()
        if any(
            keyword in lowered
            for keyword in (
                "auto_apply",
                "auto apply",
                "자동 적용",
                "최대",
                "최고",
                "완전 자유",
                "자유롭게",
                "풀권한",
                "풀 권한",
            )
        ):
            return "auto_apply"
        if any(keyword in lowered for keyword in ("proposal", "제안만", "제안 모드", "승인 대기", "말 승인")):
            return "proposal"
        if any(keyword in lowered for keyword in ("draft", "초안", "기본", "사람 승인", "검토 후 적용")):
            return "draft"
        return ""

    def _set_office_secretary_autonomy(self, mode: str, actor: str) -> None:
        self.update_runtime_overrides({"OFFICE_SECRETARY_AUTONOMY": mode}, actor=actor)

    def _office_secretary_autonomy_changed_message(self, mode: str) -> str:
        descriptions = {
            "proposal": "비서는 변경 방향만 제안하고, 사용자가 말로 승인해야 유지보수 패치 초안을 만듭니다.",
            "draft": "비서는 유지보수 패치 초안을 만들 수 있지만, 원본 코드 적용은 사람이 승인합니다.",
            "auto_apply": "제가 만든 유지보수 패치가 검증을 통과하면 사람의 최종 승인 없이 원본 코드에 자동 적용됩니다.",
        }
        return f"비서 권한을 `{mode}`로 변경했습니다.\n{descriptions.get(mode, '')}"

    def _office_secretary_profile_changed_message(self, profile: str) -> str:
        descriptions = {
            "fast": "빠른 응답 모드입니다. 간단한 상태 확인은 빠르지만 깊은 장애 분석 품질은 낮아질 수 있습니다.",
            "balanced": "균형 모드입니다. 일반 운영 대화에서 속도와 판단 품질을 함께 봅니다.",
            "advanced": "고급 파트너 모드입니다. 장애 분석과 유지보수 판단을 위해 강한 모델과 높은 추론을 사용합니다.",
            "custom": "사용자 지정 모드입니다. Settings의 비서 모델명, reasoning, timeout 값을 그대로 사용합니다.",
        }
        return f"비서 모델 프로필을 `{profile}`로 변경했습니다.\n{descriptions.get(profile, '')}"

    def _office_employee_registry(self, ai_overview: List[AIOverviewEntry]) -> List[Dict[str, Any]]:
        include_builtins = self.config.office_provider_mode != "empty"
        definitions = list_provider_definitions(self.config.provider_registry_path, include_builtins=include_builtins)
        ai_overview_map = {item.key: item for item in ai_overview}
        env = build_execution_env()
        command_paths = {
            "codex": self.orchestrator.planner.which() or "",
            "claude": self.orchestrator.claude.which() or "",
            "gemini": "GEMINI_API_KEY" if self.config.gemini_configured else "",
        }
        employees = []
        for definition in definitions:
            if definition.key in ai_overview_map:
                item = ai_overview_map[definition.key]
                employees.append(
                    {
                        "key": item.key,
                        "name": item.name,
                        "registered": item.registered,
                        "current_status": item.current_status,
                        "model_label": item.model_label,
                        "token_status": item.token_status,
                        "notes": item.notes,
                        "roles": list(item.roles),
                        "cooldown_until": item.cooldown_until,
                        "usage_link_url": item.usage_link_url,
                        "usage_link_label": item.usage_link_label,
                        "command_path": command_paths.get(item.key, ""),
                        "kind": "cli" if item.key in {"codex", "claude"} else "api",
                        "source": definition.source,
                        "provider_type": definition.provider_type,
                        "capabilities": list(definition.capabilities),
                        "runtime_worker_supported": item.key in OFFICE_WORKER_PROVIDERS,
                    }
                )
                continue
            employees.append(self._office_employee_from_provider(definition, env))
        return employees

    def _office_roles(self, employees: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        employee_map = {str(item["key"]): item for item in employees}
        role_assignment_rows = self.state.list_office_role_assignments()
        assignments = {
            str(row["role_key"]): str(row["employee_key"])
            for row in role_assignment_rows
        }
        fallback_assignments = {
            str(row["role_key"]): str(row["fallback_employee_key"] or "")
            for row in role_assignment_rows
        }
        roles = []
        empty_provider_mode = self.config.office_provider_mode == "empty"
        for role in OFFICE_ROLE_DEFINITIONS:
            role_key = str(role["key"])
            allowed_employee_keys = self._office_allowed_employee_keys(role_key, employees)
            employee_key = assignments.get(role_key, "" if empty_provider_mode else str(role["default_employee"]))
            if employee_key not in set(allowed_employee_keys):
                employee_key = "" if empty_provider_mode else (
                    str(role["default_employee"]) if str(role["default_employee"]) in allowed_employee_keys else ""
                )
            if not employee_key and allowed_employee_keys and not empty_provider_mode:
                employee_key = allowed_employee_keys[0]
            employee = employee_map.get(employee_key, {})
            fallback_employee_key = fallback_assignments.get(role_key, "")
            if fallback_employee_key == employee_key or fallback_employee_key not in set(allowed_employee_keys):
                fallback_employee_key = ""
            fallback_employee = employee_map.get(fallback_employee_key, {})
            roles.append(
                {
                    "key": role_key,
                    "name": str(role["name"]),
                    "description": str(role["description"]),
                    "employee_key": employee_key,
                    "employee_name": str(employee.get("name") or employee_key or "미배정"),
                    "fallback_employee_key": fallback_employee_key,
                    "fallback_employee_name": str(fallback_employee.get("name") or fallback_employee_key or "없음"),
                    "allowed_employee_keys": list(allowed_employee_keys),
                    "runtime_bound": bool(role["runtime_bound"]),
                    "runtime_note": self._office_role_runtime_note(role_key, employee_key, fallback_employee_key),
                }
            )
        return roles

    def _office_employee_from_provider(self, provider: ProviderDefinition, env: Dict[str, str]) -> Dict[str, Any]:
        command_path = resolve_command_path(provider.command, env.get("PATH", ""))
        registered = False
        current_status = "설정 필요"
        model_label = provider.model or provider.provider_type
        token_status = "미확인"
        if provider.provider_type in {"custom_cli", "local_cli", "builtin_cli"}:
            registered = bool(command_path)
            current_status = "사용 가능" if registered else "명령어 없음"
            model_label = provider.model or command_path or provider.command or "command not configured"
            token_status = "CLI"
        elif provider.provider_type in {"openai_compatible", "builtin_api"}:
            api_key_configured = bool(provider.api_key_env and env.get(provider.api_key_env))
            base_configured = bool(provider.base_url or (provider.base_url_env and env.get(provider.base_url_env)))
            registered = api_key_configured and (provider.provider_type != "openai_compatible" or base_configured)
            current_status = "사용 가능" if registered else "API 설정 필요"
            model_label = provider.model or provider.base_url or provider.base_url_env or provider.api_key_env or provider.provider_type
            token_status = provider.api_key_env or "API"
        roles = list(provider.roles) or (["자리 배정 가능"] if registered else ["연결 확인 필요"])
        if provider.key not in OFFICE_WORKER_PROVIDERS and registered:
            roles.append("Worker adapter 별도 필요")
        return {
            "key": provider.key,
            "name": provider.name,
            "registered": registered,
            "current_status": current_status,
            "model_label": model_label,
            "token_status": token_status,
            "notes": provider.notes or "사용자가 provider registry에 추가한 AI입니다.",
            "roles": roles,
            "cooldown_until": "",
            "usage_link_url": "",
            "usage_link_label": "",
            "command_path": command_path,
            "kind": self._office_provider_kind(provider.provider_type),
            "source": provider.source,
            "provider_type": provider.provider_type,
            "capabilities": list(provider.capabilities),
            "runtime_worker_supported": provider.key in OFFICE_WORKER_PROVIDERS,
        }

    def _office_provider_kind(self, provider_type: str) -> str:
        if provider_type in {"custom_cli", "builtin_cli"}:
            return "cli"
        if provider_type == "local_cli":
            return "local"
        if provider_type in {"openai_compatible", "builtin_api"}:
            return "api"
        return "ai"

    def _office_allowed_employee_keys(self, role_key: str, employees: List[Dict[str, Any]]) -> List[str]:
        if not self._office_role_definition(role_key):
            return []
        return [str(employee["key"]) for employee in employees if bool(employee.get("registered"))]

    def _office_role_runtime_note(self, role_key: str, employee_key: str, fallback_employee_key: str = "") -> str:
        if role_key == "worker" and employee_key and employee_key not in OFFICE_WORKER_PROVIDERS:
            return "이 AI는 오피스 역할에는 배정되지만, 실제 run-once worker 실행에는 아직 adapter 연결이 필요합니다."
        if role_key == "worker" and fallback_employee_key and fallback_employee_key not in OFFICE_WORKER_PROVIDERS:
            return "유사시 담당 AI는 오피스 역할에는 배정되지만, 실제 run-once worker fallback에는 아직 adapter 연결이 필요합니다."
        return ""

    def _office_role_definition(self, role_key: str) -> Optional[Dict[str, Any]]:
        normalized = role_key.strip().lower()
        for role in OFFICE_ROLE_DEFINITIONS:
            if role["key"] == normalized:
                return dict(role)
        return None

    def _apply_worker_role_assignment(self, employee_key: str, fallback_employee_key: str = "", actor: str = "gui") -> None:
        current = [provider for provider in self.config.worker_provider_priority if provider in OFFICE_WORKER_PROVIDERS]
        if not current:
            current = list(OFFICE_WORKER_PROVIDERS)
        priority = [
            provider
            for provider in (employee_key, fallback_employee_key)
            if provider in OFFICE_WORKER_PROVIDERS
        ]
        if not priority:
            return
        priority = list(dict.fromkeys(priority))
        priority.extend(provider for provider in current if provider not in priority)
        priority.extend(provider for provider in OFFICE_WORKER_PROVIDERS if provider not in priority)
        self.update_runtime_overrides({"WORKER_PROVIDER_PRIORITY": ",".join(priority)}, actor=actor)

    def _office_request_counts(self, request_tasks: Dict[str, Any]) -> Dict[str, int]:
        return {
            "manual_attention": len(request_tasks["manual_attention_parents"]) + len(request_tasks["manual_attention_subtasks"]),
            "pr_review": len(request_tasks["pr_review_requests"]),
            "sensitive_output": len(request_tasks["sensitive_output_approvals"]),
            "operator_suggestions": len(request_tasks["operator_suggestions"]),
            "maintenance_requests": len(request_tasks["maintenance_requests"]),
            "manual_handoffs": len(request_tasks["active_manual_handoffs"]),
            "dependency_approvals": len(request_tasks["dependency_approvals"]),
        }

    def _office_planning_board(self) -> Dict[str, Any]:
        parents = self.list_parent_views()
        subtasks = self.list_subtask_views()
        parent_map = {item.jira_key: item for item in parents}
        columns: List[Dict[str, Any]] = [
            {"key": "backlog", "label": "Backlog", "description": "아직 계획 수립 또는 분해가 필요한 작업", "cards": []},
            {"key": "ready", "label": "Ready", "description": "AI 직원이 집어갈 수 있는 실행 대기 작업", "cards": []},
            {"key": "working", "label": "Working", "description": "현재 실행 중이거나 재작업 중인 작업", "cards": []},
            {"key": "review", "label": "Review", "description": "PR, 프리뷰, 산출물 검토가 필요한 작업", "cards": []},
            {"key": "blocked", "label": "Blocked", "description": "의존성, 충돌, 사람 승인 때문에 멈춘 작업", "cards": []},
            {"key": "done", "label": "Done", "description": "완료되어 다음 작업의 기반이 되는 작업", "cards": []},
        ]
        column_map = {item["key"]: item for item in columns}
        subtask_cards: List[Dict[str, Any]] = []
        for item in subtasks:
            column_key = self._office_planning_column_for_subtask(item)
            parent = parent_map.get(item.parent_jira_key)
            card = {
                "kind": "subtask",
                "key": item.jira_key,
                "title": item.title,
                "status": item.status,
                "parent_key": item.parent_jira_key,
                "parent_summary": parent.summary if parent else "",
                "dependencies": list(item.dependencies),
                "dependency_count": len(item.dependencies),
                "pr_url": item.pr_url,
                "preview_supported": bool(item.preview_supported),
                "last_error": item.last_error[:600],
                "href": f"/subtasks/{item.jira_key}",
            }
            column_map[column_key]["cards"].append(card)
            subtask_cards.append(card)
        parent_cards: List[Dict[str, Any]] = []
        for parent in parents:
            parent_subtasks = [item for item in subtasks if item.parent_jira_key == parent.jira_key]
            blocked_count = sum(1 for item in parent_subtasks if self._office_planning_column_for_subtask(item) == "blocked")
            review_count = sum(1 for item in parent_subtasks if self._office_planning_column_for_subtask(item) == "review")
            working_count = sum(1 for item in parent_subtasks if self._office_planning_column_for_subtask(item) == "working")
            parent_cards.append(
                {
                    "kind": "parent",
                    "key": parent.jira_key,
                    "title": parent.summary,
                    "phase": parent.phase,
                    "stage": self._office_planning_stage_for_parent(parent),
                    "repo": parent.repo,
                    "base_branch": parent.base_branch,
                    "subtask_count": parent.subtask_count,
                    "ready_subtask_count": parent.ready_subtask_count,
                    "blocked_count": blocked_count,
                    "review_count": review_count,
                    "working_count": working_count,
                    "latest_plan_summary": parent.latest_plan_summary,
                    "last_error": parent.last_error,
                    "href": f"/parents/{parent.jira_key}",
                }
            )
        parent_columns: List[Dict[str, Any]] = [
            {"key": "backlog", "label": "Backlog", "description": "아직 실행 계획이 구체화되지 않은 부모 작업", "cards": []},
            {"key": "ready", "label": "Ready", "description": "실행 가능한 계획이 준비된 부모 작업", "cards": []},
            {"key": "working", "label": "Working", "description": "현재 서브태스크 실행이 진행 중인 부모 작업", "cards": []},
            {"key": "review", "label": "Review", "description": "결과 검토 또는 사람 확인이 필요한 부모 작업", "cards": []},
            {"key": "blocked", "label": "Blocked", "description": "의존성, 승인, 실패 때문에 대기 중인 부모 작업", "cards": []},
            {"key": "done", "label": "Done", "description": "완료된 부모 작업", "cards": []},
        ]
        parent_column_map = {item["key"]: item for item in parent_columns}
        for parent_card in parent_cards:
            stage = str(parent_card.get("stage") or "backlog")
            parent_column_map.get(stage, parent_column_map["backlog"])["cards"].append(parent_card)
        dependency_edges = []
        known_subtasks = {item.jira_key for item in subtasks}
        for item in subtasks:
            for dependency in item.dependencies[:12]:
                dependency_edges.append(
                    {
                        "from": str(dependency),
                        "to": item.jira_key,
                        "external": str(dependency) not in known_subtasks,
                    }
                )
        return {
            "mode": "office_native",
            "connector_note": (
                "Jira/GitHub는 외부 동기화 커넥터로 유지하고, 계획/상태 판단은 AI Office Planning Room에서 먼저 확인합니다."
            ),
            "connectors": {
                "jira": bool(self.config.jira_base_url or self.config.jira_api_base_url),
                "github": bool(self.config.github_repository),
            },
            "summary": {
                "parent_count": len(parents),
                "subtask_count": len(subtasks),
                "blocked_count": len(column_map["blocked"]["cards"]),
                "review_count": len(column_map["review"]["cards"]),
                "working_count": len(column_map["working"]["cards"]),
            },
            "parents": parent_cards[:80],
            "subtasks": subtask_cards[:160],
            "parent_columns": parent_columns,
            "columns": columns,
            "dependency_edges": dependency_edges[:120],
            "links": {
                "planning": "/planning",
                "parents": "/parents",
                "subtasks": "/subtasks",
                "requests": "/requests",
            },
        }

    def _office_planning_column_for_subtask(self, item: SubtaskView) -> str:
        status = item.status.strip().lower()
        if status in {self.config.jira_subtask_done_status.lower(), "done", "end", "complete", "completed", "merged"}:
            return "done"
        if status in {self.config.jira_subtask_pr_opened_status.lower(), "review", "ready for review", "pr opened"}:
            return "review"
        if status in {self.config.jira_subtask_running_status.lower(), "working", "running", "in progress"}:
            return "working"
        if status in {self.config.jira_subtask_blocked_status.lower(), "blocked", "failed", "failure"}:
            return "blocked"
        if status in {self.config.jira_subtask_wait_status.lower(), "wait", "waiting"}:
            return "blocked" if item.dependencies else "ready"
        if item.dependencies:
            return "ready"
        return "ready" if item.status else "backlog"

    def _office_planning_stage_for_parent(self, item: ParentView) -> str:
        phase = item.phase.strip().lower()
        if phase in {self.config.jira_parent_done_status.lower(), "done", "end", "complete", "completed"}:
            return "done"
        if phase in {self.config.jira_parent_review_status.lower(), "review", "ready for human review"}:
            return "review"
        if phase in {self.config.jira_parent_in_execution_status.lower(), "in execution", "working", "running"}:
            return "working"
        if phase in {self.config.jira_parent_wait_status.lower(), "wait", "blocked", "failed"}:
            return "blocked"
        if phase in {self.config.jira_parent_planned_status.lower(), "planned", "ready"}:
            return "ready"
        return "backlog"

    def create_planning_parent(
        self,
        *,
        jira_key: str,
        summary: str,
        description: str = "",
        acceptance: str = "",
        labels: str = "",
        repo: str = "",
        base_branch: str = "",
        phase: str = "",
        actor: str = "gui",
    ) -> str:
        key = self._normalize_planning_key(jira_key) or self._next_office_issue_key()
        if self.state.get_ticket(key) is not None or self.state.get_subtask(key) is not None:
            raise CommandError(f"이미 존재하는 작업 키입니다: {key}")
        title = summary.strip()
        if not title:
            raise CommandError("부모 작업 제목을 입력해주십시오.")
        selected_repo = repo.strip() or self.config.github_repository
        selected_base_branch = base_branch.strip() or self.config.default_base_branch
        selected_phase = phase.strip() or self.config.jira_parent_planned_status
        label_items = self._planning_items(labels, split_commas=True)
        acceptance_items = self._planning_items(acceptance)
        self.state.upsert_ticket(
            key,
            f"office:{key}",
            title,
            selected_phase,
            selected_repo,
            selected_base_branch,
            label_items,
            last_event="Created from AI Office Planning Room.",
            last_error="",
        )
        self.state.update_ticket_planning_fields(
            key,
            summary=title,
            phase=selected_phase,
            repo=selected_repo,
            base_branch=selected_base_branch,
            labels=label_items,
            description=description.strip(),
            acceptance=acceptance_items,
        )
        self._log_action(
            "planning_parent_create",
            "ticket",
            key,
            "success",
            actor,
            {"summary": title, "repo": selected_repo, "base_branch": selected_base_branch},
        )
        return key

    def update_planning_parent(
        self,
        jira_key: str,
        *,
        summary: str = "",
        description: str = "",
        acceptance: str = "",
        labels: str = "",
        repo: str = "",
        base_branch: str = "",
        phase: str = "",
        actor: str = "gui",
    ) -> str:
        key = self._require_existing_parent_key(jira_key)
        row = self.state.get_ticket(key)
        if row is None:
            raise CommandError(f"Unknown ticket: {key}")
        current_labels = self._json_load(str(row["labels_json"] or ""), [])
        current_acceptance = self._json_load(str(self._row_value(row, "acceptance_json", "[]") or "[]"), [])
        next_summary = summary.strip() or str(row["summary"])
        next_description = description.strip() or str(self._row_value(row, "description", "") or "")
        next_acceptance = self._planning_items(acceptance) if acceptance.strip() else current_acceptance
        next_labels = self._planning_items(labels, split_commas=True) if labels.strip() else current_labels
        next_repo = repo.strip() or str(row["repo"])
        next_base_branch = base_branch.strip() or str(row["base_branch"])
        next_phase = phase.strip() or str(row["phase"])
        self.state.update_ticket_planning_fields(
            key,
            summary=next_summary,
            phase=next_phase,
            repo=next_repo,
            base_branch=next_base_branch,
            labels=next_labels,
            description=next_description,
            acceptance=next_acceptance,
        )
        self._log_action(
            "planning_parent_update",
            "ticket",
            key,
            "success",
            actor,
            {"summary": next_summary, "phase": next_phase},
        )
        return key

    def create_planning_subtask(
        self,
        *,
        parent_key: str,
        jira_key: str,
        title: str,
        description: str,
        acceptance: str = "",
        allowed_paths: str = "",
        tests: str = "",
        dependencies: str = "",
        repo: str = "",
        base_branch: str = "",
        status: str = "",
        actor: str = "gui",
    ) -> str:
        parent = self.state.get_ticket(self._require_existing_parent_key(parent_key))
        if parent is None:
            raise CommandError(f"Unknown parent ticket: {parent_key}")
        key = self._normalize_planning_key(jira_key) or self._next_office_issue_key()
        if self.state.get_ticket(key) is not None or self.state.get_subtask(key) is not None:
            raise CommandError(f"이미 존재하는 작업 키입니다: {key}")
        clean_title = title.strip()
        clean_description = description.strip()
        if not clean_title:
            raise CommandError("서브태스크 제목을 입력해주십시오.")
        if not clean_description:
            raise CommandError("서브태스크 지시사항을 입력해주십시오.")
        dependency_keys = self._planning_dependency_keys(dependencies)
        if key in dependency_keys:
            raise CommandError("서브태스크는 자기 자신을 선행 작업으로 가질 수 없습니다.")
        acceptance_items = self._planning_items(acceptance) or ["요청된 변경이 반영되고 검증 가능한 결과가 남는다."]
        allowed_path_items = self._planning_items(allowed_paths, split_commas=True)
        test_items = self._planning_items(tests)
        plan = SubtaskPlan(
            title=clean_title,
            description=clean_description,
            acceptance_criteria=acceptance_items,
            allowed_paths=allowed_path_items,
            test_commands=test_items,
            dependencies=dependency_keys,
        )
        branch_name = self.orchestrator._branch_name(key, clean_title)
        siblings = self.state.list_subtasks_for_parent(str(parent["jira_key"]))
        next_position = max((int(item["plan_position"] or 0) for item in siblings), default=0) + 1
        self.state.save_subtask(
            jira_key=key,
            parent_jira_key=str(parent["jira_key"]),
            title=clean_title,
            description=self.orchestrator._encode_subtask_storage(plan),
            status=status.strip() or self.config.jira_subtask_queued_status,
            repo=repo.strip() or str(parent["repo"] or self.config.github_repository),
            base_branch=base_branch.strip() or str(parent["base_branch"] or self.config.default_base_branch),
            branch_name=branch_name,
            worktree_path=str(self.orchestrator.git.worktree_path_for(branch_name)),
            allowed_paths=allowed_path_items,
            tests=test_items,
            acceptance=acceptance_items,
            dependencies=dependency_keys,
            plan_position=next_position,
        )
        self._log_action(
            "planning_subtask_create",
            "subtask",
            key,
            "success",
            actor,
            {"parent_key": str(parent["jira_key"]), "title": clean_title, "dependencies": dependency_keys},
        )
        return key

    def update_planning_subtask(
        self,
        jira_key: str,
        *,
        title: str = "",
        description: str = "",
        acceptance: str = "",
        allowed_paths: str = "",
        tests: str = "",
        dependencies: str = "",
        status: str = "",
        actor: str = "gui",
    ) -> str:
        key = self._require_existing_subtask_key(jira_key)
        row = self.state.get_subtask(key)
        if row is None:
            raise CommandError(f"Unknown subtask: {key}")
        if int(row["pr_number"] or 0) or str(row["pr_url"] or "").strip():
            raise CommandError("PR이 연결된 서브태스크는 기획 콘솔에서 직접 덮어쓸 수 없습니다. 대화 이어받기나 재작업 지시를 사용해주십시오.")
        current_description, metadata = self.orchestrator._decode_subtask_storage(str(row["description"] or ""))
        next_title = title.strip() or str(row["title"])
        next_description = description.strip() or current_description
        current_acceptance = self._json_load(str(row["acceptance_json"] or ""), [])
        current_allowed_paths = self._json_load(str(row["allowed_paths_json"] or ""), [])
        current_tests = self._json_load(str(row["tests_json"] or ""), [])
        current_dependencies = self._json_load(str(row["dependencies_json"] or ""), [])
        next_acceptance = self._planning_items(acceptance) if acceptance.strip() else current_acceptance
        next_allowed_paths = self._planning_items(allowed_paths, split_commas=True) if allowed_paths.strip() else current_allowed_paths
        next_tests = self._planning_items(tests) if tests.strip() else current_tests
        next_dependencies = self._planning_dependency_keys(dependencies) if dependencies.strip() else current_dependencies
        if key in next_dependencies:
            raise CommandError("서브태스크는 자기 자신을 선행 작업으로 가질 수 없습니다.")
        plan = SubtaskPlan(
            title=next_title,
            description=next_description,
            acceptance_criteria=next_acceptance,
            task_profile=str(metadata.get("task_profile") or "code_change"),
            task_profile_version=int(metadata.get("task_profile_version") or 1),
            deliverable_type=str(metadata.get("deliverable_type") or "") or None,
            task_scope=TaskScope.from_dict(metadata.get("task_scope") or {}),
            allowed_paths=next_allowed_paths,
            test_commands=next_tests,
            dependencies=next_dependencies,
            dependency_completion_mode=str(metadata.get("dependency_completion_mode") or "review"),
            execution_mode=str(metadata.get("execution_mode") or "claude_code"),
            image_prompt=str(metadata.get("image_prompt") or "") or None,
            image_output_path=str(metadata.get("image_output_path") or "") or None,
            image_size=str(metadata.get("image_size") or "auto"),
            image_quality=str(metadata.get("image_quality") or "auto"),
            image_background=str(metadata.get("image_background") or "auto"),
            image_output_format=str(metadata.get("image_output_format") or "png"),
        )
        self.state.update_subtask_plan(
            key,
            title=next_title,
            description=self.orchestrator._encode_subtask_storage(plan),
            allowed_paths=next_allowed_paths,
            tests=next_tests,
            acceptance=next_acceptance,
            dependencies=next_dependencies,
        )
        next_status = status.strip()
        if next_status and next_status != str(row["status"]):
            self.state.update_subtask_status(key, next_status, last_error="")
        self._log_action(
            "planning_subtask_update",
            "subtask",
            key,
            "success",
            actor,
            {"title": next_title, "status": next_status or str(row["status"])},
        )
        return key

    def _normalize_planning_key(self, raw_key: str) -> str:
        key = str(raw_key or "").strip().upper()
        if not key:
            return ""
        if not re.fullmatch(r"[A-Z][A-Z0-9]+-\d+", key):
            raise CommandError("작업 키는 TASK-70, OFFICE-1 같은 형식이어야 합니다.")
        return key

    def _require_existing_parent_key(self, raw_key: str) -> str:
        key = self._normalize_planning_key(raw_key)
        if not key or self.state.get_ticket(key) is None:
            raise CommandError(f"부모 작업을 찾을 수 없습니다: {raw_key}")
        return key

    def _require_existing_subtask_key(self, raw_key: str) -> str:
        key = self._normalize_planning_key(raw_key)
        if not key or self.state.get_subtask(key) is None:
            raise CommandError(f"서브태스크를 찾을 수 없습니다: {raw_key}")
        return key

    def _next_office_issue_key(self) -> str:
        highest = 0
        for row in [*self.state.list_tickets(), *self.state.list_subtasks()]:
            match = re.fullmatch(r"OFFICE-(\d+)", str(row["jira_key"] or "").strip().upper())
            if match:
                highest = max(highest, int(match.group(1)))
        return f"OFFICE-{highest + 1}"

    def _planning_items(self, text: str, *, split_commas: bool = False) -> List[str]:
        if not str(text or "").strip():
            return []
        pattern = r"[\n,]+" if split_commas else r"\n+"
        items: List[str] = []
        for raw_item in re.split(pattern, str(text)):
            item = raw_item.strip().lstrip("-*").strip()
            if item and item not in items:
                items.append(item)
        return items

    def _planning_dependency_keys(self, text: str) -> List[str]:
        keys: List[str] = []
        for item in self._planning_items(text, split_commas=True):
            key = self._normalize_planning_key(item)
            if key and key not in keys:
                keys.append(key)
        return keys

    def _office_request_cards(self, request_tasks: Dict[str, Any]) -> List[Dict[str, Any]]:
        cards: List[Dict[str, Any]] = []
        for item in request_tasks["manual_attention_parents"]:
            cards.append(
                {
                    "category": "manual_attention",
                    "label": "수동 조치 필요",
                    "key": item.jira_key,
                    "title": item.summary,
                    "detail": item.last_error or item.phase,
                    "status": item.phase,
                    "href": f"/requests#manual-parent-{item.jira_key}",
                    "urgency": "high",
                }
            )
        for item in request_tasks["manual_attention_subtasks"]:
            cards.append(self._office_subtask_card("manual_attention", "수동 조치 필요", item, "high"))
        for item in request_tasks["pr_review_requests"]:
            card = self._office_subtask_card("pr_review", "PR 검토 요청", item, "medium")
            card["pr_url"] = item.pr_url
            card["preview_supported"] = bool(item.preview_supported)
            card["preview_url"] = item.preview_url
            cards.append(card)
        for item in request_tasks["sensitive_output_approvals"]:
            cards.append(
                {
                    "category": "sensitive_output",
                    "label": "민감 산출물 승인",
                    "key": f"SO-{item.request_id}",
                    "title": item.target_path,
                    "detail": item.request_reason,
                    "status": item.status,
                    "href": f"/requests#sensitive-output-{item.request_id}",
                    "urgency": "high",
                    "subtask_key": item.subtask_key,
                }
            )
        for item in request_tasks["operator_suggestions"]:
            cards.append(
                {
                    "category": "operator_suggestions",
                    "label": "에이전트 제안",
                    "key": f"SUG-{item.suggestion_id}",
                    "title": item.title,
                    "detail": item.suggested_action or item.details,
                    "status": item.category,
                    "href": f"/requests#operator-suggestion-{item.suggestion_id}",
                    "urgency": "low",
                    "subtask_key": item.subtask_key,
                }
            )
        for item in request_tasks["maintenance_requests"]:
            cards.append(
                {
                    "category": "maintenance_requests",
                    "label": "유지보수 패치",
                    "key": f"MAINT-{item.request_id}",
                    "title": item.title,
                    "detail": item.diagnosis or item.request_text,
                    "status": item.status,
                    "href": f"/requests#maintenance-request-{item.request_id}",
                    "urgency": "high" if item.status == "pending_approval" else "medium",
                }
            )
        for item in request_tasks["active_manual_handoffs"]:
            cards.append(
                {
                    "category": "manual_handoffs",
                    "label": "대화형 수동 개입",
                    "key": f"HANDOFF-{item.handoff_id}",
                    "title": item.title,
                    "detail": item.prompt_text,
                    "status": item.status,
                    "href": f"/requests#manual-handoff-{item.handoff_id}",
                    "urgency": "medium",
                    "subtask_key": item.subtask_key,
                }
            )
        for item in request_tasks["dependency_approvals"]:
            cards.append(
                {
                    "category": "dependency_approvals",
                    "label": "Dependency 승인",
                    "key": f"DEP-{item.suggestion_id}",
                    "title": f"{item.blocked_issue} blocked by {item.blocking_issue}",
                    "detail": item.reason,
                    "status": f"confidence {item.confidence:.2f}",
                    "href": f"/requests#dependency-approval-{item.suggestion_id}",
                    "urgency": "medium",
                }
            )
        return cards

    def _office_subtask_card(self, category: str, label: str, item: SubtaskView, urgency: str) -> Dict[str, Any]:
        return {
            "category": category,
            "label": label,
            "key": item.jira_key,
            "title": item.title,
            "detail": item.last_error or item.latest_worker_summary or item.status,
            "status": item.status,
            "href": f"/requests#{category}-{item.jira_key}",
            "urgency": urgency,
            "subtask_key": item.jira_key,
        }

    def _extract_jira_key(self, text: str) -> str:
        keys = self._extract_jira_keys(text)
        return keys[0] if keys else ""

    def _extract_jira_keys(self, text: str) -> List[str]:
        keys: List[str] = []

        def add_key(value: str) -> None:
            if value not in keys:
                keys.append(value)

        upper_text = text.upper()
        for match in re.finditer(r"(?<![A-Z0-9])([A-Z][A-Z0-9]+-\d+)(?![A-Z0-9])", upper_text):
            key = match.group(1)
            add_key(key)
        shorthand_pattern = re.compile(
            r"(?<![A-Z0-9])([A-Z][A-Z0-9]+)-(\d+)((?:\s*(?:,|/|&|AND|와|과|및)\s*\d+)+)",
            re.IGNORECASE,
        )
        for match in shorthand_pattern.finditer(upper_text):
            prefix = match.group(1)
            for number in re.findall(r"\d+", match.group(3)):
                add_key(f"{prefix}-{number}")
        return keys

    def _office_secretary_status_summary(self) -> str:
        state = self.office_state()
        metrics = state["metrics"]
        run = state["run"]["active"]
        active_run = f"현재 run #{run['run_id']}이 실행 중입니다." if run else "현재 실행 중인 run-once는 없습니다."
        return (
            f"{active_run} 사용자 요청 서류는 {metrics['request_tasks']}건이고, "
            f"PR 검토 대기는 {metrics['pr_review_backlog']}건, stale running은 {metrics['stale_running']}건입니다. "
            "자세한 처리는 Request Task List 또는 관리 콘솔에서 이어갈 수 있습니다."
        )

    def _office_secretary_ai_answer(self, prompt: str, actor: str = "gui") -> Dict[str, Any]:
        if not self.orchestrator.planner.which():
            return self._office_secretary_ai_unavailable_response(
                "Codex CLI를 찾지 못해 운영 분석 비서를 호출할 수 없습니다."
            )
        context = self._office_secretary_ai_context(prompt)
        try:
            answer, execution = self.orchestrator.planner.answer_office_secretary(
                prompt,
                context,
                self.config.app_root,
                timeout_seconds=min(self.config.codex_exec_timeout_seconds, 180),
            )
        except CommandError as exc:
            self._log_action(
                "office_secretary_ai_answer",
                "office_secretary",
                "codex",
                "failed",
                actor,
                {"error": str(exc), "prompt": prompt[:500]},
            )
            return self._office_secretary_ai_unavailable_response(str(exc))
        self._log_action(
            "office_secretary_ai_answer",
            "office_secretary",
            "codex",
            "success",
            actor,
            {
                "prompt": prompt[:500],
                "stderr_preview": execution.stderr[:1000],
                "context_jira_keys": [item["jira_key"] for item in context.get("mentioned_subtasks", [])],
            },
        )
        return {
            "status": "answered",
            "message": answer,
            "state": self.office_state(),
            "links": [
                {"label": "Request Task List", "href": "/requests"},
                {"label": "Dashboard", "href": "/dashboard"},
                {"label": "Runs", "href": "/runs"},
            ],
        }

    def _office_secretary_manager_response(self, prompt: str, actor: str = "gui") -> Dict[str, Any]:
        if not self.orchestrator.planner.which():
            return self._office_secretary_ai_unavailable_response(
                "Codex CLI를 찾지 못해 오피스 관리자 비서를 호출할 수 없습니다."
            )
        context = self._office_secretary_manager_context(prompt)
        try:
            plan, execution = self.orchestrator.planner.manage_office_secretary(
                prompt,
                context,
                self.config.app_root,
                timeout_seconds=min(self.config.codex_exec_timeout_seconds, 300),
            )
        except CommandError as exc:
            self._log_action(
                "office_secretary_manager",
                "office_secretary",
                "codex",
                "failed",
                actor,
                {"error": str(exc), "prompt": prompt[:500]},
            )
            return self._office_secretary_ai_unavailable_response(str(exc))

        action_results = self._execute_secretary_manager_safe_actions(plan, actor=f"{actor}:office-secretary-manager")
        maintenance_view: Optional[MaintenanceRequestView] = None
        maintenance_proposal = self._create_secretary_manager_maintenance_proposal(plan, prompt, actor)
        if maintenance_proposal is None and self._should_create_secretary_manager_fallback_proposal(prompt, plan, action_results):
            maintenance_proposal = self._create_secretary_manager_fallback_proposal(plan, prompt, actor)
        if maintenance_proposal is not None and self._should_secretary_auto_start_maintenance_draft(prompt, plan):
            maintenance_view = self.create_maintenance_request(
                str(maintenance_proposal.get("request_text") or ""),
                actor=f"{actor}:office-secretary-manager-autonomous",
            )
            self._clear_office_secretary_pending_maintenance()
            maintenance_proposal = None
        command = self._secretary_manager_confirmation_command(plan)
        message = self._format_secretary_manager_message(plan, action_results, maintenance_view, maintenance_proposal, command)
        links = self._secretary_manager_links(plan, maintenance_view, maintenance_proposal)
        self._log_action(
            "office_secretary_manager",
            "office_secretary",
            "codex",
            "success",
            actor,
            {
                "prompt": prompt[:500],
                "stderr_preview": execution.stderr[:1000],
                "safe_actions": action_results,
                "maintenance_draft": bool(maintenance_view),
                "maintenance_proposal": bool(maintenance_proposal),
                "confirmation_command": command.get("id", "") if command else "",
            },
        )
        status = "needs_confirmation" if command else (
            "needs_approval" if maintenance_proposal else ("executed" if maintenance_view or action_results else "answered")
        )
        return {
            "status": status,
            "message": message,
            "command": command,
            "link": links[0]["href"] if links else "",
            "links": links,
            "state": self.office_state(),
        }

    def _office_secretary_manager_context(self, prompt: str) -> Dict[str, Any]:
        context = self._office_secretary_ai_context(prompt)
        mentioned_keys = self._extract_jira_keys(prompt)
        context.update(
            {
                "manager_mode": "senior_office_partner_with_audited_execution",
                "partner_operating_contract": {
                    "role": (
                        "Act as a high-level operational partner similar to a Codex/Claude Code session for the AI Office. "
                        "Use safe actions when enough, maintenance patches when source behavior must change, and clear diagnosis when evidence is insufficient."
                    ),
                    "not_limited_to_buttons": (
                        "The safe action list is an execution surface, not your reasoning boundary. "
                        "If the user asks for a reasonable operation that lacks a current safe action, identify it as a capability gap and request maintenance."
                    ),
                    "reporting_style": (
                        "Report in first person with outcome-first structure: what I found, what I started or changed, what remains, and how the user can verify."
                    ),
                    "unsupported_action_policy": (
                        "Do not end with 'no deterministic command'. For reasonable unsupported operations such as retiring/removing a ticket, "
                        "propose a safe workflow or maintenance change that adds the missing capability."
                    ),
                },
                "runtime_state_precedence": (
                    "Treat each current subtask status and last_error, including dependency entries, as authoritative. "
                    "latest_worker_run/evaluator is historical evidence and must not override newer current state."
                ),
                "detected_dependency_cycles": self._detect_two_node_dependency_cycles(mentioned_keys),
                "active_provider_cooldowns": self._active_provider_cooldowns(),
                "allowed_safe_actions": [
                    "requeue_subtask",
                    "recover_stale_running",
                    "start_subtask_preview",
                    "stop_subtask_preview",
                    "break_dependency_cycle",
                ],
                "actions_requiring_confirmation": ["run-once", "backfill-pr-reviews"],
                "code_change_path": (
                    "Set maintenance_request.needed=true when a source change is appropriate. "
                    "For explicit solve/fix requests, the server may start a maintenance patch draft immediately; for proposal-only requests, it will wait for verbal approval."
                ),
                "maintenance_operating_contract": {
                    "secretary_goal": (
                        "Act like an office manager who closes the operational problem end-to-end, not like a bot that only files a patch request."
                    ),
                    "completion_definition": (
                        "A maintenance fix is incomplete if the related Request Task List/manual attention/dependency gate item would remain after the patch is applied."
                    ),
                    "request_text_requirements": [
                        "Name the affected Jira/subtask keys and the observed blockers.",
                        "Describe the source behavior to change.",
                        "Describe the post-apply operational reconciliation expected after approval.",
                        "Require a regression test that proves the relevant Request Task List item is cleared, completed, or safely requeued.",
                    ],
                    "post_apply_policy": [
                        "If the blocker already has successful verification evidence, the patch should let the system complete that blocker.",
                        "If the blocker failed because an orchestrator policy/tooling bug was fixed, the patch should let the system requeue that blocker.",
                        "If dependent tasks are blocked only by the recovered blocker, the patch should let the system requeue those dependents.",
                    ],
                    "capability_gap_policy": (
                        "If a user's requested operation is appropriate but the secretary has no safe action or confirmation command for it, "
                        "create a maintenance request that adds an audited workflow instead of merely refusing."
                    ),
                },
            }
        )
        return context

    def _detect_two_node_dependency_cycles(self, focus_keys: List[str]) -> List[Dict[str, Any]]:
        rows = list(self.state.list_subtasks())
        rows_by_key = {str(row["jira_key"]): row for row in rows}
        focus = set(focus_keys)
        cycles: List[Dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for row in rows:
            key = str(row["jira_key"])
            dependencies = self._json_load(str(row["dependencies_json"] or "[]"), [])
            for dependency in dependencies:
                dependency_key = str(dependency)
                dependency_row = rows_by_key.get(dependency_key)
                if dependency_row is None:
                    continue
                reverse_dependencies = self._json_load(str(dependency_row["dependencies_json"] or "[]"), [])
                if key not in reverse_dependencies:
                    continue
                pair = tuple(sorted((key, dependency_key)))
                if pair in seen:
                    continue
                if focus and key not in focus and dependency_key not in focus:
                    continue
                seen.add(pair)
                cycles.append(
                    {
                        "waiting_subtask_key": key,
                        "unblocker_subtask_key": dependency_key,
                        "waiting_status": str(row["status"] or ""),
                        "unblocker_status": str(dependency_row["status"] or ""),
                        "waiting_dependencies": dependencies,
                        "unblocker_dependencies": reverse_dependencies,
                        "suggested_safe_action": {
                            "type": "break_dependency_cycle",
                            "waiting_subtask_key": key,
                            "unblocker_subtask_key": dependency_key,
                        },
                    }
                )
        return cycles[:12]

    def _execute_secretary_manager_safe_actions(self, plan: Dict[str, Any], actor: str) -> List[Dict[str, Any]]:
        actions = plan.get("safe_actions", []) if isinstance(plan, dict) else []
        if not isinstance(actions, list):
            return []
        results: List[Dict[str, Any]] = []
        for action in actions[:8]:
            if not isinstance(action, dict):
                continue
            action_type = str(action.get("type") or "").strip()
            try:
                result = self._execute_secretary_manager_safe_action(action_type, action, actor=actor)
                if result:
                    results.append(result)
            except Exception as exc:
                results.append(
                    {
                        "type": action_type or "unknown",
                        "ok": False,
                        "message": str(exc),
                    }
                )
        return results

    def _execute_secretary_manager_safe_action(self, action_type: str, action: Dict[str, Any], actor: str) -> Dict[str, Any]:
        normalized = action_type.strip().lower()
        if normalized == "requeue_subtask":
            jira_key = self._require_secretary_action_key(action, "jira_key")
            view = self.requeue_subtask(jira_key, actor=actor)
            return {
                "type": normalized,
                "ok": True,
                "message": f"{view.jira_key}를 재작업 큐로 보냈습니다. 아직 해결 완료는 아니며 다음 실행에서 다시 검증됩니다.",
            }
        if normalized == "recover_stale_running":
            count = self.recover_stale_running(actor=actor)
            return {"type": normalized, "ok": True, "message": f"stale running {count}건을 복구했습니다."}
        if normalized == "start_subtask_preview":
            jira_key = self._require_secretary_action_key(action, "jira_key")
            self.start_subtask_preview_async(jira_key, actor=actor)
            return {"type": normalized, "ok": True, "message": f"{jira_key} 프리뷰 준비를 시작했습니다."}
        if normalized == "stop_subtask_preview":
            jira_key = self._require_secretary_action_key(action, "jira_key")
            self.stop_subtask_preview(jira_key, actor=actor)
            return {"type": normalized, "ok": True, "message": f"{jira_key} 프리뷰를 중지했습니다."}
        if normalized == "break_dependency_cycle":
            waiting_key = self._require_secretary_action_key(action, "waiting_subtask_key")
            unblocker_key = self._require_secretary_action_key(action, "unblocker_subtask_key")
            message = self._break_two_node_dependency_cycle(waiting_key, unblocker_key, str(action.get("reason") or ""), actor=actor)
            return {"type": normalized, "ok": True, "message": message}
        return {"type": normalized or "unknown", "ok": False, "message": f"지원하지 않는 비서 safe action입니다: {action_type}"}

    def _require_secretary_action_key(self, action: Dict[str, Any], field: str) -> str:
        value = str(action.get(field) or "").strip().upper()
        if not self._extract_jira_key(value):
            raise CommandError(f"비서 safe action에 유효한 {field}가 없습니다.")
        return value

    def _break_two_node_dependency_cycle(self, waiting_key: str, unblocker_key: str, reason: str, actor: str) -> str:
        waiting_row = self.state.get_subtask(waiting_key)
        unblocker_row = self.state.get_subtask(unblocker_key)
        if waiting_row is None or unblocker_row is None:
            raise CommandError(f"순환 의존성 대상 서브태스크를 찾지 못했습니다: {waiting_key}, {unblocker_key}")
        waiting_dependencies = self._json_load(str(waiting_row["dependencies_json"] or "[]"), [])
        unblocker_dependencies = self._json_load(str(unblocker_row["dependencies_json"] or "[]"), [])
        if unblocker_key not in waiting_dependencies or waiting_key not in unblocker_dependencies:
            raise CommandError(f"{waiting_key} <-> {unblocker_key} 양방향 의존성이 확인되지 않아 자동 수정하지 않았습니다.")
        updated_unblocker_dependencies = [item for item in unblocker_dependencies if item != waiting_key]
        self.state.update_subtask_dependencies(unblocker_key, updated_unblocker_dependencies)
        comment = "\n".join(
            part
            for part in [
                "AI Office 비서가 순환 의존성을 감지해 역방향 dependency를 제거했습니다.",
                f"- 대기 중인 작업: {waiting_key}",
                f"- 먼저 실행되어야 하는 작업: {unblocker_key}",
                f"- 제거한 dependency: {unblocker_key} blocked by {waiting_key}",
                f"- 사유: {reason}" if reason else "",
            ]
            if part
        )
        try:
            self.orchestrator.jira.add_comment(unblocker_key, comment)
        except Exception:
            pass
        self._log_action(
            "break_dependency_cycle",
            "subtask",
            unblocker_key,
            "success",
            actor,
            {
                "waiting_subtask_key": waiting_key,
                "unblocker_subtask_key": unblocker_key,
                "removed_dependency": waiting_key,
                "reason": reason,
            },
        )
        return f"{unblocker_key}에서 {waiting_key} 역방향 의존성을 제거해 {unblocker_key}가 먼저 실행될 수 있게 했습니다."

    def _create_secretary_manager_maintenance_proposal(
        self,
        plan: Dict[str, Any],
        prompt: str,
        actor: str,
    ) -> Optional[Dict[str, Any]]:
        maintenance = plan.get("maintenance_request", {}) if isinstance(plan, dict) else {}
        if not isinstance(maintenance, dict) or not bool(maintenance.get("needed")):
            return None
        request_text = str(maintenance.get("request_text") or "").strip() or prompt
        reason = str(maintenance.get("reason") or "").strip()
        operator_message = str(plan.get("operator_message") or plan.get("summary") or "").strip() if isinstance(plan, dict) else ""
        request_text = self._augment_secretary_maintenance_request(
            request_text=request_text,
            source_prompt=prompt,
            plan_text=self._secretary_manager_plan_text(plan),
            reason=reason,
        )
        return self._save_office_secretary_pending_maintenance(
            request_text=request_text,
            reason=reason,
            source_prompt=prompt,
            operator_message=operator_message,
            actor=f"{actor}:office-secretary-manager",
        )

    def _should_create_secretary_manager_fallback_proposal(
        self,
        prompt: str,
        plan: Dict[str, Any],
        action_results: List[Dict[str, Any]],
    ) -> bool:
        if not self._secretary_user_requested_fix(prompt):
            return False
        if action_results:
            return False
        maintenance = plan.get("maintenance_request", {}) if isinstance(plan, dict) else {}
        if isinstance(maintenance, dict) and bool(maintenance.get("needed")):
            return False
        confirmation = plan.get("confirmation", {}) if isinstance(plan, dict) else {}
        if isinstance(confirmation, dict) and bool(confirmation.get("needed")):
            return False
        if self._secretary_manager_links_include_only_generic_request_list(plan):
            return True
        if self._secretary_manager_indicates_action_gap(plan):
            return True
        text = self._secretary_manager_plan_text(plan)
        operational_blockers = (
            "blocked",
            "차단",
            "실패",
            "권한",
            "permission",
            "lock",
            "dependency gate",
            "worktree",
            "재작업",
            "반복",
            "결정적 명령",
            "지원하지",
            "unsupported",
            "not supported",
            "cannot execute",
            "capability gap",
        )
        return any(keyword in text.lower() for keyword in operational_blockers)

    def _secretary_user_requested_fix(self, prompt: str) -> bool:
        lowered = prompt.lower()
        return any(
            keyword in lowered
            for keyword in (
                "해결",
                "조치",
                "수정",
                "고쳐",
                "처리",
                "진행",
                "삭제",
                "제거",
                "폐기",
                "닫아",
                "닫고",
                "정리",
                "완료 처리",
                "fix",
                "resolve",
                "delete",
                "remove",
                "retire",
                "archive",
                "close",
            )
        )

    def _should_secretary_auto_start_maintenance_draft(self, prompt: str, plan: Dict[str, Any]) -> bool:
        if self.config.office_secretary_autonomy == "proposal":
            return False
        if not self._secretary_user_requested_fix(prompt):
            return False
        lowered = prompt.lower()
        if any(keyword in lowered for keyword in ("제안만", "설명만", "분석만", "검토만", "가능합니까", "어떻습니까")):
            return False
        maintenance = plan.get("maintenance_request", {}) if isinstance(plan, dict) else {}
        if isinstance(maintenance, dict) and bool(maintenance.get("defer_to_verbal_approval")):
            return False
        return any(
            keyword in lowered
            for keyword in (
                "해결해",
                "조치해",
                "수정해",
                "고쳐",
                "처리해",
                "진행해",
                "구현해",
                "삭제",
                "제거",
                "폐기",
                "닫아",
                "닫고",
                "정리해",
                "완료 처리",
                "자체적으로",
                "직접",
                "fix",
                "resolve",
                "implement",
                "delete",
                "remove",
                "retire",
                "archive",
                "close",
            )
        )

    def _should_auto_apply_secretary_maintenance(self, actor: str, tests: List[Dict[str, Any]], changed_files: List[str], deleted_files: List[str]) -> bool:
        if self.config.office_secretary_autonomy != "auto_apply":
            return False
        if "office-secretary" not in actor:
            return False
        if not changed_files and not deleted_files:
            return False
        return self._maintenance_tests_all_successful(tests)

    def _secretary_manager_links_include_only_generic_request_list(self, plan: Dict[str, Any]) -> bool:
        raw_links = plan.get("links", []) if isinstance(plan, dict) else []
        if not isinstance(raw_links, list) or not raw_links:
            return False
        concrete_links = []
        for item in raw_links:
            if not isinstance(item, dict):
                continue
            href = str(item.get("href") or "").strip()
            label = str(item.get("label") or "").strip().lower()
            if href == "/requests" and "request task list" in label:
                continue
            concrete_links.append(item)
        return not concrete_links

    def _secretary_manager_plan_text(self, plan: Dict[str, Any]) -> str:
        if not isinstance(plan, dict):
            return ""
        parts = [
            str(plan.get("operator_message") or ""),
            str(plan.get("summary") or ""),
        ]
        evidence = plan.get("evidence", [])
        if isinstance(evidence, list):
            parts.extend(str(item) for item in evidence[:8])
        return "\n".join(part for part in parts if part)

    def _secretary_manager_indicates_action_gap(self, plan: Dict[str, Any]) -> bool:
        text = self._secretary_manager_plan_text(plan).lower()
        if not text:
            return False
        return any(
            marker in text
            for marker in (
                "결정적 명령",
                "지원하지 않는",
                "지원되지",
                "바로 처리할 수",
                "할 수 있는 명령",
                "safe action",
                "unsupported",
                "not supported",
                "cannot execute",
                "no deterministic",
                "capability gap",
            )
        )

    def _create_secretary_manager_fallback_proposal(
        self,
        plan: Dict[str, Any],
        prompt: str,
        actor: str,
    ) -> Dict[str, Any]:
        operator_message = str(plan.get("operator_message") or plan.get("summary") or "").strip() if isinstance(plan, dict) else ""
        evidence = plan.get("evidence", []) if isinstance(plan, dict) else []
        evidence_lines = []
        if isinstance(evidence, list):
            evidence_lines = [f"- {str(item)}" for item in evidence[:5] if str(item).strip()]
        request_parts = [
            "다음 사용자의 운영 문제를 실제로 해소할 수 있도록 오케스트레이터 유지보수 로직을 보강해주십시오.",
            f"사용자 요청: {prompt.strip()}",
        ]
        if operator_message:
            request_parts.append(f"비서 분석 요약: {operator_message}")
        if evidence_lines:
            request_parts.append("근거:\n" + "\n".join(evidence_lines))
        if self._secretary_manager_indicates_action_gap(plan) or self._secretary_user_requested_operational_change(prompt):
            request_parts.append(
                "변경 목표: 사용자가 티켓/서브태스크/제안사항/민감 산출물 같은 오피스 운영 대상을 삭제, 제거, 폐기, 닫기, 정리, 완료 처리하라고 요청했을 때 "
                "제가 `현재 결정적 명령이 없습니다`에서 멈추지 않고, 안전한 확인 절차가 있는 운영 워크플로우를 제공하도록 보강하십시오."
            )
            request_parts.append(
                "회귀 조건: `TASK-64 PR은 사용자가 닫을 테니 티켓 제거를 해주십시오`처럼 reasonable operational change 요청이 들어오고 "
                "현재 safe action으로 바로 처리할 수 없으면, 비서는 기능 공백을 명시하고 이를 해결하는 유지보수 패치 초안 생성 또는 말 승인 대기 제안으로 이어져야 합니다."
            )
        else:
            request_parts.append(
                "변경 목표: 사용자가 실패 원인 분석과 해결을 요청했을 때, 제가 단순 `/requests` 링크로 종료하지 않고 "
                "실제로 수행 가능한 safe action, 말 승인 대기형 유지보수 제안, 또는 증거 부족 시 필요한 추가 확인 항목 중 하나를 명확히 제시하도록 "
                "비서 라우팅/프롬프트/응답 포맷 로직을 보강하십시오."
            )
            request_parts.append(
                "회귀 조건: `TASK-55 실패 원인을 파악하고 문제를 해결해주십시오`처럼 해결 요청이 포함된 입력에서 "
                "manager 응답이 `maintenance_request.needed=false`이고 링크가 `/requests`뿐이면, GUI에는 `Request Task List` 링크 대신 "
                "구체적인 유지보수 요청이 생성되어 자동 패치 초안 생성 또는 말 승인 대기 제안 중 하나로 이어져야 합니다."
            )
        request_text = self._augment_secretary_maintenance_request(
            request_text="\n\n".join(request_parts),
            source_prompt=prompt,
            plan_text=self._secretary_manager_plan_text(plan),
            reason="제가 해결 요청을 받았지만 일반 Request Task List 안내 외의 구체적 조치를 만들지 못했습니다.",
        )
        return self._save_office_secretary_pending_maintenance(
            request_text=request_text,
            reason="제가 해결 요청을 받았지만 일반 Request Task List 안내 외의 구체적 조치를 만들지 못했습니다.",
            source_prompt=prompt,
            operator_message=operator_message,
            actor=f"{actor}:office-secretary-manager-fallback",
        )

    def _augment_secretary_maintenance_request(
        self,
        *,
        request_text: str,
        source_prompt: str,
        plan_text: str = "",
        reason: str = "",
    ) -> str:
        clean_request = request_text.strip()
        if "운영 종료 계약" in clean_request:
            return clean_request
        combined = "\n".join([clean_request, source_prompt, plan_text, reason])
        jira_keys = self._extract_jira_keys(combined)
        related_line = f"- 관련 티켓: {', '.join(jira_keys)}" if jira_keys else "- 관련 티켓: 본문과 최신 오피스 상태에서 식별되는 티켓"
        contract_lines = [
            "운영 종료 계약:",
            related_line,
            "- 코드 수정만으로 완료하지 말고, 패치 적용 후 관련 Request Task List 항목이 닫히는지까지 설계하십시오.",
            "- 필요한 경우 `AdminService.apply_maintenance_request` 이후의 post-apply reconciliation 흐름을 보강하십시오.",
            "- blocker가 이미 검증 성공 증거를 가진 복구성 작업이면 완료 처리되고, 오케스트레이터 정책/도구 오류 수정으로 다시 실행해야 하는 작업이면 재큐잉되도록 하십시오.",
            "- 해당 blocker 때문에 `Dependency gate failed`로 막힌 후속 티켓은 차단이 풀렸을 때 함께 재큐잉되도록 하십시오.",
            "- 회귀 테스트는 유지보수 패치 승인 이후 관련 수동 조치 필요/의존성 차단 항목이 Request Task List에서 사라지거나 안전한 실행 대기 상태로 이동함을 검증해야 합니다.",
        ]
        return clean_request + "\n\n" + "\n".join(contract_lines)

    def _secretary_manager_confirmation_command(self, plan: Dict[str, Any]) -> Dict[str, str]:
        confirmation = plan.get("confirmation", {}) if isinstance(plan, dict) else {}
        if not isinstance(confirmation, dict) or not bool(confirmation.get("needed")):
            return {}
        command_id = str(confirmation.get("command_id") or "").strip()
        if command_id not in {"run-once", "backfill-pr-reviews"}:
            return {}
        return {
            "id": command_id,
            "label": str(confirmation.get("label") or command_id),
            "risk": str(confirmation.get("risk") or "medium"),
        }

    def _format_secretary_manager_message(
        self,
        plan: Dict[str, Any],
        action_results: List[Dict[str, Any]],
        maintenance_view: Optional[MaintenanceRequestView],
        maintenance_proposal: Optional[Dict[str, Any]],
        command: Dict[str, str],
    ) -> str:
        parts: List[str] = []
        operator_message = str(plan.get("operator_message") or plan.get("summary") or "").strip() if isinstance(plan, dict) else ""
        if operator_message:
            parts.append(operator_message)
        evidence = plan.get("evidence", []) if isinstance(plan, dict) else []
        if isinstance(evidence, list) and evidence:
            parts.append("근거:\n" + "\n".join(f"- {str(item)}" for item in evidence[:5]))
        if action_results:
            parts.append("실행한 조치:\n" + "\n".join(f"- {item.get('message', '')}" for item in action_results if item.get("message")))
        if maintenance_view is not None:
            request_goal = self._maintenance_title(maintenance_view.request_text)
            auto_apply = self.config.office_secretary_autonomy == "auto_apply"
            if auto_apply:
                status_lines = [
                    f"제가 오케스트레이터 유지보수 패치 #{maintenance_view.request_id} 생성을 바로 시작했습니다.",
                    f"초안 목표: {request_goal}",
                    "자동 적용 모드입니다. 백그라운드 worker가 diff 생성과 검증을 끝낸 뒤, 검증이 통과하면 사람의 최종 승인 없이 원본 오케스트레이터 코드에 적용합니다.",
                    "현재는 생성/검증이 진행 중이라 아직 적용 완료 상태가 아닐 수 있습니다.",
                    "진행 상태는 오피스 서류함의 `오케스트레이터 유지보수 패치` 영역에서 확인할 수 있습니다. 검증 실패나 적용 예외가 발생하면 그 이유를 해당 카드에 남깁니다.",
                ]
            else:
                status_lines = [
                    f"제가 오케스트레이터 유지보수 패치 초안 #{maintenance_view.request_id} 생성을 바로 시작했습니다.",
                    f"초안 목표: {request_goal}",
                    "아직 원본 오케스트레이터 코드에는 적용되지 않았습니다.",
                    "완료되면 오피스 서류함의 `오케스트레이터 유지보수 패치 승인` 영역에서 diff와 검증 결과를 확인한 뒤 적용할 수 있습니다.",
                ]
            parts.append(
                "\n".join(status_lines)
            )
        if maintenance_proposal is not None:
            request_text = str(maintenance_proposal.get("request_text") or "").strip()
            reason = str(maintenance_proposal.get("reason") or "").strip()
            if len(request_text) > 700:
                request_text = request_text[:697].rstrip() + "..."
            proposal_lines = [
                "제가 보기에는 이렇게 변경하면 해결할 수 있습니다.",
                "오케스트레이터 코드 변경이 필요한 경우라서 말 승인 대기형 제안으로 정리했습니다.",
            ]
            if reason:
                proposal_lines.append(f"이유: {reason}")
            if request_text:
                proposal_lines.append(f"제안하는 변경:\n{request_text}")
            proposal_lines.append(
                "이대로 진행하려면 `그렇게 변경해주십시오`라고 답해주세요. 아직 패치 초안 생성이나 코드 변경은 시작하지 않았습니다."
            )
            parts.append("\n\n".join(proposal_lines))
        if command:
            parts.append(f"추가로 `{command['label']}` 작업은 외부 작업을 유발할 수 있어 확인 버튼을 눌러야 실행합니다.")
        return "\n\n".join(part for part in parts if part).strip() or "제가 요청을 검토했지만 실행할 조치를 찾지 못했습니다."

    def _secretary_manager_links(
        self,
        plan: Dict[str, Any],
        maintenance_view: Optional[MaintenanceRequestView],
        maintenance_proposal: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, str]]:
        links: List[Dict[str, str]] = []
        raw_links = plan.get("links", []) if isinstance(plan, dict) else []
        if isinstance(raw_links, list):
            for item in raw_links:
                if not isinstance(item, dict):
                    continue
                href = str(item.get("href") or "").strip()
                label = str(item.get("label") or href or "Link").strip()
                if href.startswith("/"):
                    links.append({"label": label, "href": href})
        if maintenance_view is not None:
            maintenance_href = f"/requests#maintenance-request-{maintenance_view.request_id}"
            links = [item for item in links if item["href"] not in {"/requests", maintenance_href}]
            label = (
                f"유지보수 패치 #{maintenance_view.request_id} 자동 적용 진행 상태"
                if self.config.office_secretary_autonomy == "auto_apply"
                else f"유지보수 패치 초안 #{maintenance_view.request_id} 검토"
            )
            links.insert(
                0,
                {
                    "label": label,
                    "href": maintenance_href,
                },
            )
        if maintenance_proposal is not None:
            links = [item for item in links if item["href"] != "/requests"]
        if not links:
            links = [] if maintenance_proposal is not None else [
                {"label": "Run History", "href": "/runs"},
                {"label": "관리 콘솔", "href": "/dashboard"},
            ]
        return links[:5]

    def _office_secretary_ai_unavailable_response(self, detail: str) -> Dict[str, Any]:
        summary = self._office_secretary_ai_unavailable_summary(detail)
        return {
            "status": "answered",
            "message": (
                "운영 분석 비서 AI를 지금 호출하지 못했습니다. "
                f"이유: {summary}\n\n"
                "그래도 제가 바로 처리할 수 있는 명령은 상태 요약, GP 키 재작업, GP 키 프리뷰 시작/중지, "
                "run-once 확인 실행, stale 복구, PR 리뷰 백필입니다. 복잡한 원인 분석은 Request Task List와 Run History에서 이어서 확인해주십시오."
            ),
            "state": self.office_state(),
            "links": [
                {"label": "Request Task List", "href": "/requests"},
                {"label": "Run History", "href": "/runs"},
                {"label": "Settings", "href": "/settings"},
            ],
        }

    def _office_secretary_ai_unavailable_summary(self, detail: str) -> str:
        text = str(detail or "").strip()
        if not text:
            return "알 수 없는 비서 AI 호출 오류입니다."
        lowered = text.lower()
        parts: List[str] = []
        if "usage limit" in lowered or "hit your usage limit" in lowered:
            retry_hint = ""
            match = re.search(r"try again at ([^\n.]+)", text, flags=re.IGNORECASE)
            if match:
                retry_hint = f" 안내된 재시도 시각은 {match.group(1).strip()}입니다."
            parts.append(f"Codex 사용량 제한 때문에 비서 AI 호출이 실패했습니다.{retry_hint}")
        if "invalid_token" in lowered and "notion" in lowered:
            parts.append("Notion MCP 인증 토큰 오류도 함께 감지됐습니다. Notion 연동이 필요한 답변은 토큰 재인증이 필요할 수 있습니다.")
        if "failed to authenticate" in lowered or "401" in lowered:
            parts.append("AI 공급자 인증 오류가 감지됐습니다. Settings에서 해당 공급자의 인증 설정을 확인해주십시오.")
        if parts:
            return " ".join(dict.fromkeys(parts))
        first_line = next((line.strip() for line in text.splitlines() if line.strip()), text)
        return self._truncate(first_line, 700)

    def _compact_office_secretary_session_message(self, row: Dict[str, Any], message_limit: int) -> Dict[str, Any]:
        item: Dict[str, Any] = {
            "role": str(row.get("role") or ""),
            "message": self._truncate(str(row.get("message") or ""), message_limit),
            "created_at": str(row.get("created_at") or ""),
        }
        command = row.get("command") if isinstance(row.get("command"), dict) else None
        if command:
            item["command"] = {
                "id": str(command.get("id") or ""),
                "label": str(command.get("label") or ""),
            }
        links = row.get("links") if isinstance(row.get("links"), list) else []
        if links:
            item["links"] = [
                {
                    "label": str(link.get("label") or ""),
                    "href": str(link.get("href") or ""),
                }
                for link in links[:4]
                if isinstance(link, dict)
            ]
        return item

    def _format_office_secretary_memory_line(self, row: Dict[str, Any], message_limit: int) -> str:
        role = str(row.get("role") or "assistant")
        message = self._truncate(str(row.get("message") or "").replace("\n", " "), message_limit)
        created_at = str(row.get("created_at") or "")
        timestamp = f" @ {created_at}" if created_at else ""
        return f"- {role}{timestamp}: {message}"

    def _build_office_secretary_conversation_memory(
        self,
        messages: List[Dict[str, Any]],
        recent_limit: int = SECRETARY_MEMORY_RECENT_MESSAGE_LIMIT,
    ) -> Dict[str, Any]:
        bounded_recent_limit = max(1, min(int(recent_limit), 20))
        normalized = [
            item
            for item in (self._normalize_office_secretary_session_message(row) for row in messages if isinstance(row, dict))
            if item
        ][-80:]
        recent_messages = normalized[-bounded_recent_limit:]
        older_messages = normalized[:-bounded_recent_limit]
        sections: List[str] = []
        if older_messages:
            summarized = older_messages[-24:]
            omitted_count = max(0, len(older_messages) - len(summarized))
            sections.append(f"Older compressed conversation: {len(older_messages)} messages.")
            if omitted_count:
                sections.append(f"- {omitted_count} earlier messages omitted from this compact memory.")
            sections.extend(self._format_office_secretary_memory_line(row, 180) for row in summarized)
        if recent_messages:
            sections.append(f"Recent conversation: {len(recent_messages)} messages.")
            sections.extend(self._format_office_secretary_memory_line(row, 360) for row in recent_messages)
        compressed_context = "\n".join(sections).strip()
        if len(compressed_context) > SECRETARY_MEMORY_MAX_CHARS:
            compressed_context = "..." + compressed_context[-(SECRETARY_MEMORY_MAX_CHARS - 3) :]
        reset_recommended = len(normalized) >= SECRETARY_RESET_RECOMMENDATION_MESSAGE_COUNT
        return {
            "message_count": len(normalized),
            "recent_message_limit": bounded_recent_limit,
            "recent_messages": [
                self._compact_office_secretary_session_message(row, 900) for row in recent_messages
            ],
            "compressed_context": compressed_context,
            "reset_recommendation": {
                "recommended": reset_recommended,
                "threshold_message_count": SECRETARY_RESET_RECOMMENDATION_MESSAGE_COUNT,
                "reason": (
                    "대화가 길어져 이전 주제와 현재 작업 지시가 섞일 수 있습니다. 현재 작업을 마친 뒤 새 세션으로 시작하는 것을 권장합니다."
                    if reset_recommended
                    else ""
                ),
            },
            "usage_note": (
                "Use compressed_context and recent_messages as the continuity memory for this secretary chat. "
                "Do not treat the current message as a fresh conversation unless the user explicitly changes topics."
            ),
        }

    def _office_secretary_conversation_memory(
        self,
        recent_limit: int = SECRETARY_MEMORY_RECENT_MESSAGE_LIMIT,
    ) -> Dict[str, Any]:
        with self._office_secretary_session_lock:
            messages = self._read_office_secretary_session()["messages"]
        return self._build_office_secretary_conversation_memory(messages, recent_limit=recent_limit)

    def _office_secretary_recent_conversation(self, limit: int = SECRETARY_MEMORY_RECENT_MESSAGE_LIMIT) -> List[Dict[str, Any]]:
        bounded_limit = max(1, min(int(limit), 20))
        with self._office_secretary_session_lock:
            messages = self._read_office_secretary_session()["messages"][-bounded_limit:]
        return [self._compact_office_secretary_session_message(row, 900) for row in messages]

    def _office_secretary_ai_context(self, prompt: str) -> Dict[str, Any]:
        state = self.office_state()
        mentioned_keys = self._extract_jira_keys(prompt)
        followup_detected = self._secretary_prompt_is_followup(prompt)
        conversation_memory = self._office_secretary_conversation_memory()
        suggestion_related = self._secretary_prompt_mentions_operator_suggestions(prompt, include_recent=True)
        suggestion_inventory_limit = 500 if suggestion_related else 50
        context = {
            "generated_at": state.get("generated_at", ""),
            "metrics": state.get("metrics", {}),
            "run": state.get("run", {}),
            "launchd": state.get("launchd", {}),
            "roles": state.get("roles", []),
            "employees": [
                {
                    "key": item.get("key", ""),
                    "name": item.get("name", ""),
                    "registered": item.get("registered", False),
                    "current_status": item.get("current_status", ""),
                    "token_status": item.get("token_status", ""),
                    "cooldown_until": item.get("cooldown_until", ""),
                    "roles": item.get("roles", []),
                }
                for item in state.get("employees", [])
            ],
            "request_counts": state.get("requests", {}).get("counts", {}),
            "request_cards": state.get("requests", {}).get("cards", [])[:12],
            "conversation_memory": conversation_memory,
            "recent_secretary_conversation": conversation_memory["recent_messages"],
            "conversation_state": {
                "followup_detected": followup_detected,
                "operator_suggestion_thread": suggestion_related,
                "memory_available": bool(conversation_memory.get("compressed_context")),
                "reset_recommended": bool(
                    (conversation_memory.get("reset_recommendation") or {}).get("recommended")
                ),
            },
            "conversation_followup_note": (
                "conversation_memory.compressed_context와 recent_messages를 사용해 후속 지시의 대상을 해석한다. "
                "현재 메시지가 새 주제를 명확히 말하지 않으면 직전 사용자 요청과 비서 응답의 주제를 유지한다. "
                "reset_recommendation.recommended가 true면 현재 작업을 마친 뒤 대화 초기화를 부드럽게 권유한다."
            ),
            "operator_suggestion_inventory": self._office_secretary_operator_suggestion_inventory(
                limit=suggestion_inventory_limit,
            ),
            "mentioned_subtasks": [item for item in (self._office_secretary_subtask_context(key) for key in mentioned_keys) if item],
            "recent_runs": [item.to_dict() for item in self.list_run_entries()[:5]],
            "recent_timeline": state.get("timeline", [])[:8],
            "available_deterministic_commands": [
                "상태 요약",
                "GP-KEY 재작업",
                "GP-KEY 프리뷰 시작",
                "GP-KEY 프리뷰 중지",
                "stale 복구",
                "run-once 실행",
                "PR 리뷰 백필",
            ],
            "important_safety_rule": (
                "AI answers must be honest about what has and has not been executed. "
                "The secretary may reason like a senior partner, use deterministic commands for direct low-risk execution, "
                "and route source/system behavior changes through the maintenance workflow."
            ),
        }
        inventory = context["operator_suggestion_inventory"]
        context["request_cards_scope"] = (
            "UI summary sample only. request_cards may show only a subset of folders/cards. "
            f"Visible request_cards sample: {len(context['request_cards'])}. "
            f"Actual unresolved operator suggestions: {inventory['known_total_count']}."
        )
        return context

    def _office_secretary_operator_suggestion_inventory(self, limit: int = 50) -> Dict[str, Any]:
        bounded_limit = max(1, min(int(limit), 500))
        raw_rows = self.state.list_operator_suggestions(status="pending", limit=1000, order="newest")
        representative_rows = self._collapse_operator_suggestion_rows(raw_rows, order="newest")
        included_rows = representative_rows[:bounded_limit]
        items = []
        for row in included_rows:
            items.append(
                {
                    "suggestion_id": int(row["id"]),
                    "subtask_key": str(row["subtask_key"] or ""),
                    "parent_jira_key": str(row["parent_jira_key"] or ""),
                    "title": self._truncate(str(row["title"] or ""), 180),
                    "category": str(row["category"] or ""),
                    "status": str(row["status"] or ""),
                    "details": self._truncate(str(row["details"] or ""), 360),
                    "suggested_action": self._truncate(str(row["suggested_action"] or ""), 360),
                    "related_path": str(row["related_path"] or ""),
                    "proposal_kind": str(row["proposal_kind"] or ""),
                    "proposal_target_path": str(row["proposal_target_path"] or ""),
                    "proposal_description": self._truncate(str(row["proposal_description"] or ""), 260),
                    "dedupe_key": str(row["dedupe_key"] or ""),
                    "root_blocker_key": str(self._row_value(row, "_root_blocker_key", "") or ""),
                    "duplicate_count": max(1, int(self._row_value(row, "_duplicate_count", 1) or 1)),
                    "created_at": str(row["created_at"] or ""),
                    "updated_at": str(row["updated_at"] or ""),
                }
            )
        return {
            "scope": "pending operator suggestions",
            "order": "newest",
            "included_count": len(items),
            "known_total_count": len(representative_rows),
            "raw_pending_count": len(raw_rows),
            "truncated": len(representative_rows) > bounded_limit,
            "items": items,
            "usage_note": (
                "Use this inventory, not request_cards, when the user asks to review, deduplicate, or clean up agent suggestions."
            ),
            "sample_note": (
                f"Showing {len(items)} representative suggestions out of {len(representative_rows)} unresolved items. "
                f"Raw duplicate rows before collapsing: {len(raw_rows)}."
            ),
        }

    def _office_secretary_subtask_context(self, jira_key: str) -> Dict[str, Any]:
        row = self.state.get_subtask(jira_key)
        if row is None:
            return {}
        latest_run = self.state.get_latest_worker_run(jira_key)
        pr = self.state.get_pull_request_for_subtask(jira_key)
        description, metadata = self.orchestrator._decode_subtask_storage(str(row["description"] or ""))
        dependencies = self._json_load(str(row["dependencies_json"] or "[]"), [])
        dependency_rows = [self.state.get_subtask(str(key)) for key in dependencies]
        dependents = []
        for candidate in self.state.list_subtasks():
            candidate_dependencies = self._json_load(str(candidate["dependencies_json"] or "[]"), [])
            if jira_key in candidate_dependencies:
                dependents.append(candidate)
        return {
            "jira_key": str(row["jira_key"]),
            "parent_jira_key": str(row["parent_jira_key"] or ""),
            "title": str(row["title"] or ""),
            "status": str(row["status"] or ""),
            "display_status": self._display_subtask_status(row),
            "branch_name": str(row["branch_name"] or ""),
            "base_branch": str(row["base_branch"] or ""),
            "worktree_path": str(row["worktree_path"] or ""),
            "last_error": str(row["last_error"] or "")[:2000],
            "latest_worker_summary": str(self._row_value(row, "latest_worker_summary", "") or "")[:2000],
            "pr_number": int(row["pr_number"]) if row["pr_number"] else None,
            "pr_url": str(row["pr_url"] or ""),
            "description": description[:2000],
            "metadata": metadata,
            "dependencies": [
                {
                    "jira_key": str(item["jira_key"]),
                    "status": str(item["status"] or ""),
                    "display_status": self._display_subtask_status(item),
                    "title": str(item["title"] or ""),
                    "last_error": str(item["last_error"] or "")[:2000],
                    "updated_at": str(item["updated_at"] or ""),
                }
                for item in dependency_rows
                if item is not None
            ],
            "external_dependencies": [str(key) for key, item in zip(dependencies, dependency_rows) if item is None],
            "dependents": [
                {
                    "jira_key": str(item["jira_key"]),
                    "status": str(item["status"] or ""),
                    "title": str(item["title"] or ""),
                }
                for item in dependents[:20]
            ],
            "latest_worker_run": self._office_secretary_worker_run_context(latest_run),
            "pull_request": self._office_secretary_pull_request_context(pr),
        }

    def _office_secretary_worker_run_context(self, row: Any) -> Dict[str, Any]:
        if row is None:
            return {}
        return {
            "id": int(row["id"]),
            "status": str(row["status"] or ""),
            "branch_name": str(row["branch_name"] or ""),
            "worktree_path": str(row["worktree_path"] or ""),
            "pr_url": str(row["pr_url"] or ""),
            "changed_files": self._json_load(str(row["changed_files_json"] or ""), [])[:20],
            "tests": self._json_load(str(row["tests_json"] or ""), [])[:10],
            "evaluator": self._compact_json_value(self._json_load(str(row["evaluator_json"] or ""), {}), limit=3000),
            "created_at": str(row["created_at"] or ""),
            "updated_at": str(row["updated_at"] or ""),
        }

    def _office_secretary_pull_request_context(self, row: Any) -> Dict[str, Any]:
        if row is None:
            return {}
        return {
            "repository": str(row["repository"] or ""),
            "pr_number": int(row["pr_number"]),
            "subtask_key": str(row["subtask_key"] or ""),
            "title": str(row["title"] or ""),
            "url": str(row["url"] or ""),
            "status": str(row["status"] or ""),
            "body_preview": str(row["body"] or "")[:1200],
            "updated_at": str(row["updated_at"] or ""),
        }

    def _compact_json_value(self, value: Any, limit: int = 3000) -> Any:
        text = json.dumps(value, ensure_ascii=False)
        if len(text) <= limit:
            return value
        return {"preview": text[:limit], "truncated": True}

    def _row_value(self, row: Any, key: str, default: Any = "") -> Any:
        if row is None:
            return default
        try:
            return row[key]
        except (KeyError, IndexError, TypeError):
            return default

    def suggestion_task_list(self) -> Dict[str, Any]:
        suggestions = self.list_operator_suggestion_views(status="pending")
        return {
            "operator_suggestions": suggestions,
            "total_count": len(suggestions),
        }

    def list_parent_views(self) -> List[ParentView]:
        self._sync_merged_pull_request_state()
        self._sync_preview_sessions()
        subtasks_by_parent: Dict[str, List[Dict[str, Any]]] = {}
        for row in self.state.list_subtasks():
            payload = dict(row)
            payload["status"] = self._display_subtask_status(row)
            subtasks_by_parent.setdefault(str(row["parent_jira_key"]), []).append(payload)
        views: List[ParentView] = []
        for row in self.state.list_tickets():
            subtasks = subtasks_by_parent.get(str(row["jira_key"]), [])
            raw_subtasks = self.state.list_subtasks_for_parent(str(row["jira_key"]))
            latest_plan = self.state.get_latest_plan_run(str(row["jira_key"]))
            latest_plan_summary = ""
            if latest_plan is not None:
                payload = self._json_load(str(latest_plan["plan_json"] or ""), {})
                latest_plan_summary = str(payload.get("summary") or "").strip()
            views.append(
                ParentView(
                    jira_key=str(row["jira_key"]),
                    summary=str(row["summary"]),
                    phase=str(row["phase"]),
                    repo=str(row["repo"]),
                    base_branch=str(row["base_branch"]),
                    updated_at=str(row["updated_at"]),
                    last_error=str(row["last_error"] or ""),
                    defer_reason=str(row["defer_reason"] or ""),
                    deferred_until=str(row["deferred_until"] or ""),
                    latest_plan_summary=latest_plan_summary,
                    subtask_count=len(subtasks),
                    ready_subtask_count=sum(
                        1 for item in raw_subtasks if str(item["status"]) == self.config.jira_subtask_pr_opened_status
                    ),
                    subtasks=subtasks,
                )
            )
        return views

    def get_parent_detail(self, jira_key: str) -> Dict[str, Any]:
        self._sync_preview_sessions()
        row = self.state.get_ticket(jira_key)
        if row is None:
            raise CommandError(f"Unknown ticket: {jira_key}")
        latest_plan = self.state.get_latest_plan_run(jira_key)
        plan_payload = self._json_load(str(latest_plan["plan_json"] or ""), {}) if latest_plan is not None else {}
        review_payload = self._json_load(str(latest_plan["review_json"] or ""), {}) if latest_plan is not None else {}
        try:
            jira_comments = self.orchestrator.jira.list_issue_comments(jira_key)
        except IntegrationError:
            jira_comments = []
        parent_view = next(view for view in self.list_parent_views() if view.jira_key == jira_key)
        return {
            "parent": parent_view,
            "plan_run": dict(latest_plan) if latest_plan is not None else None,
            "plan_payload": plan_payload,
            "review_payload": review_payload,
            "jira_comments": jira_comments,
            "dependency_suggestions": [
                self._parent_dependency_suggestion_view(item)
                for item in self.state.list_parent_dependency_suggestions_for_issue(jira_key)
            ],
            "events": self._timeline_entries_for_parent(jira_key, limit=60),
        }

    def list_subtask_views(self, status: str = "") -> List[SubtaskView]:
        self._sync_merged_pull_request_state()
        self._sync_preview_sessions()
        rows = self.state.list_subtasks()
        if status:
            selected = status.strip().lower()
            rows = [
                row
                for row in rows
                if str(row["status"]).strip().lower() == selected
                or self._display_subtask_status(row).lower() == selected
            ]
        return [self._subtask_view(row) for row in rows]

    def build_subtask_relationship_diagram(self, subtasks: List[SubtaskView]) -> Dict[str, Any]:
        if not subtasks:
            return {"code": "", "visible_count": 0, "external_count": 0}

        visible_by_key = {item.jira_key: item for item in subtasks}
        parent_rows = {
            item.parent_jira_key: self.state.get_ticket(item.parent_jira_key)
            for item in subtasks
        }
        external_nodes: Dict[str, Dict[str, str]] = {}
        lines = ["flowchart LR"]
        lines.extend(
            [
                'classDef status_end fill:#daf5d8,stroke:#2f7d32,color:#123b16;',
                'classDef status_review fill:#dbeafe,stroke:#2563eb,color:#0f234a;',
                'classDef status_plan fill:#fef3c7,stroke:#d97706,color:#5b3a00;',
                'classDef status_wait fill:#e5e7eb,stroke:#6b7280,color:#1f2937;',
                'classDef status_blocked fill:#fee2e2,stroke:#dc2626,color:#5b1b1b;',
                'classDef status_running fill:#ede9fe,stroke:#7c3aed,color:#35186f;',
                'classDef parent_phase fill:#f5f1e8,stroke:#9a7b4f,color:#3d2f1d,stroke-width:2px;',
                'classDef external_dep fill:#faf5ff,stroke:#8b5cf6,color:#4c1d95,stroke-dasharray: 5 3;',
            ]
        )

        grouped: Dict[str, List[SubtaskView]] = {}
        for item in subtasks:
            grouped.setdefault(item.parent_jira_key, []).append(item)

        for parent_key in sorted(grouped):
            parent_row = parent_rows.get(parent_key)
            parent_phase = str(parent_row["phase"]) if parent_row is not None else "Unknown"
            parent_summary = str(parent_row["summary"]) if parent_row is not None else parent_key
            parent_id = self._diagram_node_id("parent", parent_key)
            lines.append(f'subgraph cluster_{parent_id}["{self._diagram_label(f"{parent_key} · {self._truncate(parent_summary, 42)}")}"]')
            lines.append("direction TB")
            lines.append(f'{parent_id}["{self._diagram_label(f"{parent_key}<br/>{parent_phase}")}"]')
            for item in sorted(grouped[parent_key], key=lambda value: value.jira_key):
                subtask_id = self._diagram_node_id("subtask", item.jira_key)
                node_label = f"{item.jira_key}<br/>{item.status}<br/>{self._truncate(item.title, 34)}"
                lines.append(f'{subtask_id}["{self._diagram_label(node_label)}"]')
                lines.append(f"{parent_id} --> {subtask_id}")
            lines.append("end")
            lines.append(f"class {parent_id} parent_phase;")

        for item in subtasks:
            target_id = self._diagram_node_id("subtask", item.jira_key)
            for dependency in item.dependencies:
                if dependency in visible_by_key:
                    source_id = self._diagram_node_id("subtask", dependency)
                    lines.append(f"{source_id} -.-> {target_id}")
                    continue
                dep_row = self.state.get_subtask(dependency)
                dep_status = str(dep_row["status"]) if dep_row is not None else "External"
                external_nodes.setdefault(
                    dependency,
                    {
                        "id": self._diagram_node_id("ext", dependency),
                        "label": f"{dependency}<br/>{dep_status}",
                    },
                )
                lines.append(f"{external_nodes[dependency]['id']} -.-> {target_id}")

        if external_nodes:
            lines.append('subgraph cluster_external["관련 의존성"]')
            lines.append("direction TB")
            for node in external_nodes.values():
                lines.append(f'{node["id"]}["{self._diagram_label(node["label"])}"]')
                lines.append(f'class {node["id"]} external_dep;')
            lines.append("end")

        for item in subtasks:
            subtask_id = self._diagram_node_id("subtask", item.jira_key)
            lines.append(f"class {subtask_id} {self._diagram_status_class(item.status)};")

        return {
            "code": "\n".join(lines),
            "visible_count": len(subtasks),
            "external_count": len(external_nodes),
        }

    def get_subtask_detail(self, jira_key: str) -> Dict[str, Any]:
        self._sync_merged_pull_request_state()
        self._sync_preview_sessions()
        row = self.state.get_subtask(jira_key)
        if row is None:
            raise CommandError(f"Unknown subtask: {jira_key}")
        latest_run = self.state.get_latest_worker_run(jira_key)
        worker_runs = [self._worker_run_detail(item) for item in self.state.list_worker_runs_for_subtask(jira_key, limit=20)]
        description, metadata = self.orchestrator._decode_subtask_storage(str(row["description"]))
        transcript_payload = self._read_json_file(str(latest_run["transcript_path"])) if latest_run and latest_run["transcript_path"] else {}
        evaluator_payload = self._json_load(str(latest_run["evaluator_json"] or ""), {}) if latest_run else {}
        changed_files = self._json_load(str(latest_run["changed_files_json"] or ""), []) if latest_run else []
        tests = self._json_load(str(latest_run["tests_json"] or ""), []) if latest_run else []
        try:
            jira_comments = self.orchestrator.jira.list_issue_comments(jira_key)
        except IntegrationError:
            jira_comments = []
        pr_context: Dict[str, Any] = {}
        if row["pr_number"]:
            pr_number = int(row["pr_number"])
            try:
                pr_context = {
                    "pull_request": self.orchestrator.github.get_pull_request(pr_number),
                    "issue_comments": self.orchestrator.github.list_pull_request_issue_comments(pr_number),
                    "review_comments": self.orchestrator.github.list_pull_request_review_comments(pr_number),
                    "reviews": self.orchestrator.github.list_pull_request_reviews(pr_number),
                }
            except IntegrationError:
                pr_context = {}
        latest_run_dir = Path(str(latest_run["transcript_path"])).parent if latest_run and latest_run["transcript_path"] else None
        preview_session = self.state.get_preview_session(jira_key)
        return {
            "subtask": self._subtask_view(row),
            "description": description,
            "metadata": metadata,
            "worker_runs": worker_runs,
            "latest_run": self._worker_run_detail(latest_run) if latest_run is not None else None,
            "transcript_payload": transcript_payload,
            "evaluator_payload": evaluator_payload,
            "changed_files": changed_files,
            "tests": tests,
            "artifacts": self._list_artifacts(latest_run_dir),
            "jira_comments": jira_comments,
            "pr_context": pr_context,
            "notifications": [dict(item) for item in self.state.list_notifications_for_jira(jira_key)],
            "sensitive_output_requests": [
                self._sensitive_output_request_view(item)
                for item in self.state.list_sensitive_output_requests_for_subtask(jira_key, limit=50)
            ],
            "events": self._timeline_entries_for_subtask(jira_key, limit=80),
            "preview_session": dict(preview_session) if preview_session is not None else {},
        }

    def list_run_entries(self) -> List[RunHistoryEntry]:
        self._sync_active_run_state()
        return [self._run_entry(row) for row in self.state.list_orchestrator_runs(limit=100)]

    def get_run_detail(self, run_id: int) -> Dict[str, Any]:
        self._sync_active_run_state()
        row = self.state.get_orchestrator_run(run_id)
        if row is None:
            raise CommandError(f"Unknown run: {run_id}")
        run = self._run_entry(row)
        assert run is not None
        return {
            "run": run,
            "events": self._timeline_entries_for_run(run, limit=500),
            "stdout_preview": self._read_text(Path(run.stdout_path), limit=24000) if run.stdout_path else "",
            "stderr_preview": self._read_text(Path(run.stderr_path), limit=24000) if run.stderr_path else "",
        }

    def list_operator_action_entries(self) -> List[OperatorActionEntry]:
        return [self._operator_action_entry(row) for row in self.state.list_operator_actions(limit=100)]

    def list_parent_dependency_suggestion_views(self, status: str = "") -> List[ParentDependencySuggestionView]:
        rows = self.state.list_parent_dependency_suggestions(status=status or None, limit=500)
        return [self._parent_dependency_suggestion_view(row) for row in rows]

    def list_sensitive_output_request_views(self, status: str = "") -> List[SensitiveOutputRequestView]:
        rows = self.state.list_sensitive_output_requests(status=status or None, limit=500)
        return [self._sensitive_output_request_view(row) for row in rows]

    def list_operator_suggestion_views(
        self,
        status: str = "",
        order: str = "newest",
        collapse_duplicates: bool = False,
    ) -> List[OperatorSuggestionView]:
        rows = self.state.list_operator_suggestions(status=status or None, limit=500, order=order)
        if collapse_duplicates and (status or "pending") == "pending":
            rows = self._collapse_operator_suggestion_rows(rows, order=order)
        return [self._operator_suggestion_view(row) for row in rows]

    def _collapse_operator_suggestion_rows(self, rows: List[Any], order: str = "newest") -> List[Any]:
        grouped: Dict[str, List[Any]] = {}
        for row in rows:
            group_key = self._operator_suggestion_group_key(row)
            grouped.setdefault(group_key, []).append(row)
        collapsed: List[Any] = []
        for row in rows:
            group_key = self._operator_suggestion_group_key(row)
            members = grouped.pop(group_key, None)
            if not members:
                continue
            representative = members[0]
            collapsed.append(
                {
                    **dict(representative),
                    "_duplicate_count": len(members),
                    "_root_blocker_key": self._operator_suggestion_root_blocker_key(representative),
                }
            )
        return collapsed

    def _operator_suggestion_group_key(self, row: Any) -> str:
        root_blocker_key = self._operator_suggestion_root_blocker_key(row)
        if root_blocker_key:
            return root_blocker_key
        dedupe_key = str(row["dedupe_key"] or "").strip()
        if dedupe_key:
            return f"dedupe:{dedupe_key}"
        return f"id:{int(row['id'])}"

    def _operator_suggestion_root_blocker_key(self, row: Any) -> str:
        subtask_key = str(row["subtask_key"] or "").strip()
        subtask = self.state.get_subtask(subtask_key) if subtask_key else None
        dependency_root = self._subtask_dependency_root_key(subtask)
        if dependency_root:
            return dependency_root
        searchable = "\n".join(
            [
                str(row["title"] or ""),
                str(row["details"] or ""),
                str(row["suggested_action"] or ""),
                str(row["category"] or ""),
                str(row["related_path"] or ""),
                str(subtask["title"] or "") if subtask is not None else "",
                str(subtask["last_error"] or "") if subtask is not None else "",
            ]
        ).lower()
        marker_groups = {
            "blocker:worktree_git_metadata_permission": (
                "orig_head.lock",
                "git metadata write failure",
                "worktree permission",
                "operation not permitted",
                "permission denied",
            ),
            "blocker:pr_merge_recovery": (
                "approved recovery",
                "merge needed after approved recovery",
                "audited recovery pr merge follow-up",
                "merge conflict",
                "merge recovery",
                "rebase fallback",
                "pr merge",
                "merge failed",
            ),
            "blocker:asset_selection": (
                "asset selection",
                "select asset",
                "select the asset",
                "자산 선택",
                "asset",
            ),
            "blocker:base_branch_alignment": (
                "base branch",
                "base_branch",
                "기준 브랜치",
                "branch alignment",
                "branch mismatch",
            ),
            "blocker:unsupported_content_type": (
                "unsupported content type",
                "worker output normalization",
                "payload parsing failed",
                "list object has no attribute get",
            ),
        }
        for blocker_key, markers in marker_groups.items():
            if any(marker in searchable for marker in markers):
                return blocker_key
        return ""

    def _subtask_dependency_root_key(self, row: Any) -> str:
        current = row
        seen: set[str] = set()
        while current is not None:
            jira_key = str(current["jira_key"] or "").strip()
            if not jira_key or jira_key in seen:
                break
            seen.add(jira_key)
            reason = str(current["last_error"] or "").strip()
            blocked_key = self._dependency_gate_blocked_key(reason)
            if not blocked_key:
                return f"dependency:{jira_key}" if reason and self.orchestrator._row_is_blocked(dict(current)) else ""
            current = self.state.get_subtask(blocked_key)
        return ""

    def _dependency_gate_blocked_key(self, reason: str) -> str:
        if not self._is_dependency_gate_failure(reason):
            return ""
        match = re.search(
            r"Dependency gate failed:\s*([A-Z][A-Z0-9]+-\d+)\s+(?:is blocked|needs merge)",
            reason,
        )
        return match.group(1) if match else ""

    def list_manual_handoff_views(self, status: str = "") -> List[ManualHandoffView]:
        rows = self.state.list_manual_handoffs(status=status or None, limit=500)
        return [self._manual_handoff_view(row) for row in rows]

    def list_task_overlap_alert_views(self, status: str = "") -> List[TaskOverlapAlertView]:
        rows = self.state.list_task_overlap_alerts(status=status or None, limit=500)
        return [self._task_overlap_alert_view(row) for row in rows]

    def list_maintenance_request_views(self, statuses: Iterable[str] | None = None) -> List[MaintenanceRequestView]:
        rows = self.state.list_maintenance_requests(statuses=statuses, limit=500)
        return [self._maintenance_request_view(row) for row in rows]

    def create_maintenance_request(self, request_text: str, actor: str = "gui") -> MaintenanceRequestView:
        prompt = request_text.strip()
        if not prompt:
            raise CommandError("유지보수 요청 내용을 입력해주십시오.")
        if not self.orchestrator.planner.which():
            raise CommandError("Codex CLI를 찾지 못해 유지보수 패치 초안을 만들 수 없습니다.")
        title = self._maintenance_title(prompt)
        request_id = self.state.save_maintenance_request(
            title=title,
            request_text=prompt,
            status="running",
            actor=actor,
        )
        self._log_action(
            "create_maintenance_request",
            "maintenance_request",
            str(request_id),
            "running",
            actor,
            {"title": title, "request_preview": prompt[:500]},
        )
        self._start_maintenance_worker(request_id, prompt, actor)
        fresh = self.state.get_maintenance_request(request_id)
        if fresh is None:
            raise CommandError(f"Maintenance request disappeared: {request_id}")
        return self._maintenance_request_view(fresh)

    def _start_maintenance_worker(self, request_id: int, request_text: str, actor: str) -> None:
        thread = threading.Thread(
            target=self._execute_maintenance_request,
            args=(request_id, request_text, actor),
            daemon=True,
        )
        thread.start()

    def _execute_maintenance_request(self, request_id: int, request_text: str, actor: str) -> None:
        request_dir = self.maintenance_dir / "requests" / f"request-{request_id}"
        workspace_path = request_dir / "workspace"
        stdout_path = request_dir / "codex_stdout.txt"
        stderr_path = request_dir / "codex_stderr.txt"
        diff_path = request_dir / "changes.diff"
        request_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._copy_maintenance_workspace(workspace_path)
            self.state.update_maintenance_request(
                request_id,
                workspace_path=str(workspace_path),
                stdout_path=str(stdout_path),
                stderr_path=str(stderr_path),
                diff_path=str(diff_path),
            )
            execution_stdout = ""
            execution_stderr = ""
            timeout_recovered = False
            try:
                execution = self.orchestrator.planner._run_prompt_with_options(
                    self._maintenance_prompt(request_text),
                    workspace_path,
                    sandbox_mode="workspace-write",
                    timeout_seconds=max(
                        self.config.codex_exec_timeout_seconds,
                        MAINTENANCE_MIN_EXEC_TIMEOUT_SECONDS,
                    ),
                )
                execution_stdout = execution.stdout
                execution_stderr = execution.stderr
            except CommandError as exc:
                if not self._is_maintenance_timeout_error(exc):
                    raise
                changed_after_timeout, deleted_after_timeout = self._maintenance_changed_files(workspace_path)
                if not changed_after_timeout and not deleted_after_timeout:
                    raise
                timeout_recovered = True
                execution_stderr = self._truncate(str(exc), 20000)
                execution_stdout = (
                    "유지보수 에이전트가 시간 제한에 도달했지만, 시간 제한 직전까지 작성된 변경을 "
                    "작업 공간에서 회수해 검증했습니다."
                )
            stdout_path.write_text(execution_stdout, encoding="utf-8")
            stderr_path.write_text(execution_stderr, encoding="utf-8")
            changed_files, deleted_files = self._maintenance_changed_files(workspace_path)
            diff_text = self._maintenance_diff_text(workspace_path, changed_files, deleted_files)
            diff_path.write_text(diff_text, encoding="utf-8")
            tests = self._run_maintenance_validation(workspace_path, changed_files)
            status = "pending_approval" if changed_files or deleted_files else "completed_no_changes"
            diagnosis = self._maintenance_diagnosis(execution_stdout, tests, changed_files, deleted_files)
            if timeout_recovered:
                diagnosis = "시간 제한 초안 복구: 변경 파일을 보존하고 검증 단계까지 완료했습니다.\n" + diagnosis
            self.state.update_maintenance_request(
                request_id,
                status=status,
                diagnosis=diagnosis,
                tests_json=tests,
                changed_files=changed_files,
                deleted_files=deleted_files,
            )
            self._log_action(
                "finish_maintenance_request",
                "maintenance_request",
                str(request_id),
                status,
                actor,
                {
                    "changed_files": changed_files,
                    "deleted_files": deleted_files,
                    "diff_path": str(diff_path),
                },
            )
            if status == "pending_approval":
                if self._should_auto_apply_secretary_maintenance(actor, tests, changed_files, deleted_files):
                    try:
                        applied = self.apply_maintenance_request(request_id, actor=f"{actor}:auto-apply")
                        self._notify_secretary_maintenance_auto_apply_completed(applied, actor=f"{actor}:auto-apply")
                    except Exception as exc:
                        self._record_secretary_auto_apply_blocked(
                            request_id,
                            diagnosis,
                            f"자동 적용 실패: {exc}",
                        )
                        self._notify_secretary_maintenance_auto_apply_blocked(
                            request_id,
                            f"자동 적용 실패: {exc}",
                            actor=f"{actor}:auto-apply",
                        )
                        self._log_action(
                            "auto_apply_maintenance_request",
                            "maintenance_request",
                            str(request_id),
                            "failed",
                            actor,
                            {"error": str(exc)},
                        )
                else:
                    blocked_reason = self._secretary_auto_apply_blocked_reason(actor, tests, changed_files, deleted_files)
                    if blocked_reason:
                        self._record_secretary_auto_apply_blocked(request_id, diagnosis, blocked_reason)
                        self._notify_secretary_maintenance_auto_apply_blocked(
                            request_id,
                            blocked_reason,
                            actor=actor,
                        )
                        self._log_action(
                            "auto_apply_maintenance_request",
                            "maintenance_request",
                            str(request_id),
                            "skipped",
                            actor,
                            {"reason": blocked_reason},
                        )
            elif status == "completed_no_changes" and "office-secretary" in actor:
                self._notify_secretary_maintenance_completed_no_changes(request_id, actor=actor)
        except Exception as exc:
            raw_error = str(exc)
            error = self._maintenance_error_summary(raw_error)
            stderr_path.write_text(self._truncate(raw_error, 20000), encoding="utf-8")
            self.state.update_maintenance_request(
                request_id,
                status="failed",
                diagnosis=f"유지보수 패치 생성 실패: {error}",
                workspace_path=str(workspace_path),
                diff_path=str(diff_path),
                stdout_path=str(stdout_path),
                stderr_path=str(stderr_path),
            )
            self._log_action(
                "finish_maintenance_request",
                "maintenance_request",
                str(request_id),
                "failed",
                actor,
                {"error": error},
            )
            if "office-secretary" in actor:
                self._notify_secretary_maintenance_auto_apply_failed(request_id, error, actor=actor)

    def _is_maintenance_timeout_error(self, exc: Exception) -> bool:
        return "codex planner command timed out after" in str(exc).lower()

    def _maintenance_error_summary(self, error: str) -> str:
        text = str(error or "").strip()
        if not text:
            return "알 수 없는 유지보수 실행 오류"
        first_line = text.splitlines()[0].strip()
        return self._truncate(first_line, 800)

    def _secretary_auto_apply_blocked_reason(
        self,
        actor: str,
        tests: List[Dict[str, Any]],
        changed_files: List[str],
        deleted_files: List[str],
    ) -> str:
        if self.config.office_secretary_autonomy != "auto_apply":
            return ""
        if "office-secretary" not in actor:
            return ""
        if not changed_files and not deleted_files:
            return "자동 적용 보류: 변경 파일이 없어 원본에 적용할 내용이 없습니다."
        if not self._maintenance_tests_all_successful(tests):
            return "자동 적용 보류: 검증이 통과하지 않았습니다. diff와 검증 로그를 확인한 뒤 사람이 적용 여부를 결정해야 합니다."
        return ""

    def _record_secretary_auto_apply_blocked(self, request_id: int, diagnosis: str, reason: str) -> None:
        combined = "\n\n".join(part for part in [diagnosis.strip(), reason.strip()] if part)
        self.state.update_maintenance_request(request_id, status="pending_approval", diagnosis=combined)

    def _notify_secretary_maintenance_auto_apply_completed(self, maintenance: MaintenanceRequestView, actor: str) -> None:
        changed = maintenance.changed_files + [f"delete: {path}" for path in maintenance.deleted_files]
        file_summary = ", ".join(changed[:5]) if changed else "변경 파일 없음"
        if len(changed) > 5:
            file_summary += f" 외 {len(changed) - 5}개"
        restart_required = self._maintenance_apply_requires_gui_restart(maintenance)
        closure = self._secretary_auto_apply_closure_report_after_apply(
            maintenance,
            actor=actor,
            restart_required=restart_required,
        )
        followup: Optional[MaintenanceRequestView] = None
        followup_note = ""
        if not closure.get("suppress_followup"):
            followup, followup_note = self._create_secretary_auto_apply_followup(maintenance, closure, actor=actor)
        result_line = (
            "결과: 코드 적용과 운영 확인까지 완료했습니다."
            if closure["status"] == "closed"
            else "결과: 코드 적용은 완료했지만 운영 확인이 더 필요합니다."
        )
        if closure["status"] == "closed":
            next_action = "다음 행동: Request Task List에는 정상 PR 검토/민감 산출물 승인처럼 별도 검토가 필요한 항목만 남습니다."
        elif followup is not None:
            next_action = (
                f"다음 행동: 남은 항목을 이어서 처리하기 위해 제가 후속 유지보수 패치 #{followup.request_id} 생성을 시작했습니다. "
                "검증이 통과하면 동일한 자동 적용 규칙으로 원본 코드에 반영하고 다시 운영 확인까지 수행합니다."
            )
        elif followup_note:
            next_action = f"다음 행동: {followup_note}"
        else:
            next_action = (
                "다음 행동: 같은 유지보수 건의 후속 자동 시도는 1회로 제한되어 여기서 멈췄습니다. "
                "남은 항목은 Request Task List에서 확인한 뒤 더 구체적인 지시를 주시면 이어서 처리하겠습니다."
            )
        if restart_required:
            next_action += " GUI 서버가 이전 코드로 실행 중일 수 있으니 재시작하면 새 코드가 바로 반영됩니다."
        links = [
            {"label": "Request Task List", "href": "/requests"},
            {"label": "관리 콘솔", "href": "/dashboard"},
        ]
        if followup is not None:
            links.insert(
                0,
                {
                    "label": f"후속 유지보수 패치 #{followup.request_id}",
                    "href": f"/requests#maintenance-request-{followup.request_id}",
                },
            )
        message = "\n".join(
            [
                f"제가 유지보수 패치 #{maintenance.request_id} 자동 적용을 완료했습니다.",
                "",
                result_line,
                f"적용 대상: {maintenance.title}",
                f"변경 파일: {file_summary}",
                f"운영 확인: {closure['summary']}",
                closure["detail"],
                next_action,
            ]
        )
        self._append_office_secretary_session_message(
            message,
            actor=actor,
            links=links,
            command={"id": "restart-gui", "label": "GUI 재시작"} if restart_required else None,
        )

    def _secretary_auto_apply_closure_report_after_apply(
        self,
        maintenance: MaintenanceRequestView,
        actor: str,
        restart_required: bool,
    ) -> Dict[str, Any]:
        if not restart_required:
            return self._secretary_auto_apply_closure_report(maintenance, actor=actor)
        try:
            closure = self._secretary_auto_apply_closure_report_in_fresh_runtime(maintenance, actor=actor)
            self._log_action(
                "secretary_auto_apply_fresh_closure_check",
                "maintenance_request",
                str(maintenance.request_id),
                str(closure.get("status") or "unknown"),
                actor,
                {
                    "summary": closure.get("summary", ""),
                    "remaining_items": closure.get("remaining_items", []),
                },
            )
            return closure
        except Exception as exc:
            error = self._maintenance_error_summary(str(exc))
            self._log_action(
                "secretary_auto_apply_fresh_closure_check",
                "maintenance_request",
                str(maintenance.request_id),
                "failed",
                actor,
                {"error": error},
            )
            return {
                "status": "incomplete",
                "summary": "새 코드 기준 운영 확인을 완료하지 못했습니다.",
                "detail": (
                    "GUI/오케스트레이터 핵심 코드가 바뀌었지만 별도 프로세스 재검증이 실패했습니다. "
                    f"이유: {error}\n"
                    "패치 적용 자체는 끝났으나, 현재 화면의 완료 여부는 낡은 프로세스 기준일 수 있습니다. "
                    "GUI를 재시작한 뒤 Request Task List를 다시 확인해주십시오."
                ),
                "remaining_items": [],
                "suppress_followup": True,
            }

    def _secretary_auto_apply_closure_report_in_fresh_runtime(
        self,
        maintenance: MaintenanceRequestView,
        actor: str,
    ) -> Dict[str, Any]:
        payload = self._fresh_runtime_config_payload()
        marker = "__SECRETARY_CLOSURE_REPORT__"
        script = f"""
import json
import os
from pathlib import Path

from multi_ai_orchestrator.admin.service import AdminService
from multi_ai_orchestrator.config import AppConfig

payload = json.loads(os.environ["SECRETARY_CLOSURE_CONFIG_JSON"])
for key in (
    "app_root",
    "runtime_dir",
    "runtime_override_path",
    "provider_registry_path",
    "state_db_path",
    "artifact_dir",
    "event_log_dir",
    "lock_dir",
    "reference_workspace_root",
    "repo_root",
    "worktree_root",
    "codex_home",
):
    payload[key] = Path(payload[key])
for key in ("claude_extra_args", "worker_provider_priority"):
    payload[key] = tuple(payload[key])
config = AppConfig(**payload)
service = AdminService(config)
request_id = int(os.environ["SECRETARY_CLOSURE_REQUEST_ID"])
row = service.state.get_maintenance_request(request_id)
if row is None:
    raise SystemExit(f"maintenance request {{request_id}} not found")
maintenance = service._maintenance_request_view(row)
report = service._secretary_auto_apply_closure_report(
    maintenance,
    actor=os.environ["SECRETARY_CLOSURE_ACTOR"],
)
print("{marker}" + json.dumps(report, ensure_ascii=False, sort_keys=True))
"""
        env = os.environ.copy()
        env["SECRETARY_CLOSURE_CONFIG_JSON"] = json.dumps(payload, ensure_ascii=False)
        env["SECRETARY_CLOSURE_REQUEST_ID"] = str(maintenance.request_id)
        env["SECRETARY_CLOSURE_ACTOR"] = actor
        source_root = Path(__file__).resolve().parents[2]
        pythonpath_entries = [str(source_root)]
        existing_pythonpath = env.get("PYTHONPATH", "")
        if existing_pythonpath:
            pythonpath_entries.append(existing_pythonpath)
        env["PYTHONPATH"] = os.pathsep.join(pythonpath_entries)
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(self.config.app_root),
            env=env,
            text=True,
            capture_output=True,
            timeout=SECRETARY_FRESH_CLOSURE_TIMEOUT_SECONDS,
            check=False,
        )
        if result.returncode != 0:
            stderr = self._truncate(result.stderr.strip() or result.stdout.strip(), 1200)
            raise CommandError(stderr or f"fresh closure subprocess exited with {result.returncode}")
        for line in reversed(result.stdout.splitlines()):
            if line.startswith(marker):
                payload_text = line[len(marker) :]
                report = json.loads(payload_text)
                if not isinstance(report, dict):
                    raise CommandError("fresh closure subprocess returned a non-object report")
                return report
        raise CommandError("fresh closure subprocess did not return a closure report")

    def _fresh_runtime_config_payload(self) -> Dict[str, Any]:
        payload = asdict(self.config)
        for key, value in list(payload.items()):
            if isinstance(value, Path):
                payload[key] = str(value)
            elif isinstance(value, tuple):
                payload[key] = list(value)
        return payload

    def _create_secretary_auto_apply_followup(
        self,
        maintenance: MaintenanceRequestView,
        closure: Dict[str, Any],
        actor: str,
    ) -> tuple[Optional[MaintenanceRequestView], str]:
        if closure.get("status") == "closed":
            return None, ""
        if self.config.office_secretary_autonomy != "auto_apply":
            return None, ""
        if "office-secretary" not in actor:
            return None, ""
        depth = self._secretary_auto_apply_followup_depth(maintenance.request_text)
        if depth >= SECRETARY_AUTO_APPLY_FOLLOWUP_LIMIT:
            self._log_action(
                "secretary_auto_apply_followup_skipped",
                "maintenance_request",
                str(maintenance.request_id),
                "skipped",
                actor,
                {
                    "reason": "followup_limit_reached",
                    "depth": depth,
                    "remaining_items": closure.get("remaining_items", []),
                },
            )
            return (
                None,
                "같은 유지보수 건의 후속 자동 시도는 1회로 제한되어 여기서 멈췄습니다. "
                "남은 항목은 Request Task List에서 확인한 뒤 더 구체적인 지시를 주시면 이어서 처리하겠습니다.",
            )
        request_text = self._secretary_auto_apply_followup_request_text(
            maintenance,
            closure,
            depth=depth + 1,
        )
        try:
            followup = self.create_maintenance_request(request_text, actor=f"{actor}:closure-followup")
        except Exception as exc:
            error = self._maintenance_error_summary(str(exc))
            self._log_action(
                "secretary_auto_apply_followup_create_failed",
                "maintenance_request",
                str(maintenance.request_id),
                "failed",
                actor,
                {
                    "error": error,
                    "depth": depth + 1,
                    "remaining_items": closure.get("remaining_items", []),
                },
            )
            return (
                None,
                f"남은 항목을 이어서 처리할 후속 유지보수 패치 생성을 시도했지만 실패했습니다. 이유: {error}",
            )
        self._log_action(
            "secretary_auto_apply_followup_created",
            "maintenance_request",
            str(maintenance.request_id),
            "running",
            actor,
            {
                "followup_request_id": followup.request_id,
                "depth": depth + 1,
                "remaining_items": closure.get("remaining_items", []),
            },
        )
        return followup, ""

    def _secretary_auto_apply_followup_depth(self, text: str) -> int:
        depths: List[int] = []
        for match in re.finditer(
            rf"{re.escape(SECRETARY_AUTO_APPLY_FOLLOWUP_MARKER)}\s*(\d+)",
            str(text or ""),
            re.IGNORECASE,
        ):
            try:
                depths.append(int(match.group(1)))
            except ValueError:
                continue
        return max(depths) if depths else 0

    def _secretary_auto_apply_followup_request_text(
        self,
        maintenance: MaintenanceRequestView,
        closure: Dict[str, Any],
        depth: int,
    ) -> str:
        remaining_items = [str(item) for item in closure.get("remaining_items", []) if str(item).strip()]
        remaining_detail = self._secretary_remaining_request_task_detail(remaining_items)
        return "\n".join(
            [
                f"{SECRETARY_AUTO_APPLY_FOLLOWUP_MARKER} {depth}",
                "",
                f"이전 유지보수 패치 #{maintenance.request_id}를 자동 적용했지만 운영 확인이 아직 닫히지 않았습니다.",
                "사용자는 문제 해결을 요청했으므로 남은 Request Task List 항목을 다시 분석하고, 실제로 항목이 사라지도록 오케스트레이터 코드를 보강해주십시오.",
                "",
                "남은 항목:",
                closure.get("detail", "남은 항목 상세 없음"),
                remaining_detail,
                "",
                "이전 패치 요약:",
                f"- 제목: {maintenance.title}",
                f"- 변경 파일: {', '.join(maintenance.changed_files[:10]) or '없음'}",
                f"- 진단: {self._truncate(maintenance.diagnosis, 1600)}",
                "",
                "완료 기준:",
                "- 관련 GP 키가 Request Task List의 수동 조치 필요/dependency gate 잔여 항목에서 사라져야 합니다.",
                "- 단순히 재큐잉만 하고 끝내지 말고, 재큐잉 후에도 동일 blocker가 반복 감지되는지 평가 로직까지 확인해야 합니다.",
                "- 변경 후 테스트를 추가하거나 기존 테스트를 갱신해 같은 미완료 closure가 반복되지 않도록 해주십시오.",
            ]
        )

    def _secretary_remaining_request_task_detail(self, jira_keys: Iterable[str]) -> str:
        keys = [str(item).strip() for item in jira_keys if str(item).strip()]
        if not keys:
            return "- 현재 남은 Jira 키를 특정하지 못했습니다. Request Task List 전체를 기준으로 원인을 다시 확인하십시오."
        request_tasks = self.request_task_list()
        details: List[str] = []
        for item in list(request_tasks["manual_attention_parents"]) + list(request_tasks["manual_attention_subtasks"]):
            item_key = str(getattr(item, "jira_key", "") or "")
            parent_key = str(getattr(item, "parent_jira_key", "") or "")
            if item_key not in keys and parent_key not in keys:
                continue
            reason = str(
                getattr(item, "last_error", "")
                or getattr(item, "latest_worker_summary", "")
                or getattr(item, "status", "")
                or ""
            ).strip()
            details.append(
                f"- {item_key}: {getattr(item, 'title', '')} / 상태 {getattr(item, 'status', '')} / 사유 {self._truncate(reason, 500)}"
            )
        if details:
            return "\n".join(["현재 Request Task List 상세:"] + details)
        return "현재 Request Task List 상세: 지정된 키가 더 이상 수동 조치 목록에 없거나 dependency gate 목록으로만 남아 있습니다."

    def _maintenance_apply_requires_gui_restart(self, maintenance: MaintenanceRequestView) -> bool:
        changed_paths = list(maintenance.changed_files) + list(maintenance.deleted_files)
        restart_prefixes = (
            "multi_ai_orchestrator/",
            "scripts/",
        )
        restart_files = {
            "pyproject.toml",
            "setup.cfg",
            "setup.py",
            "requirements.txt",
        }
        for path in changed_paths:
            normalized = str(path or "").replace("\\", "/").lstrip("/")
            if not normalized:
                continue
            if normalized in restart_files:
                return True
            if any(normalized.startswith(prefix) for prefix in restart_prefixes):
                return True
        return False

    def _secretary_auto_apply_closure_report(self, maintenance: MaintenanceRequestView, actor: str) -> Dict[str, Any]:
        related_keys = self._extract_jira_keys(
            "\n".join([maintenance.title, maintenance.request_text, maintenance.diagnosis])
        )
        related = set(related_keys)
        request_tasks = self.request_task_list()

        def item_matches(item: Any) -> bool:
            if not related:
                return True
            item_key = str(getattr(item, "jira_key", "") or "")
            parent_key = str(getattr(item, "parent_jira_key", "") or "")
            return item_key in related or parent_key in related

        manual_items = [
            item.jira_key
            for item in list(request_tasks["manual_attention_parents"]) + list(request_tasks["manual_attention_subtasks"])
            if item_matches(item)
        ]
        dependency_gate_items = []
        stale_dependency_items = []
        for jira_key in related:
            row = self.state.get_subtask(jira_key)
            if row is None:
                continue
            reason = str(row["last_error"] or "").strip()
            if not self._is_dependency_gate_failure(reason):
                continue
            gate = self.orchestrator._dependency_gate(dict(row))
            if gate and gate.startswith("blocked:"):
                dependency_gate_items.append(jira_key)
            else:
                stale_dependency_items.append(jira_key)

        if manual_items or dependency_gate_items or stale_dependency_items:
            remaining = list(dict.fromkeys(manual_items + dependency_gate_items + stale_dependency_items))
            summary = f"적용은 끝났지만 관련 운영 항목 {len(remaining)}건이 아직 남아 있습니다."
            detail = "남은 항목: " + ", ".join(remaining[:8])
            if len(remaining) > 8:
                detail += f" 외 {len(remaining) - 8}건"
            if stale_dependency_items:
                detail += "\n주의: " + ", ".join(stale_dependency_items[:8]) + "에는 현재 gate와 맞지 않는 과거 dependency 오류가 남아 있습니다."
            status = "incomplete"
        else:
            remaining = []
            summary = "관련 수동 조치와 dependency gate가 닫혔습니다."
            detail = "남은 일: 없음. 완료된 유지보수 패치 카드는 숨겨지고, 정상적인 PR 검토/민감 산출물 승인 항목만 별도로 남을 수 있습니다."
            status = "closed"
        self._log_action(
            "secretary_auto_apply_closure_check",
            "maintenance_request",
            str(maintenance.request_id),
            status,
            actor,
            {
                "related_keys": related_keys,
                "manual_attention_remaining": manual_items,
                "dependency_gate_remaining": dependency_gate_items,
                "stale_dependency_gate_remaining": stale_dependency_items,
                "request_counts": {
                    "manual_attention": len(request_tasks["manual_attention_parents"]) + len(request_tasks["manual_attention_subtasks"]),
                    "maintenance_requests": len(request_tasks["maintenance_requests"]),
                },
            },
        )
        return {"status": status, "summary": summary, "detail": detail, "remaining_items": remaining}

    def _notify_secretary_maintenance_auto_apply_blocked(self, request_id: int, reason: str, actor: str) -> None:
        message = "\n".join(
            [
                f"제가 유지보수 패치 #{request_id} 자동 적용을 보류했습니다.",
                f"- 이유: {reason}",
                "diff와 검증 로그를 확인한 뒤 사람이 수동 적용하거나 거절할 수 있도록 Request Task List에 남겨두었습니다.",
            ]
        )
        self._append_office_secretary_session_message(
            message,
            actor=actor,
            links=[{"label": f"유지보수 패치 #{request_id} 확인", "href": f"/requests#maintenance-request-{request_id}"}],
        )

    def _notify_secretary_maintenance_auto_apply_failed(self, request_id: int, error: str, actor: str) -> None:
        message = "\n".join(
            [
                f"제가 유지보수 패치 #{request_id} 생성을 완료하지 못했습니다.",
                f"- 이유: {error}",
                "패치가 만들어지지 않았기 때문에 자동 적용할 변경 사항도 없습니다. 실패 항목은 Request Task List에서 확인하거나 닫을 수 있습니다.",
            ]
        )
        self._append_office_secretary_session_message(
            message,
            actor=actor,
            links=[{"label": f"유지보수 패치 #{request_id} 실패 항목 확인", "href": f"/requests#maintenance-request-{request_id}"}],
        )

    def _notify_secretary_maintenance_completed_no_changes(self, request_id: int, actor: str) -> None:
        message = "\n".join(
            [
                f"제가 유지보수 패치 #{request_id} 검토를 완료했지만 적용할 변경 파일이 없었습니다.",
                "Request Task List는 변경이 없는 완료 항목을 숨기므로, 해당 카드가 서류함에서 사라지는 것이 정상입니다.",
            ]
        )
        self._append_office_secretary_session_message(
            message,
            actor=actor,
            links=[{"label": "Request Task List", "href": "/requests"}],
        )

    def apply_maintenance_request(self, request_id: int, actor: str = "gui") -> MaintenanceRequestView:
        row = self.state.get_maintenance_request(request_id)
        if row is None:
            raise CommandError(f"Unknown maintenance request: {request_id}")
        if str(row["status"] or "") != "pending_approval":
            raise CommandError("승인 대기 상태의 유지보수 패치만 적용할 수 있습니다.")
        workspace_path = Path(str(row["workspace_path"] or ""))
        if not workspace_path.is_dir():
            raise CommandError("유지보수 worktree를 찾을 수 없습니다.")
        changed_files = self._json_load(str(row["changed_files_json"] or "[]"), [])
        deleted_files = self._json_load(str(row["deleted_files_json"] or "[]"), [])
        for relative_path in changed_files:
            rel = self._safe_maintenance_relative_path(str(relative_path))
            source = workspace_path / rel
            destination = self.config.app_root / rel
            if not source.is_file():
                raise CommandError(f"패치 원본 파일을 찾을 수 없습니다: {rel}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        for relative_path in deleted_files:
            rel = self._safe_maintenance_relative_path(str(relative_path))
            target = self.config.app_root / rel
            if target.is_file():
                target.unlink()
        validation = self._run_maintenance_validation(self.config.app_root, changed_files)
        self.state.update_maintenance_request(
            request_id,
            status="applied",
            tests_json=validation,
        )
        self._log_action(
            "apply_maintenance_request",
            "maintenance_request",
            str(request_id),
            "success",
            actor,
            {"changed_files": changed_files, "deleted_files": deleted_files},
        )
        try:
            reconciliation = self._reconcile_maintenance_request_effects(row, actor=actor)
            self._log_action(
                "reconcile_maintenance_request_effects",
                "maintenance_request",
                str(request_id),
                "success",
                actor,
                reconciliation,
            )
        except Exception as exc:
            self._log_action(
                "reconcile_maintenance_request_effects",
                "maintenance_request",
                str(request_id),
                "failed",
                actor,
                {"error": str(exc)},
            )
        fresh = self.state.get_maintenance_request(request_id)
        if fresh is None:
            raise CommandError(f"Maintenance request disappeared: {request_id}")
        return self._maintenance_request_view(fresh)

    def _reconcile_maintenance_request_effects(self, row: Any, actor: str) -> Dict[str, Any]:
        raw_mentioned_keys = self._extract_jira_keys(
            "\n".join(
                [
                    str(row["title"] or ""),
                    str(row["request_text"] or ""),
                    str(row["diagnosis"] or ""),
                ]
            )
        )
        mentioned_keys = [jira_key for jira_key in raw_mentioned_keys if self.state.get_subtask(jira_key) is not None]
        completed_blockers: List[str] = []
        requeued_blockers: List[str] = []
        merge_needed_blockers: List[str] = []
        requeued_waiters: List[str] = []
        cleared_stale_waiters: List[str] = []
        resolved_suggestions: List[int] = []
        collapsed_suggestions: List[int] = []
        released_root_blocker_keys: set[str] = set()
        skipped: Dict[str, str] = {}
        request_context = "\n".join(
            [
                str(row["title"] or ""),
                str(row["request_text"] or ""),
                str(row["diagnosis"] or ""),
            ]
        )

        for jira_key in mentioned_keys:
            subtask = self.state.get_subtask(jira_key)
            merge_gate_resolution = self._reconcile_maintenance_approved_merge_gate_subtask(subtask, actor=actor)
            if merge_gate_resolution == "completed":
                if subtask is not None:
                    released_root_blocker_keys.add(self._operator_suggestion_root_blocker_key_for_subtask(subtask))
                    released_root_blocker_keys.add(f"dependency:{jira_key}")
                completed_blockers.append(jira_key)
            elif merge_gate_resolution == "merge_needed":
                merge_needed_blockers.append(jira_key)
            elif self._maintenance_resolved_blocker_has_evidence(subtask):
                if subtask is not None:
                    released_root_blocker_keys.add(self._operator_suggestion_root_blocker_key_for_subtask(subtask))
                    released_root_blocker_keys.add(f"dependency:{jira_key}")
                self._complete_resolved_maintenance_blocker(subtask, actor=actor)
                completed_blockers.append(jira_key)
            elif self._maintenance_policy_fixed_blocker_should_requeue(subtask, request_context):
                if subtask is not None:
                    released_root_blocker_keys.add(self._operator_suggestion_root_blocker_key_for_subtask(subtask))
                    released_root_blocker_keys.add(f"dependency:{jira_key}")
                self._requeue_maintenance_policy_fixed_blocker(subtask, actor=actor)
                requeued_blockers.append(jira_key)
            elif self._maintenance_cooldown_recovery_should_requeue(subtask, request_context):
                if subtask is not None:
                    released_root_blocker_keys.add(self._operator_suggestion_root_blocker_key_for_subtask(subtask))
                    released_root_blocker_keys.add(f"dependency:{jira_key}")
                self._requeue_maintenance_policy_fixed_blocker(subtask, actor=actor)
                requeued_blockers.append(jira_key)
            else:
                self._refresh_maintenance_rework_reason(subtask, actor=actor)

        released_blockers = completed_blockers + requeued_blockers
        for jira_key in self._maintenance_dependency_requeue_candidates(mentioned_keys, released_blockers):
            if jira_key in released_blockers:
                continue
            subtask = self.state.get_subtask(jira_key)
            if subtask is None:
                skipped[jira_key] = "subtask not found"
                continue
            reason = str(subtask["last_error"] or "").strip()
            if not self._is_dependency_gate_failure(reason):
                continue
            gate = self.orchestrator._dependency_gate(dict(subtask))
            if gate is not None and gate.startswith("blocked:"):
                skipped[jira_key] = gate
                continue
            if gate == "waiting":
                self._clear_stale_dependency_gate_subtask(subtask, reason, actor=actor)
                cleared_stale_waiters.append(jira_key)
            else:
                self._requeue_dependency_recovered_subtask(subtask, reason, actor=actor)
                requeued_waiters.append(jira_key)
            released_root_blocker_keys.add(f"dependency:{jira_key}")

        resolved_suggestions.extend(
            self._resolve_recovered_operator_suggestions(
                released_subtask_keys=released_blockers + requeued_waiters + cleared_stale_waiters,
                released_root_blocker_keys=released_root_blocker_keys,
                actor=actor,
            )
        )
        collapsed_suggestions.extend(self._reconcile_duplicate_operator_suggestions(actor=actor))

        return {
            "mentioned_keys": mentioned_keys,
            "ignored_non_subtask_keys": [jira_key for jira_key in raw_mentioned_keys if jira_key not in mentioned_keys],
            "completed_resolved_blockers": completed_blockers,
            "requeued_policy_fixed_blockers": requeued_blockers,
            "merge_needed_blockers": merge_needed_blockers,
            "requeued_dependency_waiters": requeued_waiters,
            "cleared_stale_dependency_waiters": cleared_stale_waiters,
            "resolved_operator_suggestions": resolved_suggestions,
            "collapsed_duplicate_operator_suggestions": collapsed_suggestions,
            "skipped": skipped,
        }

    def _refresh_maintenance_rework_reason(self, row: Any, actor: str) -> None:
        if row is None or not self.orchestrator._row_is_blocked(dict(row)):
            return
        refreshed_reason = self._maintenance_rework_reason(row)
        if not refreshed_reason:
            return
        current_reason = str(row["last_error"] or "").strip()
        if refreshed_reason == current_reason:
            return
        self.state.update_subtask_status(str(row["jira_key"]), str(row["status"] or ""), last_error=refreshed_reason)
        self._log_action(
            "refresh_maintenance_rework_reason",
            "subtask",
            str(row["jira_key"]),
            "success",
            actor,
            {"previous_reason": current_reason, "updated_reason": refreshed_reason},
        )

    def _maintenance_rework_reason(self, row: Any) -> str:
        last_error = str(row["last_error"] or "").strip()
        if "Acceptance criterion missing evidence" not in last_error:
            return last_error
        latest_run = self.state.get_latest_worker_run(str(row["jira_key"]))
        if latest_run is None:
            return last_error
        evaluator = self._json_load(str(latest_run["evaluator_json"] or "{}"), {})
        artifacts = evaluator.get("evidence_artifacts") if isinstance(evaluator, dict) else []
        if not isinstance(artifacts, list):
            artifacts = []
        if any(
            isinstance(item, dict)
            and str(item.get("kind") or "") == "asset_preservation"
            and isinstance(item.get("files"), list)
            and item.get("files")
            for item in artifacts
        ):
            return last_error
        if "배경·장식 PNG와 사이드카 JSON" not in last_error:
            return last_error
        detail = (
            "재작업 필요: 이번 실행에서 보존된 배경·장식 PNG와 `.codex-image.json` 쌍을 "
            "`completed_criteria.evidence_files` 또는 evaluator evidence_artifacts로 명시적으로 수집해야 합니다."
        )
        if detail in last_error:
            return last_error
        return f"{last_error}\n{detail}"

    def _reconcile_recent_applied_maintenance_requests(self, actor: str) -> None:
        rows = self.state.list_maintenance_requests(statuses=("applied",), limit=10)
        if not rows:
            return
        reconciled_keys = {
            str(action["target_key"])
            for action in self.state.list_operator_actions(limit=500)
            if str(action["action"]) == "reconcile_applied_maintenance_request_effects"
            and str(action["target_type"]) == "maintenance_request"
        }
        for row in rows:
            request_id = str(row["id"])
            if request_id in reconciled_keys and not self._maintenance_request_has_actionable_reconciliation(row):
                continue
            try:
                result = self._reconcile_maintenance_request_effects(row, actor=actor)
                self._log_action(
                    "reconcile_applied_maintenance_request_effects",
                    "maintenance_request",
                    request_id,
                    "success",
                    actor,
                    result,
                )
            except Exception as exc:
                self._log_action(
                    "reconcile_applied_maintenance_request_effects",
                    "maintenance_request",
                    request_id,
                    "failed",
                    actor,
                    {"error": str(exc)},
                )

    def _maintenance_request_has_actionable_reconciliation(self, row: Any) -> bool:
        request_context = "\n".join(
            [
                str(row["title"] or ""),
                str(row["request_text"] or ""),
                str(row["diagnosis"] or ""),
            ]
        )
        mentioned_keys = [
            jira_key
            for jira_key in self._extract_jira_keys(request_context)
            if self.state.get_subtask(jira_key) is not None
        ]
        released_keys: List[str] = []
        for jira_key in mentioned_keys:
            subtask = self.state.get_subtask(jira_key)
            if subtask is None:
                continue
            if self._maintenance_subtask_needs_merge_gate_reconciliation(subtask):
                return True
            if self._maintenance_resolved_blocker_has_evidence(subtask):
                return True
            if self._maintenance_policy_fixed_blocker_should_requeue(subtask, request_context):
                return True
            if self._maintenance_cooldown_recovery_should_requeue(subtask, request_context):
                return True
            if not self.orchestrator._row_is_blocked(dict(subtask)):
                released_keys.append(jira_key)

        for jira_key in self._maintenance_dependency_requeue_candidates(mentioned_keys, released_keys):
            subtask = self.state.get_subtask(jira_key)
            if subtask is None:
                continue
            reason = str(subtask["last_error"] or "").strip()
            if not self._is_dependency_gate_failure(reason):
                continue
            gate = self.orchestrator._dependency_gate(dict(subtask))
            if gate is None or not gate.startswith("blocked:"):
                return True
        return False

    def _operator_suggestion_root_blocker_key_for_subtask(self, row: Any) -> str:
        dependency_root = self._subtask_dependency_root_key(row)
        if dependency_root:
            return dependency_root
        return self._operator_suggestion_root_blocker_key(
            {
                "id": 0,
                "subtask_key": str(row["jira_key"] or ""),
                "title": str(row["title"] or ""),
                "details": str(row["last_error"] or ""),
                "suggested_action": "",
                "category": "",
                "related_path": "",
                "dedupe_key": "",
            }
        )

    def _resolve_recovered_operator_suggestions(
        self,
        *,
        released_subtask_keys: List[str],
        released_root_blocker_keys: set[str],
        actor: str,
    ) -> List[int]:
        released_key_set = {key for key in released_subtask_keys if key}
        resolved_ids: List[int] = []
        for suggestion in self.state.list_operator_suggestions(status="pending", limit=1000):
            suggestion_id = int(suggestion["id"])
            subtask_key = str(suggestion["subtask_key"] or "").strip()
            subtask = self.state.get_subtask(subtask_key) if subtask_key else None
            if subtask is None:
                continue
            subtask_status = str(subtask["status"] or "")
            if subtask_status not in {self.config.jira_subtask_queued_status, self.config.jira_subtask_done_status}:
                continue
            root_blocker_key = self._operator_suggestion_root_blocker_key(suggestion)
            if root_blocker_key:
                if root_blocker_key not in released_root_blocker_keys and subtask_key not in released_key_set:
                    continue
            elif subtask_key not in released_key_set:
                continue
            self.state.update_operator_suggestion_status(suggestion_id, "resolved")
            resolved_ids.append(suggestion_id)
            self._log_action(
                "resolve_recovered_operator_suggestion",
                "operator_suggestion",
                str(suggestion_id),
                "success",
                actor,
                {
                    "subtask_key": subtask_key,
                    "root_blocker_key": root_blocker_key,
                    "subtask_status": subtask_status,
                },
            )
        return resolved_ids

    def _reconcile_duplicate_operator_suggestions(self, actor: str) -> List[int]:
        pending_rows = self.state.list_operator_suggestions(status="pending", limit=1000, order="newest")
        grouped: Dict[str, List[Any]] = {}
        for row in pending_rows:
            grouped.setdefault(self._operator_suggestion_group_key(row), []).append(row)
        resolved_ids: List[int] = []
        for members in grouped.values():
            for duplicate in members[1:]:
                suggestion_id = int(duplicate["id"])
                self.state.update_operator_suggestion_status(suggestion_id, "resolved")
                resolved_ids.append(suggestion_id)
                self._log_action(
                    "resolve_duplicate_operator_suggestion",
                    "operator_suggestion",
                    str(suggestion_id),
                    "success",
                    actor,
                    {
                        "dedupe_key": str(duplicate["dedupe_key"] or ""),
                        "root_blocker_key": self._operator_suggestion_root_blocker_key(duplicate),
                    },
                )
        return resolved_ids

    def _maintenance_dependency_requeue_candidates(self, mentioned_keys: List[str], released_keys: List[str]) -> List[str]:
        candidates = list(dict.fromkeys(mentioned_keys))
        frontier = list(dict.fromkeys(released_keys))
        if not frontier:
            return candidates
        seen_candidates = set(candidates)
        seen_frontier = set(frontier)
        rows = list(self.state.list_subtasks())
        while frontier:
            current = frontier.pop(0)
            for row in rows:
                jira_key = str(row["jira_key"])
                dependencies = self._json_load(str(row["dependencies_json"] or "[]"), [])
                if not any(str(dependency) == current for dependency in dependencies):
                    continue
                if jira_key not in seen_candidates:
                    candidates.append(jira_key)
                    seen_candidates.add(jira_key)
                if jira_key not in seen_frontier:
                    frontier.append(jira_key)
                    seen_frontier.add(jira_key)
        return candidates

    def _maintenance_resolved_blocker_has_evidence(self, row: Any) -> bool:
        if not self.orchestrator._row_is_blocked(dict(row)):
            return False
        last_error = str(row["last_error"] or "").strip()
        if not last_error or self._is_dependency_gate_failure(last_error):
            return False
        if self._maintenance_blocker_evaluation_passes_now(row):
            return True
        latest_run = self.state.get_latest_worker_run(str(row["jira_key"]))
        if latest_run is None:
            return False
        changed_files = self._json_load(str(latest_run["changed_files_json"] or "[]"), [])
        if changed_files:
            return False
        tests = self._json_load(str(latest_run["tests_json"] or "[]"), [])
        evaluator = self._json_load(str(latest_run["evaluator_json"] or "{}"), {})
        reasons = evaluator.get("reasons") if isinstance(evaluator, dict) else []
        evidence_text = "\n".join([last_error] + [str(reason) for reason in (reasons or [])])
        meta_block_markers = (
            "No repository changes were produced",
            "Acceptance criterion missing evidence",
            "missing evidence",
        )
        if not any(marker in evidence_text for marker in meta_block_markers):
            return False
        if self._maintenance_git_sync_noop_success(row, latest_run, tests, evidence_text):
            return True
        if not self._maintenance_tests_all_successful(tests):
            return False
        if self._maintenance_asset_preservation_evidence_missing(latest_run, last_error, evaluator):
            return False
        return self._maintenance_blocker_is_setup_or_repair_task(row)

    def _maintenance_subtask_needs_merge_gate_reconciliation(self, row: Any) -> bool:
        if row is None:
            return False
        if str(row["status"] or "") == self.config.jira_subtask_done_status:
            return False
        jira_key = str(row["jira_key"] or "")
        if not jira_key or not self.orchestrator._latest_worker_run_is_approved(jira_key):
            return False
        return self.orchestrator._merged_dependency_completion_state(dict(row)) in {"complete", "merge_needed"}

    def _reconcile_maintenance_approved_merge_gate_subtask(self, row: Any, actor: str) -> str:
        if not self._maintenance_subtask_needs_merge_gate_reconciliation(row):
            return ""
        merge_state = self.orchestrator._merged_dependency_completion_state(dict(row))
        if merge_state == "complete":
            self._resolve_approved_recovery_merge_follow_up(row, actor=actor)
            self._complete_resolved_maintenance_blocker(row, actor=actor)
            return "completed"
        if merge_state != "merge_needed":
            return ""
        if self._attempt_maintenance_approved_recovery_pr_merge(row, actor=actor):
            refreshed = self.state.get_subtask(str(row["jira_key"] or ""))
            if refreshed is not None:
                self._resolve_approved_recovery_merge_follow_up(refreshed, actor=actor)
                self._complete_resolved_maintenance_blocker(refreshed, actor=actor)
            return "completed"
        self._mark_maintenance_merge_needed_subtask(row, actor=actor)
        self._promote_maintenance_merge_needed_follow_up(row, actor=actor)
        return "merge_needed"

    def _attempt_maintenance_approved_recovery_pr_merge(self, row: Any, actor: str) -> bool:
        jira_key = str(row["jira_key"] or "")
        pr_row = self.state.get_pull_request_for_subtask(jira_key)
        pr_number = int(row["pr_number"] or 0)
        if pr_row is not None:
            try:
                pr_number = pr_number or int(pr_row["pr_number"] or 0)
            except (TypeError, ValueError):
                pr_number = pr_number or 0
        if pr_number <= 0:
            self._log_action(
                "attempt_approved_recovery_pr_merge",
                "subtask",
                jira_key,
                "blocked",
                actor,
                {"reason": "no pull request number recorded"},
            )
            return False
        if pr_row is not None and str(pr_row["status"] or "").strip().lower() != "open":
            self._log_action(
                "attempt_approved_recovery_pr_merge",
                "subtask",
                jira_key,
                "blocked",
                actor,
                {"pr_number": pr_number, "reason": f"pull request status is {str(pr_row['status'] or '').strip().lower() or 'unknown'}"},
            )
            return False
        try:
            response = self.orchestrator.github.merge_pull_request(
                pr_number,
                commit_title=f"[{jira_key}] Merge approved recovery PR",
                commit_message=(
                    "Approved recovery PR merged by orchestrator maintenance reconciliation.\n"
                    f"Subtask: {jira_key}"
                ),
            )
        except Exception as exc:
            self._log_action(
                "attempt_approved_recovery_pr_merge",
                "subtask",
                jira_key,
                "failed",
                actor,
                {"pr_number": pr_number, "error": str(exc)},
            )
            return False
        merged = bool(response.get("merged"))
        pr_url = (
            str(response.get("html_url") or response.get("url") or row["pr_url"] or "").strip()
            or (str(pr_row["url"] or "").strip() if pr_row is not None else "")
        )
        self.state.save_pull_request(
            repository=str(row["repo"] or self.config.github_repository),
            pr_number=pr_number,
            subtask_key=jira_key,
            title=str(response.get("title") or row["title"] or ""),
            url=pr_url,
            body=str(response.get("message") or response.get("body") or ""),
            status="merged" if merged else str(response.get("state") or "open"),
        )
        self._log_action(
            "attempt_approved_recovery_pr_merge",
            "subtask",
            jira_key,
            "success" if merged else "blocked",
            actor,
            {
                "pr_number": pr_number,
                "merged": merged,
                "message": str(response.get("message") or ""),
                "sha": str(response.get("sha") or ""),
            },
        )
        return merged

    def _mark_maintenance_merge_needed_subtask(self, row: Any, actor: str) -> None:
        jira_key = str(row["jira_key"] or "")
        previous_status = str(row["status"] or "")
        previous_reason = str(row["last_error"] or "").strip()
        reason = self._maintenance_merge_follow_up_reason(row)
        if previous_status == self.config.jira_subtask_blocked_status and previous_reason == reason:
            return
        self.state.clear_subtask_defer(jira_key)
        self.state.update_subtask_status(
            jira_key,
            self.config.jira_subtask_blocked_status,
            last_error=reason,
        )
        try:
            self.orchestrator.jira.transition_issue(jira_key, self.config.jira_subtask_blocked_status)
        except Exception:
            pass
        try:
            self.orchestrator.jira.add_comment(
                jira_key,
                "\n".join(
                    [
                        "유지보수 패치 적용 후 승인된 복구 PR 병합을 재시도했고, 남은 작업은 감사 가능한 후속 조치로 승격했습니다.",
                        f"병합 판정: {self._maintenance_merge_needed_reason(row)}",
                        f"현재 상태: {reason}",
                    ]
                ),
            )
        except Exception:
            pass
        self._log_action(
            "mark_maintenance_merge_needed_subtask",
            "subtask",
            jira_key,
            "success",
            actor,
            {"reason": reason},
        )

    def _maintenance_merge_needed_reason(self, row: Any) -> str:
        jira_key = str(row["jira_key"] or "")
        pr_number = int(row["pr_number"] or 0)
        pr_row = self.state.get_pull_request_for_subtask(jira_key)
        if pr_row is not None:
            try:
                pr_number = pr_number or int(pr_row["pr_number"] or 0)
            except (TypeError, ValueError):
                pr_number = pr_number or 0
        pr_status = str(pr_row["status"] or "").strip().lower() if pr_row is not None else ""
        if pr_status == "closed" and pr_number > 0:
            return f"Merge needed after approved recovery: PR #{pr_number} is closed but not marked merged."
        if pr_status == "open" and pr_number > 0:
            return f"Merge needed after approved recovery: PR #{pr_number} is approved but still open."
        if pr_number > 0:
            return f"Merge needed after approved recovery: PR #{pr_number} has no recorded merged evidence yet."
        return "Merge needed after approved recovery: the approved worker run has no recorded PR merge evidence yet."

    def _maintenance_merge_follow_up_reason(self, row: Any) -> str:
        pr_number = int(row["pr_number"] or 0)
        pr_row = self.state.get_pull_request_for_subtask(str(row["jira_key"] or ""))
        if pr_row is not None:
            try:
                pr_number = pr_number or int(pr_row["pr_number"] or 0)
            except (TypeError, ValueError):
                pr_number = pr_number or 0
        if pr_number > 0:
            return f"Audited recovery PR merge follow-up pending: PR #{pr_number} awaits merge reconciliation."
        return "Audited recovery PR merge follow-up pending."

    def _maintenance_merge_follow_up_dedupe_key(self, jira_key: str) -> str:
        return f"approved-recovery-merge:{jira_key}"

    def _promote_maintenance_merge_needed_follow_up(self, row: Any, actor: str) -> None:
        jira_key = str(row["jira_key"] or "")
        if not jira_key:
            return
        reason = self._maintenance_merge_needed_reason(row)
        pr_number = int(row["pr_number"] or 0)
        suggestion_id = self.state.save_operator_suggestion(
            subtask_key=jira_key,
            parent_jira_key=str(row["parent_jira_key"] or ""),
            title="승인된 recovery PR 병합 후속 조치",
            details="\n".join(
                [
                    "승인된 recovery PR이 아직 병합되지 않아 자동 완료를 보류했습니다.",
                    reason,
                    "이 항목은 수동 last_error 정리가 아니라 감사 가능한 병합 후속 조치로 추적됩니다.",
                ]
            ),
            suggested_action=(
                f"PR #{pr_number} 병합 권한을 확인한 뒤 병합을 완료하거나, 병합 완료가 이미 반영되었다면 "
                "같은 audited workflow로 상태를 다시 동기화하십시오."
            ).strip(),
            category="follow_up",
            related_path="",
            proposal_kind="",
            proposal_target_path="",
            proposal_description="",
            proposal_draft_path="",
            dedupe_key=self._maintenance_merge_follow_up_dedupe_key(jira_key),
            status="pending",
        )
        self._log_action(
            "promote_approved_recovery_pr_merge_follow_up",
            "operator_suggestion",
            str(suggestion_id),
            "success",
            actor,
            {"subtask_key": jira_key, "pr_number": pr_number, "reason": reason},
        )

    def _resolve_approved_recovery_merge_follow_up(self, row: Any, actor: str) -> None:
        jira_key = str(row["jira_key"] or "")
        if not jira_key:
            return
        dedupe_key = self._maintenance_merge_follow_up_dedupe_key(jira_key)
        for suggestion in self.state.list_operator_suggestions_for_subtask(jira_key, limit=100):
            if str(suggestion["dedupe_key"] or "") != dedupe_key:
                continue
            if str(suggestion["status"] or "") == "resolved":
                continue
            self.state.update_operator_suggestion_status(int(suggestion["id"]), "resolved")
            self._log_action(
                "resolve_approved_recovery_pr_merge_follow_up",
                "operator_suggestion",
                str(suggestion["id"]),
                "success",
                actor,
                {"subtask_key": jira_key},
            )

    def _has_pending_approved_recovery_merge_follow_up(self, jira_key: str) -> bool:
        dedupe_key = self._maintenance_merge_follow_up_dedupe_key(jira_key)
        for suggestion in self.state.list_operator_suggestions_for_subtask(jira_key, status="pending", limit=50):
            if str(suggestion["dedupe_key"] or "") == dedupe_key:
                return True
        return False

    def _maintenance_asset_preservation_evidence_missing(self, latest_run: Any, last_error: str, evaluator: Any) -> bool:
        combined = "\n".join(
            [str(last_error or ""), *([str(reason) for reason in evaluator.get("reasons", [])] if isinstance(evaluator, dict) else [])]
        )
        if "배경·장식 PNG와 사이드카 JSON" not in combined:
            return False
        artifacts = evaluator.get("evidence_artifacts") if isinstance(evaluator, dict) else []
        if not isinstance(artifacts, list):
            return True
        return not any(
            isinstance(item, dict)
            and str(item.get("kind") or "") == "asset_preservation"
            and isinstance(item.get("files"), list)
            and item.get("files")
            for item in artifacts
        )

    def _maintenance_blocker_evaluation_passes_now(self, row: Any) -> bool:
        latest_run = self.state.get_latest_worker_run(str(row["jira_key"]))
        if latest_run is None:
            return False
        transcript_path = Path(str(latest_run["transcript_path"] or "").strip())
        if not transcript_path.exists() or not transcript_path.is_file():
            return False
        try:
            payload = json.loads(transcript_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if not isinstance(payload, dict):
            return False
        try:
            report = WorkerReport.from_dict(payload)
        except Exception:
            return False
        repo_root = Path(str(row["worktree_path"] or "").strip())
        if not repo_root.exists() or not repo_root.is_dir():
            return False
        subtask = self._subtask_plan_for_row(row)
        changed_files = [
            str(path).strip()
            for path in self._json_load(str(latest_run["changed_files_json"] or "[]"), [])
            if str(path).strip()
        ]
        tests: List[TestCommandResult] = []
        for item in self._json_load(str(latest_run["tests_json"] or "[]"), []):
            if not isinstance(item, dict):
                continue
            try:
                exit_code = int(item.get("exit_code", 0))
            except (TypeError, ValueError):
                return False
            tests.append(
                TestCommandResult(
                    command=str(item.get("command") or ""),
                    exit_code=exit_code,
                    stdout=str(item.get("stdout") or ""),
                    stderr=str(item.get("stderr") or ""),
                )
            )
        normalized = self.orchestrator._normalize_worker_report(report, changed_files, repo_root)
        evaluation = DeterministicEvaluator().evaluate(
            subtask,
            normalized,
            changed_files,
            tests,
            repo_root=repo_root,
            project_adapter=self.config.project_adapter,
        )
        return evaluation.passed

    def _maintenance_policy_fixed_blocker_should_requeue(self, row: Any, request_context: str) -> bool:
        if not self.orchestrator._row_is_blocked(dict(row)):
            return False
        last_error = str(row["last_error"] or "").strip()
        if not last_error or self._is_dependency_gate_failure(last_error):
            return False
        combined = f"{request_context}\n{last_error}".lower()
        if self._maintenance_git_merge_recovery_blocker_should_requeue(combined):
            return True
        policy_error_markers = (
            "shell control operators are not allowed in test commands",
            "newlines are not allowed in test commands",
            "no such file or directory: 'rg'",
            "no such file or directory: rg",
            "allowed path",
            "allowed_paths",
            "허용경로",
            "허용 경로",
            "'list' object has no attribute 'get'",
            '"list" object has no attribute "get"',
            "list object has no attribute get",
            "payload parsing failed",
            "worker report payload parsing failed",
            "unsupported content type",
            "worker output normalization needed",
            "supported structured json payload",
        )
        if not any(marker in combined for marker in policy_error_markers):
            return False
        fix_intent_markers = (
            "policy",
            "정책",
            "orchestrator",
            "오케스트레이터",
            "gitops",
            "명령",
            "command",
            "test command",
            "테스트 명령",
            "allowed",
            "허용",
            "rg",
            "payload",
            "transcript",
            "worker report",
            "worker output",
            "content type",
            "normalize",
            "normalization",
            "정규화",
            "parsing",
            "파서",
            "분류",
        )
        return any(marker in combined for marker in fix_intent_markers)

    def _maintenance_cooldown_recovery_should_requeue(self, row: Any, request_context: str) -> bool:
        if row is None:
            return False
        if str(row["status"] or "") == self.config.jira_subtask_done_status:
            return False
        deferred_until = str(row["deferred_until"] or "").strip()
        last_error = str(row["last_error"] or "").strip()
        defer_reason = str(row["defer_reason"] or "").strip()
        if not deferred_until and not last_error and not defer_reason:
            return False
        request_lowered = str(request_context or "").lower()
        recovery_markers = (
            "cooldown",
            "provider cooldown",
            "worker provider",
            "planner provider",
            "usage limit",
            "hit your limit",
            "at capacity",
            "한도",
            "재대기열",
            "재큐",
            "재시도",
            "자동 재시도",
        )
        if not any(marker in request_lowered for marker in recovery_markers):
            return False
        combined = "\n".join([last_error, defer_reason, request_lowered]).lower()
        cooldown_markers = (
            "cooldown",
            "usage limit",
            "hit your limit",
            "at capacity",
            "provider cooldown",
            "selected model is at capacity",
            "ai 사용 한도",
            "모든 작업자 후보가 cooldown",
            "플래닝 공급자 cooldown",
            "작업자 공급자 cooldown",
            "한도",
        )
        return any(marker in combined for marker in cooldown_markers)

    def _maintenance_git_merge_recovery_blocker_should_requeue(self, combined_text: str) -> bool:
        lock_or_permission_markers = (
            "orig_head.lock",
            "index.lock",
            "cannot lock ref",
            "permission denied",
            "operation not permitted",
            "git metadata write failure",
            "git metadata",
            "worktree permission",
            "worktree lock",
            "lockfile",
            "권한 오류",
            "권한 에러",
            "잠금 오류",
            "잠금 에러",
        )
        merge_recovery_markers = (
            "git merge",
            "merge origin/",
            "merge conflict",
            "merge 단계",
            "병합",
            "머지",
            "충돌",
            "rebase",
            "worktree",
        )
        return any(marker in combined_text for marker in lock_or_permission_markers) and any(
            marker in combined_text for marker in merge_recovery_markers
        )

    def _maintenance_tests_all_successful(self, tests: Any) -> bool:
        if not isinstance(tests, list) or not tests:
            return False
        saw_verifiable_result = False
        for result in tests:
            if not isinstance(result, dict):
                return False
            if "exit_code" in result:
                saw_verifiable_result = True
                try:
                    if int(result.get("exit_code")) != 0:
                        return False
                except (TypeError, ValueError):
                    return False
                continue
            status = str(result.get("status") or result.get("result") or "").strip().lower()
            if not status:
                return False
            saw_verifiable_result = True
            if status not in {"ok", "passed", "pass", "success", "succeeded"}:
                return False
        return saw_verifiable_result

    def _maintenance_blocker_is_setup_or_repair_task(self, row: Any) -> bool:
        _, metadata = self.orchestrator._decode_subtask_storage(str(row["description"] or ""))
        task_scope = metadata.get("task_scope") if isinstance(metadata, dict) else {}
        task_scope = task_scope if isinstance(task_scope, dict) else {}
        structured_markers = {
            str(metadata.get("task_profile") or "").strip().lower(),
            str(metadata.get("deliverable_type") or "").strip().lower(),
            str(task_scope.get("artifact_kind") or "").strip().lower(),
            str(task_scope.get("mutation_level") or "").strip().lower(),
        }
        if structured_markers.intersection({"environment_setup", "verification_task", "setup"}):
            return True
        searchable = " ".join(
            [
                str(row["title"] or ""),
                str(row["description"] or ""),
                str(row["last_error"] or ""),
            ]
        ).lower()
        repair_keywords = (
            "permission",
            "permissions",
            "권한",
            "복구",
            "repair",
            "git metadata",
            "worktree",
            "환경",
            "setup",
            "verification",
            "검증",
            "merge-base",
            "git merge",
            "git rebase",
            "origin/",
            "already up to date",
            "충돌 마커",
            "conflict marker",
        )
        return any(keyword in searchable for keyword in repair_keywords)

    def _maintenance_git_sync_noop_success(self, row: Any, latest_run: Any, tests: Any, evidence_text: str) -> bool:
        if latest_run is None:
            return False
        changed_files = self._json_load(str(latest_run["changed_files_json"] or "[]"), [])
        if changed_files:
            return False
        searchable = "\n".join(
            [
                str(row["title"] or ""),
                str(row["description"] or ""),
                str(evidence_text or ""),
            ]
        ).lower()
        if not any(marker in searchable for marker in ("git merge", "git rebase", "merge-base --is-ancestor", "origin/")):
            return False
        fetch_ok = False
        ancestor_ok = False
        conflict_free_ok = False
        branch_equal_ok = False
        for result in tests if isinstance(tests, list) else []:
            if not isinstance(result, dict):
                continue
            try:
                exit_code = int(result.get("exit_code"))
            except (TypeError, ValueError):
                return False
            command = str(result.get("command") or "").strip().lower()
            stdout = str(result.get("stdout") or "").strip().lower()
            stderr = str(result.get("stderr") or "").strip().lower()
            if exit_code != 0 and not self._maintenance_is_conflict_marker_check_success(
                command,
                exit_code,
                stdout,
                stderr,
            ):
                return False
            combined = f"{command}\n{stdout}\n{stderr}"
            if command.startswith("git fetch origin") or " git fetch origin" in f" {command}":
                fetch_ok = True
            if "merge-base --is-ancestor" in command:
                ancestor_ok = True
            if self._maintenance_is_conflict_marker_check_success(command, exit_code, stdout, stderr):
                conflict_free_ok = True
            if self._maintenance_is_branch_equality_check(command, stdout, stderr):
                branch_equal_ok = True
            if "already up to date" in combined:
                branch_equal_ok = True
        return fetch_ok and ancestor_ok and conflict_free_ok and branch_equal_ok

    def _maintenance_is_conflict_marker_check_command(self, command: str) -> bool:
        if any(token in command for token in ("<<<<<<<", ">>>>>>>", "=======", "conflict marker", "충돌 마커")):
            return True
        if "rg " in command or "grep " in command:
            if "conflict" in command or "<<<<<<<" in command or ">>>>>>>" in command or "=======" in command:
                return True
        return False

    def _maintenance_is_conflict_marker_check_success(
        self,
        command: str,
        exit_code: int,
        stdout: str,
        stderr: str,
    ) -> bool:
        if not self._maintenance_is_conflict_marker_check_command(command):
            return False
        if stdout.strip() or stderr.strip():
            return False
        return exit_code in {0, 1}

    def _maintenance_is_branch_equality_check(self, command: str, stdout: str, stderr: str) -> bool:
        if "diff --quiet" in command and "origin/" in command and "head" in command:
            return True
        if "rev-list --left-right --count" in command and "origin/" in command and "head" in command:
            normalized = stdout.strip()
            return normalized in {"0\t0", "0 0"}
        if "already up to date" in stdout or "already up to date" in stderr:
            return True
        return False

    def _complete_resolved_maintenance_blocker(self, row: Any, actor: str) -> None:
        jira_key = str(row["jira_key"])
        previous_reason = str(row["last_error"] or "").strip()
        self.state.clear_subtask_defer(jira_key)
        self.state.update_subtask_status(jira_key, self.config.jira_subtask_done_status, last_error="")
        try:
            self.orchestrator.jira.transition_issue(jira_key, self.config.jira_subtask_done_status)
        except Exception:
            pass
        try:
            self.orchestrator.jira.add_comment(
                jira_key,
                "\n".join(
                    [
                        "오케스트레이터 유지보수 패치 적용 후 검증 성공 증거를 확인해 차단을 완료 처리했습니다.",
                        f"이전 차단 사유: {previous_reason}",
                    ]
                ),
            )
        except Exception:
            pass
        self._log_action(
            "complete_resolved_maintenance_blocker",
            "subtask",
            jira_key,
            "success",
            actor,
            {"previous_reason": previous_reason},
        )

    def _requeue_maintenance_policy_fixed_blocker(self, row: Any, actor: str) -> None:
        jira_key = str(row["jira_key"])
        previous_reason = str(row["last_error"] or "").strip()
        if not previous_reason:
            previous_reason = str(row["defer_reason"] or "").strip()
        self.state.clear_subtask_defer(jira_key)
        self.state.update_subtask_status(jira_key, self.config.jira_subtask_queued_status, last_error="")
        try:
            self.orchestrator.jira.transition_issue(jira_key, self.config.jira_subtask_queued_status)
        except Exception:
            pass
        try:
            self.orchestrator.jira.add_comment(
                jira_key,
                "\n".join(
                    [
                        "오케스트레이터 유지보수 패치 적용 후 정책성 차단이 해소된 것으로 판단해 작업을 다시 대기열로 복구했습니다.",
                        f"이전 차단 사유: {previous_reason}",
                        "다음 실행에서 수정된 오케스트레이터 정책으로 작업을 다시 검증합니다.",
                    ]
                ),
            )
        except Exception:
            pass
        self._log_action(
            "requeue_maintenance_policy_fixed_blocker",
            "subtask",
            jira_key,
            "success",
            actor,
            {"previous_reason": previous_reason},
        )

    def _requeue_dependency_recovered_subtask(self, row: Any, previous_reason: str, actor: str) -> None:
        jira_key = str(row["jira_key"])
        self.state.clear_subtask_defer(jira_key)
        self.state.update_subtask_status(jira_key, self.config.jira_subtask_queued_status, last_error="")
        try:
            self.orchestrator.jira.transition_issue(jira_key, self.config.jira_subtask_queued_status)
        except Exception:
            pass
        try:
            self.orchestrator.jira.add_comment(
                jira_key,
                "\n".join(
                    [
                        "유지보수 패치 적용 후 선행 차단이 해소되어 작업을 다시 대기열로 복구했습니다.",
                        f"이전 차단 사유: {previous_reason}",
                    ]
                ),
            )
        except Exception:
            pass
        self._log_action(
            "requeue_dependency_recovered_subtask",
            "subtask",
            jira_key,
            "success",
            actor,
            {"previous_reason": previous_reason},
        )

    def _clear_stale_dependency_gate_subtask(self, row: Any, previous_reason: str, actor: str) -> None:
        jira_key = str(row["jira_key"])
        self.state.clear_subtask_defer(jira_key)
        self.state.update_subtask_status(jira_key, self.config.jira_subtask_queued_status, last_error="")
        try:
            self.orchestrator.jira.transition_issue(jira_key, self.config.jira_subtask_queued_status)
        except Exception:
            pass
        try:
            self.orchestrator.jira.add_comment(
                jira_key,
                "\n".join(
                    [
                        "유지보수 패치 적용 후 과거 dependency gate 오류를 현재 상태와 다시 대조했습니다.",
                        "선행 작업은 더 이상 blocked가 아니므로 stale 오류를 정리하고 일반 대기/재평가 흐름으로 복구했습니다.",
                        f"정리한 이전 사유: {previous_reason}",
                    ]
                ),
            )
        except Exception:
            pass
        self._log_action(
            "clear_stale_dependency_gate",
            "subtask",
            jira_key,
            "success",
            actor,
            {"previous_reason": previous_reason},
        )

    def reject_maintenance_request(self, request_id: int, actor: str = "gui") -> MaintenanceRequestView:
        row = self.state.get_maintenance_request(request_id)
        if row is None:
            raise CommandError(f"Unknown maintenance request: {request_id}")
        self.state.update_maintenance_request(request_id, status="rejected")
        self._log_action(
            "reject_maintenance_request",
            "maintenance_request",
            str(request_id),
            "success",
            actor,
            {"previous_status": str(row["status"] or "")},
        )
        fresh = self.state.get_maintenance_request(request_id)
        if fresh is None:
            raise CommandError(f"Maintenance request disappeared: {request_id}")
        return self._maintenance_request_view(fresh)

    def approve_parent_dependency_suggestion(self, suggestion_id: int, actor: str = "gui") -> ParentDependencySuggestionView:
        row = self.state.get_parent_dependency_suggestion(suggestion_id)
        if row is None:
            raise CommandError(f"Unknown dependency suggestion: {suggestion_id}")
        blocked_issue = str(row["blocked_issue"])
        blocking_issue = str(row["blocking_issue"])
        self.orchestrator.jira.create_issue_link(blocked_issue, blocking_issue)
        self.state.update_parent_dependency_suggestion_status(suggestion_id, "applied", "")
        self._log_action(
            "approve_parent_dependency_suggestion",
            "dependency_suggestion",
            str(suggestion_id),
            "success",
            actor,
            {"blocked_issue": blocked_issue, "blocking_issue": blocking_issue},
        )
        fresh = self.state.get_parent_dependency_suggestion(suggestion_id)
        if fresh is None:
            raise CommandError(f"Dependency suggestion disappeared: {suggestion_id}")
        return self._parent_dependency_suggestion_view(fresh)

    def reject_parent_dependency_suggestion(self, suggestion_id: int, actor: str = "gui") -> ParentDependencySuggestionView:
        row = self.state.get_parent_dependency_suggestion(suggestion_id)
        if row is None:
            raise CommandError(f"Unknown dependency suggestion: {suggestion_id}")
        self.state.update_parent_dependency_suggestion_status(suggestion_id, "rejected", "")
        self._log_action(
            "reject_parent_dependency_suggestion",
            "dependency_suggestion",
            str(suggestion_id),
            "success",
            actor,
            {"blocked_issue": str(row["blocked_issue"]), "blocking_issue": str(row["blocking_issue"])},
        )
        fresh = self.state.get_parent_dependency_suggestion(suggestion_id)
        if fresh is None:
            raise CommandError(f"Dependency suggestion disappeared: {suggestion_id}")
        return self._parent_dependency_suggestion_view(fresh)

    def acknowledge_operator_suggestion(self, suggestion_id: int, actor: str = "gui") -> OperatorSuggestionView:
        row = self.state.get_operator_suggestion(suggestion_id)
        if row is None:
            raise CommandError(f"Unknown operator suggestion: {suggestion_id}")
        self.state.update_operator_suggestion_status(suggestion_id, "acknowledged")
        self._log_action(
            "acknowledge_operator_suggestion",
            "operator_suggestion",
            str(suggestion_id),
            "success",
            actor,
            {
                "subtask_key": str(row["subtask_key"]),
                "category": str(row["category"] or ""),
                "title": str(row["title"] or ""),
            },
        )
        fresh = self.state.get_operator_suggestion(suggestion_id)
        if fresh is None:
            raise CommandError(f"Operator suggestion disappeared: {suggestion_id}")
        return self._operator_suggestion_view(fresh)

    def start_manual_handoff_for_operator_suggestion(
        self,
        suggestion_id: int,
        actor: str = "gui",
    ) -> ManualHandoffView:
        row = self.state.get_operator_suggestion(suggestion_id)
        if row is None:
            raise CommandError(f"Unknown operator suggestion: {suggestion_id}")
        existing = self.state.find_active_manual_handoff("operator_suggestion", suggestion_id)
        if existing is not None:
            return self._manual_handoff_view(existing)
        subtask_key = str(row["subtask_key"] or "").strip()
        parent_key = str(row["parent_jira_key"] or "").strip()
        context_dir = self.handoffs_dir / (subtask_key or f"suggestion-{suggestion_id}")
        context_dir.mkdir(parents=True, exist_ok=True)
        context_path = context_dir / f"operator-suggestion-{suggestion_id}.md"
        prompt_text = self._build_manual_handoff_prompt_for_operator_suggestion(row)
        context_path.write_text(
            self._build_manual_handoff_context_for_operator_suggestion(row, prompt_text),
            encoding="utf-8",
        )
        handoff_id = self.state.save_manual_handoff(
            source_type="operator_suggestion",
            source_id=suggestion_id,
            subtask_key=subtask_key,
            parent_jira_key=parent_key,
            title=str(row["title"] or ""),
            context_path=str(context_path),
            prompt_text=prompt_text,
            status="active",
            actor=actor,
        )
        subtask = self.state.get_subtask(subtask_key) if subtask_key else None
        if subtask is not None and str(subtask["status"] or "") != self.config.jira_subtask_done_status:
            self.state.defer_subtask(
                subtask_key,
                self.config.jira_subtask_wait_status,
                "2099-12-31 23:59:59",
                "사람이 대화형 수동 개입을 시작해 자동 실행에서 제외했습니다.",
            )
            try:
                self.orchestrator.jira.transition_issue(subtask_key, self.config.jira_subtask_wait_status)
            except Exception:
                pass
        self.state.update_operator_suggestion_status(suggestion_id, "in_handoff")
        self._log_action(
            "start_manual_handoff",
            "operator_suggestion",
            str(suggestion_id),
            "success",
            actor,
            {"subtask_key": subtask_key, "handoff_id": handoff_id},
        )
        fresh = self.state.get_manual_handoff(handoff_id)
        if fresh is None:
            raise CommandError("Manual handoff session was not persisted")
        return self._manual_handoff_view(fresh)

    def start_manual_handoff_for_sensitive_output_request(
        self,
        request_id: int,
        actor: str = "gui",
    ) -> ManualHandoffView:
        row = self.state.get_sensitive_output_request(request_id)
        if row is None:
            raise CommandError(f"Unknown sensitive output request: {request_id}")
        if str(row["status"] or "") not in {"pending", "merge_required"}:
            raise CommandError("이미 처리된 민감 산출물 요청은 대화로 이어받을 수 없습니다.")
        existing = self.state.find_active_manual_handoff("sensitive_output_request", request_id)
        if existing is not None:
            return self._manual_handoff_view(existing)

        subtask_key = str(row["subtask_key"] or "").strip()
        parent_key = str(row["parent_jira_key"] or "").strip()
        target_path = str(row["target_path"] or "").strip()
        context_dir = self.handoffs_dir / (subtask_key or f"sensitive-output-{request_id}")
        context_dir.mkdir(parents=True, exist_ok=True)
        context_path = context_dir / f"sensitive-output-{request_id}.md"
        prompt_text = self._build_manual_handoff_prompt_for_sensitive_output_request(row)
        context_path.write_text(
            self._build_manual_handoff_context_for_sensitive_output_request(row, prompt_text),
            encoding="utf-8",
        )
        handoff_id = self.state.save_manual_handoff(
            source_type="sensitive_output_request",
            source_id=request_id,
            subtask_key=subtask_key,
            parent_jira_key=parent_key,
            title=f"민감 산출물 검토: {target_path}",
            context_path=str(context_path),
            prompt_text=prompt_text,
            status="active",
            actor=actor,
        )
        self._log_action(
            "start_manual_handoff",
            "sensitive_output_request",
            str(request_id),
            "success",
            actor,
            {"subtask_key": subtask_key, "target_path": target_path, "handoff_id": handoff_id},
        )
        fresh = self.state.get_manual_handoff(handoff_id)
        if fresh is None:
            raise CommandError("Manual handoff session was not persisted")
        return self._manual_handoff_view(fresh)

    def start_manual_handoff_for_pull_request(
        self,
        jira_key: str,
        actor: str = "gui",
    ) -> ManualHandoffView:
        row = self.state.get_subtask(jira_key)
        if row is None:
            raise CommandError(f"Unknown subtask: {jira_key}")
        pr_number = int(row["pr_number"] or 0)
        if not pr_number:
            raise CommandError(f"{jira_key}에는 이어받을 Pull Request가 없습니다.")
        if not self._subtask_has_open_pull_request(row):
            raise CommandError(f"{jira_key}의 Pull Request가 열려 있지 않습니다.")
        existing = self.state.find_active_manual_handoff("pull_request", pr_number)
        if existing is not None:
            return self._manual_handoff_view(existing)

        subtask_key = str(row["jira_key"] or "").strip()
        parent_key = str(row["parent_jira_key"] or "").strip()
        context_dir = self.handoffs_dir / (subtask_key or f"pull-request-{pr_number}")
        context_dir.mkdir(parents=True, exist_ok=True)
        context_path = context_dir / f"pull-request-{pr_number}.md"
        prompt_text = self._build_manual_handoff_prompt_for_pull_request(row)
        context_path.write_text(
            self._build_manual_handoff_context_for_pull_request(row, prompt_text),
            encoding="utf-8",
        )
        handoff_id = self.state.save_manual_handoff(
            source_type="pull_request",
            source_id=pr_number,
            subtask_key=subtask_key,
            parent_jira_key=parent_key,
            title=f"PR #{pr_number} 대화 이어받기: {str(row['title'] or '').strip()}",
            context_path=str(context_path),
            prompt_text=prompt_text,
            status="active",
            actor=actor,
        )
        if str(row["status"] or "") != self.config.jira_subtask_done_status:
            self.state.defer_subtask(
                subtask_key,
                self.config.jira_subtask_wait_status,
                "2099-12-31 23:59:59",
                "사람이 PR 대화형 수동 개입을 시작해 자동 실행에서 제외했습니다.",
            )
            try:
                self.orchestrator.jira.transition_issue(subtask_key, self.config.jira_subtask_wait_status)
            except Exception:
                pass
        self._log_action(
            "start_manual_handoff",
            "pull_request",
            str(pr_number),
            "success",
            actor,
            {"subtask_key": subtask_key, "pr_number": pr_number, "handoff_id": handoff_id},
        )
        fresh = self.state.get_manual_handoff(handoff_id)
        if fresh is None:
            raise CommandError("Manual handoff session was not persisted")
        return self._manual_handoff_view(fresh)

    def respond_to_operator_suggestion(
        self,
        suggestion_id: int,
        response: str,
        actor: str = "gui",
    ) -> OperatorSuggestionView:
        row = self.state.get_operator_suggestion(suggestion_id)
        if row is None:
            raise CommandError(f"Unknown operator suggestion: {suggestion_id}")
        response_text = response.strip()
        if not response_text:
            raise CommandError("에이전트에게 전달할 처리 지시를 입력해주십시오.")

        subtask_key = str(row["subtask_key"] or "")
        action_details = {
            "suggestion_id": suggestion_id,
            "subtask_key": subtask_key,
            "parent_jira_key": str(row["parent_jira_key"] or ""),
            "suggestion_title": str(row["title"] or ""),
            "suggestion_details": str(row["details"] or ""),
            "suggested_action": str(row["suggested_action"] or ""),
            "related_path": str(row["related_path"] or ""),
            "proposal_kind": str(row["proposal_kind"] or ""),
            "proposal_target_path": str(row["proposal_target_path"] or ""),
            "proposal_description": str(row["proposal_description"] or ""),
            "proposal_draft_path": str(row["proposal_draft_path"] or ""),
            "response": response_text,
        }
        self.state.save_operator_action(
            "reply_operator_suggestion",
            "operator_suggestion",
            str(suggestion_id),
            "success",
            actor,
            action_details,
        )

        subtask = self.state.get_subtask(subtask_key) if subtask_key else None
        follow_up_key = ""
        if subtask is not None:
            if str(subtask["status"] or "") == self.config.jira_subtask_done_status:
                follow_up_key = self._create_follow_up_subtask_from_operator_suggestion(
                    row=row,
                    subtask=subtask,
                    response_text=response_text,
                )
            else:
                requeued = False
                if subtask["pr_number"]:
                    try:
                        requeued = self.orchestrator._queue_subtask_for_review_feedback(dict(subtask))
                    except IntegrationError:
                        requeued = False
                if not requeued:
                    self.requeue_subtask(subtask_key, actor=actor)
                    try:
                        self.orchestrator.jira.add_comment(
                            subtask_key,
                            "\n".join(
                                [
                                    "[운영자 재작업 요청]",
                                    "Suggestions 페이지에서 사람이 처리 방향을 남겨 재작업 큐로 되돌렸습니다.",
                                    f"원래 제안: {str(row['title'] or '').strip()}",
                                    "",
                                    "반영할 처리 지시:",
                                    response_text,
                                ]
                            ),
                        )
                    except Exception:
                        pass

        self.state.update_operator_suggestion_status(suggestion_id, "resolved")
        self._log_action(
            "respond_to_operator_suggestion",
            "operator_suggestion",
            str(suggestion_id),
            "success",
            actor,
            {
                "subtask_key": subtask_key,
                "title": str(row["title"] or ""),
                "response": response_text,
                "follow_up_subtask_key": follow_up_key,
            },
        )
        fresh = self.state.get_operator_suggestion(suggestion_id)
        if fresh is None:
            raise CommandError(f"Operator suggestion disappeared: {suggestion_id}")
        return self._operator_suggestion_view(fresh)

    def get_manual_handoff_view(self, handoff_id: int) -> ManualHandoffView:
        row = self.state.get_manual_handoff(handoff_id)
        if row is None:
            raise CommandError(f"Unknown manual handoff: {handoff_id}")
        return self._manual_handoff_view(row)

    def get_sensitive_output_request_view(self, request_id: int) -> SensitiveOutputRequestView:
        row = self.state.get_sensitive_output_request(request_id)
        if row is None:
            raise CommandError(f"Unknown sensitive output request: {request_id}")
        return self._sensitive_output_request_view(row)

    def sensitive_output_diff_preview(self, request_id: int) -> Optional[Dict[str, Any]]:
        row = self.state.get_sensitive_output_request(request_id)
        if row is None:
            return None
        target_path = str(row["target_path"] or "").strip()
        if not target_path:
            return None
        draft_path = self.safe_file_path(str(row["draft_path"] or ""))
        if draft_path is None:
            return None
        current_path = (self.config.repo_root / target_path).resolve()
        try:
            current_path.relative_to(self.config.repo_root.resolve())
        except ValueError:
            return None

        current_text = self._read_text_for_diff(current_path)
        draft_text = self._read_text_for_diff(draft_path)
        if current_text is None or draft_text is None:
            return None

        current_label = f"current/{target_path}" if current_path.exists() else f"current/{target_path} (missing)"
        draft_label = f"draft/{target_path}"
        diff_text = "".join(
            difflib.unified_diff(
                current_text.splitlines(keepends=True),
                draft_text.splitlines(keepends=True),
                fromfile=current_label,
                tofile=draft_label,
            )
        )
        if diff_text and not diff_text.endswith("\n"):
            diff_text += "\n"
        if not diff_text:
            diff_text = "No diff: current local file and draft content are identical.\n"
        return {
            "request_id": request_id,
            "path": target_path,
            "title": f"Sensitive Output Diff: {target_path}",
            "content": diff_text,
            "html_content": html.escape(diff_text),
        }

    def get_manual_handoff_chat_state(self, handoff_id: int) -> Dict[str, Any]:
        row = self.state.get_manual_handoff(handoff_id)
        if row is None:
            raise CommandError(f"Unknown manual handoff: {handoff_id}")
        session = self._load_or_create_handoff_chat_session(row)
        return self._handoff_chat_payload(row, session)

    def start_manual_handoff_chat(
        self,
        handoff_id: int,
        provider: str = "",
        actor: str = "gui",
    ) -> Dict[str, Any]:
        row = self.state.get_manual_handoff(handoff_id)
        if row is None:
            raise CommandError(f"Unknown manual handoff: {handoff_id}")
        if str(row["status"] or "") != "active":
            raise CommandError("활성 상태의 수동 개입 세션만 라이브 대화를 시작할 수 있습니다.")
        session = self._load_or_create_handoff_chat_session(row)
        selected_provider = (provider or session.provider or self._default_handoff_chat_provider(row)).strip().lower()
        if selected_provider not in {"claude", "codex"}:
            raise CommandError("지원하지 않는 대화 에이전트입니다.")
        with self._handoff_chat_lock:
            if session.status == "running":
                return self._handoff_chat_payload(row, session)
            session.provider = selected_provider
            if not session.messages and str(row["prompt_text"] or "").strip():
                session.messages.append(
                    HandoffChatMessage(
                        role="user",
                        content=str(row["prompt_text"]).strip(),
                        created_at=self._now_timestamp(),
                    )
                )
            elif not session.messages:
                raise CommandError("대화를 시작할 초기 handoff 프롬프트가 비어 있습니다.")
            session.status = "running"
            session.partial_assistant_text = ""
            session.last_error = ""
            session.stop_requested = False
            session.updated_at = self._now_timestamp()
            self._persist_handoff_chat_session(session)
            thread = threading.Thread(
                target=self._execute_manual_handoff_chat_turn,
                args=(handoff_id,),
                name=f"handoff-chat-{handoff_id}",
                daemon=True,
            )
            session.thread = thread
            thread.start()
        self._log_action(
            "start_manual_handoff_chat",
            "manual_handoff",
            str(handoff_id),
            "success",
            actor,
            {"provider": selected_provider, "subtask_key": str(row["subtask_key"] or "")},
        )
        return self._handoff_chat_payload(row, session)

    def send_manual_handoff_chat_message(
        self,
        handoff_id: int,
        message: str,
        actor: str = "gui",
    ) -> Dict[str, Any]:
        row = self.state.get_manual_handoff(handoff_id)
        if row is None:
            raise CommandError(f"Unknown manual handoff: {handoff_id}")
        if str(row["status"] or "") != "active":
            raise CommandError("활성 상태의 수동 개입 세션만 라이브 대화를 이어갈 수 있습니다.")
        prompt = message.strip()
        if not prompt:
            raise CommandError("에이전트에게 보낼 메시지를 입력해주십시오.")
        session = self._load_or_create_handoff_chat_session(row)
        with self._handoff_chat_lock:
            if session.status == "running":
                raise CommandError("에이전트가 아직 응답 중입니다. 잠시 후 다시 시도해주십시오.")
            session.messages.append(
                HandoffChatMessage(
                    role="user",
                    content=prompt,
                    created_at=self._now_timestamp(),
                )
            )
            session.status = "running"
            session.partial_assistant_text = ""
            session.last_error = ""
            session.stop_requested = False
            session.updated_at = self._now_timestamp()
            self._persist_handoff_chat_session(session)
            thread = threading.Thread(
                target=self._execute_manual_handoff_chat_turn,
                args=(handoff_id,),
                name=f"handoff-chat-{handoff_id}",
                daemon=True,
            )
            session.thread = thread
            thread.start()
        self._log_action(
            "send_manual_handoff_chat_message",
            "manual_handoff",
            str(handoff_id),
            "success",
            actor,
            {"provider": session.provider, "subtask_key": str(row["subtask_key"] or "")},
        )
        return self._handoff_chat_payload(row, session)

    def stop_manual_handoff_chat(self, handoff_id: int, actor: str = "gui") -> Dict[str, Any]:
        row = self.state.get_manual_handoff(handoff_id)
        if row is None:
            raise CommandError(f"Unknown manual handoff: {handoff_id}")
        session = self._load_or_create_handoff_chat_session(row)
        with self._handoff_chat_lock:
            session.stop_requested = True
            process = session.process
        if process is not None and process.poll() is None:
            self._terminate_live_process(process)
        with self._handoff_chat_lock:
            session.status = "stopped"
            session.partial_assistant_text = ""
            session.updated_at = self._now_timestamp()
            session.process = None
            session.thread = None
            self._persist_handoff_chat_session(session)
        self._log_action(
            "stop_manual_handoff_chat",
            "manual_handoff",
            str(handoff_id),
            "success",
            actor,
            {"provider": session.provider, "subtask_key": str(row["subtask_key"] or "")},
        )
        return self._handoff_chat_payload(row, session)

    def resume_manual_handoff_to_ai(self, handoff_id: int, response: str, actor: str = "gui") -> ManualHandoffView:
        row = self.state.get_manual_handoff(handoff_id)
        if row is None:
            raise CommandError(f"Unknown manual handoff: {handoff_id}")
        self._shutdown_manual_handoff_chat(handoff_id)
        response_text = response.strip()
        if not response_text:
            raise CommandError("AI에 다시 넘길 처리 지시를 입력해주십시오.")
        source_type = str(row["source_type"] or "")
        source_id = int(row["source_id"] or 0)
        if source_type == "operator_suggestion" and source_id:
            self.respond_to_operator_suggestion(source_id, response_text, actor=actor)
        elif source_type == "pull_request" and source_id:
            self._resume_pull_request_handoff_to_ai(row, response_text, actor=actor)
        else:
            raise CommandError("이 수동 개입 세션은 아직 AI 재개를 지원하지 않습니다.")
        self.state.update_manual_handoff_status(handoff_id, "resumed_ai")
        self._log_action(
            "resume_manual_handoff_to_ai",
            "manual_handoff",
            str(handoff_id),
            "success",
            actor,
            {"response": response_text, "subtask_key": str(row["subtask_key"] or "")},
        )
        fresh = self.state.get_manual_handoff(handoff_id)
        if fresh is None:
            raise CommandError(f"Manual handoff disappeared: {handoff_id}")
        return self._manual_handoff_view(fresh)

    def _resume_pull_request_handoff_to_ai(self, row: Any, response_text: str, actor: str) -> None:
        subtask_key = str(row["subtask_key"] or "").strip()
        if not subtask_key:
            raise CommandError("PR 대화 세션에 연결된 서브태스크를 확인하지 못했습니다.")
        subtask = self.state.get_subtask(subtask_key)
        if subtask is None:
            raise CommandError(f"Unknown subtask: {subtask_key}")
        if str(subtask["status"] or "") == self.config.jira_subtask_done_status:
            raise CommandError("이미 완료된 서브태스크의 PR 대화 세션은 재작업 큐로 넘길 수 없습니다.")

        pr_number = int(row["source_id"] or subtask["pr_number"] or 0)
        transcript_path = str(self._manual_handoff_chat_transcript_path(row))
        action_details = {
            "subtask_key": subtask_key,
            "parent_jira_key": str(row["parent_jira_key"] or subtask["parent_jira_key"] or ""),
            "suggestion_title": f"PR #{pr_number} 대화형 수동 개입",
            "suggestion_details": "사람이 PR 검토 요청에서 대화로 이어받은 뒤 아래 재작업 방향을 남겼습니다.",
            "suggested_action": "기존 PR 브랜치를 기준으로 사람의 재작업 지시와 대화 맥락을 반영하십시오.",
            "related_path": "",
            "proposal_kind": "pull_request_rework",
            "proposal_target_path": "",
            "proposal_description": "PR 대화형 수동 개입에서 생성된 재작업 지시",
            "proposal_draft_path": "",
            "response": response_text,
            "manual_handoff_id": int(row["id"]),
            "source_type": "pull_request",
            "pr_number": pr_number,
            "context_path": str(row["context_path"] or ""),
            "chat_transcript_path": transcript_path,
        }
        self.state.save_operator_action(
            "reply_operator_suggestion",
            "pull_request",
            str(pr_number),
            "success",
            actor,
            action_details,
        )

        requeued = False
        if int(subtask["pr_number"] or 0):
            try:
                requeued = self.orchestrator._queue_subtask_for_review_feedback(dict(subtask))
            except IntegrationError:
                requeued = False
        if not requeued:
            self.requeue_subtask(subtask_key, actor=actor)
            try:
                self.orchestrator.jira.add_comment(
                    subtask_key,
                    "\n".join(
                        [
                            "[운영자 PR 재작업 요청]",
                            "Request Task List의 PR 대화 세션에서 사람이 처리 방향을 남겨 재작업 큐로 되돌렸습니다.",
                            f"PR: #{pr_number}" if pr_number else "PR: -",
                            f"대화 컨텍스트: {str(row['context_path'] or '').strip() or '-'}",
                            f"대화 로그: {transcript_path}",
                            "",
                            "반영할 처리 지시:",
                            response_text,
                        ]
                    ),
                )
            except Exception:
                pass

    def complete_manual_handoff(self, handoff_id: int, actor: str = "gui") -> ManualHandoffView:
        row = self.state.get_manual_handoff(handoff_id)
        if row is None:
            raise CommandError(f"Unknown manual handoff: {handoff_id}")
        self._shutdown_manual_handoff_chat(handoff_id)
        source_type = str(row["source_type"] or "")
        source_id = int(row["source_id"] or 0)
        subtask_key = str(row["subtask_key"] or "").strip()
        if source_type == "operator_suggestion" and source_id:
            try:
                self.state.update_operator_suggestion_status(source_id, "acknowledged")
            except Exception:
                pass
        subtask = self.state.get_subtask(subtask_key) if subtask_key else None
        if subtask is not None and str(subtask["status"] or "") != self.config.jira_subtask_done_status:
            self.requeue_subtask(subtask_key, actor=actor)
        self.state.update_manual_handoff_status(handoff_id, "completed_manual")
        self._log_action(
            "complete_manual_handoff",
            "manual_handoff",
            str(handoff_id),
            "success",
            actor,
            {"subtask_key": subtask_key},
        )
        fresh = self.state.get_manual_handoff(handoff_id)
        if fresh is None:
            raise CommandError(f"Manual handoff disappeared: {handoff_id}")
        return self._manual_handoff_view(fresh)

    def return_manual_handoff_to_suggestion(self, handoff_id: int, actor: str = "gui") -> ManualHandoffView:
        row = self.state.get_manual_handoff(handoff_id)
        if row is None:
            raise CommandError(f"Unknown manual handoff: {handoff_id}")
        if str(row["status"] or "") != "active":
            raise CommandError("활성 상태의 수동 개입 세션만 제안 사항으로 되돌릴 수 있습니다.")
        source_type = str(row["source_type"] or "")
        source_id = int(row["source_id"] or 0)
        if source_type != "operator_suggestion" or not source_id:
            raise CommandError("operator suggestion에서 시작된 수동 개입 세션만 제안 사항으로 되돌릴 수 있습니다.")
        suggestion = self.state.get_operator_suggestion(source_id)
        if suggestion is None:
            raise CommandError(f"원래 제안 사항을 찾을 수 없습니다: {source_id}")

        self._shutdown_manual_handoff_chat(handoff_id)
        self.state.update_operator_suggestion_status(source_id, "pending")
        restored_status = self._restore_subtask_after_handoff_return(row)
        self.state.update_manual_handoff_status(handoff_id, "returned_to_suggestion")
        self._log_action(
            "return_manual_handoff_to_suggestion",
            "manual_handoff",
            str(handoff_id),
            "success",
            actor,
            {
                "suggestion_id": source_id,
                "subtask_key": str(row["subtask_key"] or ""),
                "restored_subtask_status": restored_status,
            },
        )
        fresh = self.state.get_manual_handoff(handoff_id)
        if fresh is None:
            raise CommandError(f"Manual handoff disappeared: {handoff_id}")
        return self._manual_handoff_view(fresh)

    def return_manual_handoff_to_sensitive_output_request(
        self,
        handoff_id: int,
        actor: str = "gui",
    ) -> ManualHandoffView:
        row = self.state.get_manual_handoff(handoff_id)
        if row is None:
            raise CommandError(f"Unknown manual handoff: {handoff_id}")
        if str(row["status"] or "") != "active":
            raise CommandError("활성 상태의 수동 개입 세션만 승인 요청으로 되돌릴 수 있습니다.")
        source_type = str(row["source_type"] or "")
        source_id = int(row["source_id"] or 0)
        if source_type != "sensitive_output_request" or not source_id:
            raise CommandError("민감 산출물 요청에서 시작된 세션만 승인 요청으로 되돌릴 수 있습니다.")
        request = self.state.get_sensitive_output_request(source_id)
        if request is None or str(request["status"] or "") not in {"pending", "merge_required"}:
            raise CommandError("원래 민감 산출물 승인 요청이 이미 처리되었거나 존재하지 않습니다.")

        self._shutdown_manual_handoff_chat(handoff_id)
        self.state.update_manual_handoff_status(handoff_id, "returned_to_sensitive_output")
        self._log_action(
            "return_manual_handoff_to_sensitive_output_request",
            "manual_handoff",
            str(handoff_id),
            "success",
            actor,
            {
                "request_id": source_id,
                "subtask_key": str(row["subtask_key"] or ""),
                "target_path": str(request["target_path"] or ""),
            },
        )
        fresh = self.state.get_manual_handoff(handoff_id)
        if fresh is None:
            raise CommandError(f"Manual handoff disappeared: {handoff_id}")
        return self._manual_handoff_view(fresh)

    def complete_manual_handoff_suggestion(self, handoff_id: int, actor: str = "gui") -> ManualHandoffView:
        row = self.state.get_manual_handoff(handoff_id)
        if row is None:
            raise CommandError(f"Unknown manual handoff: {handoff_id}")
        if str(row["status"] or "") != "active":
            raise CommandError("활성 상태의 수동 개입 세션만 제안 완료 처리할 수 있습니다.")
        source_type = str(row["source_type"] or "")
        source_id = int(row["source_id"] or 0)
        if source_type != "operator_suggestion" or not source_id:
            raise CommandError("operator suggestion에서 시작된 수동 개입 세션만 제안 완료 처리할 수 있습니다.")
        suggestion = self.state.get_operator_suggestion(source_id)
        if suggestion is None:
            raise CommandError(f"원래 제안 사항을 찾을 수 없습니다: {source_id}")

        self._shutdown_manual_handoff_chat(handoff_id)
        self.state.update_operator_suggestion_status(source_id, "acknowledged")
        restored_status = self._restore_subtask_after_handoff_return(row)
        self.state.update_manual_handoff_status(handoff_id, "completed_suggestion")
        self._log_action(
            "complete_manual_handoff_suggestion",
            "manual_handoff",
            str(handoff_id),
            "success",
            actor,
            {
                "suggestion_id": source_id,
                "subtask_key": str(row["subtask_key"] or ""),
                "restored_subtask_status": restored_status,
            },
        )
        fresh = self.state.get_manual_handoff(handoff_id)
        if fresh is None:
            raise CommandError(f"Manual handoff disappeared: {handoff_id}")
        return self._manual_handoff_view(fresh)

    def _restore_subtask_after_handoff_return(self, row: Any) -> str:
        subtask_key = str(row["subtask_key"] or "").strip()
        if not subtask_key:
            return ""
        subtask = self.state.get_subtask(subtask_key)
        if subtask is None:
            return ""
        if str(subtask["status"] or "") == self.config.jira_subtask_done_status:
            return str(subtask["status"] or "")

        reason = str(subtask["defer_reason"] or "")
        deferred_until = str(subtask["deferred_until"] or "")
        is_handoff_wait = "대화형 수동 개입" in reason or (
            str(subtask["status"] or "") == self.config.jira_subtask_wait_status and deferred_until.startswith("2099-12-31")
        )
        if not is_handoff_wait:
            return str(subtask["status"] or "")

        restored_status = (
            self.config.jira_subtask_pr_opened_status
            if int(subtask["pr_number"] or 0)
            else self.config.jira_subtask_queued_status
        )
        self.state.update_subtask_status(subtask_key, restored_status, last_error="")
        try:
            self.orchestrator.jira.transition_issue(subtask_key, restored_status)
        except Exception:
            pass
        return restored_status

    def _create_follow_up_subtask_from_operator_suggestion(
        self,
        *,
        row: Any,
        subtask: Any,
        response_text: str,
    ) -> str:
        parent_key = str(row["parent_jira_key"] or subtask["parent_jira_key"] or "").strip()
        if not parent_key:
            raise CommandError("후속 작업을 생성할 부모 Jira 키를 확인하지 못했습니다.")
        original = self.orchestrator._subtask_from_row(dict(subtask))
        sibling_rows = self.state.list_subtasks_for_parent(parent_key)
        sibling_titles = [str(item["title"] or "").strip() for item in sibling_rows]
        base_title = str(row["title"] or "").strip() or original.title
        follow_up_title = self._unique_follow_up_subtask_title(f"후속 작업: {base_title}", sibling_titles)
        follow_up_description = self._build_follow_up_subtask_description(
            original_subtask_key=str(subtask["jira_key"]),
            original_title=str(subtask["title"] or "").strip(),
            suggestion_row=row,
            response_text=response_text,
        )
        follow_up_acceptance = [
            "운영자가 남긴 처리 지시가 반영된다.",
            "관련 변경이 현재 기준선과 일관되게 정리된다.",
        ]
        follow_up_plan = SubtaskPlan(
            title=follow_up_title,
            description=follow_up_description,
            acceptance_criteria=follow_up_acceptance,
            task_profile=original.task_profile,
            task_profile_version=original.task_profile_version,
            deliverable_type=original.deliverable_type,
            task_scope=original.task_scope,
            allowed_paths=list(original.allowed_paths),
            test_commands=list(original.test_commands),
            dependencies=[],
            dependency_completion_mode=original.dependency_completion_mode,
            execution_mode=original.execution_mode,
            image_prompt=original.image_prompt,
            image_output_path=original.image_output_path,
            image_size=original.image_size,
            image_quality=original.image_quality,
            image_background=original.image_background,
            image_output_format=original.image_output_format,
        )
        ticket_row = self.state.get_ticket(parent_key)
        if ticket_row is None:
            ticket = self.orchestrator.jira.fetch_ticket(parent_key)
            self.state.upsert_ticket(
                ticket.jira_key,
                ticket.issue_id,
                ticket.summary,
                phase="in_execution",
                repo=ticket.target_repo,
                base_branch=ticket.base_branch,
                labels=ticket.labels,
                last_event=f"Created follow-up subtask from suggestion on {subtask['jira_key']}.",
                last_error="",
            )
            ticket_row = self.state.get_ticket(parent_key)
        if ticket_row is None:
            raise CommandError(f"부모 티켓 정보를 확인하지 못했습니다: {parent_key}")
        try:
            labels = json.loads(ticket_row["labels_json"] or "[]")
        except (TypeError, json.JSONDecodeError):
            labels = []
        follow_up_key = self.orchestrator.jira.create_subtask(parent_key, follow_up_plan, labels)
        branch_name = self.orchestrator._branch_name(follow_up_key, follow_up_plan.title)
        worktree_path = str(self.orchestrator.git.worktree_path_for(branch_name))
        next_position = 1
        if sibling_rows:
            next_position = max(int(item["plan_position"] or 0) for item in sibling_rows) + 1
        self.state.save_subtask(
            jira_key=follow_up_key,
            parent_jira_key=parent_key,
            title=follow_up_plan.title,
            description=self.orchestrator._encode_subtask_storage(follow_up_plan),
            status=self.config.jira_subtask_queued_status,
            repo=str(ticket_row["repo"]),
            base_branch=str(ticket_row["base_branch"]),
            branch_name=branch_name,
            worktree_path=worktree_path,
            allowed_paths=follow_up_plan.allowed_paths,
            tests=follow_up_plan.test_commands,
            acceptance=follow_up_plan.acceptance_criteria,
            dependencies=[],
            plan_position=next_position,
        )
        self.state.upsert_ticket(
            parent_key,
            str(ticket_row["issue_id"]),
            str(ticket_row["summary"]),
            phase="in_execution",
            repo=str(ticket_row["repo"]),
            base_branch=str(ticket_row["base_branch"]),
            labels=labels,
            last_plan_hash=ticket_row["last_plan_hash"],
            last_event=f"Created follow-up subtask {follow_up_key} from suggestion on {subtask['jira_key']}.",
            last_error="",
        )
        try:
            self.orchestrator.jira.transition_issue(parent_key, self.config.jira_parent_in_execution_status)
        except Exception:
            pass
        try:
            self.orchestrator.jira.add_comment(
                str(subtask["jira_key"]),
                "\n".join(
                    [
                        "[운영자 후속 작업 요청]",
                        f"이미 완료된 이 작업에 대해 사람이 추가 지시를 남겨 새 후속 서브태스크 {follow_up_key} 를 생성했습니다.",
                        f"원래 제안: {str(row['title'] or '').strip()}",
                        "",
                        "반영할 처리 지시:",
                        response_text,
                    ]
                ),
            )
        except Exception:
            pass
        try:
            self.orchestrator.jira.add_comment(
                parent_key,
                "\n".join(
                    [
                        f"{subtask['jira_key']} 제안 응답을 바탕으로 후속 서브태스크 {follow_up_key} 를 생성했습니다.",
                        f"원래 제안: {str(row['title'] or '').strip()}",
                        "",
                        "반영할 처리 지시:",
                        response_text,
                    ]
                ),
            )
        except Exception:
            pass
        return follow_up_key

    def _build_follow_up_subtask_description(
        self,
        *,
        original_subtask_key: str,
        original_title: str,
        suggestion_row: Any,
        response_text: str,
    ) -> str:
        lines = [
            "이 서브태스크는 이미 완료된 작업에 대한 운영자 후속 지시를 반영하기 위해 자동 생성되었습니다.",
            f"원본 서브태스크: {original_subtask_key} - {original_title}",
            f"원래 제안: {str(suggestion_row['title'] or '').strip()}",
        ]
        details = str(suggestion_row["details"] or "").strip()
        if details:
            lines.extend(["", "원래 제안 상세:", details])
        suggested_action = str(suggestion_row["suggested_action"] or "").strip()
        if suggested_action:
            lines.extend(["", "에이전트 원래 권장 액션:", suggested_action])
        related_path = str(suggestion_row["related_path"] or "").strip()
        if related_path:
            lines.append(f"관련 경로: {related_path}")
        proposal_target = str(suggestion_row["proposal_target_path"] or "").strip()
        if proposal_target:
            lines.append(f"제안 대상 경로: {proposal_target}")
        proposal_draft = str(suggestion_row["proposal_draft_path"] or "").strip()
        if proposal_draft:
            lines.append(f"참고 초안: {proposal_draft}")
        lines.extend(["", "운영자 처리 지시:", response_text])
        return "\n".join(lines).strip()

    def _unique_follow_up_subtask_title(self, base_title: str, sibling_titles: List[str]) -> str:
        normalized = {item.strip() for item in sibling_titles if item.strip()}
        if base_title not in normalized:
            return base_title
        suffix = 2
        while True:
            candidate = f"{base_title} ({suffix})"
            if candidate not in normalized:
                return candidate
            suffix += 1

    def approve_sensitive_output_request(self, request_id: int, actor: str = "gui") -> SensitiveOutputRequestView:
        row = self.state.get_sensitive_output_request(request_id)
        if row is None:
            raise CommandError(f"Unknown sensitive output request: {request_id}")
        draft_path = Path(str(row["draft_path"] or "")).expanduser()
        if not draft_path.exists() or not draft_path.is_file():
            raise CommandError("승인할 초안 파일을 찾지 못했습니다.")
        target_path = self._safe_repo_relative_path(str(row["target_path"] or ""))
        destination = (self.config.repo_root / target_path).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        self._close_sensitive_output_handoff(request_id, "completed_sensitive_output")
        shutil.copyfile(draft_path, destination)
        synced_worktree_paths = self._sync_sensitive_output_to_existing_worktrees(
            subtask_key=str(row["subtask_key"]),
            target_path=target_path,
            source_path=destination,
        )
        applied_hash = self._file_sha256(destination)
        self.state.update_sensitive_output_request_status(request_id, "applied", applied_content_hash=applied_hash)
        satisfied_suggestion_ids = self._acknowledge_satisfied_sensitive_output_suggestions(
            subtask_key=str(row["subtask_key"]),
            parent_jira_key=str(row["parent_jira_key"]),
            target_path=str(target_path),
            actor=actor,
        )
        self._resume_subtask_after_sensitive_output_approval(str(row["subtask_key"]))
        self._log_action(
            "approve_sensitive_output_request",
            "sensitive_output_request",
            str(request_id),
            "success",
            actor,
            {
                "subtask_key": str(row["subtask_key"]),
                "target_path": str(target_path),
                "destination": str(destination),
                "synced_worktree_paths": synced_worktree_paths,
                "satisfied_operator_suggestion_ids": satisfied_suggestion_ids,
            },
        )
        fresh = self.state.get_sensitive_output_request(request_id)
        if fresh is None:
            raise CommandError(f"Sensitive output request disappeared: {request_id}")
        return self._sensitive_output_request_view(fresh)

    def mark_sensitive_output_request_merged(self, request_id: int, actor: str = "gui") -> SensitiveOutputRequestView:
        row = self.state.get_sensitive_output_request(request_id)
        if row is None:
            raise CommandError(f"Unknown sensitive output request: {request_id}")
        target_path = self._safe_repo_relative_path(str(row["target_path"] or ""))
        destination = (self.config.repo_root / target_path).resolve()
        if not destination.exists() or not destination.is_file():
            raise CommandError("현재 로컬 대상 파일이 없어 수동 병합 완료로 표시할 수 없습니다.")
        self._close_sensitive_output_handoff(request_id, "completed_sensitive_output")
        synced_worktree_paths = self._sync_sensitive_output_to_existing_worktrees(
            subtask_key=str(row["subtask_key"]),
            target_path=target_path,
            source_path=destination,
        )
        applied_hash = self._file_sha256(destination)
        self.state.update_sensitive_output_request_status(request_id, "applied", applied_content_hash=applied_hash)
        satisfied_suggestion_ids = self._acknowledge_satisfied_sensitive_output_suggestions(
            subtask_key=str(row["subtask_key"]),
            parent_jira_key=str(row["parent_jira_key"]),
            target_path=str(target_path),
            actor=actor,
        )
        self._resume_subtask_after_sensitive_output_approval(str(row["subtask_key"]))
        self._log_action(
            "mark_sensitive_output_request_merged",
            "sensitive_output_request",
            str(request_id),
            "success",
            actor,
            {
                "subtask_key": str(row["subtask_key"]),
                "target_path": str(target_path),
                "destination": str(destination),
                "synced_worktree_paths": synced_worktree_paths,
                "satisfied_operator_suggestion_ids": satisfied_suggestion_ids,
            },
        )
        fresh = self.state.get_sensitive_output_request(request_id)
        if fresh is None:
            raise CommandError(f"Sensitive output request disappeared: {request_id}")
        return self._sensitive_output_request_view(fresh)

    def _acknowledge_satisfied_sensitive_output_suggestions(
        self,
        *,
        subtask_key: str,
        parent_jira_key: str,
        target_path: str,
        actor: str,
    ) -> List[int]:
        resolved_ids: List[int] = []
        normalized_target = self._normalize_suggestion_path(target_path)
        if not normalized_target:
            return resolved_ids

        for suggestion in self.state.list_operator_suggestions(status="pending", limit=1000):
            category = str(suggestion["category"] or "").strip()
            if category not in SENSITIVE_OUTPUT_SATISFIED_SUGGESTION_CATEGORIES:
                continue

            suggestion_subtask = str(suggestion["subtask_key"] or "").strip()
            suggestion_parent = str(suggestion["parent_jira_key"] or "").strip()
            if suggestion_subtask != subtask_key and suggestion_parent != parent_jira_key:
                continue

            candidate_paths = (
                str(suggestion["related_path"] or ""),
                str(suggestion["proposal_target_path"] or ""),
            )
            if not any(self._suggestion_path_matches(candidate, normalized_target) for candidate in candidate_paths):
                continue

            suggestion_id = int(suggestion["id"])
            self.state.update_operator_suggestion_status(suggestion_id, "acknowledged")
            resolved_ids.append(suggestion_id)
            self._log_action(
                "acknowledge_satisfied_operator_suggestion",
                "operator_suggestion",
                str(suggestion_id),
                "success",
                actor,
                {
                    "subtask_key": suggestion_subtask,
                    "category": category,
                    "target_path": target_path,
                },
            )

        return resolved_ids

    def _suggestion_path_matches(self, candidate_path: str, normalized_target: str) -> bool:
        normalized_candidate = self._normalize_suggestion_path(candidate_path)
        if not normalized_candidate or not normalized_target:
            return False
        return (
            normalized_candidate == normalized_target
            or normalized_candidate.endswith(f"/{normalized_target}")
            or normalized_target.endswith(f"/{normalized_candidate}")
        )

    def _normalize_suggestion_path(self, value: str) -> str:
        return str(value or "").strip().replace("\\", "/").strip("/")

    def _sync_sensitive_output_to_existing_worktrees(
        self,
        *,
        subtask_key: str,
        target_path: Path,
        source_path: Path,
    ) -> List[str]:
        subtask_row = self.state.get_subtask(subtask_key)
        if subtask_row is None:
            return []
        target_repo = str(subtask_row["repo"] or "")
        target_base_branch = str(subtask_row["base_branch"] or "")
        synced_paths: List[str] = []
        seen_worktrees: set[str] = set()
        for row in self.state.list_subtasks():
            if str(row["repo"] or "") != target_repo or str(row["base_branch"] or "") != target_base_branch:
                continue
            worktree_raw = str(row["worktree_path"] or "").strip()
            if not worktree_raw or worktree_raw in seen_worktrees:
                continue
            seen_worktrees.add(worktree_raw)
            worktree_path = Path(worktree_raw).expanduser()
            if not worktree_path.exists() or not worktree_path.is_dir():
                continue
            resolved_worktree = worktree_path.resolve()
            destination = (resolved_worktree / target_path).resolve()
            try:
                destination.relative_to(resolved_worktree)
            except ValueError:
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source_path, destination)
            synced_paths.append(str(destination))
        return synced_paths

    def reject_sensitive_output_request(self, request_id: int, actor: str = "gui") -> SensitiveOutputRequestView:
        row = self.state.get_sensitive_output_request(request_id)
        if row is None:
            raise CommandError(f"Unknown sensitive output request: {request_id}")
        self._close_sensitive_output_handoff(request_id, "rejected_sensitive_output")
        self.state.update_sensitive_output_request_status(request_id, "rejected")
        self._log_action(
            "reject_sensitive_output_request",
            "sensitive_output_request",
            str(request_id),
            "success",
            actor,
            {
                "subtask_key": str(row["subtask_key"]),
                "target_path": str(row["target_path"]),
            },
        )
        fresh = self.state.get_sensitive_output_request(request_id)
        if fresh is None:
            raise CommandError(f"Sensitive output request disappeared: {request_id}")
        return self._sensitive_output_request_view(fresh)

    def _close_sensitive_output_handoff(self, request_id: int, status: str) -> None:
        handoff = self.state.find_active_manual_handoff("sensitive_output_request", request_id)
        if handoff is None:
            return
        handoff_id = int(handoff["id"])
        self._shutdown_manual_handoff_chat(handoff_id)
        self.state.update_manual_handoff_status(handoff_id, status)

    def settings_view(self) -> Dict[str, Any]:
        overrides = _load_runtime_overrides(self.config.runtime_override_path)
        editable = {}
        for key in EDITABLE_RUNTIME_KEYS:
            if key == DISPLAY_TIMEZONE_OVERRIDE_KEY:
                editable[key] = overrides.get(key, self.display_timezone_name())
            elif key == "CLAUDE_EXTRA_ARGS":
                editable[key] = overrides.get(key, ",".join(self.config.claude_extra_args))
            elif key == "WORKER_PROVIDER_PRIORITY":
                editable[key] = overrides.get(key, ",".join(self.config.worker_provider_priority))
            else:
                editable[key] = overrides.get(key, getattr(self.config, self._config_attr_for_override(key)))
        secrets = {}
        for key in SECRET_SETTING_KEYS:
            value = os.getenv(key, "")
            secrets[key] = self._mask_secret(value)
        return {
            "editable_keys": EDITABLE_RUNTIME_KEYS,
            "editable_values": editable,
            "secrets": secrets,
            "runtime_override_path": str(self.config.runtime_override_path),
            "launchd": self.launchd.status(),
            "display_timezone": self.display_timezone_name(),
            "display_timezone_label": self.display_timezone_label(),
            "display_timezone_options": self.display_timezone_options(),
            "claude_model_options": CLAUDE_MODEL_OPTIONS,
            "claude_model_option_values": tuple(value for value, _ in CLAUDE_MODEL_OPTIONS),
            "claude_effort": self._claude_effort_from_extra_args(str(editable.get("CLAUDE_EXTRA_ARGS") or "")),
            "claude_effort_options": CLAUDE_EFFORT_OPTIONS,
            "codex_service_tier_options": CODEX_SERVICE_TIER_OPTIONS,
            "office_secretary_autonomy_options": OFFICE_SECRETARY_AUTONOMY_OPTIONS,
            "office_secretary_profile_options": OFFICE_SECRETARY_PROFILE_OPTIONS,
            "office_secretary_reasoning_effort_options": OFFICE_SECRETARY_REASONING_EFFORT_OPTIONS,
            "office_secretary_effective_model": self.config.office_secretary_effective_model(),
            "office_secretary_effective_reasoning_effort": self.config.office_secretary_effective_reasoning_effort(),
            "office_secretary_effective_timeout_seconds": self.config.office_secretary_effective_timeout_seconds(manager=False),
            "office_secretary_effective_manager_timeout_seconds": self.config.office_secretary_effective_timeout_seconds(manager=True),
        }

    def start_run_once(self, actor: str = "gui") -> RunHistoryEntry:
        self._sync_active_run_state()
        active = self.state.get_active_orchestrator_run()
        if active is not None and self._pid_alive(int(active["pid"] or 0)):
            self._log_action("start_run_once", "orchestrator", "run-once", "blocked", actor, {"reason": "already running"})
            raise LockBusyError("A run-once process is already running")
        if not self._global_lock_available():
            self._log_action("start_run_once", "orchestrator", "run-once", "blocked", actor, {"reason": "global lock busy"})
            raise LockBusyError("Global orchestration lock is busy")

        command = [sys.executable, "-m", "multi_ai_orchestrator.cli", "run-once"]
        runs_dir = self.gui_runs_dir / datetime.utcnow().strftime("%Y%m%d-%H%M%S")
        runs_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = runs_dir / "stdout.log"
        stderr_path = runs_dir / "stderr.log"
        event_log_path = self.event_logs_dir / f"run-{runs_dir.name}.jsonl"
        stdout_handle = open(stdout_path, "w", encoding="utf-8")
        stderr_handle = open(stderr_path, "w", encoding="utf-8")
        process = subprocess.Popen(
            command,
            cwd=str(self.config.app_root),
            stdout=stdout_handle,
            stderr=stderr_handle,
            text=True,
            env={
                **os.environ,
                "ORCHESTRATOR_RUN_SOURCE": "gui",
            },
        )
        stdout_handle.close()
        stderr_handle.close()
        run_id = self.state.start_orchestrator_run(
            command=" ".join(command),
            pid=process.pid,
            stdout_path=str(stdout_path),
            stderr_path=str(stderr_path),
            created_by=actor,
            event_log_path=str(event_log_path),
        )
        self._log_action("start_run_once", "orchestrator", str(run_id), "started", actor, {"pid": process.pid})
        thread = threading.Thread(
            target=self._wait_for_run_completion,
            args=(run_id, process, stdout_path, stderr_path),
            daemon=True,
        )
        thread.start()
        row = self.state.get_orchestrator_run(run_id)
        if row is None:
            raise CommandError("Failed to persist orchestrator run")
        return self._run_entry(row)

    def requeue_subtask(self, jira_key: str, actor: str = "gui") -> SubtaskView:
        row = self.state.get_subtask(jira_key)
        if row is None:
            raise CommandError(f"Unknown subtask: {jira_key}")
        lock = FileLock(self.config.lock_dir / f"subtask-{jira_key}.lock")
        with lock:
            latest_run = self.state.get_latest_worker_run(jira_key)
            if latest_run is not None and str(latest_run["status"] or "") == "running":
                self.state.mark_latest_worker_run(jira_key, "interrupted")
            self.state.clear_subtask_defer(jira_key)
            self.state.update_subtask_status(jira_key, self.config.jira_subtask_queued_status, last_error="")
            try:
                self.orchestrator.jira.transition_issue(jira_key, self.config.jira_subtask_queued_status)
            except Exception:
                pass
            self._log_action("requeue_subtask", "subtask", jira_key, "success", actor, {"status": self.config.jira_subtask_queued_status})
        fresh = self.state.get_subtask(jira_key)
        if fresh is None:
            raise CommandError(f"Subtask disappeared: {jira_key}")
        return self._subtask_view(fresh)

    def clear_ticket_defer(self, jira_key: str, actor: str = "gui") -> None:
        self.state.clear_ticket_defer(jira_key)
        self._log_action("clear_ticket_defer", "ticket", jira_key, "success", actor, {})

    def clear_subtask_defer(self, jira_key: str, actor: str = "gui") -> None:
        self.state.clear_subtask_defer(jira_key)
        self._log_action("clear_subtask_defer", "subtask", jira_key, "success", actor, {})

    def clear_provider_cooldown(self, provider: str, actor: str = "gui") -> None:
        self.state.clear_provider_cooldown(provider)
        self._log_action("clear_provider_cooldown", "provider", provider, "success", actor, {})

    def recover_stale_running(self, actor: str = "gui") -> int:
        stale_before = [str(row["jira_key"]) for row in self._stale_running_rows(self.state.list_subtasks())]
        with FileLock(self.config.lock_dir / "global.lock"):
            self.orchestrator._recover_stale_running_subtasks()
        self._log_action("recover_stale_running", "orchestrator", "global", "success", actor, {"recovered": stale_before})
        return len(stale_before)

    def backfill_pr_reviews(self, actor: str = "gui") -> int:
        posted = self.orchestrator._post_missing_pr_reviews()
        self._log_action("backfill_pr_reviews", "orchestrator", "global", "success", actor, {"posted": posted})
        return posted

    def probe_ai_usage(self, provider: str, actor: str = "gui") -> AIProbeResult:
        command_info = self._ai_probe_command(provider)
        started_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        output, status = self._execute_probe_command(
            command_info["command"],
            cwd=command_info["cwd"],
            timeout_seconds=command_info["timeout_seconds"],
        )
        note = str(command_info.get("note") or "").strip()
        probe = AIProbeResult(
            provider=provider,
            command_label=str(command_info["label"]),
            output=output,
            checked_at=started_at,
            status=status,
            note=note,
        )
        self._log_action(
            "probe_ai_usage",
            "provider",
            provider,
            status,
            actor,
            {
                "provider": provider,
                "command_label": probe.command_label,
                "output": probe.output,
                "checked_at": probe.checked_at,
                "note": probe.note,
            },
        )
        return probe

    def update_runtime_overrides(self, payload: Dict[str, Any], actor: str = "gui") -> Dict[str, Any]:
        existing = _load_runtime_overrides(self.config.runtime_override_path)
        updated = dict(existing)
        touched_keys = set()
        for key in EDITABLE_RUNTIME_KEYS:
            if key not in payload:
                continue
            touched_keys.add(key)
            value = payload[key]
            if value in ("", None):
                updated.pop(key, None)
                continue
            updated[key] = self._normalize_override_value(key, value)
        self.config.runtime_override_path.write_text(
            json.dumps(updated, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        self._apply_runtime_overrides_to_current_config(updated, touched_keys)
        self._log_action("update_runtime_overrides", "config", str(self.config.runtime_override_path), "success", actor, updated)
        return updated

    def launchd_status(self) -> Dict[str, Any]:
        return self._launchd_dashboard_status()

    def launchd_enable(self, actor: str = "gui") -> Dict[str, Any]:
        result = self.launchd.enable()
        self._log_action("launchd_enable", "launchd", self.launchd.label, "success", actor, result)
        return result

    def launchd_schedule(self, interval_minutes: int, actor: str = "gui") -> Dict[str, Any]:
        result = self.launchd.enable(interval_minutes=interval_minutes)
        self._log_action(
            "launchd_schedule",
            "launchd",
            self.launchd.label,
            "success",
            actor,
            {"interval_minutes": result.get("interval_minutes"), "status": result},
        )
        return result

    def launchd_disable(self, actor: str = "gui") -> Dict[str, Any]:
        result = self.launchd.disable()
        self._log_action("launchd_disable", "launchd", self.launchd.label, "success", actor, result)
        return result

    def launchd_kickstart(self, actor: str = "gui") -> Dict[str, Any]:
        result = self.launchd.kickstart()
        self._log_action("launchd_kickstart", "launchd", self.launchd.label, "success", actor, result)
        return result

    def start_subtask_preview(self, jira_key: str, actor: str = "gui") -> Dict[str, Any]:
        self._sync_preview_sessions()
        row = self.state.get_subtask(jira_key)
        if row is None:
            raise CommandError(f"Unknown subtask: {jira_key}")
        latest_run = self.state.get_latest_worker_run(jira_key)
        if not self._subtask_supports_preview(row, latest_run):
            self.state.update_preview_session_status(jira_key, "failed", PREVIEW_UNSUPPORTED_MESSAGE)
            raise CommandError(PREVIEW_UNSUPPORTED_MESSAGE)
        existing = self.state.get_preview_session(jira_key)
        if existing is not None and str(existing["status"] or "") == "running" and self._pid_alive(int(existing["pid"] or 0)):
            return dict(existing)
        worktree_path = self._subtask_worktree_path(row, latest_run)
        if worktree_path is None or not worktree_path.exists():
            raise CommandError("미리보기를 시작할 worktree를 찾지 못했습니다.")
        package_dirs = self._frontend_package_dirs(worktree_path)
        if not package_dirs:
            raise CommandError("이 서브태스크는 현재 웹 미리보기를 제공할 수 있는 화면형 작업으로 인식되지 않았습니다.")
        package_dir = package_dirs[0]
        env = build_execution_env()
        if not (package_dir / "node_modules").exists():
            install_result = subprocess.run(
                ["npm", "install"],
                cwd=str(package_dir),
                capture_output=True,
                text=True,
                env=env,
                timeout=300,
            )
            if install_result.returncode != 0:
                message = (install_result.stderr or install_result.stdout or "npm install failed").strip()
                self.state.save_preview_session(
                    jira_key,
                    "failed",
                    worktree_path=str(worktree_path),
                    package_dir=str(package_dir),
                    stdout_path="",
                    stderr_path="",
                    last_error=message,
                )
                raise CommandError(f"프리뷰 시작 전 npm install이 실패했습니다: {message[:400]}")
        preview_dir = self.preview_dir / jira_key
        preview_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = preview_dir / "stdout.log"
        stderr_path = preview_dir / "stderr.log"
        metadata_path = preview_dir / "session.json"
        port = reserve_local_port()
        base_url = f"http://127.0.0.1:{port}"
        command_candidates = frontend_preview_command_candidates(package_dir, port)
        if not command_candidates:
            raise CommandError("프리뷰 서버를 시작할 명령을 찾지 못했습니다. package.json scripts를 확인해주십시오.")
        last_error = ""
        for command in command_candidates:
            process: Optional[subprocess.Popen[str]] = None
            stdout_handle = open(stdout_path, "a", encoding="utf-8")
            stderr_handle = open(stderr_path, "a", encoding="utf-8")
            try:
                stdout_handle.write(f"\n$ {' '.join(command)}\n")
                stderr_handle.write(f"\n$ {' '.join(command)}\n")
                stdout_handle.flush()
                stderr_handle.flush()
                process = subprocess.Popen(
                    command,
                    cwd=str(package_dir),
                    stdout=stdout_handle,
                    stderr=stderr_handle,
                    text=True,
                    env=env,
                    preexec_fn=os.setsid if os.name != "nt" else None,
                )
                if not wait_for_preview_ready(base_url, process, timeout_seconds=45):
                    stop_preview_process(process)
                    process = None
                    last_error = self._read_text(stderr_path, limit=3000) or self._read_text(stdout_path, limit=3000) or "preview server did not become ready"
                    continue
                self.state.save_preview_session(
                    jira_key,
                    "running",
                    pid=process.pid,
                    port=port,
                    base_url=base_url,
                    package_dir=str(package_dir),
                    worktree_path=str(worktree_path),
                    command=command,
                    stdout_path=str(stdout_path),
                    stderr_path=str(stderr_path),
                )
                metadata_path.write_text(
                    json.dumps(
                        {
                            "jira_key": jira_key,
                            "base_url": base_url,
                            "port": port,
                            "package_dir": str(package_dir),
                            "worktree_path": str(worktree_path),
                            "command": command,
                            "started_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                self._log_action(
                    "start_subtask_preview",
                    "subtask",
                    jira_key,
                    "success",
                    actor,
                    {"base_url": base_url, "pid": process.pid, "package_dir": str(package_dir)},
                )
                session = self.state.get_preview_session(jira_key)
                return dict(session) if session is not None else {"base_url": base_url}
            finally:
                stdout_handle.close()
                stderr_handle.close()
        self.state.save_preview_session(
            jira_key,
            "failed",
            port=port,
            package_dir=str(package_dir),
            worktree_path=str(worktree_path),
            stdout_path=str(stdout_path),
            stderr_path=str(stderr_path),
            last_error=last_error,
        )
        self._log_action(
            "start_subtask_preview",
            "subtask",
            jira_key,
            "failed",
            actor,
            {"error": last_error, "package_dir": str(package_dir)},
        )
        raise CommandError("프리뷰 서버를 띄우지 못했습니다. Request Task List 또는 preview 로그를 확인해주십시오.")

    def start_subtask_preview_async(self, jira_key: str, actor: str = "gui") -> Dict[str, str]:
        self._sync_preview_sessions()
        row = self.state.get_subtask(jira_key)
        if row is None:
            raise CommandError(f"Unknown subtask: {jira_key}")
        latest_run = self.state.get_latest_worker_run(jira_key)
        if not self._subtask_supports_preview(row, latest_run):
            self.state.update_preview_session_status(jira_key, "failed", PREVIEW_UNSUPPORTED_MESSAGE)
            raise CommandError(PREVIEW_UNSUPPORTED_MESSAGE)
        existing = self.state.get_preview_session(jira_key)
        if existing is not None:
            existing_status = str(existing["status"] or "")
            if existing_status == "running" and self._pid_alive(int(existing["pid"] or 0)):
                return {"status": "running"}
            if existing_status == "starting":
                return {"status": "starting"}
        worktree_path = self._subtask_worktree_path(row, latest_run)
        if worktree_path is None or not worktree_path.exists():
            raise CommandError("미리보기를 시작할 worktree를 찾지 못했습니다.")
        package_dirs = self._frontend_package_dirs(worktree_path)
        if not package_dirs:
            raise CommandError("이 서브태스크는 현재 웹 미리보기를 제공할 수 있는 화면형 작업으로 인식되지 않았습니다.")
        package_dir = package_dirs[0]

        self.state.save_preview_session(
            jira_key,
            "starting",
            package_dir=str(package_dir),
            worktree_path=str(worktree_path),
            last_error="",
        )
        self._log_action(
            "start_subtask_preview_async",
            "subtask",
            jira_key,
            "started",
            actor,
            {"package_dir": str(package_dir)},
        )

        thread = threading.Thread(
            target=self._start_subtask_preview_background,
            args=(jira_key, actor),
            daemon=True,
        )
        thread.start()
        return {"status": "starting"}

    def _start_subtask_preview_background(self, jira_key: str, actor: str) -> None:
        try:
            self.start_subtask_preview(jira_key, actor)
        except OrchestratorError as exc:
            session = self.state.get_preview_session(jira_key)
            if session is None or str(session["status"] or "") == "starting":
                self.state.save_preview_session(jira_key, "failed", last_error=str(exc))

    def get_subtask_preview_status(self, jira_key: str) -> Dict[str, str]:
        self._sync_preview_sessions()
        row = self.state.get_subtask(jira_key)
        if row is None:
            raise CommandError(f"Unknown subtask: {jira_key}")
        latest_run = self.state.get_latest_worker_run(jira_key)
        session = self.state.get_preview_session(jira_key)
        preview_url = ""
        preview_status = ""
        preview_last_error = ""
        if session is not None:
            preview_status = str(session["status"] or "")
            preview_last_error = str(session["last_error"] or "")
            if preview_status == "running" and self._pid_alive(int(session["pid"] or 0)):
                preview_url = str(session["base_url"] or "")
        return {
            "jira_key": jira_key,
            "preview_supported": "true" if self._subtask_supports_preview(row, latest_run) else "false",
            "preview_status": preview_status,
            "preview_url": preview_url,
            "preview_last_error": preview_last_error,
        }

    def stop_subtask_preview(self, jira_key: str, actor: str = "gui") -> None:
        self._sync_preview_sessions()
        session = self.state.get_preview_session(jira_key)
        if session is None:
            raise CommandError(f"Unknown preview session: {jira_key}")
        pid = int(session["pid"] or 0)
        if pid > 0 and self._pid_alive(pid):
            try:
                os.killpg(pid, signal.SIGTERM) if os.name != "nt" else os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        self.state.update_preview_session_status(jira_key, "stopped", "")
        self._log_action("stop_subtask_preview", "subtask", jira_key, "success", actor, {})

    def _sync_active_run_state(self) -> None:
        active = self.state.get_active_orchestrator_run()
        if active is None:
            return
        pid = int(active["pid"] or 0)
        if pid and self._pid_alive(pid):
            return
        stdout_path = Path(str(active["stdout_path"] or ""))
        stderr_path = Path(str(active["stderr_path"] or ""))
        summary = self._parse_summary(stdout_path)
        error = self._read_text(stderr_path, limit=2000) or "run-once process exited without finalization"
        status = "completed" if summary else "failed"
        self.state.finish_orchestrator_run(int(active["id"]), status=status, summary=summary, error="" if summary else error)

    def _sync_merged_pull_request_state(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_external_sync_at < GUI_EXTERNAL_SYNC_TTL_SECONDS:
            return
        if not self._external_sync_lock.acquire(blocking=False):
            return
        try:
            now = time.monotonic()
            if not force and now - self._last_external_sync_at < GUI_EXTERNAL_SYNC_TTL_SECONDS:
                return
            try:
                self.orchestrator._sync_merged_pull_requests()
                self.orchestrator._sync_completed_parent_tickets()
            except OrchestratorError:
                return
            finally:
                self._last_external_sync_at = time.monotonic()
        finally:
            self._external_sync_lock.release()

    def _sync_preview_sessions(self) -> None:
        for row in self.state.list_preview_sessions(status="running", limit=500):
            pid = int(row["pid"] or 0)
            if pid > 0 and self._pid_alive(pid):
                continue
            self.state.update_preview_session_status(str(row["subtask_key"]), "stopped", str(row["last_error"] or ""))
        for row in self.state.list_preview_sessions(status="starting", limit=500):
            subtask_key = str(row["subtask_key"])
            subtask_row = self.state.get_subtask(subtask_key)
            if subtask_row is not None:
                latest_run = self.state.get_latest_worker_run(subtask_key)
                if not self._subtask_supports_preview(subtask_row, latest_run):
                    self.state.update_preview_session_status(subtask_key, "failed", PREVIEW_UNSUPPORTED_MESSAGE)
                    continue
            if self._preview_session_is_stale(row):
                self.state.update_preview_session_status(subtask_key, "failed", PREVIEW_STARTING_TIMEOUT_MESSAGE)

    def _launchd_dashboard_status(self) -> Dict[str, Any]:
        status = dict(self.launchd.status())
        next_run_at, next_run_basis = self._estimate_next_launchd_run(status)
        status["next_run_at"] = next_run_at
        status["next_run_basis"] = next_run_basis
        return status

    def _estimate_next_launchd_run(self, status: Dict[str, Any]) -> tuple[str, str]:
        if not status.get("supported"):
            return "", "macOS에서만 지원"
        if not status.get("enabled"):
            return "", "자동 실행이 꺼져 있습니다."
        interval_minutes = int(status.get("interval_minutes") or 0)
        if interval_minutes <= 0:
            return "", "간격 정보 없음"
        anchor = self._launchd_anchor_utc()
        if anchor is None:
            anchor = self._utcnow()
            basis = "현재 시각 기준 추정"
        else:
            basis = "마지막 스케줄 적용 시각 기준 추정"
        interval = timedelta(minutes=interval_minutes)
        now = self._utcnow()
        if anchor > now:
            next_run = anchor
        else:
            elapsed = now - anchor
            steps = int(elapsed.total_seconds() // interval.total_seconds()) + 1
            next_run = anchor + (interval * steps)
        return next_run.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), basis

    def _launchd_anchor_utc(self) -> Optional[datetime]:
        for row in self.state.list_operator_actions(limit=200):
            if str(row["status"] or "") != "success":
                continue
            if str(row["action"] or "") not in {"launchd_schedule", "launchd_enable"}:
                continue
            parsed = self._parse_timestamp(str(row["created_at"] or ""))
            if parsed is not None:
                return parsed
        if self.launchd.plist_path.exists():
            try:
                return datetime.fromtimestamp(self.launchd.plist_path.stat().st_mtime, tz=timezone.utc)
            except OSError:
                return None
        return None

    def _utcnow(self) -> datetime:
        return datetime.now(timezone.utc)

    def _wait_for_run_completion(
        self,
        run_id: int,
        process: subprocess.Popen,
        stdout_path: Path,
        stderr_path: Path,
    ) -> None:
        return_code = process.wait()
        current = self.state.get_orchestrator_run(run_id)
        if current is not None and str(current["status"] or "") != "running":
            return
        summary = self._parse_summary(stdout_path)
        if return_code == 0 and summary is not None:
            self.state.finish_orchestrator_run(run_id, status="completed", summary=summary, error="")
            return
        error = self._read_text(stderr_path, limit=4000) or self._read_text(stdout_path, limit=4000)
        self.state.finish_orchestrator_run(run_id, status="failed", summary=summary, error=error)

    def _global_lock_available(self) -> bool:
        lock = FileLock(self.config.lock_dir / "global.lock")
        try:
            lock.acquire()
        except LockBusyError:
            return False
        finally:
            lock.release()
        return True

    def _count_pr_review_backlog(self, subtasks: Iterable[Any]) -> int:
        backlog = 0
        for row in subtasks:
            if not self._subtask_has_open_pull_request(row):
                continue
            try:
                pr = self.orchestrator.github.get_pull_request(int(row["pr_number"]))
            except IntegrationError:
                continue
            head_sha = str(((pr.get("head") or {}).get("sha")) or "").strip()
            if not head_sha:
                continue
            missing = False
            for reviewer in ("codex", "gemini"):
                dedup_key = f"pr-review::{reviewer}::{row['jira_key']}::{head_sha}"
                if not self.state.notification_exists(dedup_key):
                    missing = True
                    break
            if missing:
                backlog += 1
        return backlog

    def _active_provider_cooldowns(self) -> List[Dict[str, Any]]:
        active: List[Dict[str, Any]] = []
        for row in self.state.list_provider_cooldowns():
            provider = str(row["provider"] or "").strip()
            deferred_until = self._parse_timestamp(str(row["deferred_until"] or ""))
            if deferred_until is None:
                if provider:
                    self.state.clear_provider_cooldown(provider)
                continue
            if deferred_until > self._utcnow():
                active.append(dict(row))
                continue
            if provider:
                self.state.clear_provider_cooldown(provider)
        return active

    def _request_pr_review_views(self, subtasks: Iterable[Any]) -> List[SubtaskView]:
        rows = [
            row
            for row in subtasks
            if self._subtask_has_open_pull_request(row)
            and not self.orchestrator._row_is_blocked(dict(row))
            and not self._latest_worker_run_requires_manual_attention(row)
        ]
        rows.sort(key=lambda item: self._sort_timestamp_desc(str(item["updated_at"] or "")), reverse=True)
        return [self._subtask_view(row) for row in rows]

    def _subtask_has_open_pull_request(self, row: Any) -> bool:
        if int(row["pr_number"] or 0) <= 0:
            return False
        if str(row["status"]) == self.config.jira_subtask_done_status:
            return False
        pr_row = self.state.get_pull_request_for_subtask(str(row["jira_key"]))
        if pr_row is not None:
            return str(pr_row["status"] or "").strip().lower() == "open"
        return str(row["status"]) == self.config.jira_subtask_pr_opened_status

    def _request_parent_attention_views(self, tickets: Iterable[Any]) -> List[ParentView]:
        rows = [
            row
            for row in tickets
            if str(row["phase"] or "").strip() in {"planning_failed", "needs_revision"}
            and str(row["last_error"] or "").strip()
        ]
        rows.sort(key=lambda item: self._sort_timestamp_desc(str(item["updated_at"] or "")), reverse=True)
        return [self._parent_attention_view(row) for row in rows]

    def _request_manual_attention_views(self, subtasks: Iterable[Any]) -> List[SubtaskView]:
        views: List[SubtaskView] = []
        for row in subtasks:
            row_last_error = str(row["last_error"] or "").strip()
            if (
                row_last_error.startswith("Audited recovery PR merge follow-up pending:")
                and self._has_pending_approved_recovery_merge_follow_up(str(row["jira_key"] or ""))
            ):
                continue
            if (
                self._display_subtask_status(row) == "Blocked"
                and row_last_error
                and not self._is_dependency_gate_failure(row_last_error)
            ):
                views.append(self._subtask_view(row))
                continue
            if self._latest_worker_run_requires_manual_attention(row):
                views.append(self._manual_attention_subtask_view_from_latest_worker(row))
        views.sort(key=lambda item: self._sort_timestamp_desc(item.updated_at), reverse=True)
        return views

    def _manual_attention_subtask_view_from_latest_worker(self, row: Any) -> SubtaskView:
        view = self._subtask_view(row)
        latest_run = self.state.get_latest_worker_run(str(row["jira_key"]))
        reason = self._worker_run_manual_attention_reason(latest_run)
        if latest_run is not None:
            view.updated_at = str(latest_run["updated_at"] or latest_run["created_at"] or view.updated_at)
        if reason:
            view.status = "Blocked"
            view.last_error = reason
        return view

    def _latest_worker_run_requires_manual_attention(self, row: Any) -> bool:
        if str(row["status"] or "") == self.config.jira_subtask_done_status:
            return False
        latest_run = self.state.get_latest_worker_run(str(row["jira_key"]))
        if self._latest_worker_run_was_superseded_by_subtask_update(row, latest_run):
            return False
        reason = self._worker_run_manual_attention_reason(latest_run)
        if not reason:
            return False
        signatures = self._worker_run_blocker_signatures(reason)
        if not signatures:
            return False
        matching_failures = 0
        for run in self.state.list_worker_runs_for_subtask(str(row["jira_key"]), limit=8):
            run_reason = self._worker_run_manual_attention_reason(run)
            if run_reason and signatures.intersection(self._worker_run_blocker_signatures(run_reason)):
                matching_failures += 1
        return matching_failures >= 2

    def _latest_worker_run_was_superseded_by_subtask_update(self, row: Any, latest_run: Any) -> bool:
        if latest_run is None:
            return False
        if str(row["last_error"] or "").strip():
            return False
        if self._display_subtask_status(row) == "Blocked":
            return False
        row_updated = self._parse_timestamp(str(row["updated_at"] or ""))
        run_updated = self._parse_timestamp(str(latest_run["updated_at"] or latest_run["created_at"] or ""))
        if row_updated is None or run_updated is None:
            return False
        return row_updated > run_updated

    def _worker_run_manual_attention_reason(self, run: Any) -> str:
        if run is None:
            return ""
        status = str(run["status"] or "").strip().lower()
        if status not in {"blocked", "failed"}:
            return ""
        evaluator = self._json_load(str(run["evaluator_json"] or "{}"), {})
        reasons = evaluator.get("reasons") if isinstance(evaluator, dict) else []
        if isinstance(reasons, list):
            reason = "\n".join(str(item).strip() for item in reasons if str(item).strip())
        else:
            reason = str(reasons or "").strip()
        if not reason:
            return ""
        if self._is_dependency_gate_failure(reason):
            return ""
        return self._truncate(reason, 2000)

    def _worker_run_blocker_signature(self, reason: str) -> str:
        signatures = sorted(self._worker_run_blocker_signatures(reason))
        return signatures[0] if signatures else ""

    def _worker_run_blocker_signatures(self, reason: str) -> set[str]:
        lowered = reason.lower()
        signatures: set[str] = set()
        if (
            ("orig_head.lock" in lowered or "index.lock" in lowered or ".git/worktrees" in lowered)
            and ("operation not permitted" in lowered or "permission denied" in lowered)
        ):
            signatures.add("worktree_git_metadata_permission")
        if "unsupported content type" in lowered or "worker output normalization" in lowered:
            signatures.add("worker_output_normalization")
        if "payload parsing failed" in lowered or "list object has no attribute get" in lowered:
            signatures.add("worker_payload_parsing")
        if "allowed path" in lowered or "allowed_paths" in lowered or "허용 경로" in lowered or "허용경로" in lowered:
            signatures.add("allowed_paths_policy")
        normalized_reason = self._normalize_worker_run_blocker_signature_text(reason, limit=4000)
        for match in re.finditer(
            r"acceptance criterion missing evidence:\s*(.*?)(?=\s+acceptance criterion missing evidence:|\s+one or more test commands failed:|\s+no repository changes were produced\.|\s+project_direction|\s+direction_impact|$)",
            normalized_reason,
            flags=re.IGNORECASE,
        ):
            detail = self._normalize_worker_run_blocker_signature_text(match.group(1))
            if detail:
                signatures.add(f"acceptance_missing:{detail}")
        for match in re.finditer(
            r"one or more test commands failed:\s*(.*?)(?=\s+acceptance criterion missing evidence:|\s+no repository changes were produced\.|\s+project_direction|\s+direction_impact|$)",
            normalized_reason,
            flags=re.IGNORECASE,
        ):
            for command in match.group(1).split(","):
                command = self._normalize_worker_run_blocker_signature_text(command)
                if command:
                    signatures.add(f"test_failed:{command}")
        if "no repository changes were produced" in normalized_reason:
            signatures.add("no_repository_changes")
        if "claude reported the task as blocked" in normalized_reason:
            signatures.add("worker_reported_blocked")
        if "project_direction.md" in normalized_reason or "direction_impact" in normalized_reason:
            signatures.add(f"project_direction:{normalized_reason[:320]}")
        for line in str(reason or "").splitlines():
            normalized = self._normalize_worker_run_blocker_signature_text(line)
            if not normalized:
                continue
            if "acceptance criterion missing evidence:" in normalized:
                signatures.add(f"acceptance_missing:{normalized.split('acceptance criterion missing evidence:', 1)[1].strip()}")
            elif "one or more test commands failed:" in normalized:
                failed_commands = normalized.split("one or more test commands failed:", 1)[1]
                for command in failed_commands.split(","):
                    command = self._normalize_worker_run_blocker_signature_text(command)
                    if command:
                        signatures.add(f"test_failed:{command}")
            elif "no repository changes were produced" in normalized:
                signatures.add("no_repository_changes")
            elif "claude reported the task as blocked" in normalized:
                signatures.add("worker_reported_blocked")
            elif "project_direction.md" in normalized or "direction_impact" in normalized:
                signatures.add(f"project_direction:{normalized}")
        if signatures:
            return signatures
        if not normalized_reason:
            return set()
        digest = hashlib.sha1(normalized_reason.encode("utf-8")).hexdigest()[:16]
        return {f"unknown:{digest}"}

    def _normalize_worker_run_blocker_signature_text(self, value: str, limit: int = 320) -> str:
        text = str(value or "").strip().lower()
        if not text:
            return ""
        text = re.sub(r"`[^`]*?/([^`/]+)`", r"`<path>/\1`", text)
        text = re.sub(r"/users/[^\s`'\"]+", "<path>", text)
        text = re.sub(r"\s+", " ", text)
        return text[: max(1, limit)]

    def _build_ai_overview(
        self,
        cooldown_map: Dict[str, Dict[str, Any]],
        latest_probes: Dict[str, AIProbeResult],
    ) -> List[AIOverviewEntry]:
        return [
            AIOverviewEntry(
                key="codex",
                name="Codex",
                registered=bool(self.orchestrator.planner.which()),
                current_status=self._provider_dashboard_status("codex", bool(self.orchestrator.planner.which()), cooldown_map),
                model_label=self._codex_model_label(),
                token_status="Codex 앱에서 직접 확인",
                notes="플래닝, 이미지 생성, PR 자동 리뷰를 담당합니다. 사용량은 Codex 앱에서 바로 확인하는 편이 가장 안정적입니다.",
                roles=[
                    "부모 Jira 티켓 플래닝",
                    "부모 티켓 dependency 제안",
                    "이미지 생성형 subtask 실행",
                    "GitHub PR 자동 리뷰",
                ],
                cooldown_until=self._cooldown_until("codex", cooldown_map),
                usage_link_label="앱에서 확인",
                latest_probe=latest_probes.get("codex"),
            ),
            AIOverviewEntry(
                key="claude",
                name="Claude",
                registered=bool(self.orchestrator.claude.which()),
                current_status=self._provider_dashboard_status("claude", bool(self.orchestrator.claude.which()), cooldown_map),
                model_label=self._claude_model_label(),
                token_status="공식 사용량 페이지에서 확인",
                notes="코드/문서형 subtask 구현을 담당합니다.",
                roles=[
                    "일반 코드 subtask 구현",
                    "문서/정리형 subtask 구현",
                    "재작업 반영",
                ],
                cooldown_until=self._cooldown_until("claude", cooldown_map),
                usage_link_url="https://claude.ai/settings/usage",
                usage_link_label="Claude 사용량 페이지 열기",
                latest_probe=latest_probes.get("claude"),
            ),
            AIOverviewEntry(
                key="gemini",
                name="Gemini",
                registered=bool(self.config.gemini_configured),
                current_status=self._provider_dashboard_status("gemini", bool(self.config.gemini_configured), cooldown_map),
                model_label=self._gemini_model_label(),
                token_status="공식 사용량 페이지에서 확인",
                notes="플랜 검토와 PR 자동 리뷰를 담당합니다.",
                roles=[
                    "Codex 플랜 검토",
                    "GitHub PR 자동 리뷰",
                ],
                cooldown_until=self._cooldown_until("gemini", cooldown_map),
                usage_link_url="https://aistudio.google.com/usage?timeRange=this-month",
                usage_link_label="Google AI Studio 사용량 열기",
                latest_probe=latest_probes.get("gemini"),
            ),
        ]

    def _latest_ai_probe_results(self) -> Dict[str, AIProbeResult]:
        results: Dict[str, AIProbeResult] = {}
        for row in self.state.list_operator_actions(limit=200):
            if str(row["action"] or "") != "probe_ai_usage":
                continue
            provider = str(row["target_key"] or "").strip()
            if not provider or provider in results:
                continue
            details = self._json_load(str(row["details_json"] or ""), {})
            results[provider] = AIProbeResult(
                provider=provider,
                command_label=str(details.get("command_label") or ""),
                output=str(details.get("output") or ""),
                checked_at=str(details.get("checked_at") or row["created_at"] or ""),
                status=str(row["status"] or ""),
                note=str(details.get("note") or ""),
            )
        return results

    def _ai_probe_command(self, provider: str) -> Dict[str, Any]:
        normalized = provider.strip().lower()
        if normalized == "codex":
            return {
                "label": "codex login status",
                "command": [self.config.codex_cmd, "login", "status"],
                "cwd": self.config.app_root,
                "timeout_seconds": AI_PROBE_TIMEOUT_SECONDS["codex"],
                "note": "Codex CLI에는 현재 사용량 전용 비대화형 명령이 없어 status 명령으로 대체했습니다.",
            }
        if normalized == "claude":
            return {
                "label": "claude --print '/usage'",
                "command": [self.config.claude_cmd, "--print", "/usage"],
                "cwd": self.config.repo_root,
                "timeout_seconds": AI_PROBE_TIMEOUT_SECONDS["claude"],
                "note": "",
            }
        if normalized == "gemini":
            return {
                "label": "gemini -p '/usage'",
                "command": ["gemini", "-p", "/usage"],
                "cwd": self.config.app_root,
                "timeout_seconds": AI_PROBE_TIMEOUT_SECONDS["gemini"],
                "note": "Gemini는 quota/usage 메시지를 출력할 수 있지만 재시도로 길어질 수 있어 짧은 timeout으로 캡처합니다.",
            }
        raise CommandError(f"Unsupported AI provider probe: {provider}")

    def _execute_probe_command(self, command: List[str], cwd: Path, timeout_seconds: int) -> tuple[str, str]:
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        timed_out = False
        try:
            stdout_text, stderr_text = process.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except OSError:
                process.kill()
            stdout_text, stderr_text = process.communicate()
            partial_stdout = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", errors="replace")
            partial_stderr = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", errors="replace")
            stdout_text = (partial_stdout or "") + (stdout_text or "")
            stderr_text = (partial_stderr or "") + (stderr_text or "")
        pieces = []
        if stdout_text.strip():
            pieces.append(stdout_text.strip())
        if stderr_text.strip():
            pieces.append(stderr_text.strip())
        output = "\n\n".join(pieces).strip() or "(no output)"
        if len(output) > 12000:
            output = output[:12000].rstrip() + "\n\n...[truncated]..."
        if timed_out:
            return f"[timeout after {timeout_seconds}s]\n\n{output}", "timed_out"
        return output, "success" if process.returncode == 0 else "failed"

    def _provider_dashboard_status(
        self,
        provider: str,
        registered: bool,
        cooldown_map: Dict[str, Dict[str, Any]],
    ) -> str:
        if not registered:
            return "미등록 또는 미설정"
        cooldown = cooldown_map.get(provider)
        if cooldown:
            until = str(cooldown.get("deferred_until") or "").strip()
            if until:
                return f"한도 이슈로 대기 중 ({self.format_timestamp(until)}까지)"
            return "한도 이슈로 대기 중"
        return "사용 가능"

    def _token_status_label(self, provider: str, cooldown_map: Dict[str, Dict[str, Any]]) -> str:
        cooldown = cooldown_map.get(provider)
        if cooldown:
            reason = str(cooldown.get("reason") or "").strip()
            if reason:
                return f"한도 부족 감지: {reason}"
            return "한도 부족 감지"
        if provider == "claude":
            return "Claude CLI는 구조화된 잔여 토큰 수치를 안정적으로 제공하지 않아 정확 조회를 지원하지 않습니다."
        if provider == "codex":
            return "Codex CLI는 현재 이 콘솔에서 정확한 잔여 토큰 수치 조회를 지원하지 않습니다."
        return "Gemini API 키 경로에서는 정확한 잔여 토큰 수치 조회를 이 콘솔에 연결하지 않았습니다."

    def _cooldown_until(self, provider: str, cooldown_map: Dict[str, Dict[str, Any]]) -> str:
        cooldown = cooldown_map.get(provider)
        if not cooldown:
            return ""
        return str(cooldown.get("deferred_until") or "").strip()

    def display_timezone_name(self) -> str:
        overrides = _load_runtime_overrides(self.config.runtime_override_path)
        candidate = str(overrides.get(DISPLAY_TIMEZONE_OVERRIDE_KEY, "") or "").strip()
        if candidate:
            try:
                ZoneInfo(candidate)
                return candidate
            except ZoneInfoNotFoundError:
                return DEFAULT_DISPLAY_TIMEZONE
        return DEFAULT_DISPLAY_TIMEZONE

    def display_timezone_label(self) -> str:
        current = self.display_timezone_name()
        for value, label in DISPLAY_TIMEZONE_OPTIONS:
            if value == current:
                return label
        return current

    def display_timezone_options(self) -> List[Dict[str, str]]:
        options = [{"value": value, "label": label} for value, label in DISPLAY_TIMEZONE_OPTIONS]
        current = self.display_timezone_name()
        if all(item["value"] != current for item in options):
            options.append({"value": current, "label": current})
        return options

    def format_timestamp(self, value: Any) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        parsed = self._parse_timestamp(text)
        if parsed is None:
            return text
        try:
            localized = parsed.astimezone(ZoneInfo(self.display_timezone_name()))
        except ZoneInfoNotFoundError:
            localized = parsed.astimezone(timezone.utc)
        return localized.strftime("%Y-%m-%d %H:%M:%S")

    def _parse_timestamp(self, text: str) -> Optional[datetime]:
        normalized = text.strip()
        if not normalized:
            return None
        if normalized.endswith("Z"):
            normalized = normalized[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            parsed = None
        if parsed is not None:
            if parsed.tzinfo is None:
                return parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                naive = datetime.strptime(text, fmt)
                return naive.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
        return None

    def _codex_model_label(self) -> str:
        planner_model = self.config.codex_model or "기본값"
        review_model = self.config.codex_review_model or planner_model
        return f"planner: {planner_model} / review: {review_model} / tier: {self.config.codex_service_tier}"

    def _claude_model_label(self) -> str:
        model = self.config.claude_model or "CLI 기본 모델"
        effort = self._claude_effort_from_extra_args(",".join(self.config.claude_extra_args)) or "기본값"
        return f"worker: {model} / effort: {effort}"

    def _gemini_model_label(self) -> str:
        return f"review: {self.config.gemini_model}"

    def _stale_running_rows(self, subtasks: Iterable[Any]) -> List[Any]:
        stale_after = timedelta(minutes=max(1, int(self.config.stale_running_recovery_minutes)))
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        rows = []
        for row in subtasks:
            if str(row["status"]) != self.config.jira_subtask_running_status:
                continue
            if self.orchestrator._row_is_blocked(dict(row)):
                continue
            latest_run = self.state.get_latest_worker_run(str(row["jira_key"]))
            if latest_run is None or str(latest_run["status"] or "") != "running":
                continue
            updated_text = str(latest_run["updated_at"] or latest_run["created_at"] or "").strip()
            if not updated_text:
                continue
            try:
                updated = datetime.strptime(updated_text, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            if now - updated >= stale_after:
                rows.append(row)
        return rows

    def _counts_for_rows(self, rows: Iterable[Any], key: str) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for row in rows:
            value = str(row[key] or "")
            counts[value] = counts.get(value, 0) + 1
        return counts

    def _run_entry(self, row: Optional[Any]) -> Optional[RunHistoryEntry]:
        if row is None:
            return None
        event_log_path = str(row["event_log_path"] or "")
        event_entries = self._read_event_entries(Path(event_log_path)) if event_log_path else []
        latest_event = event_entries[-1] if event_entries else None
        return RunHistoryEntry(
            run_id=int(row["id"]),
            command=str(row["command"]),
            status=str(row["status"]),
            pid=int(row["pid"] or 0),
            started_at=str(row["started_at"] or ""),
            finished_at=str(row["finished_at"] or ""),
            summary=self._json_load(str(row["summary_json"] or ""), {}),
            stdout_path=str(row["stdout_path"] or ""),
            stderr_path=str(row["stderr_path"] or ""),
            event_log_path=event_log_path,
            error=str(row["error"] or ""),
            created_by=str(row["created_by"] or ""),
            event_count=len(event_entries),
            latest_stage=latest_event.stage if latest_event is not None else "",
            latest_message=latest_event.message if latest_event is not None else "",
        )

    def _operator_action_entry(self, row: Any) -> OperatorActionEntry:
        return OperatorActionEntry(
            action_id=int(row["id"]),
            action=str(row["action"]),
            target_type=str(row["target_type"]),
            target_key=str(row["target_key"]),
            status=str(row["status"]),
            actor=str(row["actor"]),
            created_at=str(row["created_at"]),
            details=self._json_load(str(row["details_json"] or ""), {}),
        )

    def _parent_attention_view(self, row: Any) -> ParentView:
        jira_key = str(row["jira_key"])
        latest_plan = self.state.get_latest_plan_run(jira_key)
        latest_plan_summary = ""
        if latest_plan is not None:
            payload = self._json_load(str(latest_plan["plan_json"] or ""), {})
            latest_plan_summary = str(payload.get("summary") or "").strip()
        subtasks = self.state.list_subtasks_for_parent(jira_key)
        return ParentView(
            jira_key=jira_key,
            summary=str(row["summary"]),
            phase=str(row["phase"]),
            repo=str(row["repo"]),
            base_branch=str(row["base_branch"]),
            updated_at=str(row["updated_at"]),
            last_error=str(row["last_error"] or ""),
            defer_reason=str(row["defer_reason"] or ""),
            deferred_until=str(row["deferred_until"] or ""),
            latest_plan_summary=latest_plan_summary,
            subtask_count=len(subtasks),
            ready_subtask_count=sum(
                1 for item in subtasks if str(item["status"]) == self.config.jira_subtask_pr_opened_status
            ),
            subtasks=[dict(item) for item in subtasks],
        )

    def _subtask_view(self, row: Any) -> SubtaskView:
        latest_run = self.state.get_latest_worker_run(str(row["jira_key"]))
        screenshots = self._latest_frontend_screenshot_paths(latest_run)
        preview_session = self.state.get_preview_session(str(row["jira_key"]))
        pr_number = int(row["pr_number"] or 0)
        active_pr_handoff = self.state.find_active_manual_handoff("pull_request", pr_number) if pr_number else None
        preview_url = ""
        preview_status = ""
        preview_last_error = ""
        if preview_session is not None:
            preview_status = str(preview_session["status"] or "")
            preview_last_error = str(preview_session["last_error"] or "")
            if preview_status == "running" and self._pid_alive(int(preview_session["pid"] or 0)):
                preview_url = str(preview_session["base_url"] or "")
        return SubtaskView(
            jira_key=str(row["jira_key"]),
            parent_jira_key=str(row["parent_jira_key"]),
            title=str(row["title"]),
            status=self._display_subtask_status(row),
            updated_at=str(row["updated_at"]),
            branch_name=str(row["branch_name"]),
            worktree_path=str(row["worktree_path"]),
            pr_number=pr_number,
            pr_url=str(row["pr_url"] or ""),
            deferred_until=str(row["deferred_until"] or ""),
            defer_reason=str(row["defer_reason"] or ""),
            last_error=str(row["last_error"] or ""),
            dependencies=self._json_load(str(row["dependencies_json"] or ""), []),
            latest_worker_status=str(latest_run["status"]) if latest_run is not None else "",
            latest_worker_summary=self.orchestrator._worker_summary(str(row["jira_key"])),
            latest_worker_run_id=int(latest_run["id"]) if latest_run is not None else 0,
            screenshot_desktop_path=screenshots.get("desktop", ""),
            screenshot_mobile_path=screenshots.get("mobile", ""),
            preview_supported=self._subtask_supports_preview(row, latest_run),
            preview_url=preview_url,
            preview_status=preview_status,
            preview_last_error=preview_last_error,
            active_pr_handoff_id=int(active_pr_handoff["id"]) if active_pr_handoff is not None else 0,
        )

    def _subtask_worktree_path(self, row: Any, latest_run: Optional[Any]) -> Optional[Path]:
        candidates = [str(row["worktree_path"] or "").strip()]
        if latest_run is not None:
            candidates.append(str(latest_run["worktree_path"] or "").strip())
        for raw in candidates:
            if not raw:
                continue
            path = Path(raw)
            if path.exists():
                return path
        return None

    def _subtask_supports_preview(self, row: Any, latest_run: Optional[Any]) -> bool:
        worktree_path = self._subtask_worktree_path(row, latest_run)
        if worktree_path is None:
            return False
        policy = self._subtask_execution_policy(row)
        if not policy.supports_visual_preview:
            return False
        return bool(self._frontend_package_dirs(worktree_path))

    def _subtask_plan_for_row(self, row: Any) -> SubtaskPlan:
        stored_description = str(row["description"] or "")
        description, metadata = self.orchestrator._decode_subtask_storage(stored_description)
        task_profile = str(metadata.get("task_profile") or "").strip() or self._extract_markdown_field(description, "Task Profile") or None
        execution_mode = str(metadata.get("execution_mode") or "").strip() or self._extract_markdown_field(description, "Execution Mode") or "claude_code"
        allowed_paths = self._json_load(str(row["allowed_paths_json"] or ""), [])
        test_commands = self._json_load(str(row["tests_json"] or ""), [])
        return SubtaskPlan(
            title=str(row["title"] or ""),
            description=description,
            acceptance_criteria=self._json_load(str(row["acceptance_json"] or ""), []),
            task_profile=task_profile,
            task_profile_version=int(metadata.get("task_profile_version") or 1),
            deliverable_type=str(metadata.get("deliverable_type") or "") or None,
            task_scope=TaskScope.from_dict(metadata.get("task_scope") or {}),
            allowed_paths=allowed_paths,
            test_commands=test_commands,
            dependencies=self._json_load(str(row["dependencies_json"] or ""), []),
            dependency_completion_mode=str(metadata.get("dependency_completion_mode") or "review"),
            execution_mode=execution_mode,
            image_prompt=str(metadata.get("image_prompt") or "") or None,
            image_output_path=str(metadata.get("image_output_path") or "") or None,
            image_size=str(metadata.get("image_size") or "auto"),
            image_quality=str(metadata.get("image_quality") or "auto"),
            image_background=str(metadata.get("image_background") or "auto"),
            image_output_format=str(metadata.get("image_output_format") or "png"),
        )

    def _subtask_execution_policy(self, row: Any):
        subtask = self._subtask_plan_for_row(row)
        return build_task_execution_policy(
            task_profile=subtask.task_profile,
            project_adapter=self.config.project_adapter,
            execution_mode=subtask.execution_mode,
            allowed_paths=subtask.allowed_paths,
            test_commands=subtask.test_commands,
            title=str(row["title"] or ""),
            description=subtask.description,
        )

    def _preview_session_is_stale(self, row: Any) -> bool:
        timestamp = self._parse_timestamp(str(row["updated_at"] or row["created_at"] or ""))
        if timestamp is None:
            return False
        return self._utcnow() - timestamp >= PREVIEW_STARTING_STALE_AFTER

    def _extract_markdown_field(self, text: str, label: str) -> str:
        pattern = rf"(?mi)^{re.escape(label)}:\s*(.+?)\s*$"
        match = re.search(pattern, text)
        return match.group(1).strip() if match else ""

    def _frontend_package_dirs(self, worktree_path: Path) -> List[Path]:
        return frontend_package_dirs(worktree_path)

    def _latest_frontend_screenshot_paths(self, latest_run: Optional[Any]) -> Dict[str, str]:
        if latest_run is None:
            return {}
        candidates = [
            str(latest_run["transcript_path"] or "").strip(),
            str(latest_run["stdout_path"] or "").strip(),
            str(latest_run["stderr_path"] or "").strip(),
            str(latest_run["diff_path"] or "").strip(),
        ]
        artifact_dir: Optional[Path] = None
        for item in candidates:
            if not item:
                continue
            path = Path(item)
            if path.exists():
                artifact_dir = path.parent
                break
        if artifact_dir is None:
            return {}
        desktop = artifact_dir / "frontend-preview-desktop.png"
        mobile = artifact_dir / "frontend-preview-mobile.png"
        result: Dict[str, str] = {}
        if desktop.exists():
            result["desktop"] = str(desktop)
        if mobile.exists():
            result["mobile"] = str(mobile)
        return result

    def _maintenance_request_view(self, row: Any) -> MaintenanceRequestView:
        return MaintenanceRequestView(
            request_id=int(row["id"]),
            title=str(row["title"] or ""),
            request_text=str(row["request_text"] or ""),
            status=str(row["status"] or ""),
            diagnosis=str(row["diagnosis"] or ""),
            workspace_path=str(row["workspace_path"] or ""),
            diff_path=str(row["diff_path"] or ""),
            stdout_path=str(row["stdout_path"] or ""),
            stderr_path=str(row["stderr_path"] or ""),
            tests=self._json_load(str(row["tests_json"] or "[]"), []),
            changed_files=self._json_load(str(row["changed_files_json"] or "[]"), []),
            deleted_files=self._json_load(str(row["deleted_files_json"] or "[]"), []),
            actor=str(row["actor"] or ""),
            created_at=str(row["created_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
            applied_at=str(row["applied_at"] or ""),
        )

    def _maintenance_title(self, request_text: str) -> str:
        compact = " ".join(request_text.strip().split())
        if len(compact) <= 64:
            return compact
        return compact[:61].rstrip() + "..."

    def _maintenance_prompt(self, request_text: str) -> str:
        return "\n".join(
            [
                "You are the Office Maintainer Agent for Multi AI Orchestrator.",
                "You are working in a disposable copy of the orchestrator source tree.",
                "Implement the user's maintenance request in this copied workspace only.",
                "Do not edit runtime state, secrets, var/, worktrees, artifacts, or provider registry files.",
                "Treat the request as incomplete if the user-facing Request Task List/manual attention/dependency gate symptom would remain after patch approval.",
                "For GP/subtask failures, inspect and update the secretary maintenance flow, Request Task List generation, and post-apply reconciliation when needed.",
                "Add or update regression tests that simulate the maintenance patch approval path and prove affected subtasks are completed, requeued, or removed from manual attention as appropriate.",
                "If a current runtime DB/Jira state change is needed, implement deterministic reconciliation code; do not instruct the human to manually clean the Request Task List.",
                "Prefer small, reviewable patches. Add or update tests when practical.",
                "Run relevant local checks if possible. At minimum keep the Python package importable.",
                "Return a concise Korean summary with root cause, changed behavior, and tests run.",
                "",
                "User maintenance request:",
                request_text.strip(),
            ]
        )

    def _copy_maintenance_workspace(self, workspace_path: Path) -> None:
        if workspace_path.exists():
            shutil.rmtree(workspace_path, ignore_errors=True)

        def ignore(_directory: str, names: List[str]) -> set[str]:
            ignored = set()
            for name in names:
                if name in MAINTENANCE_COPY_EXCLUDED_NAMES or name.endswith(MAINTENANCE_COPY_EXCLUDED_SUFFIXES):
                    ignored.add(name)
            return ignored

        shutil.copytree(self.config.app_root, workspace_path, ignore=ignore)

    def _maintenance_relative_files(self, root: Path) -> Dict[str, Path]:
        files: Dict[str, Path] = {}
        for directory, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                dirname
                for dirname in dirnames
                if dirname not in MAINTENANCE_COPY_EXCLUDED_NAMES
            ]
            for filename in filenames:
                if filename.endswith(MAINTENANCE_COPY_EXCLUDED_SUFFIXES):
                    continue
                path = Path(directory) / filename
                relative = path.relative_to(root).as_posix()
                if self._maintenance_path_is_excluded(relative):
                    continue
                files[relative] = path
        return files

    def _maintenance_changed_files(self, workspace_path: Path) -> tuple[List[str], List[str]]:
        original = self._maintenance_relative_files(self.config.app_root)
        candidate = self._maintenance_relative_files(workspace_path)
        changed: List[str] = []
        deleted: List[str] = []
        for relative_path in sorted(candidate):
            source = original.get(relative_path)
            if source is None or source.read_bytes() != candidate[relative_path].read_bytes():
                changed.append(relative_path)
        for relative_path in sorted(original):
            if relative_path not in candidate:
                deleted.append(relative_path)
        return changed, deleted

    def _maintenance_diff_text(
        self,
        workspace_path: Path,
        changed_files: List[str],
        deleted_files: List[str],
    ) -> str:
        chunks: List[str] = []
        for relative_path in [*changed_files, *deleted_files]:
            before_path = self.config.app_root / relative_path
            after_path = workspace_path / relative_path
            before_text = self._read_text_for_diff(before_path)
            after_text = self._read_text_for_diff(after_path)
            if before_text is None or after_text is None:
                chunks.append(f"Binary or non-text file changed: {relative_path}\n")
                continue
            chunks.extend(
                difflib.unified_diff(
                    before_text.splitlines(keepends=True),
                    after_text.splitlines(keepends=True),
                    fromfile=f"a/{relative_path}",
                    tofile=f"b/{relative_path}",
                )
            )
            if chunks and not chunks[-1].endswith("\n"):
                chunks.append("\n")
        return "".join(chunks) or "No source changes produced.\n"

    def _read_text_for_diff(self, path: Path) -> Optional[str]:
        if not path.exists():
            return ""
        if not path.is_file():
            return None
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return None

    def _run_maintenance_validation(
        self,
        cwd: Path,
        changed_files: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        commands = [[sys.executable, "-m", "compileall", "multi_ai_orchestrator"]]
        changed_test_modules = [
            ".".join(Path(path).with_suffix("").parts)
            for path in changed_files or []
            if path.startswith("tests/test_") and path.endswith(".py")
        ]
        if changed_test_modules:
            commands.append([sys.executable, "-m", "unittest", *changed_test_modules])
        validations: List[Dict[str, Any]] = []
        for command in commands:
            try:
                result = subprocess.run(
                    command,
                    cwd=str(cwd),
                    capture_output=True,
                    text=True,
                    env=build_execution_env(),
                    timeout=300,
                )
                exit_code = result.returncode
                stdout = result.stdout or ""
                stderr = result.stderr or ""
            except subprocess.TimeoutExpired as exc:
                exit_code = 124
                stdout = str(exc.stdout or "")
                stderr = "유지보수 검증이 300초 제한 시간에 도달했습니다."
            validations.append(
                {
                    "command": " ".join(command),
                    "exit_code": exit_code,
                    "stdout": stdout.strip()[-8000:],
                    "stderr": stderr.strip()[-8000:],
                }
            )
        return validations

    def _maintenance_diagnosis(
        self,
        codex_output: str,
        tests: List[Dict[str, Any]],
        changed_files: List[str],
        deleted_files: List[str],
    ) -> str:
        summary = codex_output.strip()
        if len(summary) > 2000:
            summary = summary[:2000].rstrip() + "\n...[truncated]..."
        test_summary = ", ".join(
            f"{item.get('command', '')}: exit {item.get('exit_code', '')}"
            for item in tests
        )
        file_summary = f"변경 {len(changed_files)}개, 삭제 {len(deleted_files)}개"
        return "\n".join(part for part in [summary, file_summary, test_summary] if part).strip()

    def _safe_maintenance_relative_path(self, relative_path: str) -> Path:
        normalized = relative_path.strip().replace("\\", "/")
        path = Path(normalized)
        if not normalized or path.is_absolute() or ".." in path.parts or self._maintenance_path_is_excluded(normalized):
            raise CommandError(f"허용되지 않는 유지보수 패치 경로입니다: {relative_path}")
        return path

    def _maintenance_path_is_excluded(self, relative_path: str) -> bool:
        parts = Path(relative_path).parts
        return any(part in MAINTENANCE_COPY_EXCLUDED_NAMES for part in parts)

    def _parent_dependency_suggestion_view(self, row: Any) -> ParentDependencySuggestionView:
        return ParentDependencySuggestionView(
            suggestion_id=int(row["id"]),
            blocked_issue=str(row["blocked_issue"]),
            blocking_issue=str(row["blocking_issue"]),
            reason=str(row["reason"]),
            confidence=float(row["confidence"]),
            source_model=str(row["source_model"]),
            status=str(row["status"]),
            validation_error=str(row["validation_error"] or ""),
            created_at=str(row["created_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
            applied_at=str(row["applied_at"] or ""),
        )

    def _sensitive_output_request_view(self, row: Any) -> SensitiveOutputRequestView:
        target_path = str(row["target_path"])
        current_local = (self.config.repo_root / target_path).resolve()
        active_handoff = self.state.find_active_manual_handoff("sensitive_output_request", int(row["id"]))
        return SensitiveOutputRequestView(
            request_id=int(row["id"]),
            subtask_key=str(row["subtask_key"]),
            parent_jira_key=str(row["parent_jira_key"]),
            target_path=target_path,
            draft_path=str(row["draft_path"]),
            request_reason=str(row["request_reason"]),
            current_local_path=str(current_local),
            draft_description=str(row["draft_description"] or ""),
            applied_content_hash=str(row["applied_content_hash"] or ""),
            base_applied_content_hash=str(row["base_applied_content_hash"] or ""),
            current_local_hash=self._file_sha256(current_local),
            status=str(row["status"]),
            created_at=str(row["created_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
            applied_at=str(row["applied_at"] or ""),
            active_handoff_id=int(active_handoff["id"]) if active_handoff is not None else 0,
        )

    def _operator_suggestion_view(self, row: Any) -> OperatorSuggestionView:
        return OperatorSuggestionView(
            suggestion_id=int(row["id"]),
            subtask_key=str(row["subtask_key"]),
            parent_jira_key=str(row["parent_jira_key"]),
            title=str(row["title"] or ""),
            details=str(row["details"] or ""),
            suggested_action=str(row["suggested_action"] or ""),
            category=str(row["category"] or ""),
            related_path=str(row["related_path"] or ""),
            proposal_kind=str(row["proposal_kind"] or ""),
            proposal_target_path=str(row["proposal_target_path"] or ""),
            proposal_description=str(row["proposal_description"] or ""),
            proposal_draft_path=str(row["proposal_draft_path"] or ""),
            status=str(row["status"] or ""),
            created_at=str(row["created_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
            acknowledged_at=str(row["acknowledged_at"] or ""),
            dedupe_key=str(row["dedupe_key"] or ""),
            root_blocker_key=str(
                self._row_value(row, "_root_blocker_key", "") or self._operator_suggestion_root_blocker_key(row)
            ),
            duplicate_count=max(1, int(self._row_value(row, "_duplicate_count", 1) or 1)),
        )

    def _manual_handoff_view(self, row: Any) -> ManualHandoffView:
        return ManualHandoffView(
            handoff_id=int(row["id"]),
            source_type=str(row["source_type"] or ""),
            source_id=int(row["source_id"] or 0),
            subtask_key=str(row["subtask_key"] or ""),
            parent_jira_key=str(row["parent_jira_key"] or ""),
            title=str(row["title"] or ""),
            context_path=str(row["context_path"] or ""),
            prompt_text=str(row["prompt_text"] or ""),
            status=str(row["status"] or ""),
            actor=str(row["actor"] or ""),
            created_at=str(row["created_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
            completed_at=str(row["completed_at"] or ""),
        )

    def _build_manual_handoff_prompt_for_operator_suggestion(self, row: Any) -> str:
        subtask_key = str(row["subtask_key"] or "").strip()
        parent_key = str(row["parent_jira_key"] or "").strip()
        title = str(row["title"] or "").strip()
        details = str(row["details"] or "").strip()
        suggested_action = str(row["suggested_action"] or "").strip()
        related_path = str(row["related_path"] or "").strip()
        proposal_target = str(row["proposal_target_path"] or "").strip()
        proposal_draft = str(row["proposal_draft_path"] or "").strip()
        parts = [
            f"{subtask_key} / {parent_key} 관련 후속 작업을 같이 처리합시다.",
            f"에이전트 제안 제목: {title}",
        ]
        if details:
            parts.append(f"제안 내용: {details}")
        if suggested_action:
            parts.append(f"원래 권장 액션: {suggested_action}")
        if related_path:
            parts.append(f"관련 경로: {related_path}")
        if proposal_target:
            parts.append(f"제안 대상 경로: {proposal_target}")
        if proposal_draft:
            parts.append(f"참고 초안: {proposal_draft}")
        parts.append("현재 상황을 기준으로 필요한 수정 방향을 같이 정리하고, 내가 남기는 후속 지시를 반영할 수 있게 도와주십시오.")
        return "\n".join(parts).strip()

    def _build_manual_handoff_context_for_operator_suggestion(self, row: Any, prompt_text: str) -> str:
        subtask_key = str(row["subtask_key"] or "").strip()
        parent_key = str(row["parent_jira_key"] or "").strip()
        sections = [
            "# Manual Handoff Context",
            "",
            f"- Subtask: {subtask_key or '-'}",
            f"- Parent: {parent_key or '-'}",
            f"- Suggestion Title: {str(row['title'] or '').strip() or '-'}",
            f"- Category: {str(row['category'] or '').strip() or '-'}",
            "",
            "## Details",
            str(row["details"] or "").strip() or "-",
        ]
        suggested_action = str(row["suggested_action"] or "").strip()
        if suggested_action:
            sections.extend(["", "## Suggested Action", suggested_action])
        related_path = str(row["related_path"] or "").strip()
        if related_path:
            sections.extend(["", "## Related Path", related_path])
        proposal_draft = str(row["proposal_draft_path"] or "").strip()
        if proposal_draft:
            sections.extend(["", "## Proposal Draft Path", proposal_draft])
        subtask = self.state.get_subtask(subtask_key) if subtask_key else None
        if subtask is not None:
            sections.extend(
                [
                    "",
                    "## Current Subtask State",
                    f"- Status: {str(subtask['status'] or '').strip() or '-'}",
                    f"- Branch: {str(subtask['branch_name'] or '').strip() or '-'}",
                    f"- Worktree: {str(subtask['worktree_path'] or '').strip() or '-'}",
                    f"- Last Error: {str(subtask['last_error'] or '').strip() or '-'}",
                ]
            )
            if int(subtask["pr_number"] or 0):
                pr_fallback = f"#{int(subtask['pr_number'])}"
                sections.append(f"- PR: {str(subtask['pr_url'] or '').strip() or pr_fallback}")
        sections.extend(["", "## Suggested Chat Prompt", prompt_text, ""])
        return "\n".join(sections)

    def _build_manual_handoff_prompt_for_sensitive_output_request(self, row: Any) -> str:
        target_path = str(row["target_path"] or "").strip()
        status = str(row["status"] or "").strip()
        action = (
            "현재 로컬 파일과 새 초안의 차이를 검토하고 안전한 병합 방향을 함께 정합시다."
            if status == "merge_required"
            else "민감 산출물 초안을 검토하고 적용 여부와 필요한 수정 방향을 함께 정합시다."
        )
        return "\n".join(
            [
                f"{str(row['subtask_key'] or '').strip()} / {str(row['parent_jira_key'] or '').strip()} 관련 민감 산출물을 검토합시다.",
                f"대상 경로: {target_path}",
                f"현재 요청 상태: {status}",
                action,
                "비밀값 전체를 대화 응답에 그대로 노출하지 말고, 파일 수정은 사용자가 명시적으로 요청한 경우에만 수행하십시오.",
                "대화가 끝난 뒤 최종 적용, 현재 파일 확정, 거절 중 하나는 사람이 GUI에서 결정합니다.",
            ]
        ).strip()

    def _build_manual_handoff_context_for_sensitive_output_request(self, row: Any, prompt_text: str) -> str:
        target_path = str(row["target_path"] or "").strip()
        current_local = (self.config.repo_root / target_path).resolve()
        sections = [
            "# Sensitive Output Handoff Context",
            "",
            f"- Subtask: {str(row['subtask_key'] or '').strip() or '-'}",
            f"- Parent: {str(row['parent_jira_key'] or '').strip() or '-'}",
            f"- Status: {str(row['status'] or '').strip() or '-'}",
            f"- Target Path: {target_path or '-'}",
            f"- Draft Path: {str(row['draft_path'] or '').strip() or '-'}",
            f"- Current Local Path: {current_local}",
            "",
            "## Description",
            str(row["draft_description"] or "").strip() or "-",
            "",
            "## Request Reason",
            str(row["request_reason"] or "").strip() or "-",
            "",
            "## Safety Rules",
            "- Do not paste complete secret values into chat responses.",
            "- Only edit the draft or current local file when the user explicitly asks.",
            "- Final application or rejection remains a human GUI action.",
            "",
            "## Suggested Chat Prompt",
            prompt_text,
            "",
        ]
        return "\n".join(sections)

    def _build_manual_handoff_prompt_for_pull_request(self, row: Any) -> str:
        pr_number = int(row["pr_number"] or 0)
        pr_url = str(row["pr_url"] or "").strip()
        subtask_key = str(row["jira_key"] or "").strip()
        parent_key = str(row["parent_jira_key"] or "").strip()
        title = str(row["title"] or "").strip()
        return "\n".join(
            [
                f"{subtask_key} / {parent_key} PR #{pr_number} 검토 대화를 이어받습니다.",
                f"작업 제목: {title}",
                f"PR: {pr_url or f'#{pr_number}'}",
                "사용자가 반복해서 설명한 리뷰 의도를 먼저 정리하고, 기존 PR 브랜치에서 어떻게 반영할지 구체적으로 도와주십시오.",
                "새 Pull Request를 만들지 말고 현재 PR/worktree를 기준으로 답변하십시오.",
                "파일을 수정해야 한다면 PROJECT_DIRECTION.md, FOLDER_GUIDE.md, 현재 PR diff와 기존 리뷰 맥락을 먼저 확인한 뒤 최소 변경으로 반영하십시오.",
                "대화 후 사용자가 'AI에 다시 넘기기'를 누르면 이 대화 맥락과 최종 지시가 다음 자동 재작업 프롬프트에 포함됩니다.",
            ]
        ).strip()

    def _build_manual_handoff_context_for_pull_request(self, row: Any, prompt_text: str) -> str:
        subtask_key = str(row["jira_key"] or "").strip()
        parent_key = str(row["parent_jira_key"] or "").strip()
        pr_number = int(row["pr_number"] or 0)
        pr_url = str(row["pr_url"] or "").strip()
        latest_run = self.state.get_latest_worker_run(subtask_key)
        changed_files = self._json_load(str(latest_run["changed_files_json"] or ""), []) if latest_run is not None else []
        tests = self._json_load(str(latest_run["tests_json"] or ""), []) if latest_run is not None else []
        sections = [
            "# Pull Request Manual Handoff Context",
            "",
            f"- Subtask: {subtask_key or '-'}",
            f"- Parent: {parent_key or '-'}",
            f"- Title: {str(row['title'] or '').strip() or '-'}",
            f"- Status: {str(row['status'] or '').strip() or '-'}",
            f"- Repository: {str(row['repo'] or '').strip() or '-'}",
            f"- Base Branch: {str(row['base_branch'] or '').strip() or '-'}",
            f"- Branch: {str(row['branch_name'] or '').strip() or '-'}",
            f"- Worktree: {str(row['worktree_path'] or '').strip() or '-'}",
            f"- PR: {pr_url or f'#{pr_number}'}",
            f"- Last Error: {str(row['last_error'] or '').strip() or '-'}",
            "",
            "## Operator Goal",
            "PR 리뷰 요청에서 사람이 맥락을 바로 이어받아 에이전트와 대화하고, 필요하면 같은 PR의 재작업 큐로 다시 넘길 수 있게 하는 세션입니다.",
            "",
            "## Handling Rules",
            "- Keep all discussion and edits scoped to the existing PR branch/worktree unless the user explicitly asks for a follow-up task.",
            "- Do not create a new pull request for this handoff.",
            "- Treat the user's latest chat instruction as the source of truth when it clarifies earlier PR comments.",
            "- If code changes are requested, preserve project direction and folder guide constraints before editing.",
        ]
        pr_row = self.state.get_pull_request_for_subtask(subtask_key)
        if pr_row is not None:
            sections.extend(
                [
                    "",
                    "## Local Pull Request Record",
                    f"- Repository: {str(pr_row['repository'] or '').strip() or '-'}",
                    f"- Number: {int(pr_row['pr_number'] or 0)}",
                    f"- Title: {str(pr_row['title'] or '').strip() or '-'}",
                    f"- URL: {str(pr_row['url'] or '').strip() or '-'}",
                    f"- Status: {str(pr_row['status'] or '').strip() or '-'}",
                ]
            )
            body = str(pr_row["body"] or "").strip()
            if body:
                sections.extend(["", "### PR Body", self.orchestrator._short_text(body, 6000)])
        if latest_run is not None:
            sections.extend(
                [
                    "",
                    "## Latest Worker Run",
                    f"- Run ID: {int(latest_run['id'] or 0)}",
                    f"- Status: {str(latest_run['status'] or '').strip() or '-'}",
                    f"- Created At: {str(latest_run['created_at'] or '').strip() or '-'}",
                    f"- Updated At: {str(latest_run['updated_at'] or '').strip() or '-'}",
                    f"- Changed Files: {', '.join(str(item) for item in changed_files) if changed_files else '-'}",
                    f"- Tests: {json.dumps(tests, ensure_ascii=False) if tests else '-'}",
                ]
            )
            diff_path = str(latest_run["diff_path"] or "").strip()
            if diff_path:
                diff_text = self._read_text(Path(diff_path), limit=16000).strip()
                if diff_text:
                    sections.extend(["", "### Latest Diff Snapshot", diff_text])
            evaluator_payload = self._json_load(str(latest_run["evaluator_json"] or ""), {}) if latest_run else {}
            if evaluator_payload:
                sections.extend(["", "### Latest Evaluator Payload", self.orchestrator._short_text(json.dumps(evaluator_payload, ensure_ascii=False, indent=2), 6000)])
        try:
            feedback = self.orchestrator._collect_subtask_feedback(dict(row))
        except Exception as exc:
            feedback = {}
            sections.extend(["", "## Current PR Feedback", f"PR 피드백 수집 실패: {exc}"])
        if feedback:
            sections.extend(
                [
                    "",
                    "## Current PR Feedback",
                    f"- State: {str(feedback.get('state') or '').strip() or '-'}",
                    f"- Merged: {bool(feedback.get('merged'))}",
                    f"- URL: {str(feedback.get('url') or '').strip() or pr_url or '-'}",
                ]
            )
            items = feedback.get("items") or []
            if isinstance(items, list) and items:
                for index, item in enumerate(items[:20], start=1):
                    if not isinstance(item, dict):
                        continue
                    body = self.orchestrator._short_text(str(item.get("body") or "").strip(), 2000)
                    sections.extend(
                        [
                            "",
                            f"### Feedback Item {index}",
                            f"- Kind: {str(item.get('kind') or '').strip() or '-'}",
                            f"- Author: {str(item.get('author') or '').strip() or '-'}",
                            f"- Path: {str(item.get('path') or '').strip() or '-'}",
                            f"- Timestamp: {str(item.get('timestamp') or '').strip() or '-'}",
                            body or "-",
                        ]
                    )
            else:
                sections.append("- Items: -")
        sections.extend(["", "## Suggested Chat Prompt", prompt_text, ""])
        return "\n".join(sections)

    def _load_or_create_handoff_chat_session(self, row: Any) -> HandoffChatSession:
        handoff_id = int(row["id"])
        with self._handoff_chat_lock:
            existing = self._handoff_chat_sessions.get(handoff_id)
            if existing is not None:
                return existing
            transcript_path = self._manual_handoff_chat_transcript_path(row)
            session = HandoffChatSession(
                handoff_id=handoff_id,
                provider=self._default_handoff_chat_provider(row),
                status="inactive",
                transcript_path=str(transcript_path),
                updated_at=self._now_timestamp(),
            )
            if transcript_path.exists():
                try:
                    payload = json.loads(transcript_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    payload = {}
                session.provider = str(payload.get("provider") or session.provider).strip().lower() or session.provider
                persisted_status = str(payload.get("status") or session.status).strip().lower() or session.status
                session.status = "idle" if persisted_status == "running" else persisted_status
                session.last_error = str(payload.get("last_error") or "").strip()
                session.partial_assistant_text = str(payload.get("partial_assistant_text") or "").strip()
                session.updated_at = str(payload.get("updated_at") or session.updated_at)
                messages_payload = payload.get("messages") or []
                if isinstance(messages_payload, list):
                    session.messages = [
                        HandoffChatMessage(
                            role=str(item.get("role") or "").strip() or "assistant",
                            content=str(item.get("content") or ""),
                            created_at=str(item.get("created_at") or ""),
                        )
                        for item in messages_payload
                        if isinstance(item, dict)
                    ]
            self._handoff_chat_sessions[handoff_id] = session
            return session

    def _manual_handoff_chat_transcript_path(self, row: Any) -> Path:
        context_path = str(row["context_path"] or "").strip()
        if context_path:
            parent = Path(context_path).expanduser().resolve().parent
        else:
            parent = self.handoffs_dir / f"handoff-{int(row['id'])}"
        parent.mkdir(parents=True, exist_ok=True)
        if str(row["source_type"] or "") == "sensitive_output_request":
            return parent / f"sensitive-output-{int(row['source_id'] or 0)}-chat-session.json"
        return parent / "chat-session.json"

    def _persist_handoff_chat_session(self, session: HandoffChatSession) -> None:
        transcript_path = Path(session.transcript_path)
        transcript_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "handoff_id": session.handoff_id,
            "provider": session.provider,
            "status": session.status,
            "messages": [item.to_dict() for item in session.messages],
            "partial_assistant_text": session.partial_assistant_text,
            "last_error": session.last_error,
            "updated_at": session.updated_at,
        }
        transcript_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def _handoff_chat_payload(self, row: Any, session: HandoffChatSession) -> Dict[str, Any]:
        handoff_status = str(row["status"] or "").strip().lower()
        return {
            "handoff_id": session.handoff_id,
            "provider": session.provider or self._default_handoff_chat_provider(row),
            "recommended_provider": self._default_handoff_chat_provider(row),
            "handoff_status": handoff_status,
            "status": session.status,
            "messages": [item.to_dict() for item in session.messages],
            "partial_assistant_text": session.partial_assistant_text,
            "last_error": session.last_error,
            "updated_at": session.updated_at,
            "can_start": handoff_status == "active" and session.status in {"inactive", "idle", "error", "stopped"},
            "can_send": handoff_status == "active" and session.status in {"idle", "error", "stopped"},
            "can_stop": handoff_status == "active" and session.status == "running",
            "transcript_path": session.transcript_path,
        }

    def _default_handoff_chat_provider(self, row: Any) -> str:
        subtask_key = str(row["subtask_key"] or "").strip()
        subtask = self.state.get_subtask(subtask_key) if subtask_key else None
        if subtask is not None:
            try:
                subtask_plan = self.orchestrator._subtask_from_row(dict(subtask))
                return "codex" if str(subtask_plan.execution_mode) == "codex_imagegen" else "claude"
            except Exception:
                return "claude"
        return "claude"

    def _manual_handoff_worktree_path(self, row: Any) -> Path:
        subtask_key = str(row["subtask_key"] or "").strip()
        subtask = self.state.get_subtask(subtask_key) if subtask_key else None
        if subtask is not None:
            raw = str(subtask["worktree_path"] or "").strip()
            if raw:
                path = Path(raw).expanduser()
                if path.exists():
                    return path
        return self.config.repo_root

    def _prepare_manual_handoff_worktree(self, row: Any) -> Path:
        worktree_path = self._manual_handoff_worktree_path(row)
        subtask_key = str(row["subtask_key"] or "").strip()
        subtask = self.state.get_subtask(subtask_key) if subtask_key else None
        if subtask is None:
            return worktree_path
        base_branch = str(subtask["base_branch"] or self.config.default_base_branch).strip()
        self.orchestrator._overlay_managed_sensitive_outputs_into_worktree(
            worktree_path,
            base_branch or self.config.default_base_branch,
        )
        return worktree_path

    def _execute_manual_handoff_chat_turn(self, handoff_id: int) -> None:
        row = self.state.get_manual_handoff(handoff_id)
        if row is None:
            return
        session = self._load_or_create_handoff_chat_session(row)
        prompt = self._render_manual_handoff_chat_prompt(row, session.messages)
        provider = session.provider or self._default_handoff_chat_provider(row)
        try:
            if provider == "claude":
                assistant_text = self._run_manual_handoff_chat_turn_with_claude(row, session, prompt)
            elif provider == "codex":
                assistant_text = self._run_manual_handoff_chat_turn_with_codex(row, session, prompt)
            else:
                raise CommandError("지원하지 않는 대화 에이전트입니다.")
        except Exception as exc:
            with self._handoff_chat_lock:
                session.status = "error"
                session.last_error = str(exc)
                session.partial_assistant_text = ""
                session.process = None
                session.thread = None
                session.updated_at = self._now_timestamp()
                self._persist_handoff_chat_session(session)
            return
        with self._handoff_chat_lock:
            if assistant_text.strip():
                session.messages.append(
                    HandoffChatMessage(
                        role="assistant",
                        content=assistant_text.strip(),
                        created_at=self._now_timestamp(),
                    )
                )
            session.status = "idle"
            session.last_error = ""
            session.partial_assistant_text = ""
            session.process = None
            session.thread = None
            session.updated_at = self._now_timestamp()
            self._persist_handoff_chat_session(session)

    def _run_manual_handoff_chat_turn_with_claude(
        self,
        row: Any,
        session: HandoffChatSession,
        prompt: str,
    ) -> str:
        cwd = self._prepare_manual_handoff_worktree(row)
        command: List[str] = [
            self.config.claude_cmd,
            "--print",
            "--input-format",
            "text",
            "--output-format",
            "stream-json",
            "--include-partial-messages",
            "--verbose",
            "--permission-mode",
            self.config.claude_permission_mode,
            "--dangerously-skip-permissions",
            "--no-session-persistence",
            "--add-dir",
            str(cwd),
        ]
        if self.config.claude_model:
            command.extend(["--model", self.config.claude_model])
        command.extend(self.config.claude_extra_args)
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=build_execution_env(),
            bufsize=1,
            start_new_session=True,
        )
        with self._handoff_chat_lock:
            session.process = process
            self._persist_handoff_chat_session(session)
        assert process.stdin is not None
        process.stdin.write(prompt)
        process.stdin.close()
        partial_chunks: List[str] = []
        assistant_text = ""
        assert process.stdout is not None
        for raw_line in process.stdout:
            line = raw_line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if payload.get("type") == "stream_event":
                event = payload.get("event") or {}
                if event.get("type") == "content_block_delta":
                    delta = event.get("delta") or {}
                    text = str(delta.get("text") or "")
                    if text:
                        partial_chunks.append(text)
                        with self._handoff_chat_lock:
                            session.partial_assistant_text = "".join(partial_chunks)
                            session.updated_at = self._now_timestamp()
                            self._persist_handoff_chat_session(session)
            elif payload.get("type") == "assistant":
                message = payload.get("message") or {}
                content = message.get("content") or []
                extracted: List[str] = []
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and str(block.get("type") or "") == "text":
                            extracted.append(str(block.get("text") or ""))
                assistant_text = "".join(extracted).strip() or assistant_text
            elif payload.get("type") == "result":
                assistant_text = str(payload.get("result") or assistant_text).strip()
        stderr_text = process.stderr.read().strip() if process.stderr is not None else ""
        process.wait()
        if session.stop_requested:
            raise CommandError("대화 세션을 중단했습니다.")
        if process.returncode != 0:
            detail = stderr_text or assistant_text or "no output"
            raise CommandError(f"Claude handoff chat failed ({process.returncode}): {detail}")
        return assistant_text or "".join(partial_chunks).strip()

    def _run_manual_handoff_chat_turn_with_codex(
        self,
        row: Any,
        session: HandoffChatSession,
        prompt: str,
    ) -> str:
        cwd = self._prepare_manual_handoff_worktree(row)
        with NamedTemporaryFile(prefix="handoff-codex-", suffix=".txt", delete=False) as temp_file:
            output_path = Path(temp_file.name)
        command: List[str] = [
            self.config.codex_cmd,
            "exec",
            "-C",
            str(cwd),
            "--skip-git-repo-check",
            "--ephemeral",
            "--color",
            "never",
            "--dangerously-bypass-approvals-and-sandbox",
            "-c",
            f'service_tier="{self.config.codex_service_tier}"',
            "-o",
            str(output_path),
            "-",
        ]
        if self.config.codex_model:
            command.extend(["-m", self.config.codex_model])
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=build_execution_env(),
            bufsize=1,
            start_new_session=True,
        )
        with self._handoff_chat_lock:
            session.process = process
            session.partial_assistant_text = "Codex가 응답을 생성하고 있습니다..."
            session.updated_at = self._now_timestamp()
            self._persist_handoff_chat_session(session)
        stdout_text, stderr_text = process.communicate(prompt)
        if session.stop_requested:
            output_path.unlink(missing_ok=True)
            raise CommandError("대화 세션을 중단했습니다.")
        assistant_text = ""
        if output_path.exists():
            assistant_text = output_path.read_text(encoding="utf-8").strip()
            output_path.unlink(missing_ok=True)
        if process.returncode != 0:
            detail = "\n".join(part for part in [assistant_text, stdout_text.strip(), stderr_text.strip()] if part).strip()
            raise CommandError(f"Codex handoff chat failed ({process.returncode}): {detail or 'no output'}")
        return assistant_text

    def _render_manual_handoff_chat_prompt(self, row: Any, messages: List[HandoffChatMessage]) -> str:
        context_path = str(row["context_path"] or "").strip()
        context_text = ""
        if context_path:
            try:
                context_text = Path(context_path).read_text(encoding="utf-8").strip()
            except OSError:
                context_text = ""
        conversation_lines = []
        for message in messages:
            role = "User" if message.role == "user" else "Assistant"
            conversation_lines.append(f"{role}:\n{message.content.strip()}\n")
        sections = [
            "You are continuing a live manual handoff conversation inside the Multi AI Orchestrator admin console.",
            "Stay focused on the referenced subtask, preserve the conversation context, and help the user resolve the issue directly in the current worktree.",
            f"Subtask: {str(row['subtask_key'] or '').strip() or '-'}",
            f"Parent: {str(row['parent_jira_key'] or '').strip() or '-'}",
        ]
        if str(row["source_type"] or "") == "sensitive_output_request":
            sections.extend(
                [
                    "This session concerns a sensitive local output.",
                    "Do not reproduce complete secret values in chat. Only modify referenced files after explicit user instruction.",
                ]
            )
        if str(row["source_type"] or "") == "pull_request":
            sections.extend(
                [
                    "This session is attached to an open pull request.",
                    "Use the existing PR branch/worktree as the working context. Do not create a new PR unless the user explicitly asks.",
                    "If the user decides to hand the work back to automation, summarize the exact rework instruction so it can be queued as PR feedback.",
                ]
            )
        if context_text:
            sections.extend(["", "Manual handoff context:", context_text])
        sections.extend(["", "Conversation so far:", "\n".join(conversation_lines).strip(), "", "Respond to the latest user message."])
        return "\n".join(part for part in sections if part is not None).strip()

    def _shutdown_manual_handoff_chat(self, handoff_id: int) -> None:
        row = self.state.get_manual_handoff(handoff_id)
        if row is None:
            return
        session = self._load_or_create_handoff_chat_session(row)
        with self._handoff_chat_lock:
            session.stop_requested = True
            process = session.process
        if process is not None and process.poll() is None:
            self._terminate_live_process(process)
        with self._handoff_chat_lock:
            session.process = None
            session.thread = None
            if session.status == "running":
                session.status = "stopped"
            session.partial_assistant_text = ""
            session.updated_at = self._now_timestamp()
            self._persist_handoff_chat_session(session)

    def _terminate_live_process(self, process: subprocess.Popen[str]) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except Exception:
            try:
                process.terminate()
            except Exception:
                return

    def _now_timestamp(self) -> str:
        return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")

    def _task_overlap_alert_view(self, row: Any) -> TaskOverlapAlertView:
        details = self._json_load(str(row["details_json"] or ""), {})
        return TaskOverlapAlertView(
            alert_id=int(row["id"]),
            subtask_key=str(row["subtask_key"]),
            conflicting_subtask_key=str(row["conflicting_subtask_key"]),
            severity=str(row["severity"] or ""),
            status=str(row["status"] or ""),
            reason=str(row["reason"] or ""),
            package_root=str(details.get("package_root") or ""),
            conflicting_package_root=str(details.get("conflicting_package_root") or ""),
            shared_targets=list(details.get("shared_targets") or []),
            ui_surfaces=list(details.get("ui_surfaces") or []),
            recommended_action=str(details.get("recommended_action") or ""),
            created_at=str(row["created_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
            approved_at=str(row["approved_at"] or ""),
            resolved_at=str(row["resolved_at"] or ""),
        )

    def _display_subtask_status(self, row: Any) -> str:
        if self.orchestrator._row_is_blocked(dict(row)):
            return "Blocked"
        return str(row["status"])

    def _safe_repo_relative_path(self, raw_path: str) -> Path:
        candidate = Path(str(raw_path or "").strip())
        if not str(candidate).strip():
            raise CommandError("대상 파일 경로가 비어 있습니다.")
        if candidate.is_absolute():
            raise CommandError("민감 초안 대상 경로는 저장소 기준 상대 경로여야 합니다.")
        if ".." in candidate.parts:
            raise CommandError("민감 초안 대상 경로에 상위 디렉터리 참조를 사용할 수 없습니다.")
        resolved = (self.config.repo_root / candidate).resolve()
        try:
            resolved.relative_to(self.config.repo_root.resolve())
        except ValueError as exc:
            raise CommandError("민감 초안 대상 경로가 저장소 밖을 가리킬 수 없습니다.") from exc
        return candidate

    def _resume_subtask_after_sensitive_output_approval(self, subtask_key: str) -> None:
        pending = self.state.list_sensitive_output_requests_for_subtask(subtask_key, status="pending", limit=10)
        merge_required = self.state.list_sensitive_output_requests_for_subtask(subtask_key, status="merge_required", limit=10)
        if pending or merge_required:
            return
        row = self.state.get_subtask(subtask_key)
        if row is None:
            return
        last_error = str(row["last_error"] or "")
        if (
            "민감 산출물 승인" not in last_error
            and "민감 초안 승인" not in last_error
            and "민감 산출물 초안" not in last_error
        ):
            return
        if str(row["status"]) == self.config.jira_subtask_pr_opened_status:
            return
        self.state.update_subtask_status(subtask_key, self.config.jira_subtask_queued_status, last_error="")
        try:
            self.orchestrator.jira.transition_issue(subtask_key, self.config.jira_subtask_queued_status)
            self.orchestrator.jira.add_comment(subtask_key, "민감 산출물 초안 승인이 완료되어 작업을 다시 대기열로 복귀했습니다.")
        except Exception:
            pass

    def _file_sha256(self, path: Path) -> str:
        try:
            if not path.exists() or not path.is_file():
                return ""
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            return ""

    def _diagram_node_id(self, prefix: str, raw: str) -> str:
        normalized = "".join(ch.lower() if ch.isalnum() else "_" for ch in raw)
        return f"{prefix}_{normalized}"

    def _diagram_label(self, text: str) -> str:
        return text.replace('"', "'")

    def _diagram_status_class(self, status: str) -> str:
        normalized = status.strip().lower()
        if normalized == "end":
            return "status_end"
        if normalized == "review":
            return "status_review"
        if normalized == "plan":
            return "status_plan"
        if normalized == "wait":
            return "status_wait"
        if normalized == "blocked":
            return "status_blocked"
        return "status_running"

    def _truncate(self, text: str, limit: int) -> str:
        cleaned = " ".join(str(text or "").split())
        if len(cleaned) <= limit:
            return cleaned
        return cleaned[: limit - 1].rstrip() + "…"

    def _worker_run_detail(self, row: Optional[Any]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        payload = dict(row)
        payload["changed_files"] = self._json_load(str(row["changed_files_json"] or ""), [])
        payload["tests"] = self._json_load(str(row["tests_json"] or ""), [])
        payload["evaluator"] = self._json_load(str(row["evaluator_json"] or ""), {})
        payload["stdout_preview"] = self._read_text(Path(str(row["stdout_path"] or "")), limit=12000)
        payload["stderr_preview"] = self._read_text(Path(str(row["stderr_path"] or "")), limit=12000)
        payload["diff_preview"] = self._read_text(Path(str(row["diff_path"] or "")), limit=16000)
        return payload

    def _list_artifacts(self, root: Optional[Path]) -> List[Dict[str, Any]]:
        if root is None or not root.exists():
            return []
        items: List[Dict[str, Any]] = []
        for path in sorted(root.rglob("*")):
            if path.is_dir():
                continue
            items.append(
                {
                    "name": path.name,
                    "path": str(path),
                    "relative_path": str(path.relative_to(root)),
                    "size": path.stat().st_size,
                    "is_image": path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif"},
                    "is_json": path.suffix.lower() == ".json",
                    "is_text": path.suffix.lower() in {".txt", ".log", ".md", ".json", ".diff"},
                }
            )
        return items

    def _parse_summary(self, stdout_path: Path) -> Optional[Dict[str, Any]]:
        if not stdout_path.exists():
            return None
        text = stdout_path.read_text(encoding="utf-8", errors="replace").strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None

    def _sort_timestamp_desc(self, value: str) -> datetime:
        parsed = self._parse_timestamp(value)
        if parsed is not None:
            return parsed
        return datetime.min.replace(tzinfo=timezone.utc)

    def _is_dependency_gate_failure(self, message: str) -> bool:
        return message.strip().startswith("Dependency gate failed:")

    def _json_load(self, text: str, default: Any) -> Any:
        if not text:
            return default
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return default

    def _read_json_file(self, path: str) -> Dict[str, Any]:
        if not path:
            return {}
        file_path = Path(path)
        if not file_path.exists() or not file_path.is_file():
            return {}
        try:
            payload = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def _read_text(self, path: Path, limit: int = 8000) -> str:
        if not str(path):
            return ""
        if not path.exists() or not path.is_file():
            return ""
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        if len(text) <= limit:
            return text
        return text[:limit] + "\n\n...[truncated]..."

    def _normalize_override_value(self, key: str, value: Any) -> Any:
        if key in {"PLANNER_ENABLED", "WORKER_ENABLED"}:
            if isinstance(value, bool):
                return value
            return str(value).strip().lower() in {"1", "true", "yes", "on"}
        if key == "MAX_SUBTASKS_PER_RUN":
            return max(0, int(value))
        if key in {
            "AI_CAPACITY_RETRY_HOURS",
            "STALE_RUNNING_RECOVERY_MINUTES",
            "CODEX_EXEC_TIMEOUT_SECONDS",
            "CODEX_IMAGE_EXEC_TIMEOUT_SECONDS",
            "OFFICE_SECRETARY_TIMEOUT_SECONDS",
            "OFFICE_SECRETARY_MANAGER_TIMEOUT_SECONDS",
            "GEMINI_CLI_TIMEOUT_SECONDS",
            "GEMINI_PR_REVIEW_TIMEOUT_SECONDS",
        }:
            parsed = int(value)
            if key in {"OFFICE_SECRETARY_TIMEOUT_SECONDS", "OFFICE_SECRETARY_MANAGER_TIMEOUT_SECONDS"}:
                return max(30, parsed)
            return parsed
        if key == DISPLAY_TIMEZONE_OVERRIDE_KEY:
            candidate = str(value).strip() or DEFAULT_DISPLAY_TIMEZONE
            try:
                ZoneInfo(candidate)
            except ZoneInfoNotFoundError as exc:
                raise ValueError(f"알 수 없는 시간대입니다: {candidate}") from exc
            return candidate
        if key == "CLAUDE_EXTRA_ARGS":
            return self._normalize_claude_extra_args(value)
        if key == "WORKER_PROVIDER_PRIORITY":
            providers = []
            for raw_provider in str(value).split(","):
                provider = raw_provider.strip().lower()
                if not provider:
                    continue
                if provider not in {"claude", "codex", "gemini"}:
                    raise ValueError(f"지원하지 않는 worker provider입니다: {provider}")
                if provider not in providers:
                    providers.append(provider)
            if not providers:
                raise ValueError("WORKER_PROVIDER_PRIORITY에는 최소 한 개의 provider가 필요합니다.")
            return ",".join(providers)
        if key == "CODEX_SERVICE_TIER":
            tier = str(value).strip().lower()
            if tier in {"", "default"}:
                return "fast"
            if tier not in {"fast", "flex"}:
                raise ValueError("CODEX_SERVICE_TIER는 fast 또는 flex만 사용할 수 있습니다.")
            return tier
        if key == "OFFICE_SECRETARY_AUTONOMY":
            autonomy = str(value).strip().lower()
            if autonomy not in {"proposal", "draft", "auto_apply"}:
                raise ValueError("OFFICE_SECRETARY_AUTONOMY는 proposal, draft, auto_apply 중 하나여야 합니다.")
            return autonomy
        if key == "OFFICE_SECRETARY_PROFILE":
            profile = str(value).strip().lower()
            if profile not in {"fast", "balanced", "advanced", "custom"}:
                raise ValueError("OFFICE_SECRETARY_PROFILE은 fast, balanced, advanced, custom 중 하나여야 합니다.")
            return profile
        if key == "OFFICE_SECRETARY_REASONING_EFFORT":
            effort = str(value).strip().lower()
            if effort not in {"minimal", "low", "medium", "high", "xhigh"}:
                raise ValueError("OFFICE_SECRETARY_REASONING_EFFORT는 minimal, low, medium, high, xhigh 중 하나여야 합니다.")
            return effort
        return str(value)

    def _config_attr_for_override(self, key: str) -> str:
        mapping = {
            "PLANNER_ENABLED": "planner_enabled",
            "WORKER_ENABLED": "worker_enabled",
            "MAX_SUBTASKS_PER_RUN": "max_subtasks_per_run",
            "WORKER_PROVIDER_PRIORITY": "worker_provider_priority",
            "CLAUDE_MODEL": "claude_model",
            "CLAUDE_EXTRA_ARGS": "claude_extra_args",
            "CODEX_SERVICE_TIER": "codex_service_tier",
            "AI_CAPACITY_RETRY_HOURS": "ai_capacity_retry_hours",
            "STALE_RUNNING_RECOVERY_MINUTES": "stale_running_recovery_minutes",
            "OFFICE_SECRETARY_AUTONOMY": "office_secretary_autonomy",
            "OFFICE_SECRETARY_PROFILE": "office_secretary_profile",
            "OFFICE_SECRETARY_MODEL": "office_secretary_model",
            "OFFICE_SECRETARY_REASONING_EFFORT": "office_secretary_reasoning_effort",
            "OFFICE_SECRETARY_TIMEOUT_SECONDS": "office_secretary_timeout_seconds",
            "OFFICE_SECRETARY_MANAGER_TIMEOUT_SECONDS": "office_secretary_manager_timeout_seconds",
            "CODEX_EXEC_TIMEOUT_SECONDS": "codex_exec_timeout_seconds",
            "CODEX_IMAGE_EXEC_TIMEOUT_SECONDS": "codex_image_exec_timeout_seconds",
            "GEMINI_CLI_TIMEOUT_SECONDS": "gemini_cli_timeout_seconds",
            "GEMINI_PR_REVIEW_TIMEOUT_SECONDS": "gemini_pr_review_timeout_seconds",
            "JIRA_PARENT_JQL": "jira_parent_jql",
        }
        return mapping[key]

    def _normalize_claude_extra_args(self, value: Any) -> str:
        text = str(value).strip()
        effort = self._claude_effort_from_extra_args(text)
        if effort:
            return f"--effort,{effort}"
        return text

    def _claude_effort_from_extra_args(self, value: str) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        parts = [item.strip() for item in text.split(",") if item.strip()]
        allowed = {item[0] for item in CLAUDE_EFFORT_OPTIONS}
        for index, part in enumerate(parts):
            if part == "--effort" and index + 1 < len(parts):
                candidate = parts[index + 1].strip()
                return candidate if candidate in allowed else ""
            if part.startswith("--effort="):
                candidate = part.split("=", 1)[1].strip()
                return candidate if candidate in allowed else ""
        return ""

    def _runtime_args_tuple(self, value: Any) -> tuple[str, ...]:
        return tuple(item.strip() for item in str(value or "").split(",") if item.strip())

    def _apply_runtime_overrides_to_current_config(self, updated: Dict[str, Any], touched_keys: set[str]) -> None:
        for key in touched_keys:
            if key == DISPLAY_TIMEZONE_OVERRIDE_KEY:
                continue
            attr = self._config_attr_for_override(key)
            if key not in updated:
                if key == "CLAUDE_MODEL":
                    setattr(self.config, attr, "")
                elif key == "CLAUDE_EXTRA_ARGS":
                    setattr(self.config, attr, ())
                elif key == "OFFICE_SECRETARY_MODEL":
                    setattr(self.config, attr, "")
                elif key == "OFFICE_SECRETARY_PROFILE":
                    setattr(self.config, attr, "advanced")
                elif key == "OFFICE_SECRETARY_REASONING_EFFORT":
                    setattr(self.config, attr, "high")
                elif key == "OFFICE_SECRETARY_TIMEOUT_SECONDS":
                    setattr(self.config, attr, 240)
                elif key == "OFFICE_SECRETARY_MANAGER_TIMEOUT_SECONDS":
                    setattr(self.config, attr, 420)
                continue
            value = updated[key]
            if key in {"CLAUDE_EXTRA_ARGS", "WORKER_PROVIDER_PRIORITY"}:
                setattr(self.config, attr, self._runtime_args_tuple(value))
            elif key in {
                "MAX_SUBTASKS_PER_RUN",
                "AI_CAPACITY_RETRY_HOURS",
                "STALE_RUNNING_RECOVERY_MINUTES",
                "CODEX_EXEC_TIMEOUT_SECONDS",
                "CODEX_IMAGE_EXEC_TIMEOUT_SECONDS",
                "OFFICE_SECRETARY_TIMEOUT_SECONDS",
                "OFFICE_SECRETARY_MANAGER_TIMEOUT_SECONDS",
                "GEMINI_CLI_TIMEOUT_SECONDS",
                "GEMINI_PR_REVIEW_TIMEOUT_SECONDS",
            }:
                setattr(self.config, attr, int(value))
            else:
                setattr(self.config, attr, value)

    def _mask_secret(self, value: str) -> str:
        if not value:
            return ""
        if len(value) <= 8:
            return "*" * len(value)
        return value[:4] + "…" + value[-4:]

    def _read_event_entries(self, path: Path, limit: int = 200) -> List[EventTimelineEntry]:
        return [
            EventTimelineEntry(**item.to_dict())
            for item in read_event_log(path, limit=limit)
        ]

    def _timeline_entries_for_run(self, run: RunHistoryEntry, limit: int = 200) -> List[EventTimelineEntry]:
        if not run.event_log_path:
            return []
        return self._read_event_entries(Path(run.event_log_path), limit=limit)

    def _timeline_entries_for_parent(self, parent_key: str, limit: int = 120) -> List[EventTimelineEntry]:
        return [
            EventTimelineEntry(**item.to_dict())
            for item in collect_event_logs(self._event_log_paths(), limit=limit, parent_key=parent_key)
        ]

    def _timeline_entries_for_subtask(self, subtask_key: str, limit: int = 120) -> List[EventTimelineEntry]:
        return [
            EventTimelineEntry(**item.to_dict())
            for item in collect_event_logs(self._event_log_paths(), limit=limit, subtask_key=subtask_key)
        ]

    def _event_log_paths(self) -> List[Path]:
        return sorted(self.event_logs_dir.glob("run-*.jsonl"))

    def _pid_alive(self, pid: int) -> bool:
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True

    def _log_action(
        self,
        action: str,
        target_type: str,
        target_key: str,
        status: str,
        actor: str,
        details: Dict[str, Any],
    ) -> None:
        self.state.save_operator_action(action, target_type, target_key, status, actor, details)

    def safe_file_path(self, raw_path: str) -> Optional[Path]:
        candidate = Path(raw_path).expanduser()
        if not candidate.exists() or not candidate.is_file():
            return None
        roots = [
            self.config.repo_root.resolve(),
            self.config.runtime_dir.resolve(),
            self.config.artifact_dir.resolve(),
            self.config.worktree_root.resolve(),
        ]
        resolved = candidate.resolve()
        for root in roots:
            try:
                resolved.relative_to(root)
                return resolved
            except ValueError:
                continue
        return None

    def safe_text_file_preview(self, raw_path: str, mask: str = "") -> Optional[Dict[str, Any]]:
        safe = self.safe_file_path(raw_path)
        if safe is None:
            return None
        try:
            content = safe.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return None
        applied_mask = ""
        if mask == "env":
            content = self._mask_env_preview(content)
            applied_mask = "env"
        return {
            "path": str(safe),
            "content": content,
            "mask": applied_mask,
            "html_content": html.escape(content),
        }

    def _mask_env_preview(self, content: str) -> str:
        masked_lines: List[str] = []
        line_pattern = re.compile(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)(\s*=\s*)(.*)$")
        for line in content.splitlines():
            match = line_pattern.match(line)
            if match is None:
                masked_lines.append(line)
                continue
            prefix, key, separator, value = match.groups()
            if self._env_preview_value_is_sensitive(key):
                if value.strip():
                    masked_lines.append(f"{prefix}{key}{separator}********")
                else:
                    masked_lines.append(line)
            else:
                masked_lines.append(line)
        if content.endswith("\n"):
            return "\n".join(masked_lines) + "\n"
        return "\n".join(masked_lines)

    def _env_preview_value_is_sensitive(self, key: str) -> bool:
        upper = key.upper()
        if upper.startswith("NEXT_PUBLIC_"):
            return False
        if any(token in upper for token in ("URL", "HOST", "MODEL", "PORT")):
            return False
        return True
