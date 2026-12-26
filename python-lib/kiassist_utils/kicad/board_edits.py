"""The edits a model can ask for on a board.

They work like the ones in :mod:`~kiassist_utils.kicad.schematic_edits`: small
dictionaries, made one after the other on a copy of the board.  Positions are
in millimetres from the corner of the page, as KiCad shows them.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from ..cancellation import Cancelled, is_cancelled
from ..kicad_parser.models import Position
from ..kicad_parser.pcb import PCBBoard, PCBFootprint
from .arrange import EDGES, arrange
from .board_making import add_keepout, add_mounting_holes, add_outline, add_zone, fit_enclosure, parts_outside
from .board_rules import RULE_EDITS, RuleEditor
from .board_space import free_space
from .board_texts import add_text
from .changeset import sheet_key
from .circuit import reference_key
from .design_setup import TITLE_EDIT, set_copper_layers, set_titles
from .geometry import MM, mm
from .own_copper import own_copper
from .reference_texts import place_references
from .repeat_layout import repeat_layout
from .router import route
from .schematic_edits import EditError, check_edit
from .session import KiCadError
from .stitching import stitch_vias

#: ``action: (required, optional)`` keys.
EDITS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "move_footprint": ((), ("reference", "references", "x", "y", "dx", "dy", "near", "rotation", "side")),
    "arrange": ((), ("references", "edges", "spacing", "fixed")),
    "lock": (("references",), ("locked",)),
    "place_references": ((), ("references",)),
    "add_footprint": (("lib_id",), ("x", "y", "near", "rotation", "side", "reference")),
    "add_track": (("points",), ("layer", "net", "width")),
    "set_track_width": (("width",), ("nets", "ids")),
    "add_via": (("net", "x", "y"), ("diameter", "drill")),
    "stitch_vias": (("net",), ("spacing", "x", "y", "width", "height", "diameter", "drill")),
    "add_text": (("text",), ("x", "y", "near", "layer", "side", "size", "rotation")),
    "add_outline": ((), ("width", "height", "x", "y", "corner_radius", "replace", "points")),
    "fit_enclosure": (("width", "height"), ("corner_radius", "x", "y", "cutouts", "screws", "keepouts", "replace")),
    "add_mounting_holes": ((), ("screw", "diameter", "positions", "inset")),
    "add_zone": (("net",), ("layers", "points", "clearance", "min_width", "solid", "priority")),
    "add_keepout": ((), ("points", "x", "y", "width", "height", "layers", "no", "name")),
    "repeat_layout": (("source",), ("targets", "dx", "dy")),
    "route": ((), ("nets",)),
    "remove": ((), ("references", "ids", "tracks_of")),
    "set_copper_layers": (("count",), ()),
    **TITLE_EDIT,
    **RULE_EDITS,
}

#: Brings a board in line with its schematic.  KiCad does it itself, so it comes
#: before all other changes of a draft.
SYNC = "update_from_schematic"
_SYNC_EDIT = {SYNC: ((), ("delete_extra", "keep_footprints"))}

_SIDES = ("front", "back")
_OUTLINES = ("add_outline", "fit_enclosure")
#: How much farther from its pin, or from the part it goes near to, a part may go to keep clear of tracks.
_DETOUR_MM, _DETOUR_AT_PART_MM = 1.0, 3.0
#: How many capacitors are named with their pins.
_SHOWN = 40


class BoardEditor:
    """Makes edits on the copy of a board that is open without a window."""

    def __init__(self, board: Any, open_in_editor: bool = False) -> None:
        """Change *board*.  With *open_in_editor* the changes will go into a board that is open in KiCad."""
        self._board = board
        self._open_in_editor = open_in_editor
        #: Things the user should know that are not errors.
        self.notes: List[str] = []
        #: The parts that a change of this draft put somewhere, and if the board had no outline before it.
        self._moved: Set[str] = set()
        self._was_empty = False
        #: Those that were placed one by one, whose references are looked at in the end.
        self._placed: Set[str] = set()
        self._forget()
        rules = RuleEditor(board, self._net, self.notes)
        self._handlers: Dict[str, Callable[..., str]] = {
            name: getattr(rules, name) if name in RULE_EDITS else getattr(self, f"_{name}") for name in EDITS
        }

    def run(self, edits: Sequence[Dict[str, Any]], first: int = 1) -> List[str]:
        """Make *edits* in order and return a sentence for each.  Errors count them from *first*."""
        from kipy.errors import KiCadError as KipyError

        done: List[str] = []
        last_placed = 0
        outlined = not any(edit.get("action") in _OUTLINES for edit in edits if isinstance(edit, dict)) or bool(self._board_now().outline)
        for number, edit in enumerate(edits, start=first):
            if is_cancelled():
                raise Cancelled("Stopped by the user.")
            try:
                arguments, placed = check_edit(edit, EDITS), len(self._placed)
                done.append(self._handlers[edit["action"]](**arguments))
                last_placed = len(done) - 1 if len(self._placed) > placed else last_placed
            except (EditError, KipyError) as exc:
                action = edit.get("action", "?") if isinstance(edit, dict) else "?"
                reason = getattr(exc, "raw_message", "") or str(exc)
                raise EditError(f"Change {number} ({action}): {reason}") from None
            if edit["action"] != "move_footprint":
                self._forget()
            if edit["action"] in _OUTLINES:
                self._was_empty |= not outlined
        # Often the parts are moved into a new outline by the changes after it.
        if any(edit["action"] in _OUTLINES for edit in edits) and (outside := parts_outside(self._board)):
            self.notes.append(outside)
        if self._placed and not any(edit["action"] == "place_references" for edit in edits):
            # Nobody chooses a place for the text, and it is often on top of something then.
            moved, covered = place_references(
                self._board, self._board_now(), self._placed, along_parts=self._open_in_editor, only_covered=True,
            )
            self._note_covered(covered)
            if moved:
                self._forget()
            if moved := [name for name in moved if name not in covered]:
                one = len(moved) == 1
                done[last_placed] += (
                    f". The reference{'' if one else 's'} of {', '.join(sorted(moved, key=reference_key))} "
                    f"go{'es' if one else ''} where {'it' if one else 'they'} can be read"
                )
        return done

    # ---------------------------------------------------------- what is known

    # Asking KiCad for all parts or tracks, and reading the whole board, takes a
    # part of a second each on a large board, and often many parts move at once.
    # So the answers are kept, moves are followed, and any other change ends them.

    def _forget(self) -> None:
        self._parts: Optional[List[Any]] = None
        self._ends: Optional[Counter[Tuple[int, int]]] = None
        self._read: Optional[PCBBoard] = None

    def _footprints(self) -> List[Any]:
        if self._parts is None:
            self._parts = list(self._board.get_footprints())
        return self._parts

    def _board_now(self) -> PCBBoard:
        """Return the board with the changes made until now."""
        if self._read is None:
            self._read = PCBBoard.from_text(self._board.get_as_string(), fills=False)
        return self._read

    def _follow(self, footprint: Any) -> None:
        """Take over where *footprint* is after it was moved."""
        if self._parts is not None:
            self._parts = [footprint if part.id.value == footprint.id.value else part for part in self._parts]
        if self._read is None:
            return
        parts, uuid = self._read.footprints, footprint.id.value
        number = next((n for n, part in enumerate(parts) if part.uuid == uuid), None)
        if number is None or parts[number].has_areas:
            self._read = None
            return
        parts[number] = parts[number].moved(
            Position(footprint.position.x / MM, footprint.position.y / MM, footprint.orientation.degrees),
            "B.Cu" if _side(footprint) == "back" else "F.Cu",
        )

    # ------------------------------------------------------------- finding

    def _footprint(self, reference: str) -> Any:
        footprints = self._footprints()
        found = [f for f in footprints if _reference(f) == reference]
        if len(found) > 1:
            raise EditError(f"The board has {len(found)} footprints called {reference}.")
        if found:
            return found[0]
        prefix = reference_key(reference)[0]
        close = sorted({_reference(f) for f in footprints if reference_key(_reference(f))[0] == prefix}, key=reference_key)
        hint = f" Parts with that prefix: {', '.join(close[:30])}." if close else ""
        raise EditError(
            f"There is no part {reference!r} on the board.{hint} A part that is only in the schematic "
            f"comes onto the board with the action {SYNC}."
        )

    def _pad(self, name: str) -> Any:
        """Resolve ``"U1.5"``."""
        reference, dot, number = name.replace(":", ".").rpartition(".")
        if not dot:
            raise EditError(f'Write a pad as REFERENCE.PAD, for example "U1.5", not {name!r}.')
        pads = self._footprint(reference).definition.pads
        found = [pad for pad in pads if pad.number == number]
        if not found:
            numbers = ", ".join(dict.fromkeys(pad.number for pad in pads if pad.number))
            raise EditError(f"{reference} has no pad {number!r}. Its pads are {numbers[:400]}.")
        return found[0]

    def _net(self, name: str) -> Any:
        nets = {net.name: net for net in self._board.get_nets() if net.name}
        # Local nets are listed with their sheet in front.
        for candidate in (name, f"/{name}"):
            if candidate in nets:
                return nets[candidate]
        close = [n for n in nets if name.lower().strip("/") in n.lower()]
        hint = f" Did you mean {', '.join(sorted(close)[:10])}?" if close else ""
        raise EditError(f"The board has no net {name!r}.{hint}")

    def _layer(self, name: str) -> Any:
        from kipy.util.board_layer import canonical_name, is_copper_layer

        copper = {canonical_name(layer): layer for layer in self._board.get_enabled_layers() if is_copper_layer(layer)}
        if name not in copper:
            # Only a name that the user gave a layer has to be asked for, one by one.
            copper.update({self._board.get_layer_name(layer): layer for layer in copper.values()})
        if name not in copper:
            raise EditError(f"There is no copper layer {name!r}. Use one of {', '.join(dict.fromkeys(copper))}.")
        return copper[name]

    def _net_class(self, net: Any) -> Any:
        return self._board.get_netclass_for_nets(net).get(net.name)

    # --------------------------------------------------------------- edits

    def _move_footprint(
        self, reference: str = "", references: Sequence[str] = (), x: Optional[float] = None, y: Optional[float] = None,
        dx: Optional[float] = None, dy: Optional[float] = None, near: str = "", rotation: Optional[float] = None,
        side: Optional[str] = None,
    ) -> str:
        from kipy.geometry import Angle, Vector2

        if bool(reference) == bool(references) or isinstance(references, str):
            raise EditError('Say which part with reference, or which parts with references, for example ["U1", "C3"].')
        by_how_much = dx is not None or dy is not None
        if by_how_much and (x is not None or y is not None or near):
            raise EditError("Give dx and dy, or where the part goes, not both.")
        if references and (not by_how_much or rotation is not None or side is not None):
            raise EditError("Several parts are moved together, by dx and dy in mm. Give each one its own place with reference.")
        if references or by_how_much and rotation is None and side is None:
            return self._move_together(references or [reference], _number(dx or 0, "dx"), _number(dy or 0, "dy"))
        if x is None and y is None and rotation is None and side is None and not near:
            raise EditError("Nothing to change was given.")
        footprint = self._footprint(reference)
        _check_locked([footprint])
        if by_how_much:
            x, y = footprint.position.x / MM + _number(dx or 0, "dx"), footprint.position.y / MM + _number(dy or 0, "dy")
        beside = ""
        if near:
            x, y, rotation, side, beside = self._free_place(near, reference, reference, x, y, rotation, side)
        attached = self._attached(footprint)
        if side is not None and side != _side(footprint):
            _check_side(side)
            footprint = (self._board.flip_items(footprint) or [footprint])[0]
        if x is not None or y is not None:
            old = footprint.position
            footprint.position = Vector2.from_xy(
                round(x * MM) if x is not None else old.x, round(y * MM) if y is not None else old.y,
            )
        if rotation is not None:
            footprint.orientation = Angle.from_degrees(rotation)
        now = (self._board.update_items(footprint) or [footprint])[0]
        self._follow(now)
        self._moved.add(now.id.value)
        if x is not None or y is not None:
            self._placed.add(now.id.value)
        if attached:
            ends = "1 track end" if attached == 1 else f"{attached} track ends"
            self.notes.append(f"Tracks do not follow {reference}; {ends} stayed where its pads were.")
        turned = f", turned to {now.orientation.degrees:g}°" if rotation is not None else ""
        flipped = f", on the {_side(now)}" if side is not None else ""
        return f"Move {reference} to {mm(now.position.x)}, {mm(now.position.y)}{turned}{flipped}{beside}"

    def _move_together(self, references: Sequence[str], dx: float, dy: float) -> str:
        """Move parts by the same distance, with the tracks and vias that lead to nothing else."""
        from kipy.geometry import Vector2

        parts = [self._footprint(str(reference)) for reference in dict.fromkeys(references)]
        _check_locked(parts)
        if not dx and not dy:
            raise EditError("dx and dy are both 0.")
        by = Vector2.from_xy(round(dx * MM), round(dy * MM))
        moving = {part.id.value for part in parts}
        own = own_copper(self._board_now(), moving)
        tracks = [track for track in self._board.get_tracks() if track.id.value in own]
        vias = [via for via in self._board.get_vias() if via.id.value in own]
        copper = [*tracks, *vias]
        _check_locked(copper)
        ends = sum(self._attached(part) for part in parts)
        spots = {(pad.position.x, pad.position.y) for part in parts for pad in part.definition.pads}
        ends -= sum((end.x, end.y) in spots for item in copper if hasattr(item, "start") for end in (item.start, item.end))
        for item in (*parts, *copper):
            if hasattr(item, "start"):
                item.start, item.end = item.start + by, item.end + by
                if hasattr(item, "mid"):
                    item.mid = item.mid + by
            else:
                item.position = item.position + by
        self._board.update_items([*parts, *copper])
        self._moved |= moving
        self._forget()
        names = ", ".join(_reference(part) for part in parts)
        if ends:
            self.notes.append(f"Tracks to other parts do not follow {names}; {ends} track end{'s' if ends > 1 else ''} stayed where the pads were.")
        way = " and ".join(
            f"{abs(far):g} mm {'right' if far > 0 and axis == 'x' else 'left' if axis == 'x' else 'down' if far > 0 else 'up'}"
            for axis, far in (("x", dx), ("y", dy)) if far
        )
        what = " and ".join(
            f"{len(items)} {name}{'s' if len(items) > 1 else ''}" for items, name in ((tracks, "track"), (vias, "via")) if items
        )
        only = f"lead{'s' if len(copper) == 1 else ''} only to {'them' if len(parts) > 1 else 'it'}"
        return f"Move {names} by {way}{f', with {what} that {only}' if what else ''}"

    def _lock(self, references: Sequence[str], locked: bool = True) -> str:
        if isinstance(references, str) and references != "all":
            references = [references]
        if not isinstance(locked, bool):
            raise EditError("locked must be true or false.")
        parts = self._footprints() if references in ("all", ["all"]) else [self._footprint(str(one)) for one in dict.fromkeys(references)]
        changed = [part for part in parts if part.locked != locked]
        if not changed:
            raise EditError(f"{'These parts are' if len(parts) > 1 else 'This part is'} {'locked' if locked else 'not locked'} already.")
        for part in changed:
            part.locked = locked
        self._board.update_items(changed)
        return f"{'Lock' if locked else 'Unlock'} {', '.join(sorted(map(_reference, changed), key=reference_key))}"

    def _arrange(
        self, references: Any = (), edges: Any = None, spacing: Optional[float] = None, fixed: Sequence[str] = (),
    ) -> str:
        from kipy.geometry import Angle, Vector2

        if edges is not None and not isinstance(edges, dict):
            raise EditError('edges is an object such as {"J1": "left"}.')
        if spacing is not None and (isinstance(spacing, bool) or not isinstance(spacing, (int, float)) or not 0 <= spacing <= 20):
            raise EditError("spacing must be a number of millimetres.")
        if isinstance(references, str) and references not in ("", "all"):
            references = [references]
        board = self._board_now()
        stay = {self._footprint(str(one)).id.value for one in ([fixed] if isinstance(fixed, str) and fixed else fixed)}
        if isinstance(references, (list, tuple)) and references:
            parts = [self._footprint(str(reference)) for reference in dict.fromkeys(references)]
            parts = [part for part in parts if part.id.value not in stay]
            _check_locked(parts)
        else:
            chosen = {part.uuid for part in self._to_arrange(board, everything=references == "all" or self._was_empty)}
            chosen |= {self._footprint(str(reference)).id.value for reference in edges or {}}
            parts = [part for part in self._footprints() if part.id.value in chosen - stay and not part.locked]
            if not parts:
                raise EditError(
                    'All parts are inside the outline, so it is not clear which ones to move. Give their references, or "all".'
                )
        by_name = {_reference(part): part for part in parts}
        try:
            found = arrange(board, list(by_name), edges, spacing)
        except KiCadError as exc:
            raise EditError(str(exc)) from None
        ends = sum(self._attached(by_name[place.reference]) for place in found.places)
        for place in found.places:
            part = by_name[place.reference]
            part.position = Vector2.from_xy(round(place.x * MM), round(place.y * MM))
            part.orientation = Angle.from_degrees(place.rotation)
            self._moved.add(part.id.value)
        self._board.update_items([by_name[place.reference] for place in found.places])
        self._put_references({by_name[place.reference].id.value for place in found.places})
        if ends:
            self.notes.append(f"Tracks do not follow the parts; {ends} track ends stayed where their pads were.")
        if found.missing:
            self.notes.append(
                f"There is no room for {', '.join(found.missing)} on their side of the board, so they stay where they are. "
                "The board can be larger, some parts can go on the back, or spacing can be smaller."
            )
        placed = [place.reference for place in found.places]
        names = ", ".join(placed) if len(placed) <= _SHOWN else f"{len(placed)} parts"
        said = [f"Arrange {names}, {found.spacing:g} mm apart"]
        said += [f"{', '.join(found.edges[edge])} at the {edge} edge" for edge in EDGES if edge in found.edges]
        said += [f"{name} {far:g} mm from {pin}" for name, pin, far in found.capacitors[:_SHOWN]]
        if len(found.capacitors) > _SHOWN:
            said.append(f"and {len(found.capacitors) - _SHOWN} more capacitors at their pins")
        return "; ".join(said)

    def _place_references(self, references: Sequence[str] = ()) -> str:
        if isinstance(references, str):
            references = [references] if references and references != "all" else []
        chosen = {self._footprint(str(reference)).id.value for reference in references} or None
        if not (count := self._put_references(chosen)):
            raise EditError("None of these parts shows its reference on the silkscreen.")
        whose = f"of {', '.join(references)}" if chosen and len(chosen) <= _SHOWN else f"of {count} parts"
        return f"Move the reference{'s' if count > 1 else ''} {whose} to free places beside the parts"

    def _put_references(self, ids: Optional[Set[str]] = None) -> int:
        """Move the references of the parts *ids*, or of all, to where they can be read."""
        self._forget()  # the parts may just have been moved
        moved, covered = place_references(self._board, self._board_now(), ids, along_parts=self._open_in_editor)
        self._note_covered(covered)
        return len(moved)

    def _note_covered(self, references: List[str]) -> None:
        if references:
            self.notes.append(f"No free place was found for the reference{'s' if len(references) > 1 else ''} {', '.join(references[:_SHOWN])}.")

    def _to_arrange(self, board: PCBBoard, everything: bool) -> List[PCBFootprint]:
        """Return the parts that nobody has placed yet, or all but those that this draft placed."""
        count = Counter(part.reference for part in board.footprints)
        # A hole or a logo is where it is for a reason, and has no connections that say where else.
        free = [
            part for part in board.footprints
            if part.uuid not in self._moved and part.reference and count[part.reference] == 1 and not part.board_only
            and any(pad.net for pad in part.pads) and "MountingHole" not in part.name
        ]
        if everything or not board.edge:
            return free
        xs, ys = [point.x for point in board.edge], [point.y for point in board.edge]
        return [part for part in free if not (min(xs) < part.middle().x < max(xs) and min(ys) < part.middle().y < max(ys))]

    def _free_place(
        self, near: str, part: str, name: str, x: Optional[float], y: Optional[float], rotation: Optional[float],
        side: Optional[str],
    ) -> Tuple[float, float, float, str, str]:
        """Return the closest place to *near* where *part* fits as the board is now, and how to say it."""
        if x is not None or y is not None:
            raise EditError("Give near, or x and y, not both.")
        try:
            # The parts that were placed by the changes before this one count too.
            found = free_space(
                self._board_now(), str(near), part, side=side or "", project=self._board.document.project.path or None, rotation=rotation,
            )
        except KiCadError as exc:
            raise EditError(str(exc)) from None
        # A little farther is better than on top of a track.
        places, detour = found["places"], _DETOUR_MM if "." in str(near) else _DETOUR_AT_PART_MM
        clear = next((one for one in places if "on_top_of" not in one), None)
        place = clear if clear and clear["mm"] < places[0]["mm"] + detour else places[0]
        if under := place.get("on_top_of"):
            nets = ", ".join(sorted({net for names in under.values() for net in names if net})) or "no net"
            self.notes.append(f"{name} lies on top of tracks or vias of {nets}, which have to be moved." + (
                f" The closest place without any is x {clear['x']:g}, y {clear['y']:g}, turned to {clear['rotation']:g}°, "
                f"{clear['mm']:g} mm from {found['near']}." if clear else ""
            ))
        return place["x"], place["y"], place["rotation"], found["side"], f", {place['mm']:g} mm from {found['near']}"

    def _attached(self, footprint: Any) -> int:
        """Return how many track ends are at the pads of *footprint*."""
        if self._ends is None:
            self._ends = Counter((end.x, end.y) for track in self._board.get_tracks() for end in (track.start, track.end))
        return sum(self._ends[pad] for pad in {(pad.position.x, pad.position.y) for pad in footprint.definition.pads})

    def _add_footprint(
        self, lib_id: str, x: Optional[float] = None, y: Optional[float] = None, near: str = "",
        rotation: Optional[float] = None, side: Optional[str] = None, reference: str = "",
    ) -> str:
        from kipy.errors import ApiError
        from kipy.geometry import Angle, Vector2
        from kipy.proto.board.board_types_pb2 import BoardLayer

        if ":" not in lib_id:
            raise EditError(f"lib_id must be LIBRARY:FOOTPRINT, not {lib_id!r}.")
        if side is not None:
            _check_side(side)
        beside = ""
        if near:
            x, y, rotation, side, beside = self._free_place(near, lib_id, reference or lib_id, x, y, rotation, side)
        elif x is None or y is None:
            raise EditError("Give x and y, or near.")
        rotation, side = rotation or 0, side or "front"
        if reference and any(_reference(f) == reference for f in self._footprints()):
            raise EditError(f"{reference} is already on the board.")
        try:
            footprint = self._board.place_footprint_from_library(
                lib_id, Vector2.from_xy(round(x * MM), round(y * MM)), Angle.from_degrees(rotation),
                BoardLayer.BL_F_Cu if side == "front" else BoardLayer.BL_B_Cu,
            )
        except ApiError as exc:
            raise EditError(f"The footprint {lib_id!r} was not found. Use library_search to find the right one.") from exc
        if reference:
            field = footprint.reference_field
            text = field.text
            text.value = reference
            field.text = text
            footprint.reference_field = field
        # KiCad turns a part along when it puts it on the back.
        footprint.orientation = Angle.from_degrees(rotation)
        self._board.update_items(footprint)
        self._placed.add(footprint.id.value)
        self.notes.append(
            f"{reference or lib_id} is not in the schematic, so updating the board from the schematic can remove it."
        )
        return f"Add {reference + ' from ' if reference else ''}{lib_id} at {x:g}, {y:g}{beside}"

    def _add_track(
        self, points: Sequence[Any], layer: str = "F.Cu", net: str = "", width: Optional[float] = None,
    ) -> str:
        from kipy.board_types import Track
        from kipy.geometry import Vector2

        if isinstance(points, str) or len(points) < 2:
            raise EditError('points must be a list of at least two, each [x, y] or a pad such as "R1.2".')
        pads = [self._pad(point) for point in points if isinstance(point, str)]
        if net:
            on = self._net(net)
        elif pads:
            on = pads[0].net
        else:
            raise EditError("Give the net of the track.")
        if other := next((pad for pad in pads if pad.net.name != on.name), None):
            raise EditError(f"Pad {other.number} is on {other.net.name or 'no net'}, not on {on.name or 'no net'}.")
        target = self._layer(layer)
        if width is None:
            width_nm = getattr(self._net_class(on), "track_width", None) or round(0.2 * MM)
        else:
            width_nm = round(width * MM)
        path = [(p.position.x, p.position.y) if not isinstance(p, tuple) else p for p in map(self._place, points)]
        tracks = []
        for start, end in zip(path, path[1:]):
            track = Track()
            track.start, track.end = Vector2.from_xy(*start), Vector2.from_xy(*end)
            track.width, track.layer, track.net = width_nm, target, on
            tracks.append(track)
        self._board.create_items(tracks)
        route = " to ".join(p if isinstance(p, str) else f"{mm(q[0])}, {mm(q[1])}" for p, q in zip(points, path))
        return f"Draw a {mm(width_nm):g} mm track for {on.name or 'no net'} on {layer}, {route}"

    def _place(self, point: Any) -> Any:
        """Return a pad, or a point in nanometres."""
        if isinstance(point, str):
            return self._pad(point)
        try:
            x, y = (round(float(part) * MM) for part in point)
        except (TypeError, ValueError):
            raise EditError(f"A point must be [x, y] in millimetres, not {point!r}.") from None
        return x, y

    def _tracks_of(self, nets: Any) -> List[Any]:
        """Return the tracks of the named nets."""
        if isinstance(nets, str) or not nets:
            raise EditError('Give the nets as a list, for example ["+5V"].')
        names = {self._net(net).name for net in nets}
        return [track for track in self._board.get_tracks() if track.net.name in names]

    def _set_track_width(self, width: float, nets: Sequence[str] = (), ids: Sequence[str] = ()) -> str:
        if isinstance(width, bool) or not isinstance(width, (int, float)) or not 0 < width <= 50:
            raise EditError("width must be a number of millimetres.")
        if bool(nets) == bool(ids) or isinstance(ids, str):
            raise EditError('Say which tracks: give nets, for example ["+5V"], or the ids of single ones.')
        tracks = self._tracks_of(nets) if nets else [t for t in self._board.get_tracks() if t.id.value in set(ids)]
        if missing := set(ids) - {track.id.value for track in tracks}:
            raise EditError(f"There is no track with id {sorted(missing)[0]}.")
        if not tracks:
            raise EditError(f"There are no tracks of {', '.join(nets)} yet. Set the width for new ones with set_net_class.")
        wanted = round(width * MM)
        changed = [track for track in tracks if track.width != wanted]
        if not changed:
            raise EditError(f"All of these tracks are {width:g} mm wide already.")
        _check_locked(changed)
        was = sorted({track.width for track in changed})
        for track in changed:
            track.width = wanted
        self._board.update_items(changed)
        before = f"{mm(was[0]):g}" if len(was) == 1 else f"{mm(was[0]):g} to {mm(was[-1]):g}"
        about = f" of {', '.join(dict.fromkeys(track.net.name or 'no net' for track in changed))}"
        return f"Make {len(changed)} track{'s' if len(changed) > 1 else ''}{about} {width:g} mm wide instead of {before} mm"

    def _add_via(
        self, net: str, x: float, y: float, diameter: Optional[float] = None, drill: Optional[float] = None,
    ) -> str:
        from kipy.board_types import Via
        from kipy.geometry import Vector2

        on = self._net(net)
        via = Via()
        via.position = Vector2.from_xy(round(x * MM), round(y * MM))
        via.net = on
        size, hole, _ = self._via_sizes(on, diameter, drill)
        if size:
            via.diameter = size
        if hole:
            via.drill_diameter = hole
        if size and hole and hole >= size:
            raise EditError("The drill must be smaller than the via.")
        self._board.create_items(via)
        return f"Add a via for {on.name} at {x:g}, {y:g}"

    def _stitch_vias(self, net: str, diameter: Optional[float] = None, drill: Optional[float] = None, **more: Any) -> str:
        on = self._net(net)
        size, hole, clearance = self._via_sizes(on, diameter, drill)
        return stitch_vias(
            self._board, self._board_now(), on, size and size / MM, hole and hole / MM, clearance=clearance / MM, **more,
        )

    def _via_sizes(self, net: Any, diameter: Optional[float], drill: Optional[float]) -> Tuple[Optional[int], Optional[int], int]:
        """Return the size and hole of a via of *net* and the clearance to others.

        They are as wanted or as in the net class, but then not below what the board allows.
        """
        rules = self._net_class(net)
        least = self._board.get_design_rules().rules.constraints
        size, hole = getattr(rules, "via_diameter", None), getattr(rules, "via_drill", None)
        hole = round(drill * MM) if drill else hole and max(hole, least.min_through_drill)
        if diameter:
            size = round(diameter * MM)
        elif size:
            size = max(size, least.min_via_size, (hole or 0) + 2 * least.min_via_annular_width)
        ring = (size - hole) // 2 if size and hole else 0
        return size, hole, max(getattr(rules, "clearance", None) or 0, least.min_clearance, least.hole_clearance - ring)

    def _add_text(self, text: str, **more: Any) -> str:
        return add_text(self._board, self._board_now(), text, **more)

    def _set_copper_layers(self, count: int) -> str:
        return set_copper_layers(self._board, count)

    def _set_title_block(self, **more: Any) -> str:
        return set_titles(self._board, **more)

    def _add_outline(self, **more: Any) -> str:
        return add_outline(self._board, **more)

    def _fit_enclosure(self, **more: Any) -> str:
        return fit_enclosure(self._board, notes=self.notes, **more)

    def _add_keepout(self, **more: Any) -> str:
        return add_keepout(self._board, **more)

    def _add_mounting_holes(self, **more: Any) -> str:
        return add_mounting_holes(self._board, **more)

    def _add_zone(self, net: str, layers: Sequence[str] = ("F.Cu",), **more: Any) -> str:
        if isinstance(layers, str):
            layers = [layers]
        return add_zone(self._board, self._net(net), [self._layer(name) for name in layers], **more)

    def _repeat_layout(self, **more: Any) -> str:
        return repeat_layout(self._board, notes=self.notes, **more)

    def _route(self, nets: Sequence[str] = ()) -> str:
        if isinstance(nets, str):
            nets = [nets]
        return route(self._board, self._layer, list(dict.fromkeys(self._net(net).name for net in nets)), self.notes)

    def _remove(self, references: Sequence[str] = (), ids: Sequence[str] = (), tracks_of: Sequence[str] = ()) -> str:
        if isinstance(references, str) or isinstance(ids, str):
            raise EditError("references and ids must be lists.")
        if not references and not ids and not tracks_of:
            raise EditError("Give the references of parts to remove, the ids of other items, or tracks_of with nets.")
        items = [self._footprint(reference) for reference in references]
        found = {item.id.value: item for item in self._board.get_items()} if ids else {}
        if missing := [i for i in ids if i not in found]:
            raise EditError(f"There is no item with id {missing[0]}.")
        items += [found[i] for i in dict.fromkeys(ids)]
        routed: List[Any] = []
        if tracks_of:
            tracks = self._tracks_of(tracks_of)
            names = {self._net(net).name for net in tracks_of}
            routed = [*tracks, *(via for via in self._board.get_vias() if via.net.name in names)]
            if not routed:
                raise EditError(f"There are no tracks or vias of {', '.join(tracks_of)}.")
            items += [item for item in routed if item.id.value not in ids]
        _check_locked(items)
        self._board.remove_items(items)
        if references:
            self.notes.append("A part that is still in the schematic comes back when the board is updated from it.")
        count = f"{len(ids)} item{'s' if len(ids) != 1 else ''}" if ids else ""
        tracks = f"the {len(routed)} tracks and vias of {', '.join(tracks_of)}" if routed else ""
        return "Remove " + " and ".join(filter(None, [", ".join(references), count, tracks]))


def sync_settings(edit: Dict[str, Any]) -> Any:
    """Return the options for updating the board, as KiCad's own dialog has them."""
    from kipy.annotation import ForwardAnnotationSettings

    options = check_edit(edit, _SYNC_EDIT)
    settings = ForwardAnnotationSettings()
    settings.update_footprints = not options.get("keep_footprints")
    settings.update_fields = True
    settings.delete_extra_footprints = bool(options.get("delete_extra"))
    return settings


