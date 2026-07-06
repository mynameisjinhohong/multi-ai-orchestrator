"""Domain-neutral task profile and project adapter registries."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

DEFAULT_TASK_PROFILE = "code_change"
DEFAULT_TASK_PROFILE_VERSION = 1
DEFAULT_PROJECT_ADAPTER = "web_app"


@dataclass(frozen=True)
class TaskProfileDefinition:
    id: str
    display_name: str
    category: str
    default_dependency_completion_mode: str
    requires_preview: bool
    supports_screenshots: bool
    supports_video_capture: bool
    evidence_policy: str
    allows_additional_subtasks: bool
    default_execution_mode: str
    default_deliverable_type: str


@dataclass(frozen=True)
class ProjectAdapterDefinition:
    id: str
    display_name: str
    preview_provider: str
    build_strategy: str
    verification_strategy: str
    artifact_cleanup_strategy: str
    path_expansion_strategy: str


TASK_PROFILE_REGISTRY: dict[str, TaskProfileDefinition] = {
    "code_change": TaskProfileDefinition(
        id="code_change",
        display_name="코드 변경",
        category="code",
        default_dependency_completion_mode="review",
        requires_preview=False,
        supports_screenshots=False,
        supports_video_capture=False,
        evidence_policy="changed_files_and_tests",
        allows_additional_subtasks=True,
        default_execution_mode="claude_code",
        default_deliverable_type="code_patch",
    ),
    "runtime_feature": TaskProfileDefinition(
        id="runtime_feature",
        display_name="실행 기능",
        category="runtime",
        default_dependency_completion_mode="review",
        requires_preview=True,
        supports_screenshots=True,
        supports_video_capture=True,
        evidence_policy="runtime_preview_and_verification",
        allows_additional_subtasks=True,
        default_execution_mode="claude_code",
        default_deliverable_type="interactive_screen",
    ),
    "asset_creation": TaskProfileDefinition(
        id="asset_creation",
        display_name="에셋 생성",
        category="asset",
        default_dependency_completion_mode="merged",
        requires_preview=False,
        supports_screenshots=True,
        supports_video_capture=False,
        evidence_policy="asset_outputs",
        allows_additional_subtasks=True,
        default_execution_mode="codex_imagegen",
        default_deliverable_type="bitmap_asset",
    ),
    "research_synthesis": TaskProfileDefinition(
        id="research_synthesis",
        display_name="자료 조사 및 정리",
        category="research",
        default_dependency_completion_mode="merged",
        requires_preview=False,
        supports_screenshots=False,
        supports_video_capture=False,
        evidence_policy="source_coverage_and_summary",
        allows_additional_subtasks=True,
        default_execution_mode="claude_code",
        default_deliverable_type="research_document",
    ),
    "content_structuring": TaskProfileDefinition(
        id="content_structuring",
        display_name="콘텐츠 구조화",
        category="content",
        default_dependency_completion_mode="merged",
        requires_preview=False,
        supports_screenshots=False,
        supports_video_capture=False,
        evidence_policy="structured_document_outputs",
        allows_additional_subtasks=True,
        default_execution_mode="claude_code",
        default_deliverable_type="structured_document",
    ),
    "environment_setup": TaskProfileDefinition(
        id="environment_setup",
        display_name="환경 및 품질 설정",
        category="setup",
        default_dependency_completion_mode="review",
        requires_preview=False,
        supports_screenshots=False,
        supports_video_capture=False,
        evidence_policy="non_mutating_checks",
        allows_additional_subtasks=True,
        default_execution_mode="claude_code",
        default_deliverable_type="project_setup",
    ),
    "integration_task": TaskProfileDefinition(
        id="integration_task",
        display_name="연동 작업",
        category="integration",
        default_dependency_completion_mode="review",
        requires_preview=False,
        supports_screenshots=False,
        supports_video_capture=False,
        evidence_policy="integration_checks",
        allows_additional_subtasks=True,
        default_execution_mode="claude_code",
        default_deliverable_type="integration_change",
    ),
    "verification_task": TaskProfileDefinition(
        id="verification_task",
        display_name="검증 작업",
        category="verification",
        default_dependency_completion_mode="review",
        requires_preview=False,
        supports_screenshots=True,
        supports_video_capture=True,
        evidence_policy="verification_outputs",
        allows_additional_subtasks=False,
        default_execution_mode="claude_code",
        default_deliverable_type="verification_report",
    ),
}


PROJECT_ADAPTER_REGISTRY: dict[str, ProjectAdapterDefinition] = {
    "web_app": ProjectAdapterDefinition(
        id="web_app",
        display_name="웹 애플리케이션",
        preview_provider="web",
        build_strategy="node_web",
        verification_strategy="web_build_and_preview",
        artifact_cleanup_strategy="frontend_generated_artifacts",
        path_expansion_strategy="frontend_package_dirs",
    ),
    "static_site": ProjectAdapterDefinition(
        id="static_site",
        display_name="정적 사이트",
        preview_provider="web",
        build_strategy="node_static",
        verification_strategy="static_build_and_preview",
        artifact_cleanup_strategy="frontend_generated_artifacts",
        path_expansion_strategy="frontend_package_dirs",
    ),
    "python_service": ProjectAdapterDefinition(
        id="python_service",
        display_name="파이썬 서비스",
        preview_provider="none",
        build_strategy="python_service",
        verification_strategy="python_tests",
        artifact_cleanup_strategy="python_runtime",
        path_expansion_strategy="python_package_dirs",
    ),
    "unity_game": ProjectAdapterDefinition(
        id="unity_game",
        display_name="Unity 게임",
        preview_provider="unity",
        build_strategy="unity_batchmode",
        verification_strategy="unity_build_and_capture",
        artifact_cleanup_strategy="unity_generated_artifacts",
        path_expansion_strategy="unity_project_paths",
    ),
    "godot_game": ProjectAdapterDefinition(
        id="godot_game",
        display_name="Godot 게임",
        preview_provider="godot",
        build_strategy="godot_export",
        verification_strategy="godot_build_and_capture",
        artifact_cleanup_strategy="godot_generated_artifacts",
        path_expansion_strategy="godot_project_paths",
    ),
    "docs_project": ProjectAdapterDefinition(
        id="docs_project",
        display_name="문서 프로젝트",
        preview_provider="none",
        build_strategy="docs_only",
        verification_strategy="document_checks",
        artifact_cleanup_strategy="docs_only",
        path_expansion_strategy="document_paths",
    ),
}


def normalize_task_profile(value: str | None, fallback: str = DEFAULT_TASK_PROFILE) -> str:
    candidate = str(value or "").strip()
    if candidate in TASK_PROFILE_REGISTRY:
        return candidate
    return fallback


def normalize_project_adapter(value: str | None, fallback: str = DEFAULT_PROJECT_ADAPTER) -> str:
    candidate = str(value or "").strip()
    if candidate in PROJECT_ADAPTER_REGISTRY:
        return candidate
    return fallback


def get_task_profile_definition(profile_id: str | None) -> TaskProfileDefinition:
    normalized = normalize_task_profile(profile_id)
    return TASK_PROFILE_REGISTRY[normalized]


def get_project_adapter_definition(adapter_id: str | None) -> ProjectAdapterDefinition:
    normalized = normalize_project_adapter(adapter_id)
    return PROJECT_ADAPTER_REGISTRY[normalized]


def infer_task_profile(
    *,
    execution_mode: str,
    allowed_paths: Sequence[str],
    test_commands: Sequence[str],
    title: str,
    description: str,
) -> str:
    normalized_execution_mode = str(execution_mode or "").strip().lower()
    if normalized_execution_mode == "codex_imagegen":
        return "asset_creation"

    allowed = [str(path).strip().lower() for path in allowed_paths if str(path).strip()]
    tests = [str(command).strip().lower() for command in test_commands if str(command).strip()]
    text = f"{title}\n{description}".lower()

    docs_only_commands = {"find", "rg", "ripgrep", "grep"}
    if allowed and all(path.startswith("docs") for path in allowed):
        if tests and all(command.split(maxsplit=1)[0] in docs_only_commands for command in tests):
            if any(marker in text for marker in ("섹션", "구성", "배치", "mapping", "콘텐츠")):
                return "content_structuring"
            return "research_synthesis"

    tooling_scope_markers = {
        "package.json",
        ".env.example",
        ".gitignore",
        "readme.md",
        "eslint.config.*",
        ".eslintrc*",
        ".prettierrc*",
        ".prettierignore",
        "postcss.config.*",
        "tailwind.config.*",
    }
    if any(path in tooling_scope_markers for path in allowed):
        if any(any(marker in command for marker in ("lint", "format", "prettier", "eslint")) for command in tests):
            return "environment_setup"

    env_config_scope_markers = {"env", ".env.example", "config", "docs", "readme.md"}
    if any(path in env_config_scope_markers for path in allowed):
        if any(marker in text for marker in ("민감 정보", "비밀값", "secret", "sensitive", "환경 변수", "llm", "chatbot")):
            return "environment_setup"

    runtime_path_markers = {"src", "src/styles", "public", "public/fonts", "app", "components"}
    if any(command in {"npm run build", "pnpm build", "yarn build", "next build"} for command in tests):
        return "runtime_feature"
    if any(path in runtime_path_markers for path in allowed):
        return "runtime_feature"
    if any(marker in text for marker in ("frontend", "ui", "theme", "레이아웃", "디자인 토큰", "폰트", "씬", "scene", "gameplay")):
        return "runtime_feature"

    if any(marker in text for marker in ("notion", "slack", "jira", "github", "mcp", "api 연동", "통합", "integration")):
        return "integration_task"

    if any(
        marker in text
        for marker in (
            "manifest",
            "매니페스트",
            "resource manifest",
            "art-resource",
            "slug",
            "슬러그",
            "데이터 파일",
            "json 데이터",
        )
    ):
        return DEFAULT_TASK_PROFILE

    if any(marker in text for marker in ("조사", "research", "자료 수집", "자료 조사", "요약 정리")):
        return "research_synthesis"

    if any(marker in text for marker in ("섹션", "구성", "콘텐츠", "배치", "정리 문서", "content map", "structure")):
        return "content_structuring"

    if any(marker in text for marker in ("검증", "verify", "validation", "테스트 전용", "qa")):
        return "verification_task"

    return DEFAULT_TASK_PROFILE


def default_deliverable_type_for(task_profile: str | None) -> str:
    return get_task_profile_definition(task_profile).default_deliverable_type
