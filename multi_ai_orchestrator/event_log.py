"""Structured event logging for orchestration runs."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional


@dataclass
class EventLogEntry:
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
        return {
            "timestamp": self.timestamp,
            "run_id": self.run_id,
            "source": self.source,
            "stage": self.stage,
            "status": self.status,
            "message": self.message,
            "parent_key": self.parent_key,
            "subtask_key": self.subtask_key,
            "details": self.details,
        }


class EventLogger:
    def __init__(self, path: Path, run_id: int, source: str) -> None:
        self.path = path
        self.run_id = run_id
        self.source = source
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(
        self,
        stage: str,
        status: str,
        message: str,
        *,
        parent_key: str = "",
        subtask_key: str = "",
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        entry = EventLogEntry(
            timestamp=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            run_id=self.run_id,
            source=self.source,
            stage=stage,
            status=status,
            message=message,
            parent_key=parent_key,
            subtask_key=subtask_key,
            details=details or {},
        )
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry.to_dict(), ensure_ascii=False) + "\n")


def read_event_log(
    path: Path,
    *,
    limit: int = 200,
    parent_key: str = "",
    subtask_key: str = "",
) -> List[EventLogEntry]:
    if not path.exists() or not path.is_file():
        return []
    items: List[EventLogEntry] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        raw = line.strip()
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        entry = EventLogEntry(
            timestamp=str(payload.get("timestamp") or ""),
            run_id=int(payload.get("run_id") or 0),
            source=str(payload.get("source") or ""),
            stage=str(payload.get("stage") or ""),
            status=str(payload.get("status") or ""),
            message=str(payload.get("message") or ""),
            parent_key=str(payload.get("parent_key") or ""),
            subtask_key=str(payload.get("subtask_key") or ""),
            details=payload.get("details") if isinstance(payload.get("details"), dict) else {},
        )
        if parent_key and entry.parent_key != parent_key:
            continue
        if subtask_key and entry.subtask_key != subtask_key:
            continue
        items.append(entry)
    if limit > 0:
        return items[-limit:]
    return items


def collect_event_logs(
    paths: Iterable[Path],
    *,
    limit: int = 200,
    parent_key: str = "",
    subtask_key: str = "",
) -> List[EventLogEntry]:
    entries: List[EventLogEntry] = []
    for path in paths:
        entries.extend(read_event_log(path, limit=0, parent_key=parent_key, subtask_key=subtask_key))
    entries.sort(key=lambda item: (item.timestamp, item.run_id, item.stage))
    if limit > 0:
        return entries[-limit:]
    return entries