def match_by_reference(board: Any, schematic: Any) -> bool:
    """True when parts of the board can only be found in the schematic by their references.

    A symbol that was exchanged or moved to another sheet has a new id.  KiCad
    would take its part off the board and put a new one into the corner.  Parts
    that got another reference are still found by their ids, so both cannot be
    had in one update.
    """
    # A board names the sheets below the first one only.
    symbols = {
        "/".join((*sheet_key(symbol.path).split("/")[1:], symbol.id.value)): symbol.reference
        for symbol in schematic.get_symbols()
    }
    references = set(symbols.values())
    exchanged = False
    for footprint in board.get_footprints():
        path = sheet_key(footprint.sheet_path)
        if path in symbols and symbols[path] != _reference(footprint):
            return False
        exchanged |= bool(path) and path not in symbols and _reference(footprint) in references
    return exchanged


#: How far apart the parts lie that :func:`copy_known_footprints` puts at the corner of the page, in mm.
_ASIDE = 10


def copy_known_footprints(board: Any, schematic: Any, missing: Mapping[str, Sequence[str]]) -> Dict[str, str]:
    """Give new parts a copy of the footprint that another part on the board has.

    Many designs came with footprints of a library that is not on this computer.
    KiCad adds no part with one of those, though the board has the same
    footprint already.  *missing* has the references of the new parts by the
    name of their footprint.  The copies belong to the new symbols, so the next
    update of the board gives them their values and nets.

    Returns:
        The part whose footprint was copied, by the new one.
    """
    from kipy.board_types import Field
    from kipy.geometry import Angle, Vector2

    models: Dict[str, Any] = {}
    for footprint in sorted(board.get_footprints(), key=lambda one: (_side(one) != "front", reference_key(_reference(one)))):
        name = footprint.definition.id
        models.setdefault(f"{name.library}:{name.name}", footprint)
    symbols: Dict[str, Any] = {}
    for symbol in schematic.get_symbols():
        if symbol.reference not in symbols or symbol.unit < symbols[symbol.reference].unit:
            symbols[symbol.reference] = symbol
    copies, copied = [], {}
    for name, references in missing.items():
        for reference in references:
            if (model := models.get(name)) is None or (symbol := symbols.get(reference)) is None:
                continue
            copy = type(model)(model.proto)
            copy.proto.ClearField("id")
            copy.proto.ClearField("parent")
            copy.locked = False
            copy.orientation = Angle.from_degrees(0)
            copy.position = Vector2.from_xy(len(copies) * _ASIDE * MM, 0)
            # The fields of the other part, such as its part number, say nothing about this one.
            own = [item for item in copy.definition.items if not isinstance(item, Field)]
            for item in own:
                if "id" in item.proto.DESCRIPTOR.fields_by_name:
                    item.proto.ClearField("id")
            copy.definition.items = own
            field = copy.reference_field
            text = field.text
            text.value = reference
            field.text = text
            copy.reference_field = field
            path = copy.proto.symbol_path
            del path.path[:]
            # A board names the sheets below the first one only.
            for part in (*sheet_key(symbol.path).split("/")[1:], symbol.id.value):
                path.path.add().value = part
            copies.append(copy)
            copied[reference] = _reference(model)
    if copies:
        created = board.create_items(copies)
        if back := [footprint for footprint in created if _side(footprint) == "back"]:
            board.flip_items(back)
    return copied


def _check_locked(items: Sequence[Any]) -> None:
    if locked := next((item for item in items if getattr(item, "locked", False)), None):
        name = _reference(locked) if hasattr(locked, "reference_field") else locked.id.value
        raise EditError(
            f"{name} is locked, so somebody wants it to stay there. Ask the user before you unlock it, with the action lock and "
            "\"locked\": false."
        )


def _reference(footprint: Any) -> str:
    return footprint.reference_field.text.value


def _side(footprint: Any) -> str:
    from kipy.proto.board.board_types_pb2 import BoardLayer

    return "back" if footprint.layer == BoardLayer.BL_B_Cu else "front"


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EditError(f"{name} must be a number of millimetres.")
    return value


def _check_side(side: str) -> None:
    if side not in _SIDES:
        raise EditError("side must be front or back.")
