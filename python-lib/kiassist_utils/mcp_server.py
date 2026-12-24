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
import difflib
import functools
import json
import logging
import os
import re
import shutil
import time
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

from mcp.server.fastmcp import FastMCP, Image
from mcp.types import ToolAnnotations

logger = logging.getLogger(__name__)

from . import blocks, datasheets
from .exceptions import PathValidationError
from .kicad import editor as kicad_editor
from .kicad.bench import plan_of
from .kicad.board_rules import rules_of
from .kicad.bom import read_bom
from .kicad.calculator import calculate as run_calculation
from .kicad.circuit import read_circuit
from .kicad.design import current_board, current_file, find_design
from .kicad.drafts import drafts
from .kicad.fabrication import PackageOptions, make_package
from .kicad.findings import Dismissals
from .kicad.firmware_pins import firmware_check
from .kicad.fit_print import fit_print
from .kicad.libraries import check_library
from .kicad.order_check import check_for_order
from .kicad.part_check import PartChecks, compare_with_datasheet, subject_of_library, subject_of_part
from .kicad.part_search import search_parts
from .kicad.pictures import design_picture
from .kicad.placement import placement_of
from .kicad.png import data_url
from .kicad.power_tree import pinout, power_tree
from .kicad.requirements_check import Requirement, Requirements, check_requirements
from .kicad.router_install import install_router
from .kicad.rules import check_circuit
from .kicad.session import KiCadError, running_editors
from .kicad.simulation import simulate
from .kicad.versions import compare
from .kicad_parser.footprint import NEW_FOOTPRINT_FORMAT, Footprint
from .kicad_parser.library import LibraryDiscovery
from .kicad_parser.models import Position
from .kicad_parser.pcb import PCBBoard, PCBFootprint
from .kicad_parser.schematic import Schematic
from .kicad_parser.symbol_lib import NEW_LIBRARY_FORMAT, Pin, SymbolDef, SymbolLibrary
from .context.memory import ProjectMemory
from .tool_policy import annotations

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
    return mcp.tool(annotations=hints)(function)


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


@_tool
def schematic_open(path: str) -> Dict[str, Any]:
    """Load a schematic file and return a summary.

    Args:
        path: Absolute or relative path to a ``.kicad_sch`` file.

    Returns:
        Summary dict with ``component_count``, ``sheet_count``, ``paper``,
        ``title``, and ``version``.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sch"})):
        return _err(err)
    try:
        sch = Schematic.load(current_file(path))
    except FileNotFoundError:
        return _err(f"File not found: {path}")
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to load schematic: {exc}")

    title = ""
    if sch.title_block:
        title = sch.title_block.title
    return _ok(
        {
            "path": str(path),
            "version": sch.version,
            "paper": sch.paper,
            "title": title,
            "component_count": len(sch.symbols),
            "wire_count": len(sch.wires),
            "sheet_count": len(sch.sheets),
            "lib_symbol_count": len(sch.lib_symbols),
        }
    )


@_tool
def schematic_list_symbols(path: str) -> Dict[str, Any]:
    """List all placed symbols in a schematic.

    Args:
        path: Path to a ``.kicad_sch`` file.

    Returns:
        List of dicts, each with ``reference``, ``value``, ``footprint``,
        ``lib_id``, and ``position``.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sch"})):
        return _err(err)
    try:
        sch = Schematic.load(current_file(path))
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    result = []
    for sym in sch.symbols:
        result.append(
            {
                "reference": sym.reference,
                "value": sym.value,
                "footprint": sym.footprint,
                "lib_id": sym.lib_id,
                "position": _pos_dict(sym.position),
            }
        )
    return _ok(result)


@_tool
def schematic_get_symbol(path: str, reference: str) -> Dict[str, Any]:
    """Get detailed information for a specific symbol.

    Args:
        path:      Path to a ``.kicad_sch`` file.
        reference: Reference designator (e.g. ``"U1"``).

    Returns:
        Dict with ``reference``, ``value``, ``footprint``, ``lib_id``,
        ``position``, ``properties``, and ``pins``, each with ``number``,
        ``name``, ``type`` and ``net`` (empty when unconnected).
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sch"})):
        return _err(err)
    try:
        sch = Schematic.load(current_file(path))
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    syms = sch.find_symbols(reference=reference)
    if not syms:
        return _err(f"Symbol '{reference}' not found")

    sym = syms[0]
    nets, _ = _nets_of(path, sch)
    net_of = {pin: net for net, pins in nets.items() for pin in pins}
    pins = {pin.number: pin for placed in syms for pin in sch.pins_of(placed)}
    return _ok(
        {
            "reference": sym.reference,
            "value": sym.value,
            "footprint": sym.footprint,
            "lib_id": sym.lib_id,
            "position": _pos_dict(sym.position),
            "properties": {p.key: p.value for p in sym.properties},
            "pins": [
                {"number": number, "name": pin.name, "type": pin.type, "net": net_of.get(f"{reference}:{number}", "")}
                for number, pin in pins.items()
            ],
        }
    )


def _nets_of(path: str, sch: Schematic) -> Tuple[Dict[str, List[str]], bool]:
    """Return the nets, and whether they are KiCad's own rather than read from one sheet."""
    try:
        if (nets := kicad_editor.read_nets(path)) is not None:
            return nets, True
    except KiCadError as exc:
        logger.warning("KiCad could not list the nets of %s: %s", path, exc)
    return sch.get_connected_nets(), False


