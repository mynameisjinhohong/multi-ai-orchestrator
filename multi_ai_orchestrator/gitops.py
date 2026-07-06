"""Git and worktree helpers."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Sequence

from .exceptions import CommandError, RetriableIntegrationError
from .models import TestCommandResult

SHELL_OPERATOR_TOKENS = {"|", "||", "&&", ";", "<", ">", ">>", "&"}
SAFE_CHAIN_OPERATORS = {"||", "&&"}
SAFE_CHAIN_GIT_SUBCOMMANDS = {"fetch", "merge", "rebase", "merge-base", "status", "diff"}
SAFE_PIPE_COMMANDS = {"rg", "grep"}
PACKAGE_MANAGER_BINARIES = {"npm", "pnpm", "yarn", "bun"}
CODEX_RESOURCE_DIR = "/Applications/Codex.app/Contents/Resources"
PREFERRED_EXECUTABLE_DIRS = [
    "/opt/homebrew/bin",
    "/opt/homebrew/sbin",
    "/usr/local/bin",
    "/usr/local/sbin",
    "/usr/bin",
    "/bin",
    "/usr/sbin",
    "/sbin",
    CODEX_RESOURCE_DIR,
]
KNOWN_EXECUTABLE_FALLBACKS = {
    "rg": [str(Path(CODEX_RESOURCE_DIR) / "rg")],
}
PACKAGE_BUILD_RETRY_MARKERS = (
    "npm has a bug related to optional dependencies",
    "Cannot find module @rollup/rollup-",
)
REMOTE_GIT_COMMANDS = {"fetch", "push"}
GIT_TRANSIENT_NETWORK_ERROR_MARKERS = (
    "connection reset by peer",
    "recv failure",
    "could not resolve host",
    "failed to connect",
    "connection refused",
    "network is unreachable",
    "operation timed out",
    "connection timed out",
    "remote end hung up unexpectedly",
    "early eof",
    "rpc failed",
    "ssl",
    "tls",
    "http/2 stream",
)


@dataclass
class GitCommandResult:
    stdout: str
    stderr: str
    exit_code: int


def build_execution_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(base_env or os.environ)
    current_path = env.get("PATH", "")
    merged: List[str] = []
    for entry in [*PREFERRED_EXECUTABLE_DIRS, *current_path.split(":")]:
        normalized = entry.strip()
        if not normalized or normalized in merged:
            continue
        merged.append(normalized)
    env["PATH"] = ":".join(merged)
    return env


def resolve_executable(binary: str, execution_env: dict[str, str]) -> str | None:
    resolved = shutil.which(binary, path=execution_env.get("PATH", ""))
    if resolved:
        return resolved
    for candidate in KNOWN_EXECUTABLE_FALLBACKS.get(binary, []):
        candidate_path = Path(candidate)
        if candidate_path.is_file() and os.access(candidate_path, os.X_OK):
            return str(candidate_path)
    return None


def sanitize_branch_component(value: str) -> str:
    cleaned = "".join(char.lower() if char.isalnum() else "-" for char in value)
    cleaned = "-".join(filter(None, cleaned.split("-")))
    return cleaned[:48] or "task"


class GitWorktreeManager:
    def __init__(
        self,
        repo_root: Path,
        worktree_root: Path,
        remote: str,
        allow_shell_test_commands: bool = False,
        retry_attempts: int = 3,
        retry_backoff_seconds: float = 2.0,
    ) -> None:
        self.repo_root = repo_root
        self.worktree_root = worktree_root
        self.remote = remote
        self.allow_shell_test_commands = allow_shell_test_commands
        self.retry_attempts = max(1, retry_attempts)
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)

    def ensure_repo(self) -> None:
        self._run_git(["rev-parse", "--is-inside-work-tree"], cwd=self.repo_root)

    def worktree_path_for(self, branch_name: str) -> Path:
        return self.worktree_root / branch_name.replace("/", "__")

    def reference_snapshot_path_for(self, base_branch: str) -> Path:
        return self.worktree_root / f"__reference__{sanitize_branch_component(base_branch)}"

    def reference_workspace_path_for(self, base_branch: str, reference_workspace_root: Path) -> Path:
        return reference_workspace_root / sanitize_branch_component(base_branch)

    def prepare_worktree(self, branch_name: str, base_branch: str, *, reset_to_base: bool = False) -> Path:
        self.worktree_root.mkdir(parents=True, exist_ok=True)
        self._fetch_remote()
        self._run_git(["worktree", "prune"], cwd=self.repo_root)
        worktree_path = self.worktree_path_for(branch_name)
        if worktree_path.exists():
            self._reset_existing_worktree(worktree_path, branch_name)
        start_ref = (
            f"{self.remote}/{base_branch}"
            if reset_to_base or not self._remote_branch_exists(branch_name)
            else f"{self.remote}/{branch_name}"
        )
        try:
            self._run_git(
                ["worktree", "add", "-B", branch_name, str(worktree_path), start_ref],
                cwd=self.repo_root,
            )
        except CommandError as exc:
            message = str(exc)
            if "already exists" not in message or not worktree_path.exists():
                raise
            self._reset_existing_worktree(worktree_path, branch_name)
            self._run_git(
                ["worktree", "add", "-B", branch_name, str(worktree_path), start_ref],
                cwd=self.repo_root,
            )
        return worktree_path

    def discard_worktree(self, branch_name: str) -> None:
        worktree_path = self.worktree_path_for(branch_name)
        if worktree_path.exists():
            self._reset_existing_worktree(worktree_path, branch_name)
            return
        self._run_git(["worktree", "prune"], cwd=self.repo_root)
        branch_exists = self._run_git(["branch", "--list", branch_name], cwd=self.repo_root).stdout
        if branch_exists.strip():
            self._run_git(["branch", "-D", branch_name], cwd=self.repo_root)

    def prepare_reference_snapshot(self, base_branch: str) -> Path:
        self.worktree_root.mkdir(parents=True, exist_ok=True)
        self._fetch_remote()
        self._run_git(["worktree", "prune"], cwd=self.repo_root)
        snapshot_path = self.reference_snapshot_path_for(base_branch)
        if snapshot_path.exists():
            self._remove_detached_worktree(snapshot_path)
        self._run_git(
            ["worktree", "add", "--detach", str(snapshot_path), f"{self.remote}/{base_branch}"],
            cwd=self.repo_root,
        )
        return snapshot_path

    def prepare_reference_workspace(
        self,
        *,
        base_branch: str,
        reference_workspace_root: Path,
        overlay_entries: Sequence[tuple[str, Path]] = (),
    ) -> Path:
        snapshot_path = self.prepare_reference_snapshot(base_branch)
        reference_workspace_root.mkdir(parents=True, exist_ok=True)
        workspace_path = self.reference_workspace_path_for(base_branch, reference_workspace_root)
        self._reset_reference_workspace(workspace_path)
        shutil.copytree(
            snapshot_path,
            workspace_path,
            ignore=shutil.ignore_patterns(".git"),
        )
        for relative_path, source_path in overlay_entries:
            destination = workspace_path / relative_path
            if source_path.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
                shutil.copytree(source_path, destination, dirs_exist_ok=True)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source_path, destination)
        return workspace_path

    def changed_files(self, cwd: Path) -> List[str]:
        result = self._run_git(["status", "--porcelain", "--untracked-files=all"], cwd=cwd)
        files: List[str] = []
        for line in result.stdout.splitlines():
            if not line.strip():
                continue
            path = line[3:]
            if " -> " in path:
                path = path.split(" -> ", 1)[1]
            files.append(path.strip())
        return files

    def changed_files_against(self, cwd: Path, ref: str) -> List[str]:
        result = self._run_git(["diff", "--name-only", f"{ref}...HEAD"], cwd=cwd)
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]

    def changed_files_from_ref(self, cwd: Path, ref: str) -> List[str]:
        result = self._run_git(["diff", "--name-only", ref, "--"], cwd=cwd)
        files = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        untracked = self._run_git(["ls-files", "--others", "--exclude-standard"], cwd=cwd)
        for line in untracked.stdout.splitlines():
            path = line.strip()
            if path and path not in files:
                files.append(path)
        return files

    def restore_paths(self, cwd: Path, paths: Iterable[str]) -> None:
        unique_paths: List[str] = []
        for path in paths:
            normalized = str(path or "").strip()
            if normalized and normalized not in unique_paths:
                unique_paths.append(normalized)
        for relative_path in unique_paths:
            if self._is_tracked_path(cwd, relative_path):
                self._run_git(["restore", "--source=HEAD", "--staged", "--worktree", "--", relative_path], cwd=cwd)
                continue
            target = (cwd / relative_path).resolve()
            try:
                target.relative_to(cwd.resolve())
            except ValueError:
                continue
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            else:
                target.unlink(missing_ok=True)

    def diff(self, cwd: Path) -> str:
        return self._run_git(["diff", "--binary"], cwd=cwd).stdout

    def diff_against(self, cwd: Path, ref: str) -> str:
        return self._run_git(["diff", "--binary", f"{ref}...HEAD"], cwd=cwd).stdout

    def diff_from_ref(self, cwd: Path, ref: str) -> str:
        return self._run_git(["diff", "--binary", ref, "--"], cwd=cwd).stdout

    def add_and_commit(self, cwd: Path, message: str) -> None:
        if not self.changed_files(cwd):
            raise CommandError("No changes to commit")
        self._run_git(["add", "-A"], cwd=cwd)
        self._run_git(["commit", "-m", message], cwd=cwd)

    def push_branch(self, cwd: Path, branch_name: str, force_with_lease: bool = False) -> None:
        command = ["push", "--set-upstream", self.remote, branch_name]
        if force_with_lease:
            command.insert(1, "--force-with-lease")
        self._run_git(command, cwd=cwd)

    def ensure_clean(self, cwd: Path) -> None:
        if self.changed_files(cwd):
            raise CommandError(f"Worktree is not clean after commit: {cwd}")

    def is_ancestor(self, cwd: Path, ancestor_ref: str, descendant_ref: str = "HEAD") -> bool:
        result = subprocess.run(
            ["git", "merge-base", "--is-ancestor", ancestor_ref, descendant_ref],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            env=self._execution_env(),
        )
        if result.returncode == 0:
            return True
        if result.returncode == 1:
            return False
        raise CommandError(
            f"git merge-base --is-ancestor {ancestor_ref} {descendant_ref} failed: {result.stderr.rstrip()}"
        )

    def run_commands(self, cwd: Path, commands: Iterable[str]) -> List[TestCommandResult]:
        results: List[TestCommandResult] = []
        for command in commands:
            completed = self._skip_missing_directory_probe(cwd, command) or self._run_command(cwd, command)
            results.append(
                TestCommandResult(
                    command=command,
                    exit_code=completed.returncode,
                    stdout=completed.stdout.strip(),
                    stderr=completed.stderr.strip(),
                )
            )
        return results

    def _skip_missing_directory_probe(self, cwd: Path, command: str) -> subprocess.CompletedProcess | None:
        if self.allow_shell_test_commands or "\n" in command:
            return None
        args = shlex.split(command)
        if len(args) < 2 or args[0] != "find":
            return None
        target = args[1]
        if target.startswith("-"):
            return None
        cwd_resolved = cwd.resolve()
        target_path = (cwd_resolved / target).resolve()
        try:
            target_path.relative_to(cwd_resolved)
        except ValueError:
            return None
        if target_path.exists():
            return None
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout="",
            stderr=f"[skipped] find target not present: {target}",
        )

    def _reset_existing_worktree(self, worktree_path: Path, branch_name: str) -> None:
        try:
            self._run_git(["worktree", "remove", "--force", str(worktree_path)], cwd=self.repo_root)
        except CommandError:
            if worktree_path.exists():
                shutil.rmtree(worktree_path, ignore_errors=True)
        if worktree_path.exists():
            shutil.rmtree(worktree_path, ignore_errors=True)
        self._run_git(["worktree", "prune"], cwd=self.repo_root)
        branch_exists = self._run_git(["branch", "--list", branch_name], cwd=self.repo_root).stdout
        if branch_exists.strip():
            self._run_git(["branch", "-D", branch_name], cwd=self.repo_root)

    def _remove_detached_worktree(self, worktree_path: Path) -> None:
        try:
            self._run_git(["worktree", "remove", "--force", str(worktree_path)], cwd=self.repo_root)
        except CommandError:
            if worktree_path.exists():
                shutil.rmtree(worktree_path, ignore_errors=True)
        if worktree_path.exists():
            shutil.rmtree(worktree_path, ignore_errors=True)
        self._run_git(["worktree", "prune"], cwd=self.repo_root)

    def _reset_reference_workspace(self, workspace_path: Path) -> None:
        if workspace_path.exists():
            shutil.rmtree(workspace_path, ignore_errors=True)

    def _fetch_remote(self) -> None:
        self._run_git(["fetch", self.remote], cwd=self.repo_root)

    def _is_tracked_path(self, cwd: Path, relative_path: str) -> bool:
        result = subprocess.run(
            ["git", "ls-files", "--error-unmatch", "--", relative_path],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            env=self._execution_env(),
        )
        return result.returncode == 0

    def _remote_branch_exists(self, branch_name: str) -> bool:
        result = subprocess.run(
            ["git", "show-ref", "--verify", "--quiet", f"refs/remotes/{self.remote}/{branch_name}"],
            cwd=str(self.repo_root),
            capture_output=True,
            text=True,
            env=self._execution_env(),
        )
        return result.returncode == 0

    def _run_command(self, cwd: Path, command: str) -> subprocess.CompletedProcess:
        if self.allow_shell_test_commands:
            return subprocess.run(
                ["/bin/sh", "-lc", command],
                cwd=str(cwd),
                capture_output=True,
                text=True,
                env=self._execution_env(),
            )
        if "\n" in command:
            raise CommandError(
                "Newlines are not allowed in test commands unless ALLOW_SHELL_TEST_COMMANDS=true: " + command
            )
        execution_env = self._execution_env()
        args = shlex.split(command)
        if not args:
            raise CommandError("Test command was empty")
        if any(token in SHELL_OPERATOR_TOKENS for token in args):
            safe_chain = self._parse_safe_git_command_chain(args, execution_env)
            if safe_chain is not None:
                return self._run_safe_git_command_chain(cwd, safe_chain, execution_env)
            safe_pipeline = self._parse_safe_discovery_pipeline(args, execution_env)
            if safe_pipeline is not None:
                return self._run_safe_discovery_pipeline(cwd, safe_pipeline, execution_env)
            raise CommandError(
                "Shell control operators are not allowed in test commands unless ALLOW_SHELL_TEST_COMMANDS=true: "
                + command
            )
        args = self._resolve_command_args(args, execution_env)
        command_cwd = self._resolve_command_cwd(cwd, args)
        result = subprocess.run(args, cwd=str(command_cwd), capture_output=True, text=True, env=execution_env)
        if self._should_retry_package_build(args, result):
            result = subprocess.run(args, cwd=str(command_cwd), capture_output=True, text=True, env=execution_env)
        return result

    def _resolve_command_args(self, args: List[str], execution_env: dict[str, str]) -> List[str]:
        resolved = list(args)
        if resolved[0] == "python" and resolve_executable("python", execution_env) is None:
            python3_path = resolve_executable("python3", execution_env)
            if python3_path:
                resolved[0] = python3_path
        elif "/" not in resolved[0]:
            resolved_path = resolve_executable(resolved[0], execution_env)
            if resolved_path:
                resolved[0] = resolved_path
        return resolved

    def _parse_safe_git_command_chain(
        self,
        args: List[str],
        execution_env: dict[str, str],
    ) -> List[tuple[List[str], str | None]] | None:
        if not any(token in SAFE_CHAIN_OPERATORS for token in args):
            return None
        if any(token in SHELL_OPERATOR_TOKENS - SAFE_CHAIN_OPERATORS for token in args):
            return None
        chain: List[tuple[List[str], str | None]] = []
        current: List[str] = []
        pending_operator: str | None = None
        for token in args:
            if token in SAFE_CHAIN_OPERATORS:
                if not current:
                    return None
                chain.append((self._resolve_command_args(current, execution_env), pending_operator))
                current = []
                pending_operator = token
                continue
            current.append(token)
        if not current:
            return None
        chain.append((self._resolve_command_args(current, execution_env), pending_operator))
        if not all(self._is_safe_git_chain_command(command) for command, _ in chain):
            return None
        return chain

    def _is_safe_git_chain_command(self, args: List[str]) -> bool:
        if len(args) < 2:
            return False
        if Path(args[0]).name != "git":
            return False
        return args[1] in SAFE_CHAIN_GIT_SUBCOMMANDS

    def _run_safe_git_command_chain(
        self,
        cwd: Path,
        chain: List[tuple[List[str], str | None]],
        execution_env: dict[str, str],
    ) -> subprocess.CompletedProcess:
        last_result: subprocess.CompletedProcess | None = None
        stdout_parts: List[str] = []
        stderr_parts: List[str] = []
        for args, operator in chain:
            should_run = last_result is None
            if operator == "&&" and last_result is not None:
                should_run = last_result.returncode == 0
            elif operator == "||" and last_result is not None:
                should_run = last_result.returncode != 0
            if not should_run:
                continue
            command_cwd = self._resolve_command_cwd(cwd, args)
            result = subprocess.run(args, cwd=str(command_cwd), capture_output=True, text=True, env=execution_env)
            if self._should_retry_package_build(args, result):
                result = subprocess.run(args, cwd=str(command_cwd), capture_output=True, text=True, env=execution_env)
            if result.stdout:
                stdout_parts.append(result.stdout.rstrip())
            if result.stderr:
                stderr_parts.append(result.stderr.rstrip())
            last_result = result
        if last_result is None:
            raise CommandError("Safe git command chain did not execute any commands")
        return subprocess.CompletedProcess(
            args=last_result.args,
            returncode=last_result.returncode,
            stdout="\n".join(part for part in stdout_parts if part),
            stderr="\n".join(part for part in stderr_parts if part),
        )

    def _parse_safe_discovery_pipeline(
        self,
        args: List[str],
        execution_env: dict[str, str],
    ) -> List[List[str]] | None:
        if "|" not in args:
            return None
        if any(token in SHELL_OPERATOR_TOKENS - {"|"} for token in args):
            return None
        commands: List[List[str]] = []
        current: List[str] = []
        for token in args:
            if token == "|":
                if not current:
                    return None
                commands.append(self._resolve_command_args(current, execution_env))
                current = []
                continue
            current.append(token)
        if not current:
            return None
        commands.append(self._resolve_command_args(current, execution_env))
        if len(commands) < 2:
            return None
        first = commands[0]
        if Path(first[0]).name != "rg" or "--files" not in first[1:]:
            return None
        for command in commands[1:]:
            if not command or Path(command[0]).name not in SAFE_PIPE_COMMANDS:
                return None
        return commands

    def _run_safe_discovery_pipeline(
        self,
        cwd: Path,
        commands: List[List[str]],
        execution_env: dict[str, str],
    ) -> subprocess.CompletedProcess:
        stdin_text: str | None = None
        stdout = ""
        stderr_parts: List[str] = []
        last_result: subprocess.CompletedProcess | None = None
        for args in commands:
            command_cwd = self._resolve_command_cwd(cwd, args)
            result = subprocess.run(
                args,
                cwd=str(command_cwd),
                input=stdin_text,
                capture_output=True,
                text=True,
                env=execution_env,
            )
            if self._should_retry_package_build(args, result):
                result = subprocess.run(
                    args,
                    cwd=str(command_cwd),
                    input=stdin_text,
                    capture_output=True,
                    text=True,
                    env=execution_env,
                )
            stdout = result.stdout
            stdin_text = result.stdout
            if result.stderr:
                stderr_parts.append(result.stderr.rstrip())
            last_result = result
            if result.returncode != 0:
                break
        if last_result is None:
            raise CommandError("Safe discovery pipeline did not execute any commands")
        return subprocess.CompletedProcess(
            args=last_result.args,
            returncode=last_result.returncode,
            stdout=stdout.rstrip(),
            stderr="\n".join(part for part in stderr_parts if part),
        )

    def _should_retry_package_build(self, args: List[str], result: subprocess.CompletedProcess) -> bool:
        if result.returncode == 0 or not args:
            return False
        binary = Path(args[0]).name
        if binary not in PACKAGE_MANAGER_BINARIES:
            return False
        normalized = " ".join(args[1:]).lower()
        if "build" not in normalized:
            return False
        stderr = (result.stderr or "").strip()
        stdout = (result.stdout or "").strip()
        combined = f"{stdout}\n{stderr}"
        return any(marker in combined for marker in PACKAGE_BUILD_RETRY_MARKERS)

    def _resolve_command_cwd(self, cwd: Path, args: List[str]) -> Path:
        if not args:
            return cwd
        binary = Path(args[0]).name
        if binary not in PACKAGE_MANAGER_BINARIES:
            relative_command_cwd = self._resolve_relative_command_cwd(cwd, Path(args[0]))
            return relative_command_cwd or cwd
        if (cwd / "package.json").is_file():
            return cwd
        workspace_package = cwd / "workspace" / "package.json"
        if workspace_package.is_file():
            return workspace_package.parent
        candidates = self._package_manifest_dirs(cwd)
        if len(candidates) == 1:
            return candidates[0]
        return cwd

    def _resolve_relative_command_cwd(self, cwd: Path, executable: Path) -> Path | None:
        if executable.is_absolute() or len(executable.parts) <= 1:
            return None
        if (cwd / executable).is_file():
            return cwd
        candidates: List[Path] = []
        workspace_dir = cwd / "workspace"
        if (workspace_dir / executable).is_file():
            candidates.append(workspace_dir)
        for manifest_dir in self._package_manifest_dirs(cwd):
            if (manifest_dir / executable).is_file():
                candidates.append(manifest_dir)
        unique_candidates: List[Path] = []
        for candidate in candidates:
            if candidate not in unique_candidates:
                unique_candidates.append(candidate)
        if len(unique_candidates) == 1:
            return unique_candidates[0]
        return None

    def _package_manifest_dirs(self, cwd: Path) -> List[Path]:
        ignored_dirs = {
            ".git",
            "node_modules",
            "dist",
            "build",
            "out",
            ".next",
            ".turbo",
            ".cache",
            "coverage",
        }
        candidates: List[Path] = []
        for root, dirs, files in os.walk(cwd):
            dirs[:] = [item for item in dirs if item not in ignored_dirs]
            if "package.json" not in files:
                continue
            manifest_dir = Path(root)
            if manifest_dir == cwd:
                continue
            candidates.append(manifest_dir)
        return candidates

    def _run_git(self, args: List[str], cwd: Path) -> GitCommandResult:
        attempts = self.retry_attempts if args and args[0] in REMOTE_GIT_COMMANDS else 1
        for attempt in range(1, attempts + 1):
            result = subprocess.run(
                ["git", *args],
                cwd=str(cwd),
                capture_output=True,
                text=True,
                env=self._execution_env(),
            )
            command_result = GitCommandResult(
                stdout=result.stdout.rstrip("\n"),
                stderr=result.stderr.rstrip("\n"),
                exit_code=result.returncode,
            )
            if result.returncode == 0:
                return command_result
            error = CommandError(f"git {' '.join(args)} failed: {command_result.stderr}")
            if not self._is_transient_remote_git_error(args, command_result):
                raise error
            if attempt < attempts:
                time.sleep(self.retry_backoff_seconds * attempt)
                continue
            raise RetriableIntegrationError(str(error)) from error
        raise CommandError(f"git {' '.join(args)} failed without an execution result")

    def _is_transient_remote_git_error(self, args: List[str], result: GitCommandResult) -> bool:
        if not args or args[0] not in REMOTE_GIT_COMMANDS:
            return False
        detail = f"{result.stdout}\n{result.stderr}".lower()
        return any(marker in detail for marker in GIT_TRANSIENT_NETWORK_ERROR_MARKERS)

    def _execution_env(self) -> dict[str, str]:
        return build_execution_env()
