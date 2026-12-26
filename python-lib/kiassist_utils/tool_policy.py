"""What each tool may do, and when the user is asked first.

Every tool is listed here as reading, writing or deleting.  From that follow:

* reads run straight away;
* writes need the user's approval, unless the user allowed edits for the chat;
* deletes, and writes that replace something, always need approval;
* writes are refused outside the open project and the user's own libraries.

The MCP server publishes the same facts as tool annotations, so other
assistants that connect to it can ask in the same way.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from .datasheet_sites import address_of, is_known, site_of
from .datasheets import outside_file
from .kicad.drafts import Draft, drafts
from .kicad.firmware_pins import firmware_path
from .kicad.session import KiCadError
from .message_api import is_added


class Access(str, Enum):
    READ = "read"
    WRITE = "write"
    DELETE = "delete"


@dataclass(frozen=True)
class ToolRule:
    """Rule for one tool.

    Attributes:
        access:  The most the tool can do.
        summary: What it does, for the approval card.  ``{name}`` fields are
                 filled from the arguments.
        paths:   Arguments that name what is written.
        new_place: The tool makes something new outside the open project, so
                 the project limit does not apply and the user is always asked.
    """

    access: Access
    summary: str = ""
    paths: Tuple[str, ...] = ("path",)
    new_place: bool = False


def _read(*names: str) -> Dict[str, ToolRule]:
    return {name: ToolRule(Access.READ, paths=()) for name in names}


def _write(summary: str, *paths: str) -> ToolRule:
    return ToolRule(Access.WRITE, summary, paths or ("path",))


def _delete(summary: str, *paths: str) -> ToolRule:
    return ToolRule(Access.DELETE, summary, paths or ("path",))


RULES: Dict[str, ToolRule] = {
    **_read(
        "schematic_open", "schematic_search", "schematic_get_symbol", "schematic_get_nets",
        "schematic_find_pins", "schematic_lint", "schematic_run_erc",
        "symbol_lib_open", "symbol_lib_get_symbol", "symbol_lib_list_libraries",
        "footprint_get_details", "footprint_list_libraries",
        "pcb_open", "pcb_get_layer_stackup", "pcb_list_nets", "pcb_list_footprints",
        "pcb_get_footprint", "pcb_list_tracks", "pcb_list_vias", "pcb_run_drc", "pcb_nearby", "pcb_free_space",
        "pcb_check_decoupling",
        "kicad_status", "kicad_get_project_info", "kicad_draft", "kicad_show", "kicad_picture",
        "project_get_context", "project_read_memory",
        "library_search", "part_search", "part_lookup", "web_search", "web_read", "block_list",
        "design_check", "design_power_tree", "design_pinout", "design_bom", "design_compare",
        "order_check", "simulate_circuit", "datasheet_read", "calculate",
        "design_firmware_pins", "design_bench_plan", "part_check_pins", "part_draw", "pcb_get_rules", "pcb_score_placement",
    ),
    # Schematics and boards.  What a draft does is only known from the draft
    # itself, see _review_draft.
    "kicad_place": _delete("Place the draft {draft_id}", "draft_id"),
    "kicad_undo": _write("Take back the draft {draft_id}", "draft_id"),
    # Symbol libraries
    "symbol_lib_create_symbol": _write("Create the symbol {name}{replaced}"),
    "symbol_lib_modify_symbol": _write("Change {symbol}{changes}"),
    "symbol_lib_delete_symbol": _delete("Delete the symbol {name}"),
    # Footprints
    "footprint_create": _write("Create the footprint {name}{replaced}"),
    "footprint_modify": _write("Change the footprint{changes}"),
    # Project
    "project_create": ToolRule(
        Access.WRITE, "Create the project {name} in {directory}", ("directory",), new_place=True
    ),
    "order_files": _write("Make the files to order the board"),
    "board_fit_print": _write("Make a PDF of the board in its real size"),
    "design_bom_file": _write("Save the parts list as a CSV file in the project"),
    "router_install": ToolRule(
        Access.WRITE, "Download and install the router KiCadRoutingTools (free, MIT licence, about 80 MB) from GitHub and "
        "PyPI into KiAssist's own folder. It runs as a program on this computer", (), new_place=True,
    ),
    "block_save": _write("Keep the circuit block {block}", "project_path"),
    "project_write_memory": _write("Replace the project notes (KIASSIST.md)", "project_path"),
    "project_requirement": _write("Change the requirements: {action} {text}{requirement_id}", "project_path"),
    "part_import": _write(
        "Import {mpn}{lcsc}{spn} into your libraries", "project_path", "target_sym_lib", "target_fp_lib_dir"
    ),
}

#: A tool nobody classified may do anything, so it is treated as the worst case.
_UNKNOWN = ToolRule(Access.DELETE, "Run {_tool}", ("path", "file_path", "project_path", "directory"))


#: Reads that make a draft or change what the user sees.  Their order counts.
_ONE_BY_ONE = frozenset({"kicad_draft", "kicad_show", "part_draw"})


def side_by_side(name: str) -> bool:
    """Say if calls of the tool can run at the same time as other such calls."""
    return name in RULES and RULES[name].access is Access.READ and name not in _ONE_BY_ONE


class _Blank(dict):
    def __missing__(self, key: str) -> str:
        return ""


@dataclass(frozen=True)
class CallReview:
    """What one tool call would do."""

    name: str
    access: Access
    summary: str
    paths: Tuple[str, ...]
    new_place: bool = False
    #: The draft that would be placed.
    draft: Optional[Draft] = None
    #: For the user to decide each time, whatever they allowed before.
    each_time: bool = False

    @property
    def always_ask(self) -> bool:
        """True when "allow edits for this chat" does not cover the call."""
        return self.access is Access.DELETE or self.new_place or self.each_time


#: The argument with a web address, and what is there.
_LOADS_FROM = {"datasheet_read": ("source", "a datasheet"), "web_read": ("address", "a web page")}


def review(name: str, arguments: Mapping[str, Any]) -> CallReview:
    """Work out what calling *name* with *arguments* would do."""
    if name in ("kicad_place", "kicad_undo"):
        return _review_draft(name, str(arguments.get("draft_id", "")))
    if name in _LOADS_FROM and arguments.get("unknown_site"):
        key, thing = _LOADS_FROM[name]
        if (address := address_of(arguments.get(key))) and not is_known(address):
            summary = f"Load {thing} from {site_of(address)}, which is no maker or distributor KiAssist knows: {address}"
            return CallReview(name, Access.READ, summary, (), each_time=True)
    rule = RULES.get(name, _UNKNOWN)
    paths = tuple(
        str(arguments[key]) for key in rule.paths
        if isinstance(arguments.get(key), str) and arguments[key]
    )
    access = rule.access
    if name == "part_import" and not paths:
        access = Access.READ  # without a target it only looks the part up
    if name == "project_requirement" and arguments.get("action") == "list":
        access = Access.READ
    if access is Access.WRITE and (
        any(arguments.get(key) is True for key in ("overwrite", "replace"))  # what is there
        or arguments.get("remove_pins") or arguments.get("remove_pads")
    ):
        access = Access.DELETE
    # What stands in the way of an order is for the user to accept.
    accepted = arguments.get("accepted") if name == "order_files" else None

    shown = dict(arguments)
    if isinstance(shown.get("block"), Mapping):
        shown["block"] = shown["block"].get("name", "")
    shown["changes"] = _library_changes(arguments)
    shown["replaced"] = " in place of the one that is there" if arguments.get("replace") is True else ""
    shown["symbol"] = "every symbol" if arguments.get("name") == "*" else f"the symbol {arguments.get('name', '')}"
    fields = _Blank({key: _short(value) for key, value in shown.items()}, _tool=name)
    summary = " ".join(rule.summary.format_map(fields).replace("()", "").split())
    if isinstance(accepted, dict):
        summary += "".join(f"; although {id_}: {_short(reason)}" for id_, reason in accepted.items())
    return CallReview(name, access, summary or name, paths, rule.new_place, each_time=bool(accepted))


#: The argument with which a tool reads something that need not belong to the project.
_READS_FROM = {"datasheet_read": "source", "part_check_pins": "datasheet", "part_draw": "datasheet"}


def outside_read(name: str, arguments: Mapping[str, Any], project: Optional[Path]) -> Optional[Path]:
    """Return the file or folder that the call would read, when it is not in *project*.

    A design or a web page can talk a model into reading a file of the user that
    has nothing to do with the project.  So the user is asked first, unless it
    is a file that they added to a message.
    """
    source = arguments.get(_READS_FROM.get(name, ""))
    if name == "design_firmware_pins" and arguments.get("path"):
        source = firmware_path(str(arguments["path"]), str(arguments.get("firmware") or ""))
    file = outside_file(source, project) if source else None
    return None if file and is_added(file) else file


def _review_draft(name: str, draft_id: str) -> CallReview:
    try:
        draft = drafts.get(draft_id)
    except KiCadError:
        # Without a draft the tool does nothing but say so.
        return CallReview(name, Access.READ, f"Look for the draft {draft_id}", ())
    paths = (str(draft.design.root),)
    if name == "kicad_undo":
        return CallReview(name, Access.WRITE, f"Take back: {draft.summary}", paths)
    if draft.state != "draft":
        # It was placed before, and the tool only says so.
        return CallReview(name, Access.READ, f"Look for the draft {draft_id}", ())
    access = Access.DELETE if draft.removes_parts else Access.WRITE
    return CallReview(name, access, draft.summary, paths, draft=draft)


def _library_changes(arguments: Mapping[str, Any]) -> str:
    """Return ``: pins 3 removed, 1, 4-6 changed``, for the user to decide on a change of a library."""
    said = []
    for thing in ("pins", "pads"):
        for key, what in ((f"remove_{thing}", "removed"), (thing, "changed"), (f"add_{thing}", "added")):
            rows = arguments.get(key)
            rows = rows if isinstance(rows, (list, tuple)) else [rows] if rows else []
            names = [str(row.get("number", row.get("numbers", ""))) if isinstance(row, Mapping) else str(row) for row in rows]
            if names:
                said.append(f"{thing if not said else ''} {', '.join(names)} {what}".strip())
    if isinstance(arguments.get("properties"), Mapping):
        said += map(str, arguments["properties"])
    said += [name for name in ("body", "description", "tags") if arguments.get(name) is not None]
    return f": {', '.join(said)}" if said else ""


def _short(value: Any) -> str:
    text = f"{value:g}" if isinstance(value, float) else str(value)
    return text if len(text) <= 60 else text[:57] + "\u2026"


def _is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def path_problem(call: CallReview, roots: Iterable[Path]) -> Optional[str]:
    """Return why *call* may not write where it wants to, or ``None``.

    Paths are resolved first, so links and ``..`` cannot lead out of a root.
    """
    if call.access is Access.READ or call.new_place:
        return None
    resolved_roots: List[Path] = [Path(root).resolve() for root in roots]
    if not resolved_roots:
        return (
            "No project is open, so nothing can be changed. "
            "Ask the user to open or create a project first."
        )
    for raw in call.paths:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            return f"{raw!r} is not an absolute path. Use the full path of the file."
        if not any(_is_within(path.resolve(), root) for root in resolved_roots):
            return (
                f"{raw} is outside the open project, so it was not changed. "
                f"Files can be changed in: {', '.join(str(r) for r in resolved_roots)}"
            )
    return None


def metadata(name: str) -> Optional[Dict[str, bool]]:
    """Return what tells Claude Code to ask before every call of *name*, if the user always has to decide.

    Without it, Claude Code asks only in some of its modes, and T3 Code starts
    it in one that does not.
    """
    rule = RULES[name]
    return {"anthropic/requiresUserInteraction": True} if rule.access is Access.DELETE or rule.new_place else None


def annotations(name: str) -> Dict[str, bool]:
    """Return the MCP tool annotations for *name*.

    Raises:
        KeyError: When the tool has no rule.  Every tool must have one.
    """
    rule = RULES[name]
    return {
        "readOnlyHint": rule.access is Access.READ,
        "destructiveHint": rule.access is Access.DELETE,
        "openWorldHint": name in (
            "web_search", "web_read", "part_search", "part_lookup", "part_import", "datasheet_read", "part_check_pins", "part_draw", "design_bom", "design_bom_file",
            "order_check", "router_install",
        ),
    }
