"""What a tool call is called in the chat, while it runs and once it is done.

The label of a step says what it is about: "Reading the pins of U3" and not only
"Reading the pins".  So the user can follow what the model does without opening
each step, and can stop it when it looks at the wrong thing.
"""

from __future__ import annotations

import json
import re
from types import MappingProxyType
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence
from urllib.parse import urlsplit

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
    "design_bom_file": "Saving the parts list",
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


#: Longer labels are cut, so that the outcome still fits beside them.
_LABEL_CHARS = 90


def _short(value: Any, limit: int = 48) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "\u2026"


def _names(value: Any, limit: int = 3) -> str:
    """Return ``U1, U2, U3 and 4 more``."""
    names = [_short(one, 24) for one in (value if isinstance(value, (list, tuple)) else [value]) if one]
    more = f" and {len(names) - limit} more" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more


def _file(path: Any) -> str:
    return _short(re.split(r"[\\/]", str(path or "").rstrip("\\/"))[-1])


def _quoted(value: Any) -> str:
    return f"\u201c{_short(value)}\u201d"


#: Changes of a draft that say more in other words than their action.
_CHANGES: Dict[str, Callable[[Mapping[str, Any]], str]] = {
    "add_symbol": lambda c: f"add {_short(c.get('value')) or _file(str(c['lib_id']).replace(':', '/'))}",
    "add_footprint": lambda c: f"add {_file(str(c['lib_id']).replace(':', '/'))}",
    "add_block": lambda c: f"add {_names([part.get('value') or part.get('name') for part in c['parts']])}",
    "add_ready": lambda c: f"add the circuit {_short(c['block'])}",
    "edit_symbol": lambda c: f"change {_names(c.get('references') or c.get('reference'))}",
    "replace_symbol": lambda c: f"replace {_short(c['reference'])}",
    "connect": lambda c: f"connect {_names(c['pins'])}" + (f" to {_short(c['net'], 24)}" if c.get("net") else ""),
    "rename_net": lambda c: f"rename {_short(c['net'], 24)} to {_short(c['to'], 24)}",
    "move_to_sheet": lambda c: f"move {_names(c['references'])} to {_short(c['sheet'], 24)}",
    "add_sheet": lambda c: f"add the sheet {_short(c['name'], 24)}",
    "update_from_schematic": lambda c: "update the board from the schematic",
    "arrange": lambda c: f"arrange {_names(c['references']) if isinstance(c.get('references'), list) else 'the parts'}",
    "route": lambda c: f"route {_names(c.get('nets')) or 'the board'}",
    "set_net_class": lambda c: f"set the net class {_short(c['name'], 24)}",
    "add_outline": lambda c: "draw the outline",
    "add_zone": lambda c: f"fill copper for {_short(c['net'], 24)}",
    "move_footprint": lambda c: f"move {_names(c.get('references') or c.get('reference'))}",
    "renumber": lambda c: (
        "number the parts that have none" if c.get("by") == "missing" else f"renumber {_names(c.get('references') or c.get('prefix')) or 'the parts'}"
    ),
    "set_title_block": lambda c: "fill in the title block",
    "add_text": lambda c: f"write {_quoted(c['text'])}",
    "set_copper_layers": lambda c: f"make it {c['count']} copper layers",
    "stitch_vias": lambda c: f"join the copper of {_short(c['net'], 24)} with vias",
    "lock": lambda c: f"{'unlock' if c.get('locked') is False else 'lock'} {_names(c['references'])}",
    "set_track_width": lambda c: f"set the width of {_names(c.get('nets') or c.get('net')) or 'tracks'}",
}


def _change(change: Mapping[str, Any]) -> str:
    action = str(change["action"])
    if action in _CHANGES:
        return _CHANGES[action](change)
    about = change.get("references") or change.get("reference") or change.get("pins") or change.get("nets") or change.get("net") or change.get("name")
    return f"{action.replace('_', ' ')} {_names(about)}".strip()


def _drafting(arguments: Mapping[str, Any]) -> str:
    changes = arguments["changes"]
    more = len(changes) - 2
    return f"Drafting: {', '.join(map(_change, changes[:2]))}" + (f" and {count(more, 'more change')}" if more > 0 else "")


