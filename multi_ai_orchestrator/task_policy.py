"""Task-profile and project-adapter specific execution policy helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .task_profiles import (
    DEFAULT_TASK_PROFILE,
    get_project_adapter_definition,
    infer_task_profile,
    normalize_project_adapter,
    normalize_task_profile,
)

DOCS_ONLY_COMMANDS = {"find", "rg", "ripgrep", "grep"}
WEB_RUNTIME_TEXT_MARKERS = (
    "frontend",
    "ui",
    "theme",
    "레이아웃",
    "디자인 토큰",
    "폰트",
    "scene",
    "gameplay",
)
WEB_SANITIZE_TEXT_MARKERS = (
    "next.js",
    "nextjs",
    "react",
    "vite",
    "frontend",
    "챗봇",
    "theme",
    "ui",
    "레이아웃",
)
TOOLING_SCOPE_MARKERS = (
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
)
RUNTIME_PATH_MARKERS = (
    "src",
    "src/styles",
    "public",
    "public/fonts",
    "app",
    "components",
)
APP_SCOPE_MARKERS = (
    "app",
    "src",
    "public",
    "components",
    "lib",
    "data",
    "types",
    "hooks",
    "styles",
    "workspace",
)
WEB_RUNTIME_DEFAULT_ALLOWED_PATHS = (
    "app",
    "src",
    "public",
    "components",
    "data",
    "types",
    "lib",
    "hooks",
    "styles",
    "assets",
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lockb",
    "tsconfig.json",
    "jsconfig.json",
    "next-env.d.ts",
    "next.config.*",
    "vite.config.*",
    "eslint.config.*",
    "postcss.config.*",
    "tailwind.config.*",
    "index.html",
)
WEB_SETUP_DEFAULT_ALLOWED_PATHS = (
    ".env.example",
    ".gitignore",
    "README.md",
    "AGENTS.md",
    "CLAUDE.md",
    "assets",
    "eslint.config.*",
    "postcss.config.*",
    "tailwind.config.*",
)
WEB_PREVIEW_BUILD_COMMANDS = {
    "npm run build",
    "pnpm build",
    "yarn build",
    "next build",
}
WEB_INSTALL_OR_BUILD_COMMANDS = {
    "npm install",
    "npm run build",
    "pnpm install",
    "pnpm build",
    "yarn install",
    "yarn build",
    "next build",
}
WEB_PREVIEW_EXCLUDED_PROFILES = {"research_synthesis", "content_structuring", "asset_creation", "verification_task"}
WEB_SANITIZE_EXCLUDED_PROFILES = {"research_synthesis", "content_structuring", "verification_task"}
RUNTIME_EXISTING_STATE_MARKERS = (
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
RUNTIME_EXISTING_STATE_NOTE_MARKERS = (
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


@dataclass(frozen=True)
class TaskExecutionPolicy:
    task_profile: str
    project_adapter: str
    preview_provider: str
    docs_only_scope: bool
    is_tooling_setup: bool
    requires_runtime_scaffold: bool
    should_sanitize_generated_artifacts: bool
    supports_visual_preview: bool
    runtime_allowed_paths: tuple[str, ...]
    setup_allowed_paths: tuple[str, ...]


def _normalized_paths(items: Sequence[str]) -> list[str]:
    return [str(item).strip().lower() for item in items if str(item).strip()]


def _normalized_commands(items: Sequence[str]) -> list[str]:
    return [str(item).strip().lower() for item in items if str(item).strip()]


def _is_docs_only_scope(allowed_paths: Sequence[str], test_commands: Sequence[str]) -> bool:
    allowed = _normalized_paths(allowed_paths)
    tests = _normalized_commands(test_commands)
    if not allowed or not all(path.startswith("docs") for path in allowed):
        return False
    if not tests:
        return False
    return all(command.split(maxsplit=1)[0] in DOCS_ONLY_COMMANDS for command in tests)


def build_task_execution_policy(
    *,
    task_profile: str | None,
    project_adapter: str | None,
    title: str,
    description: str,
    allowed_paths: Sequence[str],
    test_commands: Sequence[str],
    execution_mode: str = "",
) -> TaskExecutionPolicy:
    normalized_execution_mode = str(execution_mode or "").strip()
    inferred_profile = infer_task_profile(
        execution_mode=normalized_execution_mode,
        allowed_paths=allowed_paths,
        test_commands=test_commands,
        title=title,
        description=description,
    )
    candidate_profile = str(task_profile or "").strip()
    if not candidate_profile or candidate_profile == DEFAULT_TASK_PROFILE:
        normalized_profile = normalize_task_profile(inferred_profile)
    else:
        normalized_profile = normalize_task_profile(candidate_profile, inferred_profile)
    normalized_adapter = normalize_project_adapter(project_adapter)
    adapter = get_project_adapter_definition(normalized_adapter)
    allowed = _normalized_paths(allowed_paths)
    tests = _normalized_commands(test_commands)
    text = f"{title}\n{description}".lower()
    docs_only_scope = _is_docs_only_scope(allowed, tests)

    has_tooling_scope = any(path in TOOLING_SCOPE_MARKERS for path in allowed)
    has_tooling_tests = any(any(marker in command for marker in ("lint", "format", "prettier", "eslint")) for command in tests)
    has_explicit_app_scope = any(path in APP_SCOPE_MARKERS for path in allowed)
    is_tooling_setup = normalized_profile == "environment_setup" or (has_tooling_scope and has_tooling_tests and not has_explicit_app_scope)

    is_web_like = adapter.preview_provider == "web"
    runtime_command = any(command in WEB_PREVIEW_BUILD_COMMANDS for command in tests)
    runtime_paths = any(path in RUNTIME_PATH_MARKERS for path in allowed)
    runtime_text = any(marker in text for marker in WEB_RUNTIME_TEXT_MARKERS)
    requires_runtime_scaffold = (
        is_web_like
        and not docs_only_scope
        and normalized_profile not in WEB_PREVIEW_EXCLUDED_PROFILES
        and (
            normalized_profile == "runtime_feature"
            or runtime_command
            or runtime_paths
            or runtime_text
        )
    )

    supports_visual_preview = is_web_like and normalized_profile == "runtime_feature"
    sanitize_text = any(marker in text for marker in WEB_SANITIZE_TEXT_MARKERS)
    sanitize_commands = any(command in {"npm run build", "pnpm build", "yarn build", "next build", "next export"} for command in tests)
    should_sanitize_generated_artifacts = (
        is_web_like
        and normalized_profile not in WEB_SANITIZE_EXCLUDED_PROFILES
        and (
            normalized_profile == "runtime_feature"
            or requires_runtime_scaffold
            or sanitize_text
            or sanitize_commands
        )
    )

    runtime_allowed_paths = WEB_RUNTIME_DEFAULT_ALLOWED_PATHS if requires_runtime_scaffold else ()
    setup_allowed_paths = WEB_SETUP_DEFAULT_ALLOWED_PATHS if (is_web_like and (requires_runtime_scaffold or is_tooling_setup)) else ()

    return TaskExecutionPolicy(
        task_profile=normalized_profile,
        project_adapter=normalized_adapter,
        preview_provider=adapter.preview_provider,
        docs_only_scope=docs_only_scope,
        is_tooling_setup=is_tooling_setup,
        requires_runtime_scaffold=requires_runtime_scaffold,
        should_sanitize_generated_artifacts=should_sanitize_generated_artifacts,
        supports_visual_preview=supports_visual_preview,
        runtime_allowed_paths=tuple(runtime_allowed_paths),
        setup_allowed_paths=tuple(setup_allowed_paths),
    )


def allows_runtime_existing_state_evidence(
    *,
    task_profile: str | None,
    project_adapter: str | None,
    criterion: str,
    notes: str,
) -> bool:
    if not str(notes or "").strip():
        return False
    adapter = get_project_adapter_definition(project_adapter)
    normalized_profile = normalize_task_profile(task_profile)
    if adapter.preview_provider != "web" or normalized_profile != "runtime_feature":
        return False
    combined = f"{criterion}\n{notes}".lower()
    return any(marker in combined for marker in RUNTIME_EXISTING_STATE_MARKERS) and any(
        marker in combined for marker in RUNTIME_EXISTING_STATE_NOTE_MARKERS
    )
