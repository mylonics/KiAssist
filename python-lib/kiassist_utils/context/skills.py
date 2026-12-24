"""Skills: short recipes that the model reads when a task calls for one.

Each skill is a folder with a ``SKILL.md`` in ``public/agents/skills/``.  Its
header holds the name and a description of when to use it; the model sees those
all the time, and the instructions only after it asked for them.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .prompts import find_agents_dir

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Skill:
    """One skill as it is offered to the model."""

    name: str
    description: str
    instructions: str


def _parse(text: str) -> Tuple[Dict[str, str], str]:
    """Split a skill file into its header fields and its instructions."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text.strip()
    fields: Dict[str, str] = {}
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return fields, "\n".join(lines[index + 1:]).strip()
        key, colon, value = line.partition(":")
        if colon and not line[0].isspace():
            fields[key.strip()] = value.strip().strip("\"'")
    return {}, text.strip()  # the header never ended


def list_skills() -> List[Skill]:
    """Return the skills, sorted by name.  Files without a header are skipped."""
    agents_dir = find_agents_dir()
    if agents_dir is None:
        return []
    skills: List[Skill] = []
    for path in sorted((agents_dir / "skills").glob("*/SKILL.md")):
        if skill := _read(path):
            skills.append(skill)
    return sorted(skills, key=lambda skill: skill.name)


def _read(path: Path) -> Optional[Skill]:
    try:
        fields, instructions = _parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("Could not read the skill %s: %s", path, exc)
        return None
    name, description = fields.get("name", ""), fields.get("description", "")
    if not (name and description and instructions):
        logger.warning("%s needs a name, a description and instructions.", path)
        return None
    return Skill(name, description, instructions)


def read_skill(name: str) -> Optional[str]:
    """Return the instructions of a skill, or ``None`` when there is none called *name*."""
    return next((skill.instructions for skill in list_skills() if skill.name == name), None)
