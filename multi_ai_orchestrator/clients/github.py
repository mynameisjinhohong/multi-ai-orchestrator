"""GitHub REST adapter for pull request management."""

from __future__ import annotations

import json
import subprocess
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from ..config import AppConfig
from ..exceptions import CommandError, IntegrationError
from ..gitops import build_execution_env, resolve_executable
from ..json_utils import digest_json
from ..models import PRPayload
from .http import JsonHttpClient

AUTOMATED_REVIEW_MARKER = "[자동 PR 검토]"
REWORK_COMPLETED_MARKER = "--수정 작업 완료--"


class GitHubClient:
    def __init__(self, config: AppConfig, http_client: Optional[JsonHttpClient] = None) -> None:
        self.config = config
        self.http = http_client or JsonHttpClient(
            max_attempts=config.http_retry_attempts,
            backoff_seconds=config.http_retry_backoff_seconds,
        )

    def _token(self) -> str:
        if self.config.github_token:
            return self.config.github_token
        execution_env = build_execution_env()
        gh_binary = resolve_executable("gh", execution_env) or "gh"
        result = subprocess.run(
            [gh_binary, "auth", "token"],
            cwd=str(self.config.repo_root),
            capture_output=True,
            text=True,
            env=execution_env,
        )
        if result.returncode != 0:
            raise CommandError(
                "Unable to resolve GitHub token from GITHUB_TOKEN or gh auth token:\n"
                + result.stderr.strip()
            )
        return result.stdout.strip()

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _url(self, path: str, query: Optional[Dict[str, str]] = None) -> str:
        if query:
            return f"{self.config.github_api_base}{path}?{urlencode(query)}"
        return f"{self.config.github_api_base}{path}"

    def find_open_pull_request(self, branch_name: str) -> Optional[Dict[str, Any]]:
        owner = self.config.github_repository.split("/", 1)[0]
        response = self.http.request_json(
            "GET",
            self._url(
                f"/repos/{self.config.github_repository}/pulls",
                {"state": "open", "head": f"{owner}:{branch_name}"},
            ),
            headers=self._headers(),
        )
        if isinstance(response, list):
            return response[0] if response else None
        if isinstance(response, dict) and "items" in response:
            items = response.get("items", [])
            return items[0] if items else None
        return None

    def ensure_pull_request(self, head_branch: str, base_branch: str, payload: PRPayload) -> Dict[str, Any]:
        existing = self.find_open_pull_request(head_branch)
        if existing:
            return existing
        response = self.http.request_json(
            "POST",
            self._url(f"/repos/{self.config.github_repository}/pulls"),
            headers=self._headers(),
            payload={
                "title": payload.title,
                "body": payload.body,
                "head": head_branch,
                "base": base_branch,
            },
        )
        if "number" not in response:
            raise IntegrationError(f"GitHub PR response missing number: {json.dumps(response)}")
        return response

    def get_pull_request(self, pr_number: int) -> Dict[str, Any]:
        response = self.http.request_json(
            "GET",
            self._url(f"/repos/{self.config.github_repository}/pulls/{pr_number}"),
            headers=self._headers(),
        )
        if not isinstance(response, dict) or "number" not in response:
            raise IntegrationError(f"Unexpected GitHub pull request response: {json.dumps(response)}")
        return response

    def merge_pull_request(
        self,
        pr_number: int,
        *,
        commit_title: str = "",
        commit_message: str = "",
        merge_method: str = "",
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {}
        if commit_title.strip():
            payload["commit_title"] = commit_title.strip()
        if commit_message.strip():
            payload["commit_message"] = commit_message.strip()
        if merge_method.strip():
            payload["merge_method"] = merge_method.strip()
        response = self.http.request_json(
            "PUT",
            self._url(f"/repos/{self.config.github_repository}/pulls/{pr_number}/merge"),
            headers=self._headers(),
            payload=payload,
        )
        if not isinstance(response, dict):
            raise IntegrationError(f"Unexpected GitHub merge response: {json.dumps(response)}")
        return response

    def list_pull_request_reviews(self, pr_number: int) -> List[Dict[str, Any]]:
        response = self.http.request_json(
            "GET",
            self._url(f"/repos/{self.config.github_repository}/pulls/{pr_number}/reviews", {"per_page": "100"}),
            headers=self._headers(),
        )
        return response if isinstance(response, list) else []

    def list_pull_request_review_comments(self, pr_number: int) -> List[Dict[str, Any]]:
        response = self.http.request_json(
            "GET",
            self._url(f"/repos/{self.config.github_repository}/pulls/{pr_number}/comments", {"per_page": "100"}),
            headers=self._headers(),
        )
        return response if isinstance(response, list) else []

    def list_pull_request_issue_comments(self, pr_number: int) -> List[Dict[str, Any]]:
        response = self.http.request_json(
            "GET",
            self._url(f"/repos/{self.config.github_repository}/issues/{pr_number}/comments", {"per_page": "100"}),
            headers=self._headers(),
        )
        return response if isinstance(response, list) else []

    def list_pull_request_files(self, pr_number: int) -> List[Dict[str, Any]]:
        response = self.http.request_json(
            "GET",
            self._url(f"/repos/{self.config.github_repository}/pulls/{pr_number}/files", {"per_page": "100"}),
            headers=self._headers(),
        )
        return response if isinstance(response, list) else []

    def add_issue_comment(self, issue_number: int, body: str) -> Dict[str, Any]:
        response = self.http.request_json(
            "POST",
            self._url(f"/repos/{self.config.github_repository}/issues/{issue_number}/comments"),
            headers=self._headers(),
            payload={"body": body},
        )
        if not isinstance(response, dict) or "id" not in response:
            raise IntegrationError(f"Unexpected GitHub issue comment response: {json.dumps(response)}")
        return response

    def collect_review_feedback(self, pr_number: int) -> Dict[str, Any]:
        pr = self.get_pull_request(pr_number)
        issue_comments = self.list_pull_request_issue_comments(pr_number)
        items: List[Dict[str, Any]] = []
        completion_marker_timestamp = self._latest_rework_completion_timestamp(issue_comments)

        for review in self.list_pull_request_reviews(pr_number):
            login = ((review.get("user") or {}).get("login") or "").strip()
            body = (review.get("body") or "").strip()
            state = (review.get("state") or "").strip().upper()
            if not login:
                continue
            if self._is_automated_comment(body) or self._is_rework_completion_comment(body):
                continue
            if state not in {"COMMENTED", "CHANGES_REQUESTED"}:
                continue
            if not body and state == "CHANGES_REQUESTED":
                body = "리뷰어가 변경 요청 상태로 전환했습니다."
            if not body:
                continue
            timestamp = review.get("submitted_at") or review.get("submittedAt") or review.get("created_at") or ""
            if completion_marker_timestamp and timestamp and timestamp <= completion_marker_timestamp:
                continue
            items.append(
                {
                    "kind": "review",
                    "id": f"review:{review.get('id')}",
                    "author": login,
                    "state": state,
                    "path": "",
                    "body": body,
                    "timestamp": timestamp,
                }
            )

        for comment in self.list_pull_request_review_comments(pr_number):
            login = ((comment.get("user") or {}).get("login") or "").strip()
            body = (comment.get("body") or "").strip()
            if not login or not body:
                continue
            if self._is_automated_comment(body) or self._is_rework_completion_comment(body):
                continue
            timestamp = comment.get("updated_at") or comment.get("created_at") or ""
            if completion_marker_timestamp and timestamp and timestamp <= completion_marker_timestamp:
                continue
            items.append(
                {
                    "kind": "review_comment",
                    "id": f"review_comment:{comment.get('id')}",
                    "author": login,
                    "state": "",
                    "path": (comment.get("path") or "").strip(),
                    "body": body,
                    "timestamp": timestamp,
                }
            )

        for comment in issue_comments:
            login = ((comment.get("user") or {}).get("login") or "").strip()
            body = (comment.get("body") or "").strip()
            if not login or not body:
                continue
            if self._is_automated_comment(body) or self._is_rework_completion_comment(body):
                continue
            timestamp = comment.get("updated_at") or comment.get("created_at") or ""
            if completion_marker_timestamp and timestamp and timestamp <= completion_marker_timestamp:
                continue
            items.append(
                {
                    "kind": "issue_comment",
                    "id": f"issue_comment:{comment.get('id')}",
                    "author": login,
                    "state": "",
                    "path": "",
                    "body": body,
                    "timestamp": timestamp,
                }
            )

        items.sort(key=lambda item: (item.get("timestamp", ""), item.get("id", "")))
        return {
            "number": pr_number,
            "url": pr.get("html_url") or pr.get("url", ""),
            "state": pr.get("state", ""),
            "merged": bool(pr.get("merged", False)),
            "mergeable": pr.get("mergeable", ""),
            "merge_state_status": pr.get("mergeStateStatus") or pr.get("merge_state_status") or pr.get("mergeable_state") or "",
            "head_sha": ((pr.get("head") or {}).get("sha")) or "",
            "base_sha": ((pr.get("base") or {}).get("sha")) or "",
            "updated_at": pr.get("updated_at") or "",
            "title": pr.get("title", ""),
            "author": (pr.get("user") or {}).get("login", ""),
            "items": items,
            "digest": digest_json(
                [
                    {
                        "id": item["id"],
                        "timestamp": item["timestamp"],
                        "body": item["body"],
                    }
                    for item in items
                ]
            ),
        }

    def _latest_rework_completion_timestamp(self, issue_comments: List[Dict[str, Any]]) -> str:
        timestamps = []
        for comment in issue_comments:
            body = (comment.get("body") or "").strip()
            if not self._is_rework_completion_comment(body):
                continue
            timestamp = comment.get("updated_at") or comment.get("created_at") or ""
            if timestamp:
                timestamps.append(str(timestamp))
        return max(timestamps) if timestamps else ""

    def _is_automated_comment(self, body: str) -> bool:
        return body.strip().startswith(AUTOMATED_REVIEW_MARKER)

    def _is_rework_completion_comment(self, body: str) -> bool:
        return body.strip().startswith(REWORK_COMPLETED_MARKER)