@_tool
def schematic_get_nets(path: str) -> Dict[str, Any]:
    """List every net of the design with the pins on it, across all sheets.

    Args:
        path: Path to a ``.kicad_sch`` file.

    Returns:
        Dict mapping net name → list of ``"RefDes:PinNum"`` strings.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sch"})):
        return _err(err)
    try:
        return _ok(_nets_of(path, Schematic.load(current_file(path)))[0])
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))


@_tool
def schematic_find_pins(
    path: str,
    reference: Optional[str] = None,
    pin_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Find pins matching a reference designator or pin name pattern.

    Args:
        path:      Path to a ``.kicad_sch`` file.
        reference: Filter by reference designator prefix (substring match).
        pin_name:  Filter by pin name (substring match, case-insensitive).

    Returns:
        List of dicts with ``symbol_reference``, ``pin_number``, ``pin_name``,
        and ``position``.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sch"})):
        return _err(err)
    try:
        sch = Schematic.load(current_file(path))
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    results = []
    for sym in sch.symbols:
        if reference is not None and reference.lower() not in sym.reference.lower():
            continue
        for pin in sch.pins_of(sym):
            if pin_name is not None and pin_name.lower() not in pin.name.lower():
                continue
            results.append(
                {
                    "symbol_reference": sym.reference,
                    "pin_number": pin.number,
                    "pin_name": pin.name,
                    "position": _pos_dict(pin.position),
                }
            )
    return _ok(results)


@_tool
def schematic_get_power_pins(path: str, reference: str) -> Dict[str, Any]:
    """Get all power pins for a specific symbol.

    Args:
        path:      Path to a ``.kicad_sch`` file.
        reference: Reference designator of the target symbol.

    Returns:
        List of dicts with ``pin_number``, ``pin_name``, and ``position``.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sch"})):
        return _err(err)
    try:
        sch = Schematic.load(current_file(path))
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    syms = sch.find_symbols(reference=reference)
    if not syms:
        return _err(f"Symbol '{reference}' not found")

    return _ok(
        [
            {"pin_number": pin.number, "pin_name": pin.name, "position": _pos_dict(pin.position)}
            for sym in syms for pin in sch.pins_of(sym) if pin.type.startswith("power")
        ]
    )


