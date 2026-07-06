"""Reusable helpers for local web preview sessions."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
from pathlib import Path
from typing import Dict, Iterable, List
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

DEFAULT_IGNORED_DIRECTORIES = {
    ".git",
    "node_modules",
    ".next",
    "out",
    "dist",
    "build",
    ".turbo",
    ".cache",
    "coverage",
}


def frontend_package_dirs(worktree_path: Path, ignored: Iterable[str] | None = None) -> List[Path]:
    ignored_names = set(ignored or DEFAULT_IGNORED_DIRECTORIES)
    package_dirs: List[Path] = []
    for root, dirs, files in os.walk(worktree_path):
        dirs[:] = [item for item in dirs if item not in ignored_names]
        if "package.json" not in files:
            continue
        package_dirs.append(Path(root))
    return package_dirs


def frontend_preview_command_candidates(package_dir: Path, port: int) -> List[List[str]]:
    package_json = package_dir / "package.json"
    scripts: Dict[str, str] = {}
    dependencies: Dict[str, str] = {}
    if package_json.exists():
        try:
            payload = json.loads(package_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        scripts = payload.get("scripts") or {}
        dependencies = {
            **(payload.get("dependencies") or {}),
            **(payload.get("devDependencies") or {}),
        }
    candidates: List[List[str]] = []
    if "dev" in scripts:
        candidates.append(["npm", "run", "dev", "--", "--hostname", "127.0.0.1", "--port", str(port)])
        candidates.append(["npm", "run", "dev", "--", "--host", "127.0.0.1", "--port", str(port)])
    if "next" in dependencies:
        candidates.append(["npx", "next", "dev", "--hostname", "127.0.0.1", "--port", str(port)])
    if "vite" in dependencies:
        candidates.append(["npx", "vite", "--host", "127.0.0.1", "--port", str(port)])
    if "preview" in scripts:
        candidates.append(["npm", "run", "preview", "--", "--host", "127.0.0.1", "--port", str(port)])
        candidates.append(["npm", "run", "preview", "--", "--hostname", "127.0.0.1", "--port", str(port)])
    if "start" in scripts:
        candidates.append(["npm", "run", "start", "--", "--hostname", "127.0.0.1", "--port", str(port)])
        candidates.append(["npm", "run", "start", "--", "--host", "127.0.0.1", "--port", str(port)])
    seen: set[tuple[str, ...]] = set()
    ordered: List[List[str]] = []
    for command in candidates:
        key = tuple(command)
        if key in seen:
            continue
        seen.add(key)
        ordered.append(command)
    return ordered


def reserve_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        return int(sock.getsockname()[1])


def wait_for_preview_ready(url: str, process: subprocess.Popen[str], timeout_seconds: int) -> bool:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        if process.poll() is not None:
            return False
        try:
            with urlopen(url, timeout=2) as response:
                status = int(getattr(response, "status", 200) or 200)
                if status < 500:
                    return True
        except HTTPError as exc:
            if exc.code < 500:
                return True
        except URLError:
            pass
        time.sleep(0.5)
    return False


def stop_preview_process(process: subprocess.Popen[str]) -> None:
    try:
        if os.name != "nt":
            os.killpg(process.pid, 15)
        else:
            process.terminate()
        process.wait(timeout=10)
    except Exception:
        try:
            if os.name != "nt":
                os.killpg(process.pid, 9)
            else:
                process.kill()
        except Exception:
            pass