def _reading_datasheet(arguments: Mapping[str, Any]) -> str:
    source = str(arguments["source"])
    site = urlsplit(source).hostname if "://" in source else ""
    # The id of a datasheet that was read before says nothing to anybody.
    of = "" if re.fullmatch(r"[0-9a-f]{16}", source) else f" from {site}" if site else f" {_file(source)}" if "." in _file(source) else f" of {_file(source)}"
    looked_for = f": {_short(arguments['question'])}" if arguments.get("question") else ""
    pages = str(arguments.get("pages") or "")
    return f"Reading the datasheet{of}{looked_for or (f', page{"s" if re.search("[-,]", pages) else ""} {_short(pages, 16)}' if pages else '')}"


#: What a call is about, by its arguments.  Those that say nothing more than the name of the tool have none.
_ABOUT: Dict[str, Callable[[Mapping[str, Any]], str]] = {
    "schematic_get_symbol": lambda a: f"Reading {_short(a['reference'])} in the schematic",
    "schematic_get_nets": lambda a: f"Reading the net {_short(a['net'])}" if a["net"] else "",
    "schematic_search": lambda a: f"Searching the schematic for {_quoted(a['query'])}" if a["query"] else "",
    "pcb_list_footprints": lambda a: f"Searching the board for {_quoted(a['query'])}" if a["query"] else "",
    "schematic_find_pins": lambda a: f"Finding pins {_short(a.get('pin_name') or a.get('type'))}" + (f" of {_short(a['reference'])}" if a.get("reference") else ""),
    "design_pinout": lambda a: f"Reading the pins of {_short(a['reference'])}",
    "pcb_get_footprint": lambda a: f"Reading {_short(a['reference'])} on the board",
    "pcb_nearby": lambda a: f"Measuring around {_short(a['place'])}",
    "pcb_free_space": lambda a: f"Looking for free space near {_short(a['near'])}",
    "pcb_list_tracks": lambda a: f"Measuring the tracks of {_short(a['net'])}" if a["net"] else "",
    "pcb_check_decoupling": lambda a: f"Measuring the capacitors at {_names(a['references'])}" if a["references"] else "",
    "library_search": lambda a: f"Searching {'footprints' if a.get('kind') == 'footprint' else 'symbols'} for {_quoted(a['query'])}" if a["query"] else "",
    "kicad_draft": _drafting,
    "kicad_show": lambda a: f"Showing {_names([*(a.get('references') or ()), *(a.get('nets') or ())])} in KiCad" if a.get("references") or a.get("nets") else "",
    "kicad_picture": lambda a: "Looking at the draft" if a.get("draft_id") else f"Looking at {_names(a.get('references')) or _short(a.get('sheet')) or _file(a['path'])}",
    "block_list": lambda a: f"Looking at the ready circuit {_short(a['name'])}" if a["name"] else "",
    "part_check_pins": lambda a: f"Comparing {_short(a.get('reference') or a.get('symbol'))} with its datasheet" if a.get("reference") or a.get("symbol") else "",
    "simulate_circuit": lambda a: f"Simulating {_names(a['probes'])}" if a["probes"] else "",
    "datasheet_read": _reading_datasheet,
    "calculate": lambda a: f"Calculating: {_short(a['kind']).replace('_', ' ')}",
    "web_search": lambda a: f"Searching the web for {_quoted(a['query'])}",
    "web_read": lambda a: f"Reading {_short(urlsplit(str(a['address'])).hostname)}",
    "part_search": lambda a: f"Looking for parts: {_short(a['words'])}",
    "part_lookup": lambda a: f"Looking up {_short(a['query'])}",
    "part_import": lambda a: f"Importing {_short(a.get('mpn') or a.get('lcsc') or a['spn'])}",
    "part_draw": lambda a: f"Drawing the symbol of {_short(a['name'])}",
    "symbol_lib_open": lambda a: f"Reading the library {_file(a['path'])}",
    "symbol_lib_get_symbol": lambda a: f"Reading the symbol {_short(a['name'])}",
    "symbol_lib_create_symbol": lambda a: f"Creating the symbol {_short(a['name'])}",
    "symbol_lib_modify_symbol": lambda a: f"Changing the symbol {_short(a['name'])}",
    "symbol_lib_delete_symbol": lambda a: f"Deleting the symbol {_short(a['name'])}",
    "symbol_lib_list_libraries": lambda a: "Listing the symbol libraries",
    "footprint_list_libraries": lambda a: "Listing the footprint libraries",
    "footprint_get_details": lambda a: f"Reading the footprint {_file(a['path'])}",
    "footprint_create": lambda a: f"Creating the footprint {_short(a['name'])}",
    "footprint_modify": lambda a: f"Changing the footprint {_file(a['path'])}",
    "project_requirement": lambda a: f"Noting the requirement {_quoted(a['text'])}" if a["action"] == "add" else "",
    UPDATE_PLAN_NAME: lambda a: f"Following the plan, step {int(a['step'])}",
    LOAD_TOOLS_NAME: lambda a: f"Getting the tools for {_names([str(group).replace('_', ' ') for group in a['groups']])}",
    LOAD_SKILL_NAME: lambda a: f"Reading the instructions for {_short(a['name']).replace('-', ' ')}",
}


