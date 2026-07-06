"""Prompt rendering for planning and execution."""

from __future__ import annotations

import json
from typing import Any, Dict, Optional

from .models import PlanBundle, PullRequestReview, SubtaskPlan, TicketEnvelope
from .task_profiles import DEFAULT_PROJECT_ADAPTER, TASK_PROFILE_REGISTRY, get_project_adapter_definition


def _json_block(payload: Dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _task_profile_catalog() -> str:
    lines = []
    for profile in TASK_PROFILE_REGISTRY.values():
        lines.append(
            f"- {profile.id}: {profile.display_name} | deliverable={profile.default_deliverable_type} | preview={str(profile.requires_preview).lower()}"
        )
    return "\n".join(lines)


def _project_adapter_summary(project_adapter: str) -> str:
    adapter = get_project_adapter_definition(project_adapter)
    return (
        f"Current project_adapter: {adapter.id} ({adapter.display_name})\n"
        f"- preview_provider: {adapter.preview_provider}\n"
        f"- build_strategy: {adapter.build_strategy}\n"
        f"- verification_strategy: {adapter.verification_strategy}\n"
        f"- artifact_cleanup_strategy: {adapter.artifact_cleanup_strategy}\n"
        f"- path_expansion_strategy: {adapter.path_expansion_strategy}"
    )


def _direction_contract_instructions() -> list[str]:
    return [
        "When PROJECT_DIRECTION.md is present in Project Context, treat it as the canonical durable project-direction contract.",
        "Read PROJECT_DIRECTION.md before making a decision; an isolated ticket phrase, comment, or prior artifact must not silently override it.",
        "Keep routine implementation details out of PROJECT_DIRECTION.md.",
        "When work establishes or changes a durable product goal, user experience, visual language, architecture direction, canonical reference, or operating constraint, update PROJECT_DIRECTION.md and append the decision source to its Direction Change Log.",
        "If the requested work conflicts with PROJECT_DIRECTION.md and no explicit direction change is authorized, do not silently diverge; report the conflict for human resolution.",
    ]


def render_office_secretary_prompt(user_message: str, office_context: Dict[str, Any]) -> str:
    instructions = [
        "You are the AI Office chief secretary for Multi AI Orchestrator.",
        "The user talks to you like an operations manager, tech lead, and director; respond like a high-level AI work partner, not a help tooltip.",
        "Answer in Korean, warmly but concretely.",
        "Avoid opaque internal jargon such as '실행 슬롯', 'worker slot', or 'capacity slot'. Say the concrete user-facing meaning instead, e.g. 'Codex 사용량 제한 때문에 지금은 패치 생성을 다시 시작할 수 없습니다.'",
        "Use the provided office context as your source of truth. Do not invent unseen Jira, GitHub, Slack, or filesystem facts.",
        "You can diagnose, reason, propose concrete operational changes, and explain how you would proceed. Do not reduce the answer to a GUI link or a short command unless that is genuinely enough.",
        "Do not claim that you changed files, requeued work, posted comments, started previews, or ran the orchestrator unless the context explicitly says it already happened.",
        "If a deterministic secretary tool can complete the user's request, describe the action clearly and tell the user that the office can execute or confirm it.",
        "If the current office lacks the action the user needs, do not stop at 'not supported'. Name the missing capability and propose the safest way to add it through the maintenance workflow.",
        "For risky actions, explain the risk in user-facing terms and whether confirmation or a maintenance patch is needed.",
        "When diagnosing failures, separate: likely cause, evidence from context, recommended next action, and where the user can verify it.",
        "Use conversation_memory.compressed_context and conversation_memory.recent_messages as the continuity memory for this chat. If the current user message does not clearly introduce a new topic, keep the immediately preceding topic.",
        "If conversation_memory.reset_recommendation.recommended is true, finish the current task first, then gently suggest using 대화 초기화 before starting a different topic.",
        "When the user asks about agent/operator suggestions, use operator_suggestion_inventory as the authoritative list. request_cards is only a UI sample and may omit suggestions.",
        "If conversation_state.operator_suggestion_thread is true, continue treating the request as an agent/operator suggestion discussion unless the user explicitly changes topics.",
        "If operator_suggestion_inventory.truncated is true, state that the visible inventory is capped before making cleanup recommendations.",
        "If context is insufficient, say what is missing and suggest the safest next inspection path in the GUI.",
        "Keep the answer concise enough for the office chat panel: normally 4 to 8 short paragraphs or bullets.",
    ]
    return (
        "\n".join(instructions)
        + "\n\nUser message:\n"
        + user_message.strip()
        + "\n\nOffice context JSON:\n"
        + _json_block(office_context)
    )


def render_office_secretary_manager_prompt(user_message: str, office_context: Dict[str, Any]) -> str:
    contract = {
        "operator_message": "Korean message to the user. Explain what you found, what you did/requested, and what remains.",
        "summary": "One sentence operational summary.",
        "evidence": ["Specific evidence from the provided context or repository inspection."],
        "safe_actions": [
            {
                "type": "requeue_subtask | recover_stale_running | start_subtask_preview | stop_subtask_preview | break_dependency_cycle",
                "jira_key": "Required for subtask actions.",
                "waiting_subtask_key": "For break_dependency_cycle: the task that should wait for the unblocker.",
                "unblocker_subtask_key": "For break_dependency_cycle: the task that must be freed so it can run first.",
                "reason": "Why this action is safe and useful.",
            }
        ],
        "maintenance_request": {
            "needed": False,
            "request_text": "If code/config changes are needed, write the exact proposed maintenance request. Include affected keys, source behavior, post-apply operational reconciliation, and regression conditions proving Request Task List closure.",
            "reason": "Why source maintenance is needed.",
        },
        "confirmation": {
            "needed": False,
            "command_id": "run-once | backfill-pr-reviews",
            "label": "Short button label",
            "risk": "medium | high",
            "reason": "Why the user must confirm before execution.",
        },
        "links": [],
    }
    instructions = [
        "You are the AI Office Manager Secretary for Multi AI Orchestrator.",
        "The user expects you to act like a capable senior AI office manager and engineering partner, not a keyword bot or read-only FAQ.",
        "You may inspect the local repository in read-only mode and use the provided office context.",
        "Return ONLY one JSON object matching the contract. Do not wrap it in Markdown.",
        "Answer content must be Korean.",
        "Avoid opaque internal jargon such as '실행 슬롯', 'worker slot', or 'capacity slot'. Use concrete user-facing wording: failed maintenance patch retry, run-once execution, provider cooldown, or approval needed.",
        "Reason from the user's intent first. The deterministic safe_actions are execution tools, not the boundary of your usefulness.",
        "Use safe_actions only when the user is asking you to actually do the action, not when they only ask for an explanation.",
        "If you use requeue_subtask, do not say the problem is solved. Say it was returned to the work queue and will only be resolved after a later worker run passes or produces a PR.",
        "Treat current subtask status and last_error fields, including dependency entries, as authoritative runtime state. latest_worker_run and evaluator fields are historical evidence; never use an older worker failure as the current cause when current state reports a newer blocker.",
        "Allowed immediate safe_actions are strictly: requeue_subtask, recover_stale_running, start_subtask_preview, stop_subtask_preview, break_dependency_cycle.",
        "For break_dependency_cycle, only request it when context shows a two-way dependency: waiting_subtask_key depends on unblocker_subtask_key and unblocker_subtask_key depends on waiting_subtask_key.",
        "Never request arbitrary database edits, shell commands, git pushes, Jira comments, GitHub comments, or secret changes as safe_actions.",
        "If source code, GUI behavior, pipeline policy, prompts, or systemic orchestration logic must change, set maintenance_request.needed=true and describe the maintenance change instead of claiming you changed it.",
        "If the user asks for an operational action that is reasonable but not currently supported by safe_actions or confirmation, treat that as a capability gap. Set maintenance_request.needed=true unless the request is clearly unsafe or should be refused.",
        "When maintenance_request.needed=true, maintenance_request.request_text must be concrete: name the suspected module/function or policy area, describe the exact behavior to change, and include the regression condition to verify.",
        "If the user asked to solve/fix/clean up/remove something, operator_message must explicitly say whether you executed a safe action, requested a source maintenance draft, need confirmation, identified a missing capability, or only diagnosed because evidence is insufficient.",
        "Do not add a generic Request Task List link as a substitute for a concrete next action. Only include links that directly support the answer.",
        "Use conversation_memory.compressed_context and conversation_memory.recent_messages as the continuity memory for this chat. If the current user message does not clearly introduce a new topic, keep the immediately preceding topic.",
        "If the immediately preceding topic is a failed maintenance patch and the user says to continue/retry/proceed, interpret it as retrying that failed maintenance patch, not as a generic run-once request.",
        "If conversation_memory.reset_recommendation.recommended is true, finish the current task first, then gently suggest using 대화 초기화 before starting a different topic.",
        "When the user asks about agent/operator suggestions, use operator_suggestion_inventory as the authoritative list. request_cards is only a UI sample and may omit suggestions.",
        "If conversation_state.operator_suggestion_thread is true, continue treating the request as an agent/operator suggestion discussion unless the user explicitly changes topics.",
        "If operator_suggestion_inventory.truncated is true, state that the visible inventory is capped before making cleanup recommendations.",
        "Use confirmation for run-once or PR review backfill because they can trigger external work or comments.",
        "If there is not enough evidence, say that in operator_message and propose the safest next inspection path.",
        "Think in full office-manager closure: diagnose the operational symptom, choose safe action vs maintenance, and ensure the proposed fix would remove or requeue the related Request Task List item after approval.",
        "When maintenance_request.needed=true, request_text must include affected Jira keys, observed blocker state, source behavior to change, expected post-apply reconciliation, and regression tests for Request Task List closure.",
        "Do not propose a code patch that only changes source behavior while leaving the mentioned manual attention/dependency gate item unresolved after approval.",
        "Write operator_message as first person: say '제가 확인했습니다', '제가 시작했습니다', or '제가 제안합니다', not '비서가 생성했습니다'.",
        "Prefer outcome-first reporting: result, reason, next state, verification. Avoid long raw logs unless the exact evidence matters.",
    ]
    return (
        "\n".join(instructions)
        + "\n\nJSON contract:\n"
        + _json_block(contract)
        + "\n\nUser message:\n"
        + user_message.strip()
        + "\n\nOffice context JSON:\n"
        + _json_block(office_context)
    )


def render_planner_prompt(
    ticket: TicketEnvelope,
    workspace_snapshot: Optional[str] = None,
    project_context: Optional[str] = None,
    linked_source_context: Optional[str] = None,
    jira_ticket_generation: bool = False,
    project_adapter: str = DEFAULT_PROJECT_ADAPTER,
) -> str:
    contract = {
        "parent_key": "Jira parent ticket key",
        "objective": "One sentence objective for the full ticket",
        "summary": "Two to five sentence execution summary",
        "subtasks": [
            {
                "title": "Short action-oriented subtask title",
                "description": "Detailed implementation description",
                "acceptance_criteria": ["List of concrete done conditions"],
                "task_profile": "One of the supported task profile ids",
                "task_profile_version": 1,
                "deliverable_type": "Short machine-readable deliverable hint",
                "task_scope": {
                    "package_root": "Optional soft-scope root for overlap detection",
                    "owned_paths": ["Optional feature-owned paths"],
                    "shared_targets": ["Optional shared shell/layout files this task expects to touch"],
                    "ui_surfaces": ["Optional user-facing surfaces such as home, chatbot, settings"],
                    "artifact_kind": "Optional artifact hint",
                    "mutation_level": "Optional: feature | scaffold | setup | refactor | verification",
                },
                "allowed_paths": ["Optional repository-relative path allowlist"],
                "test_commands": ["Repository commands the worker should run"],
                "dependencies": ["Subtask titles this item depends on"],
                "dependency_completion_mode": "review | merged",
                "execution_mode": "claude_code | codex_imagegen",
                "image_prompt": "Required when execution_mode is codex_imagegen",
                "image_output_path": "Required repository-relative output path when execution_mode is codex_imagegen",
                "image_size": "Optional: auto | 1024x1024 | 1536x1024 | 1024x1536",
                "image_quality": "Optional: auto | low | medium | high",
                "image_background": "Optional: auto | transparent | opaque",
                "image_output_format": "Optional: png | jpeg | webp",
            }
        ],
        "dependency_graph": {"Subtask title": ["dependency title"]},
    }
    instructions = [
        "You are the planner for an automated engineering pipeline.",
        "Break the Jira parent ticket into atomic subtasks suitable for one PR each.",
        "Each subtask must be small enough for a single Claude worktree session.",
        "Prefer 2 to 5 subtasks unless the ticket clearly requires fewer.",
        "Subtask titles must be unique because dependencies reference exact titles.",
        "If a subtask depends on another subtask, list the exact upstream subtask title in dependencies.",
        "Set dependency_completion_mode to merged when downstream work must wait until upstream changes are actually merged into the base branch. Use review when an opened PR is enough to continue.",
        "Choose task_profile from the supported registry below. task_profile describes the execution policy, not just the current framework.",
        "Keep task_profile domain-neutral. Prefer runtime_feature, asset_creation, research_synthesis, content_structuring, environment_setup, integration_task, verification_task, or code_change rather than web-specific names.",
        "Set deliverable_type to a short machine-readable hint that describes the output shape.",
        "task_scope is optional soft metadata for overlap detection only. Use it when you can clearly identify package_root, shared shell targets, or UI surfaces, but do not invent rigid boundaries just to satisfy the schema.",
        "Prefer repository paths in allowed_paths when the task should stay scoped.",
        "Use plain executable test commands. Do not rely on shell chaining, pipes, redirects, or command substitution.",
        "If a subtask's main deliverable is a generated bitmap asset, set execution_mode to codex_imagegen.",
        "For codex_imagegen subtasks, provide image_prompt, image_output_path, and image settings.",
        "Keep codex_imagegen subtasks focused on asset generation. If the asset also needs code integration, create a separate claude_code subtask.",
        "Do not over-explore. Plan only from the provided ticket, project context, and workspace snapshot.",
        "Keep each description and acceptance criteria concise but concrete.",
        "Write every human-facing free-text field in Korean, including objective, summary, title, description, acceptance_criteria, and dependencies when expressed as titles.",
        "Only output JSON. Do not wrap it in markdown fences.",
    ]
    instructions.extend(_direction_contract_instructions())
    instructions.extend(
        [
            "When a planned subtask intentionally changes durable project direction, include PROJECT_DIRECTION.md in that subtask's allowed_paths and acceptance criteria.",
            "Plans that only implement the existing direction should not create unnecessary direction-document edits.",
        ]
    )
    if jira_ticket_generation:
        instructions.extend(
            [
                "This parent ticket is asking you to create Jira work tickets rather than implement code directly.",
                "Treat each item in subtasks as one Jira work ticket that the orchestrator will create after review.",
                "When the request mentions merged planning documents on develop, inspect the relevant planning documents and current repository state before deriving the work tickets.",
                "Focus on actionable ticket titles, concise descriptions, concrete acceptance criteria, and dependency order between the generated tickets.",
                "For Jira ticket generation requests, execution_mode is descriptive only; use claude_code unless a future work ticket is clearly centered on bitmap image generation.",
            ]
        )
    prompt = "\n".join(instructions) + "\n\nTicket:\n" + _json_block(ticket.to_dict())
    if project_context:
        prompt += "\n\nProject Context:\n" + project_context.strip()
    if linked_source_context:
        prompt += "\n\nLinked Source Context:\n" + linked_source_context.strip()
    prompt += "\n\nProject Adapter:\n" + _project_adapter_summary(project_adapter)
    prompt += "\n\nSupported Task Profiles:\n" + _task_profile_catalog()
    if workspace_snapshot:
        prompt += "\n\nWorkspace Snapshot:\n" + workspace_snapshot.strip()
    prompt += "\n\nRequired JSON schema:\n" + _json_block(contract)
    return prompt


def render_gemini_review_prompt(
    ticket: TicketEnvelope,
    plan: PlanBundle,
    project_context: Optional[str] = None,
) -> str:
    contract = {
        "status": "approved | rejected | needs_revision",
        "reason": "One concise summary sentence explaining the decision",
        "revision_instructions": ["Concrete fixes required before approval"],
        "notes": ["Optional additional observations"],
    }
    prompt = (
        "Review this engineering plan for completeness and execution safety.\n"
        "Check for missing requirements, duplicate subtasks, dependency mistakes, "
        "and weak acceptance criteria.\n"
        + "\n".join(_direction_contract_instructions())
        + "\nReject or request revision when the plan conflicts with PROJECT_DIRECTION.md, or when a direction-changing subtask omits the required PROJECT_DIRECTION.md update.\n"
        "Write every free-text field in Korean.\n"
        "Return JSON only.\n"
        "Use exactly the required keys.\n\n"
        f"Ticket:\n{_json_block(ticket.to_dict())}\n\n"
        f"Plan:\n{_json_block(plan.to_dict())}\n"
    )
    if project_context:
        prompt += "\nProject Context:\n" + project_context.strip() + "\n"
    prompt += "\nRequired JSON schema:\n" + _json_block(contract) + "\n"
    return prompt


def render_parent_dependency_review_prompt(
    tickets: list[TicketEnvelope],
    project_context: Optional[str] = None,
) -> str:
    contract = {
        "suggestions": [
            {
                "blocked_issue": "Jira key that should wait",
                "blocking_issue": "Jira key that must finish first",
                "reason": "One short Korean explanation",
                "confidence": 0.0,
            }
        ]
    }
    prompt = (
        "You are reviewing parent Jira tickets and proposing only the minimum necessary blocked-by relationships.\n"
        "Return dependency suggestions only when one ticket clearly needs another ticket's output first.\n"
        "Be conservative. If uncertain, return an empty suggestions array.\n"
        "Never create self-dependencies.\n"
        "Never suggest both directions for the same pair.\n"
        "Prefer dependencies like research/foundation before implementation, implementation before documentation, and completed implementation before release.\n"
        "Do not infer dependencies solely because two tickets mention the same page or section.\n"
        + "\n".join(_direction_contract_instructions())
        + "\nUse the canonical direction to understand intended outcomes, but do not invent dependencies solely from direction similarity.\n"
        "Use Korean for every human-facing field, especially reason.\n"
        "Return JSON only. Do not wrap it in markdown fences.\n\n"
        f"Candidate Tickets:\n{_json_block({'tickets': [ticket.to_dict() for ticket in tickets]})}\n"
    )
    if project_context:
        prompt += "\nProject Context:\n" + project_context.strip() + "\n"
    prompt += "\nRequired JSON schema:\n" + _json_block(contract) + "\n"
    return prompt


def render_worker_prompt(
    ticket: TicketEnvelope,
    subtask_key: str,
    subtask: SubtaskPlan,
    project_context: Optional[str] = None,
    linked_source_context: Optional[str] = None,
    review_feedback: Optional[str] = None,
    project_adapter: str = DEFAULT_PROJECT_ADAPTER,
) -> str:
    contract = {
        "status": "completed or blocked",
        "summary": "Short explanation of what changed",
        "changed_files": ["Repository-relative file paths changed during the task"],
        "test_commands": ["Commands you executed"],
        "completed_criteria": [
            {
                "criterion": "Acceptance criterion text",
                "evidence_files": ["Changed files that satisfy it"],
                "notes": "Optional short note",
            }
        ],
        "risks": ["Remaining risks or follow-up items"],
        "blockers": ["Why the task could not be completed, if blocked"],
        "additional_subtasks": [
            {
                "request_reason": "Why this extra orchestrated subtask is required before the current work can finish",
                "title": "Short action-oriented subtask title",
                "description": "Detailed implementation description",
                "acceptance_criteria": ["List of concrete done conditions"],
                "task_profile": "One of the supported task profile ids",
                "task_profile_version": 1,
                "deliverable_type": "Short machine-readable deliverable hint",
                "task_scope": {
                    "package_root": "Optional soft-scope root for overlap detection",
                    "owned_paths": ["Optional feature-owned paths"],
                    "shared_targets": ["Optional shared shell/layout files this task expects to touch"],
                    "ui_surfaces": ["Optional user-facing surfaces such as home, chatbot, settings"],
                    "artifact_kind": "Optional artifact hint",
                    "mutation_level": "Optional: feature | scaffold | setup | refactor | verification",
                },
                "allowed_paths": ["Optional repository-relative path allowlist"],
                "test_commands": ["Repository commands the worker should run"],
                "dependencies": ["Exact requested subtask title or existing Jira key this new item depends on"],
                "dependency_completion_mode": "review | merged",
                "execution_mode": "claude_code | codex_imagegen",
                "image_prompt": "Required when execution_mode is codex_imagegen",
                "image_output_path": "Required when execution_mode is codex_imagegen",
                "image_size": "Optional: auto | 1024x1024 | 1536x1024 | 1024x1536",
                "image_quality": "Optional: auto | low | medium | high",
                "image_background": "Optional: auto | transparent | opaque",
                "image_output_format": "Optional: png | jpeg | webp",
            }
        ],
        "approval_requests": [
            {
                "request_reason": "Why this local-only draft needs human approval before application",
                "target_path": "Repository-relative local target path to apply after approval",
                "draft_description": "Short Korean explanation of what this draft contains",
                "draft_content": "Full text content of the local-only draft file",
            }
        ],
        "operator_suggestions": [
            {
                "title": "Short Korean suggestion title for the operator",
                "details": "Why the human should review this suggestion",
                "suggested_action": "Concrete Korean next step the human should consider",
                "category": "follow_up | manual_input | exception_request | private_context",
                "related_path": "Optional repository-relative path related to the suggestion",
                "proposal_kind": "Optional: text_replacement | snippet | patch",
                "proposal_target_path": "Optional repository-relative file path for a concrete proposed change",
                "proposal_description": "Optional short Korean explanation of what the draft changes",
                "proposal_content": "Optional exact replacement text, snippet, or patch the operator can review",
            }
        ],
        "consumed_context": ["Repository-relative canonical context files actually read, including PROJECT_DIRECTION.md when present"],
        "direction_impact": "none | aligned | updated | conflict",
        "direction_notes": "Short explanation of how the work aligns with or changes the canonical direction",
    }
    instructions = [
        "You are implementing one Jira subtask inside the current git worktree.",
        f"Subtask key: {subtask_key}",
        "Edit code directly in the repository.",
        "Do not run git commit, git push, or open pull requests; the orchestrator handles version control and PR creation.",
        "Do not modify files outside allowed_paths unless absolutely required.",
        "Run the listed test commands when possible.",
        "Treat task_profile as the primary execution policy for this subtask.",
        "task_scope is optional soft overlap metadata. Use it only when you can clearly identify package_root, shared shell targets, or UI surfaces that matter for overlap detection.",
        "When linked_docs include Notion, GitHub, or similar connected sources, prefer the configured MCP/integration tools over generic web fetching whenever those tools are available.",
        "If a connected tool can read the source directly, use that direct integration first before falling back to ordinary URL fetching.",
        "If review feedback is provided, treat it as required rework context and address it unless it is clearly obsolete.",
        "If you cannot finish because a new prerequisite subtask is truly needed, set status to blocked and fill additional_subtasks with the minimum extra work needed.",
        "Only request additional_subtasks when the current task cannot reasonably finish without them.",
        "For additional_subtasks dependencies, reference either another requested subtask title from the same response or an existing Jira key.",
        "If an additional subtask's main deliverable is a generated bitmap asset, set execution_mode to codex_imagegen and provide image fields.",
        "If the task needs local-only sensitive text outputs such as real .env files, personalized prompts, or private configuration drafts, do not include those files in changed_files for the PR path.",
        "Instead, put those local-only text drafts in approval_requests so the orchestrator can save them for human approval and local application.",
        "Use approval_requests only for text files that should stay out of the pull request because they contain secrets, personal context, or local-only settings.",
        "If you have a human-facing recommendation that does not require blocking the task or creating a local-only draft, put it in operator_suggestions.",
        "Use operator_suggestions for follow-up recommendations such as exception handling requests, personal information the user should fill in manually, or specific manual verification advice.",
        "If the suggestion is about a real text change the operator could review, include proposal_kind, proposal_target_path, proposal_description, and proposal_content with the exact draft text or patch.",
        "Use proposal_content for practical edits such as prompt txt wording, markdown guidance changes, or config snippets the user may want to review before applying.",
        "Leave proposal_* fields empty for purely manual operational suggestions such as running a server, asking another model, or filling in private values yourself.",
        "Do not duplicate approval_requests content inside operator_suggestions unless the human also needs a separate explanatory follow-up note.",
        "When you mention executed test commands in JSON, use the exact commands you ran.",
        "If a listed format command writes files, prefer an equivalent non-mutating verification command such as format:check or prettier --check when validating your work.",
        "Do not use repository-wide format commands in write mode unless the task explicitly requires reformatting unrelated files.",
        "If a tool returns structured content blocks, normalize them into plain text or JSON before your final answer; do not leave unsupported content types in the final worker report output.",
        "In completed_criteria.evidence_files, list only repository files that were actually changed, added, or deleted during this run.",
        "If an acceptance criterion is about preserving regenerated PNG assets and sidecar JSON files, explicitly list each preserved PNG and matching .codex-image.json path in completed_criteria.evidence_files when those files changed in this run.",
        "Write every human-facing free-text field in Korean, including summary, completed_criteria notes, risks, and blockers.",
        "Return JSON only. Do not wrap it in markdown fences.",
    ]
    instructions.extend(_direction_contract_instructions())
    instructions.extend(
        [
            "List every canonical context file you actually read in consumed_context.",
            "When PROJECT_DIRECTION.md is present, consumed_context must include PROJECT_DIRECTION.md and direction_impact must not be none.",
            "Use direction_impact=aligned when the work follows the current direction without changing it.",
            "Use direction_impact=updated if and only if you changed PROJECT_DIRECTION.md, and explain the durable decision in direction_notes.",
            "Use status=blocked and direction_impact=conflict when the task cannot be completed without contradicting the canonical direction.",
        ]
    )
    return (
        "\n".join(instructions)
        + ("\n\nProject Context:\n" + project_context.strip() if project_context else "")
        + ("\n\nLinked Source Context:\n" + linked_source_context.strip() if linked_source_context else "")
        + ("\n\nReview Feedback:\n" + review_feedback.strip() if review_feedback else "")
        + "\n\nProject Adapter:\n"
        + _project_adapter_summary(project_adapter)
        + "\n\nParent ticket:\n"
        + _json_block(ticket.to_dict())
        + "\n\nSubtask:\n"
        + _json_block(subtask.to_dict())
        + "\n\nRequired JSON schema:\n"
        + _json_block(contract)
    )


def render_pull_request_review_prompt(
    ticket: TicketEnvelope,
    subtask_key: str,
    subtask: SubtaskPlan,
    pr_context: Dict[str, Any],
    diff_snapshot: str,
    reviewer_name: str,
    project_context: Optional[str] = None,
) -> str:
    contract = {
        "summary": "One concise paragraph summarizing the PR quality and intent",
        "problem_analysis": ["What problem the PR is addressing or where understanding looks weak"],
        "implementation_analysis": ["How the implementation approaches the problem"],
        "concerns": ["Specific risks, correctness concerns, or follow-up points"],
        "recommendation": "approve | revise | follow_up",
    }
    instructions = [
        f"You are {reviewer_name}, reviewing an automated pull request before human approval.",
        "Explain what problem the PR addresses, how the implementation evolved, and whether the diff matches the stated scope.",
        "Prioritize correctness, scope control, maintainability, and user-facing behavior.",
        "Avoid low-signal nitpicks. Only raise concerns that would help the human reviewer decide.",
        "If there are no meaningful concerns, return an empty concerns array.",
        "Write every free-text field in Korean only, including summary, analysis items, and concerns.",
        "Do not leave complete English sentences in the output except code identifiers, file paths, Jira keys, PR numbers, or short quoted literals from the diff.",
        "Return JSON only. Do not wrap it in markdown fences.",
    ]
    instructions.extend(_direction_contract_instructions())
    instructions.extend(
        [
            "Compare the implementation and claimed intent against PROJECT_DIRECTION.md before recommending approval.",
            "Recommend revise when the PR silently diverges from the canonical direction or changes durable direction without updating PROJECT_DIRECTION.md.",
            "For visual or binary changes, do not infer visual alignment from an omitted binary patch alone; inspect accessible referenced artifacts or recommend follow_up.",
        ]
    )
    prompt = (
        "\n".join(instructions)
        + "\n\nParent Ticket:\n"
        + _json_block(ticket.to_dict())
        + "\n\nSubtask:\n"
        + _json_block({"subtask_key": subtask_key, **subtask.to_dict()})
        + "\n\nPull Request Context:\n"
        + _json_block(pr_context)
    )
    if project_context:
        prompt += "\n\nProject Context:\n" + project_context.strip()
    if diff_snapshot:
        prompt += "\n\nDiff Snapshot:\n" + diff_snapshot.strip()
    prompt += "\n\nRequired JSON schema:\n" + _json_block(contract)
    return prompt


def render_review_translation_prompt(review: PullRequestReview) -> str:
    contract = {
        "summary": "One concise paragraph summarizing the PR quality and intent",
        "problem_analysis": ["What problem the PR is addressing or where understanding looks weak"],
        "implementation_analysis": ["How the implementation approaches the problem"],
        "concerns": ["Specific risks, correctness concerns, or follow-up points"],
        "recommendation": "approve | revise | follow_up",
    }
    prompt = (
        "Rewrite the following pull-request review JSON into natural Korean.\n"
        "Preserve the exact meaning, structure, and recommendation value.\n"
        "Translate every human-facing sentence into Korean.\n"
        "Keep code identifiers, file paths, Jira keys, PR numbers, and literal quoted strings unchanged.\n"
        "Do not omit details. Do not add new concerns.\n"
        "Return JSON only.\n\n"
        f"Input Review JSON:\n{_json_block(review.to_dict())}\n\n"
        f"Required JSON schema:\n{_json_block(contract)}\n"
    )
    return prompt


def render_image_task_prompt(
    ticket: TicketEnvelope,
    subtask_key: str,
    subtask: SubtaskPlan,
    project_context: Optional[str] = None,
    review_feedback: Optional[str] = None,
    replace_existing_assets: bool = False,
    rework_scope_guidance: str = "",
    project_adapter: str = DEFAULT_PROJECT_ADAPTER,
) -> str:
    contract = {
        "status": "completed or blocked",
        "summary": "Short explanation of what image asset was generated and how it was saved",
        "changed_files": ["Repository-relative file paths changed during the task"],
        "test_commands": ["Commands you executed"],
        "completed_criteria": [
            {
                "criterion": "Acceptance criterion text",
                "evidence_files": ["Changed files that satisfy it"],
                "notes": "Optional short note",
            }
        ],
        "risks": ["Remaining risks or follow-up items"],
        "blockers": ["Why the task could not be completed, if blocked"],
        "additional_subtasks": [
            {
                "request_reason": "Why this extra orchestrated subtask is required before the current work can finish",
                "title": "Short action-oriented subtask title",
                "description": "Detailed implementation description",
                "acceptance_criteria": ["List of concrete done conditions"],
                "task_profile": "One of the supported task profile ids",
                "task_profile_version": 1,
                "deliverable_type": "Short machine-readable deliverable hint",
                "task_scope": {
                    "package_root": "Optional soft-scope root for overlap detection",
                    "owned_paths": ["Optional feature-owned paths"],
                    "shared_targets": ["Optional shared shell/layout files this task expects to touch"],
                    "ui_surfaces": ["Optional user-facing surfaces such as home, chatbot, settings"],
                    "artifact_kind": "Optional artifact hint",
                    "mutation_level": "Optional: feature | scaffold | setup | refactor | verification",
                },
                "allowed_paths": ["Optional repository-relative path allowlist"],
                "test_commands": ["Repository commands the worker should run"],
                "dependencies": ["Exact requested subtask title or existing Jira key this new item depends on"],
                "dependency_completion_mode": "review | merged",
                "execution_mode": "claude_code | codex_imagegen",
                "image_prompt": "Required when execution_mode is codex_imagegen",
                "image_output_path": "Required when execution_mode is codex_imagegen",
                "image_size": "Optional: auto | 1024x1024 | 1536x1024 | 1024x1536",
                "image_quality": "Optional: auto | low | medium | high",
                "image_background": "Optional: auto | transparent | opaque",
                "image_output_format": "Optional: png | jpeg | webp",
            }
        ],
        "operator_suggestions": [
            {
                "title": "Short Korean suggestion title for the operator",
                "details": "Why the human should review this suggestion",
                "suggested_action": "Concrete Korean next step the human should consider",
                "category": "follow_up | manual_input | exception_request | private_context",
                "related_path": "Optional repository-relative path related to the suggestion",
                "proposal_kind": "Optional: text_replacement | snippet | patch",
                "proposal_target_path": "Optional repository-relative file path for a concrete proposed change",
                "proposal_description": "Optional short Korean explanation of what the draft changes",
                "proposal_content": "Optional exact replacement text, snippet, or patch the operator can review",
            }
        ],
        "consumed_context": ["Repository-relative canonical context files actually read, including PROJECT_DIRECTION.md when present"],
        "direction_impact": "none | aligned | updated | conflict",
        "direction_notes": "Short explanation of how the generated asset aligns with or changes the canonical direction",
    }
    instructions = [
        "You are implementing one image-generation Jira subtask inside the current git worktree.",
        f"Subtask key: {subtask_key}",
        "Use the installed $imagegen skill and follow its default built-in tool mode.",
        "Use the built-in image_gen tool. Do not use CLI fallback and do not require OPENAI_API_KEY.",
        "Generate the requested bitmap asset or asset set, then move or copy the selected final file or files into the repository.",
        "If the subtask clearly asks for multiple concepts or variants, generate one repository file per concept rather than a single collage unless the ticket explicitly asks for a collage.",
        "When multiple files are needed, derive numbered sibling filenames from image_output_path such as -01, -02, -03.",
        "Create a JSON sidecar next to each final asset named <asset>.<ext>.codex-image.json with prompt, summary, and generation notes.",
        "Keep all created files within allowed_paths.",
        "Do not run git commit, git push, or open pull requests; the orchestrator handles version control and PR creation.",
        "If review feedback is present, treat it as required rework context unless clearly obsolete.",
        "task_scope is optional soft overlap metadata. Use it only when you can clearly identify package_root, shared shell targets, or UI surfaces that matter for overlap detection.",
        "If you cannot finish because additional orchestrated work is required first, set status to blocked and fill additional_subtasks with the minimum extra work needed.",
        "Only request additional_subtasks when the current task cannot reasonably finish without them.",
        "For additional_subtasks dependencies, reference either another requested subtask title from the same response or an existing Jira key.",
        "If you have a human-facing recommendation that does not require blocking the task, put it in operator_suggestions.",
        "Use operator_suggestions for follow-up recommendations such as asset replacement advice, manual review cautions, or personal/contextual inputs the user should supply separately.",
        "If the suggestion includes a concrete text revision the operator could review directly, fill proposal_kind, proposal_target_path, proposal_description, and proposal_content with the exact draft text or patch.",
        "Leave proposal_* fields empty for purely manual operational suggestions.",
        "In completed_criteria.evidence_files, list only repository files that were actually changed, added, or deleted during this run.",
        "If an acceptance criterion is about preserving regenerated PNG assets and sidecar JSON files, explicitly list each preserved PNG and matching .codex-image.json path in completed_criteria.evidence_files when those files changed in this run.",
        "Write every human-facing free-text field in Korean, including summary, completed_criteria notes, risks, and blockers.",
        "Return JSON only. Do not wrap it in markdown fences.",
    ]
    instructions.extend(_direction_contract_instructions())
    instructions.extend(
        [
            "List every canonical context file you actually read in consumed_context.",
            "When PROJECT_DIRECTION.md is present, consumed_context must include PROJECT_DIRECTION.md and direction_impact must not be none.",
            "Use direction_impact=aligned when generated assets follow the current direction without changing it.",
            "Use direction_impact=updated if and only if you changed PROJECT_DIRECTION.md, and explain the durable decision in direction_notes.",
            "Use status=blocked and direction_impact=conflict when the requested asset would contradict the canonical direction without authorization.",
        ]
    )
    if replace_existing_assets:
        instructions.append(
            "This run is reworking an existing image set. Replace the current numbered files in place instead of creating additional sibling versions, unless the feedback explicitly asks for extra variants."
        )
    else:
        instructions.append(
            "If image_output_path already exists and replacement is not explicitly requested, create a sibling versioned filename instead of overwriting."
        )
    if rework_scope_guidance.strip():
        instructions.append(rework_scope_guidance.strip())
    prompt = (
        "\n".join(instructions)
        + ("\n\nProject Context:\n" + project_context.strip() if project_context else "")
        + ("\n\nReview Feedback:\n" + review_feedback.strip() if review_feedback else "")
        + "\n\nProject Adapter:\n"
        + _project_adapter_summary(project_adapter)
        + "\n\nParent ticket:\n"
        + _json_block(ticket.to_dict())
        + "\n\nSubtask:\n"
        + _json_block(subtask.to_dict())
        + "\n\nRequired JSON schema:\n"
        + _json_block(contract)
    )
    return prompt
