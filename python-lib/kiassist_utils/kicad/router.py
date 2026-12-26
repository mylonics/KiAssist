"""Route a board with KiCadRoutingTools, and keep only what KiCad's DRC accepts.

The router is a program of its own (:mod:`~kiassist_utils.kicad.router_install`)
that reads a board file and writes another one.  It gets a copy in which the
copper of the user is locked.  Only what it adds comes back, as ordinary tracks,
vias and copper areas in the draft; nothing of the user's is moved or removed.

The router checks its work with its own idea of the rules, which is not quite
KiCad's.  So KiCad has the last word: connections that bring new DRC errors are
taken out again and reported as open.
"""

from __future__ import annotations

import glob
import json
import logging
import re
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from ..kicad_parser.pcb import PCBBoard
from ..kicad_parser.sexpr import SExpr, parse
from ..progress import say
from .board_making import add_zone
from .changeset import Snapshot, take_snapshot
from .checks import UNCONNECTED, Issue, new_and_fixed, open_connections, run_checks
from .circuit import reference_key
from .geometry import MM, item_box
from .router_install import ROUTER_NAME, Router, find_router, run_program
from .schematic_edits import EditError

__all__ = ["route"]

logger = logging.getLogger(__name__)

_TIMEOUT_S = 900.0
#: DRC runs to get rid of what breaks the rules.
_ROUNDS = 5

# From kiapi's DrcErrorType.
_FEW_SPOKES, _LOOSE_VIA, _LOOSE_TRACK = 11, 12, 13

#: Keeps the router from putting vias into pads, which board makers charge extra for.
_VIA_TO_PAD_MM = 0.1

_UUID = re.compile(r'\(uuid "([^"]+)"\)')

_Place = Tuple[int, int, Any]  #: x, y and layer


@dataclass
class _Copper:
    """What the router added, as its file says it.  Lengths in millimetres."""

    tracks: List[Any] = field(default_factory=list)
    vias: List[Any] = field(default_factory=list)
    zones: List[Dict[str, Any]] = field(default_factory=list)


def route(board: Any, layer_of: Callable[[str], Any], nets: Sequence[str], notes: List[str]) -> str:
    """Route *nets* of *board*, or all that is open, and return a sentence about it.

    Args:
        board:    The ``kipy`` board of a draft.
        layer_of: Gives the ``kipy`` layer for a name such as ``"F.Cu"``.
        nets:     Full names of nets.  Empty for the whole board.
        notes:    Gets what the user should know.
    """
    router = find_router()
    if router is None:
        raise EditError(
            f"KiAssist routes with {ROUTER_NAME}, a separate free program that is not installed yet. "
            "The tool router_install downloads it after the user has agreed."
        )
    _can_be_routed(board)
    board.save()
    file = Path(board.document.project.path, board.document.board_filename)
    project = file.with_suffix(".kicad_pro")
    if not project.is_file():
        raise EditError("This board has no project, and the rules for routing are in it. Save it in KiCad first.")

    old = take_snapshot(board)
    known = run_checks(board, old)
    already_open = open_connections(known, old)
    if not already_open or nets and not set(nets) & already_open.keys():
        raise EditError("There is nothing to route: " + (
            f"{', '.join(nets)} {'is' if len(nets) == 1 else 'are'} connected already." if nets and already_open
            else "every connection of the board is made."
        ))
    limits = json.loads(project.read_text(encoding="utf-8")).get("board", {}).get("design_settings", {}).get("rules", {})
    open_now = sum(count for net, count in already_open.items() if not nets or net in nets)
    say(f"Routing {_number(open_now, 'connection')}")
    with tempfile.TemporaryDirectory(prefix="kiassist-route-", ignore_cleanup_errors=True) as folder:
        added = _run_router(router, file, Path(folder).resolve(), nets)
    if not (added.tracks or added.vias or added.zones):
        raise EditError("The router found no way for any of these connections. Move parts apart, or allow more layers.")

    say("Checking what the router did")
    pieces = _put_on_board(board, layer_of, added, limits, notes)
    issues, snapshot = _take_out_what_breaks_rules(board, pieces, known, old)
    return _describe(board, pieces, nets, already_open, open_connections(issues, snapshot), notes)


def _can_be_routed(board: Any) -> None:
    edge = _outline(board)
    if edge is None:
        raise EditError("The board has no outline yet. Draw it first, the router has to stay inside.")
    outside = sorted({
        footprint.reference_field.text.value or "?"
        for footprint in board.get_footprints()
        for pad in footprint.definition.pads
        if pad.net.name and not (edge.left <= pad.position.x <= edge.right and edge.top <= pad.position.y <= edge.bottom)
    }, key=reference_key)
    if outside:
        raise EditError(
            f"{', '.join(outside[:15])}{' and more' if len(outside) > 15 else ''} "
            f"{'is' if len(outside) == 1 else 'are'} outside the board. Place the parts first."
        )


