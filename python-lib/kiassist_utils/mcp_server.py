"""Unified KiAssist MCP server.

Exposes KiCad schematic, symbol library, footprint, IPC bridge, and project
context operations as MCP tools via the FastMCP framework.

Usage (stdio transport, for use with MCP-compatible AI clients)::

    kiassist-mcp            # registered as a console script

In-process usage (no network overhead)::

    import asyncio
    from kiassist_utils.mcp_server import in_process_call

    result = asyncio.run(in_process_call("schematic_open", {"path": "my.kicad_sch"}))
"""

from __future__ import annotations

import base64
import contextlib
import difflib
import functools
import json
import logging
import os
import re
import shutil
import time
import tempfile
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

from mcp.server.fastmcp import FastMCP, Image
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import ValidationError

logger = logging.getLogger(__name__)

from . import blocks, datasheets, simulations, web_page
from .exceptions import PathValidationError
from .kicad import editor as kicad_editor
from .kicad.bench import plan_of
from .kicad.board_rules import rules_of
from .kicad.board_space import free_space, nearby, tracks_of, vias_of
from .kicad.boards import read_board
from .kicad.bom import read_bom, save_bom
from .kicad.calculator import calculate as run_calculation
from .kicad.circuit import Circuit, Part, look_at, read_circuit, rough_circuit, sheets_of
from .kicad.decoupling import circuit_of_board, supply_pin_capacitors
from .kicad.design import Design, current_board, current_file, find_design
from .kicad.drafts import drafts
from .kicad.fabrication import PackageOptions, make_package
from .kicad.findings import Dismissals
from .kicad.firmware_pins import find_firmware, firmware_check
from .kicad.fit_print import fit_print
from .kicad.libraries import check_library
from .kicad.order_check import check_for_order
from .kicad.part_check import PartChecks, compare_with_datasheet, subject_of_drawing, subject_of_library, subject_of_part
from .kicad.part_search import search_parts
from .kicad.kinds import listed
from .kicad.pictures import design_picture
from .kicad.placement import placement_of
from .kicad.png import data_url
from .kicad.power_tree import pinout, power_tree
from .kicad.requirements_check import Requirement, Requirements, check_requirements
from .kicad.router_install import install_router
from .kicad.rules import check_circuit
from .kicad.schematic_edits import EditError
from .kicad.session import KiCadError, running_editors
from .kicad.simulation import simulate
from .kicad.stackup import stackup_of
from .kicad.versions import compare
from .kicad_parser.footprint import Footprint
from .kicad_parser.library import LibraryDiscovery
from .kicad_parser.models import Position
from .kicad_parser.pcb import PCBBoard, PCBFootprint
from .kicad_parser.symbol_lib import NEW_LIBRARY_FORMAT, SymbolLibrary
from .context.design_text import board_nets, board_parts
from .context.memory import ProjectMemory
from .progress import say
from .footprint_making import change_footprint, create_footprint, described
from .symbol_making import change_symbol, compare_with_footprint, create_symbol, every_symbol
from .tool_policy import annotations, metadata
from .web_search import WebSearchError
from .web_search import web_search as _duckduckgo

# ---------------------------------------------------------------------------
# Server instance
# ---------------------------------------------------------------------------

mcp: FastMCP = FastMCP(
    name="KiAssist",
    instructions=(
        "Reads and edits KiCad designs. Reading tools see what is open in KiCad, "
        "with changes that are not saved. To edit a schematic or board, call "
        "kicad_draft, look at what it reports, and then kicad_place. Libraries "
        "have their own tools."
    ),
)



def _tool(function: Any) -> Any:
    """Register *function* as a tool, declaring whether it reads or changes.

    Fails at import when the tool has no rule in :mod:`.tool_policy`.
    """
    hints = ToolAnnotations(**annotations(function.__name__))
    return mcp.tool(annotations=hints, meta=metadata(function.__name__))(function)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

# Allowed KiCad file extensions for path validation.
_KICAD_EXTENSIONS = frozenset({
    ".kicad_sch", ".kicad_sym", ".kicad_mod", ".kicad_pcb",
    ".kicad_pro", ".kicad_dru",
})
#: What a tool about a whole design can be given.
_DESIGN = frozenset({".kicad_pro", ".kicad_sch", ".kicad_pcb"})


def _validate_path(path: str, *, allowed_extensions: frozenset[str] | None = None) -> str | None:
    """Validate a user-supplied file path for safety.

    Returns an error message string if the path is unsafe, or ``None`` if OK.
    Rejects paths that:
    - Contain ``..`` (directory traversal)
    - Are not absolute after resolution
    - Have a disallowed extension (when *allowed_extensions* is given)
    """
    try:
        resolved = Path(path).resolve()
    except (ValueError, OSError):
        return f"Invalid path: {path}"
    # Reject traversal: if the user-supplied path contains ".." segments,
    # it may be an attempt to escape the intended directory.
    if ".." in Path(path).parts:
        return f"Path traversal not allowed: {path}"
    if allowed_extensions is _DESIGN and resolved.is_dir():
        return None  # the folder of a project
    if allowed_extensions is not None:
        # Check all suffixes (e.g. ".kicad_sch" is a compound suffix)
        name = resolved.name
        if not any(name.endswith(ext) for ext in allowed_extensions):
            return f"Unsupported file extension: {resolved.suffix!r}"
    return None


def _ok(data: Any) -> Dict[str, Any]:
    """Wrap a successful result payload."""
    return {"status": "ok", "data": data}


def _err(message: str) -> Dict[str, Any]:
    """Wrap an error result payload."""
    return {"status": "error", "message": message}


def _pos_dict(pos: Position) -> Dict[str, float]:
    return {"x": pos.x, "y": pos.y, "angle": pos.angle}


# Maximum number of timestamped ``.bak.N`` rotations kept per file.
# Older rotations are pruned by ``_safe_save`` so the project directory
# does not accumulate dozens of backups during a long agent session.
_BAK_RETENTION_COUNT = 5


def _prune_bak_rotations(dest: Path, retention: int = _BAK_RETENTION_COUNT) -> None:
    """Delete the oldest ``<file>.bak.N`` rotations once *retention* is exceeded.

    Args:
        dest:      The original (live) file path; siblings ``<dest>.bak.*`` are
                   considered for pruning.
        retention: Maximum number of timestamped rotations to keep.  Set to 0
                   to delete every rotation (only the canonical ``.bak`` is
                   kept).  Defaults to :data:`_BAK_RETENTION_COUNT`.
    """
    parent = dest.parent
    base = dest.name + ".bak."
    rotations: List[Path] = []
    try:
        for entry in parent.iterdir():
            if entry.name.startswith(base):
                rotations.append(entry)
    except OSError:
        return
    # Newest first by mtime; drop everything past the retention count.
    rotations.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for old in rotations[max(retention, 0):]:
        try:
            old.unlink()
        except OSError as exc:
            logger.debug("Failed to prune backup %s: %s", old, exc)


def _safe_save(obj: Any, path: str | os.PathLike) -> None:
    """Save *obj* to *path* with a ``.bak`` backup and an atomic rename.

    The sequence is:
    1. If *path* already exists, copy it to ``<path>.bak`` (canonical
       latest backup) and to ``<path>.bak.<unix-ms>`` (timestamped
       rotation).  Older rotations beyond :data:`_BAK_RETENTION_COUNT`
       are pruned so the project folder doesn't accumulate dozens of
       backups during a long agent session.
    2. Write the new content to a sibling temporary file in the same directory.
    3. Atomically replace *path* with the temp file via ``os.replace()``.

    Because the write goes to a temp file first, the original is never
    truncated: if the write raises the destination is untouched and the
    ``.bak`` copy is available for manual recovery.

    Args:
        obj:  A ``SymbolLibrary`` or ``Footprint``.
        path: Destination file path.

    Raises:
        Any exception raised by ``obj.save()`` or ``os.replace()`` is re-raised.
    """
    dest = Path(path)
    bak_path = str(dest) + ".bak"
    if dest.exists():
        # Always-current backup (legacy contract — many other tools look
        # for the bare ``.bak`` file).
        shutil.copy2(dest, bak_path)
        # Timestamped rotation so a long edit session keeps a few
        # historical revisions instead of overwriting the only backup.
        try:
            ts = int(time.time() * 1000)
            rot_path = f"{dest}.bak.{ts}"
            shutil.copy2(dest, rot_path)
        except OSError as exc:
            logger.debug("Failed to write backup rotation: %s", exc)
        _prune_bak_rotations(dest)
    else:
        logger.debug("No existing file at %s; skipping backup creation.", dest)
    tmp_fd, tmp_path = tempfile.mkstemp(dir=dest.parent, suffix=".tmp")
    try:
        try:
            os.close(tmp_fd)
        except OSError:
            pass  # fd already closed or invalid; proceed — file still exists
        obj.save(tmp_path)
        check_library(tmp_path, dest)
        os.replace(tmp_path, str(dest))
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

# ===========================================================================
# 2.2  Schematic Tools
# ===========================================================================


def _read_design(path: str) -> Tuple[Design, Circuit, Dict[str, str]]:
    """Return a design with all its sheets, and what to add to the answer about how it was read.

    Raises:
        KiCadError: There is no such design, or it cannot be read.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        raise KiCadError(err)
    design, circuit, note = look_at(path)
    return design, circuit, {"note": note} if note else {}


#: With more parts than this a search leaves out their fields.  On a large design one letter finds nearly every part.
_WHOLE_PARTS = 25


def _part_row(part: Part, whole: bool = False) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "reference": part.reference, "value": part.value, "footprint": part.footprint, "sheet": part.sheet,
    }
    if part.dnp:
        row["dnp"] = True
    if whole:
        row.update(
            lib_id=part.lib_id, description=part.description, datasheet=part.datasheet,
            fields={name: text for name, text in part.fields.items() if text.strip("~")},
        )
    return row


def _part_named(circuit: Circuit, reference: str) -> Part:
    part = circuit.parts.get(reference) or circuit.parts.get(reference.upper())
    if part is None:
        close = difflib.get_close_matches(reference.upper(), circuit.parts, 5, 0.6)
        raise KiCadError(f"There is no part {reference} in this design.{f' Close: {", ".join(close)}.' if close else ''}")
    return part


@_tool
def schematic_open(path: str) -> Dict[str, Any]:
    """Get an overview of a schematic: its sheets, how many parts are on each, and its supplies.

    Args:
        path: Absolute path of the project, its folder, the schematic or any of its sheets, or the board.
    """
    try:
        design, circuit, note = _read_design(path)
        on_sheet = Counter(part.sheet for part in circuit.parts.values())
        root = design.partner().root if design.is_board else design.root
        sheets = list(sheets_of(Design(root, design.project)))
    except (KiCadError, OSError, ValueError) as exc:
        return _err(str(exc))
    title = sheets[0][2].title_block
    return {**_ok({
        "path": str(root),
        "title": title.title if title else "",
        "paper": sheets[0][2].paper,
        "component_count": len(circuit.parts),
        "net_count": len(circuit.nets),
        "supplies": circuit.supplies(),
        "sheets": [{"sheet": name, "file": file.name, "components": on_sheet[name]} for name, file, _ in sheets],
    }), **note}


@_tool
def schematic_search(path: str, query: str = "", sheet: str = "") -> Dict[str, Any]:
    """Find parts anywhere in a schematic, on all its sheets.

    Args:
        path:  Absolute path of the project, its folder, the schematic or any of its sheets, or the board.
        query: Words that a part must have in its reference, value, footprint, description or fields, for example
               ``100nF 0402``.  Without it, every part is listed.
        sheet: Only parts on this sheet, for example ``/Power/``.

    Returns:
        A list of parts with ``reference``, ``value``, ``footprint`` and ``sheet``; when a query finds only a few also
        ``lib_id``, ``description``, ``datasheet`` and ``fields``.
    """
    try:
        _, circuit, note = _read_design(path)
    except KiCadError as exc:
        return _err(str(exc))
    words = query.lower().split()
    found = []
    for part in circuit.parts.values():
        if sheet and part.sheet.strip("/").lower() != sheet.strip("/").lower():
            continue
        text = " ".join((
            part.reference, part.value, part.footprint, part.lib_id, part.description, part.keywords, *part.fields.values(),
        )).lower()
        if all(word in text for word in words):
            found.append(part)
    # A part that is named exactly comes first: R1 before R10.
    found.sort(key=lambda part: part.reference.lower() not in words)
    few = len(found) <= _WHOLE_PARTS
    said = ""
    if words and not few:
        said = f"{len(found)} parts match, so their fields are left out. More words, or a sheet, find fewer."
    elif words and not found and (nets := [net for net in circuit.nets if all(word in net.lower() for word in words)]):
        # Supply symbols are no parts, and a model that looks for a net here takes it for missing.
        said = (
            f"No part has this, but there are nets with it: {listed(nets, 8)}. schematic_get_nets says what is on them. "
            "Supply symbols are not listed as parts."
        )
    if said:
        note = {"note": " ".join(filter(None, (note.get("note"), said)))}
    return {**_ok([_part_row(part, whole=bool(words) and few) for part in found]), **note}


@_tool
def schematic_get_symbol(path: str, reference: str) -> Dict[str, Any]:
    """Get everything about one part of a schematic: its fields, where it is drawn, and its pins with their nets.

    Args:
        path:      Absolute path of the project, its folder, the schematic or any of its sheets, or the board.
        reference: Reference of the part, for example ``U1``.

    Returns:
        The part with ``units``, one for each unit with its sheet and position in millimetres, and ``pins``, each
        with ``number``, ``name``, ``type`` (supply pins are ``power_in``) and ``net`` (empty when not connected).
    """
    try:
        _, circuit, note = _read_design(path)
        part = _part_named(circuit, reference)
    except KiCadError as exc:
        return _err(str(exc))
    return {**_ok({
        **_part_row(part, whole=True),
        "units": [asdict(place) for place in part.places],
        "pins": [{"number": pin.number, "name": pin.name, "type": pin.kind, "net": pin.net} for pin in part.pins],
    }), **note}


@_tool
def schematic_get_nets(path: str, net: str = "") -> Dict[str, Any]:
    """List the nets of a schematic with the pins on them, across all its sheets.

    Args:
        path: Absolute path of the project, its folder, the schematic or any of its sheets, or the board.
        net:  Only nets with this in their name, for example ``SDA``.  Give it whenever you know which net you want.

    Returns:
        Each net name with its pins as ``U1:5``.
    """
    try:
        _, circuit, note = _read_design(path)
    except KiCadError as exc:
        return _err(str(exc))
    return {**_ok({
        name: [f"{pin.part}:{pin.number}" for pin in circuit.nets[name]]
        for name in sorted(circuit.nets) if net.lower() in name.lower()
    }), **note}


@_tool
def schematic_find_pins(path: str, pin_name: str = "", reference: str = "", type: str = "") -> Dict[str, Any]:  # noqa: A002
    """Find pins of a schematic by their name or type, across all its sheets.

    Args:
        path:      Absolute path of the project, its folder, the schematic or any of its sheets, or the board.
        pin_name:  A part of the pin's name, for example ``EN``.
        reference: Only pins of this part, or of all parts whose reference begins with it, for example ``U``.
        type:      Only pins of this type, for example ``power_in``, ``output`` or ``open_collector``.

    Returns:
        A list with ``reference``, ``number``, ``name``, ``type`` and ``net`` of each pin.
    """
    if not (pin_name or reference or type):
        return _err("Give a pin_name, a reference or a type.")
    try:
        _, circuit, note = _read_design(path)
    except KiCadError as exc:
        return _err(str(exc))
    parts = [part for part in circuit.parts.values() if part.reference.lower().startswith(reference.lower())]
    if exact := [part for part in parts if part.reference.lower() == reference.lower()]:
        parts = exact  # U1 is not U10
    return {**_ok([
        {"reference": pin.part, "number": pin.number, "name": pin.name, "type": pin.kind, "net": pin.net}
        for part in parts for pin in part.pins
        if pin_name.lower() in pin.name.lower() and (not type or pin.kind == type.strip().lower().replace(" ", "_"))
    ]), **note}


# ===========================================================================
# 2.3  Symbol Library Tools
# ===========================================================================


@_tool
def symbol_lib_open(path: str) -> Dict[str, Any]:
    """Open a symbol library and list its symbols.

    Args:
        path: Path to a ``.kicad_sym`` file.

    Returns:
        Summary with ``symbol_count`` and a list of symbol names.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sym"})):
        return _err(err)
    try:
        lib = SymbolLibrary.load(path)
    except FileNotFoundError:
        return _err(f"File not found: {path}")
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    names = [s.name for s in lib.symbols]
    return _ok({"path": str(path), "symbol_count": len(names), "symbols": names})


