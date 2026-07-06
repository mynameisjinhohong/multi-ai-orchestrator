"""Adapter-specific execution strategies for paths, verification, and preview."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Callable, Dict, List, Optional, Sequence

from .models import SubtaskPlan
from .preview import frontend_package_dirs, frontend_preview_command_candidates
from .task_policy import TaskExecutionPolicy
from .task_profiles import normalize_project_adapter

FRONTEND_GENERATED_DIRECTORIES = (
    "node_modules",
    ".next",
    "out",
    "dist",
    "build",
    ".turbo",
    ".cache",
    "coverage",
)
FRONTEND_GITIGNORE_ENTRIES = tuple(f"{name}/" for name in FRONTEND_GENERATED_DIRECTORIES)
FRONTEND_PREVIEW_DESKTOP_NAME = "frontend-preview-desktop.png"
FRONTEND_PREVIEW_MOBILE_NAME = "frontend-preview-mobile.png"
FRONTEND_PREVIEW_METADATA_NAME = "frontend-preview.json"


class PathStrategy:
    def frontend_package_dirs(self, worktree_path: Path) -> List[Path]:
        return []

    def expand_allowed_path_zones(self, subtask: SubtaskPlan, policy: TaskExecutionPolicy) -> SubtaskPlan:
        return subtask

    def expand_scaffold_allowed_paths(self, subtask: SubtaskPlan, policy: TaskExecutionPolicy) -> SubtaskPlan:
        return subtask

    def expand_runtime_package_dirs(
        self,
        subtask: SubtaskPlan,
        worktree_path: Path,
        policy: TaskExecutionPolicy,
        package_dirs: List[Path],
    ) -> SubtaskPlan:
        return subtask

    def should_sanitize_generated_artifacts(
        self,
        subtask: SubtaskPlan,
        policy: TaskExecutionPolicy,
        package_dirs: List[Path],
    ) -> bool:
        return False

    def sanitize_generated_artifacts(
        self,
        subtask: SubtaskPlan,
        worktree_path: Path,
        policy: TaskExecutionPolicy,
    ) -> None:
        return None


class VerificationStrategy:
    def normalize_test_commands(
        self,
        subtask: SubtaskPlan,
        worktree_path: Path,
        *,
        package_script_value: Callable[[Path, str], Optional[str]],
        package_script_exists: Callable[[Path, str], bool],
    ) -> List[str]:
        return list(subtask.test_commands)

    def allows_runtime_existing_state_evidence(
        self,
        policy: TaskExecutionPolicy,
        criterion: str,
        notes: str,
    ) -> bool:
        return False


class PreviewStrategy:
    def supports_visual_preview(self, policy: TaskExecutionPolicy) -> bool:
        return False

    def capture_screenshots(
        self,
        *,
        subtask_key: str,
        subtask: SubtaskPlan,
        worktree_path: Path,
        artifacts_dir: Path,
        ensure_dependencies: bool,
        policy: TaskExecutionPolicy,
        package_dirs: List[Path],
        env: Dict[str, str],
        log_event: Callable[..., None],
        reserve_local_port: Callable[[], int],
        wait_for_preview_ready: Callable[[str, subprocess.Popen[str], int], bool],
        stop_preview_process: Callable[[subprocess.Popen[str]], None],
        playwright_screenshot: Callable[..., int],
    ) -> int:
        return 0


class NoOpPathStrategy(PathStrategy):
    pass


class NoOpVerificationStrategy(VerificationStrategy):
    pass


class NoOpPreviewStrategy(PreviewStrategy):
    pass


class WebPathStrategy(PathStrategy):
    def frontend_package_dirs(self, worktree_path: Path) -> List[Path]:
        return frontend_package_dirs(worktree_path, ignored={".git", *FRONTEND_GENERATED_DIRECTORIES})

    def expand_allowed_path_zones(self, subtask: SubtaskPlan, policy: TaskExecutionPolicy) -> SubtaskPlan:
        expanded = list(
            dict.fromkeys(
                path.strip()
                for path in [*subtask.allowed_paths, *subtask.task_scope.owned_paths]
                if path and path.strip()
            )
        )
        if not expanded:
            return subtask

        task_profile = (subtask.task_profile or "").strip()
        deliverable_type = (subtask.deliverable_type or "").strip().lower()
        text = f"{subtask.title}\n{subtask.description}".lower()

        def add(path: str) -> None:
            normalized = path.strip()
            if normalized and normalized not in expanded:
                expanded.append(normalized)

        def has_prefix(prefix: str) -> bool:
            normalized = prefix.rstrip("/")
            return any(path == normalized or path.startswith(f"{normalized}/") for path in expanded)

        def explicit_parent_dirs() -> List[str]:
            parents: List[str] = []
            for value in expanded:
                if any(token in value for token in ("*", "?", "[")):
                    continue
                path = Path(value)
                if path.name in {".gitignore", ".env.example", ".env.local", "README.md", "FOLDER_GUIDE.md", "PROJECT_CONTEXT.md"}:
                    parent = path.parent.as_posix()
                    if parent not in {"", "."} and parent not in parents:
                        parents.append(parent)
                    continue
                if path.suffix:
                    parent = path.parent.as_posix()
                    if parent not in {"", "."} and parent not in parents:
                        parents.append(parent)
            return parents

        for parent in explicit_parent_dirs():
            if parent.startswith(("docs/", "assets/", "workspace/assets/", "config/")):
                add(parent)

        has_docs_zone = has_prefix("docs") or any(path.endswith(".md") for path in expanded)
        has_assets_zone = has_prefix("assets") or has_prefix("workspace/assets")
        has_config_zone = has_prefix("config") or any(
            marker in path for path in expanded for marker in (".env", "prompt", "context")
        )

        if has_assets_zone:
            add("assets")
            add("workspace/assets")
            if task_profile == "asset_creation":
                add("FOLDER_GUIDE.md")
                add("docs/FOLDER_GUIDE.md")

        if has_docs_zone and task_profile in {"research_synthesis", "content_structuring", "environment_setup"}:
            add("docs")

        if has_docs_zone:
            add("FOLDER_GUIDE.md")
            add("docs/FOLDER_GUIDE.md")

        if (
            (has_docs_zone or has_assets_zone)
            and task_profile in {"research_synthesis", "content_structuring", "environment_setup"}
        ) or deliverable_type in {"asset_manifest", "art_resource_spec", "structured_document", "research_document"}:
            add("FOLDER_GUIDE.md")
            add("docs/FOLDER_GUIDE.md")

        if has_config_zone and task_profile == "environment_setup":
            add("config")
            add("config/llm")

        if ("folder_guide" in text or "project_context" in text or "폴더 가이드" in text or "구조" in text) and has_docs_zone:
            add("PROJECT_CONTEXT.md")

        if expanded == subtask.allowed_paths:
            return subtask
        return replace(subtask, allowed_paths=expanded)

    def expand_scaffold_allowed_paths(self, subtask: SubtaskPlan, policy: TaskExecutionPolicy) -> SubtaskPlan:
        normalized_paths = [path.strip() for path in subtask.allowed_paths if path.strip()]
        expanded = list(normalized_paths)
        deliverable_type = (subtask.deliverable_type or "").strip().lower()
        if subtask.task_profile == "content_structuring" and deliverable_type in {"asset_manifest", "art_resource_spec"}:
            for extra in ("FOLDER_GUIDE.md", "docs/FOLDER_GUIDE.md", "workspace/assets"):
                if extra not in expanded:
                    expanded.append(extra)
        for extra in [*policy.runtime_allowed_paths, *policy.setup_allowed_paths]:
            if extra not in expanded:
                expanded.append(extra)
        if expanded == subtask.allowed_paths:
            return subtask
        return replace(subtask, allowed_paths=expanded)

    def expand_runtime_package_dirs(
        self,
        subtask: SubtaskPlan,
        worktree_path: Path,
        policy: TaskExecutionPolicy,
        package_dirs: List[Path],
    ) -> SubtaskPlan:
        if not package_dirs:
            return subtask
        if not self.should_sanitize_generated_artifacts(subtask, policy, package_dirs) and not policy.is_tooling_setup:
            return subtask
        expanded = list(dict.fromkeys(path.strip() for path in subtask.allowed_paths if path.strip()))
        for package_dir in package_dirs:
            try:
                relative = package_dir.relative_to(worktree_path).as_posix()
            except ValueError:
                continue
            if relative in {"", "."}:
                continue
            if relative not in expanded:
                expanded.append(relative)
            if "README.md" in expanded:
                parent_readme = f"{Path(relative).parent.as_posix()}/README.md"
                if parent_readme not in {"./README.md", "README.md"} and parent_readme not in expanded:
                    expanded.append(parent_readme)
        if expanded == subtask.allowed_paths:
            return subtask
        return replace(subtask, allowed_paths=expanded)

    def should_sanitize_generated_artifacts(
        self,
        subtask: SubtaskPlan,
        policy: TaskExecutionPolicy,
        package_dirs: List[Path],
    ) -> bool:
        if policy.should_sanitize_generated_artifacts:
            return True
        return any(any((package_dir / name).exists() for name in FRONTEND_GENERATED_DIRECTORIES) for package_dir in package_dirs)

    def sanitize_generated_artifacts(
        self,
        subtask: SubtaskPlan,
        worktree_path: Path,
        policy: TaskExecutionPolicy,
    ) -> None:
        package_dirs = self.frontend_package_dirs(worktree_path)
        if not package_dirs:
            return
        if not self.should_sanitize_generated_artifacts(subtask, policy, package_dirs):
            return
        for package_dir in package_dirs:
            self._ensure_frontend_gitignore_entries(package_dir)
            for name in FRONTEND_GENERATED_DIRECTORIES:
                target = package_dir / name
                if not target.exists():
                    continue
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                else:
                    target.unlink(missing_ok=True)

    def _ensure_frontend_gitignore_entries(self, package_dir: Path) -> None:
        gitignore_path = package_dir / ".gitignore"
        existing_lines: List[str] = []
        if gitignore_path.exists():
            existing_lines = gitignore_path.read_text(encoding="utf-8").splitlines()
        existing_normalized = {line.strip() for line in existing_lines if line.strip()}
        additions = [entry for entry in FRONTEND_GITIGNORE_ENTRIES if entry not in existing_normalized]
        if not additions:
            return
        lines = list(existing_lines)
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend(additions)
        gitignore_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


class WebVerificationStrategy(VerificationStrategy):
    FRONTEND_EXISTING_STATE_MARKERS = (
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
    FRONTEND_EXISTING_STATE_NOTE_MARKERS = (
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

    def normalize_test_commands(
        self,
        subtask: SubtaskPlan,
        worktree_path: Path,
        *,
        package_script_value: Callable[[Path, str], Optional[str]],
        package_script_exists: Callable[[Path, str], bool],
    ) -> List[str]:
        return [
            self._normalize_test_command(command, worktree_path, package_script_value, package_script_exists)
            for command in subtask.test_commands
        ]

    def _normalize_test_command(
        self,
        command: str,
        worktree_path: Path,
        package_script_value: Callable[[Path, str], Optional[str]],
        package_script_exists: Callable[[Path, str], bool],
    ) -> str:
        stripped = command.strip()
        lowered = stripped.lower()
        if lowered == "npm run lint":
            lint_script = package_script_value(worktree_path, "lint")
            if lint_script and lint_script.strip().lower() == "next lint":
                return "./node_modules/.bin/eslint src/"
        package_check_equivalents = {
            "npm run format": "npm run format:check",
            "pnpm format": "pnpm format:check",
            "yarn format": "yarn format:check",
            "bun run format": "bun run format:check",
        }
        replacement = package_check_equivalents.get(lowered)
        if replacement and package_script_exists(worktree_path, "format:check"):
            return replacement
        if "prettier" in lowered and "--write" in lowered:
            return re.sub(r"--write\\b", "--check", stripped, flags=re.IGNORECASE)
        return command

    def allows_runtime_existing_state_evidence(
        self,
        policy: TaskExecutionPolicy,
        criterion: str,
        notes: str,
    ) -> bool:
        if not notes.strip():
            return False
        if policy.task_profile != "runtime_feature":
            return False
        combined = f"{criterion}\n{notes}".lower()
        return any(marker in combined for marker in self.FRONTEND_EXISTING_STATE_MARKERS) and any(
            marker in combined for marker in self.FRONTEND_EXISTING_STATE_NOTE_MARKERS
        )


class WebPreviewStrategy(PreviewStrategy):
    def supports_visual_preview(self, policy: TaskExecutionPolicy) -> bool:
        return policy.supports_visual_preview

    def capture_screenshots(
        self,
        *,
        subtask_key: str,
        subtask: SubtaskPlan,
        worktree_path: Path,
        artifacts_dir: Path,
        ensure_dependencies: bool,
        policy: TaskExecutionPolicy,
        package_dirs: List[Path],
        env: Dict[str, str],
        log_event: Callable[..., None],
        reserve_local_port: Callable[[], int],
        wait_for_preview_ready: Callable[[str, subprocess.Popen[str], int], bool],
        stop_preview_process: Callable[[subprocess.Popen[str]], None],
        playwright_screenshot: Callable[[str, Path, Dict[str, str], Optional[str], Optional[str]], int],
    ) -> int:
        if not self.supports_visual_preview(policy):
            return 0
        if not package_dirs:
            return 0
        package_dir = package_dirs[0]
        desktop_path = artifacts_dir / FRONTEND_PREVIEW_DESKTOP_NAME
        mobile_path = artifacts_dir / FRONTEND_PREVIEW_MOBILE_NAME
        metadata_path = artifacts_dir / FRONTEND_PREVIEW_METADATA_NAME
        if desktop_path.exists() and mobile_path.exists():
            return 2
        install_result: Optional[subprocess.CompletedProcess[str]] = None
        try:
            if ensure_dependencies and not (package_dir / "node_modules").exists():
                install_result = subprocess.run(
                    ["npm", "install"],
                    cwd=str(package_dir),
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=300,
                )
                if install_result.returncode != 0:
                    log_event(
                        "frontend_preview_capture",
                        "failed",
                        "스크린샷 생성을 위한 npm install이 실패했습니다.",
                        subtask_key=subtask_key,
                        details={"stdout": install_result.stdout[-2000:], "stderr": install_result.stderr[-2000:]},
                    )
                    return 0
            port = reserve_local_port()
            url = f"http://127.0.0.1:{port}"
            command_candidates = frontend_preview_command_candidates(package_dir, port)
            stdout_log = artifacts_dir / "preview_server_stdout.txt"
            stderr_log = artifacts_dir / "preview_server_stderr.txt"
            captured = 0
            for command in command_candidates:
                process: Optional[subprocess.Popen[str]] = None
                stdout_handle = open(stdout_log, "a", encoding="utf-8")
                stderr_handle = open(stderr_log, "a", encoding="utf-8")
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
                    if not wait_for_preview_ready(url, process, timeout_seconds=45):
                        continue
                    captured += playwright_screenshot(url, desktop_path, env, device=None, viewport="1440,1024")
                    captured += playwright_screenshot(url, mobile_path, env, device="iPhone 13", viewport=None)
                    if captured:
                        metadata_path.write_text(
                            json.dumps(
                                {
                                    "subtask_key": subtask_key,
                                    "url": url,
                                    "package_dir": str(package_dir),
                                    "captured_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
                                    "screenshots": {
                                        "desktop": str(desktop_path) if desktop_path.exists() else "",
                                        "mobile": str(mobile_path) if mobile_path.exists() else "",
                                    },
                                },
                                ensure_ascii=False,
                                indent=2,
                            ),
                            encoding="utf-8",
                        )
                        log_event(
                            "frontend_preview_capture",
                            "completed",
                            "프런트엔드 미리보기 스크린샷을 생성했습니다.",
                            subtask_key=subtask_key,
                            details={"captured": captured, "package_dir": str(package_dir)},
                        )
                        return captured
                finally:
                    stdout_handle.close()
                    stderr_handle.close()
                    if process is not None:
                        stop_preview_process(process)
            if install_result is not None:
                log_event(
                    "frontend_preview_capture",
                    "failed",
                    "프런트엔드 미리보기 서버를 띄우지 못해 스크린샷을 생성하지 못했습니다.",
                    subtask_key=subtask_key,
                    details={"package_dir": str(package_dir)},
                )
            return 0
        except Exception as exc:
            log_event(
                "frontend_preview_capture",
                "failed",
                "프런트엔드 미리보기 스크린샷 생성이 실패했지만 본 작업은 계속 진행합니다.",
                subtask_key=subtask_key,
                details={"error": str(exc), "package_dir": str(package_dir)},
            )
            return 0


@dataclass(frozen=True)
class AdapterStrategyBundle:
    path: PathStrategy
    verification: VerificationStrategy
    preview: PreviewStrategy


def resolve_adapter_strategies(project_adapter: str | None) -> AdapterStrategyBundle:
    normalized = normalize_project_adapter(project_adapter)
    if normalized in {"web_app", "static_site"}:
        return AdapterStrategyBundle(
            path=WebPathStrategy(),
            verification=WebVerificationStrategy(),
            preview=WebPreviewStrategy(),
        )
    return AdapterStrategyBundle(
        path=NoOpPathStrategy(),
        verification=NoOpVerificationStrategy(),
        preview=NoOpPreviewStrategy(),
    )
