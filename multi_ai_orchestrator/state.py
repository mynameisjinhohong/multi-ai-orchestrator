"""SQLite-backed orchestration state."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional


class StateStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def ensure_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tickets (
                    jira_key TEXT PRIMARY KEY,
                    issue_id TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    repo TEXT NOT NULL,
                    base_branch TEXT NOT NULL,
                    labels_json TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    acceptance_json TEXT NOT NULL DEFAULT '[]',
                    last_plan_hash TEXT,
                    last_event TEXT,
                    last_error TEXT,
                    deferred_until TEXT,
                    defer_reason TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS plan_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    jira_key TEXT NOT NULL,
                    plan_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    review_json TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(jira_key, plan_hash)
                );

                CREATE TABLE IF NOT EXISTS subtasks (
                    jira_key TEXT PRIMARY KEY,
                    parent_jira_key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL,
                    status TEXT NOT NULL,
                    repo TEXT NOT NULL,
                    base_branch TEXT NOT NULL,
                    branch_name TEXT NOT NULL,
                    worktree_path TEXT NOT NULL,
                    allowed_paths_json TEXT NOT NULL,
                    tests_json TEXT NOT NULL,
                    acceptance_json TEXT NOT NULL,
                    dependencies_json TEXT NOT NULL,
                    plan_position INTEGER NOT NULL,
                    pr_number INTEGER,
                    pr_url TEXT,
                    last_error TEXT,
                    deferred_until TEXT,
                    defer_reason TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS worker_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    subtask_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    branch_name TEXT NOT NULL,
                    worktree_path TEXT NOT NULL,
                    transcript_path TEXT,
                    stdout_path TEXT,
                    stderr_path TEXT,
                    diff_path TEXT,
                    changed_files_json TEXT,
                    tests_json TEXT,
                    evaluator_json TEXT,
                    pr_url TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS pull_requests (
                    repository TEXT NOT NULL,
                    pr_number INTEGER NOT NULL,
                    subtask_key TEXT NOT NULL UNIQUE,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    body TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(repository, pr_number)
                );

                CREATE TABLE IF NOT EXISTS notifications (
                    dedup_key TEXT PRIMARY KEY,
                    jira_key TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS provider_cooldowns (
                    provider TEXT PRIMARY KEY,
                    deferred_until TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS orchestrator_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    command TEXT NOT NULL,
                    status TEXT NOT NULL,
                    pid INTEGER,
                    summary_json TEXT,
                    stdout_path TEXT,
                    stderr_path TEXT,
                    event_log_path TEXT,
                    error TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL DEFAULT '',
                    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    finished_at TEXT
                );

                CREATE TABLE IF NOT EXISTS operator_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    target_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS parent_dependency_suggestions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    blocked_issue TEXT NOT NULL,
                    blocking_issue TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    source_model TEXT NOT NULL,
                    status TEXT NOT NULL,
                    validation_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    applied_at TEXT,
                    UNIQUE(blocked_issue, blocking_issue)
                );

                CREATE TABLE IF NOT EXISTS preview_sessions (
                    subtask_key TEXT PRIMARY KEY,
                    preview_type TEXT NOT NULL DEFAULT 'web',
                    status TEXT NOT NULL,
                    pid INTEGER,
                    port INTEGER,
                    base_url TEXT NOT NULL DEFAULT '',
                    package_dir TEXT NOT NULL DEFAULT '',
                    worktree_path TEXT NOT NULL DEFAULT '',
                    command_json TEXT NOT NULL DEFAULT '[]',
                    stdout_path TEXT NOT NULL DEFAULT '',
                    stderr_path TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    stopped_at TEXT
                );

                CREATE TABLE IF NOT EXISTS sensitive_output_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    subtask_key TEXT NOT NULL,
                    parent_jira_key TEXT NOT NULL,
                    target_path TEXT NOT NULL,
                    draft_path TEXT NOT NULL,
                    request_reason TEXT NOT NULL,
                    draft_description TEXT NOT NULL DEFAULT '',
                    applied_content_hash TEXT NOT NULL DEFAULT '',
                    base_applied_content_hash TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    applied_at TEXT,
                    UNIQUE(subtask_key, target_path)
                );

                CREATE TABLE IF NOT EXISTS operator_suggestions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    subtask_key TEXT NOT NULL,
                    parent_jira_key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    details TEXT NOT NULL,
                    suggested_action TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'follow_up',
                    related_path TEXT NOT NULL DEFAULT '',
                    proposal_kind TEXT NOT NULL DEFAULT '',
                    proposal_target_path TEXT NOT NULL DEFAULT '',
                    proposal_description TEXT NOT NULL DEFAULT '',
                    proposal_draft_path TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    dedupe_key TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    acknowledged_at TEXT
                );

                CREATE TABLE IF NOT EXISTS manual_handoffs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_type TEXT NOT NULL,
                    source_id INTEGER NOT NULL DEFAULT 0,
                    subtask_key TEXT NOT NULL,
                    parent_jira_key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    context_path TEXT NOT NULL DEFAULT '',
                    prompt_text TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    actor TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    completed_at TEXT
                );

                CREATE TABLE IF NOT EXISTS maintenance_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    request_text TEXT NOT NULL,
                    status TEXT NOT NULL,
                    diagnosis TEXT NOT NULL DEFAULT '',
                    workspace_path TEXT NOT NULL DEFAULT '',
                    diff_path TEXT NOT NULL DEFAULT '',
                    stdout_path TEXT NOT NULL DEFAULT '',
                    stderr_path TEXT NOT NULL DEFAULT '',
                    tests_json TEXT NOT NULL DEFAULT '[]',
                    changed_files_json TEXT NOT NULL DEFAULT '[]',
                    deleted_files_json TEXT NOT NULL DEFAULT '[]',
                    actor TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    applied_at TEXT
                );

                CREATE TABLE IF NOT EXISTS task_overlap_alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    subtask_key TEXT NOT NULL,
                    conflicting_subtask_key TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    approved_at TEXT,
                    resolved_at TEXT,
                    UNIQUE(subtask_key, conflicting_subtask_key)
                );

                CREATE TABLE IF NOT EXISTS office_role_assignments (
                    role_key TEXT PRIMARY KEY,
                    employee_key TEXT NOT NULL,
                    fallback_employee_key TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            self._ensure_column(conn, "tickets", "deferred_until", "TEXT")
            self._ensure_column(conn, "tickets", "defer_reason", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "tickets", "description", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "tickets", "acceptance_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column(conn, "subtasks", "deferred_until", "TEXT")
            self._ensure_column(conn, "subtasks", "defer_reason", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "orchestrator_runs", "event_log_path", "TEXT")
            self._ensure_column(conn, "operator_suggestions", "proposal_kind", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "operator_suggestions", "proposal_target_path", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "operator_suggestions", "proposal_description", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "operator_suggestions", "proposal_draft_path", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "sensitive_output_requests", "applied_content_hash", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "sensitive_output_requests", "base_applied_content_hash", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "office_role_assignments", "fallback_employee_key", "TEXT NOT NULL DEFAULT ''")

    def _ensure_column(self, conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        columns = {
            row["name"]
            for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column in columns:
            return
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def upsert_ticket(
        self,
        jira_key: str,
        issue_id: str,
        summary: str,
        phase: str,
        repo: str,
        base_branch: str,
        labels: Iterable[str],
        last_plan_hash: Optional[str] = None,
        last_event: str = "",
        last_error: str = "",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO tickets (jira_key, issue_id, summary, phase, repo, base_branch, labels_json, last_plan_hash, last_event, last_error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(jira_key) DO UPDATE SET
                    issue_id = excluded.issue_id,
                    summary = excluded.summary,
                    phase = excluded.phase,
                    repo = excluded.repo,
                    base_branch = excluded.base_branch,
                    labels_json = excluded.labels_json,
                    last_plan_hash = COALESCE(excluded.last_plan_hash, tickets.last_plan_hash),
                    last_event = excluded.last_event,
                    last_error = excluded.last_error,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    jira_key,
                    issue_id,
                    summary,
                    phase,
                    repo,
                    base_branch,
                    json.dumps(list(labels)),
                    last_plan_hash,
                    last_event,
                    last_error,
                ),
            )

    def update_ticket_planning_fields(
        self,
        jira_key: str,
        *,
        summary: str,
        phase: str,
        repo: str,
        base_branch: str,
        labels: Iterable[str],
        description: str,
        acceptance: List[str],
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE tickets
                SET summary = ?, phase = ?, repo = ?, base_branch = ?, labels_json = ?,
                    description = ?, acceptance_json = ?, updated_at = CURRENT_TIMESTAMP
                WHERE jira_key = ?
                """,
                (
                    summary,
                    phase,
                    repo,
                    base_branch,
                    json.dumps(list(labels)),
                    description,
                    json.dumps(acceptance),
                    jira_key,
                ),
            )

    def has_plan_run(self, jira_key: str, plan_hash: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM plan_runs WHERE jira_key = ? AND plan_hash = ?",
                (jira_key, plan_hash),
            ).fetchone()
        return row is not None

    def get_plan_run(self, jira_key: str, plan_hash: str) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM plan_runs
                WHERE jira_key = ? AND plan_hash = ?
                """,
                (jira_key, plan_hash),
            ).fetchone()
        return row

    def save_plan_run(
        self,
        jira_key: str,
        plan_hash: str,
        status: str,
        plan_json: Dict[str, Any],
        review_json: Optional[Dict[str, Any]] = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO plan_runs (jira_key, plan_hash, status, plan_json, review_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(jira_key, plan_hash) DO UPDATE SET
                    status = excluded.status,
                    plan_json = excluded.plan_json,
                    review_json = excluded.review_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    jira_key,
                    plan_hash,
                    status,
                    json.dumps(plan_json),
                    json.dumps(review_json) if review_json is not None else None,
                ),
            )

    def parent_has_subtasks(self, parent_key: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM subtasks WHERE parent_jira_key = ? LIMIT 1",
                (parent_key,),
            ).fetchone()
        return row is not None

    def save_subtask(
        self,
        jira_key: str,
        parent_jira_key: str,
        title: str,
        description: str,
        status: str,
        repo: str,
        base_branch: str,
        branch_name: str,
        worktree_path: str,
        allowed_paths: List[str],
        tests: List[str],
        acceptance: List[str],
        dependencies: List[str],
        plan_position: int,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO subtasks (
                    jira_key, parent_jira_key, title, description, status, repo, base_branch, branch_name,
                    worktree_path, allowed_paths_json, tests_json, acceptance_json, dependencies_json,
                    plan_position, pr_number, pr_url, last_error, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, '', CURRENT_TIMESTAMP)
                """,
                (
                    jira_key,
                    parent_jira_key,
                    title,
                    description,
                    status,
                    repo,
                    base_branch,
                    branch_name,
                    worktree_path,
                    json.dumps(allowed_paths),
                    json.dumps(tests),
                    json.dumps(acceptance),
                    json.dumps(dependencies),
                    plan_position,
                ),
            )

    def list_subtasks_by_status(self, statuses: Iterable[str], limit: Optional[int] = None) -> List[sqlite3.Row]:
        placeholders = ",".join("?" for _ in statuses)
        params: List[Any] = list(statuses)
        limit_clause = ""
        if limit is not None:
            limit_clause = "\n                LIMIT ?"
            params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM subtasks
                WHERE status IN ({placeholders})
                  AND (deferred_until IS NULL OR deferred_until <= CURRENT_TIMESTAMP)
                ORDER BY updated_at ASC, plan_position ASC
                {limit_clause}
                """,
                tuple(params),
            ).fetchall()
        return rows

    def list_subtasks_for_parent(self, parent_key: str) -> List[sqlite3.Row]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM subtasks
                WHERE parent_jira_key = ?
                ORDER BY plan_position ASC
                """,
                (parent_key,),
            ).fetchall()
        return rows

    def list_parent_keys(self) -> List[str]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT parent_jira_key FROM subtasks ORDER BY parent_jira_key ASC"
            ).fetchall()
        return [row["parent_jira_key"] for row in rows]

    def list_tickets(self) -> List[sqlite3.Row]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM tickets
                ORDER BY updated_at DESC, jira_key ASC
                """
            ).fetchall()
        return rows

    def list_subtasks(self) -> List[sqlite3.Row]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM subtasks
                ORDER BY updated_at DESC, plan_position ASC, jira_key ASC
                """
            ).fetchall()
        return rows

    def get_ticket(self, jira_key: str) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM tickets WHERE jira_key = ?",
                (jira_key,),
            ).fetchone()
        return row

    def get_subtask(self, jira_key: str) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM subtasks WHERE jira_key = ?",
                (jira_key,),
            ).fetchone()
        return row

    def get_latest_worker_run(self, subtask_key: str) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM worker_runs
                WHERE subtask_key = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (subtask_key,),
            ).fetchone()
        return row

    def list_worker_runs_for_subtask(self, subtask_key: str, limit: int = 20) -> List[sqlite3.Row]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM worker_runs
                WHERE subtask_key = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (subtask_key, limit),
            ).fetchall()
        return rows

    def get_latest_plan_run(self, jira_key: str) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM plan_runs
                WHERE jira_key = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (jira_key,),
            ).fetchone()
        return row

    def get_pull_request_for_subtask(self, subtask_key: str) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM pull_requests WHERE subtask_key = ?",
                (subtask_key,),
            ).fetchone()
        return row

    def update_subtask_status(
        self,
        jira_key: str,
        status: str,
        last_error: str = "",
        pr_number: Optional[int] = None,
        pr_url: Optional[str] = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE subtasks
                SET status = ?, last_error = ?, pr_number = COALESCE(?, pr_number),
                    pr_url = COALESCE(?, pr_url), deferred_until = NULL, defer_reason = '',
                    updated_at = CURRENT_TIMESTAMP
                WHERE jira_key = ?
                """,
                (status, last_error, pr_number, pr_url, jira_key),
            )

    def update_subtask_dependencies(self, jira_key: str, dependencies: List[str]) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE subtasks
                SET dependencies_json = ?, updated_at = CURRENT_TIMESTAMP
                WHERE jira_key = ?
                """,
                (json.dumps(dependencies), jira_key),
            )

    def update_subtask_description(self, jira_key: str, description: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE subtasks
                SET description = ?, updated_at = CURRENT_TIMESTAMP
                WHERE jira_key = ?
                """,
                (description, jira_key),
            )

    def update_subtask_plan(
        self,
        jira_key: str,
        *,
        title: str,
        description: str,
        allowed_paths: List[str],
        tests: List[str],
        acceptance: List[str],
        dependencies: List[str],
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE subtasks
                SET title = ?, description = ?, allowed_paths_json = ?, tests_json = ?,
                    acceptance_json = ?, dependencies_json = ?, updated_at = CURRENT_TIMESTAMP
                WHERE jira_key = ?
                """,
                (
                    title,
                    description,
                    json.dumps(allowed_paths),
                    json.dumps(tests),
                    json.dumps(acceptance),
                    json.dumps(dependencies),
                    jira_key,
                ),
            )

    def defer_ticket(self, jira_key: str, phase: str, deferred_until: str, reason: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE tickets
                SET phase = ?, last_error = ?, deferred_until = ?, defer_reason = ?, updated_at = CURRENT_TIMESTAMP
                WHERE jira_key = ?
                """,
                (phase, reason, deferred_until, reason, jira_key),
            )

    def clear_ticket_defer(self, jira_key: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE tickets
                SET deferred_until = NULL, defer_reason = '', updated_at = CURRENT_TIMESTAMP
                WHERE jira_key = ?
                """,
                (jira_key,),
            )

    def clear_subtask_defer(self, jira_key: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE subtasks
                SET deferred_until = NULL, defer_reason = '', updated_at = CURRENT_TIMESTAMP
                WHERE jira_key = ?
                """,
                (jira_key,),
            )

    def defer_subtask(self, jira_key: str, status: str, deferred_until: str, reason: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE subtasks
                SET status = ?, last_error = ?, deferred_until = ?, defer_reason = ?, updated_at = CURRENT_TIMESTAMP
                WHERE jira_key = ?
                """,
                (status, reason, deferred_until, reason, jira_key),
            )

    def mark_latest_worker_run(self, subtask_key: str, status: str) -> None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT id FROM worker_runs
                WHERE subtask_key = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (subtask_key,),
            ).fetchone()
            if row is None:
                return
            conn.execute(
                """
                UPDATE worker_runs
                SET status = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (status, int(row["id"])),
            )

    def start_worker_run(self, subtask_key: str, branch_name: str, worktree_path: str) -> int:
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO worker_runs (subtask_key, status, branch_name, worktree_path)
                VALUES (?, ?, ?, ?)
                """,
                (subtask_key, "running", branch_name, worktree_path),
            )
            return int(cursor.lastrowid)

    def finish_worker_run(
        self,
        run_id: int,
        status: str,
        transcript_path: str,
        stdout_path: str,
        stderr_path: str,
        diff_path: str,
        changed_files: List[str],
        tests_json: List[Dict[str, Any]],
        evaluator_json: Dict[str, Any],
        pr_url: str = "",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE worker_runs
                SET status = ?, transcript_path = ?, stdout_path = ?, stderr_path = ?, diff_path = ?,
                    changed_files_json = ?, tests_json = ?, evaluator_json = ?, pr_url = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    status,
                    transcript_path,
                    stdout_path,
                    stderr_path,
                    diff_path,
                    json.dumps(changed_files),
                    json.dumps(tests_json),
                    json.dumps(evaluator_json),
                    pr_url,
                    run_id,
                ),
            )

    def save_pull_request(
        self,
        repository: str,
        pr_number: int,
        subtask_key: str,
        title: str,
        url: str,
        body: str,
        status: str,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO pull_requests (repository, pr_number, subtask_key, title, url, body, status)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(repository, pr_number) DO UPDATE SET
                    status = excluded.status,
                    title = excluded.title,
                    url = excluded.url,
                    body = excluded.body,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (repository, pr_number, subtask_key, title, url, body, status),
            )

    def notification_exists(self, dedup_key: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM notifications WHERE dedup_key = ?",
                (dedup_key,),
            ).fetchone()
        return row is not None

    def get_notification(self, dedup_key: str) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM notifications WHERE dedup_key = ?",
                (dedup_key,),
            ).fetchone()
        return row

    def save_notification(self, dedup_key: str, jira_key: str, channel: str, kind: str, payload: Dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO notifications (dedup_key, jira_key, channel, kind, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (dedup_key, jira_key, channel, kind, json.dumps(payload)),
            )

    def set_provider_cooldown(self, provider: str, deferred_until: str, reason: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO provider_cooldowns (provider, deferred_until, reason)
                VALUES (?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    deferred_until = excluded.deferred_until,
                    reason = excluded.reason,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (provider, deferred_until, reason),
            )

    def get_provider_cooldown(self, provider: str) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM provider_cooldowns WHERE provider = ?",
                (provider,),
            ).fetchone()
        return row

    def clear_provider_cooldown(self, provider: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "DELETE FROM provider_cooldowns WHERE provider = ?",
                (provider,),
            )

    def list_provider_cooldowns(self) -> List[sqlite3.Row]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM provider_cooldowns
                ORDER BY provider ASC
                """
            ).fetchall()
        return rows

    def list_office_role_assignments(self) -> List[sqlite3.Row]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM office_role_assignments
                ORDER BY role_key ASC
                """
            ).fetchall()
        return rows

    def set_office_role_assignment(
        self,
        role_key: str,
        employee_key: str,
        fallback_employee_key: Optional[str] = None,
    ) -> None:
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT fallback_employee_key FROM office_role_assignments WHERE role_key = ?",
                (role_key,),
            ).fetchone()
            if fallback_employee_key is None:
                fallback_value = str(existing["fallback_employee_key"] or "") if existing is not None else ""
            else:
                fallback_value = str(fallback_employee_key or "")
            conn.execute(
                """
                INSERT INTO office_role_assignments (role_key, employee_key, fallback_employee_key)
                VALUES (?, ?, ?)
                ON CONFLICT(role_key) DO UPDATE SET
                    employee_key = excluded.employee_key,
                    fallback_employee_key = excluded.fallback_employee_key,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (role_key, employee_key, fallback_value),
            )

    def list_notifications_for_jira(self, jira_key: str, kind_prefix: Optional[str] = None) -> List[sqlite3.Row]:
        query = """
            SELECT * FROM notifications
            WHERE jira_key = ?
        """
        params: List[Any] = [jira_key]
        if kind_prefix:
            query += " AND kind LIKE ?"
            params.append(f"{kind_prefix}%")
        query += " ORDER BY sent_at ASC, dedup_key ASC"
        with self.connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return rows

    def start_orchestrator_run(
        self,
        command: str,
        pid: int,
        stdout_path: str,
        stderr_path: str,
        created_by: str,
        event_log_path: str = "",
    ) -> int:
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO orchestrator_runs (command, status, pid, stdout_path, stderr_path, event_log_path, created_by)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (command, "running", pid, stdout_path, stderr_path, event_log_path, created_by),
            )
            return int(cursor.lastrowid)

    def finish_orchestrator_run(
        self,
        run_id: int,
        status: str,
        summary: Optional[Dict[str, Any]] = None,
        error: str = "",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE orchestrator_runs
                SET status = ?, summary_json = ?, error = ?, finished_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    status,
                    json.dumps(summary) if summary is not None else None,
                    error,
                    run_id,
                ),
            )

    def get_orchestrator_run(self, run_id: int) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM orchestrator_runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        return row

    def get_active_orchestrator_run(self) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM orchestrator_runs
                WHERE status = 'running'
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
        return row

    def get_active_orchestrator_run_by_pid(self, pid: int) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM orchestrator_runs
                WHERE status = 'running' AND pid = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (pid,),
            ).fetchone()
        return row

    def list_orchestrator_runs(self, limit: int = 50) -> List[sqlite3.Row]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM orchestrator_runs
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return rows

    def save_operator_action(
        self,
        action: str,
        target_type: str,
        target_key: str,
        status: str,
        actor: str,
        details: Dict[str, Any],
    ) -> int:
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO operator_actions (action, target_type, target_key, status, actor, details_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (action, target_type, target_key, status, actor, json.dumps(details)),
            )
            return int(cursor.lastrowid)

    def list_operator_actions(self, limit: int = 100) -> List[sqlite3.Row]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM operator_actions
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return rows

    def save_parent_dependency_suggestion(
        self,
        blocked_issue: str,
        blocking_issue: str,
        reason: str,
        confidence: float,
        source_model: str,
        status: str,
        validation_error: str = "",
    ) -> int:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO parent_dependency_suggestions (
                    blocked_issue, blocking_issue, reason, confidence, source_model, status, validation_error
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(blocked_issue, blocking_issue) DO UPDATE SET
                    reason = excluded.reason,
                    confidence = excluded.confidence,
                    source_model = excluded.source_model,
                    status = excluded.status,
                    validation_error = excluded.validation_error,
                    updated_at = CURRENT_TIMESTAMP,
                    applied_at = CASE
                        WHEN excluded.status = 'applied' THEN CURRENT_TIMESTAMP
                        ELSE parent_dependency_suggestions.applied_at
                    END
                """,
                (blocked_issue, blocking_issue, reason, confidence, source_model, status, validation_error),
            )
            row = conn.execute(
                """
                SELECT id FROM parent_dependency_suggestions
                WHERE blocked_issue = ? AND blocking_issue = ?
                """,
                (blocked_issue, blocking_issue),
            ).fetchone()
        return int(row["id"]) if row is not None else 0

    def update_parent_dependency_suggestion_status(
        self,
        suggestion_id: int,
        status: str,
        validation_error: str = "",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE parent_dependency_suggestions
                SET status = ?, validation_error = ?, updated_at = CURRENT_TIMESTAMP,
                    applied_at = CASE WHEN ? = 'applied' THEN CURRENT_TIMESTAMP ELSE applied_at END
                WHERE id = ?
                """,
                (status, validation_error, status, suggestion_id),
            )

    def get_parent_dependency_suggestion(self, suggestion_id: int) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM parent_dependency_suggestions WHERE id = ?",
                (suggestion_id,),
            ).fetchone()
        return row

    def list_parent_dependency_suggestions(
        self,
        status: Optional[str] = None,
        limit: int = 200,
    ) -> List[sqlite3.Row]:
        query = """
            SELECT * FROM parent_dependency_suggestions
        """
        params: List[Any] = []
        if status:
            query += " WHERE status = ?"
            params.append(status)
        query += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return rows

    def list_parent_dependency_suggestions_for_issue(self, jira_key: str, limit: int = 100) -> List[sqlite3.Row]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM parent_dependency_suggestions
                WHERE blocked_issue = ? OR blocking_issue = ?
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (jira_key, jira_key, limit),
            ).fetchall()
        return rows

    def save_sensitive_output_request(
        self,
        *,
        subtask_key: str,
        parent_jira_key: str,
        target_path: str,
        draft_path: str,
        request_reason: str,
        draft_description: str,
        applied_content_hash: str = "",
        base_applied_content_hash: str = "",
        status: str = "pending",
    ) -> int:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO sensitive_output_requests (
                    subtask_key, parent_jira_key, target_path, draft_path, request_reason, draft_description,
                    applied_content_hash, base_applied_content_hash, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(subtask_key, target_path) DO UPDATE SET
                    parent_jira_key = excluded.parent_jira_key,
                    draft_path = excluded.draft_path,
                    request_reason = excluded.request_reason,
                    draft_description = excluded.draft_description,
                    applied_content_hash = CASE
                        WHEN excluded.applied_content_hash <> '' THEN excluded.applied_content_hash
                        ELSE sensitive_output_requests.applied_content_hash
                    END,
                    base_applied_content_hash = CASE
                        WHEN excluded.base_applied_content_hash <> '' THEN excluded.base_applied_content_hash
                        ELSE sensitive_output_requests.base_applied_content_hash
                    END,
                    status = excluded.status,
                    updated_at = CURRENT_TIMESTAMP,
                    applied_at = CASE
                        WHEN excluded.status = 'applied' THEN CURRENT_TIMESTAMP
                        ELSE sensitive_output_requests.applied_at
                    END
                """,
                (
                    subtask_key,
                    parent_jira_key,
                    target_path,
                    draft_path,
                    request_reason,
                    draft_description,
                    applied_content_hash,
                    base_applied_content_hash,
                    status,
                ),
            )
            row = conn.execute(
                """
                SELECT id FROM sensitive_output_requests
                WHERE subtask_key = ? AND target_path = ?
                """,
                (subtask_key, target_path),
            ).fetchone()
        return int(row["id"]) if row is not None else 0

    def update_sensitive_output_request_status(
        self,
        request_id: int,
        status: str,
        *,
        applied_content_hash: str = "",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE sensitive_output_requests
                SET status = ?, updated_at = CURRENT_TIMESTAMP,
                    applied_content_hash = CASE
                        WHEN ? <> '' THEN ?
                        ELSE applied_content_hash
                    END,
                    applied_at = CASE WHEN ? = 'applied' THEN CURRENT_TIMESTAMP ELSE applied_at END
                WHERE id = ?
                """,
                (status, applied_content_hash, applied_content_hash, status, request_id),
            )

    def get_sensitive_output_request(self, request_id: int) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM sensitive_output_requests WHERE id = ?",
                (request_id,),
            ).fetchone()
        return row

    def list_sensitive_output_requests(
        self,
        status: Optional[str] = None,
        limit: int = 200,
    ) -> List[sqlite3.Row]:
        query = """
            SELECT * FROM sensitive_output_requests
        """
        params: List[Any] = []
        if status:
            query += " WHERE status = ?"
            params.append(status)
        query += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return rows

    def list_sensitive_output_requests_for_subtask(
        self,
        subtask_key: str,
        status: Optional[str] = None,
        limit: int = 100,
    ) -> List[sqlite3.Row]:
        query = """
            SELECT * FROM sensitive_output_requests
            WHERE subtask_key = ?
        """
        params: List[Any] = [subtask_key]
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return rows

    def get_latest_applied_sensitive_output_request_for_target(
        self,
        *,
        base_branch: str,
        target_path: str,
    ) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT sensitive_output_requests.*
                FROM sensitive_output_requests
                JOIN subtasks ON subtasks.jira_key = sensitive_output_requests.subtask_key
                WHERE sensitive_output_requests.status = 'applied'
                  AND sensitive_output_requests.target_path = ?
                  AND subtasks.base_branch = ?
                ORDER BY sensitive_output_requests.updated_at DESC, sensitive_output_requests.id DESC
                LIMIT 1
                """,
                (target_path, base_branch),
            ).fetchone()
        return row

    def list_applied_sensitive_output_requests_for_base_branch(
        self,
        base_branch: str,
        limit: int = 500,
    ) -> List[sqlite3.Row]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT sensitive_output_requests.*
                FROM sensitive_output_requests
                JOIN subtasks ON subtasks.jira_key = sensitive_output_requests.subtask_key
                WHERE sensitive_output_requests.status = 'applied'
                  AND subtasks.base_branch = ?
                ORDER BY sensitive_output_requests.updated_at DESC, sensitive_output_requests.id DESC
                LIMIT ?
                """,
                (base_branch, limit),
            ).fetchall()
        return rows

    def list_managed_sensitive_output_requests_for_base_branch(
        self,
        base_branch: str,
        limit: int = 1000,
    ) -> List[sqlite3.Row]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT sensitive_output_requests.*
                FROM sensitive_output_requests
                JOIN subtasks ON subtasks.jira_key = sensitive_output_requests.subtask_key
                WHERE sensitive_output_requests.status IN ('applied', 'merge_required')
                  AND subtasks.base_branch = ?
                ORDER BY sensitive_output_requests.updated_at DESC, sensitive_output_requests.id DESC
                LIMIT ?
                """,
                (base_branch, limit),
            ).fetchall()
        return rows

    def save_operator_suggestion(
        self,
        *,
        subtask_key: str,
        parent_jira_key: str,
        title: str,
        details: str,
        suggested_action: str,
        category: str,
        related_path: str,
        proposal_kind: str,
        proposal_target_path: str,
        proposal_description: str,
        proposal_draft_path: str,
        dedupe_key: str,
        status: str = "pending",
    ) -> int:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO operator_suggestions (
                    subtask_key, parent_jira_key, title, details, suggested_action,
                    category, related_path, proposal_kind, proposal_target_path,
                    proposal_description, proposal_draft_path, status, dedupe_key
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(dedupe_key) DO UPDATE SET
                    parent_jira_key = excluded.parent_jira_key,
                    title = excluded.title,
                    details = excluded.details,
                    suggested_action = excluded.suggested_action,
                    category = excluded.category,
                    related_path = excluded.related_path,
                    proposal_kind = excluded.proposal_kind,
                    proposal_target_path = excluded.proposal_target_path,
                    proposal_description = excluded.proposal_description,
                    proposal_draft_path = excluded.proposal_draft_path,
                    status = CASE
                        WHEN operator_suggestions.status IN ('acknowledged', 'resolved', 'in_handoff')
                             AND excluded.status = 'pending'
                        THEN operator_suggestions.status
                        ELSE excluded.status
                    END,
                    updated_at = CURRENT_TIMESTAMP,
                    acknowledged_at = CASE
                        WHEN operator_suggestions.status IN ('acknowledged', 'resolved')
                             AND excluded.status = 'pending'
                        THEN operator_suggestions.acknowledged_at
                        WHEN excluded.status = 'acknowledged' THEN COALESCE(operator_suggestions.acknowledged_at, CURRENT_TIMESTAMP)
                        WHEN excluded.status = 'resolved' THEN operator_suggestions.acknowledged_at
                        ELSE NULL
                    END
                """,
                (
                    subtask_key,
                    parent_jira_key,
                    title,
                    details,
                    suggested_action,
                    category,
                    related_path,
                    proposal_kind,
                    proposal_target_path,
                    proposal_description,
                    proposal_draft_path,
                    status,
                    dedupe_key,
                ),
            )
            row = conn.execute(
                "SELECT id FROM operator_suggestions WHERE dedupe_key = ?",
                (dedupe_key,),
            ).fetchone()
        return int(row["id"]) if row is not None else 0

    def update_operator_suggestion_status(self, suggestion_id: int, status: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE operator_suggestions
                SET status = ?, updated_at = CURRENT_TIMESTAMP,
                    acknowledged_at = CASE
                        WHEN ? = 'acknowledged' THEN COALESCE(acknowledged_at, CURRENT_TIMESTAMP)
                        ELSE acknowledged_at
                    END
                WHERE id = ?
                """,
                (status, status, suggestion_id),
            )

    def get_operator_suggestion(self, suggestion_id: int) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM operator_suggestions WHERE id = ?",
                (suggestion_id,),
            ).fetchone()
        return row

    def list_operator_suggestions(
        self,
        status: Optional[str] = None,
        limit: int = 200,
        order: str = "newest",
    ) -> List[sqlite3.Row]:
        query = "SELECT * FROM operator_suggestions"
        params: List[Any] = []
        if status:
            query += " WHERE status = ?"
            params.append(status)
        direction = "ASC" if order == "oldest" else "DESC"
        query += f" ORDER BY updated_at {direction}, id {direction} LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return rows

    def list_operator_suggestions_for_subtask(
        self,
        subtask_key: str,
        status: Optional[str] = None,
        limit: int = 100,
    ) -> List[sqlite3.Row]:
        query = """
            SELECT * FROM operator_suggestions
            WHERE subtask_key = ?
        """
        params: List[Any] = [subtask_key]
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return rows

    def save_manual_handoff(
        self,
        *,
        source_type: str,
        source_id: int,
        subtask_key: str,
        parent_jira_key: str,
        title: str,
        context_path: str,
        prompt_text: str,
        status: str,
        actor: str,
    ) -> int:
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO manual_handoffs (
                    source_type, source_id, subtask_key, parent_jira_key, title,
                    context_path, prompt_text, status, actor
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source_type,
                    source_id,
                    subtask_key,
                    parent_jira_key,
                    title,
                    context_path,
                    prompt_text,
                    status,
                    actor,
                ),
            )
            return int(cursor.lastrowid)

    def get_manual_handoff(self, handoff_id: int) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM manual_handoffs WHERE id = ?",
                (handoff_id,),
            ).fetchone()
        return row

    def find_active_manual_handoff(self, source_type: str, source_id: int) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM manual_handoffs
                WHERE source_type = ? AND source_id = ? AND status = 'active'
                ORDER BY id DESC
                LIMIT 1
                """,
                (source_type, source_id),
            ).fetchone()
        return row

    def update_manual_handoff_status(self, handoff_id: int, status: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE manual_handoffs
                SET status = ?, updated_at = CURRENT_TIMESTAMP,
                    completed_at = CASE WHEN ? != 'active' THEN CURRENT_TIMESTAMP ELSE completed_at END
                WHERE id = ?
                """,
                (status, status, handoff_id),
            )

    def list_manual_handoffs(
        self,
        status: Optional[str] = None,
        limit: int = 200,
    ) -> List[sqlite3.Row]:
        query = "SELECT * FROM manual_handoffs"
        params: List[Any] = []
        if status:
            query += " WHERE status = ?"
            params.append(status)
        query += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return rows

    def save_maintenance_request(
        self,
        *,
        title: str,
        request_text: str,
        status: str,
        actor: str,
    ) -> int:
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO maintenance_requests (title, request_text, status, actor)
                VALUES (?, ?, ?, ?)
                """,
                (title, request_text, status, actor),
            )
            return int(cursor.lastrowid)

    def update_maintenance_request(
        self,
        request_id: int,
        *,
        status: Optional[str] = None,
        diagnosis: Optional[str] = None,
        workspace_path: Optional[str] = None,
        diff_path: Optional[str] = None,
        stdout_path: Optional[str] = None,
        stderr_path: Optional[str] = None,
        tests_json: Optional[List[Dict[str, Any]]] = None,
        changed_files: Optional[List[str]] = None,
        deleted_files: Optional[List[str]] = None,
    ) -> None:
        assignments: List[str] = []
        params: List[Any] = []
        if status is not None:
            assignments.append("status = ?")
            params.append(status)
        if diagnosis is not None:
            assignments.append("diagnosis = ?")
            params.append(diagnosis)
        if workspace_path is not None:
            assignments.append("workspace_path = ?")
            params.append(workspace_path)
        if diff_path is not None:
            assignments.append("diff_path = ?")
            params.append(diff_path)
        if stdout_path is not None:
            assignments.append("stdout_path = ?")
            params.append(stdout_path)
        if stderr_path is not None:
            assignments.append("stderr_path = ?")
            params.append(stderr_path)
        if tests_json is not None:
            assignments.append("tests_json = ?")
            params.append(json.dumps(tests_json))
        if changed_files is not None:
            assignments.append("changed_files_json = ?")
            params.append(json.dumps(changed_files))
        if deleted_files is not None:
            assignments.append("deleted_files_json = ?")
            params.append(json.dumps(deleted_files))
        if not assignments:
            return
        assignments.append("updated_at = CURRENT_TIMESTAMP")
        if status == "applied":
            assignments.append("applied_at = CURRENT_TIMESTAMP")
        params.append(request_id)
        with self.connect() as conn:
            conn.execute(
                f"""
                UPDATE maintenance_requests
                SET {", ".join(assignments)}
                WHERE id = ?
                """,
                tuple(params),
            )

    def get_maintenance_request(self, request_id: int) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM maintenance_requests WHERE id = ?",
                (request_id,),
            ).fetchone()
        return row

    def list_maintenance_requests(
        self,
        statuses: Optional[Iterable[str]] = None,
        limit: int = 200,
    ) -> List[sqlite3.Row]:
        query = "SELECT * FROM maintenance_requests"
        params: List[Any] = []
        status_values = [str(item) for item in statuses or [] if str(item)]
        if status_values:
            placeholders = ", ".join("?" for _ in status_values)
            query += f" WHERE status IN ({placeholders})"
            params.extend(status_values)
        query += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return rows

    def save_task_overlap_alert(
        self,
        *,
        subtask_key: str,
        conflicting_subtask_key: str,
        severity: str,
        reason: str,
        details: Dict[str, Any] | None = None,
        status: str = "pending",
    ) -> int:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO task_overlap_alerts (
                    subtask_key, conflicting_subtask_key, severity, status, reason, details_json
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(subtask_key, conflicting_subtask_key) DO UPDATE SET
                    severity = excluded.severity,
                    status = excluded.status,
                    reason = excluded.reason,
                    details_json = excluded.details_json,
                    updated_at = CURRENT_TIMESTAMP,
                    approved_at = CASE
                        WHEN excluded.status = 'approved' THEN COALESCE(task_overlap_alerts.approved_at, CURRENT_TIMESTAMP)
                        ELSE task_overlap_alerts.approved_at
                    END,
                    resolved_at = CASE
                        WHEN excluded.status = 'resolved' THEN COALESCE(task_overlap_alerts.resolved_at, CURRENT_TIMESTAMP)
                        ELSE NULL
                    END
                """,
                (
                    subtask_key,
                    conflicting_subtask_key,
                    severity,
                    status,
                    reason,
                    json.dumps(details or {}),
                ),
            )
            row = conn.execute(
                """
                SELECT id FROM task_overlap_alerts
                WHERE subtask_key = ? AND conflicting_subtask_key = ?
                """,
                (subtask_key, conflicting_subtask_key),
            ).fetchone()
        return int(row["id"]) if row is not None else 0

    def update_task_overlap_alert_status(self, alert_id: int, status: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE task_overlap_alerts
                SET status = ?, updated_at = CURRENT_TIMESTAMP,
                    approved_at = CASE WHEN ? = 'approved' THEN COALESCE(approved_at, CURRENT_TIMESTAMP) ELSE approved_at END,
                    resolved_at = CASE WHEN ? = 'resolved' THEN COALESCE(resolved_at, CURRENT_TIMESTAMP) ELSE resolved_at END
                WHERE id = ?
                """,
                (status, status, status, alert_id),
            )

    def get_task_overlap_alert(self, alert_id: int) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM task_overlap_alerts WHERE id = ?",
                (alert_id,),
            ).fetchone()
        return row

    def get_task_overlap_alert_for_pair(self, subtask_key: str, conflicting_subtask_key: str) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM task_overlap_alerts
                WHERE subtask_key = ? AND conflicting_subtask_key = ?
                """,
                (subtask_key, conflicting_subtask_key),
            ).fetchone()
        return row

    def list_task_overlap_alerts(
        self,
        status: Optional[str] = None,
        limit: int = 200,
    ) -> List[sqlite3.Row]:
        query = "SELECT * FROM task_overlap_alerts"
        params: List[Any] = []
        if status:
            query += " WHERE status = ?"
            params.append(status)
        query += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return rows

    def list_task_overlap_alerts_for_subtask(
        self,
        subtask_key: str,
        status: Optional[str] = None,
        limit: int = 100,
    ) -> List[sqlite3.Row]:
        query = """
            SELECT * FROM task_overlap_alerts
            WHERE subtask_key = ?
        """
        params: List[Any] = [subtask_key]
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return rows

    def save_preview_session(
        self,
        subtask_key: str,
        status: str,
        *,
        pid: int = 0,
        port: int = 0,
        base_url: str = "",
        package_dir: str = "",
        worktree_path: str = "",
        command: List[str] | None = None,
        stdout_path: str = "",
        stderr_path: str = "",
        last_error: str = "",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO preview_sessions (
                    subtask_key, preview_type, status, pid, port, base_url, package_dir,
                    worktree_path, command_json, stdout_path, stderr_path, last_error, stopped_at
                )
                VALUES (?, 'web', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CASE WHEN ? = 'running' THEN NULL ELSE CURRENT_TIMESTAMP END)
                ON CONFLICT(subtask_key) DO UPDATE SET
                    status = excluded.status,
                    pid = excluded.pid,
                    port = excluded.port,
                    base_url = excluded.base_url,
                    package_dir = excluded.package_dir,
                    worktree_path = excluded.worktree_path,
                    command_json = excluded.command_json,
                    stdout_path = excluded.stdout_path,
                    stderr_path = excluded.stderr_path,
                    last_error = excluded.last_error,
                    updated_at = CURRENT_TIMESTAMP,
                    stopped_at = CASE
                        WHEN excluded.status = 'running' THEN NULL
                        ELSE CURRENT_TIMESTAMP
                    END
                """,
                (
                    subtask_key,
                    status,
                    pid,
                    port,
                    base_url,
                    package_dir,
                    worktree_path,
                    json.dumps(command or []),
                    stdout_path,
                    stderr_path,
                    last_error,
                    status,
                ),
            )

    def get_preview_session(self, subtask_key: str) -> Optional[sqlite3.Row]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM preview_sessions WHERE subtask_key = ?",
                (subtask_key,),
            ).fetchone()
        return row

    def update_preview_session_status(self, subtask_key: str, status: str, last_error: str = "") -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE preview_sessions
                SET status = ?, last_error = ?, updated_at = CURRENT_TIMESTAMP,
                    stopped_at = CASE WHEN ? = 'running' THEN NULL ELSE CURRENT_TIMESTAMP END
                WHERE subtask_key = ?
                """,
                (status, last_error, status, subtask_key),
            )

    def list_preview_sessions(self, status: Optional[str] = None, limit: int = 200) -> List[sqlite3.Row]:
        query = "SELECT * FROM preview_sessions"
        params: List[Any] = []
        if status:
            query += " WHERE status = ?"
            params.append(status)
        query += " ORDER BY updated_at DESC, subtask_key ASC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return rows

    def rows_to_dicts(self, rows: Iterable[sqlite3.Row]) -> List[Dict[str, Any]]:
        return [dict(row) for row in rows]
