"""Jira Cloud REST API adapter."""

from __future__ import annotations

import base64
import re
from typing import Any, Dict, Iterable, List, Optional

from ..adf import adf_to_text, plain_text_to_adf
from ..config import AppConfig
from ..exceptions import IntegrationError, WorkflowConfigurationError
from ..json_utils import extract_json_object
from ..models import SubtaskPlan, TicketEnvelope
from .http import JsonHttpClient

URL_PATTERN = re.compile(r"https?://[^\s)>]+")
HEADING_PATTERN = re.compile(r"^\s{0,3}(#{1,6}\s+.+|[A-Za-z][A-Za-z \-/]+:)\s*$")
METADATA_BLOCK_PATTERN = re.compile(
    r"(?is)(?:codex metadata|automation metadata|orchestrator metadata)\s*:?\s*```(?:json)?\s*(\{.*?\})\s*```"
)


class JiraClient:
    def __init__(self, config: AppConfig, http_client: Optional[JsonHttpClient] = None) -> None:
        self.config = config
        self.http = http_client or JsonHttpClient(
            max_attempts=config.http_retry_attempts,
            backoff_seconds=config.http_retry_backoff_seconds,
        )

    def _base_headers(self) -> Dict[str, str]:
        if not (self.config.jira_user_email and self.config.jira_api_token):
            raise IntegrationError("JIRA_USER_EMAIL and JIRA_API_TOKEN are required for Jira Cloud REST")
        token = f"{self.config.jira_user_email}:{self.config.jira_api_token}".encode("utf-8")
        basic = base64.b64encode(token).decode("ascii")
        return {
            "Authorization": f"Basic {basic}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _url(self, path: str) -> str:
        return f"{self.config.jira_rest_base_url}{path}"

    def _issue_type_field(self, issue_type: str) -> Dict[str, str]:
        value = str(issue_type or "").strip()
        if value.isdigit():
            return {"id": value}
        return {"name": value}

    def get_current_user(self) -> Dict[str, Any]:
        response = self.http.request_json(
            "GET",
            self._url("/rest/api/3/myself"),
            self._base_headers(),
        )
        if not isinstance(response, dict) or "accountId" not in response:
            raise IntegrationError(f"Unexpected Jira current-user response: {response}")
        return response

    def search_parent_tickets(self) -> List[TicketEnvelope]:
        payload = {
            "jql": self.config.jira_parent_jql,
            "maxResults": self.config.max_parent_results,
            "fields": ["summary", "description", "labels", "issuelinks", "status", "subtasks", "parent"],
        }
        response = self.http.request_json("POST", self._url("/rest/api/3/search/jql"), self._base_headers(), payload)
        return [self._normalize_issue(issue) for issue in response.get("issues", [])]

    def fetch_ticket(self, jira_key: str) -> TicketEnvelope:
        response = self.http.request_json(
            "GET",
            self._url(f"/rest/api/3/issue/{jira_key}?fields=summary,description,labels,issuelinks,status,subtasks,parent"),
            self._base_headers(),
        )
        return self._normalize_issue(response)

    def list_subtasks_for_parent(self, parent_key: str) -> List[TicketEnvelope]:
        response = self.http.request_json(
            "GET",
            self._url(f"/rest/api/3/issue/{parent_key}?fields=subtasks"),
            self._base_headers(),
        )
        fields = response.get("fields") or {}
        subtask_keys: List[str] = []
        for item in fields.get("subtasks") or []:
            key = str((item or {}).get("key") or "").strip()
            if key:
                subtask_keys.append(key)
        return [self.fetch_ticket(key) for key in subtask_keys]

    def get_issue_status(self, jira_key: str) -> str:
        response = self.http.request_json(
            "GET",
            self._url(f"/rest/api/3/issue/{jira_key}?fields=status"),
            self._base_headers(),
        )
        try:
            return response["fields"]["status"]["name"].strip()
        except (KeyError, TypeError) as exc:
            raise IntegrationError(f"Jira status response missing expected fields for {jira_key}: {response}") from exc

    def add_comment(self, jira_key: str, text: str) -> None:
        payload = {"body": plain_text_to_adf(text)}
        try:
            self.http.request_json(
                "POST",
                self._url(f"/rest/api/3/issue/{jira_key}/comment"),
                self._base_headers(),
                payload,
            )
            return
        except IntegrationError as exc:
            if "CONTENT_LIMIT_EXCEEDED" not in str(exc):
                raise
        truncated = self._truncate_comment_text(text)
        retry_payload = {"body": plain_text_to_adf(truncated)}
        self.http.request_json(
            "POST",
            self._url(f"/rest/api/3/issue/{jira_key}/comment"),
            self._base_headers(),
            retry_payload,
        )

    def list_issue_comments(self, jira_key: str) -> List[Dict[str, Any]]:
        response = self.http.request_json(
            "GET",
            self._url(f"/rest/api/3/issue/{jira_key}/comment"),
            self._base_headers(),
        )
        normalized: List[Dict[str, Any]] = []
        for item in response.get("comments", []):
            normalized.append(
                {
                    "id": str(item.get("id", "")),
                    "author": ((item.get("author") or {}).get("displayName") or "").strip(),
                    "body": adf_to_text(item.get("body")).strip(),
                    "created_at": str(item.get("created") or "").strip(),
                    "updated_at": str(item.get("updated") or "").strip(),
                }
            )
        return normalized

    def create_subtask(self, parent_key: str, plan: SubtaskPlan, labels: Iterable[str]) -> str:
        payload = {
            "fields": {
                "project": {"key": parent_key.split("-", 1)[0]},
                "parent": {"key": parent_key},
                "summary": plan.title,
                "issuetype": self._issue_type_field(self.config.jira_subtask_issue_type),
                "labels": sorted(set([*labels, "codex-managed"])),
                "description": plain_text_to_adf(self._render_subtask_description(parent_key, plan)),
            }
        }
        response = self.http.request_json(
            "POST",
            self._url("/rest/api/3/issue"),
            self._base_headers(),
            payload,
        )
        key = response.get("key")
        if not key:
            raise IntegrationError(f"Jira create subtask response missing key: {response}")
        return key

    def create_issue(
        self,
        project_key: str,
        summary: str,
        description: str,
        labels: Iterable[str],
        issue_type: str = "",
    ) -> str:
        selected_issue_type = issue_type.strip() or self.config.jira_generated_issue_type
        payload = {
            "fields": {
                "project": {"key": project_key},
                "summary": summary,
                "issuetype": self._issue_type_field(selected_issue_type),
                "labels": sorted(set(labels)),
                "description": plain_text_to_adf(description),
            }
        }
        response = self.http.request_json(
            "POST",
            self._url("/rest/api/3/issue"),
            self._base_headers(),
            payload,
        )
        key = response.get("key")
        if not key:
            raise IntegrationError(f"Jira create issue response missing key: {response}")
        return key

    def create_issue_link(self, blocked_issue_key: str, blocking_issue_key: str) -> None:
        payload = {
            "type": {"name": "Blocks"},
            "inwardIssue": {"key": blocking_issue_key},
            "outwardIssue": {"key": blocked_issue_key},
        }
        self.http.request_json(
            "POST",
            self._url("/rest/api/3/issueLink"),
            self._base_headers(),
            payload,
        )

    def remove_issue_link(self, blocked_issue_key: str, blocking_issue_key: str) -> int:
        response = self.http.request_json(
            "GET",
            self._url(f"/rest/api/3/issue/{blocked_issue_key}?fields=issuelinks"),
            self._base_headers(),
        )
        removed = 0
        issue_links = ((response.get("fields") or {}).get("issuelinks") or [])
        for link in issue_links:
            link_id = str(link.get("id") or "").strip()
            if not link_id:
                continue
            if not self._issue_link_matches_block_relation(link, blocked_issue_key, blocking_issue_key):
                continue
            self.http.request_json(
                "DELETE",
                self._url(f"/rest/api/3/issueLink/{link_id}"),
                self._base_headers(),
            )
            removed += 1
        return removed

    def transition_issue(self, jira_key: str, transition_name: str) -> bool:
        transitions = self.http.request_json(
            "GET",
            self._url(f"/rest/api/3/issue/{jira_key}/transitions"),
            self._base_headers(),
        ).get("transitions", [])
        target = None
        for transition in transitions:
            if transition.get("name", "").strip().lower() == transition_name.strip().lower():
                target = transition
                break
        if not target:
            current_status = self.get_issue_status(jira_key)
            if current_status.strip().lower() == transition_name.strip().lower():
                return True
            available_names = sorted(
                transition.get("name", "").strip()
                for transition in transitions
                if transition.get("name")
            )
            raise WorkflowConfigurationError(
                f"Required Jira transition '{transition_name}' is not available for {jira_key}. "
                f"Current status is '{current_status}'. Available transitions: {available_names or 'none'}"
            )
        self.http.request_json(
            "POST",
            self._url(f"/rest/api/3/issue/{jira_key}/transitions"),
            self._base_headers(),
            {"transition": {"id": target["id"]}},
        )
        return True

    def _normalize_issue(self, issue: Dict[str, Any]) -> TicketEnvelope:
        fields = issue.get("fields", {})
        description_text = adf_to_text(fields.get("description")).strip()
        metadata = self._extract_metadata(description_text)
        dependencies = sorted(
            set(metadata["dependencies"] + self._extract_issue_link_keys(fields.get("issuelinks", [])))
        )
        target_repo = metadata["repo"] or self.config.github_repository
        base_branch = metadata["base_branch"] or self.config.default_base_branch
        parent = fields.get("parent") or {}
        parent_key = str(parent.get("key") or "").strip() if isinstance(parent, dict) else ""
        return TicketEnvelope(
            jira_key=issue["key"],
            issue_id=str(issue["id"]),
            summary=fields.get("summary", "").strip(),
            description=description_text,
            acceptance_criteria=metadata["acceptance_criteria"],
            labels=list(fields.get("labels", [])),
            linked_docs=sorted(set(URL_PATTERN.findall(description_text))),
            target_repo=target_repo,
            base_branch=base_branch,
            dependencies=dependencies,
            parent_key=parent_key or None,
            current_status=((fields.get("status") or {}).get("name") or "").strip(),
        )

    def _extract_issue_link_keys(self, issue_links: List[Dict[str, Any]]) -> List[str]:
        keys: List[str] = []
        for link in issue_links:
            blocking_key = self._extract_blocking_issue_key(link)
            if blocking_key:
                keys.append(blocking_key)
        return keys

    def _extract_blocking_issue_key(self, link: Dict[str, Any]) -> Optional[str]:
        link_type = link.get("type") or {}
        inward_label = str(link_type.get("inward") or "").strip().lower()
        outward_label = str(link_type.get("outward") or "").strip().lower()
        outward = link.get("outwardIssue")
        inward = link.get("inwardIssue")
        if inward_label == "is blocked by" and isinstance(inward, dict) and inward.get("key"):
            return str(inward["key"]).strip()
        if outward_label == "is blocked by" and isinstance(outward, dict) and outward.get("key"):
            return str(outward["key"]).strip()
        return None

    def _issue_link_matches_block_relation(
        self,
        link: Dict[str, Any],
        blocked_issue_key: str,
        blocking_issue_key: str,
    ) -> bool:
        link_type = link.get("type") or {}
        inward_label = str(link_type.get("inward") or "").strip().lower()
        outward_label = str(link_type.get("outward") or "").strip().lower()
        inward = link.get("inwardIssue") or {}
        outward = link.get("outwardIssue") or {}
        inward_key = str(inward.get("key") or "").strip()
        outward_key = str(outward.get("key") or "").strip()
        if inward_label == "is blocked by" and inward_key == blocking_issue_key:
            return True
        if outward_label == "blocks" and outward_key == blocked_issue_key and inward_key == blocking_issue_key:
            return True
        if outward_label == "is blocked by" and outward_key == blocking_issue_key:
            return True
        return False

    def _extract_metadata(self, text: str) -> Dict[str, Any]:
        structured = self._extract_structured_metadata(text)
        repo = structured.get("repo") or self._extract_field(text, ("Repo", "Repository"))
        base_branch = structured.get("base_branch") or self._extract_field(
            text, ("Base Branch", "BaseBranch", "Branch")
        )
        acceptance_criteria = self._normalize_list(structured.get("acceptance_criteria")) or self._extract_section_items(
            text,
            ("Acceptance Criteria", "Definition of Done", "Done Criteria"),
        )
        dependencies = self._normalize_list(structured.get("dependencies")) or self._extract_section_items(
            text, ("Dependencies", "Depends On")
        )
        return {
            "repo": repo,
            "base_branch": base_branch,
            "acceptance_criteria": acceptance_criteria,
            "dependencies": dependencies,
        }

    def _extract_structured_metadata(self, text: str) -> Dict[str, Any]:
        match = METADATA_BLOCK_PATTERN.search(text)
        if not match:
            return {}
        try:
            payload = extract_json_object(match.group(1))
        except ValueError:
            return {}
        if not isinstance(payload, dict):
            return {}
        return payload

    def _normalize_list(self, value: Any) -> List[str]:
        if not isinstance(value, list):
            return []
        return [str(item).strip() for item in value if str(item).strip()]

    def _extract_field(self, text: str, field_names: Iterable[str]) -> str:
        field_pattern = "|".join(re.escape(name) for name in field_names)
        match = re.search(rf"(?im)^\s*(?:{field_pattern})\s*:\s*(.+?)\s*$", text)
        return match.group(1).strip() if match else ""

    def _truncate_comment_text(self, text: str, max_chars: int = 12000, max_lines: int = 120) -> str:
        lines = text.splitlines()
        clipped = lines[:max_lines]
        remaining = max(0, len(lines) - len(clipped))
        suffix = ""
        if remaining:
            suffix = f"\n\n[자동 축약] 코멘트 원문이 너무 길어 상위 {len(clipped)}줄만 남기고 {remaining}줄을 생략했습니다."
        truncated = "\n".join(clipped) + suffix
        if len(truncated) > max_chars:
            truncated = truncated[: max_chars - 80].rstrip() + "\n\n[자동 축약] 나머지 내용 생략"
        return truncated

    def _extract_section_items(self, text: str, headings: Iterable[str]) -> List[str]:
        lines = text.splitlines()
        heading_names = {heading.strip().lower() for heading in headings}
        capture = False
        results: List[str] = []
        for raw_line in lines:
            line = raw_line.rstrip()
            normalized = line.strip().strip(":").lstrip("#").strip().lower()
            if normalized in heading_names:
                capture = True
                continue
            if capture and HEADING_PATTERN.match(line) and normalized not in heading_names:
                break
            if not capture:
                continue
            stripped = line.strip()
            if not stripped:
                if results:
                    continue
                continue
            if stripped.startswith(("- [ ]", "- [x]", "- ", "* ")):
                parts = stripped.split(" ", 1)
                if len(parts) == 2:
                    results.append(parts[1].strip())
            elif re.match(r"^\d+\.\s+", stripped):
                results.append(re.sub(r"^\d+\.\s+", "", stripped))
            else:
                if results:
                    break
                results.append(stripped)
        return results

    def _render_subtask_description(self, parent_key: str, plan: SubtaskPlan) -> str:
        lines = [
            f"부모 티켓: {parent_key}",
            "",
            plan.description,
        ]
        lines.extend(["", f"작업 프로파일: {getattr(plan, 'task_profile', 'code_change')}"])
        if getattr(plan, "deliverable_type", None):
            lines.append(f"산출물 유형: {plan.deliverable_type}")
        if plan.execution_mode != "claude_code":
            lines.extend(["", f"실행 모드: {plan.execution_mode}"])
        if plan.image_prompt:
            lines.extend(["", f"이미지 프롬프트: {plan.image_prompt}"])
        if plan.image_output_path:
            lines.extend(["", f"이미지 출력 경로: {plan.image_output_path}"])
        if plan.image_size and plan.image_size != "auto":
            lines.extend(["", f"이미지 크기: {plan.image_size}"])
        if plan.image_quality and plan.image_quality != "auto":
            lines.extend(["", f"이미지 품질: {plan.image_quality}"])
        if plan.image_background and plan.image_background != "auto":
            lines.extend(["", f"이미지 배경: {plan.image_background}"])
        if plan.image_output_format and plan.image_output_format != "png":
            lines.extend(["", f"이미지 출력 형식: {plan.image_output_format}"])
        if plan.acceptance_criteria:
            lines.extend(["", "완료 기준:"])
            lines.extend(f"- {item}" for item in plan.acceptance_criteria)
        if plan.allowed_paths:
            lines.extend(["", "허용 경로:"])
            lines.extend(f"- {item}" for item in plan.allowed_paths)
        if plan.test_commands:
            lines.extend(["", "테스트 명령:"])
            lines.extend(f"- {item}" for item in plan.test_commands)
        if plan.dependencies:
            lines.extend(["", "선행 작업:"])
            lines.extend(f"- {item}" for item in plan.dependencies)
            release_condition = "병합 후" if getattr(plan, "dependency_completion_mode", "review") == "merged" else "PR 생성 후"
            lines.extend(["", f"의존성 해제 조건: {release_condition}"])
        return "\n".join(lines).strip()

    def render_generated_issue_description(
        self,
        source_ticket_key: str,
        plan: SubtaskPlan,
        repo: str,
        base_branch: str,
    ) -> str:
        lines = [
            f"생성 원본 티켓: {source_ticket_key}",
            f"대상 저장소: {repo}",
            f"기준 브랜치: {base_branch}",
            "",
            plan.description,
        ]
        lines.extend(["", f"작업 프로파일: {getattr(plan, 'task_profile', 'code_change')}"])
        if getattr(plan, "deliverable_type", None):
            lines.append(f"산출물 유형: {plan.deliverable_type}")
        if plan.acceptance_criteria:
            lines.extend(["", "완료 기준:"])
            lines.extend(f"- {item}" for item in plan.acceptance_criteria)
        if plan.allowed_paths:
            lines.extend(["", "권장 작업 범위:"])
            lines.extend(f"- {item}" for item in plan.allowed_paths)
        if plan.test_commands:
            lines.extend(["", "권장 검증 명령:"])
            lines.extend(f"- {item}" for item in plan.test_commands)
        if plan.dependencies:
            lines.extend(["", "선행 이슈:"])
            lines.extend(f"- {item}" for item in plan.dependencies)
        return "\n".join(lines).strip()
