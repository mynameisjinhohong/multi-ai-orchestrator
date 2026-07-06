"""Helpers for Jira's Atlassian Document Format."""

from __future__ import annotations

from typing import Any, Dict, List


def adf_to_text(node: Any) -> str:
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ""
    node_type = node.get("type")
    if node_type == "text":
        return node.get("text", "")
    if node_type == "hardBreak":
        return "\n"
    if node_type in {"inlineCard", "blockCard", "embedCard"}:
        attrs = node.get("attrs") or {}
        return str(attrs.get("url") or "")
    content = node.get("content", [])
    rendered_children = [adf_to_text(item) for item in content]
    if node_type in {"doc", "blockquote", "panel"}:
        return "".join(rendered_children)
    if node_type in {"paragraph", "heading", "codeBlock"}:
        inner = "".join(rendered_children).strip()
        return f"{inner}\n" if inner else "\n"
    if node_type == "bulletList":
        return "\n".join(filter(None, rendered_children)) + "\n"
    if node_type == "orderedList":
        return "\n".join(filter(None, rendered_children)) + "\n"
    if node_type == "listItem":
        inner = "".join(rendered_children).strip().replace("\n", "\n  ")
        return f"- {inner}"
    return "".join(rendered_children)


def plain_text_to_adf(text: str) -> Dict[str, Any]:
    paragraphs: List[Dict[str, Any]] = []
    bullet_items: List[str] = []

    def flush_bullets() -> None:
        nonlocal bullet_items
        if not bullet_items:
            return
        paragraphs.append(
            {
                "type": "bulletList",
                "content": [
                    {
                        "type": "listItem",
                        "content": [
                            {
                                "type": "paragraph",
                                "content": [{"type": "text", "text": item}],
                            }
                        ],
                    }
                    for item in bullet_items
                ],
            }
        )
        bullet_items = []

    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        if not line:
            flush_bullets()
            continue
        if line.startswith("- "):
            bullet_items.append(line[2:].strip())
            continue
        flush_bullets()
        paragraphs.append(
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": line}],
            }
        )
    flush_bullets()
    return {"type": "doc", "version": 1, "content": paragraphs}