@_tool
def symbol_lib_get_symbol(path: str, name: str) -> Dict[str, Any]:
    """Get the full definition of a symbol in a library.

    Args:
        path: Path to a ``.kicad_sym`` file.
        name: Symbol name.

    Returns:
        Dict with ``name``, ``extends``, ``properties``, and ``pin_count``.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sym"})):
        return _err(err)
    try:
        lib = SymbolLibrary.load_only(path, name)
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    sym = lib.find_by_name(name)
    if sym is None:
        return _err(f"Symbol '{name}' not found in library")

    props = {p.key: p.value for p in sym.properties}
    pins = sym.pins()
    pin_list = [
        {
            "number": p.number,
            "name": p.name,
            "type": p.electrical_type,
            "position": _pos_dict(p.position),
        }
        for p in pins
    ]
    return _ok(
        {
            "name": sym.name,
            "extends": sym.extends,
            "properties": props,
            "pin_count": len(pin_list),
            "pins": pin_list,
        }
    )


@_tool
def symbol_lib_create_symbol(
    path: str, name: str, pins: List[Dict[str, str]], prefix: str = "U", properties: Optional[Dict[str, str]] = None,
    replace: bool = False,
) -> Dict[str, Any]:
    """Draw a new symbol into a library, with a body and all pins in place.

    Say what each pin is, not where it goes: supplies are on top, grounds at
    the bottom, inputs on the left, outputs on the right, in the order of the
    list.  The answer compares it with the pads of its footprint.  When only a
    few pins of a symbol are wrong, use ``symbol_lib_modify_symbol``.

    Args:
        path:       Path of the ``.kicad_sym`` file.  A missing one is made.
        name:       Name of the symbol.
        pins:       ``{"number": "1", "name": "VIN", "type": "power_in"}`` for each row of the pin table.  Several pins of
                    one row are ``"4, 7-9"``.  An inverted name is ``~{RESET}``.  ``type`` is one of input, output,
                    bidirectional, tri_state, passive, free, unspecified, power_in, power_out, open_collector,
                    open_emitter, no_connect.  ``side`` (left, right, top, bottom) only where the usual one is wrong.
        prefix:     Of the reference: ``U`` for a chip, ``J`` for a connector, ``Q`` for a transistor.
        properties: Fields such as ``{"Footprint": "parts:XY", "Datasheet": "...", "Description": "...", "MPN": "..."}``.
        replace:    Draw a symbol of this name anew.  It keeps the fields that are not given.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sym"})):
        return _err(err)
    try:
        lib = SymbolLibrary.load(path)
    except FileNotFoundError:
        lib = SymbolLibrary(version=NEW_LIBRARY_FORMAT, generator="kiassist")
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))
    try:
        made = create_symbol(lib, name, pins, prefix, properties, replace)
        _safe_save(lib, path)
        return _ok({**made, **compare_with_footprint(lib.find_by_name(made["symbol"]), path)})
    except (KiCadError, OSError, ValueError) as exc:
        return _err(str(exc))


@_tool
def symbol_lib_modify_symbol(
    path: str, name: str, pins: Optional[List[Dict[str, Any]]] = None, add_pins: Optional[List[Dict[str, Any]]] = None,
    remove_pins: Optional[List[str]] = None, properties: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Change pins and fields of a symbol, all in one call.  What is not named stays as it is drawn.

    Args:
        path:        Path of the ``.kicad_sym`` file.
        name:        Name of the symbol, or ``*`` to set properties on every symbol of the library.
        pins:        Pins to change, each with its number, or several as ``"4, 7-9"``, and what is new:
                     ``{"number": "4", "type": "output"}``.  It can have name, type, style (line, inverted, clock, ...),
                     new_number, x, y, angle and length.
        add_pins:    ``{"number": "9", "name": "INT", "type": "output", "side": "right"}``.  It goes to the next free
                     place on its side, and the body grows when there is none.  ``unit`` says which one of several.
        remove_pins: Numbers of pins to remove.
        properties:  Fields to set, such as ``{"Footprint": "parts:XY"}``.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sym"})):
        return _err(err)
    try:
        lib = SymbolLibrary.load(path)
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))
    try:
        if name == "*" and not (pins or add_pins or remove_pins):
            made = every_symbol(lib, properties or {})
        else:
            made = change_symbol(lib, name, pins or (), add_pins or (), remove_pins or (), properties)
            made.update(compare_with_footprint(lib.find_by_name(name), path))
        _safe_save(lib, path)
    except (KiCadError, OSError, ValueError) as exc:
        return _err(str(exc))
    return _ok(made)


@_tool
def symbol_lib_delete_symbol(path: str, name: str) -> Dict[str, Any]:
    """Remove a symbol from a library.

    Args:
        path: Path to a ``.kicad_sym`` file (modified in-place).
        name: Name of the symbol to remove.

    Returns:
        ``{"deleted": true}`` on success.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sym"})):
        return _err(err)
    try:
        lib = SymbolLibrary.load(path)
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    removed = lib.remove_symbol(name)
    if not removed:
        return _err(f"Symbol '{name}' not found")

    try:
        _safe_save(lib, path)
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to save library: {exc}")

    return _ok({"deleted": True})


@_tool
def symbol_lib_list_libraries(
    project_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Discover all available symbol libraries.

    Args:
        project_dir: Optional project directory to include project-local
                     libraries in addition to global ones.

    Returns:
        List of dicts with ``nickname`` and ``path`` for each library.
    """
    try:
        disc = LibraryDiscovery(project_dir)
        entries = disc.list_symbol_libraries()
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    libs = [{"nickname": e.nickname, "path": str(e.uri)} for e in entries]
    return _ok(libs)


# ===========================================================================
# 2.4  Footprint Tools
# ===========================================================================


@_tool
def footprint_get_details(path: str) -> Dict[str, Any]:
    """Get the full definition of a footprint.

    Args:
        path: Path to a ``.kicad_mod`` file, or ``library:name`` as a symbol has it.

    Returns:
        Its ``pads``, how far they reach, the ``body`` and the ``courtyard`` in mm from the middle, and ``problems``.
    """
    library, _, name = path.partition(":")
    if len(library) > 1 and name and not re.search(r"[/\\]", path):
        folder = LibraryDiscovery().resolve_footprint_library(library)
        if folder is None:
            return _err(f"There is no footprint library {library}. library_search with kind footprint finds footprints.")
        path = str(folder / f"{name}.kicad_mod")
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_mod"})):
        return _err(err)
    if not Path(path).is_file():
        return _err(f"There is no footprint {Path(path).stem} in {Path(path).parent}. library_search with kind footprint finds footprints.")
    try:
        fp = Footprint.load(path)
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    pads = []
    for pad in fp.pads:
        pads.append(
            {
                "number": pad.number,
                "type": pad.type,
                "shape": pad.shape,
                "position": _pos_dict(pad.position),
                "size": {"w": pad.size[0], "h": pad.size[1]},
                "layers": pad.layers,
                "drill": pad.drill,
                "net_name": pad.net,
            }
        )
    return _ok(
        {
            "name": fp.name,
            "description": fp.description,
            "tags": fp.tags,
            "layer": fp.layer,
            "pad_count": len(pads),
            "pads": pads,
            **{key: value for key, value in described(fp).items() if key != "pad_count"},
        }
    )


@_tool
def footprint_create(
    path: str, name: str, pads: List[Dict[str, Any]], body: Optional[List[float]] = None, description: str = "",
    tags: str = "", courtyard: float = 0.25, replace: bool = False,
) -> Dict[str, Any]:
    """Make a footprint from its rows of pads.  Outline, silkscreen, mark at pin 1 and courtyard are drawn around them.

    All lengths are mm from the middle of the part, seen from above, and y points down.

    Args:
        path:        Path of the new ``.kicad_mod`` file, in the folder of a ``.pretty`` library.  A missing one is made.
        name:        Name of the footprint, the same as the file.
        pads:        One entry for each row, or for a single pad: ``numbers`` (``"1-5"``, ``"10-6"``, ``"A1-A8"`` or
                     ``"11"``), ``x`` and ``y`` of the middle of its first pad, ``pitch_x`` or ``pitch_y`` to the next one
                     (negative for up or left), ``width`` in x and ``height`` in y.  Two rows of an 8-pin chip:
                     ``[{"numbers": "1-4", "x": -2.7, "y": -1.905, "pitch_y": 1.27, "width": 1.5, "height": 0.6},
                     {"numbers": "5-8", "x": 2.7, "y": 1.905, "pitch_y": -1.27, "width": 1.5, "height": 0.6}]``.
                     With ``drill`` it is a through-hole pad.  ``shape`` (roundrect, rect, circle, oval), ``type``
                     (np_thru_hole for a hole without copper) and ``layers`` only when the usual ones are wrong.
        body:        ``[width, height]`` of the package, or ``[left, top, right, bottom]`` when it is not in the middle.
        description: What it is, and which page of which datasheet the sizes are from.
        tags:        Words to find it by.
        courtyard:   Free room around pads and body.  Connectors get 0.5.
        replace:     Make a footprint that is there anew.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_mod"})):
        return _err(err)
    if Path(path).exists() and not replace:
        return _err(f"{Path(path).name} is there already. Change it with footprint_modify, or set replace to make it anew.")
    try:
        fp, made = create_footprint(name, pads, body, courtyard, description, tags)
        folder = Path(path).parent
        if folder.suffix == ".pretty" and folder.parent.is_dir():
            folder.mkdir(exist_ok=True)  # a new library
        _safe_save(fp, path)
    except (KiCadError, OSError, ValueError) as exc:
        return _err(str(exc))
    return _ok({"footprint": fp.name, **made})


@_tool
def footprint_modify(
    path: str, pads: Optional[List[Dict[str, Any]]] = None, add_pads: Optional[List[Dict[str, Any]]] = None,
    remove_pads: Optional[List[str]] = None, body: Optional[List[float]] = None, description: Optional[str] = None,
    tags: Optional[str] = None,
) -> Dict[str, Any]:
    """Change a footprint, all pads in one call.  Its courtyard follows, and the silkscreen is taken off the pads.

    Args:
        path:        Path of the ``.kicad_mod`` file.
        pads:        Pads to change: ``numbers`` (``"1-10"``, ``"1, 3"`` or ``"all"``) and what is new.  ``outside`` makes
                     each that much longer on the end away from the middle, ``inside`` on the other end; both can be
                     negative.  Also x, y, move_x, move_y, width, height, shape, drill, layers, and new_numbers with as
                     many numbers.
        add_pads:    Rows of pads as for ``footprint_create``.
        remove_pads: Numbers of pads to remove.
        body:        ``[width, height]`` of the package, to draw outline, silkscreen, mark at pin 1 and courtyard anew.
        description: New description.
        tags:        New tags.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_mod"})):
        return _err(err)
    try:
        fp = Footprint.load(path)
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))
    try:
        made = change_footprint(fp, pads or (), add_pads or (), remove_pads or (), body, description, tags)
        _safe_save(fp, path)
    except (KiCadError, OSError, ValueError) as exc:
        return _err(str(exc))
    return _ok(made)


