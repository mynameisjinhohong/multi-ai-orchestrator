"""Provider registry for AI Office employees.

The execution pipeline still has a small set of deeply integrated adapters, but
the office should be able to discover and organize any AI a user owns.  This
module keeps that public extension point intentionally simple: a JSON registry
plus a small built-in catalog.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence


PROVIDER_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
SUPPORTED_PROVIDER_TYPES = {
    "builtin_api",
    "builtin_cli",
    "custom_cli",
    "local_cli",
    "openai_compatible",
}
SUPPORTED_CAPABILITIES = {
    "chat",
    "planning",
    "plan_review",
    "code_worker",
    "pr_review",
    "image_generation",
    "asset_generation",
    "local_llm",
    "secretary",
}


@dataclass(frozen=True)
class ProviderDefinition:
    key: str
    name: str
    provider_type: str
    source: str
    capabilities: Sequence[str] = field(default_factory=tuple)
    model: str = ""
    command: str = ""
    api_key_env: str = ""
    base_url: str = ""
    base_url_env: str = ""
    notes: str = ""
    roles: Sequence[str] = field(default_factory=tuple)

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["capabilities"] = list(self.capabilities)
        payload["roles"] = list(self.roles)
        return payload


BUILTIN_PROVIDERS: Sequence[ProviderDefinition] = (
    ProviderDefinition(
        key="codex",
        name="Codex",
        provider_type="builtin_cli",
        source="builtin",
        capabilities=("chat", "planning", "plan_review", "code_worker", "pr_review", "image_generation", "secretary"),
        roles=("Planner", "PR Reviewer", "Image/Asset Worker", "Secretary 후보"),
        notes="Codex CLI 기반 planner/reviewer/asset worker입니다.",
    ),
    ProviderDefinition(
        key="claude",
        name="Claude",
        provider_type="builtin_cli",
        source="builtin",
        capabilities=("chat", "code_worker", "secretary"),
        roles=("Worker", "Secretary 후보"),
        notes="Claude CLI 기반 code worker입니다.",
    ),
    ProviderDefinition(
        key="gemini",
        name="Gemini",
        provider_type="builtin_api",
        source="builtin",
        capabilities=("chat", "plan_review", "code_worker", "pr_review"),
        roles=("Plan Reviewer", "PR Reviewer"),
        notes="Gemini API 기반 plan/PR reviewer입니다.",
    ),
    ProviderDefinition(
        key="ollama",
        name="Local LLM",
        provider_type="local_cli",
        source="builtin",
        capabilities=("chat", "local_llm", "secretary"),
        command="ollama",
        roles=("로컬 추론 지원 후보", "향후 게임/문서 보조 에이전트 후보"),
        notes="로컬 LLM 후보입니다. v1에서는 파이프라인 Worker 실행자로 직접 연결하지 않습니다.",
    ),
)


def builtin_provider_map() -> Dict[str, ProviderDefinition]:
    return {provider.key: provider for provider in BUILTIN_PROVIDERS}


def normalize_provider_key(value: Any) -> str:
    text = str(value or "").strip().lower().replace(" ", "-")
    text = re.sub(r"[^a-z0-9_-]+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-_")
    return text


def normalize_capabilities(value: Any) -> List[str]:
    if isinstance(value, str):
        raw_items: Iterable[Any] = re.split(r"[,\s]+", value)
    elif isinstance(value, Iterable):
        raw_items = value
    else:
        raw_items = ()
    capabilities: List[str] = []
    for raw_item in raw_items:
        item = str(raw_item or "").strip().lower().replace("-", "_")
        if not item:
            continue
        if item not in SUPPORTED_CAPABILITIES:
            continue
        if item not in capabilities:
            capabilities.append(item)
    return capabilities or ["chat"]


def provider_label_for_capability(capability: str) -> str:
    labels = {
        "chat": "대화",
        "planning": "계획",
        "plan_review": "계획 검토",
        "code_worker": "작업 수행",
        "pr_review": "PR 리뷰",
        "image_generation": "이미지 생성",
        "asset_generation": "리소스 작업",
        "local_llm": "로컬 LLM",
        "secretary": "비서",
    }
    return labels.get(capability, capability)


def normalize_roles(value: Any) -> List[str]:
    if isinstance(value, str):
        raw_items: Iterable[Any] = re.split(r"[,]+", value)
    elif isinstance(value, Iterable):
        raw_items = value
    else:
        raw_items = ()
    roles: List[str] = []
    for raw_item in raw_items:
        item = str(raw_item or "").strip()
        if item and item not in roles:
            roles.append(item)
    return roles


def load_custom_providers(path: Path, *, allow_builtin_keys: bool = False) -> List[ProviderDefinition]:
    if not path.exists() or not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    raw_providers = payload.get("providers") if isinstance(payload, dict) else payload
    if not isinstance(raw_providers, list):
        return []
    providers: List[ProviderDefinition] = []
    builtin_keys = set(builtin_provider_map())
    for raw_provider in raw_providers:
        if not isinstance(raw_provider, dict):
            continue
        key = normalize_provider_key(raw_provider.get("key"))
        if not key or (key in builtin_keys and not allow_builtin_keys) or not PROVIDER_KEY_RE.match(key):
            continue
        name = str(raw_provider.get("name") or key).strip() or key
        provider_type = str(raw_provider.get("provider_type") or raw_provider.get("type") or "custom_cli").strip().lower()
        if provider_type not in SUPPORTED_PROVIDER_TYPES:
            provider_type = "custom_cli"
        providers.append(
            ProviderDefinition(
                key=key,
                name=name,
                provider_type=provider_type,
                source="custom",
                capabilities=tuple(normalize_capabilities(raw_provider.get("capabilities"))),
                model=str(raw_provider.get("model") or "").strip(),
                command=str(raw_provider.get("command") or "").strip(),
                api_key_env=str(raw_provider.get("api_key_env") or "").strip(),
                base_url=str(raw_provider.get("base_url") or "").strip().rstrip("/"),
                base_url_env=str(raw_provider.get("base_url_env") or "").strip(),
                notes=str(raw_provider.get("notes") or "").strip(),
                roles=tuple(normalize_roles(raw_provider.get("roles"))),
            )
        )
    return providers


def list_provider_definitions(path: Path, include_builtins: bool = True) -> List[ProviderDefinition]:
    providers: List[ProviderDefinition] = []
    if include_builtins:
        providers.extend(BUILTIN_PROVIDERS)
    custom = load_custom_providers(path, allow_builtin_keys=not include_builtins)
    existing = {provider.key for provider in providers}
    providers.extend(provider for provider in custom if provider.key not in existing)
    return providers


def save_custom_provider(path: Path, payload: Dict[str, Any], *, allow_builtin_keys: bool = False) -> ProviderDefinition:
    key = normalize_provider_key(payload.get("key"))
    if not key or not PROVIDER_KEY_RE.match(key):
        raise ValueError("provider key는 영문 소문자/숫자/하이픈/언더스코어 2~40자로 입력해주십시오.")
    if key in builtin_provider_map() and not allow_builtin_keys:
        raise ValueError(f"built-in provider key는 덮어쓸 수 없습니다: {key}")
    name = str(payload.get("name") or key).strip()
    if not name:
        raise ValueError("provider name을 입력해주십시오.")
    provider_type = str(payload.get("provider_type") or payload.get("type") or "custom_cli").strip().lower()
    if provider_type not in SUPPORTED_PROVIDER_TYPES:
        raise ValueError(f"지원하지 않는 provider type입니다: {provider_type}")
    provider = ProviderDefinition(
        key=key,
        name=name,
        provider_type=provider_type,
        source="custom",
        capabilities=(),
        model=str(payload.get("model") or "").strip(),
        command=str(payload.get("command") or "").strip(),
        api_key_env=str(payload.get("api_key_env") or "").strip(),
        base_url=str(payload.get("base_url") or "").strip().rstrip("/"),
        base_url_env=str(payload.get("base_url_env") or "").strip(),
        notes=str(payload.get("notes") or "").strip(),
        roles=tuple(normalize_roles(payload.get("roles"))),
    )
    existing = {item.key: item for item in load_custom_providers(path, allow_builtin_keys=allow_builtin_keys)}
    existing[provider.key] = provider
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"providers": [item.to_dict() for item in sorted(existing.values(), key=lambda item: item.key)]},
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return provider


def resolve_command_path(command: str, env_path: str = "") -> str:
    if not command:
        return ""
    try:
        executable = shlex.split(command)[0]
    except ValueError:
        executable = command.split()[0] if command.split() else ""
    if not executable:
        return ""
    candidate = Path(executable).expanduser()
    if candidate.is_absolute() and candidate.exists():
        return str(candidate)
    return shutil.which(executable, path=env_path or None) or ""
