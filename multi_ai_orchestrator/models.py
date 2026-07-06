"""Core data contracts for the orchestrator."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from .exceptions import ValidationError
from .task_profiles import (
    DEFAULT_TASK_PROFILE,
    DEFAULT_TASK_PROFILE_VERSION,
    default_deliverable_type_for,
    normalize_task_profile,
)
from .task_scope import TaskScope
from .project_direction import PROJECT_DIRECTION_IMPACTS

IMAGE_EXECUTION_MODES = {"claude_code", "codex_imagegen", "openai_image"}
IMAGE_SIZES = {"auto", "1024x1024", "1536x1024", "1024x1536"}
IMAGE_QUALITIES = {"auto", "low", "medium", "high"}
IMAGE_BACKGROUNDS = {"auto", "transparent", "opaque"}
IMAGE_OUTPUT_FORMATS = {"png", "jpeg", "webp"}
DEPENDENCY_COMPLETION_MODES = {"review", "merged"}


def _require_string(data: Dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"Expected non-empty string for '{key}'")
    return value.strip()


def _optional_string(data: Dict[str, Any], key: str) -> Optional[str]:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError(f"Expected string or null for '{key}'")
    return value.strip() or None


def _string_list(data: Dict[str, Any], key: str) -> List[str]:
    value = data.get(key, [])
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValidationError(f"Expected string list for '{key}'")
    return [item.strip() for item in value if item.strip()]


@dataclass
class TicketEnvelope:
    jira_key: str
    issue_id: str
    summary: str
    description: str
    acceptance_criteria: List[str]
    labels: List[str]
    linked_docs: List[str]
    target_repo: str
    base_branch: str
    dependencies: List[str]
    parent_key: Optional[str] = None
    current_status: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SubtaskPlan:
    title: str
    description: str
    acceptance_criteria: List[str]
    task_profile: str = DEFAULT_TASK_PROFILE
    task_profile_version: int = DEFAULT_TASK_PROFILE_VERSION
    deliverable_type: Optional[str] = None
    task_scope: TaskScope = field(default_factory=TaskScope)
    allowed_paths: List[str] = field(default_factory=list)
    test_commands: List[str] = field(default_factory=list)
    dependencies: List[str] = field(default_factory=list)
    dependency_completion_mode: str = "review"
    execution_mode: str = "claude_code"
    image_prompt: Optional[str] = None
    image_output_path: Optional[str] = None
    image_size: str = "auto"
    image_quality: str = "auto"
    image_background: str = "auto"
    image_output_format: str = "png"

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SubtaskPlan":
        execution_mode = (_optional_string(data, "execution_mode") or "claude_code").strip()
        dependency_completion_mode = (_optional_string(data, "dependency_completion_mode") or "review").strip().lower()
        if execution_mode not in IMAGE_EXECUTION_MODES:
            raise ValidationError("Subtask execution_mode must be claude_code or codex_imagegen")
        if dependency_completion_mode not in DEPENDENCY_COMPLETION_MODES:
            raise ValidationError("Subtask dependency_completion_mode must be review or merged")
        if execution_mode == "openai_image":
            execution_mode = "codex_imagegen"
        image_size = (_optional_string(data, "image_size") or "auto").strip()
        image_quality = (_optional_string(data, "image_quality") or "auto").strip()
        image_background = (_optional_string(data, "image_background") or "auto").strip()
        image_output_format = (_optional_string(data, "image_output_format") or "png").strip().lower()
        if image_size not in IMAGE_SIZES:
            raise ValidationError("Subtask image_size must be auto, 1024x1024, 1536x1024, or 1024x1536")
        if image_quality not in IMAGE_QUALITIES:
            raise ValidationError("Subtask image_quality must be auto, low, medium, or high")
        if image_background not in IMAGE_BACKGROUNDS:
            raise ValidationError("Subtask image_background must be auto, transparent, or opaque")
        if image_output_format not in IMAGE_OUTPUT_FORMATS:
            raise ValidationError("Subtask image_output_format must be png, jpeg, or webp")
        image_prompt = _optional_string(data, "image_prompt")
        image_output_path = _optional_string(data, "image_output_path")
        task_profile = normalize_task_profile(
            _optional_string(data, "task_profile"),
            fallback="asset_creation" if execution_mode == "codex_imagegen" else DEFAULT_TASK_PROFILE,
        )
        task_profile_version_raw = data.get("task_profile_version", DEFAULT_TASK_PROFILE_VERSION)
        try:
            task_profile_version = int(task_profile_version_raw)
        except (TypeError, ValueError) as exc:
            raise ValidationError("Subtask task_profile_version must be an integer") from exc
        if task_profile_version < 1:
            raise ValidationError("Subtask task_profile_version must be >= 1")
        deliverable_type = _optional_string(data, "deliverable_type") or default_deliverable_type_for(task_profile)
        if execution_mode == "codex_imagegen":
            if not image_prompt:
                raise ValidationError("Image subtasks must provide image_prompt")
            if not image_output_path:
                raise ValidationError("Image subtasks must provide image_output_path")
        return cls(
            title=_require_string(data, "title"),
            description=_require_string(data, "description"),
            acceptance_criteria=_string_list(data, "acceptance_criteria"),
            task_profile=task_profile,
            task_profile_version=task_profile_version,
            deliverable_type=deliverable_type,
            task_scope=TaskScope.from_dict(data.get("task_scope") or {}),
            allowed_paths=_string_list(data, "allowed_paths"),
            test_commands=_string_list(data, "test_commands"),
            dependencies=_string_list(data, "dependencies"),
            dependency_completion_mode=dependency_completion_mode,
            execution_mode=execution_mode,
            image_prompt=image_prompt,
            image_output_path=image_output_path,
            image_size=image_size,
            image_quality=image_quality,
            image_background=image_background,
            image_output_format=image_output_format,
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PlanBundle:
    parent_key: str
    objective: str
    summary: str
    subtasks: List[SubtaskPlan]
    dependency_graph: Dict[str, List[str]]

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PlanBundle":
        dependency_graph = data.get("dependency_graph", {})
        if not isinstance(dependency_graph, dict):
            raise ValidationError("Expected object for 'dependency_graph'")
        normalized_graph: Dict[str, List[str]] = {}
        for key, value in dependency_graph.items():
            if not isinstance(key, str) or not isinstance(value, list) or any(
                not isinstance(item, str) for item in value
            ):
                raise ValidationError("Invalid dependency graph entry")
            normalized_graph[key] = [item.strip() for item in value if item.strip()]
        subtasks_raw = data.get("subtasks")
        if not isinstance(subtasks_raw, list) or not subtasks_raw:
            raise ValidationError("Expected non-empty list for 'subtasks'")
        subtasks = [SubtaskPlan.from_dict(item) for item in subtasks_raw]
        titles = [subtask.title for subtask in subtasks]
        if len(set(titles)) != len(titles):
            raise ValidationError("Subtask titles must be unique because dependencies reference titles")
        return cls(
            parent_key=_require_string(data, "parent_key"),
            objective=_require_string(data, "objective"),
            summary=_require_string(data, "summary"),
            subtasks=subtasks,
            dependency_graph=normalized_graph,
        )

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["subtasks"] = [subtask.to_dict() for subtask in self.subtasks]
        return payload


@dataclass
class ParentDependencySuggestion:
    blocked_issue: str
    blocking_issue: str
    reason: str
    confidence: float

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ParentDependencySuggestion":
        confidence_raw = data.get("confidence")
        try:
            confidence = float(confidence_raw)
        except (TypeError, ValueError) as exc:
            raise ValidationError("Parent dependency suggestion confidence must be a number") from exc
        if confidence < 0.0 or confidence > 1.0:
            raise ValidationError("Parent dependency suggestion confidence must be between 0.0 and 1.0")
        return cls(
            blocked_issue=_require_string(data, "blocked_issue"),
            blocking_issue=_require_string(data, "blocking_issue"),
            reason=_require_string(data, "reason"),
            confidence=confidence,
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ParentDependencySuggestionBundle:
    suggestions: List[ParentDependencySuggestion]

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ParentDependencySuggestionBundle":
        raw = data.get("suggestions", [])
        if raw is None:
            raw = []
        if not isinstance(raw, list):
            raise ValidationError("Expected list for 'suggestions'")
        return cls(suggestions=[ParentDependencySuggestion.from_dict(item) for item in raw])

    def to_dict(self) -> Dict[str, Any]:
        return {"suggestions": [item.to_dict() for item in self.suggestions]}


@dataclass
class ReviewResult:
    status: str
    reason: str
    revision_instructions: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ReviewResult":
        status = _require_string(data, "status")
        if status not in {"approved", "rejected", "needs_revision"}:
            raise ValidationError("Review status must be approved, rejected, or needs_revision")
        return cls(
            status=status,
            reason=_require_string(data, "reason"),
            revision_instructions=_string_list(data, "revision_instructions"),
            notes=_string_list(data, "notes"),
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PullRequestReview:
    summary: str
    problem_analysis: List[str] = field(default_factory=list)
    implementation_analysis: List[str] = field(default_factory=list)
    concerns: List[str] = field(default_factory=list)
    recommendation: str = "follow_up"

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PullRequestReview":
        recommendation = _require_string(data, "recommendation")
        if recommendation not in {"approve", "revise", "follow_up"}:
            raise ValidationError("Pull request review recommendation must be approve, revise, or follow_up")
        return cls(
            summary=_require_string(data, "summary"),
            problem_analysis=_string_list(data, "problem_analysis"),
            implementation_analysis=_string_list(data, "implementation_analysis"),
            concerns=_string_list(data, "concerns"),
            recommendation=recommendation,
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CriterionEvidence:
    criterion: str
    evidence_files: List[str]
    notes: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CriterionEvidence":
        return cls(
            criterion=_require_string(data, "criterion"),
            evidence_files=_string_list(data, "evidence_files"),
            notes=_optional_string(data, "notes") or "",
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class WorkerReport:
    status: str
    summary: str
    changed_files: List[str]
    test_commands: List[str]
    completed_criteria: List[CriterionEvidence]
    risks: List[str] = field(default_factory=list)
    blockers: List[str] = field(default_factory=list)
    additional_subtasks: List["AdditionalSubtaskRequest"] = field(default_factory=list)
    approval_requests: List["SensitiveOutputRequest"] = field(default_factory=list)
    operator_suggestions: List["OperatorSuggestion"] = field(default_factory=list)
    consumed_context: List[str] = field(default_factory=list)
    direction_impact: str = "none"
    direction_notes: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WorkerReport":
        status = _require_string(data, "status")
        if status not in {"completed", "blocked"}:
            raise ValidationError("Worker status must be completed or blocked")
        completed_raw = data.get("completed_criteria", [])
        additional_raw = data.get("additional_subtasks", [])
        approval_raw = data.get("approval_requests", [])
        suggestion_raw = data.get("operator_suggestions", [])
        if not isinstance(completed_raw, list):
            raise ValidationError("Expected list for 'completed_criteria'")
        if additional_raw is None:
            additional_raw = []
        if approval_raw is None:
            approval_raw = []
        if suggestion_raw is None:
            suggestion_raw = []
        if not isinstance(additional_raw, list):
            raise ValidationError("Expected list for 'additional_subtasks'")
        if not isinstance(approval_raw, list):
            raise ValidationError("Expected list for 'approval_requests'")
        if not isinstance(suggestion_raw, list):
            raise ValidationError("Expected list for 'operator_suggestions'")
        direction_impact = (_optional_string(data, "direction_impact") or "none").lower()
        if direction_impact not in PROJECT_DIRECTION_IMPACTS:
            raise ValidationError(
                "Worker direction_impact must be none, aligned, updated, or conflict"
            )
        return cls(
            status=status,
            summary=_require_string(data, "summary"),
            changed_files=_string_list(data, "changed_files"),
            test_commands=_string_list(data, "test_commands"),
            completed_criteria=[CriterionEvidence.from_dict(item) for item in completed_raw],
            risks=_string_list(data, "risks"),
            blockers=_string_list(data, "blockers"),
            additional_subtasks=[AdditionalSubtaskRequest.from_dict(item) for item in additional_raw],
            approval_requests=[SensitiveOutputRequest.from_dict(item) for item in approval_raw],
            operator_suggestions=[OperatorSuggestion.from_dict(item) for item in suggestion_raw],
            consumed_context=_string_list(data, "consumed_context"),
            direction_impact=direction_impact,
            direction_notes=_optional_string(data, "direction_notes") or "",
        )

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["completed_criteria"] = [item.to_dict() for item in self.completed_criteria]
        payload["additional_subtasks"] = [item.to_dict() for item in self.additional_subtasks]
        payload["approval_requests"] = [item.to_dict() for item in self.approval_requests]
        payload["operator_suggestions"] = [item.to_dict() for item in self.operator_suggestions]
        return payload


@dataclass
class AdditionalSubtaskRequest:
    request_reason: str
    subtask: SubtaskPlan

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AdditionalSubtaskRequest":
        if not isinstance(data, dict):
            raise ValidationError("Expected object for additional_subtasks item")
        subtask_payload = dict(data)
        subtask_payload.pop("request_reason", None)
        return cls(
            request_reason=_require_string(data, "request_reason"),
            subtask=SubtaskPlan.from_dict(subtask_payload),
        )

    def to_dict(self) -> Dict[str, Any]:
        payload = self.subtask.to_dict()
        payload["request_reason"] = self.request_reason
        return payload


@dataclass
class SensitiveOutputRequest:
    request_reason: str
    target_path: str
    draft_content: str
    draft_description: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SensitiveOutputRequest":
        if not isinstance(data, dict):
            raise ValidationError("Expected object for approval_requests item")
        draft_content = data.get("draft_content")
        if not isinstance(draft_content, str) or not draft_content.strip():
            raise ValidationError("Expected non-empty string for 'draft_content'")
        return cls(
            request_reason=_require_string(data, "request_reason"),
            target_path=_require_string(data, "target_path"),
            draft_content=draft_content,
            draft_description=_optional_string(data, "draft_description") or "",
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class OperatorSuggestion:
    title: str
    details: str
    suggested_action: str = ""
    category: str = "follow_up"
    related_path: str = ""
    proposal_kind: str = ""
    proposal_target_path: str = ""
    proposal_description: str = ""
    proposal_content: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "OperatorSuggestion":
        if not isinstance(data, dict):
            raise ValidationError("Expected object for operator_suggestions item")
        proposal_content = data.get("proposal_content")
        if proposal_content is None:
            proposal_content = ""
        if not isinstance(proposal_content, str):
            raise ValidationError("Expected string for 'proposal_content'")
        proposal_kind = _optional_string(data, "proposal_kind") or ""
        if proposal_content.strip() and not proposal_kind:
            proposal_kind = "text_replacement"
        return cls(
            title=_require_string(data, "title"),
            details=_require_string(data, "details"),
            suggested_action=_optional_string(data, "suggested_action") or "",
            category=_optional_string(data, "category") or "follow_up",
            related_path=_optional_string(data, "related_path") or "",
            proposal_kind=proposal_kind,
            proposal_target_path=_optional_string(data, "proposal_target_path") or "",
            proposal_description=_optional_string(data, "proposal_description") or "",
            proposal_content=proposal_content,
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TestCommandResult:
    command: str
    exit_code: int
    stdout: str
    stderr: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class EvaluationResult:
    passed: bool
    verdict: str
    reasons: List[str]
    changed_files: List[str]
    test_results: List[TestCommandResult]
    evidence_artifacts: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["test_results"] = [item.to_dict() for item in self.test_results]
        return payload


@dataclass
class PRPayload:
    title: str
    body: str
    related_keys: List[str]
    validation_summary: List[str]
    risks: List[str] = field(default_factory=list)
    open_questions: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
