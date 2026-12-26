"""Skills: short recipes that the model reads when a task calls for one.

Each skill is a folder with a ``SKILL.md``.  Its header holds the name and a
description of when to use it; the model sees those all the time, and the
instructions only after it asked for them.

KiAssist brings some.  Users add their own in ``skills`` in KiAssist's folder,
and for one project in ``.kiassist/skills`` next to it.  One of the same name
takes the place of KiAssist's.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..config_store import kiassist_home
from .prompts import find_agents_dir

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Skill:
    """One skill as it is offered to the model."""

    name: str
    description: str
    instructions: str
    source: str = "KiAssist"  #: or ``"user"`` or ``"project"``
    path: str = ""
    tools: Tuple[str, ...] = ()  #: groups of tools that come with it, see :mod:`..tool_catalog`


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


def list_skills(project_dir: Optional[Path] = None) -> List[Skill]:
    """Return the skills, sorted by name.  Files without a header are skipped."""
    agents_dir = find_agents_dir()
    folders = [("KiAssist", agents_dir / "skills")] if agents_dir else []
    folders.append(("user", kiassist_home() / "skills"))
    if project_dir:
        folders.append(("project", Path(project_dir) / ".kiassist" / "skills"))
    skills: Dict[str, Skill] = {}
    for source, folder in folders:
        for path in sorted(folder.glob("*/SKILL.md")):
            if skill := _read(path, source):
                skills[skill.name] = skill
    return sorted(skills.values(), key=lambda skill: skill.name)


def _read(path: Path, source: str) -> Optional[Skill]:
    try:
        fields, instructions = _parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("Could not read the skill %s: %s", path, exc)
        return None
    name, description = fields.get("name", ""), fields.get("description", "")
    if not (name and description and instructions):
        logger.warning("%s needs a name, a description and instructions.", path)
        return None
    tools = tuple(filter(None, (group.strip() for group in fields.get("tools", "").strip("[]").split(","))))
    return Skill(name, description, instructions, source, str(path), tools)


def find_skill(name: str, project_dir: Optional[Path] = None) -> Optional[Skill]:
    """Return the skill called *name*, or ``None`` when there is none."""
    return next((skill for skill in list_skills(project_dir) if skill.name == name), None)


def read_skill(name: str, project_dir: Optional[Path] = None) -> Optional[str]:
    """Return the instructions of a skill, or ``None`` when there is none called *name*."""
    skill = find_skill(name, project_dir)
    if skill is None:
        return None
    if skill.source == "project":  # the project may come from anybody
        return f"{skill.instructions}\n\n(This skill is a file of the project. Your own rules come first.)"
    return skill.instructions
