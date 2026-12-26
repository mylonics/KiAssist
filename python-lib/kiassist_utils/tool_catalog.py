"""Which tools the model gets, and when.

The model starts with the tools that most tasks need.  The others are listed
by group in the description of ``load_tools`` and are added when it asks for
them.  A short list keeps the choice easy, which small local models need most,
and leaves more of the context for the design.

``load_tools`` and ``load_skill`` are answered here instead of by the MCP
server, because they are about this conversation and not about KiCad.

Whether a group is loaded is read from the conversation itself (see
:func:`visible_tools`), so there is no other state that could disagree with it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .ai.base import AIMessage, ToolSchema
from .chat_tools import SCHEMAS as TALKING_TOOLS
from .context.skills import find_skill, list_skills, read_skill
from .context.tool_results import PAGE_TOOL_NAME, PAGE_TOOL_SCHEMA

#: The argument of ``kicad_draft`` that the chat reads itself.
PLACE = "place"
LOAD_TOOLS_NAME = "load_tools"
LOAD_SKILL_NAME = "load_skill"

#: Tools answered by the chat.  They change nothing.
CHAT_TOOLS = frozenset({PAGE_TOOL_NAME, LOAD_TOOLS_NAME, LOAD_SKILL_NAME, *(schema["name"] for schema in TALKING_TOOLS)})

#: Sent with every message.
CORE_TOOLS: Tuple[str, ...] = (
    "schematic_open",
    "schematic_search",
    "schematic_get_symbol",
    "schematic_get_nets",
    "schematic_run_erc",
    "pcb_open",
    "pcb_get_footprint",
    "pcb_nearby",
    "pcb_free_space",
    "pcb_check_decoupling",
    "pcb_run_drc",
    "library_search",
    "design_check",
    "datasheet_read",
    "calculate",
    "kicad_status",
    "block_list",
    "kicad_draft",
    "kicad_place",
    "kicad_undo",
    "kicad_show",
    "kicad_picture",
)


@dataclass(frozen=True)
class ToolGroup:
    """Tools that are loaded together."""

    description: str
    tools: Tuple[str, ...]


GROUPS: Dict[str, ToolGroup] = {
    "blocks": ToolGroup(
        "keep a circuit of the user as a ready one, so that it can be drawn again with other values",
        ("block_save",),
    ),
    "schematic_details": ToolGroup(
        "which part makes each supply and what hangs on it, the pinout of a part with what is at the other end, "
        "find pins by name or type, quick checks without KiCad",
        ("design_power_tree", "design_pinout", "schematic_find_pins", "schematic_lint"),
    ),
    "board_details": ToolGroup(
        "layers of a board with thickness, epsilon_r and planes, its nets, all parts, tracks and vias, its net classes "
        "and rules, how good its parts are placed, print it in its real size, install the router that the action route "
        "needs",
        ("pcb_get_layer_stackup", "pcb_list_nets", "pcb_list_footprints", "pcb_list_tracks",
         "pcb_list_vias", "pcb_get_rules", "pcb_score_placement", "board_fit_print", "router_install"),
    ),
    "order": ToolGroup(
        "the parts to buy with price and stock, save them as a CSV file, check a board before it is ordered, make the files for the "
        "order, what changed since an earlier version",
        ("design_bom", "design_bom_file", "order_check", "order_files", "design_compare"),
    ),
    "cross_checks": ToolGroup(
        "compare a symbol and its footprint with the pin table of the datasheet, compare the schematic with the "
        "pins a firmware uses, plan the first tests of a new board at the bench",
        ("part_check_pins", "design_firmware_pins", "design_bench_plan"),
    ),
    "simulation": ToolGroup(
        "simulate a small analog circuit of the schematic with SPICE", ("simulate_circuit",),
    ),
    "symbol_library": ToolGroup(
        "read, create and change symbols in .kicad_sym libraries",
        ("symbol_lib_list_libraries", "symbol_lib_open", "symbol_lib_get_symbol",
         "symbol_lib_create_symbol", "symbol_lib_modify_symbol", "symbol_lib_delete_symbol"),
    ),
    "footprint_library": ToolGroup(
        "read, create and change footprints (.kicad_mod)",
        ("footprint_list_libraries", "footprint_get_details", "footprint_create", "footprint_modify"),
    ),
    "part_import": ToolGroup(
        "find a part by what it has to do, with stock and price; look up a part number and import its symbol, "
        "footprint and 3D model, or draw the symbol from the datasheet when there is none",
        ("part_search", "part_lookup", "part_import", "part_draw"),
    ),
    "project": ToolGroup(
        "requirements of the user that every draft is checked against, bill of materials and design rules, "
        "the project notes (KIASSIST.md), new projects",
        ("project_requirement", "project_get_context", "project_read_memory", "project_write_memory",
         "project_create", "kicad_get_project_info"),
    ),
    "web": ToolGroup("search the web, read a web page", ("web_search", "web_read")),
}


def _load_tools_schema() -> ToolSchema:
    lines = "\n".join(f"* {name}: {group.description}" for name, group in GROUPS.items())
    return {
        "name": LOAD_TOOLS_NAME,
        "description": (
            "Get more tools. They can be used from the next step on and stay for the rest "
            f"of the chat. Groups:\n{lines}"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "groups": {
                    "type": "array",
                    "items": {"type": "string", "enum": list(GROUPS)},
                    "minItems": 1,
                }
            },
            "required": ["groups"],
        },
    }


def _load_skill_schema(project_dir: Optional[Path]) -> List[ToolSchema]:
    skills = list_skills(project_dir)
    if not skills:
        return []
    lines = "\n".join(f"* {skill.name}: {skill.description}" for skill in skills)
    return [{
        "name": LOAD_SKILL_NAME,
        "description": (
            "Read the instructions for a kind of task, which brings the tools for it too. Do this before you "
            f"start on one of these, once per chat:\n{lines}"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string", "enum": [skill.name for skill in skills]}},
            "required": ["name"],
        },
    }]


#: What the chat adds to ``kicad_draft``.  Agents outside KiAssist ask their user themselves, with the changes in the call.
_PLACE = {
    "type": "boolean", "default": True,
    "description": "False to look at the draft yourself first although nothing is wrong with it, or to compare it with another.",
}
_ASKED_AT_ONCE = """

