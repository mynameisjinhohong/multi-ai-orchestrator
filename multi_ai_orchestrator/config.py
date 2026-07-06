"""Configuration loading for the orchestrator."""

from __future__ import annotations

import os
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .exceptions import ConfigurationError
from .task_profiles import DEFAULT_PROJECT_ADAPTER, normalize_project_adapter


def _parse_bool(value: str, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _split_csv(value: str) -> Tuple[str, ...]:
    if not value:
        return ()
    return tuple(item.strip() for item in value.split(",") if item.strip())


def _normalize_codex_service_tier(value: object) -> str:
    candidate = str(value or "").strip().lower()
    if candidate in {"fast", "flex"}:
        return candidate
    return "fast"


def _normalize_office_secretary_autonomy(value: object) -> str:
    candidate = str(value or "").strip().lower()
    if candidate in {"proposal", "draft", "auto_apply"}:
        return candidate
    return "draft"


def _normalize_office_secretary_profile(value: object) -> str:
    candidate = str(value or "").strip().lower()
    if candidate in {"fast", "balanced", "advanced", "custom"}:
        return candidate
    return "advanced"


def _normalize_office_secretary_reasoning_effort(value: object) -> str:
    candidate = str(value or "").strip().lower()
    if candidate in {"minimal", "low", "medium", "high", "xhigh"}:
        return candidate
    return "high"


def _strip_wrapping_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _looks_like_placeholder(value: str, placeholders: Tuple[str, ...]) -> bool:
    normalized = value.strip().lower()
    return normalized in {item.strip().lower() for item in placeholders}


def _load_dotenv(path: Path) -> None:
    if not path.exists() or not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        os.environ.setdefault(key, _strip_wrapping_quotes(value.strip()))


def _load_runtime_overrides(path: Path) -> Dict[str, Any]:
    if not path.exists() or not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return payload


def _env_value(overrides: Dict[str, Any], key: str, default: Any = "") -> Any:
    if key in overrides:
        return overrides[key]
    return os.getenv(key, default)


@dataclass
class AppConfig:
    app_root: Path
    runtime_dir: Path
    runtime_override_path: Path
    provider_registry_path: Path
    office_provider_mode: str
    state_db_path: Path
    artifact_dir: Path
    event_log_dir: Path
    lock_dir: Path
    reference_workspace_root: Path
    repo_root_explicit: bool
    repo_root: Path
    worktree_root: Path
    project_adapter: str
    jira_base_url: str
    jira_api_base_url: str
    jira_cloud_id: str
    jira_user_email: str
    jira_api_token: str
    jira_parent_jql: str
    jira_subtask_issue_type: str
    jira_generated_issue_type: str
    jira_subtask_queued_status: str
    jira_parent_planned_status: str
    jira_parent_in_execution_status: str
    jira_parent_review_status: str
    jira_parent_done_status: str
    jira_parent_wait_status: str
    jira_subtask_running_status: str
    jira_subtask_pr_opened_status: str
    jira_subtask_blocked_status: str
    jira_subtask_wait_status: str
    jira_subtask_done_status: str
    github_repository: str
    github_api_base: str
    github_token: str
    gemini_api_key: str
    gemini_model: str
    gemini_api_base: str
    gemini_cli_timeout_seconds: int
    gemini_pr_review_timeout_seconds: int
    slack_webhook_url: str
    codex_cmd: str
    codex_model: str
    codex_review_model: str
    codex_service_tier: str
    codex_home: Path
    codex_exec_timeout_seconds: int
    codex_image_exec_timeout_seconds: int
    claude_cmd: str
    claude_model: str
    claude_permission_mode: str
    claude_extra_args: Tuple[str, ...]
    worker_provider_priority: Tuple[str, ...]
    allow_shell_test_commands: bool
    default_base_branch: str
    push_remote: str
    max_parent_results: int
    max_subtasks_per_run: int
    http_retry_attempts: int
    http_retry_backoff_seconds: float
    ai_capacity_retry_hours: int
    stale_running_recovery_minutes: int
    office_secretary_autonomy: str
    office_secretary_profile: str
    office_secretary_model: str
    office_secretary_reasoning_effort: str
    office_secretary_timeout_seconds: int
    office_secretary_manager_timeout_seconds: int
    planner_enabled: bool
    worker_enabled: bool

    @classmethod
    def from_env(cls) -> "AppConfig":
        app_root = Path(__file__).resolve().parents[1]
        seen = set()
        for candidate in (app_root / ".env", Path.cwd() / ".env"):
            resolved = candidate.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            _load_dotenv(resolved)
        runtime_dir = Path(os.getenv("RUNTIME_DIR", app_root / "var"))
        runtime_override_path = Path(os.getenv("RUNTIME_OVERRIDE_PATH", runtime_dir / "runtime_overrides.json"))
        overrides = _load_runtime_overrides(runtime_override_path)
        repo_root_env = os.getenv("REPO_ROOT")
        repo_root_value = _env_value(overrides, "REPO_ROOT", repo_root_env or "")
        repo_root = Path(repo_root_value).expanduser() if str(repo_root_value).strip() else app_root
        worktree_root = Path(_env_value(overrides, "WORKTREE_ROOT", runtime_dir / "worktrees"))
        return cls(
            app_root=app_root,
            runtime_dir=runtime_dir,
            runtime_override_path=runtime_override_path,
            provider_registry_path=Path(_env_value(overrides, "PROVIDER_REGISTRY_PATH", runtime_dir / "providers.json")),
            office_provider_mode=str(_env_value(overrides, "OFFICE_PROVIDER_MODE", "auto")).strip().lower() or "auto",
            state_db_path=Path(_env_value(overrides, "STATE_DB_PATH", runtime_dir / "orchestrator.db")),
            artifact_dir=Path(_env_value(overrides, "ARTIFACT_DIR", runtime_dir / "artifacts")),
            event_log_dir=Path(_env_value(overrides, "EVENT_LOG_DIR", runtime_dir / "logs")),
            lock_dir=Path(_env_value(overrides, "LOCK_DIR", runtime_dir / "locks")),
            reference_workspace_root=Path(
                _env_value(overrides, "REFERENCE_WORKSPACE_ROOT", runtime_dir / "reference-workspaces")
            ),
            repo_root_explicit=bool(str(repo_root_value).strip()),
            repo_root=repo_root,
            worktree_root=worktree_root,
            project_adapter=normalize_project_adapter(_env_value(overrides, "PROJECT_ADAPTER", DEFAULT_PROJECT_ADAPTER)),
            jira_base_url=str(_env_value(overrides, "JIRA_BASE_URL", "")).rstrip("/"),
            jira_api_base_url=str(_env_value(overrides, "JIRA_API_BASE_URL", "")).rstrip("/"),
            jira_cloud_id=str(_env_value(overrides, "JIRA_CLOUD_ID", "")).strip(),
            jira_user_email=str(_env_value(overrides, "JIRA_USER_EMAIL", "")),
            jira_api_token=str(_env_value(overrides, "JIRA_API_TOKEN", "")),
            jira_parent_jql=str(
                _env_value(overrides, "JIRA_PARENT_JQL", 'status = "Ready for Planning" AND labels = codex-ready')
            ),
            jira_subtask_issue_type=str(_env_value(overrides, "JIRA_SUBTASK_ISSUE_TYPE", "Sub-task")),
            jira_generated_issue_type=str(_env_value(overrides, "JIRA_GENERATED_ISSUE_TYPE", "작업")),
            jira_subtask_queued_status=str(_env_value(overrides, "JIRA_SUBTASK_QUEUED_STATUS", "Queued")),
            jira_parent_planned_status=str(_env_value(overrides, "JIRA_PARENT_PLANNED_STATUS", "Planned")),
            jira_parent_in_execution_status=str(_env_value(overrides, "JIRA_PARENT_IN_EXECUTION_STATUS", "In Execution")),
            jira_parent_review_status=str(_env_value(overrides, "JIRA_PARENT_REVIEW_STATUS", "Ready for Human Review")),
            jira_parent_done_status=str(_env_value(overrides, "JIRA_PARENT_DONE_STATUS", "End")),
            jira_parent_wait_status=str(_env_value(overrides, "JIRA_PARENT_WAIT_STATUS", "Wait")),
            jira_subtask_running_status=str(_env_value(overrides, "JIRA_SUBTASK_RUNNING_STATUS", "Running")),
            jira_subtask_pr_opened_status=str(_env_value(overrides, "JIRA_SUBTASK_PR_OPENED_STATUS", "PR Opened")),
            jira_subtask_blocked_status=str(_env_value(overrides, "JIRA_SUBTASK_BLOCKED_STATUS", "Blocked")),
            jira_subtask_wait_status=str(_env_value(overrides, "JIRA_SUBTASK_WAIT_STATUS", "Wait")),
            jira_subtask_done_status=str(_env_value(overrides, "JIRA_SUBTASK_DONE_STATUS", "End")),
            github_repository=str(_env_value(overrides, "GITHUB_REPOSITORY", "")),
            github_api_base=str(_env_value(overrides, "GITHUB_API_BASE", "https://api.github.com")).rstrip("/"),
            github_token=str(_env_value(overrides, "GITHUB_TOKEN", "")),
            gemini_api_key=str(_env_value(overrides, "GEMINI_API_KEY", "")),
            gemini_model=str(_env_value(overrides, "GEMINI_MODEL", "gemini-2.5-flash")),
            gemini_api_base=str(
                _env_value(overrides, "GEMINI_API_BASE", "https://generativelanguage.googleapis.com/v1beta")
            ).rstrip("/"),
            gemini_cli_timeout_seconds=int(_env_value(overrides, "GEMINI_CLI_TIMEOUT_SECONDS", "180")),
            gemini_pr_review_timeout_seconds=int(_env_value(overrides, "GEMINI_PR_REVIEW_TIMEOUT_SECONDS", "120")),
            slack_webhook_url=str(_env_value(overrides, "SLACK_WEBHOOK_URL", "")),
            codex_cmd=str(_env_value(overrides, "CODEX_CMD", "codex")),
            codex_model=str(_env_value(overrides, "CODEX_MODEL", "")),
            codex_review_model=str(_env_value(overrides, "CODEX_REVIEW_MODEL", "gpt-5.4-mini")),
            codex_service_tier=_normalize_codex_service_tier(_env_value(overrides, "CODEX_SERVICE_TIER", "fast")),
            codex_home=Path(_env_value(overrides, "CODEX_HOME", Path.home() / ".codex")).expanduser(),
            codex_exec_timeout_seconds=int(_env_value(overrides, "CODEX_EXEC_TIMEOUT_SECONDS", "300")),
            codex_image_exec_timeout_seconds=int(_env_value(overrides, "CODEX_IMAGE_EXEC_TIMEOUT_SECONDS", "300")),
            claude_cmd=str(_env_value(overrides, "CLAUDE_CMD", "claude")),
            claude_model=str(_env_value(overrides, "CLAUDE_MODEL", "")),
            claude_permission_mode=str(_env_value(overrides, "CLAUDE_PERMISSION_MODE", "bypassPermissions")),
            claude_extra_args=_split_csv(str(_env_value(overrides, "CLAUDE_EXTRA_ARGS", ""))),
            worker_provider_priority=_split_csv(
                str(_env_value(overrides, "WORKER_PROVIDER_PRIORITY", "claude,codex,gemini"))
            ),
            allow_shell_test_commands=_parse_bool(_env_value(overrides, "ALLOW_SHELL_TEST_COMMANDS", None), False),
            default_base_branch=str(_env_value(overrides, "DEFAULT_BASE_BRANCH", "main")),
            push_remote=str(_env_value(overrides, "PUSH_REMOTE", "origin")),
            max_parent_results=int(_env_value(overrides, "MAX_PARENT_RESULTS", "10")),
            max_subtasks_per_run=int(_env_value(overrides, "MAX_SUBTASKS_PER_RUN", "1")),
            http_retry_attempts=int(_env_value(overrides, "HTTP_RETRY_ATTEMPTS", "3")),
            http_retry_backoff_seconds=float(_env_value(overrides, "HTTP_RETRY_BACKOFF_SECONDS", "2")),
            ai_capacity_retry_hours=int(_env_value(overrides, "AI_CAPACITY_RETRY_HOURS", "24")),
            stale_running_recovery_minutes=int(_env_value(overrides, "STALE_RUNNING_RECOVERY_MINUTES", "30")),
            office_secretary_autonomy=_normalize_office_secretary_autonomy(
                _env_value(overrides, "OFFICE_SECRETARY_AUTONOMY", "draft")
            ),
            office_secretary_profile=_normalize_office_secretary_profile(
                _env_value(overrides, "OFFICE_SECRETARY_PROFILE", "advanced")
            ),
            office_secretary_model=str(_env_value(overrides, "OFFICE_SECRETARY_MODEL", "")).strip(),
            office_secretary_reasoning_effort=_normalize_office_secretary_reasoning_effort(
                _env_value(overrides, "OFFICE_SECRETARY_REASONING_EFFORT", "high")
            ),
            office_secretary_timeout_seconds=int(_env_value(overrides, "OFFICE_SECRETARY_TIMEOUT_SECONDS", "240")),
            office_secretary_manager_timeout_seconds=int(
                _env_value(overrides, "OFFICE_SECRETARY_MANAGER_TIMEOUT_SECONDS", "420")
            ),
            planner_enabled=_parse_bool(_env_value(overrides, "PLANNER_ENABLED", None), True),
            worker_enabled=_parse_bool(_env_value(overrides, "WORKER_ENABLED", None), True),
        )

    def office_secretary_effective_model(self) -> str:
        if self.office_secretary_model.strip():
            return self.office_secretary_model.strip()
        if self.office_secretary_profile == "fast":
            return self.codex_review_model.strip() or self.codex_model.strip()
        return self.codex_model.strip()

    def office_secretary_effective_reasoning_effort(self) -> str:
        if self.office_secretary_profile == "fast":
            return "low"
        if self.office_secretary_profile == "balanced":
            return "medium"
        if self.office_secretary_profile == "advanced":
            return "high"
        return self.office_secretary_reasoning_effort

    def office_secretary_effective_timeout_seconds(self, manager: bool = False) -> int:
        profile_defaults = {
            "fast": (90, 180),
            "balanced": (180, 300),
            "advanced": (240, 420),
        }
        if self.office_secretary_profile in profile_defaults:
            answer_timeout, manager_timeout = profile_defaults[self.office_secretary_profile]
            return manager_timeout if manager else answer_timeout
        raw_value = self.office_secretary_manager_timeout_seconds if manager else self.office_secretary_timeout_seconds
        return max(30, int(raw_value))

    def ensure_directories(self) -> None:
        for path in (
            self.runtime_dir,
            self.artifact_dir,
            self.event_log_dir,
            self.lock_dir,
            self.reference_workspace_root,
            self.worktree_root,
            self.runtime_override_path.parent,
            self.provider_registry_path.parent,
        ):
            path.mkdir(parents=True, exist_ok=True)

    @property
    def jira_rest_base_url(self) -> str:
        if self.jira_api_base_url:
            return self.jira_api_base_url
        if self.jira_cloud_id:
            return f"https://api.atlassian.com/ex/jira/{self.jira_cloud_id}"
        return self.jira_base_url

    @property
    def gemini_configured(self) -> bool:
        return bool(self.gemini_api_key and not _looks_like_placeholder(self.gemini_api_key, ("replace-me",)))

    @property
    def slack_configured(self) -> bool:
        if not self.slack_webhook_url:
            return False
        if _looks_like_placeholder(
            self.slack_webhook_url,
            (
                "https://hooks.slack.com/services/XXX/YYY/ZZZ",
                "https://hooks.slack-gov.com/services/XXX/YYY/ZZZ",
            ),
        ):
            return False
        return self.slack_webhook_url.startswith("https://hooks.slack.com/services/") or self.slack_webhook_url.startswith(
            "https://hooks.slack-gov.com/services/"
        )

    def validate(self, command_name: str) -> List[str]:
        missing: List[str] = []
        if command_name in {"run-once", "doctor"} and not self.github_repository:
            missing.append("GITHUB_REPOSITORY")
        if command_name in {"run-once", "doctor"} and not self.repo_root.exists():
            missing.append(f"REPO_ROOT path does not exist: {self.repo_root}")
        if command_name in {"run-once", "check-jira"}:
            required = {
                "JIRA_USER_EMAIL": self.jira_user_email,
                "JIRA_API_TOKEN": self.jira_api_token,
            }
            for key, value in required.items():
                if not value:
                    missing.append(key)
            if not self.jira_rest_base_url:
                missing.append("JIRA_BASE_URL or JIRA_CLOUD_ID or JIRA_API_BASE_URL")
        if command_name == "check-slack" and not self.slack_configured:
            missing.append("SLACK_WEBHOOK_URL")
        if command_name == "run-once":
            required = {
                "GITHUB_REPOSITORY": self.github_repository,
            }
            for key, value in required.items():
                if not value:
                    missing.append(key)
            if not self.repo_root_explicit:
                missing.append("REPO_ROOT")
            if self.planner_enabled and not self.codex_cmd:
                missing.append("CODEX_CMD")
            if self.planner_enabled and not self.gemini_configured:
                missing.append("GEMINI_API_KEY")
            if self.worker_enabled and not self.claude_cmd:
                missing.append("CLAUDE_CMD")
        return missing

    def assert_valid(self, command_name: str) -> None:
        missing = self.validate(command_name)
        if missing:
            raise ConfigurationError("Missing required configuration: " + ", ".join(missing))