def doing(name: str, arguments: Mapping[str, Any]) -> str:
    """Return what a call does and what it is about, without punctuation at the end."""
    try:
        return _short(_ABOUT[name](arguments), _LABEL_CHARS) or running(name)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        return running(name)  # nothing special, or the model left out what it is about


_PART, _ACTION = re.compile(r'"lib_id"\s*:'), re.compile(r'"action"\s*:')


class Writing:
    """Says how far the model is with writing a call down, which takes a while for a large draft."""

    def __init__(self, name: str) -> None:
        self._name, self._text = name, ""

    def add(self, piece: str) -> str:
        """Take the next piece of the arguments and return what to show."""
        self._text += piece
        if self._name != "kicad_draft":
            return running(self._name)
        for thing, pattern in (("part", _PART), ("change", _ACTION)):
            if (number := len(pattern.findall(self._text))) > 1:
                return f"{running(self._name)}, {count(number, thing)} so far"
        return running(self._name)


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
    new: List[Any] = [*(data.get("new_issues") or []), *(data.get("design_issues") or [])]
    unclear = len(data.get("hard_to_read") or [])
    return f"{count(len(changes), 'change')}, {count(len(new), 'new finding') if new else 'nothing new in the check'}" + (
        f", {count(unclear, 'thing')} hard to read" if unclear else "")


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


def _nets(data: Mapping[str, Any]) -> str:
    """Return ``GND, 41 pins`` for one net, and else how many nets there are."""
    if len(data) != 1:
        return count(len(data), "net")
    ((net, pins),) = data.items()
    return f"{_short(net, 24)}, {count(len(pins), 'pin')}"


def _tracks(data: Mapping[str, Any]) -> str:
    if not data["nets"]:
        return "No tracks"
    return count(len(data["nets"]), "net") if len(data["nets"]) != 1 else f"{data['nets'][0]['length_mm']:g} mm"


def _nearby(data: Mapping[str, Any]) -> str:
    """Name the closest parts, or the ones that were asked for."""
    if not data["parts"]:
        return f"Nothing near {data['place']}"
    more = len(data["parts"]) - 3 + int(str(data.get("not_shown") or "0").split()[0])
    return ", ".join(f"{part['reference']} {part['gap_mm']:g} mm" for part in data["parts"][:3]) + (f" and {more} more" if more > 0 else "")


def _decoupling(data: Mapping[str, Any]) -> str:
    pins, bare = data["supply_pins"], data["pins_without_a_close_capacitor"]
    if not pins:
        return "No supply pins found"
    return f"{bare} of {count(pins, 'supply pin')} without a close one" if bare else f"Every one of {count(pins, 'supply pin')} has a close one"


def _calculated(data: Mapping[str, Any]) -> str:
    """Return the first result with its first two values: ``Resistance 604Ω, current 1.987mA``."""
    values = [
        f"{name.replace('_', ' ')} {' + '.join(map(str, value)) if isinstance(value, list) else value}"
        for name, value in data["results"][0].items() if isinstance(value, (str, list)) and name not in ("calculation", "worst_case")
    ]
    said = ", ".join(values[:2])
    return said[:1].upper() + said[1:]


