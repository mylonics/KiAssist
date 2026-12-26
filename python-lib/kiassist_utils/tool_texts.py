"""What a tool call is called in the chat, while it runs and once it is done."""

from __future__ import annotations

import json
from types import MappingProxyType
from typing import Any, Callable, Dict, Mapping, Optional

from .chat_tools import ASK_USER_NAME, PROPOSE_PLAN_NAME, UPDATE_PLAN_NAME
from .context.tool_results import PAGE_TOOL_NAME
from .tool_catalog import LOAD_SKILL_NAME, LOAD_TOOLS_NAME

#: What the model is told when the user said no.
DECLINED = "The user declined this change. Do not try it again; ask what they would like instead."
_DECLINED_BECAUSE = "The user declined this change and says: "


def declined(reason: str) -> str:
    """Return what the model is told when the user said no, and why."""
    if not reason:
        return DECLINED
    return f"{_DECLINED_BECAUSE}{reason}\nMake a corrected draft that follows this. Ask only if it is unclear."


_RUNNING: Dict[str, str] = {
    "web_search": "Searching the web",
    "web_read": "Reading the web page",
    "schematic_open": "Reading the schematic",
    "schematic_get_symbol": "Inspecting a component",
    "schematic_get_nets": "Reading nets",
    "schematic_find_pins": "Finding pins",
    "schematic_lint": "Checking the schematic",
    "schematic_search": "Searching the schematic",
    "schematic_run_erc": "Running ERC",
    "pcb_run_drc": "Running DRC",
    "pcb_open": "Reading the board",
    "pcb_get_footprint": "Inspecting a footprint",
    "pcb_get_layer_stackup": "Reading the layers",
    "pcb_list_nets": "Listing nets",
    "pcb_list_footprints": "Listing footprints",
    "pcb_list_tracks": "Listing tracks",
    "pcb_nearby": "Measuring on the board",
    "pcb_free_space": "Looking for free space",
    "pcb_check_decoupling": "Measuring the capacitors at the supply pins",
    "pcb_list_vias": "Listing vias",
    "pcb_get_rules": "Reading the rules of the board",
    "pcb_score_placement": "Rating the placement",
    "board_fit_print": "Making the print",
    "router_install": "Installing the router",
    "library_search": "Searching libraries",
    "kicad_status": "Looking for KiCad",
    "kicad_get_project_info": "Reading the project",
    "kicad_draft": "Drafting the change",
    "block_list": "Looking for a ready circuit",
    "block_save": "Keeping the circuit",
    "kicad_place": "Placing the change",
    "kicad_undo": "Taking the change back",
    "kicad_show": "Showing it in KiCad",
    "kicad_picture": "Looking at it",
    "design_check": "Checking the design",
    "design_power_tree": "Following the supplies",
    "design_pinout": "Reading the pins",
    "design_firmware_pins": "Comparing with the firmware",
    "design_bench_plan": "Planning the first tests",
    "part_check_pins": "Comparing the part with its datasheet",
    "design_bom": "Listing the parts to buy",
    "design_compare": "Comparing versions",
    "order_check": "Checking the board for an order",
    "order_files": "Making the files for the order",
    "simulate_circuit": "Simulating the circuit",
    "datasheet_read": "Reading the datasheet",
    "calculate": "Calculating",
    "project_requirement": "Updating the requirements",
    "project_create": "Creating the project",
    "project_get_context": "Reading the project",
    "project_read_memory": "Reading the project notes",
    "project_write_memory": "Writing the project notes",
    "part_search": "Looking for parts",
    "part_lookup": "Looking the part up",
    "part_import": "Importing the part",
    "part_draw": "Drawing the symbol",
    ASK_USER_NAME: "Asking you",
    PROPOSE_PLAN_NAME: "Making a plan",
    UPDATE_PLAN_NAME: "Following the plan",
    LOAD_TOOLS_NAME: "Getting more tools",
    LOAD_SKILL_NAME: "Reading instructions",
    PAGE_TOOL_NAME: "Reading on",
}


def running(name: str) -> str:
    """Return what *name* is doing, without punctuation."""
    if name in _RUNNING:
        return _RUNNING[name]
    if name.startswith("symbol_lib_"):
        return "Working on the symbol library"
    if name.startswith("footprint_"):
        return "Working on the footprint library"
    return f"Running {name}"


