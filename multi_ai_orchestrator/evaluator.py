"""Deterministic evaluation gate for Claude-produced changes."""

from __future__ import annotations

import fnmatch
from pathlib import Path
import re
from typing import Dict, List, Sequence

from .models import EvaluationResult, SubtaskPlan, TestCommandResult, WorkerReport
from .project_direction import (
    PROJECT_DIRECTION_PATH,
    normalize_project_context_path,
    validate_project_direction,
)
from .task_policy import build_task_execution_policy
from .task_strategies import resolve_adapter_strategies

NOTE_ONLY_EVIDENCE_MARKERS = (
    "남아 있지 않",
    "없다",
    "비어 있",
    "제거되",
    "정리되",
    "does not remain",
    "no longer",
    "is removed",
    "are removed",
)

EXISTING_STATE_EVIDENCE_MARKERS = (
    "모여 있",
    "이동되어 있",
    "이동되었",
    "분리된",
    "분리 배치",
    "위치",
    "배치",
    "정리되",
    "보존",
    "유지",
    "exists",
    "located",
    "moved",
    "organized",
    "preserved",
    "retained",
    "kept",
)

TRANSIENT_GENERATED_PATH_PREFIXES = (
    "node_modules/",
    ".next/",
    "out/",
    "dist/",
    "build/",
    ".turbo/",
    ".cache/",
    "coverage/",
)

GIT_SYNC_CRITERION_MARKERS = (
    "git fetch",
    "fetch origin",
    "기본 브랜치",
    "base branch",
    "merge",
    "rebase",
    "ancestor",
    "conflict",
    "충돌",
    "최신",
    "up to date",
    "already up to date",
    "동등",
    "equal",
    "sync",
)

ASSET_PRESERVATION_MARKERS = (
    "png",
    "json",
    "sidecar",
    "background",
    "decor",
    "배경",
    "장식",
    "자산",
    "사이드카",
)

ASSET_PRESERVATION_STATE_MARKERS = (
    "보존",
    "유지",
    "교체",
    "검증",
    "preserved",
    "retained",
    "kept",
    "verified",
)


def _is_allowed(path: str, allowed_paths: Sequence[str]) -> bool:
    if not allowed_paths:
        return True
    normalized = [str(item or "").strip() for item in allowed_paths]
    if any(item in {"", ".", "./", "/"} for item in normalized):
        return True

    def matches(allowed: str) -> bool:
        if not allowed:
            return False
        if any(token in allowed for token in ("*", "?", "[")):
            return fnmatch.fnmatch(path, allowed)
        return path == allowed or path.startswith(f"{allowed.rstrip('/')}/")

    if path.endswith(".codex-image.json"):
        base_path = path[: -len(".codex-image.json")]
        if any(matches(allowed) or fnmatch.fnmatch(base_path, allowed) for allowed in normalized):
            return True
    return any(matches(allowed) for allowed in normalized)


def _criterion_allows_note_only_evidence(criterion: str, notes: str) -> bool:
    if not notes.strip():
        return False
    lowered = criterion.lower()
    return any(marker in lowered for marker in NOTE_ONLY_EVIDENCE_MARKERS)


def _criterion_allows_existing_state_evidence(criterion: str, notes: str) -> bool:
    if not notes.strip():
        return False
    lowered = criterion.lower()
    return any(marker in lowered for marker in EXISTING_STATE_EVIDENCE_MARKERS)