@_tool
def footprint_list_libraries(
    project_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Discover all available footprint libraries.

    Args:
        project_dir: Optional project directory to include project-local
                     libraries.

    Returns:
        List of dicts with ``nickname`` and ``path`` for each library.
    """
    try:
        disc = LibraryDiscovery(project_dir)
        entries = disc.list_footprint_libraries()
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    libs = [{"nickname": e.nickname, "path": str(e.uri)} for e in entries]
    return _ok(libs)


# ===========================================================================
# 2.5  KiCad: status, edits
# ===========================================================================


@_tool
def kicad_status() -> Dict[str, Any]:
    """Say which KiCad is installed and which designs are open in it.

    Every open design is listed with its file, whether it has changes that are
    not saved, and the sheet the user is looking at.
    """
    try:
        return _ok(kicad_editor.status())
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def kicad_draft(path: str, changes: List[Dict[str, Any]], nets: Optional[List[str]] = None) -> Dict[str, Any]:
    """Work out changes to a schematic or board on a copy, and check them.

    This is the only way to edit a design.  Nothing in the design changes until
    ``kicad_place`` is called with the ``draft_id`` that is returned.  Put
    everything that belongs together into one draft: it becomes one undo step.
    The result says which pins changed their net, which ERC or DRC issues are
    new (``usual_issues`` counts warnings of a kind that this design is full of anyway), in ``design_issues`` what KiAssist's own rules find that was not there before (an LED
    without a resistor, a bus without pull-ups), in ``hard_to_read`` which texts and parts lie on
    top of each other, and in ``warnings`` what the user should know.
    If something is not as intended, make a corrected draft.

    Pins are written ``"U1.5"`` or ``"U1.SDA"``.  Lengths are in millimetres and
    y points down.  Leave out what is optional (in brackets) to get KiCad's
    usual choice.

    Schematic actions (each change is an object with ``action`` and these keys):

    * add_symbol: lib_id, near or x and y, [name, value, footprint, fields, rotation, mirror, unit, reference, dnp, sheet].
      ``near`` is the reference of a part, or of one of its units (``"U1B"``); a free place beside it is used.
      ``name`` is a name of your own for the part in later changes, because its reference is only known afterwards.
    * add_block: parts, connections, [near or x and y, sheet].  Draws parts that belong together, such as a regulator
      with its capacitors, and connects them.  Use it instead of add_symbol for more than one part.
      ``parts``: objects with name, lib_id, [value, footprint, fields, unit, reference, dnp].
      ``connections``: objects with pins (``"name.PIN"``, or ``"U1.5"`` for a part that is there), [net].  With net
      they get its power symbol or label; without, the pins are only wired together, on the net of a part that is there.
      Places, rotations and wires are chosen for you.  x and y are the upper left corner; without room there it goes
      to the closest free place.
    * add_ready: block, [parameters, ports, near or x and y, sheet].  A usual circuit from ``block_list``, such as a
      regulator, USB-C, a crystal or a divider, with its values worked out.  ``parameters`` by name, ``ports`` are the nets
      it gets, by port: ``{"VIN": "+5V"}``.  ``about`` in the result says what was assumed.
    * edit_symbol: reference, or references for the same change to many parts, [value, footprint, fields, dnp, new_reference]
    * renumber: [references, prefix (``"R"``), sheet, start, by].  Gives parts new numbers, all of them without a choice.
      ``by``: rows (from left to right, row by row), columns, number (keeps the order, closes gaps), or missing (only
      parts without a number, ``"R?"``, or with that of another part).  Numbers of other parts are left out.  The board
      gets them with update_from_schematic.
    * replace_symbol: reference, lib_id, [value, footprint, fields, pins].  Another part in its place, with the same
      reference and connections.  Pins are matched by name; ``pins`` says it where that is not clear: ``{"old": "new"}``.
    * move_symbol: reference, [x, y, rotation, mirror, unit].  Its connections stay.
    * move_to_sheet: references, sheet.  Moves parts to another sheet with their connections; labels and sheet pins are made.
    * connect: pins, [net].  With net, each pin gets that net's power symbol or label. Without, the pins are wired
      together, or named where no simple wire fits.  It adds to what is there: a pin that is on a net joins the two.
      net can be any name that the tools give, also one of KiCad's own such as ``Net-(U1-FB)``.
    * disconnect: pins.  Takes them off their nets, and only them.  To move a pin to another net, use connect after it;
      one that stays free needs add_no_connect, or ERC reports it.
    * rename_net: net, to.  Changes all of its labels or power symbols.
    * add_no_connect: pins.  ``"U1"`` stands for all pins of U1 that lead nowhere, without inputs and supplies.
    * add_wire: points (each [x, y] or a pin), [sheet]
    * add_label: text, pin or x and y, [kind (local, global, hierarchical), shape, direction, sheet]
    * add_text: text, [near or x and y, size, sheet].  A note on the sheet, with line breaks where you want them.  A
      free place without x and y, which are its upper left corner.
    * add_sheet: name, [file, near or x and y, width, height, sheet].  An empty sheet, with a file of its own.  Later
      changes put parts on it with ``"sheet": "/NAME/"``.  Supplies reach it by themselves, other nets need a
      hierarchical label on it and a pin.
    * add_sheet_pins: sheet, [names, side (left, right)].  Pins for its hierarchical labels, all of them without names.
      Connect one as ``"NAME.LABEL"``, with a net.
    * remove: references and/or ids (of wires, labels and so on).  With a part goes what only it was wired to: wires,
      labels, power symbols.
    * set_title_block: title, revision, date, company, comments (a list), any of them, [sheet].  Without sheet the title
      and comments go onto the first sheet, the rest onto every one.  The board has a title block of its own.

    Board actions:

    * update_from_schematic: [delete_extra, keep_footprints].  Brings in new parts and nets; parts that are there keep
      their places, but get the footprints that the schematic names, unless keep_footprints is true.
      Has to be the first change of a draft; the others can place the new parts by their references.
    * move_footprint: reference, near or x and y, [rotation, side (front, back)].  ``near`` is a pad (``"U3.7"``), a part
      or a point ``"x,y"``: it goes to the closest free place, turned so that its pad on the net of that pad is closest.
      Parts placed one after the other in a draft keep clear of each other.  Tracks do not follow.
      Or references, dx and dy: moves parts together, with the tracks and vias that lead only to them.
    * arrange: [references, edges, spacing, fixed].  Finds places for many parts at once: short connections with few crossings,
      connectors at the edge, each supply capacitor at the pin of its chip, and room between them.  Without references
      it takes the parts that are not placed yet; ``"all"`` for every one.  ``edges`` where it matters:
      ``{"J1": "left", "J2": "any", "J3": "inside"}``.  ``spacing`` in mm, else what there is room for.  It needs an
      outline, also one from the same draft.  What a user wants at a certain place goes into a move_footprint before it.
      Parts in ``fixed`` and locked ones stay.
    * lock: references, [locked (false to unlock)].  Unlock only what the user wants moved.
    * place_references: [references].  Moves the printed references off pads and other texts, of all parts without
      references.  ``arrange`` does it for the parts that it places.
    * add_track: points (each [x, y] or a pad), [layer, net, width]
    * set_track_width: width, nets or ids.  For tracks that are there.
    * add_via: net, x, y, [diameter, drill]
    * stitch_vias: net, [spacing, x, y, width, height, diameter, drill].  Vias on a grid that join the copper areas of a
      net on several layers, only where they fit.  The areas come first, with add_zone.
    * add_text: text, [near or x and y, side, layer, size, rotation].  Print on the silkscreen, at a free place without
      x and y, which are its middle.
    * set_title_block: any of title, revision, date, company, comments (a list)
    * set_copper_layers: count.  Planes for them: add_zone with layers such as ``["In1.Cu"]``.
    * add_footprint: lib_id, near or x and y, [rotation, side, reference].  For things like test points; parts come from the schematic.
    * add_outline: width, height, [x, y] or points; [corner_radius, replace]
    * fit_enclosure: width, height, [corner_radius, x, y, cutouts, screws, keepouts, replace].  An outline for an
      enclosure.  x and y are the middle of the board, the rest is measured from it.  ``cutouts``: objects with x, y,
      and diameter or width and height.  ``screws``: x, y, screw, [head].  ``keepouts``: x, y, diameter or width and
      height, [side (front, back, both), what].
    * add_mounting_holes: [screw (M2 to M5) or diameter, positions, inset].  One in each corner without positions.
    * add_zone: net, [layers, points, clearance, min_width, solid, priority].  The whole board without points, below the
      areas inside of it.  Layers where the net has such an area already are left out.
    * add_keepout: points, or x, y, width and height; [layers, no (tracks, vias, copper, pads, footprints), name]
    * repeat_layout: source (a sheet, e.g. ``"/Ch1/"``), [targets, dx, dy].  Other copies of that sheet get its layout.
    * route: [nets].  Draws the tracks that are missing with a separate router, everything without nets.  Tracks that
      are there stay.  Place the parts, the outline and set the net classes first.  Takes from seconds to 15 minutes.
    * set_net_class: name, [nets (or patterns like ``"/USB_*"``), clearance, track_width, via_diameter, via_drill,
      diff_pair_width, diff_pair_gap]
    * set_minimums: [board_maker (jlcpcb), clearance, track_width, via_diameter, hole, ring, edge_clearance,
      hole_clearance, hole_to_hole].  The smallest sizes that DRC allows.
    * set_rule: name, limits, [condition, layer, severity].  A custom rule for DRC, for example with limits
      ``{"clearance": 6}`` and condition ``"A.NetClass == 'Mains' && B.NetClass != 'Mains'"``.
    * remove_net_class, remove_rule: name
    * remove: references, ids and/or tracks_of (nets that lose all their tracks and vias)

    Example: a bypass capacitor next to U3::

        [{"action": "add_symbol", "lib_id": "Device:C", "name": "cap", "near": "U3", "value": "100nF",
          "footprint": "Capacitor_SMD:C_0402_1005Metric"},
         {"action": "connect", "pins": ["cap.1"], "net": "+3V3"},
         {"action": "connect", "pins": ["cap.2"], "net": "GND"}]

    Example: a series resistor between U2.5 and the net it is on, CLK::

        [{"action": "disconnect", "pins": ["U2.5"]},
         {"action": "add_symbol", "lib_id": "Device:R", "name": "r", "near": "U2", "value": "33"},
         {"action": "connect", "pins": ["r.1", "U2.5"]},
         {"action": "connect", "pins": ["r.2"], "net": "CLK"}]

    Example: an LED with its resistor on a net LED1::

        [{"action": "add_block",
          "parts": [{"name": "r", "lib_id": "Device:R", "value": "1k"}, {"name": "d", "lib_id": "Device:LED"}],
          "connections": [{"net": "LED1", "pins": ["r.1"]}, {"pins": ["r.2", "d.A"]}, {"net": "GND", "pins": ["d.K"]}]}]

    Args:
        path:    Absolute path of the project, the schematic or one of its sheets, or the board.
        changes: The changes, made in this order.
        nets:    The nets whose connections you mean to change, for example ``["+3V3", "GND"]``, or ``[]`` for none.
                 The draft fails when it would join or leave any other net, so always give it for a schematic.
                 Those of ``add_ready`` are known.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        return _err(err)
    try:
        ready = blocks.with_ready(changes, find_design(path).folder)
        # Without nets the draft may touch any, but when there is nothing but ready circuits they are all known.
        if ready.nets and (nets is not None or all(change["action"] == blocks.READY for change in changes)):
            nets = [*([nets] if isinstance(nets, str) else nets or ()), *ready.nets]
        try:
            return _ok(drafts.make(path, ready.changes, nets, ready.about).to_dict())
        except EditError as exc:
            # A ready circuit can be several changes.  The numbers are those of the changes that were given.
            return _err(re.sub(r"^Change (\d+)", lambda found: f"Change {ready.numbers[int(found[1]) - 1]}", str(exc)))
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def block_list(name: str = "", project_path: str = "", whole: bool = False) -> Dict[str, Any]:
    """List circuits that ``kicad_draft`` can draw with ``add_ready``, with their values worked out.

    Regulators, USB-C, crystal, decoupling, dividers, filters, pull-ups, LED, reset, ESD and reverse polarity
    protection, and those the user kept.  Look here before you draw such a circuit part by part.

    Args:
        name:         Only this block, or those with this word in their name, with the limits and choices of its parameters.
        project_path: Absolute path of the project, for blocks of its own.
        whole:        Return the block as it is written, as an example for ``block_save``.
    """
    folder = Path(project_path) if project_path else None
    if folder and folder.is_file():
        folder = folder.parent
    try:
        if name:
            if whole:
                return _ok(blocks.written(name, folder))
            # A name that is not quite right can fit several.  All of them are quicker than asking again.
            found = [blocks.get(one, folder).to_dict() for one in blocks.meant(name, folder)[:3]]
            return _ok(found if len(found) > 1 else blocks.get(name, folder).to_dict())
        return _ok([block.summary() for block in blocks.list_blocks(folder)])
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def block_save(block: Dict[str, Any], project_path: str = "", overwrite: bool = False) -> Dict[str, Any]:
    """Keep a circuit as a block, so that it can be drafted again with other values.

    Read a similar one with ``block_list`` and ``whole`` first and follow its
    form.  The block is worked out once with its defaults, and refused if that
    fails.  Give its sources, and draft it once to see that it is right.

    Args:
        block:        The block: name, title, description, parameters, ports, calculation, changes, notes, sources.
        project_path: Absolute path of the project, to keep it there.  Without, it is there for all projects.
        overwrite:    Replace a block of the same name.
    """
    folder = Path(project_path) if project_path else None
    if folder and folder.is_file():
        folder = folder.parent
    try:
        return _ok({"file": str(blocks.save_block(block, folder, overwrite=overwrite))})
    except (KiCadError, OSError) as exc:
        return _err(str(exc))