def count(number: Any, thing: str) -> str:
    """Return ``1 net`` or ``3 nets``."""
    if number == 1:
        return f"1 {thing}"
    return f"{number} {thing[:-1] + 'ies' if thing.endswith('y') else thing + 's'}"


def _check(data: Mapping[str, Any]) -> str:
    if not data.get("available", True):
        return "Not available"
    errors, warnings = data.get("error_count", 0), data.get("warning_count", 0)
    return f"{count(errors, 'error')}, {count(warnings, 'warning')}" if errors or warnings else "Nothing found"


def _status(data: Mapping[str, Any]) -> str:
    names = [str(entry.get("file", "")).replace("\\", "/").rsplit("/", 1)[-1] for entry in data.get("open", [])]
    return f"Open: {', '.join(names)}" if names else "Nothing is open"


def _draft(data: Mapping[str, Any]) -> str:
    changes = data.get("changes") or []
    new = data.get("new_issues") or []
    return f"{count(len(changes), 'change')}, {count(len(new), 'new finding') if new else 'nothing new in the check'}"


def _datasheet(data: Mapping[str, Any]) -> str:
    pages = [entry["page"] for entry in data.get("pages") or data.get("found") or []]
    named = f", page {', '.join(map(str, dict.fromkeys(pages)))}" if pages else ""
    return f"{data['datasheet']['title']}{named}"


def shows(name: str, content: str) -> Optional[Dict[str, Any]]:
    """Return what the user can open beside the chat after a call: pages of a datasheet, or curves."""
    if name not in ("datasheet_read", "simulate_circuit"):
        return None
    try:
        data = json.loads(content)["data"]
        if name == "simulate_circuit":
            over = {"transient": "over time", "ac": "over frequency"}[data["analysis"]]
            return {"simulation": data["simulation"], "title": f"{', '.join(data['results'])} {over}"}
        sheet = data["datasheet"]
        pages = list(dict.fromkeys(entry["page"] for entry in data.get("pages") or data.get("found") or []))
        return {"datasheet": sheet["id"], "title": sheet["title"], "of": sheet["pages"], "pages": pages}
    except (ValueError, KeyError, TypeError):
        return None  # a mistake, or an analysis without curves


def _firmware(data: Mapping[str, Any]) -> str:
    wrong = data["wrong"]
    if wrong:
        return f"{count(len(wrong), 'pin')} {'differ' if len(wrong) != 1 else 'differs'}"
    unclear = len(data["unclear"]) + len(data["names_have_nothing_in_common"])
    if not data["same"] and not unclear:
        return "Nothing could be compared"
    same = f"{count(len(data['same']), 'pin')} {'match' if len(data['same']) != 1 else 'matches'}"
    return f"{same}, {unclear} unclear" if unclear else same


def _listed(thing: str) -> Callable[[Any], str]:
    return lambda data: count(len(data), thing)