@_tool
def schematic_search(
    path: str, query: str
) -> Dict[str, Any]:
    """Fuzzy search for symbols across references, values, and properties.

    Args:
        path:  Path to a ``.kicad_sch`` file.
        query: Search string (case-insensitive substring match).

    Returns:
        List of matching symbol dicts.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sch"})):
        return _err(err)
    try:
        sch = Schematic.load(current_file(path))
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    q = query.lower()
    results = []
    for sym in sch.symbols:
        props = {p.key: p.value for p in sym.properties}
        # Match if query appears in any field
        searchable = [sym.reference, sym.value, sym.footprint, sym.lib_id] + list(
            props.values()
        )
        if any(q in s.lower() for s in searchable):
            results.append(
                {
                    "reference": sym.reference,
                    "value": sym.value,
                    "footprint": sym.footprint,
                    "lib_id": sym.lib_id,
                    "position": _pos_dict(sym.position),
                    "properties": props,
                }
            )
    return _ok(results)


@_tool
def schematic_query(
    path: str,
    question: str,
) -> Dict[str, Any]:
    """Answer a natural-language question about a schematic with one call.

    A convenience tool that maps common agent questions to the appropriate
    deeper analysis without forcing the agent to chain 4–5 tool calls.
    Recognised question patterns (case-insensitive substring match):

    * ``"summary"`` / ``"overview"`` — counts of symbols, wires, sheets,
      labels.
    * ``"power"`` — list of likely power nets and the symbols connected
      to them.
    * ``"net"`` / ``"label"`` — labelled nets present in the schematic.
    * ``"pin"`` for ``<reference>`` — pinout for that component.
    * ``"reference"`` / ``"list components"`` / ``"bom"`` — full BOM-like
      list of placed components.
    * ``"unused"`` / ``"floating"`` — symbols whose pins have no
      connected wires.

    Falls back to ``schematic_search`` semantics (substring match) when
    none of the patterns match, so the tool is always useful.

    Args:
        path:     Path to a ``.kicad_sch`` file.
        question: Natural-language question.

    Returns:
        Dict with ``data`` containing ``question``, ``answer_type``, and
        the matched payload.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sch"})):
        return _err(err)
    if not isinstance(question, str) or not question.strip():
        return _err("question must be a non-empty string.")
    try:
        sch = Schematic.load(current_file(path))
    except FileNotFoundError:
        return _err(f"File not found: {path}")
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to load schematic: {exc}")

    q = question.lower()
    payload: Dict[str, Any] = {"question": question}

    if any(k in q for k in ("summary", "overview", "stats")):
        payload["answer_type"] = "summary"
        payload["result"] = {
            "component_count": len(sch.symbols),
            "wire_count": len(sch.wires),
            "sheet_count": len(sch.sheets),
            "label_count": len(sch.labels) + len(sch.global_labels)
            + len(sch.hierarchical_labels),
            "junction_count": len(sch.junctions),
            "no_connect_count": len(sch.no_connects),
        }
        return _ok(payload)

    if any(k in q for k in ("bom", "list components", "all components",
                            "all symbols", "list symbols", "every component")):
        payload["answer_type"] = "components"
        payload["result"] = [
            {
                "reference": s.reference,
                "value": s.value,
                "footprint": s.footprint,
                "lib_id": s.lib_id,
            }
            for s in sch.symbols
        ]
        return _ok(payload)

    if "power" in q:
        # Heuristic: power symbols typically have lib_id starting with
        # "power:" in KiCad's standard library.
        power_syms = []
        for s in sch.symbols:
            if (s.lib_id or "").lower().startswith("power:") or \
                    (s.value or "").upper() in (
                        "VCC", "VDD", "GND", "+5V", "+3V3", "+12V", "-12V",
                        "+3.3V", "VBUS", "VSS"
                    ):
                power_syms.append(
                    {
                        "reference": s.reference,
                        "value": s.value,
                        "lib_id": s.lib_id,
                        "position": _pos_dict(s.position),
                    }
                )
        payload["answer_type"] = "power"
        payload["result"] = power_syms
        return _ok(payload)

    if any(k in q for k in ("net", "label")):
        payload["answer_type"] = "nets"
        labels = [
            {"text": l.text, "position": _pos_dict(l.position), "id": l.uuid.value}
            for l in sch.labels
        ]
        global_labels = [
            {"text": l.text, "position": _pos_dict(l.position), "id": l.uuid.value}
            for l in sch.global_labels
        ]
        payload["result"] = {
            "local_labels": labels,
            "global_labels": global_labels,
        }
        return _ok(payload)

    if "pin" in q:
        # Try to find a reference designator in the question.
        import re as _re
        m = _re.search(r"\b([A-Z]+\d+)\b", question)
        if m:
            ref = m.group(1)
            for s in sch.symbols:
                if s.reference.upper() == ref.upper():
                    payload["answer_type"] = "pinout"
                    payload["result"] = {
                        "reference": s.reference,
                        "value": s.value,
                        "lib_id": s.lib_id,
                        "footprint": s.footprint,
                        "position": _pos_dict(s.position),
                        "pins": [{"number": p.number, "name": p.name, "type": p.type} for p in sch.pins_of(s)],
                    }
                    return _ok(payload)
            return _err(f"No symbol with reference {ref!r} found.")

    # Fallback — substring match across reference/value/footprint/lib_id.
    needle = q.strip()
    matches = []
    for s in sch.symbols:
        haystack = " ".join(
            x for x in (s.reference, s.value, s.footprint, s.lib_id) if x
        ).lower()
        if needle in haystack:
            matches.append(
                {
                    "reference": s.reference,
                    "value": s.value,
                    "lib_id": s.lib_id,
                    "footprint": s.footprint,
                }
            )
    payload["answer_type"] = "search_fallback"
    payload["result"] = matches
    return _ok(payload)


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
        lib = SymbolLibrary.load(path)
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
    path: str,
    name: str,
    properties: Optional[Dict[str, str]] = None,
    pins: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Create a new symbol in a library.

    Args:
        path:       Path to a ``.kicad_sym`` file (modified in-place).
        name:       Unique symbol name.
        properties: Optional dict of property key→value pairs.
        pins:       Optional list of pin dicts, each with ``number``,
                    ``name``, ``type``, ``x``, ``y``, and optionally
                    ``length`` and ``angle``.

    Returns:
        ``{"created": true, "name": "<name>"}`` on success.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sym"})):
        return _err(err)
    try:
        lib = SymbolLibrary.load(path)
    except FileNotFoundError:
        # Create a new empty library if the file does not exist
        lib = SymbolLibrary(version=NEW_LIBRARY_FORMAT, generator="kiassist")
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    if lib.find_by_name(name) is not None:
        return _err(f"Symbol '{name}' already exists in the library")

    sym = SymbolDef(name=name)

    for key, value in {"Reference": "U", "Value": name, "Footprint": "", "Datasheet": "", **(properties or {})}.items():
        sym.set_property(key, value)

    if pins:
        for p_dict in pins:
            pin = Pin(
                electrical_type=p_dict.get("type", "input"),
                graphic_style=p_dict.get("style", "line"),
                position=Position(
                    float(p_dict.get("x", 0.0)),
                    float(p_dict.get("y", 0.0)),
                    float(p_dict.get("angle", 0.0)),
                ),
                length=float(p_dict.get("length", 2.54)),
                name=p_dict.get("name", "~"),
                number=str(p_dict.get("number", "1")),
            )
            sym.add_pin(pin)

    lib.add_symbol(sym)
    try:
        _safe_save(lib, path)
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to save library: {exc}")

    return _ok({"created": True, "name": name})