class DeterministicEvaluator:
    def evaluate(
        self,
        subtask: SubtaskPlan,
        report: WorkerReport,
        changed_files: List[str],
        test_results: List[TestCommandResult],
        repo_root: Path | None = None,
        project_adapter: str | None = None,
        direction_changed_files: Sequence[str] | None = None,
    ) -> EvaluationResult:
        reasons: List[str] = []
        changed_set = set(changed_files)
        policy = build_task_execution_policy(
            task_profile=subtask.task_profile,
            project_adapter=project_adapter,
            title=subtask.title,
            description=subtask.description,
            allowed_paths=subtask.allowed_paths,
            test_commands=subtask.test_commands,
            execution_mode=subtask.execution_mode,
        )
        strategy_bundle = resolve_adapter_strategies(project_adapter)
        git_sync_noop_success = self._git_sync_noop_success(subtask, report, changed_files, test_results)
        failed_tests = [
            item.command
            for item in test_results
            if item.exit_code != 0
            and not self._is_conflict_marker_check_success(item.command, item.exit_code, item.stdout, item.stderr)
        ]
        if failed_tests:
            reasons.append("One or more test commands failed: " + ", ".join(failed_tests))
        expected_commands = set(subtask.test_commands)
        actual_commands = {item.command for item in test_results}
        missing_commands = sorted(expected_commands - actual_commands)
        if missing_commands:
            reasons.append("Required test commands were not executed: " + ", ".join(missing_commands))
        evidence_artifacts = self._collect_evidence_artifacts(report, changed_files, repo_root)
        evidence_artifact_map = {item["criterion"]: item for item in evidence_artifacts if item.get("criterion")}
        existing_state_only_success = self._all_criteria_satisfied_by_existing_state(
            subtask=subtask,
            report=report,
            changed_set=changed_set,
            repo_root=repo_root,
            policy=policy,
            strategy_bundle=strategy_bundle,
        )
        artifact_only_success = all(
            criterion in evidence_artifact_map and bool(evidence_artifact_map[criterion].get("files"))
            for criterion in subtask.acceptance_criteria
        ) if subtask.acceptance_criteria else False
        if report.status != "completed":
            reasons.append("Claude reported the task as blocked.")
        if not changed_files and not git_sync_noop_success and not (
            (existing_state_only_success or artifact_only_success) and not failed_tests and not missing_commands
        ):
            reasons.append("No repository changes were produced.")
        reasons.extend(self._outside_allowed_path_reasons(changed_files, subtask.allowed_paths))
        evidence_map = {item.criterion: item for item in report.completed_criteria}
        for criterion in subtask.acceptance_criteria:
            evidence = evidence_map.get(criterion)
            artifact = evidence_artifact_map.get(criterion)
            if evidence is None:
                if artifact and artifact.get("files"):
                    continue
                reasons.append(f"Acceptance criterion missing evidence: {criterion}")
                continue
            evidence_files = evidence.evidence_files
            if not evidence_files:
                if artifact and artifact.get("files"):
                    continue
                if (
                    (git_sync_noop_success or self._criterion_has_passing_git_sync_test(criterion, test_results))
                    and self._criterion_allows_git_sync_test_only_evidence(criterion, evidence.notes)
                ):
                    continue
                if _criterion_allows_note_only_evidence(criterion, evidence.notes):
                    continue
                reasons.append(f"Acceptance criterion missing evidence: {criterion}")
                continue
            for evidence_file in evidence_files:
                if evidence_file not in changed_set:
                    if (
                        repo_root is not None
                        and (
                            _criterion_allows_existing_state_evidence(criterion, evidence.notes)
                            or strategy_bundle.verification.allows_runtime_existing_state_evidence(
                                policy,
                                criterion,
                                evidence.notes,
                            )
                        )
                        and (repo_root / evidence_file).exists()
                    ):
                        continue
                    reasons.append(
                        f"Criterion evidence file was not actually changed: {criterion} -> {evidence_file}"
                    )
        if set(report.changed_files) != changed_set:
            reasons.append("Claude-reported changed_files did not match git status output.")
        if repo_root is not None:
            direction_changed_set = (
                {str(path or "").strip() for path in direction_changed_files if str(path or "").strip()}
                if direction_changed_files is not None
                else changed_set
            )
            reasons.extend(self._project_direction_reasons(report, direction_changed_set, repo_root, subtask))
        return EvaluationResult(
            passed=not reasons,
            verdict="approved" if not reasons else "blocked",
            reasons=reasons or ["All deterministic checks passed."],
            changed_files=changed_files,
            test_results=test_results,
            evidence_artifacts=evidence_artifacts,
        )

    def _collect_evidence_artifacts(
        self,
        report: WorkerReport,
        changed_files: List[str],
        repo_root: Path | None,
    ) -> List[Dict[str, object]]:
        artifacts: List[Dict[str, object]] = []
        for evidence in report.completed_criteria:
            files = self._asset_preservation_evidence_files(
                evidence.criterion,
                evidence.notes,
                changed_files,
                repo_root,
            )
            if not files:
                continue
            source = "changed_files" if any(path in changed_files for path in files) else "existing_state"
            artifacts.append(
                {
                    "criterion": evidence.criterion,
                    "kind": "asset_preservation",
                    "source": source,
                    "files": files,
                }
            )
        return artifacts

    def _asset_preservation_evidence_files(
        self,
        criterion: str,
        notes: str,
        changed_files: List[str],
        repo_root: Path | None,
    ) -> List[str]:
        combined = f"{criterion}\n{notes}".lower()
        if not any(marker in combined for marker in ASSET_PRESERVATION_MARKERS):
            return []
        if not any(marker in combined for marker in ASSET_PRESERVATION_STATE_MARKERS):
            return []
        ordered: List[str] = []
        seen: set[str] = set()

        def add(path: str) -> None:
            normalized = str(path or "").strip().replace("\\", "/")
            if not normalized or normalized in seen:
                return
            seen.add(normalized)
            ordered.append(normalized)

        pngs = [
            str(path).strip().replace("\\", "/")
            for path in changed_files
            if str(path).strip().lower().endswith(".png")
        ]
        sidecars = {
            str(path).strip().replace("\\", "/")
            for path in changed_files
            if str(path).strip().lower().endswith(".png.codex-image.json")
        }
        for png in pngs:
            add(png)
            sidecar = f"{png}.codex-image.json"
            if sidecar in sidecars:
                add(sidecar)
        if ordered:
            return ordered
        if repo_root is None:
            return []
        for root in (repo_root / "workspace" / "assets", repo_root / "assets"):
            if not root.exists():
                continue
            for png in sorted(root.rglob("*.png")):
                sidecar = Path(f"{png}.codex-image.json")
                if not sidecar.exists():
                    continue
                try:
                    add(png.relative_to(repo_root).as_posix())
                    add(sidecar.relative_to(repo_root).as_posix())
                except ValueError:
                    continue
                if len(ordered) >= 8:
                    return ordered
        return ordered

    def _all_criteria_satisfied_by_existing_state(
        self,
        *,
        subtask: SubtaskPlan,
        report: WorkerReport,
        changed_set: set[str],
        repo_root: Path | None,
        policy,
        strategy_bundle,
    ) -> bool:
        if repo_root is None:
            return False
        evidence_map = {item.criterion: item for item in report.completed_criteria}
        if not evidence_map:
            return False
        for criterion in subtask.acceptance_criteria:
            evidence = evidence_map.get(criterion)
            if evidence is None or not evidence.evidence_files:
                return False
            for evidence_file in evidence.evidence_files:
                if evidence_file in changed_set:
                    return False
                if not (repo_root / evidence_file).exists():
                    return False
                if not (
                    _criterion_allows_existing_state_evidence(criterion, evidence.notes)
                    or strategy_bundle.verification.allows_runtime_existing_state_evidence(
                        policy,
                        criterion,
                        evidence.notes,
                    )
                ):
                    return False
        return True

    def _git_sync_noop_success(
        self,
        subtask: SubtaskPlan,
        report: WorkerReport,
        changed_files: List[str],
        test_results: List[TestCommandResult],
    ) -> bool:
        if report.status != "completed" or changed_files:
            return False
        task_text = "\n".join(
            [
                subtask.title,
                subtask.description,
                *subtask.acceptance_criteria,
                *subtask.test_commands,
            ]
        ).lower()
        if not any(marker in task_text for marker in ("git merge", "git rebase", "merge-base --is-ancestor", "origin/")):
            return False
        if not test_results:
            return False
        fetch_ok = False
        ancestor_ok = False
        conflict_free_ok = False
        branch_equal_ok = False
        for result in test_results:
            command = str(result.command or "").strip().lower()
            stdout = str(result.stdout or "").strip().lower()
            stderr = str(result.stderr or "").strip().lower()
            try:
                exit_code = int(result.exit_code)
            except (TypeError, ValueError):
                return False
            if exit_code != 0 and not self._is_conflict_marker_check_success(command, exit_code, stdout, stderr):
                return False
            combined = f"{command}\n{stdout}\n{stderr}"
            if command.startswith("git fetch origin") or " git fetch origin" in f" {command}":
                fetch_ok = True
            if "merge-base --is-ancestor" in command:
                ancestor_ok = True
            if self._is_conflict_marker_check_success(command, exit_code, stdout, stderr):
                conflict_free_ok = True
            if self._is_branch_equality_check(command, stdout, stderr):
                branch_equal_ok = True
            if "already up to date" in combined:
                # Merge/rebase no-op alone is not sufficient, but it is useful corroborating evidence.
                continue
        return fetch_ok and ancestor_ok and conflict_free_ok and branch_equal_ok

    def _criterion_allows_git_sync_test_only_evidence(self, criterion: str, notes: str) -> bool:
        searchable = f"{criterion}\n{notes}".lower()
        return any(marker in searchable for marker in GIT_SYNC_CRITERION_MARKERS)

    def _criterion_has_passing_git_sync_test(
        self,
        criterion: str,
        test_results: Sequence[TestCommandResult],
    ) -> bool:
        lowered = criterion.lower()
        for result in test_results:
            command = str(result.command or "").strip().lower()
            stdout = str(result.stdout or "").strip().lower()
            stderr = str(result.stderr or "").strip().lower()
            try:
                exit_code = int(result.exit_code)
            except (TypeError, ValueError):
                continue
            if "fetch" in lowered and "git fetch" in command and exit_code == 0:
                return True
            if "ancestor" in lowered or "조상" in lowered or "merge-base" in lowered:
                if "merge-base --is-ancestor" in command and exit_code == 0:
                    return True
            if "merge" in lowered or "rebase" in lowered or "반영" in lowered:
                if ("git merge" in command or "git rebase" in command) and exit_code == 0:
                    return True
            if "conflict" in lowered or "충돌" in lowered or "<<<<<<<" in lowered or ">>>>>>>" in lowered:
                if self._is_conflict_marker_check_success(command, exit_code, stdout, stderr):
                    return True
        return False

    def _is_conflict_marker_check_command(self, command: str) -> bool:
        if any(token in command for token in ("<<<<<<<", ">>>>>>>", "=======", "conflict marker", "충돌 마커")):
            return True
        if "rg " in command or "grep " in command:
            if "conflict" in command or "<<<<<<<" in command or ">>>>>>>" in command or "=======" in command:
                return True
        return False

    def _is_conflict_marker_check_success(self, command: str, exit_code: int, stdout: str, stderr: str) -> bool:
        if not self._is_conflict_marker_check_command(command):
            return False
        if stdout.strip() or stderr.strip():
            return False
        return exit_code in {0, 1}

    def _is_branch_equality_check(self, command: str, stdout: str, stderr: str) -> bool:
        if "diff --quiet" in command and "origin/" in command and "head" in command:
            return True
        if "rev-list --left-right --count" in command and "origin/" in command and "head" in command:
            normalized = stdout.strip()
            return normalized in {"0\t0", "0 0"}
        if "already up to date" in stdout or "already up to date" in stderr:
            return True
        if re.fullmatch(r"0\s+0", stdout.strip()):
            return True
        return False

    def _project_direction_reasons(
        self,
        report: WorkerReport,
        changed_files: set[str],
        repo_root: Path,
        subtask: SubtaskPlan,
    ) -> List[str]:
        direction_path = repo_root / PROJECT_DIRECTION_PATH
        if not direction_path.is_file():
            return []

        reasons = validate_project_direction(repo_root)
        consumed_context = {
            normalize_project_context_path(path)
            for path in report.consumed_context
        }
        if PROJECT_DIRECTION_PATH not in consumed_context:
            reasons.append(
                f"Worker did not report consuming canonical context: {PROJECT_DIRECTION_PATH}"
            )
        if report.direction_impact == "none":
            reasons.append(
                f"Worker did not classify direction impact while {PROJECT_DIRECTION_PATH} exists."
            )
        if report.direction_impact == "conflict":
            reasons.append("Worker reported an unresolved conflict with the canonical project direction.")
        if report.direction_impact == "updated" and not report.direction_notes.strip():
            reasons.append("direction_impact=updated requires direction_notes.")

        direction_changed = PROJECT_DIRECTION_PATH in changed_files
        if direction_changed and report.direction_impact != "updated":
            if not self._allows_aligned_project_direction_preservation(report, subtask):
                reasons.append(
                    f"{PROJECT_DIRECTION_PATH} changed without direction_impact=updated."
                )
        if not direction_changed and report.direction_impact == "updated":
            reasons.append(
                f"direction_impact=updated was reported but {PROJECT_DIRECTION_PATH} did not change."
            )
        return reasons

    def _allows_aligned_project_direction_preservation(
        self,
        report: WorkerReport,
        subtask: SubtaskPlan,
    ) -> bool:
        if report.direction_impact != "aligned":
            return False
        text = " ".join(
            [
                subtask.title,
                subtask.description,
                " ".join(subtask.acceptance_criteria),
                report.summary,
                report.direction_notes,
            ]
        ).lower()
        sync_markers = (
            "merge",
            "rebase",
            "conflict",
            "충돌",
            "병합",
            "동기화",
            "sync",
            "origin/",
            "기본 브랜치",
            "base branch",
        )
        preservation_markers = (
            "preserve",
            "preserved",
            "retained",
            "kept",
            "existing",
            "prior",
            "previous",
            "보존",
            "유지",
            "기존",
            "이전",
            "선행",
        )
        return any(marker in text for marker in sync_markers) and any(
            marker in text for marker in preservation_markers
        )

    def _outside_allowed_path_reasons(self, changed_files: List[str], allowed_paths: Sequence[str]) -> List[str]:
        disallowed = [path for path in changed_files if not _is_allowed(path, allowed_paths)]
        if not disallowed:
            return []
        transient_counts: Dict[str, int] = {}
        explicit: List[str] = []
        for path in disallowed:
            matched_prefix = next((prefix for prefix in TRANSIENT_GENERATED_PATH_PREFIXES if path.startswith(prefix)), None)
            if matched_prefix is not None:
                transient_counts[matched_prefix] = transient_counts.get(matched_prefix, 0) + 1
                continue
            explicit.append(path)
        reasons: List[str] = []
        if transient_counts:
            summary = ", ".join(f"{prefix} ({count} files)" for prefix, count in sorted(transient_counts.items()))
            reasons.append(
                "Generated files outside allowed paths: "
                + summary
                + ". Ensure build/install artifacts are ignored or .gitignore is included in the task scope."
            )
        for path in explicit[:20]:
            reasons.append(f"Changed file outside allowed paths: {path}")
        remaining = len(explicit) - min(len(explicit), 20)
        if remaining > 0:
            reasons.append(f"Changed file outside allowed paths: 외 {remaining}개 파일")
        return reasons