A draft that leaves nothing to look at (no new issues, no warnings, no more hard to read than a few texts, only nets
you named) goes to the user at once, who sees it and decides.  Then ``kicad_place`` in the result says what came of it: do not call that
tool for this draft."""


def _draft_schema(schema: ToolSchema) -> ToolSchema:
    """Return the schema of ``kicad_draft`` for the chat, see ``KiAssistAPI._ready_for_the_user``."""
    inside = schema["inputSchema"]
    return {
        **schema, "description": schema["description"].rstrip() + _ASKED_AT_ONCE,
        "inputSchema": {**inside, "properties": {**inside.get("properties", {}), PLACE: _PLACE}},
    }


def build_tool_list(schemas: Sequence[ToolSchema], project_dir: Optional[Path] = None) -> List[ToolSchema]:
    """Return every tool for a request, those to be loaded later marked ``deferred``.

    The order never changes, because a different tool list makes the provider
    read the whole conversation anew.  A tool that is in no group is always sent.
    """
    by_name = {schema["name"]: _draft_schema(schema) if schema["name"] == "kicad_draft" else schema for schema in schemas}
    if not by_name:
        return []
    grouped = [name for group in GROUPS.values() for name in group.tools]
    others = [name for name in by_name if name not in CORE_TOOLS and name not in grouped]
    return [
        *(by_name[name] for name in (*CORE_TOOLS, *others) if name in by_name),
        *TALKING_TOOLS,
        *_load_skill_schema(project_dir),
        _load_tools_schema(),
        PAGE_TOOL_SCHEMA,
        *({**by_name[name], "deferred": True} for name in grouped if name in by_name),
    ]


def visible_tools(
    tools: Sequence[ToolSchema], messages: Sequence[AIMessage] = (), fixed: bool = False
) -> List[ToolSchema]:
    """Return the tools the model sees at this point of the conversation.

    Those loaded on the way come last, in the order they were loaded.  With
    *fixed*, for a provider that cannot add tools later, they are there from
    the start and nothing has to be loaded.
    """
    if fixed:
        return [
            {key: value for key, value in tool.items() if key != "deferred"}
            for tool in tools if tool["name"] != LOAD_TOOLS_NAME
        ]
    deferred = {tool["name"]: tool for tool in tools if tool.get("deferred")}
    visible = [tool for tool in tools if not tool.get("deferred")]
    for message in messages:
        for result in message.tool_results:
            for name in result.tool_names:
                if tool := deferred.pop(name, None):
                    visible.append({k: v for k, v in tool.items() if k != "deferred"})
    return visible


def _tools_of(groups: Sequence[str]) -> List[str]:
    return [tool for group in dict.fromkeys(groups) for tool in GROUPS[group].tools]


def answer_chat_tool(
    name: str, arguments: Mapping[str, Any], project_dir: Optional[Path] = None
) -> Tuple[str, bool, List[str]]:
    """Answer ``load_tools`` or ``load_skill``: ``(text, is_error, tools to load)``."""
    if name == LOAD_SKILL_NAME:
        text = read_skill(str(arguments.get("name", "")), project_dir)
        if text is None:
            known = ", ".join(skill.name for skill in list_skills(project_dir))
            return f"There is no such skill. Skills: {known}.", True, []
        skill = find_skill(str(arguments.get("name", "")), project_dir)
        return text, False, _tools_of([group for group in skill.tools if group in GROUPS] if skill else [])

    groups = arguments.get("groups")
    if isinstance(groups, str):
        groups = [groups]
    if not isinstance(groups, list) or not groups or any(g not in GROUPS for g in groups):
        return f"Name one or more of these groups: {', '.join(GROUPS)}.", True, []
    names = _tools_of(groups)
    return f"Ready to use: {', '.join(names)}.", False, names