@_tool
def symbol_lib_modify_symbol(
    path: str,
    name: str,
    properties: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Modify an existing symbol's properties.

    Args:
        path:       Path to a ``.kicad_sym`` file (modified in-place).
        name:       Name of the symbol to modify.
        properties: Property key→value pairs to update.

    Returns:
        ``{"modified": true}`` on success.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sym"})):
        return _err(err)
    try:
        lib = SymbolLibrary.load(path)
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    if properties is None:
        properties = {}

    sym = lib.find_by_name(name)
    if sym is None:
        return _err(f"Symbol '{name}' not found")
    for key, value in properties.items():
        sym.set_property(key, value)

    try:
        _safe_save(lib, path)
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to save library: {exc}")

    return _ok({"modified": True})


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
def symbol_lib_add_pin(
    path: str,
    symbol_name: str,
    pin_number: str,
    pin_name: str,
    electrical_type: str = "input",
    x: float = 0.0,
    y: float = 0.0,
    angle: float = 0.0,
    length: float = 2.54,
) -> Dict[str, Any]:
    """Add a pin to an existing symbol.

    Args:
        path:             Path to a ``.kicad_sym`` file (modified in-place).
        symbol_name:      Target symbol name.
        pin_number:       Pin number string (e.g. ``"3"``).
        pin_name:         Pin name (e.g. ``"CLK"``).
        electrical_type:  KiCad pin type (``"input"``, ``"output"``, ``"bidirectional"``,
                          ``"power_in"``, ``"power_out"``, etc.).
        x, y:             Pin position in mm (relative to symbol origin).
        angle:            Pin angle in degrees.
        length:           Pin length in mm.

    Returns:
        ``{"added": true}`` on success.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sym"})):
        return _err(err)
    try:
        lib = SymbolLibrary.load(path)
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    sym = lib.find_by_name(symbol_name)
    if sym is None:
        return _err(f"Symbol '{symbol_name}' not found")

    new_pin = Pin(
        electrical_type=electrical_type,
        graphic_style="line",
        position=Position(x, y, angle),
        length=length,
        name=pin_name,
        number=pin_number,
    )
    sym.add_pin(new_pin)

    try:
        _safe_save(lib, path)
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to save library: {exc}")

    return _ok({"added": True})


@_tool
def symbol_lib_bulk_update(
    path: str,
    properties: Dict[str, str],
) -> Dict[str, Any]:
    """Apply a property update to every symbol in a library.

    Args:
        path:       Path to a ``.kicad_sym`` file (modified in-place).
        properties: Property key→value pairs to set on all symbols.

    Returns:
        ``{"updated_count": N}`` on success.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sym"})):
        return _err(err)
    try:
        lib = SymbolLibrary.load(path)
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    for sym in lib.symbols:
        for key, value in properties.items():
            sym.set_property(key, value)

    try:
        _safe_save(lib, path)
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to save library: {exc}")

    return _ok({"updated_count": len(lib.symbols)})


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
def footprint_open(path: str) -> Dict[str, Any]:
    """Open a footprint file and return a summary.

    Args:
        path: Path to a ``.kicad_mod`` file.

    Returns:
        Summary with ``name``, ``description``, ``tags``, ``layer``,
        and ``pad_count``.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_mod"})):
        return _err(err)
    try:
        fp = Footprint.load(path)
    except FileNotFoundError:
        return _err(f"File not found: {path}")
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    return _ok(
        {
            "path": str(path),
            "name": fp.name,
            "description": fp.description,
            "tags": fp.tags,
            "layer": fp.layer,
            "pad_count": len(fp.pads),
        }
    )


@_tool
def footprint_get_details(path: str) -> Dict[str, Any]:
    """Get the full definition of a footprint.

    Args:
        path: Path to a ``.kicad_mod`` file.

    Returns:
        Full footprint dict with ``pads`` list and ``graphics`` count.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_mod"})):
        return _err(err)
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
            "graphic_count": len(fp.graphics),
        }
    )