@_tool
def kicad_place(draft_id: str) -> Dict[str, Any]:
    """Put a draft into the design.

    When the design is open in KiCad, it changes there as one undo step and the
    user decides when to save.  Otherwise its files are changed.  The user sees
    the draft and has to agree first.

    Args:
        draft_id: From ``kicad_draft``.
    """
    try:
        return _ok(drafts.place(draft_id))
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def kicad_undo(draft_id: str) -> Dict[str, Any]:
    """Take back a draft that was placed.

    Args:
        draft_id: The one given to ``kicad_place``.
    """
    try:
        return _ok(drafts.undo(draft_id))
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def kicad_show(
    path: str, references: Optional[List[str]] = None, ids: Optional[List[str]] = None, nets: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Select parts or nets in the open KiCad and move the view to them.

    Args:
        path:       Absolute path of the schematic or board.
        references: Parts to show, for example ``["R5", "U1"]``.
        ids:        Other items to show, for example from an ERC issue.
        nets:       Nets to show, for example ``["+3V3"]``.
    """
    try:
        return _ok(kicad_editor.show(path, references or (), ids or (), nets or ()))
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def kicad_picture(
    path: str = "", draft_id: str = "", references: Optional[List[str]] = None, sheet: str = "", side: str = "",
) -> Dict[str, Any]:
    """Look at a schematic sheet, a board or a draft as a picture.

    For what a list of parts and nets does not tell: how a sheet is arranged,
    texts on top of each other, where parts are on the board.  Values and
    connections are read better with the other tools.

    Args:
        path:       Absolute path of the project, schematic, sheet or board.
        draft_id:   A draft instead, with what it adds framed in green, changes in blue and removes in red.
        references: Only the surroundings of these parts.
        sheet:      The sheet, for example ``/Power/``. The first one by default.
        side:       ``front`` or ``back`` of a board.
    """
    try:
        if draft_id:
            drawn = drafts.get(draft_id).pictures
            if not drawn:
                return _err("There is no picture of this draft.")
            shows, pictures = ", ".join(one.title for one in drawn), [one.for_model() for one in drawn]
        elif err := _validate_path(path, allowed_extensions=_DESIGN):
            return _err(err)
        else:
            shows, png = design_picture(path, references or (), sheet, side)
            pictures = [png]
    except (KiCadError, OSError, ValueError) as exc:
        return _err(str(exc))
    return _ok({"shows": shows, "images": [data_url(png) for png in pictures]})


@_tool
def kicad_get_project_info(project_path: str) -> Dict[str, Any]:
    """Get information about an open KiCad project.

    Args:
        project_path: Path to the ``.kicad_pro`` project file.

    Returns:
        Dict with ``schematics``, ``pcb``, ``libraries``, and ``is_open``.
    """
    if err := _validate_path(project_path, allowed_extensions=frozenset({".kicad_pro"})):
        return _err(err)
    project_path_obj = Path(project_path)
    if not project_path_obj.exists():
        return _err(f"Project path not found: {project_path}")

    project_dir = project_path_obj.parent
    schematics = [str(p) for p in project_dir.rglob("*.kicad_sch")]
    pcb_files = [str(p) for p in project_dir.rglob("*.kicad_pcb")]

    folder = project_dir.resolve()
    is_open = any(editor.project_dir and Path(editor.project_dir).resolve() == folder for editor in running_editors())

    return _ok(
        {
            "project_path": str(project_path),
            "schematics": schematics,
            "pcb": pcb_files,
            "is_open": is_open,
        }
    )


# ---------------------------------------------------------------------------
# Validation tools (ERC, DRC, structural lint) — see :mod:`validation`.
# ---------------------------------------------------------------------------


def _file_of(path: str, suffix: str) -> Path:
    """Return the root schematic or the board of the design at *path*, whichever of its files is named.

    Raises:
        KiCadError: There is none.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        raise KiCadError(err)
    try:
        design = find_design(path)
        return (design if design.root.suffix == suffix else design.partner()).root
    except KiCadError:
        if Path(path).suffix == suffix and Path(path).is_file():
            return Path(path)
        raise


@_tool
def schematic_lint(path: str) -> Dict[str, Any]:
    """Look for slips on every sheet of a schematic without KiCad.

    Finds references that are used twice or not given yet, and missing values
    and footprints.  ``schematic_run_erc`` finds more; use this one only when
    KiCad is not installed.

    Args:
        path: Absolute path of the project, its folder, the schematic or any of its sheets.
    """
    from .validation import ValidationReport, schematic_lint as _lint

    try:
        root = _file_of(path, ".kicad_sch")
        report = ValidationReport(tool="schematic_lint")
        seen = set()
        for name, file, _ in sheets_of(Design(root)):
            if file in seen:
                continue  # a sheet that is used more than once
            seen.add(file)
            for issue in _lint(file).issues:
                place = issue.location or ""
                report.add(issue.severity, issue.code, issue.message, place if name == "/" else f"sheet {name} {place}".strip())
    except (KiCadError, OSError, ValueError) as exc:
        return _err(f"schematic_lint failed: {exc}")
    return _ok(report.to_dict())


@_tool
def schematic_run_erc(path: str, only: str = "") -> Dict[str, Any]:
    """Run KiCad's electrical rules check on a schematic with all its sheets.

    The findings come by kind, each with what it mostly comes from.  Of a kind
    with many, some are shown.  ``available`` is false when KiCad is not installed.

    Args:
        path: Absolute path of the project, its folder, the schematic or any of its sheets.
        only: Show all findings of one kind, such as ``pin_to_pin``, or about one part, such as ``U3``.
    """
    from .validation import run_sch_erc

    try:
        return _ok(run_sch_erc(current_file(_file_of(path, ".kicad_sch"))).to_dict(only))
    except Exception as exc:  # noqa: BLE001
        return _err(f"schematic_run_erc failed: {exc}")


@_tool
def pcb_run_drc(path: str, only: str = "") -> Dict[str, Any]:
    """Run KiCad's DRC on a board and compare it with its schematic.

    Reports rule violations, connections still to be routed, and where the
    board differs from the schematic next to it: missing or extra parts, wrong
    footprints, nets that do not agree.  The findings come by kind, each with
    what it mostly comes from.  Of a kind with many, some are shown.
    ``available`` is false when KiCad is not installed.

    Args:
        path: Absolute path of the board, its project or the project folder.
        only: Show all findings of one kind, such as ``clearance``, or about one part, such as ``U3``.
    """
    from .validation import run_pcb_drc

    try:
        return _ok(run_pcb_drc(current_board(_file_of(path, ".kicad_pcb"))).to_dict(only))
    except Exception as exc:  # noqa: BLE001
        return _err(f"pcb_run_drc failed: {exc}")


# ===========================================================================
# 2.6  Reading boards
# ===========================================================================


def _load_board(path: str, fills: bool = False) -> PCBBoard | Dict[str, Any]:
    """Return the board at *path*, or the error to answer with."""
    try:
        return read_board(current_file(_file_of(path, ".kicad_pcb")), fills)
    except KiCadError as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to read the board: {exc}")


def _footprint_dict(footprint: PCBFootprint) -> Dict[str, Any]:
    return {
        "reference": footprint.reference,
        "value": footprint.value,
        "name": footprint.name,
        "layer": footprint.layer,
        "position": _pos_dict(footprint.position),
    }


def _sized_footprint(footprint: PCBFootprint) -> Dict[str, Any]:
    width, height = footprint.size()
    return {**_footprint_dict(footprint), "size": {"width": width, "height": height}}


#: Together less than what the model gets of one answer.
_BOARD_PARTS_CHARS = 8_500
_BOARD_NETS_CHARS = 4_000


@_tool
def pcb_open(path: str) -> Dict[str, Any]:
    """Read a board and return a summary with its size, nets, and where its parts are.

    Args:
        path: Path to a ``.kicad_pcb`` file.

    Returns:
        Dict with ``version``, ``net_count``, ``footprint_count``, ``track_count``, ``via_count``, ``layers`` (copper),
        ``outline`` (the box around it), ``nets`` and ``footprints``, in mm.  On a large board these are the supplies
        and the ICs and connectors; ``not_shown`` counts the rest.
    """
    board = _load_board(path)
    if isinstance(board, dict):
        return board
    circuit = circuit_of_board(board)
    footprints, other_parts = board_parts(board, circuit, _BOARD_PARTS_CHARS)
    nets, other_nets = board_nets(board, circuit, _BOARD_NETS_CHARS)
    xs, ys = [point.x for point in board.edge], [point.y for point in board.edge]
    return _ok({
        "path": str(path),
        "version": board.version,
        "net_count": len(board.nets),
        "footprint_count": len(board.footprints),
        "track_count": len(board.tracks),
        "via_count": len(board.vias),
        "layers": board.layers,
        **({"outline": {
            "x": round(min(xs), 2), "y": round(min(ys), 2), "width": round(max(xs) - min(xs), 2),
            "height": round(max(ys) - min(ys), 2),
        }} if xs else {}),
        **({"not_shown": left} if (left := [text for text in (other_parts, other_nets) if text]) else {}),
        "nets": nets,
        "footprints": footprints,
    })


@_tool
def pcb_get_layer_stackup(path: str) -> Dict[str, Any]:
    """Read what a board is made of from front to back: thickness, epsilon_r, and the nets with copper areas on each layer.

    Args:
        path: Path to a ``.kicad_pcb`` file.

    Returns:
        Dict with ``layers`` and ``between_copper``: how far each copper layer is from the next, which is the ``height``
        for ``calculate`` impedance.
    """
    board = _load_board(path, fills=True)
    return board if isinstance(board, dict) else _ok(stackup_of(board))


@_tool
def pcb_list_nets(path: str) -> Dict[str, Any]:
    """List the names of all nets on a board.

    Args:
        path: Path to a ``.kicad_pcb`` file.
    """
    board = _load_board(path)
    return board if isinstance(board, dict) else _ok(board.nets)


@_tool
def pcb_list_footprints(path: str, query: str = "") -> Dict[str, Any]:
    """List the parts on a board with their value, footprint, side, position, and size before they are turned.

    For what is close to a part or a pin use ``pcb_nearby``.

    Args:
        path:  Path to a ``.kicad_pcb`` file.
        query: Words that a part must have in its reference, value, footprint or layer, for example ``100nF 0402`` or
               ``B.Cu``.  Without it, every part is listed.
    """
    board = _load_board(path)
    if isinstance(board, dict):
        return board
    words = query.lower().split()
    found = [
        fp for fp in board.footprints
        if all(word in f"{fp.reference} {fp.value} {fp.name} {fp.layer}".lower() for word in words)
    ]
    found.sort(key=lambda fp: fp.reference.lower() not in words)
    return _ok([_sized_footprint(fp) for fp in found])


@_tool
def pcb_get_footprint(path: str, reference: str) -> Dict[str, Any]:
    """Get one part on a board with its pads.

    Args:
        path:      Path to a ``.kicad_pcb`` file.
        reference: Reference designator (e.g. ``"R1"``).

    Returns:
        The part with its size before it is turned, and ``pads``: number, type, shape, position on the board, size and
        net.
    """
    board = _load_board(path)
    if isinstance(board, dict):
        return board
    footprint = board.get_footprint(reference)
    if footprint is None:
        return _err(f"Footprint '{reference}' not found")
    return _ok({
        **_sized_footprint(footprint),
        "pad_count": len(footprint.pads),
        "pads": [
            {
                "number": pad.number, "type": pad.type, "shape": pad.shape, "position": _pos_dict(pad.position),
                "size": {"width": pad.width, "height": pad.height}, "net": pad.net,
            }
            for pad in footprint.pads
        ],
    })


@_tool
def pcb_nearby(path: str, place: str, radius: float = 5.0) -> Dict[str, Any]:
    """Find what is close to a part, a pin or a point on a board, with real distances.

    Use it instead of working out distances from positions.

    Args:
        path:   Path to a ``.kicad_pcb`` file.
        place:  A part (``"U3"``), a pad (``"U3.7"``) or a point in mm (``"120.5,83"``).
        radius: How far to look, in mm.

    Returns:
        ``parts``, the closest first: ``gap_mm`` from edge to edge (0 when they overlap or are on both sides of the
        board), ``centre_mm`` from middle to middle, ``connected`` with the distance between pads on the same net. For
        a pad also ``same_net``: the closest pads on its net, however far.
    """
    board = _load_board(path)
    if isinstance(board, dict):
        return board
    try:
        return _ok(nearby(board, place, radius))
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def pcb_check_decoupling(path: str, references: Optional[List[str]] = None, limit_mm: float = 3.0) -> Dict[str, Any]:
    """Say for every supply pin of the ICs on a board which capacitor to ground is the closest, and how far it is.

    One call checks the whole board.  Use it instead of asking ``pcb_nearby`` for one pin after the other.

    Args:
        path:       Path to a ``.kicad_pcb`` file.
        references: Only these parts, with all of their pins.  Without, all ICs.
        limit_mm:   What counts as close, from pad to pad.

    Returns:
        ``too_far``, the worst first, ``no_capacitor_to_ground`` with nets that have none, and ``close``.
    """
    board = _load_board(path)
    if isinstance(board, dict):
        return board
    try:
        return _ok(supply_pin_capacitors(board, references or (), limit_mm))
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def pcb_free_space(
    path: str, near: str, part: str = "", width: float = 0, height: float = 0, side: Literal["", "front", "back"] = "",
) -> Dict[str, Any]:
    """Find where a part fits on a board, as close as possible to another part, a pin or a point.

    It keeps clear of the courtyards, keepouts, through holes and the edge. The ``x``, ``y`` and ``rotation`` that it
    returns are what move_footprint and add_footprint in ``kicad_draft`` take. To just place a part at the closest
    place, give them ``near`` instead: it does the same.

    Args:
        path:   Path to a ``.kicad_pcb`` file.
        near:   A part (``"U3"``), a pad (``"U3.7"``) or a point in mm (``"120.5,83"``). With a pad the part is turned so
                that its own pad on that net is closest.
        part:   What to place: a part of the board (``"C12"``) or a footprint (``"Capacitor_SMD:C_0402_1005Metric"``).
        width:  Without a part, the size of the box in mm.
        height: See width.
        side:   ``front`` or ``back``; empty for the side of what it is near to.

    Returns:
        ``places`` with ``mm``, the distance. ``on_top_of`` names the nets of tracks and vias that are there now.
    """
    board = _load_board(path)
    if isinstance(board, dict):
        return board
    try:
        folder = Path(_file_of(path, ".kicad_pcb")).parent
        return _ok(free_space(board, near, part, width, height, side, folder))
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def pcb_list_tracks(path: str, net: str = "") -> Dict[str, Any]:
    """Say how long and how wide the tracks of the nets of a board are on each layer, and list those of one net.

    Args:
        path: Path to a ``.kicad_pcb`` file.
        net:  Name of a net, or a pattern such as ``"/USB_*"`` to compare several.

    Returns:
        ``nets``, the longest first: ``length_mm`` of all tracks together, ``vias``, and by layer the number of tracks,
        their length and widths in mm.  For a pair such as D+ and D- also ``pairs`` with the gap that the two really
        have.  For a single net also ``tracks`` with start, end, layer, width and ``id``.
    """
    board = _load_board(path)
    if isinstance(board, dict):
        return board
    try:
        return _ok(tracks_of(board, net))
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def pcb_list_vias(path: str, net: str = "") -> Dict[str, Any]:
    """Count the vias of a board by size and net, and list those of a net.

    Args:
        path: Path to a ``.kicad_pcb`` file.
        net:  Name of a net, or a pattern such as ``"/USB_*"``.

    Returns:
        ``count``, ``sizes`` (``size``, ``drill`` in mm, ``layers``, ``count``) and ``nets`` with the number for each.
        With net, or when there are few, also ``vias`` with ``x``, ``y``, ``net``, ``size``, ``drill`` and ``id``.
    """
    board = _load_board(path)
    if isinstance(board, dict):
        return board
    try:
        return _ok(vias_of(board, net))
    except KiCadError as exc:
        return _err(str(exc))


# ===========================================================================
# 2.7  Project Context Tools
# ===========================================================================


@_tool
def project_create(directory: str, name: str) -> Dict[str, Any]:
    """Create a new KiCad project with an empty schematic and board.

    Args:
        directory: Existing folder.  The project gets its own folder inside it.
        name:      Name of the project, its folder and its files.

    Returns:
        Dict with ``project_dir``, ``pro_path``, ``sch_path`` and ``pcb_path``.
    """
    if not isinstance(name, str) or not name.strip():
        return _err("name must be a non-empty string.")
    name = name.strip()
    if any(c in name for c in '/\\:*?"<>|\0') or name in (".", ".."):
        return _err(f"Invalid project name: {name!r}")
    parent = Path(directory).expanduser()
    if not parent.is_dir():
        return _err(f"Parent directory does not exist: {directory}")
    folder = parent / name
    if folder.exists() and any(folder.iterdir()):
        return _err(f"{folder} already exists and is not empty. Choose another name.")
    try:
        pro_path, sch_path, pcb_path = kicad_editor.create_project(folder, name)
    except (KiCadError, OSError) as exc:
        return _err(str(exc))
    return _ok({
        "project_dir": str(folder), "pro_path": str(pro_path), "sch_path": str(sch_path),
        "pcb_path": str(pcb_path), "name": name,
    })


# ---------------------------------------------------------------------------
# Part discovery / import (Octopart, JLCPCB, EasyEDA) — see :mod:`importer`.
# ---------------------------------------------------------------------------


@_tool
def part_search(
    words: str, path: str = "", max_price: Optional[float] = None, quantity: int = 1,
    order: Literal["common", "price"] = "common", limit: int = 6,
) -> Dict[str, Any]:
    """Find a part by what it has to do, when there is no part number yet.

    ``in_design`` and ``in_libraries`` are parts the user already has: offer
    those first.  ``found`` are parts from JLCPCB's catalogue with their values
    (``specs``), stock and price.  Only *words* is sent there.  ``not_said``
    lists the words that the entry of a part does not confirm: look them up in
    its datasheet before you recommend it.

    Args:
        words:     The kind of part, then its values, as a catalogue has them:
                   ``"LDO 3.3V 500mA SOT-23-5"``, ``"DC-DC Converters 5V 3A"``,
                   ``"24-bit ADC SPI"``.  No sentences and no signs such as
                   ``<``.  Fewer words find more.
        path:      Absolute path of the project, schematic or board, to look
                   through its parts and libraries too.
        max_price: The most one part may cost in US dollars.
        quantity:  How many are bought, which decides the price and if the stock is enough.
        order:     ``"common"``: basic parts and large stocks first.
                   ``"price"``: the cheapest first.
        limit:     Most parts from the catalogue.
    """
    if path and (err := _validate_path(path, allowed_extensions=_DESIGN)):
        return _err(err)
    try:
        return _ok(search_parts(
            words, path, max_price=max_price, quantity=quantity, order=order, limit=limit, progress=say,
        ).to_dict())
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def part_lookup(query: str) -> Dict[str, Any]:
    """Look up a part by MPN, supplier PN, or LCSC number — read-only.

    Queries Octopart (and JLCPCB if the query looks like an LCSC number)
    to resolve cross-reference data without writing any files to disk.
    Use this **before** :func:`part_import` so the user can confirm the
    correct part was found, especially when the query is ambiguous.

    The agent should call this tool whenever the user pastes a part number
    they want to validate.  Without a number, use :func:`part_search`.

    Args:
        query: Manufacturer Part Number (e.g. ``"STM32F103C8T6"``),
               supplier PN (e.g. Digi-Key ``"497-6063-1-ND"``), or LCSC
               number (e.g. ``"C8734"``).

    Returns:
        Dict with at least ``found`` (bool) and, when found,
        ``mpn``, ``manufacturer``, ``description``, ``datasheet``,
        ``digikey_pn``, ``mouser_pn``, ``lcsc_pn``.  When JLCPCB
        lists the part: ``stock`` (how many it has now, 0 means none),
        ``price_breaks`` in US dollars and ``basic`` (no loading fee).
    """
    if not isinstance(query, str) or not query.strip():
        return _err("query must be a non-empty string.")
    try:
        from .importer.part_lookup import _jlcpcb_search, lookup_part, same_part_number
    except ImportError as exc:
        return _err(f"importer module unavailable: {exc}")

    def availability(jlc: Dict[str, Any]) -> Dict[str, Any]:
        return {key: jlc[key] for key in ("stock", "basic", "price_breaks") if key in jlc}

    q = query.strip()
    # If the query looks like an LCSC number (Cnnnn), resolve via JLCPCB
    # first because Octopart does not index LCSC PNs.
    is_lcsc = bool(re.fullmatch(r"[Cc]\d+", q))
    try:
        if is_lcsc:
            jlc = _jlcpcb_search(q)
            if jlc.get("found") and jlc.get("mpn"):
                # Now look up the resolved MPN on Octopart for richer data.
                octo = lookup_part(jlc["mpn"])
                if octo.get("found"):
                    octo["lcsc_pn"] = octo.get("lcsc_pn") or q.upper()
                    return _ok({**octo, **availability(jlc)})
                # Fall back to JLCPCB-only fields.
                return _ok({
                    "found": True,
                    "mpn": jlc.get("mpn", ""),
                    "manufacturer": jlc.get("brand", ""),
                    "description": jlc.get("description", ""),
                    "datasheet": jlc.get("datasheet", ""),
                    "digikey_pn": "",
                    "mouser_pn": "",
                    "lcsc_pn": q.upper(),
                    "package": jlc.get("package", ""),
                    **availability(jlc),
                })
            return _ok({"found": False})
        part = lookup_part(q)
        jlc = _jlcpcb_search(part.get("mpn") or q)
        if jlc.get("found") and same_part_number(jlc["mpn"], part.get("mpn") or q):
            if not part.get("found"):
                part = {
                    "found": True, "mpn": jlc["mpn"], "manufacturer": jlc["brand"], "description": jlc["description"],
                    "datasheet": jlc["datasheet"], "digikey_pn": "", "mouser_pn": "", "package": jlc["package"],
                }
            part = {**part, "lcsc_pn": jlc["lcsc_pn"], **availability(jlc)}
        if part.get("sellers"):  # their addresses are hundreds of letters that lead over Octopart to the shop
            part = {**part, "sellers": {
                name: {key: value for key, value in seller.items() if key != "click_url"} for name, seller in part["sellers"].items()
            }}
        if part.get("found") and part.get("datasheet") == "":
            part = {**part, "note": f"No datasheet is named here. datasheet_read looks for one, with the source {part.get('mpn') or q}."}
        return _ok(part)
    except Exception as exc:  # noqa: BLE001
        return _err(f"part_lookup failed: {exc}")


@_tool
def part_import(
    mpn: str = "",
    spn: str = "",
    lcsc: str = "",
    project_path: Optional[str] = None,
    target_sym_lib: Optional[str] = None,
    target_fp_lib_dir: Optional[str] = None,
    overwrite: bool = False,
) -> Dict[str, Any]:
    """Import a part's symbol, footprint, and 3D model into KiCad libraries.

    Resolves the part via Octopart / JLCPCB / EasyEDA, downloads the CAD
    data, and saves it so that KiCad knows it.

    At least one of ``mpn``, ``spn``, ``lcsc`` must be supplied.  Give
    ``project_path`` to save the part into the libraries of that project,
    which is the right place unless the user names another.  Without
    ``project_path`` and targets nothing is saved, only looked up.

    Args:
        mpn:               Manufacturer Part Number.
        spn:               Supplier Part Number (Digi-Key, Mouser, etc.).
        lcsc:              LCSC / EasyEDA part number (``"C8734"`` style).
        project_path:      The ``.kicad_pro`` file or project folder.
        target_sym_lib:    Path to a ``.kicad_sym`` file (created if absent),
                           for a library the user named.
        target_fp_lib_dir: Path to a ``.pretty`` directory (created if absent),
                           for a library the user named.
        overwrite:         When ``True``, replace existing entries with the
                           same name.  Otherwise a part that the project has
                           is left as it is, and in a named library the new
                           entry gets a number.

    Returns:
        Dict with ``success`` (bool), ``warnings`` (list[str]), ``mpn``,
        ``manufacturer``, ``lib_id`` to place (when saved), ``already_there``,
        ``symbol_path``, ``footprint``, ``footprint_path``, and ``model_paths``.
    """
    mpn = (mpn or "").strip()
    spn = (spn or "").strip()
    lcsc = (lcsc or "").strip()
    if not (mpn or spn or lcsc):
        return _err("At least one of mpn, spn, lcsc is required.")

    # Validate target paths if supplied.
    if target_sym_lib:
        if err := _validate_path(
            target_sym_lib, allowed_extensions=frozenset({".kicad_sym"}),
        ):
            return _err(err)
    if target_fp_lib_dir:
        # .pretty is a directory; reuse path traversal check only.
        if ".." in Path(target_fp_lib_dir).parts:
            return _err(
                f"Path traversal not allowed: {target_fp_lib_dir}"
            )
    project = Path(project_path) if project_path else None
    if project:
        project = project.parent if project.suffix else project
        if not project.is_dir():
            return _err(f"Project not found: {project_path}")

    try:
        from .importer.part_library import PinMismatch, look_up, named_target, project_target, save_part
        from .importer.part_lookup import import_by_part
        from .importer.pin_pads import check_pins_and_pads
        from .kicad.session import KiCadError
        from .kicad_parser.library import LibraryDiscovery
    except ImportError as exc:
        return _err(f"importer module unavailable: {exc}")

    try:
        result = import_by_part(mpn=mpn, spn=spn, lcsc=lcsc, on_progress=say)
    except Exception as exc:  # noqa: BLE001
        return _err(f"part_import lookup failed: {exc}")

    if not result.success or result.component is None:
        return _ok({
            "success": False,
            "warnings": list(result.warnings),
            "error": result.error,
            "cad_sources": [
                {
                    "partner": s.partner,
                    "has_symbol": s.has_symbol,
                    "has_footprint": s.has_footprint,
                    "has_3d_model": s.has_3d_model,
                    "download_url": s.download_url,
                }
                for s in result.cad_sources
            ],
        })

    component = result.component
    payload: Dict[str, Any] = {
        "success": True,
        "warnings": list(result.warnings),
        "mpn": component.fields.mpn,
        "manufacturer": component.fields.manufacturer,
        "datasheet": component.fields.datasheet,
        "digikey_pn": component.fields.digikey_pn,
        "lcsc_pn": component.fields.lcsc_pn,
        "name": component.name,
    }
    if not (project or target_sym_lib or target_fp_lib_dir):
        if component.symbol_sexpr and component.footprint_sexpr:
            match = check_pins_and_pads(component.symbol_sexpr, component.footprint_sexpr)
            if match is not None and (note := match.error() or match.warning()):
                payload["warnings"].append(note)
        return _ok(payload)

    try:
        if target_sym_lib or target_fp_lib_dir:
            target = named_target(
                LibraryDiscovery(project_dir=project), project,
                symbols=target_sym_lib or "", footprints=target_fp_lib_dir or "",
            )
        else:
            target = project_target(project)
            if not overwrite and (there := look_up(component.name, target)).symbol:
                payload["lib_id"] = f"{target.symbols.nickname}:{there.name}"
                payload["already_there"] = True
                return _ok(payload)
        how = "replace" if overwrite else "add"
        saved = save_part(component, target, symbol=how, footprint=how, model=how)
    except PinMismatch as exc:
        return _err(f"{exc} Nothing was saved. The user can save it anyway on KiAssist's page Parts.")
    except (KiCadError, OSError) as exc:
        return _err(f"part_import could not save the part: {exc}")
    payload["warnings"].extend(saved.warnings)
    payload.update({key: value for key, value in {
        "lib_id": saved.symbol, "symbol_path": saved.symbol_path, "footprint": saved.footprint,
        "footprint_path": saved.footprint_path, "model_paths": saved.model_paths,
    }.items() if value})
    return _ok(payload)


@_tool
def part_draw(
    name: str, pins: List[Dict[str, str]], datasheet: str, pages: str, footprint: str = "", description: str = "",
    manufacturer: str = "", prefix: str = "U", project_path: str = "",
) -> Dict[str, Any]:
    """Draw the symbol of a part from the pin table of its datasheet.

    Only for a part that has no symbol: look with ``library_search`` and
    ``part_lookup`` or ``part_import`` first.  When the user says which library
    it belongs to, use ``symbol_lib_create_symbol`` instead, which saves it.  Read the table with
    ``datasheet_read`` and copy every row for the package that is used, also
    the exposed pad and the pins that are not connected.  Each row is looked
    for on the pages.  When the result names a problem, read again and draw it
    again under the same name.

    Nothing is saved.  The user gets a button in the chat that opens the part
    on the page Parts, compares it there, and saves or places it.

    Args:
        name:         The full part number.
        pins:         ``{"number": "1", "name": "VIN", "type": "power_in"}``
                      for each row.  Several pins of one row are ``"4, 7-9"``.
                      An inverted name is ``~{RESET}``.  ``type`` is one of
                      input, output, bidirectional, tri_state, passive, free,
                      unspecified, power_in, power_out, open_collector,
                      open_emitter, no_connect.  ``side`` (left, right, top,
                      bottom) only where the usual one is wrong: supplies are
                      on top, grounds at the bottom, inputs on the left,
                      outputs on the right.
        datasheet:    Address, file or id of the datasheet.
        pages:        Where the table is, for example ``5`` or ``5-6``.
        footprint:    The one for this package in KiCad's libraries, as
                      ``LIBRARY:NAME`` from ``library_search``.
        description:  What the part is, in a few words.
        manufacturer: Its maker.
        prefix:       Of the reference: ``U`` for a chip, ``J`` for a
                      connector, ``Q`` for a transistor.
        project_path: The open project, for its datasheets and libraries.
    """
    from .importer.drawn_symbol import draw_symbol, drawn_parts, read_pins
    from .importer.loaded_part import Drawing, LoadedPart, library_footprint
    from .importer.models import FieldSet

    name = " ".join(str(name).split())
    if not name:
        return _err("Say which part it is.")
    try:
        drawn = read_pins(pins)
        folder = find_design(project_path).folder if project_path else None
        sheet = datasheets.find_datasheet(datasheet, project_path or None)

        def page_text(page: int) -> str:
            return "\n".join(shown["text"] for shown in datasheets.read_pages(sheet, page)["pages"])

        numbers = [shown["page"] for shown in datasheets.read_pages(sheet, pages)["pages"]]
        subject = subject_of_drawing(name, {pin.number: pin.name for pin in drawn}, footprint, folder)
        found = compare_with_datasheet(subject, [{"pin": pin.number, "name": pin.name} for pin in drawn], numbers, page_text)
        drawing = library_footprint(footprint, LibraryDiscovery(folder), str(folder) if folder else None) if footprint else Drawing("")
    except (KiCadError, OSError) as exc:
        return _err(str(exc))
    problems = [*found["wrong"], *found["unclear"]]
    part = LoadedPart(
        name, FieldSet(
            mpn=name, value=name, manufacturer=manufacturer, description=description, reference=prefix,
            datasheet=sheet.source if sheet.source.startswith("http") else "",
        ),
        Drawing(draw_symbol(name, drawn, prefix), source=f"Drawn from page {pages} of the datasheet"), drawing,
        source="Drawn by the assistant", warnings=problems,
    )
    drawn_parts.keep(part)
    return _ok({
        "part": name, "pins": len(drawn), "footprint": footprint, "in_datasheet": not problems, "problems": problems,
        "notes": found["notes"], "next": "The user can open it from the chat. It is not saved yet.",
    })


#: How many of the best matches show their pins, and in how many characters.  An exact match may take more.
_WITH_PINS = 3
_PINS_CHARS, _EXACT_PINS_CHARS = 1_500, 6_000


def _show_pins(parts: List[Dict[str, Any]], discovery: LibraryDiscovery, query: str) -> None:
    """Add the pins to the best *parts*, so that a draft does not have to guess them."""
    libraries: Dict[str, Optional[SymbolLibrary]] = {}
    names: Dict[str, List[str]] = {}
    for part in parts[:_WITH_PINS]:
        library, _, name = part["lib_id"].partition(":")
        names.setdefault(library, []).append(name)
    for part in parts[:_WITH_PINS]:
        library, _, name = part["lib_id"].partition(":")
        if library not in libraries:
            path = discovery.resolve_symbol_library(library)
            try:
                libraries[library] = SymbolLibrary.load_only(path, *names[library]) if path else None
            except (OSError, ValueError) as exc:
                logger.debug("The pins of %s could not be read: %s", part["lib_id"], exc)
                libraries[library] = None
        symbol = libraries[library] and libraries[library].drawn(name)
        if not symbol or not (text := symbol.pin_text()):
            continue
        exact = len(parts) == 1 or query in (name.lower(), part["lib_id"].lower())
        if len(text) > (_EXACT_PINS_CHARS if exact else _PINS_CHARS):
            text = f"{len(symbol.pins())} pins. " + (
                "schematic_get_symbol lists them once it is placed." if exact else "Search for its whole name to see them."
            )
        part["pins"] = text


@_tool
def library_search(
    query: str = "",
    kind: str = "symbol",
    library: str = "",
    project_path: Optional[str] = None,
    limit: int = 25,
) -> Dict[str, Any]:
    """Find a symbol or footprint in the installed KiCad libraries.

    Use this **before** ``kicad_draft``: it returns the exact ``lib_id`` to
    place.  Best matches come first.

    Args:
        query:        Words from the name or the description, such as
                      ``"LM358"``, ``"usb c receptacle"`` or ``"SOIC-8"``.
                      Every word has to match.  Empty to list *library*, or
                      all libraries.
        kind:         ``"symbol"`` (default) or ``"footprint"``.
        library:      Search only this library, such as ``"Device"``.
        project_path: The ``.kicad_pro`` file or project folder, to also search
                      the project's own libraries.
        limit:        Most results to return.

    Returns:
        ``found`` lists the parts (``lib_id``, and for symbols the description
        and default footprint).  The best symbols come with their ``pins``.
        ``libraries`` lists libraries whose own name or description matches.
    """
    if not isinstance(query, str) or not isinstance(library, str):
        return _err("query and library must be strings.")
    if kind not in ("symbol", "footprint"):
        return _err(f"kind must be 'symbol' or 'footprint', got {kind!r}")
    if not isinstance(limit, int) or limit < 1:
        return _err("limit must be a positive integer.")

    project_dir: Optional[Path] = None
    if project_path:
        path = Path(project_path)
        project_dir = path.parent if path.is_file() else path if path.is_dir() else None

    from .importer.library_index import current_index

    try:
        index = current_index(project_dir)
        discovery = index.get_discovery()
        entries = discovery.list_symbol_libraries() if kind == "symbol" else discovery.list_footprint_libraries()
    except Exception as exc:  # noqa: BLE001
        return _err(f"The libraries could not be read: {exc}")
    if not entries:
        return _err("No KiCad libraries were found. Is KiCad installed on this computer?")
    if library and library not in {entry.nickname for entry in entries}:
        close = difflib.get_close_matches(library, [entry.nickname for entry in entries], n=5)
        return _err(f"There is no {kind} library {library!r}." + (f" Close: {', '.join(close)}." if close else ""))

    needle = query.strip().lower()
    if needle:
        search = index.search_symbols if kind == "symbol" else index.search_footprints
        found = search(needle, library_name=library or None, max_results=limit)
    else:
        found = index.list_library(library, kind, limit) if library else []
    parts = []
    for part in found:
        row = {"lib_id": f"{part['library']}:{part['name']}"}
        row.update({key: part[key] for key in ("description", "footprint") if part.get(key)})
        parts.append(row)
    libraries = [] if library else [
        {"library": entry.nickname, "description": entry.description}
        for entry in entries if needle in f"{entry.nickname} {entry.description or ''}".lower()
    ]
    if needle and kind == "symbol":
        _show_pins(parts, discovery, needle)
    # Next to the parts themselves, a few libraries are enough.
    return _ok({"found": parts, "libraries": libraries[:5] if parts else libraries})


@_tool
def project_get_context(project_path: str) -> Dict[str, Any]:
    """Get a project summary: schematics, libraries, BOM, and design rules.

    Args:
        project_path: Path to the ``.kicad_pro`` project file or project
                      directory.

    Returns:
        Dict with the parts of the design, symbol/footprint library paths,
        design-rule files, and whether a KIASSIST.md memory file exists.
    """
    if err := _validate_path(project_path):
        return _err(err)
    path_obj = Path(project_path)
    if path_obj.is_file():
        project_dir = path_obj.parent
    elif path_obj.is_dir():
        project_dir = path_obj
    else:
        return _err(f"Path not found: {project_path}")

    schematics = [
        path for path in sorted(project_dir.rglob("*.kicad_sch"))
        if not any(part.startswith(".") for part in path.relative_to(project_dir).parts)
    ]

    try:
        circuits = [_read_design(project_path)[1]]
    except KiCadError:  # no project, or several: read what is there
        circuits = []
        for sch_path in schematics:
            try:
                circuits.append(rough_circuit(Design(sch_path)))
            except (KiCadError, OSError, ValueError):
                pass
    bom = [_part_row(part) for circuit in circuits for part in circuit.parts.values()]

    # Collect design-rule files (.kicad_dru) in the project directory
    design_rule_files = [str(p) for p in project_dir.rglob("*.kicad_dru")]
    design_rules: List[Dict[str, str]] = []
    for dru_path in design_rule_files:
        try:
            content = Path(dru_path).read_text(encoding="utf-8")
            design_rules.append({"path": dru_path, "content": content})
        except Exception:  # noqa: BLE001
            design_rules.append({"path": dru_path, "content": ""})

    # Discover project-local symbol and footprint libraries
    sym_libs: List[Dict[str, str]] = []
    fp_libs: List[Dict[str, str]] = []
    try:
        disc = LibraryDiscovery(project_dir)
        sym_libs = [
            {"nickname": e.nickname, "path": str(e.uri)}
            for e in disc.list_symbol_libraries()
        ]
        fp_libs = [
            {"nickname": e.nickname, "path": str(e.uri)}
            for e in disc.list_footprint_libraries()
        ]
    except Exception:  # noqa: BLE001
        pass

    memory_path = project_dir / "KIASSIST.md"

    return _ok(
        {
            "project_dir": str(project_dir),
            "schematic_count": len(schematics),
            "bom_entries": bom,
            "symbol_libraries": sym_libs,
            "footprint_libraries": fp_libs,
            "design_rule_files": design_rule_files,
            "design_rules": design_rules,
            "has_memory_file": memory_path.exists(),
            "memory_file_path": str(memory_path),
        }
    )


@_tool
def project_read_memory(project_path: str) -> Dict[str, Any]:
    """Read the KIASSIST.md project memory file.

    Args:
        project_path: Path to the ``.kicad_pro`` project file or project
                      directory.

    Returns:
        Dict with ``content`` (the Markdown text), empty when there are no
        notes yet.
    """
    if err := _validate_path(project_path):
        return _err(err)
    mem = ProjectMemory(project_path)
    try:
        content = mem.read()
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to read KIASSIST.md: {exc}")
    if content is None:
        return {**_ok({"path": str(mem.path), "content": ""}), "note": "There are no notes yet. project_write_memory makes the file."}
    return _ok({"path": str(mem.path), "content": content})


@_tool
def project_write_memory(project_path: str, content: str) -> Dict[str, Any]:
    """Write or update the KIASSIST.md project memory file.

    Args:
        project_path: Path to the ``.kicad_pro`` project file or project
                      directory.
        content:      Full Markdown text to write.

    Returns:
        ``{"written": true, "path": "<path>"}`` on success.
    """
    if err := _validate_path(project_path):
        return _err(err)
    mem = ProjectMemory(project_path)
    if not mem.project_dir.exists():
        return _err(f"Project directory not found: {mem.project_dir}")
    try:
        mem.write(content)
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to write KIASSIST.md: {exc}")
    return _ok({"written": True, "path": str(mem.path)})


# ===========================================================================
# What a design does: rules, requirements, supplies
# ===========================================================================


@_tool
def design_check(path: str) -> Dict[str, Any]:
    """Check a schematic for electrical mistakes and against the requirements the user stated.

    Finds what ERC does not: missing pull-ups, wrong feedback dividers,
    capacitors with too low a rating, LEDs without a resistor, reversed parts
    and more.  Changes that are not saved are included.  What is in
    ``not_checked`` was not approved: tell the user about it as well.

    Args:
        path: Absolute path of the project, schematic or board.
    """
    try:
        folder, circuit = find_design(path).folder, read_circuit(path)
        report = check_circuit(circuit)
        report.add(check_requirements(circuit, Requirements(folder).load()))
        findings, dismissed = Dismissals(folder).split(report.sorted_findings())
    except KiCadError as exc:
        return _err(str(exc))
    return _ok({**report.to_dict(), "findings": [finding.to_dict() for finding in findings], "dismissed": dismissed})


@_tool
def project_requirement(
    project_path: str, action: Literal["add", "remove", "list"], text: str = "", kind: str = "", net: str = "",
    other_net: str = "", part: str = "", pin: str = "", value: str = "", field: str = "",
    packages: Optional[List[str]] = None, requirement_id: str = "",
) -> Dict[str, Any]:
    """Keep a requirement the user stated, so that every draft is checked against it.

    Only add what the user asked for or agreed to.  Kinds, and what they need:
    min_capacitance, max_capacitance (net, value); min_resistance,
    max_resistance (net, value, other_net; without other_net the pull-up);
    part_present, part_absent (part); net_on_pin, net_not_on_pin (net, part,
    pin); capacitor_rating (net, value in volts); bom_field (field, the part
    number if left out); package_sizes (packages).

    Args:
        project_path:   Absolute path of the project.
        action:         What to do. ``list`` returns all of them with their ids.
        text:           The user's own sentence.
        kind:           One of the kinds above.
        net:            For example ``+5V``.
        other_net:      The other side of a resistance.
        part:           A reference, or a value, part number or kind of part.
        pin:            Number or name.
        value:          For example ``100uF``, ``4.7k`` or ``16V``.
        field:          A field of the parts.
        packages:       Chip sizes in inches, for example ``["0402", "0603"]``.
        requirement_id: Which one to remove.
    """
    try:
        kept, done = Requirements(find_design(project_path).folder), None
        if action == "add":
            done = kept.add(Requirement.from_dict({
                "text": text, "kind": kind, "net": net, "other_net": other_net, "part": part, "pin": pin,
                "value": value, "field": field, "packages": packages or (),
            }))
        elif action == "remove":
            done = kept.remove(requirement_id)
        found = [{"id": one.id, **one.to_dict()} for one in kept.load()]
    except KiCadError as exc:
        return _err(str(exc))
    return _ok({"changed": {"id": done.id, **done.to_dict()} if done else None, "requirements": found})


@_tool
def design_power_tree(path: str) -> Dict[str, Any]:
    """Show which part makes each supply, from what, and what hangs on it.

    Entries with ``certain: false`` are guesses. Say so, or ask the user.

    Args:
        path: Absolute path of the project, schematic or board.
    """
    try:
        return _ok(power_tree(read_circuit(path)).to_dict())
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def design_pinout(path: str, reference: str) -> Dict[str, Any]:
    """List the pins of a part with their nets and what is at the other end.

    For firmware, a connector table or a check against the datasheet.

    Args:
        path:      Absolute path of the project, schematic or board.
        reference: The part, for example ``U1``.
    """
    try:
        circuit = read_circuit(path)
        part = _part_named(circuit, reference)
        return _ok({"reference": part.reference, "pins": pinout(part, circuit)})
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def simulate_circuit(
    path: str, analysis: str = "op", probes: Optional[List[str]] = None, sources: Optional[Dict[str, Any]] = None,
    time: str = "", from_hz: float = 1, to_hz: float = 10e6, leave_out: Optional[List[str]] = None,
    ideal_opamps: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Simulate a small analog circuit of the schematic: a filter, a divider, an amplifier.

    Parts without a model are named in the error; use ideal_opamps or leave_out
    for them.  Tell the user what is in ``assumed``, ``left_out`` and
    ``uncertain``: the result holds only with it.

    Args:
        path:         Absolute path of the project or schematic.
        analysis:     ``op`` (steady voltages), ``transient`` (needs time) or ``ac`` (needs a source with ``AC 1``).
        probes:       Nets to look at, or ``I(NET)`` for the current a source gives into a net.  Without, all in ``op``.
        sources:      What feeds a net, for example ``{"/IN": "SIN(0 1 1k)"}``, ``{"/IN": "AC 1"}`` or
                      ``{"VBAT": 3.7}``.  Supplies such as +5V are added by name.
        time:         Length of a transient simulation, for example ``5ms``.
        from_hz:      First frequency of ``ac``.
        to_hz:        Last frequency of ``ac``.  The same as from_hz gives the level at this one frequency.
        leave_out:    Parts to simulate without.
        ideal_opamps: Op-amps to put an ideal one in for.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        return _err(err)
    try:
        found = simulate(
            path, analysis, probes or (), sources=sources, time=time, from_hz=from_hz, to_hz=to_hz,
            leave_out=leave_out or (), ideal_opamps=ideal_opamps or (),
        )
    except KiCadError as exc:
        return _err(str(exc))
    curves = found.pop("curves")
    if curves:
        with contextlib.suppress(OSError):  # the numbers are what was asked for
            found["simulation"] = simulations.keep({
                **{name: found[name] for name in ("analysis", "summary", "assumed", "left_out", "uncertain")}, "curves": curves,
            })
    return _ok(found)


@_tool
def design_firmware_pins(path: str, firmware: str = "", reference: str = "") -> Dict[str, Any]:
    """Compare the pins a firmware uses with what the schematic connects to them.

    Reads .ioc files of STM32CubeMX, devicetrees, sdkconfig, and pin constants in C, C++, Arduino and MicroPython
    code.  ``wrong`` needs a change in one of the two: ask the user which one is right.  Look at ``unclear`` yourself.
    ``not_understood`` and ``connected_but_not_in_the_firmware`` were not compared, so say that too.  ``numbers`` says
    what the bare numbers of an Arduino sketch were taken for.

    Args:
        path:      Absolute path of the project, schematic or board.
        firmware:  Folder with the firmware, or one of its files, absolute or from the folder of the project.  Without
                   it, all code in the folder of the project.
        reference: The controller, if there are several, for example ``U1``.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        return _err(err)
    try:
        return _ok(firmware_check(read_circuit(path), find_firmware(path, firmware), reference))
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def design_bench_plan(path: str) -> Dict[str, Any]:
    """Plan the first tests of a board that was just made: what to measure where, in which order, and what is right.

    The order goes from a check without power to each supply and the programming connector.  ``missing`` says where
    there is nothing to measure on: test points can still be added before the order.  Look up what is in
    ``open_questions``, or ask the user.  ``order_files`` writes the same plan as a file.

    Args:
        path: Absolute path of the project, schematic or board.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        return _err(err)
    try:
        return _ok(plan_of(path))
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def pcb_get_rules(path: str) -> Dict[str, Any]:
    """Read the net classes with their nets, the smallest sizes DRC allows, and the custom rules of a board.

    ``kicad_draft`` changes them with set_net_class, set_minimums and set_rule.

    Args:
        path: Absolute path of the project, schematic or board.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        return _err(err)
    try:
        design = find_design(path)
        return _ok(rules_of(design if design.is_board else design.partner()))
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def pcb_score_placement(path: str) -> Dict[str, Any]:
    """Say how good the parts of a board are placed for routing: length and crossings of the missing connections.

    Use it to compare two placements of the same board, the lower score is better.  It knows nothing about heat,
    noise or how the board is used.

    Args:
        path: Absolute path of the project, schematic or board.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        return _err(err)
    try:
        return _ok(placement_of(path).to_dict())
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def board_fit_print(path: str) -> Dict[str, Any]:
    """Make a PDF of the board in its real size, to print and lay the parts and the enclosure on before it is ordered.

    Args:
        path: Absolute path of the project, schematic or board.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        return _err(err)
    try:
        return _ok(fit_print(path))
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def router_install() -> Dict[str, Any]:
    """Download the router that the action ``route`` of ``kicad_draft`` needs: KiCadRoutingTools, free, MIT licence.

    About 80 MB with a Python of its own, 270 MB on the disk, all in KiAssist's folder.  Takes a minute or two.
    Only once ``route`` said that it is missing, and only when the user agreed.
    """
    try:
        return _ok(install_router())
    except KiCadError as exc:
        return _err(str(exc))


# ===========================================================================
# Parts, orders and versions
# ===========================================================================


@_tool
def part_check_pins(
    project_path: str, pins: List[Dict[str, str]], pages: str, reference: str = "", symbol: str = "", footprint: str = "",
    datasheet: str = "", package: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compare a symbol and its footprint with the pin table of the datasheet.

    Read the table with ``datasheet_read`` first, and copy every row for the package that the footprint is for.  Copy
    what the datasheet says, not what the symbol says: rows that are not on the page do not count.  Look at a picture
    of the page when the text has the columns mixed up.  The result is kept, and ``order_check`` uses it.

    Args:
        project_path: Absolute path of the project.
        pins:         ``{"pin": "1", "name": "VIN"}`` for each row.  Several pins in one row are ``"4, 7-9"``, the
                      exposed pad is ``"EP"``.  Add ``symbol_name`` where the symbol has another name for the same
                      function.
        pages:        Where the table is, for example ``5`` or ``5-6``.
        reference:    The part in the schematic, for example ``U1``.
        symbol:       Without a reference: the symbol as ``LIBRARY:NAME``.
        footprint:    Without a reference: the footprint as ``LIBRARY:NAME``.
        datasheet:    Address, file or id of the datasheet, if it is not the one of the part.
        package:      Measures from the drawing in mm: pitch, rows_x and rows_y (middle to middle of opposite pads),
                      exposed_pad ``[width, height]``, and page.
    """
    if not reference and not symbol:
        return _err("Give the reference of a part, or a symbol and its footprint.")
    if not (reference or datasheet):
        return _err("Say which datasheet.")
    try:
        folder = find_design(project_path).folder
        if reference:
            circuit = read_circuit(project_path)
            if reference not in circuit.parts:
                return _err(f"There is no part {reference}.")
            subject = subject_of_part(circuit.parts[reference], folder)
        else:
            subject = subject_of_library(symbol, footprint, folder)
        sheet = datasheets.find_datasheet(datasheet or reference, project_path)

        def page_text(page: int) -> str:
            return "\n".join(shown["text"] for shown in datasheets.read_pages(sheet, page)["pages"])

        numbers = [shown["page"] for shown in datasheets.read_pages(sheet, pages)["pages"]]
        found = compare_with_datasheet(subject, pins, numbers, page_text, package)
        about = {"id": sheet.id, "title": sheet.title, "source": sheet.source}
        PartChecks(folder).keep(subject, found, about)
    except (KiCadError, OSError) as exc:
        return _err(str(exc))
    return _ok({**found, "datasheet": about})


@_tool
def design_bom(path: str, boards: int = 1, prices: bool = False) -> Dict[str, Any]:
    """List the parts to buy for a design, grouped by value, footprint and part number.

    ``missing`` says what is not known, such as parts without a part number.
    ``suggestions`` are parts that would fit a line without one.  Never enter
    one into the design on your own: show them and let the user choose.

    Args:
        path:   Absolute path of the project, schematic or board.
        boards: How many boards the parts are for.
        prices: Ask JLCPCB for price and stock.  Only part numbers are sent, or a value and size such as
                "100nF 0402".  This takes some seconds for each part.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        return _err(err)
    try:
        return _ok(read_bom(path, boards, prices=prices, progress=say).brief())
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def design_bom_file(path: str, boards: int = 1, prices: bool = False) -> Dict[str, Any]:
    """Save the parts list of a design as a CSV file for a spreadsheet, in the folder of the project.

    It replaces the one from before.  ``order_files`` makes the list along with the Gerber files, for an order.

    Args:
        path:   Absolute path of the project, schematic or board.
        boards: How many boards the parts are for.
        prices: With price and stock from JLCPCB, see ``design_bom``.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        return _err(err)
    try:
        return _ok(save_bom(path, boards, prices=prices, progress=say))
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def order_check(path: str, boards: int = 0) -> Dict[str, Any]:
    """Check whether a board can be ordered: ERC, DRC, open connections, outline, limits of the board maker, parts.

    Each item is a ``blocker``, a ``warning`` or ``ok``, with its evidence.
    Tell the user what is in ``not_checked``.  Nothing is changed.  Solve
    blockers in the design where you can.

    Args:
        path:   Absolute path of the project, schematic or board.
        boards: How many boards to buy parts for.  With 0, prices and stock are not looked up.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        return _err(err)
    try:
        bom = read_bom(path, boards, prices=True, progress=say) if boards else None
        return _ok(check_for_order(path, bom=bom).to_dict())
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def order_files(path: str, jlcpcb: bool = False, accepted: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Make the files to order a board: Gerber and drill files with a zip, positions, parts list, drawing, STEP.

    They go into a new folder inside the project.  The checks of
    ``order_check`` run first, and nothing is made while a blocker is left.

    Args:
        path:     Absolute path of the project, schematic or board.
        jlcpcb:   Parts list and positions with the columns that JLCPCB's assembly service reads.
        accepted: Blockers the user accepts: the reason by the id from ``order_check``.  Only what the user has said
                  yes to, with their own reason.  Never accept one yourself.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        return _err(err)
    try:
        return _ok(make_package(path, options=PackageOptions(accepted=accepted or {}, jlcpcb=jlcpcb)).to_dict())
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def design_compare(path: str, against: str = "commit") -> Dict[str, Any]:
    """Say what changed in a design, schematic and board, since an earlier version of it.

    Parts and nets are compared by what they mean, so moving a symbol is no
    change.  ``new_issues`` and ``solved_issues`` are findings of ERC and DRC.

    Args:
        path:    Absolute path of the project, schematic or board.
        against: ``commit`` for the last git commit, ``saved`` for what is saved when KiCad has changes that are not,
                 the id, tag or branch of a commit, or the absolute path of another KiCad file.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        return _err(err)
    try:
        return _ok(compare(path, against, pictures=False).to_dict())
    except KiCadError as exc:
        return _err(str(exc))


# ===========================================================================
# Datasheets and calculations
# ===========================================================================


@_tool
def datasheet_read(
    source: str, project_path: str = "", question: str = "", pages: str = "", picture: bool = False,
    unknown_site: bool = False,
) -> Dict[str, Any]:
    """Read a datasheet. Do this before you state or use a value from one, and name the page.

    Start with a question: it returns the pages that answer it best. Without
    question and pages it returns the table of contents.

    For a part of the project, start here and not on the web: give its reference. This also
    finds a PDF that lies beside the project when the part has no datasheet entered, and else asks
    the maker and LCSC for its part number. ``found`` then says for which part the datasheet is.

    Args:
        source:       A part of the project such as ``U1``, a part number such as ``TPS62902RPJR``, a web address, the
                      path of a PDF, or the id of a datasheet that was read before.
        project_path: Absolute path of the project. Needed for a part of it.
        question:     What to look for, for example ``absolute maximum input voltage``.
        pages:        Pages to read in full, for example ``12`` or ``12-14``.
        picture:      Also show the first of these pages as a picture, for a drawing or a graph.
        unknown_site: Load a web address that is neither the maker's nor a distributor's. Only when these have no
                      datasheet, or the user gave the address. The user decides: KiAssist's chat asks by itself,
                      anywhere else ask before you set it.
    """
    try:
        sheet = datasheets.find_datasheet(source, project_path or None, unknown_site)
        if pages:
            found = datasheets.read_pages(sheet, pages)
            if picture:
                found["images"] = [data_url(datasheets.page_picture(sheet, found["pages"][0]["page"]))]
        elif question:
            found = datasheets.search(sheet, question)
        else:
            found = datasheets.outline(sheet)
    except (KiCadError, OSError) as exc:
        return _err(str(exc))
    return _ok(found)


@_tool
def calculate(kind: str, inputs: Dict[str, Any]) -> Dict[str, Any]:
    """Work out values that can be bought, with the error, the worst case and the formula.

    Use this instead of calculating yourself. Inputs in brackets are optional;
    values are texts such as ``4k7``, ``100nF`` or ``3.3V``, tolerances are in
    percent, ``series`` is E6 to E192.

    * divider: vin and vout, or vref and vout for a feedback divider; and one of total, current, r_top, r_bottom
      [ratio, load, tolerance, vref_tolerance, vin_tolerance]
    * lm317: vout [r_top (output to ADJ), r_bottom (ADJ to ground), vref, adjust_current]. For LM317, LM1117, AMS1117-ADJ
      and all others with the reference between output and ADJ; divider gives wrong values for them
    * rc_filter: frequency, or r and c [at, c_series, c_tolerance]
    * lc_filter: frequency with one of l, c, impedance; or l and c [c_series, c_tolerance]
    * led_resistor: supply, vf, current [leds, vf_min, vf_max]; or resistance instead of current
    * pull_up: voltage, speed, capacitance (I2C) [rise_time, sink_current, low_voltage, resistance]
    * crystal_load: load, stray [c]
    * parallel, series: value [existing], or values
    * nearest: value [series]
    * trace_width: current or width [temperature_rise, thickness, layer, length, ambient]
    * impedance: height (from the track to the next plane, see pcb_get_layer_stackup) with target or width; for a pair
      also gap, or width and pair [epsilon_r, thickness, coplanar_gap, second_height (inner layer), mask]
    * heat: vin, vout, current of a regulator, or power [theta, ambient, limit, efficiency, quiescent]
    * buck, boost: vin (highest for buck, lowest for boost), vout, current, frequency [inductance, ripple, output_ripple,
      efficiency, series]

    Args:
        kind:   One of the kinds above.
        inputs: The inputs by name, for example ``{"vref": "0.8V", "vout": "3.3V", "total": "100k"}``.
    """
    try:
        return _ok(run_calculation(kind, **{str(name): value for name, value in inputs.items()}))
    except (KiCadError, TypeError) as exc:
        return _err(str(exc))


# ===========================================================================
# Web search tool
# ===========================================================================


@_tool
def web_search(query: str) -> Dict[str, Any]:
    """Search the web for facts about parts, standards and design that the project, the libraries and the datasheets do not have.

    To find a part by what it has to do use ``part_search``, and for the numbers of a part its datasheet.

    Args:
        query: One question, as precise as possible, with full part numbers: ``"minimum on-time of TPS62933"``.

    Returns:
        ``answer`` and its ``sources``, or ``results`` with title, address and an excerpt.
    """
    if not query or not query.strip():
        return _err("Say what to search for.")
    try:
        return _ok({"results": _duckduckgo(query.strip())})
    except WebSearchError as exc:
        return _err(
            f"The web search did not work. {exc} The model in use has no search of its own. Say so, and go on with "
            "datasheet_read for addresses that you know, or ask the user for the page."
        )


@_tool
def web_read(address: str, unknown_site: bool = False) -> Dict[str, Any]:
    """Read a web page as plain text, for example a design guide or an application note that a search found.

    For a PDF use ``datasheet_read``.

    Args:
        address: The address of the page.
        unknown_site: Load it although the site is neither a maker's nor a distributor's. The user is asked each time.

    Returns:
        ``title``, ``text``, and the ``pdfs`` that the page links to.
    """
    try:
        return _ok(web_page.read(address, unknown_site))
    except KiCadError as exc:
        return _err(str(exc))


# ===========================================================================
# In-process call entry point
# ===========================================================================


def _wrong_arguments(tool_name: str, args: Dict[str, Any], problem: ValidationError) -> str:
    """Say what is wrong with the arguments of a call, for the model and the user who reads the step."""
    takes = mcp._tool_manager.get_tool(tool_name).parameters
    names, needed = list(takes.get("properties") or {}), takes.get("required") or []
    missing = [name for name in needed if name not in args]
    unknown = [name for name in args if name not in names]
    wrong = [
        f"{'.'.join(map(str, error['loc']))}: {error['msg'][:1].lower()}{error['msg'][1:]}"
        for error in problem.errors() if error["loc"] and error["loc"][0] not in missing
    ]
    said = [f"{listed(missing)} {'is' if len(missing) == 1 else 'are'} missing"] if missing else []
    said += [f"there is no argument {listed(unknown)}"] if unknown else []
    said += list(dict.fromkeys(wrong))[:4]
    optional = [name for name in names if name not in needed]
    return (
        f"{tool_name} did not run: {'; '.join(said) or 'its arguments are wrong'}. "
        f"It needs {listed(needed, 20) or 'nothing'}{f' and also takes {listed(optional, 20)}' if optional else ''}."
    )


async def in_process_call(tool_name: str, args: Dict[str, Any]) -> Any:
    """Call an MCP tool in-process without going through the stdio transport.

    This is useful for integrating MCP tools directly into the KiAssistAPI
    chat loop without spawning a separate process.

    Args:
        tool_name: Name of the registered MCP tool (e.g. ``"schematic_open"``).
        args:      Tool arguments dict.

    Returns:
        The raw return value of the tool function (typically a dict).

    Raises:
        KeyError: If *tool_name* is not registered.
    """
    # Provide a clear error message when the requested tool does not exist.
    # Use the public mcp.list_tools() API instead of the private _tool_manager.
    registered = {t.name for t in await mcp.list_tools()}
    if tool_name not in registered:
        raise KeyError(
            f"MCP tool '{tool_name}' is not registered.  "
            f"Available tools: {sorted(registered)}"
        )
    try:
        raw = await mcp.call_tool(tool_name, args)
    except ToolError as exc:
        if not isinstance(exc.__cause__, ValidationError):
            raise
        return _err(_wrong_arguments(tool_name, args, exc.__cause__))
    # FastMCP 1.x returns a (list[ContentBlock], structured_result) tuple.
    # The structured_result dict contains a ``result`` key with the actual
    # return value.  Fall back to parsing the first text content block when
    # the structured result is unavailable.
    if isinstance(raw, tuple) and len(raw) == 2:
        content_blocks, structured = raw
        if isinstance(structured, dict) and "result" in structured:
            return structured["result"]
        # Fall back: parse first text content block as JSON
        if content_blocks and hasattr(content_blocks[0], "text"):
            try:
                return json.loads(content_blocks[0].text)
            except (json.JSONDecodeError, AttributeError):
                return content_blocks[0].text
    # Sequence of ContentBlock (older FastMCP versions)
    if raw and hasattr(raw[0], "text"):
        try:
            return json.loads(raw[0].text)
        except (json.JSONDecodeError, AttributeError):
            return raw[0].text
    return raw


# ===========================================================================
# Entry point
# ===========================================================================


def _place_as_shown(draft_id: str, changes: List[str]) -> Dict[str, Any]:
    """Put a draft into the design.

    When the design is open in KiCad, it changes there as one undo step and the
    user decides when to save.  Otherwise its files are changed.  Tell the user
    first what ERC or DRC found and which nets change.

    Args:
        draft_id: From ``kicad_draft``.
        changes:  The list ``changes`` of the draft, word for word.  The user
                  sees it when asked for permission.
    """
    try:
        actual = drafts.get(draft_id).sentences
    except KiCadError as exc:
        return _err(str(exc))
    if [" ".join(str(change).split()) for change in changes] != [" ".join(change.split()) for change in actual]:
        return _err(f"This is not what draft {draft_id} does. Its changes are: {json.dumps(actual, ensure_ascii=False)}")
    return kicad_place(draft_id)


def _with_pictures(function: Any) -> Any:
    """Return a tool that gives its pictures in the way MCP has for them."""
    @functools.wraps(function)
    def call(**arguments: Any) -> List[Any]:
        answer = function(**arguments)
        urls = answer.get("data", {}).pop("images", [])
        pictures = [Image(data=base64.b64decode(url.partition(",")[2]), format="png") for url in urls]
        return [json.dumps(answer, ensure_ascii=False), *pictures]

    return call


def serve_other_agents() -> FastMCP:
    """Return the server as agents outside KiAssist get it.

    Their permission prompt shows a call's arguments and nothing else, so
    placing a draft has to name its changes there.  They search and read the
    web themselves, and get pictures as pictures.
    """
    for name in ("web_search", "web_read", "kicad_place", "kicad_picture", "datasheet_read"):
        mcp.remove_tool(name)
    mcp.add_tool(
        _place_as_shown, name="kicad_place", annotations=ToolAnnotations(**annotations("kicad_place")), meta=metadata("kicad_place"),
    )
    for tool in (kicad_picture, datasheet_read):
        mcp.add_tool(_with_pictures(tool), annotations=ToolAnnotations(**annotations(tool.__name__)), structured_output=False)
    return mcp


def main() -> None:
    """Run the KiAssist MCP server on stdio."""
    serve_other_agents().run(transport="stdio")


if __name__ == "__main__":
    main()
