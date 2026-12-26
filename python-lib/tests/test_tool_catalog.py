"""Tests for the tools and instructions that the model is offered."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from kiassist_utils import blocks, mcp_server
from kiassist_utils.ai.base import AIMessage, AIToolResult
from kiassist_utils.context import skills
from kiassist_utils.context.history import _entry_to_message, _message_to_entry
from kiassist_utils.context.prompts import find_agents_dir
from kiassist_utils.context.skills import list_skills, read_skill
from kiassist_utils.kicad import board_edits, schematic_edits
from kiassist_utils.kicad.check_hints import HINTS
from kiassist_utils.tool_catalog import (
    CHAT_TOOLS, CORE_TOOLS, GROUPS, answer_chat_tool, build_tool_list, visible_tools,
)
from kiassist_utils.tool_policy import RULES

SCHEMAS = [{"name": name, "description": "", "inputSchema": {"type": "object"}} for name in RULES]
GROUPED = [name for group in GROUPS.values() for name in group.tools]


def _names(tools):
    return [tool["name"] for tool in tools]


def _loaded(*names):
    return AIMessage(role="tool", tool_results=[AIToolResult("c1", "", tool_names=list(names))])


class TestToolList:
    def test_every_tool_has_one_place(self):
        assert sorted([*CORE_TOOLS, *GROUPED]) == sorted(RULES)

    def test_a_tool_nobody_sorted_is_still_offered(self):
        tools = build_tool_list([*SCHEMAS, {"name": "brand_new"}])
        assert "brand_new" in _names(visible_tools(tools))

    def test_model_starts_with_the_core_tools(self):
        assert set(_names(visible_tools(build_tool_list(SCHEMAS)))) == {*CORE_TOOLS, *CHAT_TOOLS}

    def test_only_the_chat_asks_the_user_about_a_draft_at_once(self):
        plain = {"name": "kicad_draft", "description": "Work it out.\n", "inputSchema": {"properties": {"path": {}}, "required": ["path"]}}
        [tool] = [tool for tool in build_tool_list([plain]) if tool["name"] == "kicad_draft"]
        assert "goes to the user at once" in " ".join(tool["description"].split()) and list(tool["inputSchema"]["properties"]) == ["path", "place"]
        assert tool["inputSchema"]["required"] == ["path"]
        assert list(plain["inputSchema"]["properties"]) == ["path"]

    def test_no_tools_when_there_are_no_mcp_tools(self):
        assert build_tool_list([]) == []

    def test_loaded_tools_come_last(self):
        tools = build_tool_list(SCHEMAS)
        start = visible_tools(tools)
        later = visible_tools(tools, [_loaded("web_search"), _loaded("part_lookup", "web_search")])
        assert later[:len(start)] == start
        assert _names(later[len(start):]) == ["web_search", "part_lookup"]
        assert not any("deferred" in tool for tool in later)

    def test_loaded_tools_are_kept_with_the_chat(self):
        entry = _message_to_entry("s", _loaded("web_search"))
        assert _entry_to_message(entry).tool_results[0].tool_names == ["web_search"]


class TestAnswers:
    def test_groups(self):
        text, is_error, names = answer_chat_tool("load_tools", {"groups": ["web", "web", "part_import"]})
        assert not is_error and names == ["web_search", "web_read", "part_search", "part_lookup", "part_import", "part_draw"]
        assert "web_search" in text

    @pytest.mark.parametrize("groups", [None, [], ["nope"], ["web", "nope"], 3])
    def test_wrong_groups(self, groups):
        text, is_error, names = answer_chat_tool("load_tools", {"groups": groups})
        assert is_error and names == [] and "web" in text

    def test_a_skill_brings_its_tools(self):
        text, is_error, names = answer_chat_tool("load_skill", {"name": "symbol-editing"})
        assert not is_error and "symbol_lib_open" in names and "load_tools" not in text

    def test_a_skill_with_a_group_that_there_is_not(self, tmp_path):
        folder = tmp_path / ".kiassist" / "skills" / "mine"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("---\nname: mine\ndescription: x\ntools: web, nope\n---\nText\n", encoding="utf-8")
        assert answer_chat_tool("load_skill", {"name": "mine"}, tmp_path)[2] == ["web_search", "web_read"]

    def test_unknown_skill(self):
        text, is_error, _ = answer_chat_tool("load_skill", {"name": "../kicad-assistant"})
        assert is_error and "decoupling-caps" in text


class TestSkillFiles:
    def _write(self, folder: Path, name: str, text: str) -> None:
        (folder / "skills" / name).mkdir(parents=True)
        (folder / "skills" / name / "SKILL.md").write_text(text, encoding="utf-8")

    def test_reading(self, tmp_path, monkeypatch):
        monkeypatch.setattr(skills, "find_agents_dir", lambda: tmp_path)
        self._write(tmp_path, "b", "---\nname: b\ndescription: Does: this\n---\n\n# B\n---\nmore\n")
        self._write(tmp_path, "a", "# No header")
        self._write(tmp_path, "c", "---\nname: c\nnever closed")
        assert [(skill.name, skill.description) for skill in list_skills()] == [("b", "Does: this")]
        assert read_skill("b") == "# B\n---\nmore"

    def test_no_folder(self, monkeypatch):
        monkeypatch.setattr(skills, "find_agents_dir", lambda: None)
        assert list_skills() == [] and read_skill("b") is None

    def test_own_skills_and_those_of_a_project(self, tmp_path, monkeypatch):
        home, project = tmp_path / "home", tmp_path / "project"
        monkeypatch.setattr(skills, "find_agents_dir", lambda: tmp_path / "app")
        monkeypatch.setenv("KIASSIST_HOME", str(home))
        text = "---\nname: {0}\ndescription: {1}\n---\n{1}\n"
        self._write(tmp_path / "app", "a", text.format("a", "ours"))
        self._write(home, "a", text.format("a", "mine"))
        self._write(home, "b", text.format("b", "mine"))
        self._write(project / ".kiassist", "b", text.format("b", "the project's"))
        assert [(s.name, s.description, s.source) for s in list_skills(project)] == [
            ("a", "mine", "user"), ("b", "the project's", "project"),
        ]
        assert read_skill("a", project) == "mine"
        assert "file of the project" in read_skill("b", project)  # it may come from anybody
        [schema] = [t for t in build_tool_list(SCHEMAS, project) if t["name"] == "load_skill"]
        assert schema["inputSchema"]["properties"]["name"]["enum"] == ["a", "b"]

    def test_bundled_skills_are_all_valid(self):
        folders = {path.name for path in (find_agents_dir() / "skills").iterdir() if path.is_dir()}
        assert {skill.name for skill in list_skills()} == folders


#: Without the skills that whoever runs the tests has made.
BUNDLED = [skill for skill in list_skills() if skill.source == "KiAssist"]


class TestInstructionsAreUpToDate:
    """The instructions once described tools that no longer existed."""

    TEXTS = {"kicad-assistant": (find_agents_dir() / "kicad-assistant.md").read_text(encoding="utf-8")}
    TEXTS.update({skill.name: skill.instructions for skill in BUNDLED})
    ACTIONS = {*schematic_edits.EDITS, *board_edits.EDITS, board_edits.SYNC, blocks.READY}

    @pytest.mark.parametrize("name", sorted(TEXTS))
    def test_names_in_code_marks_exist(self, name):
        known = {*RULES, *CHAT_TOOLS, *GROUPS, "lib_id", "new_issues", "design_issues", "fixed_issues", "not_checked", "hard_to_read", "power_in", "power_out",
                 "open_collector", "no_connect", "near", "name", "kind", "footprint", "tracks_of", "references", "between_copper", "coplanar_gap", "not_placed"}
        arguments = {key for tool in asyncio.run(mcp_server.mcp.list_tools()) for key in tool.inputSchema["properties"]}
        used = set(re.findall(r"`([a-z]+(?:_[a-z]+)+)`", self.TEXTS[name]))
        assert used <= known | self.ACTIONS | set(HINTS) | arguments

    def test_names_in_the_hints_for_checks_exist(self):
        used = set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", " ".join(HINTS.values())))
        assert used <= {*RULES, *self.ACTIONS, "new_reference", "lib_id"}

    @pytest.mark.parametrize("module, title", [(schematic_edits, "Schematic actions"), (board_edits, "Board actions")])
    def test_the_draft_tool_describes_every_change(self, module, title):
        text = mcp_server.kicad_draft.__doc__.partition(title)[2].partition("Example:" if module is board_edits else "Board actions")[0]
        described = {}
        for entry in re.split(r"\n    \* ", text)[1:]:
            names, _, keys = entry.partition(":")
            for name in names.split(", "):
                described[name] = keys
        described.pop(board_edits.SYNC, None)
        edits = module.EDITS if module is board_edits else {**module.EDITS, **blocks.READY_EDIT}
        assert set(described) == set(edits)
        for name, (needed, optional) in edits.items():
            missing = [key for key in (*needed, *optional) if not re.search(rf"\b{key}\b", described[name])]
            assert not missing, name

    @pytest.mark.parametrize("skill", BUNDLED, ids=lambda skill: skill.name)
    def test_skill_brings_its_tools_or_says_how_to_get_them(self, skill):
        assert set(skill.tools) <= set(GROUPS)
        for group, content in GROUPS.items():
            used = any(f"`{tool}`" in skill.instructions for tool in content.tools)
            assert used == (group in skill.tools or f"group `{group}`" in skill.instructions)
