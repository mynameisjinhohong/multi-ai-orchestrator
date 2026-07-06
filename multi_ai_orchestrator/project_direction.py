"""Canonical project-direction contract helpers."""

from __future__ import annotations

from pathlib import Path
from typing import List

PROJECT_DIRECTION_PATH = "PROJECT_DIRECTION.md"
PROJECT_DIRECTION_IMPACTS = {"none", "aligned", "updated", "conflict"}
PROJECT_DIRECTION_REQUIRED_SECTIONS = (
    "# Project Direction",
    "## Project Goal",
    "## Current Direction",
    "## Non-Goals",
    "## Canonical References",
    "## Direction Change Policy",
    "## Direction Change Log",
)


def normalize_project_context_path(path: str) -> str:
    normalized = str(path or "").strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.rstrip("/")


def validate_project_direction(repo_root: Path) -> List[str]:
    """Validate the canonical direction document when the project has one."""
    path = repo_root / PROJECT_DIRECTION_PATH
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return [f"Could not read {PROJECT_DIRECTION_PATH}: {exc}"]

    lines = [line.strip() for line in text.splitlines()]
    reasons: List[str] = []
    heading_positions: dict[str, int] = {}
    for heading in PROJECT_DIRECTION_REQUIRED_SECTIONS:
        if lines.count(heading) > 1:
            reasons.append(f"{PROJECT_DIRECTION_PATH} contains duplicate required section: {heading}")
        try:
            position = lines.index(heading)
        except ValueError:
            reasons.append(f"{PROJECT_DIRECTION_PATH} is missing required section: {heading}")
            continue
        heading_positions[heading] = position

    positions = [
        heading_positions[heading]
        for heading in PROJECT_DIRECTION_REQUIRED_SECTIONS
        if heading in heading_positions
    ]
    for heading, position in heading_positions.items():
        next_heading = min(
            (candidate for candidate in positions if candidate > position),
            default=len(lines),
        )
        if heading != "# Project Direction" and not any(line for line in lines[position + 1 : next_heading]):
            reasons.append(f"{PROJECT_DIRECTION_PATH} section is empty: {heading}")
    if len(positions) == len(PROJECT_DIRECTION_REQUIRED_SECTIONS) and positions != sorted(positions):
        reasons.append(f"{PROJECT_DIRECTION_PATH} required sections are out of order.")
    return reasons