@_tool
def footprint_create(
    path: str,
    name: str,
    description: str = "",
    tags: str = "",
    layer: str = "F.Cu",
    pads: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Create a new footprint file.

    Args:
        path:        Destination ``.kicad_mod`` file path.
        name:        Footprint name.
        description: Human-readable description.
        tags:        Space-separated tag keywords.
        layer:       Primary copper layer (default ``"F.Cu"``).
        pads:        Optional list of pad dicts.  Each dict may contain
                     ``number``, ``type``, ``shape``, ``x``, ``y``,
                     ``width``, ``height``, ``drill``, and ``layers``.

    Returns:
        ``{"created": true, "name": "<name>"}`` on success.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_mod"})):
        return _err(err)
    fp = Footprint(
        name=name, description=description, tags=tags, layer=layer,
        version=NEW_FOOTPRINT_FORMAT, generator="kiassist",
    )

    if pads:
        for p_dict in pads:
            fp.add_pad(
                number=str(p_dict.get("number", "1")),
                pad_type=p_dict.get("type", "smd"),
                shape=p_dict.get("shape", "rect"),
                x=float(p_dict.get("x", 0.0)),
                y=float(p_dict.get("y", 0.0)),
                width=float(p_dict.get("width", 1.0)),
                height=float(p_dict.get("height", 1.0)),
                layers=p_dict.get("layers"),
                drill=float(p_dict.get("drill") or 0.0),
            )

    try:
        _safe_save(fp, path)
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to save footprint: {exc}")

    return _ok({"created": True, "name": name})


@_tool
def footprint_modify(
    path: str,
    description: Optional[str] = None,
    tags: Optional[str] = None,
) -> Dict[str, Any]:
    """Modify footprint top-level properties.

    Args:
        path:        Path to a ``.kicad_mod`` file (modified in-place).
        description: New description (optional).
        tags:        New tags string (optional).

    Returns:
        ``{"modified": true}`` on success.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_mod"})):
        return _err(err)
    try:
        fp = Footprint.load(path)
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    if description is not None:
        fp.description = description
    if tags is not None:
        fp.tags = tags

    try:
        _safe_save(fp, path)
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to save footprint: {exc}")

    return _ok({"modified": True})


@_tool
def footprint_add_pad(
    path: str,
    number: str,
    pad_type: str,
    shape: str,
    x: float,
    y: float,
    width: float,
    height: float,
    layers: Optional[List[str]] = None,
    drill: Optional[float] = None,
) -> Dict[str, Any]:
    """Add a pad to an existing footprint.

    Args:
        path:     Path to a ``.kicad_mod`` file (modified in-place).
        number:   Pad number string (e.g. ``"1"``).
        pad_type: Pad type: ``"smd"``, ``"thru_hole"``, ``"connect"``, or
                  ``"np_thru_hole"``.
        shape:    Pad shape: ``"rect"``, ``"circle"``, ``"oval"``, etc.
        x, y:     Center position in mm.
        width:    Pad width in mm.
        height:   Pad height in mm.
        layers:   Layer list (the usual layers for the pad type by default).
        drill:    Drill diameter in mm for through-hole pads (optional).

    Returns:
        ``{"added": true}`` on success.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_mod"})):
        return _err(err)
    try:
        fp = Footprint.load(path)
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    fp.add_pad(
        number=number,
        pad_type=pad_type,
        shape=shape,
        x=x,
        y=y,
        width=width,
        height=height,
        layers=layers,
        drill=drill or 0.0,
    )
    try:
        _safe_save(fp, path)
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to save footprint: {exc}")

    return _ok({"added": True})


@_tool
def footprint_remove_pad(path: str, number: str) -> Dict[str, Any]:
    """Remove a pad from a footprint by pad number.

    Args:
        path:   Path to a ``.kicad_mod`` file (modified in-place).
        number: Pad number to remove.

    Returns:
        ``{"removed": true}`` on success.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_mod"})):
        return _err(err)
    try:
        fp = Footprint.load(path)
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    removed = fp.remove_pad(number)
    if not removed:
        return _err(f"Pad '{number}' not found")

    try:
        _safe_save(fp, path)
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to save footprint: {exc}")

    return _ok({"removed": True})


@_tool
def footprint_renumber_pads(path: str, start: int = 1) -> Dict[str, Any]:
    """Renumber all pads sequentially starting from *start*.

    Args:
        path:  Path to a ``.kicad_mod`` file (modified in-place).
        start: First pad number (default ``1``).

    Returns:
        ``{"renumbered": N}`` where *N* is the total pad count.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_mod"})):
        return _err(err)
    try:
        fp = Footprint.load(path)
    except Exception as exc:  # noqa: BLE001
        return _err(str(exc))

    fp.renumber_pads(start)
    try:
        _safe_save(fp, path)
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to save footprint: {exc}")

    return _ok({"renumbered": len(fp.pads)})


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
    new, in ``hard_to_read`` which texts and parts lie on top of each other, and in
    ``warnings`` what the user should know.
    If something is not as intended, make a corrected draft.

    Pins are written ``"U1.5"`` or ``"U1.SDA"``.  Lengths are in millimetres and
    y points down.  Leave out what is optional (in brackets) to get KiCad's
    usual choice.

    Schematic actions (each change is an object with ``action`` and these keys):

    * add_symbol: lib_id, near or x and y, [name, value, footprint, fields, rotation, mirror, unit, reference, dnp, sheet].
      ``near`` is the reference of a part; a free place beside it is used.
      ``name`` is a name of your own for the part in later changes, because its reference is only known afterwards.
    * add_block: parts, connections, [near or x and y, sheet].  Draws parts that belong together, such as a regulator
      with its capacitors, and connects them.  Use it instead of add_symbol for more than one part.
      ``parts``: objects with name, lib_id, [value, footprint, fields, unit, reference, dnp].
      ``connections``: objects with pins (``"name.PIN"``, or ``"U1.5"`` for a part that is there), [net].  With net
      they get its power symbol or label; without, the pins are only wired together.
      Places, rotations and wires are chosen for you.  x and y are the upper left corner.
    * edit_symbol: reference, [value, footprint, fields, dnp, new_reference]
    * move_symbol: reference, [x, y, rotation, mirror, unit].  Wires do not follow.
    * connect: pins, [net].  With net, each pin gets that net's power symbol or label. Without, the pins are wired together.
    * add_no_connect: pins
    * add_wire: points (each [x, y] or a pin), [sheet]
    * add_label: text, pin or x and y, [kind (local, global, hierarchical), shape, direction, sheet]
    * add_sheet: name, [file, near or x and y, width, height, sheet].  An empty sheet, with a file of its own.  Later
      changes put parts on it with ``"sheet": "/NAME/"``.  Supplies reach it by themselves, other nets need a
      hierarchical label on it and a pin.
    * add_sheet_pins: sheet, [names, side (left, right)].  Pins for its hierarchical labels, all of them without names.
      Connect one as ``"NAME.LABEL"``, with a net.
    * remove: references and/or ids (of wires, labels and so on)

    Board actions:

    * update_from_schematic: [delete_extra].  Brings in new parts and nets. Must be the only change of its draft.
    * move_footprint: reference, [x, y, rotation, side (front, back)].  Tracks do not follow.
    * add_track: points (each [x, y] or a pad), [layer, net, width]
    * add_via: net, x, y, [diameter, drill]
    * add_footprint: lib_id, x, y, [rotation, side, reference].  For things like test points; parts come from the schematic.
    * add_outline: width, height, [x, y] or points; [corner_radius, replace]
    * fit_enclosure: width, height, [corner_radius, x, y, cutouts, screws, keepouts, replace].  An outline for an
      enclosure.  x and y are the middle of the board, the rest is measured from it.  ``cutouts``: objects with x, y,
      and diameter or width and height.  ``screws``: x, y, screw, [head].  ``keepouts``: x, y, diameter or width and
      height, [side (front, back, both), what].
    * add_mounting_holes: [screw (M2 to M5), positions, inset].  One in each corner without positions.
    * add_zone: net, [layers, points, clearance, min_width, solid, priority].  The whole board without points.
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
    * remove: references and/or ids

    Example: a bypass capacitor next to U3::

        [{"action": "add_symbol", "lib_id": "Device:C", "name": "cap", "near": "U3", "value": "100nF",
          "footprint": "Capacitor_SMD:C_0402_1005Metric"},
         {"action": "connect", "pins": ["cap.1"], "net": "+3V3"},
         {"action": "connect", "pins": ["cap.2"], "net": "GND"}]

    Example: an LED with its resistor on a net LED1::

        [{"action": "add_block",
          "parts": [{"name": "r", "lib_id": "Device:R", "value": "1k"}, {"name": "d", "lib_id": "Device:LED"}],
          "connections": [{"net": "LED1", "pins": ["r.1"]}, {"pins": ["r.2", "d.A"]}, {"net": "GND", "pins": ["d.K"]}]}]

    Args:
        path:    Absolute path of the project, the schematic or one of its sheets, or the board.
        changes: The changes, made in this order.
        nets:    The nets whose connections you mean to change, for example ``["+3V3", "GND"]``, or ``[]`` for none.
                 The draft fails when it would join or leave any other net, so always give it for a schematic.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        return _err(err)
    try:
        return _ok(drafts.make(path, changes, nets).to_dict())
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def block_list(name: str = "", project_path: str = "", whole: bool = False) -> Dict[str, Any]:
    """List circuits that are ready to be drafted, with their values worked out: regulators, USB-C, crystal and more.

    Look here before you draw a usual circuit part by part.  With a name, it
    returns the parameters and ports of that block.

    Args:
        name:         A block from the list.
        project_path: Absolute path of the project, for blocks of its own.
        whole:        Return the block as it is written, as an example for ``block_save``.
    """
    folder = Path(project_path) if project_path else None
    if folder and folder.is_file():
        folder = folder.parent
    try:
        if name:
            return _ok(blocks.written(name, folder) if whole else blocks.get(name, folder).to_dict())
        return _ok([
            {"name": block.name, "title": block.title, "description": block.description, "origin": block.origin}
            for block in blocks.list_blocks(folder)
        ])
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def block_draft(
    path: str, name: str, parameters: Optional[Dict[str, Any]] = None, ports: Optional[Dict[str, str]] = None,
    near: str = "", sheet: str = "",
) -> Dict[str, Any]:
    """Draft a ready circuit from ``block_list``.  The answer is that of ``kicad_draft``, and it is placed the same way.

    ``about`` says which values were assumed or calculated.  Tell the user
    about those that matter, and give parameters for what you know.

    Args:
        path:       Absolute path of the project, the schematic or one of its sheets.
        name:       The block.
        parameters: Values by name, for example ``{"vout": "3.3V", "current": "150mA"}``.
        ports:      Nets of the design by port, for example ``{"VIN": "+5V"}``.
        near:       Reference of a part to put it next to.  Without, it goes where there is room.
        sheet:      The sheet, when the schematic has several.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        return _err(err)
    try:
        changes, about = blocks.expand(
            name, parameters, ports, near=near, sheet=sheet or None, project_dir=find_design(path).folder,
        )
        return _ok(drafts.make(path, changes, blocks.nets_of(changes), about).to_dict())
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


@_tool
def schematic_lint(path: str) -> Dict[str, Any]:
    """Run pure-Python sanity checks on a schematic file.

    Always available (no external tools required).  Call this after every
    schematic mutation to catch the cheap-to-detect mistakes LLMs commonly
    make: parse failures, duplicate references, placeholder references
    (``R?``, ``U?``), missing values, missing footprints.

    Use :func:`schematic_run_erc` for the authoritative KiCad ERC.

    Returns a structured :class:`~kiassist_utils.validation.ValidationReport`
    dict with ``success``, ``error_count``, ``warning_count`` and a list of
    ``issues``.  ``success=False`` indicates the agent should attempt to fix
    the reported errors before reporting completion to the user.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sch"})):
        return _err(err)
    from .validation import schematic_lint as _lint

    try:
        return _ok(_lint(current_file(path)).to_dict())
    except Exception as exc:  # noqa: BLE001
        return _err(f"schematic_lint failed: {exc}")


@_tool
def schematic_run_erc(path: str) -> Dict[str, Any]:
    """Run KiCad's authoritative ERC via ``kicad-cli sch erc``.

    Requires KiCad 7+ to be installed and ``kicad-cli`` on PATH (override
    via the ``KICAD_CLI`` env var).  When the tool is not available the
    returned report has ``available=False``; callers should fall back to
    :func:`schematic_lint`.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_sch"})):
        return _err(err)
    from .validation import run_sch_erc

    try:
        return _ok(run_sch_erc(current_file(path)).to_dict())
    except Exception as exc:  # noqa: BLE001
        return _err(f"schematic_run_erc failed: {exc}")


@_tool
def pcb_run_drc(path: str) -> Dict[str, Any]:
    """Run KiCad's DRC on a board and compare it with its schematic.

    Reports rule violations, connections still to be routed, and where the
    board differs from the schematic next to it: missing or extra parts, wrong
    footprints, nets that do not agree.  ``available`` is false when KiCad is
    not installed.
    """
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_pcb"})):
        return _err(err)
    from .validation import run_pcb_drc

    try:
        return _ok(run_pcb_drc(current_board(path)).to_dict())
    except Exception as exc:  # noqa: BLE001
        return _err(f"pcb_run_drc failed: {exc}")


# ===========================================================================
# 2.6  Reading boards
# ===========================================================================


def _load_board(path: str) -> PCBBoard | Dict[str, Any]:
    """Return the board at *path*, or the error to answer with."""
    if err := _validate_path(path, allowed_extensions=frozenset({".kicad_pcb"})):
        return _err(err)
    try:
        return PCBBoard.load(current_file(path))
    except FileNotFoundError:
        return _err(f"File not found: {path}")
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


@_tool
def pcb_open(path: str) -> Dict[str, Any]:
    """Read a board and return a summary with its nets and parts.

    Args:
        path: Path to a ``.kicad_pcb`` file.

    Returns:
        Dict with ``version``, ``net_count``, ``footprint_count``, ``track_count``, ``via_count``,
        ``layers`` (copper), ``nets`` and ``footprints``.
    """
    board = _load_board(path)
    if isinstance(board, dict):
        return board
    return _ok({
        "path": str(path),
        "version": board.version,
        "net_count": len(board.nets),
        "footprint_count": len(board.footprints),
        "track_count": len(board.tracks),
        "via_count": len(board.vias),
        "layers": board.layers,
        "nets": board.nets,
        "footprints": [_footprint_dict(footprint) for footprint in board.footprints],
    })


@_tool
def pcb_get_layer_stackup(path: str) -> Dict[str, Any]:
    """List the copper layers of a board from front to back.

    Args:
        path: Path to a ``.kicad_pcb`` file.
    """
    board = _load_board(path)
    return board if isinstance(board, dict) else _ok({"layers": board.layers})


@_tool
def pcb_list_nets(path: str) -> Dict[str, Any]:
    """List the names of all nets on a board.

    Args:
        path: Path to a ``.kicad_pcb`` file.
    """
    board = _load_board(path)
    return board if isinstance(board, dict) else _ok(board.nets)


@_tool
def pcb_list_footprints(path: str) -> Dict[str, Any]:
    """List every part on a board with its value, footprint, side and position.

    Args:
        path: Path to a ``.kicad_pcb`` file.
    """
    board = _load_board(path)
    return board if isinstance(board, dict) else _ok([_footprint_dict(fp) for fp in board.footprints])


@_tool
def pcb_get_footprint(path: str, reference: str) -> Dict[str, Any]:
    """Get one part on a board with its pads.

    Args:
        path:      Path to a ``.kicad_pcb`` file.
        reference: Reference designator (e.g. ``"R1"``).

    Returns:
        The part with ``pads``: number, type, shape, position on the board, size and net.
    """
    board = _load_board(path)
    if isinstance(board, dict):
        return board
    footprint = board.get_footprint(reference)
    if footprint is None:
        return _err(f"Footprint '{reference}' not found")
    return _ok({
        **_footprint_dict(footprint),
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
def pcb_list_tracks(path: str, net: str = "") -> Dict[str, Any]:
    """List the tracks of a board, or those of one net.

    Args:
        path: Path to a ``.kicad_pcb`` file.
        net:  Name of a net.

    Returns:
        List of dicts with ``start``, ``end``, ``layer``, ``width``, ``net`` and ``id``.
    """
    board = _load_board(path)
    if isinstance(board, dict):
        return board
    return _ok([
        {
            "start": {"x": track.start.x, "y": track.start.y},
            "end": {"x": track.end.x, "y": track.end.y},
            "layer": track.layer, "width": track.width, "net": track.net, "id": track.uuid,
        }
        for track in board.tracks if not net or track.net == net
    ])


@_tool
def pcb_list_vias(path: str, net: str = "") -> Dict[str, Any]:
    """List the vias of a board, or those of one net.

    Args:
        path: Path to a ``.kicad_pcb`` file.
        net:  Name of a net.

    Returns:
        List of dicts with ``position``, ``drill``, ``size``, ``layer_from``, ``layer_to``, ``net`` and ``id``.
    """
    board = _load_board(path)
    if isinstance(board, dict):
        return board
    return _ok([
        {
            "position": {"x": via.position.x, "y": via.position.y}, "drill": via.drill, "size": via.size,
            "layer_from": via.layer_from, "layer_to": via.layer_to, "net": via.net, "id": via.uuid,
        }
        for via in board.vias if not net or via.net == net
    ])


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
            words, path, max_price=max_price, quantity=quantity, order=order, limit=limit,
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
        result = import_by_part(mpn=mpn, spn=spn, lcsc=lcsc)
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
        return _err(f"{exc} Nothing was saved. The user can save it anyway in KiAssist's importer.")
    except (KiCadError, OSError) as exc:
        return _err(f"part_import could not save the part: {exc}")
    payload["warnings"].extend(saved.warnings)
    payload.update({key: value for key, value in {
        "lib_id": saved.symbol, "symbol_path": saved.symbol_path, "footprint": saved.footprint,
        "footprint_path": saved.footprint_path, "model_paths": saved.model_paths,
    }.items() if value})
    return _ok(payload)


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
        and default footprint).  ``libraries`` lists libraries whose own name
        or description matches.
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
    # Next to the parts themselves, a few libraries are enough.
    return _ok({"found": parts, "libraries": libraries[:5] if parts else libraries})


@_tool
def project_get_context(project_path: str) -> Dict[str, Any]:
    """Get a project summary: schematics, libraries, BOM, and design rules.

    Args:
        project_path: Path to the ``.kicad_pro`` project file or project
                      directory.

    Returns:
        Dict with lists of schematic symbols, symbol/footprint library paths,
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

    schematics = list(project_dir.rglob("*.kicad_sch"))

    bom: List[Dict[str, Any]] = []
    for sch_path in schematics:
        try:
            sch = Schematic.load(current_file(sch_path))
            for sym in sch.symbols:
                bom.append(
                    {
                        "reference": sym.reference,
                        "value": sym.value,
                        "footprint": sym.footprint,
                        "schematic": str(sch_path),
                    }
                )
        except Exception:  # noqa: BLE001
            pass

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
        Dict with ``content`` (the Markdown text) or an error if the file
        does not exist.
    """
    if err := _validate_path(project_path):
        return _err(err)
    mem = ProjectMemory(project_path)
    try:
        content = mem.read()
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to read KIASSIST.md: {exc}")
    if content is None:
        return _err("KIASSIST.md not found.  Use project_write_memory to create it.")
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
        if reference not in circuit.parts:
            return _err(f"There is no part {reference}.")
        return _ok({"reference": reference, "pins": pinout(circuit.parts[reference], circuit)})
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
        to_hz:        Last frequency of ``ac``.
        leave_out:    Parts to simulate without.
        ideal_opamps: Op-amps to put an ideal one in for.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN):
        return _err(err)
    try:
        return _ok(simulate(
            path, analysis, probes or (), sources=sources, time=time, from_hz=from_hz, to_hz=to_hz,
            leave_out=leave_out or (), ideal_opamps=ideal_opamps or (),
        ))
    except KiCadError as exc:
        return _err(str(exc))


@_tool
def design_firmware_pins(path: str, firmware: str, reference: str = "") -> Dict[str, Any]:
    """Compare the pins a firmware uses with what the schematic connects to them.

    Reads .ioc files of STM32CubeMX, devicetrees, sdkconfig, and pin constants in C, C++, Arduino and MicroPython
    code.  ``wrong`` needs a change in one of the two: ask the user which one is right.  Look at ``unclear`` yourself.
    ``not_understood`` and ``connected_but_not_in_the_firmware`` were not compared, so say that too.

    Args:
        path:      Absolute path of the project, schematic or board.
        firmware:  Absolute path of the folder with the firmware, or of one of its files.
        reference: The controller, if there are several, for example ``U1``.
    """
    if err := _validate_path(path, allowed_extensions=_DESIGN) or _validate_path(firmware):
        return _err(err)
    if not Path(firmware).expanduser().is_absolute():
        return _err("Give the absolute path of the firmware.")
    try:
        return _ok(firmware_check(read_circuit(path), firmware, reference))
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
        return _ok(read_bom(path, boards, prices=prices).to_dict())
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
        bom = read_bom(path, boards, prices=True) if boards else None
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

    Args:
        source:       A part of the project such as ``U1``, a web address, the path of a PDF, or the id of a
                      datasheet that was read before.
        project_path: Absolute path of the project. Needed for a part.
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
    * rc_filter: frequency, or r and c [at, c_series, c_tolerance]
    * lc_filter: frequency with one of l, c, impedance; or l and c [c_series, c_tolerance]
    * led_resistor: supply, vf, current [leds, vf_min, vf_max]; or resistance instead of current
    * pull_up: voltage, speed, capacitance (I2C) [rise_time, sink_current, low_voltage, resistance]
    * crystal_load: load, stray [c]
    * parallel, series: value [existing], or values
    * nearest: value [series]
    * trace_width: current or width [temperature_rise, thickness, layer, length, ambient]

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
    """Search the web for technical information.

    Use this tool when the user asks about specific electronic components,
    datasheets, PCB design techniques, product comparisons, or any other
    technical topic that requires up-to-date information from the internet.

    Args:
        query: Search query.  Be specific and include relevant technical
               terms (e.g. ``"TXS0108E 8-channel level shifter datasheet"``).

    Returns:
        Dict with a ``data`` list of result entries (``title``, ``url``,
        ``snippet``).
    """
    if not query or not query.strip():
        return _err("Empty search query.")
    try:
        from .web_search import web_search as _web_search
        results = _web_search(query)
    except Exception as exc:  # noqa: BLE001
        return _err(f"Web search failed: {exc}")
    return _ok(results)


# ===========================================================================
# In-process call entry point
# ===========================================================================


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
    raw = await mcp.call_tool(tool_name, args)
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
    placing a draft has to name its changes there.  They search the web
    themselves, and get pictures as pictures.
    """
    for name in ("web_search", "kicad_place", "kicad_picture", "datasheet_read"):
        mcp.remove_tool(name)
    mcp.add_tool(_place_as_shown, name="kicad_place", annotations=ToolAnnotations(**annotations("kicad_place")))
    for tool in (kicad_picture, datasheet_read):
        mcp.add_tool(_with_pictures(tool), annotations=ToolAnnotations(**annotations(tool.__name__)), structured_output=False)
    return mcp


def main() -> None:
    """Run the KiAssist MCP server on stdio."""
    serve_other_agents().run(transport="stdio")


if __name__ == "__main__":
    main()