def _outline(board: Any) -> Any:
    from .board_making import _outline_box, _outline_shapes

    return _outline_box(_outline_shapes(board))


# ------------------------------------------------------------ the program


def _run_router(router: Router, file: Path, folder: Path, nets: Sequence[str]) -> _Copper:
    given, result, log = folder / "board.kicad_pcb", folder / "routed.kicad_pcb", folder / "router.log"
    text = file.read_text(encoding="utf-8")
    given.write_text(_with_locked_copper(text), encoding="utf-8")
    settings = json.loads(file.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
    settings["kicad_routing_tools"] = {"same_net_pad_clearance": _VIA_TO_PAD_MM}
    given.with_suffix(".kicad_pro").write_text(json.dumps(settings), encoding="utf-8")
    rules = file.with_suffix(".kicad_dru")
    if rules.is_file():
        given.with_suffix(".kicad_dru").write_bytes(rules.read_bytes())

    python = str(router.python)
    if nets:
        command = [
            python, str(router.scripts / "route.py"), str(given), str(result), "--escalation", "board",
            "--keep-input-copper", "--no-fix-drc-settings", "--nets", *(glob.escape(net) for net in nets),
        ]
    else:
        command = [
            python, str(router.scripts / "autoroute.py"), "--board-rules", "--keep-placement", str(given), str(result),
        ]
    try:
        code = run_program(command, log=log, folder=folder, timeout_s=_TIMEOUT_S)
    except TimeoutError:
        raise EditError(
            f"The router did not finish within {_TIMEOUT_S / 60:g} minutes. Route some nets first, with nets."
        ) from None
    if not result.is_file():
        logger.warning("The router ended with %s: %s", code, log.read_text(encoding="utf-8", errors="replace")[-3000:])
        raise EditError("The router gave no result for this board. The log of KiAssist has what it said.")
    return _read_added(result, set(_UUID.findall(text)))


def _nodes(tree: SExpr, tag: str, deep: bool = False) -> Iterable[List[SExpr]]:
    for child in tree if isinstance(tree, list) else ():
        if isinstance(child, list) and child:
            if child[0] == tag:
                yield child
            elif deep:
                yield from _nodes(child, tag, True)


def _with_locked_copper(text: str) -> str:
    """Lock every track and via in a board file that KiCad has just written."""
    def locked(block: "re.Match[str]") -> str:
        return block[0] if "(locked yes)" in block[0] else f"{block[1]}\n\t\t(locked yes)\n\t)"

    return re.sub(r"^(\t\((?:segment|arc|via)\n.*?)\n\t\)$", locked, text, flags=re.MULTILINE | re.DOTALL)


def _read_added(result: Path, before: Set[str]) -> _Copper:
    tree = parse(result.read_text(encoding="utf-8"))
    read = PCBBoard._from_tree(tree)
    found = _Copper(
        [track for track in read.tracks if track.uuid not in before], [via for via in read.vias if via.uuid not in before],
    )
    for node in _nodes(tree, "zone"):
        parts = {str(part[0]): part for part in node if isinstance(part, list) and part}
        if str(parts.get("uuid", ["", ""])[1]) in before or "keepout" in parts or "polygon" not in parts:
            continue
        connect = next(_nodes(parts.get("connect_pads", []), "clearance"), ["", 0.2])
        found.zones.append({
            "net": str(parts["net"][-1]) if "net" in parts else "",
            "layers": [str(name) for name in (parts.get("layer") or parts.get("layers") or [""])[1:]],
            "points": [[float(p[1]), float(p[2])] for p in _nodes(parts["polygon"], "xy", deep=True)],
            "clearance": float(connect[1]), "min_width": float(parts.get("min_thickness", ["", 0.1])[1]),
            "priority": int(parts.get("priority", ["", 0])[1]),
        })
    return found


# ------------------------------------------------------------ on the board


@dataclass
class _Pieces:
    """What the router added and is still there, by the id KiCad gave it."""

    tracks: Dict[str, Any] = field(default_factory=dict)
    vias: Dict[str, Any] = field(default_factory=dict)
    areas: List[str] = field(default_factory=list)
    #: The copper areas join pads all around, because thermal spokes do not fit.
    solid: bool = False
    #: Nets with connections that were taken out again.
    taken_out: Set[str] = field(default_factory=set)


def _put_on_board(
    board: Any, layer_of: Callable[[str], Any], added: _Copper, limits: Dict[str, Any], notes: List[str],
) -> _Pieces:
    from kipy.board_types import Track, Via
    from kipy.geometry import Vector2

    nets = {net.name: net for net in board.get_nets()}
    pieces, items = _Pieces(), []
    for one in added.tracks:
        track = Track()
        track.start, track.end = _point(one.start, Vector2), _point(one.end, Vector2)
        track.width, track.layer, track.net = round(one.width * MM), layer_of(one.layer), nets[one.net]
        items.append(track)
    # The router goes below the board's smallest hole where it is tight.
    hole = float(limits.get("min_through_hole_diameter") or 0)
    ring = float(limits.get("min_via_annular_width") or 0)
    for one in added.vias:
        via = Via()
        drill = max(one.drill, hole)
        size = max(one.size, float(limits.get("min_via_diameter") or 0), drill + 2 * ring)
        via.position, via.net = _point(one.position, Vector2), nets[one.net]
        via.diameter, via.drill_diameter = round(size * MM), round(drill * MM)
        items.append(via)
    for item in board.create_items(items) if items else ():
        (pieces.vias if type(item).__name__ == "Via" else pieces.tracks)[item.id.value] = item
    if missing := len(items) - len(pieces.tracks) - len(pieces.vias):
        logger.warning("KiCad did not take %d of the routed items.", missing)

    for zone in sorted(added.zones, key=lambda zone: zone["priority"]):
        try:
            # The router counts on copper this narrow between its tracks.
            add_zone(
                board, nets[zone["net"]], [layer_of(name) for name in zone["layers"]], zone["points"],
                clearance=zone["clearance"], min_width=zone["min_width"], priority=zone["priority"] or None,
            )
        except (EditError, KeyError) as exc:
            notes.append(f"The copper area for {zone['net'] or 'no net'} that the router wanted was left out: {exc}")
            continue
        pieces.areas.append(f"{zone['net']} on {', '.join(zone['layers'])}")
    return pieces


def _point(position: Any, vector: Any) -> Any:
    return vector.from_xy(round(position.x * MM), round(position.y * MM))


def _refill(board: Any) -> None:
    if any(not zone.is_rule_area() for zone in board.get_zones()):
        board.refill_zones(max_poll_seconds=120, poll_interval_seconds=0.05)


def _take_out_what_breaks_rules(
    board: Any, pieces: _Pieces, known: List[Issue], before: Snapshot,
) -> Tuple[List[Issue], Snapshot]:
    """Remove routed connections until they bring no new DRC errors.

    Returns the findings that are left, and the board they belong to.
    """
    old_zones = {item.id for item in before.values() if item.kind == "Zone"}
    round_ = 0
    while True:
        _refill(board)
        snapshot = take_snapshot(board)
        issues = run_checks(board, snapshot)
        new = new_and_fixed(known, issues)[0]
        zones = {item.id: item.wrapper for item in snapshot.values() if item.kind == "Zone" and item.id not in old_zones}
        if not pieces.solid and any(i.key[0] in (_FEW_SPOKES, UNCONNECTED) and zones.keys() & set(i.ids) for i in new):
            _join_all_around(board, zones.values())
            pieces.solid = True
            continue
        round_ += 1
        guilty = _guilty(new, pieces)
        if not guilty or round_ > _ROUNDS:
            return issues, snapshot
        gone: Set[str] = set()
        chains = _Chains(board, pieces)
        for kind, ids in guilty:
            if kind == _LOOSE_VIA:
                gone |= ids  # the tracks at it may be good without it
            elif not gone & ids:  # of two that are too close, one is enough
                gone |= min((chains.around(one) for one in ids), key=len)
        items = [*pieces.tracks.items(), *pieces.vias.items()]
        pieces.taken_out |= {item.net.name for id_, item in items if id_ in gone}
        board.remove_items([item for id_, item in items if id_ in gone])
        pieces.tracks = {id_: item for id_, item in pieces.tracks.items() if id_ not in gone}
        pieces.vias = {id_: item for id_, item in pieces.vias.items() if id_ not in gone}


def _join_all_around(board: Any, zones: Iterable[Any]) -> None:
    from kipy.proto.board.board_types_pb2 import ZoneConnectionStyle

    for zone in zones:
        zone.connection.zone_connection = ZoneConnectionStyle.ZCS_FULL
        board.update_items(zone)


def _guilty(issues: Iterable[Issue], pieces: _Pieces) -> List[Tuple[int, Set[str]]]:
    """Return the kind and the routed items of each finding that must not stay."""
    routed = pieces.tracks.keys() | pieces.vias.keys()
    return [
        (issue.key[0], ids) for issue in issues
        if (issue.severity == "error" and issue.key[0] != UNCONNECTED or issue.key[0] in (_LOOSE_VIA, _LOOSE_TRACK))
        and (ids := set(issue.ids) & routed)
    ]


class _Chains:
    """Finds the whole connection that a track or via is part of.

    Taking out one piece of a connection leaves two loose ends.  So all of it
    goes, up to the next pad or the next place where it branches.
    """

    def __init__(self, board: Any, pieces: _Pieces) -> None:
        self._tracks, self._vias = pieces.tracks, pieces.vias
        self._at: Dict[_Place, Set[str]] = defaultdict(set)
        self._via_at: Dict[Tuple[int, int], str] = {
            (via.position.x, via.position.y): id_ for id_, via in pieces.vias.items()
        }
        for id_, track in pieces.tracks.items():
            for place in self._ends(track):
                self._at[place].add(id_)
        self._pads = defaultdict(list)
        for footprint in board.get_footprints():
            for pad in footprint.definition.pads:
                if pad.net.name and (box := item_box(pad)):
                    self._pads[pad.net.name].append(box)

    @staticmethod
    def _ends(track: Any) -> Tuple[_Place, _Place]:
        return (track.start.x, track.start.y, track.layer), (track.end.x, track.end.y, track.layer)

    def _in_pad(self, net: str, place: Sequence[int]) -> bool:
        return any(
            box.left <= place[0] <= box.right and box.top <= place[1] <= box.bottom for box in self._pads.get(net, ())
        )

    def _joined(self, id_: str) -> List[Set[str]]:
        """Return what is connected at each end of a track, or to a via."""
        if id_ in self._vias:
            x, y = self._vias[id_].position.x, self._vias[id_].position.y
            return [{other for place, ids in self._at.items() if place[:2] == (x, y) for other in ids}]
        found = []
        for place in self._ends(self._tracks[id_]):
            via = self._via_at.get(place[:2])
            found.append(({via} if via else self._at[place]) - {id_})
        return found

    def around(self, start: str) -> Set[str]:
        found, waiting = {start}, [start]
        while waiting:
            id_ = waiting.pop()
            is_via = id_ in self._vias
            net = (self._vias if is_via else self._tracks)[id_].net.name
            places = [None] if is_via else self._ends(self._tracks[id_])
            for place, others in zip(places, self._joined(id_)):
                # A via that has to go takes everything with it that ends there.
                through = id_ == start if is_via else len(others) == 1 and not self._in_pad(net, place)
                if is_via and not through:
                    through = len(others) <= 2 and not self._in_pad(net, (self._vias[id_].position.x, self._vias[id_].position.y))
                if not through:
                    continue
                for other in others - found:
                    if other in self._vias and len(self._joined(other)[0]) > 2:
                        continue  # a branch: the other connections still need this via
                    found.add(other)
                    waiting.append(other)
        return found


# ------------------------------------------------------------------ words


def _describe(
    board: Any, pieces: _Pieces, nets: Sequence[str], before: "Counter[str]", after: "Counter[str]", notes: List[str],
) -> str:
    if not (pieces.tracks or pieces.vias or pieces.areas):
        raise EditError("Nothing that the router found keeps the rules of this board.")
    wanted = {net: count for net, count in before.items() if not nets or net in nets}
    left = {net: after[net] for net in sorted(after) if not nets or net in nets}
    if left:
        shown = ", ".join(f"{net} ({count})" if count > 1 else net for net, count in list(left.items())[:20])
        reason = " Some were routed, but broke the rules of the board or led nowhere, and were taken out again." if pieces.taken_out & left.keys() else ""
        number = sum(left.values())
        notes.append(
            f"{number} connection{'s are' if number > 1 else ' is'} still open: {shown}"
            f"{' and more' if len(left) > 20 else ''}.{reason}"
        )
    if pieces.areas:
        spokes = " They join pads all around, without thermal spokes, which makes soldering by hand harder." if pieces.solid else ""
        notes.append(f"The router added copper areas: {'; '.join(pieces.areas)}.{spokes}")
    parts = [_number(len(pieces.tracks), "track piece"), _number(len(pieces.vias), "via")]
    if pieces.areas:
        parts.append(_number(len(pieces.areas), "copper area"))
    made = sum(wanted.values()) - sum(left.values())
    what = "the board" if not nets else ", ".join(nets[:10]) + (f" and {len(nets) - 10} more nets" if len(nets) > 10 else "")
    return f"Route {what} with {', '.join(parts)}: {made} of {sum(wanted.values())} open connections made"


def _number(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"