_DONE: Dict[str, Callable[[Any], str]] = {
    "schematic_open": lambda d: count(d["component_count"], "component") + (
        f" on {len(d['sheets'])} sheets" if len(d["sheets"]) > 1 else ""),
    "schematic_search": lambda d: f"{len(d)} found",
    "schematic_find_pins": _listed("pin"),
    "schematic_get_nets": _listed("net"),
    "schematic_get_symbol": lambda d: f"{d['reference']}, {d['value']}",
    "schematic_run_erc": _check,
    "schematic_lint": _check,
    "pcb_run_drc": _check,
    "pcb_open": lambda d: f"{count(d['footprint_count'], 'footprint')}, {count(d['net_count'], 'net')}",
    "pcb_get_footprint": lambda d: f"{d['reference']}, {count(d['pad_count'], 'pad')}",
    "pcb_list_nets": _listed("net"),
    "pcb_list_footprints": _listed("footprint"),
    "pcb_list_tracks": lambda d: count(len(d["nets"]), "net") if len(d["nets"]) != 1 else f"{d['nets'][0]['length_mm']:g} mm",
    "pcb_nearby": lambda d: f"{count(d['parts'], 'part')} near {d['place']}",
    "pcb_free_space": lambda d: f"{count(d['places'], 'place')} near {d['near']}",
    "pcb_check_decoupling": lambda d: f"{d['pins_without_a_close_capacitor']} of {count(d['supply_pins'], 'pin')} without a close one",
    "pcb_list_vias": _listed("via"),
    "library_search": lambda d: f"{len(d['found'] or d['libraries'])} found",
    "kicad_status": _status,
    "block_list": lambda d: count(len(d), "circuit") if isinstance(d, list) else str(d.get("title", "")),
    "kicad_draft": _draft,
    "kicad_place": lambda d: "In the design",
    "kicad_undo": lambda d: "Taken back",
    "kicad_show": lambda d: ", ".join(map(str, d.get("shown", []))),
    "kicad_picture": lambda d: d["shows"],
    "design_check": lambda d: count(len(d["findings"]), "finding") if d["findings"] else "Nothing found",
    "design_power_tree": lambda d: count(len(d["rails"]), "supply"),
    "design_pinout": lambda d: f"{d['reference']}, {count(len(d['pins']), 'pin')}",
    "design_firmware_pins": _firmware,
    "design_bench_plan": lambda d: count(len(d["steps"]), "step"),
    "part_check_pins": lambda d: f"{d['part']} {d['result']}" if d["result"] != "unclear" else f"{d['part']}: not clear yet",
    "pcb_get_rules": lambda d: f"{len(d['net_classes'])} net class{'es' if len(d['net_classes']) != 1 else ''}, {count(len(d['rules']), 'rule')}",
    "pcb_score_placement": lambda d: f"Score {d['score']:g}, {count(d['crossings'], 'crossing')}",
    "board_fit_print": lambda d: ", ".join(str(file).replace("\\", "/").rsplit("/", 1)[-1] for file in d["files"]),
    "router_install": lambda d: f"{d['name']} {d['version']} is ready",
    "design_bom": lambda d: count(d["part_count"], "part"),
    "design_compare": lambda d: "Nothing changed" if d["same"] else count(len(d["schematic"]) + len(d["board"]), "change"),
    "order_check": lambda d: d["summary"],
    "order_files": lambda d: d["summary"],
    "simulate_circuit": lambda d: "; ".join(d["summary"][:2]) or count(len(d["results"]), "result"),
    "datasheet_read": _datasheet,
    "web_search": lambda d: count(len(d["sources"] if "sources" in d else d["results"]), "page"),
    "web_read": lambda d: d["title"] or d["address"],
    "part_search": lambda d: f"{len(d['in_design']) + len(d['in_libraries']) + len(d['found'])} found",
    "part_draw": lambda d: f"{d['part']}, {count(d['pins'], 'pin')}" + (f", {count(len(d['problems']), 'problem')}" if d["problems"] else ""),
    "symbol_lib_create_symbol": lambda d: f"{d['symbol']}, {count(d['pins'], 'pin')}",
    "symbol_lib_modify_symbol": lambda d: count(len(d["changed"]), "change"),
    "footprint_create": lambda d: f"{d['footprint']}, {count(d['pad_count'], 'pad')}",
    "footprint_modify": lambda d: count(len(d["changed"]), "change"),
    "project_requirement": lambda d: count(len(d["requirements"]), "requirement"),
}


def outcome(name: str, content: str, is_error: bool, arguments: Mapping[str, Any] = MappingProxyType({})) -> str:
    """Return the result of a call in a few words."""
    if content == DECLINED:
        return "You declined"
    if content.startswith(_DECLINED_BECAUSE):
        return f"You declined: {content.removeprefix(_DECLINED_BECAUSE).splitlines()[0]}"
    try:
        answer = json.loads(content)
    except ValueError:
        answer = None
    if is_error:
        message = answer.get("message") if isinstance(answer, dict) else content
        return str(message or "It did not work.")
    if name == ASK_USER_NAME:
        return "You answered" if isinstance(answer, dict) else "You skipped it"
    if name == PROPOSE_PLAN_NAME:
        return "You agreed" if content.startswith("The user agreed") else "You want another plan"
    if name == UPDATE_PLAN_NAME:
        state = arguments.get("state")
        return f"Step {arguments.get('step')} {'started' if state == 'doing' else state}"
    if name in (LOAD_TOOLS_NAME, LOAD_SKILL_NAME, PAGE_TOOL_NAME):
        return "Done"
    data = answer.get("data", answer) if isinstance(answer, dict) else answer
    try:
        if name in _DONE and data is not None:
            return _DONE[name](data)
    except (KeyError, TypeError, AttributeError):
        pass  # cut into pages, or a shape this does not know
    return "Done"
