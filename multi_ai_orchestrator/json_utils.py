"""Utilities for deterministic JSON handling."""

from __future__ import annotations

import json
from hashlib import sha256
from typing import Any, Iterable


def canonical_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def digest_json(data: Any) -> str:
    return sha256(canonical_json(data).encode("utf-8")).hexdigest()


def strip_code_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```") and stripped.endswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2:
            return "\n".join(lines[1:-1]).strip()
    return stripped


def extract_json_object(text: str) -> Any:
    candidate = strip_code_fences(text)
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        pass

    start_positions = [idx for idx, char in enumerate(text) if char in "[{"]
    for start in start_positions:
        depth = 0
        in_string = False
        escaped = False
        opening = text[start]
        closing = "}" if opening == "{" else "]"
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
                continue
            if char == opening:
                depth += 1
            elif char == closing:
                depth -= 1
                if depth == 0:
                    fragment = text[start : index + 1]
                    try:
                        return json.loads(fragment)
                    except json.JSONDecodeError:
                        break
    raise ValueError("No valid JSON object found in text")


def extract_structured_json_payload(text: str, required_keys: Iterable[str] = ()) -> Any:
    required = tuple(str(key) for key in required_keys if str(key))
    payload = extract_json_object(text)
    candidate = _find_structured_payload_candidate(payload, required)
    if candidate is not None:
        return candidate
    text_fragments: list[str] = []
    unsupported_types: list[str] = []
    _collect_embedded_payload_text(payload, text_fragments, unsupported_types)
    if text_fragments:
        joined = "\n".join(fragment for fragment in text_fragments if fragment.strip()).strip()
        if joined:
            candidate = _find_structured_payload_candidate(joined, required)
            if candidate is not None:
                return candidate
    if unsupported_types:
        distinct = ", ".join(dict.fromkeys(unsupported_types))
        raise ValueError(f"Unsupported content type: {distinct}")
    raise ValueError("No supported structured JSON payload found in text")


def _find_structured_payload_candidate(node: Any, required_keys: tuple[str, ...]) -> Any | None:
    if isinstance(node, str):
        try:
            return _find_structured_payload_candidate(extract_json_object(node), required_keys)
        except ValueError:
            return None
    if isinstance(node, dict):
        if not required_keys or all(key in node for key in required_keys):
            return node
        for key in ("json", "parsed", "result", "payload", "data", "arguments"):
            if key in node:
                candidate = _find_structured_payload_candidate(node[key], required_keys)
                if candidate is not None:
                    return candidate
        for key in ("content", "output", "outputs", "items", "messages", "response", "responses"):
            if key in node:
                candidate = _find_structured_payload_candidate(node[key], required_keys)
                if candidate is not None:
                    return candidate
        for value in node.values():
            candidate = _find_structured_payload_candidate(value, required_keys)
            if candidate is not None:
                return candidate
        return None
    if isinstance(node, list):
        for item in node:
            candidate = _find_structured_payload_candidate(item, required_keys)
            if candidate is not None:
                return candidate
    return None


def _collect_embedded_payload_text(node: Any, fragments: list[str], unsupported_types: list[str]) -> None:
    if isinstance(node, str):
        fragments.append(node)
        return
    if isinstance(node, list):
        for item in node:
            _collect_embedded_payload_text(item, fragments, unsupported_types)
        return
    if not isinstance(node, dict):
        return
    item_type = str(node.get("type") or "").strip().lower()
    if item_type in {"text", "output_text", "input_text", "message"}:
        text = node.get("text")
        if isinstance(text, str):
            fragments.append(text)
            return
    if item_type in {"json", "output_json", "input_json"}:
        json_payload = node.get("json")
        if json_payload is not None:
            fragments.append(canonical_json(json_payload))
            return
    if item_type and item_type not in {
        "message",
        "content",
        "response",
        "text",
        "output_text",
        "input_text",
        "json",
        "output_json",
        "input_json",
    }:
        unsupported_types.append(item_type)
    for key in ("text", "content", "output", "outputs", "items", "messages", "response", "responses"):
        value = node.get(key)
        if value is not None:
            _collect_embedded_payload_text(value, fragments, unsupported_types)
    if "json" in node and node.get("json") is not None:
        fragments.append(canonical_json(node.get("json")))
