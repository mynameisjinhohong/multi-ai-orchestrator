"""DTOs used by the admin GUI."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class AIProbeResult:
    provider: str
    command_label: str
    output: str
    checked_at: str
    status: str
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class AIOverviewEntry:
    key: str
    name: str
    registered: bool
    current_status: str
    model_label: str
    token_status: str
    notes: str = ""
    roles: List[str] = field(default_factory=list)
    cooldown_until: str = ""
    usage_link_url: str = ""
    usage_link_label: str = ""
    latest_probe: Optional[AIProbeResult] = None

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        if self.latest_probe is not None:
            payload["latest_probe"] = self.latest_probe.to_dict()
        return payload


@dataclass
class RunHistoryEntry:
    run_id: int
    command: str
    status: str
    pid: int
    started_at: str
    finished_at: str
    summary: Dict[str, Any] = field(default_factory=dict)
    stdout_path: str = ""
    stderr_path: str = ""
    event_log_path: str = ""
    error: str = ""
    created_by: str = ""
    event_count: int = 0
    latest_stage: str = ""
    latest_message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class EventTimelineEntry:
    timestamp: str
    run_id: int
    source: str
    stage: str
    status: str
    message: str
    parent_key: str = ""
    subtask_key: str = ""
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class OperatorActionEntry:
    action_id: int
    action: str
    target_type: str
    target_key: str
    status: str
    actor: str
    created_at: str
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ParentView:
    jira_key: str
    summary: str
    phase: str
    repo: str
    base_branch: str
    updated_at: str
    last_error: str = ""
    defer_reason: str = ""
    deferred_until: str = ""
    latest_plan_summary: str = ""
    subtask_count: int = 0
    ready_subtask_count: int = 0
    subtasks: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SubtaskView:
    jira_key: str
    parent_jira_key: str
    title: str
    status: str
    updated_at: str
    branch_name: str
    worktree_path: str
    pr_number: int = 0
    pr_url: str = ""
    deferred_until: str = ""
    defer_reason: str = ""
    last_error: str = ""
    dependencies: List[str] = field(default_factory=list)
    latest_worker_status: str = ""
    latest_worker_summary: str = ""
    latest_worker_run_id: int = 0
    screenshot_desktop_path: str = ""
    screenshot_mobile_path: str = ""
    preview_supported: bool = False
    preview_url: str = ""
    preview_status: str = ""
    preview_last_error: str = ""
    active_pr_handoff_id: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ParentDependencySuggestionView:
    suggestion_id: int
    blocked_issue: str
    blocking_issue: str
    reason: str
    confidence: float
    source_model: str
    status: str
    validation_error: str = ""
    created_at: str = ""
    updated_at: str = ""
    applied_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SensitiveOutputRequestView:
    request_id: int
    subtask_key: str
    parent_jira_key: str
    target_path: str
    draft_path: str
    request_reason: str
    current_local_path: str = ""
    draft_description: str = ""
    applied_content_hash: str = ""
    base_applied_content_hash: str = ""
    current_local_hash: str = ""
    status: str = ""
    created_at: str = ""
    updated_at: str = ""
    applied_at: str = ""
    active_handoff_id: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class OperatorSuggestionView:
    suggestion_id: int
    subtask_key: str
    parent_jira_key: str
    title: str
    details: str
    suggested_action: str = ""
    category: str = ""
    related_path: str = ""
    proposal_kind: str = ""
    proposal_target_path: str = ""
    proposal_description: str = ""
    proposal_draft_path: str = ""
    status: str = ""
    created_at: str = ""
    updated_at: str = ""
    acknowledged_at: str = ""
    dedupe_key: str = ""
    root_blocker_key: str = ""
    duplicate_count: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ManualHandoffView:
    handoff_id: int
    source_type: str
    source_id: int = 0
    subtask_key: str = ""
    parent_jira_key: str = ""
    title: str = ""
    context_path: str = ""
    prompt_text: str = ""
    status: str = ""
    actor: str = ""
    created_at: str = ""
    updated_at: str = ""
    completed_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TaskOverlapAlertView:
    alert_id: int
    subtask_key: str
    conflicting_subtask_key: str
    severity: str
    status: str
    reason: str
    package_root: str = ""
    conflicting_package_root: str = ""
    shared_targets: List[str] = field(default_factory=list)
    ui_surfaces: List[str] = field(default_factory=list)
    recommended_action: str = ""
    created_at: str = ""
    updated_at: str = ""
    approved_at: str = ""
    resolved_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class MaintenanceRequestView:
    request_id: int
    title: str
    request_text: str
    status: str
    diagnosis: str = ""
    workspace_path: str = ""
    diff_path: str = ""
    stdout_path: str = ""
    stderr_path: str = ""
    tests: List[Dict[str, Any]] = field(default_factory=list)
    changed_files: List[str] = field(default_factory=list)
    deleted_files: List[str] = field(default_factory=list)
    actor: str = ""
    created_at: str = ""
    updated_at: str = ""
    applied_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DashboardSnapshot:
    active_run: Optional[RunHistoryEntry]
    latest_run: Optional[RunHistoryEntry]
    parent_count: int
    subtask_count: int
    deferred_ticket_count: int
    deferred_subtask_count: int
    stale_running_count: int
    pr_review_backlog_count: int
    pending_dependency_suggestion_count: int
    pending_overlap_alert_count: int = 0
    pending_operator_suggestion_count: int = 0
    request_task_count: int = 0
    ai_overview: List[AIOverviewEntry] = field(default_factory=list)
    pending_dependency_suggestions: List[ParentDependencySuggestionView] = field(default_factory=list)
    pending_overlap_alerts: List[TaskOverlapAlertView] = field(default_factory=list)
    pending_sensitive_output_requests: List[SensitiveOutputRequestView] = field(default_factory=list)
    merge_required_sensitive_output_requests: List[SensitiveOutputRequestView] = field(default_factory=list)
    pending_operator_suggestions: List[OperatorSuggestionView] = field(default_factory=list)
    pending_maintenance_requests: List[MaintenanceRequestView] = field(default_factory=list)
    active_manual_handoffs: List[ManualHandoffView] = field(default_factory=list)
    request_pr_reviews: List[SubtaskView] = field(default_factory=list)
    request_parent_attention: List[ParentView] = field(default_factory=list)
    request_manual_attention: List[SubtaskView] = field(default_factory=list)
    scheduler: Dict[str, Any] = field(default_factory=dict)
    provider_cooldowns: List[Dict[str, Any]] = field(default_factory=list)
    parent_phase_counts: Dict[str, int] = field(default_factory=dict)
    subtask_status_counts: Dict[str, int] = field(default_factory=dict)
    timeline_title: str = ""
    timeline_events: List[EventTimelineEntry] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["ai_overview"] = [item.to_dict() for item in self.ai_overview]
        payload["pending_dependency_suggestions"] = [item.to_dict() for item in self.pending_dependency_suggestions]
        payload["pending_overlap_alerts"] = [item.to_dict() for item in self.pending_overlap_alerts]
        payload["pending_sensitive_output_requests"] = [item.to_dict() for item in self.pending_sensitive_output_requests]
        payload["merge_required_sensitive_output_requests"] = [
            item.to_dict() for item in self.merge_required_sensitive_output_requests
        ]
        payload["pending_operator_suggestions"] = [item.to_dict() for item in self.pending_operator_suggestions]
        payload["pending_maintenance_requests"] = [item.to_dict() for item in self.pending_maintenance_requests]
        payload["timeline_events"] = [item.to_dict() for item in self.timeline_events]
        if self.active_run is not None:
            payload["active_run"] = self.active_run.to_dict()
        if self.latest_run is not None:
            payload["latest_run"] = self.latest_run.to_dict()
        return payload