def _looked_up(data: Mapping[str, Any]) -> str:
    return ", ".join(filter(None, (str(data.get("mpn") or ""), _short(data.get("manufacturer"), 30)))) if data["found"] else "Not known"


def _project(data: Mapping[str, Any]) -> str:
    return f"{count(len(data['schematics']), 'schematic')}, {count(len(data['pcb']), 'board')}"


_DONE: Dict[str, Callable[[Any], str]] = {
    "schematic_open": lambda d: count(d["component_count"], "component") + (
        f" on {len(d['sheets'])} sheets" if len(d["sheets"]) > 1 else ""),
    "schematic_search": lambda d: f"{len(d)} found",
    "schematic_find_pins": _listed("pin"),
    "schematic_get_nets": _nets,
    "schematic_get_symbol": lambda d: f"{d['reference']}, {d['value']}",
    "schematic_run_erc": _check,
    "schematic_lint": _check,
    "pcb_run_drc": _check,
    "pcb_open": lambda d: f"{count(d['footprint_count'], 'footprint')}, {count(d['net_count'], 'net')}",
    "pcb_get_footprint": lambda d: f"{d['reference']}, {count(d['pad_count'], 'pad')}",
    "pcb_list_nets": _listed("net"),
    "pcb_list_footprints": _listed("footprint"),
    "pcb_get_layer_stackup": lambda d: f"{count(sum(layer['name'].endswith('.Cu') for layer in d['layers']), 'copper layer')}, {d['thickness_mm']:g} mm",
    "pcb_list_tracks": _tracks,
    "pcb_nearby": _nearby,
    "pcb_free_space": lambda d: f"{count(len(d['places']), 'place')}, the closest {d['places'][0]['mm']:g} mm away",
    "pcb_check_decoupling": _decoupling,
    "pcb_list_vias": lambda d: count(d["count"], "via"),
    "library_search": lambda d: f"{len(d['found'] or d['libraries'])} found",
    "kicad_status": _status,
    "block_list": lambda d: count(len(d), "circuit") if isinstance(d, list) else str(d.get("title", "")),
    "kicad_draft": _draft,
    "kicad_place": lambda d: "In the design",
    "kicad_undo": lambda d: "Taken back",
    "kicad_show": lambda d: ", ".join(map(str, d.get("shown", []))),
    "kicad_get_project_info": _project,
    "kicad_picture": lambda d: "The main sheet" if d["shows"] == "/" else d["shows"],
    "design_check": lambda d: count(len(d["findings"]), "finding") if d["findings"] else "Nothing found",
    "design_power_tree": lambda d: count(len(d["rails"]), "supply"),
    "design_pinout": lambda d: f"{d['reference']}, {count(len(d['pins']), 'pin')}",
    "design_firmware_pins": _firmware,
    "design_bench_plan": lambda d: count(len(d["steps"]), "step"),
    "part_check_pins": lambda d: f"{d['part']} {d['result']}" if d["result"] != "unclear" else f"{d['part']}: not clear yet",
    "pcb_get_rules": lambda d: f"{len(d['net_classes'])} net class{'es' if len(d['net_classes']) != 1 else ''}, {count(len(d['rules']), 'rule')}",
    "pcb_score_placement": lambda d: f"{count(d['crossings'], 'crossing')}, {d['length_mm']:.0f} mm of connections",
    "board_fit_print": lambda d: ", ".join(str(file).replace("\\", "/").rsplit("/", 1)[-1] for file in d["files"]),
    "router_install": lambda d: f"{d['name']} {d['version']} is ready",
    "design_bom": lambda d: count(d["part_count"], "part") + (f", ${d['cost']['total']:,.2f}" if d.get("cost") else ""),
    "design_bom_file": lambda d: _file(d["file"]),
    "design_compare": lambda d: "Nothing changed" if d["same"] else count(len(d["schematic"]) + len(d["board"]), "change"),
    "order_check": lambda d: d["summary"],
    "order_files": lambda d: d["summary"],
    "simulate_circuit": lambda d: "; ".join(d["summary"][:2]) or count(len(d["results"]), "result"),
    "datasheet_read": _datasheet,
    "web_search": lambda d: count(len(d["sources"] if "sources" in d else d["results"]), "page"),
    "web_read": lambda d: d["title"] or d["address"],
    "calculate": _calculated,
    "part_lookup": _looked_up,
    "part_search": lambda d: f"{len(d['in_design']) + len(d['in_libraries']) + len(d['found'])} found",
    "part_import": lambda d: str(d.get("lib_id") or d["name"]),
    "part_draw": lambda d: f"{d['part']}, {count(d['pins'], 'pin')}" + (f", {count(len(d['problems']), 'problem')}" if d["problems"] else ""),
    "symbol_lib_list_libraries": lambda d: count(len(d), "library"),
    "symbol_lib_open": lambda d: count(d["symbol_count"], "symbol"),
    "symbol_lib_get_symbol": lambda d: f"{d['name']}, {count(d['pin_count'], 'pin')}",
    "footprint_list_libraries": lambda d: count(len(d), "library"),
    "footprint_get_details": lambda d: f"{d['name']}, {count(d['pad_count'], 'pad')}",
    "symbol_lib_create_symbol": lambda d: f"{d['symbol']}, {count(d['pins'], 'pin')}",
    "symbol_lib_modify_symbol": lambda d: count(len(d["changed"]), "change"),
    "symbol_lib_delete_symbol": lambda d: "Deleted",
    "footprint_create": lambda d: f"{d['footprint']}, {count(d['pad_count'], 'pad')}",
    "footprint_modify": lambda d: count(len(d["changed"]), "change"),
    "project_get_context": lambda d: count(len(d["bom_entries"]), "part"),
    "project_read_memory": lambda d: "Read" if d["content"].strip() else "No notes yet",
    "project_write_memory": lambda d: f"Saved in {_file(d['path'])}",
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
        return "You answered" if isinstance(answer, dict) else "You left it to KiAssist"
    if name == PROPOSE_PLAN_NAME:
        return "You agreed" if content.startswith("The user agreed") else "You want another plan"
    if name == UPDATE_PLAN_NAME:
        state = arguments.get("state")
        return f"Step {arguments.get('step')} {'started' if state == 'doing' else state}"
    if name == LOAD_TOOLS_NAME:
        return count(content.count(",") + 1, "tool")
    if name in (LOAD_SKILL_NAME, PAGE_TOOL_NAME):
        return "Read"
    data = answer.get("data", answer) if isinstance(answer, dict) else answer
    try:
        if name in _DONE and data is not None:
            return _DONE[name](data)
    except (KeyError, TypeError, AttributeError):
        pass  # cut into pages, or a shape this does not know
    return "Done"


#: What the model does with the answer of a tool, where that is more than going through it.
_NEXT = {
    LOAD_SKILL_NAME: "Following the instructions",
    LOAD_TOOLS_NAME: "Going on with the new tools",
    ASK_USER_NAME: "Going on with your answer",
    PROPOSE_PLAN_NAME: "Going on with your answer",
    UPDATE_PLAN_NAME: "Going on with the plan",
    "kicad_place": "The change is in the design, looking at what is left to do",
    "kicad_undo": "The change is taken back, looking at what is left to do",
}


def considering(steps: Sequence[Mapping[str, Any]]) -> str:
    """Return what the model has before it after *steps*, the calls that it just got the answers to.

    Some models are silent for seconds then, before they write the next word.
    """
    if not steps:
        return ""
    last = steps[-1]
    if last["is_error"]:
        if str(last.get("result", "")).startswith("You declined"):
            return "Going on with your answer"
        return "Looking at what did not work"
    if last["name"] in _NEXT:
        return _NEXT[last["name"]]
    if len(steps) > 1:
        return f"Going through {len(steps)} results"
    found = str(last.get("result", ""))
    if last["name"] == "kicad_draft":  # else the user would have it already
        return _short(f"Looking at the draft again: {found}", _LABEL_CHARS)
    return _short(f"Going through the result: {found}", _LABEL_CHARS) if found not in ("", "Done", "Read") else "Going through the result"
