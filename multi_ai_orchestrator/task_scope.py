"""Soft task-scope inference and overlap detection helpers."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, List, Sequence

from .preview import frontend_package_dirs
from .task_profiles import normalize_project_adapter, normalize_task_profile

SCOPE_SEVERITIES = {"safe", "review_needed", "hard_conflict"}
MUTATION_LEVELS = {"feature", "scaffold", "setup", "refactor", "verification"}

WEB_CRITICAL_TARGETS = (
    "package.json",
    "next.config.ts",
    "next.config.js",
    "next.config.mjs",
    "tsconfig.json",
    "jsconfig.json",
    "next-env.d.ts",
    "app/page.tsx",
    "app/layout.tsx",
    "app/globals.css",
    "src/app/page.tsx",
    "src/app/layout.tsx",
    "src/styles/globals.css",
)

WEB_LAYOUT_MARKERS = (
    "layout",
    "레이아웃",
    "global style",
    "globals.css",
    "theme",
    "app shell",
    "홈 화면",
    "landing",
    "hero",
)

SCAFFOLD_MARKERS = (
    "기본 골격",
    "골격",
    "scaffold",
    "skeleton",
    "app shell",
    "초기 구조",
    "기본 레이아웃",
    "패널 구조",
)

SETUP_MARKERS = (
    "env",
    ".env",
    "eslint",
    "prettier",
    "format",
    "lint",
    "tooling",
    "환경 설정",
    "개발 품질",
)

REFACTOR_MARKERS = (
    "refactor",
    "리팩터링",
    "정리",
    "구조 개선",
    "cleanup",
)

SURFACE_MARKERS: dict[str, tuple[str, ...]] = {
    "home": ("홈", "home", "landing", "hero", "메인"),
    "chatbot": ("챗봇", "chatbot", "chat", "채팅"),
    "gallery": ("gallery", "갤러리"),
    "tech_stack": ("기술 스택", "tech stack", "stack"),
    "settings": ("settings", "설정"),
    "hud": ("hud",),
    "inventory": ("inventory", "인벤토리"),
    "lobby": ("lobby", "로비"),
}


def _normalized_strings(items: Iterable[str]) -> List[str]:
    values: List[str] = []
    seen: set[str] = set()
    for item in items:
        value = str(item).strip()
        if not value or value in seen:
            continue
        seen.add(value)
        values.append(value)
    return values


@dataclass
class TaskScope:
    package_root: str = ""
    owned_paths: List[str] = field(default_factory=list)
    shared_targets: List[str] = field(default_factory=list)
    ui_surfaces: List[str] = field(default_factory=list)
    artifact_kind: str = ""
    mutation_level: str = "feature"

    @classmethod
    def from_dict(cls, data: Any) -> "TaskScope":
        if not isinstance(data, dict):
            return cls()
        mutation_level = str(data.get("mutation_level") or "feature").strip().lower()
        if mutation_level not in MUTATION_LEVELS:
            mutation_level = "feature"
        return cls(
            package_root=str(data.get("package_root") or "").strip(),
            owned_paths=_normalized_strings(data.get("owned_paths") or []),
            shared_targets=_normalized_strings(data.get("shared_targets") or []),
            ui_surfaces=_normalized_strings(data.get("ui_surfaces") or []),
            artifact_kind=str(data.get("artifact_kind") or "").strip(),
            mutation_level=mutation_level,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def is_empty(self) -> bool:
        return not (
            self.package_root
            or self.owned_paths
            or self.shared_targets
            or self.ui_surfaces
            or self.artifact_kind
            or self.mutation_level != "feature"
        )


@dataclass
class TaskOverlapAlert:
    severity: str
    reason: str
    package_root: str = ""
    conflicting_package_root: str = ""
    shared_targets: List[str] = field(default_factory=list)
    ui_surfaces: List[str] = field(default_factory=list)
    recommended_action: str = ""

    def __post_init__(self) -> None:
        if self.severity not in SCOPE_SEVERITIES:
            self.severity = "safe"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def infer_task_scope(
    *,
    task_profile: str | None,
    project_adapter: str | None,
    title: str,
    description: str,
    allowed_paths: Sequence[str],
    test_commands: Sequence[str],
    deliverable_type: str = "",
    worktree_path: Path | None = None,
) -> TaskScope:
    normalized_profile = normalize_task_profile(task_profile)
    normalized_adapter = normalize_project_adapter(project_adapter)
    text = f"{title}\n{description}".lower()
    allowed = _normalized_strings(allowed_paths)
    package_root = _infer_package_root(normalized_adapter, allowed, worktree_path)
    mutation_level = _infer_mutation_level(normalized_profile, text, test_commands)
    shared_targets = _infer_shared_targets(normalized_adapter, normalized_profile, text, allowed, package_root, mutation_level)
    owned_paths = _infer_owned_paths(normalized_adapter, allowed, package_root)
    ui_surfaces = _infer_ui_surfaces(text)
    artifact_kind = (deliverable_type or normalized_profile).strip()
    return TaskScope(
        package_root=package_root,
        owned_paths=owned_paths,
        shared_targets=shared_targets,
        ui_surfaces=ui_surfaces,
        artifact_kind=artifact_kind,
        mutation_level=mutation_level,
    )


def detect_scope_overlap(
    *,
    current_key: str,
    current_scope: TaskScope,
    current_profile: str,
    conflicting_key: str,
    conflicting_scope: TaskScope,
    conflicting_profile: str,
) -> TaskOverlapAlert | None:
    if current_key == conflicting_key:
        return None
    root_relation = _root_relation(current_scope.package_root, conflicting_scope.package_root)
    if root_relation == "disjoint":
        return None

    shared_targets = sorted(set(current_scope.shared_targets) & set(conflicting_scope.shared_targets))
    ui_surfaces = sorted(set(current_scope.ui_surfaces) & set(conflicting_scope.ui_surfaces))
    shared_owned = sorted(set(current_scope.owned_paths) & set(conflicting_scope.owned_paths))
    normalized_current_profile = normalize_task_profile(current_profile)
    normalized_conflicting_profile = normalize_task_profile(conflicting_profile)
    both_runtime_features = (
        normalized_current_profile == "runtime_feature"
        and normalized_conflicting_profile == "runtime_feature"
    )
    scaffold_pressure = current_scope.mutation_level in {"scaffold", "setup"} or conflicting_scope.mutation_level in {
        "scaffold",
        "setup",
    }
    broad_root_overlap = root_relation in {"same", "nested"}
    strong_layout_overlap = bool(shared_targets)
    surface_overlap = bool(ui_surfaces)

    if broad_root_overlap and (
        strong_layout_overlap
        or (surface_overlap and scaffold_pressure and both_runtime_features)
        or (both_runtime_features and scaffold_pressure and _touches_layout_shell(current_scope, conflicting_scope))
    ):
        reason = _build_overlap_reason(
            current_key=current_key,
            conflicting_key=conflicting_key,
            current_scope=current_scope,
            conflicting_scope=conflicting_scope,
            shared_targets=shared_targets or shared_owned,
            ui_surfaces=ui_surfaces,
            hard=True,
        )
        return TaskOverlapAlert(
            severity="hard_conflict",
            reason=reason,
            package_root=current_scope.package_root,
            conflicting_package_root=conflicting_scope.package_root,
            shared_targets=shared_targets or shared_owned,
            ui_surfaces=ui_surfaces,
            recommended_action="기준 작업이 먼저 정리되거나 병합될 때까지 Wait로 두고, 필요하면 후속 작업을 재작업으로 좁혀주십시오.",
        )

    if broad_root_overlap and (
        strong_layout_overlap
        or shared_owned
        or (surface_overlap and both_runtime_features)
        or (both_runtime_features and scaffold_pressure)
    ):
        reason = _build_overlap_reason(
            current_key=current_key,
            conflicting_key=conflicting_key,
            current_scope=current_scope,
            conflicting_scope=conflicting_scope,
            shared_targets=shared_targets or shared_owned,
            ui_surfaces=ui_surfaces,
            hard=False,
        )
        return TaskOverlapAlert(
            severity="review_needed",
            reason=reason,
            package_root=current_scope.package_root,
            conflicting_package_root=conflicting_scope.package_root,
            shared_targets=shared_targets or shared_owned,
            ui_surfaces=ui_surfaces,
            recommended_action="병렬 진행이 괜찮은지 확인한 뒤 승인하거나, 선행 관계를 명시해주십시오.",
        )

    return None


def _infer_package_root(adapter: str, allowed_paths: Sequence[str], worktree_path: Path | None) -> str:
    normalized = [path.strip().strip("/") for path in allowed_paths if str(path).strip()]
    if adapter in {"web_app", "static_site"} and worktree_path is not None and worktree_path.exists():
        package_dirs = frontend_package_dirs(worktree_path)
        relative_packages = [item.relative_to(worktree_path).as_posix() for item in package_dirs if item != worktree_path]
        if relative_packages:
            scored: list[tuple[int, str]] = []
            for candidate in relative_packages:
                score = 0
                for path in normalized:
                    if path == candidate or path.startswith(candidate + "/"):
                        score += 3
                    elif candidate.startswith(path + "/") or path == candidate.split("/", 1)[0]:
                        score += 1
                scored.append((score, candidate))
            scored.sort(key=lambda item: (item[0], len(item[1])), reverse=True)
            if scored and scored[0][0] > 0:
                return scored[0][1]
            if len(relative_packages) == 1:
                return relative_packages[0]
    for candidate in normalized:
        if "/" in candidate and not candidate.endswith((".tsx", ".ts", ".js", ".md", ".json", ".css", ".txt", ".yml", ".yaml")):
            return candidate
    if normalized:
        head = normalized[0].split("/", 1)[0]
        if head not in {"README.md", ".gitignore", "package.json", "tsconfig.json"}:
            return head
    return ""


def _infer_mutation_level(task_profile: str, text: str, test_commands: Sequence[str]) -> str:
    if task_profile == "environment_setup" or any(marker in text for marker in SETUP_MARKERS):
        return "setup"
    if task_profile == "verification_task":
        return "verification"
    if any(marker in text for marker in SCAFFOLD_MARKERS):
        return "scaffold"
    if any(marker in text for marker in REFACTOR_MARKERS):
        return "refactor"
    if any("build" in command.lower() for command in test_commands) and any(marker in text for marker in WEB_LAYOUT_MARKERS):
        return "scaffold"
    return "feature"


def _infer_shared_targets(
    adapter: str,
    task_profile: str,
    text: str,
    allowed_paths: Sequence[str],
    package_root: str,
    mutation_level: str,
) -> List[str]:
    if adapter not in {"web_app", "static_site"}:
        return []
    normalized_allowed = [path.strip().strip("/") for path in allowed_paths if str(path).strip()]
    shared: list[str] = []
    package_prefix = f"{package_root}/" if package_root else ""
    broad_runtime_scope = mutation_level in {"scaffold", "setup"} or any(marker in text for marker in WEB_LAYOUT_MARKERS)
    for target in WEB_CRITICAL_TARGETS:
        prefixed = f"{package_prefix}{target}" if package_prefix else target
        if broad_runtime_scope and any(marker in text for marker in WEB_LAYOUT_MARKERS):
            shared.append(prefixed)
            continue
        if broad_runtime_scope and package_root and any(
            path == package_root or path.startswith(package_root + "/") for path in normalized_allowed
        ):
            if target.startswith(("app/", "src/app/", "src/styles/")) or target in {"package.json", "next.config.ts", "next-env.d.ts"}:
                shared.append(prefixed)
            continue
        if any(path == prefixed or path == target for path in normalized_allowed):
            shared.append(prefixed)
    return _normalized_strings(shared)


def _infer_owned_paths(adapter: str, allowed_paths: Sequence[str], package_root: str) -> List[str]:
    normalized = [path.strip().strip("/") for path in allowed_paths if str(path).strip()]
    owned: list[str] = []
    for path in normalized:
        if package_root and path.startswith(package_root + "/"):
            relative = path[len(package_root) + 1 :]
        else:
            relative = path
        if relative in WEB_CRITICAL_TARGETS:
            continue
        if adapter in {"web_app", "static_site"} and relative.startswith(("components/", "src/components/", "data/", "src/sections/", "lib/")):
            owned.append(path)
    return _normalized_strings(owned)


def _infer_ui_surfaces(text: str) -> List[str]:
    detected: list[str] = []
    for surface, markers in SURFACE_MARKERS.items():
        if any(marker.lower() in text for marker in markers):
            detected.append(surface)
    return _normalized_strings(detected)


def _root_relation(left: str, right: str) -> str:
    if not left or not right:
        return "disjoint"
    if left == right:
        return "same"
    if left.startswith(right + "/") or right.startswith(left + "/"):
        return "nested"
    return "disjoint"


def _touches_layout_shell(current_scope: TaskScope, conflicting_scope: TaskScope) -> bool:
    values = current_scope.shared_targets + conflicting_scope.shared_targets
    return any(
        target.endswith(("page.tsx", "layout.tsx", "globals.css", "package.json", "next-env.d.ts", "next.config.ts"))
        for target in values
    )


def _build_overlap_reason(
    *,
    current_key: str,
    conflicting_key: str,
    current_scope: TaskScope,
    conflicting_scope: TaskScope,
    shared_targets: Sequence[str],
    ui_surfaces: Sequence[str],
    hard: bool,
) -> str:
    scope_bits: list[str] = []
    if current_scope.package_root or conflicting_scope.package_root:
        scope_bits.append(
            f"package root '{current_scope.package_root or '-'}' / '{conflicting_scope.package_root or '-'}'"
        )
    if shared_targets:
        scope_bits.append("shared targets: " + ", ".join(shared_targets[:6]))
    if ui_surfaces:
        scope_bits.append("surfaces: " + ", ".join(ui_surfaces))
    overlap_text = "; ".join(scope_bits) if scope_bits else "similar execution scope"
    if hard:
        return f"Soft scope overlap detected between {current_key} and {conflicting_key} ({overlap_text}). 병렬 진행보다 선행 정리 또는 재작업 범위 축소가 더 안전합니다."
    return f"Potential soft scope overlap detected between {current_key} and {conflicting_key} ({overlap_text}). 병렬 진행 승인 여부를 확인해주십시오."
