"""Simple file-based locks for scheduled orchestration."""

from __future__ import annotations

import fcntl
from pathlib import Path
from typing import Optional

from .exceptions import LockBusyError


class FileLock:
    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._handle: Optional[object] = None

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = open(self.lock_path, "a+", encoding="utf-8")
        try:
            fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LockBusyError(f"Lock already held: {self.lock_path}") from exc

    def release(self) -> None:
        if self._handle is None:
            return
        fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        self._handle.close()
        self._handle = None

    def __enter__(self) -> "FileLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()
